"""Runner adapter for the offline SerpWeft comparison engine."""

from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gsc_verify import analyze, sarif

_CTRL_AND_BIDI_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)
_LINEBREAK_RE = re.compile(r"[\r\n\t\u0085\u2028\u2029]+")
_MD_ESCAPE_RE = re.compile(r"([\\&<>\"'|`\[\]()*_~#!])")
_MD_ESCAPE_MAP = {
    "\\": "\\\\",
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
    "|": "\\|",
    "`": "\\`",
    "[": "\\[",
    "]": "\\]",
    "(": "\\(",
    ")": "\\)",
    "*": "\\*",
    "_": "\\_",
    "~": "\\~",
    "#": "\\#",
    "!": "\\!",
}
_COLON_ESCAPE_RE = re.compile(r":(?=:)|:(?=//)")
_WWW_ESCAPE_RE = re.compile(r"\b(www)\.", re.IGNORECASE)
_SAFE_CODE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_SAFE_PATH_RE = re.compile(r"[A-Za-z0-9._/-]{1,200}")
_SAFE_URL_RE = re.compile(
    r"https?://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~/%-]*)?"
)
_SAFE_REL_URL_RE = re.compile(r"/[A-Za-z0-9._~/%-]*")

_ERROR_FALLBACK_CODES = frozenset({"noindex", "removed_page", "sitemap_noindex"})

_NEXT_STEPS = {
    "noindex": "Confirm index intent before changing robots directives.",
    "noindex_removed": "Confirm whether making this page indexable is intentional.",
    "header_noindex": "Check X-Robots-Tag rules and confirm index intent.",
    "render_noindex": "Check client-rendered robots directives against static HTML.",
    "robots_global_block": "Check robots.txt disallow rules before deploying.",
    "robots_changed": "Review robots meta directive changes for intended indexing.",
    "removed_page": "Restore the page or verify a permanent redirect to a live equivalent.",
    "orphan_page": "Add internal links from relevant navigation or content pages.",
    "unreachable_page": "Link this page from a path reachable from the home page.",
    "broken_internal_link": "Fix or remove the broken internal link target.",
    "http_error": "Verify the route returns HTTP 200 or redirects cleanly.",
    "redirect_loop": "Break the redirect cycle and verify the final destination.",
    "redirect_limit": "Shorten the redirect chain below the hop limit.",
    "redirect_chain": "Point redirects directly to the final destination.",
    "temporary_redirect": "Use a 301 or 308 redirect for permanent moves.",
    "redirect_unverified": "Supply HTTP status evidence for the redirect destination.",
    "redirect_bad_target": "Point the redirect to a live, indexable 200 destination.",
    "canonical_absent": "Check HTTP Link headers and duplicates before adding a canonical.",
    "canonical_differs": "Confirm redirects and preferred URL consolidation intent.",
    "canonical_outside_head": "Move the canonical link element inside the document head.",
    "multiple_canonicals": "Remove competing canonical tags from templates or plugins.",
    "resolved_canonical_changed": "Confirm the new canonical URL is intentional.",
    "render_resolved_canonical_mismatch": "Align static and client-rendered canonical URLs.",
    "render_robots_mismatch": "Align static and client-rendered robots directives.",
    "render_canonical_differs": "Check client-rendered canonical URL against the page URL.",
    "render_invalid_json_ld": "Repair JSON-LD syntax in the rendered output.",
    "invalid_json_ld": "Repair JSON-LD syntax and validate structured data.",
    "json_ld_type_review": "Check untyped JSON-LD nodes for intended references.",
    "schema_types_removed": "Confirm removed structured data types are intentional.",
    "product_image_missing": "Add product image data or verify product eligibility.",
    "product_price_missing": "Add offer price data or verify product eligibility.",
    "title_missing": "Add one descriptive title consistent with visible content.",
    "title_review": "Use one descriptive title consistent with visible content.",
    "description_missing": "Add a page-specific meta description.",
    "description_review": "Review the page-specific meta description.",
    "h1_missing": "Add a main visible H1 heading describing the page.",
    "h1_review": "Check that one visible H1 clearly describes the page.",
    "duplicate_title": "Differentiate titles across competing pages.",
    "duplicate_description": "Differentiate meta descriptions across competing pages.",
    "duplicate_h1": "Differentiate H1 headings across competing pages.",
    "long_title": "Check title truncation in context; this is a length heuristic.",
    "long_description": "Check description truncation in context; this is a length heuristic.",
    "heading_level_skipped": "Review heading nesting order for structure and accessibility.",
    "html_language_review": "Set a valid BCP 47 lang attribute on the html element.",
    "hreflang_invalid": "Fix invalid or duplicate hreflang alternate declarations.",
    "hreflang_no_return": "Add reciprocal hreflang links on the referenced alternate pages.",
    "hreflang_missing": "Confirm the referenced hreflang target exists in the build.",
    "missing_alt": "Add alt text for informative images or empty alt for decorative ones.",
    "sitemap_duplicate_loc": "Deduplicate repeated URLs in the sitemap.",
    "sitemap_missing_file": "Remove missing routes from the sitemap or restore the output files.",
    "sitemap_noindex": "Exclude noindex pages from the sitemap or fix robots intent.",
    "sitemap_canonical_differs": "List only canonical target URLs in the sitemap.",
    "sitemap_multiple_canonicals": "Resolve multiple canonicals before listing in the sitemap.",
    "sitemap_omitted": "Add indexable pages to the sitemap or confirm deliberate omission.",
    "impact_limit": "Review why changed pages exceeded max-affected.",
    "risk_limit": "Review why changed matched-traffic share exceeded max-risk-share.",
}


