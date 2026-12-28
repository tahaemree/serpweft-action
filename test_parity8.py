import unittest
from datetime import datetime, timezone
from gsc_deployment import deadlines, header_links
from gsc_page import inspect_markup


class Parity(unittest.TestCase):
    def test_deadlines(self):
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        for scope in ("", "googlebot: ", "*: ", "bingbot: "):
            for date, expected in (
                ("2025-01-01", ["unavailable_after_expired"]),
                ("Fri, 01 Jan 2100 00:00:00 GMT", []),
                ("broken", ["unavailable_after_invalid"]),
            ):
                with self.subTest(scope=scope, date=date):
                    self.assertEqual(
                        list(
                            deadlines(
                                scope
                                + "noindex, unavailable_after: "
                                + date
                                + ", max-snippet:-1",
                                now,
                            )
                        ),
                        [] if scope.startswith("bing") else expected,
                    )

    def test_links(self):
        meta = {"url": "https://example.org/", "alternates": {}}
        self.assertEqual(
            header_links("</>; rel=canonical, </x>; rel=canonical", meta, {}),
            {"header_canonical_conflict"},
        )

    def test_head(self):
        report, _ = inspect_markup(
            "https://example.org/",
            "<body><title>B</title><meta name=robots content=noindex><link rel=alternate hreflang=en href=/>",
        )
        self.assertTrue(
            {
                "title_outside_head",
                "robots_outside_head",
                "hreflang_outside_head",
                "noindex",
            }
            <= {x["code"] for x in report["findings"]}
        )


class Links(unittest.TestCase):
    def test_policy(self):
        from unittest.mock import patch

        for policy in ("", "category,color,session"):
            with patch.dict("os.environ", SERPWEFT_QUERY_KEYS=policy):
                html = "".join(
                    f'<a href="{url}">x</a>'
                    for url in (
                        "/?page=1#here",
                        "/?page=2&utm_source=q",
                        "/?page=bad",
                        "/?lang=tr-TR",
                        "/?color=red&session=secret",
                        "mailto:x@y.org",
                        "javascript:void(0)",
                        "tel:123",
                    )
                )
                report, _ = inspect_markup(
                    "https://example.org/", html, True, full_metadata=True
                )
                self.assertEqual(
                    report["metadata"]["links"],
                    {
                        "https://example.org/" + suffix
                        for suffix in ["", "?page=1", "?page=2", "?lang=tr-TR"]
                        + (["?color=red"] if policy else [])
                    },
                )


class Navigation(unittest.TestCase):
    def test_anchors(self):
        html = '<a href="/about"><span>Click here</span></a><a onclick="nav()">Next</a>'
        r, _ = inspect_markup("https://example.org/", html)
        self.assertTrue(
            {"generic_anchor_text", "uncrawlable_anchor"}
            <= {x["code"] for x in r["findings"]}
        )

    def test_render(self):
        from test_capture7 import check_page

        self.assertIn(
            "render_incomplete", check_page("<title>X</title>", '<div id="root"></div>')
        )
        self.assertIn(
            "render_resource_blocked",
            check_page(
                '<script src="/app.js"></script>',
                "<p>ok</p>",
                "",
                "User-agent: *\nDisallow: /app.js",
            ),
        )

class Topics(unittest.TestCase):
    def test_topic(self):
        from gsc_verify import _content_advice
        a=dict(titles=["Coffee brewing guide"],headings=["Coffee"],_copy=dict(words=100))
        b=dict(titles=["Buy garden tools"],headings=["Coffee"],_copy=dict(words=40))
        self.assertEqual(set(_content_advice(a,b)),{"titles_topic_shift","intent_shift","copy_loss","title_heading_mismatch"})
        self.assertFalse(list(_content_advice(a,a)))
