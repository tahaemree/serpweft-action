# SerpWeft Stage 503 Validation Reference

Offline verification for static HTML builds using Python 3.11+ standard library only (`gsc_page.py`, `gsc_verify.py`). No URLs are fetched and no external dependencies are required.

## URL Normalization (Canonical, Hreflang, Links, Sitemaps)

`gsc_page.normalize_url(url)` is the single shared normalizer imported and re-exported by `gsc_verify.py`. It applies consistently to `page_url`, resolved `<link rel="canonical">`, `<link rel="alternate" hreflang="...">`, extracted internal links, scanned route URLs, sitemap `<loc>` entries, `focus` lookup, and `--entrypoint` values.

Behavior:

- Lowercases URL scheme and hostname; encodes non-ASCII `http`/`https` hostnames with NFC + IDNA (`xn--...`); preserves IPv6 brackets.
- Strips default ports (`:80` for `http`, `:443` for `https`).
- Normalizes Unicode path, query, and fragment text to NFC and UTF-8 uppercase percent-encoding (`%XX`).
- Decodes contiguous valid UTF-8 percent-encoded byte sequences (`>= 0x80`), applies NFC (including across adjacent unreserved ASCII characters, e.g., `cafe%cc%81` -> `caf%C3%A9`), and re-encodes as uppercase `%XX`. Invalid UTF-8 byte sequences are left as uppercase `%XX`.
- Decodes RFC 3986 unreserved percent-escapes (`A-Z`, `a-z`, `0-9`, `.`, `_`, `~`, `-`).
- Uppercases hex digits of reserved and non-unreserved escapes (`%2f` -> `%2F`, `%3f` -> `%3F`, `%23` -> `%23`, `%26` -> `%26`, `%3d` -> `%3D`, `%2b` -> `%2B`, `%25` -> `%25`, `%20` -> `%20`) without decoding them.
- Keeps literal reserved delimiters (such as `/` and `=`) as NFC boundaries so characters like `=\u0338` do not compose into non-ASCII symbols.

Limitations:

- Empty `http`/`https` path (`https://example.com`) is not rewritten to `/`.
- Dot segments in absolute URLs and query parameter ordering are not rewritten.
- Percent-encoded `+` (`%2B`) and literal `+` remain distinct.
- Only Python's stdlib `idna` codec (IDNA 2003) is used for non-ASCII hostnames.
- `hreflang` language tag validation remains syntactic (`x-default` or BCP-47-like pattern) and does not verify IANA registry membership.

## Source Path Validation (`--sources` and SARIF)

Both `gsc_verify.exposure()` and `gsc_verify.sarif()` call `_validate_source_path()` before mapping or emitting `artifactLocation.uri`.

Rejected inputs raise `ValueError("Invalid source path")`:

