"""Exercises the real CLI end to end with fake agent binaries."""

import json
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

CLI = Path(__file__).resolve().parents[1] / "skills/doljabi/scripts/doljabi.py"
FAKES = Path(__file__).resolve().parent / "fakes"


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
            **os.environ,
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CONFIG_HOME": str(root / "cfg"),
            "DOLJABI_CODEX_BIN": str(root / "codex"),
            "DOLJABI_CLAUDE_BIN": str(root / "claude"),
            "DOLJABI_KIMI_BIN": str(root / "acp"),
            "DOLJABI_OPENCODE_BIN": str(root / "acp"),
            "DOLJABI_GROK_BIN": str(root / "acp"),
            "DOLJABI_GLM_BIN": str(root / "claude"),
            "DOLJABI_NO_BROWSER": "1",
            "DOLJABI_NO_KEY_CHECK": "1",
            "FAKE_LOG": str(self.log),
            "CLI": str(CLI),
            "ANTIGRAVITY_X": "secret",
        }
        self.env.pop("DOLJABI_WORKER", None)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        (self.repo / "a").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def git(self, *a):
        return subprocess.run(["git", *a], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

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
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def work(self, text, *extra, agent="codex"):
        tid = self.cli("start", "-", "--agent", agent, "--title", "T", *extra, text=text)["started"]["id"]
        self.cli("wait", tid, "--timeout", "20")
        return tid, self.cli("show", tid)

    def review(self, tid):
        rid = self.cli("review", tid)["started"]["id"]
        self.cli("wait", rid, "--timeout", "20")
        return self.cli("show", rid)

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def test_full_loop(self):
        tid, s = self.work("WRITE b one", "--verify", "touch junk; grep one b")
        self.assertEqual((s["status"], s["verify"]["exit"], s["uncommitted"]), ("done", 0, ""))
        self.assertFalse((self.repo / "b").exists())
        self.assertIn("no passing review", self.cli("merge", tid, ok=False)["error"])
        self.assertEqual(self.review(tid)["verdict"], "PASS")
        self.assertEqual([c["name"] for c in self.calls()], ["codex", "claude"])
        self.assertFalse(any(c["leak"] for c in self.calls()))
        self.cli("merge", tid)
        self.assertEqual((self.repo / "b").read_text(), "one\n")
        self.assertFalse((self.repo / "junk").exists())
        self.cli("clean", tid)
        self.assertEqual(self.git("branch", "--list", "doljabi/*"), "")

    def test_review_is_bound_to_commit_and_send_resumes(self):
        tid, _ = self.work("WRITE b one", agent="claude")
        self.review(tid)
        self.cli("send", tid, "-", text="WRITE b two")
        self.cli("wait", tid)
        self.assertIn("--resume", self.calls()[-1]["argv"])
        self.assertIn("no passing review", self.cli("merge", tid, ok=False)["error"])

    def test_major_finding_overrides_pass(self):
        tid, _ = self.work("WRITE b BADWORK")
        self.assertEqual(self.review(tid)["verdict"], "NEEDS_FIX")
        self.cli("merge", tid, ok=False)

    def test_verify_failure_blocks_review_and_merge(self):
        tid, s = self.work("WRITE b one", "--verify", "echo why; exit 3")
        self.assertEqual((s["status"], s["verify"]["exit"]), ("verify_failed", 3))
        self.assertIn("why", s["verify"]["tail"])
        self.cli("review", tid, ok=False)
        self.cli("merge", tid, "--skip-review", ok=False)

    def test_agent_failure_and_retry(self):
        tid, s = self.work("BOOM")
        self.assertEqual(s["status"], "failed")
        self.assertIn("boom", s["error"])
        self.cli("send", tid, "-", text="WRITE b ok")
        self.assertEqual(self.cli("wait", tid)["finished"][0]["status"], "done")

    def test_stop_kills_descendants_and_keeps_work(self):
        tid = self.cli("start", "-", "--agent", "codex", "--title", "T", text="WRITE b x HANG")["started"]["id"]
        wt = Path(self.cli("show", tid)["worktree"])
        end = time.time() + 10
        while not (wt / "b").exists() and time.time() < end:
            time.sleep(0.05)
        time.sleep(0.3)
        self.assertEqual(self.cli("stop", tid)["status"], "stopped")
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

    def test_timeout(self):
        _, s = self.work("HANG", "--timeout", "1")
        self.assertEqual(s["status"], "timeout")

    def test_dead_supervisor_is_lost(self):
        tid = self.cli("start", "-", "--agent", "codex", "--title", "T", text="HANG")["started"]["id"]
        rec = Path(self.cli("show", tid)["logs"]) / "task.json"
        end = time.time() + 10
        while "pid" not in json.loads(rec.read_text()) and time.time() < end:
            time.sleep(0.05)
        while not self.log.exists() and time.time() < end:
            time.sleep(0.05)
        os.kill(json.loads(rec.read_text())["pid"], 9)
        self.assertEqual(self.cli("wait", tid)["finished"][0]["status"], "lost")
        end = time.time() + 5
        while (r := subprocess.run(["pgrep", "-f", f"{self.tmp.name}/codex"])).returncode == 0 and time.time() < end:
            time.sleep(0.1)
        self.assertEqual(r.returncode, 1, "agent outlived its supervisor")

    def test_missing_git_identity_fails_before_work(self):
        self.git("config", "--unset", "user.email")
        self.git("config", "user.useConfigOnly", "true")
        r = self.cli(
            "start",
            "-",
            "--agent",
            "codex",
            "--title",
            "T",
            text="x",
            ok=False,
            HOME=self.tmp.name,
            GIT_CONFIG_NOSYSTEM="1",
        )
        self.assertIn("identity", r["error"])
        self.assertFalse(self.log.exists())

    def test_parallel_cap_and_conflict(self):
        ids = [
            self.cli("start", "-", "--agent", "codex", "--title", "T", text=f"WRITE a v{i}")["started"]["id"]
            for i in range(2)
        ]
        self.assertEqual(len(self.cli("wait", *ids, "--all")["finished"]), 2)
        self.cli("merge", ids[0], "--skip-review")
        head = self.git("rev-parse", "HEAD")
        self.assertIn("Conflicts: a", self.cli("merge", ids[1], "--skip-review", ok=False)["error"])
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (head, ""))
        hung = [
            self.cli("start", "-", "--agent", "codex", "--title", "T", text="HANG")["started"]["id"] for _ in range(3)
        ]
        self.assertIn(
            "already running", self.cli("start", "-", "--agent", "codex", "--title", "T", text="x", ok=False)["error"]
        )
        for h in hung:
            self.cli("stop", h)

    def test_review_never_discards_manual_edits(self):
        tid, s = self.work("WRITE b one")
        edited = Path(s["worktree"]) / "b"
        edited.write_text("mine\n")
        self.assertIn("changed since", self.cli("review", tid, ok=False)["error"])
        self.assertEqual(edited.read_text(), "mine\n")

    def test_large_multibyte_diff_fits_one_argument(self):
        self.config(argv={"type": "exec", "command": ["sh", "-c", 'echo "$1"', "x", "{prompt}"]})
        tid, _ = self.work("WRITE b " + "가" * 45_000)
        rid = self.cli("review", tid, "--agent", "argv")["started"]["id"]
        self.cli("wait", rid)
        s = self.cli("show", rid)
        self.assertIn("no valid verdict", s["error"])
        path = Path(s["report"].split()[1])
        self.assertIn("independent, read-only code reviewer", path.read_text())

    def test_dirty_checkout_blocks_merge(self):
        tid, _ = self.work("WRITE b one")
        (self.repo / "a").write_text("mine\n")
        self.assertIn("uncommitted", self.cli("merge", tid, "--skip-review", ok=False)["error"])
        self.assertEqual((self.repo / "a").read_text(), "mine\n")

    def test_workers_cannot_nest_and_read_only_flags(self):
        _, s = self.work("NEST")
        self.assertIn("cannot start", s["report"])
        self.work("q", "--read-only")
        self.assertIn("read-only", self.calls()[-1]["argv"])
        self.work("q", "--read-only", agent="claude")
        self.assertNotIn("Edit", " ".join(self.calls()[-1]["argv"]))

    def config(self, **data):
        d = Path(self.tmp.name) / "cfg/doljabi"
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.json").write_text(json.dumps(data))

    def test_acp_worker_review_and_resume(self):
        tid, s = self.work("WRITE b one SHELL OUTSIDE", "--model", "m2", agent="kimi")
        self.assertEqual(s["status"], "done", s)
        self.assertIn('"allowed": false, "kind": "execute"', (Path(s["logs"]) / "events-1.jsonl").read_text())
        self.assertIn("outside=False", s["report"])
        self.assertEqual(self.review(tid)["verdict"], "PASS")
        self.assertEqual(self.calls()[-1]["name"], "codex")
        self.cli("send", tid, "-", text="WRITE b two")
        self.cli("wait", tid)
        s = self.cli("show", tid)
        self.assertEqual((s["status"], s["report"]), ("done", "final report"))
        first, last = self.calls()[0]["calls"], self.calls()[-1]["calls"]
        self.assertIn(["session/set_config_option", {"sessionId": "s1", "configId": "model", "value": "m2"}], first)
        self.assertIn("session/load", [c[0] for c in last])
        self.assertFalse(any(c["leak"] for c in self.calls()))

    def test_acp_reviewer_fenced_verdict_and_unknown_vendor(self):
        tid, _ = self.work("WRITE b one")
        r = self.cli("review", tid, "--agent", "opencode")
        self.assertIn("unknown", r["cross_vendor"])
        self.cli("wait", r["started"]["id"])
        self.cli("merge", tid)

    def test_reviewer_cannot_change_worktree(self):
        for guard in (True, False):
            self.config(kimi={"guard": guard})
            tid, _ = self.work("WRITE b TAMPER")
            rid = self.cli("review", tid, "--agent", "kimi")["started"]["id"]
            self.cli("wait", rid)
            s = self.cli("show", rid)
            self.assertFalse((Path(s["worktree"]) / "evil").exists())
            if not guard:
                self.assertIn("changed the worktree", s["error"])

    @unittest.skipUnless(
        subprocess.run("bwrap --dev-bind / / true", shell=True, capture_output=True).returncode == 0, "no bwrap"
    )
    def test_guard_protects_main_checkout(self):
        _, s = self.work(f"ESCAPE {self.repo}/a", agent="kimi")
        self.assertIn("blocked", (Path(s["logs"]) / "events-1.jsonl").read_text())
        self.assertEqual((self.repo / "a").read_text(), "base\n")

    def test_acp_errors(self):
        _, s = self.work("x", "--model", "nope", agent="kimi")
        self.assertIn("Available: m1, m2", s["error"])
        _, s = self.work("REFUSE", agent="kimi")
        self.assertIn("refusal", s["error"])
        self.assertIn("Sign in", self.cli("probe", "kimi", ok=False, NOAUTH="1")["error"])
        self.assertEqual(self.cli("probe", "grok", NOAUTH="1")["models"], ["m1", "m2"])

    def test_claude_compatible_vendor_is_isolated(self):
        self.assertIn(
            "ZAI_API_KEY", self.cli("start", "-", "--agent", "glm", "--title", "T", text="x", ok=False)["error"]
        )
        self.env.update(ZAI_API_KEY="zk", ANTHROPIC_API_KEY="anthropic-secret", CLAUDE_CODE_OAUTH_TOKEN="oauth-secret")
        self.work("WRITE b one", agent="glm")
        env = self.calls()[-1]["env"]
        self.assertEqual(
            (env["ANTHROPIC_AUTH_TOKEN"], env["ANTHROPIC_BASE_URL"]), ("zk", "https://api.z.ai/api/anthropic")
        )
        self.assertNotIn("secret", json.dumps(env))
        self.assertIn("home-glm", env["CLAUDE_CONFIG_DIR"])

    def test_saved_key_feeds_the_agent_and_is_never_printed(self):
        env = {k: v for k, v in self.env.items() if k != "ZAI_API_KEY"}
        self.env = env
        self.assertIn("key web glm", self.cli("doctor")["unavailable"]["glm"])
        self.assertIn("API key", self.cli("start", "-", "--agent", "glm", "--title", "T", text="x", ok=False)["error"])
        r = self.cli("key", "set", "ZAI_API_KEY", text="zk-secret\n")
        self.assertNotIn("zk-secret", json.dumps(r))
        path = Path(r["file"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIn("glm", self.cli("doctor")["ready"])
        listed = self.cli("key", "list")
        self.assertNotIn("zk-secret", json.dumps(listed))
        self.assertEqual(listed["keys"]["ZAI_API_KEY"]["set"], "key file")
        self.work("WRITE b one", agent="glm")
        self.assertEqual(self.calls()[-1]["env"]["ANTHROPIC_AUTH_TOKEN"], "zk-secret")
        self.cli("key", "unset", "ZAI_API_KEY")
        self.assertIn("glm", self.cli("doctor")["unavailable"])
        self.cli("key", "set", "bad name", text="x", ok=False)

    def test_key_web_form_saves_without_the_chat(self):
        import urllib.error
        import urllib.request

        self.env = {k: v for k, v in self.env.items() if k != "ZAI_API_KEY"}
        r = self.cli("key", "web", "ZAI_API_KEY")
        url = r["url"]
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        bad = url.rsplit("/", 1)[0] + "/wrong"
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(bad, data=b"value=nope")
        self.assertIn(b"password", urllib.request.urlopen(url).read())
        urllib.request.urlopen(url, data=b"value=web-secret")
        listed = self.cli("key", "list")
        self.assertEqual(listed["keys"]["ZAI_API_KEY"]["set"], "key file")
        self.assertNotIn("web-secret", json.dumps(listed))
        self.assertIn("web-secret", Path(listed["file"]).read_text())
        self.assertEqual(
            self.cli("key", "wait", "ZAI_API_KEY"),
            {"ok": True, "saved": "ZAI_API_KEY", "tested": False, "ready": ["glm"]},
        )

    def test_wrong_keys_and_variables_are_refused(self):
        self.env["ZAI_API_KEY"] = "stale-from-profile"
        self.assertIn("mean ZAI_API_KEY", self.cli("key", "set", "ZAI_KEY", text="complete-key", ok=False)["error"])
        self.assertIn("mean ZAI_API_KEY", self.cli("key", "web", "ZAI_APIKEY", ok=False)["error"])
        self.assertIn("own CLI", self.cli("key", "web", "goose", ok=False)["error"])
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
        env = {"XDG_CONFIG_HOME": self.env["XDG_CONFIG_HOME"], "no_proxy": "*"}
        check = (f"http://127.0.0.1:{server.server_port}/models", "Authorization", "Bearer ")
        with mock.patch.dict(os.environ, env), mock.patch.dict(keycheck.CHECKS, ZAI_API_KEY=check):
            os.environ.pop("DOLJABI_NO_KEY_CHECK", None)
            for code, verdict in ((200, True), (401, False), (400, False), (403, None), (500, None), (302, None)):
                self.assertIs(keycheck.accepted("ZAI_API_KEY", f"complete-{code}"), verdict, code)
            self.assertNotIn("/elsewhere", seen)
            self.assertTrue(keycheck.save_key("ZAI_API_KEY", "complete-200"))
            with self.assertRaises(keycheck.BadKey):
                keycheck.save_key("ZAI_API_KEY", "complete-401")
            self.assertEqual(config.secret("ZAI_API_KEY"), "complete-200")

    def test_key_web_form_details(self):
        import socket
        import urllib.error
        import urllib.request
        from urllib.parse import urlsplit

        self.assertIn("not a valid", self.cli("key", "web", "bad name", ok=False)["error"])
        self.assertIn("no form", self.cli("key", "wait", "ZAI_API_KEY", ok=False)["error"])
        url = self.cli("key", "web", "ZAI_API_KEY")["url"]
        self.assertFalse(self.cli("key", "wait", "ZAI_API_KEY", "--timeout", "1")["saved"])
        idle = socket.create_connection(("127.0.0.1", urlsplit(url).port))  # what browsers do to save time
        self.addCleanup(idle.close)

        def get(data=None, **headers):
            return urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=5)

        page = get(**{"Accept-Language": "ko-KR,en;q=0.8"})
        self.assertIn("default-src 'none'", page.headers["Content-Security-Policy"])
        text = page.read().decode()
        self.assertIn('lang="ko"', text)
        self.assertIn("glm", text)
        self.assertNotRegex(text, r"\$[a-z]")
        for data, headers, code in ((None, {"Host": "evil.example"}, 404), (b"value=two+words", {}, 400)):
            with self.assertRaises(urllib.error.HTTPError) as e:
                get(data, **headers)
            self.assertEqual(e.exception.code, code)
            e.exception.close()
        self.assertIn(b"Key saved", get(b"value=complete-key").read())

    def test_failed_check_goes_back_to_the_worker_by_itself(self):
        # The fake writes what its prompt says, and the output of the check is part of the next prompt.
        check = "grep -q two b || { echo WRITE b two; exit 1; }"
        s = self.cli(
            *("start", "-", "--agent", "codex", "--title", "T", "--verify", check, "--fixes", "2", "--wait"),
            text="WRITE b one",
        )["finished"][0]
        self.assertEqual((s["status"], s["attempt"], s["verify"]), ("done", 2, {"exit": 0}))
        self.assertIn("resume", self.calls()[-1]["argv"])
        # A worker that changes nothing is not asked again.
        tid, s = self.work("WRITE b one", "--verify", "exit 1", "--fixes", "5")
        self.assertEqual((s["status"], s["attempt"]), ("verify_failed", 2))
        # By hand, the output is added without the lead repeating it.
        self.cli("send", tid, "--fixes", "0", "--wait")
        self.assertIn("The check `exit 1` failed", self.calls()[-1]["prompt"])

    def test_wait_reports_each_result_once(self):
        tid = self.cli("start", "-", "--agent", "codex", "--title", "T", text="WRITE b one")["started"]["id"]
        self.cli("wait", tid)
        self.assertEqual(self.cli("wait")["finished"], [])
        self.cli("send", tid, "-", text="WRITE b two")
        self.cli("wait", tid)
        (Path(self.cli("show", tid)["logs"]) / "seen-2").unlink()
        done = self.cli("wait")["finished"]
        self.assertEqual([(t["id"], t["report"]) for t in done], [(tid, "report")])

    def test_findings_are_sent_by_number(self):
        tid, _ = self.work("WRITE b BADWORK")
        self.assertIn("no review", self.cli("send", tid, "--findings", "all", ok=False)["error"])
        r = self.cli("review", tid, "--wait")["finished"][0]
        self.assertEqual((r["verdict"], r["review"]["findings"][0]["n"]), ("NEEDS_FIX", 1))
        self.assertNotIn("report", r)
        self.assertIn("1 to 1", self.cli("send", tid, "--findings", "2", ok=False)["error"])
        self.cli("send", tid, "--findings", "1", "--wait")
        self.assertIn("- [major] x: p Suggested fix: f", self.calls()[-1]["prompt"])

    def test_output_stays_small_and_nothing_is_lost(self):
        self.config(mine={"type": "exec", "command": ["sh", "-c", "yes 가나다 | head -3000; yes abc | head -9000 > b"]})
        _, s = self.work("x", agent="mine")
        self.assertLess(len(json.dumps(s, ensure_ascii=False).encode()), 7500)
        self.assertEqual(Path(s["report_cut"].split(" in ")[1]).read_text().count("가나다"), 3000)
        d = self.cli("diff", s["id"])
        self.assertNotIn("diff", d)
        self.assertIn("+abc", Path(d["too_long"].split(" to ")[1]).read_text())

    def test_follow_up_question_keeps_the_session(self):
        tid, _ = self.work("q", "--read-only", agent="claude")
        self.assertEqual(self.cli("send", tid, "-", "--wait", text="more")["finished"][0]["status"], "done")
        self.assertIn("--resume", self.calls()[-1]["argv"])
        self.assertNotIn("Edit", " ".join(self.calls()[-1]["argv"]))

    def test_merge_tidies_up_but_keeps_manual_edits(self):
        tid, s = self.work("WRITE b one", "--verify", "true")
        self.review(tid)
        self.assertIn("nothing to rerun", self.cli("merge", tid)["next"])
        self.assertFalse(Path(s["worktree"]).exists())
        self.assertEqual(self.cli("status")["tasks"], [])
        tid, s = self.work("WRITE c one")
        edited = Path(s["worktree"]) / "c"
        edited.write_text("mine")
        self.assertIn("uncommitted", self.cli("merge", tid, "--skip-review")["kept"])
        self.assertEqual(edited.read_text(), "mine")

    @unittest.skipUnless(
        subprocess.run("bwrap --dev-bind / / true", shell=True, capture_output=True).returncode == 0, "no bwrap"
    )
    def test_guarded_agent_cannot_read_the_key_file(self):
        path = Path(self.cli("key", "set", "ZAI_API_KEY", text="zk-secret")["file"])
        self.config(mine={"type": "exec", "command": ["sh", "-c", f"echo start; cat {path} 2>&1; echo end"]})
        _, s = self.work("x", "--read-only", agent="mine")
        self.assertIn("end", s["report"])
        self.assertNotIn("zk-secret", s["report"])
        for agent in ("codex", "claude"):
            _, s = self.work(f"READ {path}", "--read-only", agent=agent)
            self.assertEqual(s["report"], "report unreadable")
        # A key saved while an agent runs replaces the file, which must not bring it into view.
        script = f"sleep 1.5; cat {path} 2>&1; echo end"
        self.config(slow={"type": "exec", "command": ["sh", "-c", script]})
        tid = self.cli("start", "-", "--agent", "slow", "--title", "T", "--read-only", text="x")["started"]["id"]
        time.sleep(0.7)
        self.cli("key", "set", "DEEPSEEK_API_KEY", text="ds-secret")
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
        start = ("start", "-", "--agent", "claude", "--title", "T")
        self.assertIn("ask the user once", self.cli(*start, text="x", ok=False)["error"])
        keys = lambda: {k: v for k, v in self.calls()[-1]["env"].items() if k.endswith("_API_KEY")}  # noqa: E731
        self.work("x")  # codex gets no key that is meant for others
        self.assertEqual(keys(), {})
        self.cli("key", "use", "claude", "login")
        self.work("x", agent="claude")
        self.assertEqual(keys(), {})
        self.cli("key", "use", "claude", "ANTHROPIC_API_KEY")
        self.work("x", agent="claude")
        self.assertEqual(keys(), {"ANTHROPIC_API_KEY": "ak-exported"})
        self.assertEqual(self.cli("key", "list")["choices"], {"claude": ["ANTHROPIC_API_KEY"]})
        self.assertIn("reads", self.cli("key", "use", "claude", "OTHER_API_KEY", ok=False)["error"])
        self.assertIn("always uses", self.cli("key", "use", "glm", "login", ok=False)["error"])
        # Entering a key replaces an earlier choice of the login.
        self.cli("key", "use", "claude", "login")
        self.cli("key", "set", "claude", text="ak-entered")
        self.work("x", agent="claude")
        self.assertEqual(keys(), {"ANTHROPIC_API_KEY": "ak-entered"})

    def test_working_time_is_not_limited(self):
        script = "for i in 1 2 3 4 5 6 7; do echo step $i; sleep 0.5; done; echo x > b"
        self.config(busy={"type": "exec", "command": ["sh", "-c", script]})
        check = "for i in 1 2 3 4 5 6; do echo $i; sleep 0.5; done"
        _, s = self.work("x", "--verify", check, "--timeout", "2", agent="busy")
        self.assertEqual((s["status"], s["verify"]["exit"]), ("done", 0))
        _, s = self.work("THINK", "--timeout", "2", agent="kimi")  # text in progress is no event, but it is activity
        self.assertEqual(s["status"], "done", s)

    def test_each_step_has_its_own_time_limit(self):
        self.config(slow={"type": "exec", "command": ["sh", "-c", "sleep 1.3; date +%N > b; echo ok"]})
        check = "sleep 1.3; test -e ../again || { touch ../again; exit 1; }"
        _, s = self.work("x", "--verify", check, "--fixes", "1", "--timeout", "2", agent="slow")
        self.assertEqual((s["status"], s["attempt"]), ("done", 2))
        _, s = self.work("x", "--verify", "sleep 9", "--timeout", "2", agent="slow")
        self.assertIn("check printed nothing", s["error"])

    def test_wait_wakes_promptly_and_cap_is_configurable(self):
        self.config(max_workers=4)
        hung = [
            self.cli("start", "-", "--agent", "codex", "--title", "T", text="HANG")["started"]["id"] for _ in range(4)
        ]
        w = subprocess.Popen(
            [sys.executable, str(CLI), "wait", *hung], cwd=self.repo, env=self.env, stdout=subprocess.PIPE, text=True
        )
        time.sleep(0.5)
        self.assertIsNone(w.poll())
        self.cli("stop", hung[2])
        out = json.loads(w.communicate(timeout=5)[0])
        self.assertEqual(([t["id"] for t in out["finished"]], len(out["running"])), ([hung[2]], 3))
        t0 = time.time()
        self.assertEqual(self.cli("wait", hung[0], "--timeout", "1")["running"], [hung[0]])
        self.assertLess(time.time() - t0, 3)
        for h in hung:
            self.cli("stop", h)

    def test_watch_shows_live_progress_and_neutralizes_escapes(self):
        script = r"printf 'step one\n\033]0;evil\007\033[2Jstep two\n'; sleep 2; echo x > b"
        self.config(mine={"type": "exec", "command": ["sh", "-c", script]})
        main, term = pty.openpty()
        w = subprocess.Popen(
            [sys.executable, str(CLI), "watch"], cwd=self.repo, env={**self.env, "TERM": "xterm"}, stdout=term
        )
        os.close(term)
        self.addCleanup(os.close, main)
        self.addCleanup(w.wait)
        self.addCleanup(w.kill)
        seen = ""

        def until(text):
            nonlocal seen
            end = time.time() + 15
            while text not in seen:
                self.assertTrue(select.select([main], [], [], max(end - time.time(), 0))[0], seen)
                seen += os.read(main, 65536).decode(errors="replace")

        until("waiting for a worker")
        self.work("x", "--verify", "echo checking; sleep 1", agent="mine")
        until("checks passed")
        for text in ("step one", "step two", "1 running", "working", "checks: echo checking"):
            self.assertIn(text, seen)
        self.assertNotIn("evil", seen)
        self.assertNotIn("\x1b[2J", seen)
        w.send_signal(signal.SIGINT)
        until("\x1b[?25h")
        self.assertEqual(w.wait(5), 0)

    def test_watch_layout_fits_any_terminal(self):
        sys.path.insert(0, str(CLI.parent))
        self.addCleanup(sys.path.remove, str(CLI.parent))
        from core import watch

        task = {"id": "t1", "agent": "codex", "title": "한글 제목 " * 20, "started": time.time()}
        for columns, lines in ((200, 50), (80, 24), (38, 20), (20, 5), (10, 3)):
            size = os.terminal_size((columns, lines))
            with mock.patch.object(watch.shutil, "get_terminal_size", return_value=size):
                for ascii_only in (True, False):
                    v = watch.View(None, ascii_only)
                    v.tty = True
                    v.tasks = {
                        i: {"t": task, "at": 0, "stage": "working", "now": ("say", "가나다 " * 60)} for i in range(9)
                    }
                    v.log(task, "say", "가나다 " * 60)
                    rows = v.panel()
                    self.assertLess(len(rows), lines)
                    for text in v.buf + [text for _, text in rows]:
                        left = re.split(r"\x1b\[K", text)[0]
                        self.assertLess(watch.cells(watch.ESCAPES.sub("", left)), max(columns, 12) + 1)
                        if ascii_only:
                            self.assertNotRegex(text, "[│─·…›⠋]")

    def test_agent_ignoring_sigterm_is_killed(self):
        self.config(stubborn={"type": "exec", "command": ["sh", "-c", "trap '' TERM; while :; do sleep 0.2; done"]})
        _, s = self.work("x", "--timeout", "1", agent="stubborn")
        self.assertEqual(s["status"], "timeout")

    def test_custom_exec_agent(self):
        self.config(
            mine={"type": "exec", "command": ["sh", "-c", 'echo "$1" > b; echo did it', "x", "{prompt}"]},
            reviewers=["kimi"],
        )
        tid, s = self.work("hello", agent="mine")
        self.assertEqual((s["status"], s["report"]), ("done", "did it"), s)
        r = self.cli("review", tid)["started"]
        self.assertEqual(r["agent"], "kimi")
        self.cli("wait", r["id"])
        self.assertIn(
            "unknown agent", self.cli("start", "-", "--agent", "zzz", "--title", "T", text="x", ok=False)["error"]
        )


if __name__ == "__main__":
    unittest.main()
