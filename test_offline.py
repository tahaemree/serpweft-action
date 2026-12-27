"""Core tests intentionally require only the standard library."""
import json
from pathlib import Path
import tempfile
import unittest

from gsc_verify import scan, compare, impact

BASE = "https://example.org/"


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def build(self, **pages):
        for name, html in pages.items():
            (self.root / (name + ".html")).write_text(html, encoding="utf8")
        return scan(self.root, BASE)

    def test_metadata_tail(self):
        prefix = "a" * 240
        old = self.build(index=f"<title>{prefix}x</title>")
        new = self.build(index=f"<title>{prefix}y</title>")
        self.assertEqual(impact(old, new)["affected_pages"], 1)
        self.assertNotIn(prefix, json.dumps(compare(old, new)))

    def test_graph(self):
        self.build(index='<a href="a.html?q=x#f">ok</a><svg><a href="x"></a></svg>'
                   '<template><a href="b.html"></a></template>', a='<a href="lost/">', b="B")
        graph = {}
        pages = scan(self.root, BASE, graph=graph)
        self.assertEqual(graph[BASE + "a.html"]["sources"], [BASE])
        self.assertEqual(pages["a.html"]["broken_internal_link"], 1)
        self.assertEqual(pages["b.html"]["orphan_page"], 1)
        self.assertEqual(graph[BASE]["broken"], [])
        self.build(index='<a href="/missing"></a>')
        result = compare(pages, scan(self.root, BASE, graph={}))
        self.assertIn("broken_internal_link", {r["code"] for r in result["regressions"]})

    def test_languages_and_structure(self):
        pages = self.build(index='<html lang="tr-TR"><link rel=alternate hreflang=en href="en.html">'
                           '<h1>A</h1><h3>B</h3>', en="<html>")
        self.assertIn("html_language_review", pages["en.html"])
        self.assertNotIn("html_language_review", pages["index.html"])
        self.assertIn("heading_level_skipped", pages["index.html"])
        self.assertIn("hreflang_no_return", pages["index.html"])
        fixed = self.build(en='<html lang=en><link rel=alternate hreflang=tr href="/">')
        self.assertNotIn("hreflang_no_return", fixed["index.html"])

    def test_local_index_and_sarif(self):
        from gsc_verify import sitemap_issues, sarif
        pages = self.build(index="ok", a="<meta name=robots content=noindex>")
        index = self.root / "map.xml"
        index.write_text("<sitemapindex>" + "".join(
            f"<sitemap><loc>{BASE}{i}.xml</loc></sitemap>" for i in range(2)) + "</sitemapindex>")
        for i, route in enumerate(("", "a.html")):
            (self.root / f"{i}.xml").write_text(f"<urlset><url><loc>{BASE}{route}</loc></url></urlset>")
        issues = list(sitemap_issues(index, pages, BASE))
        self.assertEqual(issues, [{"code":"sitemap_noindex", "file":"a.html"}])
        finding = sarif({"regressions": issues}, "dist/")["runs"][0]["results"][0]
        self.assertEqual(finding["level"], "error")
        self.assertIn("partialFingerprints", finding)
        index.write_text(f"<sitemapindex><sitemap><loc>{BASE}../secret.xml</loc></sitemap></sitemapindex>")
        with self.assertRaises(ValueError):
            list(sitemap_issues(index, pages, BASE))
