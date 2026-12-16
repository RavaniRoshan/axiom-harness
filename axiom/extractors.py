"""Deterministic, feature-detected extractors.

Workbook extraction is core (formula vs cached value). PDF text is
opportunistic: pypdf is used only when importable, else None. Nothing here
assumes a library exists in the task container.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path

try:
    from openpyxl import load_workbook
except ImportError:  # pragma: no cover - environment dependent
    load_workbook = None  # type: ignore[assignment]

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - environment dependent
    PdfReader = None  # type: ignore[assignment]


class ExtractorUnavailable(RuntimeError):
    pass


@dataclass
class WorkbookRow:
    room: str
    device_type: str
    qty: int
    unit_price: int
    formula_extended: int | None = None
    cached_extended: int | None = None


@dataclass
class WorkbookData:
    rows: list[WorkbookRow]
    formula_total: int | None
    cached_total: int | None


def _int_or_none(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def extract_workbook(path: Path) -> WorkbookData:
    """Read a BOM-style workbook twice: formulas and cached values."""
    if load_workbook is None:
        raise ExtractorUnavailable("openpyxl unavailable")
    wb_f = load_workbook(path)
    ws_f = wb_f.active
    wb_c = load_workbook(path, data_only=True)
    ws_c = wb_c.active
    rows: list[WorkbookRow] = []
    formula_total: int | None = None
    cached_total: int | None = None
    for r in range(2, ws_f.max_row + 1):
        room = ws_f.cell(row=r, column=1).value
        dtype = ws_f.cell(row=r, column=2).value
        qty = ws_f.cell(row=r, column=3).value
        price = ws_f.cell(row=r, column=4).value
        formula_ext = ws_f.cell(row=r, column=5).value
        cached_ext = ws_c.cell(row=r, column=5).value
        if room == "TOTAL":
            cached_total = _int_or_none(cached_ext)
            continue
        if not (isinstance(room, str) and isinstance(dtype, str)):
            continue
        qty_i = _int_or_none(qty)
        price_i = _int_or_none(price)
        if qty_i is None or price_i is None:
            continue
        formula_i = _int_or_none(formula_ext)
        if formula_i is None and qty_i is not None and price_i is not None:
            formula_i = qty_i * price_i
        rows.append(
            WorkbookRow(
                room=room,
                device_type=dtype,
                qty=qty_i,
                unit_price=price_i,
                formula_extended=formula_i,
                cached_extended=_int_or_none(cached_ext),
            )
        )
    if rows:
        formula_total = sum(
            (row.formula_extended or 0) for row in rows
        )
    return WorkbookData(rows=rows, formula_total=formula_total,
                        cached_total=cached_total)


def extract_register_bytes(data: bytes) -> list[dict]:
    text = data.decode("utf-8", "replace")
    reader = csv.DictReader(io.StringIO(text))
    return [dict(row) for row in reader if any(row.values())]


def extract_register(path: Path) -> list[dict]:
    return extract_register_bytes(Path(path).read_bytes())


_PRICE_KEY_COLS = ("device_type", "type", "item", "device", "name")
_PRICE_VAL_COLS = ("unit_price", "price", "rate", "cost", "unit_cost")


def extract_price_table(path: Path) -> dict[str, int]:
    """Parses an independent unit-price table (CSV) into {type: price}.

    Accepts any CSV whose header has one key-like column and one price-like
    column; anything else yields {} (never a guess). Values round to int,
    the workbook's own unit.
    """
    rows = extract_register_bytes(Path(path).read_bytes())
    if not rows:
        return {}
    header = {h.strip().lower() for h in rows[0] if h}
    key_col = next((c for c in _PRICE_KEY_COLS if c in header), None)
    val_col = next((c for c in _PRICE_VAL_COLS if c in header), None)
    if key_col is None or val_col is None:
        return {}
    prices: dict[str, int] = {}
    for row in rows:
        key = str(row.get(key_col, "")).strip()
        try:
            value = float(str(row.get(val_col, "")).strip())
        except ValueError:
            continue
        if key and value > 0:
            prices[key] = round(value)
    return prices


GOVERNING_STATUSES = {"governing", "active", "current", "issued"}


def governing_revisions(register_rows: list[dict]) -> dict[str, set[str]]:
    """Map sheet -> governing revision(s). Ambiguity stays visible."""
    gov: dict[str, set[str]] = {}
    for row in register_rows:
        sheet = str(row.get("sheet", "")).strip()
        revision = str(row.get("revision", "")).strip()
        status = str(row.get("status", "")).strip().lower()
        if sheet and revision and status in GOVERNING_STATUSES:
            gov.setdefault(sheet, set()).add(revision)
    return gov


def governing_revision(register_rows: list[dict]) -> str | None:
    """The single governing revision, or None if missing/ambiguous."""
    revisions = {
        rev for revs in governing_revisions(register_rows).values() for rev in revs
    }
    return revisions.pop() if len(revisions) == 1 else None


def extract_pdf_text_from_bytes(data: bytes) -> str | None:
    if PdfReader is None:
        return None
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        return None


def extract_pdf_text(path: Path) -> str | None:
    return extract_pdf_text_from_bytes(Path(path).read_bytes())


_COUNT_LINE = re.compile(r"^(.+?)\s+(\S+)\s+x\s*(\d+)\s*$", re.MULTILINE)


def parse_drawing_counts(text: str) -> dict[tuple[str, str], int]:
    """Parse '{room} {type} x{qty}' lines from drawing text."""
    counts: dict[tuple[str, str], int] = {}
    for room, dtype, qty in _COUNT_LINE.findall(text):
        room = room.strip()
        if room.lower() in {"legend (reference only)", "legend"}:
            continue
        counts[(room, dtype)] = counts.get((room, dtype), 0) + int(qty)
    return counts


def reconcile(
    data: WorkbookData, evidence_counts: dict[tuple[str, str], int]
) -> list[dict]:
    """Independent checks: workbook rows vs drawing/register evidence.

    Returns issue dicts with keys kind/detail/expected/actual.
    """
    issues: list[dict] = []
    wb_counts: dict[tuple[str, str], int] = {}
    for row in data.rows:
        key = (row.room, row.device_type)
        wb_counts[key] = wb_counts.get(key, 0) + row.qty
    for key in sorted(set(wb_counts) | set(evidence_counts)):
        actual = wb_counts.get(key, 0)
        expected = evidence_counts.get(key, 0)
        if actual != expected:
            issues.append(
                {
                    "kind": "count-mismatch",
                    "detail": f"{key[0]} {key[1]}: workbook {actual} vs evidence {expected}",
                    "expected": expected,
                    "actual": actual,
                    "key": key,
                }
            )
    if (
        data.cached_total is not None
        and data.formula_total is not None
        and data.cached_total != data.formula_total
    ):
        issues.append(
            {
                "kind": "stale-cache",
                "detail": (
                    f"cached total {data.cached_total} != formula total "
                    f"{data.formula_total}"
                ),
                "expected": data.formula_total,
                "actual": data.cached_total,
            }
        )
    return issues
