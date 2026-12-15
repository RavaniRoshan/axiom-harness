import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom.ledger import CheckResult, Evidence, Ledger, Requirement


def test_json_round_trip_preserves_evidence():
    led = Ledger()
    led.add_evidence(
        Evidence(
            id="e1",
            source_file="register.csv",
            source_ref="sheet-A,Rev2",
            raw_value="10",
            raw_unit="devices",
            normalized_value=10.0,
            normalized_unit="count",
            confidence=0.9,
            corroborated_by=[],
            downstream=["bom"],
        )
    )
    restored = Ledger.from_json(led.to_json())
    assert restored.evidence[0].normalized_value == 10.0
    assert restored.evidence[0].downstream == ["bom"]


def test_material_failures_filter():
    led = Ledger()
    led.add_check(CheckResult(name="minor-fail", status="fail", severity="minor"))
    led.add_check(CheckResult(name="big-fail", status="fail", severity="major"))
    led.add_check(CheckResult(name="ok", status="pass", severity="critical"))
    assert [c.name for c in led.material_failures()] == ["big-fail"]


def test_open_requirements():
    led = Ledger()
    led.add_requirement(Requirement(id="r1", path_or_action="out/bom.xlsx"))
    led.add_requirement(
        Requirement(id="r2", path_or_action="out/memo.md", status="satisfied")
    )
    assert [r.id for r in led.open_requirements()] == ["r1"]


def test_counts_from_evidence():
    led = Ledger()
    led.add_evidence(
        Evidence(
            id="e1",
            source_file="sheet-A.pdf",
            source_ref="Room A|sensor",
            normalized_value=4.0,
        )
    )
    assert led.counts_from_evidence() == {("Room A", "sensor"): 4}
