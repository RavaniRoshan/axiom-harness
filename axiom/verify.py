"""Reopen delivered files and run independent checks.

Variant semantics:
- A: no AXIOM verification (starter behavior).
- B: internal consistency (formula vs cached totals, row arithmetic,
  required files present, memo-vs-workbook agreement).
- C: B + cross-source reconciliation against drawing/register evidence.
- D: B's file checks only; the *generic review* half lives in serve.py.
"""

from __future__ import annotations

import re
from pathlib import Path

from axiom import contract, extractors
from axiom.ledger import CheckResult, Ledger
from axiom.variants import Variant

_NUMBER = re.compile(r"-?\d[\d,]*")


def _expects_workbook(ledger: Ledger) -> bool:
    """True when seeded evidence implies a workbook deliverable.

    Drawing-count or register evidence only exists when the task inputs
    carry the takeoff chain a BOM workbook summarizes; tasks delivering
    other formats (e.g. an IFC model) seed neither, so demanding an .xlsx
    there manufactures a false discrepancy (pilot 3, Dec 15).
    """
    if ledger.counts_from_evidence():
        return True
    return any(
        ev.id == "register:governing" for ev in ledger.evidence
    )


def _results_from_reconcile(issues: list[dict], workbook_name: str) -> list[CheckResult]:
    out: list[CheckResult] = []
    for issue in issues:
        kind = issue["kind"]
        name = "stale-cache" if kind == "stale-cache" else "totals-reconciliation"
        out.append(
            CheckResult(
                name=name,
                status="fail",
                severity="major",
                detail=issue["detail"],
                affected_files=[workbook_name],
            )
        )
    return out


def _check_workbook(
    path: Path, ledger: Ledger, variant: Variant, display_name: str
) -> list[CheckResult]:
    results: list[CheckResult] = []
    try:
        data = extractors.extract_workbook(path)
    except Exception as exc:
        return [
            CheckResult(
                name="workbook-readable",
                status="fail",
                severity="major",
                detail=f"cannot reopen workbook: {exc}",
                affected_files=[display_name],
            )
        ]
    if not data.rows:
        # A workbook that doesn't match the BOM shape (room/type/qty/price)
        # is not evidence of a bad deliverable — other task types use other
        # layouts. Unresolved/minor: logged, never triggers repair (audit C4).
        return [
            CheckResult(
                name="workbook-rows",
                status="unresolved",
                severity="minor",
                detail="workbook does not match BOM shape (no rows parsed)",
                affected_files=[display_name],
            )
        ]
    for row in data.rows:
        expected = row.qty * row.unit_price
        if row.formula_extended is not None and row.formula_extended != expected:
            results.append(
                CheckResult(
                    name="row-arithmetic",
                    status="fail",
                    severity="major",
                    detail=(
                        f"{row.room} {row.device_type}: formula extended "
                        f"{row.formula_extended} != qty*price {expected}"
                    ),
                    affected_files=[display_name],
                )
            )
    if data.cached_total is None:
        results.append(
            CheckResult(
                name="stale-cache",
                status="unresolved",
                severity="minor",
                detail="workbook has no cached total (no stale value to trust)",
                affected_files=[display_name],
            )
        )
    elif data.formula_total is not None and data.cached_total != data.formula_total:
        results.append(
            CheckResult(
                name="stale-cache",
                status="fail",
                severity="major",
                detail=(
                    f"cached total {data.cached_total} != formula total "
                    f"{data.formula_total}"
                ),
                affected_files=[display_name],
            )
        )
    if variant is Variant.C:
        evidence_counts = ledger.counts_from_evidence()
        if evidence_counts:
            issues = extractors.reconcile(data, evidence_counts)
            results.extend(_results_from_reconcile(issues, display_name))
        # Unit prices are invisible to internal checks (formula and cache
        # agree on the same wrong number); only an independent price table
        # can contradict them (lab price-change class).
        prices = ledger.prices_from_evidence()
        for row in data.rows:
            expected = prices.get(row.device_type)
            if expected is not None and float(row.unit_price) != expected:
                results.append(
                    CheckResult(
                        name="price-mismatch",
                        status="fail",
                        severity="major",
                        detail=(
                            f"{row.room} {row.device_type}: workbook unit "
                            f"price {row.unit_price} != independent source "
                            f"{expected:g}"
                        ),
                        affected_files=[display_name],
                    )
                )
    return results


