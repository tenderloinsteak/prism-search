"""Exercise the installed CLI, the stdio wire protocol, and retained evidence offline."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from prism_search.contracts import ErrorCode, PrismError
from prism_search.embedder import PrismEmbedder
from prism_search.evidence import inspect_evidence
from prism_search.fetcher import fetch_safe_document, parse_html_to_document
from prism_search.regions import load_region_pack
from prism_search.store import PrismStore


def _seed(store):
    url = "https://example.org/plan"
    doc = parse_html_to_document(
        url=url,
        final_url=url,
        html="<article><h1>Transit plan</h1><p>Bus lines connect cities.</p></article>",
        region=load_region_pack("us"),
    )
    store.save_document(doc)
    fid = store.create_frontier(goal="transit", axes={}, constraints={})
    record = {"url": url, "content_sha256": doc.content_sha256, "excerpt": "Bus lines"}
    payload = {
        "ring": 0,
        "results": [record],
        "coverage": {"attempts": [{"provider": "fixture"}]},
        "expired": [{"url": "https://example.org/old"}],
        "emergent_signals": {"emergent_phrases": ["transit plan"], "discovered_hubs": []},
        "saturation_diagnosis": {"status": "satisfied"},
    }
    ev = store.commit_frontier_ring(
        fid,
        ring=0,
        seen_urls=[url],
        emergent_signals={},
        query_records=[],
        constraints={},
        tool_name="search_frontier",
        payload=payload,
    )
    return fid, ev, doc


def test_retained_inspection_is_scoped_and_paginated():
    with PrismStore(ephemeral=True) as store:
        fid, ev, doc = _seed(store)
        assert inspect_evidence(fid, store=store)["evidence_id"] == ev
        assert inspect_evidence(ev, store=store, view="passages", query="rail")["total"] == 0
        assert (
            inspect_evidence(ev, store=store, view="terms")["items"][0]["phrase"] == "transit plan"
        )
        assert (
            inspect_evidence(fid, store=store, view="coverage")["items"][0]["provider"] == "fixture"
        )
        assert inspect_evidence(ev, store=store, view="expired")["total"] == 1
        text = inspect_evidence(ev, store=store, view="document", url=doc.url)["items"][0]["text"]
        assert text == doc.content_text
        with pytest.raises(PrismError, match="unavailable"):
            inspect_evidence(ev, store=store, view="document", url="https://example.org/other")
        with pytest.raises(PrismError, match="changed"):
            store.commit_frontier_ring(
                fid,
                ring=0,
                seen_urls=[],
                emergent_signals={},
                query_records=[],
                constraints={},
                tool_name="search_frontier",
                payload={},
            )
        assert store.stats()["evidence_bundles"] == 1


def _cli(*args, cache):
    return subprocess.run(
        [sys.executable, "-m", "prism_search.cli", *args],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env={**os.environ, "PRISM_CACHE_DIR": str(cache), "PRISM_FORCE_LEXICAL": "1"},
        timeout=15,
    )


def test_standalone_cli(tmp_path):
    with PrismStore(tmp_path / "store.sqlite") as store:
        fid, _, _ = _seed(store)
    doctor = _cli("doctor", cache=tmp_path)
    assert doctor.returncode == 0, doctor.stderr
    info = json.loads(doctor.stdout)
    assert len(info["providers"]) == 17 and len(info["regions"]) == 5
    assert json.loads(_cli("inspect", fid, cache=tmp_path).stdout)["result_count"] == 1
    assert (
        json.loads(_cli("--ephemeral", "doctor", cache=tmp_path).stdout)["cache"]["frontiers"] == 0
    )
    bad = _cli("a search goal", "--target-yield", "0", cache=tmp_path)
    assert (
        bad.returncode and json.loads(bad.stderr.splitlines()[-1])["error"]["code"] == "BAD_INPUT"
    )
    assert (
        json.loads(_cli("setup", "--model-only", cache=tmp_path).stdout)["scoring_mode"]
        == "lexical_fallback"
    )
    assert json.loads(_cli("clear-cache", cache=tmp_path).stdout)["cleared"]
    assert _cli("inspect", fid, cache=tmp_path).returncode == 1


@pytest.mark.asyncio
async def test_mcp_stdio_list_call_and_survive_bad_input(tmp_path):
    from mcp import ClientSession, StdioServerParameters, stdio_client

    with PrismStore(tmp_path / "store.sqlite") as store:
        _, ev, _ = _seed(store)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "prism_search.cli", "serve"],
        env={**os.environ, "PRISM_CACHE_DIR": str(tmp_path)},
    )
    async with (
        asyncio.timeout(15),
        stdio_client(params) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await session.initialize()
        listing = await session.list_tools()
        assert {t.name for t in listing.tools} == {
            "search_frontier",
            "expand_frontier",
            "find_similar",
            "verify_urls",
            "inspect_evidence",
        }
        assert len(listing.model_dump_json(by_alias=True, exclude_none=True).encode()) < 6000
        bad = await session.call_tool("search_frontier", {"goal": "x", "langs": ["bad/url"]})
        assert json.loads(bad.content[0].text)["error"]["code"] == "BAD_INPUT"
        ok = await session.call_tool("inspect_evidence", {"handle_id": ev})
        assert json.loads(ok.content[0].text)["result_count"] == 1


@pytest.mark.asyncio
async def test_mcp_stdio_mode_profiles(tmp_path):
    from mcp import ClientSession, StdioServerParameters, stdio_client
    from mcp.shared.exceptions import MCPError

    verify_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "prism_search.cli", "serve", "--mode", "verify"],
        env={**os.environ, "PRISM_CACHE_DIR": str(tmp_path)},
    )
    async with (
        asyncio.timeout(15),
        stdio_client(verify_params) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await session.initialize()
        listing = await session.list_tools()
        assert {t.name for t in listing.tools} == {"verify_urls", "inspect_evidence"}
        assert len(listing.model_dump_json(by_alias=True, exclude_none=True).encode()) < 2500
        with pytest.raises(MCPError):
            await session.call_tool("search_frontier", {"goal": "x"})

    search_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "prism_search.cli", "serve", "--mode", "search"],
        env={**os.environ, "PRISM_CACHE_DIR": str(tmp_path)},
    )
    async with (
        asyncio.timeout(15),
        stdio_client(search_params) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await session.initialize()
        listing = await session.list_tools()
        assert {t.name for t in listing.tools} == {
            "search_frontier",
            "expand_frontier",
            "find_similar",
            "inspect_evidence",
        }


def test_cold_wal_init_and_limit_cooldown(tmp_path):
    def open_store(_):
        with PrismStore(tmp_path / "store.sqlite") as store:
            assert store.stats()["frontiers"] == 0

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(open_store, range(16)))
    with PrismStore(tmp_path / "store.sqlite") as store:
        store.record_failure("openalex", "RATE_LIMITED", retry_after_s=60, now_ts=100)
        store.record_success("openalex", now_ts=101)
        assert store.is_benched("openalex", now_ts=110)


def test_first_search_does_not_block_on_model_load(monkeypatch):
    model = PrismEmbedder(auto_download=True)
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(model, "_is_fastembed_available", lambda: True)

    def load(*, local_files_only):
        started.set()
        release.wait(3)
        return False

    monkeypatch.setattr(model, "_load_onnx_sync", load)
    try:
        request_model = model.for_search()
        assert started.wait(1)
        start = time.monotonic()
        assert request_model.encode(["transit"]).shape == (1, 384)
        assert model.for_search().scoring_mode == "lexical_fallback"
        assert time.monotonic() - start < 1
    finally:
        release.set()


async def test_streaming_page_cap_without_content_length(monkeypatch):
    from prism_search import fetcher

    monkeypatch.setattr(fetcher, "MAX_RESPONSE_BYTES", 120)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=httpx.ByteStream(b"a" * 150))
        )
    ) as client:
        with pytest.raises(PrismError) as caught:
            await fetch_safe_document(
                "https://example.org", region=load_region_pack(), client=client, resolve_dns=False
            )
    assert caught.value.code == ErrorCode.UPSTREAM_BROKEN


async def test_fetch_connects_to_validated_address_with_original_tls_hostname(monkeypatch):
    import socket

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ],
    )

    def handler(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "example.org"
        assert request.extensions["sni_hostname"] == "example.org"
        return httpx.Response(200, text="<article>An accessible public article.</article>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        doc = await fetch_safe_document(
            "https://example.org/article?token=secret", region=load_region_pack(), client=client
        )
    assert doc.url == doc.final_url == "https://example.org/article"


def test_doctor_reports_prewarmed_effective_scoring_mode(monkeypatch):
    from prism_search import cli
    from prism_search.tools import Runtime

    emb = PrismEmbedder(force_lexical=False)
    monkeypatch.setattr(PrismEmbedder, "prewarmed", property(lambda self: True))
    monkeypatch.setattr(emb, "_is_fastembed_available", lambda: True)
    assert emb.scoring_mode == "lexical_fallback"
    assert emb.effective_scoring_mode == emb.model_id

    runtime = Runtime(ephemeral=True)
    monkeypatch.setattr(runtime, "embedder", emb)
    try:
        out = asyncio.run(cli._doctor(runtime, live=False))
        assert out["scoring_mode"] == emb.model_id
        assert PrismEmbedder(force_lexical=True).effective_scoring_mode == "lexical_fallback"
    finally:
        runtime.close()


def test_cli_text_format_and_error_guard(tmp_path) -> None:
    with PrismStore(tmp_path / "store.sqlite") as store:
        fid, _, _ = _seed(store)
    doc_txt = _cli("doctor", "--format", "text", cache=tmp_path)
    assert doc_txt.returncode == 0 and doc_txt.stderr == ""
    assert "prism-search is ready." in doc_txt.stdout and "17 keyless" in doc_txt.stdout
    assert "scoring: lexical" in doc_txt.stdout and "try: prism-search" in doc_txt.stdout
    ins_txt = _cli("inspect", fid, "--format", "text", cache=tmp_path)
    assert ins_txt.returncode == 0 and ins_txt.stderr == ""
    assert ins_txt.stdout.startswith("summary · ") and "--view <" in ins_txt.stdout
    for view in ("passages", "terms", "hubs", "coverage", "expired"):
        out = _cli("inspect", fid, "--view", view, "--format", "text", cache=tmp_path)
        assert out.returncode == 0 and out.stderr == "" and out.stdout.startswith(view)
        assert "{'" not in out.stdout
    missing = _cli("inspect", "ev_missing", "--format", "text", cache=tmp_path)
    assert missing.returncode == 1 and missing.stdout == ""
    assert missing.stderr.startswith("error: ") and "[NOT_FOUND]" in missing.stderr
    assert "hint: Run a search first." in missing.stderr
    missing_json = _cli("expand", "fr_missing", cache=tmp_path)
    error = json.loads(missing_json.stderr)["error"]
    assert error["code"] == "NOT_FOUND" and error["hint"].startswith("Run a search first.")
    piped = _cli("doctor", cache=tmp_path)
    assert json.loads(piped.stdout)["scoring_mode"] == "lexical_fallback"
    from prism_search.cli import _parser

    parsed = _parser().parse_args(
        ["search", "sqlite docs", "--fast", "--include-domain", "sqlite.org"]
    )
    assert parsed.time_budget_s == 5.0 and parsed.include_domains == ["sqlite.org"]


def test_cli_search_text_layout_is_single_line_per_field() -> None:
    from prism_search.cli import _format_text

    payload = {
        "frontier_id": "fr_1",
        "evidence_id": "ev_1",
        "saturation_diagnosis": {
            "status": "needs_widening",
            "valid_count": 1,
            "target_yield": 8,
            "bottleneck_reason": "JS_WALL_HEAVY",
        },
        "coverage": {
            "scoring_mode": "lexical_fallback",
            "elapsed_ms": 5034,
            "providers_ok": ["bing_web", "naver_web"],
            "providers_failed": ["openalex", "naver_web"],
            "attempts": [
                {"provider": "bing_web", "status": "ok"},
                {"provider": "wikipedia", "status": "skipped"},
                {"provider": "openalex", "status": "failed", "error_code": "RATE_LIMITED"},
            ],
        },
        "results": [
            {
                "title": "Docs\n  page",
                "final_url": "https://example.org/a",
                "provider": "bing_web",
                "excerpt": "line one\nline two",
                "temporal": {
                    "temporal_status": "expired",
                    "date_basis": "standalone",
                    "observed_deadline_span": "7 October\n2025",
                },
            },
            {
                "title": "Fair",
                "url": "https://example.org/b",
                "provider": "naver_web",
                "temporal": {
                    "temporal_status": "active",
                    "date_basis": "range",
                    "end_date": "2026-12-20",
                },
            },
        ],
    }
    text = _format_text("search", payload)
    assert text.startswith("needs_widening · 1 result kept (target 8) · 5.0 s")
    assert "why: many candidate pages need JavaScript or a login" in text
    assert "[1] Docs page" in text and "dated 7 October 2025 · via bing_web" in text
    assert "active, until 2026-12-20 · via naver_web" in text
    assert "line one line two" in text
    assert "2 answered, 1 stopped at the time limit, no answer from openalex (RATE_LIMITED)" in text
    payload["saturation_diagnosis"]["valid_count"] = 9
    assert "why: the results come from one site" in _format_text("search", payload)
    assert "next: prism-search expand fr_1" in text
    assert "read: prism-search inspect ev_1 --view passages" in text


def test_cli_help_documents_every_search_option() -> None:
    from prism_search.cli import _parser

    sub = next(a for a in _parser()._actions if isinstance(a, argparse._SubParsersAction))
    for name in ("search", "expand", "similar", "inspect"):
        for action in sub.choices[name]._actions:
            assert action.help, f"{name} {action.dest} has no help text"


def test_cli_stops_quietly_on_closed_pipe(tmp_path) -> None:
    with PrismStore(tmp_path / "store.sqlite") as store:
        fid, _, _ = _seed(store)
    with subprocess.Popen(
        [sys.executable, "-m", "prism_search.cli", "inspect", fid, "--view", "coverage"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PRISM_CACHE_DIR": str(tmp_path), "PRISM_FORCE_LEXICAL": "1"},
    ) as proc:
        assert proc.stdout and proc.stderr
        try:
            assert len(proc.stdout.read(1)) == 1
            proc.stdout.close()
            proc.wait(timeout=15)
            assert proc.stderr.read() == b""
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_cli_date_tag_shows_closure_hints() -> None:
    from prism_search.cli import _date_tag

    tag = _date_tag(
        {
            "temporal_status": "upcoming",
            "date_basis": "range",
            "end_date": "2027-01-10",
            "closure_hints": ["조기마감"],
        }
    )
    assert tag == "upcoming, until 2027-01-10 (page also says: 조기마감)"
    assert "page also says" not in _date_tag(
        {"temporal_status": "active", "date_basis": "range", "end_date": "2027-01-10"}
    )


def test_cli_inspect_document_and_coverage_text_formatting(tmp_path) -> None:
    with PrismStore(tmp_path / "store.sqlite") as store:
        _, _, doc = _seed(store)
        fid = store.create_frontier(goal="transit", axes={}, constraints={})
        ev = store.commit_frontier_ring(
            fid,
            ring=0,
            seen_urls=[doc.url],
            emergent_signals={},
            query_records=[],
            constraints={},
            tool_name="verify_urls",
            payload={
                "ring": 0,
                "results": [
                    {
                        "url": doc.url,
                        "final_url": doc.final_url,
                        "content_sha256": doc.content_sha256,
                        "excerpt": "Bus lines",
                    }
                ],
                "coverage": {"attempts": [{"provider": "verify", "status": "ok"}]},
                "rejected": [{"url": "https://spa.example/app", "code": "JS_REQUIRED"}],
                "filtered": [
                    {
                        "url": "https://old.example/2024",
                        "code": "EXPIRED",
                        "reason": "deadline passed",
                    }
                ],
                "expired": [],
                "emergent_signals": {},
                "saturation_diagnosis": {"status": "satisfied"},
            },
        )

        doc_out = _cli("inspect", ev, "--view", "document", "--format", "text", cache=tmp_path)
        assert doc_out.returncode == 0
        assert "url: https://example.org/plan" in doc_out.stdout
        assert "url: None" not in doc_out.stdout
        assert "Bus lines connect cities." in doc_out.stdout

        cov_out = _cli("inspect", ev, "--view", "coverage", "--format", "text", cache=tmp_path)
        assert cov_out.returncode == 0
        assert "https://spa.example/app: rejected JS_REQUIRED" in cov_out.stdout
        assert "https://old.example/2024: filtered EXPIRED" in cov_out.stdout
        assert "{'" not in cov_out.stdout

        filtered_cov = inspect_evidence(
            ev, store=store, view="coverage", url="https://spa.example/app"
        )
        assert len(filtered_cov["items"]) == 1
        assert filtered_cov["items"][0]["code"] == "JS_REQUIRED"

        for bad_kwargs in ({"offset": -1}, {"limit": 0}, {"limit": 101}, {"limit": True}):
            with pytest.raises(PrismError) as exc:
                inspect_evidence(ev, store=store, **bad_kwargs)
            assert exc.value.code == ErrorCode.BAD_INPUT


def test_verify_main_handles_version_and_serve_mode_equals(monkeypatch, capsys) -> None:
    from prism_search import __version__, cli

    with pytest.raises(SystemExit) as exc:
        cli.verify_main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out

    captured: list[list[str]] = []
    monkeypatch.setattr(cli, "main", lambda argv: (captured.append(argv), 0)[1])
    assert cli.verify_main(["serve", "--mode=full"]) == 0
    assert captured == [["serve", "--mode=full"]]
    assert cli.verify_main(["serve"]) == 0
    assert captured[-1] == ["serve", "--mode", "verify"]


def test_mcp_reply_writes_utf8_bytes_bypassing_ascii_wrapper(monkeypatch) -> None:
    import io

    from prism_search import server

    raw = io.BytesIO()
    wrapper = io.TextIOWrapper(raw, encoding="ascii")
    monkeypatch.setattr(server.sys, "stdout", wrapper)
    server._reply(1, result={"text": "한국어 · 日本語"})
    decoded = json.loads(raw.getvalue().decode("utf-8"))
    assert decoded["result"]["text"] == "한국어 · 日本語"


@pytest.mark.asyncio
async def test_mcp_serve_allows_immediate_request_id_reuse(tmp_path) -> None:
    with PrismStore(tmp_path / "store.sqlite") as store:
        _, ev, _ = _seed(store)
    init = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "reuse-test", "version": "1"},
            },
        }
    )
    inited = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "prism_search.cli",
        "serve",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "PRISM_CACHE_DIR": str(tmp_path), "PRISM_FORCE_LEXICAL": "1"},
    )
    assert proc.stdin and proc.stdout and proc.stderr
    try:

        async def _read_reply(label: str) -> dict:
            raw = await asyncio.wait_for(proc.stdout.readline(), timeout=15.0)
            if not raw:
                err = (await asyncio.wait_for(proc.stderr.read(), timeout=5.0)).decode(
                    "utf-8", "replace"
                )
                raise AssertionError(f"MCP server exited early before {label}: {err}")
            return json.loads(raw.decode("utf-8"))

        proc.stdin.write((init + "\n" + inited + "\n").encode("utf-8"))
        await proc.stdin.drain()
        init_resp = await _read_reply("initialize")
        assert init_resp["id"] == 1
        call_msg = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/call",
                "params": {"name": "inspect_evidence", "arguments": {"handle_id": ev}},
            }
        )
        for idx in range(5):
            proc.stdin.write((call_msg + "\n").encode("utf-8"))
            await proc.stdin.drain()
            resp = await _read_reply(f"call {idx}")
            assert resp["id"] == 42
            assert "error" not in resp
        proc.stdin.close()
        await asyncio.wait_for(proc.wait(), timeout=15.0)
        assert proc.returncode == 0
        assert await asyncio.wait_for(proc.stderr.read(), timeout=5.0) == b""
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def test_no_onnx_probe_in_empty_cache_when_downloads_are_disabled(monkeypatch, tmp_path):
    from prism_search.embedder import PrismEmbedder

    monkeypatch.setenv("PRISM_CACHE_DIR", str(tmp_path))
    embedder = PrismEmbedder(auto_download=False)
    monkeypatch.setattr(embedder, "_is_fastembed_available", lambda: True)
    assert embedder.for_search().scoring_mode == "lexical_fallback"
    assert not embedder._started_background_load


@pytest.mark.parametrize("mode", ["verify", "full"])
async def test_mcp_verify_profile_applies_lightweight_defaults(monkeypatch, mode):
    import io
    from types import SimpleNamespace

    from prism_search import server

    observed = {}

    async def call(self, name, arguments):
        assert name == "verify_urls"
        observed[arguments["goal"]] = arguments
        return {"ok": True}

    frames = [
        {"id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        *[
            {
                "id": i,
                "method": "tools/call",
                "params": {
                    "name": "verify_urls",
                    "arguments": {"urls": ["https://example.org/"], "goal": goal, **options},
                },
            }
            for i, (goal, options) in enumerate(
                [("default", {}), ("override", {"expand_hubs": True, "time_budget_s": 8})], 1
            )
        ],
    ]
    stream = "\n".join(json.dumps({"jsonrpc": "2.0", **frame}) for frame in frames) + "\n"
    monkeypatch.setattr(server.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(stream.encode())))
    monkeypatch.setattr(server.Runtime, "call", call)
    await server.serve(ephemeral=True, mode=mode)
    expected = {"expand_hubs": False, "time_budget_s": 5.0} if mode == "verify" else {}
    assert observed["default"] == {"urls": ["https://example.org/"], "goal": "default", **expected}
    assert observed["override"]["expand_hubs"] is True
    assert observed["override"]["time_budget_s"] == 8
