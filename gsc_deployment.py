"""Check locally captured deployment evidence. Never navigate to imported URLs."""
import json
import re
from fnmatch import fnmatchcase
from urllib.parse import quote, urlsplit, urljoin
from gsc_page import expiration, normalize_url
from gsc_page import inspect_markup

_HEADER_NAME_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_ROBOTS_VALUE_DIRECTIVES = frozenset({
    "unavailable_after",
    "max-snippet",
    "max-image-preview",
    "max-video-preview",
})
_BAD_TARGET_RENDER = frozenset({
    "noindex",
    "canonical_differs",
    "multiple_canonicals",
    "canonical_outside_head",
})


def read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 50_000_000:
        raise ValueError("Invalid artifact")
    return path.read_text(encoding="utf-8-sig")


def _robots_normalize(value):
    quoted = quote(value, safe="/%:@!$&'()*+,;=-._~?")

    def escape(match):
        ch = chr(int(match[1], 16))
        return ch if re.fullmatch(r"[A-Za-z0-9._~-]", ch) else "%" + match[1].upper()

    return re.sub(r"%([0-9a-fA-F]{2})", escape, quoted)


def _robots_match(path, pattern):
    if not pattern:
        return False
    end_anchor = pattern.endswith("$")
    if end_anchor:
        pattern = pattern[:-1]
    parts = pattern.split("*")
    if len(parts) == 1:
        return path == pattern if end_anchor else path.startswith(pattern)
    if not path.startswith(parts[0]):
        return False
    idx = len(parts[0])
    for part in parts[1:-1]:
        if not part:
            continue
        found = path.find(part, idx)
        if found == -1:
            return False
        idx = found + len(part)
    last = parts[-1]
    if end_anchor:
        return len(path) - idx >= len(last) and path.endswith(last)
    return True if not last else path.find(last, idx) != -1


def _robots_rules(folder):
    path = folder / "robots.txt"
    if not path.exists():
        return []
    agents = []
    rules = False
    has_googlebot = False
    googlebot_rules = []
    star_rules = []
    for line in read(path).splitlines():
        key, sep, value = line.split("#", 1)[0].partition(":")
        if not sep:
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if rules:
                agents = []
            rules = False
            if value:
                agents.append(value.lower())
        elif key in ("allow", "disallow"):
            rules = True
            if "googlebot" in agents:
                has_googlebot = True
            if not value or not value.startswith(("/", "*")):
                continue
            rule = (key, _robots_normalize(value))
            if "googlebot" in agents:
                googlebot_rules.append(rule)
            if "*" in agents:
                star_rules.append(rule)
    return googlebot_rules if has_googlebot else star_rules


def _robots_disallowed(rules, route):
    path = _robots_normalize(route)
    best = {"allow": -1, "disallow": -1}
    for kind, pattern in rules:
        length = len(pattern)
        if length > best[kind] and _robots_match(path, pattern):
            best[kind] = length
    return best["disallow"] > best["allow"]


def _global_blocked(rules):
    max_allow = max(
        (len(p) for k, p in rules if k == "allow" and (p == "/" or re.fullmatch(r"/?\*+", p))),
        default=-1,
    )
    max_disallow = max(
        (len(p) for k, p in rules if k == "disallow" and (p == "/" or re.fullmatch(r"/?\*+", p))),
        default=-1,
    )
    return max_disallow > max_allow


def blocked(folder):
    return _global_blocked(_robots_rules(folder))


def header_links(value, meta, seen):
    issues = set()
    for target, params in re.findall(r"<([^>]+)>([^<]*)",value):
        attrs = {k.lower(): (quoted or single or plain) for k,quoted,single,plain in
                 re.findall(r""";\s*([\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^;,\s]+))""",params)}
        relations = attrs.get("rel","").lower().split()
        lang = attrs.get("hreflang","").lower()
        if "canonical" not in relations and not ("alternate" in relations and lang):
            continue
        try:
            link = normalize_url(urljoin(meta["url"],target))
            if urlsplit(link).scheme not in ("http","https") or not urlsplit(link).hostname:
                raise ValueError
        except ValueError:
            issues.add("header_link_invalid")
            continue
        if "canonical" in relations:
            if seen.setdefault("canonical",link) != link or (meta.get("resolved_canonical") or link) != link:
                issues.add("header_canonical_conflict")
        if "alternate" in relations and lang:
            if seen.setdefault("lang:"+lang,meta["alternates"].get(lang,link)) != link:
                issues.add("header_hreflang_conflict")
    return issues


