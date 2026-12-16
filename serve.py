# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Plan-work-verify harness running three specialized agent roles per task.

1. The planner inspects the task's files and writes a plan describing each
   deliverable, its path and format, and how to verify it.
2. The worker executes the task using the plan; its answer becomes the final
   message.
3. The verifier starts with a fresh conversation containing only the task, the
   plan, and the worker's summary. It inspects the deliverables and replies
   `PASS` or lists specific gaps, which are sent back to the worker for up to
   `MAX_FIX_ROUNDS` rounds while sufficient time remains.

The planner and verifier receive only `bash` and `read_file` and are instructed
not to modify any files.
"""

import asyncio
import json
import os
import re
import tempfile
from pathlib import Path

import openai
import taskbridge

from axiom import extractors
from axiom.batch import seed_evidence_from_inputs, uncertainty_text
from axiom.controller import Controller
from axiom.ledger import Ledger
from axiom.repair import build_discrepancy_report, decide_keep, repair_prompt
from axiom.variants import Variant, current_variant, max_repairs
from axiom.verify import verify_outputs

MODEL = os.environ["MODEL_NAME"]
# The model's highest reasoning level: max for Claude, GLM, GPT-6 and
# DeepSeek-V4, high for the others (Gemini refuses max). REASONING_EFFORT
# overrides it.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT = os.environ.get("REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)
# a fix round wraps up this long before the time limit, and a wrap-up call may
# take as long
WRAP_UP_SEC = 240
WRAP_UP = {
    "role": "user",
    "content": "Time is up for this step. Stop and reply with your answer.",
}
RESULT_CHARS = 20_000  # a longer tool result loses its middle
# Seconds between retries once the SDK's own quick retries are exhausted.
RETRY_WAITS = (5, 15, 30, 60, 120)
# How endpoints word a 400 saying the conversation no longer fits the context
# window: Claude, OpenAI and vLLM, Gemini, xAI.
CONTEXT_FULL = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
CUT_KEEP = 1000  # characters a tool result keeps once the context is full
# times in a row an empty or cut-off reply gets a "continue" before the run
# stops
MAX_NUDGES = 3
# lower it for a small context window
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
# Claude caches a prompt prefix only when marked with cache_control. Each call
# marks the system prompt and the latest message (using 2 of Claude's 4 cache
# breakpoints) so each turn reads the prior conversation from cache. Other
# providers cache automatically without markers.
CACHE_MARK = "claude" in MODEL.lower()
# the planner wraps up once it has used this share of the task's time
PLAN_SHARE = 0.1
# the worker wraps up when this share is left, to keep time for checking and
# fixing
CHECK_SHARE = 0.25
# a check or a fix round starts only with this long to work before its own
# wrap-up
MIN_STEP_SEC = 120
MAX_FIX_ROUNDS = 2

# The evaluator sets OPENAI_BASE_URL and OPENAI_API_KEY for every model.
# The SDK handles quick retries; recover() handles longer backoffs. Because
# calls are non-streaming, a max-effort response can take over 15 minutes
# before any bytes arrive, so the timeout matches the egress proxy's 30-minute
# idle limit.
# AXIOM NOTE (pilot finding, Dec 15): non-streaming calls wedged past this
# timeout on half-closed sockets and never retried (measured twice). Model
# calls therefore stream (see _stream_reply): each chunk wait is bounded,
# and a stall aborts the stream into recover(). The 1800s value remains
# only as the SDK's connect/first-byte ceiling.
client = openai.AsyncOpenAI(max_retries=5, timeout=1800)
# Seconds of silence between streamed chunks before aborting the reply.
STREAM_STALL_SEC = 300
# Bound for the FIRST chunk: reasoning models think silently for minutes
# before the first token (kit docs); aborting slow-but-legitimate first
# chunks zeroes tasks (audit A3). Inter-chunk bound stays tight.
STREAM_FIRST_CHUNK_SEC = 900
# Hard cap on one streamed reply, independent of the step deadline.
STREAM_CAP_SEC = 1800

PLANNER = """You plan an engineering task that another engineer will carry out in a Linux container with no internet \
access. Inspect the task's files with your tools (bash starts in {workdir}), but do not create or change any file. \
Then reply with the plan: each deliverable with its exact path and format, what it must contain, the data and method \
to use, and how to check it."""

