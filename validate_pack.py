#!/usr/bin/env python3
"""Offline submission-pack validation (no network, no spend).

Checks everything that can be checked before the Docker/HF/GCP dev
run: submission.yaml shape, serve.py compiles and is stdlib-only,
writeup word limit, cover + 3 figures present at 1600x900, Apache
licence, and no credential-shaped strings anywhere in the pack.
Artifacts are reported as pending, never faked.
"""
import ast
import os
import re
import struct
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
failures = []
warnings = []


def check(ok, label):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        failures.append(label)


yaml_text = open(os.path.join(ROOT, "submission.yaml")).read()
check("name: ctt-lean-engineer" in yaml_text, "submission.yaml name")
check("model_api: google-cloud/claude-opus-5-5" in yaml_text,
      "submission.yaml declared model")
check("serve: python3 {src}/serve.py" in yaml_text,
      "submission.yaml serve command")

serve_src = open(os.path.join(ROOT, "serve.py")).read()
tree = ast.parse(serve_src)
imports = set()
for node in ast.walk(tree):
    if isinstance(node, ast.Import):
        imports.update(a.name.split(".")[0] for a in node.names)
    elif isinstance(node, ast.ImportFrom) and node.module:
        imports.add(node.module.split(".")[0])
stdlib = set(sys.stdlib_module_names)
check(imports <= stdlib,
      "serve.py stdlib-only imports %s" % sorted(imports - stdlib))
check(len(serve_src.splitlines()) > 1000, "serve.py present (%d lines)"
      % len(serve_src.splitlines()))

words = len(open(os.path.join(ROOT, "WRITEUP.md")).read().split())
check(words <= 2000, "WRITEUP.md %d words (limit 2000)" % words)

for fig in ("cover.png", "fig1-architecture.png", "fig2-budget.png",
            "fig3-zeros.png"):
    path = os.path.join(ROOT, "figures", fig)
    ok = os.path.isfile(path)
    if ok:
        with open(path, "rb") as fh:
            head = fh.read(24)
        ok = head[:8] == b"\x89PNG\r\n\x1a\n" and \
            struct.unpack(">II", head[16:24]) == (1600, 900)
    check(ok, "figures/%s 1600x900 PNG" % fig)

licence = open(os.path.join(ROOT, "LICENSE")).read()
check("Apache License" in licence and "Version 2.0" in licence,
      "LICENSE Apache-2.0")

secret_re = re.compile(
    r"(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,}|"
    r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
hits = []
for base, dirs, files in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
    for name in files:
        if name.endswith((".py", ".md", ".yaml", ".yml", ".txt")):
            text = open(os.path.join(base, name),
                        errors="replace").read()
            if secret_re.search(text):
                hits.append(os.path.relpath(os.path.join(base, name), ROOT))
check(not hits, "no credential-shaped strings %s" % hits)

if os.path.isdir(os.path.join(ROOT, "artifacts")):
    print("PASS artifacts/ present (must be eval/run.py output)")
else:
    warnings.append("artifacts/ pending official dev run")
    print("WARN artifacts/ pending official dev run (Docker+HF+GCP)")

print("PACK %s: %d failure(s), %d warning(s)"
      % ("READY-EXCEPT-ARTIFACTS" if not failures else "NOT READY",
         len(failures), len(warnings)))
sys.exit(1 if failures else 0)
