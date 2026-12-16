"""Koine-U alignment adapters (spec §5, M4) — interface stub only.

Planned: orthogonal Procrustes on a public anchor corpus → mini-vec2vec → vec2vec,
plus a 64-anchor handshake (mean cosine >= 0.85 trusts vector routing).
"""

from __future__ import annotations

import numpy as np

HANDSHAKE_ANCHORS = 64
HANDSHAKE_MIN_COSINE = 0.85


class Adapter:
    """Maps a node's native embedding space into Koine-U."""

    adapter_hash: bytes = b""

    def apply(self, vecs: np.ndarray) -> np.ndarray:
        raise NotImplementedError("alignment adapters land in M4")


def handshake_ok(mine: np.ndarray, theirs: np.ndarray) -> bool:
    raise NotImplementedError("anchor handshake lands in M4")
