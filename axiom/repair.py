"""Discrepancy reports and keep/rollback decisions for one repair round."""

from __future__ import annotations

from axiom.ledger import Candidate, CheckResult

MAX_REPORT_CHARS = 2000


def _count_material(checks: list[CheckResult]) -> int:
    return sum(
        1
        for c in checks
        if c.status == "fail" and c.severity in {"major", "critical"}
    )


def build_discrepancy_report(failures: list[CheckResult]) -> str:
    lines = [
        "Independent verification reopened your deliverables and found "
        "material discrepancies. Fix ONLY these items, then re-check:"
    ]
    for check in failures:
        files = ", ".join(check.affected_files) or "(deliverables)"
        lines.append(f"- [{check.name}] in {files}: {check.detail}")
    report = "\n".join(lines)
    return report[:MAX_REPORT_CHARS]


def repair_prompt(report: str) -> str:
    return (
        f"{report}\n\n"
        "Repair the affected deliverables in place. Recompute from the "
        "source evidence (drawings/register), not from the faulty totals. "
        "When done, reply with your updated summary."
    )


def decide_keep(
    before_checks: list[CheckResult], after_checks: list[CheckResult]
) -> bool:
    """Keep the repaired candidate only if material failures strictly drop
    and no previously-passing check regressed."""
    before_names = {c.name for c in before_checks if c.status == "pass"}
    after_names = {c.name for c in after_checks if c.status == "pass"}
    if before_names - after_names:
        return False
    return _count_material(after_checks) < _count_material(before_checks)
