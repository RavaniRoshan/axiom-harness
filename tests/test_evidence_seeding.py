"""Recursive evidence seeding: real task trees scatter inputs deep.

Today seeding only sees workspace/inputs/*.pdf and inputs/register.csv.
Nested layouts (Firm/Projects/<proj>/.../register.csv, drawing PDFs in
subfolders) must seed the same evidence, without changing lab behavior
on the classic flat layout.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom.batch import seed_evidence_from_inputs  # noqa: E402
from axiom.ledger import Ledger  # noqa: E402


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_nested_register_seeds_governing_revision(tmp_path):
    ws = tmp_path / "ws"
    _write(
        ws / "inputs" / "Firm" / "Projects" / "P1" / "register.csv",
        "sheet,revision,status\n"
        "D-101,Rev C,superseded\n"
        "D-101,Rev D,current\n",
    )
    led = Ledger()
    seed_evidence_from_inputs(ws, led)
    reg = led.evidence_by_id("register:governing")
    assert reg is not None
    assert reg.raw_value  # a governing revision was extracted


def test_flat_layout_still_seeds(tmp_path):
    ws = tmp_path / "ws"
    _write(
        ws / "inputs" / "register.csv",
        "sheet,revision,status\nD-1,Rev B,current\n",
    )
    led = Ledger()
    seed_evidence_from_inputs(ws, led)
    reg = led.evidence_by_id("register:governing")
    assert reg is not None and reg.raw_value


def test_nested_drawing_pdf_counts_seeded(tmp_path, monkeypatch):
    import axiom.batch as batch

    ws = tmp_path / "ws"
    pdf = ws / "inputs" / "Projects" / "P1" / "plan.pdf"
    _write(pdf, "%PDF-fake")

    def fake_text(_path):
        return "Kitchen socket x8\nBedroom light x4\n"

    monkeypatch.setattr(batch.extractors, "extract_pdf_text", fake_text)
    led = Ledger()
    seed_evidence_from_inputs(ws, led)
    counts = led.counts_from_evidence()
    assert counts  # at least one (room, type) count seeded from nested PDF
