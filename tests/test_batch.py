import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "axiom-lab"))

from axiom.batch import run_local
from axiom.variants import Variant
from axiom_lab.fixture import generate


def _copy_worker(workspace: Path, report: str | None) -> None:
    """Naive worker: copies the input workbook/memo shape unchanged."""
    import shutil

    out = workspace / "out"
    out.mkdir(exist_ok=True)
    shutil.copy(workspace / "inputs" / "bom.xlsx", out / "bom.xlsx")
    (out / "memo.md").write_text("# Memo\n\nTotal taken from workbook.\n")


def _patch_cached_total(path: Path, cell: str, value: int) -> None:
    import zipfile
    from xml.etree import ElementTree as ET

    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        members = {n: zf.read(n) for n in names}
    sheet = next(n for n in names if n.startswith("xl/worksheets/sheet"))
    root = ET.fromstring(members[sheet])
    for c in root.iter(f"{{{ns['m']}}}c"):
        if c.get("r") == cell:
            v = c.find("m:v", ns)
            if v is None:
                v = ET.SubElement(c, f"{{{ns['m']}}}v")
            v.text = str(value)
    members[sheet] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, d in members.items():
            zf.writestr(n, d)


def _compliant_worker(workspace: Path, report: str | None) -> None:
    """Worker that, given a discrepancy report, rebuilds the workbook from
    drawing evidence (counts via PDF text, prices from the input workbook)."""
    from axiom import extractors
    from openpyxl import Workbook

    inputs = workspace / "inputs"
    _copy_worker(workspace, report)
    if report is None:
        return
    counts: dict[tuple[str, str], int] = {}
    for pdf in sorted(inputs.glob("*.pdf")):
        if "legend" in pdf.name.lower():
            continue
        text = extractors.extract_pdf_text(pdf)
        if text:
            for key, qty in extractors.parse_drawing_counts(text).items():
                counts[key] = counts.get(key, 0) + qty
    data = extractors.extract_workbook(inputs / "bom.xlsx")
    prices = {row.device_type: row.unit_price for row in data.rows}
    wb = Workbook()
    ws = wb.active
    ws.append(["room", "device_type", "qty", "unit_price", "extended"])
    r = 2
    for (room, dtype), qty in sorted(counts.items()):
        ws.append([room, dtype, qty, prices[dtype], f"=C{r}*D{r}"])
        r += 1
    ws.append(["TOTAL", None, None, None, f"=SUM(E2:E{r - 1})"])
    wb.save(workspace / "out" / "bom.xlsx")
    # a real spreadsheet app writes cached values alongside formulas;
    # patch the cache in so the deliverable is internally consistent
    total = sum(q * prices[t] for (_, t), q in counts.items())
    _patch_cached_total(workspace / "out" / "bom.xlsx", f"E{r}", total)
    # rewrite memo with the corrected formula total in the text
    (workspace / "out" / "memo.md").write_text(f"# Memo\n\nCorrected total: {total}\n")


def _setup(tmp_path: Path, variant_name: str, seed: int = 5):
    fx = generate(seed=seed, out_dir=tmp_path, variant=variant_name)
    ws = tmp_path / "work"
    ws.mkdir()
    import shutil

    shutil.copytree(fx.inputs_dir, ws / "inputs")
    return fx, ws


def test_variant_a_leaves_fault_uncorrected(tmp_path):
    _, ws = _setup(tmp_path, "superseded-revision")
    outcome = run_local(ws, _compliant_worker, Variant.A)
    assert outcome["repairs_used"] == 0


def test_variant_c_repairs_superseded_revision(tmp_path):
    fx, ws = _setup(tmp_path, "superseded-revision")
    outcome = run_local(ws, _compliant_worker, Variant.C)
    assert outcome["repairs_used"] >= 1, outcome
    # repaired workbook now matches truth
    import json

    from axiom_lab.grader import grade

    result = grade(fx.truth_path, ws / "out")
    assert result.total_match, (result.errors, outcome["checks"])


def test_variant_b_misses_cross_source_fault(tmp_path):
    _, ws = _setup(tmp_path, "superseded-revision")
    outcome = run_local(ws, _compliant_worker, Variant.B)
    # B has no register cross-check, so the stale schedule passes its
    # internal checks (formula == cache, rows arithmetic): no repair.
    assert outcome["repairs_used"] == 0


def test_missing_register_reports_uncertainty(tmp_path):
    _, ws = _setup(tmp_path, "missing-register")
    outcome = run_local(ws, _copy_worker, Variant.C)
    memo = (ws / "out" / "memo.md").read_text()
    assert "UNCERTAIN" in memo or outcome["uncertainty"]
