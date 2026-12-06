"""Standalone search and MCP stdio entry points."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import json
import os
import re
import sys

from prism_search.tools import STRATEGIES, VIEWS, Runtime

COMMANDS = {
    "search",
    "expand",
    "similar",
    "verify",
    "inspect",
    "serve",
    "setup",
    "doctor",
    "clear-cache",
}

_EXAMPLES = """examples:
  prism-search "Python 3.14 what's new" --fast
  prism-search search "free exhibitions in Seoul this month" --region kr --live --must-be-active
  prism-search expand fr_xxxxxxxx
  prism-search inspect ev_xxxxxxxx --view passages
  prism-search doctor

Output is text in a terminal and JSON when piped. Use --format json|text to choose."""


def _parser() -> argparse.ArgumentParser:
    from prism_search import __version__

    cli = argparse.ArgumentParser(
        prog="prism-search",
        description="Keyless web search that checks pages before it returns them.",
        epilog=_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    cli.add_argument("--version", action="version", version=__version__)
    cli.add_argument("--ephemeral", action="store_true", help="keep this session in memory")
    sub = cli.add_subparsers(dest="command")
    search = sub.add_parser("search", help="search the web and retain a frontier")
    search.add_argument("goal", help="what you want to find, in any language")
    search.add_argument("--region", help="region pack: kr, jp, us, eu or global (default: global)")
    search.add_argument(
        "--lang", dest="langs", action="append", help="result language, e.g. en; repeatable"
    )
    search.add_argument(
        "--query", dest="queries", action="append", help="extra search query; repeatable (max 5)"
    )
    search.add_argument("--hyde", help="a sample answer passage used for relevance scoring")
    timing = search.add_mutually_exclusive_group()
    timing.add_argument(
        "--live",
        dest="temporality",
        action="store_const",
        const="live_window",
        help="the goal has a deadline or schedule (same as --temporality live_window)",
    )
    timing.add_argument(
        "--temporality",
        choices=["evergreen", "versioned", "live_window"],
        help="how dates matter for the goal",
    )
    search.add_argument(
        "--authority",
        choices=["balanced", "community_voice", "primary_official"],
        help="preferred kind of source",
    )
    search.add_argument(
        "--discovery-mode",
        choices=["known_vocab", "fuzzy_vocab", "seed_neighborhood"],
        help="fuzzy_vocab: you do not know the exact name of the thing",
    )
    search.add_argument(
        "--must-be-active",
        action="store_true",
        default=None,
        help="drop pages whose deadline has passed",
    )
    search.add_argument("--freshness-days", type=int, help="drop pages older than N days")
    search.add_argument("--target-yield", type=int, help="results to aim for (1-20, default 8)")
    search.add_argument(
        "--auto-rings", type=int, help="widen automatically up to N times (0-2, default 0)"
    )
    search.add_argument(
        "--exclude-domain", dest="exclude_domains", action="append", help="skip a domain"
    )
    search.add_argument(
        "--include-domain",
        dest="include_domains",
        action="append",
        help="keep only this domain; repeatable",
    )
    budget_grp = search.add_mutually_exclusive_group()
    budget_grp.add_argument(
        "--budget",
        dest="time_budget_s",
        type=float,
        help="search time limit in seconds, 2-30 (default 9)",
    )
    budget_grp.add_argument(
        "--fast",
        dest="time_budget_s",
        action="store_const",
        const=5.0,
        help="5 second time limit",
    )
    expand = sub.add_parser("expand", help="widen an existing frontier")
    expand.add_argument("frontier_id", help="fr_... handle printed by search")
    expand.add_argument(
        "--query", dest="next_queries", action="append", help="next query to try; repeatable"
    )
    expand.add_argument(
        "--source", dest="extra_sources", action="append", help="add a provider by name"
    )
    expand.add_argument("--strategy", choices=STRATEGIES, help="how to widen (default: automatic)")
    similar = sub.add_parser("similar", help="find related pages for a URL or passage")
    similar.add_argument("target", help="a public URL or a text passage")
    similar.add_argument("--region", help="region pack (default: global)")
    similar.add_argument("--focus", help="aspect to match, e.g. pricing")
    similar.add_argument("--max-results", type=int, help="1-20 (default 5)")
    similar.add_argument(
        "--exclude-same-domain",
        action="store_true",
        default=None,
        help="skip pages on the target's domain",
    )
    verify = sub.add_parser(
        "verify",
        help="fetch and verify URLs in parallel, expand hubs 2-hop, and build a fact table",
    )
    verify.add_argument("urls", nargs="*", help="public URLs to fetch and verify (max 50)")
    verify.add_argument(
        "--url", dest="extra_urls", action="append", help="additional URL; repeatable"
    )
    verify.add_argument(
        "--stdin",
        dest="read_stdin",
        action="store_true",
        help="read URLs or search JSON from stdin",
    )
    verify.add_argument("--goal", help="question or goal to score excerpts and traces against")
    verify.add_argument("--region", help="region pack: kr, jp, us, eu or global (default: global)")
    vtiming = verify.add_mutually_exclusive_group()
    vtiming.add_argument(
        "--live",
        dest="temporality",
        action="store_const",
        const="live_window",
        help="the goal has a deadline or schedule (same as --temporality live_window)",
    )
    vtiming.add_argument(
        "--temporality",
        choices=["evergreen", "versioned", "live_window"],
        help="how dates matter for the URLs",
    )
    verify.add_argument(
        "--must-be-active",
        action="store_true",
        default=None,
        help="move pages whose deadline has passed into the expired list",
    )
    verify.add_argument("--freshness-days", type=int, help="flag pages older than N days")
    verify.add_argument(
        "--expand-hubs",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="follow outbound links from hub pages 1 hop (default: true)",
    )
    verify.add_argument(
        "--max-hub-children",
        type=int,
        default=12,
        help="maximum 2-hop child URLs to verify (0-30, default 12)",
    )
    verify.add_argument(
        "--no-enrich",
        dest="enrich_facts",
        action="store_false",
        default=True,
        help="skip live GitHub and package registry API enrichment",
    )
    verify.add_argument(
        "--include-domain",
        dest="include_domains",
        action="append",
        help="keep only this domain; repeatable",
    )
    verify.add_argument(
        "--exclude-domain",
        dest="exclude_domains",
        action="append",
        help="skip a domain; repeatable",
    )
    verify.add_argument(
        "--render",
        choices=["off", "auto", "always"],
        default=None,
        help="JS rendering via local Chrome or playwright extra: off (default), auto (JS_REQUIRED fallback), always",
    )
    vbudget = verify.add_mutually_exclusive_group()
    vbudget.add_argument(
        "--budget",
        dest="time_budget_s",
        type=float,
        help="verification time limit in seconds, 2-45 (default 12)",
    )
    vbudget.add_argument(
        "--fast",
        dest="time_budget_s",
        action="store_const",
        const=5.0,
        help="5 second time limit",
    )
    verify.add_argument(
        "--format",
        dest="output_format",
        choices=["auto", "table", "markdown", "text", "json"],
        default="auto",
        help="auto (default): Markdown table in a terminal, JSON when piped",
    )
    inspect = sub.add_parser("inspect", help="read cached evidence without network access")
    inspect.add_argument("handle_id", help="fr_... or ev_... handle printed by search")
    inspect.add_argument("--view", choices=VIEWS, help="what to read (default: summary)")
    inspect.add_argument("--url", help="document URL for --view document")
    inspect.add_argument("--query", help="filter passages by text")
    inspect.add_argument("--limit", type=int, help="items per page")
    inspect.add_argument("--offset", type=int, help="start position for the next page")
    serve = sub.add_parser("serve", help="run the MCP stdio server")
    serve.add_argument(
        "--mode",
        choices=["full", "search", "verify"],
        default="full",
        help="MCP tool profile: full (5 tools), search (4 tools), or verify (2 tools)",
    )
    from prism_search.skill_install import CLIENTS, DETECTED

    setup = sub.add_parser("setup", help="install the agent skill and prewarm the optional model")
    modes = setup.add_mutually_exclusive_group()
    modes.add_argument(
        "--skill-only", action="store_true", help="install skills without model warmup"
    )
    modes.add_argument(
        "--model-only", action="store_true", help="prewarm the model without installing skills"
    )
    setup.add_argument(
        "--client",
        action="append",
        choices=(*CLIENTS, DETECTED),
        help="client to install the skill for; repeatable. 'detected' selects every client "
        "whose folder exists. Without --client, setup lists detected clients and writes nothing",
    )
    setup.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing regular SKILL.md file (preserves symlinks)",
    )
    doctor = sub.add_parser("doctor", help="check cache, model, providers and regions")
    doctor.add_argument(
        "--live", action="store_true", help="send a test query to the registered providers"
    )
    clear = sub.add_parser(
        "clear-cache", help="clear all stored searches, evidence and provider health"
    )
    for command in (search, expand, similar, inspect, doctor):
        command.add_argument(
            "--format",
            dest="output_format",
            choices=["auto", "json", "text"],
            default="auto",
            help="auto (default): text in a terminal, JSON when piped",
        )
    for command in (search, expand, similar, verify, inspect, serve, setup, doctor, clear):
        command.add_argument(
            "--ephemeral",
            action="store_true",
            default=argparse.SUPPRESS,
            help="keep this session in memory",
        )
    return cli


_BOTTLENECKS = {
    "EXPIRED_HEAVY": "most candidates were past their deadline",
    "VOCAB_MISMATCH": "the sources use different words for this topic",
    "DUPLICATE_SPAM": "most candidates were copies of the same page",
    "LOW_YIELD": "the sources returned few relevant pages",
    "JS_WALL_HEAVY": "many candidate pages need JavaScript or a login",
}


def _one_line(value: object, limit: int = 0) -> str:
    text = " ".join(str(value or "").split())
    return text[: limit - 1] + "…" if limit and len(text) > limit else text


def _facts_tag(facts: dict) -> str:
    """One line from the source's own API: registry release or repository activity."""
    if not facts:
        return ""
    parts = []
    if version := facts.get("release_version") or facts.get("latest_version"):
        label = "release" if facts.get("release_version") else "latest"
        release = f"{facts.get('registry', '')} {facts.get('package', '')} {label} {version}"
        if facts.get("released_at"):
            release += f" (released {facts['released_at']})"
        parts.append(" ".join(release.split()))
    if "stars" in facts:
        parts.append(f"{facts['stars']} stars")
    if facts.get("last_push"):
        parts.append(f"last push {facts['last_push']}")
    if facts.get("license") and facts["license"] != "NOASSERTION":
        parts.append(str(facts["license"]))
    if facts.get("archived"):
        parts.append("archived")
    return " · ".join(parts)


