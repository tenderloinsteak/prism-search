"""Offline checks that navigation and other UI chrome never reach extracted text."""

from __future__ import annotations

import datetime as dt

import pytest

from prism_search import fetcher
from prism_search.contracts import TemporalStatus
from prism_search.fetcher import extract_title_and_text
from prism_search.regions import load_region_pack

DOCS_BODY = (
    "Python 3.14 speeds up module startup, adds new syntax for type parameters, "
    "and improves error messages for beginners. "
) * 5
FORGE_BODY = (
    "README body explains how to install the package, run the test suite, "
    "and publish release artifacts from a clean checkout. "
) * 4
BLOG_BODY = "오늘은 동네 산책로를 따라 걸으며 계절의 변화와 사람들의 일상을 기록했습니다. " * 10
MENU_BODY = "메뉴 항목 안내 문구입니다. " * 40
ARTICLE_BODY = (
    "The winter fair opens on the first of December and runs through the new year "
    "with stalls, music and food from local makers. "
) * 6


def test_docs_page_drops_role_navigation() -> None:
    html = (
        "<html><head><title>What's new</title></head><body>"
        '<div role="navigation">index modules | next | previous</div>'
        '<div class="related">More documentation pages are listed here.</div>'
        '<div class="body" role="main"><h1>What\'s new</h1>'
        f"<p>{DOCS_BODY}</p></div></body></html>"
    )
    _, text, _ = extract_title_and_text(html, "https://docs.example.org/whatsnew")
    assert "index modules" not in text
    assert "improves error messages" in text


def test_forge_page_drops_header_and_hidden_login_form() -> None:
    html = (
        "<html><head><title>README</title></head><body>"
        '<header><nav aria-label="Repository">Repository navigation</nav></header>'
        '<div class="d-none"><span class="sr-only">You must be signed in</span>'
        "<form><button>Star</button></form></div>"
        f"<article><p>{FORGE_BODY}</p></article></body></html>"
    )
    _, text, _ = extract_title_and_text(html, "https://forge.example.org/o/r")
    assert "You must be signed in" not in text
    assert "Repository navigation" not in text
    assert "publish release artifacts" in text


def test_blog_page_drops_gnb_chrome() -> None:
    html = (
        "<html><head><title>하루</title></head><body>"
        '<div id="gnb">본문 바로가기 블로그 카테고리 이동 검색 MY메뉴 열기</div>'
        f'<div class="se-main-container"><p>{BLOG_BODY}</p></div>'
        "</body></html>"
    )
    _, text, _ = extract_title_and_text(html, "https://blog.example.org/post")
    assert "MY메뉴" not in text
    assert "산책로" in text


def test_menu_only_page_keeps_text_when_removal_would_empty_it() -> None:
    html = f'<html><body><div class="menu">{MENU_BODY}</div></body></html>'
    _, text, _ = extract_title_and_text(html, "https://example.org/menu")
    assert "메뉴 항목" in text


def test_article_header_keeps_title_and_date(monkeypatch) -> None:
    monkeypatch.setattr(fetcher.trafilatura, "extract", lambda *args, **kwargs: "")
    html = (
        "<html><head><title>Winter fair</title></head><body><article>"
        "<header><h1>Title</h1><time>2026-12-01</time></header>"
        f"<p>{ARTICLE_BODY}</p></article></body></html>"
    )
    _, text, _ = extract_title_and_text(html, "https://example.org/fair")
    assert "Title" in text


def test_page_wrapped_in_form_keeps_its_content() -> None:
    html = (
        "<html><head><title>공지</title></head><body>"
        '<form id="form1" method="post"><div class="gnb">홈 소개 공지 민원</div>'
        f'<div id="contents"><p>{BLOG_BODY}</p></div>'
        '<input type="hidden" name="__VIEWSTATE" value="x"></form></body></html>'
    )
    _, text, _ = extract_title_and_text(html, "https://gov.example.kr/notice.aspx")
    assert "산책로" in text
    assert "민원" not in text


def test_content_container_with_ui_like_class_is_kept() -> None:
    html = (
        "<html><head><title>Cookies</title></head><body>"
        '<div class="nav-links"><a href="/">Home</a> <a href="/r">Recipes</a></div>'
        f'<div class="cookie-recipe"><p>{ARTICLE_BODY}</p></div></body></html>'
    )
    _, text, _ = extract_title_and_text(html, "https://food.example.org/cookies")
    assert "winter fair opens" in text
    assert "Recipes" not in text


