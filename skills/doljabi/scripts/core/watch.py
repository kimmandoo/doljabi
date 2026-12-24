"""Live view of the workers, for a person at a terminal. It only reads what the supervisors record."""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unicodedata
from collections import deque
from pathlib import Path

from .common import Fail

ENTRY = str(Path(__file__).resolve().parent.parent / "doljabi.py")
# How each terminal is told to run a command in a new window.
TERMINALS = (
    ("x-terminal-emulator", "-e"),
    ("gnome-terminal", "--"),
    ("konsole", "-e"),
    ("xfce4-terminal", "-x"),
    ("kitty",),
    ("alacritty", "-e"),
    ("wezterm", "start", "--"),
    ("xterm", "-e"),
)
BACKLOG = 5  # events shown for a task that was already running
QUIET = 15  # seconds without output before we say so
ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-_])")
# Only the 16 theme colors, so the view follows the user's light or dark theme.
CODES = {
    "bold": "1",
    "dim": "2",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
}
WORKERS = ("cyan", "magenta", "blue")
FANCY = {
    "spin": "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", "bar": "│", "rule": "─", "dot": "·", "more": "…",
    "start": "◆", "check": "◇", "ok": "✔", "bad": "✘", "refused": "⊘",
    "run": "$", "read": "→", "edit": "✎", "say": "›", "tool": "•",
}  # fmt: skip
PLAIN = {
    "spin": "|/-\\", "bar": "|", "rule": "-", "dot": "-", "more": "~",
    "start": "*", "check": "?", "ok": "+", "bad": "x", "refused": "!",
    "run": "$", "read": "<", "edit": ">", "say": ":", "tool": "-",
}  # fmt: skip
WHY = {
    "verify_failed": "the check failed",
    "needs_fix": "the reviewer found problems",
    "conflict": "the branch has changed",
    "failed": "interrupted",
}
TOOLS = {
    "Read": "read", "Glob": "read", "Grep": "read", "Edit": "edit", "Write": "edit",
    "read": "read", "search": "read", "edit": "edit", "delete": "edit", "move": "edit", "execute": "run",
}  # fmt: skip


def clean(text):
    """One printable line. Worker output must not be able to control the user's terminal."""
    text = unicodedata.normalize("NFC", " ".join(ESCAPES.sub("", str(text)).split()))
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs"))


def cells(text):
    """Terminal columns the text takes; Hangul, Han and emoji take two."""
    return sum(
        0 if unicodedata.category(c) in ("Mn", "Me") else 2 if unicodedata.east_asian_width(c) in "WF" else 1
        for c in text
    )


def clip(text, width, more="…"):
    if cells(text) <= width:
        return text
    out, used = "", 0
    for c in text:
        used += cells(c)
        if used > width - 1:
            break
        out += c
    return out + more if width > 0 else ""


def window():
    """Terminal size. Some terminals report 0, which Python before 3.11 passes on as it is."""
    size = shutil.get_terminal_size()
    return os.terminal_size((size.columns or 80, size.lines or 24))


def clock(seconds):
    m, s = divmod(int(max(seconds, 0)), 60)
    return f"{m}:{s:02}"


def describe(kind, line):
    """What one line of an agent's event stream says it is doing, as a list of (symbol name, text)."""
    if kind == "exec":
        return [("say", line)]
    try:
        e = json.loads(line)
    except ValueError:
        return []
    if not isinstance(e, dict):
        return []
    what = e.get("type")
    if kind == "acp":
        text = e.get("title") or e.get("kind") or "tool"
        if what == "tool":
            return [(TOOLS.get(e.get("kind"), "tool"), text)]
        if what == "permission" and not e.get("allowed"):
            return [("refused", f"refused {text}")]
        return []
    if kind == "codex":
        item = e.get("item") or {}
        i = item.get("type")
        if what == "item.started" and i == "command_execution":
            return [("run", item.get("command"))]
        if what == "item.completed" and i == "file_change":
            return [("edit", f"{c.get('kind') or 'edit'} {c.get('path')}") for c in item.get("changes") or []]
        if what == "item.completed" and i in ("agent_message", "reasoning"):
            return [("say", item.get("text") or "")]
        return []
    out = []
    content = (e.get("message") or {}).get("content") if what == "assistant" else None
    for c in content if isinstance(content, list) else []:
        if c.get("type") == "text":
            out.append(("say", c.get("text") or ""))
        elif c.get("type") == "tool_use":
            args = c.get("input") or {}
            target = next((args[k] for k in ("file_path", "pattern", "command", "path") if args.get(k)), "")
            out.append((TOOLS.get(c.get("name"), "tool"), f"{c.get('name')} {target}"))
    return out


