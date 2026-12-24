"""Detached process that takes a task as far as it can go without the lead: work, check, review, merge.

Every turn of the lead is paid for with all it has read so far, so it is woken only when there is
something to decide. Each stage skips what already holds for the current commit; a task that was
interrupted can therefore simply be started again.
"""

import contextlib
import fcntl
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import repo
from .adapters import agent_fields, child_env, command, diagnose, parse, reviewer_choices, verdict_of, wrong_model
from .common import Fail, git
from .config import config_file, max_workers, reviewers
from .models import forget
from .prompts import briefing, check_failure, conflict_text, findings_text, go_on, review_brief
from .store import Store, go_on_hint, read_task, save

ENTRY = str(Path(__file__).resolve().parent.parent / "doljabi.py")
PRCTL = None
CHECK_TAIL = 8_000  # characters of a failed check's output for the worker
MAX_DIFF = 100_000  # characters of a diff inside the reviewer's prompt
BUSY = 0.05  # share of one processor core that counts as working
PATIENCE = 4  # a command that computes in silence gets this many times the limit


class End(Exception):
    """The task cannot go on by itself. Carries its status, what went wrong, and what the lead can do."""

    def __init__(self, status, error=None, next=None):
        super().__init__(error or status)
        self.fields = {"status": status, **({"error": error} if error else {}), **({"next": next} if next else {})}


def die_with_parent():
    """Linux: if the supervisor is killed outright, its agent gets SIGTERM too."""
    if PRCTL:
        PRCTL(1, signal.SIGTERM)


def cpu_seconds(root):
    """Processor time used so far by a process and all that it started. 0 where there is no /proc."""
    spent, children = {}, {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError, ValueError, IndexError):
            f = stat.read_text(errors="replace").rpartition(")")[2].split()  # the name before it may contain spaces
            pid = int(stat.parent.name)
            spent[pid] = sum(map(int, f[11:15]))
            children.setdefault(int(f[1]), []).append(pid)
    total, todo = 0, [root]
    while todo:
        pid = todo.pop()
        total += spent.get(pid, 0)
        todo += children.get(pid, [])
    return total / os.sysconf("SC_CLK_TCK")


class Runner:
    """Runs one command at a time, for as long as it shows signs of life."""

    def __init__(self):
        self.stopped = self.stuck = False
        self.pid, self.files = None, ()
        signal.signal(signal.SIGTERM, self.on_term)
        signal.signal(signal.SIGALRM, self.on_alarm)

    def kill(self, sig):
        if self.pid:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.pid, sig)

    def quit(self):
        """Ask the command to exit; the next alarm forces it."""
        self.kill(signal.SIGTERM)
        signal.setitimer(signal.ITIMER_REAL, 5)

    def on_term(self, *_):
        if not self.stopped:
            self.stopped = True
            self.quit()

    def on_alarm(self, *_):
        if self.stopped or self.stuck:
            self.kill(signal.SIGKILL)
        elif not self.pid:
            pass  # it fired just as the command ended
        elif self.lifeless():
            self.stuck = True
            self.quit()
        else:
            signal.setitimer(signal.ITIMER_REAL, self.pause)

    def look(self):
        return [os.fstat(f.fileno()).st_mtime_ns for f in self.files], cpu_seconds(self.pid)

    def lifeless(self):
        """Whether the command has neither printed nor computed anything for as long as it may."""
        now = time.monotonic()  # stands still while the computer sleeps
        printed, used = self.look()
        if printed != self.printed:
            self.spoke = self.alive = now
        elif used - self.used > max(BUSY * (now - self.seen), 0.02):  # a few clock ticks prove nothing
            self.alive = now
        self.printed, self.used, self.seen = printed, used, now
        return now - self.alive >= self.limit or now - self.spoke >= PATIENCE * self.limit

    def run(self, argv, *, cwd, limit, stdin, out, err, env, shell=False):
        """The exit code, or 'stopped' or 'timeout'. Sleeps until the command ends; no polling."""
        if self.stopped:
            return "stopped"
        self.stuck, self.limit, self.pause = False, limit, max(limit / 10, 0.05)
        p = subprocess.Popen(
            argv,
            shell=shell,
            cwd=cwd,
            stdin=stdin,
            stdout=out,
            stderr=err,
            env=env,
            start_new_session=True,
            preexec_fn=die_with_parent,
        )
        self.pid, self.files = p.pid, [f for f in (out, err) if hasattr(f, "fileno")]
        self.spoke = self.alive = self.seen = time.monotonic()
        self.printed, self.used = self.look()
        if self.stopped:  # signalled while starting
            self.quit()
        else:
            signal.setitimer(signal.ITIMER_REAL, self.pause)
        p.wait()
        signal.setitimer(signal.ITIMER_REAL, 0)
        # Sweep the group even on success, so no stray child keeps editing the worktree.
        self.kill(signal.SIGKILL)
        self.pid, self.files = None, ()
        return "stopped" if self.stopped else "timeout" if self.stuck else p.returncode


