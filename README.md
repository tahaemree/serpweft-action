# SerpWeft SEO Review

Catch accidental noindex directives, lost pages, canonical changes and structured data regressions before deployment. Compares two **already built** static HTML directories offline. Python 3.11+ and bash on Linux. No pip install, tokens or Search Console account.

## Quick start

Add this step after building the baseline and candidate in the same job. Use `permissions: contents: read` for checkout. Pin a reviewed commit SHA in production.

```yaml
- uses: tahaemree/serpweft-action@v1.0.0
  id: seo
  with:
    before: baseline/dist
    after: candidate/dist
    base: https://example.org/
    fail-on-regression: 'false'
```

Start in reporting mode. Remove the last line to block on any regression. Missing or invalid builds always fail. A change may be intentional, so inspect the report before updating the baseline. This does not execute JavaScript or check live Google rankings.

| Optional input | Meaning |
| --- | --- |
| `url-style` | `file` (default), `strip-html` or `directory` |
| `sitemap` | Candidate local XML urlset for the same base |
| `weights` | Local JSON mapping relative HTML filenames to nonnegative weights, e.g. `{"index.html": 10}` |
| `max-affected` | Additional limit on pages with changed SEO signals, including improvements. Does not suppress other findings. |

The job summary contains counts only. Read `steps.seo.outputs.regressions` and `affected-pages` or use the absolute paths `report` (JSON) and `sarif` (SARIF 2.1.0 with candidate-relative paths) in a later step with `if: always()`. Invalid input may leave outputs unset. No report is uploaded automatically.

## Türkçe

Aynı işte eski ve yeni HTML çıktısını oluşturup örnekteki klasörleri ve site adresini değiştirin. İlk denemede bulgular özete yazılır. Hata durumunda birleştirmeyi engellemek için `fail-on-regression` satırını kaldırıp bu işi zorunlu kılın. Gizli verileri raporlara eklemeyin.

## Maintenance

The parser and comparison logic are adapted from [SerpWeft v3.1.0](https://github.com/tahaemree/serpweft/tree/v3.1.0) under the included MIT license. Review engine changes against the upstream comparison tests. CI exercises clean, blocked, advisory and invalid builds. Release tested main commits with immutable semantic version tags. See [security guidance](SECURITY.md).
