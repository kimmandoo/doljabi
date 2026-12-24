"""Turn a task into an agent command line, and its output into a result."""

import contextlib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .common import Fail, git
from .config import (
    active_keys,
    codex_models,
    credentials,
    key_file,
    key_names,
    need_agent,
    registry,
    reviewers,
    secret,
    spec_of,
)
from .models import model_for
from .prompts import VERDICT_FORMAT, VERDICT_SCHEMA

MAX_ARG = 120_000  # bytes; Linux limits one argument to 128 KiB
ACP_CLIENT = str(Path(__file__).resolve().parent / "acp.py")
# Whose model runs the lead, by the variables its tool shell sets.
HOSTS = {
    "ANTIGRAVITY": "google",
    "AGY_": "google",
    "JETSKI": "google",
    "CLAUDECODE": "anthropic",
    "CODEX_SANDBOX": "openai",
    "CODEX_THREAD_ID": "openai",
}


def host_vendor():
    return next((vendor for k in os.environ for prefix, vendor in HOSTS.items() if k.startswith(prefix)), None)


@functools.lru_cache(None)
def signed_out(agent):
    """Whether the CLI itself says that nobody is signed in. False if it cannot tell."""
    spec, b = need_agent(agent)
    if not spec.get("sign_in") or active_keys(spec):
        return False
    try:
        r = subprocess.run(
            [b, *spec["status"]],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            env=child_env({"agent": agent}),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode != 0 and bool(re.search(rb'not logged in|"loggedIn": ?false', r.stdout + r.stderr, re.I))


def how_to_sign_in(agent):
    """What the user can do to let this agent in."""
    spec, b = need_agent(agent)
    ways = [
        f"run {b} {' '.join(spec['sign_in'])}, which opens the user's browser"
        if spec.get("sign_in")
        else f"let the user sign in with the {spec['command'][0]} CLI"
    ]
    if key_names(spec)[1]:
        ways.append(f"key web {agent} --wait for an API key")
    held = [n for n in credentials(os.environ) if n not in child_env({"agent": agent})]
    if held:
        ways.append(f"key use {agent} NAME to let it have {' or '.join(held)} from the environment")
    return ", or ".join(ways)


def ready(agent):
    """An agent that can start right away; the reason as Fail if not."""
    spec, b = need_agent(agent)
    if signed_out(agent):
        raise Fail(f"{agent} is signed out; {how_to_sign_in(agent)}")
    return spec, b


def candidates(names, avoid=None):
    """Those of the agents that can start right away, without the ones whose vendor is to be avoided."""
    out = []
    for x in names:
        if x in registry() and (not avoid or spec_of(x).get("vendor") != avoid):
            with contextlib.suppress(Fail):
                ready(x)
                out.append(x)
    return out


def reviewer_choices(t):
    """Who may review unless someone is named: never the author, nor another agent of its vendor."""
    others = candidates(reviewers(), t.get("vendor"))
    if t["kind"] == "review":  # the user's own changes; the agent of the task is a reviewer already
        return others or candidates(reviewers())
    return [x for x in others if x != t["agent"]]


def agent_fields(st, agent, model=None):
    """Task fields that depend on which agent runs it."""
    spec, b = ready(agent)
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=st.repo)
    return {
        "agent": agent,
        "type": spec["type"],
        "vendor": spec.get("vendor"),
        "bin": b,
        "model": model or model_for(agent),
        "guarded": can_guard(spec),
        "hide_keys": can_hide_keys(spec),
        "protect": [str(st.repo), str(Path(common).resolve()), str(st.root)],
    }


def hide_keys():
    """An agent gets its own key as a variable; the folder also holds everyone else's."""
    # The folder, not the file: saving a key replaces the file, and the new one would show up.
    folder = key_file().parent
    folder.mkdir(parents=True, exist_ok=True)
    return ["bwrap", "--die-with-parent", "--dev-bind", "/", "/", "--tmpfs", str(folder.resolve())]


def guard(t):
    """Make the user's repository and doljabi's records read-only for agents without a sandbox we can rely on."""
    home = str(Path.home().resolve())
    if not t["guarded"] or any(home == p or home.startswith(p.rstrip("/") + "/") for p in t["protect"]):
        return []
    argv = hide_keys()
    for p in t["protect"]:
        argv += ["--ro-bind", p, p]
    return argv + ["--bind" if t["kind"] == "work" else "--ro-bind", t["cwd"], t["cwd"], "--chdir", t["cwd"]]