def _date_tag(temp: dict, *, windows: bool = True) -> str:
    """Show open/closed status only when the goal has a window; otherwise a date."""
    status = temp.get("temporal_status") or "unknown"
    basis = temp.get("date_basis") or "unknown"
    span = _one_line(temp.get("observed_deadline_span"), 60)
    if windows and basis in {"range", "deadline"}:
        until = temp.get("end_date") or span
        tag = f"{status}, until {until}" if until else status
        if hints := temp.get("closure_hints"):
            tag += f" (page also says: {', '.join(hints[:2])})"
        return tag
    when = (
        temp.get("published_at")
        or (temp.get("start_date") if windows else None)
        or (span if windows else None)
        or temp.get("observed_date")
    )
    return f"dated {when}" if when else "no date found"


def _format_doctor(result: dict) -> str:
    cache = result.get("cache", {})
    providers = result.get("providers", {})
    resting = [name for name, status in providers.items() if status == "benched"]
    mode = result.get("scoring_mode")
    if mode == "lexical_fallback":
        mode_line = "scoring: lexical (no model, no API key)"
        if not result.get("neural_extra_installed"):
            mode_line += " · optional: pip install 'prism-search[neural]'"
    else:
        mode_line = f"scoring: neural ({mode})"
    browser_info = result.get("browser") or {}
    if browser_info.get("backend") == "playwright":
        browser_line = "browser: playwright (ready for --render auto)"
    elif browser_info.get("backend") == "system_chrome":
        browser_line = f"browser: {browser_info.get('browser_path')} (ready for --render auto)"
    else:
        browser_line = (
            "browser: none detected · optional: Chrome or pip install 'prism-search[browser]'"
        )
    lines = [
        "prism-search is ready.",
        mode_line,
        browser_line,
        f"providers: {len(providers)} keyless"
        + (f", {len(resting)} resting after errors: {', '.join(resting)}" if resting else ""),
        f"regions: {', '.join(result.get('regions', []))}",
        f"cache: {cache.get('db_path')} (searches: {cache.get('frontiers', 0)}, "
        f"pages: {cache.get('documents', 0)})",
    ]
    if attempts := result.get("attempts"):
        ok = [a["provider"] for a in attempts if a.get("status") == "ok"]
        other = [
            f"{a['provider']} ({a.get('error_code') or a.get('status')})"
            for a in attempts
            if a.get("status") != "ok"
        ]
        lines.append(f"live check: {len(ok)}/{len(attempts)} answered")
        if other:
            lines.append(f"  no answer: {', '.join(other)}")
    lines.append('try: prism-search "your question" --fast')
    return "\n".join(lines)