class Tail:
    """Complete new lines of a file that is still being written."""

    def __init__(self, path):
        self.path, self.pos = path, 0

    def read(self):
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = f.read()
        except FileNotFoundError:
            return []
        if not data and os.path.getsize(self.path) < self.pos:  # started over with a new session
            self.pos = 0
        data = data[: data.rfind(b"\n") + 1]
        self.pos += len(data)
        return data.decode(errors="replace").splitlines()


class View:
    def __init__(self, st, ascii_only=False):
        self.st = st
        term = os.environ.get("TERM", "")
        self.tty = sys.stdout.isatty() and term not in ("", "dumb")
        self.color = self.tty and not os.environ.get("NO_COLOR")
        # The Linux console font has few symbols. Other terminals show what their encoding allows.
        utf8 = (sys.stdout.encoding or "").lower().replace("-", "") == "utf8"
        self.sym = FANCY if utf8 and term != "linux" and not ascii_only else PLAIN
        self.tasks = {}  # (id, attempt) -> what we know of a running attempt
        self.seen = set()
        self.done = {"ok": 0, "bad": 0}
        self.buf = []  # lines to print above the panel
        self.history = deque(maxlen=200)  # recent lines, to lay out again when the window changes size
        self.size = None
        self.drawn = 0  # panel rows on screen
        self.last = None  # worker of the previous line
        self.tag = 10
        self.first = True

    def paint(self, names, text):
        return f"\x1b[{';'.join(CODES[n] for n in names.split())}m{text}\x1b[0m" if self.color and names else text

    def hue(self, t):
        return WORKERS[int(t["id"][1:]) % len(WORKERS)]

    def cut(self, text, width):
        return clip(text, width, self.sym["more"])

    def log(self, *line):
        self.history.append(line)
        self.layout(*line)

    def layout(self, t, mark, text, color="", style=""):
        width = window().columns if self.tty else 200
        name = f"{t['id']} {t['agent']}"
        self.tag = min(max(self.tag, len(name)), 20)
        same, self.last = self.last == t["id"], t["id"]
        if self.tty and width < 50:  # too narrow for a name column
            if not same:
                self.buf.append(self.paint("bold " + self.hue(t), self.cut(name, width)))
            head, room = "", width - 4
        else:
            shown = "" if same and self.tty else name
            head = self.paint("bold " + self.hue(t), " " + self.cut(shown, self.tag).ljust(self.tag) + " ")
            room = width - self.tag - 6
        text = self.paint(style, self.cut(clean(text), room))
        self.buf.append(f"{head}{self.paint(self.hue(t), self.sym['bar'])} {self.paint(color, self.sym[mark])} {text}")

    def refresh(self):
        for t in self.st.all():
            key = (t["id"], t.get("run"))
            if key not in self.seen:
                self.seen.add(key)
                if self.first and t["status"] != "running":
                    continue
                self.tasks[key] = {
                    "part": None,
                    "stage": "starting",
                    "now": ("more", "starting"),
                    "at": t["started"],
                    "reviews": t.get("old_reviews", 0),
                }
                again = " (continued)" if (t.get("run") or 1) > 1 else ""
                self.log(t, "start", f"{t['kind']}: {t['title']}{again}", self.hue(t), "bold")
            if key in self.tasks:
                w = self.tasks[key]
                self.follow(t, w)
                if t["status"] != "running":
                    self.finish(t)
                    del self.tasks[key]
        self.first = False

    def enter(self, t, w, part):
        """Show the step that a task has moved on to, and read that step's output from now on."""
        phase, n, who = part
        d, old = self.st.dir(t["id"]), w["part"]
        w.update(part=part, kind=t["type"], tail=None, at=time.time(), now=("more", "starting"))
        if phase == "queued":
            w.update(stage="waiting", now=("more", "for a free place"))
        elif phase == "check":
            w.update(
                stage="checking", kind="exec", tail=Tail(d / f"verify-{n}.log"), now=("run", clean(t["verify_cmd"]))
            )
            self.log(t, "check", f"checks: {t['verify_cmd']}", "yellow", "bold")
        elif phase == "review":
            r = t["reviewing"]
            w.update(stage=f"review by {r['agent']}", kind=r["type"], tail=Tail(d / who / "events-1.jsonl"))
            self.log(t, "check", f"review by {r['agent']}", "yellow", "bold")
        elif phase == "merge":
            w.update(stage="merging", now=("run", f"into {t['onto']}"))
        else:
            w.update(stage="working" if t["kind"] == "work" else "answering", tail=Tail(d / f"events-{n}.jsonl"))
            if old and n > old[1]:
                self.log(t, "bad", f"{WHY.get(t.get('why'), 'sent back')}; the worker goes on", "yellow")

    def follow(self, t, w):
        part = (t.get("phase"), t["attempt"], (t.get("reviewing") or {}).get("dir"))
        self.read(t, w)
        for r in (t.get("reviews") or [])[w["reviews"] :]:
            w["reviews"] += 1
            good = r["verdict"] == "PASS"
            text = f"{r['by']}: {r['verdict'].replace('_', ' ').lower()}. {r.get('summary') or ''}"
            self.log(t, "ok" if good else "bad", text, "green" if good else "yellow")
        if part != w["part"]:
            self.enter(t, w, part)
            self.read(t, w)

    def read(self, t, w):
        w["t"] = t
        lines = w["tail"].read() if w.get("tail") else []
        if not lines:
            return
        w["at"] = time.time()
        if w["stage"] == "checking":  # its lines only show in the panel; a test run can print thousands
            w["now"] = next((("say", c) for c in map(clean, reversed(lines)) if c), w["now"])
            return
        found = [
            (mark, clean(text or "").replace(t["cwd"] + "/", ""))
            for line in lines
            for mark, text in describe(w["kind"], line)
        ]
        found = [x for x in found if x[1]]
        for mark, text in found[-BACKLOG:] if self.first else found:
            self.log(t, mark, text, "yellow" if mark == "refused" else self.hue(t), "" if mark == "say" else "dim")
        if found:
            w["now"] = found[-1]

    def finish(self, t):
        good = t["status"] in ("done", "merged", "cleaned") and not t.get("next")
        parts = [f"{t['status'].replace('_', ' ')} in {clock((t.get('ended') or time.time()) - t['started'])}"]
        if (t.get("verify") or {}).get("sha") == t["sha"]:
            parts.append(f"checks {'passed' if t['verify']['exit'] == 0 else 'failed'}")
        if t.get("reviews"):
            good = good and (t["status"] == "merged" or t["reviews"][-1]["verdict"] == "PASS")
            parts.append(f"verdict {t['reviews'][-1]['verdict']}")
        if t.get("error"):
            parts.append(t["error"])
        mark, color = ("ok", "green") if good else ("bad", "red")
        self.done[mark] += 1
        self.log(t, mark, f" {self.sym['dot']} ".join(parts), color, "bold " + color)

    def row(self, left, right, width):
        """Painted (style, text) parts, with the right one placed by column so odd glyph widths cannot shift it."""
        room, out, used = width - (cells(right) + 2 if right else 0), "", 0
        for style, text in left:
            text = self.cut(text, room - used)
            used += cells(text)
            out += self.paint(style, text)
        if not right:
            return used, out
        return width - 1, out + f"\x1b[K\x1b[{width - cells(right)}G" + self.paint("dim", right)

    def panel(self):
        size, now, sym = window(), time.time(), self.sym
        width = max(size.columns, 12)
        counts = [f"{len(self.tasks)} running"] + [
            f"{n} {k}" for k, n in zip(("ok", "failed"), self.done.values()) if n
        ]
        text = f" doljabi {sym['dot']} " + f" {sym['dot']} ".join(counts) + " "
        rows = [self.row([("dim", sym["rule"] * 2), ("bold", self.cut(text, width - 4))], "", width - 1)]
        fill = min(width - 1, 100) - rows[0][0]
        rows[0] = (rows[0][0] + max(fill, 0), rows[0][1] + self.paint("dim", sym["rule"] * fill))
        if not self.tasks:
            rows.append(self.row([("dim", " waiting for a worker to start (Ctrl-C to close)")], "", width - 1))
        spin, inner = sym["spin"][int(now * 10) % len(sym["spin"])], min(width - 1, 100)
        fits = max((size.lines - 3) // 2, 0)
        shown = list(self.tasks.values())
        if size.lines < 5:
            return rows[: max(size.lines - 1, 0)]
        for w in shown[:fits]:
            t, quiet = w["t"], now - w["at"]
            right = clock(now - t["started"])
            if quiet > QUIET and width >= 50:
                right = f"quiet {clock(quiet)} {sym['dot']} {right}"
            hue, name = self.hue(t), f"{t['id']} {t['agent']}"
            left = [
                (hue, f" {spin} "),
                ("bold " + hue, name),
                ("", f"  {w['stage']}"),
                ("dim", f"  {clean(t['title'])}"),
            ]
            rows.append(self.row(left, right, inner))
            mark, text = w["now"]
            rows.append(self.row([(hue, f"   {sym[mark]} "), ("dim", text)], "", inner))
        if len(shown) > fits:
            rows.append(self.row([("dim", f"   +{len(shown) - fits} more")], "", inner))
        return rows

    def erase(self):
        up, self.drawn = self.drawn, 0
        return f"\x1b[{up}A\r" if up else ""

    def draw(self):
        """One write per frame, overwriting in place, so nothing flickers."""
        if not self.tty:
            out = "".join(line + "\n" for line in self.buf)
        else:
            out, rows, size = self.erase(), [text for _, text in self.panel()], window()
            if self.size and size != self.size:
                # Terminals differ in how they re-wrap old lines, so start from a clear screen.
                out, self.buf, self.last = "\x1b[H\x1b[2J", [], None
                for line in self.history:
                    self.layout(*line)
                self.buf = self.buf[-max(size.lines - len(rows) - 1, 1) :]
            self.size, self.drawn = size, len(rows)
            out += "".join(line + "\x1b[K\n" for line in self.buf + rows) + "\x1b[J"
        self.buf = []
        sys.stdout.write(out)
        sys.stdout.flush()

    def run(self):
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        # Buffer whole frames; a terminal is line-buffered by default.
        sys.stdout.reconfigure(errors="replace", line_buffering=False)
        try:
            if self.tty:
                sys.stdout.write("\x1b[?25l\x1b[?7l")  # hide the cursor; cut long lines instead of wrapping
            due = 0
            while True:
                if time.time() >= due:
                    self.refresh()
                    due = time.time() + 0.5
                self.draw()
                time.sleep(0.1 if self.tty else 0.5)
        except KeyboardInterrupt:
            pass
        finally:
            if self.tty:
                sys.stdout.write(self.erase() + "\x1b[J\x1b[?7h\x1b[?25h")
                sys.stdout.flush()


def windows(repo, command):
    """Ways to open the command where the user can see it, the least surprising first."""
    if os.environ.get("TMUX") and shutil.which("tmux"):
        yield ["tmux", "split-window", "-h", "-d", "-c", repo, shlex.join(command)]
    distro = os.environ.get("WSL_DISTRO_NAME")
    if distro:
        wsl = ["wsl.exe", "-d", distro, "--cd", repo, "--exec", *command]
        if shutil.which("wt.exe"):
            yield ["wt.exe", "-w", "new", *wsl]
        cmd = shutil.which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
        if os.path.exists(cmd):
            yield [cmd, "/c", "start", "doljabi", *wsl]
    elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        yield from ([*t, *command] for t in TERMINALS if shutil.which(t[0]))


def open_window(repo, ascii_only):
    # The new window does not inherit our environment everywhere, and must look at the same records.
    state = os.environ.get("XDG_STATE_HOME")
    command = ["env", f"XDG_STATE_HOME={state}"] if state else []
    command += [sys.executable, ENTRY, "watch", *(["--ascii"] if ascii_only else [])]
    for argv in windows(repo, command):
        # Windows programs complain about a Linux working directory.
        cwd = "/mnt/c" if ".exe" in argv[0] and os.path.isdir("/mnt/c") else repo
        quiet = subprocess.DEVNULL
        try:
            p = subprocess.Popen(argv, cwd=cwd, stdin=quiet, stdout=quiet, stderr=quiet, start_new_session=True)
            if p.wait(3) == 0:
                return {"opened": True}
        except subprocess.TimeoutExpired:  # this terminal stays in the foreground
            return {"opened": True}
        except OSError:
            pass
    raise Fail(
        f"no window could be opened; give the user this command: cd {shlex.quote(repo)} && {shlex.join(command)}"
    )


def cmd_watch(st, a):
    if a.open:
        return open_window(str(st.repo), a.ascii)
    View(st, a.ascii).run()
