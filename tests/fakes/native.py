#!/usr/bin/env python3
"""Fake Codex or Claude Code CLI, chosen by the name it is run as."""

import json
import os
import re
import subprocess
import sys
import time

a = sys.argv[1:]
name = os.path.basename(sys.argv[0])
if a[:2] in (["login", "status"], ["auth", "status"]):
    out = name in os.environ.get("SIGNED_OUT", "").split(",")
    print(json.dumps({"loggedIn": not out}) if name == "claude" else "Not logged in" if out else "Logged in")
    sys.exit(out)
prompt = sys.stdin.read()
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


def event(**e):
    print(json.dumps(e), flush=True)


if "FAKE_LOST" in os.environ and ("resume" in a or "--resume" in a):  # what the real ones do for an unknown session
    if name == "claude":
        event(type="result", subtype="error_during_execution", is_error=True, num_turns=0, session_id="gone")
    sys.exit("No conversation found with session ID: sess")
event(type="thread.started", thread_id="sess") if name == "codex" else event(type="system", session_id="sess")
review = "independent, read-only code reviewer" in prompt
if review:
    diff = prompt.rpartition("# Diff")[2]
    for f in re.findall(r"complete diff is in (\S+);", prompt):
        diff += open(f).read()
    fix = {"severity": "major", "location": "b", "problem": "p", "fix": "WRITE b fixed"}
    diff = "\n".join(x for x in diff.splitlines() if x[:1] != "-")  # what the change took out is no problem any more
    findings = [fix] if "BADWORK" in diff else [{**fix, "fix": "none"}] if "STUBBORN" in diff else []
    if "NITPICK" in diff:
        findings = [{**fix, "severity": "minor", "fix": "f"}]
    out = json.dumps({"verdict": "PASS", "summary": "s", "findings": findings})
else:
    out = "report"
    for f, text in re.findall(r"WRITE (\S+) (\S+)", prompt):
        open(f, "w").write(text + "\n")
    for files in re.findall(r"left conflicts in: (.*?)\. Resolve", prompt):
        for f in files.split(", "):
            text = open(f).read()
            open(f, "w").write(re.sub(r"(?m)^(<{7}|={7}|>{7}).*\n", "", text))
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
error = None if review else next((x for x in re.findall(rf"BOOM:{name}:([^\n]*)", prompt)), None)
if "DROP" in prompt and "interrupted" not in prompt and not review:  # a connection that fails once
    error = "stream disconnected"
if name == "codex":
    event(type="turn.failed", error={"message": error}) if error else event(type="turn.completed")
    if not error:
        open(a[a.index("-o") + 1], "w").write(out)
else:
    event(
        type="result",
        subtype="success",
        is_error=bool(error),
        result=error or out,
        session_id="sess",
        structured_output=json.loads(out) if review else None,
    )
sys.exit(bool(error))
