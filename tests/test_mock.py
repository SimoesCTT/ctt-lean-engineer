#!/usr/bin/env python3
"""Offline proof: mock model + mock PLE evaluator against serve.py.

No Docker, no API keys, no network beyond localhost. The mock model is
scripted per phase; the mock evaluator executes exec/write/read requests
inside a temp dir exactly as the protocol describes, then asserts the
deliverable exists, usage was reported, and done was sent.
"""
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = tempfile.mkdtemp(prefix="ple-mock-")
CALLS = {"n": 0}


# ------------------------------------------------------------- mock model
def scripted(messages):
    system = messages[0]["content"]
    if isinstance(system, list):
        system = system[0]["text"]
    phase = system.split("PHASE:")[1].split()[0].strip(".")
    has_tool = any(m.get("role") == "tool" for m in messages)
    CALLS["n"] += 1
    if phase == "PLAN" and not has_tool:
        return tool_call("bash", {"command": "ls -la"})
    if phase == "PLAN":
        return text("PLAN: deliverable %s/deliverable.txt; hard constraint: "
                    "non-empty; evidence: instruction; verify: test -s." % WORK)
    if phase == "BUILD" and not has_tool:
        return tool_call("write_file", {
            "path": WORK + "/deliverable.txt",
            "content": "Beam check: demand 42 kN < capacity 61 kN. PASS.\n"})
    if phase == "BUILD":
        return text("Delivered %s/deliverable.txt with beam check." % WORK)
    if phase == "VERIFY" and not has_tool:
        return tool_call("bash", {"command": "cat %s/deliverable.txt" % WORK})
    if phase == "VERIFY":
        return text("PASS")
    return text("Delivered %s/deliverable.txt." % WORK)


def tool_call(name, args):
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": "call-1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)}}]}


def text(body):
    return {"role": "assistant", "content": body}


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert payload["model"] == "claude-opus-5-5", payload["model"]
        msg = scripted(payload["messages"])
        body = json.dumps({
            "choices": [{"message": msg}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                      "prompt_tokens_details": {"cached_tokens": 40}},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# --------------------------------------------------------- mock evaluator
class WSClient:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((
            "GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n" % key).encode())
        data = b""
        while b"\r\n\r\n" not in data:
            data += self.sock.recv(4096)
        assert b"101" in data.split(b"\r\n")[0], data[:200]
        self.buf = data.split(b"\r\n\r\n", 1)[1]

    def _exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            assert chunk, "closed"
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        header = bytes([0x81])
        n = len(data)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
        self.sock.sendall(header + mask + masked)

    def recv(self):
        payload = b""
        while True:
            b0, b1 = self._exact(2)
            fin, opcode, length = b0 & 0x80, b0 & 0x0F, b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._exact(8))[0]
            data = self._exact(length) if length else b""
            if opcode == 0x9:
                continue
            payload += data
            if fin:
                return json.loads(payload.decode())


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main():
    model_port, serve_port = free_port(), free_port()
    httpd = HTTPServer(("127.0.0.1", model_port), ModelHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    env = {**os.environ, "PORT": str(serve_port),
           "MODEL_NAME": "claude-opus-5-5",
           "MODEL_BASE_URL": "http://127.0.0.1:%d/v1" % model_port,
           "MODEL_API_KEY": "mock-key"}
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "serve.py")],
                            env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(100):
            try:
                ws = WSClient(serve_port)
                break
            except Exception:
                time.sleep(0.1)
        ws.send({"type": "task", "protocol": 1, "session": "mock",
                 "instruction": "Write %s/deliverable.txt with a beam check."
                                % WORK,
                 "workdir": WORK,
                 "limits": {"agent_timeout_sec": 900,
                            "exec_timeout_sec": 600,
                            "max_output_bytes": 100000,
                            "max_write_bytes": 10000000},
                 "mcp_servers": []})
        usage, logs, done = 0, 0, None
        deadline = time.time() + 60
        while time.time() < deadline:
            msg = ws.recv()
            kind = msg.get("type")
            if kind == "usage":
                usage += 1
                assert msg["input_tokens"] == 100
            elif kind == "log":
                logs += 1
            elif kind == "done":
                done = msg
                break
            elif kind == "exec":
                r = subprocess.run(["bash", "-c", msg["command"]],
                                   cwd=WORK, capture_output=True, text=True,
                                   timeout=30)
                ws.send({"type": "result", "id": msg["id"],
                         "exit_code": r.returncode,
                         "output": r.stdout + r.stderr,
                         "truncated": False, "timed_out": False})
            elif kind == "write_file":
                data = base64.b64decode(msg["content_b64"])
                mode = "ab" if msg.get("append") else "wb"
                os.makedirs(os.path.dirname(msg["path"]), exist_ok=True)
                with open(msg["path"], mode) as fh:
                    fh.write(data)
                ws.send({"type": "result", "id": msg["id"], "ok": True,
                         "size": len(data)})
            elif kind == "read_file":
                try:
                    data = open(msg["path"], "rb").read()
                    ws.send({"type": "result", "id": msg["id"], "ok": True,
                             "content_b64": base64.b64encode(data).decode(),
                             "size": len(data), "truncated": False})
                except OSError as exc:
                    ws.send({"type": "result", "id": msg["id"], "ok": False,
                             "error": str(exc)})
            else:
                raise AssertionError("unexpected frame %r" % msg)
        assert done, "no done frame"
        deliverable = open(os.path.join(WORK, "deliverable.txt")).read()
        assert "PASS" in deliverable, deliverable
        assert usage >= 4, usage
        print("MOCK PASS: model_calls=%d usage_frames=%d log_frames=%d "
              "deliverable=%r final=%r"
              % (CALLS["n"], usage, logs, deliverable.strip(),
                 done["final_message"][:80]))
    finally:
        proc.terminate()
        httpd.shutdown()


if __name__ == "__main__":
    main()
