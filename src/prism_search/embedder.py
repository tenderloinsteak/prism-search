"""Zero-timeout lazy multilingual ONNX embedder + offline lexical_fallback + cosine dedup."""

from __future__ import annotations

import math
import os
import re
import threading
from collections import Counter, OrderedDict
from importlib.util import find_spec
from pathlib import Path
from typing import Literal

import numpy as np

DEFAULT_MODEL_ID = "intfloat/multilingual-e5-small"
_REGISTRATION_LOCK = threading.Lock()
FALLBACK_DIM = 384
_VEC_CACHE_MAX = 2048
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\uac00-\ud7a3]+|[\u3040-\u30ff\u4e00-\u9fff]+")


def _extract_features(text: str) -> list[str]:
    """Extract multilingual word + CJK character-bigram features for lexical fallback."""
    lowered = text.lower()
    feats: list[str] = []
    for tok in _TOKEN_RE.findall(lowered):
        if tok.isascii():
            if len(tok) >= 2:
                feats.append(tok)
            if len(tok) >= 4:
                for i in range(len(tok) - 2):
                    feats.append("g:" + tok[i : i + 3])
        else:
            feats.append(tok)
            if len(tok) >= 2:
                for i in range(len(tok) - 1):
                    feats.append("c:" + tok[i : i + 2])
    return feats


def _hash_feature_vector(text: str, dim: int = FALLBACK_DIM) -> np.ndarray:
    """Deterministic signed feature-hashing vector (L2-normalized float32)."""
    vec = np.zeros(dim, dtype=np.float32)
    counts = Counter(_extract_features(text))
    if not counts:
        return vec
    for feat, cnt in counts.items():
        # Use stable FNV-1a style hash so vectors are deterministic across processes
        h_stable = 2166136261
        for b in feat.encode("utf-8"):
            h_stable = ((h_stable ^ b) * 16777619) & 0xFFFFFFFF
        idx = h_stable % dim
        sign = 1.0 if ((h_stable >> 16) & 1) == 0 else -1.0
        vec[idx] += sign * (1.0 + math.log(cnt))
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= norm
    return vec


def pack_vector(vec: np.ndarray) -> bytes:
    arr = np.asarray(vec, dtype=np.float32)
    return arr.tobytes()


