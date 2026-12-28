import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
from gsc_verify import scan, compare
from gsc_deployment import check


def check_page(raw, dom, headers="", robots=""):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root/"index.html").write_text(raw)
        (root/"robots.txt").write_text(robots)
        pages=scan(root,"https://example.org/")
        args=SimpleNamespace(before=root,after=root,deployment=root/"d.json",headers=root/"_headers",redirects=None)
        args.headers.write_text(headers)
        args.deployment.write_text(json.dumps({"/":{"status":200,"html":dom}}))
        changes=compare(pages,pages)
        check(args,changes,pages,pages)
        return {i["code"] for i in changes["regressions"]}


class Capture(unittest.TestCase):
    def test_headers(self):
        page='<title>Example</title>'
        self.assertNotIn("header_canonical_conflict",check_page(page,page,'/\n Link: </else>; rel="canonical"'))
        self.assertNotIn("header_canonical_conflict",check_page(page,page,'/\n Link: </>; rel=canonical'))
        html = '<link rel="canonical" href="/">'
        self.assertIn("header_canonical_conflict",check_page(html,html,'/\n Link: </else>; rel="nofollow canonical"'))
        self.assertIn("robots_blocks_noindex",check_page(page,page,'/\n X-Robots-Tag: noindex','User-agent: *\nDisallow: /'))

class Render(unittest.TestCase):
    def test_losses(self):
        raw = """<head><title>Sale</title><link rel="alternate" hreflang="fr" href="/fr"></head>
        <h1>Sale</h1><a href="/buy">Buy</a>
        <script type="application/ld+json">{"@type":"Product","offers":{"price":12}}</script>"""
        self.assertFalse(check_page(raw,raw))
        found=check_page(raw,'<p>Loading</p>')
        for key in ('product','offer','title','h1','link','hreflang'):
            self.assertIn("render_"+key+"_loss",found)

    def test_double(self):
        self.assertIn("render_multiple_canonicals",check_page('<p>Hello</p>', '<link rel=canonical href="/"><link rel=canonical href="/">'))

class Cached(unittest.TestCase):
    def test_changed_and_removed(self):
        from gsc_verify import ParseCache
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/"cache.json"
            f=root/"index.html"
            f.write_text('<title>A</title><meta name=robots content=index><a href="/b.html">B</a>')
            for text in ("<title>A</title>","<title>B</title>",None):
                b=root/"b.html"
                if text:
                    b.write_text(text)
                else:
                    b.unlink()
                cache=ParseCache(path)
                self.assertEqual(scan(root,"https://example.org/",cache=cache,graph={}),scan(root,"https://example.org/",graph={}))
                cache.save()
                self.assertEqual(len(ParseCache(path)),1+int(bool(text)))

class Discovery(unittest.TestCase):
    def test_graph(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"index.html").write_text('<a rel=nofollow href="p.html?a=secret">P</a><link rel=alternate hreflang=de href="/de">')
            (root/"p.html").write_text("<p>Item</p>")
            graph={}
            base="https://example.org/"
            self.assertIn("hreflang_missing",scan(root,base)["index.html"])
            pages=scan(root,base,graph=graph)
            self.assertIn("nofollow_only",pages["p.html"])
            self.assertNotIn("secret",str(graph))