def _strip_controls(value):
    text = "" if value is None else str(value)
    text = _LINEBREAK_RE.sub(" ", text)
    text = _CTRL_AND_BIDI_RE.sub("", text)
    return " ".join(text.split())


def _truncate(text, max_len):
    if len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    return text[: max_len - 3].rstrip() + "..."


def _escape_md(value, max_len=160):
    text = _truncate(_strip_controls(value), max_len)
    if not text:
        return ""
    text = _MD_ESCAPE_RE.sub(lambda m: _MD_ESCAPE_MAP[m.group(1)], text)
    text = _COLON_ESCAPE_RE.sub(lambda _: ":\\", text)
    text = _WWW_ESCAPE_RE.sub(lambda m: m.group(1) + "\\.", text)
    return text


def _format_code(code):
    raw = _strip_controls(code)
    if raw and _SAFE_CODE_RE.fullmatch(raw):
        return f"`{raw}`"
    return _escape_md(code, max_len=80) or "`unknown`"


def _next_step(code):
    if isinstance(code, str) and code in _NEXT_STEPS:
        return _NEXT_STEPS[code]
    return "Inspect this signal in the JSON or SARIF artifact."


def _sanitize_path(value, max_len=200):
    raw_text = "" if value is None else str(value)
    has_ctrl = bool(_LINEBREAK_RE.search(raw_text) or _CTRL_AND_BIDI_RE.search(raw_text))
    text = _truncate(_strip_controls(raw_text), max_len)
    if not text:
        return "—"
    if (
        not has_ctrl
        and _SAFE_PATH_RE.fullmatch(text)
        and not text.startswith("/")
        and "//" not in text
        and ".." not in text.split("/")
    ):
        return f"`{text}`"
    return _escape_md(raw_text, max_len=max_len) or "—"


