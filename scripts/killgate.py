"""Print the M2 kill-gate numbers for tests/corpus as markdown.

Usage: uv run python scripts/killgate.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from koine.bench import run, summary

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    rows = run(ROOT / "tests" / "corpus" / "corpus.toml")
    s = summary(rows)
    print(
        "| id | intent | facts | rt | int8 (hash) | int8 (dense) | binary | no emb | est. compact"
        " | original | rendered body | email on wire | wire ÷ packet |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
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
    # Gate 1 (re-baselined): the spec-default packet (dense int8 vector) is never larger than
    # the equivalent authenticated email on the wire (headers + MIME + DKIM).
    gate1 = s["gate1_min_ratio"] >= 1.0
    gate2 = s["slot_values_captured"] == s["slot_values_expected"] and s["roundtrip_equal"] == len(
        rows
    )
    print(
        f"\ngate 1 (packet <= email on the wire, every message): {'PASS' if gate1 else 'FAIL'}"
        f"  median {s['gate1_median_ratio']:.2f}x, min {s['gate1_min_ratio']:.2f}x"
    )
    legacy = s["median_ratio_rendered_dense_int8"]
    print(
        f"   (legacy: >=10x vs rendered body: {'PASS' if legacy >= 10 else 'FAIL'}, {legacy:.2f}x)"
    )
    print(f"gate 2 (100% slot fidelity): {'PASS' if gate2 else 'FAIL'}")
    return 0 if gate1 and gate2 else 1


if __name__ == "__main__":
    sys.exit(main())
