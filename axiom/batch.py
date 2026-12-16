"""Local batch pipeline: same verify/repair logic as serve.py, no WebSocket.

Used by the virtual lab with scripted/fake worker callables. The worker
(re)writing deliverables stands in for the model-driven worker in official
runs; ledger seeding, verification, snapshot/rollback, and uncertainty
reporting are shared logic.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from axiom import extractors
from axiom.controller import Controller
from axiom.ledger import Evidence, Ledger
from axiom.repair import build_discrepancy_report, decide_keep, repair_prompt
from axiom.variants import Variant, max_repairs
from axiom.verify import verify_outputs

WorkerFn = Callable[[Path, str | None], None]
"""worker(workspace, repair_report_or_None) -> writes deliverables."""

_LEDGER_NAME = "axiom-ledger.json"


def seed_evidence_from_inputs(workspace: Path, ledger: Ledger) -> None:
    inputs = workspace / "inputs"
    if not inputs.exists():
        return
    # Recursive discovery: real task trees scatter inputs under nested
    # project folders; the flat inputs/register.csv keeps priority.
    registers = sorted(inputs.rglob("register.csv"))
    register = registers[0] if registers else inputs / "register.csv"
    if registers:
        gov = extractors.governing_revision(extractors.extract_register(register))
        ledger.add_evidence(
            Evidence(
                id="register:governing",
                source_file="register.csv",
                source_ref="governing_revision",
                raw_value=gov or "",
                normalized_value=None,
                confidence=1.0 if gov else 0.0,
                downstream=["drawing-counts"],
            )
        )
    elif (inputs / "brief.md").exists() and "register" in (
        inputs / "brief.md"
    ).read_text(errors="replace").lower():
        # Task brief promises a register but none was delivered: that is
        # exactly the ambiguous-evidence case -> report uncertainty.
        ledger.add_evidence(
            Evidence(
                id="register:governing",
                source_file="register.csv",
                source_ref="governing_revision",
                raw_value="",
                normalized_value=None,
                confidence=0.0,
                downstream=["drawing-counts"],
            )
        )
    for pdf in sorted(inputs.rglob("*.pdf")):
        if "legend" in pdf.name.lower():
            continue
        text = extractors.extract_pdf_text(pdf)
        if not text:
            continue
        for (room, dtype), qty in sorted(
            extractors.parse_drawing_counts(text).items()
        ):
            ledger.add_evidence(
                Evidence(
                    id=f"drawing:{pdf.name}:{room}|{dtype}",
                    source_file=pdf.name,
                    source_ref=f"{room}|{dtype}",
                    raw_value=str(qty),
                    raw_unit="devices",
                    normalized_value=float(qty),
                    normalized_unit="count",
                    confidence=0.95,
                    downstream=["bom"],
                )
            )
    # independent unit prices from any CSV that looks like a price table
    for csv_path in sorted(inputs.rglob("*.csv")):
        if csv_path.name == "register.csv":
            continue
        table = extractors.extract_price_table(csv_path)
        for dtype, price in sorted(table.items()):
            ledger.add_evidence(
                Evidence(
                    id=f"price:{dtype}",
                    source_file=csv_path.name,
                    source_ref=f"price|{dtype}",
                    raw_value=str(price),
                    raw_unit="currency/device",
                    normalized_value=float(price),
                    normalized_unit="price",
                    confidence=0.9,
                    downstream=["bom"],
                )
            )


def uncertainty_text(ledger: Ledger) -> str | None:
    reg = ledger.evidence_by_id("register:governing")
    if reg is not None and (not reg.raw_value or reg.confidence == 0.0):
        return (
            "UNCERTAIN: the governing drawing revision cannot be established "
            "(register missing or ambiguous); quantities are uncertain and "
            "must be confirmed before ordering."
        )
    return None


def _snapshot_outputs(controller: Controller, workspace: Path) -> None:
    out = workspace / "out"
    files = {
        str(p.relative_to(workspace)): p.read_bytes()
        for p in sorted(out.rglob("*"))
        if p.is_file()
    } if out.exists() else {}
    controller.snapshot(files)


def _restore_outputs(controller: Controller, workspace: Path) -> None:
    data = controller.current_bytes()
    for rel, blob in data.items():
        dest = workspace / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.chmod(0o644)
        dest.write_bytes(blob)


def run_local(
    workspace: Path,
    worker: WorkerFn,
    variant: Variant = Variant.B,
    budget_sec: float = 600.0,
    max_rounds: int | None = None,
    instruction: str = "",
) -> dict:
    """Run worker -> verify -> (repair rounds) -> keep/rollback. Returns a
    JSON-serializable outcome dict including the persisted ledger."""
    workspace = Path(workspace)
    (workspace / "out").mkdir(parents=True, exist_ok=True)
    ledger = Ledger()
    ledger.instruction_text = instruction or ""
    seed_evidence_from_inputs(workspace, ledger)

    limit = max_repairs(variant) if max_rounds is None else max_rounds
    controller = Controller(
        deadline_monotonic=time.monotonic() + budget_sec, max_repairs=limit
    )

    worker(workspace, None)
    _snapshot_outputs(controller, workspace)
    checks = (
        verify_outputs(workspace, ledger, variant)
        if variant is not Variant.A
        else []
    )
    outcome = {
        "variant": variant.value,
        "repairs_used": 0,
        "kept": True,
        "uncertainty": None,
    }

    while True:
        failures = ledger.material_failures()
        if not failures or variant is Variant.A:
            break
        if not controller.can_repair():
            break
        controller.record_repair()
        outcome["repairs_used"] += 1
        before_checks = list(checks)
        report = build_discrepancy_report(failures)
        worker(workspace, repair_prompt(report))
        _snapshot_outputs(controller, workspace)
        after_checks = verify_outputs(workspace, ledger, variant)
        if decide_keep(before_checks, after_checks):
            checks = after_checks
        elif not ledger.material_failures() and outcome["repairs_used"] <= limit:
            # Round resolved every material failure: keep even if the
            # pass-set comparison tripped (e.g. a check name only exists
            # after repair). Snapshot the new best candidate.
            checks = after_checks
            _snapshot_outputs(controller, workspace)
            outcome["kept"] = True
        else:
            controller.rollback()
            _restore_outputs(controller, workspace)
            outcome["kept"] = False
            break
        if ledger.material_failures() != failures:
            continue

    note = uncertainty_text(ledger)
    if note:
        outcome["uncertainty"] = note
        memo = workspace / "out" / "memo.md"
        if memo.exists():
            text = memo.read_text(errors="replace")
            if "UNCERTAIN" not in text:
                memo.write_text(text.rstrip() + "\n\n" + note + "\n")

    (workspace / _LEDGER_NAME).write_text(ledger.to_json())
    outcome["checks"] = [
        {"name": c.name, "status": c.status, "detail": c.detail}
        for c in checks
    ]
    outcome["ledger_path"] = _LEDGER_NAME
    return outcome
