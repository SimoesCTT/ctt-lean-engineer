#!/usr/bin/env python3
"""Unit checks for pure helpers in serve.py (no network)."""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "serve", os.path.join(ROOT, "serve.py"))
serve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve)

assert serve.truncate("x" * 100, 50).count("truncated") == 1
assert serve.truncate("short") == "short"
assert serve.claimed_paths("Wrote /app/out/report.md and /app/a/b.xlsx.") == \
    ["/app/a/b.xlsx", "/app/out/report.md"]
msgs = [{"role": "system", "content": "s"}] + [
    {"role": "tool", "tool_call_id": str(i), "content": "y" * 5000}
    for i in range(30)]
compacted = serve.compact(msgs, cap_chars=20000)
assert sum(len(m["content"]) for m in compacted) < \
    sum(len(m["content"]) for m in msgs)
# Cache marking only touches system + last user turn for Claude.
serve.MODEL = "claude-opus-5-5"
marked = serve._marked([{"role": "system", "content": "s"},
                        {"role": "user", "content": "u"},
                        {"role": "tool", "tool_call_id": "1", "content": "t"}])
assert isinstance(marked[0]["content"], list)
assert isinstance(marked[1]["content"], list)
assert marked[2]["content"] == "t"
# --- Riemann progress state: sustained failure nudges, mixed does not,
# recovery re-arms.
p = serve.ProgressState()
assert not any(p.observe(v) for v in [-1.0, 0.6] * 8)      # mixed
p = serve.ProgressState()
assert any(p.observe(-1.5) for _ in range(6))               # sustained
assert not p.observe(-1.5)                                  # once only
for _ in range(6):
    p.observe(1.5)                                          # recover
assert any(p.observe(-1.5) for _ in range(8))               # re-armed
assert serve.event_value("write_file", "wrote 9 bytes to /app/x") > 0
assert serve.event_value("bash", "exit_code=1\nerr") < 0
assert serve.event_value("bash", "exit_code=0\nok", repeated=True) < -1

# --- ferrilint read-only guard: mutations blocked, inspection legal.
assert serve.bash_mutation("rm -rf /app/out")
assert serve.bash_mutation("echo x > /app/report.md")
assert serve.bash_mutation("sed -i s/a/b/ f.txt")
assert not serve.bash_mutation("ls -la /app 2>/dev/null")
assert not serve.bash_mutation("grep -rn 'a >= b' /app/src")
assert not serve.bash_mutation("cat /app/a.txt; wc -l /app/b.csv")

# --- Verdict parsing.
assert serve.verdict_passed("PASS")
assert serve.verdict_passed("**PASS** — all constraints hold")
assert not serve.verdict_passed("FAIL: 1. missing file")
assert not serve.verdict_passed("1. Defect: wrong units")

# --- ferrilint audit gate against real files via a fake session.
import json as _json
import subprocess
import tempfile


class FakeSession:
    def exec(self, command, timeout_sec=120):
        r = subprocess.run(["bash", "-c", command],
                           capture_output=True, text=True, timeout=30)
        return {"output": r.stdout + r.stderr, "exit_code": r.returncode}


with tempfile.TemporaryDirectory() as td:
    good = os.path.join(td, "report.md")
    open(good, "w").write("# Beam check\nDemand 42 kN < capacity 61 kN.\n"
                          "Utilisation 0.69, margin shown. PASS.\n")
    bad_pdf = os.path.join(td, "report.pdf")
    open(bad_pdf, "w").write("not a pdf at all, just text pretending....")
    todo = os.path.join(td, "memo.txt")
    open(todo, "w").write("TODO: fill in the governing load case later.\n")
    missing = os.path.join(td, "gone.xlsx")
    defects, out = serve.audit_deliverables(
        FakeSession(), [missing], [good, bad_pdf, todo])
    joined = "\n".join(defects)
    assert "missing-or-empty" in joined, out
    assert "bad-magic" in joined, out
    assert "placeholder" in joined, out
    assert good not in joined, out
    defects, out = serve.audit_deliverables(FakeSession(), [], [good])
    assert defects == [], out

# --- Constantine loop-closure inside agent(): identical call/result
# cycles nudge, then force wrap instead of burning the step budget.
import threading


class FakeAgentSession:
    cancelled = threading.Event()

    def time_left(self):
        return 3600.0

    def log(self, text):
        pass


class FakeMCP:
    servers = {}


_calls = {"n": 0}


