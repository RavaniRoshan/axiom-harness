"""Stage-2 hardening regressions (audit A3/C4): stall bounds, severities."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import serve  # noqa: E402
from axiom.contract import check_contract  # noqa: E402
from axiom.ledger import Ledger  # noqa: E402
from axiom.variants import Variant  # noqa: E402
from axiom.verify import verify_outputs  # noqa: E402


def test_first_chunk_bound_exceeds_inter_chunk():
    # Reasoning models think silently before the first token; aborting at
    # the inter-chunk bound zeroes slow-but-legitimate replies (audit A3).
    assert serve.STREAM_FIRST_CHUNK_SEC >= 900
    assert serve.STREAM_FIRST_CHUNK_SEC > serve.STREAM_STALL_SEC


def test_ext_only_contract_is_minor_not_major(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    (out / "notes.txt").write_text("input mention only")
    results = check_contract(
        out, {"paths": [], "exts": ["pdf"]}, "out"
    )
    ext_fails = [r for r in results if r.name == "contract-ext-pdf"]
    assert ext_fails and ext_fails[0].severity == "minor"


def test_named_path_contract_remains_major(tmp_path):
    out = tmp_path / "out"
    out.mkdir(parents=True)
    results = check_contract(
        out, {"paths": ["output/memo.docx"], "exts": ["docx"]}, "out"
    )
    path_fails = [r for r in results if r.name == "contract-path"]
    assert path_fails and path_fails[0].severity == "major"


def test_bash_tool_advertises_timeout_and_forwards_capped():
    import asyncio
    import json

    bash_tool = next(t for t in serve.TOOLS if t["function"]["name"] == "bash")
    assert "timeout_sec" in bash_tool["function"]["parameters"]["properties"]

    seen = {}

    class _Session:
        async def exec(self, command, timeout_sec=120):
            seen["timeout"] = timeout_sec
            return {"exit_code": 0, "output": "done"}

    fn = {
        "name": "bash",
        "arguments": json.dumps({"command": "sleep 400", "timeout_sec": 99999}),
    }
    out = asyncio.run(serve.run_tool(_Session(), fn))
    assert "done" in out
    assert seen["timeout"] == 600  # capped, never unbounded


def test_non_bom_workbook_is_unresolved_not_major(tmp_path):
    from openpyxl import Workbook

    out = tmp_path / "out"
    out.mkdir(parents=True)
    wb = Workbook()
    ws = wb.active
    ws.append(["parameter", "value"])
    ws.append(["infiltration", 0.5])
    wb.save(out / "calc.xlsx")
    results = verify_outputs(tmp_path, Ledger(), Variant.C)
    rows = [r for r in results if r.name == "workbook-rows"]
    assert rows and rows[0].status == "unresolved"
