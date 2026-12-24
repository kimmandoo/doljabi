"""Live view of the workers, for a person at a terminal. It only reads what the supervisors record."""

import contextlib
import fcntl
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
from .config import config, set_option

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
BACKLOG = 12  # events shown for a task that was already running
QUIET = 15  # seconds without output before we say so
IDLE = 600  # seconds after the last task until a window that we opened closes
OPENING = 30  # seconds a new window may take until its view runs
WIDEST, TALLEST = 110, 14  # columns of the view, rows of a card
ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-_])")
# Only the 16 theme colors, so the view follows the user's light or dark theme.
CODES = {
    "bold": "1",
    "dim": "2",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "cyan": "36",
}
FANCY = {
    "spin": "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", "h": "─", "v": "│", "tl": "╭", "tr": "╮", "bl": "╰", "br": "╯", "dot": "·", "more": "…",
    "ok": "✓", "bad": "✗", "todo": "○", "new": "◆", "refused": "⊘",
    "run": "$", "read": "→", "edit": "✎", "say": "›", "tool": "•",
}  # fmt: skip
PLAIN = {
    "spin": "|/-\\", "h": "-", "v": "|", "tl": "+", "tr": "+", "bl": "+", "br": "+", "dot": "-", "more": "~",
    "ok": "+", "bad": "x", "todo": ".", "new": "*", "refused": "!",
    "run": "$", "read": "<", "edit": ">", "say": ":", "tool": "-",
}  # fmt: skip
ENDS = {
    "needs_fix": "the reviewer wants changes",
    "verify_failed": "the check still fails",
    "conflict": "merge conflict",
    "timeout": "got stuck",
    "lost": "interrupted",
}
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


def wrap(text, width, most, more="…"):
    """At most so many lines, broken between words where that wastes little."""
    lines = []
    while len(lines) < most - 1 and cells(text) > width:
        head = clip(text, width + 1, "")
        space = head.rfind(" ")
        if text[len(head) : len(head) + 1] != " " and space > len(head) // 2:
            head = head[:space]
        lines.append(head)
        text = text[len(head) :].lstrip()
    return [*lines, clip(text, width, more)]


def window():
    """Terminal size. Some terminals report 0, which Python before 3.11 passes on as it is."""
    size = shutil.get_terminal_size()
    return os.terminal_size((size.columns or 80, size.lines or 24))


def clock(seconds):
    m, s = divmod(int(max(seconds, 0)), 60)
    return f"{m // 60}:{m % 60:02}:{s:02}" if m >= 60 else f"{m}:{s:02}"


