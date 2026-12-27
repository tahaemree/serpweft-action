#!/usr/bin/env python3
"""Run an offline before/after PR summary demo using the real verifier and renderer."""

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gsc_verify import analyze
from review import render_summary

BASE = "https://example.org/"
LONG_TITLE = (
    "Product 3 Complete Technical Reference Guide and Detailed Buying Overview Page"
)


def _product_html(num, *, title=None, noindex=False):
    heading = f"Product {num}"
    title_text = title or f"Product {num} Guide"
    robots = '<meta name="robots" content="noindex">' if noindex else ""
    return (
        '<!doctype html><html lang="en"><head>'
        '<meta charset="utf-8">'
        f"<title>{title_text}</title>"
        f'<meta name="description" content="Details and specifications for product {num}.">'
        f'<link rel="canonical" href="{BASE}products/{num}.html">'
        f"{robots}"
        f"</head><body><h1>{heading}</h1>"
        f"<p>Overview for product {num}.</p>"
        f'<a href="{BASE}">Back to catalog</a></body></html>'
    )


def _write_site(folder, *, broken=False):
    products_dir = folder / "products"
    products_dir.mkdir(parents=True, exist_ok=True)
    links = []
    for num in range(1, 11):
        if not broken or num != 2:
            links.append(f'<a href="{BASE}products/{num}.html">Product {num}</a>')
        (products_dir / f"{num}.html").write_text(
            _product_html(
                num,
                title=LONG_TITLE if (broken and num == 3) else None,
                noindex=broken and num == 1,
            ),
            encoding="utf-8",
        )
    if broken:
        preview_dir = folder / "preview"
        preview_dir.mkdir(parents=True, exist_ok=True)
        (preview_dir / "draft.html").write_text(
            '<!doctype html><html lang="en"><head>'
            '<meta charset="utf-8">'
            "<title>Draft Preview Page</title>"
            '<meta name="description" content="Internal draft preview page.">'
            f'<link rel="canonical" href="{BASE}preview/draft.html">'
            '<meta name="robots" content="noindex">'
            "</head><body><h1>Draft Preview</h1>"
            f'<a href="{BASE}">Back to catalog</a></body></html>',
            encoding="utf-8",
        )
        links.append(f'<a href="{BASE}preview/draft.html">Draft preview</a>')
        links.append('<a href="/missing.html">Discontinued item</a>')
    (folder / "index.html").write_text(
        '<!doctype html><html lang="en"><head>'
        '<meta charset="utf-8">'
        "<title>Catalog</title>"
        '<meta name="description" content="Synthetic product catalog for offline PR summary review.">'
        f'<link rel="canonical" href="{BASE}">'
        "</head><body><h1>Catalog</h1>"
        f"{''.join(links)}</body></html>",
        encoding="utf-8",
    )


def _run_review(before, after, *, graph_path, policy_path, weights_path, sources_path, deployment_path):
    captured = json.loads(deployment_path.read_text(encoding="utf8"))
    captured["/"]["html"] = (after / "index.html").read_text(encoding="utf8")
    deployment_path.write_text(json.dumps(captured), encoding="utf8")
    result, _ = analyze(
        [
            f"--before={before}",
            f"--after={after}",
            f"--base={BASE}",
            "--profile=balanced",
            f"--graph={graph_path}",
            f"--policy={policy_path}",
            f"--weights={weights_path}",
            f"--sources={sources_path}",
            f"--deployment={deployment_path}",
        ]
    )
    return result


def run():
    """Produce real before-fix and after-fix reports and Markdown PR summaries offline."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        baseline = root / "baseline"
        candidate_broken = root / "candidate_broken"
        candidate_fixed = root / "candidate_fixed"
        _write_site(baseline, broken=False)
        _write_site(candidate_broken, broken=True)
        _write_site(candidate_fixed, broken=False)

        policy_path = root / "policy.json"
        policy_path.write_text(
            json.dumps(
                {
                    "exceptions": [
                        {
                            "code": "noindex",
                            "path": "preview/*.html",
                            "owner": "docs",
                            "reason": "Intentional draft preview",
                            "expires": "2099-12-31",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        weights_path = root / "weights.json"
        weights_path.write_text(
            json.dumps(
                {
                    "weights": {
                        "products/1.html": 300,
                        "products/2.html": 200,
                        "products/3.html": 100,
                        "products/4.html": 400,
                    },
                    "unmatched_clicks": 250,
                    "returned_clicks": 1250,
                    "through": "2026-06-28",
                    "capped": False,
                }
            ),
            encoding="utf-8",
        )
        sources_path = root / "sources.json"
        sources_path.write_text(
            json.dumps(
                {
                    "index.html": "src/pages/index.html",
                    "products/1.html": "src/products/item-1.html",
                    "products/2.html": "src/products/item-2.html",
                    "products/3.html": "src/products/item-3.html",
                }
            ),
            encoding="utf-8",
        )
        deployment_path = root / "deployment.json"
        deployment_path.write_text(
            json.dumps(
                {
                    "/": {
                        "status": 200,
                    },
                    "/products/1.html": {"status": 200},
                    "/products/2.html": {"status": 200},
                    "/products/3.html": {"status": 200},
                }
            ),
            encoding="utf-8",
        )

        before_report = _run_review(
            baseline,
            candidate_broken,
            graph_path=root / "graph-before.json",
            policy_path=policy_path,
            weights_path=weights_path,
            sources_path=sources_path,
            deployment_path=deployment_path,
        )
        after_report = _run_review(
            baseline,
            candidate_fixed,
            graph_path=root / "graph-after.json",
            policy_path=policy_path,
            weights_path=weights_path,
            sources_path=sources_path,
            deployment_path=deployment_path,
        )

    return {
        "before_fix": {
            "report": before_report,
            "summary_default": render_summary(before_report, show_details=False),
            "summary_details": render_summary(before_report, show_details=True),
        },
        "after_fix": {
            "report": after_report,
            "summary_default": render_summary(after_report, show_details=False),
            "summary_details": render_summary(after_report, show_details=True),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--show-details",
        action="store_true",
        help="Show opt-in suppressed counts and sanitized URL/source hints.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit both real reports and rendered Markdown summaries as JSON.",
    )
    args = parser.parse_args(argv)
    data = run()
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    if getattr(sys.stdout, "encoding", None) and sys.stdout.encoding.lower() not in ("utf-8", "utf8") and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    key = "summary_details" if args.show_details else "summary_default"
    mode = "show-details: true" if args.show_details else "show-details: false"
    print(f"=== BEFORE FIX ({mode}) ===\n")
    print(data["before_fix"][key])
    print(f"=== AFTER FIX ({mode}) ===\n")
    print(data["after_fix"][key], end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