- Non-string, empty string, or leading/trailing whitespace.
- Any backslash (`\`), including single backslashes (`src\index.html`, `\etc\passwd`) and UNC paths (`\\server\share`).
- Any colon (`:`), blocking drive letters (`C:/file`), URI schemes (`file:path`), and alternate data streams.
- Non-printable characters (control characters, NUL, newlines, tabs).
- Empty, `.`, or `..` path segments (blocking leading `/`, trailing `/`, `//`, `./`, `/./`, `../`, `/../`).
- Percent-encoded slashes/backslashes (`%2f`, `%5c`, case-insensitive) or paths whose `unquote()` output introduces `\`, `:`, non-printable characters, or empty/`.`/`..` segments.

`sarif()` validates `issue["source"]` whenever `"source"` is present, and validates `prefix + file` when `"source"` is absent and `"file"` is set. Valid POSIX-relative paths (including Unicode filenames, spaces inside segments, and brackets such as `src/pages/[slug].html`) are percent-encoded with `urllib.parse.quote`.

Limitations:

- Validation is lexical only; it does not check whether mapped source files exist on disk.
- Only single-level `unquote()` is inspected for encoded traversal/separators.
- Double-encoded forms such as `%252e%252e` are emitted literally as `%25252e%25252e` by `quote()`.

## Product Structured Data (Merchant vs. Product Snippets)

`inspect_markup(..., full_metadata=True)` classifies every JSON-LD `Product` entity and reports:

```json
"products": {
  "total": 2,
  "merchant": 1,
  "snippet_only": 1
}
```

Classification rules:

- **Merchant (`merchant`)**: `Product` with at least one valid offer in `offers` (a `dict` with a non-empty, non-boolean value for `price`, `lowPrice`, `priceSpecification`, or `@id`). Any invalid offer entry still emits `product_price_missing`.
- **Product snippet only (`snippet_only`)**: `Product` without a valid offer, but with a valid `review` (`@id`, `reviewRating` with `ratingValue`/`@id`, or both `author` and `reviewBody`) or valid `aggregateRating` (`@id`, or `ratingValue` plus `reviewCount`/`ratingCount`). Valid `review` or `aggregateRating` product snippets do **not** emit `product_offers_missing` or `product_price_missing` when `offers` is omitted or `[]`.
- **Missing offers and snippet fields**: `Product` with no `offers` (absent, `None`, or `[]`) and no valid `review` or `aggregateRating` emits `product_offers_missing`.
- **Regression comparison (`gsc_verify.compare`)**: If `products.merchant` decreases between `before` and `after` (for example, a merchant `Product` drops `offers` even while keeping valid `review` or `aggregateRating`), `compare()` emits `product_offers_removed` with `before` and `after` merchant counts.

Limitations:

- Eligibility checks inspect static JSON-LD only; rendered DOM mutations, currency/availability semantics, shipping/returns, GTINs, and Google Merchant Center feeds are not verified.
- `merchant` counts `Product` entities with at least one valid offer rather than total individual offers, so removing one variant offer while another valid offer remains does not trigger `product_offers_removed`.
- `ProductGroup` and nested variant inheritance are not modeled.
- `priceSpecification` is checked for non-empty presence rather than internal numeric fields.
- To treat an intentional merchant-to-snippet-only migration as non-blocking, configure `"product_offers_removed": "warn"` or `"off"` in `--policy`.

## Multi-Entry Graph Reachability

`gsc_verify.scan()` accepts optional `entrypoints=None` and `reachability=None`, and the CLI exposes repeatable `--entrypoint` (requires `--graph`):

```bash
python3 gsc_verify.py \
  --before dist-before \
  --after dist-after \
  --base https://example.com/ \
  --graph graph.json \
  --entrypoint en/ \
  --entrypoint de/
```

Behavior:

- When `--entrypoint` / `entrypoints` is omitted (`None`), reachability defaults to `[base]`.
- Each entrypoint is resolved with `urljoin(base, entry.strip())`, normalized with `normalize_url()`, deduplicated, and required to stay under `base` with no query or fragment.
- Configured entrypoints are exempt from `orphan_page`.
- The `--graph` JSON file stays a pure `{url: {"sources": [...], "targets": [...], "broken": [...]}}` map.
- `analyze()` includes `result["reachability"]` for the `after` build:
  - `complete` (`bool`): `True` if at least one configured entrypoint exists in the graph, `False` if none match (or `entrypoints=[]`).
  - `entrypoints`: normalized configured entrypoints.
  - `matched_entrypoints`: entrypoints present in the graph.
  - `missing_entrypoints`: entrypoints absent from the graph.
  - `reached_pages` and `total_pages`.
- When `complete` is `False`, `analyze()` appends a blocking `graph_reachability_incomplete` regression (default policy level `error`, exit code `1`) instead of silently passing.

Limitations:

- Relative entrypoints follow `urljoin(base, entry)`: for a subpath `--base https://example.com/site/`, pass `en/` or `./` rather than `/` (which resolves outside `/site/` and is rejected).
- When multiple entrypoints are given and at least one matches, `complete` is `True`; missing extra entrypoints are reported in `result["reachability"]["missing_entrypoints"]` without failing the run.
- Reachability is static anchor-link traversal (`<a href>`) only; JavaScript routing, sitemaps, and HTTP redirects are not traversed.
- `graph_reachability_incomplete` is evaluated for the `after` build in `analyze()`; direct callers of `scan()` must pass a `reachability={}` dict to inspect completeness.
