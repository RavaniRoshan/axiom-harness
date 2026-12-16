"""Deliverable-contract extraction and format checks (hardening R1).

Two tiers, deliberately asymmetric in consequence:
- Tier B (explicit): expectations named verbatim in the task instruction
  (exact output paths, required extensions, submission archives). Missing
  files are `major` failures and trigger the repair loop.
- Tier A (found files): every deliverable actually present is reopened in
  the cheapest format-appropriate way (zip listing, %PDF- header, IFC
  FILE_SCHEMA, python compile, non-empty). Corruption is `minor`:
  logged for the discrepancy report, never sole grounds for a repair.

Nothing here branches on task IDs or fingerprints; expectations come only
from instruction text plus the workspace's own file inventory.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from axiom.ledger import CheckResult

_PATH_RE = re.compile(r"(?:output|submission)/[^\s'\"`<>]+")
_EXT_RE = re.compile(r"\.([a-zA-Z0-9]{2,5})\b")
_ZIP_EXTS = {"zip"}
_DOCX_EXTS = {"docx"}
_XLSX_EXTS = {"xlsx"}


def extract_expectations(instruction: str) -> dict:
    """Pull explicit deliverable expectations out of instruction text."""
    paths = set()
    for m in _PATH_RE.finditer(instruction or ""):
        p = m.group(0).rstrip(".,;:)")
        paths.add(p)
    exts = set()
    low = (instruction or "").lower()
    for ext in ("xlsx", "docx", "pdf", "ifc", "zip", "csv", "py"):
        if f".{ext}" in low:
            exts.add(ext)
    # archive bundles named in prose ("submission.zip", "bundle.zip"...)
    for m in re.finditer(r"[\w./-]+\.zip\b", low):
        paths.add(m.group(0))
    return {"paths": sorted(paths), "exts": sorted(exts)}


def check_contract(
    outputs_dir: Path,
    expectations: dict,
    display_subdir: str = ".",
) -> list[CheckResult]:
    results: list[CheckResult] = []
    out = Path(outputs_dir)
    present: list[Path] = []
    if out.exists():
        present = sorted(
            p for p in out.rglob("*") if p.is_file() and p.stat().st_size >= 0
        )
    by_rel = {}
    for p in present:
        try:
            rel = str(p.relative_to(out))
        except ValueError:
            continue
        by_rel[rel] = p
        by_rel[p.name] = p

    # Tier B: explicitly named paths must exist and be non-empty.
    for want in expectations.get("paths", []):
        target = by_rel.get(want)
        if target is None:
            # suffix match: instruction may name output/x while file sits deeper
            matches = [p for rel, p in by_rel.items() if rel.endswith(want)]
            target = matches[0] if matches else None
        name = Path(want).name
        if target is None:
            results.append(
                CheckResult(
                    name="contract-path",
                    status="fail",
                    severity="major",
                    detail=(
                        f"instruction names deliverable '{want}' but no such "
                        f"file exists under {display_subdir}/"
                    ),
                    affected_files=[want],
                )
            )
        elif target.stat().st_size == 0:
            results.append(
                CheckResult(
                    name="contract-path",
                    status="fail",
                    severity="major",
                    detail=f"deliverable '{want}' exists but is empty",
                    affected_files=[want],
                )
            )

    # Extension level: an instruction merely *mentioning* a format (often
    # an input) must not manufacture a major failure. Minor only; explicit
    # named paths above remain the major tier (audit C4).
    have_exts = {p.suffix.lower().lstrip(".") for p in present}
    for ext in expectations.get("exts", []):
        if ext not in have_exts:
            results.append(
                CheckResult(
                    name=f"contract-ext-{ext}",
                    status="fail",
                    severity="minor",
                    detail=(
                        f"instruction mentions .{ext} but no .{ext} file "
                        f"exists under {display_subdir}/ (not treated as "
                        f"a required deliverable without a named path)"
                    ),
                )
            )

    # Tier A: reopen whatever was delivered, format by format.
    for p in present:
        results.extend(_check_found_file(p, out))
    return results


def _check_found_file(path: Path, root: Path) -> list[CheckResult]:
    suffix = path.suffix.lower().lstrip(".")
    try:
        rel = str(path.relative_to(root))
    except ValueError:
        rel = path.name
    out: list[CheckResult] = []

    def fail(name: str, detail: str) -> None:
        out.append(
            CheckResult(
                name=name,
                status="fail",
                severity="minor",
                detail=detail,
                affected_files=[rel],
            )
        )

    try:
        size = path.stat().st_size
    except OSError as exc:
        fail("found-unreadable", f"cannot stat delivered file: {exc}")
        return out
    if size == 0:
        fail("found-empty", "delivered file is empty (0 bytes)")
        return out
    try:
        if suffix in _ZIP_EXTS or suffix in _DOCX_EXTS or suffix in _XLSX_EXTS:
            with zipfile.ZipFile(path) as zf:
                names = [
                    n for n in zf.namelist() if not n.endswith("/")
                ]
            if not names:
                fail(f"archive-empty-{suffix}", "archive has no file members")
        elif suffix == "pdf":
            with open(path, "rb") as fh:
                if not fh.read(5).startswith(b"%PDF-"):
                    fail("pdf-header", "file does not start with %PDF-")
        elif suffix == "ifc":
            head = path.read_text(errors="replace")[:4096]
            if "FILE_SCHEMA" not in head:
                fail("ifc-schema", "no FILE_SCHEMA in IFC header")
        elif suffix == "py":
            compile(path.read_text(errors="replace"), str(path), "exec")
    except SyntaxError as exc:
        fail("py-compile", f"python file does not compile: {exc}")
    except zipfile.BadZipFile:
        fail(f"archive-corrupt-{suffix}", "file is not a readable zip archive")
    except Exception as exc:  # best-effort reopen; never crash verification
        fail("found-unreadable", f"cannot reopen delivered file: {exc}")
    return out
