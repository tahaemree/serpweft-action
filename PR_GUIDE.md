# Safe Pull Request Summary Guide

`review.py` (the composite GitHub Action entrypoint in `action.yml`) writes a bounded, escaped Markdown summary to `$GITHUB_STEP_SUMMARY` while preserving all existing `GITHUB_OUTPUT` values, JSON reports, and SARIF output.

## What the summary shows

By default (`show-details: 'false'`), the step summary displays:

- **Status verdict** (`Pass`, `Pass with warnings`, `Fail`, or `Advisory mode (would fail)` when `fail-on-regression: 'false'`).
- **Blocking errors vs. advisory warnings** and the integer count of suppressed findings (without listing suppressed rule codes, files, URLs, or targets).
- **Top grouped findings** (errors first, then warnings; sorted by count; up to 10 groups) with a concise next step for each signal.
- **Evidence coverage** showing compared snapshot counts, affected pages, existing duplicate groups, improvements, optional HTTP status and rendered DOM observation coverage, and optional traffic shares (percentages only).
- **Next steps** tailored to whether blocking errors, warnings, or suppressed findings are present.

When `show-details: 'true'` (`SHOW_DETAILS=true`) is explicitly enabled in a trusted environment, the summary additionally includes:

- **Suppressed findings** grouped by signal code and count (up to 10 groups).
- **URL and source hints (opt-in)** for up to 10 active findings, sorted errors first. If present in the report, sanitized `focus` metadata is included. When no active findings carry hints, up to 10 sanitized changed-file hints are listed.

## Safe workflow example

Use `pull_request` with least-privilege permissions, pin the Action to a reviewed full commit SHA in production, and keep `show-details: 'false'` and private traffic weights out of untrusted pull requests.

```yaml
name: SEO review

on:
  pull_request:

permissions:
  contents: read

jobs:
  seo-review:
    runs-on: ubuntu-latest
    steps:
      - name: Check out candidate
        uses: actions/checkout@<reviewed-commit-sha>

      # Build baseline and candidate into build-main/ and build-pr/ using your own
      # trusted build steps before running SerpWeft. Never execute untrusted scripts
      # with secrets or private traffic weights.

      - name: Compare SEO snapshots
        id: seo
        uses: tahaemree/serpweft@<reviewed-commit-sha>
        with:
          base: https://example.org/
          before: build-main
          after: build-pr
          profile: balanced
          check-links: 'true'
          fail-on-regression: 'false' # Start in advisory mode; switch to 'true' when ready.
          show-details: 'false'       # Keep default false on public or untrusted PRs.
          format: sarif
```

Only attach optional private inputs (`weights`, `policy`, `sources`, `deployment`, `redirects`, `headers`, `sitemap`) in trusted jobs where the runner and artifacts are restricted appropriately.

## Relevant Action inputs and outputs

Summary-related inputs in `action.yml`:

| Input | Default | Purpose |
|---|---|---|
| `show-details` | `'false'` | Maps to `SHOW_DETAILS`. When `'true'`, adds suppressed rule counts and sanitized URL/source hints to the step summary. Invalid values fail the step. |
| `fail-on-regression` | `'true'` | Controls whether blocking errors exit non-zero. Advisory warnings never fail the step. |
| `profile` | `'strict'` | `'strict'` blocks every active finding; `'balanced'` treats `long_title`, `long_description`, and `heading_level_skipped` as advisory warnings. |
| `policy` | `''` | Optional trusted policy JSON with rule overrides (`error`, `warn`, `off`) and dated exceptions. |
| `weights` | `''` | Optional private JSON for matched-traffic share percentages. Raw counts and weights are never printed. |
| `sources` | `''` | Optional JSON mapping build HTML paths to repository paths (shown in summary only when `show-details: 'true'`). |
| `deployment` | `''` | Optional local HTTP/render evidence JSON for the Evidence coverage table. |
| `redirects` | `''` | Optional local redirects file. |
| `headers` | `''` | Optional local `X-Robots-Tag` headers file. |
| `sitemap` | `''` | Optional local UTF-8 urlset or flat sitemap index. |
| `sitemap-coverage` | `'false'` | Check that indexable candidate pages appear in the supplied sitemap. |
| `check-links` | `'false'` | Check internal links and reachability on complete snapshots. |
| `format` | `'json'` | Preferred `artifact` output format (`json` or `sarif`). |

Preserved Action outputs (unchanged):

- `artifact` — Path to the selected report (`review.json` or `review.sarif`).
- `at-risk-share` — Changed fraction of matched traffic weights, or empty without weights.
- `regressions` — Number of active regression findings.
- `affected-pages` — Number of pages with changed SEO signals.
- `report` — Absolute path to `review.json` on the runner.
- `sarif` — Absolute path to `review.sarif` on the runner.

## Privacy and escaping guarantees

- **No raw traffic counts or weights:** `matched_clicks`, `regressed_clicks`, `unmatched_clicks`, `returned_clicks`, and raw weight values are never rendered—even when `show-details: 'true'`. Only bounded percentage shares (`[0, 1]`) are shown when supplied.
- **Opt-in sensitive hints:** Suppressed rule codes and all file, source, URL, target, sample, and focus hints are omitted unless `SHOW_DETAILS=true`. The default summary reports only the integer suppressed count.
- **Escaping hostile input:** Report strings are converted to single-line text, stripped of ASCII control characters and Unicode bidi/zero-width characters, truncated, HTML-escaped (`&`, `<`, `>`, `"`, `'`), Markdown-escaped (`` \ ` | [ ] ( ) * _ ~ # ! ``), and neutralized against GitHub Actions workflow command markers (`::`, `##[`) and GFM autolinks (`://`, `www.`).
- **URL sanitization (opt-in only):** URL and target hints strip userinfo, query strings, and fragments. Only `http`, `https`, and single-slash root-relative paths (not `//`) are accepted; other schemes (such as `javascript:` or `data:`) are replaced with `[unsupported URL omitted]`. Clean URLs and paths are rendered inside inline code spans rather than clickable links.
- **Bounded output:** At most 10 finding groups, 10 suppressed groups, and 10 hint rows are shown by default, keeping the summary well within GitHub's step summary size limit.

## Offline demo

Run the stdlib-only before/after demo without any network access or credentials:

```sh
python -S scripts/pr_demo.py
```

Optional flags:

- `python -S scripts/pr_demo.py --show-details` — Render the demo with opt-in suppressed counts and sanitized URL/source hints.
- `python -S scripts/pr_demo.py --json` — Print both real verifier reports and rendered summaries as JSON.

## Limitations

- **Snapshot scope:** Static HTML comparisons cannot verify live HTTP status codes, headers, redirects, rendered DOM output, or sitemaps unless those optional local artifacts are supplied. Unobserved routes never prove HTTP success.
- **Shares are not forecasts:** Matched-traffic and returned-traffic shares reflect observed ratios in the supplied weight map, not predicted traffic losses or causal impact.
- **No direct PR comments:** The Action writes to `$GITHUB_STEP_SUMMARY` so it requires no `pull-requests: write` permission.
- **Log visibility:** Enabling `show-details: 'true'` writes suppressed signal codes and sanitized file/source/URL/target hints into workflow run summaries, which are visible to anyone who can read those run logs.
- **Untrusted data:** Escaping keeps report text inert in GitHub Flavored Markdown and neutralizes workflow command markers, but downstream consumers of `review.json`, `review.sarif`, and any summary output must still treat report strings as untrusted data.
- **Pinned commits:** Replace `<reviewed-commit-sha>` in the workflow example above with a verified full commit SHA before using it in CI; this guide intentionally omits fabricated SHAs.
