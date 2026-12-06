"""Safe async page fetcher with Region URL rewriting, SSRF guard, trafilatura & chunking."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import io
import json
import re
import sys
import time
import warnings
from collections import Counter
from html import escape
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import etree
from lxml import html as lxml_html

from prism_search import CLIENT_USER_AGENT
from prism_search.contracts import (
    ErrorCode,
    FetchedDocument,
    PassageChunk,
    PrismError,
)
from prism_search.regions import RegionPack
from prism_search.security import (
    MAX_REDIRECTS,
    MAX_RESPONSE_BYTES,
    classify_wall_or_spa,
    is_binary_content_type,
    is_pdf_content_type,
    public_destination,
    scrub_url_credentials,
)

# trafilatura imports urllib3.contrib.socks via its unused downloader module, which
# emits DependencyWarning when PySocks is absent; we only use trafilatura.extract().
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message="SOCKS support in urllib3")
    import trafilatura  # noqa: E402
from prism_search.signals import extract_document_signals
from prism_search.temporal import extract_temporal_facts

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    # Replaced per request by the Region Pack language (see _accept_language_for_region).
    "Accept-Language": "en-US,en;q=0.9",
}


def chunk_text(
    text: str,
    *,
    target_chars: int = 900,
    overlap_chars: int = 180,
    max_chunks: int = 24,
) -> list[PassageChunk]:
    """Split clean document text into overlapping semantic passages with exact char spans."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= target_chars:
        return [PassageChunk(chunk_idx=0, char_start=0, char_end=len(cleaned), text=cleaned)]

    chunks: list[PassageChunk] = []
    start = 0
    idx = 0
    n = len(cleaned)
    step_min = max(120, target_chars - overlap_chars)

    while start < n and idx < max_chunks:
        end = min(n, start + target_chars)
        if end < n:
            # Prefer breaking on paragraph or sentence boundary near end
            window = cleaned[start + int(target_chars * 0.6) : end]
            break_pos = -1
            for sep in ("\n\n", "\n", ". ", "다. ", "요. ", "。"):
                pos = window.rfind(sep)
                if pos != -1:
                    break_pos = start + int(target_chars * 0.6) + pos + len(sep)
                    break
            if break_pos > start + 100:
                end = break_pos
            elif (
                end > start + 100 and not cleaned[end - 1].isspace() and not cleaned[end].isspace()
            ):
                ws_win = cleaned[start + int(target_chars * 0.8) : end]
                for idx_rev, ch in enumerate(reversed(ws_win), 1):
                    if ch.isspace():
                        end = end - idx_rev
                        break

        snippet = cleaned[start:end].strip()
        if snippet:
            chunks.append(
                PassageChunk(
                    chunk_idx=idx,
                    char_start=start,
                    char_end=end,
                    text=snippet,
                )
            )
            idx += 1

        if end >= n:
            break
        next_start = min(end, max(start + step_min, end - overlap_chars))
        if start < next_start < end and not cleaned[next_start - 1].isspace():
            lookback_start = max(start + 1, next_start - 40)
            for pos in range(next_start - 1, lookback_start - 1, -1):
                if cleaned[pos].isspace():
                    if pos + 1 > start:
                        next_start = pos + 1
                    break
        if next_start <= start:
            break
        start = next_start

    return chunks


# Full article heuristics run only on modest DOMs. Larger pages use structural text extraction.
_FAST_PATH_MARKUP = 96 * 1024
_FAST_PATH_NODES = 1500
_MAX_ANALYSIS_CHARS = 128 * 1024
_MAX_LINKS = 4096
_DATE_META = {
    "article:published_time",
    "og:published_time",
    "datepublished",
    "pubdate",
    "publication_date",
    "citation_publication_date",
    "citation_date",
    "dc.date",
    "dc.date.issued",
    "dcterms.issued",
}


_ACCEPT_LANGUAGE_BY_REGION: dict[str, str] = {
    "kr": "ko-KR,ko;q=0.9,en-US;q=0.6,en;q=0.5",
    "jp": "ja-JP,ja;q=0.9,en-US;q=0.6,en;q=0.5",
    "eu": "en-GB,en;q=0.9,de;q=0.8,fr;q=0.8",
    "us": "en-US,en;q=0.9",
    "global": "en-US,en;q=0.9",
}


def _accept_language_for_region(region: RegionPack) -> str:
    return _ACCEPT_LANGUAGE_BY_REGION.get(region.code, "en-US,en;q=0.9")


_GENERIC_SCHEMA_TYPES = frozenset(
    {
        "WebSite",
        "WebPage",
        "Organization",
        "BreadcrumbList",
        "ImageObject",
        "SearchAction",
        "ReadAction",
        "EntryPoint",
        "ListItem",
        "Thing",
    }
)


def _schema_types(node: dict) -> list[str]:
    raw = node.get("@type")
    if isinstance(raw, str) and raw.strip():
        return [raw.strip().rsplit("/", 1)[-1]]
    if isinstance(raw, list):
        return [t.strip().rsplit("/", 1)[-1] for t in raw if isinstance(t, str) and t.strip()]
    return []


def _format_schema_address(addr: object) -> str:
    if isinstance(addr, str):
        return " ".join(addr.split())[:100]
    if isinstance(addr, dict):
        if (name := addr.get("name")) and isinstance(name, str) and name.strip():
            return " ".join(name.split())[:100]
        parts = [
            str(addr[k]).strip()
            for k in ("addressLocality", "addressRegion", "addressCountry")
            if isinstance(addr.get(k), str) and addr[k].strip()
        ]
        if parts:
            return ", ".join(parts)[:100]
        if isinstance(addr.get("address"), (dict, str)):
            return _format_schema_address(addr["address"])
    return ""


