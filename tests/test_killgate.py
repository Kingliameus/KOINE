"""Kill gate enforced in CI (re-baselined gate 1; gate 2 unchanged). See REPORT.md."""

import importlib.util
import json
from pathlib import Path

from koine.bench import run, summary
from koine.llm.base import LLMError, LLMProvider, LLMRequest

CORPUS = Path(__file__).parent / "corpus" / "corpus.toml"


def test_kill_gate():
    rows = run(CORPUS)
    s = summary(rows)
    assert s["errors"] == 0
    # gate 1: spec-default packet never larger than the authenticated email on the wire
    assert s["gate1_min_ratio"] >= 1.0, s["gate1_min_ratio"]
    # gate 2: 100% slot fidelity
    assert s["slot_values_captured"] == s["slot_values_expected"]
    assert s["render_verbatim_ok"] == s["roundtrip_equal"] == len(rows)
    # §11: typical packet <= 1 KB even with the dense canonical vector
    assert s["max_wire_dense_int8"] <= 1024


class _Down(LLMProvider):
    name = "down"

    def complete(self, req: LLMRequest) -> str:
        raise LLMError("service unavailable")


def test_failed_calls_become_rows_not_crashes():
    rows = run(CORPUS, _Down(), limit=3, workers=2)
    s = summary(rows)
    assert [r.error.startswith("LLMError") for r in rows] == [True] * 3
    assert s["errors"] == 3 and s["slot_values_captured"] == 0
    assert "gate1_min_ratio" not in s  # no size stats from failed rows


def test_killgate_cli_writes_json(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "killgate", CORPUS.parents[2] / "scripts" / "killgate.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = tmp_path / "res.json"
    assert mod.main(["--llm", "mock", "--limit", "4", "--workers", "2", "--out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["provider"] == "mock" and data["gate2"] is True
    assert [r["id"] for r in data["rows"]] == [r.id for r in run(CORPUS, limit=4)]
