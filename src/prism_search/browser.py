"""Optional local headless browser fallback (system Chrome/Chromium or Playwright extra)."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import os
import shutil
import sys
import tempfile
import time
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from prism_search.contracts import ErrorCode, FetchedDocument, PrismError
from prism_search.egress import BLOCK_MARKER, EgressGuardProxy
from prism_search.fetcher import parse_html_to_document
from prism_search.regions import RegionPack
from prism_search.security import (
    MAX_REDIRECTS,
    MAX_RESPONSE_BYTES,
    public_destination,
    scrub_url_credentials,
    validate_public_url,
)

_MAC_BROWSER_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)

_PATH_BROWSER_NAMES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "brave-browser",
    "msedge",
    "microsoft-edge",
)

_WINDOWS_BROWSER_PATHS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
)


def find_system_browser() -> str | None:
    """Return an executable system Chromium-family browser path if installed locally."""
    env_path = os.environ.get("PRISM_BROWSER_PATH", "").strip()
    if env_path:
        candidate = Path(env_path).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)

    if sys.platform == "darwin":
        for raw in _MAC_BROWSER_PATHS:
            p = Path(raw)
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)

    for name in _PATH_BROWSER_NAMES:
        found = shutil.which(name)
        if found:
            return found

    if sys.platform.startswith("win"):
        for raw in _WINDOWS_BROWSER_PATHS:
            p = Path(raw)
            if p.is_file():
                return str(p)

    return None


def detect_browser_backend() -> dict[str, Any]:
    """Inspect available local JS rendering backends without importing Playwright."""
    pw_installed = find_spec("playwright") is not None
    browser_path = find_system_browser()
    backend = "playwright" if pw_installed else ("system_chrome" if browser_path else None)
    return {
        "available": backend is not None,
        "backend": backend,
        "playwright_installed": pw_installed,
        "browser_path": browser_path,
    }


async def _render_via_playwright(
    clean_url: str, *, timeout_s: float, resolve_dns: bool, proxy_url: str
) -> tuple[str, str]:
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import async_playwright

    deadline = time.monotonic() + timeout_s
    redirect_exceeded = False
    nav_redirects = 0
    async with async_playwright() as pw:
        launch_args = [*_EGRESS_ARGS]
        if os.environ.get("PRISM_BROWSER_NO_SANDBOX") == "1":
            launch_args.append("--no-sandbox")
        browser = await pw.chromium.launch(
            headless=True, args=launch_args, proxy={"server": proxy_url, "bypass": "<-loopback>"}
        )
        try:
            context = await browser.new_context(ignore_https_errors=False)
            page = await context.new_page()

            def on_response(resp) -> None:
                nonlocal nav_redirects, redirect_exceeded
                if (
                    resp.status in {301, 302, 303, 307, 308}
                    and resp.request.is_navigation_request()
                ):
                    nav_redirects += 1
                    if nav_redirects > MAX_REDIRECTS:
                        redirect_exceeded = True

            page.on("response", on_response)

            async def handle_route(route) -> None:
                nonlocal redirect_exceeded
                req = route.request
                if req.resource_type in {"image", "media", "font"}:
                    await route.abort()
                    return
                hops = 0
                prev = req.redirected_from
                while prev is not None:
                    hops += 1
                    prev = prev.redirected_from
                if hops > MAX_REDIRECTS or nav_redirects > MAX_REDIRECTS:
                    redirect_exceeded = True
                    await route.abort()
                    return
                try:
                    await asyncio.to_thread(validate_public_url, req.url, resolve_dns=resolve_dns)
                except PrismError:
                    await route.abort()
                    return
                await route.continue_()

            await page.route("**/*", handle_route)
            nav_ms = max(1000, int((deadline - time.monotonic()) * 1000))
            try:
                await page.goto(clean_url, wait_until="domcontentloaded", timeout=nav_ms)
            except PlaywrightError:
                if redirect_exceeded:
                    raise PrismError(
                        ErrorCode.UPSTREAM_BROKEN,
                        f"Exceeded maximum redirects ({MAX_REDIRECTS})",
                        final_url=clean_url,
                    ) from None
                raise
            if redirect_exceeded:
                raise PrismError(
                    ErrorCode.UPSTREAM_BROKEN,
                    f"Exceeded maximum redirects ({MAX_REDIRECTS})",
                    final_url=clean_url,
                )
            remaining = deadline - time.monotonic()
            if remaining > 0.5:
                with contextlib.suppress(PlaywrightError, TimeoutError):
                    await page.wait_for_load_state(
                        "networkidle", timeout=int(min(3.0, remaining) * 1000)
                    )
            final_url = await asyncio.to_thread(
                validate_public_url, page.url, resolve_dns=resolve_dns
            )
            html = await page.content()
        finally:
            await browser.close()

    if len(html.encode("utf-8", errors="ignore")) > MAX_RESPONSE_BYTES:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN,
            "Rendered page exceeds the size limit",
            final_url=scrub_url_credentials(final_url),
        )
    return scrub_url_credentials(final_url), html


# Send all browser traffic, loopback included, through the egress guard and keep WebRTC UDP
# from reaching the network outside it.
_EGRESS_ARGS = (
    "--proxy-bypass-list=<-loopback>",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-quic",
)


async def _render_via_system_chrome(
    binary: str, clean_url: str, *, timeout_s: float, proxy_url: str
) -> tuple[str, str]:
    profile_dir = tempfile.TemporaryDirectory(prefix="prism-render-")
    try:
        return await _run_system_chrome(
            binary, clean_url, timeout_s=timeout_s, proxy_url=proxy_url, profile=profile_dir.name
        )
    finally:
        with contextlib.suppress(OSError):
            profile_dir.cleanup()


async def _run_system_chrome(
    binary: str, clean_url: str, *, timeout_s: float, proxy_url: str, profile: str
) -> tuple[str, str]:
    """Run headless Chromium ``--dump-dom`` through the egress proxy.

    Note: ``--dump-dom`` cannot report redirected paths inside TLS (``CONNECT``) tunnels.
    ``render="auto"`` pre-resolves HTTP/HTTPS redirects in ``fetch_safe_document`` first, and the
    optional Playwright backend reports all HTTPS/JS ``final_url`` values directly.
    """
    args = [
        binary,
        f"--proxy-server={proxy_url}",
        *_EGRESS_ARGS,
        f"--user-data-dir={profile}",
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--virtual-time-budget=5000",
        "--dump-dom",
    ]
    if os.environ.get("PRISM_BROWSER_NO_SANDBOX") == "1":
        args.append("--no-sandbox")
    args.extend(["--", clean_url])

    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        if getattr(proc, "stdout", None) is not None:
            deadline = time.monotonic() + timeout_s
            stdout_buf = bytearray()

            async def _read_bounded() -> bytes:
                while chunk := await proc.stdout.read(65536):
                    if len(stdout_buf) + len(chunk) > MAX_RESPONSE_BYTES:
                        with contextlib.suppress(ProcessLookupError):
                            proc.kill()
                        await proc.wait()
                        raise PrismError(
                            ErrorCode.UPSTREAM_BROKEN,
                            "Rendered page exceeds the streaming byte limit",
                            final_url=clean_url,
                        )
                    stdout_buf.extend(chunk)
                remaining = max(0.1, deadline - time.monotonic())
                await asyncio.wait_for(proc.wait(), timeout=remaining)
                return bytes(stdout_buf)

            stdout = await asyncio.wait_for(_read_bounded(), timeout=timeout_s)
        else:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise PrismError(
            ErrorCode.TIMEOUT,
            f"Headless browser timed out for {clean_url}",
            final_url=clean_url,
        ) from exc
    except BaseException:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
        raise

    if len(stdout) > MAX_RESPONSE_BYTES:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN,
            "Rendered page exceeds the streaming byte limit",
            final_url=clean_url,
        )
    html = stdout.decode("utf-8", errors="replace")
    if proc.returncode != 0 or len(html.strip()) < 32:
        raise PrismError(
            ErrorCode.JS_REQUIRED,
            f"Headless browser failed to render {clean_url}",
            hint="Open this URL in an interactive browser if the answer depends on it.",
            final_url=clean_url,
        )
    return clean_url, html


async def render_url_html(
    url: str,
    *,
    timeout_s: float = 12.0,
    resolve_dns: bool = True,
) -> tuple[str, str]:
    """Validate a public URL (SSRF check) and render its DOM using an available local browser.

    Every request the browser makes goes through ``EgressGuardProxy``. A render that asked for
    a private or non-public destination is refused as a whole, so redirects and scripts cannot
    turn a public page into a view of localhost, the intranet or cloud metadata.
    """
    clean_url, _ = await asyncio.to_thread(public_destination, url, resolve_dns=resolve_dns)
    info = detect_browser_backend()
    if not info["backend"]:
        raise PrismError(
            ErrorCode.JS_REQUIRED,
            "No local browser backend available for JS rendering",
            hint="Install Google Chrome/Chromium, or install the browser extra: "
            "uv pip install 'prism-search[browser]' && playwright install chromium.",
            final_url=clean_url,
        )

    async with EgressGuardProxy(resolve_dns=resolve_dns) as proxy:
        try:
            final_url, html = await _render_with_backend(
                info, clean_url, timeout_s=timeout_s, resolve_dns=resolve_dns, proxy_url=proxy.url
            )
        except PrismError:
            if proxy.blocked:
                raise PrismError(
                    ErrorCode.SSRF_BLOCKED,
                    f"Rendering {clean_url} requested a private or non-public destination",
                    hint="The page redirected or sent requests to a blocked address; "
                    "the render was refused.",
                    final_url=clean_url,
                ) from None
            if proxy.redirect_limit_exceeded:
                raise PrismError(
                    ErrorCode.UPSTREAM_BROKEN,
                    f"Exceeded maximum redirects ({MAX_REDIRECTS})",
                    final_url=clean_url,
                ) from None
            raise
        blocked = list(proxy.blocked)
        redirect_exceeded = proxy.redirect_limit_exceeded
        last_http_doc = proxy.last_http_document_url

    if blocked or BLOCK_MARKER in html:
        raise PrismError(
            ErrorCode.SSRF_BLOCKED,
            f"Rendering {clean_url} requested a private or non-public destination",
            hint="The page redirected or sent requests to a blocked address; the render was refused.",
            final_url=clean_url,
        )
    if redirect_exceeded:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN,
            f"Exceeded maximum redirects ({MAX_REDIRECTS})",
            final_url=clean_url,
        )
    if final_url == clean_url and last_http_doc:
        final_url = last_http_doc
    return final_url, html


async def _render_with_backend(
    info: dict[str, Any], clean_url: str, *, timeout_s: float, resolve_dns: bool, proxy_url: str
) -> tuple[str, str]:
    if info["backend"] == "playwright":
        try:
            return await _render_via_playwright(
                clean_url, timeout_s=timeout_s, resolve_dns=resolve_dns, proxy_url=proxy_url
            )
        except PrismError:
            raise
        except Exception as exc:  # noqa: BLE001
            # If playwright package exists without chromium binary installed, try system Chrome.
            if info["browser_path"]:
                return await _render_via_system_chrome(
                    info["browser_path"], clean_url, timeout_s=timeout_s, proxy_url=proxy_url
                )
            raise PrismError(
                ErrorCode.JS_REQUIRED,
                f"Playwright failed to render {clean_url}: {type(exc).__name__}",
                hint="Run `playwright install chromium` or install Google Chrome/Chromium.",
                final_url=clean_url,
            ) from exc
    return await _render_via_system_chrome(
        info["browser_path"], clean_url, timeout_s=timeout_s, proxy_url=proxy_url
    )


async def render_safe_document(
    url: str,
    *,
    region: RegionPack,
    timeout_s: float = 12.0,
    freshness_days: int | None = None,
    published_hint: str | None = None,
    resolve_dns: bool = True,
) -> FetchedDocument:
    """Render a JS-heavy public URL via local browser and parse into FetchedDocument."""
    rewritten = scrub_url_credentials(region.rewrite_url(url))
    final_url, html = await render_url_html(rewritten, timeout_s=timeout_s, resolve_dns=resolve_dns)
    today = dt.date.fromisoformat(region.now_context().iso_date)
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
        await asyncio.gather(parse, return_exceptions=True)
        raise