def _extract_schema_facts(nodes: list[dict]) -> dict[str, str | int | float | bool]:
    """Extract universal W3C schema.org JSON-LD facts (offers, ratings, location, version)."""
    facts: dict[str, str | int | float | bool] = {}
    generic_type: str | None = None
    for node in nodes:
        for t in _schema_types(node):
            if t not in _GENERIC_SCHEMA_TYPES and "schema_type" not in facts:
                facts["schema_type"] = t
            elif generic_type is None:
                generic_type = t
        if "offers" not in node:
            pass
        else:
            raw_offers = node["offers"]
            offers = raw_offers if isinstance(raw_offers, list) else [raw_offers]
            for offer in offers:
                if not isinstance(offer, dict):
                    continue
                price_val = (
                    offer.get("price") if offer.get("price") is not None else offer.get("lowPrice")
                )
                if "price" not in facts and price_val not in (None, ""):
                    if isinstance(price_val, (int, float)) and not isinstance(price_val, bool):
                        facts["price"] = price_val
                    elif isinstance(price_val, str) and price_val.strip():
                        facts["price"] = price_val.strip()[:32]
                if "currency" not in facts and isinstance(offer.get("priceCurrency"), str):
                    cur = offer["priceCurrency"].strip()
                    if cur:
                        facts["currency"] = cur[:12]
                if "availability" not in facts and isinstance(offer.get("availability"), str):
                    avail = offer["availability"].strip().rsplit("/", 1)[-1]
                    if avail:
                        facts["availability"] = avail[:40]
                if "price" in facts:
                    break
        agg = node.get("aggregateRating")
        if isinstance(agg, dict):
            if "rating" not in facts and agg.get("ratingValue") not in (None, ""):
                rv = agg["ratingValue"]
                if isinstance(rv, (int, float)) and not isinstance(rv, bool):
                    facts["rating"] = rv
                elif isinstance(rv, str) and rv.strip():
                    facts["rating"] = rv.strip()[:16]
            cnt = (
                agg.get("ratingCount")
                if agg.get("ratingCount") is not None
                else agg.get("reviewCount")
            )
            if "review_count" not in facts and cnt not in (None, ""):
                if isinstance(cnt, int) and not isinstance(cnt, bool):
                    facts["review_count"] = cnt
                elif isinstance(cnt, str) and cnt.strip().isdigit():
                    facts["review_count"] = int(cnt.strip())
        if "location" not in facts:
            loc = _format_schema_address(node.get("location")) or _format_schema_address(
                node.get("address")
            )
            if loc:
                facts["location"] = loc
        if "author" not in facts and node.get("author") is not None:
            auth = node["author"]
            if isinstance(auth, list) and auth:
                auth = auth[0]
            if (
                isinstance(auth, dict)
                and isinstance(auth.get("name"), str)
                and auth["name"].strip()
            ):
                facts["author"] = " ".join(auth["name"].split())[:80]
            elif isinstance(auth, str) and auth.strip():
                facts["author"] = " ".join(auth.split())[:80]
        if "updated_at" not in facts and isinstance(node.get("dateModified"), str):
            dm = node["dateModified"].strip()
            if dm:
                facts["updated_at"] = dm[:10] if len(dm) >= 10 and dm[4:5] == "-" else dm[:32]
        if "software_version" not in facts and isinstance(node.get("softwareVersion"), str):
            sv = node["softwareVersion"].strip()
            if sv:
                facts["software_version"] = sv[:40]
    if "schema_type" not in facts and generic_type:
        facts["schema_type"] = generic_type
    return facts


def _article_metadata(
    tree,
) -> tuple[
    str, str | None, list[tuple[str | None, str | None]], dict[str, str | int | float | bool]
]:
    """Read explicit title/date/event-range/schema.org fields from metadata."""
    title = date = ""
    event_ranges: list[tuple[str | None, str | None]] = []
    schema_nodes: list[dict] = []
    for tag in tree.iter("meta"):
        key = (tag.get("property") or tag.get("name") or tag.get("itemprop") or "").casefold()
        value = (tag.get("content") or "").strip()
        if (
            key in {"og:title", "twitter:title", "citation_title", "headline", "dc.title"}
            and not title
        ):
            title = value
        if key in _DATE_META and not date:
            date = value
    if not date:
        date = tree.xpath('string((//time[@itemprop="datePublished" or @pubdate]/@datetime)[1])')
    for script in tree.xpath('//script[@type="application/ld+json"]'):
        data = script.text or ""
        if not data or len(data) > _FAST_PATH_MARKUP:
            continue
        try:
            decoded = json.loads(data)
        except (ValueError, RecursionError):
            continue
        nodes = decoded if isinstance(decoded, list) else [decoded]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            schema_nodes.append(node)
            if isinstance(node.get("@graph"), list):
                nodes.extend(node["@graph"])
            if not date and isinstance(node.get("datePublished"), str):
                date = node["datePublished"].strip()
            if not title and isinstance(node.get("headline"), str):
                title = node["headline"].strip()
            start = node.get("startDate")
            end = node.get("endDate") or node.get("validThrough")
            if isinstance(start, str) or isinstance(end, str):
                s_val = start.strip() if isinstance(start, str) and start.strip() else None
                e_val = end.strip() if isinstance(end, str) and end.strip() else None
                if s_val or e_val:
                    event_ranges.append((s_val, e_val))
    title = title or tree.xpath("string((//title)[1])") or tree.xpath("string((//h1)[1])")
    structured_facts = _extract_schema_facts(schema_nodes) if schema_nodes else {}
    return " ".join(title.split())[:300], date or None, event_ranges, structured_facts


_UI_CHROME_ROLES = (
    "navigation",
    "banner",
    "search",
    "menubar",
    "menu",
    "toolbar",
    "contentinfo",
    "dialog",
    "tooltip",
)
_UI_CHROME_TOKENS = frozenset(
    {
        "nav",
        "navbar",
        "navigation",
        "menu",
        "breadcrumb",
        "breadcrumbs",
        "sidebar",
        "toolbar",
        "skip",
        "skiplink",
        "tooltip",
        "cookie",
        "banner",
        "masthead",
        "gnb",
        "lnb",
        "snb",
        "topbar",
        "share",
        "social",
        "button",
        "btn",
        "modal",
        "popup",
        "drawer",
        "consent",
        "dialog",
        "backdrop",
        "dropdown",
    }
)
_UI_CHROME_TOKEN_PAIRS = (
    ("sr", "only"),
    ("visually", "hidden"),
    ("lang", "select"),
    ("lang", "switch"),
    ("lang", "picker"),
    ("language", "select"),
    ("language", "switch"),
    ("cookie", "banner"),
    ("cookie", "consent"),
)
_UI_CHROME_KEEP_TAGS = frozenset({"main", "article", "body", "html"})
_LINK_PREVIEW_SECTION_TOKENS = frozenset({"nearby", "related", "recommended"})
_UI_CHROME_MIN_TEXT = 200
_TOKEN_SPLIT_RE = re.compile(r"[\s\-_]+")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _element_tokens(element) -> set[str]:
    raw = f"{element.get('class') or ''} {element.get('id') or ''}"
    raw = _CAMEL_BOUNDARY_RE.sub(" ", raw)
    return {token for token in _TOKEN_SPLIT_RE.split(raw.lower()) if token}


def _text_len(element) -> int:
    return sum(len(part) for part in element.itertext())


