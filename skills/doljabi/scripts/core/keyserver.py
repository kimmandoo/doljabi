"""One-shot local web form for saving an API key without it passing through the chat."""

import contextlib
import fcntl
import html
import http.server
import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

from .agents import KEY_PAGES
from .common import Fail
from .config import check_key_name, key_file, key_users
from .keycheck import BadKey, save_key

TIMEOUT = 3600  # seconds the form stays open; whoever has no key yet must create an account first
TEXT_BROWSERS = ("w3m", "lynx", "links", "elinks", "www-browser")  # useless without a terminal

TEXT = {
    "en": {
        "title": "Add your API key",
        "for": "Used by $agents",
        "label": "Paste the key",
        "show": "Show",
        "hide": "Hide",
        "save": "Save key",
        "get": "Get a key",
        "note": "Saved only on this computer, in <code>$file</code>. It never enters the chat.",
        "done": "Key saved",
        "done_note": "You can close this tab. Your agent carries on by itself.",
        "unchecked": "The key could not be tested with its provider, so make sure you pasted the right one.",
        "checking": "Checking…",
        "shape": "That is not a complete key. Copy the whole key again, as one line.",
        "other": "That is a line for $other, but this form is for $name.",
        "rejected": "The provider rejected this key, so it was not saved. Check that it is the right one.",
        "failed": "The key could not be saved: $error",
        "closed": "This form has closed. Ask your agent to open a new one.",
    },
    "ko": {
        "title": "API 키 등록",
        "for": "사용하는 에이전트: $agents",
        "label": "키 붙여넣기",
        "show": "보기",
        "hide": "숨기기",
        "save": "저장",
        "get": "키 발급받기",
        "note": "이 컴퓨터의 <code>$file</code>에만 저장되며, 채팅에는 남지 않습니다.",
        "done": "저장했습니다",
        "done_note": "이 탭은 닫아도 됩니다. 에이전트가 알아서 이어서 진행합니다.",
        "unchecked": "제공사에 확인하지는 못했습니다. 맞는 키를 넣었는지 한 번 확인해 주세요.",
        "checking": "확인 중…",
        "shape": "완전한 키가 아닙니다. 키 전체를 한 줄로 다시 복사해 주세요.",
        "other": "$other 값입니다. 이 창은 $name 전용입니다.",
        "rejected": "제공사가 거부한 키라서 저장하지 않았습니다. 맞는 키인지 확인해 주세요.",
        "failed": "키를 저장하지 못했습니다: $error",
        "closed": "만료된 입력 창입니다. 에이전트에게 새로 열어 달라고 하세요.",
    },
}

PAGE = string.Template("""<!doctype html>
<html lang="$lang"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><title>$title · doljabi</title>
<style nonce="$nonce">
:root{--bg:#f7f3ea;--card:#fff;--ink:#1b2440;--soft:#5d6479;--line:#d5d2c9;--accent:#1b2440;--on:#fff;--bad:#b92c1b;--good:#23734a}
@media(prefers-color-scheme:dark){:root{--bg:#11162a;--card:#1b2440;--ink:#f7f3ea;--soft:#b0b6ca;--line:#46506f;
--accent:#f7f3ea;--on:#1b2440;--bad:#ff9a8c;--good:#7fd6a5}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;background:var(--bg);color:var(--ink);
font:16px/1.55 system-ui,-apple-system,"Segoe UI","Apple SD Gothic Neo","Malgun Gothic",sans-serif;word-break:keep-all}
main{width:100%;max-width:440px;padding:32px;background:var(--card);border:1px solid var(--line);border-radius:16px}
svg{display:block;width:44px;height:44px;margin-bottom:20px}
h1{margin:0;font-size:24px;line-height:1.3}
p{margin:6px 0 0;color:var(--soft);overflow-wrap:anywhere}
code{font:.9em ui-monospace,Consolas,monospace}
.name{color:var(--ink);font-size:15px}
form{margin-top:24px}
label{display:block;margin-bottom:8px;font-weight:600}
.field{display:flex;border:1px solid var(--line);border-radius:10px}
.field:focus-within{outline:2px solid #f0533f;outline-offset:1px}
input{flex:1;min-width:0;padding:12px 14px;border:0;outline:0;background:none;color:inherit;font:15px ui-monospace,Consolas,monospace}
button{font:inherit;font-weight:600;cursor:pointer;border:0;border-radius:10px}
.field button{padding:0 14px;background:none;color:var(--soft);font-size:14px}
.save{width:100%;margin-top:16px;padding:12px;background:var(--accent);color:var(--on)}
button:focus-visible,a:focus-visible{outline:2px solid #f0533f;outline-offset:2px}
.error{margin-top:10px;color:var(--bad)}
.done h1{color:var(--good)}
.note{margin-top:20px;font-size:14px}
a{color:var(--ink);font-weight:600}
</style></head><body><main class="$kind">
<svg viewBox="0 0 96 96" aria-hidden="true"><rect width="96" height="96" rx="22" fill="#1B2440"/>
<g transform="translate(2.9 9.5) scale(.94)">
<path d="M20 92C20 76 31 68 48 68S76 76 76 92Z" fill="#3FA57A"/>
<circle cx="23" cy="20" r="11" fill="#F0533F"/>
<circle cx="73" cy="20" r="11" fill="#F0533F"/>
<circle cx="23" cy="20" r="5.2" fill="#F9BE45"/>
<circle cx="73" cy="20" r="5.2" fill="#F9BE45"/>
<path d="M48 8C70 8 84 22 84 43S69 76 48 76S12 64 12 43S26 8 48 8Z" fill="#F0533F"/>
<path d="M48 13V21M38.5 14.5L40 20M57.5 14.5L56 20" fill="none" stroke="#1B2440" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M48 27C64 27 74 36 74 49S63 70 48 70S22 62 22 49S32 27 48 27Z" fill="#FFEBD9"/>
<circle cx="36.5" cy="48" r="3.5" fill="#1B2440"/>
<circle cx="59.5" cy="48" r="3.5" fill="#1B2440"/>
<circle cx="30" cy="56.5" r="4.6" fill="#FF9C94"/>
<circle cx="66" cy="56.5" r="4.6" fill="#FF9C94"/>
<path d="M43.5 54.5C44.5 58.5 51.5 58.5 52.5 54.5" fill="none" stroke="#1B2440" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>
<circle cx="48" cy="81" r="10.5" fill="#F9BE45"/>
<rect x="44.7" y="77.7" width="6.6" height="6.6" rx="1.2" fill="#1B2440"/>
<circle cx="36" cy="82" r="5.4" fill="#FFEBD9"/>
<circle cx="60" cy="82" r="5.4" fill="#FFEBD9"/>
</g></svg>
$body
</main></body></html>""")

