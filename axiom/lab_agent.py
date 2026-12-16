"""CLI bridge so the lab driver can run the AXIOM batch pipeline as a
subprocess agent: python -m axiom.lab_agent --variant C

Env: AXIOM_VARIANT selects the variant (default B).
Behavior modes (env AXIOM_WORKER):
  naive      - copies input workbook unchanged (baseline worker)
  compliant  - on a repair report, rebuilds workbook from drawing evidence
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from axiom import extractors
from axiom.batch import run_local
from axiom.variants import Variant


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


def naive_worker(workspace: Path, report: str | None) -> None:
    out = workspace / "out"
    out.mkdir(exist_ok=True)
    # write fresh bytes (inputs are read-only in the lab sandbox;
    # shutil.copy would preserve mode 444 and block later overwrites)
    data = (workspace / "inputs" / "bom.xlsx").read_bytes()
    (out / "bom.xlsx").write_bytes(data)
    (out / "memo.md").write_text("# Memo\n\nTotal taken from workbook.\n")


def compliant_worker(workspace: Path, report: str | None) -> None:
    naive_worker(workspace, report)
    if report is None:
        return
    from openpyxl import Workbook

    inputs = workspace / "inputs"
    counts: dict[tuple[str, str], int] = {}
    for pdf in sorted(inputs.glob("*.pdf")):
        if "legend" in pdf.name.lower():
            continue
        text = extractors.extract_pdf_text(pdf)
        if text:
            for key, qty in extractors.parse_drawing_counts(text).items():
                counts[key] = counts.get(key, 0) + qty
    if not counts:
        return
    data = extractors.extract_workbook(inputs / "bom.xlsx")
    prices = {row.device_type: row.unit_price for row in data.rows}
    # a repair must recompute from source evidence, not trust the faulty
    # workbook: prefer the independent supplier rate table when present
    supplier = inputs / "supplier_prices.csv"
    if supplier.exists():
        prices.update(extractors.extract_price_table(supplier))
    wb = Workbook()
    ws = wb.active
    ws.append(["room", "device_type", "qty", "unit_price", "extended"])
    r = 2
    for (room, dtype), qty in sorted(counts.items()):
        ws.append([room, dtype, qty, prices[dtype], f"=C{r}*D{r}"])
        r += 1
    ws.append(["TOTAL", None, None, None, f"=SUM(E2:E{r - 1})"])
    dest = workspace / "out" / "bom.xlsx"
    wb.save(dest)
    total = sum(q * prices[t] for (_, t), q in counts.items())
    _patch_cached_total(dest, f"E{r}", total)
    (workspace / "out" / "memo.md").write_text(
        f"# Memo\n\nCorrected total: {total}\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", default=None)
    parser.add_argument("--worker", default=None)
    args = parser.parse_args()
    raw = (args.variant or os.environ.get("AXIOM_VARIANT", "B")).strip().upper()
    try:
        variant = Variant(raw)
    except ValueError:
        variant = Variant.B
    mode = (args.worker or os.environ.get("AXIOM_WORKER", "compliant")).strip().lower()
    worker = naive_worker if mode == "naive" else compliant_worker
    outcome = run_local(Path.cwd(), worker, variant)
    print(
        f"axiom-lab-agent variant={variant.value} worker={mode} "
        f"repairs={outcome['repairs_used']} kept={outcome['kept']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
