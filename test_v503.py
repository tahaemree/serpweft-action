"""Offline unit tests for SerpWeft stage 503."""

import json
import tempfile
import unittest
from pathlib import Path

import gsc_page
import gsc_verify


BASE = "https://example.com/"


def _html(body="", head="", lang="en", title="Page", desc="Description", canonical=None):
    can = f'<link rel="canonical" href="{canonical}">' if canonical is not None else ""
    return (
        f'<!doctype html><html lang="{lang}"><head>'
        f"<title>{title}</title>"
        f'<meta name="description" content="{desc}">'
        f"{can}{head}</head><body><h1>{title}</h1>{body}</body></html>"
    )


def _write_site(root: Path, files: dict[str, str]):
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _finding_codes(report):
    return {item["code"] for item in report["findings"]}


class TestUrlNormalization(unittest.TestCase):
    def test_unicode_and_percent_encoding_match_without_decoding_reserved(self):
        nfc = "https://example.com/caf\u00e9.html"
        nfd = "https://example.com/cafe\u0301.html"
        lower_pct = "https://example.com/caf%c3%a9.html"
        nfd_pct = "https://example.com/cafe%cc%81.html"
        mixed_pct = "https://example.com/caf%65%cc%81.html"

        expected = "https://example.com/caf%C3%A9.html"
        for variant in (nfc, nfd, lower_pct, nfd_pct, mixed_pct):
            self.assertEqual(gsc_page.normalize_url(variant), expected)
            self.assertEqual(gsc_verify.normalize_url(variant), expected)

        # Reserved escapes stay encoded and uppercase.
        self.assertEqual(
            gsc_page.normalize_url("https://example.com/a%2fb?x=%3d&y=%26#s%231"),
            "https://example.com/a%2Fb?x=%3D&y=%26#s%231",
        )
        self.assertNotEqual(
            gsc_page.normalize_url("https://example.com/a%2fb"),
            gsc_page.normalize_url("https://example.com/a/b"),
        )
        self.assertEqual(
            gsc_page.normalize_url("https://example.com/a%252fb"),
            "https://example.com/a%252fb",
        )
        # Reserved delimiter followed by combining solidus overlay must not compose.
        self.assertEqual(
            gsc_page.normalize_url("https://example.com/a%3d%cc%b8"),
            "https://example.com/a%3D%CC%B8",
        )
        self.assertEqual(
            gsc_page.normalize_url("https://example.com/?a=\u0338"),
            "https://example.com/?a=%CC%B8",
        )
        # Unreserved escapes decode; invalid UTF-8 bytes stay uppercase.
        self.assertEqual(
            gsc_page.normalize_url("https://example.com/a%7eb%2dc%2ed%5fe%ff"),
            "https://example.com/a~b-c.d_e%FF",
        )
        # Scheme, IDNA host, and default port normalization.
        self.assertEqual(
            gsc_page.normalize_url("HTTPS://M\u00fcnchen.EXAMPLE:443/caf\u00e9"),
            gsc_page.normalize_url("https://mu\u0308nchen.example/cafe%cc%81"),
        )
        self.assertEqual(
            gsc_page.normalize_url("https://xn--mnchen-3ya.example/caf%C3%A9"),
            gsc_page.normalize_url("https://m\u00fcnchen.example/caf\u00e9"),
        )

    def test_canonical_and_hreflang_consistency_and_reserved_difference(self):
        html_same = _html(
            canonical="https://example.com/cafe\u0301.html",
            head=(
                '<link rel="alternate" hreflang="fr" '
                'href="https://example.com/caf%65%cc%81.html#top">'
            ),
        )
        report, _ = gsc_page.inspect_markup(
            "https://example.com/caf%c3%a9.html",
            html_same,
            include_metadata=True,
            full_metadata=True,
        )
        self.assertNotIn("canonical_differs", _finding_codes(report))
        self.assertEqual(
            report["metadata"]["resolved_canonical"],
            "https://example.com/caf%C3%A9.html",
        )
        self.assertEqual(
            report["metadata"]["alternates"]["fr"],
            "https://example.com/caf%C3%A9.html",
        )

        html_reserved = _html(canonical="https://example.com/a%2fb.html")
        report_diff, _ = gsc_page.inspect_markup(
            "https://example.com/a/b.html",
            html_reserved,
            include_metadata=True,
        )
        self.assertIn("canonical_differs", _finding_codes(report_diff))
        self.assertEqual(
            report_diff["metadata"]["resolved_canonical"],
            "https://example.com/a%2Fb.html",
        )

    def test_scan_hreflang_return_and_sitemap_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            site = root / "site"
            _write_site(
                site,
                {
                    "index.html": _html(
                        canonical=BASE,
                        head=(
                            '<link rel="alternate" hreflang="en" '
                            f'href="{BASE}">'
                            '<link rel="alternate" hreflang="fr" '
                            f'href="{BASE}caf\u00e9.html">'
                        ),
                    ),
                    "cafe\u0301.html": _html(
                        canonical=f"{BASE}caf%c3%a9.html",
                        head=(
                            '<link rel="alternate" hreflang="fr" '
                            f'href="{BASE}caf%c3%a9.html">'
                            '<link rel="alternate" hreflang="en" '
                            f'href="{BASE}">'
                        ),
                    ),
                },
            )
            graph = {}
            pages = gsc_verify.scan(site, BASE, graph=graph)
            for codes in pages.values():
                self.assertNotIn("hreflang_no_return", codes)
                self.assertNotIn("hreflang_missing", codes)
                self.assertNotIn("canonical_differs", codes)

            sitemap = root / "sitemap.xml"
            sitemap.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f"<url><loc>{BASE}</loc></url>"
                f"<url><loc>{BASE}caf%c3%a9.html</loc></url>"
                "</urlset>",
                encoding="utf-8",
            )
            self.assertEqual(
                list(gsc_verify.sitemap_issues(sitemap, pages, BASE, complete=True)),
                [],
            )