class Job:
    def __init__(self, d, t, runner):
        self.st, self.d, self.t, self.runner = Store(t["repo"]), d, t, runner
        self.retried = False
        self.unfit = {}  # reviewers that cannot work, for example because they are signed out, and why

    def phase(self, name):
        self.t["phase"] = name
        save(self.d, self.t)

    def place(self):
        """Wait for one of the places that max_workers allows. The kernel frees it when we end, however that happens."""
        while not self.runner.stopped:
            for i in range(max_workers()):
                f = open(self.st.root / f"slot-{i}", "w")
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return f
                except BlockingIOError:
                    f.close()
            time.sleep(0.5)
        raise self.stopped()

    def stopped(self):
        return End("stopped", None, go_on_hint(self.t))

    def go(self):
        t = self.t
        work, adopt, problem = t.pop("work"), t.pop("adopt", False), None
        repo.open_worktree(t)
        if t["kind"] == "review":
            return self.review()
        if work:
            problem = self.work()
        elif adopt and repo.altered(t):  # edits that someone made by hand are part of the work now
            problem = self.commit()
        budget = t.get("fixes") or 0
        while t["kind"] == "work":
            problem = problem or self.check() or self.review() or self.merge()
            if not problem:
                return
            status, t["problem"], then = problem
            if budget <= 0:
                raise End(status, None, then)
            # The worker can act on this by itself; the lead need not spend a turn on relaying it.
            budget, before = budget - 1, t["sha"]
            t["attempt"] += 1
            t["message"], t["why"] = t.pop("problem"), status
            problem = self.work()
            if t["sha"] == before and (not problem or problem[1] == t["message"]):  # another round would not help
                t["problem"] = t["message"]
                raise End(status, "the worker changed nothing in reply; its report says why", then)

    def ask(self, t, d, prompt):
        """Let the agent of t answer. Fills in session and report; returns (verdict, error, whether it got to work)."""
        n, resumed = t["attempt"], t.get("session")
        argv, text = command(t, d, prompt(t))
        (d / f"stdin-{n}.txt").write_text(text)
        with (
            open(d / f"stdin-{n}.txt") as i,
            open(d / f"events-{n}.jsonl", "w") as o,
            open(d / f"stderr-{n}.log", "w") as e,
        ):
            env = child_env(t, self.st.root)
            rc = self.runner.run(argv, cwd=t["cwd"], limit=t["timeout"], stdin=i, out=o, err=e, env=env)
        out = parse(t, d)
        t["session"], t["report"], error = out["session"], out["report"], out["error"]
        if t["kind"] != "work" and repo.altered(t):
            repo.restore(t)
            return None, "a read-only agent changed the worktree; its changes were discarded", True
        if rc == "stopped":
            raise self.stopped()
        if rc or error:
            if resumed and not out["begun"]:
                # Sessions expire, and some agents cannot reopen one. The task can be told again from the start.
                t["session"] = None
                return self.ask(t, d, prompt)
            if rc == "timeout":
                error = f"no sign of life for {t['timeout']} seconds"
            tail = (d / f"stderr-{n}.log").read_text(errors="replace").strip()[-600:]
            error = f"exit {rc}: " + " | ".join(x for x in (error and error[:1500], tail) if x)
            if wrong_model(error):
                forget(t["agent"], t.get("model"))
        return out["verdict"], error, out["begun"]

    def work(self):
        """One attempt by the worker, committed. Returns what it still has to solve before anything else can go on."""
        t = self.t
        for k in ("problem", "report"):
            t.pop(k, None)
        self.phase("work")
        _, error, begun = self.ask(t, self.d, briefing)
        if error:
            again, then = diagnose(t, error)
            if not (again and begun) or self.retried:
                raise End("timeout" if "no sign of life" in error else "failed", error, then)
            self.retried = True  # networks drop, and computers go to sleep; once is worth trying
            t["attempt"] += 1
            t["why"] = "failed"
            t["message"] = go_on(t.get("message"))
            return self.work()
        if t["kind"] != "work":
            return None
        problem = self.commit()
        if not problem and t["sha"] == t["base"]:
            raise End("done", None, f"nothing was changed; the report says why. send {t['id']} a message, or clean it")
        return problem

    def commit(self):
        """Commit what is in the worktree, unless conflicts are still open in it."""
        left = repo.conflicts(self.t, marked=True)
        if left:
            return self.conflict(left)
        repo.checkpoint(self.t)

    def conflict(self, files):
        return "conflict", conflict_text(self.t, files), f"send {self.t['id']} lets the worker resolve the conflicts"

    def check(self):
        """The user's check on the committed work, unless this very commit already passed it."""
        t, cmd = self.t, self.t.get("verify_cmd")
        done = t.get("verify") or {}
        if not cmd or (done.get("sha"), done.get("cmd"), done.get("exit")) == (t["sha"], cmd, 0):
            return None
        self.phase("check")
        log = self.d / f"verify-{t['attempt']}.log"
        with open(log, "w") as o:
            rc = self.runner.run(
                cmd,
                cwd=t["cwd"],
                limit=t["timeout"],
                stdin=subprocess.DEVNULL,
                out=o,
                err=subprocess.STDOUT,
                env=child_env(),
                shell=True,
            )
        repo.restore(t)  # the work is committed; drop what the check itself left behind
        if rc == "stopped":
            raise self.stopped()
        t["verify"] = {"exit": rc, "sha": t["sha"], "cmd": cmd, "tail": log.read_text(errors="replace")[-CHECK_TAIL:]}
        if rc:
            then = f"send {t['id']} lets the worker try again; add advice, or a corrected --verify"
            return "verify_failed", check_failure(t, log), then

    def review(self):
        """A verdict from another vendor's agent, unless this very commit already passed one."""
        t = self.t
        who = t.get("reviewer")
        if who is False or t.get("passed") == t["sha"] or (not who and not reviewers()):
            return None
        if repo.altered(t):  # undoing a reviewer's changes must not hit anybody else's
            raise End("done", "someone changed the worktree", f"send {t['id']} checks and commits those changes")
        tried = []
        for agent in [who] if who else reviewer_choices(t):
            if agent in self.unfit:
                tried.append(self.unfit[agent])
                continue
            for _ in range(2):
                verdict, error, again = self.consult(agent, t.get("reviewer_model") if who else None)
                if verdict or not again:
                    break
            if not verdict:
                if not again:
                    self.unfit[agent] = error
                tried.append(error)
                continue
            t["passed"] = t["sha"] if verdict["verdict"] == "PASS" else None
            t["reviews"].append(verdict)
            save(self.d, t)
            if t["passed"]:
                return None
            then = (
                f"judge the findings: send {t['id']} --findings 1,3 with those that are right; "
                f"if none is, ask the user, then merge {t['id']} --skip-review"
            )
            return "needs_fix", findings_text(verdict["findings"]), then
        if t["kind"] == "review":
            raise End("failed", "; ".join(tried) or "no agent is ready to review", "name another with --agent")
        raise End(
            "done",
            "; ".join(tried) or "no agent of another vendor is ready to review this",
            f"ask the user once: go on without a review (merge {t['id']} --skip-review), "
            f"or let someone else do it (review {t['id']} --agent NAME)? "
            f'"reviewers": [] in {config_file()} turns reviews off for good',
        )

    def consult(self, agent, model):
        """One review by one agent: (verdict, error, whether asking it again can help)."""
        t = self.t
        try:
            fields = agent_fields(self.st, agent, model)
        except Fail as e:
            return None, str(e), False
        rd = self.d / f"review-{len(list(self.d.glob('review-*'))) + 1}"
        rd.mkdir()
        r = {k: t[k] for k in ("id", "title", "cwd", "sha", "timeout")}
        r.update(fields, kind="review", attempt=1)
        save(rd, r)
        t["reviewing"] = {"agent": agent, "type": r["type"], "dir": rd.name}
        if t["kind"] == "review":
            t["agent"] = agent
        self.phase("review")
        since = self.sent_back(agent)
        diff, whole = self.diff(rd, since)
        verdict, error, begun = self.ask(r, rd, lambda _: review_brief(t, diff, whole))
        verdict = verdict_of(verdict)
        if error or not verdict:
            return None, f"{agent}: {error or 'no valid verdict'}", begun and diagnose(r, error or "")[0]
        return {"by": agent, "vendor": r["vendor"], "base": t["base"], "sha": t["sha"], **verdict}, None, False

    def sent_back(self, agent):
        """The commit that this agent has just sent back, if the worker's reply to that is all that is new."""
        last = (self.t["reviews"] or [{}])[-1]
        if (last.get("by"), last.get("base"), last.get("verdict")) == (agent, self.t["base"], "NEEDS_FIX"):
            return last["sha"] if last["sha"] != self.t["sha"] else None

    def diff(self, rd, since=None):
        """(the diff for the reviewer's prompt, the file with the whole change if the prompt has only the news).

        A reviewer that starts over each round keeps finding a little more in code it has already seen. That
        costs a full round every time and rarely turns up anything that matters.
        """
        t, path = self.t, rd / "diff.patch"
        whole = git("diff", t["base"], t["sha"], cwd=t["cwd"])
        text = git("diff", since, t["sha"], cwd=t["cwd"]) if since else whole
        if len(text) >= len(whole):
            text, since = whole, None
        if since or len(text) > MAX_DIFF:
            path.write_text(whole)
        return shorten(text, path) if len(text) > MAX_DIFF else text, path if since else None

    def merge(self):
        t, me = self.t, self.t["id"]
        if not t.get("merge"):
            return None
        if not t.get("sure") and not t.get("verify_cmd") and t.get("passed") != t["sha"]:
            raise End("done", "neither a check nor a review has looked at this", f"ask the user, then merge {me}")
        t["onto"] = t.get("onto") or repo.current_branch(t["repo"])
        if not t["onto"]:
            raise End("done", "the user's checkout is on no branch", f"have them pick one, then merge {me}")
        self.phase("merge")
        for _ in range(5):
            try:
                with self.st.lock():
                    if repo.land(t):
                        return self.tidy()
                if repo.altered(t):
                    raise End("done", "someone changed the worktree", f"send {me} checks and commits those changes")
                files = repo.catch_up(t)
            except Fail as e:
                raise End("done", f"not merged: {e}", f"solve that with the user, then merge {me}")
            save(self.d, t)
            problem = self.conflict(files) if files else self.check()
            if problem:
                return problem
            self.phase("merge")
        raise End("done", f"{t['onto']} keeps changing", f"merge {me} once it is quiet")

    def tidy(self):
        """After the merge only edits made by hand could still be lost."""
        t = self.t
        save(self.d, t)
        try:
            if os.path.isdir(t["cwd"]) and repo.altered(t):
                t["kept"] = f"{t['cwd']} still has edits made by hand; clean {t['id']} --discard deletes them"
            else:
                repo.drop_worktree(t)
        except Fail as e:  # the merge itself is done
            t["kept"] = str(e)


