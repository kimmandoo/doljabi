"""Detached process that runs one attempt, then checks and records it."""

import contextlib
import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .adapters import child_env, command, parse, valid_verdict
from .common import GIT_NO_HOOKS, Fail, git
from .config import max_workers
from .prompts import check_failure, restate
from .store import read_task, save

ENTRY = str(Path(__file__).resolve().parent.parent / "doljabi.py")
PRCTL = None


def die_with_parent():
    """Linux: if the supervisor is killed outright, its agent gets SIGTERM too."""
    if PRCTL:
        PRCTL(1, signal.SIGTERM)


def supervise(d):
    global PRCTL
    with contextlib.suppress(ImportError, OSError, AttributeError):
        import ctypes

        PRCTL = ctypes.CDLL(None).prctl
    d = Path(d)
    halt = {"reason": None, "pid": None, "files": ()}

    def kill(sig):
        if halt["pid"]:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(halt["pid"], sig)

    def quiet_left():
        """Seconds until the running step counts as stuck: any output starts the time again."""
        last = max(os.fstat(f.fileno()).st_mtime for f in halt["files"])
        return last + t["timeout"] - time.time()

    def on_signal(sig, _):
        if sig == signal.SIGALRM and halt["reason"] is None and halt["files"] and quiet_left() > 0:
            signal.setitimer(signal.ITIMER_REAL, max(quiet_left(), 0.05))  # still working, however long it takes
            return
        # First signal: ask the group to exit and allow 5 seconds. Alarm after that: force it.
        if halt["reason"] is None:
            halt["reason"] = "stopped" if sig == signal.SIGTERM else "timeout"
            kill(signal.SIGTERM)
            signal.setitimer(signal.ITIMER_REAL, 5)
        elif sig == signal.SIGALRM:
            kill(signal.SIGKILL)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGALRM, on_signal)
    t = read_task(d)
    t["pid"] = os.getpid()
    save(d, t)

    def run(argv, stdin, out, err, shell=False, env=None):
        """Return an exit code, or 'stopped' / 'timeout'. Sleeps until the child exits; no polling."""
        if halt["reason"]:
            return halt["reason"]
        p = subprocess.Popen(
            argv,
            shell=shell,
            cwd=t["cwd"],
            stdin=stdin,
            stdout=out,
            stderr=err,
            env=env or child_env(),
            start_new_session=True,
            preexec_fn=die_with_parent,
        )
        halt["pid"] = p.pid
        if halt["reason"]:  # signalled while starting
            kill(signal.SIGTERM)
        else:
            halt["files"] = [f for f in (out, err) if hasattr(f, "fileno")]
            signal.setitimer(signal.ITIMER_REAL, t["timeout"])
        p.wait()
        signal.setitimer(signal.ITIMER_REAL, 0)
        halt["files"] = ()
        # Sweep the group even on success, so no stray child keeps editing the worktree.
        kill(signal.SIGKILL)
        halt["pid"] = None
        return halt["reason"] or p.returncode

    def attempt():
        n = t["attempt"]
        argv, text = command(t, d)
        (d / f"stdin-{n}.txt").write_text(text)
        with (
            open(d / f"stdin-{n}.txt") as i,
            open(d / f"events-{n}.jsonl", "w") as o,
            open(d / f"stderr-{n}.log", "w") as e,
        ):
            rc = run(argv, i, o, e, env=child_env(t, d.parent.parent))
        t["session"], t["report"], verdict, error = parse(t, d)
        tampered = t["kind"] != "work" and (
            git("rev-parse", "HEAD", cwd=t["cwd"]) != t["sha"] or git("status", "--porcelain", cwd=t["cwd"])
        )
        if tampered:
            git("reset", "--hard", "-q", t["sha"], cwd=t["cwd"])
            git("clean", "-fdq", cwd=t["cwd"])
        if rc in ("stopped", "timeout"):
            t["status"] = rc
            if rc == "timeout":
                t["error"] = f"the agent showed no activity for {t['timeout']} seconds; send continues its session"
        elif tampered:
            t["status"], t["error"] = "failed", "a read-only agent changed the worktree; its changes were discarded"
        elif rc or error:
            tail = (d / f"stderr-{n}.log").read_text(errors="replace")[-1500:].strip()
            t["status"], t["error"] = "failed", f"exit {rc}: {error or tail}"
        elif t["kind"] == "review":
            if valid_verdict(verdict):
                t["status"], t["review"] = "done", verdict
                if any(f.get("severity") in ("blocker", "major") for f in verdict["findings"]):
                    verdict["verdict"] = "NEEDS_FIX"
            else:
                t["status"], t["error"] = "failed", "reviewer returned no valid verdict"
        else:
            if t["kind"] == "work":
                checkpoint(t)
                if t["verify_cmd"]:
                    t["phase"] = "verify"
                    save(d, t)
                    with open(d / f"verify-{n}.log", "w") as o:
                        vrc = run(t["verify_cmd"], subprocess.DEVNULL, o, subprocess.STDOUT, shell=True)
                    tail = (d / f"verify-{n}.log").read_text(errors="replace")[-3000:]
                    t["verify"] = {"exit": vrc, "sha": t["sha"], "tail": tail}
                    # The work is committed; drop what the check itself left behind.
                    git("reset", "--hard", "-q", t["sha"], cwd=t["cwd"])
                    git("clean", "-fdq", cwd=t["cwd"])
                    if vrc in ("stopped", "timeout"):
                        t["status"] = vrc
                        if vrc == "timeout":
                            t["error"] = (
                                f"the check printed nothing for {t['timeout']} seconds; the work itself is committed"
                            )
                    elif vrc:
                        t["status"] = "verify_failed"
            if t["status"] == "running":
                t["status"] = "done"

    try:
        attempt()
        for _ in range(t.get("fixes") or 0):
            # The worker can act on its own check output; the lead need not spend a turn on relaying it.
            if t["status"] != "verify_failed":
                break
            before = t["sha"]
            prompt = restate(t, check_failure(t))
            t.pop("phase", None)
            t.pop("verify")
            t.update(status="running", attempt=t["attempt"] + 1)
            (d / f"prompt-{t['attempt']}.txt").write_text(prompt)
            save(d, t)
            attempt()
            if t["sha"] == before:
                break  # no change, so another round would not help either
    except Exception as e:  # must reach the lead rather than vanish with this process
        t["status"], t["error"] = "failed", f"{type(e).__name__}: {e}"
    t.pop("phase", None)
    t["ended"] = time.time()
    save(d, t)


