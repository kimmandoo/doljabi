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

NEEDS_LEAD = 2  # exit code when a task waits for a decision, so that a shell && chain stops there


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Fail(f"{message}. See: {self.prog} --help")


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


def parser():
    p = Parser(prog="doljabi", description="Run other coding agents as supervised workers.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help, waits=False):
        s = sub.add_parser(name, help=help)
        s.set_defaults(fn=fn)
        if waits:
            s.add_argument("--wait", action="store_true", help="return the result, not just the id")
            s.add_argument("--model", help="use this one and remember it (default: the last one used)")
            s.add_argument("--no-watch", action="store_true", help="do not open the live view for the user")
        return s

    fixes = "times the worker is sent back by itself after a failed check, a review with findings or a merge conflict"
    limit = "seconds without output or processor use before a step counts as stuck; working time is not limited"

    s = add(
        "start", c.cmd_start, "work, check, review and merge; the lead is needed only if something is in doubt", True
    )
    s.add_argument("spec", nargs="?", default="-", help="the task: a file, or - for stdin (default)")
    s.add_argument("--agent", help="who does the work (default: the first of workers that is ready)")
    s.add_argument("--title", help="default: the first line of the task")
    s.add_argument("--verify", help="shell command that must pass in the worktree")
    s.add_argument("--no-check", action="store_true", help="only when the project has no check that applies")
    s.add_argument("--read-only", action="store_true", help="answer a question; change nothing")
    s.add_argument("--reviewer", help="who reviews (default: the first of reviewers from another vendor)")
    s.add_argument("--no-review", action="store_true", help="only when the user agrees")
    s.add_argument("--no-merge", action="store_true", help="stop before the merge, for a user who wants to look first")
    s.add_argument(
        "--ignore-changes", action="store_true", help="start although the task names files with local changes"
    )
    s.add_argument("--fixes", type=count, default=3, help=fixes)
    s.add_argument("--timeout", type=seconds, default=c.LIMIT, help=limit)
    s = add("send", c.cmd_send, "let a worker continue, with or without a message, also after its work is merged", True)
    s.add_argument("id")
    s.add_argument("message", nargs="?", help="text, a file, or - for stdin; what is still unsolved is added by itself")
    s.add_argument("--findings", help="send only these findings of the review: all, or numbers such as 1,3")
    s.add_argument("--agent", help="hand the task over to another agent")
    s.add_argument("--verify", help="replace the check command")
    s.add_argument("--fixes", type=count, help=fixes)
    s.add_argument("--timeout", type=seconds, help=limit)
    s = add("review", c.cmd_review, "review a task again, or without id the user's own changes", True)
    s.add_argument("id", nargs="?")
    s.add_argument("--agent")
    s.add_argument("--about", help="what the change is for, or what to look at")
    s.add_argument("--base", help="without id: review everything since this branch or commit")
    s.add_argument("--timeout", type=seconds, help=limit)
    s = add("merge", c.cmd_merge, "finish a task: whatever is missing of check and review, then the merge")
    s.add_argument("id")
    s.add_argument("--skip-review", action="store_true", help="only when the user agrees")
    s = add("wait", c.cmd_wait, "sleep until tasks have ended, and return their results")
    s.add_argument("ids", nargs="*", help="default: all that run or were not reported yet")
    s.add_argument("--timeout", type=seconds, help="return after this many seconds even if some still run")
    s = add("watch", cmd_watch, "live view for a person at a terminal; runs until Ctrl-C")
    s.add_argument("--open", action="store_true", help="show it to the user in a new window, and return at once")
    s.add_argument("--until-idle", action="store_true", help="close some minutes after the last task has ended")
    either = s.add_mutually_exclusive_group()
    either.add_argument("--off", action="store_true", help="from now on, do not open it by itself with a task")
    either.add_argument("--on", action="store_true", help="open it by itself with a task again (default)")
    s.add_argument("--ascii", action="store_true", help="plain symbols, if your font lacks the usual ones")
    s = add("status", c.cmd_status, "list tasks")
    s.add_argument("--all", action="store_true", help="include finished ones")
    s = add("show", c.cmd_show, "the result of a task again, with its worktree and logs")
    s.add_argument("id")
    s = add("diff", c.cmd_diff, "diff of a task")
    s.add_argument("id")
    s.add_argument("paths", nargs="*", help="only these files")
    s = add("stop", c.cmd_stop, "stop running tasks; their worktrees are kept")
    s.add_argument("ids", nargs="+", metavar="id")
    s = add("clean", c.cmd_clean, "remove worktrees and branches of tasks")
    s.add_argument("ids", nargs="+", metavar="id")
    s.add_argument("--discard", action="store_true", help="also delete unmerged work")
    add("doctor", c.cmd_doctor, "show which agents can be used")
    s = add("probe", c.cmd_probe, "open a session with an agent and list its models")
    s.add_argument("agent")
    s.add_argument("filter", nargs="?", help="only models whose name contains this")
    s.add_argument("--timeout", type=seconds, default=180)  # the first start of some CLIs downloads them
    s = add("model", c.cmd_model, "which models the next task uses; the user confirms them once per conversation")
    s.add_argument(
        "words", nargs="*", help="[AGENT...], keep [AGENT...], or use AGENT NAME [AGENT NAME...]; NAME may be default"
    )
    s = add("key", c.cmd_key, "save, list or remove API keys (values are never printed)")
    s.add_argument("action", choices=["web", "wait", "use", "set", "list", "unset"])
    s.add_argument("name", nargs="?", help="agent, such as glm, or variable, such as ZAI_API_KEY")
    s.add_argument("choice", nargs="*", help="for use: login, or the variables this agent should get")
    s.add_argument("--wait", action="store_true", help="for web: return once the key is saved")
    s.add_argument("--timeout", type=seconds, help="for wait")
    return p


def main():
    if sys.argv[1:2] == ["_supervise"]:
        return supervise(sys.argv[2])
    if sys.argv[1:2] == ["_keyserver"]:
        from .keyserver import serve

        return serve(sys.argv[2], sys.argv[3])
    try:
        if os.environ.get("DOLJABI_WORKER"):
            raise Fail("workers cannot start or manage other agents")
        a = parser().parse_args()
        out = a.fn(None if a.cmd == "key" else Store(), a)
    except (Fail, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        sys.exit(1)
    if out is not None:  # watch prints for people, not JSON
        # Indentation is for people; for a lead agent it is only more tokens.
        style = {"indent": 1} if sys.stdout.isatty() else {"separators": (",", ":")}
        print(json.dumps({"ok": True, **out}, ensure_ascii=False, **style))
        if any(t.get("next") for t in out.get("finished", [])):
            sys.exit(NEEDS_LEAD)