class TestSourcePathValidation(unittest.TestCase):
    def test_exposure_and_sarif_reject_invalid_source_paths(self):
        bad_paths = [
            "",
            "   ",
            " src/index.html",
            "src/index.html ",
            "/abs/index.html",
            "src/",
            "src//index.html",
            "./index.html",
            "src/./index.html",
            "../secret.html",
            "src/../secret.html",
            r"src\index.html",
            r"\etc\passwd",
            r"\\server\share\file.html",
            r"src\..\secret.html",
            "C:index.html",
            "C:/index.html",
            "file:index.html",
            "src/index.html\n",
            "src/\x00index.html",
            "src/a%2fb.html",
            "src/a%5cb.html",
            "src/%2e%2e/secret.html",
            123,
        ]
        for bad in bad_paths:
            with self.subTest(bad=bad):
                res = {"regressions": [{"code": "noindex", "file": "index.html", "level": "error"}]}
                with self.assertRaises(ValueError):
                    gsc_verify.exposure(res, None, {"index.html": bad})
                sarif_res = {
                    "regressions": [
                        {
                            "code": "noindex",
                            "file": "index.html",
                            "source": bad,
                            "level": "error",
                        }
                    ]
                }
                with self.assertRaises(ValueError):
                    gsc_verify.sarif(sarif_res)

        with self.assertRaises(ValueError):
            gsc_verify.sarif(
                {"regressions": [{"code": "noindex", "file": "index.html"}]},
                prefix="src\\",
            )
        with self.assertRaises(ValueError):
            gsc_verify.sarif(
                {"regressions": [{"code": "noindex", "source": r"src\index.html"}]}
            )

    def test_valid_source_paths_pass(self):
        res = {"regressions": [{"code": "noindex", "file": "index.html", "level": "error"}]}
        gsc_verify.exposure(res, None, {"index.html": "src/pages/[slug].html"})
        doc = gsc_verify.sarif(res)
        uri = doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"][
            "artifactLocation"
        ]["uri"]
        self.assertEqual(uri, "src/pages/%5Bslug%5D.html")

        res_plain = {"regressions": [{"code": "noindex", "file": "caf\u00e9.html"}]}
        doc_plain = gsc_verify.sarif(res_plain, prefix="src/")
        uri_plain = doc_plain["runs"][0]["results"][0]["locations"][0][
            "physicalLocation"
        ]["artifactLocation"]["uri"]
        self.assertEqual(uri_plain, "src/caf%C3%A9.html")


