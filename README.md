<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
  <img src="assets/wordmark-light.svg" alt="doljabi" width="360">
</picture>

**Let your coding agent hire other coding agents, and check their work.**

[![Tests](https://github.com/kimmandoo/doljabi/actions/workflows/test.yml/badge.svg)](https://github.com/kimmandoo/doljabi/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-1B2440)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-1B2440)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-F0533F)

[Install](#install) · [Usage](#usage) · [Agents](#supported-agents) · [API keys](#api-keys) · [Configuration](#configuration) · [Update](#update) · [Uninstall](#uninstall) · [Security](#security)

**English** · [한국어](README.ko.md)

</div>

---

doljabi is a plugin for Antigravity CLI, Claude Code, Codex and other coding agents. You say what you want done, and your agent hands the job to Codex, Claude Code, Kimi, GLM, DeepSeek or another agent. The result is merged only after your tests pass and an agent from a different vendor has approved it.

<p align="center">
  <img src="assets/watch.svg" width="820" alt="The live view. Kimi and Claude each work on a task, shown as a card with its steps and latest activity. A change by Codex was tested, approved by Claude and merged.">
</p>

## Features

- **One sentence from you, one call from your agent.** Work, tests, review, corrections and merge run by themselves. Your agent sleeps meanwhile and uses no tokens.
- **Tested, not trusted.** Your own test command decides whether the work is good, not the worker's report.
- **Reviewed by a different vendor.** What one model overlooks, another may catch. An approval counts only for the exact change that was reviewed.
- **Your checkout stays yours.** Every task gets its own git worktree and branch. Uncommitted changes are left alone, and nothing is ever pushed.
- **26 agents built in.** Any other that speaks the [Agent Client Protocol](https://agentclientprotocol.com) takes one line of configuration.
- **Nothing else to install.** Only the Python standard library, and no background service.

> *Doljabi* (돌잡이) is a Korean first-birthday tradition in which the baby picks one of several objects laid out on a table. Here, your agent picks who does the job.

## Install

**Requirements**

- Linux or WSL, with Python 3.9 or later and git
- Two [supported agents](#supported-agents) from different vendors that you are signed in to: one does the work, the other reviews it. Codex and Claude Code are used unless you say otherwise.
- Recommended: [bubblewrap](https://github.com/containers/bubblewrap) for stronger isolation (`sudo apt install bubblewrap`)

Install the plugin in the agent you talk to, then start a new session.

**Antigravity CLI**

```bash
agy plugin install https://github.com/kimmandoo/doljabi
```

**Claude Code**

```bash
claude plugin install doljabi --marketplace kimmandoo/doljabi
```

**Codex**

```bash
codex plugin marketplace add kimmandoo/doljabi
codex plugin add doljabi@doljabi
```

**Kimi Code** (inside a session)

```
/plugins install https://github.com/kimmandoo/doljabi
```

**Gemini CLI, OpenCode, GitHub Copilot CLI and others** (needs Node.js)

```bash
npx skills add kimmandoo/doljabi -g
```

## Usage

Tell your agent what you want, in your own words.

| You say | What happens |
|---|---|
| "Have doljabi fix the failing parser test." | An agent does the work, another vendor's agent reviews it, and it is merged. |
| "Have Kimi fix it, and Codex review it." | You decide who does what. |
| "Ask Codex for a second opinion on how we cache sessions." | You get an answer. No code is changed. |
| "Get my changes reviewed before I commit." | Another agent reviews your uncommitted changes, or your branch. |
| "Let the same worker add a test for that." | The worker goes on with all it already knows, even after the merge. |
| "Show me the result before you merge it." | The work waits for you after the review. |

You hear back when the work is merged, or when there is a decision only you can make.

### Models

You decide which model each agent uses. Before the first task of a conversation you are asked once whether to go on with the models you used last. To change one at any time, just say so:

> Use another model for Codex. Which ones are there?

### How it works

```mermaid
flowchart LR
    L([Your agent]) -->|one call| W[Worker<br/>in its own worktree]
    W --> V{Your tests}
    V -->|fail| W
    V -->|pass| R{Review by<br/>another vendor}
    R -->|needs fix| W
    R -->|approved| M([Local merge])
    M -->|result| L
```

Failed tests, review findings and merge conflicts go straight back to the worker, up to three times. After a correction, the reviewer checks its earlier findings and what has changed since, not the whole work again. If your branch has moved on in the meantime, the work is brought up to date and tested again before it is merged. A worker may take as long as it needs; only a step without any activity for 30 minutes is stopped.

### Watch it live

A window opens with the first task and shows what every worker is doing: how far it is from work to merge, and what it is doing right now. In tmux it opens as a pane next to you. One window shows all tasks of a repository, and it closes ten minutes after the last one has ended. You can close it earlier with `Ctrl+C`; the work goes on.

If you do not want it, tell your agent:

> Don't open the live view.

<details>
<summary><b>Command reference</b></summary>

<br>

Your agent runs these for you. They print JSON, and `--help` after a command lists all options.

| Command | What it does |
|---|---|
| `start [TASK] --verify CMD --wait` | Work, test, review and merge. `TASK` is text, a file or standard input. |
| `start [TASK] --read-only --wait` | Ask a question without changing code. |
| `send ID [TEXT] --wait` | Continue with the same worker, even after the merge. |
| `review --wait` | Review your own changes: the uncommitted ones, or else your branch. |
| `review ID`, `merge ID` | Review a task again, or finish one that stopped before the merge. |
| `wait` | Sleep until all running tasks have ended, then return their results. |
| `status`, `show ID`, `diff ID` | Look at tasks. |
| `stop ID`, `clean ID` | Cancel or discard tasks. |
| `watch` | Live view in this terminal; `--open` shows it in a new window. `--off` stops it from opening by itself, `--on` allows it again. |
| `model`, `model use AGENT NAME` | Show which models the next task uses, or change one. |
| `doctor`, `probe AGENT` | Show which agents are ready, or which models an agent offers. |
| `key web\|set\|use\|list\|unset` | Manage API keys. |

Common options of `start`: `--agent`, `--reviewer`, `--model`, `--no-merge` (stop before the merge), `--no-watch` (open no live view this time), `--fixes N` (how often the worker is sent back, default 3) and `--timeout SECONDS` (when a step without any activity counts as stuck, default 1800).

</details>

## Supported agents

| | Agent | Product | Sign-in |
|:-:|---|---|---|
| ● | `codex` | OpenAI Codex | Login or `CODEX_API_KEY` |
| ● | `claude` | Claude Code | Login or `ANTHROPIC_API_KEY` |
| ● | `agy` | Antigravity CLI | Login |
| ● | `opencode` | OpenCode | Login |
| ◐ | `glm` | GLM, [through Claude Code](https://docs.z.ai/devpack/tool/claude) | `ZAI_API_KEY` |
| ◐ | `deepseek` | DeepSeek, [through Claude Code](https://api-docs.deepseek.com/quick_start/agent_integrations/claude_code) | `DEEPSEEK_API_KEY` |
| ◐ | `kimi` | Kimi Code | Login or `KIMI_API_KEY` |
| ◐ | `qwen` | Qwen Code | Login or `DASHSCOPE_API_KEY` |
| ◐ | `dsh` | DeepSeek Harness | Login or `DEEPSEEK_API_KEY` |
| ◐ | `grok` | Grok | Login or `XAI_API_KEY` |
| ◐ | `gemini` | Gemini CLI | Login or `GEMINI_API_KEY` |
| ◐ | `copilot` | GitHub Copilot CLI | Login or `COPILOT_GITHUB_TOKEN` |
| ◐ | `omp` | Oh My Pi | Login |

<details>
<summary><b>13 more agents</b></summary>

<br>

| | Agent | Product | Sign-in |
|:-:|---|---|---|
| ○ | `minimax` | MiniMax Code | Login or `MCODE_PROVIDER_API_KEY` |
| ○ | `vibe` | Mistral Vibe | Login or `MISTRAL_API_KEY` |
| ○ | `zcode` | ZCode | Login or `ZAI_API_KEY` |
| ○ | `cursor` | Cursor CLI | Login or `CURSOR_API_KEY` |
| ○ | `droid` | Factory Droid | Login or `FACTORY_API_KEY` |
| ○ | `junie` | JetBrains Junie | Login or `JUNIE_API_KEY` |
| ○ | `cline` | Cline CLI | Login |
| ○ | `kilo` | Kilo Code | Login |
| ○ | `goose` | Goose | Login |
| ○ | `auggie` | Augment Code | Login |
| ○ | `qoder` | Qoder CLI | Login |
| ○ | `codebuddy` | CodeBuddy | Login |
| ○ | `kiro` | Kiro CLI | Login |

</details>

● has completed real tasks · ◐ connects, not yet used for a full task · ○ set up from the vendor's documentation, not yet run

Is your agent missing? [Add it in the configuration](#configuration).

## API keys

Most agents use the login of their own CLI. `glm` and `deepseek` need an API key, and others can use one instead of a login. Ask your agent:

> Set up my GLM key with doljabi.

A form opens in your browser. Paste the key and save it, and your agent carries on. The key never appears in the chat, and one that its provider rejects is not saved.

To manage keys in a terminal, use the script in the skill's `scripts` folder:

```bash
doljabi.py key set glm             # save a key; the input is hidden
doljabi.py key list                # show which keys are set, never their values
doljabi.py key use claude login    # let an agent use its login, or name a variable instead
doljabi.py key unset glm           # delete a key
```

Keys are stored in `~/.config/doljabi/env`, readable only by you, and each agent receives only its own. If you have exported a key that an agent could use instead of its login, you are asked once which one to use, because an API key can be billed separately from a subscription.

## Configuration

Everything works without configuration. To change the defaults, create `~/.config/doljabi/config.json`:

```json
{
  "workers": ["kimi", "codex"],
  "reviewers": ["codex", "claude"],
  "max_workers": 5,
  "codex": { "bin": "~/tools/codex" },
  "my-acp-agent": { "type": "acp", "command": ["my-agent", "acp"], "vendor": "me" },
  "my-cli": { "type": "exec", "command": ["my-cli", "--prompt", "{prompt}"], "model_flag": "--model" }
}
```

| Key | Meaning | Default |
|---|---|---|
| `workers` | Who may do the work when you name nobody, in order of preference. Agents of your own agent's vendor come last | `codex`, `claude` |
| `reviewers` | Who may review when you name nobody. Never an agent of the author's vendor. `[]` turns reviews off | `codex`, `claude` |
| `max_workers` | Tasks that run at once in one repository; the others wait in line | `3` |
| `watch` | Whether the live view opens by itself with a task | `true` |
| `<agent>.model` | Always use this model, and never ask about it | The one you used last |
| `<agent>.bin` | Path to the CLI | Found on `PATH` |
| `<agent>.env` | Extra variables; `"$NAME"` copies one from your environment | None |

## Update

Your settings and keys are kept.

| Installed in | Command |
|---|---|
| Antigravity CLI | `agy plugin install https://github.com/kimmandoo/doljabi` |
| Claude Code | `claude plugin marketplace update doljabi && claude plugin update doljabi@doljabi` |
| Codex | `codex plugin marketplace upgrade doljabi` |
| Kimi Code | `/plugins install https://github.com/kimmandoo/doljabi` |
| Others | `npx skills add kimmandoo/doljabi -g` |

Start a new session afterwards.

## Uninstall

| Installed in | Command |
|---|---|
| Antigravity CLI | `agy plugin uninstall doljabi` |
| Claude Code | `claude plugin uninstall doljabi@doljabi` |
| Codex | `codex plugin remove doljabi@doljabi` |
| Kimi Code | `/plugins remove doljabi` |
| Others | `npx skills remove doljabi -g` |

This keeps your data. To delete your settings, saved keys and task records as well, along with **any work that has not been merged**:

```bash
rm -rf ~/.config/doljabi ~/.local/state/doljabi
```

If tasks were left unfinished, clean up in their repository too:

```bash
git worktree prune
git branch --list 'doljabi/*' | xargs -r git branch -D
```

## Troubleshooting

| Problem | Solution |
|---|---|
| An agent is not found | Install its CLI so that it is on your `PATH`, or set `bin` in the [configuration](#configuration). On WSL, Windows programs under `/mnt/` are skipped because they cannot edit Linux files reliably. |
| An agent is signed out | Sign in with its own CLI, for example `codex login` or `claude auth login`. |
| Gemini CLI ignores your API key | It prefers a Google login. Switch with `/auth` inside Gemini CLI. |
| The form for an API key does not open | Open the `http://127.0.0.1:...` link that your agent shows. It is valid for an hour. |
| Your computer restarted during a task | Tell your agent to continue the task. It goes on where it stopped. |
| A test stays silent for more than 30 minutes | Ask your agent to raise `--timeout`. A silent command that is still computing already gets two hours. |
| Symbols look broken in the live view | Run `watch --ascii` in a terminal. Set `NO_COLOR=1` to turn the colors off. |

## Security

- **Your code goes to the vendors you use.** Every task is sent to that agent's provider and counts against your account there. If you name nobody, only the agents in `workers` and `reviewers` are used.
- **Test commands run with your permissions,** without a sandbox.
- **Shell access differs between agents.** Codex uses its own sandbox. `claude`, `glm` and `deepseek` get no shell. Other agents are refused when they ask for one, but some, such as OpenCode, run commands without asking.
- **bubblewrap adds a barrier, not a full sandbox.** Codex and Claude Code limit where they write by themselves. bubblewrap keeps all other agents from writing to your checkout and git data, and hides your saved keys from every agent. It does not restrict the rest of your home folder or the network.
- **Agents inherit your environment variables,** except API keys that are not meant for them. Other secrets, such as cloud credentials, are passed on. Stored logins are never read.

### Terms of service

Use your own accounts for your own work, and check the terms of every service you connect. As of December 2026:

- [Antigravity](https://antigravity.google/terms) allows plugins and calls to an unmodified `agy`. It forbids using its login elsewhere, raw model proxies and shared accounts.
- [Claude Code](https://code.claude.com/docs/en/legal-and-compliance) forbids routing requests through a subscription on behalf of other users.
- [Codex](https://learn.chatgpt.com/docs/non-interactive-mode) recommends API keys for automation.
- The [GLM Coding Plan](https://docs.z.ai/devpack/usage-policy) works only in [listed tools](https://docs.z.ai/devpack/tool/others), which is why `glm` runs through Claude Code.

## Contributing

Bug reports, results with other agents and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains the layout, the tests and how to add an agent.

Inspired by [Orca's orchestration](https://github.com/stablyai/orca/blob/main/docs/site/content/docs/cli/orchestration.mdx) and Cursor's [work on scaling agents](https://cursor.com/blog/scaling-agents).

## License

[Apache-2.0](LICENSE)
