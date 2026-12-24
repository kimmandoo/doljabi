"""Git work on the user's repository: worktrees, commits and the merge."""

import contextlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from .common import UNATTENDED, Fail, git


def dirty(cwd):
    """Paths with uncommitted changes, new files included."""
    r = git("status", "--porcelain", "-z", cwd=cwd, check=False)
    if r.returncode:
        raise Fail(f"git status: {r.stderr.strip()}")
    fields, paths = r.stdout.split("\0"), []
    while fields:
        f = fields.pop(0)
        if f:
            paths.append(f[3:])
            if "R" in f[:2] or "C" in f[:2]:  # the old name follows as a field of its own
                fields.pop(0)
    return paths


def names(paths, most=5):
    """A short list for people and prompts."""
    return ", ".join(paths[:most]) + (f" and {len(paths) - most} more" if len(paths) > most else "")


def current_branch(repo):
    r = git("symbolic-ref", "-q", "--short", "HEAD", cwd=repo, check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def contains(repo, commit, other):
    """Whether the history of a commit includes another one."""
    return git("merge-base", "--is-ancestor", other, commit, cwd=repo, check=False).returncode == 0


def open_worktree(t):
    """Create the worktree of a task, or bring it back for a follow-up."""
    if os.path.isdir(t["cwd"]):
        return
    branch = t.get("branch")
    if not branch:
        where = ["--detach", t["cwd"], t["sha"]]
    elif git("rev-parse", "-q", "--verify", f"refs/heads/{branch}", cwd=t["repo"], check=False).returncode == 0:
        where = [t["cwd"], branch]
    else:
        where = ["-b", branch, t["cwd"], t["base"]]
    git(*UNATTENDED, "worktree", "add", "-f", "-q", *where, cwd=t["repo"])


def drop_worktree(t):
    if os.path.isdir(t["cwd"]):
        git("worktree", "remove", "--force", t["cwd"], cwd=t["repo"])
    if t.get("branch"):
        git("branch", "-D", t["branch"], cwd=t["repo"], check=False)


def restore(t):
    """Undo everything in the worktree that is not committed."""
    git("reset", "--hard", "-q", t["sha"], cwd=t["cwd"])
    git("clean", "-fdq", cwd=t["cwd"])


def altered(t):
    """Whether the worktree differs from the recorded commit."""
    return git("rev-parse", "HEAD", cwd=t["cwd"]) != t["sha"] or bool(dirty(t["cwd"]))


def checkpoint(t):
    """Commit what the agent left, so that check, review and merge all see the same thing."""
    wt = t["cwd"]
    git("add", "-A", cwd=wt)
    merging = git("rev-parse", "-q", "--verify", "MERGE_HEAD", cwd=wt, check=False).stdout.strip()
    if merging:  # the conflict is solved, so the work now builds on the user's branch as it is
        t["base"] = merging
    if merging or git("diff", "--cached", "--quiet", cwd=wt, check=False).returncode:
        message = f"{t['title']}\n\ndoljabi {t['id']} attempt {t['attempt']} ({t['agent']})"
        git(*UNATTENDED, "commit", "--no-verify", "-q", "-m", message, cwd=wt)
    t["sha"] = git("rev-parse", "HEAD", cwd=wt)


def conflicts(t, marked=False):
    """Files whose merge conflict is open; with marked, only those that still contain conflict markers."""
    r = git("diff", "--name-only", "--diff-filter=U", "-z", cwd=t["cwd"], check=False)
    files = [f for f in r.stdout.split("\0") if f]
    if not marked:
        return files
    paths = [(f, Path(t["cwd"]) / f) for f in files]
    return [f for f, p in paths if p.is_file() and re.search(rb"^(<{7}|>{7}) ", p.read_bytes(), re.M)]


def tip(t):
    r = git("rev-parse", "-q", "--verify", f"refs/heads/{t['onto']}", cwd=t["repo"], check=False)
    if r.returncode:
        raise Fail(f"the branch {t['onto']} no longer exists")
    return r.stdout.strip()


def catch_up(t):
    """Merge the user's branch into the task. Returns the files in conflict, which stay open for the worker."""
    target = tip(t)
    message = f"Merge {t['onto']} into {t['id']}"
    r = git(*UNATTENDED, "merge", "--no-ff", "-q", "-m", message, target, cwd=t["cwd"], check=False)
    files = conflicts(t)
    if r.returncode and not files:
        git("merge", "--abort", cwd=t["cwd"], check=False)
        raise Fail(f"cannot merge {t['onto']} into {t['id']}: {(r.stderr or r.stdout).strip()}")
    if not files:
        new = git("rev-parse", "HEAD", cwd=t["cwd"])
        if t.get("passed") == t["sha"]:  # nothing the reviewer approved has changed
            t["passed"] = new
        t.update(base=target, sha=new)
    return files


def land(t):
    """Put the work on the user's branch. False if that branch has moved on, so the work must catch up first.

    The merge commit is made beforehand, so the branch only moves forward to it. Git then keeps uncommitted
    changes in the user's checkout, and refuses before touching anything if they overlap.
    """
    repo, sha, target = t["repo"], t["sha"], tip(t)
    if contains(repo, target, sha):  # someone merged it already
        t["merged"] = target
        return True
    if not contains(repo, sha, target):
        return False
    message, ref = f"Merge {t['id']}: {t['title']}", f"refs/heads/{t['onto']}"
    commit = git("commit-tree", sha + "^{tree}", "-p", target, "-p", sha, "-m", message, cwd=repo)
    place = None
    for block in git("worktree", "list", "--porcelain", cwd=repo).split("\n\n"):
        lines = block.splitlines()
        if f"branch {ref}" in lines:
            place = lines[0].partition(" ")[2]
    for _ in range(4):
        if place:
            r = git("merge", "--ff-only", "-q", commit, cwd=place, check=False)
        else:  # refuses a branch that is in use, for example by a rebase
            r = git("fetch", "-q", "--no-write-fetch-head", ".", f"{commit}:{ref}", cwd=repo, check=False)
        if r.returncode == 0:
            t["merged"] = commit
            return True
        if ".lock" not in r.stderr:
            break
        time.sleep(1)  # an editor may be running git in the checkout at this moment
    overlap = re.findall(r"^\t(.+)$", r.stderr, re.M)
    raise Fail(
        f"the user has uncommitted changes in {names(overlap)} that the merge would overwrite"
        if overlap
        else f"git could not move {t['onto']}: {r.stderr.strip()}"
    )


def snapshot(repo, base=None):
    """(base, commit, description) of the user's own changes. Touches neither their files nor their index."""
    head = sha = git("rev-parse", "HEAD", cwd=repo)
    changed = dirty(repo)
    if changed:
        with tempfile.TemporaryDirectory() as tmp:
            index = os.path.join(tmp, "index")
            shutil.copy(git("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=repo), index)
            env = {**os.environ, "GIT_INDEX_FILE": index}
            git("add", "-A", cwd=repo, env=env)
            tree = git("write-tree", cwd=repo, env=env)
        sha = git("commit-tree", tree, "-p", head, "-m", "Uncommitted changes", cwd=repo)
    if base:
        return git("merge-base", base, sha, cwd=repo), sha, f"changes since {base}"
    if changed:
        return head, sha, "uncommitted changes"
    for ref in ("@{upstream}", "origin/HEAD", "main", "master"):
        r = git("merge-base", ref, "HEAD", cwd=repo, check=False)
        if r.returncode == 0 and r.stdout.strip() != head:
            return r.stdout.strip(), head, f"commits since {ref}"
    raise Fail("nothing to review: no uncommitted changes and no commits of its own; name a base with --base")


def changed_files(t, most=12):
    """One line with the size of the change per file."""
    rows = [x.split("\t") for x in git("diff", "--numstat", t["base"], t["sha"], cwd=t["repo"]).splitlines()]
    return names([f"{path} +{plus} -{minus}" for plus, minus, path in rows], most)


def own_check(root):
    """The command that probably checks this project, judging by its files. None if nothing hints at one."""
    root = Path(root)
    with contextlib.suppress(OSError, ValueError, AttributeError):
        test = (json.loads((root / "package.json").read_text()).get("scripts") or {}).get("test")
        if test and "no test specified" not in test:
            for lock, command in (
                ("pnpm-lock.yaml", "pnpm install --frozen-lockfile && pnpm test"),
                ("yarn.lock", "yarn install --frozen-lockfile && yarn test"),
                ("bun.lock", "bun install && bun run test"),
                ("package-lock.json", "npm ci && npm test"),
            ):
                if (root / lock).exists():
                    return command
            return "npm install && npm test"
    for name, command in (("Cargo.toml", "cargo test"), ("go.mod", "go test ./..."), ("gradlew", "./gradlew test")):
        if (root / name).exists():
            return command
    with contextlib.suppress(OSError):
        rule = re.search(r"^(test|check):", (root / "Makefile").read_text(errors="replace"), re.M)
        if rule:
            return f"make {rule[1]}"
    for name in ("pytest.ini", "conftest.py", "tests/conftest.py", "pyproject.toml", "setup.cfg", "tox.ini"):
        with contextlib.suppress(OSError):
            text = (root / name).read_text(errors="replace")
            if "pytest" in text or name.endswith(("pytest.ini", "conftest.py")):
                return "uv run pytest" if (root / "uv.lock").exists() else "python3 -m pytest"
    return "python3 -m unittest discover tests" if any(root.glob("tests/test_*.py")) else None