def _chrome_candidates(tree, total: int) -> list:
    """Collect navigation and UI chrome nodes that cannot hold the page content.

    Navigation landmarks (``nav`` and ARIA navigation roles) are always candidates. Other
    matches (forms, hidden nodes, page-level header/footer/aside, generic UI class or id tokens)
    are skipped when they hold most of the page text: some sites wrap the whole page in a
    ``<form>`` or give the content container a class such as ``menu``.
    """
    role_selector = " or ".join(f'@role="{role}"' for role in _UI_CHROME_ROLES)
    content: set = set()
    for root in tree.xpath('//main | //article | //*[@role="main"]'):
        content.update(root.iter())
    limit = max(300, int(total * 0.4))
    candidates: list = []
    seen: set = set()

    def add(element, *, always: bool = False) -> None:
        if element in seen or not isinstance(element.tag, str):
            return
        if element.tag in _UI_CHROME_KEEP_TAGS or element.get("role") == "main":
            return
        if element.getparent() is None or element.xpath(
            './/main | .//article | .//*[@role="main"]'
        ):
            return
        if not always and _text_len(element) > limit:
            return
        seen.add(element)
        candidates.append(element)

    for element in tree.xpath(f"//nav | //*[{role_selector}]"):
        add(element, always=True)
    for element in tree.xpath(
        '//*[@hidden] | //*[@aria-hidden="true"] | //form | //button | //select'
        " | //input | //textarea | //label | //header | //footer | //aside"
    ):
        if element.tag in {"header", "footer", "aside"} and element in content:
            continue
        add(element)
    for element in tree.iter():
        if not isinstance(element.tag, str) or element in seen:
            continue
        tokens = _element_tokens(element)
        if not tokens:
            continue
        matched = bool(tokens & _UI_CHROME_TOKENS) or any(
            first in tokens and second in tokens for first, second in _UI_CHROME_TOKEN_PAIRS
        )
        if not matched and element not in content and tokens & {"header", "footer"}:
            matched = True
        if matched:
            add(element)
    return candidates


def _drop_ui_chrome(tree) -> None:
    """Remove site navigation, forms and generic UI chrome before text extraction.

    Keeps the tree unchanged when the removal would leave less than ``_UI_CHROME_MIN_TEXT``
    characters of a page that had more.
    """
    total = _text_len(tree)
    candidates = _chrome_candidates(tree, total)
    chosen = set(candidates)
    top = [el for el in candidates if not any(a in chosen for a in el.iterancestors())]
    removed = sum(_text_len(el) for el in top)
    min_remaining = (
        _UI_CHROME_MIN_TEXT if total > _UI_CHROME_MIN_TEXT else max(1, int(total * 0.25))
    )
    if total - removed < min_remaining:
        return
    for element in top:
        element.drop_tree()


def _drop_link_previews(tree) -> None:
    """Keep linked cards out of page evidence after their links have been collected."""
    section_selector = './/section | .//aside | .//*[@role="complementary"]'
    card_selector = './/li/a[@href and not(starts-with(@href, "#"))][div or article or section]'
    for scope in tree.xpath('//main | //article | //*[@role="main"]'):
        cards = {
            card
            for section in scope.xpath(section_selector)
            if _element_tokens(section) & _LINK_PREVIEW_SECTION_TOKENS
            for card in section.xpath(card_selector)
        }
        if (
            cards
            and _text_len(scope) - sum(_text_len(card) for card in cards) >= _UI_CHROME_MIN_TEXT
        ):
            for card in cards:
                card.drop_tree()


_MAX_PDF_PAGES = 40
# Text extraction time grows with the size of a page's decoded content stream, including Form
# XObjects invoked via ``/Name Do``, and a parsing thread cannot be cancelled. Skip oversized
# pages and stop when the total or the clock runs out.
_MAX_PDF_PAGE_CONTENT_BYTES = 2 * 1024 * 1024
_MAX_PDF_TOTAL_CONTENT_BYTES = 12 * 1024 * 1024
_MAX_PDF_PARSE_SECONDS = 4.0
_MAX_PDF_XOBJECT_DEPTH = 8
_MAX_PDF_XOBJECTS = 64
_PDF_DO_REF_RE = re.compile(rb"/([A-Za-z0-9_.+-]+)\s+Do\b")
_PDF_DATE_RE = re.compile(r"(?:D:)?(\d{4})(\d{2})?(\d{2})?")


