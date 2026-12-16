"""Requirement / evidence / check / candidate records.

Portable JSON-serializable working memory: survives context compaction
because evidence lives here, not only in conversation history.
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field

MATERIAL_SEVERITIES = {"major", "critical"}


@dataclass
class Requirement:
    id: str
    path_or_action: str
    fmt: str = ""
    source: str = ""
    status: str = "open"  # open | satisfied | blocked


@dataclass
class Evidence:
    id: str
    source_file: str
    source_ref: str = ""
    raw_value: str = ""
    raw_unit: str = ""
    normalized_value: float | None = None
    normalized_unit: str = ""
    confidence: float = 0.0
    corroborated_by: list[str] = field(default_factory=list)
    downstream: list[str] = field(default_factory=list)


@dataclass
class CheckResult:
    requirement_id: str = ""
    name: str = ""
    status: str = "unresolved"  # pass | fail | unresolved
    severity: str = "minor"  # minor | major | critical
    detail: str = ""
    affected_files: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)


@dataclass
class Candidate:
    version: int = 0
    files: list[str] = field(default_factory=list)
    satisfied: list[str] = field(default_factory=list)
    open_issues: list[str] = field(default_factory=list)
    safe: bool = True


def _to_dict(obj) -> dict:
    return dataclasses.asdict(obj)


def _from_dict(cls, data: dict):
    fields = {f.name for f in dataclasses.fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in fields})


class Ledger:
    def __init__(self) -> None:
        self.requirements: list[Requirement] = []
        self.evidence: list[Evidence] = []
        self.checks: list[CheckResult] = []
        self.candidates: list[Candidate] = []
        # Not persisted: free-text task instruction used only to derive the
        # deliverable contract in verify (R1). Set by serve/lab drivers.
        self.instruction_text: str = ""

    # --- requirements -------------------------------------------------
    def add_requirement(self, req: Requirement) -> Requirement:
        self.requirements.append(req)
        return req

    def open_requirements(self) -> list[Requirement]:
        return [r for r in self.requirements if r.status == "open"]

    # --- evidence -----------------------------------------------------
    def add_evidence(self, ev: Evidence) -> Evidence:
        self.evidence.append(ev)
        return ev

    def evidence_by_id(self, evidence_id: str) -> Evidence | None:
        for ev in self.evidence:
            if ev.id == evidence_id:
                return ev
        return None

    def counts_from_evidence(self) -> dict[tuple[str, str], int]:
        """Room/type counts extracted from drawing evidence entries.

        Evidence parsed from drawing text uses source_ref formatted as
        '{room}|{device_type}' and carries the count in normalized_value.
        """
        counts: dict[tuple[str, str], int] = {}
        for ev in self.evidence:
            if "|" not in ev.source_ref or ev.normalized_value is None:
                continue
            room, dtype = ev.source_ref.split("|", 1)
            counts[(room, dtype)] = counts.get((room, dtype), 0) + int(
                ev.normalized_value
            )
        return counts

    def prices_from_evidence(self) -> dict[str, float]:
        """Independent unit prices seeded as 'price|<device_type>' evidence."""
        prices: dict[str, float] = {}
        for ev in self.evidence:
            if ev.source_ref.startswith("price|") and ev.normalized_value:
                _, dtype = ev.source_ref.split("|", 1)
                prices.setdefault(dtype, float(ev.normalized_value))
        return prices

    # --- checks -------------------------------------------------------
    def add_check(self, check: CheckResult) -> CheckResult:
        self.checks.append(check)
        return check

    def material_failures(self) -> list[CheckResult]:
        """Latest result per check name only: a repaired check supersedes
        its earlier failure, so progress is visible to the repair loop."""
        return [
            c
            for c in self.latest_checks_by_name().values()
            if c.status == "fail" and c.severity in MATERIAL_SEVERITIES
        ]

    def latest_checks_by_name(self) -> dict[str, CheckResult]:
        latest: dict[str, CheckResult] = {}
        for check in self.checks:
            latest[check.name] = check
        return latest

    # --- serialization --------------------------------------------------
    def to_json(self) -> str:
        return json.dumps(
            {
                "requirements": [_to_dict(r) for r in self.requirements],
                "evidence": [_to_dict(e) for e in self.evidence],
                "checks": [_to_dict(c) for c in self.checks],
                "candidates": [_to_dict(c) for c in self.candidates],
            },
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, payload: str) -> "Ledger":
        data = json.loads(payload)
        led = cls()
        led.requirements = [
            _from_dict(Requirement, d) for d in data.get("requirements", [])
        ]
        led.evidence = [
            _from_dict(Evidence, d) for d in data.get("evidence", [])
        ]
        led.checks = [_from_dict(CheckResult, d) for d in data.get("checks", [])]
        led.candidates = [
            _from_dict(Candidate, d) for d in data.get("candidates", [])
        ]
        return led
