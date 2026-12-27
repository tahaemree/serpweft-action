"""Runner adapter for the offline SerpWeft comparison engine."""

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
        ("before", "BEFORE"), ("after", "AFTER"), ("base", "BASE"),
        ("url-style", "STYLE"), ("weights", "WEIGHTS"), ("sitemap", "MAP"),
        ("max-affected", "MAX"),
    ):
        if env.get(key):
            sys.argv.append(f"--{option}={env[key]}")
    result = analyze()
    count = len(result["regressions"])
    pages = result["impact"]["affected_pages"]
    folder = Path(tempfile.mkdtemp(dir=env["RUNNER_TEMP"])).resolve()
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        for key, path, data in (
            ("report", folder / "review.json", result),
            ("sarif", folder / "review.sarif", sarif(result)),
        ):
            path.write_text(json.dumps(data), encoding="utf-8")
            print(f"{key}={path}", file=out)
        print(f"regressions={count}\naffected-pages={pages}", file=out)
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print(f"## SerpWeft SEO Review\n\n{count} regression findings · {pages} affected pages", file=summary)
    return int(bool(count) and env["FAIL"] == "true")


if __name__ == "__main__":
    sys.exit(main())