def fake_model(session, messages, tools, effort):
    _calls["n"] += 1
    if not tools:                      # wrap turn: no tools offered
        return {"role": "assistant", "content": "wrapped summary"}
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": "c%d" % _calls["n"], "type": "function",
        "function": {"name": "bash",
                     "arguments": '{"command": "make it work"}'}}]}


serve.model_call = fake_model
serve.run_tool = lambda s, m, n, a, writable=True: "exit_code=1\nsame error"
text, msgs = serve.agent(FakeAgentSession(), FakeMCP(), "sys", "task",
                         writable=True, deadline=1e18, max_steps=90,
                         effort="high")
assert text == "wrapped summary", text
assert _calls["n"] <= 7, _calls          # 5 cycles + wrap, not 90 steps
assert any("progress check" in str(m.get("content"))
           for m in msgs), "drift nudge missing"

# --- Copper trigger chain: fixed order, illegal transitions raise.
chain = serve.TriggerChain()
for level in ("plan", "build", "verify", "fix", "verify", "audit",
              "fix", "audit", "done"):
    chain.fire(level)
assert [b for _, b, _ in chain.history][0] == "plan"
try:
    serve.TriggerChain().fire("build")
    raise AssertionError("illegal transition accepted")
except RuntimeError:
    pass

# --- The-level boundary pool: one copy, capped structured packet.
pool = serve.BoundaryPool()
pool.put("plan", "x" * 50000)
pool.put("summary", "delivered /app/report.pdf")
packet = pool.packet(["plan", "summary"], cap_chars=10000)
assert len(packet) < 12000, len(packet)
assert "## plan (sha " in packet and "## summary (sha " in packet
assert "truncated" in packet
assert pool.put("plan", "x" * 50000) == pool.put("plan", "x" * 50000)

# --- Context dedupe: exact repeat of a recent tool result stubbed.
dup = [{"role": "tool", "tool_call_id": "1", "content": "z" * 1000},
       {"role": "assistant", "content": "again"},
       {"role": "tool", "tool_call_id": "2", "content": "z" * 1000}]
out = serve.compact(dup)
assert out[0]["content"] == "z" * 1000
assert "identical to the tool result" in out[2]["content"]

# --- Contract paths: instruction + plan define the audit set.
assert serve.contract_paths(
    "Write /app/out/report.pdf and `results/checks.xlsx`.") == \
    ["/app/out/report.pdf", "results/checks.xlsx"]

# --- Level execution: read-only level parallel, write is a barrier,
# results keep original order.
import time as _time
_order = []


def _fake_run(session, mcp, name, args, writable=True):
    _order.append(("start", name, args.get("path", "")))
    _time.sleep(0.05)
    _order.append(("end", name, args.get("path", "")))
    return "ok:" + name + ":" + args.get("path", "")


_saved_run = serve.run_tool
serve.run_tool = _fake_run
try:
    t0 = _time.time()
    res = serve.execute_calls(None, None, [
        ("read_file", {"path": "a"}), ("read_file", {"path": "b"}),
        ("write_file", {"path": "c"}), ("read_file", {"path": "d"}),
    ], writable=True)
    elapsed = _time.time() - t0
finally:
    serve.run_tool = _saved_run
assert res == ["ok:read_file:a", "ok:read_file:b",
               "ok:write_file:c", "ok:read_file:d"], res
assert elapsed < 0.19, elapsed        # a+b overlapped, c/d serial
starts = [x for x in _order if x[0] == "start"]
assert starts[2][1] == "write_file"   # barrier after the read level

# --- Audit depth: truncated PDF and fake office zip are defects;
# a structurally real xlsx passes.
import zipfile as _zipfile
with tempfile.TemporaryDirectory() as td:
    trunc = os.path.join(td, "trunc.pdf")
    open(trunc, "wb").write(b"%PDF-1.7 " + b"x" * 200)
    fake = os.path.join(td, "fake.xlsx")
    with _zipfile.ZipFile(fake, "w") as zf:
        zf.writestr("hello.txt", "not a workbook")
    real = os.path.join(td, "real.xlsx")
    with _zipfile.ZipFile(real, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
    defects, out = serve.audit_deliverables(
        FakeSession(), [], [trunc, fake, real])
    joined = "\n".join(defects)
    assert "missing %%EOF" in joined, out
    assert "office-structure" in joined, out
    assert real not in joined, out

print("UNIT PASS")
