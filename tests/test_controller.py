import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom.controller import Controller


def test_failed_repair_rolls_back():
    c = Controller(deadline_monotonic=time.monotonic() + 3600)
    c.snapshot({"bom.xlsx": b"good"})
    c.snapshot({"bom.xlsx": b"broken"}, safe=False)
    restored = c.rollback()
    assert restored.files == ["bom.xlsx"]
    assert c.current_bytes()["bom.xlsx"] == b"good"


def test_rollback_to_latest_safe():
    c = Controller(deadline_monotonic=time.monotonic() + 3600)
    c.snapshot({"a.txt": b"1"})
    c.snapshot({"a.txt": b"2"})
    cand = c.rollback()
    assert cand.version == 2
    assert c.current_bytes()["a.txt"] == b"2"


def test_no_repair_inside_reserve():
    # 60s budget, 50% reserve = 30s; with 29s left we are inside the reserve
    c = Controller(
        deadline_monotonic=time.monotonic() + 29,
        start_monotonic=time.monotonic() - 31,
        reserve_frac=0.5,
    )
    assert c.can_repair() is False
    # ...but at the start (60s left) repair is still allowed
    c2 = Controller(deadline_monotonic=time.monotonic() + 60, reserve_frac=0.5)
    assert c2.can_repair() is True


def test_repair_budget_exhausted():
    c = Controller(deadline_monotonic=time.monotonic() + 3600, max_repairs=1)
    assert c.can_repair() is True
    c.record_repair()
    assert c.can_repair() is False


def test_usage_accumulates():
    c = Controller(deadline_monotonic=None)
    c.record_usage(input_tokens=100, cache_read_tokens=20, output_tokens=5)
    c.record_usage(input_tokens=50, output_tokens=7)
    s = c.usage_summary()
    assert s["input_tokens"] == 150
    assert s["cache_read_tokens"] == 20
    assert s["output_tokens"] == 12
    assert s["calls"] == 2
