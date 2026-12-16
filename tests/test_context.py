"""R5 proactive context compaction.

Long 6-hour runs accumulate tool output until the endpoint 400s and the
reactive `shorten()` kicks in. Better: trim the oldest long tool results
once the conversation crosses a conservative soft limit, keeping the
newest messages intact. Must be a no-op below the limit and must never
touch the latest turn.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import serve  # noqa: E402


class _Session:
    def __init__(self):
        self.logs = []

    async def log(self, text):
        self.logs.append(text)


def _messages(n_tool: int, size: int) -> list[dict]:
    msgs = [{"role": "system", "content": "sys"}]
    for i in range(n_tool):
        msgs.append({"role": "assistant", "content": f"turn {i}"})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "x" * size})
    return msgs


def test_noop_below_limit():
    import asyncio

    session = _Session()
    msgs = _messages(3, 100)
    changed = asyncio.run(serve.compact(session, msgs, limit=10_000_000))
    assert changed is False
    assert msgs[-1]["content"] == "x" * 100
    assert not session.logs


def test_trims_oldest_keeps_newest_above_limit():
    import asyncio

    session = _Session()
    msgs = _messages(20, 4000)
    newest_before = msgs[-1]["content"]
    changed = asyncio.run(serve.compact(session, msgs, limit=10_000))
    assert changed is True
    assert session.logs and "compact" in session.logs[0].lower()
    # newest tool result untouched
    assert msgs[-1]["content"] == newest_before
    # at least one old tool result was truncated
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert any(len(m["content"]) <= serve.CUT_KEEP + 120 for m in tool_msgs[:-1])


def test_compaction_respects_recent_window():
    import asyncio

    session = _Session()
    msgs = _messages(20, 4000)
    recent = msgs[-4:]
    before = [m["content"] for m in recent]
    asyncio.run(serve.compact(session, msgs, limit=10_000))
    assert [m["content"] for m in msgs[-4:]] == before
