"""Offline tests for public PDF extraction, structured Markdown, and local browser rendering."""

from __future__ import annotations

import asyncio
import datetime as dt

import httpx
import pytest

from prism_search import browser
from prism_search.cli import _format_verify_markdown
from prism_search.contracts import ErrorCode, PrismError
from prism_search.evidence import inspect_evidence
from prism_search.fetcher import fetch_safe_document, parse_html_to_document, parse_pdf_to_document
from prism_search.pipelines.verify import verify_urls
from prism_search.regions import load_region_pack
from prism_search.store import PrismStore
from prism_search.tools import TOOLS, Runtime, tools_for_mode


def _make_pdf_bytes(
    lines: list[str], *, title: str | None = None, creation_date: str | None = None
) -> bytes:
    """Build a minimal valid single-page PDF with Type1 Helvetica text for offline tests."""
    stream_lines = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx > 0:
            stream_lines.append("0 -18 Td")
        stream_lines.append(f"({escaped}) Tj")
    stream_lines.append("ET")
    stream = "\n".join(stream_lines).encode("latin-1")

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    info_parts: list[str] = []
    if title:
        esc_title = title.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        info_parts.append(f"/Title ({esc_title})")
    if creation_date:
        info_parts.append(f"/CreationDate ({creation_date})")
    if info_parts:
        objects.append(("<< " + " ".join(info_parts) + " >>").encode("latin-1"))

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj_id, body in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    trailer = f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R"
    if info_parts:
        trailer += f" /Info {len(objects)} 0 R"
    trailer += f" >>\nstartxref\n{xref_pos}\n%%EOF\n"
    out.extend(trailer.encode("ascii"))
    return bytes(out)


def test_parse_pdf_to_document_extracts_title_text_markdown_and_date() -> None:
    pdf_bytes = _make_pdf_bytes(
        [
            "A Mathematical Theory of Communication",
            "Information entropy quantifies the expected uncertainty of a source.",
            "Published for engineering verification and citation benchmarks.",
        ],
        title="Shannon 1948 Paper",
        creation_date="D:20261120093000Z",
    )
    doc = parse_pdf_to_document(
        url="https://example.org/shannon1948.pdf",
        final_url="https://example.org/shannon1948.pdf",
        data=pdf_bytes,
        region=load_region_pack("global"),
        today=dt.date(2026, 12, 6),
    )
    assert doc.title == "Shannon 1948 Paper"
    assert "Information entropy quantifies" in doc.content_text
    assert doc.content_markdown.startswith("# Shannon 1948 Paper")
    assert doc.temporal.published_at is None
    assert doc.signals.structured_facts["content_type"] == "pdf"
    assert doc.signals.structured_facts["pages"] == 1
    assert doc.signals.structured_facts["pdf_created_at"] == "2026-11-20"
    assert len(doc.chunks) >= 1


def test_pdf_text_over_the_budget_is_marked_truncated(monkeypatch) -> None:
    from prism_search import fetcher

    lines = [f"Measurement {i:03d} recorded at the coastal station." for i in range(30)]
    pdf_bytes = _make_pdf_bytes(lines, title="Station log")
    whole = fetcher.extract_pdf_raw(pdf_bytes)
    assert whole["truncated"] is False

    monkeypatch.setattr(fetcher, "_MAX_ANALYSIS_CHARS", 2000 + 600)
    extracted = fetcher.extract_pdf_raw(pdf_bytes)
    assert extracted["truncated"] is True
    doc = fetcher._build_pdf_document(
        extracted,
        url="https://example.org/log.pdf",
        final_url="https://example.org/log.pdf",
        raw_size=len(pdf_bytes),
        region=load_region_pack("global"),
        today=dt.date(2026, 12, 6),
    )
    assert doc.signals.text_truncated is True
    assert "Measurement 000" in doc.content_text
    assert "Measurement 029" not in doc.content_text


def test_parse_pdf_extracts_explicit_body_publication_date_without_using_creation_date() -> None:
    pdf_bytes = _make_pdf_bytes(
        [
            "Published: 2024-07-01",
            "Technical Specification for Distributed Verification Systems.",
        ],
        title="Verification Spec",
        creation_date="D:20261120093000Z",
    )
    doc = parse_pdf_to_document(
        url="https://example.org/spec2024.pdf",
        final_url="https://example.org/spec2024.pdf",
        data=pdf_bytes,
        region=load_region_pack("global"),
        today=dt.date(2026, 12, 6),
    )
    assert doc.temporal.published_at == "2024-07-01"
    assert doc.signals.structured_facts["pdf_created_at"] == "2026-11-20"


