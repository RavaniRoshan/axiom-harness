"""R1 deliverable-contract checks: Tier B explicit, Tier A found-file.

Regression context: pilot traces showed (1) workers stopping before any
deliverable exists and (3) an unconditional workbook demand firing on an
IFC task. Tier B only fires on instruction-named expectations; Tier A
never triggers repair alone.
"""

import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom.contract import check_contract, extract_expectations
from axiom.ledger import Ledger
from axiom.variants import Variant
from axiom.verify import verify_outputs


def test_extract_paths_and_exts():
    exp = extract_expectations(
        "Write output/validation_memo.docx and output/bom.xlsx; "
        "the model goes in submission/model.ifc; bundle everything "
        "into submission.zip."
    )
    assert "output/validation_memo.docx" in exp["paths"]
    assert "submission/model.ifc" in exp["paths"]
    assert "submission.zip" in exp["paths"]
    assert {"docx", "xlsx", "ifc", "zip"} <= set(exp["exts"])


def test_tier_b_missing_named_path_is_major(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    exp = extract_expectations("Deliver output/memo.docx please.")
    results = check_contract(out, exp, "out")
    fails = [r for r in results if r.name == "contract-path"]
    assert fails and fails[0].status == "fail" and fails[0].severity == "major"


def test_tier_b_present_named_path_passes(tmp_path):
    out = tmp_path / "out" / "output"
    out.mkdir(parents=True)
    (out / "memo.docx").write_bytes(b"PK\x03\x04 placeholder")
    exp = extract_expectations("Deliver output/memo.docx please.")
    results = check_contract(tmp_path / "out", exp, "out")
    assert not [r for r in results if r.name == "contract-path" and r.status == "fail"]


def test_tier_a_corrupt_archive_is_minor(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    (out / "bundle.zip").write_bytes(b"not a zip at all")
    results = check_contract(out, {"paths": [], "exts": []}, "out")
    fails = [r for r in results if r.status == "fail"]
    assert fails and all(r.severity == "minor" for r in fails)


def test_tier_a_python_must_compile(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    (out / "solution.py").write_text("def broken(:\n")
    results = check_contract(out, {"paths": [], "exts": []}, "out")
    assert any(r.name == "py-compile" and r.severity == "minor" for r in results)


def test_zip_without_workbook_ok_without_evidence(tmp_path):
    # R1 gate: archive-xlsx demand only on workbook-chain tasks (evidence).
    out = tmp_path / "out"
    out.mkdir(parents=True)
    with zipfile.ZipFile(out / "bundle.zip", "w") as zf:
        zf.writestr("memo.txt", "hello")
    led = Ledger()
    results = verify_outputs(tmp_path, led, Variant.C)
    assert not [
        r for r in results
        if r.name == "package-members" and "no workbook" in r.detail
    ]


def test_verify_includes_contract_when_instruction_set(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    led = Ledger()
    led.instruction_text = "Deliver output/memo.docx please."
    results = verify_outputs(tmp_path, led, Variant.C)
    assert any(
        r.name == "contract-path" and r.severity == "major" for r in results
    )
