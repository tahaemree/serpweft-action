"""Offline checks for public rendered HTML. No URL fetching or filesystem access."""

import json
import re
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit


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
        self.capture = None
        self.parts = []
        self.base = None
        self.ignored = []
        self.robots = []
        self.links = set()
        self.lines = {}
        self.outside_head = False
        self.bad_head = False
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
        if tag == "a" and a.get("href"):
            self.links.add(a["href"])
        if tag == "meta":
            name = a.get("name", "").lower()
            content = a.get("content", "").strip()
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
        if self.capture and not self.ignored:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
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
                            if not entity.get("image"):
                                self.product_issues.add("product_image_missing")
                            offers = entity.get("offers", [])
                            for offer in offers if isinstance(offers, list) else [offers]:
                                if not isinstance(offer, dict) or not any(
                                    offer.get(k) is not None for k in ("price","lowPrice","priceSpecification","@id")
                                ):
                                    self.product_issues.add("product_price_missing")
            except (ValueError, RecursionError):
                self.invalid_json += 1
        elif tag == "title":
            self.titles.append(text)
        else:
            self.headings.append(text)


def inspect_markup(page_url, html, include_metadata=False, *, full_metadata=False):
    page = _Page()
    page.feed(html)
    page.close()
    findings = []

    def add(code, action):
        findings.append({"code": code, "check": action})

    if page.language is not None and not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", page.language):
        add("html_language_review", "Check the document language tag.")
    if page.skipped_heading:
        add("heading_level_skipped", "Verify heading hierarchy.")
    if any(len(t) > 70 for t in page.titles):
        add("long_title", "Check truncation in previews. This is a heuristic.")
    if any(len(t) > 170 for t in page.descriptions):
        add("long_description", "Review the snippet in context. This is a heuristic.")
    alternates = {}
    for language, href in page.alternates:
        try:
            target = urlsplit(urljoin(urljoin(page_url, page.base or ""), href))
            valid = href and target.scheme in ("http", "https") and target.hostname
        except ValueError:
            valid = False
        if not valid or language in alternates or not re.fullmatch(r"x-default|[a-z]{2,3}(?:-[a-z0-9]{2,8})*", language):
            add("hreflang_invalid", "Review duplicate or invalid alternate declarations.")
        else:
            alternates[language] = target._replace(fragment="").geturl()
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
            canonical = urljoin(urljoin(page_url, page.base or ""), page.canonicals[0])
        except ValueError:
            canonical = None
        if canonical != page_url:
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
        add(code, "Check product eligibility and referenced offers in the rendered document.")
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
        metadata["alternates"] = alternates
        metadata["links"] = set()
        for href in page.links:
            try:
                link = urlsplit(urljoin(urljoin(page_url, page.base or ""), href))
                metadata["links"].add(link._replace(query="", fragment="").geturl())
            except ValueError:
                continue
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
