"""Which model an agent uses. The user picks it; doljabi remembers the picks and asks once per conversation."""

import json
import os
import re
import time
from pathlib import Path

from .common import Fail
from .config import codex_models, config, key_file, key_lock, replace_file, spec_of

RECENT = 5  # models remembered per agent
SESSIONS = 20  # conversations remembered per agent; several may be open at once
SHOWN = 8  # choices offered per agent
STALE = 7 * 86_400  # seconds until an agent is asked again which models it offers
SESSION_IDS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
ALIASES = ["opus", "sonnet", "haiku", "fable"]  # Claude Code cannot list models, but resolves these to the latest ones


def conversation():
    """What tells this conversation of the lead from another. Hosts that do not say are asked once a day."""
    return next((os.environ[k] for k in SESSION_IDS if os.environ.get(k)), None) or time.strftime("%F")


def model_file():
    return key_file().parent / "models.json"


def records():
    """Per agent: used, the models it ran with, the latest first (None is its own default); sessions, the conversations
    in which the user confirmed that; listed and listed_at, what it said it offers, and when."""
    try:
        data = json.loads(model_file().read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def record(agent):
    return records().get(agent) or {}


def update(agent, change):
    with key_lock():
        data = records()
        r = data.setdefault(agent, {})
        r.update(change(r))
        replace_file(model_file(), json.dumps(data, indent=1))


def remember(agent, model):
    """The user wants this model, in this conversation and until they pick another."""
    here = conversation()
    update(
        agent,
        lambda r: {
            "used": [model, *(m for m in r.get("used") or [] if m != model)][:RECENT],
            "sessions": [here, *(x for x in r.get("sessions") or [] if x != here)][:SESSIONS],
        },
    )


def forget(agent, model):
    """The agent refused this model, so the user has to pick again."""
    update(agent, lambda r: {"used": [m for m in r.get("used") or [] if m != model], "sessions": []})


def note_offer(agent, models):
    update(agent, lambda _: {"listed": models, "listed_at": time.time()})


def fixed(agent):
    """The model that the user has set for good in their config."""
    return (config().get(agent) or {}).get("model")


def used(agent):
    return record(agent).get("used") or []


def model_for(agent):
    """The model to run the agent with; None leaves it to the agent's own CLI."""
    return fixed(agent) or next(iter(used(agent)), None) or spec_of(agent).get("model")


def selectable(agent):
    spec = spec_of(agent)
    return not fixed(agent) and (spec["type"] != "exec" or bool(spec.get("model_flag")))


def check(agent, model):
    """Whether the user can pick this model here."""
    if fixed(agent):
        raise Fail(f"the config sets the model of {agent}; change it there")
    if model and not selectable(agent):
        raise Fail(f"{agent} has no model_flag in its config; set the model in its own CLI")


def offer(agent):
    """The models that an agent is known to offer; empty if nobody can tell."""
    spec = spec_of(agent)
    if spec["type"] == "codex":
        return codex_models()
    if spec["type"] == "claude":
        return [] if spec.get("private_home") else ALIASES
    return record(agent).get("listed") or []


def unknown_offer(agent):
    """Whether the agent has to be asked what it offers before the user can be."""
    return spec_of(agent)["type"] == "acp" and time.time() - record(agent).get("listed_at", 0) > STALE


def own_default(agent):
    """What the agent runs if nobody names a model, as far as that can be told."""
    spec = spec_of(agent)
    if spec["type"] == "codex":
        path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
        try:
            top = re.split(r"(?m)^\s*\[", path.read_text())[0]
        except OSError:
            return None
        found = re.search(r"""(?m)^\s*model\s*=\s*["']([^"']+)["']""", top)
        return found and found[1]
    return spec.get("model")


def label(agent, model):
    return model or f"default ({own_default(agent) or 'as set in its CLI'})"


def refused(agent, model):
    """Whether the agent does not list this model. Claude Code takes more names than its aliases."""
    name = model or own_default(agent)
    return bool(name and spec_of(agent)["type"] != "claude" and offer(agent) and name not in offer(agent))


def choices(agent):
    """What the user can pick from, the last one used first. None is the agent's own default."""
    names = dict.fromkeys([*used(agent), None, *offer(agent)])
    twice = own_default(agent) if None in names else None  # the default under its own name is no other choice
    return [m for m in names if not refused(agent, m) and (m is None or m != twice or m in used(agent))]


def unconfirmed(agents):
    """Those with something to choose whose model the user has not confirmed in this conversation."""
    here = conversation()
    return [
        a
        for a in dict.fromkeys(agents)
        if selectable(a) and here not in (record(a).get("sessions") or []) and choices(a) != [None]
    ]


def listing(agent):
    """The choices in words."""
    found, last = choices(agent), used(agent)[:1]
    names = [label(agent, m) + (" (last used)" if [m] == last else "") for m in found[:SHOWN]]
    more = f", and {len(found) - SHOWN} more: probe {agent} TEXT" if len(found) > SHOWN else ""
    now = next(iter(used(agent)), None)
    note = f" (not offered to this login: {now or own_default(agent)})" if refused(agent, now) else ""
    return f"{agent}: {', '.join(names)}{more}{note}"


def question(agents):
    """What to ask the user before the first task, or None."""
    ask = unconfirmed(agents)
    if not ask:
        return None
    offers, names = "; ".join(map(listing, ask)), " ".join(f"{a} NAME" for a in ask)
    if all(used(a) and not refused(a, used(a)[0]) for a in ask):
        last = ", ".join(f"{a} with {label(a, used(a)[0])}" for a in ask)
        return (
            f"ask the user one question: go on as last time, {last}? If yes, run model keep {' '.join(ask)}. "
            f"If they want to change, offer these, then run model use {names}. {offers}"
        )
    return f"ask the user once which model to use, then run model use {names}. The choices: {offers}"
