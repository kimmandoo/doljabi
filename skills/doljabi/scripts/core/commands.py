"""One function per subcommand; each returns the JSON to print."""

import contextlib
import fcntl
import getpass
import hashlib
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import keyserver, repo
from .adapters import (
    ACP_CLIENT,
    agent_fields,
    can_guard,
    candidates,
    child_env,
    guard,
    host_vendor,
    how_to_sign_in,
    signed_out,
)
from .common import Fail, git
from .config import (
    check_key_name,
    choice_hint,
    choices,
    choose,
    find_bin,
    key_file,
    key_names,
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
    workers,
)
from .keycheck import report as key_report
from .keycheck import save_key, target
from .models import (
    SHOWN,
    check,
    conversation,
    label,
    model_for,
    note_offer,
    offer,
    question,
    record,
    refused,
    remember,
    selectable,
    unknown_offer,
    used,
)
from .models import choices as model_choices
from .prompts import findings_text, go_on, told
from .store import alive, new_task, read_task, save
from .supervisor import launch
from .watch import show

# What the lead reads stays in its context for the rest of its session, so commands print little. Characters, since
# hosts count those when they cut off long output, which would make the lead read it twice.
LIMIT = 1_800  # seconds without a sign of life
ROOM = 8_000  # for the reports of all results together
MAX_REPORT = {"ask": 6_000, "work": 1_500}  # an answer is what the user wanted; a worker's report is only a claim
MAX_MERGED = 800  # the report on work that is already checked, reviewed and merged
MAX_TAIL = 1_200
DRAFT = 200  # a task from this length on is kept if it cannot start yet
MAX_ERROR = 900
MAX_DIFF = 30_000
MAX_MODELS = 40
OFFER_TIME = 30  # seconds to wait for an agent's list of models before a first task
GONE = ("merged", "cleaned")


def brief(t):
    out = {k: t[k] for k in ("id", "agent", "title", "status") if t.get(k)}
    if t["kind"] != "work":
        out["kind"] = t["kind"]
    if t["status"] == "running":
        out["phase"] = t.get("phase")
    out["seconds"] = round((t.get("ended") or time.time()) - t["started"])
    return out


def read_text(arg):
    """The text itself, or the content of a file, or of stdin for -."""
    if arg != "-":
        path = os.path.expanduser(arg)
        if os.path.isfile(path):
            text = Path(path).read_text()
        elif re.fullmatch(r"\S*/\S*|\S+\.\w{1,5}", arg):  # one word that looks like a path
            raise Fail(f"there is no file {arg}")
        else:
            text = arg
    elif sys.stdin.isatty() or not select.select([sys.stdin], [], [], 10)[0]:
        raise Fail("no text on stdin; pass it with a heredoc, or name a file")
    else:
        text = sys.stdin.read()
    if not text.strip():
        raise Fail("the text is empty")
    return text.strip()


def mentioned(paths, text):
    """Those of the changed files that a task names, by path or by a file name with an extension."""
    out = []
    for p in paths:
        name = p.rsplit("/", 1)[-1]
        if ("/" in p and p in text) or ("." in name and re.search(rf"(?<![\w.]){re.escape(name)}(?!\w)", text)):
            out.append(p)
    return out


def seen(st, t):
    return st.dir(t["id"]) / f"seen-{t.get('run', t['attempt'])}"


