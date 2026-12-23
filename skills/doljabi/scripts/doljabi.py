#!/usr/bin/env python3
"""doljabi: run other coding agents as supervised workers in git worktrees.

Every command prints one JSON object. Agents are run as unmodified CLIs, each
with its own login; this program never reads their stored credentials.
"""

from core.cli import main

if __name__ == "__main__":
    main()