class TestProductOffersAndSnippets(unittest.TestCase):
    def _ld(self, payload):
        return f'<script type="application/ld+json">{json.dumps(payload)}</script>'

    def test_valid_review_and_aggregate_rating_not_blocked(self):
        review_product = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Kettle",
            "image": "https://example.com/kettle.jpg",
            "review": {
                "@type": "Review",
                "author": {"@type": "Person", "name": "Ada"},
                "reviewRating": {"@type": "Rating", "ratingValue": 5},
            },
        }
        report_r, _ = gsc_page.inspect_markup(
            BASE + "kettle.html",
            _html(head=self._ld(review_product), canonical=BASE + "kettle.html"),
            include_metadata=True,
            full_metadata=True,
        )
        self.assertFalse(
            {"product_offers_missing", "product_price_missing", "product_image_missing"}
            & _finding_codes(report_r)
        )
        self.assertEqual(
            report_r["metadata"]["products"],
            {"total": 1, "merchant": 0, "snippet_only": 1},
        )

        rating_product = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Mug",
            "image": "https://example.com/mug.jpg",
            "offers": [],
            "aggregateRating": {
                "@type": "AggregateRating",
                "ratingValue": "4.7",
                "reviewCount": 42,
            },
        }
        report_a, _ = gsc_page.inspect_markup(
            BASE + "mug.html",
            _html(head=self._ld(rating_product), canonical=BASE + "mug.html"),
            include_metadata=True,
            full_metadata=True,
        )
        self.assertFalse(
            {"product_offers_missing", "product_price_missing", "product_image_missing"}
            & _finding_codes(report_a)
        )
        self.assertEqual(
            report_a["metadata"]["products"],
            {"total": 1, "merchant": 0, "snippet_only": 1},
        )

    def test_bare_product_and_invalid_offer_caught(self):
        bare = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Lamp",
            "image": "https://example.com/lamp.jpg",
        }
        report_bare, _ = gsc_page.inspect_markup(
            BASE + "lamp.html",
            _html(head=self._ld(bare), canonical=BASE + "lamp.html"),
            include_metadata=True,
            full_metadata=True,
        )
        self.assertIn("product_offers_missing", _finding_codes(report_bare))
        self.assertEqual(
            report_bare["metadata"]["products"],
            {"total": 1, "merchant": 0, "snippet_only": 0},
        )

        bad_offer = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Lamp",
            "image": "https://example.com/lamp.jpg",
            "offers": {"@type": "Offer", "price": ""},
        }
        report_bad, _ = gsc_page.inspect_markup(
            BASE + "lamp.html",
            _html(head=self._ld(bad_offer), canonical=BASE + "lamp.html"),
            include_metadata=True,
            full_metadata=True,
        )
        self.assertIn("product_price_missing", _finding_codes(report_bad))
        self.assertEqual(report_bad["metadata"]["products"]["merchant"], 0)

    def test_compare_catches_lost_merchant_offers_even_when_review_remains(self):
        merchant_doc = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Desk",
            "image": "https://example.com/desk.jpg",
            "offers": {"@type": "Offer", "price": 0, "priceCurrency": "USD"},
            "review": {
                "@type": "Review",
                "author": {"@type": "Person", "name": "Ada"},
                "reviewRating": {"@type": "Rating", "ratingValue": 5},
            },
        }
        snippet_only_doc = {
            k: v for k, v in merchant_doc.items() if k != "offers"
        }
        # Unrelated Offer on page ensures schema_types_removed would not catch the drop.
        unrelated_offer = {"@context": "https://schema.org", "@type": "Offer", "price": 1}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = root / "before"
            after = root / "after"
            _write_site(
                before,
                {
                    "index.html": _html(
                        head=self._ld([merchant_doc, unrelated_offer]),
                        canonical=BASE,
                    )
                },
            )
            _write_site(
                after,
                {
                    "index.html": _html(
                        head=self._ld([snippet_only_doc, unrelated_offer]),
                        canonical=BASE,
                    )
                },
            )
            result, _ = gsc_verify.analyze(
                ["--before", str(before), "--after", str(after), "--base", BASE]
            )
            codes = {item["code"] for item in result["regressions"]}
            self.assertIn("product_offers_removed", codes)
            self.assertNotIn("product_offers_missing", codes)
            self.assertNotIn("product_price_missing", codes)
            self.assertGreaterEqual(result["blocking"], 1)


