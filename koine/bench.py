"""Corpus benchmark for the M2 kill gate: wire size and slot fidelity."""

from __future__ import annotations

import os
import statistics
import time
import tomllib
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .baseline import email_wire_bytes
from .compiler import CompileContext, compile_message
from .crypto import build_envelope, open_envelope
from .embed import get_space
from .identity import Identity
from .llm.base import LLMProvider, get_provider
from .packet import Envelope, size_report
from .render import render_packet
from .slots import SlotAdapter


@dataclass
class Corpus:
    ref_time: datetime
    default_tz: str
    messages: list[dict[str, Any]]


def load_corpus(path: Path) -> Corpus:
    raw = tomllib.loads(Path(path).read_text())
    return Corpus(datetime.fromisoformat(raw["ref_time"]), raw["default_tz"], raw["message"])


def value_key(slot: Any) -> tuple:
    if isinstance(slot, dict):
        slot = SlotAdapter.validate_python(slot)
    return tuple(sorted(slot.model_dump().items()))


def compact_estimate(pkt: Any) -> int:
    """ESTIMATE ONLY (not a protocol feature): bytes for an established session with
    8-byte session id + 8-byte counter nonce, AEAD tag as sender auth (no Ed25519 sig,
    no from/to keys), thread implied by session, and no shipped vector."""
    m = pkt.model_copy(update={"emb": None, "emb_id": None}).to_wire_map()
    m.pop(0, None)
    import cbor2

    return 8 + 8 + 5 + len(cbor2.dumps(m, canonical=True)) + 16 + 4


@dataclass
class Row:
    id: str
    intent_expected: str
    intent_got: str
    expected: int
    captured: int
    missing: list[str]
    render_method: str
    render_missing: list[str]
    roundtrip_equal: bool
    wire_int8: int
    wire_binary: int
    wire_dense_int8: int
    wire_no_emb: int
    est_compact: int
    header: int
    payload_int8: int
    gist_bytes: int
    slots_bytes: int
    original_bytes: int
    rendered_bytes: int
    mime_bytes: int  # MIME only (no DKIM)
    email_wire: int  # gate-1 baseline: MIME + DKIM, CRLF
    seconds: float = 0.0
    error: str = ""  # set when compile/render raised; the row then counts as all-missing


def _failed(msg: dict[str, Any], want: list[tuple], err: Exception, secs: float) -> Row:
    zero = dict.fromkeys(
        [
            "wire_int8",
            "wire_binary",
            "wire_dense_int8",
            "wire_no_emb",
            "est_compact",
            "header",
            "payload_int8",
            "gist_bytes",
            "slots_bytes",
            "rendered_bytes",
            "mime_bytes",
            "email_wire",
        ],
        0,
    )
    return Row(
        id=msg["id"],
        intent_expected=msg["intent"],
        intent_got="error",
        expected=len(want),
        captured=0,
        missing=[str(dict(k)) for k in want],
        render_method="none",
        render_missing=[],
        roundtrip_equal=False,
        original_bytes=len(msg["text"].strip().encode()),
        seconds=round(secs, 2),
        error=f"{type(err).__name__}: {err}"[:500],
        **zero,
    )


def run(
    path: Path,
    provider: LLMProvider | None = None,
    *,
    limit: int | None = None,
    workers: int = 1,
    progress: Callable[[int, int, Row], None] | None = None,
) -> list[Row]:
    """Benchmark every corpus message. A message whose compile or render raises is
    recorded as a failed row (all slots missing) so one bad call doesn't end a paid run."""
    corpus = load_corpus(path)
    provider = provider or get_provider("mock")
    alice, bob = Identity.generate(), Identity.generate()
    s8, s1 = get_space(900), get_space(901)
    messages = corpus.messages[:limit] if limit else corpus.messages

    def one(msg: dict[str, Any]) -> Row:
        want = [value_key(s) for s in msg["expect"]]
        t0 = time.perf_counter()
        try:
            row = _bench_one(msg, want, corpus, provider, alice, bob, s8, s1)
        except Exception as e:  # noqa: BLE001 - recorded on the row, surfaced in the report
            return _failed(msg, want, e, time.perf_counter() - t0)
        row.seconds = round(time.perf_counter() - t0, 2)
        return row

    rows: list[Row] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for i, row in enumerate(pool.map(one, messages), 1):
            rows.append(row)
            if progress:
                progress(i, len(messages), row)
    return rows


