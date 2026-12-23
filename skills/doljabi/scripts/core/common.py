"""Helpers shared by every module."""

import subprocess

GIT_NO_HOOKS = ("-c", "core.hooksPath=/dev/null")


class Fail(Exception):
    pass


def git(*args, cwd, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, errors="replace")
    if check and r.returncode:
        raise Fail(f"git {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip() if check else r
