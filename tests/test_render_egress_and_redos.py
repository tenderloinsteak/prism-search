"""Regression tests for the browser egress guard and linear-time HTML classifiers."""

from __future__ import annotations

import asyncio
import time

import pytest

from prism_search import browser, egress, temporal
from prism_search.contracts import ErrorCode, PrismError
from prism_search.security import classify_wall_or_spa

_SECRET = b"INTERNAL_SECRET_MARKER"


async def _start_origin() -> tuple[asyncio.AbstractServer, int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        body = b"<html><body><p>" + _SECRET + b"</p></body></html>"
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def _proxy_get(proxy_port: int, request: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
    writer.write(request)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    return data


async def test_egress_proxy_refuses_private_targets_and_records_them() -> None:
    origin, port = await _start_origin()
    try:
        async with egress.EgressGuardProxy(resolve_dns=False) as proxy:
            plain = await _proxy_get(
                proxy.port,
                f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode(),
            )
            tunnel = await _proxy_get(
                proxy.port, b"CONNECT 169.254.169.254:443 HTTP/1.1\r\nHost: x\r\n\r\n"
            )
            mapped = await _proxy_get(
                proxy.port, b"CONNECT [::ffff:127.0.0.1]:443 HTTP/1.1\r\nHost: x\r\n\r\n"
            )
            blocked = list(proxy.blocked)
    finally:
        origin.close()
        await origin.wait_closed()

    for reply in (plain, tunnel, mapped):
        assert reply.startswith(b"HTTP/1.1 403")
        assert _SECRET not in reply
    assert len(blocked) == 3


async def test_egress_proxy_relays_public_destination_to_pinned_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin, port = await _start_origin()
    # A public hostname whose checked address is pinned; here the pin points at the test origin.
    monkeypatch.setattr(
        egress, "public_destination", lambda url, resolve_dns=True: (url, "127.0.0.1")
    )
    try:
        async with egress.EgressGuardProxy() as proxy:
            reply = await _proxy_get(
                proxy.port,
                f"GET http://public.example:{port}/page HTTP/1.1\r\n"
                f"Host: public.example:{port}\r\nProxy-Connection: keep-alive\r\n\r\n".encode(),
            )
            assert proxy.blocked == []
    finally:
        origin.close()
        await origin.wait_closed()
    assert reply.startswith(b"HTTP/1.1 200")
    assert _SECRET in reply


async def test_render_is_refused_when_page_reaches_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A public page that redirects or fetches into loopback must not yield a rendered DOM."""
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

    async def fake_backend(info, clean_url, *, timeout_s, resolve_dns, proxy_url):
        port = int(proxy_url.rsplit(":", 1)[1])
        # Simulate the browser following a redirect to cloud metadata through the guard.
        await _proxy_get(
            port, b"GET http://169.254.169.254/latest/meta-data/ HTTP/1.1\r\nHost: x\r\n\r\n"
        )
        return clean_url, "<html><body>metadata leaked?</body></html>"

    monkeypatch.setattr(browser, "_render_with_backend", fake_backend)
    with pytest.raises(PrismError) as exc:
        await browser.render_url_html("https://public.example.org/", resolve_dns=False)
    assert exc.value.code == ErrorCode.SSRF_BLOCKED


async def test_system_chrome_is_launched_through_guard_with_isolated_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict = {}

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return (
                b"<html><head><title>ok</title></head><body><p>rendered page</p></body></html>",
                b"",
            )

        def kill(self) -> None:
            pass

        async def wait(self) -> int:
            return 0

    async def fake_exec(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    await browser._render_via_system_chrome(
        "/usr/bin/google-chrome",
        "https://example.org/",
        timeout_s=5,
        proxy_url="http://127.0.0.1:9",
    )
    args = captured["args"]
    assert "--proxy-server=http://127.0.0.1:9" in args
    assert "--proxy-bypass-list=<-loopback>" in args
    assert any(a.startswith("--user-data-dir=") for a in args)
    assert captured["kwargs"]["stdin"] == asyncio.subprocess.DEVNULL


@pytest.mark.parametrize(
    "fragment",
    [
        "<div ",
        "<div id ",
        '<div id="root" ',
        "<input ",
        "<script ",
        "<noscript ",
        "<noscript>",
        "<",
    ],
)
def test_wall_and_spa_classifier_is_linear_on_tag_floods(fragment: str) -> None:
    html = fragment * ((1024 * 1024) // len(fragment))
    started = time.perf_counter()
    classify_wall_or_spa(html, "", "")
    assert time.perf_counter() - started < 1.0


def test_classifier_keeps_spa_and_noscript_detection() -> None:
    shell = '<html><body><div class="a" id="root" data-x="1">  </div><script src="a.js"></script>'
    assert classify_wall_or_spa(shell, "", "") == ErrorCode.JS_REQUIRED
    noscript = "<noscript class=n>You need to enable JavaScript to run this app.</noscript>"
    assert classify_wall_or_spa(noscript, "", "") == ErrorCode.JS_REQUIRED
    assert classify_wall_or_spa('<div id="main"><p>static</p></div>', "static text", "") is None


def test_bibliography_heading_scan_is_linear_and_still_matches() -> None:
    started = time.perf_counter()
    temporal._BIBLIOGRAPHY_HEADING_RE.search("\t \n" * 300_000)
    assert time.perf_counter() - started < 1.0
    assert temporal._BIBLIOGRAPHY_HEADING_RE.search("Body\n\n   References\n[1] Source") is not None


def test_cli_render_flag_reaches_verify_as_local_option(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--render` stays available on the CLI even though MCP callers cannot set it."""
    from prism_search import cli
    from prism_search.pipelines import verify as verify_mod

    seen: dict = {}

    async def fake_verify_urls(*, store, embedder, render=None, **kwargs):
        seen["render"] = render
        seen["urls"] = kwargs["urls"]
        raise PrismError(ErrorCode.BAD_INPUT, "stop after capture")

    monkeypatch.setattr(verify_mod, "verify_urls", fake_verify_urls)
    code = cli.main(
        ["verify", "https://example.org/", "--render", "always", "--ephemeral", "--format", "json"]
    )
    capsys.readouterr()
    assert code != 0
    assert seen == {"render": "always", "urls": ["https://example.org/"]}


async def test_render_reports_ssrf_blocked_even_when_backend_raises_js_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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

    async def fake_backend(info, clean_url, *, timeout_s, resolve_dns, proxy_url):
        port = int(proxy_url.rsplit(":", 1)[1])
        await _proxy_get(port, b"CONNECT 127.0.0.1:8443 HTTP/1.1\r\nHost: 127.0.0.1:8443\r\n\r\n")
        raise PrismError(ErrorCode.JS_REQUIRED, "Headless browser failed to render")

    monkeypatch.setattr(browser, "_render_with_backend", fake_backend)
    with pytest.raises(PrismError) as exc:
        await browser.render_url_html("https://public.example.org/", resolve_dns=False)
    assert exc.value.code == ErrorCode.SSRF_BLOCKED


async def test_system_chrome_kills_process_on_stdout_overflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prism_search.security import MAX_RESPONSE_BYTES

    killed = False

    class _OverflowProc:
        returncode = None

        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            chunk = b"A" * 65536
            for _ in range((MAX_RESPONSE_BYTES // len(chunk)) + 2):
                self.stdout.feed_data(chunk)
            self.stdout.feed_eof()

        def kill(self) -> None:
            nonlocal killed
            killed = True
            self.returncode = -9

        async def wait(self) -> int:
            return -9

    async def fake_exec(*_args, **_kwargs):
        return _OverflowProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(PrismError) as exc:
        await browser._render_via_system_chrome(
            "/usr/bin/google-chrome",
            "https://example.org/",
            timeout_s=5,
            proxy_url="http://127.0.0.1:9",
        )
    assert exc.value.code == ErrorCode.UPSTREAM_BROKEN
    assert killed is True


async def test_egress_proxy_survives_client_half_close_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin, port = await _start_origin()
    monkeypatch.setattr(
        egress, "public_destination", lambda url, resolve_dns=True: (url, "127.0.0.1")
    )
    try:
        async with egress.EgressGuardProxy() as proxy:
            reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
            writer.write(
                f"GET http://public.example:{port}/page HTTP/1.1\r\n"
                f"Host: public.example:{port}\r\n\r\n".encode()
            )
            await writer.drain()
            writer.write_eof()
            reply = await asyncio.wait_for(reader.read(), 10)
            writer.close()
    finally:
        origin.close()
        await origin.wait_closed()
    assert reply.startswith(b"HTTP/1.1 200")
    assert _SECRET in reply


def test_kr_whitespace_flood_end_to_end_is_linear() -> None:
    from prism_search.fetcher import parse_html_to_document
    from prism_search.regions import load_region_pack

    html = (
        "<html><head><title>테스트</title></head><body><main><pre>모집 "
        + (" \n" * 40_000)
        + " 안내</pre></main></body></html>"
    )
    started = time.perf_counter()
    parse_html_to_document(
        url="https://a.example/kr",
        final_url="https://a.example/kr",
        html=html,
        region=load_region_pack("kr"),
    )
    assert time.perf_counter() - started < 0.5


def test_all_package_string_regexes_are_fast_on_adversarial_inputs() -> None:
    import importlib
    import pkgutil
    import re

    import prism_search

    payloads = (
        " \t\n" * 6000,
        "2026-" * 4000,
        "<div id='x' class='y' " * 1200,
        "version 1.2.3 release " * 1500,
        "[1] " * 6000,
        "/a/b/c/" * 4000,
    )

    def _patterns(obj):
        if isinstance(obj, re.Pattern) and isinstance(obj.pattern, str):
            yield obj
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                if isinstance(item, re.Pattern) and isinstance(item.pattern, str):
                    yield item
        elif isinstance(obj, dict):
            for item in obj.values():
                if isinstance(item, re.Pattern) and isinstance(item.pattern, str):
                    yield item

    slow: list[tuple[str, float]] = []
    for mod_info in pkgutil.walk_packages(prism_search.__path__, "prism_search."):
        mod = importlib.import_module(mod_info.name)
        for attr, val in list(vars(mod).items()):
            for pat in _patterns(val):
                for sample in payloads:
                    t0 = time.perf_counter()
                    pat.search(sample)
                    dt = time.perf_counter() - t0
                    if dt > 0.25:
                        slow.append((f"{mod_info.name}.{attr}", dt))
    assert slow == []


async def test_egress_proxy_enforces_max_redirects_and_records_last_html_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prism_search.security import MAX_REDIRECTS

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        target = head.split(b" ", 2)[1].decode("ascii", "replace")
        if target.startswith("/hop/"):
            idx = int(target.rsplit("/", 1)[1])
            writer.write(
                f"HTTP/1.1 302 Found\r\nLocation: /hop/{idx + 1}\r\nConnection: close\r\n"
                f"Content-Length: 0\r\n\r\n".encode()
            )
        else:
            body = b"<html><body><p>final destination body</p></body></html>"
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
            )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(
        egress, "public_destination", lambda url, resolve_dns=True: (url, "127.0.0.1")
    )
    monkeypatch.setattr(
        browser, "public_destination", lambda url, resolve_dns=True: (url, "127.0.0.1")
    )
    try:
        async with egress.EgressGuardProxy() as proxy:
            for hop in range(MAX_REDIRECTS):
                r = await _proxy_get(
                    proxy.port,
                    f"GET http://public.example:{port}/hop/{hop} HTTP/1.1\r\n"
                    f"Host: public.example:{port}\r\n\r\n".encode(),
                )
                assert r.startswith(b"HTTP/1.1 302")
                assert proxy.redirect_limit_exceeded is False
            blocked = await _proxy_get(
                proxy.port,
                f"GET http://public.example:{port}/hop/{MAX_REDIRECTS} HTTP/1.1\r\n"
                f"Host: public.example:{port}\r\n\r\n".encode(),
            )
            assert blocked.startswith(b"HTTP/1.1 403")
            assert proxy.redirect_limit_exceeded is True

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

        async def fake_redirect_render(info, clean_url, *, timeout_s, resolve_dns, proxy_url):
            p = int(proxy_url.rsplit(":", 1)[1])
            await _proxy_get(
                p,
                f"GET http://public.example:{port}/hop/0 HTTP/1.1\r\n"
                f"Host: public.example:{port}\r\n\r\n".encode(),
            )
            await _proxy_get(
                p,
                f"GET http://public.example:{port}/final?token=secret&v=1 HTTP/1.1\r\n"
                f"Host: public.example:{port}\r\nAccept: text/html\r\n\r\n".encode(),
            )
            return clean_url, "<html><body><p>final destination body</p></body></html>"

        monkeypatch.setattr(browser, "_render_with_backend", fake_redirect_render)
        final_url, _ = await browser.render_url_html(
            f"http://public.example:{port}/hop/0", resolve_dns=True
        )
        assert final_url == f"http://public.example:{port}/final?v=1"
    finally:
        server.close()
        await server.wait_closed()
