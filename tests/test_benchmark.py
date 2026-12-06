"""Protect paired benchmark denominators, gold isolation, and exact-copy accounting."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "benchmarks"


@pytest.fixture()
def bench(monkeypatch):
    monkeypatch.syspath_prepend(str(BENCH))
    spec = importlib.util.spec_from_file_location("benchmark_runner", BENCH / "run_eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def document(url, sha, status="unknown", basis="unknown", end=None):
    return {
        "url": url,
        "final_url": url,
        "content_sha256": sha,
        "temporal": {"temporal_status": status, "date_basis": basis, "end_date": end},
    }


def payload():
    a = document("https://source.example/1", "a", "active", "range", "2026-12-03")
    old = document("https://source.example/old", "b", "active", "deadline", "2026-11-22")
    mirror = {**a, "url": "https://copy.example/1", "final_url": "https://copy.example/1"}
    redirected = {**a, "url": "https://source.example/redirect"}
    return {
        "now_context": {"iso_date": "2026-12-03"},
        "ring": 0,
        "saturation_diagnosis": {"status": "needs_widening", "filtered_duplicate_count": 2},
        "coverage": {"attempts": [], "cache_hits": 0, "pages_fetched": 4, "elapsed_ms": 20},
        "candidates": [a, old, mirror, redirected],
        "results": [a],
        "filtered": [old],
        "emergent_signals": {
            "discovered_terms": [
                {"canonical_en": "Frequency illusion", "aliases": ["Baader–Meinhof"]}
            ]
        },
    }


def test_metric_populations_and_zero_denominators(bench):
    from metrics import score, term_recall

    case = {"temporality": "live_window", "concepts": [["Baader-Meinhof"], ["other"]]}
    p = payload()
    observed = bench.capture(p)
    raw = bench.capture(p, raw=True)
    assert score(case, observed) == {
        "active_yield_at_8": (1, 8),
        "expired_leak": (0, 1),
        "repost_collapse": (1, 1),
        "term_recall_at_5": (1, 2),
    }
    assert score(case, raw)["expired_leak"] == (1, 4)
    assert score(case, raw)["repost_collapse"] == (0, 1)
    assert score(case, None)["active_yield_at_8"] == (0, 8)
    assert score(case, None)["expired_leak"] == (0, 0)
    assert score({"temporality": "evergreen"}, observed)["active_yield_at_8"] == (0, 0)
    assert term_recall([["name"]], [["other"]] * 5 + [["name"]]) == (0, 1)


def test_only_user_fields_go_to_search(bench):
    fields = dict(
        goal="something unnamed",
        region="us",
        langs=["en"],
        temporality="evergreen",
        authority="balanced",
        discovery_mode="fuzzy_vocab",
    )
    args = bench.arguments(
        {
            **fields,
            "concepts": [["SECRET_GOLD"]],
            "expected_terms": ["SECRET_GOLD"],
            "must_avoid": ["SECRET_GOLD"],
            "id": "test-1",
        }
    )
    assert "SECRET_GOLD" not in json.dumps(args)
    assert args["queries"] == [fields["goal"]] and args["auto_rings"] == 0


def test_offline_replay_uses_only_portable_observations(bench, tmp_path):
    from metrics import fingerprint

    case = dict(
        id="test-1",
        goal="something unnamed",
        region="us",
        langs=["en"],
        temporality="live_window",
        authority="balanced",
        discovery_mode="fuzzy_vocab",
        concepts=[["frequency illusion"]],
    )
    first = bench.capture(payload())
    raw = bench.capture(payload(), raw=True)
    obs = {
        "protocol": 1,
        "suite_digest": fingerprint([case]),
        "started_utc": "2026-12-03T00:00:00+00:00",
        "finished_utc": "2026-12-03T00:00:01+00:00",
        "cases": [
            {
                "id": "test-1",
                "case_digest": fingerprint(case),
                "single_shot": first,
                "progressive": "same_as_single_shot",
                "raw_ring0": raw,
                "action": "stop",
            }
        ],
    }
    suite, src = tmp_path / "suite.jsonl", tmp_path / "observations.json"
    suite.write_text(json.dumps(case) + "\n")
    src.write_text(json.dumps(obs))
    subprocess.run(
        [
            sys.executable,
            "-S",
            str(BENCH / "run_eval.py"),
            "--suite",
            str(suite),
            "--replay",
            str(src),
            "--output",
            str(tmp_path),
        ],
        check=True,
    )
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["single_shot"]["term_recall_at_5"]["percent"] == 100
    assert summary["raw_ring0"]["expired_leak"]["percent"] == 25
    assert summary["progressive"] == summary["single_shot"]
    assert "https://" not in json.dumps(first)


def test_scorer_choice_never_downloads(bench, monkeypatch, tmp_path):
    monkeypatch.setenv("PRISM_CACHE_DIR", str(tmp_path))
    embedder, label = bench.load_embedder("lexical")
    assert label == "lexical_fallback"
    assert embedder.scoring_mode == "lexical_fallback"
    # An empty model cache must stop a neural run instead of fetching weights mid-benchmark.
    with pytest.raises(SystemExit, match="setup --model-only"):
        bench.load_embedder("neural")
    assert not any(tmp_path.rglob("*.onnx"))
