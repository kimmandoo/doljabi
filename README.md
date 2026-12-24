<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
  <img src="assets/wordmark-light.svg" alt="doljabi" width="380">
</picture>

**Let your coding agent hire other coding agents, and check their work.**

[![License](https://img.shields.io/badge/license-Apache--2.0-1B2440)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-1B2440)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-F0533F)

**English** · [한국어](README.ko.md)

</div>

---

doljabi is a plugin for [Antigravity CLI](https://antigravity.google) (`agy`) and other agents that support skills. Your agent becomes the lead: it hands tasks to Codex, Claude Code, Kimi, GLM, DeepSeek and others, runs your checks on the result, has a different vendor's agent review it, and merges only what passes. The merge is a local commit; nothing is pushed.

> **돌잡이** (*doljabi*) is the Korean first-birthday custom where a baby picks one object from a table. Here, your agent picks who does the job.

## Features

- **26 agents built in.** Any other agent that speaks the [Agent Client Protocol](https://agentclientprotocol.com) takes one line of config.
- **Isolated by default.** Every task gets its own git worktree and branch.
- **Evidence over claims.** Your check command decides whether the work passed, not the worker's report.
- **Cross-vendor review.** Approval is tied to the exact commit. Any later change needs a new review.
- **Nothing to install but the plugin.** Standard-library Python, no daemon.

## Quick start

You need Linux or WSL, Python 3.9+, git, and at least one supported agent that is signed in. [bubblewrap](https://github.com/containers/bubblewrap) is optional and recommended.

```bash
agy plugin install https://github.com/kimmandoo/doljabi
```

Then ask your agent:

> Use doljabi. Have Kimi fix the failing parser test, then have Codex review it.

Manifests for Claude Code, Codex and Kimi Code are included. For other agents, link `skills/doljabi` into their skills folder.

## How it works

```mermaid
flowchart LR
    L([Lead agent]) -->|start| W[Worker<br/>own worktree]
    W --> V{Your checks}
    V -->|fail| L
    V -->|pass| R{Review by<br/>another vendor}
    R -->|needs fix| L
    R -->|pass| M([Merge])
    L -->|send| W
```

The lead drives everything through one script, which prints JSON:

| Command | What it does |
|---|---|
| `doctor` / `probe AGENT` | Show which agents are ready / list an agent's models |
| `start SPEC --agent A --title T --verify CMD` | Start a worker in a new worktree; `--fixes N` lets it retry a failed check by itself |
| `start SPEC --agent A --title T --read-only` | Ask a question without changing code |
| `wait` | Sleep until a task ends, then return its result; `--wait` on `start`, `send` and `review` does both in one call |
| `watch` | Live view for you, in a second terminal |
| `show ID` / `diff ID` / `status` | Inspect results |
| `review ID` | Get a verdict from another vendor's agent |
| `send ID [MESSAGE] [--findings 1,3]` | Continue the worker's session with feedback, review findings or the failed check |
| `merge ID` / `clean ID` / `stop ID` | Merge and tidy up, discard, or cancel |

To see the workers live, open a second terminal in the same repository and run `python3 <skill folder>/scripts/doljabi.py watch`. Your lead agent can give you the exact command. Closing the view does not stop the workers. Colors follow your terminal theme (`NO_COLOR` turns them off); add `--ascii` if some symbols look broken.

## Supported agents

| Agent | Connection | Needs |
|---|---|---|
| `codex` `claude` | Native | CLI login |
| `glm` | Claude Code with the [Z.ai API](https://docs.z.ai/devpack/tool/claude) | `ZAI_API_KEY` ([setup](#api-keys)) |
| `deepseek` | Claude Code with the [DeepSeek API](https://api-docs.deepseek.com/quick_start/agent_integrations/claude_code) | `DEEPSEEK_API_KEY` ([setup](#api-keys)) |
| `kimi` `qwen` `dsh` `minimax` `grok` `gemini` `agy` `vibe` | ACP | CLI login |
| `opencode` `cursor` `copilot` `cline` `kilo` `goose` `droid` `auggie` `qoder` `codebuddy` `kiro` `junie` `omp` | ACP | CLI login |
| `zcode` | Command | CLI setup |

<details>
<summary><b>What has been tested</b> (2026-12-23)</summary>

- **Completed real tasks:** `codex`, `claude`, `agy`, `opencode` (with DeepSeek V4.1 Flash)
- **Connection only:** `kimi`, `qwen`, `dsh`, `grok`, `gemini`, `copilot`, `omp`, `glm`, `deepseek`
- **Configured from documentation, never run:** the rest

Reports for the last two groups are very welcome.

</details>

## Configuration

Optional, in `~/.config/doljabi/config.json`:

```json
{
  "max_workers": 5,
  "reviewers": ["codex", "kimi"],
  "codex": { "model": "gpt-5.6-luna" },
  "my-acp-agent": { "type": "acp", "command": ["my-agent", "acp"], "vendor": "me" },
  "my-cli": { "type": "exec", "command": ["my-cli", "--prompt", "{prompt}"], "model_flag": "--model" }
}
```

| Key | Meaning | Default |
|---|---|---|
| `max_workers` | Agents running at once in one repository | `3` |
| `reviewers` | Who may review when none is named, so code never goes to an unexpected vendor | `codex`, `claude` |
| `<agent>.model` | Default model | the CLI's own |
| `<agent>.bin` | Path to the CLI | found on `PATH` |
| `<agent>.env` | Extra variables; `"$NAME"` copies one from your environment | none |

On WSL, Windows builds under `/mnt/` are skipped because they cannot edit Linux files reliably.

## API keys

`glm` and `deepseek` need an API key. Other agents can use one instead of a login. You don't need a clone of this repo: set a key from inside your agent session.

> Use doljabi to set my ZAI_API_KEY.

The agent runs `key web`, which opens a form in your browser. Paste the key and save; the agent notices and carries on. The key never enters the chat. If no browser opens, use the one-time `http://127.0.0.1:...` link the agent shows you. The form accepts one save and closes after 10 minutes. The commands behind it are:

```bash
doljabi.py key web glm            # form in your browser; the key stays out of the chat
doljabi.py key wait glm           # returns once the key is saved
doljabi.py key set ZAI_API_KEY    # hidden prompt in a terminal
doljabi.py key list     # which keys are set, and which agents use them
doljabi.py key unset ZAI_API_KEY
```

Keys are stored in `~/.config/doljabi/env` (mode `0600`). You can name the agent instead of the variable (`key web glm`), and a variable that no agent reads is refused. Before saving, doljabi tests the key with its provider where it can (Z.ai, DeepSeek, Anthropic, OpenAI, Google, xAI, Mistral) and does not save one that is rejected. A saved key wins over an environment variable of the same name. A saved key is passed only to the agents that read it, and with bubblewrap installed no agent can open the file. `key list` never prints values. You can also `export ZAI_API_KEY=...`.

If you have exported a key that an agent could use instead of its login, doljabi asks you once which to use, because an API key can be billed separately from a subscription. Change it any time with `key use claude login` or `key use claude ANTHROPIC_API_KEY`. Keys meant for other agents are never passed on.

| Variable | Used by |
|---|---|
| `ZAI_API_KEY` | `glm` (required), `zcode` |
| `DEEPSEEK_API_KEY` | `deepseek` (required), `dsh` |
| `CODEX_API_KEY` / `ANTHROPIC_API_KEY` | `codex` / `claude` |
| `GEMINI_API_KEY` `XAI_API_KEY` `MISTRAL_API_KEY` `KIMI_API_KEY` `DASHSCOPE_API_KEY` `MCODE_PROVIDER_API_KEY` | `gemini` `grok` `vibe` `kimi` `qwen` `minimax` |
| `CURSOR_API_KEY` `COPILOT_GITHUB_TOKEN` `FACTORY_API_KEY` `JUNIE_API_KEY` | `cursor` `copilot` `droid` `junie` |

The optional variables come from each CLI's documentation and have not all been run; a CLI that wants its key another way still needs its own login.

## Security

Read this before you point doljabi at private code.

- **Your code leaves your machine.** Each task goes to that agent's vendor and uses your account's quota.
- **Check commands are not sandboxed.** `--verify` runs with your permissions.
- **Shell access varies.** Codex uses its own sandbox. `claude`, `glm` and `deepseek` get no shell. Other agents are refused when they ask, but some, such as OpenCode, run commands without asking.
- **bubblewrap has limits.** It keeps ACP and command agents from writing to your checkout and git data. It does not protect the rest of your home folder or the network. For every agent it hides doljabi's saved keys; without it, agents that can read your files can read those too.
- **Workers inherit your environment variables,** except API keys (`*_API_KEY`, `*_AUTH_TOKEN` and the ones listed above) that you did not choose for them. Other secrets, such as cloud credentials, are passed on. Stored logins are never read, and `glm` and `deepseek` never see your Anthropic login.

Task records and worktrees live in `~/.local/state/doljabi/`.

## Terms of service

Use your own accounts for your own work. We read these on 2026-12-23; this is not legal advice.

- [Antigravity](https://antigravity.google/terms) allows plugins and calling an unmodified `agy` from other tools. It forbids using its OAuth tokens elsewhere, bypassing the runtime, acting as a raw model proxy, and sharing accounts.
- [Claude Code](https://code.claude.com/docs/en/legal-and-compliance) forbids routing requests through a subscription on behalf of other users.
- [Codex](https://learn.chatgpt.com/docs/non-interactive-mode) recommends API keys for automation.
- [GLM Coding Plan](https://docs.z.ai/devpack/usage-policy) works only in [listed tools](https://docs.z.ai/devpack/tool/others). That is why `glm` runs through Claude Code.

We have not reviewed the terms of the other services.

## Performance

There is no limit on how long a worker may take. It is stopped only after 30 minutes without any output (`--timeout` changes that). The lead waits in one call, without checking in between.

Everything the lead reads is paid for again on every later turn, so doljabi keeps that small: one call starts a worker and returns its result, failed checks go back to the worker without the lead, long reports and diffs are cut and saved to a file, and no result is sent twice.

Measured on WSL2 with Python 3.12: about 60 ms to start a worker, about 105 ms from start to result for a task that ends instantly, and no polling while waiting. Real tasks took 10 to 70 seconds, so the model sets the pace.

## Contributing

Bug reports, agent test results and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Acknowledgements

The design borrows ideas, not code, from [Orca's orchestration](https://github.com/stablyai/orca/blob/main/docs/site/content/docs/cli/orchestration.mdx) and Cursor's [work on scaling agents](https://cursor.com/blog/scaling-agents).

## License

[Apache-2.0](LICENSE)
