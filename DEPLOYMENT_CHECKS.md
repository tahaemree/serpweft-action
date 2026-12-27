# Offline deployment checks

`gsc_deployment.py` evaluates locally captured deployment artifacts supplied to `serpweft-verify` (and `serpweft-ops review`). It never navigates to URLs, executes JavaScript, or fetches remote files.

## Usage

```sh
serpweft-verify \
  --before old \
  --after new \
  --base https://example.org/ \
  --deployment evidence.json \
  --redirects _redirects \
  --headers _headers
```

All three artifact flags are optional. Each file must be a regular local UTF-8 file (not a symlink) up to 50,000,000 bytes.

### `evidence.json`

Maps exact URL paths (starting with `/`, never `//`) to objects using any subset of:

- `status`: integer HTTP status code from `100` to `599` (or `null` when unknown).
- `location`: local redirect target path starting with `/` (never `//`).
- `robots`: `X-Robots-Tag` header string (multiple headers may be separated by newlines).
- `html`: sanitized rendered DOM string, or `null` when capture failed.

```json
{
  "/old.html": { "status": 301, "location": "/new.html" },
  "/new.html": {
    "status": 200,
    "robots": "bingbot: noindex\nindex, follow",
    "html": "<html><head><title>New</title><link rel=\"canonical\" href=\"https://example.org/new.html\"></head><body><h1>New</h1></body></html>"
  }
}
```

Do not include cookies, credentials, query strings, or private HTML in deployment artifacts.

## `robots.txt` evaluation

`robots.txt` is read from `--before` and `--after` when present. Evaluation targets Google Search (`googlebot`):

- **Group specificity**: If any group targeting `googlebot` (case-insensitive exact token) contains an `Allow` or `Disallow` line (including an empty `Disallow:`), `*` groups are ignored. Other bot tokens such as `googlebot-image`, `googlebot-news`, and `bingbot` are ignored unless they share a group with `googlebot` or `*`.
- **Repeated groups**: Multiple groups matching the same active token (`googlebot`, or `*` when no `googlebot` group exists) are merged.
- **Consecutive `User-agent` lines**: Grouped together per RFC 9309; lines such as `Sitemap:` or comments do not split the user-agent list.
- **Precedence**: Matching uses the longest normalized pattern length (UTF-8 percent-encoded length, including `*` and `$`). When an `Allow` and a `Disallow` rule match with equal length, `Allow` wins. Note that `Disallow: /*` (length 2) beats `Allow: /` (length 1).
- **Wildcards and end anchors**: `*` matches zero or more characters in linear time; a trailing `$` matches the end of the path. Non-ASCII characters are percent-encoded, hex escapes are uppercased, and unreserved escapes are normalized without decoding `%2F`, `%2A`, or `%24`.
- **Regression comparison**:
  - `robots_global_block` is emitted when `--after` introduces a blanket disallow (`/`, `/*`, `/**`, or `*`) not offset by an equal-or-longer blanket allow and `--before` did not have one.
  - `robots_disallowed` is emitted per route in `--after` when the route is newly blocked compared to `--before`. When a brand-new pure global block has no `Allow` rules, only `robots_global_block` is emitted to avoid per-route duplication.

## `_headers` and `X-Robots-Tag`

`_headers` lines beginning with `/` (and not `//`) start a path glob matched with `fnmatchcase` against routes in the candidate build. Indented or unindented header lines matching valid HTTP token syntax (`Name: value`) are accepted:

- Unrelated headers (for example `X-Frame-Options`, `X-Content-Type-Options`, `Cache-Control`, `Content-Security-Policy`, `Link`) are ignored instead of failing validation.
- Malformed lines (missing `:`, invalid header names, or headers before a path rule) raise `ValueError` (exit 2).
- Repeated `X-Robots-Tag` rules for the same route are preserved and joined with newlines (`\n`) rather than overwriting earlier rules. Values already present in `evidence.json` are preserved alongside `_headers` rules.

`X-Robots-Tag` checks apply to Googlebot:

- Unscoped rules, `*:`, and `googlebot:` (case-insensitive) apply to Googlebot; all other bot scopes (such as `bingbot:`, `googlebot-news:`, `googlebot-image:`) are ignored.
- Bot scope persists across commas on a single header line and resets on each newline.
- Value directives (`unavailable_after`, `max-snippet`, `max-image-preview`, `max-video-preview`) are not mistaken for bot names.
- Unlike `robots.txt`, both unscoped and `googlebot`-scoped `X-Robots-Tag` rules apply cumulatively and the most restrictive directive wins (`noindex` or `none` triggers `header_noindex` even if another line says `index` or `follow`).
- Tokens are matched as whole whitespace-delimited directives so values such as `noimageindex` or `noindex-test` do not trigger false positives.

