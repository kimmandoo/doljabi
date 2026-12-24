"""Built-in agents. Users add or override entries in ~/.config/doljabi/config.json.

type     codex | claude: native adapters. acp: Agent Client Protocol over stdio.
         exec: one prompt in ({prompt} argument, else stdin), plain text out.
command  argv; command[0] is looked up on PATH.
vendor   who made the model; None when the CLI can route to many vendors.
env      extra variables; "$NAME" copies NAME from the user's environment or key file.
keys     optional API key variables: saved ones are passed on, exported ones only if the user picks them.
login_env  variables that carry the CLI's own login, so they stay.
status   arguments that make the CLI say whether someone is signed in; sign_in: those that start its own sign-in.
"""

# A well-known variable that people name when they mean another agent's key.
MEANT_FOR = {"OPENAI_API_KEY": "codex"}
# Where a person creates each key; shown as a link on the key form.
KEY_PAGES = {
    "ZAI_API_KEY": "https://z.ai/manage-apikey/apikey-list",
    "DEEPSEEK_API_KEY": "https://platform.deepseek.com/api_keys",
    "ANTHROPIC_API_KEY": "https://platform.claude.com/settings/keys",
    "CODEX_API_KEY": "https://platform.openai.com/api-keys",
    "GEMINI_API_KEY": "https://aistudio.google.com/apikey",
    "XAI_API_KEY": "https://console.x.ai",
    "MISTRAL_API_KEY": "https://console.mistral.ai/api-keys",
}


def acp(vendor, *command, npm=None, auth=(), keys=()):
    return {
        "type": "acp",
        "vendor": vendor,
        "command": list(command),
        "npm": npm,
        "auth": list(auth),
        "keys": list(keys),
    }


def claude_compatible(vendor, url, key, model):
    """Claude Code pointed at another vendor's documented Anthropic-compatible API."""
    return {
        "type": "claude",
        "vendor": vendor,
        "command": ["claude"],
        "model": model,
        "private_home": True,
        "env": {
            "ANTHROPIC_BASE_URL": url,
            "ANTHROPIC_AUTH_TOKEN": key,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            # The default of 10 hides a bad key behind minutes of retries.
            "CLAUDE_CODE_MAX_RETRIES": "5",
        },
    }


AGENTS = {
    "codex": {
        "type": "codex",
        "vendor": "openai",
        "command": ["codex"],
        "npm": "@openai/codex",
        "keys": ["CODEX_API_KEY"],
        "status": ["login", "status"],
        "sign_in": ["login"],
    },
    "claude": {
        "type": "claude",
        "vendor": "anthropic",
        "command": ["claude"],
        "npm": "@anthropic-ai/claude-code",
        "keys": ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"],
        "login_env": ["CLAUDE_CODE_OAUTH_TOKEN"],
        "status": ["auth", "status"],
        "sign_in": ["auth", "login"],
    },
    # Models from vendors that document Claude Code as a supported client.
    "glm": claude_compatible("zai", "https://api.z.ai/api/anthropic", "$ZAI_API_KEY", "glm-5.4[1m]"),
    "deepseek": claude_compatible(
        "deepseek", "https://api.deepseek.com/anthropic", "$DEEPSEEK_API_KEY", "deepseek-flash[1m]"
    ),
    # Vendors' own CLIs.
    "kimi": acp("moonshot", "kimi", "acp", npm="@moonshot-ai/kimi-code", keys=("KIMI_API_KEY", "KIMI_MODEL_API_KEY")),
    "qwen": acp(
        "alibaba",
        "qwen",
        "--acp",
        npm="@qwen-code/qwen-code",
        keys=("DASHSCOPE_API_KEY", "BAILIAN_CODING_PLAN_API_KEY", "OPENAI_API_KEY"),
    ),
    "dsh": acp("deepseek", "dsh", "acp", npm="@deepseek-ai/dsh", keys=("DEEPSEEK_API_KEY",)),
    "minimax": acp("minimax", "code-acp", "acp", npm="@minimax-ai/code-acp", keys=("MCODE_PROVIDER_API_KEY",)),
    "grok": acp(
        "xai",
        "grok",
        "agent",
        "stdio",
        npm="@xai-official/grok",
        auth=("cached_token", "xai.api_key"),
        keys=("XAI_API_KEY",),
    ),
    "gemini": acp("google", "gemini", "--acp", npm="@google/gemini-cli", keys=("GEMINI_API_KEY", "GOOGLE_API_KEY")),
    "agy": acp("google", "agy", "acp"),
    "vibe": acp("mistral", "vibe-acp", keys=("MISTRAL_API_KEY",)),
    "zcode": {
        "type": "exec",
        "vendor": "zai",
        "command": ["zcode", "--prompt", "{prompt}", "--no-color"],
        "read_args": ["--mode", "plan"],
        "write_args": ["--mode", "edit"],
        "keys": ["ZAI_API_KEY"],
    },
    # CLIs that can route to many vendors.
    "opencode": acp(None, "opencode", "acp", npm="opencode-ai"),
    "cursor": acp(None, "cursor-agent", "acp", auth=("cursor_login",), keys=("CURSOR_API_KEY",)),
    "copilot": acp(None, "copilot", "--acp", npm="@github/copilot", keys=("COPILOT_GITHUB_TOKEN",)),
    "cline": acp(None, "cline", "--acp", npm="cline"),
    "kilo": acp(None, "kilo", "acp", npm="@kilocode/cli"),
    "goose": acp(None, "goose", "acp"),
    "droid": acp(None, "droid", "exec", "--output-format", "acp-daemon", npm="droid", keys=("FACTORY_API_KEY",)),
    "auggie": acp(None, "auggie", "--acp", npm="@augmentcode/auggie"),
    "qoder": acp(None, "qodercli", "--acp", npm="@qoder-ai/qodercli"),
    "codebuddy": acp(None, "codebuddy", "--acp", npm="@tencent-ai/codebuddy-code"),
    "kiro": acp(None, "kiro-cli", "acp"),
    "junie": acp(None, "junie", "--acp=true", keys=("JUNIE_API_KEY",)),
    "omp": acp(None, "omp", "acp"),
}
