"""Offline unit tests for the CLI output helpers and the sync SDK loop guard."""

from __future__ import annotations

import inspect
import json
import sys

import pytest

from prism_search.cli import _format_text, _print_error, _resolve_format, main
from prism_search.contracts import PrismError
from prism_search.sdk import _run_sync


def test_resolve_format_passthrough_and_auto(monkeypatch):
    assert _resolve_format("json") == "json"
    assert _resolve_format("text") == "text"

    class Tty:
        def isatty(self):
            return True

    class Piped:
        def isatty(self):
            return False

    class Broken:
        def isatty(self):
            raise ValueError("no tty")

    monkeypatch.setattr(sys, "stdout", Tty())
    assert _resolve_format("auto") == "text"

    monkeypatch.setattr(sys, "stdout", Piped())
    assert _resolve_format("auto") == "json"

    monkeypatch.setattr(sys, "stdout", Broken())
    assert _resolve_format("auto") == "json"


def test_print_error_text_includes_hint_and_retry(capsys):
    error = {"code": "RATE_LIMITED", "message": "slow down", "hint": "wait", "retry_after_s": 7}
    _print_error(error, text=True)
    lines = capsys.readouterr().err.strip().splitlines()
    assert lines[0] == "error: slow down [RATE_LIMITED]"
    assert "hint: wait" in lines
    assert "retry after: 7 s" in lines


def test_print_error_text_omits_empty_hint_and_retry(capsys):
    _print_error({"code": "BAD_INPUT", "message": "bad input"}, text=True)
    err = capsys.readouterr().err
    assert "error: bad input [BAD_INPUT]" in err
    assert "hint:" not in err
    assert "retry after:" not in err


def test_print_error_json_writes_single_line(capsys):
    error = {"code": "TIMEOUT", "message": "timed out"}
    _print_error(error, text=False)
    err = capsys.readouterr().err.strip()
    assert json.loads(err) == {"ok": False, "error": error}
    assert "\n" not in err


def test_main_empty_argv_prints_top_level_help(capsys):
    assert main([]) == 0
    assert "examples:" in capsys.readouterr().out


def test_format_text_doctor_reports_readiness():
    payload = {
        "scoring_mode": "lexical_fallback",
        "neural_extra_installed": False,
        "regions": ["kr", "us"],
        "providers": {"a": "registered", "b": "benched"},
        "cache": {"db_path": "/tmp/x.sqlite", "frontiers": 2, "documents": 5},
    }
    text = _format_text("doctor", payload)
    assert "prism-search is ready." in text
    assert "scoring: lexical" in text
    assert "pip install 'prism-search[neural]'" in text
    assert "providers: 2 keyless, 1 resting after errors: b" in text
    assert "searches: 2, pages: 5" in text

    payload["attempts"] = [
        {"provider": "a", "status": "ok"},
        {"provider": "b", "status": "failed", "error_code": "RATE_LIMITED"},
    ]
    text = _format_text("doctor", payload)
    assert "live check: 1/2 answered" in text
    assert "b (RATE_LIMITED)" in text


def test_format_text_inspect_expired_view():
    payload = {
        "view": "expired",
        "items": [
            {
                "url": "https://e.x/a",
                "temporal": {
                    "end_date": "2027-01-10",
                    "observed_deadline_span": "2026.12.11 ~ 2027.01.10",
                    "closure_markers": ["조기마감"],
                },
            }
        ],
    }
    text = _format_text("inspect", payload)
    assert "1. https://e.x/a" in text
    assert "ends 2027-01-10" in text
    assert '"2026.12.11 ~ 2027.01.10"' in text
    assert "page says: 조기마감" in text


def test_format_text_inspect_terms_view_collapses_newlines():
    payload = {
        "view": "terms",
        "items": [
            {
                "canonical_en": "Bloom filter",
                "definition_snippet": "A space-efficient\nprobabilistic structure",
            }
        ],
    }
    text = _format_text("inspect", payload)
    assert "1. Bloom filter — A space-efficient probabilistic structure" in text


def test_format_text_inspect_empty_and_next_offset():
    empty = _format_text("inspect", {"view": "terms", "items": []})
    assert "(nothing recorded for this view)" in empty

    paged = _format_text("inspect", {"view": "terms", "items": [], "next_offset": 20})
    assert "--offset 20" in paged


async def test_run_sync_inside_running_loop_raises_prism_error():
    async def sample():
        return None

    coro = sample()
    with pytest.raises(PrismError) as exc_info:
        _run_sync(coro)
    assert "asearch" in exc_info.value.hint
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
