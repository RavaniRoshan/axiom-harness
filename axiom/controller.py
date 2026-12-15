"""Deadline/budget tracking with best-candidate snapshots and rollback."""

from __future__ import annotations

import time
from collections.abc import Mapping

from axiom.ledger import Candidate

MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024


class Controller:
    def __init__(
        self,
        deadline_monotonic: float | None,
        start_monotonic: float | None = None,
        reserve_frac: float = 0.10,
        reserve_cap_sec: float = 900.0,
        max_repairs: int = 2,
    ) -> None:
        self.deadline = deadline_monotonic
        self.start = start_monotonic if start_monotonic is not None else time.monotonic()
        self.reserve_frac = reserve_frac
        self.reserve_cap_sec = reserve_cap_sec
        self.max_repairs = max_repairs
        self.repairs_used = 0
        self._snapshots: list[tuple[Candidate, dict[str, bytes]]] = []
        self._version = 0
        self._usage = {
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "output_tokens": 0,
            "calls": 0,
        }

    # --- time ---------------------------------------------------------
    def time_left(self) -> float | None:
        if self.deadline is None:
            return None
        return self.deadline - time.monotonic()

    def reserve_sec(self) -> float:
        if self.deadline is None:
            return 0.0
        total = self.deadline - self.start
        return min(self.reserve_frac * total, self.reserve_cap_sec)

    def can_repair(self) -> bool:
        if self.repairs_used >= self.max_repairs:
            return False
        left = self.time_left()
        if left is None:
            return True
        return left > self.reserve_sec()

    def record_repair(self) -> None:
        self.repairs_used += 1

    # --- snapshots ------------------------------------------------------
    def snapshot(
        self,
        files: Mapping[str, bytes],
        satisfied: list[str] | None = None,
        open_issues: list[str] | None = None,
        safe: bool = True,
    ) -> Candidate:
        self._version += 1
        cand = Candidate(
            version=self._version,
            files=sorted(files),
            satisfied=list(satisfied or []),
            open_issues=list(open_issues or []),
            safe=safe,
        )
        stored = {name: bytes(data) for name, data in files.items()}
        self._snapshots.append((cand, stored))
        self._evict()
        return cand

    def current_bytes(self) -> dict[str, bytes]:
        if not self._snapshots:
            return {}
        return dict(self._snapshots[-1][1])

    def best(self) -> Candidate | None:
        for cand, _ in reversed(self._snapshots):
            if cand.safe:
                return cand
        return self._snapshots[-1][0] if self._snapshots else None

    def rollback(self) -> Candidate:
        """Restore the newest safe snapshot; returns it."""
        for i in range(len(self._snapshots) - 1, -1, -1):
            cand, data = self._snapshots[i]
            if cand.safe:
                del self._snapshots[i + 1 :]
                return cand
        if self._snapshots:
            return self._snapshots[-1][0]
        raise RuntimeError("no snapshot to roll back to")

    def _evict(self) -> None:
        total = sum(
            sum(len(b) for b in data.values()) for _, data in self._snapshots
        )
        # drop oldest non-best snapshots until under cap (keep >= 2)
        while total > MAX_SNAPSHOT_BYTES and len(self._snapshots) > 2:
            _, data = self._snapshots.pop(0)
            total -= sum(len(b) for b in data.values())

    # --- usage ----------------------------------------------------------
    def record_usage(
        self,
        input_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        self._usage["input_tokens"] += int(input_tokens)
        self._usage["cache_read_tokens"] += int(cache_read_tokens)
        self._usage["cache_write_tokens"] += int(cache_write_tokens)
        self._usage["output_tokens"] += int(output_tokens)
        self._usage["calls"] += 1

    def usage_summary(self) -> dict:
        return dict(self._usage)