## Render completeness

Only routes in the candidate build with a non-empty, parseable `html` capture count toward `result["evidence"]["render_observed"]`. A capture is treated as incomplete (not counted in `render_observed`, and reported with `render_incomplete`) when:

- `html` is `null`.
- `html` is empty or whitespace-only.
- `html` contains only comments (including an unclosed `<!--`), `<!DOCTYPE>`, or bare `<html>`, `<head>`, and `<body>` wrapper tags with no text or other elements.
- `inspect_markup` fails with `ValueError`, `TypeError`, `AssertionError`, or `RecursionError`.

When `render_observed < routes`, `gsc_ops.evidence()` automatically reports `"render_observed"` under `incomplete`. Valid short fragments such as `<title>New</title>` or `<meta name=robots content=noindex>` remain accepted. Non-string, non-null `html` values still fail validation.

## Redirect target checks

For single-hop `301` or `308` redirects, `removed_page` is cleared only when the final destination:

- exists in the candidate build routes and has HTTP status `200`,
- has no static `noindex`, `canonical_differs`, or `multiple_canonicals`,
- has no Googlebot-applicable `X-Robots-Tag` `noindex` or `none`,
- if `html` is supplied for the destination: parsed cleanly (otherwise `redirect_unverified` is emitted and `removed_page` is retained), has no rendered `noindex`, `canonical_differs`, `multiple_canonicals`, or `canonical_outside_head`, and did not drop a canonical that was declared in the static HTML.

If the destination fails any of these checks, `redirect_bad_target` (or `redirect_unverified` when status is missing or target capture is incomplete) is emitted and `removed_page` is retained. Redirect targets with a known non-`200` status are flagged `redirect_bad_target` even when their `html` capture is empty.

## Finding codes

| Code | Meaning |
| --- | --- |
| `robots_global_block` | New blanket `robots.txt` disallow applying to Googlebot |
| `robots_disallowed` | Candidate route newly disallowed by `robots.txt` for Googlebot |
| `http_error` | Observed HTTP status is `>= 400` |
| `header_noindex` | Googlebot-applicable `X-Robots-Tag` contains `noindex` or `none` |
| `render_incomplete` | Candidate route `html` capture is empty, null, bare shell, or unparseable |
| `render_resolved_canonical_mismatch` | Rendered canonical differs from static HTML |
| `render_robots_mismatch` | Rendered meta robots entries differ from static HTML |
| `render_noindex` | Rendered DOM introduces `noindex` or `none` |
| `render_invalid_json_ld` | Rendered DOM introduces invalid JSON-LD |
| `render_canonical_differs` | Rendered DOM introduces a non-self canonical |
| `redirect_loop` | Redirect chain loops |
| `redirect_limit` | Redirect chain exceeds 20 hops |
| `redirect_chain` | Redirect takes more than one hop |
| `temporary_redirect` | Redirect uses `302` or `307` |
| `redirect_unverified` | Redirect target is missing `status`, or target `html` capture was incomplete |
| `redirect_bad_target` | Redirect target is missing, non-`200`, blocked by headers, or has bad static/rendered indexing or canonical signals |

## Limitations

- All checks are offline and cover only supplied artifacts; missing status or render entries never prove success.
- `robots.txt` checks evaluate only exact `googlebot` and `*` user-agent tokens. Sub-crawlers (`googlebot-image`, `googlebot-news`), versioned user-agent strings, `Crawl-delay`, `Sitemap`, and query-string rules tested against path-only static routes are not evaluated as route blocks.
- `robots_global_block` checks blanket patterns (`/`, `/*`, `/**`, `*`); a file blocking most of a site with an `Allow` exception (such as `Disallow: /` with `Allow: /public/`) emits `robots_global_block` alongside per-route `robots_disallowed` only for blocked routes.
- `_headers` uses `fnmatchcase` glob matching on candidate HTML routes only. Provider-specific features such as Cloudflare `!` header-detach syntax, Netlify conditions, and `:splat`/`:placeholder` path rewriting are not simulated.
- `rows()` strips `#` comments on `_headers` and `_redirects` lines, so literal `#` characters in header values are truncated at `#`.
- `unavailable_after` dates in `X-Robots-Tag` are not compared against the current clock.
- Render completeness checks cannot execute JavaScript or judge semantic blankness for non-empty SPA shells (for example `<div id="root"></div>` or `<script>` tags).
- `status_observed` counts key presence in `evidence.json` (including `null` values), while `render_observed` counts only non-empty, parseable captures for candidate routes.
- Redirect checks evaluate `robots.txt` separately from `removed_page` retention; pre-existing `robots.txt` blocks on redirect destinations are not treated as `redirect_bad_target`.
