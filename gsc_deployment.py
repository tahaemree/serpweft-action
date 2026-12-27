"""Check locally captured deployment evidence. Never navigate to imported URLs."""
import json
import re
from fnmatch import fnmatchcase
from urllib.parse import urlsplit
from gsc_page import inspect_markup


def read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 50_000_000:
        raise ValueError("Invalid artifact")
    return path.read_text(encoding="utf-8-sig")


def blocked(folder):
    path = folder / "robots.txt"
    if not path.exists():
        return False
    agents = []
    rules = False
    for line in read(path).splitlines():
        key, _, value = line.split("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if rules:
                agents = []
            rules = False
            agents.append(value.lower())
        elif key in ("allow", "disallow"):
            rules = True
            if key == "disallow" and value in ("/", "/*") and set(agents) & {"*", "googlebot"}:
                return True
    return False


def rows(path):
    for line in read(path).splitlines():
        text = line.partition("#")[0].strip()
        if text:
            yield text


def check(args, result, old, new):
    findings = result["regressions"]
    if blocked(args.after) and not blocked(args.before):
        findings.append({"code":"robots_global_block", "file":"robots.txt"})
    routes = {urlsplit(v["_meta"]["url"]).path:k for k,v in new.items()}
    old_routes = {urlsplit(v["_meta"]["url"]).path:k for k,v in old.items()}
    data = json.loads(read(args.deployment)) if args.deployment else {}
    if not isinstance(data, dict):
        raise ValueError
    if args.redirects:
        for row in rows(args.redirects):
            source, target, status = row.split()
            if not target.startswith("/") or status not in ("301","302","307","308") or "*" in source:
                raise ValueError
            data.setdefault(source, {}).update(status=int(status), location=target)
    if args.headers:
        pattern = None
        for row in rows(args.headers):
            if row.startswith("/"):
                pattern = row
            elif pattern and row.lower().startswith("x-robots-tag:"):
                for route in routes:
                    if fnmatchcase(route, pattern):
                        data.setdefault(route, {})["robots"] = row.partition(":")[2].strip()
            else:
                raise ValueError
    for route, item in data.items():
        if (not route.startswith("/") or route.startswith("//") or not isinstance(item, dict)
                or item.keys() - {"status","location","robots","html"} or
                not all(isinstance(v,str) for k,v in item.items() if k != "status")):
            raise ValueError
        if "location" in item and (not item["location"].startswith("/") or item["location"].startswith("//")):
            raise ValueError
        status = item.get("status")
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            raise ValueError
    result["evidence"] = {"routes": len(routes), "status_observed": sum("status" in data.get(p,{}) for p in routes),
                          "render_observed": sum("html" in data.get(p,{}) for p in routes)}
    for path, row in data.items():
        name = routes.get(path) or old_routes.get(path)
        def issue(code):
            findings.append({"code":code, **({"file":name} if name else {}), "target":path})
        status = row.get("status")
        if status and status >= 400:
            issue("http_error")
        if re.search(r"\b(noindex|none)\b", row.get("robots",""), re.I):
            issue("header_noindex")
        if "html" in row and name in new:
            page = new[name]
            url = page["_meta"]["url"]
            report = inspect_markup(url, row["html"], True)[0]
            for key in ("resolved_canonical", "robots"):
                if report["metadata"][key] != page["_meta"][key]:
                    issue("render_" + key + "_mismatch")
            for finding in report["findings"]:
                if finding["code"] in ("noindex","invalid_json_ld","canonical_differs") and finding["code"] not in page:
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
            if len(seen) > 1:
                issue("redirect_chain")
            if status in (302,307):
                issue("temporary_redirect")
            if target in routes and dest.get("status") is None:
                issue("redirect_unverified")
            elif (target not in routes or dest.get("status") != 200
                    or {"noindex","canonical_differs","multiple_canonicals"} & new[routes[target]].keys()
                    or re.search(r"\b(noindex|none)\b", dest.get("robots",""), re.I)):
                issue("redirect_bad_target")
            elif len(seen) == 1 and status in (301,308):
                findings[:] = [f for f in findings if not (f["code"] == "removed_page" and f["file"] == name)]
