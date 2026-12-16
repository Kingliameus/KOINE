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
        " | original | rendered | MIME |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        rt = "✓" if r.roundtrip_equal else "✗"
        print(
            f"| {r.id} | {r.intent_got} | {r.captured}/{r.expected} | {rt} | {r.wire_int8}"
            f" | {r.wire_dense_int8} | {r.wire_binary} | {r.wire_no_emb} | {r.est_compact}"
            f" | {r.original_bytes} | {r.rendered_bytes} | {r.mime_bytes} |"
        )
    print()
    print("```json")
    print(
        json.dumps({k: round(v, 3) if isinstance(v, float) else v for k, v in s.items()}, indent=2)
    )
    print("```")
    gate1 = s["median_ratio_rendered_dense_int8"] >= 10
    gate2 = s["slot_values_captured"] == s["slot_values_expected"] and s["roundtrip_equal"] == len(
        rows
    )
    print(f"\ngate 1 (>=10x vs rendered email): {'PASS' if gate1 else 'FAIL'}")
    print(f"gate 2 (100% slot fidelity):      {'PASS' if gate2 else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
