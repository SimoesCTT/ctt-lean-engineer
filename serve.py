#!/usr/bin/env python3
"""CTT Lean Engineer — a stdlib-only agent harness for PLE.

Original implementation of the PLE serve protocol (version 1):
WebSocket server + OpenAI-compatible tool-calling loop, split into
PLAN -> BUILD -> VERIFY -> FIX phases with hard time/token budgets,
deliverable-first skeleton discipline, an evidence ledger, a
fresh-context verifier, a deterministic deliverable audit gate
(ferrilint pattern), a multi-timescale progress state (Riemann
pattern), loop-closure detection (Constantine pattern), and a
copper/level trigger chain over a shared boundary pool: phases fire
in a fixed order, read-only tool calls run as one level, writes are
sync barriers, and context crosses phase boundaries only as a
structured, capped packet.
No third-party dependencies: the bundle is
this file, so install is a no-op and startup is milliseconds.

Licensed under Apache-2.0. Copyright 2026 Americo Simoes / SimoesCTT.
"""
import base64
import concurrent.futures
import hashlib
import json
import os
import re
import shlex
import socket
import struct
import threading
import time
import urllib.error
import urllib.request

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_FRAME = 16 * 1024 * 1024
TOOL_OUTPUT_CHARS = int(os.environ.get("TOOL_OUTPUT_CHARS", "12000"))
MAX_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "16000"))
MODEL = os.environ.get("MODEL_NAME", "")
MODEL_URL = os.environ.get("MODEL_BASE_URL", "").rstrip("/")
MODEL_KEY = os.environ.get("MODEL_API_KEY", "")


