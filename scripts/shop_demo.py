"""Run a synthetic catalog regression and its repair without Google or network access."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gsc_verify import compare, impact, scan


def run():
    base = "https://example.org/"
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        weights = {"1.html": 300, "50.html": 700}

        def build(broken):
            links = []
            for i in range(1, 100):
                if not broken or i > 3:
                    links.append(f'<a href="{i}.html">Product {i}</a>')
                html = f'<title>Product {i}</title><h1>Product {i}</h1>'
                if broken and i == 1:
                    html += '<meta name="robots" content="noindex">'
                (root / f"{i}.html").write_text(html, encoding="utf8")
            (root / "index.html").write_text("".join(links), encoding="utf8")
            return scan(root, base, graph={})

        baseline = build(False)
        candidate = build(True)
        repaired = build(False)
        return {
            "pages": len(baseline),
            "before_fix": compare(baseline, candidate)["regressions"],
            "matched_click_share": impact(baseline, candidate, weights)["at_risk_share"],
            "after_fix": compare(baseline, repaired)["regressions"],
        }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
