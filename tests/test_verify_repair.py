import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom.ledger import Evidence, Ledger
from axiom.repair import build_discrepancy_report, decide_keep
from axiom.variants import Variant
from axiom.verify import verify_outputs

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _patch(path: Path, cell: str, value: int) -> None:
    with zipfile.ZipFile(path) as zf:
        names, members = zf.namelist(), {n: zf.read(n) for n in zf.namelist()}
    sheet = next(n for n in names if n.startswith("xl/worksheets/sheet"))
    root = ET.fromstring(members[sheet])
    for c in root.iter(f"{{{NS['m']}}}c"):
        if c.get("r") == cell:
            v = c.find("m:v", NS)
            if v is None:
                v = ET.SubElement(c, f"{{{NS['m']}}}v")
            v.text = str(value)
    members[sheet] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, d in members.items():
            zf.writestr(n, d)


def make_workspace(root: Path, *, room_a_qty: int, cached_total: int, memo_total: int) -> Path:
    from openpyxl import Workbook

    out = root / "out"
    out.mkdir(parents=True)
    wb = Workbook()
    ws = wb.active
    ws.append(["room", "device_type", "qty", "unit_price", "extended"])
    ws.append(["Room A", "sensor", room_a_qty, 12, f"=C2*D2"])
    ws.append(["Room B", "sensor", 5, 12, "=C3*D3"])
    ws.append(["TOTAL", None, None, None, "=SUM(E2:E3)"])
    wb.save(out / "bom.xlsx")
    _patch(out / "bom.xlsx", "E4", cached_total)
    (out / "memo.md").write_text(f"# Memo\n\nTotal: {memo_total}\n")
    return root


def _ledger_with_counts() -> Ledger:
    led = Ledger()
    led.add_evidence(Evidence(id="e1", source_file="sheet-A.pdf",
                              source_ref="Room A|sensor", normalized_value=10.0))
    led.add_evidence(Evidence(id="e2", source_file="sheet-B.pdf",
                              source_ref="Room B|sensor", normalized_value=5.0))
    return led


def test_clean_control_passes_variant_b(tmp_path):
    ws = make_workspace(tmp_path, room_a_qty=10, cached_total=180, memo_total=180)
    results = verify_outputs(ws, _ledger_with_counts(), Variant.B)
    assert all(r.status != "fail" for r in results), [(r.name, r.detail) for r in results]


def test_stale_cache_fails_variant_b(tmp_path):
    ws = make_workspace(tmp_path, room_a_qty=10, cached_total=156, memo_total=156)
    results = verify_outputs(ws, _ledger_with_counts(), Variant.B)
    assert any(r.name == "stale-cache" and r.status == "fail" for r in results)


def test_cross_source_mismatch_only_fails_variant_c(tmp_path):
    # workbook internally consistent (8+5=13 @12=156, cache matches) but
    # drawing evidence says Room A has 10 sensors
    ws = make_workspace(tmp_path, room_a_qty=8, cached_total=156, memo_total=156)
    b_results = verify_outputs(ws, _ledger_with_counts(), Variant.B)
    assert all(r.status != "fail" for r in b_results), [(r.name, r.detail) for r in b_results]
    c_results = verify_outputs(ws, _ledger_with_counts(), Variant.C)
    assert any(r.name == "totals-reconciliation" and r.status == "fail" for r in c_results)


def test_decide_keep_requires_improvement():
    from axiom.ledger import CheckResult

    before = [CheckResult(name="stale-cache", status="fail", severity="major")]
    after = [CheckResult(name="stale-cache", status="pass", severity="major")]
    assert decide_keep(before, after) is True
    assert decide_keep(after, before) is False


def test_workbook_present_stands_down_without_workbook_evidence(tmp_path):
    # IFC/other-format tasks seed no drawing/register evidence: demanding
    # an .xlsx manufactures a false discrepancy (pilot 3 regression).
    out = tmp_path / "out"
    out.mkdir(parents=True)
    (out / "model.ifc").write_text("ISO-10303-21;")
    results = verify_outputs(tmp_path, Ledger(), Variant.C)
    assert not [r for r in results if r.name == "workbook-present"]


def test_workbook_present_fails_with_drawing_evidence(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    (out / "memo.md").write_text("nothing yet")
    led = Ledger()
    led.add_evidence(Evidence(
        id="drawing:plan.pdf:Kitchen|socket",
        source_file="plan.pdf",
        source_ref="Kitchen|socket",
        normalized_value=8.0,
        downstream=["bom"],
    ))
    results = verify_outputs(tmp_path, led, Variant.C)
    failed = [r for r in results if r.name == "workbook-present" and r.status == "fail"]
    assert failed and failed[0].severity == "major"


def test_report_is_short_and_specific(tmp_path):
    ws = make_workspace(tmp_path, room_a_qty=8, cached_total=156, memo_total=156)
    results = verify_outputs(ws, _ledger_with_counts(), Variant.C)
    failures = [r for r in results if r.status == "fail"]
    report = build_discrepancy_report(failures)
    assert len(report) <= 2000
    assert "totals-reconciliation" in report
