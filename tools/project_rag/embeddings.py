"""Local embedding providers (FastEmbed ONNX multilingual-e5-large + offline hash fallback)."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import sys
from typing import Protocol

import numpy as np

from tools.project_rag.config import DEFAULT_MODEL, RagConfig

_WORD_RE = re.compile(r"[A-Za-z0-9_\u0400-\u04FF]{2,}")


class EmbeddingProvider(Protocol):
    """Interface implemented by vector embedding backends."""

    model_id: str
    dim: int
    is_semantic: bool

    def embed_passages(self, texts: list[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


def _l2_normalize(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms > 1e-12, norms, 1.0)
    return (mat / norms).astype(np.float32, copy=False)


def _infer_model_dim(model_name: str) -> int:
    low = model_name.lower()
    if "small" in low or "minilm" in low:
        return 384
    if "large" in low:
        return 1024
    return 768


class FastEmbedProvider:
    """Local ONNX multilingual embeddings via fastembed."""

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        cache_dir: str | os.PathLike[str] | None = None,
        fallback_on_error: bool = False,
    ) -> None:
        self.model_name = model_name
        self.model_id = f"fastembed:{model_name}"
        self.cache_dir = str(cache_dir) if cache_dir is not None else None
        self.is_semantic = True
        self.fallback_on_error = fallback_on_error
        self._model = None
        self._fallback: HashNgramProvider | None = None
        self.dim = _infer_model_dim(model_name)

    def _ensure_loaded(self):
        if self._fallback is not None:
            return None
        if self._model is not None:
            return self._model
        os.environ.setdefault("TQDM_DISABLE", "1")
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        try:
            from fastembed import TextEmbedding  # type: ignore[import-untyped]

            kwargs: dict[str, object] = {"model_name": self.model_name}
            if self.cache_dir:
                kwargs["cache_dir"] = self.cache_dir
            self._model = TextEmbedding(**kwargs)
            return self._model
        except Exception as exc:
            if not self.fallback_on_error:
                raise
            print(
                f"[project_rag] fastembed load failed ({exc}); using HashNgramProvider fallback",
                file=sys.stderr,
            )
            self._fallback = HashNgramProvider()
            self.model_id = self._fallback.model_id
            self.dim = self._fallback.dim
            self.is_semantic = False
            return None

    def _is_e5(self) -> bool:
        return "e5" in self.model_name.lower()

    @property
    def is_fallback(self) -> bool:
        """True when the ONNX model failed to load and hash embeddings are used instead."""
        return self._fallback is not None

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        model = self._ensure_loaded()
        if self._fallback is not None:
            return self._fallback.embed_passages(texts)
        prepared = [f"passage: {t}" for t in texts] if self._is_e5() else texts
        vectors = list(model.embed(prepared, batch_size=32))
        arr = np.asarray(vectors, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        self.dim = int(arr.shape[1])
        return _l2_normalize(arr)

    def embed_query(self, text: str) -> np.ndarray:
        model = self._ensure_loaded()
        if self._fallback is not None:
            return self._fallback.embed_query(text)
        prepared = f"query: {text}" if self._is_e5() else text
        vectors = (
            list(model.query_embed(prepared))
            if hasattr(model, "query_embed") and not self._is_e5()
            else list(model.embed([prepared]))
        )
        arr = np.asarray(vectors, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        self.dim = int(arr.shape[1])
        return _l2_normalize(arr)[0]


class HashNgramProvider:
    """Deterministic pure-NumPy word + character n-gram hash embedder (no external model)."""

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim
        self.model_id = f"hash-ngram:{dim}"
        self.is_semantic = False

    def _encode_one(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        lowered = text.lower()
        features: list[tuple[str, float]] = []
        for word in _WORD_RE.findall(lowered):
            features.append((f"w:{word}", 1.5))
            padded = f"<{word}>"
            if len(padded) >= 3:
                for n in (3, 4):
                    for i in range(0, max(0, len(padded) - n + 1)):
                        features.append((f"c:{padded[i:i+n]}", 0.5))
        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            val = int.from_bytes(digest, "little", signed=False)
            bucket = val % self.dim
            sign = 1.0 if ((val >> 32) & 1) == 0 else -1.0
            vec[bucket] += sign * weight
        return vec

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        mat = np.stack([self._encode_one(t) for t in texts], axis=0)
        return _l2_normalize(mat)

    def embed_query(self, text: str) -> np.ndarray:
        mat = self._encode_one(text).reshape(1, -1)
        return _l2_normalize(mat)[0]


def create_embedder(config: RagConfig) -> EmbeddingProvider:
    """Create the requested embedding backend, falling back safely in auto mode."""
    backend = config.embedding_backend.lower()
    if backend == "hash":
        return HashNgramProvider()
    if backend == "fastembed":
        return FastEmbedProvider(model_name=config.embedding_model, cache_dir=config.cache_dir)
    if backend == "auto":
        if importlib.util.find_spec("fastembed") is not None:
            return FastEmbedProvider(
                model_name=config.embedding_model,
                cache_dir=config.cache_dir,
                fallback_on_error=True,
            )
        print(
            "[project_rag] fastembed unavailable; using HashNgramProvider fallback",
            file=sys.stderr,
        )
        return HashNgramProvider()
    raise ValueError(f"Unsupported embedding_backend: {config.embedding_backend!r}")
