"""Compare two directories of public static HTML without sending page data to an agent."""

from datetime import date
import argparse
import hashlib
import re
from collections import Counter
from xml.etree import ElementTree as ET
import json
from fnmatch import fnmatchcase
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

from gsc_page import inspect_markup, normalize_url, query_keys


def _resolve_entrypoints(base, entrypoints=None):
    base = normalize_url(base)
    if entrypoints is None:
        return [base]
    resolved = []
    for entry in entrypoints:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError("Invalid entrypoint")
        target = normalize_url(urljoin(base, entry.strip()))
        parts = urlsplit(target)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.query
            or parts.fragment
            or not target.startswith(base)
        ):
            raise ValueError("Entrypoint outside base")
        resolved.append(target)
    return list(dict.fromkeys(resolved))


def _validate_source_path(path):
    if (
        not isinstance(path, str)
        or not path
        or path != path.strip()
        or "\\" in path
        or ":" in path
        or not path.isprintable()
        or any(part in ("", ".", "..") for part in path.split("/"))
        or re.search(r"%(?:2f|5c)", path, re.I)
    ):
        raise ValueError("Invalid source path")
    decoded = unquote(path)
    if (
        "\\" in decoded
        or ":" in decoded
        or not decoded.isprintable()
        or any(part in ("", ".", "..") for part in decoded.split("/"))
    ):
        raise ValueError("Invalid source path")
    return path


class ParseCache(dict):
    """Trusted local, single-writer cache. Never load an untrusted PR artifact."""
    def __init__(self,path,trust_stats=False):
        self.trust_stats = trust_stats
        self.stats = {}
        self.next_stats = {}
        super().__init__()
        self.path=path
        self.used=set()
        self.dirty=False
        self.version=hashlib.sha256(Path(__file__).read_bytes()+Path(__file__).with_name("gsc_page.py").read_bytes()).hexdigest()
        if path.is_symlink():
            raise ValueError("Symlink cache")
        if path.exists():
            stored=json.loads(path.read_text(encoding="utf8"))
            if stored.get("format")!="serpweft-parse-1":
                raise ValueError("Not a parse cache")
            if stored["version"]==self.version:
                if trust_stats:
                    self.stats = stored.get("stats",{})
                for url,digest,report,texts in stored["rows"]:
                    meta=report["metadata"]
                    meta["robots"]=[tuple(row) for row in meta["robots"]]
                    meta["links"]=set(meta["links"])
                    super().__setitem__((url,bytes.fromhex(digest)),(report,texts))

    def __getitem__(self,key):
        self.used.add(key)
        return super().__getitem__(key)

    def __setitem__(self,key,value):
        self.used.add(key)
        self.dirty=True
        super().__setitem__(key,value)

    def save(self):
        import tempfile
        if self.stats==self.next_stats and not self.dirty and len(self)==len(self.used) and self.path.exists():
            return
        rows=[[url,digest.hex(),report,texts] for (url,digest),(report,texts) in self.items()
              if (url,digest) in self.used]
        with tempfile.NamedTemporaryFile(mode="w",dir=self.path.parent,encoding="utf8",delete=False) as stream:
            tmp=Path(stream.name)
            try:
                json.dump(dict(format="serpweft-parse-1",version=self.version,rows=rows,stats=self.next_stats),stream,default=sorted)
            except Exception:
                stream.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)


