"""Small MCP stdio transport. Search and validation imports are deferred until tools/call."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from prism_search import __version__
from prism_search.tools import VERIFY_PROFILE_DEFAULTS, Runtime, tools_for_mode

# The server implements the initialize/initialized handshake revisions.
PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        self.code = code
        super().__init__(message)


def _reply(request_id, **body) -> None:
    message = json.dumps(
        {"jsonrpc": "2.0", "id": request_id, **body}, ensure_ascii=False, separators=(",", ":")
    )
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write((message + "\n").encode("utf-8"))
        buf.flush()
    else:
        print(message, flush=True)


class _StdinLineReader:
    """Read newline-delimited JSON-RPC frames without holding Windows synchronous pipe locks.

    On Windows, anonymous pipes from ``subprocess.PIPE`` use synchronous I/O; keeping a worker
    thread blocked in ``ReadFile(stdin)`` deadlocks DLL initialization (such as OpenBLAS/numpy)
    that queries ``fstat``/``GetFileType`` on ``stdin``. Polling ``PeekNamedPipe`` avoids holding
    the NT file-object lock while idle.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def _pop_line(self) -> bytes | None:
        nl = self._buf.find(b"\n")
        if nl != -1:
            line = bytes(self._buf[: nl + 1])
            del self._buf[: nl + 1]
            return line
        return None

    def _flush_rest(self) -> bytes:
        rest = bytes(self._buf)
        self._buf.clear()
        return rest

    def readline(self) -> bytes:
        if sys.platform != "win32":
            return sys.stdin.buffer.readline()

        if (ready := self._pop_line()) is not None:
            return ready

        import ctypes
        import msvcrt

        try:
            fd = sys.stdin.buffer.fileno()
            handle = msvcrt.get_osfhandle(fd)
        except (AttributeError, OSError, ValueError):
            return self._flush_rest() + sys.stdin.buffer.readline()

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        peek = kernel32.PeekNamedPipe
        peek.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.c_void_p,
        ]
        peek.restype = ctypes.c_int

        avail = ctypes.c_ulong(0)
        while True:
            ok = peek(ctypes.c_void_p(handle), None, 0, None, ctypes.byref(avail), None)
            if not ok:
                err = ctypes.get_last_error()
                if err in (109, 232, 233):  # BROKEN_PIPE, NO_DATA, PIPE_NOT_CONNECTED
                    return self._flush_rest()
                return self._flush_rest() + sys.stdin.buffer.readline()
            if avail.value > 0:
                chunk = os.read(fd, min(avail.value, 65536))
                if not chunk:
                    return self._flush_rest()
                self._buf.extend(chunk)
                if (ready := self._pop_line()) is not None:
                    return ready
                continue
            time.sleep(0.01)


async def serve(*, ephemeral: bool = False, mode: str = "full") -> None:
    exposed_tools = tools_for_mode(mode)
    allowed_names = {tool["name"] for tool in exposed_tools}
    runtime = Runtime(ephemeral)
    running: dict[int | str, asyncio.Task] = {}
    initialized = False

    async def call(request_id, name: str, arguments: dict) -> None:
        from prism_search.contracts import PrismError

        me = asyncio.current_task()
        try:
            try:
                if mode == "verify" and name == "verify_urls":
                    arguments = {**VERIFY_PROFILE_DEFAULTS, **arguments}
                data = await runtime.call(name, arguments)
                failed = data.get("ok") is False
            except PrismError as exc:
                data = {"ok": False, "tool": name, "error": exc.to_dict()}
                failed = True
            except Exception as exc:
                # Keep local file paths, credential-bearing URLs and tracebacks off the wire.
                data = {
                    "ok": False,
                    "tool": name,
                    "error": {"code": "INTERNAL_ERROR", "message": type(exc).__name__},
                }
                failed = True
            result = {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                "isError": failed,
            }
            if running.get(request_id) is me:
                running.pop(request_id, None)
            _reply(request_id, result=result)
        finally:
            if running.get(request_id) is me:
                running.pop(request_id, None)

    stdin_reader = _StdinLineReader()
    try:
        while line := await asyncio.to_thread(stdin_reader.readline):
            request_id = None
            try:
                try:
                    msg = json.loads(line)
                except (ValueError, UnicodeError):
                    raise RpcError(-32700, "Parse error") from None
                if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                    raise RpcError(-32600, "Invalid request")
                method = msg.get("method")
                if not isinstance(method, str):
                    raise RpcError(-32600, "Invalid method")
                params = msg.get("params", {})
                if "id" not in msg:
                    if method == "notifications/cancelled" and isinstance(params, dict):
                        cancelled = params.get("requestId")
                        if type(cancelled) in (int, str) and cancelled in running:
                            running[cancelled].cancel()
                    continue
                if type(msg["id"]) not in (int, str):
                    raise RpcError(-32600, "Invalid request ID")
                request_id = msg["id"]
                if not isinstance(params, dict):
                    raise RpcError(-32602, "Invalid params")
                if method == "initialize":
                    version = params.get("protocolVersion")
                    if not isinstance(version, str):
                        raise RpcError(-32602, "Missing protocolVersion")
                    initialized = True
                    result = {
                        "protocolVersion": version if version in PROTOCOLS else PROTOCOLS[-1],
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "prism-search", "version": __version__},
                    }
                elif method == "ping":
                    result = {}
                elif method not in {"tools/list", "tools/call"}:
                    raise RpcError(-32601, "Method not found")
                elif not initialized:
                    raise RpcError(-32600, "Initialize the server first")
                elif method == "tools/list":
                    result = {"tools": exposed_tools}
                else:
                    name = params.get("name")
                    arguments = params.get("arguments", {})
                    if not isinstance(name, str) or name not in allowed_names:
                        raise RpcError(-32602, "Unknown tool name")
                    if not isinstance(arguments, dict) or request_id in running:
                        raise RpcError(-32602, "Invalid arguments or duplicate request ID")
                    task = asyncio.create_task(call(request_id, name, arguments))
                    running[request_id] = task
                    task.add_done_callback(
                        lambda t, key=request_id: (
                            running.pop(key, None) if running.get(key) is t else None
                        )
                    )
                    continue
                _reply(request_id, result=result)
            except RpcError as exc:
                _reply(request_id, error={"code": exc.code, "message": str(exc)})
    finally:
        if running:
            await asyncio.gather(*running.values(), return_exceptions=True)
        runtime.close()
