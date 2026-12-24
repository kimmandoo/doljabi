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

from . import keyserver
from .adapters import ACP_CLIENT, can_guard, can_hide_keys, child_env, guard
from .common import GIT_NO_HOOKS, Fail, git
from .config import (
    check_key_name,
    choice_hint,
    choices,
    choose,
    codex_models,
    find_bin,
    key_file,
    key_names,
    key_users,
    max_workers,
    missing_env,
    need_agent,
    registry,
    reviewers,
    saved_keys,
    secret,
    spec_of,
    undecided,
    unset_key,
)
from .keycheck import key_name, save_key
from .prompts import READ_RULES, REVIEW_RULES, WORK_RULES, check_failure, findings_text, restate
from .store import alive, new_task, read_task, save
from .supervisor import launch

MAX_INLINE_DIFF = 100_000  # bytes, for a reviewer
# What the lead reads stays in its context for the rest of its session, so commands print little by default.
MAX_REPORT = 6_000  # bytes; some hosts cut off longer output and make the lead read it twice
MAX_STAT = 2_000
MAX_DIFF = 30_000
MAX_MODELS = 40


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


def result(st, t):
    """Everything the lead needs to decide on an ended task."""
    out, d, n = brief(t), st.dir(t["id"]), t["attempt"]
    if t.get("review"):  # the raw report of a review is the same JSON again
        findings = [{"n": i, **f} for i, f in enumerate(t["review"]["findings"], 1)]
        out["review"] = {"summary": t["review"].get("summary"), "findings": findings}
    elif t.get("report"):
        data = t["report"].encode()
        out["report"] = data[:MAX_REPORT].decode(errors="ignore")
        if len(data) > MAX_REPORT:
            full = d / f"report-{n}.md"
            full.write_text(t["report"])
            out["report_cut"] = f"{len(data) - MAX_REPORT} more bytes in {full}"
    if out.pop("verify_exit", None) is not None:
        out["verify"] = {k: v for k, v in t["verify"].items() if k == "exit" or (k == "tail" and t["verify"]["exit"])}
    if t["kind"] == "work" and t["status"] != "cleaned" and t["sha"] != t["base"]:
        out["stat"] = git("diff", "--stat", t["base"], t["sha"], cwd=st.repo)
        if len(out["stat"]) > MAX_STAT:
            out["stat"] = git("diff", "--shortstat", t["base"], t["sha"], cwd=st.repo)
    if t["status"] in ("failed", "timeout", "stopped", "lost"):
        out["worktree"] = t["cwd"]
    if t["status"] != "running":
        (d / f"seen-{n}").touch()
    return out


def idle_target(st, tid, kinds=("work",)):
    t = st.load(tid)
    if t["kind"] not in kinds:
        raise Fail(f"{tid} is a {t['kind']} task, not a {' or '.join(kinds)} task")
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
        "hide_keys": can_hide_keys(spec),
        "protect": [str(st.repo), str(Path(common).resolve()), str(st.root)],
    }


def unguarded(t):
    if t["type"] in ("acp", "exec") and not guard(t):
        return "no sandbox: this agent runs with your full permissions; install bubblewrap to protect the repository"


def cmd_doctor(st, a):
    ready, unavailable, absent, ask = {}, {}, [], {}
    for agent, spec in registry().items():
        lack = missing_env(spec)
        if not find_bin(agent, spec):
            absent.append(agent)
        elif undecided(spec):
            ask[agent] = choice_hint(agent, spec)
        elif lack:
            unavailable[agent] = f"needs an API key: run key web {agent}, then key wait {agent}"
        else:
            ready[agent] = {"vendor": spec.get("vendor") or "depends on model"}
            if spec.get("model"):
                ready[agent]["default_model"] = spec["model"]
            if spec["type"] in ("acp", "exec"):
                ready[agent]["guarded"] = can_guard(spec)
    return {
        "ready": ready,
        **({"needs_choice": ask} if ask else {}),
        "unavailable": unavailable,
        "not_installed": absent,
        "reviewers": reviewers(),
        "max_workers": max_workers(),
    }


