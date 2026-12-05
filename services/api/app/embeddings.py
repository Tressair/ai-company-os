"""Local text embeddings for semantic search (memory layer 3).

Text is turned into a 384-number vector on this PC with a small open-source model (fastembed,
BAAI/bge-small-en-v1.5, ONNX). Nothing is sent to an outside service and there is no per-use cost.
If the model is unavailable (disabled, not downloaded, error) callers fall back to keyword search.
"""
import hashlib
import logging
import math
import os
import re
import threading

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # Windows without developer mode

from .config import settings

log = logging.getLogger(__name__)
_lock = threading.Lock()
_model = None
_failed = False


class Embedder:
    dim: int
    name: str = "unknown"  # recorded with the index: vectors from different models must not be mixed

    def embed(self, texts: list[str]) -> list[list[float]]:  # pragma: no cover - interface
        raise NotImplementedError


class FastEmbedder(Embedder):
    def __init__(self, model_name: str, cache_dir: str):
        from fastembed import TextEmbedding  # imported lazily: loading takes ~1 s
        self._m = TextEmbedding(model_name=model_name, cache_dir=cache_dir)
        self.dim = settings.embed_dim
        self.name = model_name

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in v] for v in self._m.embed(texts)]


class HashEmbedder(Embedder):
    """Deterministic stand-in for tests: bag of hashed words, normalised. Not semantic."""
    name = "hash-test"

    def __init__(self, dim: int = 384):
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dim
            for w in re.findall(r"[a-z0-9]{3,}", t.lower()):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dim] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


_override: Embedder | None = None


def set_embedder(e: Embedder | None) -> None:
    """Tests inject a HashEmbedder (or None to force the keyword fallback)."""
    global _override, _model, _failed
    _override, _model, _failed = e, None, False


def get_embedder() -> Embedder | None:
    global _model, _failed
    if _override is not None:
        return _override
    if not settings.embeddings_enabled or _failed:
        return None
    with _lock:
        if _model is None:
            try:
                settings.models_dir.mkdir(parents=True, exist_ok=True)
                _model = FastEmbedder(settings.embed_model, str(settings.models_dir))
            except Exception as e:  # missing model / no network on first load / broken install
                log.warning("embeddings unavailable, using keyword search: %s", e)
                _failed = True
                return None
    return _model


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
