"""Regression checks for working-set limits and cancellation while parsing."""

import asyncio
import threading

import httpx
import pytest

from prism_search import fetcher
from prism_search.regions import load_region_pack


def parse(html: str):
    url = "https://journal.example.org/article"
    return fetcher.parse_html_to_document(
        url=url, final_url=url, region=load_region_pack("global"), html=html
    )


def test_publication_metadata_does_not_require_normalizing_authors(monkeypatch):
    def unused_metadata(*args, **kwargs):
        pytest.fail("An unrequested author aggregation ran during article extraction")

    monkeypatch.setattr(fetcher.trafilatura, "extract_metadata", unused_metadata)
    authors = '<meta name="citation_author" content="Example Researcher">' * 400
    doc = parse(
        "<html><head>"
        + authors
        + '<script type="application/ld+json">{"@graph":[{"headline":"관측 보고서",'
        '"datePublished":"2026-01-04","author":[{"name":"Jane Doe"}]}]}</script></head>'
        "<body><article><p>연구팀은 관측 결과를 기록하고 데이터를 공개했습니다.</p></article></body></html>"
    )
    assert doc.title == "관측 보고서"
    assert doc.temporal.published_at == "2026-01-04"
    assert "관측 결과" in doc.content_text


def test_large_markup_keeps_nested_article_text_and_links_once(monkeypatch):
    def unused_heuristics(*args, **kwargs):
        pytest.fail("Large page entered the small-page heuristic extractor")

    monkeypatch.setattr(fetcher.trafilatura, "extract", unused_heuristics)
    doc = parse(
        "<html><head><title>Laboratory notes</title></head><body>"
        + "<span></span>" * 1600
        + "<article>Field notes<article>Daily observation</article>"
        '<a href="https://reports.example.net/">Measurements</a></article></body></html>'
    )
    assert doc.content_text.count("Daily observation") == 1
    assert doc.signals.outbound_links.external_editorial == ["https://reports.example.net/"]


def test_long_body_keeps_its_start_and_is_marked_truncated():
    lines = "".join(
        f"<p>Observation {i:05d} recorded at the field station.</p>" for i in range(4000)
    )
    doc = parse(
        "<html><head><title>Field log</title></head><body><main>" + lines + "</main></body></html>"
    )
    assert doc.signals.text_truncated is True
    assert len(doc.content_text) <= fetcher._MAX_ANALYSIS_CHARS
    assert "Observation 00000 recorded" in doc.content_text
    assert "Observation 03999" not in doc.content_text
    assert doc.content_text.endswith("field station.")
    assert len(doc.content_markdown) <= fetcher._MAX_ANALYSIS_CHARS
    brief = doc.signals.response_brief().model_dump(exclude_none=True)
    assert brief["text_truncated"] is True


def test_short_body_omits_the_truncation_flag():
    doc = parse("<article><p>A short field report with one finding.</p></article>")
    assert doc.signals.text_truncated is None
    assert "text_truncated" not in doc.signals.model_dump(exclude_none=True)


async def test_cancelling_live_fetch_joins_started_parse(monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    original = fetcher.parse_html_to_document

    def paused_parse(**kwargs):
        loop.call_soon_threadsafe(started.set)
        try:
            assert release.wait(2)
            return original(**kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(fetcher, "parse_html_to_document", paused_parse)
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, text="<article>A field report</article>")
    )
    async with httpx.AsyncClient(transport=transport) as client:
        task = asyncio.create_task(
            fetcher.fetch_safe_document(
                "https://journal.example.org/",
                region=load_region_pack("global"),
                client=client,
                resolve_dns=False,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()
