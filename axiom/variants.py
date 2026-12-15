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
    # Default C (ship variant, 2026-12-15 ablation): AXIOM_VARIANT does not
    # reach the serve container through the kit env path, so the in-code
    # default is what a frozen run actually executes.
    raw = os.environ.get("AXIOM_VARIANT", "C").strip().upper()
    try:
        return Variant(raw)
    except ValueError:
        return Variant.C


def max_repairs(variant: Variant) -> int:
    return 0 if variant is Variant.A else 2