def _format_inspect(result: dict) -> str:
    view = result.get("view") or "summary"
    handle = result.get("evidence_id") or result.get("frontier_id")
    lines = [f"{view} · {handle}" if handle else view]
    if view == "summary":
        diag = result.get("saturation_diagnosis") or {}
        lines.append(
            f"{diag.get('status')} · {diag.get('valid_count', 0)} kept "
            f"(target {diag.get('target_yield')}) · {result.get('result_count', 0)} results kept"
        )
        lines.append(
            f"filtered: {diag.get('filtered_expired_count', 0)} expired, "
            f"{diag.get('filtered_duplicate_count', 0)} duplicates, "
            f"{diag.get('filtered_wall_count', 0)} login walls, "
            f"{diag.get('filtered_js_required_count', 0)} JavaScript-only"
        )
        views = "passages, terms, hubs, expired, coverage, document, markdown"
        lines.append(f"more: prism-search inspect {handle} --view <{views}>")
        return "\n".join(lines)
    for idx, item in enumerate(result.get("items") or [], 1 + (result.get("offset") or 0)):
        if not isinstance(item, dict):
            lines.append(f"{idx}. {_one_line(item, 160)}")
        elif view == "terms":
            name = item.get("canonical_local") or item.get("canonical_en") or item.get("phrase")
            note = _one_line(item.get("definition_snippet"), 120)
            lines.append(f"{idx}. {_one_line(name)}" + (f" — {note}" if note else ""))
        elif view == "hubs":
            lines.append(f"{idx}. {item.get('url')} ({item.get('outbound_count', 0)} links)")
        elif view == "coverage":
            name = (
                item.get("provider") or item.get("url") or item.get("final_url") or item.get("kind")
            )
            status = item.get("status") or item.get("kind") or ""
            code = item.get("error_code") or item.get("code") or ""
            detail = item.get("detail")
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("reason") or detail.get("code") or ""
            lines.append(
                f"{idx}. {name}: {status} {code}".rstrip()
                + (f" — {_one_line(detail, 80)}" if detail else "")
            )
        elif view == "expired":
            temp = item.get("temporal") or {}
            lines.append(f"{idx}. {item.get('final_url') or item.get('url')}")
            detail = f"   ends {temp.get('end_date') or '?'}"
            if span := _one_line(temp.get("observed_deadline_span"), 60):
                detail += f' ("{span}")'
            if markers := temp.get("closure_markers"):
                detail += f" · page says: {', '.join(markers[:3])}"
            lines.append(detail)
        elif view == "document":
            lines.append(f"{idx}. {_one_line(item.get('text'), 400)}")
        elif view == "markdown":
            lines.append(item.get("text") or "")
        else:
            title = _one_line(item.get("title") or item.get("url"), 100)
            lines.append(f"{idx}. {title}")
            if url := item.get("final_url") or item.get("url"):
                lines.append(f"   {url}")
            if text := _one_line(item.get("excerpt") or item.get("text"), 180):
                lines.append(f"   {text}")
    if doc := result.get("document"):
        doc_url = doc.get("final_url") or doc.get("url")
        lines.append(f"title: {_one_line(doc.get('title'))}\nurl: {doc_url}")
        if text := _one_line(doc.get("text"), 400):
            lines.append(text)
    if not result.get("items") and not result.get("document"):
        lines.append("(nothing recorded for this view)")
    if (nxt := result.get("next_offset")) is not None:
        lines.append(f"more: prism-search inspect {handle} --view {view} --offset {nxt}")
    return "\n".join(lines)