def _check_package(outputs_dir: Path, ledger: Ledger) -> list[CheckResult]:
    results: list[CheckResult] = []
    zips = sorted(outputs_dir.rglob("*.zip"))
    for zpath in zips:
        import zipfile

        try:
            with zipfile.ZipFile(zpath) as zf:
                names = zf.namelist()
        except Exception as exc:
            results.append(
                CheckResult(
                    name="package-members",
                    status="fail",
                    severity="major",
                    detail=f"archive unreadable: {exc}",
                    affected_files=[zpath.name],
                )
            )
            continue
        bad = [
            n
            for n in names
            if n.startswith("/") or ".." in n.split("/") or n.endswith("/")
        ]
        if bad:
            results.append(
                CheckResult(
                    name="package-members",
                    status="fail",
                    severity="major",
                    detail=f"unsafe/empty members: {bad[:5]}",
                    affected_files=[zpath.name],
                )
            )
        # Workbook-in-archive is only expected on workbook-chain tasks;
        # demanding it elsewhere is the pilot-3 false-positive class (R1).
        if not any(n.lower().endswith(".xlsx") for n in names) and _expects_workbook(
            ledger
        ):
            results.append(
                CheckResult(
                    name="package-members",
                    status="fail",
                    severity="major",
                    detail="archive contains no workbook",
                    affected_files=[zpath.name],
                )
            )
    return results


def verify_outputs(
    workspace: Path,
    ledger: Ledger,
    variant: Variant,
    outputs_subdir: str = "out",
) -> list[CheckResult]:
    """Run all applicable checks; appends to ledger and returns new results."""
    ws = Path(workspace)
    out_dir = ws / outputs_subdir
    results: list[CheckResult] = []

    workbooks = sorted(out_dir.rglob("*.xlsx")) if out_dir.exists() else []
    workbook = next((p for p in workbooks if p.name == "bom.xlsx"), None)
    if workbook is None and workbooks:
        workbook = workbooks[0]
    data_by_path: dict[Path, extractors.WorkbookData] = {}
    if workbook is not None:
        results.extend(
            _check_workbook(workbook, ledger, variant, workbook.name)
        )
        try:
            data_by_path[workbook] = extractors.extract_workbook(workbook)
        except Exception:
            pass
    elif _expects_workbook(ledger):
        results.append(
            CheckResult(
                name="workbook-present",
                status="fail",
                severity="major",
                detail=f"no .xlsx deliverable under {outputs_subdir}/",
            )
        )

    results.extend(_check_package(out_dir, ledger))

    # R1: instruction-derived deliverable contract (Tier B explicit paths
    # are major; Tier A reopen-whatever-exists checks are minor).
    expectations = contract.extract_expectations(
        getattr(ledger, "instruction_text", "") or ""
    )
    if expectations["paths"] or expectations["exts"]:
        results.extend(
            contract.check_contract(out_dir, expectations, outputs_subdir)
        )
    else:
        # No explicit contract: still reopen found files (Tier A only).
        if out_dir.exists():
            for p in sorted(out_dir.rglob("*")):
                if p.is_file():
                    results.extend(contract._check_found_file(p, out_dir))

    # memo figure agreement (only when both exist)
    memos = sorted(out_dir.rglob("*.md")) if out_dir.exists() else []
    if memos and workbook is not None and workbook in data_by_path:
        data = data_by_path[workbook]
        memo_text = memos[0].read_text(errors="replace")
        numbers = [
            int(m.group(0).replace(",", "")) for m in _NUMBER.finditer(memo_text)
        ]
        if data.formula_total is not None and numbers:
            if data.formula_total not in numbers:
                results.append(
                    CheckResult(
                        name="memo-agreement",
                        status="fail",
                        severity="major",
                        detail=(
                            f"memo figures {numbers[:5]} do not include "
                            f"workbook formula total {data.formula_total}"
                        ),
                        affected_files=[memos[0].name, workbook.name],
                    )
                )
            else:
                results.append(
                    CheckResult(
                        name="memo-agreement",
                        status="pass",
                        severity="minor",
                        detail="memo cites the workbook formula total",
                        affected_files=[memos[0].name],
                    )
                )

    for check in results:
        ledger.add_check(check)
    return results