def scan(
    folder,
    base,
    style="file",
    exclude=(),
    cache=None,
    graph=None,
    entrypoints=None,
    reachability=None,
):
    base = normalize_url(base)
    configured_entrypoints = (
        _resolve_entrypoints(base, entrypoints) if graph is not None else None
    )
    routes = set()
    issues = {}
    shared = defaultdict(list)
    root = folder.resolve(strict=True)
    for path in sorted(root.rglob("*.html")):
        if (
            not path.is_file()
            or path.is_symlink()
            or not path.resolve().is_relative_to(root)
        ):
            continue
        name = path.relative_to(root).as_posix()
        route = name.removesuffix("index.html") if path.name == "index.html" else name
        if any(fnmatchcase(name, pattern) for pattern in exclude):
            continue
        if style != "file" and route.endswith(".html"):
            route = route[:-5] + ("/" if style == "directory" else "")
        url = normalize_url(base + quote(route))
        if url in routes:
            raise ValueError("duplicate route")
        routes.add(url)
        policy = ",".join(sorted(query_keys()))
        fast = isinstance(cache,ParseCache) and cache.trust_stats
        key = None
        if fast:
            st = path.stat()
            identity = str(path.absolute())
            signature = [st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_dev,st.st_ino,policy]
            saved = cache.stats.get(identity)
            if saved and saved[:-1]==signature:
                key = (url,bytes.fromhex(saved[-1]))
        if key is not None and key in cache:
            report,texts = cache[key]
            cache.next_stats[identity] = saved
        else:
            raw = path.read_bytes()
            key = (url,hashlib.sha256(policy.encode()+b"\0"+raw).digest())
            reusable = cache is not None and b"unavailable_after" not in raw.lower() and b"&#" not in raw
            if reusable and key in cache:
                report,texts = cache[key]
            else:
                report,texts = inspect_markup(url,raw.decode("utf-8-sig"),True,full_metadata=True)
                if reusable:
                    cache[key] = (report,texts)
            if reusable and fast:
                cache.next_stats[identity] = signature+[key[1].hex()]
        codes = {item["code"]: 1 for item in report["findings"]}
        counts = report["counts"]
        if "missing_alt" in codes:
            codes["missing_alt"] = counts["images_without_alt"]
        if "invalid_json_ld" in codes:
            codes["invalid_json_ld"] = counts["invalid_json_ld"]
        for key, code in [
            ("titles", "title_review"),
            ("descriptions", "description_review"),
            ("h1", "h1_review"),
            ("canonical", "multiple_canonicals"),
        ]:
            if code in codes:
                if counts[key] == 0:
                    del codes[code]
                    codes[code.replace("_review", "_missing")] = 1
                else:
                    codes[code] = counts[key]
        if "json_ld_type_review" in codes:
            codes["json_ld_type_review"] = counts["untyped_json_ld"]
        codes["_meta"] = dict(report["metadata"], url=url)
        links = codes["_meta"].pop("links", ())
        codes["_meta"]["internal"] = sorted(link for link in links if link.startswith(base))
        if graph is not None:
            followed = {u.partition("?")[0] for u in links if u not in codes["_meta"]["nofollow"]}
            graph[url] = {"variants":sorted(u for u in links if u.startswith(base) and "?" in u),"sources": [], "targets": [], "broken": [],
                          "nofollow": sorted({u.partition("?")[0] for u in codes["_meta"]["nofollow"] if u.startswith(base)} - followed),
                          "parameterized":codes["_meta"]["parameterized"]}
            for link in sorted({normalize_url(link).partition("?")[0] for link in links}):
                if not link.startswith(base) or link == url:
                    continue
                if Path(urlsplit(link).path).suffix.lower() in ("", ".html", ".htm"):
                    graph[url]["targets"].append(link)
        codes["_meta"]["lines"] = report.get("lines", {})
        issues[name] = codes
        for key, text in texts.items():
            if text:
                shared[key, " ".join(text.casefold().split())].append(name)
    if not issues:
        raise ValueError("No HTML files")
    for (key, _), group in shared.items():
        if len(group) > 1:
            for name in group:
                issues[name]["duplicate_" + key] = len(group) - 1
                issues[name]["_meta"].setdefault("shared", {})[key] = group[0]
    alternates = {c["_meta"]["url"]: set(c["_meta"]["alternates"].values()) for c in issues.values()}
    for codes in issues.values():
        url = codes["_meta"]["url"]
        for target in alternates[url]:
            if target in alternates and url not in alternates[target]:
                codes["hreflang_no_return"] = codes.get("hreflang_no_return", 0) + 1
            elif target.startswith(base) and target not in alternates:
                codes["hreflang_missing"] = codes.get("hreflang_missing", 0) + 1
    if graph is not None:
        for source, entry in graph.items():
            for target in entry["targets"]:
                if target in graph:
                    graph[target]["sources"].append(source)
                else:
                    entry["broken"].append(target)
        starts = [u for u in configured_entrypoints if u in graph]
        missing_starts = [u for u in configured_entrypoints if u not in graph]
        configured_set = set(configured_entrypoints)
        reached = set()
        queue = list(starts)
        while queue:
            current = queue.pop()
            if current not in reached:
                reached.add(current)
                queue.extend(t for t in graph[current]["targets"] if t in graph)
        if reachability is not None:
            reachability.clear()
            reachability.update(
                {
                    "complete": bool(starts),
                    "entrypoints": list(configured_entrypoints),
                    "matched_entrypoints": starts,
                    "missing_entrypoints": missing_starts,
                    "reached_pages": len(reached),
                    "total_pages": len(graph),
                }
            )
        for codes in issues.values():
            url = codes["_meta"]["url"]
            if reached and url not in reached and graph[url]["sources"]:
                codes["unreachable_page"] = 1
            entry = graph[url]
            if entry["broken"]:
                codes["broken_internal_link"] = len(entry["broken"])
                codes["_meta"]["broken"] = entry["broken"]
            if entry["sources"] and all(url in graph[src]["nofollow"] for src in entry["sources"]):
                codes["nofollow_only"]=1
            if url not in configured_set and not entry["sources"]:
                codes["orphan_page"] = 1
    return issues


