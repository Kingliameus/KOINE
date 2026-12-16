"""Koine-E embedding layer (spec §5): load, truncate, quantize, dequantize, cosine.

Two encoder families sit behind one `Embedder` interface:
  * `NomicEmbedder` — canonical nomic-embed-text-v1.5 (Matryoshka → 256 dims).
    Optional extra `koine[nomic]`; downloaded lazily and cached.
  * `HashEmbedder`  — deterministic feature-hashing encoder, no download. Used by
    tests and by nodes without the canonical model. It is a *different space*
    (emb_id 900/901), so canonical nodes fall back to intent+gist routing for it.

Vectors are plaintext-equivalent: never log them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

import numpy as np


@cache
def registry() -> dict[int, dict[str, Any]]:
    raw = json.loads(resources.files("koine").joinpath("registry.json").read_text())
    return {int(k): v for k, v in raw.items() if not k.startswith("_")}


class Embedder(Protocol):
    family: str
    dims: int

    def embed(self, texts: list[str]) -> np.ndarray:
        """Return float32 (n, dims), L2-normalised."""
        ...


def _l2(x: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(x, axis=-1, keepdims=True)
    return (x / np.where(n == 0, 1.0, n)).astype(np.float32)


def _stem(t: str) -> str:
    for suf in ("ings", "ing", "ed", "es", "s"):
        if len(t) > len(suf) + 3 and t.endswith(suf):
            return t[: -len(suf)]
    return t


class HashEmbedder:
    """Signed feature hashing over word uni/bi-grams and char 3-grams."""

    family = "hash"

    def __init__(self, dims: int = 256) -> None:
        self.dims = dims

    @staticmethod
    def _features(text: str) -> list[tuple[str, float]]:
        toks = [_stem(t) for t in re.findall(r"[a-z0-9_]+", text.lower())]
        feats = [("u:" + t, 1.0) for t in toks]
        feats += [(f"b:{a} {b}", 0.7) for a, b in zip(toks, toks[1:], strict=False)]
        for t in toks:
            w = f"<{t}>"
            feats += [("c:" + w[i : i + 3], 0.25) for i in range(len(w) - 2)]
        return feats

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dims), dtype=np.float32)
        for row, text in enumerate(texts):
            for f, w in self._features(text):
                h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
                out[row, h % self.dims] += w if (h >> 63) & 1 else -w
        return _l2(out)


class NomicEmbedder:
    """nomic-embed-text-v1.5 via sentence-transformers, Matryoshka-truncated."""

    family = "nomic"

    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec
        self.dims = int(spec["dims"])
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as e:  # pragma: no cover - optional extra
                raise RuntimeError("install koine[nomic] for the canonical encoder") from e
            cache_dir = Path(os.environ.get("KOINE_MODEL_CACHE", "~/.cache/koine/models"))
            self._model = SentenceTransformer(
                self.spec["model"],
                revision=self.spec.get("revision") or None,
                trust_remote_code=True,
                cache_folder=str(cache_dir.expanduser()),
            )
        return self._model

    def embed(self, texts: list[str]) -> np.ndarray:  # pragma: no cover - needs model
        model = self._load()
        prefix = self.spec.get("prefix", "")
        full = model.encode([prefix + t for t in texts], convert_to_numpy=True)
        # nomic Matryoshka recipe: layer-norm, truncate, re-normalise.
        full = (full - full.mean(-1, keepdims=True)) / np.sqrt(full.var(-1, keepdims=True) + 1e-5)
        return _l2(full[:, : self.dims])


# --- quantisation --------------------------------------------------------
def quantize(vec: np.ndarray, quant: str) -> bytes:
    """Scale-free quantisation: cosine is scale-invariant, so no scale is shipped."""
    if quant == "int8":
        m = float(np.max(np.abs(vec))) or 1.0
        return np.round(vec / m * 127).astype(np.int8).tobytes()
    if quant == "binary":
        return np.packbits(vec > 0).tobytes()
    raise ValueError(f"unknown quantisation {quant}")


def dequantize(data: bytes, quant: str, dims: int) -> np.ndarray:
    if quant == "int8":
        if len(data) != dims:
            raise ValueError("int8 embedding has wrong length")
        v = np.frombuffer(data, dtype=np.int8).astype(np.float32)
    elif quant == "binary":
        if len(data) * 8 != dims:
            raise ValueError("binary embedding has wrong length")
        v = np.unpackbits(np.frombuffer(data, dtype=np.uint8)).astype(np.float32) * 2 - 1
    else:
        raise ValueError(f"unknown quantisation {quant}")
    return _l2(v)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(_l2(a), _l2(b)))


# --- spaces --------------------------------------------------------------
@dataclass
class EmbeddingSpace:
    emb_id: int
    spec: dict[str, Any]
    embedder: Embedder

    @property
    def quant(self) -> str:
        return self.spec["quant"]

    @property
    def dims(self) -> int:
        return int(self.spec["dims"])

    def vector(self, text: str) -> np.ndarray:
        return self.embedder.embed([text])[0]

    def vectors(self, texts: list[str]) -> np.ndarray:
        return self.embedder.embed(texts)

    def encode(self, text: str) -> bytes:
        return quantize(self.vector(text), self.quant)

    def encode_vec(self, vec: np.ndarray) -> bytes:
        return quantize(vec, self.quant)

    def decode(self, data: bytes) -> np.ndarray:
        return dequantize(data, self.quant, self.dims)

    def same_space(self, emb_id: int | None) -> bool:
        """True if a vector tagged `emb_id` is comparable with this space."""
        other = registry().get(emb_id) if emb_id is not None else None
        if other is None:
            return False
        keys = ("family", "model", "revision", "dims")
        return all(other.get(k) == self.spec.get(k) for k in keys)


_EMBEDDERS: dict[tuple[str, int], Embedder] = {}


def _embedder_for(spec: dict[str, Any]) -> Embedder:
    key = (spec["family"], int(spec["dims"]))
    if key not in _EMBEDDERS:
        if spec["family"] == "hash":
            _EMBEDDERS[key] = HashEmbedder(int(spec["dims"]))
        elif spec["family"] == "nomic":
            _EMBEDDERS[key] = NomicEmbedder(spec)
        else:
            raise ValueError(f"unknown embedder family {spec['family']}")
    return _EMBEDDERS[key]


def get_space(emb_id: int) -> EmbeddingSpace:
    spec = registry().get(emb_id)
    if spec is None:
        raise KeyError(f"unknown emb_id {emb_id}")
    return EmbeddingSpace(emb_id, spec, _embedder_for(spec))


def nomic_available() -> bool:
    try:
        import sentence_transformers  # noqa: F401
    except ImportError:
        return False
    return True


def default_emb_id(choice: str | None = None) -> int:
    """`KOINE_EMBEDDER`: nomic | nomic-binary | hash | hash-binary | auto (default)."""
    choice = (choice or os.environ.get("KOINE_EMBEDDER") or "auto").lower()
    table = {"nomic": 1, "nomic-binary": 2, "hash": 900, "hash-binary": 901}
    if choice == "auto":
        return 1 if nomic_available() else 900
    if choice not in table:
        raise ValueError(f"unknown embedder {choice!r}")
    return table[choice]
