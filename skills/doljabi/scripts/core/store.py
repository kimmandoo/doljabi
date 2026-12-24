"""Task records, locks and directories on disk."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path

from .common import Fail, git


class Store:
    def __init__(self, where=None):
        r = git("rev-parse", "--show-toplevel", cwd=where or os.getcwd(), check=False)
        if r.returncode:
            raise Fail("run this inside a git repository")
        self.repo = Path(r.stdout.strip())
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.repo)).resolve()
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        digest = hashlib.sha256(str(common).encode()).hexdigest()[:10]
        self.root = base / "doljabi" / f"{common.parent.name}-{digest}"
        (self.root / "tasks").mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextlib.contextmanager
    def lock(self):
        with open(self.root / "lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def dir(self, tid):
        if not re.fullmatch(r"t\d+", tid) or not (self.root / "tasks" / tid / "task.json").exists():
            raise Fail(f"unknown task: {tid}")
        return self.root / "tasks" / tid

    def load(self, tid):
        d = self.dir(tid)
        t = read_task(d)
        # Re-read after seeing the lock free: the supervisor may have just finished.
        if t["status"] == "running" and not alive(d):
            t = read_task(d)
            if t["status"] == "running":
                t["status"] = "lost"
                t["error"] = "its supervisor was killed, for example by a restart of the computer"
                t["next"] = go_on_hint(t)
        return t

    def all(self):
        ids = [p.parent.name for p in (self.root / "tasks").glob("t*/task.json")]
        return [self.load(i) for i in sorted(ids, key=lambda s: int(s[1:]))]


def go_on_hint(t):
    """How to take up a task that was interrupted."""
    return "run the review again" if t["kind"] == "review" else f"send {t['id']} lets it continue"


def read_task(d):
    return json.loads((d / "task.json").read_text())


def save(d, t):
    tmp = d / f"task.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(t, ensure_ascii=False, indent=1))
    tmp.replace(d / "task.json")


def alive(d):
    """The supervisor holds this lock for its lifetime, so a reused PID cannot fool us."""
    with open(d / "run.lock", "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)  # shared, so observers never block each other
            return False
        except BlockingIOError:
            return True


def new_task(st, **fields):
    n = 1 + max([int(p.name[1:]) for p in (st.root / "tasks").glob("t*")], default=0)
    d = st.root / "tasks" / f"t{n}"
    d.mkdir(mode=0o700)
    return d, {"id": f"t{n}", **fields}
