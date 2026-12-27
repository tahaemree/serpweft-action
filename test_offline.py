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

    def test_traffic(self):
        from gsc_verify import exposure
        data = dict(weights={"a": 300, "b": 500}, unmatched_clicks=200, returned_clicks=1000)
        result = dict(regressions=[dict(file="a", level="error")] * 2 + [dict(file="b", level="warning")],
                      impact={"at_risk_share": 1})
        exposure(result, data, {"a": "app/page.tsx"})
        self.assertEqual(result["impact"]["regressed_share"], .375)
        self.assertEqual(result["impact"]["regressed_returned_share"], .3)
        with self.assertRaises(ValueError):
            exposure(result, data, {"a": "../secret"})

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

    def test_catalog(self):
        from scripts.shop_demo import run
        result = run()
        self.assertEqual(result["pages"], 100)
        codes = [f["code"] for f in result["before_fix"]]
        self.assertEqual(codes.count("orphan_page"), 3)
        self.assertEqual(codes.count("noindex"), 1)
        self.assertEqual(result["matched_click_share"], .30)
        self.assertEqual(result["after_fix"], [])

    def test_url_identity(self):
        from gsc_verify import normalize_url
        self.assertEqual(normalize_url(BASE+"ürün.html"), BASE+"%C3%BCr%C3%BCn.html")
        self.assertNotEqual(normalize_url(BASE+"a%2fb"), BASE+"a/b")
        self.build(index='<a href="/a">a</a>')
        old = scan(self.root, BASE, graph={})
        self.build(index='<a href="/b">b</a>')
        result = compare(old, scan(self.root, BASE, graph={}))
        self.assertEqual(result["regressions"][0]["target"], BASE+"b")

    def test_balance(self):
        from gsc_verify import apply_policy, sarif
        old = self.build(index="<title>x</title>")
        new = self.build(index='<body>\n<link rel=canonical href="/">\n<meta name=robots content=noindex>')
        data = compare(old, new)
        apply_policy(data, new, "balanced", {})
        self.assertIn("canonical_outside_head", [i["code"] for i in data["regressions"]])
        item = next(x for x in sarif(data)["runs"][0]["results"] if x["ruleId"] == "noindex")
        self.assertEqual(item["locations"][0]["physicalLocation"]["region"]["startLine"], 3)
        self.assertIn(BASE, item["message"]["text"])
        for day, count in [("2099-01-01", 1), ("2000-01-01", 2)]:
            data = {"regressions":[{"code":"noindex","file":p} for p in ("a.html","b.html")]+[{"code":"long_title"}]}
            apply_policy(data, {}, "balanced", {"exceptions":[dict(code="noindex",path="a.html",owner="a",reason="draft",expires=day)]})
            self.assertEqual(data["blocking"], count)

    def test_cycle(self):
        self.build(index="Home", a='<a href="/b.html">', b='<a href="/a.html">')
        self.assertIn("unreachable_page", scan(self.root, BASE, graph={})["a.html"])

    def test_catalog_matrix(self):
        import gsc_deployment as d
        from types import SimpleNamespace
        path = self.root / "events.json"
        args = SimpleNamespace(before=self.root, after=self.root, deployment=path, redirects=None, headers=None)
        pages = self.build(**{slug:"ok" for slug in ("a","b","c","d","e")})
        for name in pages:
            url = "/" + name
            for row, code in [
                ({"status":200},None), ({"robots":"index,follow"},None),
                ({"status":404},"http_error"), ({"status":500},"http_error"),
                ({"robots":"Googlebot: NOINDEX"},"header_noindex"),
                ({"robots":"none"},"header_noindex"),
                ({"status":301,"location":url},"redirect_loop"),
                ({"status":308,"location":"/gone"},"redirect_bad_target"),
                ({"status":302,"location":"/gone"},"temporary_redirect"),
                ({"html":"<meta name=robots content=noindex>"},"render_noindex")]:
                with self.subTest(name=name,row=row):
                    path.write_text(json.dumps({url:row}))
                    result = {"regressions":[]}
                    d.check(args,result,pages,pages)
                    codes = {r["code"] for r in result["regressions"]}
                    if code:
                        self.assertIn(code,codes)
                    else:
                        self.assertFalse(codes)

    def test_artifacts(self):
        import gsc_deployment as d
        from types import SimpleNamespace
        old = self.build(old="old")
        (self.root/"old.html").unlink()
        new = self.build(index="new")
        path = self.root/"evidence.json"
        args = SimpleNamespace(before=self.root, after=self.root, deployment=path, redirects=None, headers=None)
        for target, expected in [("/", []), ("/lost", ["removed_page","redirect_bad_target"])]:
            path.write_text(json.dumps({"/old.html":{"status":301,"location":target},"/":{"status":200}}))
            result = compare(old,new)
            d.check(args,result,old,new)
            self.assertEqual([x["code"] for x in result["regressions"] if x.get("file")=="old.html"], expected)
        path.write_text(json.dumps({"/":{"html":"<meta name=robots content=noindex>"}}))
        saved = path.read_text()
        path.write_text(json.dumps({"/old.html":{"status":301,"location":"/"}}))
        result = compare(old,new)
        d.check(args,result,old,new)
        self.assertTrue({"removed_page","redirect_unverified"} <= {r["code"] for r in result["regressions"]})
        path.write_text(saved)
        args.redirects = self.root/"_redirects"
        args.redirects.write_text("/a /b 301\n/b /a 301")
        result = compare(new,new)
        d.check(args,result,new,new)
        self.assertTrue({"redirect_loop","render_noindex"} <= {x["code"] for x in result["regressions"]})
        pages = self.build(index='<script type="application/ld+json">{"@type":"Product","offers":{}}</script>')
        self.assertIn("product_image_missing", pages["index.html"])
        self.assertIn("product_price_missing", pages["index.html"])

    def test_missing_status_and_route_separators(self):
        import gsc_deployment as d
        from types import SimpleNamespace
        pages = self.build(index="new")
        path = self.root / "evidence.json"
        args = SimpleNamespace(before=self.root, after=self.root, deployment=path, redirects=None, headers=None)
        path.write_text(json.dumps({"/": {"status": None}}))
        result = compare(pages, pages)
        d.check(args, result, pages, pages)
        self.assertEqual(result["evidence"]["status_observed"], 0)
        for route in ("/bad\\path", "/bad\tpath"):
            path.write_text(json.dumps({route: {"status": 200}}))
            with self.assertRaises(ValueError):
                d.check(args, compare(pages, pages), pages, pages)
