"""Offline unit tests for Region Packs, URL rewrites, Embedder, and Chunker."""

from __future__ import annotations

import datetime as dt

from prism_search.embedder import (
    PrismEmbedder,
    cosine_similarity,
    pack_vector,
    unpack_vector,
)
from prism_search.fetcher import chunk_text
from prism_search.regions import detect_region_from_text, list_region_codes, load_region_pack


def test_region_packs_load_and_rewrite_naver_blog() -> None:
    codes = list_region_codes()
    assert {"kr", "us", "jp", "eu", "global"}.issubset(set(codes))

    kr = load_region_pack("kr")
    assert kr.date_order == "YMD"
    assert kr.timezone == "Asia/Seoul"
    assert kr.is_official_host("www.moef.go.kr")
    assert not kr.is_official_host("blog.naver.com")

    rewritten = kr.rewrite_url("https://blog.naver.com/myuser/223456789012")
    assert rewritten == "https://m.blog.naver.com/myuser/223456789012"

    cafe = kr.rewrite_url("https://cafe.naver.com/somecafe/998877")
    assert cafe == "https://m.cafe.naver.com/somecafe/998877"

    us = load_region_pack("us")
    assert us.date_order == "MDY"
    eu = load_region_pack("eu")
    assert eu.date_order == "DMY"


def test_region_detection_and_now_context() -> None:
    assert detect_region_from_text("2026년 12월 설문조사 이벤트").code == "kr"
    assert detect_region_from_text("年末アンケートキャンペーン").code == "jp"
    assert detect_region_from_text("spotlight effect psychology").code == "us"
    assert detect_region_from_text("hello", explicit_region="eu").code == "eu"

    kr = load_region_pack("kr")
    now = kr.now_context(dt.datetime(2026, 12, 3, 12, 0, 0, tzinfo=dt.UTC))
    assert now.iso_date == "2026-12-03"
    assert now.quarter == 4
    assert now.date_order == "YMD"


def test_embedder_lexical_fallback_repost_and_query_dedup() -> None:
    emb = PrismEmbedder(force_lexical=True)
    assert emb.scoring_mode == "lexical_fallback"

    vecs = emb.encode(["2026년 12월 공공기관 만족도 설문조사 이벤트", "Python asyncio event loop"])
    assert vecs.shape == (2, 384)
    assert cosine_similarity(vecs[0], vecs[0]) > 0.99
    assert cosine_similarity(vecs[0], vecs[1]) < 0.25

    blob = pack_vector(vecs[0])
    restored = unpack_vector(blob)
    assert cosine_similarity(vecs[0], restored) > 0.9999

    # Query dedup guard
    is_dup, sim = emb.is_duplicate_query(
        "2026년 12월 공공기관 만족도 설문조사 이벤트",
        [vecs[0]],
        threshold=0.88,
    )
    assert is_dup is True
    assert sim > 0.95

    is_dup2, _ = emb.is_duplicate_query("연말 고객 감사 경품 응모", [vecs[0]], threshold=0.88)
    assert is_dup2 is False

    # Semantic repost collapse keeps higher-priority canonical official post
    docs = [
        "서울시 2026년 12월 시민 만족도 설문조사 참여하고 기프티콘 받으세요 마감 12월 20일",
        "서울시 2026년 12월 시민 만족도 설문조사 참여하고 기프티콘 받으세요 마감 12월 20일!",
        "완전히 다른 주제의 파이썬 비동기 프로그래밍 튜토리얼",
    ]
    kept = emb.collapse_near_duplicates(docs, priority_scores=[0.2, 0.9, 0.5], threshold=0.90)
    kept_indices = [idx for idx, _ in kept]
    assert 1 in kept_indices
    assert 0 not in kept_indices
    assert 2 in kept_indices
    dup_map = dict(kept)
    assert dup_map[1] == 1


def test_chunk_text_overlapping_spans() -> None:
    para = "A" * 400 + "\n\n" + "B" * 400 + "\n\n" + "C" * 400
    chunks = chunk_text(para, target_chars=500, overlap_chars=100)
    assert len(chunks) >= 2
    assert chunks[0].char_start == 0
    assert chunks[-1].char_end == len(para)
    assert all(c.text for c in chunks)


