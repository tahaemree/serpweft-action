"""Targeted offline unit tests for SerpWeft stage 510 safe PR summaries."""

import ast
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

import review

ROOT = Path(__file__).resolve().parent


def _rich_report():
    return {
        "before_pages": 10,
        "after_pages": 11,
        "blocking": 3,
        "regressions": [
            {
                "code": "noindex",
                "level": "error",
                "file": "products/a.html",
                "source": "src/products/a.tsx",
                "url": "https://user:secret@example.org/products/a.html?token=xyz#top",
                "line": 4,
            },
            {
                "code": "broken_internal_link",
                "level": "error",
                "file": "index.html",
                "source": "src/pages/index.tsx",
                "url": "https://example.org/",
                "target": "https://example.org/gone.html?ref=nav#sec",
            },
            {
                "code": "broken_internal_link",
                "level": "error",
                "file": "about.html",
                "url": "https://example.org/about.html",
                "target": "/missing-page?internal=1#body",
            },
            {
                "code": "long_title",
                "level": "warning",
                "file": "blog/post.html",
                "source": "src/blog/post.md",
                "url": "https://example.org/blog/post.html",
            },
        ],
        "suppressed": [
            {
                "code": "canonical_differs",
                "file": "preview/draft.html",
                "target": "https://example.org/other.html",
            }
        ],
        "improvements": [{"code": "missing_alt", "file": "img.html", "before": 1, "after": 0}],
        "duplicates": [{"code": "duplicate_title", "files": ["x.html", "y.html"], "count": 2}],
        "focus": {"file": "products/a.html", "url": "https://example.org/products/a.html?f=1"},
        "evidence": {"routes": 11, "status_observed": 5, "render_observed": 2},
        "impact": {
            "affected_pages": 4,
            "sample": ["products/a.html", "index.html", "about.html", "blog/post.html"],
            "at_risk_share": 0.45,
            "changed_share": 0.45,
            "regressed_share": 0.35,
            "regressed_returned_share": 0.28,
            "regressed_clicks": 54321,
            "matched_clicks": 98765,
            "unmatched_clicks": 12345,
            "returned_clicks": 111110,
            "unweighted_changes": 1,
            "through": "2026-06-28",
            "capped": True,
        },
    }