FORM = string.Template("""<h1>$title</h1>
<p class="name"><code>$name</code></p>$users
<form method="post"><label for="value">$label</label>
<div class="field"><input id="value" type="password" name="value" required autofocus autocomplete="new-password"
spellcheck="false" autocapitalize="off"$invalid><button type="button" id="peek" hidden>$show</button></div>$error
<button class="save">$save</button></form>
<p class="note">$note</p>$get
<script nonce="$nonce">
const v=document.getElementById("value"),b=document.getElementById("peek");b.hidden=false;
b.onclick=()=>{const s=v.type=="password";v.type=s?"text":"password";b.textContent=s?"$hide":"$show";v.focus()};
document.querySelector("form").onsubmit=()=>{v.type="password";const s=document.querySelector(".save");s.disabled=true;s.textContent="$checking"};
</script>""")


def marker(name):
    """Locked while a form is open; contains "saved" or "unchecked" once a key arrived."""
    return key_file().parent / f".form-{name}"


def open_browser(url):
    """Best effort. True if a browser was asked to open the URL."""
    if os.environ.get("DOLJABI_NO_BROWSER"):
        return False
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.environ.get("WSL_DISTRO_NAME"):
        shell = shutil.which("powershell.exe") or "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            argv = [shell, "-NoProfile", "-NonInteractive", "-Command", f"Start-Process '{url}'"]
            if subprocess.run(argv, timeout=20, **quiet).returncode == 0:
                return True
    # Editors with a remote connection set BROWSER to a helper that opens the page on the user's own computer.
    helper = os.path.basename((os.environ.get("BROWSER") or "").split(os.pathsep)[0].split(" ")[0])
    display = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or (helper and helper not in TEXT_BROWSERS)
    if sys.platform != "darwin" and not display:
        return False  # webbrowser could start a text browser in the agent's terminal
    code = f"import sys, webbrowser; sys.exit(not webbrowser.open({url!r}))"
    with contextlib.suppress(OSError, subprocess.TimeoutExpired, webbrowser.Error):
        return subprocess.run([sys.executable, "-c", code], timeout=20, **quiet).returncode == 0
    return False


def start(name, agent=None):
    """Run the form in a detached process and return its URL."""
    check_key_name(name)
    p = subprocess.Popen(
        [sys.executable, os.path.abspath(sys.argv[0]), "_keyserver", name, agent or ""],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        text=True,
    )
    line = p.stdout.readline()
    if not line:
        raise Fail("could not start the local key form")
    return json.loads(line)["url"]


