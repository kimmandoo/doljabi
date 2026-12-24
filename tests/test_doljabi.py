"""Exercises the real CLI end to end with fake agent binaries."""

import contextlib
import itertools
import json
import os
import pty
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

CLI = Path(__file__).resolve().parents[1] / "skills/doljabi/scripts/doljabi.py"
FAKES = Path(__file__).resolve().parent / "fakes"
BWRAP = subprocess.run("bwrap --dev-bind / / true", shell=True, capture_output=True).returncode == 0


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        for name, fake in (("codex", "native.py"), ("claude", "native.py"), ("acp", "acp.py")):
            shutil.copy(FAKES / fake, root / name)
        self.log = root / "log"
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "AGY_", "ANTIGRAVITY"))},
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CONFIG_HOME": str(root / "cfg"),
            "DOLJABI_CODEX_BIN": str(root / "codex"),
            "DOLJABI_CLAUDE_BIN": str(root / "claude"),
            "DOLJABI_KIMI_BIN": str(root / "acp"),
            "DOLJABI_OPENCODE_BIN": str(root / "acp"),
            "DOLJABI_GROK_BIN": str(root / "acp"),
            "DOLJABI_MINIMAX_BIN": str(root / "acp"),
            "DOLJABI_GLM_BIN": str(root / "claude"),
            "DOLJABI_DEEPSEEK_BIN": str(root / "claude"),
            "DOLJABI_NO_BROWSER": "1",
            "DOLJABI_NO_KEY_CHECK": "1",
            "FAKE_LOG": str(self.log),
            "CLI": str(CLI),
            "ANTIGRAVITY_X": "secret",
        }
        # Without these there is nowhere to open a window, so the tests leave the developer's screen alone.
        for k in ("DOLJABI_WORKER", "TMUX", "WSL_DISTRO_NAME", "DISPLAY", "WAYLAND_DISPLAY"):
            self.env.pop(k, None)
        # The user has confirmed all models already; the tests about models start without this.
        days = [time.strftime("%F", time.localtime(time.time() + n * 86400)) for n in (0, 1)]
        days.append("1")  # the conversation that some tests name
        agents = ("codex", "claude", "kimi", "opencode", "grok", "minimax", "glm", "deepseek")
        self.models = root / "cfg/doljabi/models.json"
        self.models.parent.mkdir(parents=True)
        self.models.write_text(json.dumps({a: {"used": [None], "sessions": days} for a in agents}))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        (self.repo / "a").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def git(self, *a):
        return subprocess.run(["git", *a], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name, text):
        (self.repo / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-qm", name)

    def cli(self, *a, text=None, ok=True, **env):
        r = subprocess.run(
            [sys.executable, str(CLI), *a],
            cwd=self.repo,
            env={**self.env, **env},
            input=text,
            capture_output=True,
            text=True,
            timeout=40,
        )
        out = json.loads(r.stdout)  # exactly one JSON value: anything printed while waiting would wake the lead
        self.assertEqual((out["ok"], r.returncode == 1), (ok, not ok), r.stdout + r.stderr)
        # The exit code stops a shell chain when a task needs the lead.
        self.assertEqual(r.returncode == 2, any(t.get("next") for t in out.get("finished", [])))
        return out

    def config(self, **data):
        d = Path(self.tmp.name) / "cfg/doljabi"
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.json").write_text(json.dumps(data))

    def run_task(self, text, *extra, agent="codex", **env):
        """The whole way from the task to the merge in one call."""
        return self.cli("start", "--agent", agent, *extra, "--wait", text=text, **env)["finished"][0]

    def work(self, text, *extra, agent="codex", **env):
        """Only the worker and its check."""
        return self.run_task(text, "--no-review", "--no-merge", *extra, agent=agent, **env)

    def background(self, text, *extra, agent="codex", **env):
        return self.cli("start", "--agent", agent, *extra, text=text, **env)["started"]

    def hold(self):
        """A task that hangs, once its agent runs."""
        tid = self.background("WRITE b x HANG")
        self.until(lambda: (self.dir(tid) / "worktree/b").exists())
        return tid

    def until(self, condition):
        end = time.time() + 15
        while not condition():
            self.assertLess(time.time(), end, "gave up waiting")
            time.sleep(0.03)

    def dir(self, tid):
        return next((Path(self.tmp.name) / "state/doljabi").glob(f"*/tasks/{tid}"))

    def record(self, tid):
        return json.loads((self.dir(tid) / "task.json").read_text())

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def names(self):
        return [c["name"] for c in self.calls()]

    # From the task to the merge

    def test_one_call_takes_a_task_from_start_to_merge(self):
        s = self.run_task("# Add b\nWRITE b one", "--verify", "touch junk; grep one b")
        self.assertEqual((s["status"], s["title"], s["check"]), ("merged", "Add b", "passed"))
        self.assertEqual(s["review"], {"by": "claude", "verdict": "PASS"})
        self.assertEqual((s["changed"], s["merged"][-8:]), ("b +1 -0", " on main"))
        self.assertLess(len(json.dumps(s)), 330)
        self.assertEqual(self.names(), ["codex", "claude"])
        self.assertFalse(any(c["leak"] for c in self.calls()))
        self.assertEqual((self.repo / "b").read_text(), "one\n")
        self.assertFalse((self.repo / "junk").exists())
        # Nothing is left to tidy up.
        self.assertEqual(self.git("branch", "--list", "doljabi/*"), "")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        self.assertEqual(self.cli("status")["tasks"], [])

    def test_worker_solves_failed_check_and_findings_without_the_lead(self):
        # The fake writes what its prompt says; the check and the reviewer each tell it what to write.
        check = "grep -Eq 'BADWORK|fixed' b || { echo WRITE b BADWORK; exit 1; }"
        s = self.run_task("WRITE b one", "--verify", check)
        self.assertEqual((s["status"], s["check"], s["review"]["verdict"]), ("merged", "passed", "PASS"))
        self.assertEqual((self.repo / "b").read_text(), "fixed\n")
        self.assertEqual(self.names(), ["codex", "codex", "claude", "codex", "claude"])
        self.assertTrue(all("resume" in c["argv"] for c in self.calls()[1:4:2]))
        self.assertIn("The check `", self.calls()[1]["prompt"])
        # The second review knows what the first one asked for, and what the author said to that.
        last = self.calls()[-1]["prompt"]
        self.assertIn("# Earlier review", last)
        self.assertIn("WRITE b fixed", last)
        self.assertIn("The author's answer:\nreport", last)
        # It gets only what is new since then, and is told where to find the rest.
        self.assertIn("-BADWORK\n+fixed", last)
        path = re.search(r"the whole change is in (\S+)\. Look", last)[1]
        self.assertIn("@@ -0,0 +1 @@\n+fixed", Path(path).read_text())
        self.assertNotIn("the whole change is in", self.calls()[2]["prompt"])

    def test_another_reviewer_sees_the_whole_change(self):
        self.run_task("WRITE b BADWORK", "--fixes", "0", "--no-merge")
        self.cli("send", "t1", "WRITE c two", "--wait")
        self.assertIn("the whole change is in", self.calls()[-1]["prompt"])
        self.cli("review", "t1", "--agent", "kimi", "--wait")
        asked = self.calls()[-1]["calls"][-1][1]["prompt"][0]["text"]
        self.assertIn("+two", asked)
        self.assertNotIn("the whole change is in", asked)

    def test_reviewer_that_cannot_work_is_asked_only_once(self):
        asked = Path(self.tmp.name) / "asked"
        script = f"echo x >> {asked}; echo Invalid API key >&2; exit 1"
        self.config(reviewers=["dud", "claude"], dud={"type": "exec", "vendor": "x", "command": ["sh", "-c", script]})
        s = self.run_task("WRITE b BADWORK")
        self.assertEqual((s["status"], s["review"]["by"]), ("merged", "claude"))
        self.assertEqual(self.names(), ["codex", "claude", "codex", "claude"])
        self.assertEqual(asked.read_text(), "x\n")

    def test_disagreement_is_left_to_the_lead(self):
        s = self.run_task("WRITE b STUBBORN")
        self.assertEqual((s["status"], s["review"]["verdict"]), ("needs_fix", "NEEDS_FIX"))
        self.assertEqual(s["review"]["findings"], ["1. [major] b: p"])
        self.assertIn("changed nothing", s["error"])
        self.assertIn("--findings", s["next"])
        self.assertEqual(self.names(), ["codex", "claude", "codex"])  # and no fourth call for the same answer
        self.assertIn("rejected", self.cli("merge", "t1", ok=False)["error"])
        self.assertIn("1 to 1", self.cli("send", "t1", "--findings", "2", ok=False)["error"])
        self.assertFalse((self.repo / "b").exists())
        s = self.cli("send", "t1", "it is wrong. WRITE b good", "--findings", "1", "--wait")["finished"][0]
        self.assertIn("- [major] b: p Suggested fix: none", self.calls()[3]["prompt"])
        self.assertEqual((s["status"], (self.repo / "b").read_text()), ("merged", "good\n"))
        # What the lead added later is part of the task that the reviewer checks.
        self.assertIn("it is wrong", self.calls()[-1]["prompt"].split("# Diff")[0])

    def test_user_can_overrule_the_reviewer(self):
        self.run_task("WRITE b STUBBORN", "--fixes", "0")
        self.assertEqual(self.names(), ["codex", "claude"])
        self.assertEqual(self.cli("merge", "t1", "--skip-review")["finished"][0]["status"], "merged")

    def test_minor_findings_do_not_block(self):
        s = self.run_task("WRITE b NITPICK")
        self.assertEqual((s["status"], s["review"]["findings"]), ("merged", ["1. [minor] b: p"]))

    def test_check_that_stays_red_comes_back_to_the_lead(self):
        s = self.run_task("WRITE b one", "--verify", "echo why; date +WRITE\\ b\\ %N; exit 3", "--fixes", "2")
        self.assertEqual((s["status"], s["check"]), ("verify_failed", "failed with exit 3"))
        self.assertIn("why", s["check_output"])
        self.assertEqual(self.names(), ["codex"] * 3)
        self.assertIn("send t1 first", self.cli("review", "t1", ok=False)["error"])
        self.assertIn("send t1 first", self.cli("merge", "t1", "--skip-review", ok=False)["error"])
        # A corrected check needs no worker.
        s = self.cli("send", "t1", "--verify", "true", "--wait")["finished"][0]
        self.assertEqual((s["status"], self.names()), ("merged", ["codex"] * 3 + ["claude"]))
        # A worker that changes nothing is not asked again, and the lead need not repeat the output.
        self.assertEqual(self.work("WRITE c one", "--verify", "exit 1", "--fixes", "5")["status"], "verify_failed")
        self.assertEqual(len(self.names()), 6)
        self.cli("send", "t2", "--fixes", "0", "--wait")
        self.assertIn("The check `exit 1` failed", self.calls()[-1]["prompt"])
        # Whoever takes over with a new check has work to do, too. One word is a message, not a file.
        s = self.cli("send", "t2", "continue", "--agent", "claude", "--verify", "true", "--wait")["finished"][0]
        self.assertEqual((s["status"], s["agent"], self.names()[-1]), ("done", "claude", "claude"))
        self.assertIn("exit 1", self.calls()[-1]["prompt"])

    def test_work_without_any_evidence_is_not_merged(self):
        s = self.run_task("WRITE b one", "--no-review")
        self.assertEqual((s["status"], s["check"]), ("done", "none"))
        self.assertIn("ask the user", s["next"])
        self.assertFalse((self.repo / "b").exists())
        self.assertEqual(self.cli("merge", "t1")["finished"][0]["status"], "merged")

    def test_user_who_wants_to_look_first(self):
        s = self.run_task("WRITE b one", "--no-merge")
        self.assertEqual((s["status"], s["review"]["verdict"], "next" in s), ("done", "PASS", False))
        self.assertIn("+one", self.cli("diff", "t1")["diff"])
        self.assertEqual(self.cli("merge", "t1")["finished"][0]["status"], "merged")
        self.assertEqual(self.names(), ["codex", "claude"])  # the verdict still holds

    def test_approval_is_bound_to_the_commit(self):
        self.run_task("WRITE b one", "--no-merge")
        self.cli("send", "t1", "WRITE b two", "--wait")
        self.assertEqual(self.names(), ["codex", "claude"] * 2)
        self.assertIn("resume", self.calls()[2]["argv"])
        self.assertEqual(self.calls()[2]["prompt"], "WRITE b two")
        (self.dir("t1") / "worktree/b").write_text("mine\n")
        self.git("-C", str(self.dir("t1") / "worktree"), "commit", "-qam", "by hand")
        self.assertIn("send t1 checks", self.cli("merge", "t1", ok=False)["error"])
        self.assertEqual(self.cli("send", "t1", "--wait")["finished"][0]["review"]["verdict"], "PASS")
        self.assertEqual(self.names(), ["codex", "claude"] * 2 + ["claude"])

    def test_follow_up_after_the_merge_goes_to_the_same_worker(self):
        self.run_task("WRITE b one", "--verify", "true", "--reviewer", "claude")
        self.commit("later", "by the user\n")
        s = self.cli("send", "t1", "Now add c. WRITE c two", "--wait")["finished"][0]
        self.assertEqual((s["status"], s["title"], s["changed"]), ("merged", "Now add c. WRITE c two", "c +1 -0"))
        self.assertEqual(s["check"], "passed")
        self.assertIn("resume", self.calls()[2]["argv"])
        self.assertNotIn("WRITE b one", self.calls()[2]["prompt"])
        # The reviewer is not to miss in the diff what was merged before.
        task = self.calls()[3]["prompt"]
        self.assertLess(task.index("merged earlier"), task.index("WRITE b one"))
        self.assertLess(task.index("WRITE b one"), task.index("# Now\n\nNow add c."))
        self.assertIn("say what else", self.cli("send", "t1", ok=False)["error"])
        self.assertEqual((self.repo / "b").read_text() + (self.repo / "c").read_text(), "one\ntwo\n")
        # It stays with the branch that has the work, whatever the user has checked out by now.
        self.git("switch", "-qc", "elsewhere", "HEAD~3")
        s = self.cli("send", "t1", "WRITE d three", "--wait")["finished"][0]
        self.assertEqual((s["changed"], s["merged"][-8:]), ("d +1 -0", " on main"))

    def test_waived_review_counts_only_for_the_work_so_far(self):
        self.run_task("WRITE b STUBBORN", "--fixes", "0")
        self.cli("merge", "t1", "--skip-review")
        s = self.cli("send", "t1", "WRITE c two", "--wait")["finished"][0]
        self.assertEqual((s["status"], s["review"]["verdict"]), ("merged", "PASS"))
        self.assertNotIn("# Earlier review", self.calls()[-1]["prompt"])

    def test_nothing_changed_is_no_success(self):
        s = self.run_task("explain", "--verify", "exit 1")
        self.assertEqual((s["status"], self.names()), ("done", ["codex"]))
        self.assertIn("nothing was changed", s["next"])
        self.assertIn("give a message", self.cli("send", "t1", ok=False)["error"])

    def test_shell_chain_stops_when_a_task_needs_the_lead(self):
        start = f"{sys.executable} {CLI} start --agent codex --wait"
        chain = f"{start} 'WRITE b one' && {start} 'WRITE c STUBBORN' && {start} 'WRITE d one'"
        r = subprocess.run(chain, shell=True, cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual((r.returncode, len(r.stdout.splitlines())), (2, 2), r.stdout)
        self.assertEqual(sorted(p.name for p in self.repo.iterdir() if p.name != ".git"), ["a", "b"])

    # Reviewers

    def test_next_reviewer_steps_in(self):
        s = self.run_task("WRITE b one", agent="kimi", SIGNED_OUT="codex")
        self.assertEqual((s["status"], s["review"]["by"]), ("merged", "claude"))
        self.config(reviewers=["dud", "claude"], dud={"type": "exec", "vendor": "x", "command": ["false"]})
        s = self.run_task("WRITE c one")
        self.assertEqual((s["status"], s["review"]["by"]), ("merged", "claude"))

    def test_no_reviewer_is_a_question_for_the_user(self):
        s = self.run_task("WRITE b one", SIGNED_OUT="claude")
        self.assertEqual(s["status"], "done")
        self.assertIn("--skip-review", s["next"])
        s = self.cli("review", "t1", "--agent", "kimi", "--wait")["finished"][0]  # and then it goes on by itself
        self.assertEqual((s["status"], s["review"]["by"]), ("merged", "kimi"))
        self.config(reviewers=[])
        self.assertEqual(self.run_task("WRITE c one", "--verify", "true")["status"], "merged")

    def test_same_or_unknown_vendor_is_pointed_out(self):
        s = self.run_task("WRITE b one", "--reviewer", "opencode")
        self.assertEqual((s["status"], s["review"]["vendor"][:7]), ("merged", "unknown"))
        self.assertIn("same", self.run_task("WRITE c one", "--reviewer", "codex")["review"]["vendor"])

    def test_reviewer_cannot_change_worktree(self):
        for guard in (True, False):
            self.config(kimi={"guard": guard})
            s = self.run_task(f"WRITE b{guard} TAMPER", "--reviewer", "kimi", "--no-merge")
            self.assertFalse((self.dir(s["id"]) / "worktree/evil").exists())
            if not guard:
                self.assertIn("changed the worktree", s["error"])

    def test_review_never_discards_manual_edits(self):
        self.work("WRITE b one")
        edited = self.dir("t1") / "worktree/b"
        edited.write_text("mine\n")
        self.assertIn("changed the worktree", self.cli("review", "t1", "--wait")["finished"][0]["error"])
        self.assertEqual(edited.read_text(), "mine\n")
        # Going on makes them part of the work, which is then reviewed as it is.
        self.assertEqual(self.cli("send", "t1", "--wait")["finished"][0]["review"]["verdict"], "PASS")
        self.assertIn("+mine", self.calls()[-1]["prompt"])
        self.assertEqual(self.names(), ["codex", "claude"])

    def test_review_of_the_users_own_changes(self):
        self.config(slow={"type": "exec", "command": ["sleep", "50"]})
        (self.repo / "a").write_text("BADWORK\n")
        (self.repo / "new").write_text("untracked\n")
        before = self.git("status", "--porcelain"), self.git("rev-parse", "HEAD")
        s = self.cli("review", "--about", "adds a retry", "--wait")["finished"][0]
        self.assertEqual((s["kind"], s["status"], s["review"]["verdict"]), ("review", "done", "NEEDS_FIX"))
        self.assertEqual(s["review"]["findings"], ["1. [major] b: p"])
        self.assertEqual((self.git("status", "--porcelain"), self.git("rev-parse", "HEAD")), before)
        for text in ("adds a retry", "+BADWORK", "+untracked"):
            self.assertIn(text, self.calls()[0]["prompt"])
        self.assertEqual(self.names(), ["codex"])  # no worker is sent to change the user's files
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        self.git("reset", "--hard", "-q")
        self.git("clean", "-fdq")
        self.assertIn("nothing to review", self.cli("review", ok=False)["error"])
        self.commit("late", "x\n")
        self.cli("review", "--base", "HEAD~1", "--agent", "slow")
        self.until(lambda: self.record("t2").get("phase") == "review")
        self.assertEqual(self.cli("stop", "t2")["stopped"][0]["status"], "stopped")
        self.assertEqual(self.cli("show", "t2")["next"], "run the review again")
        self.git("switch", "-qc", "feature")
        self.commit("c", "on the branch\n")
        s = self.cli("review", "--wait")["finished"][0]
        self.assertEqual((s["title"], s["review"]["verdict"]), ("Review: commits since main", "PASS"))
        self.assertIn("+on the branch", self.calls()[-1]["prompt"])
        self.assertEqual(self.cli("status")["tasks"], [])

    def test_long_diff_reaches_the_reviewer(self):
        self.config(
            big={"type": "exec", "command": ["sh", "-c", "yes x | head -90000 > lock; echo BADWORK > b; echo ok"]}
        )
        s = self.run_task("x", "--fixes", "0", agent="big")
        prompt = self.calls()[-1]["prompt"]
        self.assertLess(len(prompt), 20_000)
        self.assertIn("+BADWORK", prompt)  # small files are shown whatever the others do
        self.assertIn("a/lock b/lock", prompt)
        self.assertEqual(s["review"]["verdict"], "NEEDS_FIX")
        path = re.search(r"complete diff is in (\S+);", prompt)[1]
        self.assertEqual(Path(path).read_text().count("\n+x"), 90_000)
        self.run_task("x", "--fixes", "0", "--reviewer", "claude", agent="big")
        self.assertIn("--add-dir", self.calls()[-1]["argv"])

    def test_large_multibyte_prompt_fits_one_argument(self):
        self.config(argv={"type": "exec", "command": ["sh", "-c", 'echo "$1"', "x", "{prompt}"]})
        self.assertIn("no valid verdict", self.run_task("WRITE b " + "가" * 45_000, "--reviewer", "argv")["error"])
        path = Path((self.dir("t1") / "review-1/events-1.jsonl").read_text().split()[1])
        self.assertIn("independent, read-only code reviewer", path.read_text())

    # The user's branch

    def test_merge_keeps_uncommitted_changes_of_the_user(self):
        self.commit("c", "x\n")
        tid = self.background("WRITE b one", "--verify", "sleep 1")
        (self.repo / "a").write_text("mine\n")
        (self.repo / "c").write_text("mine too\n")
        self.git("add", "c")
        self.assertEqual(self.cli("wait", tid)["finished"][0]["status"], "merged")
        self.assertEqual((self.repo / "b").read_text(), "one\n")
        self.assertEqual(self.git("status", "--porcelain").split(), ["M", "a", "M", "c"])
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "c")

    def test_overlap_with_uncommitted_changes_is_refused_untouched(self):
        (self.repo / "a").write_text("mine\n")
        s = self.run_task("WRITE a theirs")
        self.assertEqual(s["status"], "done")
        self.assertIn("uncommitted changes in a ", s["error"])
        self.assertEqual((self.repo / "a").read_text(), "mine\n")
        self.git("checkout", "-q", "a")
        self.assertEqual(self.cli("merge", "t1")["finished"][0]["status"], "merged")

    def test_merge_goes_to_the_branch_the_task_came_from(self):
        tid = self.background("WRITE b one", "--verify", "sleep 1")
        self.git("switch", "-qc", "other")
        s = self.cli("wait", tid)["finished"][0]
        self.assertTrue(s["merged"].endswith(" on main"), s)
        self.assertFalse((self.repo / "b").exists())
        self.assertEqual(self.git("branch", "--show-current"), "other")
        self.assertEqual(self.git("show", "main:b"), "one")

    def test_checkout_without_a_branch(self):
        self.git("checkout", "-q", "--detach")
        self.assertIn("on no branch", self.run_task("WRITE b one")["error"])
        self.git("switch", "-q", "main")
        self.assertEqual(self.cli("merge", "t1")["finished"][0]["status"], "merged")

    def test_parallel_work_is_checked_together_before_it_is_merged(self):
        self.commit("sum", "0\n")
        # Alone each task passes; together only if the check also sees the other one.
        check = "sleep 1; test ! -e b -o ! -e c || echo both >> ../../both; true"
        for f in "bc":
            self.background(f"WRITE {f} one", "--verify", check)
        done = self.cli("wait")["finished"]
        self.assertEqual([t["status"] for t in done], ["merged", "merged"])
        self.assertEqual((self.dir("t1").parent / "both").read_text(), "both\n")
        self.assertEqual(self.names().count("claude"), 2)  # a clean merge needs no second review

    def test_worker_repairs_what_breaks_only_in_combination(self):
        check = "sleep 1; test ! -e b -o ! -e c || grep -q two b c || { echo WRITE b two; exit 1; }"
        for f in "bc":
            self.background(f"WRITE {f} one", "--verify", check)
        self.assertEqual([t["status"] for t in self.cli("wait")["finished"]], ["merged", "merged"])
        self.assertEqual((self.repo / "b").read_text(), "two\n")

    def test_worker_resolves_a_conflict(self):
        for i in (1, 2):
            self.background(f"WRITE a v{i}", "--verify", "sleep 1")
        done = self.cli("wait")["finished"]
        self.assertEqual([t["status"] for t in done], ["merged", "merged"], done)
        self.assertEqual(sorted((self.repo / "a").read_text().split()), ["v1", "v2"])
        self.assertEqual(self.names().count("claude"), 3)  # the resolution is new work, so it is reviewed
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_conflict_beyond_the_limit_waits_for_the_lead(self):
        tid = self.background("WRITE a v1", "--verify", "sleep 1", "--fixes", "0")
        self.commit("a", "v2\n")
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.cli("wait", tid)["finished"][0]["status"], "conflict")
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (head, ""))
        self.assertIn("send t1 first", self.cli("merge", tid, "--skip-review", ok=False)["error"])
        # Even if everything was killed at the worst moment, open conflicts are not taken for work.
        d = self.dir(tid)
        lost = {**self.record(tid), "status": "running", "phase": "merge"}
        lost.pop("problem")
        (d / "task.json").write_text(json.dumps(lost))
        self.assertEqual(self.cli("wait", tid)["finished"][0]["status"], "lost")
        self.assertEqual(self.cli("send", tid, "--wait")["finished"][0]["status"], "conflict")
        self.assertEqual(self.names(), ["codex", "claude"])
        self.assertEqual(self.cli("send", tid, "--wait")["finished"][0]["status"], "merged")
        self.assertEqual((self.repo / "a").read_text(), "v1\nv2\n")

    def test_merge_leaves_edits_made_by_hand(self):
        self.work("WRITE b one", "--verify", "true")
        edited = self.dir("t1") / "worktree/b"
        edited.write_text("mine")
        s = self.cli("merge", "t1", "--skip-review")["finished"][0]
        self.assertEqual(s["status"], "merged")
        self.assertIn("edits made by hand", s["kept"])
        self.assertEqual(edited.read_text(), "mine")
        self.assertIn("unmerged", self.cli("clean", "t1", ok=False)["error"])

    def test_users_git_settings_do_not_get_in_the_way(self):
        self.git("config", "commit.gpgsign", "true")
        self.git("config", "gpg.program", "false")
        hook = self.repo / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        s = self.run_task("WRITE 파일 one")
        self.assertEqual((s["status"], s["changed"]), ("merged", "파일 +1 -0"))

    # Starting

    def test_task_can_be_text_or_file_or_stdin(self):
        s = self.cli("start", "WRITE b one", "--agent", "codex", "--no-merge", "--no-review", "--wait")["finished"][0]
        self.assertEqual((s["title"], s["changed"]), ("WRITE b one", "b +1 -0"))
        spec = Path(self.tmp.name) / "spec.md"
        spec.write_text("## Second task\nWRITE c one")
        self.assertEqual(self.work("", str(spec))["title"], "Second task")
        self.assertIn("empty", self.cli("start", "--agent", "codex", text=" ", ok=False)["error"])
        for typo in ("/no/such-file", "task.md"):
            self.assertIn("there is no file", self.cli("start", typo, "--agent", "codex", ok=False)["error"])
        self.assertIn("--nope", self.cli("start", "--nope", ok=False)["error"])

    def test_task_about_unsaved_files_does_not_start_blindly(self):
        (self.repo / "parser.py").write_text("x\n")
        start = ("start", "fix the bug in parser.py", "--agent", "codex", "--no-review", "--no-merge", "--wait")
        self.assertIn("parser.py", self.cli(*start, ok=False)["error"])
        self.assertEqual(self.calls(), [])
        self.assertIn("parser.py", self.cli(*start, "--ignore-changes")["warnings"][0])
        self.assertIn("parser.py", self.cli("start", "other work", *start[2:])["warnings"][0])  # said, not refused

    def test_forgotten_check_is_pointed_out(self):
        (self.repo / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
        (self.repo / "package-lock.json").write_text("{}")
        start = ("start", "WRITE b one", "--agent", "codex", "--ignore-changes", "--wait")
        self.assertIn("--verify 'npm ci && npm test'", self.cli(*start, ok=False)["error"])
        self.assertEqual(self.cli(*start, "--no-check")["finished"][0]["status"], "merged")
        (self.repo / "package.json").write_text(
            '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}'
        )
        self.assertEqual(self.cli("start", "WRITE c one", *start[2:])["finished"][0]["status"], "merged")

    def test_task_that_cannot_start_yet_need_not_be_written_again(self):
        text = "WRITE b one\n" + "Details. " * 40
        self.assertNotIn("saved", self.cli("start", "WRITE b one", "--agent", "nobody", ok=False)["error"])
        error = self.cli("start", "--agent", "nobody", text=text, ok=False)["error"]
        path = re.search(r"repeat the command with (\S+) as TASK", error)[1]
        s = self.cli("start", path, "--agent", "codex", "--wait")["finished"][0]
        self.assertEqual((s["status"], s["title"]), ("merged", "WRITE b one"))
        self.assertIn("Details. Details.", self.calls()[0]["prompt"])
        self.assertFalse(Path(path).exists())

    def test_guess_at_the_projects_check(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.remove, str(CLI.parent))
        from core.repo import own_check

        for files, command in (
            ({}, None),
            ({"package.json": "not json", "Makefile": "all:\n\ttrue\n"}, None),
            ({"package.json": '{"scripts": {"test": "jest"}}', "pnpm-lock.yaml": ""}, "pnpm install --froz"),
            ({"Makefile": "all:\n\ttrue\ncheck: all\n"}, "make check"),
            ({"Cargo.toml": ""}, "cargo test"),
            ({"pyproject.toml": "[tool.ruff]"}, None),
            ({"pyproject.toml": "[tool.pytest.ini_options]"}, "python3 -m pytest"),
            ({"pyproject.toml": 'dev = ["pytest>=8"]', "uv.lock": ""}, "uv run pytest"),
            ({"conftest.py": ""}, "python3 -m pytest"),
            ({"test_a.py": ""}, None),
        ):
            with tempfile.TemporaryDirectory() as d:
                for name, text in files.items():
                    (Path(d) / name).write_text(text)
                found = own_check(d)
                self.assertEqual(found and found[: len(command or found)], command, files)

    def test_worker_is_picked_when_the_user_names_none(self):
        start = ("start", "WRITE b one", "--no-review", "--no-merge", "--wait")
        self.assertEqual(self.cli(*start)["finished"][0]["agent"], "codex")
        self.assertEqual(self.cli(*start, SIGNED_OUT="codex")["finished"][0]["agent"], "claude")
        # Work that costs the lead's own quota would miss the point.
        self.assertEqual(self.cli(*start, ANTIGRAVITY_X="", CODEX_THREAD_ID="1")["finished"][0]["agent"], "codex")
        env = {k: v for k, v in self.env.items() if k != "ANTIGRAVITY_X"}
        with mock.patch.object(self, "env", env):
            self.assertEqual(self.cli(*start, CODEX_THREAD_ID="1")["finished"][0]["agent"], "claude")
        self.assertIn("none of codex, claude", self.cli(*start, SIGNED_OUT="codex,claude", ok=False)["error"])

    def test_signed_out_agent_fails_before_any_work(self):
        error = self.cli("start", "WRITE b one", "--agent", "codex", ok=False, SIGNED_OUT="codex")["error"]
        self.assertIn("codex login", error)
        self.assertIn("key web codex", error)
        self.assertEqual(self.cli("status", "--all")["tasks"], [])
        self.assertIn("signed out", self.cli("doctor", SIGNED_OUT="codex")["not_ready"]["codex"])
        self.cli("key", "set", "codex", text="complete-key")  # with a key nobody has to be signed in
        self.work("WRITE b one", SIGNED_OUT="codex")

    def test_missing_git_identity_fails_before_work(self):
        self.git("config", "--unset", "user.email")
        self.git("config", "user.useConfigOnly", "true")
        env = {"HOME": self.tmp.name, "GIT_CONFIG_NOSYSTEM": "1"}
        self.assertIn("identity", self.cli("start", "x y", "--agent", "codex", ok=False, **env)["error"])
        self.assertFalse(self.log.exists())

    def test_more_tasks_than_places_queue(self):
        self.config(
            max_workers=1,
            one={
                "type": "exec",
                "command": ["sh", "-c", "echo in >> $LOG; sleep 0.3; date > b; echo out >> $LOG; echo ok"],
            },
        )
        log = Path(self.tmp.name) / "order"
        for _ in range(3):
            self.background("x y", "--no-review", "--no-merge", agent="one", LOG=str(log))
        self.assertEqual([t["status"] for t in self.cli("wait")["finished"]], ["done"] * 3)
        self.assertEqual(log.read_text().split(), ["in", "out"] * 3)

    def test_waiting_task_can_be_stopped(self):
        self.config(max_workers=1)
        self.hold()
        tid = self.background("WRITE b one")
        self.assertEqual(self.cli("status")["tasks"][1]["phase"], "queued")
        self.assertEqual([t["status"] for t in self.cli("stop", tid, "t1")["stopped"]], ["stopped", "stopped"])
        self.assertEqual(len(self.names()), 1)
        self.assertEqual(self.cli("send", tid, "--wait")["finished"][0]["status"], "merged")

    # Going on after something went wrong

    def test_agent_failure_and_retry(self):
        s = self.run_task("BOOM:codex:Invalid API key")
        self.assertEqual((s["status"], self.names()), ("failed", ["codex"]))
        self.assertIn("Invalid API key", s["error"])
        self.assertIn("codex login", s["next"])
        s = self.run_task("WRITE b one BOOM:codex:usage limit reached")
        self.assertIn("--agent OTHER", s["next"])
        self.assertEqual(self.cli("send", "t2", "--agent", "claude", "--wait")["finished"][0]["status"], "merged")
        # Whoever takes over has not heard anything yet.
        self.assertIn("WRITE b one", self.calls()[2]["prompt"])
        self.assertIn("already in this directory", self.calls()[2]["prompt"])
        self.assertNotIn("--resume", self.calls()[2]["argv"])

    def test_passing_trouble_is_survived_once(self):
        s = self.run_task("DROP WRITE b one", agent="claude")
        self.assertEqual((s["status"], self.names()), ("merged", ["claude", "claude", "codex"]))
        self.assertIn("--resume", self.calls()[1]["argv"])
        self.config(dud={"type": "exec", "command": ["sh", "-c", "echo $(date +%N) strange; exit 7"]})
        s = self.work("x y", agent="dud")
        self.assertEqual((s["status"], self.record(s["id"])["attempt"]), ("failed", 2))
        self.assertIn("exit 7", s["error"])
        self.assertIn("lets it continue", s["next"])

    def test_lost_session_starts_over_with_the_whole_task(self):
        for tid, agent in (("t1", "codex"), ("t2", "claude"), ("t3", "kimi")):
            self.work("WRITE b one", agent=agent)
            s = self.cli("send", tid, "WRITE c two", "--wait", FAKE_LOST="1")["finished"][0]
            self.assertEqual((s["status"], s["changed"]), ("done", "b +1 -0, c +1 -0"), s)
        text = self.calls()[2]["prompt"]
        self.assertTrue("WRITE b one" in text and "WRITE c two" in text)

    def test_stop_kills_descendants_and_keeps_work(self):
        tid = self.hold()
        wt = self.dir(tid) / "worktree"
        time.sleep(0.2)
        self.assertEqual(self.cli("stop", tid)["stopped"][0]["status"], "stopped")
        for p in Path("/proc").glob("[0-9]*"):
            try:
                if (p / "cwd").resolve() == wt and b"987" in (p / "cmdline").read_bytes():
                    self.fail("descendant survived")
            except OSError:
                pass
        self.assertIn("unmerged work", self.cli("clean", tid, ok=False)["error"])
        self.assertTrue((wt / "b").exists())
        self.cli("clean", tid, "--discard")
        self.assertFalse(wt.exists())

    def test_dead_supervisor_is_lost_and_can_go_on(self):
        tid = self.hold()
        os.kill(self.record(tid)["pid"], 9)
        s = self.cli("wait", tid)["finished"][0]
        self.assertEqual((s["status"], s["next"]), ("lost", "send t1 lets it continue"))
        agent = f"{self.tmp.name}/codex"
        self.until(lambda: subprocess.run(["pgrep", "-f", agent], capture_output=True).returncode == 1)
        # Killed later, it goes on where it was instead of asking the worker again.
        tid = self.background("WRITE c one", "--verify", "sleep 9")
        self.until(lambda: self.record(tid).get("phase") == "check")
        os.kill(self.record(tid)["pid"], 9)
        before = len(self.names())
        s = self.cli("send", tid, "--verify", "true", "--wait")["finished"][0]
        self.assertEqual((s["status"], self.names()[before:]), ("merged", ["claude"]))

    def test_silent_and_idle_is_stuck(self):
        s = self.work("WRITE b one HANG", "--timeout", "1", "--fixes", "0")
        self.assertEqual((s["status"], len(self.names())), ("done", 2))  # connections die while a laptop sleeps
        self.config(stubborn={"type": "exec", "command": ["sh", "-c", "trap '' TERM; while :; do sleep 0.2; done"]})
        self.assertEqual(self.work("x y", "--timeout", "1", agent="stubborn")["status"], "timeout")

    def test_working_time_is_not_limited(self):
        script = "for i in 1 2 3 4; do echo step $i; sleep 0.5; done; echo x > b"
        self.config(busy={"type": "exec", "command": ["sh", "-c", script]})
        self.assertEqual(self.work("x y", "--timeout", "1", agent="busy")["status"], "done")

    def test_text_in_progress_is_a_sign_of_life(self):
        s = self.work("THINK", "--timeout", "1", agent="kimi")  # it is no event, but it is activity
        self.assertEqual((s["status"], s["report"][-12:]), ("done", "final report"), s)

    def test_computing_in_silence_is_a_sign_of_life(self):
        spin = f"{sys.executable} -c 'import time; t = time.time() + 2\nwhile time.time() < t: pass'"
        self.assertEqual(self.work("WRITE b one", "--verify", spin, "--timeout", "1")["check"], "passed")

    def test_hanging_check_goes_back_to_the_worker(self):
        check = "grep -q two b && exit 0; echo WRITE b two; sleep 9"
        s = self.work("WRITE b one", "--verify", check, "--timeout", "1")
        self.assertEqual((s["status"], s["check"]), ("done", "passed"))
        self.assertIn("did nothing for 1 seconds", self.calls()[1]["prompt"])

    # Results

    def test_wait_reports_each_result_once_and_all_together(self):
        t0 = time.time()
        for seconds in ("0.2", "1.2"):
            self.background("WRITE b one", "--no-review", "--no-merge", "--verify", f"sleep {seconds}")
        self.assertEqual(self.cli("wait", "--timeout", "1")["running"], ["t2"])
        self.assertEqual([t["id"] for t in self.cli("wait")["finished"]], ["t2"])
        self.assertLess(time.time() - t0, 5)
        self.assertEqual(self.cli("wait"), {"ok": True, "finished": []})
        self.cli("send", "t1", "WRITE b two", "--verify", "true")
        self.assertEqual([t["id"] for t in self.cli("wait")["finished"]], ["t1"])

    def test_output_stays_small_and_nothing_is_lost(self):
        script = "yes 가나다가나다가나다가나다가나다가나다 | head -500; echo answer; yes abc | head -9000 > b"
        self.config(mine={"type": "exec", "command": ["sh", "-c", script]})
        s = self.work("x y", agent="mine")
        self.assertLess(len(json.dumps(s, ensure_ascii=False)), 3000)
        self.assertTrue(s["report"].endswith("answer"))  # plain commands print the answer last
        self.assertEqual(Path(s["report_cut"].split(" in ")[1]).read_text().count("가나다"), 3000)
        d = self.cli("diff", s["id"])
        self.assertNotIn("diff", d)
        self.assertIn("+abc", Path(d["too_long"].split(" to ")[1]).read_text())
        for _ in range(4):
            self.background("x y", "--read-only", agent="mine")
        self.assertLess(len(json.dumps(self.cli("wait"), ensure_ascii=False)), 10_000)

    def test_question_leaves_nothing_behind_but_can_be_continued(self):
        s = self.run_task("q", "--read-only", agent="claude")
        self.assertEqual((s["status"], s["kind"], s["report"]), ("done", "ask", "report"))
        self.assertFalse((self.dir("t1") / "worktree").exists())
        self.assertEqual((self.git("branch", "--list", "doljabi/*"), self.cli("status")["tasks"]), ("", []))
        self.assertEqual(self.cli("send", "t1", "and why?", "--wait")["finished"][0]["status"], "done")
        self.assertIn("--resume", self.calls()[1]["argv"])
        self.assertNotIn("Edit", " ".join(self.calls()[1]["argv"]))
        self.run_task("q", "--read-only")
        self.assertIn("read-only", self.calls()[2]["argv"])

    def test_workers_cannot_nest(self):
        self.assertIn("cannot start", self.work("NEST")["report"])

    def test_records_of_an_earlier_version_do_no_harm(self):
        self.work("WRITE b one")
        d = self.dir("t1")
        old = {
            k: v for k, v in self.record("t1").items() if k not in ("repo", "onto", "run", "reviews", "merge", "phase")
        }
        (d / "task.json").write_text(json.dumps(old))
        (d.parent / "t2").mkdir()
        (d.parent / "t2/run.lock").touch()
        review = {**old, "id": "t2", "kind": "review", "target": "t1", "review": {"verdict": "PASS", "findings": []}}
        (d.parent / "t2/task.json").write_text(json.dumps(review))
        self.cli("status", "--all")
        self.cli("show", "t2")
        self.assertEqual(self.cli("wait")["finished"], [])
        self.assertEqual(self.cli("send", "t1", "WRITE b two", "--wait")["finished"][0]["status"], "done")
        self.cli("clean", "t1", "t2", "--discard")

    # Agents that speak the Agent Client Protocol

    def test_acp_worker_and_resume(self):
        s = self.run_task("WRITE b one SHELL OUTSIDE", "--model", "m2", agent="kimi")
        self.assertEqual((s["status"], s["review"]["by"]), ("merged", "codex"), s)
        self.assertIn('"allowed": false, "kind": "execute"', (self.dir("t1") / "events-1.jsonl").read_text())
        self.assertIn("outside=False", s["report"])
        self.work("WRITE c one", "--model", "m2", agent="kimi")
        s = self.cli("send", "t2", "WRITE c two", "--wait")["finished"][0]
        self.assertEqual((s["status"], s["report"]), ("done", "final report"))
        first, last = self.calls()[0]["calls"], self.calls()[-1]["calls"]
        self.assertIn(["session/set_config_option", {"sessionId": "s1", "configId": "model", "value": "m2"}], first)
        self.assertIn("session/load", [c[0] for c in last])
        self.assertFalse(any(c["leak"] for c in self.calls()))

    @unittest.skipUnless(BWRAP, "no bwrap")
    def test_guard_protects_main_checkout(self):
        self.work(f"ESCAPE {self.repo}/a", agent="kimi")
        self.assertIn("blocked", (self.dir("t1") / "events-1.jsonl").read_text())
        self.assertEqual((self.repo / "a").read_text(), "base\n")

    def test_acp_errors(self):
        s = self.work("x y", "--model", "nope", agent="kimi")
        self.assertIn("Available: m1, m2", s["error"])
        self.assertIn("--model", s["next"])
        self.cli("model", "keep", "kimi")
        self.assertIn("refusal", self.work("REFUSE", agent="kimi")["error"])
        self.assertIn("Sign in", self.cli("probe", "kimi", ok=False, NOAUTH="1")["error"])
        self.assertEqual(self.cli("probe", "grok", NOAUTH="1")["models"], ["m1", "m2"])

    def test_acp_agent_signs_in_with_the_key_it_was_given(self):
        self.assertIn("Sign in", self.cli("probe", "minimax", ok=False, NOAUTH="1")["error"])
        self.cli("key", "set", "minimax", text="complete-key")
        self.assertEqual(self.cli("probe", "minimax", NOAUTH="1")["models"], ["m1", "m2"])

    def test_custom_exec_agent(self):
        script = 'echo "$1" > b; echo did it'
        self.config(mine={"type": "exec", "command": ["sh", "-c", script, "x", "{prompt}"]}, reviewers=["kimi"])
        s = self.run_task("hello", agent="mine")
        self.assertEqual((s["status"], s["report"], s["review"]["by"]), ("merged", "did it", "kimi"), s)
        self.assertIn("unknown agent", self.cli("start", "x y", "--agent", "zzz", ok=False)["error"])

    # Keys

    def test_claude_compatible_vendor_is_isolated(self):
        self.env.pop("ZAI_API_KEY", None)
        self.assertIn("key web glm --wait", self.cli("start", "x y", "--agent", "glm", ok=False)["error"])
        self.env.update(ZAI_API_KEY="zk", ANTHROPIC_API_KEY="anthropic-secret", CLAUDE_CODE_OAUTH_TOKEN="oauth-secret")
        self.work("WRITE b one", agent="glm")
        env = self.calls()[-1]["env"]
        self.assertEqual(
            (env["ANTHROPIC_AUTH_TOKEN"], env["ANTHROPIC_BASE_URL"]), ("zk", "https://api.z.ai/api/anthropic")
        )
        self.assertNotIn("secret", json.dumps(env))
        self.assertIn("home-glm", env["CLAUDE_CONFIG_DIR"])

    def test_saved_key_feeds_the_agent_and_is_never_printed(self):
        self.env.pop("ZAI_API_KEY", None)
        self.assertIn("key web glm", self.cli("doctor")["not_ready"]["glm"])
        r = self.cli("key", "set", "ZAI_API_KEY", text="zk-secret\n")
        self.assertEqual(r, {"ok": True, "saved": "ZAI_API_KEY", "tested": False, "used_by": ["glm"]})
        self.assertIn("glm", self.cli("doctor")["ready"])
        listed = self.cli("key", "list")
        self.assertEqual(Path(listed["file"]).stat().st_mode & 0o777, 0o600)
        self.assertNotIn("zk-secret", json.dumps(listed))
        self.assertEqual(listed["keys"]["ZAI_API_KEY"]["set"], "key file")
        self.work("WRITE b one", agent="glm")
        self.assertEqual(self.calls()[-1]["env"]["ANTHROPIC_AUTH_TOKEN"], "zk-secret")
        self.cli("key", "unset", "glm")
        self.assertIn("glm", self.cli("doctor")["not_ready"])
        self.cli("key", "set", "bad name", text="x", ok=False)

    def test_wrong_keys_and_variables_are_refused(self):
        self.env["ZAI_API_KEY"] = "stale-from-profile"
        self.assertIn("mean ZAI_API_KEY", self.cli("key", "set", "ZAI_KEY", text="complete-key", ok=False)["error"])
        self.assertIn("mean ZAI_API_KEY", self.cli("key", "web", "ZAI_APIKEY", ok=False)["error"])
        self.assertIn("own CLI", self.cli("key", "web", "goose", ok=False)["error"])
        # Only qwen reads this one, but whoever says it means Codex.
        self.assertIn("key web codex", self.cli("key", "web", "OPENAI_API_KEY", ok=False)["error"])
        for bad in ("DEEPSEEK_API_KEY=complete-key", "sk-ab...wxyz", "sk-ab****wxyz", "short", "two words", "키" * 9):
            self.cli("key", "set", "ZAI_API_KEY", text=bad, ok=False)
        self.assertEqual(self.cli("key", "list")["keys"]["ZAI_API_KEY"]["set"], "environment")
        r = self.cli("key", "set", "glm", text="export ZAI_API_KEY='complete-key=='\n")
        self.assertEqual(r["saved"], "ZAI_API_KEY")
        self.work("WRITE b one", agent="glm")  # the saved key wins over the forgotten variable
        self.assertEqual(self.calls()[-1]["env"]["ANTHROPIC_AUTH_TOKEN"], "complete-key==")

    def test_vendor_verdict_on_a_key(self):
        import http.server
        import threading

        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.remove, str(CLI.parent))
        from core import config, keycheck

        seen = []

        class Vendor(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append(self.path)
                code = int(self.headers["Authorization"].rsplit("-", 1)[1])
                self.send_response(code)
                if code == 302:
                    self.send_header("Location", "/elsewhere")
                self.end_headers()
                self.wfile.write(b"API key not valid" if code == 400 else b"{}")

        server = http.server.HTTPServer(("127.0.0.1", 0), Vendor)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = {k: self.env[k] for k in ("XDG_CONFIG_HOME", "DOLJABI_GLM_BIN")}
        check = (f"http://127.0.0.1:{server.server_port}/models", "Authorization", "Bearer ")
        with mock.patch.dict(os.environ, env, no_proxy="*"), mock.patch.dict(keycheck.CHECKS, ZAI_API_KEY=check):
            os.environ.pop("DOLJABI_NO_KEY_CHECK", None)
            for code, verdict in ((200, True), (401, False), (400, False), (403, None), (500, None), (302, None)):
                self.assertIs(keycheck.accepted("ZAI_API_KEY", f"complete-{code}"), verdict, code)
            self.assertNotIn("/elsewhere", seen)
            self.assertTrue(keycheck.save_key("ZAI_API_KEY", "complete-200"))
            with self.assertRaises(keycheck.BadKey):
                keycheck.save_key("ZAI_API_KEY", "complete-401")
            self.assertEqual(config.secret("ZAI_API_KEY"), "complete-200")

    def test_key_web_form(self):
        import socket
        import urllib.error
        import urllib.request
        from urllib.parse import urlsplit

        self.assertIn("not a valid", self.cli("key", "web", "bad name", ok=False)["error"])
        self.assertIn("no form", self.cli("key", "wait", "ZAI_API_KEY", ok=False)["error"])
        self.cli("key", "use", "claude", "login")
        url = self.cli("key", "web", "claude", "--wait")["url"]  # no browser here, so the user needs the URL first
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        self.assertFalse(self.cli("key", "wait", "claude", "--timeout", "1")["saved"])
        idle = socket.create_connection(("127.0.0.1", urlsplit(url).port))  # what browsers do to save time
        self.addCleanup(idle.close)

        def get(data=None, url=url, **headers):
            return urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=5)

        page = get(**{"Accept-Language": "ko-KR,en;q=0.8"})
        self.assertIn("default-src 'none'", page.headers["Content-Security-Policy"])
        text = page.read().decode()
        self.assertIn('lang="ko"', text)
        self.assertIn('type="password"', text)
        self.assertNotRegex(text, r"\$[a-z]")
        wrong = url.rsplit("/", 1)[0] + "/wrong"
        for args, headers, code in (
            ((), {"Host": "evil.example"}, 404),
            ((b"value=nope", wrong), {}, 404),
            ((b"value=two+words",), {}, 400),
        ):
            with self.assertRaises(urllib.error.HTTPError) as e:
                get(*args, **headers)
            self.assertEqual(e.exception.code, code)
            e.exception.close()
        # Opening the form decides nothing. Only a saved key replaces the choice of the login.
        self.assertEqual(self.cli("key", "list")["choices"], {"claude": "login"})
        self.assertIn(b"Key saved", get(b"value=web-secret").read())
        r = self.cli("key", "wait", "claude")
        self.assertEqual((r["saved"], r["tested"], r["used_by"]), ("ANTHROPIC_API_KEY", False, ["claude"]))
        listed = self.cli("key", "list")
        self.assertNotIn("web-secret", json.dumps(listed))
        self.assertIn("web-secret", Path(listed["file"]).read_text())

    @unittest.skipUnless(BWRAP, "no bwrap")
    def test_no_agent_can_read_the_key_file(self):
        self.cli("key", "set", "ZAI_API_KEY", text="zk-secret")
        path = self.cli("key", "list")["file"]
        self.config(mine={"type": "exec", "command": ["sh", "-c", f"echo start; cat {path} 2>&1; echo end"]})
        for agent, told in (("mine", "end"), ("codex", "report unreadable"), ("claude", "report unreadable")):
            s = self.run_task(f"READ {path}", "--read-only", agent=agent)
            self.assertIn(told, s["report"])
            self.assertNotIn("zk-secret", s["report"])
        # A key saved while an agent runs replaces the file, which must not bring it into view.
        go = self.repo / "go"
        script = f"touch ready; while ! test -e {go}; do sleep 0.05; done; cat {path} 2>&1; rm ready; echo end"
        self.config(slow={"type": "exec", "command": ["sh", "-c", script]})
        tid = self.background("x y", agent="slow")
        self.until(lambda: (self.dir(tid) / "worktree/ready").exists())
        self.cli("key", "set", "DEEPSEEK_API_KEY", text="ds-secret")
        go.touch()
        report = self.cli("wait", tid)["finished"][0]["report"]
        self.assertIn("end", report)
        self.assertNotIn("secret", report)

    def test_user_picks_which_exported_key_an_agent_gets(self):
        self.env = {k: v for k, v in self.env.items() if not k.endswith(("_API_KEY", "_AUTH_TOKEN"))}
        self.env.update(ANTHROPIC_API_KEY="ak-exported", OTHER_API_KEY="other-exported")
        doctor = self.cli("doctor")
        self.assertIn("ANTHROPIC_API_KEY", doctor["needs_choice"]["claude"])
        self.assertIn("OTHER_API_KEY", doctor["needs_choice"]["opencode"])  # it can use any vendor
        self.assertIn("codex", doctor["ready"])
        self.assertIn("ask the user once", self.cli("start", "x y", "--agent", "claude", ok=False)["error"])
        keys = lambda: {k: v for k, v in self.calls()[-1]["env"].items() if k.endswith("_API_KEY")}  # noqa: E731
        self.work("x y")  # codex gets no key that is meant for others
        self.assertEqual(keys(), {})
        self.cli("key", "use", "claude", "login")
        self.work("x y", agent="claude")
        self.assertEqual(keys(), {})
        self.cli("key", "use", "claude", "ANTHROPIC_API_KEY")
        self.work("x y", agent="claude")
        self.assertEqual(keys(), {"ANTHROPIC_API_KEY": "ak-exported"})
        self.assertEqual(self.cli("key", "list")["choices"], {"claude": ["ANTHROPIC_API_KEY"]})
        self.assertIn("reads", self.cli("key", "use", "claude", "OTHER_API_KEY", ok=False)["error"])
        self.assertIn("always uses", self.cli("key", "use", "glm", "login", ok=False)["error"])
        # A key saved by the name of its variable changes no choice, but it does not pass for a success either.
        self.cli("key", "use", "claude", "login")
        r = self.cli("key", "set", "ANTHROPIC_API_KEY", text="ak-entered")
        self.assertEqual((r["used_by"], list(r["not_used_by"])), ([], ["claude"]))
        # One entered for the agent does.
        self.assertEqual(self.cli("key", "set", "claude", text="ak-entered")["used_by"], ["claude"])
        self.work("x y", agent="claude")
        self.assertEqual(keys(), {"ANTHROPIC_API_KEY": "ak-entered"})

    def test_withheld_keys_are_named_when_a_login_fails(self):
        self.env = {k: v for k, v in self.env.items() if not k.endswith(("_API_KEY", "_AUTH_TOKEN"))}
        script = 'test -n "$FOO_API_KEY" && echo x > b && echo ok || { echo Unauthorized >&2; exit 1; }'
        self.config(mine={"type": "exec", "vendor": "me", "command": ["sh", "-c", script], "keys": ["FOO_API_KEY"]})
        self.cli("key", "use", "mine", "login")
        s = self.work("x y", agent="mine", FOO_API_KEY="secret")
        self.assertIn("key use mine NAME to let it have FOO_API_KEY", s["next"])
        self.cli("key", "use", "mine", "FOO_API_KEY", FOO_API_KEY="secret")
        self.assertEqual(self.work("x y", agent="mine", FOO_API_KEY="secret")["status"], "done")

    # Models

    def test_user_confirms_the_models_once_per_conversation(self):
        self.models.unlink()
        home = Path(self.tmp.name) / "codex-home"
        home.mkdir()
        (home / "config.toml").write_text('model = "old"\n[profiles.x]\nmodel = "other"\n')
        listed = [{"slug": "new", "visibility": "list"}, {"slug": "inner", "visibility": "hide"}]
        (home / "models_cache.json").write_text(json.dumps({"models": listed}))
        self.env.update(CODEX_HOME=str(home), CODEX_THREAD_ID="one")
        start = ("start", "WRITE b one", "--agent", "codex", "--wait")
        error = self.cli(*start, ok=False)["error"]
        self.assertIn("which model to use, then run model use codex NAME claude NAME", error)
        self.assertIn("codex: new (not offered to this login: old); claude: default (as set in its CLI), opus", error)
        self.assertNotIn("inner", error)
        self.assertEqual((self.names(), self.cli("status", "--all")["tasks"]), ([], []))
        self.assertEqual(self.cli("model", "codex", "claude")["next"], error)
        self.assertIn("pairs", self.cli("model", "use", "codex", ok=False)["error"])
        self.assertIn("may refuse", self.cli("model", "use", "codex", "old")["warnings"][0])
        self.assertNotIn("warnings", self.cli("model", "use", "codex", "new", "claude", "default"))
        self.assertEqual(self.cli("model", "codex")["models"]["codex"], {"now": "new", "choices": ["new"]})
        self.assertEqual(self.cli(*start)["finished"][0]["status"], "merged")
        self.assertEqual(
            [("new" in c["argv"], "-m" in c["argv"]) for c in self.calls()], [(True, True), (False, False)]
        )
        # The next conversation starts from what was used last, with a question that takes only a yes.
        self.env["CODEX_THREAD_ID"] = "two"
        error = self.cli("start", "WRITE c one", "--agent", "codex", "--wait", ok=False)["error"]
        self.assertIn("go on as last time, codex with new, claude with default", error)
        self.assertIn("claude: default (as set in its CLI) (last used), opus", error)
        self.cli("model", "keep", "codex", "claude")
        self.assertNotIn("next", self.cli("model", "codex", "claude"))
        # Naming a model is an answer, too, and is what counts as the last one from now on.
        self.work("WRITE c one", "--model", "newer")
        self.assertEqual(self.cli("model", "codex")["models"]["codex"]["now"], "newer")
        self.work("WRITE d one")
        self.assertIn("newer", self.calls()[-1]["argv"])
        self.cli("model", "use", "codex", "default")
        self.work("WRITE e one")
        self.assertNotIn("-m", self.calls()[-1]["argv"])
        # A conversation that is still open is not asked again.
        self.env["CODEX_THREAD_ID"] = "one"
        self.work("WRITE f one")

    def test_model_in_the_config_is_never_asked_about(self):
        self.models.unlink()
        self.config(codex={"model": "mine"}, claude={"model": "yours"})
        self.assertEqual(self.run_task("WRITE b one")["status"], "merged")
        self.assertEqual([m in c["argv"] for m, c in zip(("mine", "yours"), self.calls())], [True, True])
        self.assertIn("config", self.cli("model", "use", "codex", "x", ok=False)["error"])

    def test_refused_model_is_not_offered_again(self):
        s = self.work("x y", "--model", "nope", agent="kimi")
        self.assertIn("let the user pick", s["next"])
        error = self.cli("start", "x y", "--agent", "kimi", "--no-review", ok=False)["error"]
        self.assertNotIn("nope", error)
        self.assertIn("kimi: default (as set in its CLI) (last used), m1, m2", error)

    def test_agent_without_a_choice_is_not_asked_about(self):
        self.models.unlink()
        self.config(mine={"type": "exec", "command": ["echo", "hi"]})
        self.assertEqual(self.work("x y", agent="mine")["status"], "done")
        self.assertEqual(self.work("x y", agent="glm", ZAI_API_KEY="k")["status"], "done")
        # One that cannot list its models is asked once, and then runs with its default.
        self.assertNotIn("next", self.cli("model", "grok", DOLJABI_GROK_BIN="/bin/true"))
        self.assertEqual(json.loads(self.models.read_text())["grok"]["listed"], [])
        self.models.write_text("broken")
        self.assertIn("minimax: default (as set in its CLI), m1, m2", self.cli("model", "minimax")["next"])

    # The live view

    def terminal(self, *args):
        """A live view in a terminal of 80 x 24: (process, a function that waits for a text, all output so far)."""
        main, term = pty.openpty()
        w = subprocess.Popen(
            [sys.executable, str(CLI), "watch", *args], cwd=self.repo, env={**self.env, "TERM": "xterm"}, stdout=term
        )
        os.close(term)
        seen = []

        def drain():  # a view that nobody reads from would stand still
            with contextlib.suppress(OSError):  # the view has ended
                while data := os.read(main, 65536):
                    seen.append(data.decode(errors="replace"))

        reader = threading.Thread(target=drain)
        reader.start()
        self.addCleanup(os.close, main)
        self.addCleanup(reader.join)
        self.addCleanup(w.wait)
        self.addCleanup(w.kill)

        def until(text):
            self.until(lambda: text in "".join(seen))

        return w, until, seen

    def test_watch_shows_live_progress_and_neutralizes_escapes(self):
        script = r"printf 'step one\n\033]0;evil\007\033[2Jstep two\n'; sleep 1; echo BADWORK > b; sleep 0.6"
        self.config(mine={"type": "exec", "command": ["sh", "-c", script]})
        w, until, output = self.terminal()
        until("Waiting for a worker")
        self.run_task("x y", "--verify", "echo checking; sleep 1", "--fixes", "1", agent="mine")
        until("your agent decides")
        seen = "".join(output)
        for text in (
            "step one",
            "step two",
            "1 running",
            "mine is working",
            "running the check",
            "echo checking; sleep 1",
            "checking",
            "check passed",
            "codex: needs changes",
            "the reviewer found problems",
            "the reviewer wants changes",
            "1 finished",
        ):
            self.assertIn(text, seen)
        # What it has shown before is not repeated when the lead goes on with the task.
        count = seen.count("codex: needs changes")
        self.cli("merge", "t1", "--skip-review")
        until("merged into main")
        seen = "".join(output)
        self.assertEqual(seen.count("codex: needs changes"), count)
        self.assertNotIn("evil", seen)
        self.assertNotIn("\x1b[2J", seen)
        self.cli("send", "t1", "go on", "--wait")
        until("go on (continued)")
        until("done · ")
        w.send_signal(signal.SIGINT)
        until("t1 go on: done")  # stays in the terminal after the view is gone
        self.assertIn("\x1b[?25h\x1b[?1049l", "".join(output))
        self.assertEqual(w.wait(5), 0)

    def test_watch_without_a_terminal_prints_lines(self):
        verdict = json.dumps({"verdict": "PASS", "summary": "fine", "findings": []})
        slow = {"type": "exec", "vendor": "x", "command": ["sh", "-c", f"sleep 1.2; echo '{verdict}'"]}
        self.config(reviewers=["slow"], slow=slow)
        out = Path(self.tmp.name) / "out"
        with open(out, "w") as f:
            w = subprocess.Popen([sys.executable, str(CLI), "watch"], cwd=self.repo, env=self.env, stdout=f)
        self.addCleanup(w.wait)
        self.addCleanup(w.kill)
        self.until(lambda: next(Path(self.tmp.name).glob("state/doljabi/*/watch.lock"), None))
        time.sleep(1)
        self.run_task("WRITE b one")
        self.until(lambda: "merged into main" in out.read_text())
        self.assertNotIn("\x1b", out.read_text())
        self.assertRegex(out.read_text(), r"(?m)^t1 codex +\S review by slow$")
        self.assertRegex(out.read_text(), r"(?m)^t1 codex +\S slow: approved. fine$")

    def opener(self):
        """Stand-ins for the programs that open a window; each notes how it was called."""
        fake, out = Path(self.tmp.name) / "bin", Path(self.tmp.name) / "opened"
        fake.mkdir()
        out.touch()
        for name in ("tmux", "xterm", "wt.exe"):
            (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {out}\n')
            (fake / name).chmod(0o755)
        return f"{fake}:{self.env['PATH']}", lambda: out.read_text().splitlines()

    def test_watch_opens_where_the_user_can_see_it(self):
        path, opened = self.opener()
        error = self.cli("watch", "--open", ok=False)["error"]
        self.assertIn(f"cd {self.repo} && env XDG_STATE_HOME=", error)
        for env, start in (
            ({"TMUX": "x"}, "tmux split-window"),
            ({"WSL_DISTRO_NAME": "U"}, f"wt.exe -w new wsl.exe -d U --cd {self.repo} --exec env XDG_STATE_HOME="),
        ):
            self.assertEqual(self.cli("watch", "--open", PATH=path, **env), {"ok": True, "opened": True})
            line = opened()[-1]
            self.assertTrue(line.startswith(start) and "doljabi.py watch --until-idle" in line, line)

    def test_view_opens_by_itself_with_a_task(self):
        path, opened = self.opener()
        env = {"PATH": path, "TMUX": "x"}
        self.work("WRITE b one", "--no-watch", **env)
        self.assertEqual(opened(), [])
        self.work("WRITE b one", **env)
        self.work("WRITE b one", **env)  # that window may still be on its way
        self.assertEqual(len(opened()), 1)
        stamp = next(Path(self.tmp.name).glob("state/doljabi/*/watch.opened"))
        os.utime(stamp, (1, 1))
        w, until, _ = self.terminal()
        until("Waiting for a worker")
        self.cli("send", "t1", "WRITE b two", "--wait", **env)  # the user sees it already
        self.assertEqual(len(opened()), 1)
        w.kill()
        w.wait()
        self.cli("send", "t1", "WRITE b three", "--wait", **env)
        self.assertEqual(len(opened()), 2)
        # The user's no is remembered, and leaves the rest of the configuration alone.
        self.config(max_workers=2)
        self.assertEqual(self.cli("watch", "--off"), {"ok": True, "opens_with_a_task": False})
        os.utime(stamp, (1, 1))
        self.work("WRITE b one", **env)
        self.assertEqual((len(opened()), self.cli("doctor")["max_workers"]), (2, 2))
        self.cli("watch", "--on")
        self.work("WRITE b one", **env)
        self.assertEqual(len(opened()), 3)

    def test_no_window_is_no_problem(self):
        (Path(self.tmp.name) / "bin").mkdir()
        tmux = Path(self.tmp.name) / "bin/tmux"
        tmux.write_text("#!/bin/sh\nexit 1\n")
        tmux.chmod(0o755)
        s = self.work("WRITE b one", TMUX="x", PATH=f"{tmux.parent}:{self.env['PATH']}")
        self.assertEqual(s["status"], "done")

    def view(self, *args):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.remove, str(CLI.parent))
        from core import watch

        v = watch.View(mock.Mock(repo=Path("/home/me/저장소"), **{"all.return_value": []}), *args)
        v.tty = v.color = True
        return watch, v

    def test_watch_shows_the_command_inside_the_shell(self):
        watch, _ = self.view()
        for command, shown in (
            ("/bin/bash -lc \"sed -n '1,9p' a.py\"", "sed -n '1,9p' a.py"),
            ("npm test", "npm test"),
            ("bash -lc 'open", "bash -lc 'open"),
        ):
            line = json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": command}})
            self.assertEqual(watch.describe("codex", line), [("run", shown)])

    def test_window_that_opened_by_itself_closes_when_nothing_happens(self):
        watch, v = self.view(False, True)
        self.assertFalse(v.over())
        v.busy = time.time() - watch.IDLE - 1
        self.assertTrue(v.over())
        v.tasks = {1: {}}
        self.assertFalse(v.over())
        v.tasks, v.until_idle = {}, False
        self.assertFalse(v.over())

    def test_watch_layout_fits_any_terminal(self):
        steps = ["work", "check", "review", "merge"]
        task = {"id": "t1", "agent": "codex", "kind": "work", "type": "codex", "title": "한글 제목 " * 20}
        task.update(
            started=time.time() - 9999, sha="s", onto="main", steps=steps, status="failed", report="가나다 " * 99
        )
        for size in ((200, 50), (80, 24), (60, 12), (41, 17), (38, 20), (20, 5), (10, 3), (5, 2), (1, 1)):
            columns, lines = size
            for ascii_only, running, ended in itertools.product((True, False), (0, 1, 3, 40), (0, 1, 30)):
                watch, v = self.view(ascii_only)
                w = {"t": task, "at": 0, "doing": "codex is working", "live": "가나다 " * 60, "log": []}
                for i in range(running):
                    phase = (*steps, "queued", "unknown")[i % 6]
                    v.tasks[i] = {**w, "t": {**task, "phase": phase}}
                for _ in range(ended):
                    v.finish(task, w)
                for _ in range(20 if running else 0):
                    v.note(w, "say", "가나다 " * 60)
                    v.note(w, "read", "/a/long/path" * 30, "", "dim")
                with mock.patch.object(watch.shutil, "get_terminal_size", return_value=os.terminal_size(size)):
                    rows = v.frame()
                self.assertLessEqual(len(rows), max(lines - 1, 1))
                self.assertFalse(any("\n" in x for x in rows))
                if ascii_only:
                    self.assertNotRegex("".join(rows), "[│─╭·…›⠋✓]")
                for row in rows if columns > 10 else []:  # nobody works in less
                    at = 0
                    for tok in re.findall(r"\x1b\[[\d;]*[A-Za-z]|[^\x1b]+", row):
                        if tok.startswith("\x1b"):
                            to = int(tok[2:-1]) - 1 if tok.endswith("G") else at
                            self.assertGreaterEqual(to, at, (size, row))  # nothing covers what is there already
                            at = to
                        else:
                            at += watch.cells(tok)
                    self.assertLess(at, columns, (size, row))


if __name__ == "__main__":
    unittest.main()
