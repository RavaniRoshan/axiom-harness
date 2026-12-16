"""Price evidence: independent unit prices from input tables.

The lab's `price-change` fault exposed the harness blind spot: formula and
cache agree on a wrong unit price, so only a source outside the workbook
can contradict it. These tests pin the parser, seeding, and the C-variant
reconciliation.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom import extractors  # noqa: E402
from axiom.batch import seed_evidence_from_inputs  # noqa: E402
from axiom.ledger import Ledger  # noqa: E402
from axiom.variants import Variant  # noqa: E402
from axiom.verify import verify_outputs  # noqa: E402


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_extract_price_table_variants(tmp_path):
    a = tmp_path / "supplier_prices.csv"
    a.write_text("device_type,unit_price\nsensor,12\npanel,7\n")
    assert extractors.extract_price_table(a) == {"sensor": 12, "panel": 7}
    b = tmp_path / "rates.csv"
    b.write_text("item,price\nsensor,9.0\n")
    assert extractors.extract_price_table(b) == {"sensor": 9}


def test_extract_price_table_rejects_non_price_csv(tmp_path):
    p = tmp_path / "notes.csv"
    p.write_text("room,notes\nA,hello\n")
    assert extractors.extract_price_table(p) == {}


def test_ledger_prices_from_nested_csv(tmp_path):
    ws = tmp_path / "ws"
    _write(
        ws / "inputs" / "Firm" / "pricing" / "supplier_prices.csv",
        "device_type,unit_price\nsensor,12\npanel,7\n",
    )
    led = Ledger()
    seed_evidence_from_inputs(ws, led)
    assert led.prices_from_evidence() == {"sensor": 12.0, "panel": 7.0}


def _price_workbook(path: Path, price_sensor: int) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["room", "device_type", "qty", "unit_price", "extended"])
    ws.append(["Room A", "sensor", 2, price_sensor, "=C2*D2"])
    wb.save(path)


def _ledger_with_prices() -> Ledger:
    from axiom.ledger import Evidence

    led = Ledger()
    led.add_evidence(
        Evidence(
            id="price:sensor",
            source_file="supplier_prices.csv",
            source_ref="price|sensor",
            normalized_value=12.0,
            downstream=["bom"],
        )
    )
    return led


def test_price_mismatch_flagged_in_c(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    _price_workbook(out / "bom.xlsx", 15)  # workbook wrong vs supplier 12
    results = verify_outputs(tmp_path, _ledger_with_prices(), Variant.C)
    mism = [r for r in results if r.name == "price-mismatch"]
    assert mism and mism[0].status == "fail" and mism[0].severity == "major"


def test_price_match_not_flagged_in_c(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    _price_workbook(out / "bom.xlsx", 12)
    results = verify_outputs(tmp_path, _ledger_with_prices(), Variant.C)
    assert not [r for r in results if r.name == "price-mismatch"]