def _escape_cell(value: object, limit: int = 0) -> str:
    return _one_line(value, limit).replace("|", "\\|")


def _schema_facts_tag(sf: dict) -> str:
    if not sf:
        return ""
    parts: list[str] = []
    if sf.get("price") not in (None, ""):
        price = f"{sf.get('currency', '')} {sf['price']}".strip()
        parts.append(price)
    if sf.get("availability"):
        parts.append(str(sf["availability"]))
    if sf.get("rating") not in (None, ""):
        r = f"{sf['rating']}★"
        if sf.get("review_count") not in (None, ""):
            r += f" ({sf['review_count']})"
        parts.append(r)
    if sf.get("software_version"):
        parts.append(f"v{str(sf['software_version']).lstrip('v')}")
    if sf.get("location"):
        parts.append(_one_line(sf["location"], 32))
    if sf.get("updated_at") and len(parts) < 3:
        parts.append(f"updated {sf['updated_at']}")
    return " · ".join(parts)


def _verify_links_cell(item: dict) -> str:
    parts: list[str] = []
    facts_dict = item.get("source_facts") or {}
    if facts := _facts_tag(facts_dict):
        parts.append(facts)
    signals = item.get("signals") or {}
    if schema := _schema_facts_tag(signals.get("structured_facts") or {}):
        parts.append(schema)
    for term, note in list((item.get("version_trace") or {}).items())[:2]:
        parts.append(f"{term} {note}")
    links = signals.get("outbound_links") or {}
    has_primary_facts = "stars" in facts_dict or bool(facts_dict.get("latest_version"))
    link_groups = (
        (("forms_and_apply", "apply"),)
        if has_primary_facts
        else (
            ("forms_and_apply", "apply"),
            ("repositories", "repo"),
            ("papers_and_docs", "docs"),
        )
    )
    for key, label in link_groups:
        urls = links.get(key) or []
        if urls:
            parts.append(f"{label}: {urls[0]}")
            break
    if len(parts) < 2:
        quants = [_one_line(q, 32) for q in (signals.get("quantitative_snippets") or []) if q]
        if quants:
            parts.append(" / ".join(quants[:2]))
    return _escape_cell(" · ".join(parts) or "—", 120)


def _clean_table_excerpt(value: object, limit: int = 180) -> str:
    text = str(value or "")
    text = re.sub(r"\|\s*[-:]{2,}(?:\s*\|\s*[-:]{2,})*\s*\|?", " ", text)
    text = re.sub(r"\\?\|+", " ", text)
    return _escape_cell(text, limit)