def _clean_md_inline(text: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", text or "").strip()


def _inline_to_markdown(el, base_url: str) -> str:
    if isinstance(el, str):
        return el
    tag = (el.tag if isinstance(el.tag, str) else "").lower()
    if tag in {"script", "style", "noscript", "svg", "template"}:
        return ""
    if tag == "br":
        return "  \n"
    if tag == "code" and not any(a.tag == "pre" for a in el.iterancestors()):
        raw = "".join(el.itertext()).strip()
        if not raw:
            return ""
        ticks = "``" if "`" in raw else "`"
        return f"{ticks}{raw}{ticks}"
    if tag == "a":
        href = (el.get("href") or "").strip()
        label = _clean_md_inline(
            "".join(_inline_to_markdown(c, base_url) for c in _child_nodes(el))
        )
        if not label:
            label = _clean_md_inline("".join(el.itertext()))
        if not href or href.startswith(("#", "javascript:", "data:")):
            return label
        target = scrub_url_credentials(urljoin(base_url, href))
        return f"[{label}]({target})" if label else target
    inner = "".join(_inline_to_markdown(c, base_url) for c in _child_nodes(el))
    if tag in {"strong", "b"}:
        s = _clean_md_inline(inner)
        return f"**{s}**" if s else ""
    if tag in {"em", "i"}:
        s = _clean_md_inline(inner)
        return f"*{s}*" if s else ""
    return inner


def _child_nodes(el) -> list:
    nodes: list = []
    if el.text:
        nodes.append(el.text)
    for child in el:
        nodes.append(child)
        if child.tail:
            nodes.append(child.tail)
    return nodes


def _code_lang(el) -> str:
    for node in (el, *el.xpath("./code")):
        cls = node.get("class") or ""
        m = re.search(r"(?:language|lang)-([A-Za-z0-9_+-]+)", cls)
        if m:
            return m.group(1)
    return ""


def _table_to_markdown(table_el, base_url: str) -> str:
    rows: list[list[str]] = []
    has_header = False
    for tr in table_el.xpath(".//tr"):
        if tr.xpath("ancestor::table[1]")[0] is not table_el:
            continue
        cells = [c for c in tr if isinstance(c.tag, str) and c.tag.lower() in {"th", "td"}]
        if not cells:
            continue
        if not rows and any(c.tag.lower() == "th" for c in cells):
            has_header = True
        row_cells = [
            _clean_md_inline(
                "".join(_inline_to_markdown(n, base_url) for n in _child_nodes(c))
            ).replace("|", "\\|")
            for c in cells
        ]
        if any(row_cells):
            rows.append(row_cells)
    if not rows:
        return ""
    cols = max(len(r) for r in rows)
    padded = [r + [""] * (cols - len(r)) for r in rows]
    header = padded[0] if has_header else [f"Col {i + 1}" for i in range(cols)]
    body = padded[1:] if has_header else padded
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * cols) + " |",
    ]
    for r in body:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _block_to_markdown(el, base_url: str, depth: int = 0) -> list[str]:
    tag = (el.tag if isinstance(el.tag, str) else "").lower()
    if not tag or tag in {"script", "style", "noscript", "svg", "template"}:
        return []
    if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        level = int(tag[1])
        text = _clean_md_inline("".join(_inline_to_markdown(n, base_url) for n in _child_nodes(el)))
        return [f"{'#' * level} {text}"] if text else []
    if tag == "pre":
        code_text = "".join(el.itertext()).strip("\n")
        if not code_text.strip():
            return []
        lang = _code_lang(el)
        fence = "````" if "```" in code_text else "```"
        return [f"{fence}{lang}\n{code_text}\n{fence}"]
    if tag == "table":
        tbl = _table_to_markdown(el, base_url)
        return [tbl] if tbl else []
    if tag in {"ul", "ol"}:
        items: list[str] = []
        indent = "  " * depth
        for idx, li in enumerate(el, 1):
            if not isinstance(li.tag, str) or li.tag.lower() != "li":
                continue
            prefix = f"{idx}." if tag == "ol" else "-"
            parts: list[str] = []
            sublists: list[str] = []
            if li.text and li.text.strip():
                parts.append(li.text.strip())
            for child in li:
                ctag = (child.tag if isinstance(child.tag, str) else "").lower()
                if ctag in {"ul", "ol"}:
                    sublists.extend(_block_to_markdown(child, base_url, depth + 1))
                else:
                    parts.append(_clean_md_inline(_inline_to_markdown(child, base_url)))
                if child.tail and child.tail.strip():
                    parts.append(child.tail.strip())
            line = _clean_md_inline(" ".join(p for p in parts if p))
            if line:
                items.append(f"{indent}{prefix} {line}")
            items.extend(sublists)
        return ["\n".join(items)] if items else []
    if tag == "blockquote":
        # Convert the children, not the element: _tree_to_markdown(el) would reach this branch again.
        inner = _join_markdown_blocks(_children_to_markdown(el, base_url, depth))
        if not inner:
            return []
        return ["\n".join(f"> {line}" if line else ">" for line in inner.splitlines())]
    if tag == "hr":
        return ["---"]
    if tag == "p":
        text = _clean_md_inline("".join(_inline_to_markdown(n, base_url) for n in _child_nodes(el)))
        return [text] if text else []
    block_tags = {
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "pre",
        "table",
        "ul",
        "ol",
        "blockquote",
        "hr",
        "div",
        "section",
        "article",
        "main",
    }
    has_block_child = any(isinstance(c.tag, str) and c.tag.lower() in block_tags for c in el)
    if not has_block_child:
        text = _clean_md_inline("".join(_inline_to_markdown(n, base_url) for n in _child_nodes(el)))
        return [text] if text else []
    return _children_to_markdown(el, base_url, depth)


def _children_to_markdown(el, base_url: str, depth: int) -> list[str]:
    blocks: list[str] = []
    if el.text and el.text.strip():
        blocks.append(_clean_md_inline(el.text))
    for child in el:
        blocks.extend(_block_to_markdown(child, base_url, depth))
        if child.tail and child.tail.strip():
            blocks.append(_clean_md_inline(child.tail))
    return blocks


def _join_markdown_blocks(blocks: list[str]) -> str:
    joined = "\n\n".join(b for b in blocks if b and b.strip())
    return re.sub(r"\n{3,}", "\n\n", joined).strip()


def _tree_to_markdown(root, base_url: str) -> str:
    return _join_markdown_blocks(_block_to_markdown(root, base_url))


def _main_scopes(tree, url: str) -> list:
    host = (urlsplit(url).hostname or "").lower()
    if host in {"github.com", "www.github.com"}:
        readme = tree.xpath(
            '//article[contains(concat(" ", normalize-space(@class), " "), " markdown-body ")]'
        )
        if readme:
            return readme
    return (
        tree.xpath('//*[@role="main"]')
        or tree.xpath("//main[not(ancestor::main)]")
        or tree.xpath("//article[not(ancestor::article)]")
        or [tree]
    )


def _extract_markdown(tree, body_html: str, url: str, title: str, *, large: bool) -> str:
    md = ""
    if not large and body_html:
        md = (
            trafilatura.extract(
                body_html,
                url=url,
                output_format="markdown",
                include_comments=False,
                include_tables=True,
                include_links=True,
                include_formatting=True,
                favor_recall=True,
                with_metadata=False,
            )
            or ""
        ).strip()
    scopes = _main_scopes(tree, url)
    has_structured_table = any(
        len(tbl.xpath(".//tr")) >= 2 for scope in scopes for tbl in scope.xpath(".//table")
    )
    has_pre_block = any(
        bool("".join(pre.itertext()).strip()) for scope in scopes for pre in scope.xpath(".//pre")
    )
    lost_structure = (has_structured_table and "| ---" not in md) or (
        has_pre_block and "```" not in md
    )
    if not md or lost_structure:
        fallback_parts = [_tree_to_markdown(scope, url) for scope in scopes]
        fallback = "\n\n".join(p for p in fallback_parts if p)
        if fallback:
            md = fallback
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    if title and md:
        first_line = md.splitlines()[0].strip()
        if not first_line.startswith("#"):
            md = f"# {title}\n\n{md}"
    elif title and not md:
        md = f"# {title}"
    if len(md) > _MAX_ANALYSIS_CHARS:
        md = _cut_at_line(md, _MAX_ANALYSIS_CHARS)
    return md