def test_camel_case_ui_classes_are_split_into_tokens() -> None:
    html = (
        "<html><head><title>uv</title></head><body>"
        '<h2 class="prc-src-InternalVisuallyHidden-2YaI6">Repository navigation</h2>'
        '<a class="prc-Button-ButtonBase-x"><span class="prc-Button-Label-y">Notifications</span></a>'
        f"<article><p>{FORGE_BODY}</p></article></body></html>"
    )
    _, text, _ = extract_title_and_text(html, "https://forge.example.org/o/uv")
    assert "Repository navigation" not in text
    assert "Notifications" not in text
    assert "publish release artifacts" in text


@pytest.mark.parametrize(
    ("own_dates", "expected_end", "expected_status"),
    [
        (
            "<dl><dt>행사 기간</dt><dd>2025.12.12 ~ 2025.12.31</dd></dl>",
            "2025-12-31",
            TemporalStatus.EXPIRED,
        ),
        ("", None, TemporalStatus.UNKNOWN),
    ],
)
def test_linked_preview_is_discoverable_but_is_not_page_evidence(
    monkeypatch: pytest.MonkeyPatch,
    own_dates: str,
    expected_end: str | None,
    expected_status: TemporalStatus,
) -> None:
    monkeypatch.setattr(fetcher, "_FAST_PATH_MARKUP", 500)
    page = "https://example.org/archive"
    preview = "https://example.org/new-event"
    html = (
        "<html><head><title>2025 행사 보관 페이지</title></head><body><main>"
        f"<p>{BLOG_BODY}</p>{own_dates}"
        '<section id="nearby-info"><h2>주변 여행 정보</h2><ul><li>'
        '<a href="/new-event"><div><span>2026년 새 행사</span>'
        "<span>2026-12-11 ~ 2027-01-10</span></div></a>"
        "</li></ul></section></main></body></html>"
    )
    doc = fetcher.parse_html_to_document(
        url=page,
        final_url=page,
        html=html,
        region=load_region_pack("kr"),
        today=dt.date(2026, 12, 4),
    )
    assert doc.temporal.end_date == expected_end
    assert doc.temporal.temporal_status == expected_status
    assert "2026-12-11" not in doc.content_text
    assert preview in doc.signals.link_anchors


def test_chunk_text_keeps_contiguous_coverage_on_early_sentence_break() -> None:
    text = ("Alpha beta gamma. " * 2) + ("omega " * 40)
    chunks = fetcher.chunk_text(text, target_chars=60, overlap_chars=15, max_chunks=10)
    assert len(chunks) >= 2
    assert chunks[1].char_start <= chunks[0].char_end


def test_chunk_text_snaps_boundaries_to_whitespace_without_gaps() -> None:
    text = " ".join(f"[v{i}] release-token-{i:03d} (1,125 KB)" for i in range(60))
    chunks = fetcher.chunk_text(text, target_chars=320, overlap_chars=60, max_chunks=12)
    assert len(chunks) >= 3
    for prev, cur in zip(chunks, chunks[1:], strict=False):
        assert cur.char_start <= prev.char_end
        if text[cur.char_start - 1].isspace():
            assert not cur.text.startswith(")")


def test_short_page_chrome_guard_and_modal_locale_tokens() -> None:
    short_menu = '<html><body><div class="menu">Short menu announcement here.</div></body></html>'
    _, kept_text, _ = extract_title_and_text(short_menu, "https://example.org/short-menu")
    assert "Short menu announcement" in kept_text

    short_with_nav = (
        "<html><body><nav>Home | About</nav>"
        "<article><p>Important notice body text.</p></article></body></html>"
    )
    _, nav_stripped, _ = extract_title_and_text(short_with_nav, "https://example.org/short-nav")
    assert "Home" not in nav_stripped
    assert "Important notice body" in nav_stripped

    modal_html = (
        "<html><head><title>Notice</title></head><body>"
        '<div class="modal-popup">Do not show again Close</div>'
        '<div class="language-switch">Language KR EN JP</div>'
        "<article>"
        f"<p>{ARTICLE_BODY}</p>"
        '<pre><code class="lang-python">print("keep code block")</code></pre>'
        "</article></body></html>"
    )
    _, clean, _ = extract_title_and_text(modal_html, "https://example.org/notice")
    assert "Do not show again" not in clean
    assert "Language KR EN JP" not in clean
    assert "keep code block" in clean


def test_read_page_truncates_excess_links_without_failing(monkeypatch) -> None:
    monkeypatch.setattr(fetcher, "_MAX_LINKS", 10)
    links = "".join(f'<a href="https://ref.example/{i}">Link {i}</a>' for i in range(25))
    body = "Release notes details for Python compatibility. " * 6
    html = f"<html><head><title>Notes</title></head><body><main><article>{links}<p>{body}</p></article></main></body></html>"
    title, text, _, link_markup, _, _, _ = fetcher._read_page(html, "https://docs.example/notes")
    assert title == "Notes"
    assert "Release notes details" in text
    assert link_markup.count("<a ") == 10
