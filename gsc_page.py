"""Offline checks for public rendered HTML. No URL fetching or filesystem access."""

import json
import os
from urllib.parse import parse_qsl, urlencode
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urljoin, urlsplit


_UNRESERVED_RE = re.compile(r"[A-Za-z0-9._~-]")
_PERCENT_TOKEN_RE = re.compile(r"%([0-9a-fA-F]{2})")
_PATH_SAFE = "/:@!$&'()*+,;=-._~"
_QUERY_SAFE = "/:@!$&'()*+,;=-._~?"


def _normalize_component(text: str, safe: str) -> str:
    out = []
    buf = []
    pending_bytes = bytearray()

    def flush_buf():
        if buf:
            normalized = unicodedata.normalize("NFC", "".join(buf))
            out.append(quote(normalized, safe=""))
            buf.clear()

    def flush_bytes():
        if not pending_bytes:
            return
        raw = bytes(pending_bytes)
        pending_bytes.clear()
        idx = 0
        while idx < len(raw):
            try:
                buf.append(raw[idx:].decode("utf-8"))
                break
            except UnicodeDecodeError as exc:
                if exc.start > 0:
                    buf.append(raw[idx:idx + exc.start].decode("utf-8"))
                flush_buf()
                for byte in raw[idx + exc.start:idx + exc.end]:
                    out.append(f"%{byte:02X}")
                idx += exc.end

    def feed_literal(segment: str):
        for ch in segment:
            if ord(ch) < 0x80:
                if _UNRESERVED_RE.fullmatch(ch):
                    buf.append(ch)
                elif ch in safe:
                    flush_buf()
                    out.append(ch)
                else:
                    flush_buf()
                    out.append(f"%{ord(ch):02X}")
            else:
                buf.append(ch)

    pos = 0
    for match in _PERCENT_TOKEN_RE.finditer(text):
        start, end = match.span()
        if start > pos:
            flush_bytes()
            feed_literal(text[pos:start])
        byte = int(match[1], 16)
        if byte >= 0x80:
            pending_bytes.append(byte)
        elif _UNRESERVED_RE.fullmatch(chr(byte)):
            flush_bytes()
            buf.append(chr(byte))
        else:
            flush_bytes()
            flush_buf()
            out.append(f"%{byte:02X}")
        pos = end
    flush_bytes()
    if pos < len(text):
        feed_literal(text[pos:])
    flush_buf()
    return "".join(out)