def _cut_at_line(text: str, limit: int) -> str:
    """Keep the start of ``text`` up to ``limit`` characters, ending at a line break if one is near."""
    cut = text.rfind("\n", 0, limit)
    return text[: cut if cut > limit // 2 else limit].rstrip()


# Inline styles that hide text from a human reader while leaving it in the DOM: tiny or zero
# font size, near-zero opacity, hidden visibility, transparent text, clip hiding, zero-scale
# transforms, zero-size overflow-hidden boxes, or off-screen placement. Such text is a common
# carrier for instructions aimed at AI agents. Tab panels hidden with ``display:none`` or the
# ``hidden`` attribute are kept, because they often hold real content such as annual prices.
_CONCEALED_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:"
    r"font-size\s*:\s*(?:0{1,8}(?:\.0{1,6})?(?:px|pt|em|rem|%)?|(?:0?\.\d{1,6}|1)(?:px|pt)|0\.0\d{1,6}(?:em|rem))"
    r"\s*(?:!important\s*)?(?:;|$)"
    r"|opacity\s*:\s*0(?:\.0\d{0,6})?\s*(?:!important\s*)?(?:;|$)"
    r"|visibility\s*:\s*hidden\s*(?:!important\s*)?(?:;|$)"
    r"|color\s*:\s*(?:transparent|rgba\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*0(?:\.0{1,6})?\s*\))"
    r"\s*(?:!important\s*)?(?:;|$)"
    r"|clip-path\s*:\s*inset\(\s*100%"
    r"|clip\s*:\s*rect\(\s*0(?:px)?(?:\s*,\s*|\s+)0(?:px)?(?:\s*,\s*|\s+)0(?:px)?(?:\s*,\s*|\s+)0(?:px)?\s*\)"
    r"|transform\s*:\s*scale(?:3d|x|y)?\(\s*0(?:\.0{1,6})?(?:\s*,\s*0(?:\.0{1,6})?)*\s*\)"
    r"|(?:left|top|text-indent)\s*:\s*-\d{3,}(?:\.\d{1,6})?(?:px|em|rem)"
    r")",
    re.IGNORECASE,
)
_ZERO_WIDTH_RE = re.compile(
    r"(?:^|;)\s*width\s*:\s*0{1,8}(?:\.0{1,6})?(?:px|pt|em|rem|%)?\s*(?:!important\s*)?(?:;|$)",
    re.IGNORECASE,
)
_ZERO_HEIGHT_RE = re.compile(
    r"(?:^|;)\s*height\s*:\s*0{1,8}(?:\.0{1,6})?(?:px|pt|em|rem|%)?\s*(?:!important\s*)?(?:;|$)",
    re.IGNORECASE,
)
_OVERFLOW_HIDDEN_RE = re.compile(
    r"(?:^|;)\s*overflow(?:-[xy])?\s*:\s*hidden\s*(?:!important\s*)?(?:;|$)",
    re.IGNORECASE,
)


def _drop_concealed_text(tree) -> None:
    """Remove elements whose inline style hides their text from human readers."""
    for element in tree.xpath("//*[@style]"):
        if element.tag in {"html", "body"}:
            continue
        style = element.get("style") or ""
        if _CONCEALED_STYLE_RE.search(style) or (
            _ZERO_WIDTH_RE.search(style)
            and _ZERO_HEIGHT_RE.search(style)
            and _OVERFLOW_HIDDEN_RE.search(style)
        ):
            element.drop_tree()


def _read_page(
    html: str, url: str
) -> tuple[
    str,
    str,
    str | None,
    str,
    list[tuple[str | None, str | None]],
    dict[str, str | int | float | bool],
    str,
]:
    parser = lxml_html.HTMLParser(encoding="utf-8", no_network=True)
    tree = lxml_html.document_fromstring(html.encode("utf-8"), parser=parser)
    title, published_at, event_ranges, structured_facts = _article_metadata(tree)
    large = len(html) > _FAST_PATH_MARKUP or sum(1 for _ in tree.iter()) > _FAST_PATH_NODES
    for tag in tree.xpath("//script|//style|//noscript|//svg|//template|//head"):
        tag.drop_tree()
    _drop_concealed_text(tree)
    _drop_ui_chrome(tree)
    # Extract outbound links only after UI chrome removal so site headers/footers/navs do not leak.
    all_anchors: list[str] = []
    content_anchors: list[str] = []
    for tag in tree.iter("a"):
        if "href" not in tag.attrib:
            continue
        if len(all_anchors) >= _MAX_LINKS:
            break
        label = escape(" ".join(tag.itertext()))
        anchor_html = f'<a href="{escape(tag.get("href"), quote=True)}">{label}</a>'
        all_anchors.append(anchor_html)
        if not any(anc.tag in {"nav", "footer", "aside"} for anc in tag.iterancestors()):
            content_anchors.append(anchor_html)
    link_markup = "".join(content_anchors if content_anchors else all_anchors)
    _drop_link_previews(tree)
    text = ""
    body_html = ""
    if not large:
        # The parser may mutate its input. Keep the clean HTML for text & markdown passes.
        body_html = etree.tostring(tree, encoding="unicode", method="html")
        text = (
            trafilatura.extract(
                body_html,
                url=url,
                include_comments=False,
                include_tables=True,
                favor_recall=True,
                with_metadata=False,
            )
            or ""
        ).strip()
    if not text:
        for tag in tree.xpath("//nav|//footer"):
            tag.drop_tree()
        host = (urlsplit(url).hostname or "").lower()
        readme_scopes = (
            tree.xpath(
                '//article[contains(concat(" ", normalize-space(@class), " "), " markdown-body ")]'
            )
            if host in {"github.com", "www.github.com"}
            else []
        )
        readme_text = (
            "\n".join(
                part.strip() for scope in readme_scopes for part in scope.itertext() if part.strip()
            )
            if readme_scopes
            else ""
        )
        if len(readme_text) >= 120:
            text = readme_text
        else:
            scopes = (
                tree.xpath('//*[@role="main"]')
                or tree.xpath("//main[not(ancestor::main)]")
                or tree.xpath("//article[not(ancestor::article)]")
                or [tree]
            )
            text = "\n".join(
                part.strip() for scope in scopes for part in scope.itertext() if part.strip()
            )
    truncated = len(text) > _MAX_ANALYSIS_CHARS
    if truncated:
        text = _cut_at_line(text, _MAX_ANALYSIS_CHARS)
    markdown = _extract_markdown(tree, body_html, url, title, large=large) if text else ""
    return (
        title,
        text,
        published_at,
        link_markup,
        event_ranges,
        structured_facts,
        markdown,
        truncated,
    )


def extract_title_and_text(html: str, url: str) -> tuple[str, str, str | None]:
    """Extract clean article title, main body text, and explicit publication date."""
    title, text, published_at, *_ = _read_page(html, url)
    return title, text, published_at


