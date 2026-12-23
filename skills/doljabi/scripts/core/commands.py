"""One function per subcommand; each returns the JSON to print."""

import contextlib
import fcntl
import getpass
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .adapters import ACP_CLIENT, can_guard, child_env, guard
from .common import GIT_NO_HOOKS, Fail, git
from .config import (
    codex_models,
    find_bin,
    key_file,
    key_names,
    max_workers,
    missing_env,
    need_agent,
    registry,
    reviewers,
    saved_keys,
    set_key,
    unset_key,
)
from .prompts import READ_RULES, REVIEW_RULES, WORK_RULES
from .store import alive, new_task, read_task, save
from .supervisor import launch

MAX_INLINE_DIFF = 100_000  # bytes


def brief(t):
    out = {
        k: t[k]
        for k in ("id", "kind", "agent", "model", "title", "status", "phase", "attempt", "target", "error")
        if t.get(k)
    }
    out["seconds"] = round((t.get("ended") or time.time()) - t["started"])
    if t.get("review"):
        out["verdict"] = t["review"]["verdict"]
    if t.get("verify"):
        out["verify_exit"] = t["verify"]["exit"]
    return out


def read_text(arg):
    text = sys.stdin.read() if arg == "-" else Path(arg).read_text()
    if not text.strip():
        raise Fail("the task text is empty")
    return text


def idle_target(st, tid):
    t = st.load(tid)
    if t["kind"] != "work":
        raise Fail(f"{tid} is a {t['kind']} task, not a work task")
    if t["status"] in ("running", "merged", "cleaned"):
        raise Fail(f"{tid} is {t['status']}")
    for r in st.all():
        if r.get("target") == tid and r["status"] == "running":
            raise Fail(f"{r['id']} is still reviewing {tid}")
    return t


def agent_fields(st, agent, model):
    """Task fields that depend on which agent runs it."""
    spec, b = need_agent(agent)
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=st.repo)
    return {
        "agent": agent,
        "type": spec["type"],
        "vendor": spec.get("vendor"),
        "bin": b,
        "model": model or spec.get("model"),
        "guarded": can_guard(spec),
        "protect": [str(st.repo), str(Path(common).resolve()), str(st.root)],
    }


def unguarded(t):
    if t["type"] in ("acp", "exec") and not guard(t):
        return "no sandbox: this agent runs with your full permissions; install bubblewrap to protect the repository"


def cmd_doctor(st, a):
    ready, unavailable = {}, {}
    for agent, spec in registry().items():
        b, lack = find_bin(agent, spec), missing_env(spec)
        if not b or lack:
            unavailable[agent] = (
                f"needs an API key: user runs `doljabi.py key set {lack[0]}` in a terminal"
                if b
                else spec.get("npm") or f"{spec['command'][0]} not on PATH"
            )
            continue
        ready[agent] = {
            "vendor": spec["vendor"] if spec.get("vendor") else "depends on model",
            "via": spec["type"],
            "bin": b,
            "default_model": spec.get("model"),
        }
        if spec["type"] in ("acp", "exec"):
            ready[agent]["guarded"] = can_guard(spec)
    return {
        "ready": ready,
        "unavailable": unavailable,
        "reviewers": reviewers(),
        "max_workers": max_workers(),
        "state": str(st.root),
        "next": "probe AGENT opens a session and lists its models",
    }