def _format_verify_table(result: dict) -> str:
    cov = result.get("coverage") or {}
    hops = result.get("next_hops") or {}
    results = result.get("results") or []
    page_count = sum(item.get("provider") != "verify_api" for item in results)
    api_count = len(results) - page_count
    hop1 = sum(item.get("hop") == 1 and item.get("provider") != "verify_api" for item in results)
    mode = "lexical" if cov.get("scoring_mode") == "lexical_fallback" else "neural"
    evid = result.get("evidence_id") or ""
    body_lines: list[str] = []
    windows = hops.get("temporality") == "live_window" or bool(hops.get("expired"))
    if results:
        body_lines.extend(
            [
                "",
                "| # | Title & Source | Status / Date | Live Facts & Links | Excerpt |",
                "|---|---|---|---|---|",
            ]
        )
        for idx, item in enumerate(results, 1):
            num = f"{idx} [2-hop]" if item.get("hop") == 1 else str(idx)
            url = item.get("final_url") or item.get("url") or ""
            title = _escape_cell(item.get("title") or url, 60)
            source_cell = f"[{title}]({url})"
            if item.get("provider") == "verify_api":
                source_cell += " (API only)"
            elif (item.get("signals") or {}).get("text_truncated"):
                source_cell += " (start of page only)"
            if parent := item.get("discovered_from"):
                source_cell += f" (from {parent})"
            status_cell = _escape_cell(_date_tag(item.get("temporal") or {}, windows=windows), 60)
            facts_cell = _verify_links_cell(item)
            excerpt_cell = _clean_table_excerpt(item.get("excerpt") or "", 180)
            body_lines.append(
                f"| {num} | {source_cell} | {status_cell} | {facts_cell} | {excerpt_cell} |"
            )
    else:
        body_lines.append("\nNo pages passed verification.")
    if redirects := hops.get("redirects") or []:
        body_lines.append(f"\nRedirects ({len(redirects)}):")
        for row in redirects[:8]:
            body_lines.append(f"- {row.get('from_url')} → {row.get('to_url')}")
    if conflicts := hops.get("conflicts") or []:
        body_lines.append(f"\nConflicts ({len(conflicts)}):")
        for row in conflicts[:4]:
            body_lines.append(f"- [{row.get('kind')}] {row.get('summary')}")
    if expired := hops.get("expired") or []:
        body_lines.append(f"\nExpired ({len(expired)}):")
        for row in expired[:8]:
            end = row.get("end_date") or row.get("observed_deadline_span") or "expired"
            body_lines.append(f"- {row.get('url')} ({end})")
    if browser := hops.get("needs_browser") or []:
        body_lines.append(f"\nNeeds browser ({len(browser)}):")
        for row in browser[:8]:
            prio = f" · {row['priority']}" if row.get("priority") else ""
            body_lines.append(f"- {row.get('url')} [{row.get('code')}{prio}]")
    if failed := hops.get("failed") or []:
        body_lines.append(f"\nFailed ({len(failed)}):")
        for row in failed[:8]:
            body_lines.append(f"- {row.get('url')} [{row.get('code')}]")
    if evid:
        view = "passages" if api_count else "document"
        body_lines.append(f"\nNext: prism-search inspect {evid} --view {view} --url <URL>")
    header_parts = [
        f"Verified {page_count} page(s)"
        + (f" ({hop1} via 2-hop)" if hop1 else "")
        + (f" + {api_count} API-only source(s)" if api_count else ""),
        f"{cov.get('elapsed_ms', 0) / 1000:.1f} s",
        f"{mode} scoring",
    ]
    if evid:
        header_parts.append(f"handle: {evid}")
    raw_bytes = int(hops.get("raw_html_bytes") or 0)
    if raw_bytes >= 4096:
        sample_out = "\n".join([" · ".join(header_parts), *body_lines])
        out_bytes = len(sample_out.encode("utf-8"))
        if raw_bytes > out_bytes:
            page_rows = [r for r in results if r.get("provider") != "verify_api"]
            ctypes = {
                (r.get("signals") or {}).get("structured_facts", {}).get("content_type") or "html"
                for r in page_rows
            }
            if ctypes == {"pdf"}:
                raw_label = "PDF"
            elif "pdf" in ctypes:
                raw_label = "raw"
            else:
                raw_label = "HTML"
            header_parts.insert(
                2, f"{raw_bytes / 1024:.0f} KB {raw_label} → {out_bytes / 1024:.1f} KB table"
            )
    return "\n".join([" · ".join(header_parts), *body_lines])


def _format_verify_markdown(result: dict, store) -> str:
    cov = result.get("coverage") or {}
    hops = result.get("next_hops") or {}
    results = result.get("results") or []
    evid = result.get("evidence_id") or ""
    windows = hops.get("temporality") == "live_window" or bool(hops.get("expired"))
    sections: list[str] = []
    if not results:
        sections.append("No pages passed verification.")
    for idx, item in enumerate(results, 1):
        url = item.get("final_url") or item.get("url") or ""
        title = _one_line(item.get("title") or url, 140)
        status = _date_tag(item.get("temporal") or {}, windows=windows)
        meta_bits = [f"Source: {url}", f"Status: {status}"]
        if (item.get("signals") or {}).get("text_truncated"):
            meta_bits.append("Text: start of page only")
        if facts := _facts_tag(item.get("source_facts") or {}):
            meta_bits.append(f"Facts: {facts}")
        if schema := _schema_facts_tag((item.get("signals") or {}).get("structured_facts") or {}):
            meta_bits.append(f"Schema: {schema}")
        body = ""
        if item.get("provider") != "verify_api":
            doc = store.get_cached_document(url, allow_expired=True)
            if doc and doc.content_sha256 == item.get("content_sha256"):
                body = (doc.content_markdown or doc.content_text).strip()
        if not body:
            body = (item.get("excerpt") or "").strip()
        block = [f"## [{idx}] {title}", "", "> " + " · ".join(meta_bits)]
        if body:
            block.extend(["", body])
        sections.append("\n".join(block))
    if redirects := hops.get("redirects") or []:
        sections.append(
            "### Redirects\n"
            + "\n".join(f"- {r.get('from_url')} → {r.get('to_url')}" for r in redirects[:8])
        )
    if browser := hops.get("needs_browser") or []:
        sections.append(
            "### Needs browser\n"
            + "\n".join(f"- {r.get('url')} [{r.get('code')}]" for r in browser[:8])
        )
    if failed := hops.get("failed") or []:
        sections.append(
            "### Failed\n" + "\n".join(f"- {r.get('url')} [{r.get('code')}]" for r in failed[:8])
        )
    header = f"Verified {len(results)} result(s) · {cov.get('elapsed_ms', 0) / 1000:.1f} s" + (
        f" · handle: {evid}" if evid else ""
    )
    return header + "\n\n" + "\n\n---\n\n".join(sections)


