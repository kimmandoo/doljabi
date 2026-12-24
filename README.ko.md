<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
  <img src="assets/wordmark-light.svg" alt="doljabi" width="380">
</picture>

**내 코딩 에이전트가 다른 코딩 에이전트에게 일을 맡기고, 결과까지 검사합니다.**

[![License](https://img.shields.io/badge/license-Apache--2.0-1B2440)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-1B2440)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-F0533F)

[English](README.md) · **한국어**

</div>

---

doljabi는 [Antigravity CLI](https://antigravity.google)(`agy`)와 스킬을 지원하는 다른 에이전트에서 쓰는 플러그인입니다. 지금 쓰는 에이전트가 지휘를 맡아 Codex, Claude Code, Kimi, GLM, DeepSeek 등에게 일을 나눠 줍니다. 결과가 나오면 검사 명령을 돌리고, 다른 회사의 에이전트에게 리뷰를 받은 뒤, 통과한 것만 병합합니다. 병합은 로컬 커밋이며 푸시는 하지 않습니다.

> **돌잡이**에서 아이가 상 위의 물건 하나를 집듯, 에이전트가 일을 맡을 상대를 고릅니다.

## 특징

- **에이전트 26개 기본 지원.** 목록에 없어도 [Agent Client Protocol](https://agentclientprotocol.com)을 지원하면 설정 한 줄로 추가됩니다.
- **작업별 격리.** 작업마다 별도의 git worktree와 브랜치를 씁니다.
- **말보다 증거.** 워커의 보고가 아니라 직접 지정한 검사 명령으로 통과 여부를 정합니다.
- **다른 회사의 리뷰.** 승인은 커밋 하나에만 유효합니다. 이후에 코드가 바뀌면 다시 리뷰받아야 합니다.
- **플러그인만 설치하면 끝.** 파이썬 표준 라이브러리만 쓰고, 상주 프로세스가 없습니다.

## 빠른 시작

Linux 또는 WSL, Python 3.9+, git, 로그인된 지원 에이전트가 하나 이상 필요합니다. [bubblewrap](https://github.com/containers/bubblewrap)은 선택이지만 설치를 권장합니다.

```bash
agy plugin install https://github.com/kimmandoo/doljabi
```

그다음 에이전트에게 이렇게 말하면 됩니다.

> doljabi로 실패하는 파서 테스트는 Kimi한테 고치게 하고, Codex한테 리뷰받아줘.

Claude Code, Codex, Kimi Code용 매니페스트도 들어 있습니다. 그 밖의 에이전트에서는 `skills/doljabi`를 그 에이전트의 스킬 폴더에 연결하세요.

## 동작 방식

```mermaid
flowchart LR
    L([지휘 에이전트]) -->|start| W[워커<br/>전용 worktree]
    W --> V{검사 명령}
    V -->|실패| L
    V -->|통과| R{다른 회사의<br/>에이전트가 리뷰}
    R -->|수정 필요| L
    R -->|통과| M([병합])
    L -->|send| W
```

지휘 에이전트는 스크립트 하나로 모든 일을 처리하며, 출력은 JSON입니다.

| 명령 | 하는 일 |
|---|---|
| `doctor` / `probe AGENT` | 쓸 수 있는 에이전트 확인 / 모델 목록 보기 |
| `start SPEC --agent A --title T --verify CMD` | 새 worktree에서 워커 시작. `--fixes N`을 주면 검사 실패를 워커가 스스로 고침 |
| `start SPEC --agent A --title T --read-only` | 코드를 바꾸지 않고 질문하기 |
| `wait` | 작업이 끝날 때까지 기다렸다가 결과 반환. `start`, `send`, `review`에 `--wait`를 붙이면 한 번에 처리 |
| `watch` | 다른 터미널에서 진행 상황을 실시간으로 보기 |
| `show ID` / `diff ID` / `status` | 결과 확인 |
| `review ID` | 다른 회사의 에이전트에게 판정받기 |
| `send ID [MESSAGE] [--findings 1,3]` | 의견, 리뷰 지적, 검사 실패 내용을 보내 워커의 세션을 이어감 |
| `merge ID` / `clean ID` / `stop ID` | 병합 후 정리, 폐기, 중단 |

워커가 일하는 모습을 보려면 같은 저장소에서 터미널을 하나 더 열고 `python3 <스킬 폴더>/scripts/doljabi.py watch`를 실행하세요. 정확한 명령은 지휘 에이전트가 알려 줍니다. 화면을 닫아도 워커는 멈추지 않습니다. 색은 터미널 테마를 따르고(`NO_COLOR`로 끌 수 있음), 기호가 깨져 보이면 `--ascii`를 붙이세요.

## 지원 에이전트

| 에이전트 | 연결 방식 | 필요한 것 |
|---|---|---|
| `codex` `claude` | 전용 어댑터 | CLI 로그인 |
| `glm` | Claude Code + [Z.ai API](https://docs.z.ai/devpack/tool/claude) | `ZAI_API_KEY` ([설정](#api-키)) |
| `deepseek` | Claude Code + [DeepSeek API](https://api-docs.deepseek.com/quick_start/agent_integrations/claude_code) | `DEEPSEEK_API_KEY` ([설정](#api-키)) |
| `kimi` `qwen` `dsh` `minimax` `grok` `gemini` `agy` `vibe` | ACP | CLI 로그인 |
| `opencode` `cursor` `copilot` `cline` `kilo` `goose` `droid` `auggie` `qoder` `codebuddy` `kiro` `junie` `omp` | ACP | CLI 로그인 |
| `zcode` | 명령 실행 | CLI 설정 |

<details>
<summary><b>어디까지 확인했나</b> (2026-12-23)</summary>

- **실제 작업 완료:** `codex`, `claude`, `agy`, `opencode`(DeepSeek V4.1 Flash)
- **연결만 확인:** `kimi`, `qwen`, `dsh`, `grok`, `gemini`, `copilot`, `omp`, `glm`, `deepseek`
- **문서를 보고 설정했고 실행은 못 해봄:** 나머지

아래 두 그룹을 써 보셨다면 결과를 알려 주세요.

</details>

## 설정

선택 사항이며, 위치는 `~/.config/doljabi/config.json`입니다.

```json
{
  "max_workers": 5,
  "reviewers": ["codex", "kimi"],
  "codex": { "model": "gpt-5.6-luna" },
  "my-acp-agent": { "type": "acp", "command": ["my-agent", "acp"], "vendor": "me" },
  "my-cli": { "type": "exec", "command": ["my-cli", "--prompt", "{prompt}"], "model_flag": "--model" }
}
```

| 키 | 의미 | 기본값 |
|---|---|---|
| `max_workers` | 저장소 하나에서 동시에 실행할 에이전트 수 | `3` |
| `reviewers` | 리뷰어를 지정하지 않았을 때의 후보. 코드가 뜻밖의 회사로 전송되는 것을 막습니다 | `codex`, `claude` |
| `<agent>.model` | 기본 모델 | CLI 설정을 따름 |
| `<agent>.bin` | CLI 경로 | `PATH`에서 찾음 |
| `<agent>.env` | 추가 환경 변수. `"$이름"`은 현재 환경에서 값을 가져옵니다 | 없음 |

WSL에서는 `/mnt/` 아래의 Windows용 CLI를 건너뜁니다. Linux 파일을 안정적으로 편집하지 못하기 때문입니다.

## API 키

`glm`과 `deepseek`는 API 키가 필요합니다. 다른 에이전트도 로그인 대신 키를 쓸 수 있습니다. 저장소를 클론할 필요 없이, 에이전트 세션 안에서 설정할 수 있습니다.

> doljabi로 ZAI_API_KEY 설정해줘.

에이전트가 `key web`을 실행하면 브라우저에 입력 창이 열립니다. 키를 붙여넣고 저장하면 에이전트가 알아서 이어서 진행합니다. 키는 채팅에 남지 않습니다. 브라우저가 열리지 않으면 에이전트가 알려 주는 일회용 `http://127.0.0.1:...` 링크를 여세요. 창은 한 번 저장하거나 10분이 지나면 닫힙니다. 내부적으로 쓰는 명령은 다음과 같습니다.

```bash
doljabi.py key web glm            # 브라우저 입력 창, 키가 채팅에 남지 않음
doljabi.py key wait glm           # 키가 저장되면 반환
doljabi.py key set ZAI_API_KEY    # 터미널의 숨김 입력
doljabi.py key list     # 설정된 키와 그 키를 쓰는 에이전트
doljabi.py key unset ZAI_API_KEY
```

키는 `~/.config/doljabi/env`(권한 `0600`)에 저장됩니다. 변수명 대신 에이전트 이름을 써도 되고(`key web glm`), 어떤 에이전트도 읽지 않는 변수명은 거부합니다. 저장하기 전에 가능한 경우(Z.ai, DeepSeek, Anthropic, OpenAI, Google, xAI, Mistral) 제공사에 키가 유효한지 확인하고, 거부된 키는 저장하지 않습니다. 저장한 키는 같은 이름의 환경 변수보다 우선합니다. 저장한 키는 그 키를 읽는 에이전트에만 전달되고, bubblewrap이 설치돼 있으면 어떤 에이전트도 이 파일을 열 수 없습니다. `key list`는 값을 출력하지 않습니다. `export ZAI_API_KEY=...`로 설정해도 됩니다.

에이전트가 로그인 대신 쓸 수 있는 키를 export해 두었다면, 어느 쪽을 쓸지 처음 한 번만 묻습니다. API 키는 구독과 별도로 과금될 수 있기 때문입니다. 나중에 바꾸려면 `key use claude login`이나 `key use claude ANTHROPIC_API_KEY`를 쓰세요. 다른 에이전트용 키는 전달하지 않습니다.

| 변수 | 쓰는 에이전트 |
|---|---|
| `ZAI_API_KEY` | `glm`(필수), `zcode` |
| `DEEPSEEK_API_KEY` | `deepseek`(필수), `dsh` |
| `CODEX_API_KEY` / `ANTHROPIC_API_KEY` | `codex` / `claude` |
| `GEMINI_API_KEY` `XAI_API_KEY` `MISTRAL_API_KEY` `KIMI_API_KEY` `DASHSCOPE_API_KEY` `MCODE_PROVIDER_API_KEY` | `gemini` `grok` `vibe` `kimi` `qwen` `minimax` |
| `CURSOR_API_KEY` `COPILOT_GITHUB_TOKEN` `FACTORY_API_KEY` `JUNIE_API_KEY` | `cursor` `copilot` `droid` `junie` |

선택 변수는 각 CLI 문서를 따랐으며 모두 실행해 보지는 못했습니다. 키를 다른 방식으로 받는 CLI는 자체 로그인이 필요할 수 있습니다.

## 보안

비공개 코드에 쓰기 전에 꼭 읽어 주세요.

- **코드가 외부로 전송됩니다.** 맡긴 작업은 해당 에이전트의 회사로 전송되고, 내 계정의 사용량을 씁니다.
- **검사 명령에는 샌드박스가 없습니다.** `--verify`는 내 권한으로 실행됩니다.
- **셸 권한은 에이전트마다 다릅니다.** Codex는 자체 샌드박스를 쓰고, `claude`·`glm`·`deepseek`에는 셸이 없습니다. 나머지는 권한을 물어보면 거부하지만, OpenCode처럼 묻지 않고 실행하는 것도 있습니다.
- **bubblewrap에도 한계가 있습니다.** ACP·명령 실행 방식의 에이전트가 원본 저장소와 git 데이터에 쓰는 것을 막습니다. 홈 폴더의 다른 파일과 네트워크는 막지 못합니다. doljabi에 저장한 키는 모든 에이전트에게서 숨깁니다. bubblewrap이 없으면 파일을 읽을 수 있는 에이전트가 키도 읽을 수 있습니다.
- **워커는 환경 변수를 물려받습니다.** 단, 그 에이전트용으로 고르지 않은 API 키(`*_API_KEY`, `*_AUTH_TOKEN`과 위 표의 변수)는 빼고 넘깁니다. 클라우드 자격 증명 같은 다른 비밀 값은 그대로 넘어갑니다. 저장된 로그인 정보는 읽지 않으며, `glm`과 `deepseek`에는 Anthropic 로그인이 넘어가지 않습니다.

작업 기록과 worktree는 `~/.local/state/doljabi/`에 있습니다.

## 서비스 약관

본인 계정으로 본인 작업에만 쓰세요. 2026-12-23에 확인한 내용이며 법률 자문은 아닙니다.

- [Antigravity](https://antigravity.google/terms)는 플러그인과, 수정하지 않은 `agy`를 다른 도구에서 호출하는 것을 허용합니다. OAuth 토큰을 다른 곳에서 쓰기, 런타임 우회, raw model proxy, 계정 공유는 금지합니다.
- [Claude Code](https://code.claude.com/docs/en/legal-and-compliance)는 구독 계정으로 다른 사용자의 요청을 중계하는 것을 금지합니다.
- [Codex](https://learn.chatgpt.com/docs/non-interactive-mode)는 자동화에 API 키를 권장합니다.
- [GLM Coding Plan](https://docs.z.ai/devpack/usage-policy)은 [지정된 도구](https://docs.z.ai/devpack/tool/others)에서만 쓸 수 있습니다. 그래서 `glm`은 Claude Code를 거칩니다.

그 밖의 서비스 약관은 확인하지 않았습니다.

## 성능

워커의 작업 시간에는 제한이 없습니다. 30분 동안 아무 출력이 없을 때만 멈춥니다(`--timeout`으로 조절). 지휘 모델은 중간에 확인하지 않고 한 번의 호출로 끝까지 기다립니다.

지휘 모델이 읽은 내용은 이후 모든 턴에서 다시 비용이 됩니다. 그래서 명령 한 번으로 워커를 시작하고 결과까지 받고, 검사 실패는 지휘 모델을 거치지 않고 워커에게 돌아가며, 긴 보고서와 diff는 잘라서 파일로 저장하고, 같은 결과를 두 번 보내지 않습니다.

WSL2, Python 3.12에서 측정했습니다. 워커를 시작하는 데 약 60ms, 즉시 끝나는 작업의 시작부터 결과까지 약 105ms가 걸리고, 기다리는 동안 상태를 반복 확인하지 않습니다. 실제 작업은 10~70초 걸렸으므로 전체 속도는 모델이 결정합니다.

## 기여하기

버그 제보, 에이전트 테스트 결과, 풀 리퀘스트를 환영합니다. [CONTRIBUTING.md](CONTRIBUTING.md)를 참고하세요.

## 참고한 프로젝트

[Orca의 orchestration](https://github.com/stablyai/orca/blob/main/docs/site/content/docs/cli/orchestration.mdx)과 Cursor의 [에이전트 확장 실험](https://cursor.com/blog/scaling-agents)에서 아이디어를 얻었습니다. 코드는 가져오지 않았습니다.

## 라이선스

[Apache-2.0](LICENSE)