# ---------------------------------------------------------------- WebSocket
class WSConn:
    """Minimal RFC 6455 server connection (text frames, ping/pong, close)."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""
        self.send_lock = threading.Lock()
        self._handshake()

    def _read_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("socket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _handshake(self):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("closed during handshake")
            data += chunk
            if len(data) > 65536:
                raise ConnectionError("handshake too large")
        head, self.buf = data.split(b"\r\n\r\n", 1)
        key = ""
        for line in head.decode("latin-1").split("\r\n")[1:]:
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        if not key:
            raise ConnectionError("no websocket key")
        accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.sock.sendall(
            ("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
             "Connection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n"
             % accept).encode())

    def recv_text(self):
        """Return next complete text message, or None on close."""
        payload = b""
        while True:
            b0, b1 = self._read_exact(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            masked, length = b1 & 0x80, b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            if length > MAX_FRAME:
                raise ConnectionError("frame too large")
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length) if length else b""
            if masked:
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
            if opcode == 0x8:            # close
                return None
            if opcode == 0x9:            # ping -> pong
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:            # pong
                continue
            payload += data              # text / binary / continuation
            if fin:
                return payload.decode("utf-8", "replace")

    def _send_frame(self, opcode, data):
        if isinstance(data, str):
            data = data.encode()
        header = bytes([0x80 | opcode])
        n = len(data)
        if n < 126:
            header += bytes([n])
        elif n < 65536:
            header += bytes([126]) + struct.pack(">H", n)
        else:
            header += bytes([127]) + struct.pack(">Q", n)
        with self.send_lock:
            self.sock.sendall(header + data)

    def send_json(self, obj):
        self._send_frame(0x1, json.dumps(obj))


# ------------------------------------------------------------------- Session
class Cancelled(Exception):
    pass


class Session:
    """One task: protocol requests to the evaluator, results by id."""

    def __init__(self, ws, task):
        self.ws = ws
        self.instruction = task.get("instruction", "")
        self.workdir = task.get("workdir", "/app")
        self.limits = task.get("limits") or {}
        self.mcp_servers = task.get("mcp_servers") or []
        timeout = self.limits.get("agent_timeout_sec")
        self.deadline = time.time() + timeout if timeout else None
        self.total = timeout or 3600
        self.cancelled = threading.Event()
        self._pending = {}
        self._lock = threading.Lock()
        self._next_id = 0
        self.final_message = "Task ended before a summary was produced."
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        try:
            while True:
                text = self.ws.recv_text()
                if text is None:
                    break
                msg = json.loads(text)
                if msg.get("type") == "cancel":
                    self.cancelled.set()
                elif msg.get("type") == "result":
                    with self._lock:
                        slot = self._pending.get(str(msg.get("id")))
                    if slot:
                        slot[1].append(msg)
                        slot[0].set()
        except Exception:
            pass
        self.cancelled.set()
        with self._lock:
            slots = list(self._pending.values())
        for event, _ in slots:
            event.set()

    def time_left(self):
        return max(0.0, self.deadline - time.time()) if self.deadline else 1e9

    def call(self, request, timeout=660):
        if self.cancelled.is_set():
            raise Cancelled()
        with self._lock:
            self._next_id += 1
            rid = str(self._next_id)
            slot = (threading.Event(), [])
            self._pending[rid] = slot
        self.ws.send_json({**request, "id": rid})
        wait = min(timeout, max(5.0, self.time_left() + 5))
        slot[0].wait(wait)
        with self._lock:
            self._pending.pop(rid, None)
        if not slot[1]:
            if self.cancelled.is_set():
                raise Cancelled()
            return {"ok": False, "error": "request timed out"}
        return slot[1][0]

    def exec(self, command, timeout_sec=300):
        cap = self.limits.get("exec_timeout_sec") or 600
        r = self.call({"type": "exec", "command": command,
                       "timeout_sec": int(min(timeout_sec, cap))},
                      timeout=min(timeout_sec, cap) + 60)
        return r

    def read_file(self, path):
        r = self.call({"type": "read_file", "path": path})
        if r.get("ok"):
            return base64.b64decode(r.get("content_b64", ""))
        raise IOError(r.get("error", "read failed"))

    def write_file(self, path, data):
        if isinstance(data, str):
            data = data.encode()
        parent = os.path.dirname(path)
        if parent and parent != "/":
            # Protocol write may not create parents; do it explicitly.
            self.exec("mkdir -p %s" % shlex.quote(parent), timeout_sec=60)
        # 10 MB protocol cap per write; chunk with append.
        first = True
        for i in range(0, max(len(data), 1), 8 * 1024 * 1024):
            chunk = data[i:i + 8 * 1024 * 1024]
            r = self.call({"type": "write_file", "path": path,
                           "content_b64": base64.b64encode(chunk).decode(),
                           "append": not first})
            if not r.get("ok"):
                raise IOError(r.get("error", "write failed"))
            first = False
        return len(data)

    def http(self, url, method="POST", headers=None, body=b"", timeout_sec=300):
        r = self.call({"type": "http", "method": method, "url": url,
                       "headers": headers or {},
                       "body_b64": base64.b64encode(body).decode(),
                       "timeout_sec": int(timeout_sec)},
                      timeout=timeout_sec + 60)
        return r

    def log(self, text):
        try:
            self.ws.send_json({"type": "log", "text": str(text)[:2000]})
        except Exception:
            pass

    def usage(self, usage):
        if not usage:
            return
        try:
            self.ws.send_json({
                "type": "usage", "model": MODEL or None,
                "input_tokens": int(usage.get("prompt_tokens") or 0),
                "output_tokens": int(usage.get("completion_tokens") or 0),
                "cache_read_tokens": int(
                    (usage.get("prompt_tokens_details") or {})
                    .get("cached_tokens") or 0)})
        except Exception:
            pass


# ----------------------------------------------------------------------- MCP
class MCP:
    """Generic MCP access: one mcp_call tool, catalog summarized, not dumped."""

    def __init__(self, session):
        self.session = session
        self.servers = {}   # name -> {url, session_id, version, tools}

    def _rpc(self, srv, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            body["id"] = int(time.time() * 1000) % 10**9
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if srv.get("session_id"):
            headers["Mcp-Session-Id"] = srv["session_id"]
        if srv.get("version"):
            headers["MCP-Protocol-Version"] = srv["version"]
        r = self.session.http(srv["url"], headers=headers,
                              body=json.dumps(body).encode())
        if not r.get("ok"):
            raise IOError(r.get("error", "mcp http failed"))
        resp_headers = {k.lower(): v for k, v in (r.get("headers") or {}).items()}
        if resp_headers.get("mcp-session-id"):
            srv["session_id"] = resp_headers["mcp-session-id"]
        raw = base64.b64decode(r.get("body_b64", "")).decode("utf-8", "replace")
        if notify:
            return {}
        # JSON body or SSE stream: take the last data: payload with a result.
        candidates = [raw] + [ln[5:].strip() for ln in raw.splitlines()
                              if ln.startswith("data:")]
        for cand in reversed(candidates):
            try:
                obj = json.loads(cand)
            except Exception:
                continue
            if isinstance(obj, dict) and ("result" in obj or "error" in obj):
                if "error" in obj:
                    raise IOError("mcp error: %s" % str(obj["error"])[:500])
                return obj.get("result") or {}
        raise IOError("unparseable mcp reply: %s" % raw[:300])

    def discover(self):
        for entry in self.session.mcp_servers:
            srv = {"url": entry.get("url", ""), "tools": []}
            try:
                init = self._rpc(srv, "initialize", {
                    "protocolVersion": "2025-03-26", "capabilities": {},
                    "clientInfo": {"name": "ctt-lean-engineer", "version": "1.0"}})
                srv["version"] = init.get("protocolVersion", "2025-03-26")
                self._rpc(srv, "notifications/initialized", notify=True)
                tools, cursor = [], None
                while True:
                    params = {"cursor": cursor} if cursor else {}
                    page = self._rpc(srv, "tools/list", params)
                    tools += page.get("tools") or []
                    cursor = page.get("nextCursor")
                    if not cursor or len(tools) > 2000:
                        break
                srv["tools"] = tools
            except Exception as exc:  # a dead MCP server must not kill the task
                self.session.log("mcp discover %s failed: %s"
                                 % (entry.get("name"), exc))
            self.servers[entry.get("name", "mcp")] = srv

    def catalog(self, cap=6000):
        if not self.servers:
            return ""
        lines = ["Task MCP servers (call via mcp_call; ask for a tool's "
                 "schema with tool='__schema__' and arguments={'name': ...}):"]
        for name, srv in self.servers.items():
            for tool in srv["tools"]:
                desc = re.sub(r"\s+", " ", tool.get("description", ""))[:110]
                lines.append("- %s/%s: %s" % (name, tool.get("name"), desc))
        text = "\n".join(lines)
        return text[:cap] + ("\n[...catalog truncated]" if len(text) > cap else "")

    def call(self, server, tool, arguments):
        srv = self.servers.get(server)
        if srv is None and len(self.servers) == 1:
            srv = next(iter(self.servers.values()))
        if srv is None:
            return "unknown MCP server %r (have: %s)" % (
                server, ", ".join(self.servers))
        if tool == "__schema__":
            want = (arguments or {}).get("name")
            for t in srv["tools"]:
                if t.get("name") == want:
                    return json.dumps(t)[:TOOL_OUTPUT_CHARS]
            return "no such tool %r" % want
        result = self._rpc(srv, "tools/call",
                           {"name": tool, "arguments": arguments or {}})
        parts = []
        for item in result.get("content") or []:
            if item.get("type") == "text":
                parts.append(item.get("text", ""))
            else:
                parts.append("[%s content omitted]" % item.get("type"))
        if result.get("structuredContent") is not None:
            parts.append(json.dumps(result["structuredContent"]))
        return "\n".join(parts) or json.dumps(result)


# --------------------------------------------------------------------- Model
def _marked(messages):
    """Claude prompt-cache breakpoints: system prompt + newest user turn."""
    if "claude" not in MODEL.lower():
        return messages
    out = [dict(m) for m in messages]
    idx = [0] + [i for i, m in enumerate(out) if m.get("role") == "user"][-1:]
    for i in set(idx):
        content = out[i].get("content")
        if isinstance(content, str) and content:
            out[i] = {**out[i], "content": [{
                "type": "text", "text": content,
                "cache_control": {"type": "ephemeral"}}]}
    return out


def model_call(session, messages, tools, effort):
    """One chat-completions call with backoff; returns assistant message."""
    payload = {"model": MODEL, "messages": _marked(messages),
               "tools": tools, "tool_choice": "auto",
               "max_tokens": MAX_TOKENS}
    if effort:
        payload["reasoning_effort"] = effort
    body = json.dumps(payload).encode()
    delay = 5
    for attempt in range(6):
        if session.cancelled.is_set():
            raise Cancelled()
        req = urllib.request.Request(
            MODEL_URL + "/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + MODEL_KEY})
        try:
            # Never let one model call overrun the task deadline.
            timeout = max(30.0, min(1500.0, session.time_left()))
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode())
            session.usage(data.get("usage"))
            return data["choices"][0]["message"]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            if exc.code == 400 and "reasoning_effort" in payload:
                payload.pop("reasoning_effort")   # model rejects the knob
                body = json.dumps(payload).encode()
                continue
            if exc.code in (408, 429, 500, 502, 503, 504) and attempt < 5:
                session.log("model %s, retry in %ss" % (exc.code, delay))
                time.sleep(delay)
                delay = min(delay * 2, 120)
                continue
            raise IOError("model HTTP %s: %s" % (exc.code, detail))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt >= 5:
                raise IOError("model unreachable: %s" % exc)
            time.sleep(delay)
            delay = min(delay * 2, 120)


# --------------------------------------------------------------------- Tools
def tool_defs(writable, has_mcp):
    tools = [
        {"type": "function", "function": {
            "name": "bash",
            "description": "Run a shell command in the task container "
                           "(fresh subshell each call; files persist).",
            "parameters": {"type": "object", "properties": {
                "command": {"type": "string"},
                "timeout_sec": {"type": "integer"}},
                "required": ["command"]}}},
        {"type": "function", "function": {
            "name": "read_file",
            "description": "Read a text file from the task container.",
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string"}}, "required": ["path"]}}},
    ]
    if writable:
        tools.append({"type": "function", "function": {
            "name": "write_file",
            "description": "Write a text file (creates parent directories).",
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"]}}})
    if has_mcp:
        tools.append({"type": "function", "function": {
            "name": "mcp_call",
            "description": "Call a task MCP tool (documents, spreadsheets, "
                           "email, CAD). tool='__schema__' returns a schema.",
            "parameters": {"type": "object", "properties": {
                "server": {"type": "string"}, "tool": {"type": "string"},
                "arguments": {"type": "object"}},
                "required": ["server", "tool"]}}})
    return tools


def truncate(text, cap=TOOL_OUTPUT_CHARS):
    if len(text) <= cap:
        return text
    head, tail = cap * 2 // 3, cap // 3
    return (text[:head] + "\n[... %d chars truncated ...]\n"
            % (len(text) - cap) + text[-tail:])


# ferrilint-style static guard: PLAN/VERIFY are read-only in fact, not
# just in the prompt. Conservative patterns for obvious mutations;
# /dev/null redirection and comparisons stay legal.
_MUTATION = re.compile(
    r"(?<![<>=!/-])>(?![=&])(?!/dev/null\b)|>>|\btee\b|\brm\b|\bmv\b|\bcp\b|"
    r"\bmkdir\b|\btouch\b|\bchmod\b|\bchown\b|\bsed\s+-i\b|\bdd\b|"
    r"\binstall\b|\bln\s+-s|\btruncate\b|\bshred\b|open\([^)]*['\"][wa]")


def bash_mutation(command):
    """Return the matched mutation token, or None if read-only."""
    m = _MUTATION.search(command or "")
    return m.group(0) if m else None


def run_tool(session, mcp, name, args, writable=True):
    try:
        if name == "bash" and not writable:
            token = bash_mutation(args.get("command", ""))
            if token:
                return ("blocked: read-only phase, mutation %r refused. "
                        "Inspect only; the BUILD/FIX phase writes." % token)
        if name == "bash":
            r = session.exec(args.get("command", ""),
                             int(args.get("timeout_sec") or 300))
            out = r.get("output", "") or r.get("error", "")
            return "exit_code=%s%s\n%s" % (
                r.get("exit_code"), " (timed out)" if r.get("timed_out") else "",
                truncate(out))
        if name == "read_file":
            data = session.read_file(args.get("path", ""))
            return truncate(data.decode("utf-8", "replace"))
        if name == "write_file":
            n = session.write_file(args.get("path", ""),
                                   args.get("content", ""))
            return "wrote %d bytes to %s" % (n, args.get("path"))
        if name == "mcp_call":
            return truncate(mcp.call(args.get("server", ""),
                                     args.get("tool", ""),
                                     args.get("arguments") or {}))
        return "unknown tool %r" % name
    except Cancelled:
        raise
    except Exception as exc:
        return "tool error: %s" % exc


# -------------------------------------------------------------------- Phases
CORE = """You are a senior physical-engineering agent completing a graded
deliverable inside an isolated project container. Rules that decide the score:
1. HARD CONSTRAINTS FIRST. Safety/feasibility/code hard constraints gate all
   optimization credit. Satisfy every hard constraint before optimizing cost.