def use_key(agent, picked):
    spec = spec_of(agent)
    if key_names(spec)[0]:
        raise Fail(f"{agent} always uses {key_names(spec)[0][0]}")
    if not picked:
        raise Fail(f"say what {agent} should use: login, or one or more variable names")
    names = [] if picked == ["login"] else picked
    for n in names:
        if spec.get("keys") and n not in spec["keys"]:
            raise Fail(f"{agent} reads {', '.join(spec['keys'])}, not {n}")
        check_key_name(n)
        if not secret(n):
            raise Fail(f"{n} is neither saved nor in the environment")
    choose(agent, names)
    return {"agent": agent, "uses": names or "its own login"}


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
            where = "key file" if n in saved else "environment" if os.environ.get(n) else None
            keys[n] = {"set": where or False, **used.get(n, {"agents": []})}
        picked = {k: v or "login" for k, v in choices().items()}
        return {"keys": keys, "choices": picked, "file": str(key_file())}
    if not a.name:
        raise Fail(f"key {a.action} needs an agent, such as glm, or a variable, such as ZAI_API_KEY")
    if a.action == "use":
        return use_key(a.name, a.choice)
    if a.action in ("web", "set") and a.name in registry() and not spec_of(a.name).get("use", True):
        choose(a.name, None)  # entering a key for an agent replaces its earlier choice of the login
    if a.action != "unset" or a.name in registry():  # an old, unknown name can still be removed
        a.name = key_name(a.name)
    if a.action == "unset":
        unset_key(a.name)
        return {"removed": a.name}
    if a.action == "web":
        url = keyserver.start(a.name)
        opened = keyserver.open_browser(url)
        return {
            "key": a.name,
            "url": url,
            "browser_opened": opened,
            "next": ("the form is open in the user's browser" if opened else "give the user this URL to open")
            + f"; now run key wait {a.name}, which returns once the key is saved",
        }
    if a.action == "wait":
        state = keyserver.wait(a.name, a.timeout)
        if state == "closed":
            raise Fail(f"the form closed without a key; run key web {a.name} to open a new one")
        if state == "open":
            return {"saved": False, "next": f"the form is still open; run key wait {a.name} again"}
        agents = [x for x in key_users(a.name) if find_bin(x, spec_of(x)) and not missing_env(spec_of(x))]
        return {"saved": a.name, "tested": state == "saved", "ready": agents}
    if sys.stdin.isatty():
        value = getpass.getpass(f"{a.name} (input is hidden): ").strip()
    else:
        value = sys.stdin.read().strip()
    tested = save_key(a.name, value)
    return {
        "saved": a.name,
        "tested": bool(tested),
        "file": str(key_file()),
        "next": "run doctor to see which agents are ready",
    }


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
        found = [m for m in last["models"] if (a.filter or "").lower() in m.lower()]
        more = len(found) - MAX_MODELS
        return {
            "agent": a.agent,
            "opens_session": True,
            "models": found[:MAX_MODELS],
            **({"more": f"{more} not shown; narrow it with probe {a.agent} TEXT"} if more > 0 else {}),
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
            fixes=a.fixes if a.verify else 0,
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
    out = {"started": brief(t)}
    warnings = [
        unguarded(t),
        "uncommitted changes in the main checkout are not visible to this worker"
        if git("status", "--porcelain", cwd=st.repo)
        else None,
    ]
    if any(warnings):
        out["warnings"] = [w for w in warnings if w]
    return follow(st, a, out)


def chosen_findings(st, t, pick):
    reviews = [r for r in st.all() if r.get("target") == t["id"] and r["sha"] == t["sha"] and r.get("review")]
    if not reviews:
        raise Fail(f"the latest commit of {t['id']} has no review to take findings from")
    found = reviews[-1]["review"]["findings"]
    if pick == "all":
        chosen = found
    else:
        try:
            wanted = [int(x) for x in pick.split(",")]
        except ValueError:
            raise Fail("--findings takes all, or numbers such as 1,3")
        if not all(1 <= n <= len(found) for n in wanted):
            raise Fail(f"{reviews[-1]['id']} has findings 1 to {len(found)}")
        chosen = [found[n - 1] for n in wanted]
    if not chosen:
        raise Fail(f"{reviews[-1]['id']} has no findings")
    return findings_text(chosen)


def cmd_send(st, a):
    text = [read_text(a.message)] if a.message else []
    with st.lock():
        t = idle_target(st, a.id, ("work", "ask"))
        if t["kind"] == "ask" and a.verify:
            raise Fail("--verify applies to work tasks, not read-only ones")
        if a.findings:
            text.append(chosen_findings(st, t, a.findings))
        if t["status"] == "verify_failed":
            text.append(check_failure(t))
        if not text:
            raise Fail("nothing to send: give a message file or --findings")
        t.update(agent_fields(st, t["agent"], a.model or t.get("model")))
        if a.verify:
            t["verify_cmd"] = a.verify
        if a.fixes is not None:
            t["fixes"] = a.fixes
        launch(st, st.dir(a.id), t, restate(t, "\n\n".join(text)))
    return follow(st, a, {"started": brief(t)})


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
                    and not undecided(reg[x])
                ),
                None,
            )
        if not agent:
            raise Fail(
                "no reviewer from another vendor is ready; see doctor, or name one the user accepts with --agent"
            )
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
    return follow(st, a, out)


