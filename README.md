# CTT Lean Engineer

A stdlib-only agent harness for **Physical-Engineering's Last Exam (PLE)**,
the Google/Kaggle $400k harness competition (deadline 2027-01-05 23:59 UTC).

One file, `serve.py` (~1,140 lines, zero third-party dependencies), implements
the PLE serve protocol v1 directly: a minimal RFC 6455 WebSocket server, the
exec/read/write/http request protocol, generic MCP tool access, and an
OpenAI-compatible tool-calling loop against the declared Google-sponsored
model (`google-cloud/claude-opus-5-5`).

## Design

Four phases, each with a hard deadline share of the 6-hour task limit:

| Phase | Share | Tools | Job |
|---|---:|---|---|
| PLAN | 12% | read-only | Deliverable contract, hard-constraint list, evidence ledger (source → governing values), method, verification plan |
| BUILD | 66% | read/write | Skeleton deliverable at the exact required path first, then real engineering content; reproducible calculations, units everywhere |
| VERIFY | reserve | read-only, fresh context | Strict defect list or PASS; no worker reasoning in context |
| FIX | reserve | read/write | Up to two fix rounds, plus a harness-side existence check on every path the summary claims |

Scoring insight baked into the prompts: hard safety/feasibility constraints
gate optimization credit (a broken hard constraint caps an item at 0.4), and
a missing deliverable scores zero. So: hard constraints before cost, skeleton
before polish, verify before claiming.

## CTT tech principles in the loop (2026-12-19)

- **Riemann** — multi-timescale leaky progress state (retention
  0.55/0.85/0.96) over signed tool outcomes; sustained drift nudges the
  agent to change strategy, recovery re-arms. Control signal only.
- **ferrilint** — deterministic audit gate run by the harness in the task
  container: existence, format magic, PDF EOF, ZIP/office structure,
  JSON/CSV parse, placeholder scan, and every contract path from the
  instruction/plan; defects feed FIX, gate re-runs. Plus a static
  read-only guard: PLAN/VERIFY shell mutations are refused, not just
  discouraged in the prompt.
- **UniC** — exact-semantics prompt discipline: dimensional homogeneity,
  sign/axis/datum conventions, explicit unit conversion, boundary cases,
  independent second-method check per governing number.
- **Constantine** — loop closure: identical (call, result) cycles are
  hashed and counted; third nudges, fifth forces phase wrap. Exact
  repeats of recent tool results are deduped out of context.
- **copperlist / the-level** — fixed trigger chain for phase order
  (illegal transitions raise), one shared boundary pool for phase
  outputs (structured, capped packets across boundaries), and
  level execution inside a turn: consecutive read-only calls run
  concurrently, writes are sync barriers, results keep call order.

## Lean / cost discipline

- No dependencies: install is a no-op, bundle is one file, startup is ms.
- Tool output capped at 12k chars (head+tail); older tool results compacted
  out of context past ~700k chars.
- Claude prompt-cache breakpoints on the system prompt and newest user turn.
- MCP catalog summarized (names + one-line descriptions, ~6k chars) behind a
  single generic `mcp_call` tool with on-demand schema lookup, instead of
  injecting hundreds of tool schemas (~500 KB) into context.
- Token usage reported to the evaluator on every model call.
- Retry with backoff on 408/429/5xx; a 400 on `reasoning_effort` strips the
  knob once instead of failing the task.

## Tests (offline, no keys)

```bash
python3 tests/test_units.py   # pure helpers
python3 tests/test_mock.py    # mock model + mock evaluator, end to end
```

The mock test drives the real server over a real WebSocket: scripted model,
protocol exec/write/read executed in a temp dir, deliverable asserted,
usage frames asserted, `done` asserted.

## Running the dev set

See `RUNBOOK.md`. Short version: needs Docker, the gated Hugging Face dev
dataset (`HF_TOKEN`), and a local model proxy billed to your own Google
Cloud project (`kit/model_proxy`). `artifacts/` must be produced by
`eval/run.py` from this exact harness and model — never hand-edited.

## Licence

Apache-2.0 (see `LICENSE`), as required for winning entries. The harness
contains no API keys, no task answers, and no task-specific branching.
