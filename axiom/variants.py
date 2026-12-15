"""A/B/C/D ablation variants behind one config flag (frozen at Task 13)."""

from __future__ import annotations

import os
from enum import Enum


class Variant(Enum):
    A = "A"  # starter loop only (baseline)
    B = "B"  # + ledgers, reopen-and-verify, deterministic checks, 1 repair
    C = "C"  # B + independent cross-source evidence checks (hypothesis)
    D = "D"  # B + generic review call with C's budget (token control)


def current_variant() -> Variant:
    raw = os.environ.get("AXIOM_VARIANT", "B").strip().upper()
    try:
        return Variant(raw)
    except ValueError:
        return Variant.B


def max_repairs(variant: Variant) -> int:
    return 0 if variant is Variant.A else 2