def test_neural_near_duplicate_collapse_respects_lexical_corroboration(monkeypatch) -> None:
    import math

    import numpy as np

    # Distinct events with high E5 cosine (~0.915) but different wording stay separate;
    # paraphrase repost (>0.955) and lexically overlapping copy (~0.920) collapse.
    event_a = "Roppongi Hills Keyakizaka illumination Nov 7 to Dec 25 Minato Tokyo free admission"
    event_b = "Marunouchi champagne gold winter lights Nov 13 to Feb 15 Chiyoda district station"
    paraphrase_a = (
        "Annual winter display in Minato ward opens November seventh through December twenty fifth"
    )
    edited_copy_a = (
        "Roppongi Hills Keyakizaka illumination Nov 7 to Dec 25 Minato Tokyo free entry guide"
    )

    docs = [event_a, event_b, paraphrase_a, edited_copy_a]
    vecs = np.asarray(
        [
            [1.0, 0.0, 0.0, 0.0],
            [0.915, math.sqrt(1 - 0.915**2), 0.0, 0.0],  # sim with A = 0.915
            [0.965, 0.0, math.sqrt(1 - 0.965**2), 0.0],  # sim with A = 0.965
            [0.920, 0.0, 0.0, math.sqrt(1 - 0.920**2)],  # sim with A = 0.920
        ],
        dtype=np.float32,
    )

    emb = PrismEmbedder(force_lexical=False)
    monkeypatch.setattr(PrismEmbedder, "scoring_mode", property(lambda self: "fake-onnx"))
    monkeypatch.setattr(emb, "encode", lambda texts, *, kind="passage": vecs)

    kept = emb.collapse_near_duplicates(docs, priority_scores=[0.9, 0.8, 0.5, 0.4], threshold=0.90)
    kept_indices = [idx for idx, _ in kept]
    assert kept_indices == [0, 1]
    assert dict(kept)[0] == 2


async def test_onnx_vector_cache_eliminates_batch_drift_and_is_thread_safe(monkeypatch) -> None:
    import asyncio

    import numpy as np

    calls: list[list[str]] = []

    class _DriftingOnnxStub:
        def embed(self, items):
            batch = list(items)
            calls.append(batch)
            drift = 0.05 * len(batch)
            out = []
            for item in batch:
                base = 1.0 if "alpha" in item else 0.2
                out.append([base, drift, 0.3])
            return np.asarray(out, dtype=np.float32)

    emb = PrismEmbedder(force_lexical=False)
    monkeypatch.setattr(emb, "_onnx_model", _DriftingOnnxStub())
    monkeypatch.setattr(emb, "_try_ready_onnx", lambda: True)

    first = emb.encode(["alpha"], kind="passage")[0]
    second = emb.encode(["alpha", "beta"], kind="passage")
    assert np.allclose(first, second[0], atol=0.0, rtol=0.0)
    assert calls == [["passage: alpha"], ["passage: beta"]]

    async def worker(idx: int) -> np.ndarray:
        return await asyncio.to_thread(emb.encode, ["alpha", f"item-{idx}"], kind="passage")

    results = await asyncio.gather(*(worker(i) for i in range(6)))
    for mat in results:
        assert np.allclose(first, mat[0], atol=0.0, rtol=0.0)


def test_neural_query_dedup_allows_shortened_rewrites_but_blocks_reshuffles(monkeypatch) -> None:
    import numpy as np

    emb = PrismEmbedder(force_lexical=False)
    monkeypatch.setattr(PrismEmbedder, "scoring_mode", property(lambda self: "fake-onnx"))
    vec_long = np.asarray([[0.95, 0.3122499, 0.0]], dtype=np.float32)
    vec_short = np.asarray([[0.78, 0.62578, 0.0]], dtype=np.float32)
    # Cosine between vec_long and vec_short is ~0.936 (in (0.88, 0.965]).

    long_q = (
        "2026년 12월 3일 서울시에서 청년이 월세 지원을 신청할 수 있는 사업이 있으면 "
        "접수 기간과 마감일을 찾아라"
    )
    short_q = "2026년 서울시 청년 월세 지원 기간"
    shuffle_q = "서울 12월 축제 일정 2026 안내"
    same_q = "2026 12월 서울 축제 일정 안내"

    monkeypatch.setattr(emb, "encode", lambda texts, *, kind="query": vec_short)
    is_dup_short, _ = emb.is_duplicate_query(short_q, [vec_long[0]], prior_texts=[long_q])
    assert is_dup_short is False

    is_dup_shuffle, _ = emb.is_duplicate_query(same_q, [vec_long[0]], prior_texts=[shuffle_q])
    assert is_dup_shuffle is True

    # Near-exact (>0.965) collapses even without prior_texts
    is_dup_exact, _ = emb.is_duplicate_query(same_q, [vec_short[0]])
    assert is_dup_exact is True