def wait(name, timeout=None):
    """'saved', 'unchecked' if it was saved untested, 'closed' without a key, or 'open' if the timeout came first."""
    check_key_name(name)
    end = time.time() + (timeout or 10 * TIMEOUT)
    try:
        f = open(marker(name))
    except FileNotFoundError:
        raise Fail(f"no form was opened for {name}; run key web {name}")
    with f:
        while True:
            f.seek(0)
            state = f.read()
            if state:
                return state
            with contextlib.suppress(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                f.seek(0)
                return f.read() or "closed"
            if time.time() >= end:
                return "open"
            time.sleep(0.3)


def serve(name, agent=None):
    """Print one JSON line with the URL, then wait for a single submission."""
    check_key_name(name)
    path = f"/{secrets.token_urlsafe(16)}"
    once = threading.Lock()
    done = threading.Event()
    marker(name).parent.mkdir(parents=True, exist_ok=True)
    mark = open(marker(name), "w")
    # Shared, because a form the user abandoned may still be open.
    fcntl.flock(mark, fcntl.LOCK_SH)

    class H(http.server.BaseHTTPRequestHandler):
        timeout = 30  # browsers open spare connections and send nothing on them

        def log_message(self, *args):
            pass

        def page(self, code, kind, body):
            """body(text, nonce) returns the inner HTML in the language of the browser."""
            langs = re.findall(r"\b(ko|en)\b", self.headers.get("Accept-Language") or "")
            lang = langs[0] if langs else "en"
            nonce, text = secrets.token_urlsafe(12), TEXT[lang]
            inner = body(text, nonce)
            data = PAGE.substitute(lang=lang, nonce=nonce, title=text["title"], kind=kind, body=inner).encode()
            self.send_response(code)
            for k, v in (
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Length", str(len(data))),
                ("Cache-Control", "no-store"),
                ("Referrer-Policy", "no-referrer"),
                ("X-Content-Type-Options", "nosniff"),
                (
                    "Content-Security-Policy",
                    f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
                    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
                ),
            ):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def form(self, code=200, problem=None, **values):
            def body(text, nonce):
                error = string.Template(text[problem]).substitute(values) if problem else ""
                agents, link = ", ".join(key_users(name)), KEY_PAGES.get(name)
                users = string.Template(text["for"]).substitute(agents=html.escape(agents))
                home = str(key_file()).replace(os.path.expanduser("~") + "/", "~/", 1)
                return FORM.substitute(
                    text,
                    name=html.escape(name),
                    nonce=nonce,
                    users=f"<p>{users}</p>" if agents else "",
                    note=string.Template(text["note"]).substitute(file=html.escape(home)),
                    invalid=' aria-invalid="true" aria-describedby="error"' if problem else "",
                    error=f'<p class="error" id="error" role="alert">{html.escape(error)}</p>' if problem else "",
                    get=f'<p class="note"><a href="{link}" target="_blank" rel="noreferrer">{text["get"]} ↗</a></p>'
                    if link
                    else "",
                )

            self.page(code, "form", body)

        def allowed(self):
            # The Host check stops another site from reaching this server through its own domain name.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host in ("127.0.0.1", "localhost") and secrets.compare_digest(self.path.encode(), path.encode()):
                return True
            self.page(404, "gone", lambda text, _: f"<h1>{text['closed']}</h1>")
            return False

        def do_GET(self):
            if self.allowed():
                self.form()

        def do_POST(self):
            if not self.allowed():
                return
            try:
                n = min(max(int(self.headers.get("Content-Length") or 0), 0), 65536)
            except ValueError:
                n = 0
            form = urllib.parse.parse_qs(self.rfile.read(n).decode(errors="replace"))
            value = (form.get("value") or [""])[0]
            with once:
                if done.is_set():
                    return self.page(404, "gone", lambda text, _: f"<h1>{text['closed']}</h1>")
                try:
                    checked = save_key(name, value, agent)
                except BadKey as e:
                    return self.form(400, e.problem, name=name, **e.values)
                except OSError as e:
                    return self.form(500, "failed", error=e.strerror or type(e).__name__)
                mark.write("saved" if checked else "unchecked")
                mark.flush()
                done.set()
            try:
                self.page(
                    200,
                    "done",
                    lambda text, _: (
                        f'<h1>{text["done"]}</h1><p class="name"><code>{html.escape(name)}</code></p>'
                        + ("" if checked else f'<p class="error">{text["unchecked"]}</p>')
                        + f'<p class="note">{text["done_note"]}</p>'
                    ),
                )
            finally:
                threading.Thread(target=httpd.shutdown, daemon=True).start()

    # Threads, so that an idle browser connection cannot block the one that carries the form.
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    httpd.daemon_threads = True
    print(json.dumps({"url": f"http://127.0.0.1:{httpd.server_port}{path}"}), flush=True)
    sys.stdout.close()
    timer = threading.Timer(TIMEOUT, httpd.shutdown)
    timer.daemon = True
    timer.start()
    httpd.serve_forever()
