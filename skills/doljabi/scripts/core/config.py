"""User config merged over the built-in agents, and lookup of their CLIs."""

import contextlib
import fcntl
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from .agents import AGENTS
from .common import Fail

TRUSTED = ("codex", "claude")  # who gets the user's code when they name nobody
MAX_WORKERS = 3


def config_file():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "doljabi/config.json"


def config():
    path = config_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except ValueError as e:
        raise Fail(f"bad config {path}: {e}")
    if not isinstance(data, dict):
        raise Fail(f"bad config {path}: expected an object")
    return data


def set_option(key, value):
    """Change one entry of the user's config; None goes back to the default."""
    with key_lock():
        data = {k: v for k, v in config().items() if k != key}
        if value is not None:
            data[key] = value
        # The file itself may be a link into the user's dotfiles.
        replace_file(config_file().resolve(), json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def registry():
    """Built-in agents overlaid with the user's config."""
    out = {k: dict(v) for k, v in AGENTS.items()}
    for name, over in config().items():
        if name in ("workers", "reviewers", "max_workers", "watch"):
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
    for name, use in choices().items():
        if name in out:
            out[name]["use"] = use
    return out


def choice_file():
    return key_file().parent / "choices.json"


def choices():
    """Which key variables the user picked per agent; an empty list means the agent's own login."""
    try:
        data = json.loads(choice_file().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def choose(agent, names):
    """Remember the user's pick; None forgets it."""
    with key_lock():
        data = {k: v for k, v in choices().items() if k != agent}
        if names is not None:
            data[agent] = names
        replace_file(choice_file(), json.dumps(data, indent=1))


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
        # The editor extension brings its own copy: .vscode, .vscode-server, .cursor and so on.
        pattern = ".*/extensions/anthropic.claude-code-*/resources/native-binary/claude"
        hits = [h for h in map(str, Path.home().glob(pattern)) if os.access(h, os.X_OK)]
        if hits:
            return max(hits, key=lambda h: [int(n) for n in re.search(r"claude-code-([\d.]+)", h)[1].split(".")])
    return None


def key_file():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "doljabi/env"


def saved_keys():
    """NAME=value lines of the key file; the values never leave this process except into the agent that needs them."""
    try:
        lines = key_file().read_text().splitlines()
    except OSError:
        return {}
    out = {}
    for line in lines:
        name, eq, value = line.strip().partition("=")
        if eq and not name.startswith("#"):
            out[name.strip()] = value.strip().strip("\"'")
    return out


def secret(name):
    """A key saved for doljabi wins, so a forgotten variable in a shell profile cannot replace it."""
    return saved_keys().get(name) or os.environ.get(name, "")


def replace_file(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.")  # mkstemp creates it as 0600
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def write_keys(keys):
    replace_file(key_file(), "".join(f"{k}={v}\n" for k, v in sorted(keys.items())))


def check_key_name(name):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise Fail(f"{name} is not a valid environment variable name")


@contextlib.contextmanager
def key_lock():
    """Two forms may save at the same moment; neither may lose the other's key."""
    key_file().parent.mkdir(parents=True, exist_ok=True)
    with open(key_file().parent / ".env.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def set_key(name, value):
    check_key_name(name)
    if not value or not value.isprintable() or " " in value:
        raise Fail("the key must be one line without spaces")
    with key_lock():
        write_keys({**saved_keys(), name: value})


def unset_key(name):
    with key_lock():
        keys = saved_keys()
        if name not in keys:
            raise Fail(f"{name} is not in {key_file()}")
        del keys[name]
        write_keys(keys)


def key_names(spec):
    """(required, optional) variable names an agent reads its API key from."""
    required = [v[1:] for v in spec.get("env", {}).values() if v.startswith("$")]
    optional = dict.fromkeys([*spec.get("keys", []), *spec.get("use", [])])
    return required, [n for n in optional if n not in required]


def credentials(names):
    """Those of the variables that hold a key or token for an AI service, as far as their names tell."""
    known = {n for spec in registry().values() for n in spec.get("keys", [])}
    return sorted(n for n in names if n in known or re.search(r"_(API_KEY|AUTH_TOKEN|OAUTH_TOKEN)$", n))


def active_keys(spec):
    """Optional keys to pass on: the user's pick, else those saved for doljabi."""
    if "use" in spec:
        return [n for n in spec["use"] if secret(n)]
    saved = saved_keys()
    return [n for n in spec.get("keys", []) if n in saved]


def undecided(spec):
    """Exported keys this agent could use, if the user has not said whether it should."""
    if "use" in spec or key_names(spec)[0] or active_keys(spec):
        return []
    if spec.get("keys"):
        return [n for n in spec["keys"] if os.environ.get(n)]
    if spec.get("vendor"):
        return []
    return [n for n in credentials(os.environ) if os.environ[n] and n not in spec.get("env", {})]


def key_users(name):
    return [agent for agent, spec in registry().items() if name in sum(key_names(spec), [])]


def getters(name):
    """Installed agents that will get this key as things are now, and those that would if the user had not chosen."""
    now, not_now = [], []
    for agent in key_users(name):
        spec = spec_of(agent)
        if find_bin(agent, spec):
            (now if name in key_names(spec)[0] + active_keys(spec) else not_now).append(agent)
    return now, not_now


def missing_env(spec):
    return [n for n in key_names(spec)[0] + spec.get("use", []) if not secret(n)]


def need_agent(agent):
    spec = spec_of(agent)
    b = find_bin(agent, spec)
    if not b:
        hint = f"npm install -g {spec['npm']}" if spec.get("npm") else "install its official CLI"
        raise Fail(f'{agent} CLI ({spec["command"][0]}) not found; {hint}, or set "bin" for it in the config')
    if missing_env(spec):
        names = ", ".join(missing_env(spec))
        raise Fail(f"{agent} needs an API key: {names}. Run key web {agent} --wait, then try again")
    if undecided(spec):
        raise Fail(f"{agent}: {choice_hint(agent, spec)}")
    return spec, b


def choice_hint(agent, spec):
    return (
        f"ask the user once: its own login, or {' or '.join(undecided(spec))} from the environment (an API key can be "
        f"billed separately from a subscription)? Then run key use {agent} login, or key use {agent} NAME"
    )


def max_workers():
    n = config().get("max_workers", MAX_WORKERS)
    if not isinstance(n, int) or n < 1:
        raise Fail("max_workers in the config must be a positive integer")
    return n


def names_in(key):
    names = config().get(key, list(TRUSTED))
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise Fail(f"{key} in the config must be a list of agent names")
    return names


def workers():
    return names_in("workers")


def reviewers():
    return names_in("reviewers")


def codex_models():
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    try:
        return [m["slug"] for m in json.loads(path.read_text())["models"] if m.get("visibility") == "list"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