def _sanitize_url(value, max_len=200):
    if value is None:
        return "—"
    raw_text = str(value)
    has_ctrl = bool(_LINEBREAK_RE.search(raw_text) or _CTRL_AND_BIDI_RE.search(raw_text))
    cleaned = _strip_controls(raw_text)
    if not cleaned:
        return "—"
    if cleaned.startswith("/") and not cleaned.startswith("//"):
        if has_ctrl:
            return _escape_md(raw_text.split("?", 1)[0].split("#", 1)[0], max_len=max_len) or "—"
        try:
            parts = urlsplit(cleaned)
        except ValueError:
            return "[omitted invalid URL]"
        path = _truncate(parts.path or "/", max_len)
        if _SAFE_REL_URL_RE.fullmatch(path) and "::" not in path:
            return f"`{path}`"
        return _escape_md(path, max_len=max_len) or "—"
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return "[omitted invalid URL]"
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return "[unsupported URL omitted]"
    try:
        port = parts.port
    except ValueError:
        return "[omitted invalid URL]"
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if port is not None:
        host = f"{host}:{port}"
    rebuilt = _truncate(f"{scheme}://{host}{parts.path}", max_len)
    if not has_ctrl and _SAFE_URL_RE.fullmatch(rebuilt) and "::" not in rebuilt:
        return f"`{rebuilt}`"
    return _escape_md(rebuilt, max_len=max_len) or "[omitted invalid URL]"


def _nonneg_int(value):
    return value if type(value) is int and value >= 0 else None


def _finite_ratio(value):
    if type(value) not in (int, float):
        return None
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        return None
    return float(value)


def _issue_level(item):
    level = item.get("level")
    if level in ("error", "warning"):
        return level
    return "error" if item.get("code") in _ERROR_FALLBACK_CODES else "warning"


def _plural(count, singular, plural=None):
    return singular if count == 1 else (plural or singular + "s")


def _sorted_groups(items, *, with_level):
    if with_level:
        counts = Counter((item.get("code"), _issue_level(item)) for item in items)
        return sorted(
            counts.items(),
            key=lambda entry: (
                0 if entry[0][1] == "error" else 1,
                -entry[1],
                _strip_controls(entry[0][0]),
            ),
        )
    counts = Counter(item.get("code") for item in items)
    return sorted(
        counts.items(),
        key=lambda entry: (-entry[1], _strip_controls(entry[0])),
    )