class TestSafePRSummary(unittest.TestCase):
    def test_default_summary_groups_findings_and_hides_sensitive_details(self):
        md = review.render_summary(_rich_report(), show_details=False)

        # Verdict, counts, grouping (errors before warnings, highest count first).
        self.assertIn("**Status:** Fail", md)
        self.assertIn("Blocking errors: 3", md)
        self.assertIn("Advisory warnings: 1", md)
        self.assertIn("Suppressed: 1", md)
        self.assertLess(md.index("`broken_internal_link`"), md.index("`noindex`"))
        self.assertLess(md.index("`noindex`"), md.index("`long_title`"))

        # Next steps & evidence coverage.
        self.assertIn("### Next steps", md)
        self.assertIn("### Evidence coverage", md)
        self.assertIn("10 before → 11 after", md)
        self.assertIn("5 / 11 routes (45%)", md)
        self.assertIn("2 / 11 routes (18%)", md)
        self.assertIn("45.00%", md)
        self.assertIn("35.00%", md)
        self.assertIn("28.00%", md)
        self.assertIn("through 2026-06-28", md)
        self.assertIn("capped", md)
        self.assertIn("1 changed page unmapped", md)

        # Suppressed breakdown, URLs, sources, files, focus, and raw click counts hidden.
        for hidden in (
            "### Suppressed findings",
            "### URL and source hints",
            "canonical_differs",
            "preview/draft.html",
            "src/products/a.tsx",
            "src/pages/index.tsx",
            "products/a.html",
            "https://example.org/",
            "gone.html",
            "missing-page",
            "x.html",
            "54321",
            "98765",
            "12345",
            "111110",
            "click",
            "weight",
        ):
            self.assertNotIn(hidden.lower(), md.lower())

    def test_opt_in_details_shows_suppressed_and_sanitized_hints_without_clicks(self):
        md = review.render_summary(_rich_report(), show_details=True)

        self.assertIn("### Suppressed findings", md)
        self.assertIn("`canonical_differs`", md)
        self.assertIn("### URL and source hints (opt-in)", md)
        self.assertIn("Focus: file `products/a.html` · URL `https://example.org/products/a.html`", md)
        self.assertIn("`src/products/a.tsx`", md)
        self.assertIn("`https://example.org/products/a.html`", md)
        self.assertIn("`https://example.org/gone.html`", md)
        self.assertIn("`/missing-page`", md)

        # Userinfo, query strings, fragments, and raw click counts must never appear.
        for forbidden in (
            "user:secret",
            "token=xyz",
            "ref=nav",
            "internal=1",
            "#top",
            "#sec",
            "#body",
            "?f=1",
            "54321",
            "98765",
            "12345",
            "111110",
            "click",
            "weight",
        ):
            self.assertNotIn(forbidden.lower(), md.lower())

    def test_escapes_hostile_markdown_html_autolinks_bidi_and_workflow_commands(self):
        huge = "A" * 5000
        report = {
            "before_pages": 1,
            "after_pages": 1,
            "blocking": 2,
            "regressions": [
                {
                    "code": "\n::error::pwned\n<script>alert(1)</script>|col|[phish](https://evil.example)```",
                    "level": "error",
                    "file": "../../etc/passwd\n::set-env name=X::1",
                    "source": "src/a\u202eb|c`d<img src=x onerror=alert(1)>",
                    "url": "https://evil.example/\n::stop-commands::tok|[x](https://evil.example)",
                    "target": "javascript:alert(1)",
                },
                {
                    "code": "##[warning]spoof :::triple www.evil.example " + huge,
                    "level": "warning",
                    "url": "data:text/html,<script>alert(2)</script>",
                    "target": "//evil.example/protocol-relative",
                },
                {
                    "code": "redirect_bad_target",
                    "level": "error",
                    "url": "https://[::1]:8080/a",
                    "target": "/old\n::add-mask::secret?token=dropme",
                },
            ],
            "suppressed": [
                {"code": "\n::notice::hidden<details open>"},
            ],
            "impact": {
                "affected_pages": 2,
                "at_risk_share": 0.5,
                "regressed_share": 0.5,
                "through": "2026-06-28\n::error::date",
            },
        }

        for show_details in (False, True):
            md = review.render_summary(report, show_details=show_details)
            self.assertLess(len(md), 20_000)
            for forbidden in (
                "::",
                "##[",
                "<script>",
                "<img",
                "<details",
                "[phish](",
                "https://evil.example",
                "://evil.example",
                "www.evil.example",
                "javascript:alert",
                "data:text/html",
                "\u202e",
                "```",
                "token=dropme",
            ):
                self.assertNotIn(forbidden, md)
            # No injected Markdown heading lines from payloads.
            for line in md.splitlines():
                self.assertFalse(line.startswith("# "))
        md_details = review.render_summary(report, show_details=True)
        self.assertIn("[unsupported URL omitted]", md_details)

    def test_advisory_clean_truncation_and_invalid_numeric_fields(self):
        advisory_md = review.render_summary(
            {
                "blocking": 2,
                "regressions": [
                    {"code": "noindex", "level": "error"},
                    {"code": "removed_page", "level": "error"},
                ],
                "suppressed": [],
                "impact": {
                    "affected_pages": 2,
                    "at_risk_share": float("nan"),
                    "regressed_share": float("inf"),
                },
                "evidence": {"routes": True, "status_observed": 1, "render_observed": 0},
            },
            fail_on_regression=False,
        )
        self.assertIn("**Status:** Advisory mode (would fail)", advisory_md)
        self.assertIn("fail-on-regression: false", advisory_md)
        self.assertNotIn("nan%", advisory_md.lower())
        self.assertNotIn("inf%", advisory_md.lower())
        self.assertIn("Not supplied (static HTML only)", advisory_md)

        warnings_only = review.render_summary(
            {
                "blocking": 0,
                "regressions": [{"code": "long_title", "level": "warning"}],
                "suppressed": [],
                "impact": {"affected_pages": 1},
            }
        )
        self.assertIn("**Status:** Pass with warnings", warnings_only)

        clean_md = review.render_summary(
            {
                "before_pages": 5,
                "after_pages": 5,
                "blocking": 0,
                "regressions": [],
                "suppressed": [],
                "impact": {"affected_pages": 0},
            }
        )
        self.assertIn("**Status:** Pass — 0 blocking errors", clean_md)
        self.assertIn("No active regression findings", clean_md)

        capped_md = review.render_summary(
            {
                "blocking": 4,
                "regressions": [
                    {"code": "noindex", "level": "error"},
                    {"code": "removed_page", "level": "error"},
                    {"code": "orphan_page", "level": "error"},
                    {"code": "broken_internal_link", "level": "error"},
                ],
                "suppressed": [],
                "impact": {"affected_pages": 4},
            },
            max_groups=2,
        )
        self.assertIn("Showing top 2 of 4 finding groups (2 additional findings)", capped_md)

    def test_pr_demo_produces_real_before_and_after_reports(self):
        from scripts.pr_demo import run

        data = run()
        before = data["before_fix"]
        after = data["after_fix"]

        self.assertGreater(before["report"]["blocking"], 0)
        self.assertEqual(len(before["report"]["suppressed"]), 1)
        self.assertEqual(after["report"]["blocking"], 0)
        self.assertEqual(after["report"]["regressions"], [])
        self.assertEqual(after["report"]["suppressed"], [])

        before_default = before["summary_default"]
        before_details = before["summary_details"]
        after_default = after["summary_default"]

        self.assertIn("**Status:** Fail", before_default)
        self.assertIn("60.00%", before_default)
        self.assertIn("50.00%", before_default)
        self.assertIn("40.00%", before_default)
        self.assertIn("4 / 12 routes (33%)", before_default)
        self.assertIn("1 / 12 routes (8%)", before_default)
        self.assertIn("Suppressed: 1", before_default)
        self.assertNotIn("preview/draft.html", before_default)
        self.assertNotIn("src/products/item-1.html", before_default)
        self.assertNotIn("https://example.org/missing.html", before_default)
        self.assertNotIn("### Suppressed findings", before_default)

        self.assertIn("### Suppressed findings", before_details)
        self.assertIn("`src/products/item-1.html`", before_details)
        self.assertIn("`https://example.org/missing.html`", before_details)

        for summary in (before_default, before_details):
            for raw_click in ("300", "200", "100", "400", "500", "1000", "250", "1250"):
                self.assertIsNone(re.search(rf"\b{raw_click}\b", summary))

        self.assertIn("**Status:** Pass — 0 blocking errors", after_default)
        self.assertIn("No active regression findings", after_default)

    def test_main_preserves_outputs_and_enforces_show_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = root / "before"
            after = root / "after"
            before.mkdir()
            after.mkdir()
            (before / "index.html").write_text(
                '<html lang="en"><head><title>Home</title>'
                '<meta name="description" content="Home page.">'
                '<link rel="canonical" href="https://example.org/"></head>'
                "<body><h1>Home</h1></body></html>",
                encoding="utf-8",
            )
            (after / "index.html").write_text(
                '<html lang="en"><head><title>Home</title>'
                '<meta name="description" content="Home page.">'
                '<link rel="canonical" href="https://example.org/">'
                '<meta name="robots" content="noindex"></head>'
                "<body><h1>Home</h1></body></html>",
                encoding="utf-8",
            )
            out_file = root / "output.txt"
            sum_default = root / "summary_default.md"
            sum_details = root / "summary_details.md"
            base_env = {
                "BEFORE": str(before),
                "AFTER": str(after),
                "BASE": "https://example.org/",
                "STYLE": "file",
                "EXCLUDE": "",
                "LINKS": "false",
                "FAIL": "true",
                "FORMAT": "json",
                "RUNNER_TEMP": str(root),
                "GITHUB_WORKSPACE": str(root),
                "GITHUB_OUTPUT": str(out_file),
                "GITHUB_STEP_SUMMARY": str(sum_default),
            }

            with patch.dict(os.environ, base_env, clear=True), patch.object(
                sys, "argv", ["review.py"]
            ):
                rc = review.main()
            self.assertEqual(rc, 1)

            outputs = dict(
                line.split("=", 1)
                for line in out_file.read_text(encoding="utf-8").splitlines()
                if line
            )
            self.assertEqual(
                set(outputs),
                {"report", "sarif", "at-risk-share", "artifact", "regressions", "affected-pages"},
            )
            self.assertEqual(outputs["regressions"], "1")
            self.assertEqual(outputs["affected-pages"], "1")
            self.assertEqual(outputs["at-risk-share"], "")
            self.assertTrue(Path(outputs["report"]).is_file())
            self.assertTrue(Path(outputs["sarif"]).is_file())
            self.assertEqual(outputs["artifact"], outputs["report"])
            parsed_report = json.loads(Path(outputs["report"]).read_text(encoding="utf-8"))
            self.assertEqual(parsed_report["blocking"], 1)

            default_md = sum_default.read_text(encoding="utf-8")
            self.assertIn("`noindex`", default_md)
            self.assertNotIn("https://example.org/", default_md)
            self.assertNotIn("### URL and source hints", default_md)

            out_file.unlink()
            env_details = {
                **base_env,
                "FAIL": "false",
                "SHOW_DETAILS": "true",
                "GITHUB_STEP_SUMMARY": str(sum_details),
            }
            with patch.dict(os.environ, env_details, clear=True), patch.object(
                sys, "argv", ["review.py"]
            ):
                rc_advisory = review.main()
            self.assertEqual(rc_advisory, 0)
            details_md = sum_details.read_text(encoding="utf-8")
            self.assertIn("Advisory mode (would fail)", details_md)
            self.assertIn("`https://example.org/`", details_md)

            with patch.dict(os.environ, {**base_env, "SHOW_DETAILS": "yes"}, clear=True), patch.object(
                sys, "argv", ["review.py"]
            ):
                with self.assertRaises(SystemExit):
                    review.main()

    def test_action_manifest_and_review_stdlib_imports(self):
        action_text = (ROOT / "action.yml").read_text(encoding="utf-8")
        self.assertIn("show-details:", action_text)
        self.assertIn("SHOW_DETAILS: ${{ inputs.show-details }}", action_text)
        for output_key in (
            "artifact:",
            "at-risk-share:",
            "regressions:",
            "affected-pages:",
            "report:",
            "sarif:",
        ):
            self.assertIn(output_key, action_text)

        tree = ast.parse((ROOT / "review.py").read_text(encoding="utf-8"))
        allowed = sys.stdlib_module_names | {"gsc_verify"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], allowed)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertIn(node.module.split(".")[0], allowed)


if __name__ == "__main__":
    unittest.main()
