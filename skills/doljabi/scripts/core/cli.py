"""Command-line interface."""

import argparse
import json
import os
import sys

from . import commands as c
from .common import Fail
from .store import Store
from .supervisor import supervise
from .watch import cmd_watch


def seconds(s):
    n = int(s)
    if n <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return n


def count(s):
    n = int(s)
    if n < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return n


def main():
    if sys.argv[1:2] == ["_supervise"]:
        return supervise(sys.argv[2])
    if sys.argv[1:2] == ["_keyserver"]:
        from .keyserver import serve

        return serve(sys.argv[2])
    p = argparse.ArgumentParser(prog="doljabi", description="Run other coding agents as supervised workers.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help, tid=False):
        s = sub.add_parser(name, help=help)
        s.set_defaults(fn=fn)
        if tid:
            s.add_argument("id")
        return s

    s = add("key", c.cmd_key, "save, list or remove API keys (values are never printed)")
    s.add_argument("action", choices=["web", "wait", "use", "set", "list", "unset"])
    s.add_argument(
        "name",
        nargs="?",
        help="agent, such as glm, or variable, such as ZAI_API_KEY",
    )
    s.add_argument("choice", nargs="*", help="for use: login, or the variables this agent should get")
    s.add_argument("--timeout", type=seconds, default=660, help="for wait")
    add("doctor", c.cmd_doctor, "show which agents can be used")
    s = add("probe", c.cmd_probe, "open a session with an agent and list its models")
    s.add_argument("agent")
    s.add_argument("filter", nargs="?", help="only models whose name contains this")
    s = add("start", c.cmd_start, "start a worker in a new worktree")
    s.add_argument("spec", help="file with the task text, or - for stdin")
    s.add_argument("--agent", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--verify", help="shell command that must pass in the worktree")
    s.add_argument("--read-only", action="store_true", help="answer a question; change nothing")
    s.add_argument("--fixes", type=count, default=0, help="times the worker may retry by itself when --verify fails")
    s.add_argument("--wait", action="store_true", help="return the result, not just the id")
    s.add_argument("--model")
    s.add_argument(
        "--timeout",
        type=seconds,
        default=1800,
        help="seconds without any output before it counts as stuck; working time is not limited",
    )
    s = add("send", c.cmd_send, "continue a worker's session with a follow-up", True)
    s.add_argument("message", nargs="?", help="file, or - for stdin; the output of a failed check is added by itself")
    s.add_argument("--findings", help="also send findings of the latest review: all, or numbers such as 1,3")
    s.add_argument("--fixes", type=count, default=None, help="times the worker may retry by itself when --verify fails")
    s.add_argument("--wait", action="store_true", help="return the result, not just the id")
    s.add_argument("--verify", help="replace the verify command")
    s.add_argument("--model")
    s = add("review", c.cmd_review, "have another vendor's agent review the work", True)
    s.add_argument("--wait", action="store_true", help="return the result, not just the id")
    s.add_argument("--agent")
    s.add_argument("--model")
    s.add_argument("--timeout", type=seconds, default=900)
    s = add("wait", c.cmd_wait, "block until any given task ends (default: all running)")
    s.add_argument("ids", nargs="*")
    s.add_argument("--all", action="store_true", help="wait for every task")
    s.add_argument("--timeout", type=seconds, help="return after this many seconds even if nothing ended")
    s = add("watch", cmd_watch, "live view for a person at a terminal; runs until Ctrl-C")
    s.add_argument("--ascii", action="store_true", help="plain symbols, if your font lacks the usual ones")
    s = add("status", c.cmd_status, "list tasks")
    s.add_argument("--all", action="store_true", help="include merged and cleaned")
    add("show", c.cmd_show, "report, review, checks and diff stat", True)
    s = add("diff", c.cmd_diff, "diff of a work task", True)
    s.add_argument("paths", nargs="*", help="only these files")
    add("stop", c.cmd_stop, "stop a running agent; its worktree is kept", True)
    s = add("merge", c.cmd_merge, "merge checked and reviewed work into the current branch", True)
    s.add_argument("--skip-review", action="store_true", help="only when the user agrees")
    s.add_argument("--keep", action="store_true", help="keep the worktree and branch")
    s = add("clean", c.cmd_clean, "remove a task's worktree and branch", True)
    s.add_argument("--discard", action="store_true", help="also delete unmerged work")
    a = p.parse_args()
    try:
        if os.environ.get("DOLJABI_WORKER"):
            raise Fail("workers cannot start or manage other agents")
        out = a.fn(None if a.cmd == "key" else Store(), a)
        if out is not None:  # watch prints for people, not JSON
            # Indentation is for people; for a lead agent it is only more tokens.
            style = {"indent": 1} if sys.stdout.isatty() else {"separators": (",", ":")}
            print(json.dumps({"ok": True, **out}, ensure_ascii=False, **style))
    except (Fail, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        sys.exit(1)