def render_summary(
    result,
    *,
    show_details=False,
    fail_on_regression=True,
    max_groups=10,
    max_samples=10,
):
    """Render a safe, bounded Markdown PR summary for a SerpWeft review result."""
    regressions = [
        item for item in (result.get("regressions") if isinstance(result.get("regressions"), list) else ())
        if isinstance(item, dict)
    ]
    suppressed = [
        item for item in (result.get("suppressed") if isinstance(result.get("suppressed"), list) else ())
        if isinstance(item, dict)
    ]
    improvements = result.get("improvements") if isinstance(result.get("improvements"), list) else []
    duplicates = result.get("duplicates") if isinstance(result.get("duplicates"), list) else []
    impact = result.get("impact") if isinstance(result.get("impact"), dict) else {}
    evidence = result.get("evidence") if isinstance(result.get("evidence"), dict) else None

    counted_errors = sum(1 for item in regressions if _issue_level(item) == "error")
    blocking = _nonneg_int(result.get("blocking"))
    if blocking is None:
        blocking = counted_errors
    advisory = sum(1 for item in regressions if _issue_level(item) == "warning")
    affected = _nonneg_int(impact.get("affected_pages"))
    if affected is None:
        affected = 0
    active_count = len(regressions)
    suppressed_count = len(suppressed)

    share = _finite_ratio(impact.get("at_risk_share"))
    error_share = _finite_ratio(impact.get("regressed_share"))
    returned_share = _finite_ratio(impact.get("regressed_returned_share"))

    if blocking > 0:
        verdict = "Fail" if fail_on_regression else "Advisory mode (would fail)"
    elif advisory > 0:
        verdict = "Pass with warnings"
    else:
        verdict = "Pass"

    lines = [
        "## SerpWeft SEO Review",
        "",
        (
            f"**Status:** {verdict} — "
            f"{blocking} blocking {_plural(blocking, 'error')} · "
            f"{advisory} advisory {_plural(advisory, 'warning')} "
            f"({affected} affected {_plural(affected, 'page')})"
        ),
        "",
        (
            f"{active_count} active regression {_plural(active_count, 'finding')} · "
            f"Blocking errors: {blocking} · Advisory warnings: {advisory} · "
            f"Suppressed: {suppressed_count}"
        ),
    ]
    if share is not None:
        lines.append(f"Changed share of matched traffic: {share:.2%}")
    if error_share is not None:
        lines.append(f"Error share of matched traffic: {error_share:.2%}")
    if returned_share is not None:
        lines.append(f"Error share of returned traffic: {returned_share:.2%}")

    group_limit = max(0, max_groups)
    sample_limit = max(0, max_samples)

    lines.extend(["", "### Top findings", ""])
    if regressions and group_limit > 0:
        groups = _sorted_groups(regressions, with_level=True)
        shown = groups[:group_limit]
        lines.extend([
            "| Severity | Signal | Count | Next step |",
            "|---|---|---:|---|",
        ])
        for (code, level), count in shown:
            label = "Error" if level == "error" else "Warning"
            lines.append(
                f"| {label} | {_format_code(code)} | {count} | {_escape_md(_next_step(code), max_len=160)} |"
            )
        if len(groups) > len(shown):
            hidden_findings = sum(count for _, count in groups[len(shown):])
            lines.extend([
                "",
                (
                    f"_Showing top {len(shown)} of {len(groups)} finding groups "
                    f"({hidden_findings} additional {_plural(hidden_findings, 'finding')}). "
                    "Review the JSON or SARIF artifact for the full list._"
                ),
            ])
    elif regressions:
        lines.append("Active findings are present; review the JSON or SARIF artifact.")
    else:
        lines.append("No active regression findings in the compared snapshots.")

    lines.extend([
        "",
        "### Evidence coverage",
        "",
        "| Check | Status |",
        "|---|---|",
    ])
    before_pages = _nonneg_int(result.get("before_pages"))
    after_pages = _nonneg_int(result.get("after_pages"))
    if before_pages is not None and after_pages is not None:
        lines.append(f"| Snapshots compared | {before_pages} before → {after_pages} after |")
    else:
        lines.append("| Snapshots compared | Not reported |")
    lines.append(f"| Affected pages | {affected} changed |")
    lines.append(f"| Existing duplicate groups | {len(duplicates)} |")
    lines.append(f"| Improvements | {len(improvements)} |")

    routes = _nonneg_int(evidence.get("routes")) if evidence else None
    status_obs = _nonneg_int(evidence.get("status_observed")) if evidence else None
    render_obs = _nonneg_int(evidence.get("render_observed")) if evidence else None
    for label, observed in (
        ("HTTP status observations", status_obs),
        ("Rendered DOM observations", render_obs),
    ):
        if routes is not None and observed is not None:
            if routes > 0 and observed > 0:
                pct = f" ({min(observed, routes) / routes:.0%})" if observed <= routes else ""
                note = "; unobserved routes do not prove success" if observed < routes else ""
                lines.append(f"| {label} | {observed} / {routes} routes{pct}{note} |")
            else:
                lines.append(f"| {label} | 0 / {routes} routes (not supplied) |")
        else:
            lines.append(f"| {label} | Not supplied (static HTML only) |")

    if share is not None:
        parts = [f"{share:.2%} changed (matched)"]
        if error_share is not None:
            parts.append(f"{error_share:.2%} error (matched)")
        if returned_share is not None:
            parts.append(f"{returned_share:.2%} error (returned)")
        through = impact.get("through")
        if isinstance(through, str) and _strip_controls(through):
            parts.append(f"through {_escape_md(through, max_len=40)}")
        capped = impact.get("capped")
        if isinstance(capped, bool):
            parts.append("capped" if capped else "not capped")
        unmapped = _nonneg_int(impact.get("unweighted_changes"))
        if unmapped:
            parts.append(f"{unmapped} changed {_plural(unmapped, 'page')} unmapped")
        lines.append(f"| Traffic share | {' · '.join(parts)} (raw counts omitted) |")
    else:
        lines.append("| Traffic share | Not supplied |")

    if blocking:
        lines.extend(["", "### Verification and rollback", "",
                      "Rebuild the affected template and a sibling route. Compare the same baseline. "
                      "If the issue is already live, revert the scoped change and recheck the deployed URL."])
    lines.extend(["", "### Next steps", ""])
    if blocking > 0:
        lines.append(
            "- Resolve the blocking error groups above, or document a dated exception in a trusted policy file if intentional."
        )
        if not fail_on_regression:
            lines.append(
                "- This run used advisory mode (`fail-on-regression: false`), so blocking errors did not fail the job."
            )
        lines.append(
            "- Inspect the `report` (JSON) and `sarif` artifacts for exact locations, lines, and rule evidence."
        )
        lines.append(
            "- Rebuild both snapshots and re-run this review; unobserved headers, redirects, rendered DOM, and sitemaps remain outside this check."
        )
    elif advisory > 0:
        lines.append(
            "- Review the advisory warning groups above; they did not block under the active profile or policy."
        )
        lines.append(
            "- Inspect the `report` or `sarif` artifact if you want exact locations before merging."
        )
        lines.append(
            "- Unobserved headers, redirects, rendered DOM, and sitemaps remain outside this check unless supplied."
        )
    else:
        lines.append("- No action required for the supplied snapshots.")
        lines.append(
            "- Unobserved headers, redirects, rendered DOM, and sitemaps remain outside this check unless supplied."
        )
    if suppressed_count > 0 and not show_details:
        lines.append(
            "- Re-run with `show-details: 'true'` in a trusted environment or inspect the JSON artifact to review suppressed findings and URL/source hints."
        )

    if show_details:
        lines.extend(["", "### Suppressed findings", ""])
        if suppressed and group_limit > 0:
            sup_groups = _sorted_groups(suppressed, with_level=False)
            sup_shown = sup_groups[:group_limit]
            lines.extend([
                "| Signal | Count |",
                "|---|---:|",
            ])
            for code, count in sup_shown:
                lines.append(f"| {_format_code(code)} | {count} |")
            if len(sup_groups) > len(sup_shown):
                hidden_sup = sum(count for _, count in sup_groups[len(sup_shown):])
                lines.extend([
                    "",
                    (
                        f"_Showing top {len(sup_shown)} of {len(sup_groups)} suppressed groups "
                        f"({hidden_sup} additional suppressed {_plural(hidden_sup, 'finding')})._"
                    ),
                ])
        elif suppressed:
            lines.append(
                f"{suppressed_count} suppressed {_plural(suppressed_count, 'finding')}; inspect the JSON artifact for details."
            )
        else:
            lines.append("No suppressed findings.")

        lines.extend(["", "### URL and source hints (opt-in)", ""])
        focus = result.get("focus")
        if isinstance(focus, dict) and (focus.get("url") or focus.get("file")):
            focus_parts = []
            if focus.get("file"):
                focus_parts.append(f"file {_sanitize_path(focus.get('file'))}")
            if focus.get("url"):
                focus_parts.append(f"URL {_sanitize_url(focus.get('url'))}")
            lines.extend([f"Focus: {' · '.join(focus_parts)}", ""])

        hint_items = [
            item for item in regressions
            if any(item.get(key) for key in ("source", "file", "url", "target"))
        ]
        hint_items.sort(
            key=lambda item: (
                0 if _issue_level(item) == "error" else 1,
                _strip_controls(item.get("code")),
                _strip_controls(item.get("source") or item.get("file") or ""),
                _strip_controls(item.get("url") or ""),
                _strip_controls(item.get("target") or ""),
            )
        )
        if hint_items and sample_limit > 0:
            shown_hints = hint_items[:sample_limit]
            lines.extend([
                "| Severity | Signal | Source / file | URL hint | Target hint |",
                "|---|---|---|---|---|",
            ])
            for item in shown_hints:
                label = "Error" if _issue_level(item) == "error" else "Warning"
                src = item.get("source") or item.get("file")
                src_cell = _sanitize_path(src) if src else "—"
                url_cell = _sanitize_url(item.get("url")) if item.get("url") else "—"
                target_cell = _sanitize_url(item.get("target")) if item.get("target") else "—"
                lines.append(
                    f"| {label} | {_format_code(item.get('code'))} | {src_cell} | {url_cell} | {target_cell} |"
                )
            if len(hint_items) > len(shown_hints):
                lines.extend([
                    "",
                    (
                        f"_Showing {len(shown_hints)} of {len(hint_items)} active findings with hints. "
                        "Download the JSON or SARIF artifact for the complete list._"
                    ),
                ])
        elif hint_items:
            lines.append("Hints omitted by display limit; inspect the JSON or SARIF artifact.")
        else:
            lines.append("No URL or source hints present in active findings.")

        sample_files = impact.get("sample")
        if isinstance(sample_files, list) and sample_files and not hint_items and sample_limit > 0:
            shown_files = sample_files[:sample_limit]
            lines.extend(["", "Changed file hints:", ""])
            for path in shown_files:
                lines.append(f"- {_sanitize_path(path)}")

    lines.extend([
        "",
        "_Summary omits raw traffic counts and untrusted URLs/source paths by default. Treat all report strings and artifacts as untrusted data._",
    ])
    return "\n".join(lines) + "\n"


