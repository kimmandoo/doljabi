# Contributing

## Layout

```
assets/                     Logo and wordmarks
plugin.json, .*-plugin/     One manifest per host agent; keep their versions equal
skills/doljabi/
  SKILL.md                  Instructions the lead agent follows
  scripts/doljabi.py        Entry point
  scripts/core/
    agents.py               Built-in agents: start here to add one
    config.py               User config and CLI lookup
    models.py               Remembers the user's choice of models
    adapters.py             Task to command line, output to result
    acp.py                  Agent Client Protocol client
    supervisor.py           Takes a task from work to merge without the lead
    repo.py                 Worktrees, commits and the merge
    commands.py, cli.py     Subcommands and argument parsing
    watch.py                Live terminal view
    keyserver.py            Local form for API keys
    keycheck.py             Catches wrong API keys and variables before saving
    store.py                Task records and locks
    prompts.py, common.py   Agent instructions, shared helpers
tests/
  test_doljabi.py           End-to-end tests of the real CLI
  fakes/                    Stand-in agents, so tests need no account
```

## Add an agent

1. Check that the vendor's terms allow running its CLI from another tool.
2. Add a line to `core/agents.py`. If it speaks ACP, the launch command is usually all you need.
3. Run `doljabi.py probe NAME`, then a small real task in a scratch repository.
4. Update the agent tables in `README.md` and `README.ko.md`, and say in the pull request what you ran.

## What to keep in mind

- The lead pays for everything it reads on every later turn. Print little, and wake it only if there is something to decide; the field `next` then says what to do.
- The user should have nothing to do. Ask only what a machine cannot know.
- A task that is interrupted at any point must be able to go on with `send ID`.

## Before you open a pull request

```bash
python3 -m unittest discover tests
uvx ruff check . && uvx ruff format --check .
```

Use only the Python standard library, and support Python 3.9. Never add code that reads an agent's stored login.