def cmd_key(st, a):
    """Manage API keys. Values are never printed."""
    if a.action == "list":
        used = {}
        for agent, spec in registry().items():
            required, optional = key_names(spec)
            for n in required + optional:
                used.setdefault(n, {"agents": [], "required": False})["agents"].append(agent)
                used[n]["required"] |= n in required
        saved = saved_keys()
        names = sorted(set(used) | set(saved))
        keys = {}
        for n in names:
            where = "environment" if os.environ.get(n) else "key file" if n in saved else None
            keys[n] = {"set": where or False, **used.get(n, {"agents": []})}
        return {"keys": keys, "file": str(key_file())}
    if not a.name:
        raise Fail(f"key {a.action} needs a NAME, for example ZAI_API_KEY")
    if a.action == "unset":
        unset_key(a.name)
        return {"removed": a.name}
    if a.action == "web":
        p = subprocess.Popen(
            [sys.executable, os.path.abspath(sys.argv[0]), "_keyserver", a.name],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            text=True,
        )
        line = p.stdout.readline()
        if not line:
            raise Fail("could not start the local key form")
        return {
            "url": json.loads(line)["url"],
            "next": "tell the user to open this URL in a browser and enter the key there (valid 10 minutes), "
            "then run key list to confirm",
        }
    if sys.stdin.isatty():
        value = getpass.getpass(f"{a.name} (input is hidden): ").strip()
    else:
        value = sys.stdin.read().strip()
    set_key(a.name, value)
    return {"saved": a.name, "file": str(key_file()), "next": "run doctor to see which agents are ready"}


