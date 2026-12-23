"""One-shot local web form for saving an API key without it passing through the chat."""

import html
import http.server
import json
import secrets
import sys
import threading
import urllib.parse

from .common import Fail
from .config import set_key

TIMEOUT = 600  # seconds the form stays open

PAGE = """<!doctype html><meta charset=utf-8><title>doljabi</title>
<body style="font-family:sans-serif;max-width:30em;margin:4em auto">
<h3>Save {name}</h3>
<p>Stored in your local doljabi key file. It is not sent anywhere else.</p>
<form method=post><input type=password name=value autofocus size=50 autocomplete=off>
<button>Save</button></form></body>"""


def serve(name):
    """Print one JSON line with the URL, then wait for a single submission."""
    token = secrets.token_urlsafe(16)
    path = f"/{token}"
    result = {}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path != path:
                return self.reply(404, "not found")
            self.reply(200, PAGE.format(name=html.escape(name)))

        def do_POST(self):
            if self.path != path:
                return self.reply(404, "not found")
            n = min(int(self.headers.get("Content-Length") or 0), 65536)
            form = urllib.parse.parse_qs(self.rfile.read(n).decode())
            try:
                set_key(name, (form.get("value") or [""])[0].strip())
            except Fail as e:
                return self.reply(400, html.escape(str(e)))
            result["done"] = True
            self.reply(200, f"Saved {html.escape(name)}. You can close this tab.")
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
    print(json.dumps({"url": f"http://127.0.0.1:{httpd.server_port}{path}"}), flush=True)
    sys.stdout.close()
    timer = threading.Timer(TIMEOUT, httpd.shutdown)
    timer.daemon = True
    timer.start()
    httpd.serve_forever()
    return 0