class TestMultiEntryGraphReachability(unittest.TestCase):
    def test_multiple_entrypoints_mark_only_unreached_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = root / "before"
            after = root / "after"
            files = {
                "en/index.html": _html(
                    canonical=BASE + "en/",
                    body='<a href="guide.html">Guide</a>',
                ),
                "en/guide.html": _html(canonical=BASE + "en/guide.html"),
                "de/index.html": _html(
                    canonical=BASE + "de/",
                    body='<a href="hilfe.html">Hilfe</a>',
                ),
                "de/hilfe.html": _html(canonical=BASE + "de/hilfe.html"),
                "orphan.html": _html(canonical=BASE + "orphan.html"),
                "loop-a.html": _html(
                    canonical=BASE + "loop-a.html",
                    body='<a href="loop-b.html">B</a>',
                ),
                "loop-b.html": _html(
                    canonical=BASE + "loop-b.html",
                    body='<a href="loop-a.html">A</a>',
                ),
            }
            _write_site(before, files)
            _write_site(after, files)

            graph = {}
            reach = {}
            issues = gsc_verify.scan(
                after,
                BASE,
                graph=graph,
                entrypoints=["en/", "/de/"],
                reachability=reach,
            )
            self.assertTrue(reach["complete"])
            self.assertEqual(
                reach["matched_entrypoints"], [BASE + "en/", BASE + "de/"]
            )
            self.assertEqual(reach["missing_entrypoints"], [])
            self.assertEqual(reach["reached_pages"], 4)
            self.assertEqual(reach["total_pages"], 7)

            self.assertNotIn("orphan_page", issues["en/index.html"])
            self.assertNotIn("orphan_page", issues["de/index.html"])
            self.assertNotIn("unreachable_page", issues["en/guide.html"])
            self.assertNotIn("unreachable_page", issues["de/hilfe.html"])
            self.assertIn("orphan_page", issues["orphan.html"])
            self.assertIn("unreachable_page", issues["loop-a.html"])
            self.assertIn("unreachable_page", issues["loop-b.html"])

            graph_path = root / "graph.json"
            result, _ = gsc_verify.analyze(
                [
                    "--before",
                    str(before),
                    "--after",
                    str(after),
                    "--base",
                    BASE,
                    "--graph",
                    str(graph_path),
                    "--entrypoint",
                    "en/",
                    "--entrypoint",
                    "de/",
                    "--entrypoint",
                    "missing/",
                ]
            )
            self.assertTrue(result["reachability"]["complete"])
            self.assertEqual(
                result["reachability"]["missing_entrypoints"], [BASE + "missing/"]
            )
            self.assertEqual(result["blocking"], 0)
            written_graph = json.loads(graph_path.read_text(encoding="utf-8"))
            self.assertIn(BASE + "en/", written_graph)
            self.assertNotIn("reachability", written_graph)

    def test_no_matching_start_is_incomplete_and_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = root / "before"
            after = root / "after"
            _write_site(
                before,
                {"index.html": _html(canonical=BASE, body='<a href="a.html">A</a>'),
                 "a.html": _html(canonical=BASE + "a.html")},
            )
            _write_site(
                after,
                {"a.html": _html(canonical=BASE + "a.html")},
            )
            graph_path = root / "graph.json"
            result, _ = gsc_verify.analyze(
                [
                    "--before",
                    str(before),
                    "--after",
                    str(after),
                    "--base",
                    BASE,
                    "--graph",
                    str(graph_path),
                ]
            )
            self.assertFalse(result["reachability"]["complete"])
            self.assertEqual(result["reachability"]["matched_entrypoints"], [])
            self.assertEqual(result["reachability"]["missing_entrypoints"], [BASE])
            self.assertIn(
                "graph_reachability_incomplete",
                {item["code"] for item in result["regressions"]},
            )
            self.assertGreaterEqual(result["blocking"], 1)

            sarif_doc = gsc_verify.sarif(result)
            rule_ids = {r["id"] for r in sarif_doc["runs"][0]["tool"]["driver"]["rules"]}
            self.assertIn("graph_reachability_incomplete", rule_ids)

    def test_empty_entrypoints_and_outside_base_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site"
            _write_site(site, {"a.html": _html(canonical=BASE + "a.html")})
            reach = {}
            gsc_verify.scan(site, BASE, graph={}, entrypoints=[], reachability=reach)
            self.assertFalse(reach["complete"])
            self.assertEqual(reach["entrypoints"], [])

            with self.assertRaises(ValueError):
                gsc_verify.scan(
                    site, BASE, graph={}, entrypoints=["https://other.example/"]
                )
            with self.assertRaises(ValueError):
                gsc_verify.scan(
                    site, BASE + "sub/", graph={}, entrypoints=["/outside/"]
                )
            with self.assertRaises(ValueError):
                gsc_verify.scan(site, BASE, graph={}, entrypoints=["en/?x=1"])


if __name__ == "__main__":
    unittest.main()
