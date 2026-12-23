"""User config merged over the built-in agents, and lookup of their CLIs."""

import json
import os
import re
import shutil
from pathlib import Path

from .agents import AGENTS
from .common import Fail

REVIEWERS = ("codex", "claude")
MAX_WORKERS = 3


def config():
    path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "doljabi/config.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except ValueError as e:
        raise Fail(f"bad config {path}: {e}")
    if not isinstance(data, dict):
        raise Fail(f"bad config {path}: expected an object")
    return data


def registry():
    """Built-in agents overlaid with the user's config."""
    out = {k: dict(v) for k, v in AGENTS.items()}
    for name, over in config().items():
        if name in ("reviewers", "max_workers"):
            continue
        if not isinstance(over, dict):
            raise Fail(f"config entry {name} must be an object")
        a = {**out.get(name, {}), **over}
        a["env"] = {**out.get(name, {}).get("env", {}), **over.get("env", {})}
        if (
            a.get("type") not in ("codex", "claude", "acp", "exec")
            or not isinstance(a.get("command"), list)
            or not a["command"]
        ):
            raise Fail(f"config entry {name} needs type (codex, claude, acp or exec) and a command list")
        out[name] = a
    return out


def spec_of(agent):
    reg = registry()
    if agent not in reg:
        raise Fail(f"unknown agent {agent}. Known: {', '.join(reg)}")
    return reg[agent]


def find_bin(agent, spec):
    explicit = os.environ.get(f"DOLJABI_{agent.upper().replace('-', '_')}_BIN") or spec.get("bin")
    if explicit:
        return shutil.which(os.path.expanduser(explicit))
    name = os.path.expanduser(spec["command"][0])
    if os.sep in name:
        return shutil.which(name)
    # On WSL, Windows builds on /mnt cannot edit Linux paths, so skip them.
    for p in os.environ.get("PATH", "").split(os.pathsep):
        if p and not p.startswith("/mnt/"):
            found = shutil.which(name, path=p)
            if found:
                return found
    if name == "claude":
        pattern = ".vscode-server/extensions/anthropic.claude-code-*/resources/native-binary/claude"
        hits = [h for h in map(str, Path.home().glob(pattern)) if os.access(h, os.X_OK)]
        if hits:
            return max(hits, key=lambda h: [int(n) for n in re.search(r"claude-code-([\d.]+)", h)[1].split(".")])
    return None


def missing_env(spec):
    names = [v[1:] for v in spec.get("env", {}).values() if v.startswith("$")]
    return [n for n in names if not os.environ.get(n)]


def need_agent(agent):
    spec = spec_of(agent)
    b = find_bin(agent, spec)
    if not b:
        hint = f"npm install -g {spec['npm']}" if spec.get("npm") else "install its official CLI"
        raise Fail(f'{agent} CLI ({spec["command"][0]}) not found; {hint}, or set "bin" for it in the config')
    if missing_env(spec):
        raise Fail(f"{agent} needs these environment variables: {', '.join(missing_env(spec))}")
    return spec, b


def max_workers():
    n = config().get("max_workers", MAX_WORKERS)
    if not isinstance(n, int) or n < 1:
        raise Fail("max_workers in the config must be a positive integer")
    return n


def reviewers():
    return config().get("reviewers", list(REVIEWERS))


def codex_models():
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    try:
        return [m["slug"] for m in json.loads(path.read_text())["models"] if m.get("visibility") == "list"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
