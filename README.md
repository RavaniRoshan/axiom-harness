# AXIOM: plan–verify with deterministic cross-source verification

Forked from the `plan-verify` starter (which builds on `minimal`). The declared
entry model is `google-cloud/gemini-4-neon` (`submission.yaml`). Three roles run
in separate conversations — planner, worker, verifier — as in the starter, plus
an AXIOM stage between the worker and the starter verifier: deliverables are
reopened deterministically, checked against independent evidence seeded from
the task inputs (drawing counts, governing register revision), snapshotted,
and repaired only when material discrepancies are found, with rollback when a
repair regresses. Variant C (the shipped default, in-code because the kit does
not forward `AXIOM_VARIANT` into the serve container) adds cross-source
reconciliation to the starter's internal checks.

## Disclosure: how the committed artifacts were produced

The `artifacts/` in this repo are genuine runner output (`eval/run.py`), but
they were generated locally with the free-tier dev model
`gemini/gemma-4-31b-it` and judge — **not** the declared sponsored model. The
sponsored Vertex path requires billing (the only billing account available is
closed), so zero-spend rules forced the dev substitution. All five measured
artifact tasks scored 0.000 at the dev tier; the entry score is the server's
grade of these same captured deliverables. 24 of 29 tasks are unmeasured and
reported missing (host RAM gates the 8 GB/12 GB tasks); nothing is fabricated.

Local measurements were made possible by host-only shims/patches (Podman
docker shim, Harbor timeout/DNS fixes) that are **not** part of this entry and
do not affect its behavior on the official runner.

## How it works

`agent()` wraps `minimal`'s tool-calling loop (including backoff retries and
context-overflow trimming) as a reusable function that takes a message history,
a tool list, and a step deadline. `solve()` calls it across three stages:

1. The planner (`bash`, `read_file`) explores the project files and writes a
   structured plan covering each required deliverable, its path and format, the
   engineering method, and how to verify the result.
2. The worker (`bash`, `read_file`, `write_file`) takes the task instruction and the planner's plan, produces the deliverables, and writes the summary used as `final_message`.
3. The verifier (`bash`, `read_file`) starts a fresh conversation containing
   only the task instruction, the plan, and the worker's summary (without the
   worker's intermediate reasoning). It inspects the generated deliverables and
   replies either `PASS` or a numbered list of issues. Any issues are fed back
   into the worker's conversation for a fix round (up to two verify-and-fix
   rounds total).

### Time budget allocation

| Step | Wraps up when |
|---|---|
| Planner | 10% of total task time is used (`PLAN_SHARE`) |
| Worker | 25% of total task time remains (`CHECK_SHARE`) |
| Verifier | 12.5% of total task time remains |
| Fix round | 4 minutes remain (`WRAP_UP_SEC`) |

A verification or fix step only starts if at least 2 minutes remain before its
wrap-up deadline (`MIN_STEP_SEC`); otherwise it is skipped so the harness
doesn't start a toolless turn. Each step's final wrap-up call gets up to 4
minutes (`WRAP_UP_SEC`). Like `minimal`, this starter does not call task MCP
servers, so `kit check` prints a warning at the `mcp` stage.

| File | Purpose |
|---|---|
| `serve.py` | Multi-role loop, time budgeting, and role prompts |
| `taskbridge.py` | Serve protocol implementation (shared across Python samples) |
| `requirements.txt` | Pinned `openai` and `websockets` dependencies |
| `submission.yaml` | Model declaration, build command, and server startup command |

## Customizing

You can switch `model_api` in `submission.yaml` to any model in [`docs/models.md`](../../docs/models.md). The code reads `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `MODEL_NAME`, and `MAX_OUTPUT_TOKENS` (default `32000`, configurable under `env:`). Role prompts (`PLANNER`, `WORKER`, `VERIFIER`) and time-share constants live at the top of `serve.py`.
