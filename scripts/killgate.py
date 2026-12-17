"""Print the kill-gate numbers for tests/corpus as markdown.

Offline (default, no network or key):
    uv run python scripts/killgate.py

Live, through Claude (needs ANTHROPIC_API_KEY or an `ant auth login` profile):
    uv sync --extra anthropic
    uv run python scripts/killgate.py --llm anthropic --workers 4 --out bench/live-anthropic.json

Also: --llm ollama (local model), --limit N (smoke test on the first N messages).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from koine.bench import Row, as_dicts, run, summary
from koine.llm.base import get_provider

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "corpus" / "corpus.toml"


def _progress(i: int, n: int, r: Row) -> None:
    if r.error:
        status = f"ERROR {r.error[:80]}"
    else:
        rt = "rt ok" if r.roundtrip_equal else "rt MISMATCH"
        status = (
            f"{r.intent_got:<12} facts {r.captured}/{r.expected}  {rt}  render={r.render_method}"
        )
    print(f"[{i:>2}/{n}] {r.id:<12} {status}  {r.seconds:.1f}s", file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Koine kill gate over tests/corpus")
    ap.add_argument(
        "--llm",
        default=os.environ.get("KOINE_LLM", "mock"),
        choices=["mock", "anthropic", "ollama"],
        help="compiler/renderer (default: KOINE_LLM or mock)",
    )
    ap.add_argument("--limit", type=int, help="only the first N messages")
    ap.add_argument("--workers", type=int, default=1, help="messages in parallel (live LLMs)")
    ap.add_argument("--out", type=Path, help="also write rows + summary as JSON")
    args = ap.parse_args(argv)

    provider = get_provider(args.llm)
    model = getattr(provider, "model", None)
    label = f"{args.llm} ({model})" if model else args.llm
    live = args.llm != "mock"
    started = datetime.now(UTC)
    t0 = time.perf_counter()
    rows = run(
        CORPUS,
        provider,
        limit=args.limit,
        workers=args.workers,
        progress=_progress if live else None,
    )
    elapsed = time.perf_counter() - t0
    s = summary(rows)

    print(f"provider: {label}  messages: {len(rows)}  time: {elapsed:.0f}s\n")
    print(
        "| id | intent | facts | rt | int8 (hash) | int8 (dense) | binary | no emb | est. compact"
        " | original | rendered body | email on wire | wire ÷ packet |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        if r.error:
            print(f"| {r.id} | error | 0/{r.expected} | ✗ |" + " – |" * 9)
            continue
        rt = "✓" if r.roundtrip_equal else "✗"
        print(
            f"| {r.id} | {r.intent_got} | {r.captured}/{r.expected} | {rt} | {r.wire_int8}"
            f" | {r.wire_dense_int8} | {r.wire_binary} | {r.wire_no_emb} | {r.est_compact}"
            f" | {r.original_bytes} | {r.rendered_bytes} | {r.email_wire}"
            f" | {r.email_wire / r.wire_dense_int8:.2f}× |"
        )
    print()
    print("```json")
    print(
        json.dumps({k: round(v, 3) if isinstance(v, float) else v for k, v in s.items()}, indent=2)
    )
    print("```")

    problems = [
        r
        for r in rows
        if r.error
        or r.missing
        or r.render_missing
        or not r.roundtrip_equal
        or r.intent_got != r.intent_expected
    ]
    if problems:
        print("\nper-message issues:")
        for r in problems:
            print(f"- {r.id}:")
            if r.error:
                print(f"    error: {r.error}")
            if r.intent_got != r.intent_expected and not r.error:
                print(f"    intent: got {r.intent_got}, expected {r.intent_expected}")
            for m in r.missing if not r.error else []:
                print(f"    missing slot: {m}")
            if r.render_missing:
                print(f"    render missing: {r.render_missing}")
            if not r.roundtrip_equal and not r.error:
                print("    re-compile of the rendered email changed the slots")

    # Gate 1 (re-baselined): the spec-default packet (dense int8 vector) is never larger than
    # the equivalent authenticated email on the wire (headers + MIME + DKIM).
    gate1 = s.get("gate1_min_ratio", 0.0) >= 1.0 and s["errors"] == 0
    gate2 = (
        s["errors"] == 0
        and s["slot_values_captured"] == s["slot_values_expected"]
        and s["roundtrip_equal"] == len(rows)
    )
    if "gate1_median_ratio" in s:
        print(
            f"\ngate 1 (packet <= email on the wire, every message): {'PASS' if gate1 else 'FAIL'}"
            f"  median {s['gate1_median_ratio']:.2f}x, min {s['gate1_min_ratio']:.2f}x"
        )
        legacy = s["median_ratio_rendered_dense_int8"]
        print(
            f"   (legacy: >=10x vs rendered body: {'PASS' if legacy >= 10 else 'FAIL'},"
            f" {legacy:.2f}x)"
        )
    pct = 100 * s["slot_values_captured"] / max(1, s["slot_values_expected"])
    print(
        f"gate 2 (100% slot fidelity): {'PASS' if gate2 else 'FAIL'}"
        f"  {s['slot_values_captured']}/{s['slot_values_expected']} ({pct:.1f}%),"
        f" round trip {s['roundtrip_equal']}/{len(rows)}, errors {s['errors']}"
    )

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(
                {
                    "provider": label,
                    "corpus": str(CORPUS.relative_to(ROOT)),
                    "started": started.isoformat(timespec="seconds"),
                    "seconds": round(elapsed, 1),
                    "gate1": gate1,
                    "gate2": gate2,
                    "summary": s,
                    "rows": as_dicts(rows),
                },
                indent=2,
            )
            + "\n"
        )
        print(f"\nwrote {args.out}")
    return 0 if gate1 and gate2 else 1


if __name__ == "__main__":
    sys.exit(main())
