"""Kill gate enforced in CI (re-baselined gate 1; gate 2 unchanged). See REPORT.md."""

from pathlib import Path

from koine.bench import run, summary

CORPUS = Path(__file__).parent / "corpus" / "corpus.toml"


def test_kill_gate():
    rows = run(CORPUS)
    s = summary(rows)
    # gate 1: spec-default packet never larger than the authenticated email on the wire
    assert s["gate1_min_ratio"] >= 1.0, s["gate1_min_ratio"]
    # gate 2: 100% slot fidelity
    assert s["slot_values_captured"] == s["slot_values_expected"]
    assert s["render_verbatim_ok"] == s["roundtrip_equal"] == len(rows)
    # §11: typical packet <= 1 KB even with the dense canonical vector
    assert s["max_wire_dense_int8"] <= 1024