def _format_text(command: str, result: dict) -> str:
    """Format a CLI command payload into clean, human-readable terminal lines."""
    hops = result.get("next_hops") or {}
    windows = hops.get("temporality", "live_window") == "live_window"
    if command == "doctor":
        return _format_doctor(result)
    if command == "inspect":
        return _format_inspect(result)
    if command == "verify":
        windows = hops.get("temporality") == "live_window" or bool(hops.get("expired"))
    if command in {"setup", "clear-cache"}:
        return json.dumps(result, ensure_ascii=False, indent=2)

    diag = result.get("saturation_diagnosis") or {}
    cov = result.get("coverage") or {}
    lines = []
    if diag:
        valid = diag.get("valid_count", 0)
        mode = "lexical" if cov.get("scoring_mode") == "lexical_fallback" else "neural"
        head = (
            f"{diag.get('status')} · {valid} result{'s' if valid != 1 else ''} kept "
            f"(target {diag.get('target_yield')}) · {cov.get('elapsed_ms', 0) / 1000:.1f} s · "
            f"{mode} scoring"
        )
        lines.append(head)
        if diag.get("status") != "satisfied":
            if valid >= (diag.get("target_yield") or 0):
                lines.append("why: the results come from one site; widen for other sources")
            elif why := _BOTTLENECKS.get(diag.get("bottleneck_reason") or ""):
                lines.append(f"why: {why}")
    for idx, item in enumerate(result.get("results", []), 1):
        hop_note = (
            f" [2-hop from {item['discovered_from']}]"
            if item.get("hop") == 1 and item.get("discovered_from")
            else ""
        )
        lines.append(f"\n[{idx}] {_one_line(item.get('title'), 110)}{hop_note}")
        lines.append(f"    {item.get('final_url') or item.get('url')}")
        tag = _date_tag(item.get("temporal") or {}, windows=windows)
        lines.append(f"    {tag} · via {item.get('provider')}")
        if facts := _facts_tag(item.get("source_facts") or {}):
            lines.append(f"    source says: {facts}")
        for term, note in list((item.get("version_trace") or {}).items())[:3]:
            lines.append(f"    page shows: {term} {note}")
        if excerpt := _one_line(item.get("excerpt"), 180):
            lines.append(f"    {excerpt}")
    if command == "verify":
        for label, key in (
            ("expired", "expired"),
            ("needs browser", "needs_browser"),
            ("failed", "failed"),
        ):
            rows = hops.get(key) or []
            if rows:
                lines.append(
                    f"\n{label} ({len(rows)}): " + ", ".join(r.get("url", "") for r in rows[:5])
                )
    if not result.get("results"):
        lines.append("\nNo result passed the checks yet.")
    answered = list(dict.fromkeys(cov.get("providers_ok") or []))
    codes = {
        a["provider"]: a.get("error_code") or a.get("status")
        for a in cov.get("attempts") or []
        if a.get("status") not in {"ok", "skipped"}
    }
    silent = [
        f"{name} ({codes.get(name, 'error')})"
        for name in dict.fromkeys(cov.get("providers_failed") or [])
        if name not in answered
    ]
    stopped = {
        a["provider"]
        for a in cov.get("attempts") or []
        if a.get("status") == "skipped" and a["provider"] not in answered
    }
    if answered or silent or stopped:
        line = f"\nsources: {len(answered)} answered"
        if stopped:
            line += f", {len(stopped)} stopped at the time limit"
        if silent:
            line += f", no answer from {', '.join(silent)}"
        lines.append(line)
    terms = (result.get("emergent_signals") or {}).get("discovered_terms") or []
    names = [
        t.get("canonical_local") or t.get("canonical_en")
        for t in terms
        if t.get("canonical_local") or t.get("canonical_en")
    ]
    if names:
        lines.append(f"related terms: {', '.join(names[:5])}")
    fid, evid = result.get("frontier_id"), result.get("evidence_id")
    if fid:
        lines.append(f"handles: {fid} (search) · {evid} (evidence)")
        if diag.get("status") != "satisfied":
            lines.append(f"next: prism-search expand {fid}")
        lines.append(f"read: prism-search inspect {evid} --view passages")
    elif evid:
        lines.append(f"handle: {evid} · read: prism-search inspect {evid} --view passages")
    return "\n".join(lines)