def _parse_pdf_date(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    m = _PDF_DATE_RE.search(raw.strip())
    if not m:
        return None
    year = int(m.group(1))
    month = int(m.group(2) or "1")
    day = int(m.group(3) or "1")
    try:
        return dt.date(year, month, day).isoformat()
    except ValueError:
        return f"{year:04d}-01-01"


def _deref_pdf(obj: Any) -> Any:
    return obj.get_object() if hasattr(obj, "get_object") else obj


def _walk_form_xobjects(
    container: Any,
    stream_bytes: bytes,
    *,
    depth: int,
    seen_ids: set[int | tuple[int, int]],
    xobj_count: list[int],
    limit: int,
) -> int:
    """Measure decoded Form XObject bytes reachable from ``container``, weighted by ``Do`` calls."""
    if limit < 0 or depth > _MAX_PDF_XOBJECT_DEPTH:
        return max(1, limit + 1)
    if not hasattr(container, "get"):
        return 0
    resources = _deref_pdf(container.get("/Resources"))
    if not hasattr(resources, "get"):
        return 0
    xobjects = _deref_pdf(resources.get("/XObject"))
    if not hasattr(xobjects, "items"):
        return 0

    do_counts = Counter(_PDF_DO_REF_RE.findall(stream_bytes))
    added = 0
    raw_items = xobjects.raw_get if hasattr(xobjects, "raw_get") else None
    for key, val in xobjects.items():
        xobj_count[0] += 1
        if xobj_count[0] > _MAX_PDF_XOBJECTS:
            return limit + 1
        raw_ref = raw_items(key) if raw_items is not None else val
        obj = _deref_pdf(val)
        if not hasattr(obj, "get") or obj.get("/Subtype") != "/Form":
            continue
        idnum = getattr(raw_ref, "idnum", None)
        gen = getattr(raw_ref, "generation", 0)
        obj_key: int | tuple[int, int] = (int(idnum), int(gen)) if idnum is not None else id(obj)
        if obj_key in seen_ids:
            return limit + 1
        form_bytes = obj.get_data()
        key_bytes = str(key).lstrip("/").encode("latin-1", "ignore")
        calls = max(1, do_counts.get(key_bytes, 0))
        per_call_limit = max(0, (limit - added) // calls)
        nested = _walk_form_xobjects(
            obj,
            form_bytes,
            depth=depth + 1,
            seen_ids=seen_ids | {obj_key},
            xobj_count=xobj_count,
            limit=per_call_limit,
        )
        added += (len(form_bytes) + nested) * calls
        if added > limit:
            return limit + 1
    return added


def _pdf_page_work_bytes(page: Any) -> int:
    """Return decoded content + Form XObject bytes for a PDF page (fail-closed on errors)."""
    if not hasattr(page, "get_contents"):
        return 0
    try:
        contents = page.get_contents()
        raw = contents.get_data() if contents is not None else b""
        total = len(raw)
        if total > _MAX_PDF_PAGE_CONTENT_BYTES:
            return total
        return total + _walk_form_xobjects(
            page,
            raw,
            depth=0,
            seen_ids=set(),
            xobj_count=[0],
            limit=_MAX_PDF_PAGE_CONTENT_BYTES - total,
        )
    except Exception:  # noqa: BLE001 - fail closed when stream inspection errors
        return _MAX_PDF_PAGE_CONTENT_BYTES + 1


def extract_pdf_raw(data: bytes, *, clean_final: str = "") -> dict[str, Any]:
    """Extract bounded raw text and metadata from PDF bytes into a JSON-serializable dict."""
    from pypdf import PdfReader

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            reader = PdfReader(io.BytesIO(data), strict=False)
            if reader.is_encrypted and reader.decrypt("") == 0:
                raise PrismError(
                    ErrorCode.LOGIN_WALL,
                    f"Encrypted PDF at {clean_final}" if clean_final else "Encrypted PDF",
                    hint="The PDF requires a password. Use another source or open it manually.",
                    final_url=clean_final or None,
                )
            total_pages = len(reader.pages)
            meta = reader.metadata or {}
            pages_text: list[str] = []
            acc_chars = 0
            budget = _MAX_ANALYSIS_CHARS - 2000
            content_bytes = 0
            started = time.monotonic()
            truncated = total_pages > _MAX_PDF_PAGES
            for page in reader.pages[:_MAX_PDF_PAGES]:
                if time.monotonic() - started > _MAX_PDF_PARSE_SECONDS:
                    truncated = True
                    break
                page_bytes = _pdf_page_work_bytes(page)
                if page_bytes > _MAX_PDF_PAGE_CONTENT_BYTES:
                    truncated = True
                    continue
                content_bytes += page_bytes
                if content_bytes > _MAX_PDF_TOTAL_CONTENT_BYTES:
                    truncated = True
                    break
                raw_page = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", page.extract_text() or "")
                cleaned = re.sub(r"[ \t]+\n", "\n", raw_page)
                cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
                if not cleaned:
                    continue
                if acc_chars + len(cleaned) > budget:
                    remaining = max(0, budget - acc_chars)
                    if remaining >= 120:
                        pages_text.append(cleaned[:remaining].rstrip())
                    truncated = True
                    break
                pages_text.append(cleaned)
                acc_chars += len(cleaned)
    except PrismError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN,
            f"Could not parse PDF at {clean_final}" if clean_final else "Could not parse PDF",
            final_url=clean_final or None,
        ) from exc

    raw_title = meta.get("/Title")
    raw_created = meta.get("/CreationDate")
    raw_mod = meta.get("/ModDate")
    return {
        "pages_text": pages_text,
        "total_pages": int(total_pages),
        "truncated": truncated,
        "meta_title": str(raw_title).strip() if raw_title is not None else "",
        "creation_date": str(raw_created) if isinstance(raw_created, str) else None,
        "mod_date": str(raw_mod) if isinstance(raw_mod, str) else None,
    }


def _build_pdf_document(
    extracted: dict[str, Any],
    *,
    url: str,
    final_url: str,
    raw_size: int,
    region: RegionPack,
    today: dt.date | None = None,
    freshness_days: int | None = None,
    published_hint: str | None = None,
    fetched_at: int | None = None,
) -> FetchedDocument:
    clean_url = scrub_url_credentials(url)
    clean_final = scrub_url_credentials(final_url)
    pages_text: list[str] = list(extracted["pages_text"])
    total_pages = int(extracted["total_pages"])

    text = "\n\n".join(pages_text).strip()
    if len(re.sub(r"\s+", "", text)) < 40:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN,
            f"PDF contains no extractable text at {clean_final}",
            hint="The PDF appears to be scanned images without embedded text.",
            final_url=clean_final,
        )

    raw_title = str(extracted.get("meta_title") or "").strip()
    if not raw_title:
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        raw_title = first_line[:120] if first_line else ""
    if not raw_title:
        raw_title = PurePosixPath(urlsplit(clean_final).path).stem or "PDF document"
    title = raw_title[:300]

    pdf_created_at = _parse_pdf_date(extracted.get("creation_date"))
    pdf_modified_at = _parse_pdf_date(extracted.get("mod_date"))
    markdown_body = "\n\n---\n\n".join(pages_text)
    markdown = f"# {title}\n\n{markdown_body}" if title else markdown_body
    if len(markdown) > _MAX_ANALYSIS_CHARS:
        markdown = markdown[:_MAX_ANALYSIS_CHARS].rstrip()

    # Never infer publication date from PDF file /CreationDate or /ModDate (often export or
    # re-encode dates). Keep them as separate file metadata and rely on body text or caller hint.
    temporal = extract_temporal_facts(
        f"{title}\n{text}",
        region=region,
        today=today,
        published_at=published_hint,
        freshness_days=freshness_days,
        year_hint=f"{title} {clean_final}",
    )
    pdf_facts: dict[str, str | int | float | bool] = {"content_type": "pdf", "pages": total_pages}
    if pdf_created_at:
        pdf_facts["pdf_created_at"] = pdf_created_at
    if pdf_modified_at:
        pdf_facts["pdf_modified_at"] = pdf_modified_at
    signals = extract_document_signals(
        clean_final,
        "",
        text,
        region=region,
        structured_facts=pdf_facts,
    )
    if extracted.get("truncated"):
        signals.text_truncated = True
    chunks = chunk_text(text)
    host = (urlsplit(clean_final).hostname or "").lower()
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()

    return FetchedDocument(
        url=clean_url,
        final_url=clean_final,
        host=host,
        title=title,
        lang=region.default_langs[0] if region.default_langs else None,
        content_text=text,
        content_markdown=markdown,
        content_sha256=sha,
        fetched_at=fetched_at or int(time.time()),
        temporal=temporal,
        signals=signals,
        chunks=chunks,
        raw_html_bytes=raw_size,
    )