def duplicates(pages, limit=20):
    """Pages sharing a title, description or H1, whether or not this change caused it."""
    groups = defaultdict(list)
    for name, codes in pages.items():
        for key, first in codes["_meta"].get("shared", {}).items():
            groups[key, first].append(name)
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    return [
        {"code": "duplicate_" + key, "files": names[:20], "count": len(names)}
        for (key, _), names in ordered[:limit]
    ]


def _tokens(parts):
    return {s for s in re.findall(r"[^\W_]+", " ".join(parts).casefold()) if len(s)>2} - {
        "the","and","for","ile","bir","için","from","your"
    }


def _intent(words):
    groups = {"purchase":{"buy","price","shop","satın","fiyat","fiyatları"},
              "research":{"guide","how","tutorial","nasıl","rehber","rehberi"},
              "comparison":{"best","compare","versus","karşılaştırma","iyi"}}
    return {k for k,v in groups.items() if words & v}


def _content_advice(old,new):
    for key in ("titles","headings","descriptions"):
        a,b=(_tokens(meta.get(key,[])) for meta in (old,new))
        if a and b and len(a & b)/len(a)<0.35:
            yield key+"_topic_shift"
        if key=="titles" and _intent(a) and _intent(b) and not _intent(a)&_intent(b):
            yield "intent_shift"
    title=_tokens(new.get("titles",[]))
    headings=_tokens(new.get("headings",[]))
    if title and headings and not title & headings and any(old.get(k)!=new.get(k) for k in ("titles","headings")):
        yield "title_heading_mismatch"
    left,right=(meta.get("_copy",{}) for meta in (old,new))
    if left.get("words",0)>=50 and right.get("words",0)<left["words"]*0.6:
        yield "copy_loss"
    if left.get("anchors") and right.get("anchors") and not set(left["anchors"]) & set(right["anchors"]):
        yield "anchor_text_shift"