def shield(t):
    """The guard, or at least hidden keys. Codex and Claude Code limit writes themselves, but not reads."""
    return guard(t) or ([*hide_keys(), "--chdir", t["cwd"]] if t.get("hide_keys") else [])


def can_guard(spec):
    return spec["type"] in ("acp", "exec") and can_hide_keys(spec)


def can_hide_keys(spec):
    return spec.get("guard") is not False and bwrap_works()


@functools.lru_cache(None)
def bwrap_works():
    if not shutil.which("bwrap"):
        return False
    return subprocess.run(["bwrap", "--dev-bind", "/", "/", "true"], capture_output=True).returncode == 0


def child_env(t=None, state=None):
    # Variables that describe the lead's own session stay with the lead.
    drop = (
        "ANTIGRAVITY",
        "AGY_",
        "JETSKI",
        "CLAUDECODE",
        "CLAUDE_CODE_SESSION",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_SSE_PORT",
        "CODEX_SANDBOX",
        "CODEX_THREAD_ID",
    )
    spec = spec_of(t["agent"]) if t else {}
    if spec.get("private_home"):
        # Claude Code aimed at another vendor must not see the user's Anthropic login or settings.
        drop += ("ANTHROPIC_", "CLAUDE_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    if t:  # no agent sees a key meant for another; the user's own checks see everything
        held = set(credentials(env)) - set(spec.get("login_env", []))
        env = {k: v for k, v in env.items() if k not in held}
    for k, v in spec.get("env", {}).items():
        env[k] = secret(v[1:]) if v.startswith("$") else v
    for k in active_keys(spec):
        env[k] = secret(k)
    if spec.get("private_home"):
        env["CLAUDE_CONFIG_DIR"] = str(Path(state) / f"home-{t['agent']}")
    env["DOLJABI_WORKER"] = "1"
    return env


def command(t, d, prompt):
    """(argv, stdin text) for one attempt."""
    n, write, resume, model = t["attempt"], t["kind"] == "work", t.get("session"), t.get("model")
    spec = spec_of(t["agent"])
    if t["kind"] == "review" and t["type"] in ("acp", "exec"):
        prompt += VERDICT_FORMAT + json.dumps(VERDICT_SCHEMA)
    if t["type"] == "acp":
        wrap = shield(t)
        return [sys.executable, ACP_CLIENT], json.dumps(
            {
                "command": [*wrap, t["bin"], *spec["command"][1:]],
                "cwd": t["cwd"],
                "prompt": prompt,
                "session": resume,
                "model": model,
                "write": write,
                "shell": write and bool(spec.get("shell")),
                "plan": not write and not guard(t),
                "read": [str(d)] if t["kind"] == "review" else [],
                "auth": spec.get("auth", []),
            }
        )
    if t["type"] == "exec":
        argv = [t["bin"], *spec["command"][1:], *spec.get("write_args" if write else "read_args", [])]
        if model:
            if not spec.get("model_flag"):
                raise Fail(f"{t['agent']} has no model_flag in its config; set the model in its own CLI")
            argv += [spec["model_flag"], model]
        inline = "{prompt}" in argv
        if inline and len(prompt.encode()) > MAX_ARG:
            full = d / f"full-prompt-{n}.txt"
            full.write_text(prompt)
            prompt = f"Read {full} in full and follow the instructions in it."
        return shield(t) + [prompt if x == "{prompt}" else x for x in argv], "" if inline else prompt
    if t["type"] == "codex":
        argv = [
            *shield(t),
            t["bin"],
            "exec",
            "--json",
            "-s",
            "workspace-write" if write else "read-only",
            "-C",
            t["cwd"],
            "-o",
            str(d / f"last-{n}.txt"),
        ]
        if model:
            argv += ["-m", model]
        if t["kind"] == "review":
            (d / "schema.json").write_text(json.dumps(VERDICT_SCHEMA))
            argv += ["--output-schema", str(d / "schema.json")]
        return argv + (["resume", resume, "-"] if resume else ["-"]), prompt
    # Claude gets no shell: acceptEdits confines edits to the worktree, and checks run in --verify.
    argv = [
        *shield(t),
        t["bin"],
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--tools",
        "Read,Glob,Grep" + (",Edit,Write" if write else ""),
        "--permission-mode",
        "acceptEdits" if write else "dontAsk",
    ]
    if model:
        argv += ["--model", model]
    if t["kind"] == "review":  # a long diff waits in d; a reviewer has no tool that could write there
        argv += ["--add-dir", str(d), "--json-schema", json.dumps(VERDICT_SCHEMA)]
        argv += ["--strict-mcp-config"]  # the user's MCP servers would cost tokens, and some of them can write
    return argv + (["--resume", resume] if resume else []), prompt


def parse(t, d):
    """What the output of an attempt says: session, report, verdict, error, and whether the agent got to work at all."""
    n = t["attempt"]
    session, report, verdict, error, finished, begun = t.get("session"), "", None, None, False, False
    if t["type"] == "exec":
        report = (d / f"events-{n}.jsonl").read_text(errors="replace").strip()
        error = None if report else "agent printed nothing"
        return {"session": None, "report": report, "verdict": find_verdict(report), "error": error, "begun": True}
    with open(d / f"events-{n}.jsonl", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            kind = e.get("type")
            if t["type"] == "codex":
                begun |= kind != "error"
                if kind == "thread.started":
                    session = e.get("thread_id") or session
                elif kind == "item.completed" and (e.get("item") or {}).get("type") == "agent_message":
                    report = e["item"].get("text", "")
                elif kind == "turn.completed":
                    finished = True
                elif kind == "turn.failed":
                    error = (e.get("error") or {}).get("message") or "turn failed"
            elif t["type"] == "acp":
                if kind == "session":
                    session, begun = e["id"], True
                elif kind == "error":
                    error = e["message"]
                elif kind == "result":
                    finished, report = True, e["report"]
                    if e["stop"] != "end_turn":
                        error = f"agent stopped early: {e['stop']}"
            else:
                begun |= kind != "result"
                session = e.get("session_id") or session
                if kind == "result":
                    finished = True
                    report, verdict = e.get("result") or "", e.get("structured_output")
                    if e.get("is_error") or e.get("subtype") != "success":
                        error = report or str(e.get("subtype"))
    if t["type"] == "acp":
        verdict = find_verdict(report)
    if t["type"] == "codex":
        last = d / f"last-{n}.txt"
        if last.exists():
            report = last.read_text(errors="replace") or report
        if t["kind"] == "review":
            with contextlib.suppress(ValueError):
                verdict = json.loads(report)
        if error and "model" in error and "not supported" in error:
            error += " | Listed for this login: " + ", ".join(codex_models())
    if not finished and not error:
        error = "agent ended without a completion event"
    return {"session": session, "report": report, "verdict": verdict, "error": error, "begun": begun}


def find_verdict(text):
    """Last JSON object in the text that has a verdict, fenced or not."""
    found, i, dec = None, text.find("{"), json.JSONDecoder()
    while i >= 0:
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            end = i + 1
        else:
            if isinstance(obj, dict) and "verdict" in obj:
                found = obj
        i = text.find("{", end)
    return found


def verdict_of(v):
    """The verdict in its final form, or None if it is not usable."""
    if not (
        isinstance(v, dict)
        and v.get("verdict") in ("PASS", "NEEDS_FIX")
        and isinstance(v.get("findings"), list)
        and all(isinstance(f, dict) and f.get("severity") in ("blocker", "major", "minor") for f in v["findings"])
    ):
        return None
    found = [{k: str(f.get(k) or "") for k in ("severity", "location", "problem", "fix")} for f in v["findings"]]
    summary = str(v.get("summary") or "")
    if v["verdict"] == "NEEDS_FIX" and not found:
        found = [{"severity": "major", "location": "", "problem": summary or "no reason given", "fix": ""}]
    bad = v["verdict"] == "NEEDS_FIX" or any(f["severity"] != "minor" for f in found)
    return {"verdict": "NEEDS_FIX" if bad else "PASS", "summary": summary, "findings": found}


def wrong_model(error):
    return re.search(
        r"model.{0,60}(not (found|supported|available|exist)|unknown|invalid|does not exist)|(unknown|invalid) model|model selection",
        error,
        re.I,
    )


def diagnose(t, error):
    """(whether simply trying again can help, what the lead can do) after an agent failed."""
    me, agent = t["id"], t["agent"]
    says = functools.partial(re.search, string=error, flags=re.I)
    if says(
        r"usage limit|rate.?limit|quota|too many requests|\b429\b|out of credit|credit balance|insufficient.{0,20}balance"
    ):
        return False, f"a usage limit is reached: tell the user; send {me} --agent OTHER hands the task over"
    if says(r"unauthori[sz]ed|authenticat|not logged in|please (log|sign) ?in|sign in|api.?key|credentials|\b401\b"):
        return False, f"{how_to_sign_in(agent)}; then send {me}"
    if wrong_model(error):
        return False, f"probe {agent} lists its models; let the user pick one, then send {me} --model NAME"
    return "refusal" not in error, f"send {me} lets it continue"
