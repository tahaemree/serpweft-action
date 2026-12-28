# SerpWeft SEO Review

Catch accidental noindex directives, lost pages, canonical changes and structured data regressions before deployment. Compares two **already built** static HTML directories offline. Python 3.11+ and bash on Linux. No pip install, tokens or Search Console account.

## Quick start

Add this step after building the baseline and candidate in the same job. Use `permissions: contents: read` for checkout. Pin a reviewed commit SHA in production.

```yaml
- uses: tahaemree/serpweft-action@v2.4.0
  id: seo
  with:
    before: baseline/dist
    after: candidate/dist
    base: https://example.org/
    fail-on-regression: 'false'
```

Start in reporting mode. Remove the last line to block on error-level regressions. Missing or invalid builds always fail. A change may be intentional, so inspect the report before updating the baseline. This does not execute JavaScript or check live Google rankings.

| Optional input | Meaning |
| --- | --- |
| `url-style` | `file` (default), `strip-html` or `directory` |
| `sitemap` | Candidate local XML urlset for the same base |
| `weights` | Local JSON mapping relative HTML filenames to nonnegative weights, e.g. `{"index.html": 10}` |
| `max-affected` | Additional limit on pages with changed SEO signals, including improvements. Does not suppress other findings. |

The job summary contains counts and optional aggregate traffic share. Read `steps.seo.outputs.regressions` and `affected-pages` or use the absolute paths `report` (JSON) and `sarif` (SARIF 2.1.0 with workspace-relative paths for builds inside the checkout) in a later step with `if: always()`. Invalid input may leave outputs unset. No report is uploaded automatically.

## Türkçe

Aynı işte eski ve yeni HTML çıktısını oluşturup örnekteki klasörleri ve site adresini değiştirin. İlk denemede bulgular özete yazılır. Hata durumunda birleştirmeyi engellemek için `fail-on-regression` satırını kaldırıp bu işi zorunlu kılın. Gizli verileri raporlara eklemeyin.

## Maintenance

The parser and comparison logic are adapted from [SerpWeft v3.5.0](https://github.com/tahaemree/serpweft/tree/v3.5.0) under the included MIT license. Review engine changes against the upstream comparison tests. CI exercises clean, blocked, advisory and invalid builds. Release tested main commits with immutable semantic version tags. See [security guidance](SECURITY.md).

## Advanced review

Use `check-links: 'true'` only on complete sites. Use `exclude` for newline-separated file globs. Set `max-risk-share` between 0 and 1 with `weights` to limit changes by matched traffic. `at-risk-share` is empty without weights. `format` selects the `artifact` output (json or sarif). The original two paths remain available. Sitemaps may be flat indexes of local sibling XML files. Long titles, heading order and language checks are heuristics. SARIF locations identify pages, not exact markup lines.

On trusted main builds you can explicitly upload `steps.seo.outputs.sarif` via github/codeql-action/upload-sarif with security-events write permission. Never give that permission to arbitrary build scripts. Our smoke test uploads a clean synthetic report only.

Tam site çıktılarında `check-links` kullanın. Trafik payı yalnızca ağırlığı eşleşen dosyaları kapsar. Dosya isimlerini ve trafik verilerini paylaşmadan önce raporu kontrol edin.

## Version 2

Review with the same engine as SerpWeft 4.3. Choose `profile: balanced` for advisory hints, keep strict for compatibility. Set `policy` and `sources` to trusted JSON paths. Optional `deployment`, `headers` and `redirects` are local artifacts. Use `sitemap-coverage: 'true'` with a sitemap. Only error-level findings block a build. New reachability and deployment checks can flag previously passing snapshots. Keep private weights and artifacts out of untrusted workflows.

See the [engine guide](https://github.com/tahaemree/serpweft/blob/v4.3.0/README.md) for input formats. Run `python -S -m unittest test_offline` or `python scripts/shop_demo.py` locally.

### Redirect evidence in 2.0.1

Require an observed HTTP 200 before accepting a permanent redirect. Missing status retains the removed page and adds redirect_unverified. Supply same-origin paths for locations. Includes 50 synthetic deployment cases.

### Recommended policy

Use `profile: balanced` for advisory title, description length and heading-order findings. Keep strict for compatibility. To grant a temporary exception, set `policy: .github/seo-policy.json` and protect that file with code review.

```json
{"rules":{"long_title":"warn"},"exceptions":[{"code":"noindex","path":"preview/*.html","owner":"web","reason":"Private preview section","expires":"2026-01-31"}]}
```

The example has expired. Supply the real expiry date. All paths are local runner paths. Keep private weights out of fork PRs. For reproducible installs replace the example tag with the release commit SHA.

### Pull request summaries

Review the [summary guide](PR_GUIDE.md) and [deployment checks](DEPLOYMENT_CHECKS.md). Summaries now group blockers and warnings, hide paths by default and report incomplete evidence. Set `show-details: 'true'` only in trusted private workflows. This release also updates Googlebot rules, repeated headers, Unicode links, destination rendering and Product offer comparisons. Try `python -S scripts/pr_demo.py` locally.

### Capture compatibility

As of v2.1.1, `status: null` in deployment JSON is unobserved, never a successful response. Report status coverage separately from DOM coverage. Use URL paths with forward slashes only. See [SerpWeft browser capture](https://github.com/tahaemree/serpweft/blob/v6.0.0/CAPTURE.md).

### Capture checks in v2.2

Pair `deployment` with `device: mobile` or `device: desktop` to label rendered losses. Compare headers, refresh, indexing deadlines, titles, headings, language links, product offers and internal destinations with the static build. Balanced mode advises on navigation changes. Supply separate reports per device. Build evidence remains offline. Never restore untrusted parser caches in CI.

## 2.3 verification

Retain page numbers and language tags when checking rendered links. Use SERPWEFT_QUERY_KEYS=category,color only for public slugs. The verifier also flags misplaced metadata, scoped expiration dates and changed rendered titles or headings.

## 2.4 review

Read content_advice in the JSON report for topic and intent drift. Generic anchors, resource blocking and uncrawlable links are warnings in balanced mode. Canonical conflicts now distinguish HTTP-only declarations. Keep the content-verified default for CI.