def compare(before, after):
    changes = {"regressions": [], "improvements": []}
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path, {}), after.get(path, {})
        if path not in after:
            changes["regressions"].append({"file": path, "code": "removed_page"})
            continue
        if old:
            for code in _content_advice(old.get("_meta",{}),new.get("_meta",{})):
                changes.setdefault("content_advice",[]).append(dict(file=path,code=code))
            if "duplicate_title" in new and "duplicate_title" not in old:
                changes.setdefault("content_advice",[]).append(dict(file=path,code="competing_title"))
            lost = set(old.get("_meta", {}).get("schema_types", [])) - set(
                new.get("_meta", {}).get("schema_types", [])
            )
            if lost:
                changes["regressions"].append(
                    {
                        "file": path,
                        "code": "schema_types_removed",
                        "types": sorted(lost),
                    }
                )
            old_merchant = (old.get("_meta", {}).get("products") or {}).get(
                "merchant", 0
            )
            new_merchant = (new.get("_meta", {}).get("products") or {}).get(
                "merchant", 0
            )
            if old_merchant > new_merchant:
                changes["regressions"].append(
                    {
                        "file": path,
                        "code": "product_offers_removed",
                        "before": old_merchant,
                        "after": new_merchant,
                    }
                )
            if "noindex" in old and "noindex" not in new:
                changes["regressions"].append({"file": path, "code": "noindex_removed"})
            for key in ("resolved_canonical", "robots"):
                if old.get("_meta", {}).get(key) != new.get("_meta", {}).get(key):
                    if key == "robots" and ("noindex" in old) != ("noindex" in new):
                        continue
                    if key == "resolved_canonical" and not (
                        "canonical_differs" in old and "canonical_differs" in new
                    ):
                        continue
                    changes["regressions"].append(
                        {"file": path, "code": key + "_changed"}
                    )
        for code in sorted((old.keys() | new.keys()) - {"_meta"}):
            a, b = old.get(code, 0), new.get(code, 0)
            if code == "broken_internal_link":
                left, right = (set(c.get("_meta", {}).get("broken", [])) for c in (old, new))
                for group, items in (("regressions", right-left), ("improvements", left-right)):
                    for target in sorted(items):
                        changes[group].append({"file": path, "code": code, "target": target})
                continue
            if code == "noindex" and not b:
                continue
            if a != b:
                changes["regressions" if b > a else "improvements"].append(
                    {"file": path, "code": code, "before": a, "after": b}
                )
    return {
        "before_pages": len(before),
        "after_pages": len(after),
        **changes,
        "duplicates": duplicates(after),
    }


