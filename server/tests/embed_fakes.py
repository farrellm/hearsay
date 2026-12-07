"""A stand-in for the CPU embedder, so tests need no model weights: each word adds a fixed
pseudo-random direction, so texts that share words are near, and those that don't aren't."""

import hashlib
import re
from collections.abc import Sequence

import numpy as np

from hearsay.search.embedder import DIMENSIONS, Vectors, normalize


class FakeEmbedder:
    model = "fake/bag-of-words@1"

    def __init__(self, model: str | None = None) -> None:
        if model is not None:
            self.model = model
        self.documents: list[str] = []  # every passage embedded, in order
        self.queries: list[str] = []

    def embed_queries(self, texts: Sequence[str]) -> Vectors:
        self.queries += texts
        return self._embed(texts)

    def embed_documents(self, texts: Sequence[str]) -> Vectors:
        self.documents += texts
        return self._embed(texts)

    def _embed(self, texts: Sequence[str]) -> Vectors:
        out = np.zeros((len(texts), DIMENSIONS), dtype=np.float32)
        for k, text in enumerate(texts):
            out[k, 0] = 1e-3  # never all zeros
            for word in re.findall(r"\w+", text.lower()):
                out[k] += _direction(word)
        return normalize(out)


def _direction(word: str) -> Vectors:
    seed = int.from_bytes(hashlib.sha256(word.encode()).digest()[:8], "big")
    v: Vectors = np.random.default_rng(seed).standard_normal(DIMENSIONS).astype(np.float32)
    return v
