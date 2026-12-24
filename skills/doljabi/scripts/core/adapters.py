"""Turn a task into an agent command line, and its output into a result."""

import contextlib
import functools
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .common import Fail
from .config import active_keys, codex_models, is_key, key_file, secret, spec_of
from .prompts import VERDICT_FORMAT, VERDICT_SCHEMA

MAX_ARG = 120_000  # bytes; Linux limits one argument to 128 KiB
ACP_CLIENT = str(Path(__file__).resolve().parent / "acp.py")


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
        env = {k: v for k, v in env.items() if not is_key(k) or k in spec.get("login_env", [])}
    for k, v in spec.get("env", {}).items():
        env[k] = secret(v[1:]) if v.startswith("$") else v
    for k in active_keys(spec):
        env[k] = secret(k)
    if spec.get("private_home"):
        env["CLAUDE_CONFIG_DIR"] = str(Path(state) / f"home-{t['agent']}")
    env["DOLJABI_WORKER"] = "1"
    return env


def command(t, d):
    """(argv, stdin text) for one attempt."""
    n, write, resume, model = t["attempt"], t["kind"] == "work", t.get("session"), t.get("model")
    spec = spec_of(t["agent"])
    prompt = (d / f"prompt-{n}.txt").read_text()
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
    if t["kind"] == "review":
        argv += ["--json-schema", json.dumps(VERDICT_SCHEMA)]
    return argv + (["--resume", resume] if resume else []), prompt


def parse(t, d):
    """Read the attempt's event stream into (session, report, verdict, error)."""
    n = t["attempt"]
    session, report, verdict, error, finished = t.get("session"), "", None, None, False
    if t["type"] == "exec":
        report = (d / f"events-{n}.jsonl").read_text(errors="replace").strip()
        return None, report, find_verdict(report), None if report else "agent printed nothing"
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
                    session = e["id"]
                elif kind == "error":
                    error = e["message"]
                elif kind == "result":
                    finished, report = True, e["report"]
                    if e["stop"] != "end_turn":
                        error = f"agent stopped early: {e['stop']}"
            else:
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
            error += " | Retry with --model. Listed for this login: " + ", ".join(codex_models())
    if not finished and not error:
        error = "agent ended without a completion event"
    return session, report, verdict, error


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


def valid_verdict(v):
    return (
        isinstance(v, dict)
        and v.get("verdict") in ("PASS", "NEEDS_FIX")
        and isinstance(v.get("findings"), list)
        and all(isinstance(f, dict) and f.get("severity") in ("blocker", "major", "minor") for f in v["findings"])
    )