def _sitemap_root(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 52428800:
        raise ValueError
    text = path.read_text(encoding="utf-8-sig")
    if "<!DOCTYPE" in text or "\x00" in text:
        raise ValueError
    return ET.fromstring(text)


def sitemap_issues(path, pages, base, complete=False):
    """One local urlset or a flat index of sibling XML files. Never fetch URLs."""
    base = normalize_url(base)
    root = _sitemap_root(path)
    namespace = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    if root.tag in ("sitemapindex", namespace + "sitemapindex"):
        children = root.findall("{*}sitemap")
        if not 1 <= len(children) <= 1000:
            raise ValueError
        seen = set()
        size = path.stat().st_size
        combined = ET.Element("urlset")
        for child in children:
            raw_loc = (child.findtext("{*}loc") or "").strip()
            if not raw_loc:
                raise ValueError
            loc = normalize_url(raw_loc)
            name = loc.removeprefix(base)
            if not loc.startswith(base) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.xml", name) or name in seen:
                raise ValueError
            seen.add(name)
            local = path.with_name(name)
            size += local.stat().st_size
            if size > 52428800:
                raise ValueError
            nested = _sitemap_root(local)
            entries = nested.findall("{*}url")
            if nested.tag not in ("urlset", namespace + "urlset") or not entries:
                raise ValueError
            combined.extend(entries)
        root = combined
    if root.tag not in (
        "urlset",
        "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset",
    ):
        raise ValueError
    routes = {v["_meta"]["url"]: (k, v) for k, v in pages.items()}
    if len(routes) != len(pages):
        raise ValueError
    entries = root.findall("{*}url")
    if not entries or len(entries) > 50000:
        raise ValueError
    seen = set()
    for i, node in enumerate(entries, 1):
        raw_url = (node.findtext("{*}loc") or "").strip()
        if not raw_url:
            raise ValueError
        url = normalize_url(raw_url)
        if not url.startswith(base):
            raise ValueError
        if url in seen:
            yield {"entry": i, "code": "sitemap_duplicate_loc"}
            continue
        seen.add(url)
        if url not in routes:
            yield {"entry": i, "code": "sitemap_missing_file"}
            continue
        name, codes = routes[url]
        for code in ("noindex", "canonical_differs", "multiple_canonicals","robots_disallowed"):
            if code in codes:
                yield {"file": name, "code": "sitemap_" + code}


    if complete:
        for url, (name, codes) in routes.items():
            if url not in seen and not {"noindex","canonical_differs","multiple_canonicals","robots_disallowed"}.intersection(codes):
                yield {"file":name,"code":"sitemap_omitted"}


def _comparable(pages):
    """Drop the duplicate group label. It names a sibling, not a property of the page."""
    return {
        name: {
            **codes,
            "_meta": {k: v for k, v in codes.get("_meta", {}).items() if k not in ("shared", "lines", "internal","_copy")},
        }
        for name, codes in pages.items()
    }


def impact(old, new, weights=None):
    old, new = _comparable(old), _comparable(new)
    changed = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
    fields = Counter()
    for k in changed:
        a, b = old.get(k, {}).get("_meta", {}), new.get(k, {}).get("_meta", {})
        fields.update(
            f for f in a.keys() | b.keys() if f != "url" and a.get(f) != b.get(f)
        )
    extra = {}
    if weights is not None:
        if (
            not isinstance(weights, dict)
            or not weights
            or any(
                k not in old
                and k not in new
                or type(v) not in (int, float)
                or not 0 <= v < 1e16
                for k, v in weights.items()
            )
            or not sum(weights.values())
        ):
            raise ValueError
        extra = {
            "at_risk_share": round(
                sum(weights.get(k, 0) for k in changed) / sum(weights.values()), 6
            ),
            "unweighted_changes": len(set(changed) - weights.keys()),
        }
    return {
        **extra,
        "affected_pages": len(changed),
        "sample": changed[:20],
        "metadata_changes": dict(sorted(fields.items())),
    }


HINTS = {"generic_anchor_text", "uncrawlable_anchor", "render_resource_blocked", "render_title_changed", "render_h1_changed", "nofollow_only", "hreflang_missing", "render_link_loss", "render_h1_loss", "meta_refresh_review", "unavailable_after_invalid", "long_title", "long_description", "heading_level_skipped"}


def apply_policy(result, pages, profile, policy):
    if not isinstance(policy, dict) or policy.keys() - {"rules", "exceptions"}:
        raise ValueError
    rules, exceptions = policy.get("rules", {}), policy.get("exceptions", [])
    if not isinstance(rules, dict) or not isinstance(exceptions, list) or any(
        v not in ("warn", "error", "off") for v in rules.values()
    ):
        raise ValueError
    for item in exceptions:
        if not isinstance(item, dict) or set(item) != {"code", "path", "owner", "reason", "expires"} or not all(
            isinstance(v, str) and v.strip() for v in item.values()
        ):
            raise ValueError
        date.fromisoformat(item["expires"])
    result.update(blocking=0, suppressed=[])
    active = []
    for issue in result["regressions"]:
        code, name = issue["code"], issue.get("file")
        level = rules.get(code, "warn" if profile == "balanced" and code in HINTS else "error")
        if level == "off" or any(
            name and code == item["code"] and fnmatchcase(name, item["path"])
            and date.fromisoformat(item["expires"]) >= date.today() for item in exceptions
        ):
            result["suppressed"].append(issue)
            continue
        meta = pages.get(name, {}).get("_meta", {})
        if meta:
            issue["url"] = meta["url"]
            issue["line"] = meta.get("lines", {}).get(code, 1)
        issue["level"] = "warning" if level == "warn" else "error"
        result["blocking"] += int(level == "error")
        active.append(issue)
    result["regressions"] = active


def sarif(result, prefix=""):
    rules = []
    findings = []
    for code in sorted({issue["code"] for issue in result["regressions"]}):
        rules.append({"id": code, "shortDescription": {"text": "Review " + code.replace("_", " ")}})
    for issue in result["regressions"]:
        code = issue["code"]
        name = issue.get("file")
        message = "Review " + code.replace("_", " ") + " " + issue.get("target", issue.get("url", ""))
        item = {"ruleId": code, "message": {"text": message},
                "level": issue.get("level", "error" if code in ("noindex", "removed_page", "sitemap_noindex") else "warning")}
        if "source" in issue:
            _validate_source_path(issue["source"])
        if name:
            source_path = issue["source"] if "source" in issue else prefix + name
            uri = quote(_validate_source_path(source_path))
            item["locations"] = [{"physicalLocation": {"artifactLocation": {"uri": uri}, "region": {"startLine": 1 if "source" in issue else issue.get("line", 1)}}}]
            item["partialFingerprints"] = {"primaryLocationLineHash":
                hashlib.sha256((code + ":" + uri + issue.get("target", "")).encode()).hexdigest()[:32]}
        findings.append(item)
    return {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "SerpWeft", "rules": rules}},
                                         "results": findings}]}