def normalize_url(url: str) -> str:
    """Normalize Unicode (NFC/IDNA) and percent-encoding without decoding reserved escapes."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    netloc = parts.netloc
    if scheme in ("http", "https") and parts.hostname is not None:
        host = parts.hostname
        if ":" in host:
            host = f"[{host}]"
        elif not host.isascii():
            host = unicodedata.normalize("NFC", host).encode("idna").decode("ascii")
        port = parts.port
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None
        userinfo = parts.netloc.rsplit("@", 1)[0] + "@" if "@" in parts.netloc else ""
        netloc = f"{userinfo}{host}" + (f":{port}" if port is not None else "")
    return parts._replace(
        scheme=scheme,
        netloc=netloc,
        path=_normalize_component(parts.path, _PATH_SAFE),
        query=_normalize_component(parts.query, _QUERY_SAFE),
        fragment=_normalize_component(parts.fragment, _QUERY_SAFE),
    ).geturl()


def _has_value(value) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _has_valid_rating(value) -> bool:
    return isinstance(value, dict) and (
        _has_value(value.get("@id")) or _has_value(value.get("ratingValue"))
    )


def _has_valid_review(review) -> bool:
    items = review if isinstance(review, list) else ([review] if review is not None else [])
    for item in items:
        if not isinstance(item, dict):
            continue
        if _has_value(item.get("@id")):
            return True
        if _has_valid_rating(item.get("reviewRating")) or (
            _has_value(item.get("author")) and _has_value(item.get("reviewBody"))
        ):
            return True
    return False


def _has_valid_aggregate_rating(rating) -> bool:
    items = rating if isinstance(rating, list) else ([rating] if rating is not None else [])
    for item in items:
        if not isinstance(item, dict):
            continue
        if _has_value(item.get("@id")):
            return True
        if _has_value(item.get("ratingValue")) and (
            _has_value(item.get("reviewCount")) or _has_value(item.get("ratingCount"))
        ):
            return True
    return False


def page_in_property(site: str, url: str) -> bool:
    try:
        parsed = urlsplit(url)
        # Dot segments can move a URL out of a configured path prefix.
        path = unquote(parsed.path)
        if any(part in {".", ".."} for part in path.split("/")) or "\\" in path:
            return False
        if parsed.port == 0:
            return False
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or "#" in url
            or "\\" in url
            or any(ch.isspace() for ch in url)
        ):
            return False
        if site.startswith("sc-domain:"):
            domain = site.removeprefix("sc-domain:").lower()
            return parsed.hostname == domain or parsed.hostname.endswith("." + domain)
        prefix = urlsplit(site)
        return (
            parsed.scheme == prefix.scheme
            and parsed.netloc == prefix.netloc
            and url.startswith(site)
        )
    except ValueError:
        return False


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.titles = []
        self.descriptions = []
        self.canonicals = []
        self.headings = []
        self.noindex = False
        self.missing_alt = 0
        self.invalid_json = 0
        self.untyped_json = 0
        self.schema_types = set()
        self.product_issues = set()
        self.product_count = 0
        self.product_merchant_count = 0
        self.product_snippet_only_count = 0
        self.capture = None
        self.parts = []
        self.base = None
        self.ignored = []
        self.robots = []
        self.refresh = []
        self.links = set()
        self.followed = set()
        self.lines = {}
        self.outside_head = False
        self.bad_head = False
        self.misplaced = set()
        self.anchor = None
        self.weak_links = self.invalid_links = 0
        self.copy_words = 0
        self.in_code = False
        self.anchor_words = set()
        self.resources = set()
        self.alternates = []
        self.language = None
        self.heading_level = 0
        self.skipped_heading = False

    def handle_starttag(self, tag, attrs):
        if tag in ("template", "svg", "noscript"):
            self.ignored.append(tag)
        if self.ignored:
            return
        a = {key: value or "" for key, value in attrs}
        line = self.getpos()[0]
        if self.outside_head:
            kind = None
            if tag == "title":
                kind = "title"
            elif tag == "link" and "hreflang" in a:
                kind = "hreflang"
            elif tag == "meta" and a.get("name","").lower() in ("robots","googlebot"):
                kind = "robots"
            if kind:
                self.misplaced.add(kind)
                self.lines[kind+"_outside_head"] = line
        if tag in ("script","style"):
            self.in_code = True
        if tag == "body":
            self.outside_head = True
        if tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.lines["canonical_differs"] = line
            if self.outside_head:
                self.bad_head = True
                self.lines["canonical_outside_head"] = line
                return
        if tag == "title":
            self.lines["long_title"] = line
        if tag == "html":
            self.language = a.get("lang", "").strip()
        if re.fullmatch("h[1-6]", tag):
            level = int(tag[1])
            self.skipped_heading |= level > self.heading_level + 1
            self.heading_level = level
        if tag == "link" and "alternate" in a.get("rel", "").lower().split() and "hreflang" in a:
            self.alternates.append((a["hreflang"].lower(), a.get("href", "").strip()))
        if tag == "a":
            href=a.get("href","").strip()
            self.invalid_links += bool((not href and "onclick" in a) or href.lower().startswith("javascript:"))
            self.anchor = [a.get("aria-label","")] if href else None
        if tag == "img" and self.anchor is not None:
            self.anchor.append(a.get("alt",""))
        if tag=="script" and a.get("src"):
            self.resources.add(a["src"])
        if tag=="link" and "stylesheet" in a.get("rel","").lower().split() and a.get("href"):
            self.resources.add(a["href"])
        if tag == "a" and a.get("href"):
            self.links.add(a["href"])
            if not {"nofollow","ugc","sponsored"}.intersection(a.get("rel","").lower().split()):
                self.followed.add(a["href"])
        if tag == "meta":
            name = a.get("name", "").lower()
            content = a.get("content", "").strip()
            if a.get("http-equiv", "").strip().lower() == "refresh":
                code = "meta_refresh_instant" if re.match(r"^0+(?:\.0+)?\s*(?:[;,]|$)", content) else "meta_refresh_review"
                self.refresh.append(code)
                self.lines[code] = line
            if name == "description":
                self.descriptions.append(content)
            if name in {"robots", "googlebot"}:
                if {"noindex", "none"} & set(re.split(r"[,\s]+", content.lower())):
                    self.lines["noindex"] = line
                self.robots.append((name, content.lower()))
                self.noindex |= bool(
                    {"noindex", "none"} & set(re.split(r"[,\s]+", content.lower()))
                )
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonicals.append(a.get("href", "").strip())
        elif tag == "base" and "href" in a and self.base is None:
            self.base = a["href"]
        elif tag == "img" and "alt" not in a:
            self.missing_alt += 1
        elif tag in ("title", "h1", "svg", "script"):
            if tag in ("title", "h1") and not self.capture:
                self.capture = tag
                self.parts = []
            if (
                tag == "script"
                and a.get("type", "").split(";")[0].strip().lower()
                == "application/ld+json"
            ):
                self.capture = "script"
                self.parts = []

    def handle_data(self, data):
        if not self.ignored and not self.in_code and not self.capture:
            self.copy_words += len(data.split())
        if self.anchor is not None and not self.ignored:
            self.anchor.append(data)
        if self.capture and not self.ignored:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
        if tag in ("script","style"):
            self.in_code = False
        if tag=="a" and self.anchor is not None:
            label=" ".join(" ".join(self.anchor).casefold().split()).strip(" .!›→")
            self.anchor_words.update(label.split()[:12])
            if label in {"click here","here","read more","learn more","more","buraya tıkla","devamı","daha fazla"}:
                self.weak_links+=1
            self.anchor=None
        if tag == "head":
            self.outside_head = True
        if tag != self.capture:
            return
        text = "".join(self.parts).strip()
        self.capture = None
        if tag == "script":
            try:
                data = json.loads(text)
                nodes = data if isinstance(data, list) else [data]
                for node in nodes:
                    if not isinstance(node, dict):
                        self.untyped_json += 1
                        continue
                    graph = node.get("@graph")
                    entities = graph if isinstance(graph, list) else [node]
                    for entity in entities:
                        kind = entity.get("@type") if isinstance(entity, dict) else None
                        types = kind if isinstance(kind, list) else [kind]
                        valid = [
                            t[:100] for t in types if isinstance(t, str) and t.strip()
                        ]
                        if not valid:
                            self.untyped_json += 1
                        self.schema_types.update(valid)
                        if "Product" in valid:
                            self.product_count += 1
                            if not entity.get("image"):
                                self.product_issues.add("product_image_missing")
                            raw_offers = entity.get("offers")
                            offer_list = (
                                raw_offers
                                if isinstance(raw_offers, list)
                                else ([raw_offers] if raw_offers is not None else [])
                            )
                            has_valid_offer = False
                            for offer in offer_list:
                                if isinstance(offer, dict) and any(
                                    _has_value(offer.get(k))
                                    for k in ("price", "lowPrice", "priceSpecification", "@id")
                                ):
                                    has_valid_offer = True
                                else:
                                    self.product_issues.add("product_price_missing")
                            has_valid_snippet = _has_valid_review(
                                entity.get("review")
                            ) or _has_valid_aggregate_rating(
                                entity.get("aggregateRating")
                            )
                            if has_valid_offer:
                                self.product_merchant_count += 1
                            elif has_valid_snippet:
                                self.product_snippet_only_count += 1
                            elif not offer_list:
                                self.product_issues.add("product_offers_missing")
            except (ValueError, RecursionError):
                self.invalid_json += 1
        elif tag == "title":
            self.titles.append(text)
        else:
            self.headings.append(text)


def expiration(content, now=None):
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime
    match = re.search(r"\bunavailable_after\s*:\s*(.*)", content, re.I)
    if not match:
        return None
    value = re.split(r",\s*(?=[a-z][\w-]*\s*(?::|,|$))",match[1],flags=re.I)[0].strip()
    try:
        try:
            instant = datetime.fromisoformat(value.upper())
        except ValueError:
            instant = parsedate_to_datetime(value.upper())
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        if instant <= (now or datetime.now(timezone.utc)):
            return "unavailable_after_expired"
    except (ValueError, TypeError, OverflowError):
        return "unavailable_after_invalid"


def query_keys():
    return frozenset(os.getenv("SERPWEFT_QUERY_KEYS","").split(",")) & {"category","color"}


def link_identity(link, keys):
    if link.scheme not in ("http","https") or not link.hostname or link.username is not None:
        return None
    pairs = []
    for key, value in parse_qsl(link.query, max_num_fields=100):
        if ((key == "page" and re.fullmatch("[0-9]{1,8}", value))
                or (key == "lang" and re.fullmatch("[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}",value))
                or (key in keys and re.fullmatch("[a-zA-Z0-9_-]{1,40}",value))):
            pairs.append((key,value))
    return normalize_url(link._replace(query=urlencode(pairs),fragment="").geturl())


def inspect_markup(page_url, html, include_metadata=False, *, full_metadata=False):
    page = _Page()
    page.feed(html)
    page.close()
    findings = []

    def add(code, action):
        findings.append({"code": code, "check": action})

    for code in sorted(set(page.refresh)):
        add(code, "Check the redirect target and prefer an HTTP redirect.")
    for _, content in page.robots:
        expired = expiration(content)
        if expired:
            add(expired, "Check the index availability deadline.")
    if page.language is not None and not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", page.language):
        add("html_language_review", "Check the document language tag.")
    if page.skipped_heading:
        add("heading_level_skipped", "Verify heading hierarchy.")
    if any(len(t) > 70 for t in page.titles):
        add("long_title", "Check truncation in previews. This is a heuristic.")
    if any(len(t) > 170 for t in page.descriptions):
        add("long_description", "Review the snippet in context. This is a heuristic.")
    try:
        norm_page_url = normalize_url(page_url)
    except ValueError:
        norm_page_url = page_url
    alternates = {}
    for language, href in page.alternates:
        try:
            target = urlsplit(urljoin(urljoin(norm_page_url, page.base or ""), href))
            valid = bool(href and target.scheme in ("http", "https") and target.hostname)
            norm_target = (
                normalize_url(target._replace(fragment="").geturl()) if valid else ""
            )
        except ValueError:
            valid = False
            norm_target = ""
        if not valid or language in alternates or not re.fullmatch(r"x-default|[a-z]{2,3}(?:-[a-z0-9]{2,8})*", language):
            add("hreflang_invalid", "Review duplicate or invalid alternate declarations.")
        else:
            alternates[language] = norm_target
    for kind in sorted(page.misplaced):
        add(kind+"_outside_head", "Move this metadata into the document head.")
    if page.weak_links:
        add("generic_anchor_text","Name the linked topic in the anchor or accessible label.")
    if page.invalid_links:
        add("uncrawlable_anchor","Use an href pointing to the linked page for navigation.")
    if page.bad_head:
        add("canonical_outside_head", "Move canonical links into the document head.")
    if page.noindex:
        add(
            "noindex",
            "Confirm index intent with the owner before changing robots directives.",
        )
    canonical = None
    if len(page.canonicals) > 1:
        add(
            "multiple_canonicals",
            "Identify competing canonical emitters in templates and plugins.",
        )
    elif not page.canonicals or not page.canonicals[0]:
        add(
            "canonical_absent",
            "Check HTTP Link headers and duplicate URLs before adding a canonical.",
        )
    else:
        try:
            canonical = normalize_url(
                urljoin(urljoin(norm_page_url, page.base or ""), page.canonicals[0])
            )
        except ValueError:
            canonical = None
        if canonical != norm_page_url:
            add(
                "canonical_differs",
                "Check redirects and the preferred URL. Consolidation may be intentional.",
            )
    for key, values, advice in [
        (
            "title",
            page.titles,
            "Use one descriptive title consistent with visible content.",
        ),
        (
            "description",
            page.descriptions,
            "Review the page-specific snippet description.",
        ),
        (
            "h1",
            page.headings,
            "Check that the main visible heading clearly describes the page.",
        ),
    ]:
        if len(values) != 1 or not values[0]:
            add(key + "_review", advice)
    for code in sorted(page.product_issues):
        advice = (
            "Specify valid offers for merchant listings, or review/aggregateRating for product snippets."
            if code == "product_offers_missing"
            else "Check product eligibility and referenced offers in the rendered document."
        )
        add(code, advice)
    if page.untyped_json:
        add(
            "json_ld_type_review",
            "Check untyped JSON-LD nodes. A reference can intentionally omit @type.",
        )
    if page.invalid_json:
        add(
            "invalid_json_ld",
            "Repair JSON syntax and validate the rendered structured data.",
        )
    if page.missing_alt:
        add(
            "missing_alt",
            "Describe informative images and use empty alt for decorative images.",
        )
    metadata = {
        "schema_types": sorted(page.schema_types)[:30],
        "resolved_canonical": canonical,
        "robots": sorted(page.robots),
        **{
            key: items if full_metadata else [text[:240] for text in items[:3]]
            for key, items in [
                ("titles", page.titles),
                ("descriptions", page.descriptions),
                ("headings", page.headings),
            ]
        },
    }
    if full_metadata:
        metadata["_copy"] = {"words":page.copy_words,"anchors":sorted(page.anchor_words)[:128]}
        metadata["resources"] = []
        for raw in sorted(page.resources):
            try:
                asset=urlsplit(urljoin(urljoin(norm_page_url,page.base or ""),raw))
                if asset.netloc==urlsplit(norm_page_url).netloc:
                    metadata["resources"].append(asset.path)
            except ValueError:
                continue
        metadata["alternates"] = alternates
        metadata["products"] = {
            "total": page.product_count,
            "merchant": page.product_merchant_count,
            "snippet_only": page.product_snippet_only_count,
        }
        metadata["links"] = set()
        followed=set()
        metadata["parameterized"]=0
        keys = query_keys()
        for href in page.links:
            try:
                link = urlsplit(urljoin(urljoin(norm_page_url, page.base or ""), href))
                normalized = link_identity(link,keys)
                if not normalized:
                    continue
                metadata["links"].add(normalized)
                if href in page.followed:
                    followed.add(normalized)
                if link.query:
                    metadata["parameterized"]+=1
            except ValueError:
                continue
        metadata["nofollow"]=sorted(metadata["links"]-followed)
    return {
        **({"lines": page.lines} if full_metadata else {}),
        **({"metadata": metadata} if include_metadata else {}),
        "findings": findings,
        "counts": {
            "titles": len(page.titles),
            "descriptions": len(page.descriptions),
            "h1": len(page.headings),
            "canonical": len(page.canonicals),
            "untyped_json_ld": page.untyped_json,
            "invalid_json_ld": page.invalid_json,
            "images_without_alt": page.missing_alt,
        },
        "scope": "Supplied markup only. Verify headers, rendering, index intent and Google inspection separately.",
    }, {
        key: values[0] if len(values) == 1 else ""
        for key, values in [
            ("title", page.titles),
            ("description", page.descriptions),
            ("h1", page.headings),
        ]
    }
