#!/usr/bin/env python3
"""Fake Codex or Claude Code CLI, chosen by the name it is run as."""

import json
import os
import re
import subprocess
import sys
import time

a = sys.argv[1:]
prompt = sys.stdin.read()
name = os.path.basename(sys.argv[0])
open(os.environ["FAKE_LOG"], "a").write(
    json.dumps(
        {
            "name": name,
            "argv": a,
            "prompt": prompt,
            "leak": "ANTIGRAVITY_X" in os.environ,
            "env": {k: v for k, v in os.environ.items() if k.startswith(("ANTHROPIC_", "CLAUDE_")) or "API_KEY" in k},
        }
    )
    + "\n"
)
review = "independent, read-only code reviewer" in prompt
if review:
    out = json.dumps(
        {
            "verdict": "PASS",
            "summary": "s",
            "findings": [{"severity": "major", "location": "x", "problem": "p", "fix": "f"}]
            if "BADWORK" in prompt
            else [],
        }
    )
else:
    out = "report"
    for f, text in re.findall(r"WRITE (\S+) (\S+)", prompt):
        open(f, "w").write(text + "\n")
    if "HANG" in prompt:
        subprocess.Popen(["sleep", "987"])
        time.sleep(60)
    for f in re.findall(r"READ (\S+)", prompt):
        try:
            out += open(f).read()
        except OSError:
            out += " unreadable"
    if "NEST" in prompt:
        out = subprocess.run([sys.executable, os.environ["CLI"], "status"], capture_output=True, text=True).stdout
fail = "BOOM" in prompt
if name == "codex":
    print(json.dumps({"type": "thread.started", "thread_id": "sess"}))
    print(json.dumps({"type": "turn.failed", "error": {"message": "boom"}} if fail else {"type": "turn.completed"}))
    if not fail:
        open(a[a.index("-o") + 1], "w").write(out)
else:
    print(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": fail,
                "result": out,
                "session_id": "sess",
                "structured_output": json.loads(out) if review else None,
            }
        )
    )
sys.exit(fail)