def deadlines(value, now=None):
    for line in value.splitlines():
        scope = "*"
        for part in re.split(r",\s*(?=[a-zA-Z*])",line):
            key, sep, rest = part.partition(":")
            if sep and key.strip().lower() not in _ROBOTS_VALUE_DIRECTIVES | {"unavailable_after"}:
                scope = key.strip().lower()
                part = rest
            if scope in ("*","googlebot"):
                code = expiration(part, now)
                if code:
                    yield code


def _header_noindex(value):
    if not value:
        return False
    for raw_line in value.splitlines():
        scope = None
        for part in raw_line.split(","):
            token = part.strip()
            if not token:
                continue
            match = re.match(r"^([A-Za-z0-9_.*-]+)\s*:\s*(.*)$", token)
            if match and match.group(1).lower() not in _ROBOTS_VALUE_DIRECTIVES:
                scope = match.group(1).lower()
                token = match.group(2).strip()
                if not token:
                    continue
            if scope is not None and scope not in ("*", "googlebot"):
                continue
            if ":" in token and token.split(":", 1)[0].strip().lower() in _ROBOTS_VALUE_DIRECTIVES:
                continue
            if {"noindex", "none"} & set(re.split(r"\s+", token.lower())):
                return True
    return False


def _has_render_content(html):
    stripped = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    if "<!--" in stripped:
        return False
    stripped = re.sub(r"<!DOCTYPE[^>]*>", "", stripped, flags=re.I)
    stripped = re.sub(r"</?(?:html|head|body)(?:\s[^>]*)?>", "", stripped, flags=re.I)
    if re.fullmatch(r"""\s*<(?:div|main)\s+[^>]*id\s*=\s*["']?(?:root|app|__next|__nuxt)["']?[^>]*>\s*</(?:div|main)>\s*""",stripped,re.I):
        return False
    return bool(stripped.strip())


def _parse_render(url, html):
    if html is None or not _has_render_content(html):
        return None
    try:
        return inspect_markup(url, html, True, full_metadata=True)[0]
    except (ValueError, TypeError, AssertionError, RecursionError):
        return None


def rows(path):
    for line in read(path).splitlines():
        text = line.partition("#")[0].strip()
        if text:
            yield text