WORKER = """You are an expert engineer working on a task in a Linux container with no internet access. Your tools \
act inside it, and bash starts in {workdir}. A plan for the task follows it; use it, and correct it where the files \
show it is wrong. Compute with code, not by hand. In your first steps, create skeleton deliverables at their exact \
final paths (in `output/` when the task names one) and fill them in incrementally — start by running any input \
text extraction the task needs (e.g. `pdftotext -layout`, `tesseract`) and saving the text beside the inputs. \
Write each deliverable exactly where and in the format the task asks, then reopen it with a real reader \
(openpyxl/python-docx/zipfile/head, not just `ls`) to check it. When you are done, reply without calling a tool: \
a short summary of each deliverable, where it is, and the key results."""

VERIFIER = """You check an engineer's work on a task in a Linux container. You get the task, the plan, and the \
engineer's summary of what was delivered. Open every deliverable with your tools (bash starts in {workdir}) and check \
it against the task: the path, the format, every part the task asks for, and the key numbers, recomputed. Do not \
create or change any file. If everything holds, reply with the single word PASS and nothing else. Otherwise reply \
with a numbered list of the gaps, each specific enough to fix."""


def tool(name, description, optional=(), **params):
  """Builds an OpenAI function-tool definition dictionary.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    optional: Parameter names that are not required.
    **params: Parameter names mapped to their JSON Schema type strings.

  Returns:
    An OpenAI function-tool specification dictionary.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": {k: {"type": v} for k, v in params.items()},
              "required": [k for k in params if k not in optional],
          },
      },
  }


TOOLS = [
    tool(
        "bash",
        "Run a bash command and return its exit code and output. "
        "timeout_sec optionally extends the limit (max 600 s) for long "
        "solvers/extractions.",
        optional=("timeout_sec",),
        command="string",
        timeout_sec="integer",
    ),
    tool("read_file", "Read a text file.", path="string"),
    tool(
        "write_file",
        "Create or overwrite a file; parent folders are created.",
        path="string",
        content="string",
    ),
]
READ_ONLY = TOOLS[:2]

MCP_CALL_TOOL = tool(
    "mcp_call",
    "Call a tool on a task MCP server. Use server/tool names from the "
    "MCP catalog below; arguments is a JSON object for that tool.",
    server="string",
    tool="string",
    arguments="object",
)


def clip(text):
  """Truncates `text` in the middle if it exceeds `RESULT_CHARS` characters.

  Args:
    text: Tool output string to clip.

  Returns:
    The original string if within `RESULT_CHARS`, or a middle-truncated string.
  """
  if len(text) <= RESULT_CHARS:
    return text
  half = RESULT_CHARS // 2
  return (
      f"{text[:half]}\n[... {len(text) - RESULT_CHARS} characters cut"
      f" ...]\n{text[-half:]}"
  )


def marked(messages):
  """Returns the messages a model call sends.

  For Claude, this is a copy whose system prompt and newest message carry
  `cache_control`. The stored conversation stays as it is, so each turn marks
  its own newest message.

  Args:
    messages: The conversation so far, in OpenAI chat format.

  Returns:
    `messages` itself for other models, or the marked copy for Claude.
  """
  if not CACHE_MARK:
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


async def run_tool(session, fn, mcp_clients=None):
  """Executes a single tool call in the task container and returns its output.

  Rewrites `fn["arguments"]` as canonical JSON (or `"{}"` if invalid) so the
  conversation history remains valid for strict endpoints. Any tool failure is
  returned as an error string for the model.

  Args:
    session: Active `taskbridge.Session` connected to the task container.
    fn: Function-call dictionary containing `name` and `arguments`.

  Returns:
    The clipped tool output or error string to send back to the model.
  """
  name = fn["name"]
  try:
    args = json.loads(fn["arguments"] or "{}")
    if not isinstance(args, dict):
      raise TypeError("not a JSON object")
    fn["arguments"] = json.dumps(args, allow_nan=False)
  except (TypeError, ValueError) as exc:
    fn["arguments"] = "{}"
    return (
        f"error: the arguments are not a JSON object ({exc}); send the call"
        " again"
    )
  try:
    if name == "bash":
      raw_timeout = args.get("timeout_sec")
      try:
        timeout_sec = int(raw_timeout) if raw_timeout is not None else 120
      except (TypeError, ValueError):
        timeout_sec = 120
      timeout_sec = max(1, min(timeout_sec, 600))
      result = await session.exec(args["command"], timeout_sec=timeout_sec)
      return clip(f"exit code {result['exit_code']}\n{result['output']}")
    if name == "read_file":
      return clip(
          (await session.read_file(args["path"])).decode("utf-8", "replace")
      )
    if name == "write_file":
      return (
          f"wrote {await session.write_file(args['path'], args['content'])}"
          f" bytes to {args['path']}"
      )
    if name == "mcp_call":
      return await _mcp_call(session, mcp_clients or {}, fn)
    return f"error: there is no tool named {name}"
  # ValueError: content with an unpaired surrogate
  except (taskbridge.TaskError, KeyError, ValueError) as exc:
    return f"error: {type(exc).__name__}: {exc}"


CONTEXT_SOFT_LIMIT = int(os.environ.get("CONTEXT_SOFT_LIMIT", "140000"))
# The newest messages are never trimmed: the model needs the live turn.
COMPACT_KEEP_RECENT = 6


def _est_tokens(messages) -> int:
  """Rough token estimate (~4 chars/token) for the whole conversation."""
  return sum(len(str(m.get("content") or "")) for m in messages) // 4


async def compact(session, messages, limit: int | None = None) -> bool:
  """Proactively trims the oldest long tool results near the context limit.

  Called between turns; a no-op below the soft limit. The newest
  COMPACT_KEEP_RECENT messages are never touched. Returns whether anything
  changed.
  """
  limit = CONTEXT_SOFT_LIMIT if limit is None else limit
  if _est_tokens(messages) <= limit:
    return False
  tail = len(messages) - COMPACT_KEEP_RECENT
  changed = 0
  for n, m in enumerate(messages[:max(0, tail)]):
    if m.get("role") != "tool":
      continue
    content = str(m.get("content") or "")
    if len(content) <= CUT_KEEP:
      continue
    messages[n]["content"] = (
        content[:CUT_KEEP]
        + "\n[... cut to save context; run the tool again if needed]"
    )
    changed += 1
  if changed:
    await session.log(
        f"context compact: cut {changed} old tool result(s) at ~{_est_tokens(messages)} est. tokens"
    )
  return changed > 0


async def recover(session, messages, exc, waits, until):
  """Handles a failed model call and returns whether to retry.

  On a 400 context-overflow error, shortens the oldest tool results. On a rate
  limit, server error, or connection drop, sleeps for the next interval in
  `RETRY_WAITS` (capped at the step's wrap-up deadline). Errors are logged
  rather than added to the conversation.

  Args:
    session: Active `taskbridge.Session` for the task.
    messages: The conversation, shortened in place when the context is full.
    exc: The `openai.APIError` the call raised.
    waits: Iterator over the remaining intervals in `RETRY_WAITS`.
    until: Seconds before the time limit at which the step wraps up.

  Returns:
    `True` to retry the call, `False` to re-raise.
  """
  status = getattr(exc, "status_code", None)  # None: no HTTP answer
  if status == 400 and CONTEXT_FULL.search(str(exc)):
    return await shorten(session, messages)
  wait = next(waits, None)
  if wait is None or not (
      status is None or status in (408, 409, 429) or status >= 500
  ):
    return False
  left = session.time_left()
  if left is not None and left > until:
    wait = min(wait, left - until)
  await session.log(
      f"model call failed ({str(exc)[:200]}); again in {wait:.0f} s"
  )
  await asyncio.sleep(wait)
  return True


async def shorten(session, messages):
  """Truncates the older half of long tool results to `CUT_KEEP` characters.

  Repeated calls truncate progressively newer results. Claude's thinking blocks
  are kept intact because each block's signature is self-contained and Claude
  rejects tool loops if the latest assistant turn loses its thinking block.

  Args:
    session: Active `taskbridge.Session` for the task.
    messages: The conversation, modified in place.

  Returns:
    Whether any tool result was truncated.
  """
  long = [
      n
      for n, m in enumerate(messages)
      if m["role"] == "tool" and len(m["content"]) > 2 * CUT_KEEP
  ]
  if not long:
    return False
  cut = long[: max(1, len(long) // 2)]
  for n in cut:
    messages[n]["content"] = (
        messages[n]["content"][:CUT_KEEP]
        + "\n[... cut to save context; run the tool again if needed]"
    )
  await session.log(f"context full: cut {len(cut)} old tool results")
  return True


def conversation(system, session, prompt):
  """Creates the initial `[system, user]` message list for a role.

  Args:
    system: System prompt template containing `{workdir}`.
    session: Active `taskbridge.Session` providing `workdir`.
    prompt: Initial user message content.

  Returns:
    A two-element list of OpenAI chat message dictionaries.
  """
  return [
      {"role": "system", "content": system.format(workdir=session.workdir)},
      {"role": "user", "content": prompt},
  ]


class _Reply:
  """Assembled streamed reply with the starter's expected surface."""

  def __init__(self, content, tool_calls, finish_reason):
    self.content = content
    self.tool_calls = tool_calls
    self._finish_reason = finish_reason

  def model_dump(self, exclude_none=True):
    msg = {"role": "assistant", "content": self.content or None}
    if self.tool_calls:
      calls = []
      for c in self.tool_calls:
        entry = {
            "id": c.id,
            "type": "function",
            "function": {
                "name": c.function.name,
                "arguments": c.function.arguments,
            },
        }
        # Gemini refuses a tool loop whose assistant turn drops the signed
        # thought (pilot probe, Dec 15); the non-streaming starter kept it
        # via model_dump on the SDK object, streamed assembly must too.
        extra = getattr(c, "extra_content", None)
        if extra:
          entry["extra_content"] = extra
        calls.append(entry)
      msg["tool_calls"] = calls
    if exclude_none:
      msg = {k: v for k, v in msg.items() if v is not None}
    return msg


async def _close_stream(stream):
  """Best-effort abort of a stalled stream; never raises.

  wait_for cancellation alone does not reliably unblock httpx reads on
  half-closed sockets (measured), so also force-close the underlying
  response/transport when available.
  """
  try:
    closer = getattr(stream, "close", None)
    if closer is not None:
      result = closer()
      if result is not None and hasattr(result, "__await__"):
        await asyncio.wait_for(result, timeout=10)
  except Exception:
    pass
  try:
    response = getattr(stream, "response", None)
    transport = getattr(response, "_transport", None) if response else None
    # httpx2 AsyncResponse exposes the raw stream via `stream` attr chain in
    # some versions; fall back to closing the client connection pool entry.
    raw = getattr(response, "stream", None) if response else None
    for obj in (raw, transport):
      closer = getattr(obj, "close", None) if obj is not None else None
      if closer is not None:
        try:
          result = closer()
          if result is not None and hasattr(result, "__await__"):
            await asyncio.wait_for(result, timeout=5)
        except Exception:
          pass
  except Exception:
    pass


async def _stream_reply(session, messages, tools, *, wrap_up, timeout):
  """Streams one model reply, bounding every chunk wait.

  Returns (reply, usage). Raises asyncio.TimeoutError on stall/cap (the
  caller routes it through recover()); openai.APIError propagates.
  """
  stream = await client.chat.completions.create(
      model=MODEL,
      messages=marked(messages),
      tools=tools,
      tool_choice="none" if wrap_up else "auto",
      reasoning_effort=EFFORT,
      max_completion_tokens=MAX_OUTPUT_TOKENS,
      stream=True,
      stream_options={"include_usage": True},
  )
  cap = STREAM_CAP_SEC if timeout is None else min(timeout, STREAM_CAP_SEC)
  parts: list[str] = []
  calls: dict[int, dict] = {}
  finish = None
  usage = None
  # Per-chunk stall bound: each __anext__ gets STREAM_STALL_SEC, except the
  # first chunk which gets STREAM_FIRST_CHUNK_SEC (silent reasoning). The
  # iterator must be advanced via a persistent task: cancelling a bare
  # __anext__ coroutine does not reliably unblock the underlying read on
  # half-closed sockets (measured), so on stall we cancel the task AND
  # force-close the stream.
  ait = stream.__aiter__()
  pending = None
  first = True
  try:
    async with asyncio.timeout(cap):
      while True:
        if pending is None:
          pending = asyncio.ensure_future(ait.__anext__())
        bound = STREAM_FIRST_CHUNK_SEC if first else STREAM_STALL_SEC
        try:
          chunk = await asyncio.wait_for(
              asyncio.shield(pending), timeout=bound
          )
          pending = None
          first = False
        except StopAsyncIteration:
          pending = None
          break
        except asyncio.TimeoutError:
          pending.cancel()
          await _close_stream(stream)
          raise asyncio.TimeoutError("stream stalled or exceeded cap") from None
        if chunk.usage is not None:
          usage = chunk.usage
        if not chunk.choices:
          continue
        ch = chunk.choices[0]
        if ch.finish_reason:
          finish = ch.finish_reason
        delta = ch.delta
        if delta.content:
          parts.append(delta.content)
        for tc in delta.tool_calls or []:
          # Gemini's streamed deltas carry index=None (measured Dec 15:
          # one delta per call, id + full arguments + thought signature);
          # keying on index alone collapses every call into one slot.
          key = tc.index if tc.index is not None else (tc.id or len(calls))
          slot = calls.setdefault(
              key, {"id": "", "name": "", "arguments": "", "extra": None}
          )
          if tc.id:
            slot["id"] = tc.id
          extra = getattr(tc, "extra_content", None)
          if extra:
            slot["extra"] = extra
          fn = getattr(tc, "function", None)
          if fn is not None:
            if fn.name:
              slot["name"] = fn.name
            if fn.arguments:
              slot["arguments"] += fn.arguments
        # Bound inter-chunk silence: asyncio.timeout caps the whole reply;
        # a per-chunk stall needs the wait_for around __anext__ instead.
  except TimeoutError:
    await _close_stream(stream)
    raise asyncio.TimeoutError("stream stalled or exceeded cap") from None

  class _Fn:
    pass

  class _Call:
    pass

  tool_calls = []
  for idx in sorted(calls):
    slot = calls[idx]
    fn = _Fn()
    fn.name = slot["name"]
    fn.arguments = slot["arguments"] or "{}"
    call = _Call()
    call.id = slot["id"] or f"call_{idx}"
    call.function = fn
    call.extra_content = slot.get("extra")
    tool_calls.append(call)
  content = "".join(parts)
  reply = _Reply(content if content else None, tool_calls, finish)
  return reply, usage


async def agent(session, messages, tools, until, final=False, mcp_clients=None):
  """Runs the tool-calling loop on `messages` until the model answers.

  Prompts the model to wrap up immediately once fewer than `until` seconds
  remain on the task clock. When `final` is `True`, updates
  `session.final_message` with each non-empty response.

  Args:
    session: Active `taskbridge.Session` for the task.
    messages: Mutable conversation history list.
    tools: List of OpenAI tool definitions available to this role.
    until: Remaining task time threshold (in seconds) at which this step wraps
      up.
    final: Whether to record responses in `session.final_message`.

  Returns:
    The final text response produced by this agent step.
  """
  # head: the start of an answer cut off at the output limit
  nudges, head, waits = 0, "", iter(RETRY_WAITS)
  stalls = 0  # consecutive non-wrap-up timeouts; cap prevents infinite retry
  while True:
    left = session.time_left()  # None when the task has no time limit
    wrap_up = left is not None and left < until
    if wrap_up and messages[-1:] != [WRAP_UP]:  # asked once, also on a retry
      messages.append(dict(WRAP_UP))
    # A call still running when the wrap-up starts is stopped. The wrap-up call
    # itself gets at most WRAP_UP_SEC and stops at the time limit; if it takes
    # longer, the step returns head, its answer so far.
    if left is None:
      timeout = None
    elif wrap_up:
      timeout = min(WRAP_UP_SEC, left)
    else:
      timeout = left - until
    try:
      reply, usage = await _stream_reply(
          session,
          messages,
          tools,
          wrap_up=wrap_up,
          timeout=timeout,
      )
    except (asyncio.TimeoutError, openai.APITimeoutError) as exc:
      # A wedged non-streaming read ignores both the SDK timeout and
      # wait_for cancellation (pilot finding). Streaming bounds each chunk
      # wait instead; on timeout, abort the stream and retry via recover().
      if isinstance(exc, openai.APIError) and await recover(
          session, messages, exc, waits, until
      ):
        continue
      if wrap_up:
        return head
      stalls += 1
      if stalls >= 3:
        await session.log(
            "agent: 3 consecutive stalled replies; wrapping up with head"
        )
        return head
      continue
    except openai.APIError as exc:
      if await recover(session, messages, exc, waits, until):
        continue
      raise
    stalls = 0
    waits = iter(RETRY_WAITS)
    if usage is not None:
      details = getattr(usage, "prompt_tokens_details", None)
      await session.usage(
          MODEL,
          usage.prompt_tokens,
          usage.completion_tokens,
          getattr(details, "cached_tokens", 0) or 0,
      )
    message, cut = reply, getattr(reply, "_finish_reason", None) == "length"
    text = head + (message.content or "")
    if final and text:
      session.final_message = text
    # sent back as returned: Gemini refuses a tool call without its thought
    # signature
    turn = message.model_dump(exclude_none=True)
    if wrap_up or not message.tool_calls:
      turn.pop("tool_calls", None)  # calls made at the wrap-up are not run
      if message.content:
        # a fix round, or the request to go on after a cut-off reply, continues
        # from this answer
        messages.append(turn)
      if wrap_up or (message.content and not cut) or nudges == MAX_NUDGES:
        return text
      nudges, head = nudges + 1, text
      messages.append({
          "role": "user",
          "content": (
              "Your reply was cut off; continue where it stopped."
              if cut
              else "Continue, and finish with your answer."
          ),
      })
      continue
    nudges, head = 0, ""
    messages.append(turn)
    for call in turn["tool_calls"]:
      await session.log(
          f"{call['function']['name']} {call['function']['arguments'][:200]}"
      )
      content = await run_tool(session, call["function"], mcp_clients)
      messages.append(
          {"role": "tool", "tool_call_id": call["id"], "content": content}
      )
    if left is not None:
      messages[-1]["content"] += (
          f"\n[{int((session.time_left() - until) // 60)} minutes left for this"
          " step]"
      )
    # R5: keep the conversation under the soft limit proactively rather
    # than waiting for the endpoint's context-full 400.
    await compact(session, messages)


async def _fetch_inputs(session, mirror: Path) -> None:
  """Mirrors the task container's inputs/ into a local temp tree."""
  try:
    listing = await session.exec(
        "find inputs -type f -size -10M 2>/dev/null | head -200"
    )
  except Exception:  # best-effort evidence seeding; never block the run
    return
  if listing.get("exit_code") != 0:
    return
  for rel in (listing.get("output") or "").splitlines():
    rel = rel.strip()
    if not rel or ".." in rel.split("/"):
      continue
    try:
      data = await session.read_file(rel)
    except Exception:
      continue
    dest = mirror / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


async def _verify_and_repair(session, work, summary, plan, task, variant):
  """AXIOM stage (variants B/C/D): reopen deliverables in the task
  container via a mirrored tree, run deterministic checks, snapshot the
  candidate, and spend repair rounds only on material discrepancies.
  Variant D uses the starter's generic verifier instead of cross-source
  checks. Returns the (possibly updated) worker summary."""
  if variant is Variant.A:
    return summary
  total = session.time_left()
  controller = Controller(
      deadline_monotonic=(
          session.deadline if total is not None else None
      ),
      max_repairs=max_repairs(variant),
  )
  ledger = Ledger()
  ledger.instruction_text = task or ""
  with tempfile.TemporaryDirectory(prefix="axiom-verify-") as td:
    mirror = Path(td)
    # best-effort: list deliverables and snapshot their bytes
    try:
      listing = await session.exec(
          "find . -path ./inputs -prune -o -type f -size -10M -print"
          " 2>/dev/null | head -200"
      )
      rels = [
          line.strip()
          for line in (listing.get("output") or "").splitlines()
          if line.strip() and ".." not in line.split("/")
      ]
    except Exception:
      rels = []
    await _fetch_inputs(session, mirror)
    seed_evidence_from_inputs(mirror, ledger)
    snapshot: dict[str, bytes] = {}
    for rel in rels:
      try:
        snapshot[rel] = await session.read_file(rel)
      except Exception:
        continue
    controller.snapshot(snapshot)

    checks = verify_outputs(mirror, ledger, variant, outputs_subdir=".")
    await session.log(
        f"axiom-verify ({variant.value}): "
        + "; ".join(f"{c.name}={c.status}" for c in checks)
    )
    while ledger.material_failures() and controller.can_repair():
      controller.record_repair()
      before = list(checks)
      report = build_discrepancy_report(ledger.material_failures())
      if variant is Variant.D:
        prompt = (
            "A reviewer reopened your deliverables and reported:\n"
            f"{report}\n\nFix these issues, then reply with your updated"
            " summary."
        )
      else:
        prompt = repair_prompt(report)
      work.append({"role": "user", "content": prompt})
      summary = (
          await agent(
              session, work, worker_tools, WRAP_UP_SEC, final=True,
              mcp_clients=getattr(session, "_axiom_mcp_clients", None),
          ) or summary
      )
      # refresh the mirror with repaired files; re-list so files a repair
      # CREATED (e.g. the missing deliverable) are mirrored and re-verified,
      # not just the pre-repair set (R7).
      try:
        relisting = await session.exec(
            "find . -path ./inputs -prune -o -type f -size -10M -print"
            " 2>/dev/null | head -200"
        )
        rels = [
            line.strip()
            for line in (relisting.get("output") or "").splitlines()
            if line.strip() and ".." not in line.split("/")
        ]
      except Exception:
        pass
      for rel in rels:
        try:
          data = await session.read_file(rel)
        except Exception:
          continue
        dest = mirror / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
      after = verify_outputs(mirror, ledger, variant, outputs_subdir=".")
      if decide_keep(before, after):
        checks = after
        snap2: dict[str, bytes] = {}
        for rel in rels:
          try:
            snap2[rel] = await session.read_file(rel)
          except Exception:
            continue
        controller.snapshot(snap2)
      else:
        await session.log("axiom-verify: repair regressed; rolling back")
        keep = controller.current_bytes()
        for rel, blob in keep.items():
          try:
            await session.write_file(rel, blob)
          except Exception:
            pass
        # delete files the regressed repair created but the snapshot lacks
        created = [r for r in rels if r not in keep]
        if created:
          joined = " ".join("\\'" + r.replace("'", "\\'") + "\\'" for r in created)
          try:
            await session.exec(f"rm -f {joined}")
          except Exception:
            pass
        break
    note = uncertainty_text(ledger)
    if note and summary:
      summary = summary.rstrip() + "\n\n" + note
  return summary


MCP_CATALOG_MAX_CHARS = 12000


def _mcp_server_url(server: dict) -> str:
    for key in ("url", "endpoint", "base_url"):
        value = server.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


async def _mcp_catalog(session):
    """Discovers task MCP tools (names + short descriptions), best-effort.

    Returns (clients_by_name, catalog_text). Any failure degrades to
    ({}, "") so the run proceeds bash-only (R3 graceful absence).
    """
    clients: dict[str, taskbridge.MCPClient] = {}
    lines: list[str] = []
    try:
        for server in getattr(session, "mcp_servers", []) or []:
            name = str(server.get("name") or "").strip()
            url = _mcp_server_url(server)
            if not name or not url:
                continue
            client = taskbridge.MCPClient(session, url)
            try:
                # Proper handshake: records negotiated protocol version
                # header the server requires clients to echo (audit A4).
                await client.initialize()
                tools = await client.list_tools()
            except Exception as exc:
                await session.log(f"mcp: server {name} unavailable: {exc}")
                continue
            clients[name] = client
            lines.append(f"\n### MCP server '{name}'")
            for t in tools:
                desc = " ".join(str(t.get("description") or "").split())[:200]
                schema = t.get("inputSchema") or {}
                props = (
                    schema.get("properties")
                    if isinstance(schema, dict)
                    else {}
                )
                params = (
                    ", ".join(sorted(props)[:12])
                    if isinstance(props, dict) and props
                    else ""
                )
                line = f"- {t.get('name')}"
                if desc:
                    line += f": {desc}"
                if params:
                    line += f" [params: {params}]"
                lines.append(line)
    except Exception as exc:  # discovery must never sink the run
        await session.log(f"mcp: catalog skipped after error: {exc}")
        return {}, ""
    text = "\n".join(lines)
    if len(text) > MCP_CATALOG_MAX_CHARS:
        text = text[:MCP_CATALOG_MAX_CHARS] + "\n[... catalog truncated]"
    return clients, text


async def _mcp_call(session, clients, fn) -> str:
    """Routes one generic mcp_call tool invocation; error strings, never raises."""
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except Exception:
        return "error: mcp_call arguments are not a JSON object"
    server_name = str(args.get("server") or "")
    tool_name = str(args.get("tool") or "")
    arguments = args.get("arguments")
    if not isinstance(arguments, dict):
        arguments = {}
    client = clients.get(server_name)
    if client is None or not tool_name:
        return (
            f"error: no MCP server '{server_name}' with tool '{tool_name}'; "
            f"available servers: {sorted(clients)}"
        )
    try:
        result = await client.call_tool(tool_name, arguments)
        return clip(json.dumps(result, default=str))
    except Exception as exc:
        return f"error: MCPError: {exc}"


async def solve(session):
  """Executes the planner, worker, and verifier loop for `session`.

  Args:
    session: Active `taskbridge.Session` for the task.

  Returns:
    The final summary message from the worker.
  """
  total = session.time_left()

  def until(share):
    """Computes the remaining seconds when `share` of total task time is left.

    Args:
      share: Fraction of total task time remaining (`0.0` to `1.0`).

    Returns:
      Remaining seconds threshold, or `0` if the task has no time limit.
    """
    return 0 if total is None else total * share

  def time_for(wrap_up):
    """Checks whether at least `MIN_STEP_SEC` remains before `wrap_up`.

    Args:
      wrap_up: Remaining seconds threshold at which the next step wraps up.

    Returns:
      `True` if there is no deadline or at least `MIN_STEP_SEC` before
      `wrap_up`.
    """
    left = session.time_left()
    return left is None or left - wrap_up >= MIN_STEP_SEC

  task = session.instruction
  # R3: discover MCP servers best-effort; absence falls back to bash-only.
  mcp_clients, mcp_catalog = await _mcp_catalog(session)
  session._axiom_mcp_clients = mcp_clients
  worker_tools = TOOLS + ([MCP_CALL_TOOL] if mcp_clients else [])
  if mcp_catalog:
    await session.log(f"mcp catalog:\n{mcp_catalog[:2000]}")
  plan = await agent(
      session,
      conversation(PLANNER, session, task),
      READ_ONLY,
      until(1 - PLAN_SHARE),
  )
  await session.log(f"plan: {plan[:1000]}")
  work_prompt = f"{task}\n\n## Plan\n{plan}"
  if mcp_catalog:
    work_prompt += (
        "\n\n## MCP tools available via mcp_call(server, tool, arguments)\n"
        + mcp_catalog
    )
  work = conversation(WORKER, session, work_prompt)
  summary = await agent(
      session, work, worker_tools, until(CHECK_SHARE), final=True,
      mcp_clients=mcp_clients,
  )
  variant = current_variant()
  if variant is not Variant.A:
    # AXIOM deterministic verify/repair stage (B/C) or generic-review
    # variant (D); variant A keeps the starter loop exactly as-is.
    try:
      summary = await _verify_and_repair(
          session, work, summary, plan, task, variant
      )
    except Exception as exc:  # verification must never sink a good run
      await session.log(f"axiom-verify skipped after error: {exc}")
  for _ in range(MAX_FIX_ROUNDS):
    if not time_for(until(CHECK_SHARE / 2)):
      break
    review = (
        f"## Task\n{task}\n\n## Plan\n{plan}\n\n## The engineer's"
        f" summary\n{summary}"
    )
    verdict = await agent(
        session,
        conversation(VERIFIER, session, review),
        READ_ONLY,
        until(CHECK_SHARE / 2),
    )
    await session.log(f"verifier: {verdict[:1000]}")
    # PASS alone in any letter case (Markdown emphasis and a full stop aside),
    # or an empty reply, names no gaps
    if verdict.strip("*_. \r\n\t").upper() in ("", "PASS") or not time_for(
        WRAP_UP_SEC
    ):
      break
    work.append({
        "role": "user",
        "content": (
            "A reviewer checked your files and found these"
            f" gaps:\n{verdict}\n\nFix them, then reply with your updated"
            " summary."
        ),
    })
    summary = (
        await agent(
            session, work, worker_tools, WRAP_UP_SEC, final=True,
            mcp_clients=mcp_clients,
        ) or summary
    )
  return summary or session.final_message


if __name__ == "__main__":
  taskbridge.run(solve)