def shorten(diff, path):
    """As many whole files of a long diff as fit. The path is where the reviewer finds the others."""
    parts, room, shown = re.split(r"(?m)^(?=diff --git )", diff), MAX_DIFF, set()
    for i in sorted(range(len(parts)), key=lambda i: len(parts[i])):  # small files first; lock files are huge
        if len(parts[i]) <= room:
            room -= len(parts[i])
            shown.add(i)
    left = [p.splitlines()[0][len("diff --git ") :] for i, p in enumerate(parts) if i not in shown]
    note = f"Too long to show in full. The complete diff is in {path}; read there what is missing here:\n"
    return note + "\n".join(left) + "\n\n" + "".join(p for i, p in enumerate(parts) if i in shown)


def supervise(d):
    global PRCTL
    with contextlib.suppress(ImportError, OSError, AttributeError):
        import ctypes

        PRCTL = ctypes.CDLL(None).prctl
    d = Path(d)
    t = read_task(d)
    runner = Runner()  # listens for a stop from here on
    t["pid"] = os.getpid()
    save(d, t)
    try:
        job = Job(d, t, runner)
        place = job.place()  # held until this process ends  # noqa: F841
        job.go()
        t["status"] = "merged" if t.get("merged") else "done"
    except End as e:
        t.update(e.fields)
    except Exception as e:  # must reach the lead rather than vanish with this process
        t.update(status="failed", error=str(e) if isinstance(e, Fail) else f"{type(e).__name__}: {e}")
        t["next"] = go_on_hint(t)
    if t["kind"] != "work":  # answers leave nothing behind; a follow-up brings the worktree back
        with contextlib.suppress(Fail):
            repo.drop_worktree(t)
    t["ended"] = time.time()
    save(d, t)


def steps(t):
    """The way this task will go, for the live view."""
    if t["kind"] != "work":
        return ["review" if t["kind"] == "review" else "work"]
    who = t.get("reviewer")
    review = who is not False and (who or reviewers())
    ahead = (("work", True), ("check", t.get("verify_cmd")), ("review", review), ("merge", t.get("merge")))
    return [name for name, wanted in ahead if wanted]


def launch(st, d, t, work):
    """Let a detached supervisor carry the task on; with work, its agent goes first. Call with the store lock held."""
    for k, v in (("repo", str(st.repo)), ("reviews", []), ("asked", []), ("attempt", 0), ("run", 0)):
        t.setdefault(k, v)
    for k in ("error", "next", "ended", "pid", "merged", "kept", "reviewing", "why"):
        t.pop(k, None)
    t.update(status="running", phase="queued", started=time.time(), work=work, run=t["run"] + 1)
    t["steps"] = steps(t)
    t["old_reviews"] = len(t["reviews"])  # the live view need not show those again
    t["attempt"] += work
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