def check(args, result, old, new):
    findings = result["regressions"]
    before_rules = _robots_rules(args.before)
    after_rules = _robots_rules(args.after)
    before_global = _global_blocked(before_rules)
    after_global = _global_blocked(after_rules)
    if after_global and not before_global:
        findings.append({"code":"robots_global_block", "file":"robots.txt"})
    routes = {urlsplit(v["_meta"]["url"]).path:k for k,v in new.items()}
    old_routes = {urlsplit(v["_meta"]["url"]).path:k for k,v in old.items()}
    if not (after_global and not before_global and not any(k == "allow" for k, _ in after_rules)):
        for route, name in routes.items():
            if _robots_disallowed(after_rules, route) and not _robots_disallowed(before_rules, route):
                findings.append({"code":"robots_disallowed", "file":name, "target":route})
    data = json.loads(read(args.deployment)) if args.deployment else {}
    if not isinstance(data, dict):
        raise ValueError
    if args.redirects:
        for row in rows(args.redirects):
            source, target, status = row.split()
            if not target.startswith("/") or status not in ("301","302","307","308") or "*" in source:
                raise ValueError
            data.setdefault(source, {}).update(status=int(status), location=target)
    canonical_headers = {}
    if args.headers:
        pattern = None
        for row in rows(args.headers):
            if row.startswith("/") and not row.startswith("//"):
                pattern = row
            elif pattern:
                name, sep, value = row.partition(":")
                if not sep or not _HEADER_NAME_RE.fullmatch(name):
                    raise ValueError
                if name.lower() == "link":
                    for route, filename in routes.items():
                        if fnmatchcase(route, pattern):
                            seen = canonical_headers.setdefault(route,{})
                            for code in sorted(header_links(value,new[filename]["_meta"],seen)):
                                findings.append({"code":code,"file":filename})
                if name.lower() == "x-robots-tag":
                    value = value.strip()
                    if value:
                        for route in routes:
                            if fnmatchcase(route, pattern):
                                item = data.setdefault(route, {})
                                item["robots"] = f"{item['robots']}\n{value}" if item.get("robots") else value
            else:
                raise ValueError
    for route, item in data.items():
        if (not route.startswith("/") or route.startswith("//") or "\\" in route or not route.isprintable() or not isinstance(item, dict)
                or item.keys() - {"status","location","robots","html"} or
                not all(isinstance(v, str) or (k == "html" and v is None) for k, v in item.items() if k != "status")):
            raise ValueError
        if "location" in item and (not item["location"].startswith("/") or item["location"].startswith("//")
                                   or "\\" in item["location"] or not item["location"].isprintable()):
            raise ValueError
        status = item.get("status")
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            raise ValueError
    for route, filename in routes.items():
        if _robots_disallowed(after_rules, route) and ("noindex" in new[filename] or _header_noindex(data.get(route,{}).get("robots",""))):
            findings.append({"code":"robots_blocks_noindex","file":filename})
    for route, filename in routes.items():
        meta = new[filename]["_meta"]
        if any(_robots_disallowed(after_rules,asset) for asset in meta.get("resources",())):
            findings.append({"code":"render_resource_blocked","file":filename})
        canonical=meta.get("resolved_canonical")
        if canonical and urlsplit(canonical).netloc==urlsplit(meta["url"]).netloc:
            target=urlsplit(canonical).path or "/"
            dest=data.get(target,{})
            if ((dest.get("status") or 0)>=300 or _header_noindex(dest.get("robots",""))
                    or (target in routes and "noindex" in new[routes[target]] and target!=route)):
                findings.append({"code":"canonical_target_unavailable","file":filename})
    renders = {}
    for path, row in data.items():
        if "html" in row and path in routes:
            renders[path] = _parse_render(new[routes[path]]["_meta"]["url"], row["html"])
    result["evidence"] = {"routes": len(routes), "status_observed": sum(data.get(p,{}).get("status") is not None for p in routes),
                          "render_observed": sum(renders.get(p) is not None for p in routes)}
    for path, row in data.items():
        name = routes.get(path) or old_routes.get(path)
        def issue(code):
            findings.append({"code":code, **({"file":name} if name else {}), "target":path})
        status = row.get("status")
        if status and status >= 400:
            issue("http_error")
        if _header_noindex(row.get("robots", "")):
            issue("header_noindex")
        for code in deadlines(row.get("robots","")):
            issue(code)
        if "html" in row and path in routes:
            report = renders.get(path)
            if report is None:
                issue("render_incomplete")
            else:
                page = new[routes[path]]
                source, final = page["_meta"], report["metadata"]
                def loss(code, before, after):
                    if before > after:
                        issue("render_" + code + "_loss")
                        findings[-1].update(before=before, after=after, device=getattr(args,"device",None))
                for key, label in (("titles","title"),("headings","h1")):
                    loss(label,len(source[key]),len(final[key]))
                    if source[key] and final[key] and source[key] != final[key]:
                        issue("render_" + label + "_changed")
                links = set(source.get("internal",()))
                loss("link",len(links),len(links.intersection(final["links"])))
                originals = set(source["alternates"].items())
                loss("hreflang",len(originals),len(originals.intersection(final["alternates"].items())))
                for key, label in (("total","product"),("merchant","offer")):
                    loss(label,source["products"][key],final["products"][key])
                for key in ("resolved_canonical", "robots"):
                    if report["metadata"][key] != page["_meta"][key]:
                        issue("render_" + key + "_mismatch")
                for finding in report["findings"]:
                    if finding["code"]=="noindex" and "noindex" not in page and _robots_disallowed(after_rules,path) and not _header_noindex(row.get("robots","")):
                        issue("robots_blocks_noindex")
                    if finding["code"] in ("noindex","invalid_json_ld","canonical_differs","multiple_canonicals","canonical_outside_head","meta_refresh_instant","unavailable_after_expired") and finding["code"] not in page:
                        issue("render_" + finding["code"])
        if status not in (301,302,307,308):
            continue
        seen = set()
        target = path
        while data.get(target,{}).get("status") in (301,302,307,308):
            if target in seen:
                issue("redirect_loop")
                break
            if len(seen) >= 20:
                issue("redirect_limit")
                break
            seen.add(target)
            target = data[target].get("location","")
        else:
            dest = data.get(target,{})
            dest_render = renders.get(target)
            dest_page = new[routes[target]] if target in routes else None
            dest_render_bad = dest_page is not None and dest_render is not None and (
                bool(_BAD_TARGET_RENDER & {f["code"] for f in dest_render["findings"]})
                or (
                    dest_page["_meta"]["resolved_canonical"] is not None
                    and dest_render["metadata"]["resolved_canonical"] is None
                )
            )
            if len(seen) > 1:
                issue("redirect_chain")
            if status in (302,307):
                issue("temporary_redirect")
            if target in routes and dest.get("status") is None:
                issue("redirect_unverified")
            elif (target not in routes or dest.get("status") != 200
                    or {"noindex","canonical_differs","multiple_canonicals"} & dest_page.keys()
                    or dest_render_bad
                    or _header_noindex(dest.get("robots",""))):
                issue("redirect_bad_target")
            elif "html" in dest and dest_render is None:
                issue("redirect_unverified")
            elif len(seen) == 1 and status in (301,308):
                findings[:] = [f for f in findings if not (f["code"] == "removed_page" and f["file"] == name)]