def unwrapped(command):
    """Codex runs everything as bash -lc '...'; only what is inside tells the user anything."""
    with contextlib.suppress(ValueError):
        argv = shlex.split(command)
        if len(argv) == 3 and re.fullmatch(r"(\S*/)?(ba|z)?sh", argv[0]) and argv[1] in ("-c", "-lc"):
            return argv[2]
    return command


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
            return [("run", unwrapped(item.get("command") or ""))]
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
    """One card per running task. A screen that is no terminal gets the same news line by line."""

    def __init__(self, st, ascii_only=False, until_idle=False):
        self.st, self.until_idle = st, until_idle
        term = os.environ.get("TERM", "")
        self.tty = sys.stdout.isatty() and term not in ("", "dumb")
        self.color = self.tty and not os.environ.get("NO_COLOR")
        # The Linux console font has few symbols. Other terminals show what their encoding allows.
        utf8 = (sys.stdout.encoding or "").lower().replace("-", "") == "utf8"
        self.sym = FANCY if utf8 and term != "linux" and not ascii_only else PLAIN
        self.tasks = {}  # (id, run) -> what we know of a running task
        self.seen = set()
        self.ended = []  # how tasks ended, the latest last
        self.first = True
        self.busy = time.time()  # when a task was last running

    # What happens

    def note(self, w, mark, text, color="", style=""):
        """Add a line to the card of a task."""
        text = clean(text)
        if not self.tty:
            name = f"{w['t']['id']} {w['t']['agent']}"
            print(f"{name:<10} {self.sym[mark]} {self.cut(text, 200)}")
        elif text and (not w["log"] or w["log"][-1][:2] != (mark, text)):
            w["log"].append((mark, text, color, style))

    def refresh(self):
        try:
            tasks = self.st.all()
        except (Fail, OSError):  # a task was removed at this very moment
            return
        for t in tasks:
            key = (t["id"], t.get("run"))
            if key not in self.seen:
                self.seen.add(key)
                if self.first and t["status"] != "running":
                    continue
                self.ended = [e for e in self.ended if e["id"] != t["id"]]
                self.tasks[key] = w = {
                    "t": t,
                    "part": None,
                    "doing": "starting",
                    "live": None,
                    "log": deque(maxlen=60),
                    "at": t["started"],
                    "reviews": t.get("old_reviews", 0),
                }
                if not self.tty or (t.get("run") or 1) > 1:
                    again = " (continued)" if (t.get("run") or 1) > 1 else ""
                    self.note(w, "new", f"{t['title']}{again}", "cyan")
            if key in self.tasks:
                w = self.tasks[key]
                w["t"] = t
                self.follow(t, w)
                if t["status"] != "running":
                    self.finish(t, w)
                    del self.tasks[key]
        self.first = False
        if self.tasks:
            self.busy = time.time()

    def enter(self, t, w, part):
        """Show the step that a task has moved on to, and read that step's output from now on."""
        phase, n, who = part
        d, old = self.st.dir(t["id"]), w["part"]
        w.update(part=part, kind=t["type"], tail=None, at=time.time(), live=None)
        if phase == "queued":
            w["doing"] = "waiting for a free place"
        elif phase == "check":
            w.update(doing="running the check", kind="exec", tail=Tail(d / f"verify-{n}.log"))
            self.note(w, "run", t["verify_cmd"], "cyan")
        elif phase == "review":
            r = t["reviewing"]
            w.update(doing=f"{r['agent']} is reviewing", kind=r["type"], tail=Tail(d / who / "events-1.jsonl"))
            self.note(w, "new", f"review by {r['agent']}", "cyan")
        elif phase == "merge":
            w["doing"] = f"merging into {t['onto']}"
        else:
            does = "working" if t["kind"] == "work" else "answering"
            w.update(doing=f"{t['agent']} is {does}", tail=Tail(d / f"events-{n}.jsonl"))
            if old and n > old[1]:
                self.note(w, "bad", f"{WHY.get(t.get('why'), 'sent back')}; the worker goes on", "yellow")

    def follow(self, t, w):
        part = (t.get("phase"), t["attempt"], (t.get("reviewing") or {}).get("dir"))
        self.read(t, w)
        for r in (t.get("reviews") or [])[w["reviews"] :]:
            w["reviews"] += 1
            good = r["verdict"] == "PASS"
            text = f"{r['by']}: {'approved' if good else 'needs changes'}. {r.get('summary') or ''}"
            self.note(w, "ok" if good else "bad", text, "green" if good else "yellow")
        if part != w["part"]:
            self.enter(t, w, part)
            self.read(t, w)

    def read(self, t, w):
        lines = w["tail"].read() if w.get("tail") else []
        if not lines:
            return
        w["at"] = time.time()
        if (w["part"] or [None])[0] == "check":  # a test run can print thousands of lines; the last one is enough
            w["live"] = next((c for c in map(clean, reversed(lines)) if c), w["live"])
            return
        found = [
            (mark, clean(text or "").replace(t["cwd"] + "/", ""))
            for line in lines
            for mark, text in describe(w["kind"], line)
        ]
        for mark, text in [x for x in found if x[1]][-BACKLOG if self.first else 0 :]:
            self.note(w, mark, text, "yellow" if mark == "refused" else "", "" if mark == "say" else "dim")

    def finish(self, t, w):
        good = t["status"] in ("done", "merged", "cleaned") and not t.get("next")
        parts = [f"merged into {t['onto']}" if t["status"] == "merged" else ENDS.get(t["status"], t["status"])]
        if (t.get("verify") or {}).get("sha") == t["sha"]:
            parts.append(f"check {'passed' if t['verify']['exit'] == 0 else 'failed'}")
        last = (t.get("reviews") or [None])[-1]
        if last and last["sha"] == t["sha"] and last["verdict"] == "PASS":
            parts.append(f"approved by {last['by']}")
        if t.get("next"):
            parts.append("your agent decides what is next")
        report = [x for x in map(clean, (t.get("report") or "").splitlines()) if x]
        said = report[-1 if t["type"] == "exec" else 0] if report else ""
        e = {
            "id": t["id"],
            "title": clean(t["title"]),
            "agent": t["agent"],
            "good": good,
            "how": f" {self.sym['dot']} ".join(parts),
            "said": clean(t["error"]) if t.get("error") else said,
            "took": clock((t.get("ended") or time.time()) - t["started"]),
        }
        self.ended.append(e)
        if not self.tty:
            self.note(w, "ok" if good else "bad", f"{e['how']} {self.sym['dot']} {e['took']}")

    # How it looks

    def cut(self, text, width):
        return clip(text, width, self.sym["more"])

    def paint(self, names, text):
        return f"\x1b[{';'.join(CODES[n] for n in names.split())}m{text}\x1b[0m" if self.color and names else text

    def row(self, left, right, width, box=False):
        """(style, text) parts from the left and from the right edge.

        The right ones and the frame are placed by column, so a glyph of unexpected width cannot shift them.
        """
        edge = 3 if box else 0
        size = sum(cells(text) for _, text in right)
        room = width - 1 - 2 * edge + box
        if size + 8 > room:
            right, size = [], 0
        out, used = " " + (self.paint("dim", self.sym["v"]) + " " if box else ""), 0
        for style, text in left:
            text = self.cut(text, room - (size + 2 if size else 0) - used)
            used += cells(text)
            out += self.paint(style, text)
        out += "\x1b[K"
        if size:
            out += f"\x1b[{width - size + 1 - (2 if box else 0)}G" + "".join(self.paint(*x) for x in right)
        return out + (f"\x1b[{width}G" + self.paint("dim", self.sym["v"]) if box else "")

    def steps(self, t, room):
        """The way from work to merge, and how far the task is."""
        names, phase = list(t.get("steps") or []), t.get("phase")
        if phase not in ("queued", *names):
            names = [phase or "work"]
        at = names.index(phase) if phase in names else -1
        parts = []
        for i, name in enumerate(names):
            name = "answer" if name == "work" and t["kind"] == "ask" else name
            if i:
                parts.append(("dim", f" {self.sym['h'] * 2} "))
            if i < at:
                parts += [("green", self.sym["ok"]), ("", f" {name}")]
            elif i == at:
                parts.append(("bold cyan", f"{self.spin()} {name}"))
            else:
                parts.append(("dim", f"{self.sym['todo']} {name}"))
        if sum(cells(text) for _, text in parts) > room:
            return [parts[2 * at if at < 1 else at * 3], ("dim", f"  {at + 1} of {len(names)}")]
        return parts

    def spin(self):
        return self.sym["spin"][int(time.time() * 10) % len(self.sym["spin"])]

    def timing(self, w):
        now, quiet = time.time(), time.time() - w["at"]
        idle = f"quiet {clock(quiet)} {self.sym['dot']} " if quiet > QUIET else ""
        return idle + clock(now - w["t"]["started"])

    def card(self, w, height, width):
        """A framed task: its steps, and as much of the latest activity as fits."""
        t, s = w["t"], self.sym
        who, took = self.cut(t["agent"], 16), clock(time.time() - t["started"])
        right = f" {who} {s['dot']} {self.timing(w)} "
        if cells(right) > width // 2:
            right = f" {who} {s['dot']} {took} "
        name = self.cut(f"{t['id']} {clean(t['title'])}", width - cells(right) - 8)
        fill = s["h"] * (width - cells(name) - cells(right) - 7)
        top = " " + self.paint("dim", s["tl"] + s["h"]) + " " + self.paint("bold", name) + " " + self.paint("dim", fill)
        top += f"\x1b[K\x1b[{width - cells(right) - 1}G" + self.paint("dim", right + s["h"] + s["tr"])
        steps, doing = self.steps(t, width - 6), [("dim", w["doing"])]
        if sum(cells(text) for _, text in steps + doing) + 2 > width - 6:
            doing = []
        rows = [top, self.row(steps, doing, width, True)]
        if height >= 8:
            rows.append(self.row([], [], width, True))
        rows += self.body(w, height - 1 - len(rows), width)
        return [*rows, " " + self.paint("dim", s["bl"] + s["h"] * (width - 3) + s["br"]) + "\x1b[K"]

    def body(self, w, height, width):
        entries = [*w["log"], *([("say", w["live"], "", "dim")] if w["live"] else [])]
        rows, room = [], width - 7
        for i, (mark, text, color, style) in enumerate(reversed(entries)):
            left = height - len(rows)
            if left <= 0:
                break
            lines = wrap(text, room, min(3 if mark in ("say", "ok", "bad") else 1, left), self.sym["more"])
            style = "" if i == 0 else style  # the latest line stands out
            rows = [
                self.row([(color or "dim", f"{'' if n else self.sym[mark]:<2}"), (style, line)], [], width, True)
                for n, line in enumerate(lines)
            ] + rows
        return rows

    def result(self, e, lines, width):
        """A finished task in one to three lines."""
        mark, color = ("ok", "green") if e["good"] else ("bad", "yellow")
        right = f"{e['agent']} {self.sym['dot']} {e['took']}"
        first = [("bold " + color, f"{self.sym[mark]} "), ("bold", f"{e['id']} {e['title']}")]
        if lines == 1:
            return [self.row([*first, ("dim", f"  {e['how']}")], [("dim", right)], width)]
        rows = [self.row(first, [("dim", right)], width), self.row([(color, f"  {e['how']}")], [], width)]
        said = wrap(e["said"], width - 4, lines - 2, self.sym["more"]) if e["said"] and lines > 2 else []
        return rows + [self.row([("dim", f"  {line}")], [], width) for line in said]

    def frame(self):
        """All rows of the screen."""
        size, dot = window(), f" {self.sym['dot']} "
        width, height = max(min(size.columns - 1, WIDEST), 10), max(size.lines - 1, 1)
        counts = [f"{len(self.tasks)} running"] * bool(self.tasks) + [f"{len(self.ended)} finished"] * bool(self.ended)
        head = self.row(
            [("bold cyan", "doljabi"), ("dim", f"  {self.st.repo.name}")], [("dim", dot.join(counts))], width
        )
        foot = "Ctrl+C closes this view. The work goes on."
        if not self.tasks:
            left = IDLE - (time.time() - self.busy)
            foot = (
                f"Closes in {clock(left)}{dot}Ctrl+C closes it now" if self.until_idle else "Ctrl+C closes this view."
            )
        room = height - 4  # the head, the foot, and a blank line next to each
        if room < 1:
            return [head][:height]
        rows = self.running(room, width) if self.tasks else self.idle(room, width)
        rows = [head, "\x1b[K", *rows[:room]]
        rows += ["\x1b[K"] * (height - 1 - len(rows))
        return [*rows, self.row([("dim", foot)], [], width)]

    def running(self, room, width):
        cards = list(self.tasks.values())
        done = min(len(self.ended), max(room - 5 * len(cards) - 1, 0), 4)
        each = min((room - (done + 1 if done else 0)) // len(cards), TALLEST)
        rows = []
        if each >= 4 and width >= 40:
            for w in cards:
                rows += self.card(w, each, width)
        else:
            fits = room if len(cards) <= room else room - 1
            for w in cards[:fits]:
                name = [("bold cyan", f"{self.spin()} "), ("bold", f"{w['t']['id']} {clean(w['t']['title'])}")]
                rows.append(self.row([*name, ("dim", f"  {w['doing']}")], [("dim", self.timing(w))], width))
            if len(cards) > fits:
                rows.append(self.row([("dim", f"+{len(cards) - fits} more")], [], width))
        if done:
            rows.append("\x1b[K")
            for e in self.ended[-done:]:
                rows += self.result(e, 1, width)
        return rows

    def idle(self, room, width):
        if not self.ended:
            return [self.row([("", "Waiting for a worker to start")], [], width)]
        rows = []
        for e in reversed(self.ended):  # the latest first, since the oldest may not fit
            more = self.result(e, 5, width)
            if len(rows) + len(more) > room:
                more = self.result(e, 1, width)
            if len(rows) + len(more) > room:
                break
            rows += [*more, "\x1b[K"]
        return rows

    def draw(self):
        """One write per frame, overwriting in place, so nothing flickers."""
        if self.tty:
            sys.stdout.write("\x1b[H" + "\n".join(self.frame()) + "\x1b[J")
        sys.stdout.flush()

    def over(self):
        """Whether a window that opened by itself has done its duty."""
        return self.until_idle and not self.tasks and time.time() - self.busy > IDLE

    def run(self):
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        # Buffer whole frames; a terminal is line-buffered by default.
        sys.stdout.reconfigure(errors="replace", line_buffering=False)
        try:
            if self.tty:
                # A screen of its own, no cursor, and long lines are cut instead of wrapped.
                sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[H\x1b[J")
            due = 0
            while not self.over():
                if time.time() >= due:
                    self.refresh()
                    due = time.time() + 0.5
                self.draw()
                time.sleep(0.1 if self.tty else 0.5)
        except KeyboardInterrupt:
            pass
        finally:
            if self.tty:
                sys.stdout.write("\x1b[H\x1b[J\x1b[?7h\x1b[?25h\x1b[?1049l")
                for e in self.ended:  # what the user still finds in the terminal afterwards
                    print(f"{self.sym['ok' if e['good'] else 'bad']} {e['id']} {e['title']}: {e['how']}")
                sys.stdout.flush()


def open_views(st):
    """The file that every open view of this repository keeps locked."""
    return st.root / "watch.lock"


def show(st):
    """Let the user see the work, unless they do not want that or see it already. Never gets in the way of a task."""
    if config().get("watch") is False:
        return
    asked = st.root / "watch.opened"
    with contextlib.suppress(Fail, OSError):
        with st.lock(), open(open_views(st), "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            # Tasks are often started in a row, faster than a window opens.
            if asked.exists() and time.time() - asked.stat().st_mtime < OPENING:
                return
            asked.touch()
        open_window(str(st.repo), False)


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
    for argv in windows(repo, [*command, "--until-idle"]):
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
    if a.on or a.off:
        set_option("watch", False if a.off else None)
        return {"opens_with_a_task": a.on}
    if a.open:
        return open_window(str(st.repo), a.ascii)
    with open(open_views(st), "a") as f:
        fcntl.flock(f, fcntl.LOCK_SH)
        View(st, a.ascii, a.until_idle).run()