def parse_pdf_to_document(
    *,
    url: str,
    final_url: str,
    data: bytes,
    region: RegionPack,
    today: dt.date | None = None,
    freshness_days: int | None = None,
    published_hint: str | None = None,
    fetched_at: int | None = None,
) -> FetchedDocument:
    """Extract clean text and Markdown from a bounded public PDF payload."""
    clean_final = scrub_url_credentials(final_url)
    extracted = extract_pdf_raw(data, clean_final=clean_final)
    return _build_pdf_document(
        extracted,
        url=url,
        final_url=final_url,
        raw_size=len(data),
        region=region,
        today=today,
        freshness_days=freshness_days,
        published_hint=published_hint,
        fetched_at=fetched_at,
    )


async def _extract_pdf_in_subprocess(
    data: bytes, *, timeout_s: float, clean_final: str
) -> dict[str, Any]:
    """Run PDF extraction in a killable child process so timeouts terminate immediately."""
    worker_timeout = min(max(2.0, timeout_s), _MAX_PDF_PARSE_SECONDS + 2.0)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "prism_search._pdf_worker",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out_buf = bytearray()
    try:

        async def _exchange() -> int:
            if proc.stdin is not None:
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    proc.stdin.write(data)
                    await proc.stdin.drain()
                    proc.stdin.close()
            if proc.stdout is not None:
                while chunk := await proc.stdout.read(65536):
                    if len(out_buf) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise PrismError(
                            ErrorCode.UPSTREAM_BROKEN,
                            f"PDF output exceeds byte limit at {clean_final}",
                            final_url=clean_final,
                        )
                    out_buf.extend(chunk)
            return await proc.wait()

        rc = await asyncio.wait_for(_exchange(), timeout=worker_timeout)
    except TimeoutError as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise PrismError(
            ErrorCode.TIMEOUT,
            f"PDF parsing timed out for {clean_final}",
            final_url=clean_final,
        ) from exc
    except BaseException:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
        raise

    if rc != 0:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN,
            f"Could not parse PDF at {clean_final}",
            final_url=clean_final,
        )
    try:
        payload = json.loads(out_buf.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN,
            f"Could not parse PDF at {clean_final}",
            final_url=clean_final,
        ) from exc
    if not payload.get("ok"):
        code_raw = payload.get("code") or ErrorCode.UPSTREAM_BROKEN.value
        try:
            err_code = ErrorCode(code_raw)
        except ValueError:
            err_code = ErrorCode.UPSTREAM_BROKEN
        message = str(payload.get("message") or f"Could not parse PDF at {clean_final}")
        if clean_final and clean_final not in message:
            message = f"{message} at {clean_final}"
        raise PrismError(
            err_code,
            message,
            hint=payload.get("hint"),
            final_url=clean_final,
        )
    return payload["data"]


def parse_html_to_document(
    *,
    url: str,
    final_url: str,
    html: str,
    region: RegionPack,
    today: dt.date | None = None,
    freshness_days: int | None = None,
    published_hint: str | None = None,
    fetched_at: int | None = None,
) -> FetchedDocument:
    """Pure offline-testable HTML -> FetchedDocument processor (wall/SPA/temporal/signals/chunks)."""
    try:
        (
            title,
            text,
            meta_pub,
            link_markup,
            event_ranges,
            structured_facts,
            markdown,
            truncated,
        ) = _read_page(html, final_url)
    except (etree.LxmlError, ValueError, TypeError, RecursionError) as exc:
        raise PrismError(ErrorCode.UPSTREAM_BROKEN, "Could not parse the fetched document") from exc
    wall_err = classify_wall_or_spa(html, text, title)
    if wall_err is not None:
        hint = (
            "The page needs JavaScript. Pass --render auto in the CLI (or render='auto' in the "
            "Python SDK) when a local Chrome/Chromium browser or prism-search[browser] is "
            "installed, or open the URL with a browser tool you have."
            if wall_err == ErrorCode.JS_REQUIRED
            else "The page is behind a login or captcha. Use another source, or open it in a "
            "browser tool you have if the answer depends on it."
        )
        raise PrismError(
            wall_err,
            f"Blocked or unreadable content at {final_url}",
            hint=hint,
            final_url=scrub_url_credentials(final_url),
        )

    pub = meta_pub or published_hint
    temporal = extract_temporal_facts(
        f"{title}\n{text}",
        region=region,
        today=today,
        published_at=pub,
        freshness_days=freshness_days,
        structured_ranges=event_ranges,
        year_hint=f"{title} {final_url}",
    )
    signals = extract_document_signals(
        final_url,
        link_markup,
        text,
        region=region,
        structured_facts=structured_facts,
    )
    signals.structured_date_ranges = event_ranges
    if truncated:
        signals.text_truncated = True
    chunks = chunk_text(text)
    clean_url = scrub_url_credentials(url)
    clean_final = scrub_url_credentials(final_url)
    host = (urlsplit(clean_final).hostname or "").lower()
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()

    return FetchedDocument(
        url=clean_url,
        final_url=clean_final,
        host=host,
        title=title,
        lang=region.default_langs[0] if region.default_langs else None,
        content_text=text,
        content_markdown=markdown,
        content_sha256=sha,
        fetched_at=fetched_at or int(time.time()),
        temporal=temporal,
        signals=signals,
        chunks=chunks,
        raw_html_bytes=len(html.encode("utf-8", errors="ignore")),
    )


