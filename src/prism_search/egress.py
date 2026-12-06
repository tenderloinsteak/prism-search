"""Loopback egress proxy that admits only public destinations for the headless browser.

The browser resolves nothing itself: every navigation, redirect hop, subresource, fetch and
WebSocket goes through this proxy. Each request target passes ``public_destination`` and the
proxy connects to the address that check selected, so DNS rebinding cannot swap it afterwards.
"""

from __future__ import annotations

import asyncio
import contextlib
from urllib.parse import urlsplit

from prism_search.contracts import PrismError
from prism_search.security import MAX_REDIRECTS, public_destination, scrub_url_credentials

_MAX_HEAD_BYTES = 64 * 1024
_HEAD_TIMEOUT_S = 15.0
_CONNECT_TIMEOUT_S = 10.0
_RELAY_TIMEOUT_S = 30.0
_RELAY_CHUNK = 64 * 1024
_HOP_BY_HOP = frozenset(
    {b"connection", b"keep-alive", b"proxy-connection", b"proxy-authorization", b"te", b"upgrade"}
)

BLOCK_MARKER = "prism-egress-blocked"
_BLOCK_BODY = (
    f"<!doctype html><title>{BLOCK_MARKER}</title><p>{BLOCK_MARKER}: "
    "private or non-public destination refused</p>"
).encode()
_REDIRECT_LIMIT_BODY = (
    b"<!doctype html><title>Too Many Redirects</title><p>Exceeded maximum redirects</p>"
)


def _split_authority(authority: str) -> tuple[str, int] | None:
    """Split ``host:port`` or ``[v6]:port`` from a CONNECT target."""
    authority = authority.strip()
    if authority.startswith("["):
        host, sep, rest = authority[1:].partition("]")
        if not sep or not rest.startswith(":"):
            return None
        port_text = rest[1:]
    else:
        host, sep, port_text = authority.rpartition(":")
        if not sep:
            return None
    if not host or not port_text.isdigit():
        return None
    port = int(port_text)
    if not 0 < port < 65536:
        return None
    return host, port


def _parse_http_response_head(head: bytes) -> tuple[int, str]:
    """Return ``(status_code, mime)`` from an HTTP response header block."""
    status_line, _, rest = head[:-4].partition(b"\r\n")
    parts = status_line.split(b" ", 2)
    status_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    mime = ""
    for line in rest.split(b"\r\n"):
        name, sep, val = line.partition(b":")
        if sep and name.strip().lower() == b"content-type":
            mime = val.decode("latin-1", errors="ignore").split(";", 1)[0].strip().lower()
            break
    return status_code, mime


