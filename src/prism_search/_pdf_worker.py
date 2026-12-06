"""Subprocess worker for bounded, killable PDF text extraction."""

from __future__ import annotations

import json
import sys

from prism_search.contracts import ErrorCode, PrismError
from prism_search.fetcher import extract_pdf_raw
from prism_search.security import MAX_RESPONSE_BYTES


def main() -> int:
    data = sys.stdin.buffer.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        payload: dict[str, object] = {
            "ok": False,
            "code": ErrorCode.UPSTREAM_BROKEN.value,
            "message": "PDF exceeds size limit",
        }
    else:
        try:
            payload = {"ok": True, "data": extract_pdf_raw(data)}
        except PrismError as exc:
            payload = {
                "ok": False,
                "code": exc.code.value,
                "message": exc.message,
                "hint": exc.hint,
            }
        except Exception:  # noqa: BLE001
            payload = {
                "ok": False,
                "code": ErrorCode.UPSTREAM_BROKEN.value,
                "message": "Could not parse PDF",
            }
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