async def fetch_safe_document(
    url: str,
    *,
    region: RegionPack,
    client: httpx.AsyncClient | None = None,
    timeout_s: float = 8.0,
    freshness_days: int | None = None,
    published_hint: str | None = None,
    resolve_dns: bool = True,
) -> FetchedDocument:
    """Safely fetch URL with Region Pack rewrite, per-hop SSRF check, 2MiB cap & extraction."""
    current = scrub_url_credentials(region.rewrite_url(url))

    owns_client = client is None
    http = client or httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        timeout=httpx.Timeout(timeout_s, connect=min(4.0, timeout_s)),
        follow_redirects=False,
        # A connection pinned to one hostname must not be reused for another TLS origin.
        limits=httpx.Limits(max_keepalive_connections=0),
        trust_env=False,
    )
    try:
        hops = 0
        # Some public sites (e.g. Wikimedia) refuse browser-like agents but accept an
        # identified client. Retry one 401/403 with the project's contact User-Agent.
        honest_retry = False
        raw_bytes = bytearray()
        final_url = current
        encoding = "utf-8"

        while True:
            current, address = await asyncio.to_thread(
                public_destination, current, resolve_dns=resolve_dns
            )
            origin = httpx.URL(current)
            destination = origin.copy_with(host=address) if address else origin
            async with http.stream(
                "GET",
                destination,
                follow_redirects=False,
                headers={
                    "Host": origin.netloc.decode("ascii"),
                    "Accept-Language": _accept_language_for_region(region),
                }
                | ({"User-Agent": CLIENT_USER_AGENT} if honest_retry else {}),
                extensions={"sni_hostname": origin.raw_host.decode("ascii")},
            ) as resp:
                if resp.status_code in {301, 302, 303, 307, 308}:
                    loc = resp.headers.get("location")
                    if not loc:
                        raise PrismError(
                            ErrorCode.UPSTREAM_BROKEN,
                            f"Redirect HTTP {resp.status_code} missing Location header",
                        )
                    hops += 1
                    if hops > MAX_REDIRECTS:
                        raise PrismError(
                            ErrorCode.UPSTREAM_BROKEN,
                            f"Exceeded maximum redirects ({MAX_REDIRECTS})",
                            final_url=scrub_url_credentials(current),
                        )
                    next_url = urljoin(current, loc)
                    next_url = region.rewrite_url(next_url)
                    current = scrub_url_credentials(next_url)
                    continue

                if resp.status_code == 429:
                    retry_hdr = resp.headers.get("retry-after")
                    retry_s = int(retry_hdr) if retry_hdr and retry_hdr.isdigit() else None
                    raise PrismError(
                        ErrorCode.RATE_LIMITED,
                        f"HTTP 429 from {current}",
                        retry_after_s=retry_s,
                        final_url=scrub_url_credentials(current),
                    )
                if resp.status_code in {401, 403} and not honest_retry:
                    honest_retry = True
                    continue
                if resp.status_code in {401, 403}:
                    raise PrismError(
                        ErrorCode.LOGIN_WALL,
                        f"HTTP {resp.status_code} access denied at {current}",
                        hint="The site blocked an anonymous fetch. Use another source, or open the URL with a "
                        "browser tool you have if the answer depends on it.",
                        final_url=scrub_url_credentials(current),
                    )
                if resp.status_code == 404:
                    raise PrismError(
                        ErrorCode.NOT_FOUND,
                        f"HTTP 404 at {current}",
                        final_url=scrub_url_credentials(current),
                    )
                if resp.status_code >= 400:
                    raise PrismError(
                        ErrorCode.UPSTREAM_BROKEN,
                        f"HTTP {resp.status_code} at {current}",
                        final_url=scrub_url_credentials(current),
                    )

                ctype = resp.headers.get("content-type")
                mime = (ctype or "").split(";", 1)[0].strip().lower()
                pdf_path = urlsplit(current).path.lower().endswith(".pdf")
                is_pdf = is_pdf_content_type(ctype)
                allow_octet_pdf = mime == "application/octet-stream" and pdf_path
                if not is_pdf and not allow_octet_pdf and is_binary_content_type(ctype):
                    raise PrismError(
                        ErrorCode.BAD_INPUT,
                        f"Unsupported binary content-type: {ctype}",
                        final_url=scrub_url_credentials(current),
                    )

                clen = resp.headers.get("content-length")
                if clen and clen.isdigit() and int(clen) > MAX_RESPONSE_BYTES:
                    raise PrismError(
                        ErrorCode.UPSTREAM_BROKEN,
                        f"Response Content-Length exceeds {MAX_RESPONSE_BYTES} bytes",
                        final_url=scrub_url_credentials(current),
                    )

                final_url = current
                encoding = resp.encoding or "utf-8"
                async for piece in resp.aiter_bytes(chunk_size=65536):
                    if len(raw_bytes) + len(piece) > MAX_RESPONSE_BYTES:
                        raise PrismError(
                            ErrorCode.UPSTREAM_BROKEN,
                            "Response exceeds the streaming byte limit",
                            final_url=scrub_url_credentials(current),
                        )
                    raw_bytes.extend(piece)
                break

        today = dt.date.fromisoformat(region.now_context().iso_date)
        if is_pdf or (pdf_path and raw_bytes.startswith(b"%PDF-")):
            clean_final = scrub_url_credentials(final_url)
            extracted = await _extract_pdf_in_subprocess(
                bytes(raw_bytes), timeout_s=timeout_s, clean_final=clean_final
            )
            return _build_pdf_document(
                extracted,
                url=url,
                final_url=final_url,
                raw_size=len(raw_bytes),
                region=region,
                today=today,
                freshness_days=freshness_days,
                published_hint=published_hint,
            )
        elif allow_octet_pdf:
            raise PrismError(
                ErrorCode.BAD_INPUT,
                f"Unsupported binary content-type: {ctype}",
                final_url=scrub_url_credentials(final_url),
            )
        else:
            html = raw_bytes.decode(encoding, errors="replace")
            parse = asyncio.create_task(
                asyncio.to_thread(
                    parse_html_to_document,
                    url=url,
                    final_url=final_url,
                    html=html,
                    region=region,
                    today=today,
                    freshness_days=freshness_days,
                    published_hint=published_hint,
                )
            )
        try:
            return await asyncio.shield(parse)
        except asyncio.CancelledError:
            # to_thread cannot stop a running parser. Join this bounded job before its caller
            # releases a fetch slot or closes its event loop.
            await asyncio.gather(parse, return_exceptions=True)
            raise
    except (LookupError, ValueError, TypeError, httpx.InvalidURL, etree.LxmlError) as exc:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN, "Invalid response URL, encoding, or markup"
        ) from exc
    except httpx.TimeoutException as exc:
        raise PrismError(ErrorCode.TIMEOUT, f"Fetch timed out for {current}") from exc
    except httpx.HTTPError as exc:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN, f"HTTP error for {current}: {type(exc).__name__}"
        ) from exc
    finally:
        if owns_client:
            await http.aclose()