def cmd_probe(st, a):
    spec, b = need_agent(a.agent)
    t = {"agent": a.agent}
    if spec["type"] == "acp":
        job = {"command": [b, *spec["command"][1:]], "cwd": str(st.root), "probe": True, "auth": spec.get("auth", [])}
        p = subprocess.Popen(
            [sys.executable, ACP_CLIENT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=child_env(t, st.root),
            start_new_session=True,
        )
        try:
            out, _ = p.communicate(json.dumps(job), timeout=45)
        except subprocess.TimeoutExpired:
            raise Fail(f"{a.agent} did not answer within 45 seconds")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
        last = json.loads(out.splitlines()[-1]) if out.strip() else {"message": "no answer"}
        if last.get("type") != "models":
            raise Fail(f"{a.agent}: {last.get('message')}")
        return {
            "agent": a.agent,
            "opens_session": True,
            "models": last["models"],
            "note": "a few CLIs open a session before checking the login; the first task shows for sure",
        }
    if spec.get("private_home") or spec["type"] == "exec":
        return {"agent": a.agent, "logged_in": "not checked", "default_model": spec.get("model")}
    args = ["login", "status"] if spec["type"] == "codex" else ["auth", "status"]
    try:
        r = subprocess.run(
            [b, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env=child_env(t, st.root)
        )
    except subprocess.TimeoutExpired:
        raise Fail(f"{a.agent} did not answer within 30 seconds")
    return {
        "agent": a.agent,
        "logged_in": r.returncode == 0,
        "models": codex_models() if spec["type"] == "codex" else "aliases such as opus, sonnet, haiku",
    }


def cmd_start(st, a):
    text = read_text(a.spec)
    fields = agent_fields(st, a.agent, a.model)
    if git("rev-parse", "--verify", "-q", "HEAD", cwd=st.repo, check=False).returncode:
        raise Fail("the repository has no commits; workers need a commit to branch from")
    for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        if git("var", who, cwd=st.repo, check=False).returncode:
            raise Fail("git has no user identity here; ask the user to set git config user.name and user.email")
    if a.read_only and a.verify:
        raise Fail("--verify applies to work tasks, not --read-only")
    with st.lock():
        base = git("rev-parse", "HEAD", cwd=st.repo)
        d, t = new_task(
            st,
            kind="ask" if a.read_only else "work",
            title=a.title,
            **fields,
            spec=text,
            base=base,
            sha=base,
            verify_cmd=a.verify,
            timeout=a.timeout,
        )
        wt = d / "worktree"
        t.update(cwd=str(wt), branch=f"doljabi/{t['id']}-{base[:7]}")
        try:
            git(*GIT_NO_HOOKS, "worktree", "add", "-q", "-b", t["branch"], str(wt), base, cwd=st.repo)
            launch(st, d, t, (READ_RULES if a.read_only else WORK_RULES) + text)
        except Exception:
            git("worktree", "remove", "--force", str(wt), cwd=st.repo, check=False)
            git("branch", "-D", t["branch"], cwd=st.repo, check=False)
            shutil.rmtree(d)
            raise
    out = {"started": brief(t), "worktree": t["cwd"]}
    warnings = [
        unguarded(t),
        "uncommitted changes in the main checkout are not visible to this worker"
        if git("status", "--porcelain", cwd=st.repo)
        else None,
    ]
    if any(warnings):
        out["warnings"] = [w for w in warnings if w]
    return out


def cmd_send(st, a):
    text = read_text(a.message)
    with st.lock():
        t = idle_target(st, a.id)
        t.update(agent_fields(st, t["agent"], a.model or t.get("model")))
        if a.verify:
            t["verify_cmd"] = a.verify
        # Without a session, the agent has no memory of the task, so restate it.
        prompt = text if t.get("session") else WORK_RULES + t["spec"] + "\n\n# Follow-up\n" + text
        launch(st, st.dir(a.id), t, prompt)
    return {"started": brief(t)}


def cmd_review(st, a):
    with st.lock():
        t = idle_target(st, a.id)
        if t["status"] != "done":
            raise Fail(f"{a.id} is {t['status']}; only done work can be reviewed")
        if t["sha"] == t["base"]:
            raise Fail(f"{a.id} changed nothing")
        # Undoing a reviewer's changes resets the worktree, so nobody else's edits may be in it.
        if git("rev-parse", "HEAD", cwd=t["cwd"]) != t["sha"] or git("status", "--porcelain", cwd=t["cwd"]):
            raise Fail(
                f"the worktree of {a.id} changed since its last attempt; use send to check and commit the changes"
            )
        agent = a.agent
        if not agent:
            reg = registry()
            agent = next(
                (
                    x
                    for x in reviewers()
                    if x in reg
                    and x != t["agent"]
                    and reg[x].get("vendor") != t["vendor"]
                    and find_bin(x, reg[x])
                    and not missing_env(reg[x])
                ),
                None,
            )
        if not agent:
            raise Fail("no reviewer from another vendor is ready; name one the user accepts with --agent")
        fields = agent_fields(st, agent, a.model)
        diff = git("diff", t["base"], t["sha"], cwd=t["cwd"])
        if len(diff.encode()) > MAX_INLINE_DIFF:
            diff = "The diff is too large to inline. Read every changed file listed here in full:\n" + git(
                "diff", "--stat=200", t["base"], t["sha"], cwd=t["cwd"]
            )
        d, r = new_task(
            st,
            kind="review",
            title=f"Review {a.id}",
            **fields,
            target=a.id,
            sha=t["sha"],
            cwd=t["cwd"],
            timeout=a.timeout,
        )
        try:
            launch(st, d, r, f"{REVIEW_RULES}\n# Task given to the author\n{t['spec']}\n\n# Diff\n{diff}\n")
        except Exception:
            shutil.rmtree(d)
            raise
    known = r["vendor"] and t["vendor"]
    out = {
        "started": brief(r),
        "cross_vendor": r["vendor"] != t["vendor"] if known else "unknown: compare the models used",
    }
    if unguarded(r):
        out["warnings"] = [unguarded(r)]
    return out


def cmd_wait(st, a):
    ids = a.ids or [t["id"] for t in st.all() if t["status"] == "running"]
    end, ended, watched = time.time() + a.timeout, threading.Semaphore(0), set()

    def watch(d):
        # The supervisor holds this lock while it lives, so the kernel wakes us the moment it ends.
        with open(d / "run.lock") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
        ended.release()

    while True:
        tasks = [st.load(i) for i in ids]
        running = [t["id"] for t in tasks if t["status"] == "running"]
        finished = [brief(t) for t in tasks if t["status"] != "running"]
        if not running or (finished and not a.all) or time.time() >= end:
            return {"finished": finished, "running": running}
        for i in set(running) - watched:
            threading.Thread(target=watch, args=(st.dir(i),), daemon=True).start()
        watched.update(running)
        ended.acquire(timeout=max(end - time.time(), 0))


def cmd_status(st, a):
    return {"tasks": [brief(t) for t in st.all() if a.all or t["status"] not in ("merged", "cleaned")]}


def cmd_show(st, a):
    t = st.load(a.id)
    out = brief(t)
    out.update({k: t[k] for k in ("report", "review", "verify", "sha", "branch") if t.get(k)})
    if t["kind"] == "work" and t["status"] != "cleaned":
        out["stat"] = git("diff", "--stat", t["base"], t["sha"], cwd=st.repo)
        if os.path.isdir(t["cwd"]):
            out["uncommitted"] = git("status", "--short", cwd=t["cwd"])
    out["worktree"], out["logs"] = t["cwd"], str(st.dir(a.id))
    return out


def cmd_diff(st, a):
    t = st.load(a.id)
    if t["kind"] != "work":
        raise Fail(f"{a.id} is not a work task")
    return {"diff": git("diff", t["base"], t["sha"], cwd=st.repo)}


def cmd_stop(st, a):
    d = st.dir(a.id)
    end = time.time() + 20
    signalled = False
    while alive(d):
        pid = read_task(d).get("pid")
        if pid and not signalled:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
            signalled = True
        if time.time() > end:
            raise Fail(f"{a.id} did not stop; inspect pid {pid}")
        time.sleep(0.1)
    return brief(st.load(a.id))


def cmd_merge(st, a):
    with st.lock():
        t = idle_target(st, a.id)
        if t["status"] != "done":
            raise Fail(f"{a.id} is {t['status']}; fix it with send before merging")
        if t["sha"] == t["base"]:
            raise Fail(f"{a.id} changed nothing")
        if git("rev-parse", t["branch"], cwd=st.repo) != t["sha"]:
            raise Fail(f"{t['branch']} moved since it was checked")
        if not a.skip_review:
            # Bound to the exact commit, so any later attempt needs a new review.
            reviews = [
                r for r in st.all() if r.get("target") == a.id and r["sha"] == t["sha"] and r["status"] == "done"
            ]
            if not reviews or reviews[-1]["review"]["verdict"] != "PASS":
                raise Fail(f"the latest commit of {a.id} has no passing review")
        if git("symbolic-ref", "-q", "HEAD", cwd=st.repo, check=False).returncode:
            raise Fail("the main checkout is not on a branch")
        if git("status", "--porcelain", "--untracked-files=no", cwd=st.repo):
            raise Fail("the main checkout has uncommitted changes")
        r = git("merge", "--no-ff", "-m", f"Merge {t['id']}: {t['title']}", t["branch"], cwd=st.repo, check=False)
        if r.returncode:
            conflicts = git("diff", "--name-only", "--diff-filter=U", cwd=st.repo)
            git("merge", "--abort", cwd=st.repo, check=False)
            raise Fail(
                f"merge aborted, checkout unchanged. Conflicts: {conflicts or 'none'}. {(r.stderr or r.stdout).strip()}"
            )
        t["status"] = "merged"
        save(st.dir(a.id), t)
        return {
            "merged": a.id,
            "commit": git("rev-parse", "HEAD", cwd=st.repo),
            "verified": bool(t.get("verify")),
            "next": "run the checks on the merged checkout",
        }


def cmd_clean(st, a):
    with st.lock():
        t = st.load(a.id)
        if t["status"] == "running" or any(r.get("target") == a.id and r["status"] == "running" for r in st.all()):
            raise Fail(f"{a.id} is in use")
        if t["kind"] != "review" and t["status"] != "cleaned":
            dirty = os.path.isdir(t["cwd"]) and git("status", "--porcelain", cwd=t["cwd"])
            unmerged = t["status"] != "merged" and t["sha"] != t["base"]
            if (dirty or unmerged) and not a.discard:
                raise Fail(f"{a.id} holds unmerged work; --discard deletes it permanently")
            if os.path.isdir(t["cwd"]):
                git("worktree", "remove", "--force", t["cwd"], cwd=st.repo)
            git("branch", "-D", t["branch"], cwd=st.repo, check=False)
        t["status"] = "cleaned"
        save(st.dir(a.id), t)
    return {"cleaned": a.id}