def unpack_vector(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32).copy()


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    if a.size == 0 or b.size == 0 or a.shape != b.shape:
        return 0.0
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def cosine_matrix(query_vec: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """Vectorized cosine similarity between 1 query vector and N row vectors."""
    if matrix.size == 0 or query_vec.size == 0:
        return np.zeros((0,), dtype=np.float32)
    qn = float(np.linalg.norm(query_vec))
    if qn == 0.0:
        return np.zeros((matrix.shape[0],), dtype=np.float32)
    mn = np.linalg.norm(matrix, axis=1)
    denom = np.where(mn > 0.0, mn * qn, 1.0)
    sims = (matrix @ query_vec) / denom
    return np.where(mn > 0.0, sims, 0.0).astype(np.float32)


def select_top_chunks_lexical(
    query: str,
    chunk_texts: list[str],
    *,
    top_k: int = 6,
) -> list[int]:
    """Select up to `top_k` chunk indices (lead chunk 0 + highest lexical matches) in doc order."""
    n = len(chunk_texts)
    if top_k <= 0 or n <= top_k:
        return list(range(n))
    q_vec = _hash_feature_vector(query)
    if float(np.linalg.norm(q_vec)) == 0.0:
        return list(range(top_k))
    mat = np.stack([_hash_feature_vector(t) for t in chunk_texts], axis=0)
    sims = cosine_matrix(q_vec, mat)
    rest = sorted(range(1, n), key=lambda i: (-float(sims[i]), i))[: max(0, top_k - 1)]
    return sorted([0, *rest])


class PrismEmbedder:
    """Lazy ONNX embedder with zero-timeout first-run lexical_fallback.

    - Never loads ML weights at import or MCP initialize time (< 200ms cold start).
    - If fastembed is installed and cached locally, uses intfloat/multilingual-e5-small
      with proper 'query: ' / 'passage: ' prefixes.
    - If model is not cached yet, returns lexical_fallback immediately and optionally
      triggers a non-blocking background download when auto_download=True.
    """

    def __init__(
        self,
        model_id: str = DEFAULT_MODEL_ID,
        *,
        auto_download: bool | None = None,
        force_lexical: bool = False,
    ) -> None:
        self.model_id = model_id
        base = Path(os.environ.get("PRISM_CACHE_DIR", Path.home() / ".cache" / "prism-search"))
        self.cache_dir = base.expanduser() / "models"
        self._ready_marker = self.cache_dir / (re.sub(r"[^A-Za-z0-9_-]", "_", model_id) + ".ready")
        if auto_download is None:
            env = os.environ.get("PRISM_AUTO_DOWNLOAD_MODEL", "false").strip().lower()
            auto_download = env in {"1", "true", "yes"}
        self.auto_download = auto_download
        self.force_lexical = force_lexical or (
            os.environ.get("PRISM_FORCE_LEXICAL", "").strip().lower() in {"1", "true", "yes"}
        )
        self._onnx_model: object | None = None
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._vec_cache: OrderedDict[tuple[str, str], np.ndarray] = OrderedDict()
        self._started_background_load = False
        self._start_lock = threading.Lock()
        self._load_error: str | None = None

    @property
    def scoring_mode(self) -> str:
        if self._onnx_model is not None and not self.force_lexical:
            return self.model_id
        return "lexical_fallback"

    @property
    def effective_scoring_mode(self) -> str:
        """Report the scorer that search commands will use without loading ONNX."""
        if self.force_lexical:
            return "lexical_fallback"
        if self._onnx_model is not None or (self.prewarmed and self._is_fastembed_available()):
            return self.model_id
        return "lexical_fallback"

    @property
    def load_error(self) -> str | None:
        return self._load_error

    @property
    def prewarmed(self) -> bool:
        return self._ready_marker.is_file()

    def _is_fastembed_available(self) -> bool:
        return find_spec("fastembed") is not None

    def _load_onnx_sync(self, *, local_files_only: bool) -> bool:
        with self._lock:
            if self._onnx_model is not None:
                return True
            try:
                from fastembed import TextEmbedding
                from fastembed.common.model_description import ModelSource, PoolingType

                if self.model_id == DEFAULT_MODEL_ID:
                    with _REGISTRATION_LOCK:
                        if not any(
                            m["model"] == self.model_id
                            for m in TextEmbedding.list_supported_models()
                        ):
                            TextEmbedding.add_custom_model(
                                model=self.model_id,
                                pooling=PoolingType.MEAN,
                                normalization=True,
                                sources=ModelSource(hf="Xenova/multilingual-e5-small"),
                                dim=384,
                                model_file="onnx/model_quantized.onnx",
                            )
                self._onnx_model = TextEmbedding(
                    model_name=self.model_id,
                    local_files_only=local_files_only,
                    cache_dir=str(self.cache_dir),
                    threads=min(4, max(2, (os.cpu_count() or 2) // 2)),
                )
                self._ready_marker.touch()
                self._load_error = None
                return True
            except Exception as exc:  # noqa: BLE001
                self._load_error = f"{type(exc).__name__}: {exc}"[:240]
                return False

    def warmup(self, *, blocking: bool = True) -> bool:
        """Load ONNX model (used by `prism-search setup` or background warmup)."""
        if self.force_lexical or not self._is_fastembed_available():
            return False
        if blocking:
            return self._load_onnx_sync(local_files_only=False)
        self._start_background_load(local_files_only=False)
        return False

    def _start_background_load(self, *, local_files_only: bool) -> None:
        with self._start_lock:
            if self._started_background_load:
                return
            self._started_background_load = True
            threading.Thread(
                target=self._load_onnx_sync,
                kwargs={"local_files_only": local_files_only},
                name="prism-onnx-warmup",
                daemon=True,
            ).start()

    def _try_ready_onnx(self) -> bool:
        if self.force_lexical:
            return False
        if self._onnx_model is not None:
            return True
        if not (self.auto_download or self.prewarmed) or not self._is_fastembed_available():
            return False
        self._start_background_load(local_files_only=not self.auto_download)
        return False

    def for_search(self) -> PrismEmbedder:
        """Keep the query, passages and deduplication vectors in one space for a request."""
        if (
            not self.force_lexical
            and self._onnx_model is None
            and not self._started_background_load
            and self.prewarmed
            and self._is_fastembed_available()
        ):
            # Setup prewarmed this cache. A fresh CLI process can now score its first
            # request with the local weights. Never download in this foreground path.
            self._load_onnx_sync(local_files_only=True)
        if self.force_lexical or self._try_ready_onnx():
            return self
        return PrismEmbedder(model_id=self.model_id, force_lexical=True)

    def _apply_prefix(self, texts: list[str], kind: Literal["query", "passage"]) -> list[str]:
        if "e5" in self.model_id.lower():
            prefix = "query: " if kind == "query" else "passage: "
            return [t if t.startswith(prefix) else f"{prefix}{t}" for t in texts]
        return texts

    def encode(
        self,
        texts: list[str],
        *,
        kind: Literal["query", "passage"] = "passage",
    ) -> np.ndarray:
        """Encode texts into L2-normalized float32 vectors (N, D)."""
        if not texts:
            return np.zeros((0, FALLBACK_DIM), dtype=np.float32)

        if self._try_ready_onnx() and self._onnx_model is not None:
            prefixed = self._apply_prefix(texts, kind)
            with self._infer_lock:
                misses: list[str] = []
                miss_set: set[str] = set()
                for item in prefixed:
                    cache_key = (self.model_id, item)
                    if cache_key in self._vec_cache:
                        self._vec_cache.move_to_end(cache_key)
                    elif item not in miss_set:
                        miss_set.add(item)
                        misses.append(item)
                if misses:
                    raw = list(self._onnx_model.embed(misses))  # type: ignore[attr-defined]
                    mat = np.asarray(raw, dtype=np.float32)
                    norms = np.linalg.norm(mat, axis=1, keepdims=True)
                    norms = np.where(norms > 0.0, norms, 1.0)
                    normed = (mat / norms).astype(np.float32)
                    for item, vec in zip(misses, normed, strict=True):
                        cache_key = (self.model_id, item)
                        self._vec_cache[cache_key] = vec
                        self._vec_cache.move_to_end(cache_key)
                    while len(self._vec_cache) > _VEC_CACHE_MAX:
                        self._vec_cache.popitem(last=False)
                return np.stack(
                    [self._vec_cache[(self.model_id, item)] for item in prefixed], axis=0
                ).astype(np.float32)

        return np.stack([_hash_feature_vector(t) for t in texts], axis=0)

    def is_near_duplicate_pair(
        self,
        sim: float,
        text_a: str,
        text_b: str,
        *,
        threshold: float = 0.90,
        lex_vec_a: np.ndarray | None = None,
        lex_vec_b: np.ndarray | None = None,
    ) -> bool:
        """Apply calibrated duplicate detection (adds lexical check for E5 anisotropy band)."""
        if sim <= threshold:
            return False
        if self.scoring_mode == "lexical_fallback":
            return True
        if sim > max(threshold, 0.955):
            return True
        va = _hash_feature_vector(text_a) if lex_vec_a is None else lex_vec_a
        vb = _hash_feature_vector(text_b) if lex_vec_b is None else lex_vec_b
        return cosine_similarity(va, vb) > 0.55

    def is_duplicate_query(
        self,
        candidate_query: str,
        prior_embeddings: list[np.ndarray],
        *,
        threshold: float = 0.88,
        prior_texts: list[str] | None = None,
    ) -> tuple[bool, float]:
        """Guard against circular Ring N+1 queries with E5 anisotropy calibration."""
        if not prior_embeddings:
            return False, 0.0
        q_vec = self.encode([candidate_query], kind="query")[0]
        compat_idx = [i for i, v in enumerate(prior_embeddings) if v.shape == q_vec.shape]
        if not compat_idx:
            return False, 0.0
        mat = np.stack([prior_embeddings[i] for i in compat_idx], axis=0)
        sims = cosine_matrix(q_vec, mat)
        best_pos = int(np.argmax(sims))
        best = float(sims[best_pos])
        if best <= threshold:
            return False, best
        if self.scoring_mode == "lexical_fallback":
            return True, best
        if best > max(threshold, 0.965):
            return True, best
        # Between (threshold, 0.965], E5 gives high cosine to concise rewrites of a long goal.
        # Only collapse when lexical wording and length both match closely.
        if prior_texts is not None:
            idx = compat_idx[best_pos]
            if idx < len(prior_texts):
                prior_text = prior_texts[idx]
                lex_sim = cosine_similarity(
                    _hash_feature_vector(candidate_query),
                    _hash_feature_vector(prior_text),
                )
                len_ratio = min(len(candidate_query), len(prior_text)) / max(
                    len(candidate_query), len(prior_text), 1
                )
                return lex_sim > 0.65 and len_ratio >= 0.6, best
        return False, best

    def collapse_near_duplicates(
        self,
        doc_texts: list[str],
        *,
        priority_scores: list[float] | None = None,
        threshold: float = 0.90,
    ) -> list[tuple[int, int]]:
        """Collapse copy-paste reposts (cosine > 0.90).

        Returns list of (kept_index, duplicate_count) preserving best-priority representative.
        """
        n = len(doc_texts)
        if n == 0:
            return []
        if n == 1:
            return [(0, 0)]

        vecs = self.encode(doc_texts, kind="passage")
        lex_vecs: list[np.ndarray] | None = None
        neural_mode = self.scoring_mode != "lexical_fallback"
        neural_direct_threshold = max(threshold, 0.955)
        prios = priority_scores if priority_scores is not None else [0.0] * n
        order = sorted(range(n), key=lambda i: (-prios[i], i))

        kept: list[int] = []
        dup_counts: dict[int, int] = {}

        for idx in order:
            v = vecs[idx]
            matched_rep: int | None = None
            for rep in kept:
                sim = cosine_similarity(v, vecs[rep])
                if sim <= threshold:
                    continue
                if neural_mode and sim <= neural_direct_threshold and lex_vecs is None:
                    lex_vecs = [_hash_feature_vector(t) for t in doc_texts]
                if self.is_near_duplicate_pair(
                    sim,
                    doc_texts[idx],
                    doc_texts[rep],
                    threshold=threshold,
                    lex_vec_a=lex_vecs[idx] if lex_vecs is not None else None,
                    lex_vec_b=lex_vecs[rep] if lex_vecs is not None else None,
                ):
                    matched_rep = rep
                    break
            if matched_rep is not None:
                dup_counts[matched_rep] = dup_counts.get(matched_rep, 0) + 1
            else:
                kept.append(idx)
                dup_counts[idx] = 0

        return [(rep, dup_counts[rep]) for rep in kept]
