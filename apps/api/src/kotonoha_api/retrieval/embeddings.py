from __future__ import annotations

import hashlib
import importlib
import unicodedata
import warnings
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

FloatVector = NDArray[np.float32]


class TextEmbedder(Protocol):
    @property
    def model_id(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    def embed_documents(self, texts: list[str]) -> list[FloatVector]: ...

    def embed_query(self, text: str) -> FloatVector: ...


def normalize_vector(vector: NDArray[Any]) -> FloatVector:
    normalized = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(normalized))
    if norm == 0:
        return normalized
    return np.asarray(normalized / norm, dtype=np.float32)


def pack_vector(vector: FloatVector) -> bytes:
    return np.asarray(vector, dtype="<f4").tobytes()


def unpack_vector(payload: bytes, dimensions: int) -> FloatVector:
    vector = np.frombuffer(payload, dtype="<f4")
    if vector.size != dimensions:
        raise ValueError("stored embedding dimensions do not match its byte length")
    return np.asarray(vector, dtype=np.float32)


class FastEmbedTextEmbedder:
    """Lazy ONNX-backed multilingual embeddings; model loading is intentionally deferred."""

    def __init__(
        self,
        *,
        model_id: str,
        cache_dir: Path,
        threads: int = 2,
        local_files_only: bool = True,
    ) -> None:
        self._model_id = model_id
        self._cache_dir = cache_dir
        self._threads = threads
        self._local_files_only = local_files_only
        self._model: object | None = None
        self._dimensions: int | None = None

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimensions(self) -> int:
        if self._dimensions is None:
            probe = self.embed_query("维度检测")
            self._dimensions = int(probe.size)
        return self._dimensions

    def _load(self) -> object:
        if self._model is None:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            fastembed = importlib.import_module("fastembed")
            text_embedding = fastembed.TextEmbedding
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message=r"The model .* now uses mean pooling instead of CLS embedding.*",
                )
                self._model = text_embedding(
                    model_name=self._model_id,
                    cache_dir=str(self._cache_dir),
                    threads=self._threads,
                    providers=["CPUExecutionProvider"],
                    local_files_only=self._local_files_only,
                )
        return self._model

    def embed_documents(self, texts: list[str]) -> list[FloatVector]:
        if not texts:
            return []
        model = self._load()
        raw_vectors = model.embed(texts)  # type: ignore[attr-defined]
        vectors = [normalize_vector(vector) for vector in raw_vectors]
        self._dimensions = int(vectors[0].size)
        return vectors

    def embed_query(self, text: str) -> FloatVector:
        vectors = self.embed_documents([text])
        return vectors[0]


class HashingTextEmbedder:
    """Small deterministic test embedder; production defaults to FastEmbed."""

    def __init__(self, dimensions: int = 384) -> None:
        if dimensions < 32:
            raise ValueError("hashing embedder dimensions must be at least 32")
        self._dimensions = dimensions

    @property
    def model_id(self) -> str:
        return f"test/hash-char-ngram-{self._dimensions}"

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _embed(self, text: str) -> FloatVector:
        normalized = "".join(unicodedata.normalize("NFKC", text).lower().split())
        vector = np.zeros(self._dimensions, dtype=np.float32)
        for size in (1, 2, 3, 4):
            for start in range(max(0, len(normalized) - size + 1)):
                token = normalized[start : start + size].encode("utf-8")
                digest = hashlib.blake2b(token, digest_size=8).digest()
                value = int.from_bytes(digest)
                index = value % self._dimensions
                vector[index] += 1.0 if value & 1 else -1.0
        return normalize_vector(vector)

    def embed_documents(self, texts: list[str]) -> list[FloatVector]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> FloatVector:
        return self._embed(text)