def main():
    env = os.environ
    if env["FAIL"] not in ("true", "false"):
        raise SystemExit("Expected true or false for fail-on-regression")
    for option, key in (
        ("profile", "PROFILE"),
        ("policy", "POLICY"),
        ("device", "DEVICE"),
        ("deployment", "DEPLOYMENT"),
        ("redirects", "REDIRECTS"),
        ("headers", "HEADERS"),
        ("sources", "SOURCES"),
        ("before", "BEFORE"), ("after", "AFTER"), ("base", "BASE"),
        ("url-style", "STYLE"), ("weights", "WEIGHTS"), ("sitemap", "MAP"),
        ("max-affected", "MAX"), ("max-risk-share", "RISK"), ("format", "FORMAT"),
    ):
        if env.get(key):
            sys.argv.append(f"--{option}={env[key]}")
    for pattern in env["EXCLUDE"].splitlines():
        if pattern.strip():
            sys.argv.append("--exclude=" + pattern.strip())
    if env["LINKS"] not in ("true", "false"):
        raise SystemExit("Expected true or false for check-links")
    folder = Path(tempfile.mkdtemp(dir=env["RUNNER_TEMP"])).resolve()
    if env["LINKS"] == "true":
        sys.argv.append(f"--graph={folder / 'graph.json'}")
    if env.get("SITEMAP_COVERAGE", "false") not in ("true", "false"):
        raise SystemExit("Expected true or false for sitemap-coverage")
    if env.get("SITEMAP_COVERAGE") == "true":
        sys.argv.append("--sitemap-coverage")
    show_details_raw = env.get("SHOW_DETAILS", "false")
    if show_details_raw not in ("true", "false"):
        raise SystemExit("Expected true or false for show-details")
    result, output = analyze()
    share = result["impact"].get("at_risk_share", "")
    candidate = Path(env["AFTER"]).resolve()
    workspace = Path(env["GITHUB_WORKSPACE"]).resolve()
    prefix = ""
    if candidate != workspace and candidate.is_relative_to(workspace):
        prefix = candidate.relative_to(workspace).as_posix() + "/"
    count = len(result["regressions"])
    pages = result["impact"]["affected_pages"]
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        for key, path, data in (
            ("report", folder / "review.json", result),
            ("sarif", folder / "review.sarif", sarif(result, prefix)),
        ):
            path.write_text(json.dumps(data), encoding="utf-8")
            print(f"{key}={path}", file=out)
        print(f"at-risk-share={share}", file=out)
        print(f"artifact={folder / ('review.' + output)}", file=out)
        print(f"regressions={count}\naffected-pages={pages}", file=out)
    summary_md = render_summary(
        result,
        show_details=show_details_raw == "true",
        fail_on_regression=env["FAIL"] == "true",
    )
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(summary_md)
    return int(bool(result["blocking"]) and env["FAIL"] == "true")


if __name__ == "__main__":
    sys.exit(main())