def _bench_one(
    msg: dict[str, Any],
    want: list[tuple],
    corpus: Corpus,
    provider: LLMProvider,
    alice: Identity,
    bob: Identity,
    s8: Any,
    s1: Any,
) -> Row:
    ctx = CompileContext(default_tz=corpus.default_tz, ref_time=corpus.ref_time)
    text = msg["text"].strip()
    pkt = compile_message(text, provider, s8, ctx)
    env8 = build_envelope(alice, bob.ed_pub, pkt, postage_bits=12)
    got = open_envelope(bob, Envelope.decode(env8.encode()))
    pkt1 = pkt.model_copy(update={"emb": s1.encode(pkt.embed_input()), "emb_id": 901})
    env1 = build_envelope(alice, bob.ed_pub, pkt1, postage_bits=12)
    # canonical nomic int8 vectors are dense/incompressible: emulate with random int8
    dense = pkt.model_copy(update={"emb": os.urandom(256), "emb_id": 1})
    env_d = build_envelope(alice, bob.ed_pub, dense, postage_bits=12)
    bare = pkt.model_copy(update={"emb": None, "emb_id": None})
    env_0 = build_envelope(alice, bob.ed_pub, bare, postage_bits=12)
    have = Counter(value_key(s) for s in got.slots.values())
    missing = [str(dict(k)) for k in want if not have[k]]
    r = render_packet(got, provider, "Will", "Bob")
    again = compile_message(r.text, provider, None, ctx)
    rt = Counter(value_key(s) for s in again.slots.values()) == have
    sz = size_report(env8, got)
    return Row(
        id=msg["id"],
        intent_expected=msg["intent"],
        intent_got=got.intent_name,
        expected=len(want),
        captured=len(want) - len(missing),
        missing=missing,
        render_method=r.method,
        render_missing=r.missing,
        roundtrip_equal=rt,
        wire_int8=sz["wire"],
        wire_binary=len(env1.encode()),
        wire_dense_int8=len(env_d.encode()),
        wire_no_emb=len(env_0.encode()),
        est_compact=compact_estimate(bare),
        header=sz["header"],
        payload_int8=sz["payload_encoded"],
        gist_bytes=sz["gist"],
        slots_bytes=sz["slots"],
        original_bytes=len(text.encode()),
        rendered_bytes=len(r.text.encode()),
        mime_bytes=email_wire_bytes(r.subject, r.body, "Will", "Bob", dkim=False),
        email_wire=email_wire_bytes(r.subject, r.body, "Will", "Bob"),
    )


def summary(rows: list[Row]) -> dict[str, Any]:
    med = statistics.median
    counts = {
        "messages": len(rows),
        "errors": sum(bool(r.error) for r in rows),
        "slot_values_expected": sum(r.expected for r in rows),
        "slot_values_captured": sum(r.captured for r in rows),
        "render_verbatim_ok": sum(not r.error and not r.render_missing for r in rows),
        "roundtrip_equal": sum(r.roundtrip_equal for r in rows),
        "intent_correct": sum(r.intent_got == r.intent_expected for r in rows),
        "render_methods": dict(Counter(r.render_method for r in rows)),
        "median_seconds": med(r.seconds for r in rows) if rows else 0.0,
    }
    rows = [r for r in rows if not r.error]  # size statistics: successful rows only
    if not rows:
        return counts
    return counts | {
        "median_wire_int8": med(r.wire_int8 for r in rows),
        "median_wire_binary": med(r.wire_binary for r in rows),
        "max_wire_int8": max(r.wire_int8 for r in rows),
        "median_header": med(r.header for r in rows),
        "median_original": med(r.original_bytes for r in rows),
        "median_rendered": med(r.rendered_bytes for r in rows),
        "median_mime": med(r.mime_bytes for r in rows),
        "median_email_wire": med(r.email_wire for r in rows),
        "gate1_median_ratio": med(r.email_wire / r.wire_dense_int8 for r in rows),
        "gate1_min_ratio": min(r.email_wire / r.wire_dense_int8 for r in rows),
        "median_ratio_email_wire_binary": med(r.email_wire / r.wire_binary for r in rows),
        "median_ratio_email_wire_no_emb": med(r.email_wire / r.wire_no_emb for r in rows),
        "median_wire_dense_int8": med(r.wire_dense_int8 for r in rows),
        "median_wire_no_emb": med(r.wire_no_emb for r in rows),
        "max_wire_dense_int8": max(r.wire_dense_int8 for r in rows),
        "median_ratio_rendered_dense_int8": med(r.rendered_bytes / r.wire_dense_int8 for r in rows),
        "median_ratio_rendered_no_emb": med(r.rendered_bytes / r.wire_no_emb for r in rows),
        "median_ratio_original_dense_int8": med(r.original_bytes / r.wire_dense_int8 for r in rows),
        "median_ratio_mime_dense_int8": med(r.mime_bytes / r.wire_dense_int8 for r in rows),
        "median_est_compact": med(r.est_compact for r in rows),
        "median_ratio_rendered_est_compact": med(r.rendered_bytes / r.est_compact for r in rows),
        "median_ratio_rendered_int8": med(r.rendered_bytes / r.wire_int8 for r in rows),
        "median_ratio_rendered_binary": med(r.rendered_bytes / r.wire_binary for r in rows),
        "median_ratio_original_int8": med(r.original_bytes / r.wire_int8 for r in rows),
        "median_ratio_original_binary": med(r.original_bytes / r.wire_binary for r in rows),
        "median_ratio_mime_int8": med(r.mime_bytes / r.wire_int8 for r in rows),
        "median_ratio_mime_binary": med(r.mime_bytes / r.wire_binary for r in rows),
    }


def as_dicts(rows: list[Row]) -> list[dict[str, Any]]:
    return [asdict(r) for r in rows]