class EgressGuardProxy:
    """Async context manager that serves an HTTP/CONNECT proxy on 127.0.0.1."""

    def __init__(self, *, resolve_dns: bool = True) -> None:
        self.resolve_dns = resolve_dns
        self.blocked: list[str] = []
        self.http_redirects: int = 0
        self.redirect_limit_exceeded: bool = False
        self.last_http_document_url: str | None = None
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task] = set()
        self._writers: set[asyncio.StreamWriter] = set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def __aenter__(self) -> EgressGuardProxy:
        self._server = await asyncio.start_server(
            self._accept, "127.0.0.1", 0, limit=_MAX_HEAD_BYTES
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._server is not None:
            self._server.close()
        for writer in list(self._writers):
            writer.close()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._server is not None:
            with contextlib.suppress(Exception):
                await self._server.wait_closed()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self._writers.add(writer)
        try:
            await self._serve(reader, writer)
        except (asyncio.CancelledError, ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        except (asyncio.LimitOverrunError, ValueError, TimeoutError):
            await self._reply(writer, b"400 Bad Request")
        finally:
            self._writers.discard(writer)
            writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _reply(self, writer: asyncio.StreamWriter, status: bytes, body: bytes = b"") -> None:
        with contextlib.suppress(Exception):
            writer.write(
                b"HTTP/1.1 " + status + b"\r\nContent-Type: text/html\r\nConnection: close\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
            )
            await writer.drain()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT_S)
        request_line, _, header_block = head[:-4].partition(b"\r\n")
        method, target, version = request_line.decode("latin-1").split(" ", 2)
        is_connect = method.upper() == "CONNECT"

        if is_connect:
            authority = _split_authority(target)
            if authority is None:
                await self._reply(writer, b"400 Bad Request")
                return
            host, port = authority
            check_url = f"https://[{host}]:{port}/" if ":" in host else f"https://{host}:{port}/"
        else:
            if not target.lower().startswith("http://"):
                await self._reply(writer, b"400 Bad Request")
                return
            check_url = target

        try:
            _, pinned_ip = await asyncio.to_thread(
                public_destination, check_url, resolve_dns=self.resolve_dns
            )
        except PrismError:
            self.blocked.append(scrub_url_credentials(check_url))
            await self._reply(writer, b"403 Forbidden", _BLOCK_BODY)
            return

        if not is_connect:
            parts = urlsplit(check_url)
            host, port = parts.hostname or "", parts.port or 80
        upstream_r, upstream_w = await asyncio.wait_for(
            asyncio.open_connection(pinned_ip or host, port), _CONNECT_TIMEOUT_S
        )
        self._writers.add(upstream_w)
        try:
            if is_connect:
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await self._relay(reader, writer, upstream_r, upstream_w)
            else:
                parts = urlsplit(check_url)
                origin_form = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                lines = [f"{method} {origin_form} {version}".encode("latin-1")]
                req_accept = b""
                for line in header_block.split(b"\r\n"):
                    name = line.split(b":", 1)[0].strip().lower()
                    if name == b"accept":
                        req_accept = line.split(b":", 1)[1].strip().lower()
                    if line and name not in _HOP_BY_HOP:
                        lines.append(line)
                lines.append(b"Connection: close")
                upstream_w.write(b"\r\n".join(lines) + b"\r\n\r\n")
                await upstream_w.drain()

                c2u_task = asyncio.create_task(self._forward_c2u(reader, upstream_w))
                try:
                    resp_head = await asyncio.wait_for(
                        upstream_r.readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT_S
                    )
                except asyncio.IncompleteReadError as exc:
                    if exc.partial:
                        writer.write(exc.partial)
                        await writer.drain()
                    return
                finally:
                    if not c2u_task.done():
                        c2u_task.cancel()
                    await asyncio.gather(c2u_task, return_exceptions=True)

                status_code, resp_mime = _parse_http_response_head(resp_head)
                if status_code in {301, 302, 303, 307, 308}:
                    self.http_redirects += 1
                    if self.http_redirects > MAX_REDIRECTS:
                        self.redirect_limit_exceeded = True
                        await self._reply(writer, b"403 Forbidden", _REDIRECT_LIMIT_BODY)
                        return
                elif (
                    status_code == 200
                    and resp_mime in {"text/html", "application/xhtml+xml"}
                    and (not req_accept or b"text/html" in req_accept)
                ):
                    self.last_http_document_url = scrub_url_credentials(check_url)

                writer.write(resp_head)
                await writer.drain()
                await self._relay(reader, writer, upstream_r, upstream_w)
        finally:
            self._writers.discard(upstream_w)
            upstream_w.close()

    @staticmethod
    async def _forward_c2u(
        client_r: asyncio.StreamReader, upstream_w: asyncio.StreamWriter
    ) -> None:
        while chunk := await client_r.read(_RELAY_CHUNK):
            upstream_w.write(chunk)
            await upstream_w.drain()
        if upstream_w.can_write_eof():
            with contextlib.suppress(OSError, RuntimeError):
                upstream_w.write_eof()

    @staticmethod
    async def _relay(
        client_r: asyncio.StreamReader,
        client_w: asyncio.StreamWriter,
        upstream_r: asyncio.StreamReader,
        upstream_w: asyncio.StreamWriter,
    ) -> None:
        async def c2u() -> None:
            while chunk := await client_r.read(_RELAY_CHUNK):
                upstream_w.write(chunk)
                await upstream_w.drain()
            if upstream_w.can_write_eof():
                with contextlib.suppress(OSError, RuntimeError):
                    upstream_w.write_eof()

        async def u2c() -> None:
            while chunk := await upstream_r.read(_RELAY_CHUNK):
                client_w.write(chunk)
                await client_w.drain()

        c2u_task = asyncio.create_task(c2u())
        u2c_task = asyncio.create_task(u2c())
        try:
            async with asyncio.timeout(_RELAY_TIMEOUT_S):
                done, _ = await asyncio.wait(
                    {c2u_task, u2c_task}, return_when=asyncio.FIRST_COMPLETED
                )
                if u2c_task not in done and c2u_task.exception() is None:
                    await u2c_task
        finally:
            for task in (c2u_task, u2c_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(c2u_task, u2c_task, return_exceptions=True)