def result(st, t, room=ROOM):
    """Everything the lead needs to decide on a task that ended, and nothing it does not."""
    out, d = brief(t), st.dir(t["id"])
    report = t.get("report")
    if report:
        most = min(MAX_MERGED if t["status"] == "merged" else MAX_REPORT.get(t["kind"], ROOM), room)
        out["report"] = report[:most]
        if len(report) > most:
            full = d / f"report-{t['attempt']}.md"
            full.write_text(report)
            if t["type"] == "exec":  # prints its progress first and the answer last
                out["report"] = report[-most:]
            out["report_cut"] = f"{len(report) - most} more characters in {full}"
    if t.get("verify_cmd"):
        last = t.get("verify") or {}
        code = last.get("exit") if last.get("sha") == t["sha"] else None
        words = {0: "passed", None: "not run yet", "timeout": "stopped, since it did nothing any more"}
        out["check"] = words.get(code) or f"failed with exit {code}"
        if code:
            out["check_output"] = t["verify"]["tail"][-MAX_TAIL:]
    elif t["kind"] == "work":
        out["check"] = "none"
    if t.get("reviews"):
        r = t["reviews"][-1]
        current = r["sha"] == t["sha"] or t.get("passed") == t["sha"]
        out["review"] = {"by": r["by"], "verdict": r["verdict"] if current else "outdated"}
        if t["kind"] == "work" and (not r.get("vendor") or r["vendor"] == t.get("vendor")):
            out["review"]["vendor"] = "same as the author" if r.get("vendor") else "unknown: compare the models"
        if t["kind"] == "review" and r.get("summary"):
            out["review"]["summary"] = r["summary"]
        found = [f"{i}. [{f['severity']}] {f['location']}: {f['problem']}" for i, f in enumerate(r["findings"], 1)]
        if t["status"] == "merged" and len(found) > 3:  # only minor ones are left by then
            found = [*found[:3], f"{len(found) - 3} more minor ones"]
        if found:
            out["review"]["findings"] = found
    if t["kind"] == "work" and t["sha"] != t["base"]:
        out["changed"] = repo.changed_files({**t, "repo": str(st.repo)})
        if t["status"] not in GONE:  # the user may want to look at it
            out["branch"] = t["branch"]
    if t.get("merged"):
        out["merged"] = f"{t['merged'][:9]} on {t['onto']}"
    if t.get("error"):
        out["error"] = t["error"][:MAX_ERROR]
    out.update({k: t[k] for k in ("next", "kept") if t.get(k)})
    if t["status"] != "running":
        seen(st, t).touch()
    return out


def cut_short(t):
    """Whether the worker itself was interrupted, rather than one of the later steps."""
    return t["status"] in ("failed", "timeout", "stopped", "lost") and t.get("phase") in (None, "queued", "work")


def idle(st, tid, kinds=("work",)):
    t = st.load(tid)
    if t["kind"] not in kinds:
        raise Fail(f"{tid} is a {t['kind']} task, not a {' or '.join(kinds)} task")
    if t["status"] in ("running", *GONE):
        raise Fail(f"{tid} is {t['status']}")
    return t


def unguarded(t):
    if t["type"] in ("acp", "exec") and not guard(t):
        return "no sandbox: this agent runs with your full permissions; install bubblewrap to protect the repository"


