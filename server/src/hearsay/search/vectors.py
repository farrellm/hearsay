"""The semantic index (design.md §8.1 step 2, §8.3): every chunk's embedding, from the current
model, in one matrix in memory, searched exhaustively.

At 1,000 h (about 70k chunks) that's 107 MB, and a search is one matrix-vector product: about
7 ms on the home box. sqlite-vec's `vec0` was the plan, but its exhaustive scan took 75-95 ms
for float32 vectors at that size, and still about 100-200 ms with one-bit vectors and
rescoring (server/bench/semantic_search.py). `chunks` stays the source of truth: the matrix
reads only the chunks added since it last looked, and is read again whole when chunks were
removed (a transcript replaced or a show unsubscribed).
"""

import numpy as np
from numpy.typing import NDArray

from hearsay.db import Database
from hearsay.search.embedder import DIMENSIONS, Vectors


class VectorIndex:
    def __init__(self, db: Database, model: str) -> None:
        self.db = db
        self.model = model
        self._ids: NDArray[np.int64] = np.zeros(0, dtype=np.int64)
        self._matrix: Vectors = np.zeros((0, DIMENSIONS), dtype=np.float32)
        self._newest = 0

    def nearest(self, vector: Vectors, n: int, within: list[int] | None = None) -> list[int]:
        """The `n` chunks nearest the unit vector `vector` (by cosine), nearest first; only
        chunks in `within`, if given (a filtered search)."""
        self._refresh()
        if not len(self._ids):
            return []
        scores = self._matrix @ np.asarray(vector, dtype=np.float32)
        if within is not None:
            keep = np.isin(self._ids, np.asarray(within, dtype=np.int64))
            scores = np.where(keep, scores, -np.inf)
            n = min(n, int(keep.sum()))
            if n == 0:
                return []
        n = min(n, len(scores))
        top = np.argpartition(-scores, n - 1)[:n]
        top = top[np.argsort(-scores[top], kind="stable")]
        return [int(i) for i in self._ids[top]]

    def _refresh(self) -> None:
        count, newest = self.db.chunk_stamp(self.model)
        if count == len(self._ids) and newest == self._newest:
            return
        if newest >= self._newest:
            self._add(self.db.chunk_vectors(self.model, self._newest))
        if len(self._ids) != count:  # some were removed: read them all again
            self._ids = np.zeros(0, dtype=np.int64)
            self._matrix = np.zeros((0, DIMENSIONS), dtype=np.float32)
            self._add(self.db.chunk_vectors(self.model))
        self._newest = newest

    def _add(self, rows: list[tuple[int, bytes]]) -> None:
        if not rows:
            return
        ids = np.array([i for i, _ in rows], dtype=np.int64)
        matrix = np.frombuffer(b"".join(v for _, v in rows), dtype=np.float32)
        self._ids = np.concatenate([self._ids, ids])
        self._matrix = np.vstack([self._matrix, matrix.reshape(len(rows), DIMENSIONS)])
