"""Helpers shared by every module."""

import subprocess

# Nobody is there to answer a hook's complaint or to type a signing passphrase.
UNATTENDED = ("-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false")


class Fail(Exception):
    pass


def git(*args, cwd, check=True, env=None):
    # Without quotepath=off a Korean file name reaches the lead as a string of octal numbers.
    argv = ["git", "-c", "core.quotepath=off", *args]
    r = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, errors="replace")
    if check and r.returncode:
        raise Fail(f"git {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip() if check else r
