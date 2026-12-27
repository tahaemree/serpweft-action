"""Runner adapter for the offline SerpWeft comparison engine."""

from collections import Counter
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gsc_verify import analyze, sarif


def main():
    env = os.environ
    if env["FAIL"] not in ("true", "false"):
        raise SystemExit("Expected true or false for fail-on-regression")
    for option, key in (
        ("profile", "PROFILE"),
        ("policy", "POLICY"),
        ("deployment", "DEPLOYMENT"),
        ("redirects", "REDIRECTS"),
        ("headers", "HEADERS"),
        ("sources", "SOURCES"),
        ("before", "BEFORE"), ("after", "AFTER"), ("base", "BASE"),
        ("url-style", "STYLE"), ("weights", "WEIGHTS"), ("sitemap", "MAP"),
        ("max-affected", "MAX"), ("max-risk-share", "RISK"), ("format", "FORMAT"),
    ):
        if env.get(key):
            sys.argv.append(f"--{option}={env[key]}")
    for pattern in env["EXCLUDE"].splitlines():
        if pattern.strip():
            sys.argv.append("--exclude=" + pattern.strip())
    if env["LINKS"] not in ("true", "false"):
        raise SystemExit("Expected true or false for check-links")
    folder = Path(tempfile.mkdtemp(dir=env["RUNNER_TEMP"])).resolve()
    if env["LINKS"] == "true":
        sys.argv.append(f"--graph={folder / 'graph.json'}")
    if env.get("SITEMAP_COVERAGE", "false") not in ("true", "false"):
        raise SystemExit("Expected true or false for sitemap-coverage")
    if env.get("SITEMAP_COVERAGE") == "true":
        sys.argv.append("--sitemap-coverage")
    result, output = analyze()
    share = result["impact"].get("at_risk_share", "")
    candidate = Path(env["AFTER"]).resolve()
    workspace = Path(env["GITHUB_WORKSPACE"]).resolve()
    prefix = ""
    if candidate != workspace and candidate.is_relative_to(workspace):
        prefix = candidate.relative_to(workspace).as_posix() + "/"
    count = len(result["regressions"])
    pages = result["impact"]["affected_pages"]
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        for key, path, data in (
            ("report", folder / "review.json", result),
            ("sarif", folder / "review.sarif", sarif(result, prefix)),
        ):
            path.write_text(json.dumps(data), encoding="utf-8")
            print(f"{key}={path}", file=out)
        print(f"at-risk-share={share}", file=out)
        print(f"artifact={folder / ('review.' + output)}", file=out)
        print(f"regressions={count}\naffected-pages={pages}", file=out)
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print(f"## SerpWeft SEO Review\n\n{count} regression findings · {pages} affected pages", file=summary)
        if count:
            print("\n| Signal | Count |\n|---|---:|", file=summary)
            for code, n in sorted(Counter(r["code"] for r in result["regressions"]).items()):
                print(f"| {code} | {n} |", file=summary)
        if share != "":
            print(f"\nChanged share of matched traffic: {share:.2%}", file=summary)
        print(f"Blocking errors: {result['blocking']} · Suppressed: {len(result['suppressed'])}", file=summary)
        if share != "":
            print(f"Error share of matched traffic: {result['impact']['regressed_share']:.2%}", file=summary)
    return int(bool(result["blocking"]) and env["FAIL"] == "true")


if __name__ == "__main__":
    sys.exit(main())