def test_parse_pdf_rejects_empty_text_pdf() -> None:
    empty_pdf = _make_pdf_bytes(["   "])
    with pytest.raises(PrismError) as exc:
        parse_pdf_to_document(
            url="https://example.org/scan.pdf",
            final_url="https://example.org/scan.pdf",
            data=empty_pdf,
            region=load_region_pack("global"),
        )
    assert exc.value.code == ErrorCode.UPSTREAM_BROKEN


def test_parse_pdf_rejects_encrypted_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    class _EncryptedReader:
        is_encrypted = True

        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def decrypt(self, _pw: str) -> int:
            return 0

    import pypdf

    monkeypatch.setattr(pypdf, "PdfReader", _EncryptedReader)
    with pytest.raises(PrismError) as exc:
        parse_pdf_to_document(
            url="https://example.org/secret.pdf",
            final_url="https://example.org/secret.pdf",
            data=b"%PDF-1.4\n",
            region=load_region_pack("global"),
        )
    assert exc.value.code == ErrorCode.LOGIN_WALL


async def test_fetch_safe_document_reads_pdf_and_octet_pdf() -> None:
    pdf_bytes = _make_pdf_bytes(
        ["Annual Grant Guidelines 2026", "Applications open until 2026-12-31 for local teams."],
        title="Grant Guidelines",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/doc.pdf":
            return httpx.Response(
                200, content=pdf_bytes, headers={"content-type": "application/pdf"}
            )
        if request.url.path == "/download.pdf":
            return httpx.Response(
                200, content=pdf_bytes, headers={"content-type": "application/octet-stream"}
            )
        if request.url.path == "/bad.pdf":
            return httpx.Response(
                200, content=b"NOTAPDF", headers={"content-type": "application/octet-stream"}
            )
        return httpx.Response(404)

    pack = load_region_pack("global")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        doc = await fetch_safe_document(
            "https://example.org/doc.pdf", region=pack, client=client, resolve_dns=False
        )
        assert doc.signals.structured_facts["content_type"] == "pdf"
        assert "Grant Guidelines" in doc.content_markdown

        doc2 = await fetch_safe_document(
            "https://example.org/download.pdf", region=pack, client=client, resolve_dns=False
        )
        assert "Applications open" in doc2.content_text

        with pytest.raises(PrismError) as exc:
            await fetch_safe_document(
                "https://example.org/bad.pdf", region=pack, client=client, resolve_dns=False
            )
        assert exc.value.code == ErrorCode.BAD_INPUT


def test_structured_markdown_preserves_tables_code_links_and_store_migration(tmp_path) -> None:
    html = """<!doctype html>
    <html>
      <head><title>Pricing &amp; SDK Guide</title></head>
      <body>
        <main>
          <h1>Pricing Overview</h1>
          <p>See the <a href="/docs/api">API Reference</a> for details.</p>
          <table>
            <thead><tr><th>Plan</th><th>Monthly</th></tr></thead>
            <tbody>
              <tr><td>Free</td><td>$0</td></tr>
              <tr><td>Pro</td><td>$20</td></tr>
            </tbody>
          </table>
          <pre><code class="language-python">from prism_search import verify
result = verify(["https://example.com"])</code></pre>
          <ul><li>Zero API keys</li><li>Up to 50 URLs</li></ul>
        </main>
      </body>
    </html>"""
    doc = parse_html_to_document(
        url="https://example.org/pricing",
        final_url="https://example.org/pricing",
        html=html,
        region=load_region_pack("us"),
        today=dt.date(2026, 12, 6),
    )
    md = doc.content_markdown
    assert "| Plan | Monthly |" in md
    assert "| --- | --- |" in md
    assert "| Pro | $20 |" in md
    assert "```python" in md
    assert "from prism_search import verify" in md
    assert "[API Reference](https://example.org/docs/api)" in md

    db_path = tmp_path / "cache.sqlite"
    with PrismStore(db_path) as store:
        store.save_document(doc)
        loaded = store.get_cached_document(doc.url)
        assert loaded is not None
        assert loaded.content_markdown == md


def test_structured_markdown_converts_blockquotes_on_a_page_with_code() -> None:
    # A code block makes the extractor use the structural converter, which reaches the quote.
    html = """<!doctype html><html><head><title>Formatter</title></head><body><main>
      <h1>Formatter</h1>
      <blockquote><p>Read the <a href="/docs">docs</a> first.</p>
        <blockquote><p>Nested note.</p></blockquote></blockquote>
      <pre><code class="language-sh">pip install formatter</code></pre>
    </main></body></html>"""
    doc = parse_html_to_document(
        url="https://example.org/formatter",
        final_url="https://example.org/formatter",
        html=html,
        region=load_region_pack("us"),
        today=dt.date(2026, 12, 6),
    )
    md = doc.content_markdown
    assert "> Read the [docs](https://example.org/docs) first." in md
    assert "> > Nested note." in md
    assert "```sh" in md
    assert "Nested note." in doc.content_text


def _patch_offline_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    from prism_search.pipelines import frontier

    original = frontier.fetch_safe_document

    async def offline_fetch(url, **kwargs):
        return await original(url, resolve_dns=False, **kwargs)

    monkeypatch.setattr(frontier, "fetch_safe_document", offline_fetch)


async def test_verify_format_markdown_and_inspect_view_markdown(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_offline_fetch(monkeypatch)
    html = """<!doctype html>
    <html><head><title>Model Pricing</title></head><body><main>
    <h1>Plans</h1>
    <table><tr><th>Tier</th><th>Price</th></tr><tr><td>Team</td><td>$15</td></tr></table>
    </main></body></html>"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    with PrismStore(tmp_path / "verify.sqlite") as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify_urls(
                ["https://example.org/plans"],
                goal="Team pricing",
                store=store,
                expand_hubs=False,
                enrich_facts=False,
                client=client,
            )
        payload = env.model_dump(mode="json", exclude_none=True)
        rendered = _format_verify_markdown(payload, store)
        assert "## [1] Model Pricing" in rendered
        assert "| Tier | Price |" in rendered
        assert "| Team | $15 |" in rendered

        inspected = inspect_evidence(env.evidence_id, store=store, view="markdown")
        assert inspected["document"]["title"] == "Model Pricing"
        assert "| Team | $15 |" in inspected["items"][0]["text"]


async def test_render_url_html_blocks_ssrf_before_launching_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched = False

    async def fail_if_called(*_args, **_kwargs):
        nonlocal launched
        launched = True
        raise AssertionError("Browser must not launch for blocked URLs")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_if_called)
    with pytest.raises(PrismError) as exc1:
        await browser.render_url_html("http://127.0.0.1:8080/admin", resolve_dns=False)
    assert exc1.value.code == ErrorCode.SSRF_BLOCKED

    with pytest.raises(PrismError) as exc2:
        await browser.render_url_html("file:///etc/passwd", resolve_dns=False)
    assert exc2.value.code == ErrorCode.SSRF_BLOCKED
    assert launched is False


async def test_system_chrome_subprocess_renders_spa_html(monkeypatch: pytest.MonkeyPatch) -> None:
    spa_dom = b"""<!doctype html>
    <html><head><title>Dynamic App</title></head><body><main>
    <h1>Hydrated Content</h1>
    <p>Rendered live pricing: $25 per seat monthly for teams.</p>
    </main></body></html>"""

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return spa_dom, b""

        def kill(self) -> None:
            pass

        async def wait(self) -> int:
            return 0

    async def fake_exec(*_args, **_kwargs):
        return _FakeProc()

    monkeypatch.setattr(
        browser,
        "detect_browser_backend",
        lambda: {
            "available": True,
            "backend": "system_chrome",
            "playwright_installed": False,
            "browser_path": "/usr/bin/google-chrome",
        },
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    doc = await browser.render_safe_document(
        "https://spa.example.org/pricing",
        region=load_region_pack("us"),
        resolve_dns=False,
    )
    assert doc.title == "Dynamic App"
    assert "Hydrated Content" in doc.content_markdown
    assert "$25 per seat" in doc.content_text


async def test_verify_urls_render_auto_falls_back_only_on_js_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_offline_fetch(monkeypatch)
    spa_shell = (
        "<html><head><title>App</title></head><body><div id='root'></div>"
        + ("<script src='/bundle.js'></script>" + " " * 512)
        + "</body></html>"
    )
    rendered_html = (
        "<html><head><title>Rendered SPA</title></head><body><main>"
        "<h1>Enterprise Pricing</h1><p>Monthly plan is $49 per seat.</p>"
        "</main></body></html>"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=spa_shell, headers={"content-type": "text/html"})

    async def fake_render(url: str, *, region, **_kwargs):
        return parse_html_to_document(
            url=url,
            final_url=url,
            html=rendered_html,
            region=region,
            today=dt.date(2026, 12, 6),
        )

    monkeypatch.setattr(browser, "render_safe_document", fake_render)

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify_urls(
                ["https://app.example.org/pricing"],
                goal="Enterprise monthly pricing",
                store=store,
                expand_hubs=False,
                enrich_facts=False,
                render="auto",
                client=client,
            )
    assert env.coverage is not None
    assert env.coverage.pages_browser_rendered == 1
    assert env.coverage.pages_js_required == 0
    assert len(env.results) == 1
    assert "$49 per seat" in env.results[0].excerpt
    assert env.next_hops["needs_browser"] == []


async def test_verify_urls_render_always_and_env_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendered_html = (
        "<html><head><title>Always Rendered</title></head><body><main>"
        "<h1>Live State</h1><p>Direct browser render succeeded with full DOM.</p>"
        "</main></body></html>"
    )

    async def fake_render(url: str, *, region, **_kwargs):
        return parse_html_to_document(
            url=url,
            final_url=url,
            html=rendered_html,
            region=region,
            today=dt.date(2026, 12, 6),
        )

    monkeypatch.setattr(browser, "render_safe_document", fake_render)
    monkeypatch.setenv("PRISM_RENDER", "always")

    with PrismStore(ephemeral=True) as store:
        env = await verify_urls(
            ["https://spa.example.org/dashboard"],
            goal="Live State",
            store=store,
            expand_hubs=False,
            enrich_facts=False,
        )
    assert env.coverage is not None
    assert env.coverage.pages_browser_rendered == 1
    assert len(env.results) == 1
    assert "Direct browser render succeeded" in env.results[0].excerpt


async def test_verify_urls_render_auto_keeps_needs_browser_when_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_offline_fetch(monkeypatch)
    spa_shell = (
        "<html><head><title>App</title></head><body><div id='root'></div>"
        "<noscript>Enable JavaScript to run this app.</noscript>"
        "<script src='/app.js'></script></body></html>"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=spa_shell, headers={"content-type": "text/html"})

    monkeypatch.setattr(
        browser,
        "detect_browser_backend",
        lambda: {
            "available": False,
            "backend": None,
            "playwright_installed": False,
            "browser_path": None,
        },
    )
    orig_render_url_html = browser.render_url_html
    monkeypatch.setattr(
        browser,
        "render_url_html",
        lambda url, timeout_s=12.0, resolve_dns=True: orig_render_url_html(
            url, timeout_s=timeout_s, resolve_dns=False
        ),
    )

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify_urls(
                ["https://app.example.org/spa"],
                goal="App",
                store=store,
                expand_hubs=False,
                enrich_facts=False,
                render="auto",
                client=client,
            )
    assert env.coverage is not None
    assert env.coverage.pages_browser_rendered == 0
    assert env.coverage.pages_js_required == 1
    assert len(env.next_hops["needs_browser"]) == 1
    assert "playwright" in env.next_hops["needs_browser"][0]["hint"].lower()


async def test_verify_urls_render_invalid_value_rejected() -> None:
    with PrismStore(ephemeral=True) as store, pytest.raises(PrismError) as exc:
        await verify_urls(["https://example.org/"], store=store, render="bogus")
    assert exc.value.code == ErrorCode.BAD_INPUT


async def test_mcp_tools_schema_stays_compact_and_keeps_render_off_mcp() -> None:
    import json

    assert len(json.dumps(TOOLS).encode("utf-8")) < 6000
    assert len(json.dumps(tools_for_mode("verify")).encode("utf-8")) < 6000
    verify_schema = next(t for t in TOOLS if t["name"] == "verify_urls")["inputSchema"]
    assert "render" not in verify_schema["properties"]
    rt = Runtime(ephemeral=True)
    try:
        with pytest.raises(PrismError) as exc:
            await rt.call("verify_urls", {"urls": ["https://example.org/"], "render": "always"})
        assert exc.value.code == ErrorCode.BAD_INPUT
    finally:
        rt.close()


async def test_doctor_reports_browser_backend_without_importing_playwright(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    from prism_search.cli import _doctor, _format_doctor

    monkeypatch.setattr(
        browser,
        "detect_browser_backend",
        lambda: {
            "available": True,
            "backend": "system_chrome",
            "playwright_installed": False,
            "browser_path": "/usr/bin/chromium",
        },
    )
    rt = Runtime(ephemeral=True)
    try:
        info = await _doctor(rt, live=False)
    finally:
        rt.close()
    assert info["browser"]["backend"] == "system_chrome"
    assert "playwright" not in sys.modules
    rendered = _format_doctor(info)
    assert "/usr/bin/chromium" in rendered


async def test_sdk_extract_render_auto_falls_back_on_js_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prism_search import PrismClient, fetcher

    seen_urls: list[str] = []

    async def fake_fetch(*_args, **_kwargs):
        raise PrismError(
            ErrorCode.JS_REQUIRED,
            "SPA shell",
            final_url="https://spa.example.org/app",
        )

    async def fake_render(url: str, *, region, **_kwargs):
        seen_urls.append(url)
        return parse_html_to_document(
            url=url,
            final_url=url,
            html="<html><head><title>JS Page</title></head><body><main><p>Hydrated data here.</p></main></body></html>",
            region=region,
            today=dt.date(2026, 12, 6),
        )

    monkeypatch.setattr(fetcher, "fetch_safe_document", fake_fetch)
    monkeypatch.setattr(browser, "render_safe_document", fake_render)

    async with PrismClient(ephemeral=True) as client:
        doc = await client.aextract("https://spa.example.org/", render="auto")
    assert seen_urls == ["https://spa.example.org/app"]
    assert doc["title"] == "JS Page"
    assert "Hydrated data here." in doc["content_markdown"]


async def test_small_js_shell_without_root_or_noscript_triggers_render_auto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prism_search.security import classify_wall_or_spa

    _patch_offline_fetch(monkeypatch)
    small_js_html = (
        "<html><head><title>Quotes</title></head><body>"
        "<div class='header'><h1>Quotes</h1><a href='/login'>Login</a></div>"
        "<script src='/app.js'></script>" + ("<!-- pad -->" * 400) + "</body></html>"
    )
    assert (
        classify_wall_or_spa(small_js_html, "Quotes Login Next", "Quotes") == ErrorCode.JS_REQUIRED
    )

    rendered_html = (
        "<html><head><title>Quotes</title></head><body><main>"
        "<p>The world as we have created it is a process of our thinking.</p>"
        "</main></body></html>"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=small_js_html, headers={"content-type": "text/html"})

    async def fake_render(url: str, *, region, **_kwargs):
        return parse_html_to_document(
            url=url,
            final_url=url,
            html=rendered_html,
            region=region,
            today=dt.date(2026, 12, 6),
        )

    monkeypatch.setattr(browser, "render_safe_document", fake_render)
    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify_urls(
                ["https://quotes.example.org/js/"],
                goal="Quotes",
                store=store,
                expand_hubs=False,
                enrich_facts=False,
                render="auto",
                client=client,
            )
    assert env.coverage is not None
    assert env.coverage.pages_browser_rendered == 1
    assert "process of our thinking" in env.results[0].excerpt


def test_pdf_control_chars_stripped_and_table_header_labels_pdf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prism_search.cli import _format_verify_table

    class _FakePage:
        def extract_text(self) -> str:
            return "Header\x0c\x00 line one.\n\x0bLine two with real text for extraction checks."

    class _FakeReader:
        is_encrypted = False
        pages = [_FakePage()]
        metadata = {"/Title": "Control Clean PDF"}

        def __init__(self, *_a, **_kw) -> None:
            pass

    import pypdf

    monkeypatch.setattr(pypdf, "PdfReader", _FakeReader)
    doc = parse_pdf_to_document(
        url="https://example.org/ctrl.pdf",
        final_url="https://example.org/ctrl.pdf",
        data=b"%PDF-1.4",
        region=load_region_pack("global"),
    )
    assert "\x0c" not in doc.content_text
    assert "\x00" not in doc.content_text
    assert "\x0b" not in doc.content_markdown

    pdf_table = _format_verify_table(
        {
            "evidence_id": "ev_1234",
            "coverage": {"scoring_mode": "lexical_fallback", "elapsed_ms": 500},
            "next_hops": {"raw_html_bytes": 358_000},
            "results": [
                {
                    "url": "https://example.org/a.pdf",
                    "final_url": "https://example.org/a.pdf",
                    "title": "A",
                    "provider": "verify_input",
                    "temporal": {},
                    "signals": {"structured_facts": {"content_type": "pdf"}},
                    "excerpt": "PDF body",
                }
            ],
        }
    )
    assert "KB PDF →" in pdf_table

    html_table = _format_verify_table(
        {
            "evidence_id": "ev_5678",
            "coverage": {"scoring_mode": "lexical_fallback", "elapsed_ms": 500},
            "next_hops": {"raw_html_bytes": 358_000},
            "results": [
                {
                    "url": "https://example.org/a.html",
                    "final_url": "https://example.org/a.html",
                    "title": "A",
                    "provider": "verify_input",
                    "temporal": {},
                    "signals": {"structured_facts": {}},
                    "excerpt": "HTML body",
                }
            ],
        }
    )
    assert "KB HTML →" in html_table
