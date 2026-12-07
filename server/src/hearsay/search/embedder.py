"""Text embeddings on the home box's CPU (design.md §5.2): `bge-small-en-v1.5` at the revision
Phase 0 pinned (spikes.md §M0.5), run with ONNX Runtime.

Queries must embed when no GPU session is up, so both sides run here, with the one copy of
the model. The repository's own ONNX export of the pinned revision is used, with its tokenizer:
the same weights the spike measured through sentence-transformers, without torch. bge pools
by the [CLS] token and its vectors are unit length, so cosine distance ranks them; a query
gets bge's retrieval instruction in front, a passage doesn't.
"""

import threading
from collections.abc import Sequence
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

REPO = "BAAI/bge-small-en-v1.5"
REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
# Stored with every vector: a chunk embedded by another model (or revision) is embedded again.
MODEL = f"{REPO}@{REVISION}"
DIMENSIONS = 384  # chunks_vec's (db/schema.py migration 7)
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
MAX_TOKENS = 512  # a 60 s chunk is about 200-250
BATCH = 16

Vectors = NDArray[np.float32]


class Embedder(Protocol):
    """Turns text into unit-length vectors (one row per text). Blocking: call from a thread."""

    @property
    def model(self) -> str: ...

    def embed_queries(self, texts: Sequence[str]) -> Vectors: ...

    def embed_documents(self, texts: Sequence[str]) -> Vectors: ...


class OnnxEmbedder:
    """bge-small on ONNX Runtime. The model loads at first use (about 1 s, after a one-time
    download of about 130 MB into the Hugging Face cache)."""

    model = MODEL

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: Any = None
        self._tokenizer: Any = None

    def load(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            import onnxruntime  # noqa: PLC0415 - only the real server needs it loaded
            from tokenizers import Tokenizer  # noqa: PLC0415

            tokenizer = Tokenizer.from_file(_fetch("tokenizer.json"))
            tokenizer.enable_truncation(MAX_TOKENS)
            tokenizer.enable_padding()
            self._session = onnxruntime.InferenceSession(
                _fetch("onnx/model.onnx"), providers=["CPUExecutionProvider"]
            )
            self._tokenizer = tokenizer

    def embed_queries(self, texts: Sequence[str]) -> Vectors:
        return self._embed([QUERY_PREFIX + t for t in texts])

    def embed_documents(self, texts: Sequence[str]) -> Vectors:
        return self._embed(list(texts))

    def _embed(self, texts: list[str]) -> Vectors:
        self.load()
        out = np.zeros((len(texts), DIMENSIONS), dtype=np.float32)
        # Similar lengths batched together pad less.
        order = sorted(range(len(texts)), key=lambda k: len(texts[k]))
        for b in range(0, len(order), BATCH):
            rows = order[b : b + BATCH]
            encoded = self._tokenizer.encode_batch([texts[k] for k in rows])
            ids = np.array([e.ids for e in encoded], dtype=np.int64)
            mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            hidden = self._session.run(
                None,
                {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)},
            )[0]
            out[rows] = hidden[:, 0]  # [CLS]
        return normalize(out)


def normalize(vectors: Vectors) -> Vectors:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    result: Vectors = (vectors / np.maximum(norms, 1e-12)).astype(np.float32)
    return result


def _fetch(filename: str) -> str:
    """A file of the pinned revision: from the Hugging Face cache, else downloaded into it."""
    from huggingface_hub import hf_hub_download  # noqa: PLC0415
    from huggingface_hub.errors import LocalEntryNotFoundError  # noqa: PLC0415

    try:
        return hf_hub_download(REPO, filename, revision=REVISION, local_files_only=True)
    except LocalEntryNotFoundError:
        return hf_hub_download(REPO, filename, revision=REVISION)