async def _doctor(runtime: Runtime, *, live: bool) -> dict:
    from importlib.util import find_spec

    from prism_search.browser import detect_browser_backend
    from prism_search.providers import build_providers, disabled_sources
    from prism_search.providers.base import ProviderQuery, run_providers_quorum
    from prism_search.regions import list_region_codes, load_region_pack

    providers = build_providers()
    regions = [load_region_pack(code).code for code in list_region_codes()]
    result = {
        "regions": regions,
        "cache": runtime.store.stats(),
        "neural_extra_installed": find_spec("fastembed") is not None,
        "model_prewarmed": runtime.embedder.prewarmed,
        "scoring_mode": runtime.embedder.effective_scoring_mode,
        "browser": detect_browser_backend(),
        "providers": {
            name: "benched" if runtime.store.is_benched(name) else "registered"
            for name in providers
        }
        | {name: "disabled" for name in sorted(disabled_sources())},
    }
    if live:
        query = ProviderQuery(query="wikipedia", region=load_region_pack(), langs=["en"], limit=1)
        _, _, attempts = await run_providers_quorum(
            list(providers.values()), query, health=runtime.store, quorum_hits=len(providers) + 1
        )
        result["attempts"] = [att.model_dump(exclude_none=True) for att in attempts]
    return result


def _stdin_is_tty() -> bool:
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError):
        return True


_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'`]+")


def _extract_urls_from_text(text: str) -> list[str]:
    extracted: list[str] = []
    for line in text.splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        matches = _URL_IN_TEXT_RE.findall(cleaned)
        if not matches:
            extracted.append(cleaned)
            continue
        for raw in matches:
            url = raw.rstrip(".,;:!?'\"]>}")
            while url.endswith(")") and url.count(")") > url.count("("):
                url = url[:-1].rstrip(".,;:!?'\"]>}")
            if url:
                extracted.append(url)
    return extracted


def _collect_verify_urls(
    positional: list[str] | None,
    extra_urls: list[str] | None,
    read_stdin: bool,
) -> list[str]:
    from prism_search.contracts import ErrorCode, PrismError

    urls = [
        u.strip()
        for u in [*(positional or []), *(extra_urls or [])]
        if isinstance(u, str) and u.strip()
    ]
    if read_stdin or (not urls and not _stdin_is_tty()):
        raw = sys.stdin.read().strip()
        if raw:
            if raw[0] in {"{", "["}:
                try:
                    data = json.loads(raw)
                except ValueError as exc:
                    raise PrismError(ErrorCode.BAD_INPUT, "Invalid JSON on stdin") from exc
                if isinstance(data, dict) and isinstance(data.get("results"), list):
                    urls.extend(
                        row["url"].strip()
                        for row in data["results"]
                        if isinstance(row, dict)
                        and isinstance(row.get("url"), str)
                        and row["url"].strip()
                    )
                elif isinstance(data, list):
                    urls.extend(u.strip() for u in data if isinstance(u, str) and u.strip())
                else:
                    raise PrismError(
                        ErrorCode.BAD_INPUT,
                        "JSON stdin must contain a results array or a list of URL strings",
                    )
            else:
                urls.extend(_extract_urls_from_text(raw))
    deduped = list(dict.fromkeys(urls))
    if not deduped:
        raise PrismError(
            ErrorCode.BAD_INPUT,
            "No URLs provided.",
            hint="Pass URLs as arguments or pipe them on stdin.",
        )
    return deduped