def exposure(result, data, sources):
    if not isinstance(sources, dict) or not all(isinstance(k, str) for k in sources):
        raise ValueError("Invalid source path")
    for s in sources.values():
        _validate_source_path(s)
    affected = set()
    for item in result["regressions"]:
        name = item.get("file")
        if name in sources:
            item["source"] = sources[name]
        if name and item["level"] == "error":
            affected.add(name)
    if not data:
        return
    weights = data.get("weights", data)
    matched = sum(weights.values())
    missed = data.get("unmatched_clicks", 0) if weights is not data else None
    if weights is not data and (type(missed) is not int or missed < 0
                               or data.get("returned_clicks") != matched + missed):
        raise ValueError("Inconsistent coverage")
    clicks = sum(weights.get(k, 0) for k in affected)
    info = result["impact"]
    info.update(changed_share=info["at_risk_share"], regressed_clicks=clicks,
                regressed_share=round(clicks / matched, 6), matched_clicks=matched,
                unweighted_errors=len(affected - weights.keys()), unmatched_clicks=missed,
                regressed_returned_share=None if missed is None else round(clicks / (matched + missed), 6))
    if missed is not None:
        info.update({k: data.get(k) for k in ("returned_clicks", "through", "capped")})


def analyze(argv=None, focus=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-risk-share", type=float, help="Maximum changed share of matched weights (0-1)")
    parser.add_argument("--trust-file-stats",action="store_true",help="Local iteration only. Recheck content before release.")
    parser.add_argument("--parse-cache",type=Path,help="Trusted private parse cache outside builds")
    parser.add_argument("--device", choices=("desktop", "mobile"))
    for field in ("deployment", "redirects", "headers"):
        parser.add_argument("--" + field, type=Path)
    parser.add_argument("--sitemap-coverage", action="store_true")
    parser.add_argument("--profile", choices=("strict", "balanced"), default="strict")
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--graph", type=Path, help="Check internal links and create a new local graph JSON")
    parser.add_argument(
        "--entrypoint",
        action="append",
        default=None,
        help="Graph reachability start URL or relative path under --base, repeatable",
    )
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument(
        "--base", required=True, help="Public base URL including trailing slash"
    )
    parser.add_argument(
        "--url-style", choices=("file", "strip-html", "directory"), default="file"
    )
    parser.add_argument(
        "--exclude", action="append", default=[], help="Relative file glob, repeatable"
    )
    parser.add_argument(
        "--sitemap", type=Path, help="Local UTF-8 urlset for the after build"
    )
    parser.add_argument(
        "--max-affected",
        type=int,
        help="Fail review beyond this many changed SEO pages",
    )
    parser.add_argument(
        "--weights",
        type=Path,
        help="Local JSON mapping relative HTML paths to nonnegative weights",
    )
    parser.add_argument("--format", choices=("json", "sarif"), default="json")
    args = parser.parse_args(argv)
    if args.max_risk_share is not None and (not args.weights or not 0 <= args.max_risk_share <= 1):
        parser.error("A risk limit needs weights and a share in [0,1].")
    if args.max_affected is not None and args.max_affected < 0:
        parser.error("Use a non-negative page count.")
    if args.entrypoint is not None and not args.graph:
        parser.error("Supply --graph for entrypoint checks.")
    try:
        base = urlsplit(args.base)
        if (
            not args.base.endswith("/")
            or base.scheme not in ("http", "https")
            or not base.hostname
            or base.username is not None
            or base.query
            or base.fragment
        ):
            parser.error("Use a public HTTP(S) base URL ending in /.")
        if args.before.samefile(args.after):
            parser.error("Provide two different build directories.")
        norm_base = normalize_url(args.base)
        if args.parse_cache and any(args.parse_cache.resolve().is_relative_to(p.resolve()) for p in (args.before,args.after)):
            raise ValueError("Use a private cache outside builds")
        if args.trust_file_stats and not args.parse_cache:
            raise ValueError("Specify --parse-cache")
        cache = ParseCache(args.parse_cache,args.trust_file_stats) if args.parse_cache else {}
        graphs = [{}, {}] if args.graph else [None, None]
        reachabilities = [{}, {}] if args.graph else [None, None]
        old, new = [
            scan(
                p,
                args.base,
                args.url_style,
                args.exclude,
                cache,
                graph,
                args.entrypoint,
                reach,
            )
            for p, graph, reach in zip(
                (args.before, args.after), graphs, reachabilities
            )
        ]
        result = compare(old, new)
        if args.graph:
            result["reachability"] = reachabilities[1]
            if not reachabilities[1]["complete"]:
                target = ", ".join(reachabilities[1]["entrypoints"]) or norm_base
                result["regressions"].append(
                    {"code": "graph_reachability_incomplete", "target": target}
                )
        if focus is not None:
            norm_focus = normalize_url(focus)
            matches = [
                key for key, page in new.items() if page["_meta"]["url"] == norm_focus
            ]
            if len(matches) != 1:
                raise ValueError
            result["focus"] = {"url": focus, "file": matches[0]}
        data = json.loads(args.weights.read_text(encoding="utf-8-sig")) if args.weights else None
        result["impact"] = impact(old, new, data.get("weights", data) if data is not None else None)
        if (
            args.max_affected is not None
            and result["impact"]["affected_pages"] > args.max_affected
        ):
            result["regressions"].append(
                {"code": "impact_limit", "limit": args.max_affected}
            )
        if args.max_risk_share is not None and result["impact"]["at_risk_share"] > args.max_risk_share:
            result["regressions"].append({"code": "risk_limit", "limit": args.max_risk_share})
        from gsc_deployment import check
        check(args, result, old, new)
        if args.sitemap_coverage and not args.sitemap:
            parser.error("Supply a sitemap for coverage checks.")
        if args.sitemap:
            from gsc_deployment import _robots_rules, _robots_disallowed
            rules=_robots_rules(args.after)
            sitemap_pages={k:dict(v,robots_disallowed=1) if _robots_disallowed(rules,urlsplit(v["_meta"]["url"]).path)
                           else v for k,v in new.items()}
            result["regressions"].extend(sitemap_issues(args.sitemap, sitemap_pages, args.base, args.sitemap_coverage))
        apply_policy(result, new, args.profile, json.loads(args.policy.read_text(encoding="utf-8-sig")) if args.policy else {})
        exposure(result, data, json.loads(args.sources.read_text(encoding="utf-8-sig")) if args.sources else {})
        if args.parse_cache:
            cache.save()
        if args.graph:
            with args.graph.open("x", encoding="utf8") as stream:
                json.dump(graphs[1], stream, sort_keys=True)
    except (KeyError, OSError, ValueError, TypeError, AttributeError, RecursionError, AssertionError, ET.ParseError):
        parser.error("Check UTF-8 builds, unique routes, local sitemap, policy and weights.")
    return result, args.format


def main():
    result, output = analyze()
    print(json.dumps(sarif(result) if output == "sarif" else result))
    sys.exit(int(bool(result["blocking"])))


if __name__ == "__main__":
    main()
