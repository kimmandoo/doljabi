"""Catches a wrong API key before it is saved."""

import difflib
import os
import re
import urllib.error
import urllib.request

from .agents import MEANT_FOR
from .common import Fail
from .config import check_key_name, choose, find_bin, getters, key_names, key_users, registry, set_key, spec_of

TIMEOUT = 8  # seconds
BEARER = ("Authorization", "Bearer ")
# Each vendor's own model list: a free request that needs a valid key.
CHECKS = {
    "ZAI_API_KEY": ("https://api.z.ai/api/paas/v4/models", *BEARER),
    "DEEPSEEK_API_KEY": ("https://api.deepseek.com/models", *BEARER),
    "ANTHROPIC_API_KEY": ("https://api.anthropic.com/v1/models", "x-api-key", ""),
    "CODEX_API_KEY": ("https://api.openai.com/v1/models", *BEARER),
    "GEMINI_API_KEY": ("https://generativelanguage.googleapis.com/v1beta/models", "x-goog-api-key", ""),
    "XAI_API_KEY": ("https://api.x.ai/v1/models", *BEARER),
    "MISTRAL_API_KEY": ("https://api.mistral.ai/v1/models", *BEARER),
}


class BadKey(Fail):
    def __init__(self, problem, message, **values):
        super().__init__(message)
        self.problem, self.values = problem, values


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # a redirect must not carry the key to another host


def target(text):
    """(agent, variable) for an agent such as glm; (None, variable) for a variable some installed agent reads."""
    spec = registry().get(text)
    if not spec:
        known_name(text)
        return None, text
    names = sum(key_names(spec), [])
    if not names:
        raise Fail(f"{text} takes no API key here; sign in with its own CLI")
    if not find_bin(text, spec):
        raise Fail(f"{text} is not installed, so it could not use the key yet")
    return text, names[0]


def known_name(name):
    """A key saved under a wrong name would never reach an agent."""
    check_key_name(name)
    users = key_users(name)
    if any(find_bin(x, spec_of(x)) for x in users):
        return
    meant = MEANT_FOR.get(name)
    if meant and find_bin(meant, spec_of(meant)):
        raise Fail(f"no installed agent reads {name}. If it is for {meant}, use key web {meant}")
    if users:
        raise Fail(f"{name} is read only by {', '.join(users)}, which is not installed")
    names = sorted({n for spec in registry().values() for n in sum(key_names(spec), [])})
    close = difflib.get_close_matches(name.upper(), names, 1, 0.5)
    raise Fail(f"no agent reads {name}. " + (f"Did you mean {close[0]}?" if close else f"Known: {', '.join(names)}"))


def tidy(name, text):
    """The key itself, from what people really paste: export lines, quotes, a Bearer prefix."""
    text = text.strip()
    line = re.fullmatch(r"(?:export\s+|set\s+)?([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]*)\s*=\s*(\S.*)", text)
    if line:
        if line[1] != name:
            raise BadKey("other", f"that is a line for {line[1]}, not {name}", other=line[1])
        text = line[2]
    text = re.sub(r"^Bearer\s+", "", text.strip().strip("\"'"), flags=re.I)
    masked = "*" in text or "..." in text  # copied from a list that hides most of the key
    if masked or not re.fullmatch(r"[!-~]{8,}", text) or text.startswith(("http://", "https://")):
        raise BadKey("shape", "that is not a complete key: it must be one line without spaces or hidden characters")
    return text


def accepted(name, value):
    """True or False from the vendor; None if it could not be asked."""
    if name not in CHECKS or os.environ.get("DOLJABI_NO_KEY_CHECK"):
        return None
    url, header, prefix = CHECKS[name]
    headers = {header: prefix + value, "anthropic-version": "2023-06-01", "User-Agent": "doljabi"}
    try:
        opener = urllib.request.build_opener(NoRedirect)
        with opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT):
            return True
    except urllib.error.HTTPError as e:
        with e:
            # Google and xAI answer 400. A 403 can be a valid key with limited rights.
            if e.code == 401 or (e.code == 400 and b"api key" in e.read(20_000).lower()):
                return False
    except (OSError, ValueError):
        pass
    return None


def save_key(name, text, agent=None):
    """Save a key unless it is wrong. True if its vendor confirmed it, None if that could not be checked."""
    known_name(name)
    value = tidy(name, text)
    ok = accepted(name, value)
    if ok is False:
        raise BadKey("rejected", f"the vendor rejected this key for {name}; nothing was saved")
    set_key(name, value)
    if agent and name not in spec_of(agent).get("use", [name]):
        choose(agent, None)  # a key entered for this very agent replaces its earlier choice of the login
    return ok


def report(name, tested):
    """What became of a saved key. A key that no agent will use must not look like a success."""
    now, not_now = getters(name)
    out = {"saved": name, "tested": bool(tested), "used_by": now}
    if not_now:
        out["not_used_by"] = {x: f"the user chose otherwise; key use {x} {name} changes that" for x in not_now}
    return out
