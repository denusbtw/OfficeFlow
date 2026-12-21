"""Embedding providers. The embedding model is configured independently of the
generation model; every stored vector records model id and dimension."""

import hashlib
import math
import re
from functools import lru_cache

from langchain_core.embeddings import Embeddings

from app.config import get_settings


class EmbeddingError(Exception):
    pass


class HashingTestEmbeddings(Embeddings):
    """DETERMINISTIC TEST IMPLEMENTATION: hashed word and prefix features, L2
    normalized. Captures lexical overlap only; it is not a semantic model."""

    def __init__(self, dimension: int):
        self.dimension = dimension

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dimension
        words = [w.lower() for w in re.findall(r"[\wʼ']+", text) if len(w) >= 3]
        feats = [w[:5] for w in words] + [
            f"{a[:4]}_{b[:4]}" for a, b in zip(words, words[1:], strict=False)
        ]
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
            v[h % self.dimension] += 1.0 if (h >> 63) == 0 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


@lru_cache
def get_embeddings() -> Embeddings:
    s = get_settings()
    if s.embedding_provider == "fake":
        return HashingTestEmbeddings(s.embedding_dimension)
    from langchain_ollama import OllamaEmbeddings

    return OllamaEmbeddings(
        base_url=s.embedding_base_url,
        model=s.embedding_model,
        client_kwargs={"timeout": s.llm_timeout},
    )


def embedding_model_id() -> str:
    s = get_settings()
    prefix = "test-hash" if s.embedding_provider == "fake" else s.embedding_provider
    return f"{prefix}:{s.embedding_model}"


MXBAI_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


def _format_query(text: str) -> str:
    s = get_settings()
    if s.embedding_provider == "ollama" and "mxbai-embed" in s.embedding_model.lower():
        return f"{MXBAI_QUERY_PREFIX}{text}"
    return text


def _check(vectors: list[list[float]]) -> list[list[float]]:
    dim = get_settings().embedding_dimension
    for v in vectors:
        if len(v) != dim:
            raise EmbeddingError(
                f"Embedding model returned dimension {len(v)}, configured {dim}; "
                "fix EMBEDDING_DIMENSION and re-index"
            )
    return vectors


def embed_documents(texts: list[str]) -> list[list[float]]:
    s = get_settings()
    if s.embedding_provider == "fake":
        try:
            vectors = get_embeddings().embed_documents(texts)
        except Exception as exc:
            raise EmbeddingError(f"Embedding call failed: {type(exc).__name__}") from exc
        return _check(vectors)
    from app.providers.llm import gpu_semaphore

    sem = gpu_semaphore()
    if not sem.acquire(timeout=s.llm_timeout):
        raise EmbeddingError("Embedding model is busy; try again shortly")
    try:
        vectors = get_embeddings().embed_documents(texts)
    except Exception as exc:
        raise EmbeddingError(f"Embedding call failed: {type(exc).__name__}") from exc
    finally:
        sem.release()
    return _check(vectors)


def embed_query(text: str) -> list[float]:
    s = get_settings()
    formatted = _format_query(text)
    if s.embedding_provider == "fake":
        try:
            vector = get_embeddings().embed_query(formatted)
        except Exception as exc:
            raise EmbeddingError(f"Embedding call failed: {type(exc).__name__}") from exc
        return _check([vector])[0]
    from app.providers.llm import gpu_semaphore

    sem = gpu_semaphore()
    if not sem.acquire(timeout=s.llm_timeout):
        raise EmbeddingError("Embedding model is busy; try again shortly")
    try:
        vector = get_embeddings().embed_query(formatted)
    except Exception as exc:
        raise EmbeddingError(f"Embedding call failed: {type(exc).__name__}") from exc
    finally:
        sem.release()
    return _check([vector])[0]
