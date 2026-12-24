#!/usr/bin/env python3
"""Fake agent speaking the Agent Client Protocol."""

import json
import os
import re
import sys
import time


def out(m):
    print(json.dumps({"jsonrpc": "2.0", **m}), flush=True)


def up(**u):
    out({"method": "session/update", "params": {"sessionId": "s1", "update": u}})


def say(t):
    up(sessionUpdate="agent_message_chunk", content={"type": "text", "text": t})


def ask(kind, path=None):
    up(sessionUpdate="tool_call", toolCallId="c", title=kind, kind=kind, locations=[{"path": path}] if path else [])
    out(
        {
            "id": 900,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "c"},
                "options": [
                    {"optionId": "y", "name": "", "kind": "allow_once"},
                    {"optionId": "n", "name": "", "kind": "reject_once"},
                ],
            },
        }
    )
    return json.loads(sys.stdin.readline())["result"]["outcome"].get("optionId") == "y"


print("banner, not json")
log = {"name": "acp", "argv": sys.argv[1:], "calls": [], "leak": "ANTIGRAVITY_X" in os.environ}
authed = "NOAUTH" not in os.environ
for line in sys.stdin:
    m = json.loads(line)
    p = m.get("params", {})
    log["calls"].append([m["method"], p])
    res = {}
    if m["method"] == "initialize":
        res = {
            "protocolVersion": 1,
            "agentCapabilities": {"loadSession": True},
            "authMethods": [
                {"id": "browser", "type": "terminal"},
                {"id": "cached_token"},
                {"id": "by-key", "type": "env_var", "vars": [{"name": "MCODE_PROVIDER_API_KEY"}]},
            ],
        }
    elif m["method"] == "authenticate":
        authed = p["methodId"] != "browser"
    elif m["method"] in ("session/new", "session/load"):
        if not authed:
            out({"id": m["id"], "error": {"code": -32000, "message": "Authentication required"}})
            continue
        if m["method"] == "session/load":
            if "FAKE_LOST" in os.environ:
                out({"id": m["id"], "error": {"code": -32002, "message": "Resource not found: s1"}})
                continue
            say("OLD HISTORY")
        res = {
            "sessionId": "s1",
            "configOptions": [
                {
                    "id": "model",
                    "category": "model",
                    "type": "select",
                    "currentValue": "m1",
                    "options": [{"group": "g", "options": [{"value": "m1"}, {"value": "m2"}]}],
                }
            ],
        }
    elif m["method"] == "session/prompt":
        t = p["prompt"][0]["text"]
        say("thinking aloud ")
        if "independent, read-only code reviewer" in t:
            if "TAMPER" in t:
                try:
                    open("evil", "w").write("x")
                except OSError as e:
                    say(str(e))
            say('Sure:\n```json\n{"verdict": "PASS", "summary": "s", "findings": []}\n```')
        else:
            for f, x in re.findall(r"WRITE (\S+) (\S+)", t):
                if ask("edit", os.path.abspath(f)):
                    open(f, "w").write(x + "\n")
            for f in re.findall(r"ESCAPE (\S+)", t):
                try:
                    open(f, "w").write("x")
                    say("escaped ")
                except OSError:
                    say("blocked ")
            for _ in range(4 if "THINK" in t else 0):
                time.sleep(0.5)
                say("hm ")
            if "SHELL" in t:
                say("shell=%s " % ask("execute"))
            if "OUTSIDE" in t:
                say("outside=%s " % ask("edit", "/etc/passwd"))
            say("final report")
        res = {"stopReason": "refusal" if "REFUSE" in t else "end_turn"}
        open(os.environ["FAKE_LOG"], "a").write(json.dumps(log) + "\n")
    out({"id": m["id"], "result": res})
