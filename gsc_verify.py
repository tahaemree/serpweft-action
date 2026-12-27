"""Compare two directories of public static HTML without sending page data to an agent."""

import argparse
import hashlib
import re
from collections import Counter
from xml.etree import ElementTree as ET
import json
from fnmatch import fnmatchcase
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote, urlsplit

from gsc_page import inspect_markup


def scan(folder, base, style="file", exclude=(), cache=None):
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
        url = base + quote(route)
        if url in routes:
            raise ValueError("duplicate route")
        routes.add(url)
        raw = path.read_bytes()
        key = (url, hashlib.sha256(raw).digest())
        if cache is not None and key in cache:
            report, texts = cache[key]
        else:
            report, texts = inspect_markup(url, raw.decode("utf-8-sig"), True)
            if cache is not None:
                cache[key] = (report, texts)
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


def compare(before, after):
    changes = {"regressions": [], "improvements": []}
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path, {}), after.get(path, {})
        if path not in after:
            changes["regressions"].append({"file": path, "code": "removed_page"})
            continue
        if old:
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


def sitemap_issues(path, pages, base):
    """Check one UTF-8 urlset locally. Never resolve external resources."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 52428800:
        raise ValueError
    text = path.read_text(encoding="utf-8-sig")
    if "<!DOCTYPE" in text or "\x00" in text:
        raise ValueError
    root = ET.fromstring(text)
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
        url = (node.findtext("{*}loc") or "").strip()
        if not url or not url.startswith(base):
            raise ValueError
        url = re.sub(
            r"%[0-9a-fA-F]{2}",
            lambda m: m.group().upper(),
            quote(url, safe=":/%?&=+#@"),
        )
        if url in seen:
            yield {"entry": i, "code": "sitemap_duplicate_loc"}
            continue
        seen.add(url)
        if url not in routes:
            yield {"entry": i, "code": "sitemap_missing_file"}
            continue
        name, codes = routes[url]
        for code in ("noindex", "canonical_differs", "multiple_canonicals"):
            if code in codes:
                yield {"file": name, "code": "sitemap_" + code}


def _comparable(pages):
    """Drop the duplicate group label. It names a sibling, not a property of the page."""
    return {
        name: {
            **codes,
            "_meta": {k: v for k, v in codes.get("_meta", {}).items() if k != "shared"},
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


def analyze():
    parser = argparse.ArgumentParser(description=__doc__)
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
    args = parser.parse_args()
    if args.max_affected is not None and args.max_affected < 0:
        parser.error("Use a non-negative page count.")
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
        cache = {}
        old, new = [
            scan(p, args.base, args.url_style, args.exclude, cache)
            for p in (args.before, args.after)
        ]
        result = compare(old, new)
        result["impact"] = impact(
            old,
            new,
            json.loads(args.weights.read_text(encoding="utf-8-sig"))
            if args.weights
            else None,
        )
        if (
            args.max_affected is not None
            and result["impact"]["affected_pages"] > args.max_affected
        ):
            result["regressions"].append(
                {"code": "impact_limit", "limit": args.max_affected}
            )
        if args.sitemap:
            result["regressions"].extend(sitemap_issues(args.sitemap, new, args.base))
    except (OSError, ValueError, AssertionError, ET.ParseError):
        parser.error("Check UTF-8 builds, unique routes, local urlset and weights.")
    return result


def sarif(result):
    findings = []
    for issue in result["regressions"]:
        item = {
            "ruleId": issue["code"],
            "level": "warning",
            "message": {"text": "Review " + issue["code"].replace("_", " ")},
        }
        if "file" in issue:
            item["locations"] = [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": quote(issue["file"])}
                    }
                }
            ]
        findings.append(item)
    return {
        "version": "2.1.0",
        "runs": [{"tool": {"driver": {"name": "SerpWeft"}}, "results": findings}],
    }
