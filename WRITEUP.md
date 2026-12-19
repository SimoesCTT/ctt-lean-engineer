# CTT Lean Engineer — a stdlib-only harness that attacks the zeros

## Summary

CTT Lean Engineer is a single-file, zero-dependency Python harness for
Physical-Engineering's Last Exam, paired with the Google-sponsored
`google-cloud/claude-opus-5-5`. It implements the PLE serve protocol v1
directly (RFC 6455 WebSocket, exec/read/write/http, generic MCP access) and
runs a four-phase loop — PLAN, BUILD, VERIFY, FIX — with hard deadline
shares, an evidence ledger, skeleton-first deliverables, and a fresh-context
verifier. The design targets the two cheapest points in the scoring rules:
missing deliverables (zero) and broken hard constraints (item capped at 0.4).

## Why this shape

The organizer's Pi+Opus template dev run (public `artifacts/manifest.json`)
scores a mean of 0.491 over the 29 dev tasks, with 4 tasks at exactly zero.
A general coding agent is strong at engineering content and weak at the
boring failure modes: no file at the graded path, wrong format, unfinished
at the deadline. Our harness is built backwards from those failures.

**Deliverable contract first.** The read-only PLAN phase must produce, before
any writing: each deliverable's exact path and format, the hard-constraint
list, an evidence ledger tracing every governing input to its source file
with units, the calculation method, and how each result will be verified.
The BUILD phase then writes a complete skeleton at the exact required paths
before filling in content, so an interrupted run still grades something.

**Hard constraints before cost.** PLE's design scoring gates optimization
credit behind every hard safety/feasibility constraint. The system prompt
states this explicitly and orders the work accordingly: feasibility with
margin shown, then cost optimization, never the reverse.

**Fresh-context verification.** VERIFY starts a new conversation containing
only the instruction, the plan, and the worker's summary — not the worker's
reasoning — with read-only tools and a strict brief: PASS, or numbered
defects with file references. Defects feed up to two FIX rounds. Read-only
is enforced by the harness, not just requested in the prompt: a static
guard refuses obvious shell mutations (redirection, `rm`/`mv`/`cp`,
`sed -i`, …) during PLAN and VERIFY.

**Deterministic audit gate.** After verification, the harness itself —
not the model — audits every path the instruction requires and the
summary claims — and every contract path named in the instruction or
plan, even if the summary forgets it — inside the task container:
existence, non-empty, format magic bytes, PDF end-of-file marker,
ZIP integrity and office structure (`xl/workbook.xml` and friends),
JSON/CSV parseability, binary content in text formats, and a
placeholder scan (TODO/TBD/lorem/…) on claimed deliverables. This is the ferrilint pattern from our own tooling:
cheap static checks, structured findings, no model judgement involved.
Defects feed a FIX round and the gate re-runs; warnings are logged only.

**Progress state and loop closure.** Two control mechanisms from our
other systems guard the agent loop itself. A Riemann-inspired
multi-timescale progress state — three leaky integrators with spread
retention rates (0.55/0.85/0.96), in the spirit of the gamma-distributed
leaks in our Riemann-CTT Reservoir — integrates signed tool outcomes
(writes and successful checks positive; errors and exact repeats
negative). Sustained drift, not one bad step, crosses the threshold and
injects a corrective nudge; recovery re-arms it. Separately,
Constantine-style loop closure hashes each (tool call, result) pair:
the third identical cycle nudges, the fifth forces the phase to wrap
instead of burning its step budget repeating itself. Neither mechanism
does engineering; both stop the harness wasting the clock.

**Copper/level scheduling.** From our copperlist and the-level systems:
the phase order is a fixed trigger chain (PLAN → BUILD → VERIFY/FIX →
AUDIT → DONE) enforced by the harness — an illegal transition raises
instead of silently running phases out of order. Phase outputs live
once in a shared boundary pool, content-addressed, and cross into the
next phase only as a structured, character-capped packet, so no phase
re-pays tokens re-reading full prior transcripts. Inside a turn,
consecutive read-only tool calls form one level and run concurrently;
any write is a sync barrier executed alone and in order, and results
return in original call order, so the transcript stays deterministic.

**Exact semantics.** The core prompt carries our UniC discipline:
dimensional homogeneity, explicit sign/axis/datum conventions, unit
conversions never silent, boundary-case probes (zero, negative, empty,
extreme), and an independent second-method check for every governing
number, reconciled before reporting.

## Lean engineering (the Pareto lever)

Stage 2 ranks on a performance–cost Pareto frontier, so token discipline is
a feature, not housekeeping:

- **Zero dependencies.** `serve.py` is ~1,140 lines of standard library. No
  install step, no package downloads, millisecond startup inside the
  2 CPU / 4 GB serve container.
- **Bounded context.** Tool output is capped at 12k characters (head+tail);
  exact repeats of recent tool results are deduped to a reference, and
  older results are compacted out past ~700k characters of history.
  Phase-boundary packets from the shared pool are capped likewise.
- **MCP without the catalog dump.** Task MCP servers can expose hundreds of
  tools (~500 KB of schemas). We summarize the catalog to names plus
  one-line descriptions (~6k chars) behind one generic `mcp_call` tool, with
  on-demand schema lookup.
- **Cache-aware.** Claude prompt-cache breakpoints mark the system prompt
  and newest user turn, so each turn does not re-process the full history.
- **Failure-tolerant.** Backoff retries on 408/429/5xx, a one-time
  `reasoning_effort` strip on HTTP 400, deadline-forced wrap-up turns, and a
  best-summary `done` on cancellation — deliverables already written still
  grade.
- **Usage reported** to the evaluator on every model call.

## Validation so far

Offline, with no keys: unit tests for the pure helpers — including the
progress state's nudge/re-arm behaviour, the read-only mutation guard,
verdict parsing, trigger-chain ordering, boundary-pool capping,
context dedupe, level-parallel read execution with write barriers,
the audit gate against real files (missing, bad-magic, placeholder,
truncated-PDF, and fake-office deliverables are caught; clean and
structurally real ones pass), and loop-closure wrapping a repeating
agent in a handful of calls instead of its full step budget — and an end-to-end mock test that drives the real
server over a real WebSocket against a scripted model and a mock
evaluator executing protocol requests in a temp directory. It asserts
the deliverable is written, usage frames are reported, and `done`
carries the summary. These prove plumbing and control behaviour, not
engineering quality. Dev-set artifacts will be produced with the
official `eval/run.py` from this exact harness and declared model, per the
fair-play rules; no dev score is claimed until that run exists.

## Limitations

Single-model, single-threaded reasoning per phase; no parallel exploration.
The verifier is the same model family as the worker, so correlated blind
spots remain. MCP support is generic rather than app-specific. These are
deliberate trades for cost, robustness, and auditability: every behaviour
above is visible in one file a reviewer can read in one sitting.

## Licence

Apache-2.0. No API keys, no hard-coded answers, no task-specific branching.