def checkpoint(t):
    wt = t["cwd"]
    git("add", "-A", cwd=wt)
    if git("diff", "--cached", "--quiet", cwd=wt, check=False).returncode:
        git(
            *GIT_NO_HOOKS,
            "commit",
            "--no-verify",
            "-q",
            "-m",
            f"{t['title']}\n\ndoljabi {t['id']} attempt {t['attempt']} ({t['agent']})",
            cwd=wt,
        )
    t["sha"] = git("rev-parse", "HEAD", cwd=wt)


def launch(st, d, t, prompt):
    """Start one attempt in a detached supervisor. Call with the store lock held."""
    if sum(x["status"] == "running" for x in st.all()) >= max_workers():
        raise Fail(f"{max_workers()} agents are already running; wait for one first")
    for k in ("error", "report", "verify", "ended", "pid"):
        t.pop(k, None)
    t.update(status="running", attempt=t.get("attempt", 0) + 1, started=time.time())
    (d / f"prompt-{t['attempt']}.txt").write_text(prompt)
    with open(d / "run.lock", "a") as lk, open(d / "supervisor.log", "a") as log:
        fcntl.flock(lk, fcntl.LOCK_EX)  # a waiter may hold it for an instant
        save(d, t)
        subprocess.Popen(
            [sys.executable, ENTRY, "_supervise", str(d)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            cwd="/",
            start_new_session=True,
            pass_fds=(lk.fileno(),),
        )