2. DELIVERABLE CONTRACT. Identify each required deliverable: exact path,
   format, and content. Write a complete skeleton deliverable early, then
   improve it. A missing file scores zero; an imperfect file scores.
3. EVIDENCE LEDGER. Every governing input value must trace to a source file
   (name + value + units). Never invent a code clause, load, dimension, or
   price. If sources conflict, state the conflict and the governing choice.
4. SHOW THE WORK. Calculations must be reproducible: keep the script or
   workbook formulas that produced each number, with units at every step.
5. VERIFY BEFORE CLAIMING. Re-open every deliverable, check it parses/renders,
   and confirm claimed paths exist. Report only what you verified.
6. LEAN. Prefer targeted reads (grep, head, sheet names) over dumping whole
   files. Batch independent commands in one bash call.
7. EXACT SEMANTICS (UniC discipline). Check dimensional homogeneity of every
   equation; state sign, axis, and datum conventions before using them;
   convert units explicitly, never silently. Probe boundary cases: zero,
   negative, empty, extreme, and overflow-magnitude inputs. For each
   governing number, run an independent second-method check (closed-form
   vs script, or hand estimate vs solver) and reconcile any mismatch
   before reporting. A result that is only self-consistent is not verified."""

PLAN = CORE + """
PHASE: PLAN (read-only). Explore the project: inventory files, read the task
documents and governing inputs, note any MCP applications. Then output a plan:
(a) deliverable contract (path, format, contents per file); (b) hard
constraints list; (c) evidence ledger (source -> governing values); (d) method
and calculation steps per discipline; (e) how each result will be verified;
(f) risks/ambiguities and the decision you will take. Do not write files."""

BUILD = CORE + """
PHASE: BUILD. Execute the plan. First write skeleton deliverables at the exact
required paths, then fill them with real engineering content. Run calculations
with scripts, sanity-check magnitudes and units, and iterate until every hard
constraint passes. When done, reply with a summary listing each deliverable
path, what it contains, key results with units, and what you verified."""

VERIFY = CORE + """
PHASE: VERIFY (read-only, fresh eyes). You did not do this work. Check the
deliverables against the task instruction and plan: exact paths/formats exist
and open; every required item present; hard constraints satisfied with margin
shown; numbers internally consistent, units correct, sources traceable; no
placeholder or invented values; governing numbers survive an independent
second-method spot check. Reply 'PASS' if all holds, otherwise a
numbered list of concrete defects with file/line references. Be strict."""

FIX = CORE + """
PHASE: FIX. Address every verifier defect, re-verify the affected deliverable,
and reply with an updated summary of deliverable paths and key results."""


def compact(messages, cap_chars=700000):
    """Dedupe repeated tool results; stub old ones past the cap.

    Constantine closure at the context level: an exact repeat of a
    recent tool result carries no new state, so it is replaced by a
    reference to the first copy (which stays in context). Past the
    character cap, older tool results are stubbed head-only and the
    recent tail is kept whole.
    """
    seen = {}
    deduped = []
    for i, m in enumerate(messages):
        content = str(m.get("content") or "")
        if m.get("role") == "tool" and len(content) > 400:
            digest = hashlib.sha256(content.encode()).hexdigest()
            first = seen.get(digest)
            if first is not None and i - first <= 12:
                m = {**m, "content": "[identical to the tool result "
                     "%d messages above; not repeated]" % (i - first)}
            else:
                seen[digest] = i
        deduped.append(m)
    messages = deduped
    total = sum(len(str(m.get("content") or "")) for m in messages)
    if total <= cap_chars:
        return messages
    out = []
    for i, m in enumerate(messages):
        if (m.get("role") == "tool" and i < len(messages) - 12
                and len(str(m.get("content") or "")) > 400):
            m = {**m, "content": str(m["content"])[:300]
                 + "\n[...older tool output compacted...]"}
        out.append(m)
    return out


class TriggerChain:
    """Copper-list phase scheduling: order is the program.

    Like a copper trigger list, the chain is fixed in advance and
    each level fires only from a legal predecessor; there is no
    per-step re-arming and no phase can be skipped or re-entered
    out of order. FIX may loop back to VERIFY or forward to AUDIT;
    AUDIT may loop to FIX once per defect round, then DONE is
    terminal. An illegal transition is a harness bug and raises
    instead of silently running phases in the wrong order.
    """

    ALLOWED = {
        "start": {"plan"},
        "plan": {"build"},
        "build": {"verify", "audit"},
        "verify": {"fix", "audit"},
        "fix": {"verify", "audit"},
        "audit": {"fix", "audit", "done"},
        "done": set(),
    }

    def __init__(self, log=None):
        self.state = "start"
        self.history = []
        self.log = log or (lambda text: None)

    def fire(self, level):
        if level not in self.ALLOWED[self.state]:
            raise RuntimeError("illegal phase transition %s -> %s"
                               % (self.state, level))
        self.history.append((self.state, level, time.time()))
        self.state = level
        self.log("trigger: %s" % level)
        return level


class BoundaryPool:
    """The-level shared pool: one copy, sync only at boundaries.

    Phase outputs (plan, summary, verdict, defects, audit) are put
    in the pool once, content-addressed so an identical re-put is a
    no-op. The next phase receives a structured packet rendered
    from the pool with a hard character cap, instead of every phase
    re-concatenating full prior transcripts. Nothing crosses a
    phase boundary except through this packet.
    """

    def __init__(self):
        self.items = {}     # name -> (digest, text)

    def put(self, name, text):
        text = str(text or "")
        digest = hashlib.sha256(text.encode()).hexdigest()
        if self.items.get(name, (None,))[0] != digest:
            self.items[name] = (digest, text)
        return digest[:12]

    def get(self, name):
        return self.items.get(name, ("", ""))[1]

    def packet(self, names, cap_chars=90000):
        parts = []
        per_item = max(4000, cap_chars // max(1, len(names)))
        for name in names:
            digest, text = self.items.get(name, ("", ""))
            if not text:
                continue
            if len(text) > per_item:
                head = per_item * 2 // 3
                tail = per_item - head
                text = (text[:head]
                        + "\n[...pool item %s truncated...]\n" % name
                        + text[-tail:])
            parts.append("## %s (sha %s)\n%s" % (name, digest[:12], text))
        return "\n\n".join(parts)


class ProgressState:
    """Riemann-inspired multi-timescale progress state.

    Three leaky integrators (fast/medium/slow, leak rates spread like
    the gamma-distributed leaks in Riemann-CTT Reservoir) track signed
    progress events: writes and successful checks push positive,
    tool errors and exact repeats push negative. A single bad step
    barely moves the slow state; sustained drift moves all three.
    When the combined readout crosses the stuck threshold the harness
    nudges once, then re-arms only after real progress. This is a
    control signal for the agent loop, not an engineering model.
    """

    LEAKS = (0.55, 0.85, 0.96)          # fast, medium, slow retention
    WEIGHTS = (0.5, 0.3, 0.2)
    THRESHOLD = -0.8

    def __init__(self):
        self.state = [0.0, 0.0, 0.0]
        self.armed = True
        self.events = 0

    def observe(self, value):
        """Feed one signed event; return True when a nudge is due."""
        self.events += 1
        self.state = [s * leak + value * (1.0 - leak)
                      for s, leak in zip(self.state, self.LEAKS)]
        readout = sum(w * s for w, s in zip(self.WEIGHTS, self.state))
        if readout > -0.4:
            self.armed = True           # recovered: re-arm the nudge
        if self.armed and readout <= self.THRESHOLD:
            self.armed = False
            return True
        return False

    def readout(self):
        return sum(w * s for w, s in zip(self.WEIGHTS, self.state))


def event_value(name, result, repeated=False):
    """Signed progress value of one tool result."""
    if repeated:
        return -2.0
    text = result or ""
    if text.startswith(("tool error", "blocked:", "unknown tool")):
        return -1.5
    if name == "write_file" and text.startswith("wrote "):
        return 1.5
    if name == "bash":
        if text.startswith("exit_code=0"):
            return 0.6
        if "timed out" in text[:60]:
            return -1.5
        return -1.0
    return 0.3


def _parallel_safe(name, args, writable):
    """Read-only calls may share a level; writes are sync barriers."""
    if name == "read_file":
        return True
    if name == "bash" and not writable:
        return bash_mutation(args.get("command", "")) is None
    return False


def execute_calls(session, mcp, parsed, writable):
    """Run one assistant turn's tool calls level by level.

    Copper/level execution: consecutive read-only calls form one
    level and run concurrently against the shared session pool;
    any write (or MCP call, whose session state is not thread-safe)
    is a sync barrier executed alone, in order. Results are
    returned in the original call order regardless of completion
    order, so the transcript the model sees is deterministic.
    """
    results = [None] * len(parsed)
    i = 0
    while i < len(parsed):
        name, args = parsed[i]
        if not _parallel_safe(name, args, writable):
            results[i] = run_tool(session, mcp, name, args,
                                  writable=writable)
            i += 1
            continue
        j = i
        while (j < len(parsed)
               and _parallel_safe(parsed[j][0], parsed[j][1], writable)):
            j += 1
        level = parsed[i:j]
        if len(level) == 1:
            results[i] = run_tool(session, mcp, name, args,
                                  writable=writable)
        else:
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=min(4, len(level))) as pool:
                futures = [pool.submit(run_tool, session, mcp, n, a,
                                       writable)
                           for n, a in level]
                for offset, future in enumerate(futures):
                    results[i + offset] = future.result()
        i = j
    return results


def agent(session, mcp, system, user, writable, deadline, max_steps, effort):
    """Tool-calling loop until a text reply, step cap, or phase deadline."""
    tools = tool_defs(writable, bool(mcp.servers))
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": user}]
    last_text = ""
    progress = ProgressState()
    cycles = {}      # Constantine loop-closure: (call, result) -> count
    force_wrap = False
    for step in range(max_steps):
        if session.cancelled.is_set():
            raise Cancelled()
        wrap = (force_wrap or time.time() > deadline
                or session.time_left() < 180)
        if wrap:
            messages.append({"role": "user", "content":
                             "Time budget for this phase is spent. Stop using "
                             "tools and give your best final answer now."})
        msg = model_call(session, compact(messages), [] if wrap else tools,
                         effort)
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content
                              if isinstance(p, dict))
        calls = msg.get("tool_calls") or []
        assistant = {"role": "assistant", "content": content or None}
        if calls:
            assistant["tool_calls"] = calls
        messages.append(assistant)
        if content:
            last_text = content
        if not calls or wrap:
            return last_text, messages
        parsed = []
        for call in calls:
            fn = call.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            if not isinstance(args, dict):
                args = {}
            parsed.append((fn.get("name", ""), args))
        results = execute_calls(session, mcp, parsed, writable)
        for call, (name, args), result in zip(calls, parsed, results):
            fn = {"name": name}
            messages.append({"role": "tool",
                             "tool_call_id": call.get("id", ""),
                             "content": result})
            # Loop closure: identical call returning identical result.
            key = hashlib.sha256(
                (fn.get("name", "") + "\0"
                 + json.dumps(args, sort_keys=True, default=str)
                 + "\0" + result[:2000]).encode()).hexdigest()
            cycles[key] = cycles.get(key, 0) + 1
            repeated = cycles[key] > 1
            nudge = progress.observe(
                event_value(fn.get("name", ""), result, repeated))
            if cycles[key] >= 5:
                # Closed loop with no state change: stop burning budget.
                session.log("loop closure: same call/result x%d, wrapping"
                            % cycles[key])
                force_wrap = True
            elif nudge or cycles[key] == 3:
                session.log("progress drift readout %.2f, nudging"
                            % progress.readout())
                messages.append({"role": "user", "content":
                                 "Harness progress check: recent steps show "
                                 "drift/repetition, not progress. Change "
                                 "strategy now: re-read the deliverable "
                                 "contract and hard constraints, write or "
                                 "update the skeleton deliverable at its "
                                 "exact path, and verify one hard constraint "
                                 "with a concrete check. Do not repeat the "
                                 "previous command unchanged."})
    return last_text, messages


def claimed_paths(summary):
    paths = re.findall(
        r"(/(?:app|workspace|home|tmp|filesystem|data|output|results|mnt)"
        r"[\w./\-]*\.[A-Za-z0-9]{2,5})", summary or "")
    return sorted({p.strip().rstrip(".,;:") for p in paths})[:20]


_KNOWN_EXT = (r"pdf|xlsx|docx|pptx|ods|csv|json|md|txt|html?|png|jpe?g|"
              r"zip|tex|yaml|yml|toml|xml|ifc|step|stp|dxf|dwg")


def contract_paths(text):
    """Deliverable paths named in the instruction or the plan.

    Absolute paths anywhere, plus backticked relative paths with a
    known deliverable extension. The audit gate checks these even
    if the worker summary forgets to claim them: the contract, not
    the summary, defines what must exist.
    """
    paths = set(claimed_paths(text))
    for rel in re.findall(r"`([\w./\-]+\.(?:%s))`" % _KNOWN_EXT,
                          text or ""):
        if "://" not in rel and not rel.startswith("/"):
            paths.add(rel)
    return sorted(paths)[:30]


def verdict_passed(verdict):
    """Accept PASS / **PASS** / 'Verdict: PASS' openings, reject the rest."""
    head = re.sub(r"[^A-Za-z ]", " ", (verdict or "")[:80]).upper()
    return bool(re.search(r"\bPASS\b", head)) and "FAIL" not in head \
        and "DEFECT" not in head


# ferrilint-style deterministic audit, run inside the task container by
# the harness itself (not the model): existence, size, format magic,
# parseability, placeholder scan. One exec, structured findings.
AUDIT_SCRIPT = r'''
import csv, io, json, os, re, sys, zipfile
required, claimed = json.loads(sys.argv[1]), json.loads(sys.argv[2])
MAGIC = {".pdf": b"%PDF", ".xlsx": b"PK", ".docx": b"PK", ".pptx": b"PK",
         ".ods": b"PK", ".zip": b"PK", ".png": b"\x89PNG",
         ".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".gif": b"GIF"}
TEXT = {".md", ".txt", ".csv", ".json", ".html", ".htm", ".tex", ".py",
        ".yaml", ".yml", ".toml", ".xml"}
PLACEHOLDER = re.compile(
    r"\bTODO\b|\bTBD\b|lorem ipsum|\bXXX+\b|placeholder|\[insert|"
    r"<your[ _-]|example\.com", re.I)
for path in sorted(set(required) | set(claimed)):
    ext = os.path.splitext(path)[1].lower()
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        print("DEFECT %s missing-or-empty" % path); continue
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        head = fh.read(262144)
    if ext in MAGIC and not head.startswith(MAGIC[ext]):
        print("DEFECT %s bad-magic for %s" % (path, ext)); continue
    if ext == ".pdf":
        with open(path, "rb") as fh:
            fh.seek(max(0, size - 4096))
            if b"%%EOF" not in fh.read():
                print("DEFECT %s pdf missing %%%%EOF (truncated)" % path)
                continue
    if ext in (".xlsx", ".docx", ".pptx", ".ods", ".zip"):
        try:
            zf = zipfile.ZipFile(path)
            bad = zf.testzip()
            names = set(zf.namelist())
        except Exception as e:
            print("DEFECT %s zip-integrity %s" % (path, e)); continue
        if bad:
            print("DEFECT %s zip-integrity corrupt member %s" % (path, bad))
            continue
        need = {".xlsx": "xl/workbook.xml", ".docx": "word/document.xml",
                ".pptx": "ppt/presentation.xml"}.get(ext)
        if need and need not in names:
            print("DEFECT %s office-structure missing %s" % (path, need))
            continue
    if ext in TEXT and b"\x00" in head:
        print("DEFECT %s binary-content in text format" % path); continue
    if ext == ".json":
        try: json.loads(head.decode("utf-8", "replace"))
        except Exception as e:
            print("DEFECT %s json-parse %s" % (path, e)); continue
    if ext == ".csv":
        rows = list(csv.reader(io.StringIO(
            head.decode("utf-8", "replace"))))
        if len(rows) < 2:
            print("WARN %s csv has %d row(s)" % (path, len(rows)))
        elif len({len(r) for r in rows if r}) > 1:
            print("WARN %s csv ragged row widths %s"
                  % (path, sorted({len(r) for r in rows if r})))
    if path in claimed and ext in TEXT:
        m = PLACEHOLDER.search(head.decode("utf-8", "replace"))
        if m:
            print("DEFECT %s placeholder %r" % (path, m.group(0)))
            continue
    if size < 64:
        print("WARN %s tiny %d bytes" % (path, size))
    else:
        print("OK %s %d bytes" % (path, size))
'''


def audit_deliverables(session, required, claimed):
    """Run the audit gate; return (defects, full_output)."""
    if not (required or claimed):
        return [], ""
    cmd = "python3 -c %s %s %s" % (
        shlex.quote(AUDIT_SCRIPT),
        shlex.quote(json.dumps(required)),
        shlex.quote(json.dumps(claimed)))
    r = session.exec(cmd, timeout_sec=120)
    out = r.get("output") or ""
    defects = [ln[7:] for ln in out.splitlines()
               if ln.startswith("DEFECT ")]
    return defects, out


def solve(session):
    if not (MODEL and MODEL_URL and MODEL_KEY):
        return ("Harness misconfigured: MODEL_NAME/MODEL_BASE_URL/"
                "MODEL_API_KEY not provided by the evaluator.")
    start = time.time()
    total = session.total
    mcp = MCP(session)
    if session.mcp_servers:
        try:
            mcp.discover()
        except Cancelled:
            raise
        except Exception as exc:
            session.log("mcp discovery failed: %s" % exc)
    catalog = mcp.catalog()
    task_text = ("Task instruction:\n%s\n\nWorkdir: %s\nTime limit: %d s.%s"
                 % (session.instruction, session.workdir, total,
                    ("\n\n" + catalog) if catalog else ""))

    chain = TriggerChain(log=session.log)
    pool = BoundaryPool()
    pool.put("instruction", session.instruction)

    chain.fire("plan")
    plan_deadline = start + min(max(total * 0.12, 60), 1500)
    plan, _ = agent(session, mcp, PLAN, task_text, writable=False,
                    deadline=plan_deadline, max_steps=30, effort="high")
    pool.put("plan", plan)
    session.log("plan complete (%d chars)" % len(plan))
    session.final_message = "Plan produced; build interrupted.\n\n" + plan[:4000]

    chain.fire("build")
    build_deadline = start + total * 0.78
    summary, build_msgs = agent(
        session, mcp, BUILD,
        task_text + "\n\nBoundary pool:\n" + pool.packet(["plan"]),
        writable=True, deadline=build_deadline, max_steps=90, effort="high")
    pool.put("summary", summary)
    session.final_message = summary or session.final_message

    for round_no in range(2):
        if session.time_left() < max(420, total * 0.07):
            break
        chain.fire("verify")
        verdict, _ = agent(
            session, mcp, VERIFY,
            task_text + "\n\nBoundary pool:\n"
            + pool.packet(["plan", "summary"]),
            writable=False,
            deadline=time.time() + max(180, session.time_left() * 0.45),
            max_steps=25, effort="high")
        pool.put("verdict", verdict)
        session.log("verify round %d: %s" % (round_no + 1, verdict[:200]))
        if verdict_passed(verdict):
            break
        if session.time_left() < 360:
            break
        chain.fire("fix")
        summary, build_msgs = agent(
            session, mcp, FIX,
            task_text + "\n\nBoundary pool:\n"
            + pool.packet(["plan", "summary", "verdict"])
            + "\n\nFix every verifier defect, then summarize deliverables.",
            writable=True,
            deadline=time.time() + max(180, session.time_left() - 240),
            max_steps=40, effort="high")
        pool.put("summary", summary)
        session.final_message = summary or session.final_message

    # ferrilint audit gate: deterministic harness-side check of every
    # path the instruction requires and the summary claims. Defects
    # (missing, bad format magic, unparseable, placeholder) feed one
    # FIX round, then the gate re-runs. Warnings are logged only.
    audit_out = ""
    for audit_round in range(2):
        if session.time_left() < 180:
            break
        chain.fire("audit")
        try:
            defects, out = audit_deliverables(
                session,
                contract_paths(session.instruction + "\n" + plan),
                claimed_paths(summary))
        except Cancelled:
            raise
        except Exception as exc:
            session.log("deliverable audit failed: %s" % exc)
            break
        audit_out = out
        pool.put("audit", out)
        if out:
            session.log("deliverable audit round %d:\n%s"
                        % (audit_round + 1, out[:1500]))
        if not defects or session.time_left() < 420:
            break
        chain.fire("fix")
        summary, _ = agent(
            session, mcp, FIX,
            task_text + "\n\nBoundary pool:\n"
            + pool.packet(["plan", "summary", "audit"])
            + "\n\nDeterministic deliverable audit defects:\n"
            + "\n".join(defects)
            + "\nFix every defect: create/repair each file at its exact "
              "required path with complete, real content in the correct "
              "format, no placeholders. Then summarize deliverables.",
            writable=True,
            deadline=time.time() + session.time_left() - 240,
            max_steps=40, effort="high")
        pool.put("summary", summary)
        session.final_message = summary or session.final_message
    if chain.state == "audit":
        chain.fire("done")
    if audit_out and "DEFECT " not in audit_out:
        summary = (summary or "") + "\n\nHarness audit:\n" + audit_out
        session.final_message = summary
    return summary or session.final_message


def handle(sock):
    try:
        ws = WSConn(sock)
        first = ws.recv_text()
        if first is None:
            return
        task = json.loads(first)
        session = Session(ws, task)
        try:
            summary = solve(session)
        except Cancelled:
            summary = session.final_message
        except Exception as exc:
            summary = session.final_message + "\n\nHarness error: %s" % exc
        try:
            ws.send_json({"type": "done",
                          "final_message": (summary or "")[:900000]})
        except Exception:
            pass
    except Exception:
        pass
    finally:
        try:
            sock.close()
        except Exception:
            pass


def main():
    port = int(os.environ.get("PORT", "8080"))
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", port))
    server.listen(16)
    while True:
        conn, _ = server.accept()
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
