import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom.extractors import (
    extract_register_bytes,
    extract_workbook,
    governing_revision,
    parse_drawing_counts,
    reconcile,
)

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _patch_cache(path: Path, cell: str, value: int) -> None:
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


def make_workbook(path: Path, cached_total: int) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["room", "device_type", "qty", "unit_price", "extended"])
    ws.append(["Room A", "sensor", 10, 12, "=C2*D2"])
    ws.append(["Room B", "sensor", 5, 12, "=C3*D3"])
    ws.append(["TOTAL", None, None, None, "=SUM(E2:E3)"])
    wb.save(path)
    _patch_cache(path, "E4", cached_total)
    return path


def test_stale_cache_detected(tmp_path):
    p = make_workbook(tmp_path / "bom.xlsx", cached_total=156)
    data = extract_workbook(p)
    assert data.formula_total == 180
    assert data.cached_total == 156
    issues = reconcile(
        data, evidence_counts={("Room A", "sensor"): 10, ("Room B", "sensor"): 5}
    )
    assert any(i["kind"] == "stale-cache" for i in issues)
    assert not any(i["kind"] == "count-mismatch" for i in issues)


def test_count_mismatch_detected(tmp_path):
    p = make_workbook(tmp_path / "bom.xlsx", cached_total=180)
    data = extract_workbook(p)
    issues = reconcile(
        data, evidence_counts={("Room A", "sensor"): 10, ("Room B", "sensor"): 7}
    )
    assert any(i["kind"] == "count-mismatch" for i in issues)


def test_governing_revision_unambiguous():
    rows = extract_register_bytes(b"sheet,revision,status\nsheet-A,Rev 2,governing\n")
    assert governing_revision(rows) == "Rev 2"


def test_governing_revision_ambiguous_or_missing():
    rows = extract_register_bytes(
        b"sheet,revision,status\nsheet-A,Rev 1,governing\nsheet-B,Rev 2,governing\n"
    )
    assert governing_revision(rows) is None
    assert governing_revision([]) is None


def test_parse_drawing_counts():
    text = "Sheet A - Rev 2 (current)\nRoom A sensor x4\nRoom B panel x5\n"
    counts = parse_drawing_counts(text)
    assert counts == {("Room A", "sensor"): 4, ("Room B", "panel"): 5}