def cmd_doctor(st, a):
    can, cannot, absent, ask = {}, {}, [], {}
    for agent, spec in registry().items():
        if not find_bin(agent, spec):
            absent.append(agent)
        elif missing_env(spec):
            cannot[agent] = f"needs an API key: run key web {agent} --wait"
        elif undecided(spec):
            ask[agent] = choice_hint(agent, spec)
        elif signed_out(agent):
            cannot[agent] = f"signed out: {how_to_sign_in(agent)}"
        else:
            can[agent] = spec.get("vendor") or "depends on its model"
            if spec["type"] in ("acp", "exec") and not can_guard(spec):
                can[agent] += ", no sandbox"
    return {
        "ready": can,
        **({"needs_choice": ask} if ask else {}),
        **({"not_ready": cannot} if cannot else {}),
        "not_installed": absent,
        "workers": workers(),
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


def list_keys():
    used = {}
    for agent, spec in registry().items():
        required, optional = key_names(spec)
        for n in required + optional:
            used.setdefault(n, {"agents": [], "required": False})["agents"].append(agent)
            used[n]["required"] |= n in required
    saved = saved_keys()
    keys = {}
    for n in sorted(set(used) | set(saved)):
        where = "key file" if n in saved else "environment" if os.environ.get(n) else None
        keys[n] = {"set": where or False, **used.get(n, {"agents": []})}
    return {"keys": keys, "choices": {k: v or "login" for k, v in choices().items()}, "file": str(key_file())}


def cmd_key(st, a):
    """Manage API keys. Values are never printed."""
    if a.action == "list":
        return list_keys()
    if not a.name:
        raise Fail(f"key {a.action} needs an agent, such as glm, or a variable, such as ZAI_API_KEY")
    if a.action == "use":
        return use_key(a.name, a.choice)
    if a.action == "unset":
        if a.name in registry():
            a.name = (sum(key_names(spec_of(a.name)), []) or [a.name])[0]
        unset_key(a.name)
        return {"removed": a.name}
    agent, name = target(a.name)
    if a.action == "web":
        url = keyserver.start(name, agent)
        opened = keyserver.open_browser(url)
        if not (opened and a.wait):
            say = "the form is open in the user's browser" if opened else "give the user this URL to open"
            return {
                "key": name,
                "url": url,
                "browser_opened": opened,
                "next": f"{say}; then run key wait {a.name}, which returns once the key is saved",
            }
    if a.action in ("web", "wait"):
        state = keyserver.wait(name, a.timeout)
        if state == "closed":
            raise Fail(f"the form closed without a key; run key web {a.name} --wait to open a new one")
        if state == "open":
            return {"saved": False, "next": f"the form is still open; run key wait {a.name} again"}
        return key_report(name, state == "saved")
    if sys.stdin.isatty():
        value = getpass.getpass(f"{name} (input is hidden): ").strip()
    else:
        value = sys.stdin.read().strip()
    return key_report(name, save_key(name, value, agent))


def ask_offer(st, agent, timeout):
    """Let an agent list its models, which starts it and opens a session. Remembers the answer."""
    spec, b = need_agent(agent)
    job = {"command": [b, *spec["command"][1:]], "cwd": str(st.root), "probe": True, "auth": spec.get("auth", [])}
    with tempfile.TemporaryFile("w+") as log:
        p = subprocess.Popen(
            [sys.executable, ACP_CLIENT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
            env=child_env({"agent": agent}, st.root),
            start_new_session=True,
        )
        try:
            out, _ = p.communicate(json.dumps(job), timeout=timeout)
        except subprocess.TimeoutExpired:
            log.seek(0)
            raise Fail(f"{agent} did not answer within {timeout} seconds. {log.read()[-300:].strip()}".strip())
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
    last = json.loads(out.splitlines()[-1]) if out.strip() else {"message": "no answer"}
    if last.get("type") != "models":
        raise Fail(f"{agent}: {last.get('message')}")
    note_offer(agent, last["models"])
    return last["models"]


def cmd_probe(st, a):
    spec, _ = need_agent(a.agent)
    if spec["type"] == "acp":
        found = [m for m in ask_offer(st, a.agent, a.timeout) if (a.filter or "").lower() in m.lower()]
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
    return {"agent": a.agent, "logged_in": not signed_out(a.agent), "models": offer(a.agent)}


def pick_worker():
    """For a user who names nobody. Another vendor than the lead's, since saving its quota is half the point."""
    names = workers()
    able = candidates(names, host_vendor()) or candidates(names)
    if not able:
        raise Fail(f"none of {', '.join(names) or 'the workers in the config'} is ready; see doctor, or name one")
    return able[0]


def pick_reviewer(author, vendor):
    """Who will probably review work of this agent."""
    return next((x for x in candidates(reviewers(), vendor) if x != author), None)


def learn_offers(st, agents):
    """So that the user has something to choose from. An agent that does not tell runs with its default."""
    for x in agents:
        if x not in registry() or not unknown_offer(x) or conversation() in (record(x).get("sessions") or []):
            continue
        try:
            ask_offer(st, x, OFFER_TIME)
        except (Fail, ValueError):
            note_offer(x, [])


def ask_models(st, *agents):
    """The user decides on the models, before anything runs with them."""
    agents = [a for a in agents if a]
    learn_offers(st, agents)
    asked = question(agents)
    if asked:
        raise Fail(asked)


def cmd_model(st, a):
    """Show, confirm or change the models. Without agents: those that a task would use now."""
    action, words = (a.words[0], a.words[1:]) if a.words[:1] in (["use"], ["keep"]) else ("show", a.words)
    if action == "use":
        picks = [(x, None if m == "default" else m) for x, m in zip(words[::2], words[1::2])]
        if not picks or len(words) % 2:
            raise Fail("model use takes an agent and a model, or default; more such pairs may follow")
        for x, m in picks:  # all or nothing
            need_agent(x)
            check(x, m)
        for x, m in picks:
            remember(x, m)
        doubts = [f"{x} does not list {label(x, m)}; it may refuse it" for x, m in picks if refused(x, m)]
        return {"models": {x: label(x, m) for x, m in picks}, **({"warnings": doubts} if doubts else {})}
    if not words:
        worker = pick_worker()
        words = [x for x in (worker, pick_reviewer(worker, spec_of(worker).get("vendor"))) if x]
    for x in words:
        need_agent(x)
    if action == "keep":
        for x in filter(selectable, words):
            remember(x, next(iter(used(x)), None))
        return {"models": {x: label(x, model_for(x)) for x in words}}
    learn_offers(st, words)
    asked = question(words)
    if asked:
        return {"next": asked}
    return {
        "models": {
            x: {
                "now": label(x, model_for(x)),
                **({"choices": [label(x, m) for m in model_choices(x)][:SHOWN]} if selectable(x) else {}),
            }
            for x in words
        }
    }


def heading(text):
    """A title from the first line of a task."""
    line = next(x for x in text.splitlines() if re.search(r"\w", x)) if re.search(r"\w", text) else text
    return line.strip().strip("#*- ").strip()[:60]


def cmd_start(st, a):
    text = read_text(a.spec)
    draft = st.root / f"draft-{hashlib.sha256(text.encode()).hexdigest()[:8]}.md"
    try:
        t, out = begin(st, a, text)
    except Fail as e:
        if len(text) < DRAFT:
            raise
        draft.write_text(text)  # writing the task again would cost the lead far more than naming a file
        raise Fail(f"{e}. The task is saved: repeat the command with {draft} as TASK instead of the text")
    draft.unlink(missing_ok=True)
    return follow(st, a, t, out)


def begin(st, a, text):
    """Create a task and let it run: (the task, what the lead should know now)."""
    if a.model and not a.agent:
        raise Fail("name the --agent that this --model belongs to")
    if git("rev-parse", "--verify", "-q", "HEAD", cwd=st.repo, check=False).returncode:
        raise Fail("the repository has no commits; workers need a commit to branch from")
    for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        if git("var", who, cwd=st.repo, check=False).returncode:
            raise Fail("git has no user identity here; ask the user to set git config user.name and user.email")
    if a.read_only and a.verify:
        raise Fail("--verify applies to work tasks, not --read-only")
    hidden = repo.dirty(st.repo)
    needed = mentioned(hidden, text)
    if needed and not a.ignore_changes:
        raise Fail(
            f"the task mentions {repo.names(needed)}, which has uncommitted changes that a worker cannot see. Ask the "
            "user whether to commit them first, or add --ignore-changes if they do not matter"
        )
    own = None if a.verify or a.no_check or a.read_only else repo.own_check(st.repo)
    if own:
        raise Fail(
            f"this project seems to have a check. Add --verify '{own}', or a command that fits better; "
            "--no-check if none applies"
        )
    worker = a.agent or pick_worker()
    fields = agent_fields(st, worker, a.model)
    reviewer = None if a.no_review or a.read_only else a.reviewer or pick_reviewer(worker, fields["vendor"])
    ask_models(st, None if a.model else worker, reviewer)
    if a.model:
        remember(worker, a.model)
    with st.lock():
        base = git("rev-parse", "HEAD", cwd=st.repo)
        d, t = new_task(
            st,
            kind="ask" if a.read_only else "work",
            title=a.title or heading(text),
            **fields,
            repo=str(st.repo),
            onto=repo.current_branch(st.repo),
            spec=text,
            base=base,
            sha=base,
            verify_cmd=a.verify,
            fixes=a.fixes,
            reviewer=False if a.no_review else a.reviewer,
            merge=not a.no_merge,
            timeout=a.timeout,
        )
        t["cwd"] = str(d / "worktree")
        if not a.read_only:
            t["branch"] = f"doljabi/{t['id']}-{base[:7]}"
        try:
            repo.open_worktree(t)
            launch(st, d, t, work=True)
        except Exception:
            with contextlib.suppress(Fail):
                repo.drop_worktree(t)
            shutil.rmtree(d)
            raise
    out = {}
    unseen = f"the worker cannot see the uncommitted changes in {repo.names(hidden)}" if hidden else None
    warnings = [w for w in (unguarded(t), unseen) if w]
    if warnings:
        out["warnings"] = warnings
    return t, out


def follow(st, a, t, out=None):
    """With --wait, one call both starts the agent and brings back its result. Meanwhile the user can watch."""
    if not a.no_watch:
        show(st)
    if a.wait:
        return {**wait_for(st, [t["id"]]), **(out or {})}
    return {"started": t["id"], "agent": t["agent"], **(out or {})}


def chosen_findings(t, pick):
    last = next((r for r in reversed(t.get("reviews", [])) if r["sha"] == t["sha"]), None)
    if not last or not last["findings"]:
        raise Fail(f"no review of the latest commit of {t['id']} has findings")
    found = last["findings"]
    if pick != "all":
        try:
            wanted = [int(x) for x in pick.split(",")]
        except ValueError:
            raise Fail("--findings takes all, or numbers such as 1,3")
        if not all(1 <= n <= len(found) for n in wanted):
            raise Fail(f"the review has findings 1 to {len(found)}")
        found = [found[n - 1] for n in wanted]
    return findings_text(found)


def news_for(t, a, message):
    """What the worker has to hear now: the lead's message, and what it has not solved yet."""
    # The lead may pick from the findings that are still open.
    problem = chosen_findings(t, a.findings) if a.findings else t.pop("problem", None)
    if a.verify and t["status"] == "verify_failed" and not (message or a.findings or a.agent):
        return None  # the check was wrong, not the work
    rest = None
    if cut_short(t):
        rest = go_on(t.get("message"))
    elif a.agent and not (message or problem):
        rest = go_on(None)
    return "\n\n".join(x for x in (message, problem, rest) if x)


def reopen(st, t, message):
    """A follow-up on merged work. The same worker still knows everything, so nobody has to explain it again."""
    if not message:
        raise Fail(f"{t['id']} is merged; say what else to do")
    if os.path.isdir(t["cwd"]):
        raise Fail(f"{t['cwd']} still has edits made by hand; clean {t['id']} --discard deletes them")
    t["repo"] = str(st.repo)
    head, onto = git("rev-parse", "HEAD", cwd=st.repo), repo.current_branch(st.repo)
    if not repo.contains(st.repo, head, t["merged"]):  # the user has moved on to a branch without this work
        head, onto = repo.tip(t), t["onto"]
    t.update(background=told(t), spec=message, asked=[], title=heading(message), reviews=[], passed=None)
    t.update(base=head, sha=head, onto=onto, branch=f"doljabi/{t['id']}-{head[:7]}")
    if "waived" in t:  # the user gave up the review of the earlier part, not of this one
        t["reviewer"] = t.pop("waived")
    for k in ("sure", "verify"):
        t.pop(k, None)
    return f"Your work is merged, and this directory holds the current state of the project. Next:\n{message}"


def cmd_send(st, a):
    message = read_text(a.message) if a.message else None
    with st.lock():
        t = st.load(a.id)
        if t["kind"] == "work" and t["status"] == "merged":
            news = reopen(st, t, message)
        else:
            t = idle(st, a.id, ("work", "ask"))
            news = news_for(t, a, message)
            if message:
                t.setdefault("asked", []).append(message)
        if not news and t["sha"] == t["base"]:
            raise Fail("nothing to send: give a message")
        if t["kind"] == "ask" and a.verify:
            raise Fail("--verify applies to work tasks, not read-only ones")
        if news:
            other = a.agent and a.agent != t["agent"]
            if a.model:
                remember(a.agent or t["agent"], a.model)
            elif other:
                ask_models(st, a.agent)
            t["message"] = news
            t.update(agent_fields(st, a.agent or t["agent"], a.model or (None if other else t.get("model"))))
            if other:
                t["session"] = None
        for k, v in (("verify_cmd", a.verify), ("fixes", a.fixes), ("timeout", a.timeout)):
            if v is not None:
                t[k] = v
        t["adopt"] = not news
        launch(st, st.dir(a.id), t, work=bool(news))
    return follow(st, a, t)


def settled(st, tid):
    """A task whose work is committed, so that it can be reviewed or merged."""
    t = idle(st, tid)
    if t["status"] in ("verify_failed", "conflict") or cut_short(t):
        raise Fail(f"{tid} is {t['status']}; send {tid} first, so that the worker can finish it")
    if t["sha"] == t["base"]:
        raise Fail(f"{tid} changed nothing")
    if git("rev-parse", t["branch"], cwd=st.repo) != t["sha"]:
        raise Fail(f"someone committed to {t['branch']}; send {tid} checks and reviews that too")
    return t


def cmd_review(st, a):
    if a.model and not a.agent:
        raise Fail("name the --agent that this --model belongs to")
    if not a.id:
        return review_own(st, a)
    with st.lock():
        t = settled(st, a.id)
        t["reviewer"] = a.agent or t.get("reviewer") or None
        t["reviewer_model"] = a.model
        t["passed"] = None
        if a.about:
            t.setdefault("asked", []).append(a.about)
        t["timeout"] = a.timeout or t["timeout"]
        if a.agent:
            agent_fields(st, a.agent)  # so that a mistake shows now
        ask_models(st, None if a.model else t["reviewer"] or pick_reviewer(t["agent"], t.get("vendor")))
        if a.model:
            remember(a.agent, a.model)
        launch(st, st.dir(a.id), t, work=False)
    return follow(st, a, t)


def review_own(st, a):
    """A review of what the user changed, which no worker made."""
    base, sha, what = repo.snapshot(st.repo, a.base)
    author = host_vendor()
    agent = a.agent or next(iter(candidates(reviewers(), author) or candidates(reviewers())), None)
    if not agent:
        raise Fail("no reviewer is ready; see doctor, or name one with --agent")
    fields = agent_fields(st, agent, a.model)
    if a.model:
        remember(agent, a.model)
    ask_models(st, agent)
    with st.lock():
        d, t = new_task(
            st,
            kind="review",
            title=f"Review: {what}",
            **{**fields, "vendor": author},
            repo=str(st.repo),
            spec=a.about or "",
            base=base,
            sha=sha,
            reviewer=a.agent,
            reviewer_model=a.model,
            timeout=a.timeout or LIMIT,
        )
        t["cwd"] = str(d / "worktree")
        launch(st, d, t, work=False)
    warning = unguarded({**t, **fields})
    return follow(st, a, t, {"warnings": [warning]} if warning else None)


def cmd_merge(st, a):
    with st.lock():
        t = settled(st, a.id)
        if t["status"] == "needs_fix" and not a.skip_review:
            raise Fail(f"a reviewer rejected {a.id}: send it the findings, or --skip-review if the user agrees")
        t["merge"] = t["sure"] = True
        if a.skip_review and t.get("reviewer") is not False:
            t["waived"], t["reviewer"] = t.get("reviewer"), False
        launch(st, st.dir(a.id), t, work=False)
    return wait_for(st, [a.id])


def cmd_wait(st, a):
    # Without ids, also report what ended since the last call, so nothing is missed or repeated.
    ids = a.ids or [
        t["id"]
        for t in st.all()
        if t["status"] == "running" or (t["status"] != "cleaned" and t.get("run") and not seen(st, t).exists())
    ]
    return wait_for(st, ids, a.timeout)


def wait_for(st, ids, timeout=None):
    """Sleep until all of them have ended. Coming back earlier would cost the lead a turn for nothing."""

    def late(*_):
        raise TimeoutError

    signal.signal(signal.SIGALRM, late)
    try:
        signal.setitimer(signal.ITIMER_REAL, timeout or 0)
        for i in ids:
            while st.load(i)["status"] == "running":
                # The supervisor holds this lock while it lives, so the kernel wakes us the moment it ends.
                with open(st.dir(i) / "run.lock") as f:
                    fcntl.flock(f, fcntl.LOCK_SH)
    except TimeoutError:
        pass
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    tasks = [st.load(i) for i in ids]
    ended = [t for t in tasks if t["status"] != "running"]
    out = {"finished": [result(st, t, ROOM // len(ended)) for t in ended]}
    running = [t["id"] for t in tasks if t["status"] == "running"]
    return {**out, "running": running} if running else out


def cmd_status(st, a):
    """What runs or needs attention; answers that were read are done with."""
    return {
        "tasks": [
            {**brief(t), **({"next": t["next"]} if t.get("next") else {})}
            for t in st.all()
            if a.all
            or (
                t["status"] not in GONE
                and (t["kind"] == "work" or t["status"] == "running" or not seen(st, t).exists())
            )
        ]
    }


def cmd_show(st, a):
    t = st.load(a.id)
    out = result(st, t)
    out.update({k: t[k] for k in ("sha", "branch", "verify_cmd") if t.get(k)})
    if os.path.isdir(t["cwd"]):
        out["worktree"], out["uncommitted"] = t["cwd"], repo.dirty(t["cwd"])
    out["logs"] = str(st.dir(a.id))
    return out


def cmd_diff(st, a):
    t = st.load(a.id)
    if t["kind"] != "work":
        raise Fail(f"{a.id} is not a work task")
    diff = git("diff", t["base"], t["sha"], "--", *a.paths, cwd=st.repo)
    if len(diff) <= MAX_DIFF:
        return {"diff": diff}
    path = st.dir(a.id) / f"diff-{t['attempt']}.patch"
    path.write_text(diff)
    return {
        "too_long": f"{len(diff)} characters, saved to {path}",
        "changed": repo.changed_files({**t, "repo": str(st.repo)}, 60),
        "next": f"name the files that matter: diff {a.id} PATH...",
    }


def cmd_stop(st, a):
    out = []
    for tid in a.ids:
        d, end, signalled = st.dir(tid), time.time() + 20, False
        while alive(d):
            pid = read_task(d).get("pid")
            if pid and not signalled:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGTERM)
                signalled = True
            if time.time() > end:
                raise Fail(f"{tid} did not stop; inspect pid {pid}")
            time.sleep(0.1)
        t = st.load(tid)
        seen(st, t).touch()
        out.append(brief(t))
    return {"stopped": out}


def cmd_clean(st, a):
    with st.lock():
        tasks = [st.load(i) for i in a.ids]
        for t in tasks:
            if t["status"] == "running":
                raise Fail(f"{t['id']} is in use; stop it first")
            if t["kind"] == "work" and t["status"] != "cleaned" and not a.discard:
                if (t["status"] != "merged" and t["sha"] != t["base"]) or (os.path.isdir(t["cwd"]) and repo.altered(t)):
                    raise Fail(f"{t['id']} holds unmerged work; --discard deletes it permanently")
        for t in tasks:
            if t["status"] != "cleaned":
                repo.drop_worktree({**t, "repo": str(st.repo)})
                t["status"] = "cleaned"
                save(st.dir(t["id"]), t)
    return {"cleaned": a.ids}
