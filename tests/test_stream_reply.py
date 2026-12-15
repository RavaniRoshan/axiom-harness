"""Streamed tool-call assembly against measured Gemini chunk shapes.

Dec 15 pilot probe (gemma-4-31b-it, streamed): tool-call deltas arrive
with index=None, carrying id, full arguments and the thought signature in
extra_content.google. Assembly must not collapse calls or drop signatures.
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import serve  # noqa: E402


def _tc(index, call_id, name, arguments, signature=None):
    tc = SimpleNamespace(
        index=index,
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )
    tc.extra_content = (
        {"google": {"thought_signature": signature}} if signature else None
    )
    return tc


def _chunk(tool_calls=None, content="", finish=None, usage=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=finish,
                delta=SimpleNamespace(content=content, tool_calls=tool_calls),
            )
        ]
        if finish is not None or content or tool_calls
        else [],
        usage=usage,
    )


class _FakeCompletions:
    def __init__(self, chunks):
        self._chunks = chunks

    async def create(self, **kwargs):
        chunks = self._chunks

        async def _gen():
            for chunk in chunks:
                yield chunk

        return _gen()


def _run(chunks):
    serve.client = SimpleNamespace(
        chat=SimpleNamespace(completions=_FakeCompletions(chunks))
    )
    return asyncio.run(
        serve._stream_reply(None, [], [], wrap_up=False, timeout=60)
    )


def test_gemini_index_none_calls_keep_separate_and_signed():
    chunks = [
        _chunk(content="<thought>reasoning</thought>"),
        _chunk(
            tool_calls=[
                _tc(None, "call_a", "bash", '{"command": "ls"}', "sig-a")
            ]
        ),
        _chunk(
            tool_calls=[
                _tc(None, "call_b", "read_file", '{"path": "x"}', "sig-b")
            ]
        ),
        _chunk(finish="tool_calls"),
    ]
    reply, _ = _run(chunks)
    dumped = reply.model_dump(exclude_none=True)
    calls = dumped["tool_calls"]
    assert [c["id"] for c in calls] == ["call_a", "call_b"]
    assert calls[0]["function"]["name"] == "bash"
    assert calls[1]["function"]["name"] == "read_file"
    assert calls[0]["extra_content"]["google"]["thought_signature"] == "sig-a"
    assert calls[1]["extra_content"]["google"]["thought_signature"] == "sig-b"
    assert "<thought>" in dumped["content"]


def test_indexed_calls_still_assemble_by_index():
    chunks = [
        _chunk(tool_calls=[_tc(0, "c0", "bash", '{"command": "ec')]),
        _chunk(tool_calls=[_tc(0, None, None, 'ho hi"}')]),
        _chunk(tool_calls=[_tc(1, "c1", "read_file", '{"path": "y"}')]),
        _chunk(finish="tool_calls"),
    ]
    reply, _ = _run(chunks)
    calls = reply.model_dump(exclude_none=True)["tool_calls"]
    assert len(calls) == 2
    assert calls[0]["function"]["arguments"] == '{"command": "echo hi"}'
    assert calls[1]["function"]["name"] == "read_file"
    assert "extra_content" not in calls[0]