def follow(st, a, out):
    """With --wait, one call both starts the agent and brings back its result."""
    if not a.wait:
        return out
    ended = wait_for(st, [out["started"]["id"]])
    out.update(ended)
    if ended["finished"]:
        del out["started"]
    return out


def cmd_wait(st, a):
    # Without ids, also report what ended since the last call, so nothing is missed or repeated.
    ids = a.ids or [
        t["id"]
        for t in st.all()
        if t["status"] not in ("merged", "cleaned")
        and (t["status"] == "running" or not (st.dir(t["id"]) / f"seen-{t['attempt']}").exists())
    ]
    return wait_for(st, ids, a.timeout, a.all)


def wait_for(st, ids, timeout=None, all_of_them=False):
    # No limit unless asked: every early return costs the lead a turn, and a dead supervisor ends the wait anyway.
    end, ended, watched = time.time() + (timeout or threading.TIMEOUT_MAX / 2), threading.Semaphore(0), set()

    def watch(d):
        # The supervisor holds this lock while it lives, so the kernel wakes us the moment it ends.
        with open(d / "run.lock") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
        ended.release()

    while True:
        tasks = [st.load(i) for i in ids]
        running = [t["id"] for t in tasks if t["status"] == "running"]
        finished = [t for t in tasks if t["status"] != "running"]
        if not running or (finished and not all_of_them) or time.time() >= end:
            return {"finished": [result(st, t) for t in finished], "running": running}
        for i in set(running) - watched:
            threading.Thread(target=watch, args=(st.dir(i),), daemon=True).start()
        watched.update(running)
        ended.acquire(timeout=max(end - time.time(), 0))


def cmd_status(st, a):
    return {"tasks": [brief(t) for t in st.all() if a.all or t["status"] not in ("merged", "cleaned")]}


def cmd_show(st, a):
    t = st.load(a.id)
    out = result(st, t)
    out.update({k: t[k] for k in ("sha", "branch") if t.get(k)})
    if t["kind"] == "work" and os.path.isdir(t["cwd"]):
        out["uncommitted"] = git("status", "--short", cwd=t["cwd"])
    out["worktree"], out["logs"] = t["cwd"], str(st.dir(a.id))
    return out


def cmd_diff(st, a):
    t = st.load(a.id)
    if t["kind"] != "work":
        raise Fail(f"{a.id} is not a work task")
    diff = git("diff", t["base"], t["sha"], "--", *a.paths, cwd=st.repo)
    if len(diff.encode()) <= MAX_DIFF:
        return {"diff": diff}
    path = st.dir(a.id) / f"diff-{t['attempt']}.patch"
    path.write_text(diff)
    return {
        "too_long": f"{len(diff.encode())} bytes, saved to {path}",
        "stat": git("diff", "--stat", t["base"], t["sha"], "--", *a.paths, cwd=st.repo)[-MAX_REPORT:],
        "next": f"name the files that matter: diff {a.id} PATH...",
    }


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
    t = st.load(a.id)
    (d / f"seen-{t['attempt']}").touch()
    return brief(t)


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
        same = git("rev-parse", "HEAD^{tree}", cwd=st.repo) == git("rev-parse", t["sha"] + "^{tree}", cwd=st.repo)
        out = {
            "merged": a.id,
            "commit": git("rev-parse", "HEAD", cwd=st.repo),
            "verified": bool(t.get("verify")),
            "next": "nothing to rerun: the merged files are exactly the ones that were checked"
            if same and t.get("verify")
            else "run the checks on the merged checkout",
        }
        if os.path.isdir(t["cwd"]) and git("status", "--porcelain", cwd=t["cwd"]):
            out["kept"] = f"{t['cwd']} has uncommitted changes; clean {a.id} --discard deletes them"
        elif not a.keep:
            try:
                remove(st, t)
            except Fail as e:  # the merge itself is done
                out["kept"] = str(e)
        return out


def remove(st, t):
    """Delete the worktree and branch of a task, and retire its reviews with it."""
    if t["kind"] != "review" and t["status"] != "cleaned":
        if os.path.isdir(t["cwd"]):
            git("worktree", "remove", "--force", t["cwd"], cwd=st.repo)
        git("branch", "-D", t["branch"], cwd=st.repo, check=False)
    for x in [t] + [r for r in st.all() if r.get("target") == t["id"]]:
        x["status"] = "cleaned"
        save(st.dir(x["id"]), x)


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
        remove(st, t)
    return {"cleaned": a.id}