async def _run(args: dict) -> int:
    command = args.pop("command")
    output_format = _resolve_format(args.pop("output_format", "auto"), command=command)
    runtime = Runtime(ephemeral=args.pop("ephemeral", False))
    try:
        if command == "doctor":
            result = await _doctor(runtime, **args)
        elif command == "setup":
            from prism_search.skill_install import detected_clients, install_skills

            result = {"ok": True}
            if not args["model_only"]:
                installed = install_skills(args["client"], force=args.get("force", False))
                result["skills"] = installed
                result["ok"] = all(
                    row["status"] in {"installed", "already_installed", "updated"}
                    for row in installed
                )
                if not args["client"]:
                    found = detected_clients()
                    result["skill_detected"] = found
                    result["skill_detail"] = (
                        "No skill installed. Choose a client with --client NAME"
                        + (f" ({', '.join(found)} detected)" if found else "")
                        + ", or use --client detected for every detected client."
                    )
                elif not installed:
                    result["skill_detail"] = (
                        "No client directories detected. Select one with --client."
                    )
            if not args["skill_only"]:
                ready = runtime.embedder.warmup()
                result.update(model_ready=ready, scoring_mode=runtime.embedder.scoring_mode)
                if not ready:
                    result["ok"] = result["ok"] and runtime.embedder.load_error is None
                    result["detail"] = runtime.embedder.load_error or (
                        "Lexical search is available. Install prism-search[neural] and enable "
                        "neural scoring to prewarm the model."
                    )
        elif command == "clear-cache":
            runtime.store.clear_cache()
            result = {"cleared": True}
        elif command == "verify":
            urls = _collect_verify_urls(
                args.pop("urls", None),
                args.pop("extra_urls", None),
                args.pop("read_stdin", False),
            )
            render = args.pop("render", None)
            payload = {"urls": urls, **{k: v for k, v in args.items() if v is not None}}
            result = await runtime.call("verify_urls", payload, render=render)
        else:
            name = {
                "search": "search_frontier",
                "expand": "expand_frontier",
                "similar": "find_similar",
                "inspect": "inspect_evidence",
            }[command]
            result = await runtime.call(name, {k: v for k, v in args.items() if v is not None})
        if output_format == "table":
            print(_format_verify_table(result))
        elif output_format == "markdown":
            print(_format_verify_markdown(result, runtime.store))
        elif output_format == "text":
            print(_format_text(command, result))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.stdout.flush()
        return int(result.get("ok") is False)
    finally:
        runtime.close()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with contextlib.suppress(AttributeError, ValueError, OSError):
                stream.reconfigure(encoding="utf-8", errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    # Accept a quoted goal directly, including after global --ephemeral.
    first = next((i for i, token in enumerate(argv) if token != "--ephemeral"), None)
    if first is not None and not argv[first].startswith("-") and argv[first] not in COMMANDS:
        argv.insert(first, "search")
    parser = _parser()
    if not argv:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    if args.command == "setup" and args.model_only and args.client:
        parser.error("--model-only cannot be combined with --client")
    if args.command == "serve":
        from prism_search.server import serve

        asyncio.run(serve(ephemeral=args.ephemeral, mode=args.mode))
        return 0
    from prism_search.contracts import PrismError

    text_errors = _resolve_format(getattr(args, "output_format", "auto"), command=args.command) in {
        "text",
        "table",
        "markdown",
    }
    try:
        return asyncio.run(_run(vars(args)))
    except PrismError as exc:
        _print_error(exc.to_dict(), text=text_errors)
        return 1
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # The reader (for example `head`) closed the pipe. Stop quietly.
        _silence_stdout()
        return 0
    except OSError as exc:
        if sys.platform == "win32" and exc.errno in {errno.EPIPE, errno.EINVAL}:
            _silence_stdout()
            return 0
        if os.environ.get("PRISM_DEBUG") == "1":
            raise
        _print_error(
            {
                "code": "INTERNAL_ERROR",
                "message": type(exc).__name__,
                "hint": "Run again with PRISM_DEBUG=1 to see the traceback.",
            },
            text=text_errors,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        if os.environ.get("PRISM_DEBUG") == "1":
            raise
        _print_error(
            {
                "code": "INTERNAL_ERROR",
                "message": type(exc).__name__,
                "hint": "Run again with PRISM_DEBUG=1 to see the traceback.",
            },
            text=text_errors,
        )
        return 1


_VERIFY_HELP = """usage: prism-verify [--ephemeral] [URL ...] [options]
       prism-verify serve [--ephemeral] [--mode full|search|verify]
       prism-verify inspect HANDLE [--view document|passages|expired|coverage]

Fetch and verify URLs in parallel, expand hub pages 2-hop, enrich live GitHub/registry
facts, filter expired pages, and print a structured evidence table or JSON.

examples:
  prism-verify https://github.com/encode/httpx https://pypi.org/project/httpx/ --goal "httpx license" --format table
  prism-search "Seoul AI hackathon" --region kr --live --format json | prism-verify --stdin --must-be-active
  prism-verify serve   # MCP stdio server exposing verify_urls and inspect_evidence

Run `prism-verify --help` for all verification flags."""


def verify_main(argv: list[str] | None = None) -> int:
    """Dedicated CLI entrypoint for parallel URL verification (`prism-verify`)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(_VERIFY_HELP)
        return 0
    if "--version" in args or "-V" in args:
        return main(["--version"])
    first = next((i for i, token in enumerate(args) if token != "--ephemeral"), None)
    if first is not None and args[first] == "serve":
        if not any(a == "--mode" or a.startswith("--mode=") for a in args):
            args.insert(first + 1, "--mode")
            args.insert(first + 2, "verify")
        return main(args)
    if first is not None and args[first] == "inspect":
        return main(args)
    insert_at = first if first is not None else len(args)
    args.insert(insert_at, "verify")
    return main(args)


def _resolve_format(value: str, *, command: str | None = None) -> str:
    if value != "auto":
        return value
    try:
        if sys.stdout.isatty():
            return "table" if command == "verify" else "text"
        return "json"
    except (AttributeError, ValueError):
        return "json"


def _print_error(error: dict, *, text: bool) -> None:
    if text:
        lines = [f"error: {error.get('message')} [{error.get('code')}]"]
        if hint := error.get("hint"):
            lines.append(f"hint: {hint}")
        if wait := error.get("retry_after_s"):
            lines.append(f"retry after: {wait} s")
        print("\n".join(lines), file=sys.stderr)
    else:
        print(json.dumps({"ok": False, "error": error}, ensure_ascii=False), file=sys.stderr)


def _silence_stdout() -> None:
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except (OSError, ValueError):
        pass


if __name__ == "__main__":
    raise SystemExit(main())
