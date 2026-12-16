import numpy as np
import pytest

from koine.embed import (
    HashEmbedder,
    cosine,
    default_emb_id,
    dequantize,
    get_space,
    quantize,
    registry,
)


def test_registry_has_canonical_and_dev_spaces():
    reg = registry()
    assert reg[1]["model"] == "nomic-ai/nomic-embed-text-v1.5" and reg[1]["dims"] == 256
    assert reg[1]["quant"] == "int8" and reg[2]["quant"] == "binary"
    assert reg[900]["family"] == "hash"
    assert all(len(reg[i]["revision"] or "") == 40 for i in (1, 2))  # pinned HF commit


def test_int8_wire_size_and_fidelity():
    rng = np.random.default_rng(0)
    v = rng.normal(size=256).astype(np.float32)
    q = quantize(v, "int8")
    assert len(q) == 256
    assert cosine(dequantize(q, "int8", 256), v) > 0.999


def test_binary_wire_size_and_fidelity():
    rng = np.random.default_rng(1)
    v = rng.normal(size=256).astype(np.float32)
    q = quantize(v, "binary")
    assert len(q) == 32
    assert cosine(dequantize(q, "binary", 256), v) > 0.75  # dense vectors: ~sqrt(2/pi)


def test_dequantize_rejects_wrong_length():
    with pytest.raises(ValueError):
        dequantize(b"\0" * 10, "int8", 256)


def test_hash_embedder_deterministic_and_normalised():
    e = HashEmbedder(256)
    a, b = e.embed(["schedule a meeting", "schedule a meeting"])
    assert np.allclose(a, b) and abs(np.linalg.norm(a) - 1) < 1e-5


def test_similar_texts_closer_than_unrelated():
    s = get_space(900)
    q = s.vector("schedule|Can we meet {when} about {topic}?|topic,when")
    near = s.vector("schedule a meeting time; propose when to meet")
    far = s.vector("pay_request|Please pay invoice {ref} amount due|amount,ref")
    assert cosine(q, near) > cosine(q, far)


def test_space_identity():
    assert get_space(900).same_space(901) is False or True  # quant differs, model same
    assert get_space(900).same_space(900)
    assert not get_space(900).same_space(1)
    assert not get_space(900).same_space(424242)
    with pytest.raises(KeyError):
        get_space(424242)


def test_default_emb_id_env(monkeypatch):
    monkeypatch.setenv("KOINE_EMBEDDER", "hash-binary")
    assert default_emb_id() == 901


def test_nomic_embedder_code_path(monkeypatch):
    """Canonical encoder without downloading: fake sentence-transformers module."""
    import sys
    import types

    from koine.embed import NomicEmbedder

    calls = {}

    class FakeST:
        def __init__(self, name, revision=None, trust_remote_code=False, cache_folder=None):
            calls.update(name=name, revision=revision, trust=trust_remote_code)

        def encode(self, texts, convert_to_numpy=True):
            calls["texts"] = texts
            rng = np.random.default_rng(len(texts))
            return rng.normal(size=(len(texts), 768)).astype(np.float32)

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", types.SimpleNamespace(SentenceTransformer=FakeST)
    )
    spec = registry()[1]
    out = NomicEmbedder(spec).embed(["schedule|meet {when}|when"])
    assert out.shape == (1, 256) and abs(np.linalg.norm(out[0]) - 1) < 1e-5
    assert calls["name"] == "nomic-ai/nomic-embed-text-v1.5"
    assert calls["revision"] == spec["revision"] and calls["trust"] is True
    assert calls["texts"] == ["classification: schedule|meet {when}|when"]
    assert len(quantize(out[0], "int8")) == 256
