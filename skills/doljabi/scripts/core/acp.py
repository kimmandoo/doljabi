"""Minimal Agent Client Protocol (v1) client: run one prompt, print NDJSON events.

Reads one JSON job on stdin. The agent's permission requests are answered from a
fixed policy, since nobody is there to ask.
"""

import contextlib
import json
import os
import subprocess
import sys
import time

READ = {"read", "search", "think", "fetch"}
WRITE = {"edit", "delete", "move"}
PLAN_MODES = ("plan", "read-only", "readonly", "ask")


class AgentError(Exception):
    pass


def emit(event, **data):
    print(json.dumps({"type": event, **data}, ensure_ascii=False), flush=True)


def flat(options):
    for o in options or []:
        yield from flat(o["options"]) if "options" in o else [o]


class Client:
    def __init__(self, job):
        self.job, self.cwd = job, os.path.realpath(job["cwd"])
        self.next_id, self.tools, self.live = 0, {}, False
        self.text, self.last, self.beaten = [], [], 0
        self.p = subprocess.Popen(
            job["command"],
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            errors="replace",
            bufsize=1,
        )

    def write(self, msg):
        try:
            self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
            self.p.stdin.flush()
        except BrokenPipeError:
            raise AgentError("agent closed the connection")

    def beat(self):
        """Thinking and writing print no event; touching our output shows the supervisor that work goes on."""
        if time.time() - self.beaten > 1:
            self.beaten = time.time()
            with contextlib.suppress(OSError):  # not a file when probing
                os.utime(sys.stdout.fileno())

    def call(self, method, **params):
        self.next_id += 1
        mine = self.next_id
        self.write({"id": mine, "method": method, "params": params})
        for line in self.p.stdout:
            self.beat()
            try:
                m = json.loads(line)
            except ValueError:
                continue  # some CLIs print banners on stdout
            if not isinstance(m, dict):
                continue
            if "method" in m:
                self.incoming(m)
            elif m.get("id") == mine:
                if m.get("error"):
                    e = AgentError(f"{method}: {m['error'].get('message')} {m['error'].get('data') or ''}".strip())
                    e.code = m["error"].get("code")
                    raise e
                return m.get("result") or {}
        raise AgentError(f"agent exited during {method}")

    def incoming(self, m):
        params = m.get("params") or {}
        if m["method"] == "session/update":
            self.update(params.get("update") or {})
        elif "id" in m:
            if m["method"] == "session/request_permission":
                self.write({"id": m["id"], "result": {"outcome": self.permit(params)}})
            else:
                self.write({"id": m["id"], "error": {"code": -32601, "message": "not supported"}})

    def update(self, u):
        kind = u.get("sessionUpdate")
        if kind in ("tool_call", "tool_call_update"):
            known = self.tools.setdefault(u.get("toolCallId"), {})
            known.update({k: v for k, v in u.items() if v is not None})
            if self.live and kind == "tool_call":
                self.last = []
                emit("tool", kind=u.get("kind"), title=u.get("title"))
        elif kind == "agent_message_chunk" and self.live:  # not while old history replays
            text = (u.get("content") or {}).get("text") or ""
            self.text.append(text)
            self.last.append(text)

    def permit(self, params):
        call = params.get("toolCall") or {}
        tool = {**self.tools.get(call.get("toolCallId"), {}), **{k: v for k, v in call.items() if v is not None}}
        allowed = READ | (WRITE if self.job["write"] else set()) | ({"execute"} if self.job["shell"] else set())
        paths = [
            os.path.realpath(os.path.join(self.cwd, x["path"])) for x in tool.get("locations") or [] if x.get("path")
        ]
        roots = [self.cwd]
        if tool.get("kind") in READ:
            roots += map(os.path.realpath, self.job.get("read", []))
        inside = all(any(p == r or p.startswith(r + os.sep) for r in roots) for p in paths)
        ok = tool.get("kind") in allowed and inside
        emit("permission", allowed=ok, kind=tool.get("kind"), title=tool.get("title"))
        want = "allow_once" if ok else "reject_once"
        for o in params.get("options") or []:
            if o.get("kind") == want:
                return {"outcome": "selected", "optionId": o["optionId"]}
        return {"outcome": "cancelled"}

    def open(self):
        """Start or resume a session and return its setup response."""
        init = self.call(
            "initialize", protocolVersion=1, clientCapabilities={}, clientInfo={"name": "doljabi", "version": "0.1.1"}
        )
        if init.get("protocolVersion") != 1:
            raise AgentError(f"unsupported ACP version {init.get('protocolVersion')}")
        caps = init.get("agentCapabilities") or {}
        where = {"cwd": self.cwd, "mcpServers": []}
        method, self.session = "session/new", self.job.get("session")
        if self.session:
            method = (
                "session/resume"
                if "resume" in (caps.get("sessionCapabilities") or {})
                else "session/load"
                if caps.get("loadSession")
                else None
            )
            if not method:
                raise AgentError("this agent cannot resume a session")
            where["sessionId"] = self.session
        try:
            s = self.call(method, **where)
        except AgentError as e:
            if getattr(e, "code", None) != -32000:
                raise
            s = None
            for name in self.sign_ins(init.get("authMethods") or []):
                with contextlib.suppress(AgentError):
                    self.call("authenticate", methodId=name, _meta={"headless": True})
                    s = self.call(method, **where)
                    break
            if s is None:
                raise AgentError(f"{e}. Sign in with the agent's own CLI first")
        self.session = self.session or s["sessionId"]
        return s

    def sign_ins(self, offered):
        """Ways in that need nobody: an existing login, or a key the user gave this agent. Never an interactive one."""
        ids = [a.get("id") for a in offered]
        yield from (a for a in self.job.get("auth", []) if a in ids)
        for a in offered:
            needs = [v.get("name") for v in a.get("vars") or []]
            if a.get("type") == "env_var" and needs and all(os.environ.get(n or "") for n in needs):
                yield a["id"]

    def option(self, s, category):
        return next((o for o in s.get("configOptions") or [] if category in (o.get("category"), o.get("id"))), None)

    def models(self, s):
        o = self.option(s, "model")
        if o:
            return [x["value"] for x in flat(o.get("options"))]
        return [x["modelId"] for x in (s.get("models") or {}).get("availableModels", [])]

    def set_model(self, s, model):
        o, known = self.option(s, "model"), self.models(s)
        if not known:
            raise AgentError("this agent does not offer model selection; set the model in its own config")
        if model not in known:
            raise AgentError(f"unknown model {model}. Available: {', '.join(known[:60])}")
        if o:
            self.call("session/set_config_option", sessionId=self.session, configId=o["id"], value=model)
        else:
            self.call("session/set_model", sessionId=self.session, modelId=model)

    def set_plan_mode(self, s):
        modes = [m["id"] for m in (s.get("modes") or {}).get("availableModes", [])]
        o = self.option(s, "mode")
        values = modes or [x["value"] for x in flat((o or {}).get("options"))]
        mode = next((m for m in PLAN_MODES if m in values), None)
        if mode and modes:
            self.call("session/set_mode", sessionId=self.session, modeId=mode)
        elif mode:
            self.call("session/set_config_option", sessionId=self.session, configId=o["id"], value=mode)


def main():
    job = json.loads(sys.stdin.read())
    try:
        c = Client(job)
        s = c.open()
        if job.get("probe"):
            return emit("models", models=c.models(s))
        emit("session", id=c.session)
        if job.get("model"):
            c.set_model(s, job["model"])
        if job.get("plan"):
            c.set_plan_mode(s)
        c.live = True
        r = c.call("session/prompt", sessionId=c.session, prompt=[{"type": "text", "text": job["prompt"]}])
        emit("result", stop=r.get("stopReason"), report="".join(c.last).strip() or "".join(c.text).strip())
    except (AgentError, OSError, KeyError, TypeError) as e:
        emit("error", message=str(e) if isinstance(e, AgentError) else f"{type(e).__name__}: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
