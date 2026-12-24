<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
  <img src="assets/wordmark-light.svg" alt="doljabi" width="360">
</picture>

**내 코딩 에이전트가 다른 코딩 에이전트에게 일을 맡기고, 결과까지 검사합니다.**

[![Tests](https://github.com/kimmandoo/doljabi/actions/workflows/test.yml/badge.svg)](https://github.com/kimmandoo/doljabi/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-1B2440)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-1B2440)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-F0533F)

[설치](#설치) · [사용법](#사용법) · [에이전트](#지원-에이전트) · [API 키](#api-키) · [설정](#설정) · [업데이트](#업데이트) · [삭제](#삭제) · [보안](#보안)

[English](README.md) · **한국어**

</div>

---

doljabi는 Antigravity CLI, Claude Code, Codex 같은 코딩 에이전트에 설치하는 플러그인입니다. 하고 싶은 일을 말하면, 내 에이전트가 Codex, Claude Code, Kimi, GLM, DeepSeek 등에게 일을 맡깁니다. 결과는 테스트를 통과하고 다른 회사의 에이전트가 승인한 뒤에만 병합됩니다.

<p align="center">
  <img src="assets/watch.svg" width="820" alt="실시간 화면. Kimi와 Claude가 맡은 작업이 카드로 하나씩 보이고, 카드마다 진행 단계와 최근 활동이 나옵니다. Codex의 작업은 테스트와 Claude의 리뷰를 거쳐 병합됐습니다.">
</p>

## 특징

- **나는 한 마디, 에이전트는 호출 한 번.** 작업, 테스트, 리뷰, 수정, 병합이 알아서 진행됩니다. 그동안 내 에이전트는 쉬면서 토큰을 쓰지 않습니다.
- **보고가 아니라 테스트로 판단.** 작업이 끝났는지는 워커의 말이 아니라 내 테스트 명령이 정합니다.
- **다른 회사의 에이전트가 리뷰.** 한 모델이 놓친 문제를 다른 모델이 잡아냅니다. 승인은 리뷰한 변경에만 유효합니다.
- **내 작업 폴더는 그대로.** 작업마다 별도의 git worktree와 브랜치를 씁니다. 커밋하지 않은 변경은 건드리지 않고, 푸시도 하지 않습니다.
- **에이전트 26개 기본 지원.** [Agent Client Protocol](https://agentclientprotocol.com)을 지원하는 다른 에이전트도 설정 한 줄로 추가됩니다.
- **추가로 설치할 것 없음.** 파이썬 표준 라이브러리만 쓰며, 백그라운드 서비스도 없습니다.

> **돌잡이**는 첫돌을 맞은 아이가 상 위의 물건 중 하나를 고르는 풍습입니다. 여기서는 에이전트가 일을 맡을 상대를 고릅니다.

## 설치

**준비물**

- Linux 또는 WSL, Python 3.9 이상, git
- 서로 다른 회사의 [지원 에이전트](#지원-에이전트) 두 개(로그인된 상태). 하나가 작업하고 다른 하나가 리뷰합니다. 따로 정하지 않으면 Codex와 Claude Code를 씁니다.
- 권장: 격리를 강화하는 [bubblewrap](https://github.com/containers/bubblewrap) (`sudo apt install bubblewrap`)

평소 대화하는 에이전트에 플러그인을 설치한 뒤 새 세션을 시작하세요.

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

**Kimi Code** (세션 안에서)

```
/plugins install https://github.com/kimmandoo/doljabi
```

**Gemini CLI, OpenCode, GitHub Copilot CLI 등** (Node.js 필요)

```bash
npx skills add kimmandoo/doljabi -g
```

## 사용법

원하는 일을 평소처럼 말하면 됩니다.

| 이렇게 말하면 | 이렇게 됩니다 |
|---|---|
| "doljabi로 실패하는 파서 테스트 고쳐줘." | 한 에이전트가 고치고, 다른 회사의 에이전트가 리뷰한 뒤 병합합니다. |
| "Kimi한테 고치게 하고 Codex한테 리뷰받아줘." | 누가 무엇을 할지 직접 정합니다. |
| "세션 캐싱 방식이 괜찮은지 Codex 의견도 들어봐." | 답변만 받습니다. 코드는 바뀌지 않습니다. |
| "커밋하기 전에 내가 바꾼 것 좀 리뷰받아줘." | 커밋하지 않은 변경이나 현재 브랜치를 다른 에이전트가 리뷰합니다. |
| "방금 그 워커한테 테스트도 추가하게 해줘." | 병합한 뒤에도 같은 워커가 하던 일을 기억한 채 이어서 합니다. |
| "병합하기 전에 나한테 먼저 보여줘." | 리뷰까지 마치고 기다립니다. |

병합이 끝났을 때, 또는 직접 결정해야 할 일이 생겼을 때만 알려 줍니다.

### 모델

에이전트마다 어떤 모델을 쓸지는 직접 정합니다. 대화에서 첫 작업을 시작할 때, 마지막에 쓴 모델을 그대로 쓸지 한 번만 물어봅니다. 언제든 말로 바꿀 수 있습니다.

> Codex 모델을 바꾸고 싶어. 뭐가 있어?

### 동작 방식

```mermaid
flowchart LR
    L([내 에이전트]) -->|호출 한 번| W[워커<br/>전용 worktree]
    W --> V{내 테스트}
    V -->|실패| W
    V -->|통과| R{다른 회사의<br/>에이전트가 리뷰}
    R -->|수정 필요| W
    R -->|승인| M([로컬 병합])
    M -->|결과| L
```

테스트 실패, 리뷰 지적, 병합 충돌은 워커에게 바로 돌아갑니다(최대 세 번). 수정한 뒤에는 전체를 처음부터 다시 리뷰하지 않고, 앞서 지적한 문제와 그 뒤에 바뀐 부분만 확인합니다. 그 사이 내 브랜치가 앞서 나갔다면, 작업을 최신 상태로 맞추고 다시 테스트한 뒤 병합합니다. 워커의 작업 시간에는 제한이 없고, 30분 동안 아무 활동이 없는 단계만 중단합니다.

### 실시간으로 보기

첫 작업을 시작하면 창이 저절로 열립니다. 워커마다 작업부터 병합까지 어디쯤 왔는지, 지금 무엇을 하는지 보입니다. tmux를 쓰고 있으면 옆 칸에 열립니다. 저장소마다 창 하나에 모든 작업이 나오고, 마지막 작업이 끝나고 10분이 지나면 닫힙니다. `Ctrl+C`로 먼저 닫아도 작업은 계속됩니다.

필요 없으면 에이전트에게 말하세요.

> 작업 화면은 안 띄워줘도 돼.

<details>
<summary><b>명령어 목록</b></summary>

<br>

에이전트가 대신 실행하는 명령입니다. 출력은 JSON이고, 명령 뒤에 `--help`를 붙이면 모든 옵션이 나옵니다.

| 명령 | 하는 일 |
|---|---|
| `start [TASK] --verify CMD --wait` | 작업, 테스트, 리뷰, 병합까지 진행합니다. `TASK`는 글, 파일, 표준 입력 중 하나입니다. |
| `start [TASK] --read-only --wait` | 코드를 바꾸지 않고 질문합니다. |
| `send ID [TEXT] --wait` | 같은 워커와 이어서 진행합니다. 병합한 뒤에도 됩니다. |
| `review --wait` | 내 변경을 리뷰합니다. 커밋하지 않은 변경이 없으면 현재 브랜치를 봅니다. |
| `review ID`, `merge ID` | 작업을 다시 리뷰하거나, 병합 전에 멈춘 작업을 마무리합니다. |
| `wait` | 진행 중인 작업이 모두 끝날 때까지 기다렸다가 결과를 돌려줍니다. |
| `status`, `show ID`, `diff ID` | 작업을 살펴봅니다. |
| `stop ID`, `clean ID` | 작업을 중단하거나 폐기합니다. |
| `watch` | 이 터미널에서 실시간으로 봅니다. `--open`을 붙이면 새 창에 띄웁니다. `--off`는 저절로 열리지 않게 하고, `--on`은 되돌립니다. |
| `model`, `model use AGENT NAME` | 다음 작업에 쓸 모델을 확인하거나 바꿉니다. |
| `doctor`, `probe AGENT` | 쓸 수 있는 에이전트나 에이전트별 모델을 확인합니다. |
| `key web\|set\|use\|list\|unset` | API 키를 관리합니다. |

`start`의 주요 옵션: `--agent`, `--reviewer`, `--model`, `--no-merge`(병합 전에 멈춤), `--no-watch`(이번에는 실시간 화면을 띄우지 않음), `--fixes N`(워커에게 돌려보내는 횟수, 기본 3), `--timeout 초`(활동이 없을 때 중단하기까지의 시간, 기본 1800)

</details>

## 지원 에이전트

| | 에이전트 | 제품 | 인증 |
|:-:|---|---|---|
| ● | `codex` | OpenAI Codex | 로그인 또는 `CODEX_API_KEY` |
| ● | `claude` | Claude Code | 로그인 또는 `ANTHROPIC_API_KEY` |
| ● | `agy` | Antigravity CLI | 로그인 |
| ● | `opencode` | OpenCode | 로그인 |
| ◐ | `glm` | GLM ([Claude Code로 실행](https://docs.z.ai/devpack/tool/claude)) | `ZAI_API_KEY` |
| ◐ | `deepseek` | DeepSeek ([Claude Code로 실행](https://api-docs.deepseek.com/quick_start/agent_integrations/claude_code)) | `DEEPSEEK_API_KEY` |
| ◐ | `kimi` | Kimi Code | 로그인 또는 `KIMI_API_KEY` |
| ◐ | `qwen` | Qwen Code | 로그인 또는 `DASHSCOPE_API_KEY` |
| ◐ | `dsh` | DeepSeek Harness | 로그인 또는 `DEEPSEEK_API_KEY` |
| ◐ | `grok` | Grok | 로그인 또는 `XAI_API_KEY` |
| ◐ | `gemini` | Gemini CLI | 로그인 또는 `GEMINI_API_KEY` |
| ◐ | `copilot` | GitHub Copilot CLI | 로그인 또는 `COPILOT_GITHUB_TOKEN` |
| ◐ | `omp` | Oh My Pi | 로그인 |

<details>
<summary><b>에이전트 13개 더 보기</b></summary>

<br>

| | 에이전트 | 제품 | 인증 |
|:-:|---|---|---|
| ○ | `minimax` | MiniMax Code | 로그인 또는 `MCODE_PROVIDER_API_KEY` |
| ○ | `vibe` | Mistral Vibe | 로그인 또는 `MISTRAL_API_KEY` |
| ○ | `zcode` | ZCode | 로그인 또는 `ZAI_API_KEY` |
| ○ | `cursor` | Cursor CLI | 로그인 또는 `CURSOR_API_KEY` |
| ○ | `droid` | Factory Droid | 로그인 또는 `FACTORY_API_KEY` |
| ○ | `junie` | JetBrains Junie | 로그인 또는 `JUNIE_API_KEY` |
| ○ | `cline` | Cline CLI | 로그인 |
| ○ | `kilo` | Kilo Code | 로그인 |
| ○ | `goose` | Goose | 로그인 |
| ○ | `auggie` | Augment Code | 로그인 |
| ○ | `qoder` | Qoder CLI | 로그인 |
| ○ | `codebuddy` | CodeBuddy | 로그인 |
| ○ | `kiro` | Kiro CLI | 로그인 |

</details>

● 실제 작업 완료 · ◐ 연결 확인, 전체 작업은 아직 · ○ 제조사 문서대로 설정, 실행은 아직

찾는 에이전트가 없다면 [설정에서 추가](#설정)하세요.

## API 키

대부분의 에이전트는 자기 CLI의 로그인을 그대로 씁니다. `glm`과 `deepseek`는 API 키가 필요하고, 나머지도 로그인 대신 키를 쓸 수 있습니다. 에이전트에게 이렇게 말하세요.

> doljabi로 GLM 키 설정해줘.

브라우저에 입력 창이 열립니다. 키를 붙여넣고 저장하면 에이전트가 알아서 이어서 진행합니다. 키는 채팅에 남지 않고, 제공사가 거부한 키는 저장되지 않습니다.

터미널에서 직접 관리하려면 스킬의 `scripts` 폴더에 있는 스크립트를 쓰세요.

```bash
doljabi.py key set glm             # 키 저장. 입력한 값은 화면에 보이지 않음
doljabi.py key list                # 어떤 키가 있는지 확인. 값은 출력하지 않음
doljabi.py key use claude login    # 로그인을 쓸지 키를 쓸지 선택. login 대신 변수명을 쓰면 키를 사용
doljabi.py key unset glm           # 키 삭제
```

키는 본인만 읽을 수 있는 `~/.config/doljabi/env`에 저장되고, 각 에이전트에는 자기 키만 전달됩니다. 에이전트가 로그인 대신 쓸 수 있는 키를 이미 export해 두었다면, 어느 쪽을 쓸지 처음 한 번만 묻습니다. API 키는 구독과 별도로 과금될 수 있기 때문입니다.

## 설정

설정 없이도 쓸 수 있습니다. 기본값을 바꾸려면 `~/.config/doljabi/config.json`을 만드세요.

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

| 키 | 의미 | 기본값 |
|---|---|---|
| `workers` | 따로 지정하지 않았을 때 작업을 맡을 후보. 앞에서부터 고르되, 내 에이전트와 같은 회사는 맨 나중에 봅니다 | `codex`, `claude` |
| `reviewers` | 따로 지정하지 않았을 때 리뷰할 후보. 작성자와 같은 회사는 고르지 않습니다. `[]`로 두면 리뷰를 끕니다 | `codex`, `claude` |
| `max_workers` | 저장소 하나에서 동시에 진행할 작업 수. 나머지는 차례를 기다립니다 | `3` |
| `watch` | 작업을 시작할 때 실시간 화면을 저절로 띄울지 | `true` |
| `<agent>.model` | 항상 이 모델을 쓰고 묻지 않습니다 | 마지막에 쓴 모델 |
| `<agent>.bin` | CLI 경로 | `PATH`에서 찾음 |
| `<agent>.env` | 추가 환경 변수. `"$이름"`은 현재 환경의 값을 가져옵니다 | 없음 |

## 업데이트

설정과 키는 그대로 유지됩니다.

| 설치한 곳 | 명령 |
|---|---|
| Antigravity CLI | `agy plugin install https://github.com/kimmandoo/doljabi` |
| Claude Code | `claude plugin marketplace update doljabi && claude plugin update doljabi@doljabi` |
| Codex | `codex plugin marketplace upgrade doljabi` |
| Kimi Code | `/plugins install https://github.com/kimmandoo/doljabi` |
| 그 밖의 에이전트 | `npx skills add kimmandoo/doljabi -g` |

업데이트한 뒤에는 새 세션을 시작하세요.

## 삭제

| 설치한 곳 | 명령 |
|---|---|
| Antigravity CLI | `agy plugin uninstall doljabi` |
| Claude Code | `claude plugin uninstall doljabi@doljabi` |
| Codex | `codex plugin remove doljabi@doljabi` |
| Kimi Code | `/plugins remove doljabi` |
| 그 밖의 에이전트 | `npx skills remove doljabi -g` |

여기까지는 데이터가 남아 있습니다. 설정, 저장한 키, 작업 기록까지 지우려면 아래 명령을 실행하세요. **아직 병합하지 않은 작업도 함께 지워집니다.**

```bash
rm -rf ~/.config/doljabi ~/.local/state/doljabi
```

끝나지 않은 작업이 있었다면 그 저장소에서도 정리하세요.

```bash
git worktree prune
git branch --list 'doljabi/*' | xargs -r git branch -D
```

## 문제 해결

| 증상 | 해결 방법 |
|---|---|
| 에이전트를 찾지 못함 | 해당 CLI를 설치해 `PATH`에 두거나 [설정](#설정)에서 `bin`을 지정하세요. WSL에서는 `/mnt/` 아래의 Windows용 프로그램을 건너뜁니다. Linux 파일을 안정적으로 편집하지 못하기 때문입니다. |
| 에이전트가 로그아웃됨 | 해당 CLI로 로그인하세요. 예: `codex login`, `claude auth login` |
| Gemini CLI가 API 키를 무시함 | Google 로그인을 우선하기 때문입니다. Gemini CLI 안에서 `/auth`로 바꾸세요. |
| API 키 입력 창이 열리지 않음 | 에이전트가 알려 주는 `http://127.0.0.1:...` 링크를 여세요. 한 시간 동안 유효합니다. |
| 작업 중에 컴퓨터가 재시작됨 | 에이전트에게 작업을 이어서 하라고 하세요. 멈춘 곳부터 계속합니다. |
| 테스트가 30분 넘게 아무것도 출력하지 않음 | 에이전트에게 `--timeout`을 늘려 달라고 하세요. 출력이 없어도 계산 중인 명령은 두 시간까지 기다립니다. |
| 실시간 화면의 기호가 깨져 보임 | 터미널에서 `watch --ascii`를 실행하세요. 색은 `NO_COLOR=1`로 끌 수 있습니다. |

## 보안

- **코드가 에이전트의 회사로 전송됩니다.** 맡긴 작업은 해당 회사로 보내지고 내 계정의 사용량을 씁니다. 따로 지정하지 않으면 `workers`와 `reviewers`에 있는 에이전트만 씁니다.
- **테스트 명령은 내 권한으로 실행됩니다.** 샌드박스가 없습니다.
- **셸 권한은 에이전트마다 다릅니다.** Codex는 자체 샌드박스를 쓰고, `claude`, `glm`, `deepseek`에는 셸이 없습니다. 나머지는 셸 사용을 요청하면 거부하지만, OpenCode처럼 묻지 않고 실행하는 것도 있습니다.
- **bubblewrap은 완전한 샌드박스가 아닙니다.** Codex와 Claude Code는 쓰기 범위를 스스로 제한합니다. 나머지 에이전트가 원본 저장소와 git 데이터에 쓰는 것은 bubblewrap이 막고, 저장한 키도 모든 에이전트에게서 숨깁니다. 홈 폴더의 다른 파일과 네트워크는 막지 못합니다.
- **에이전트는 환경 변수를 물려받습니다.** 그 에이전트용이 아닌 API 키는 빼고 넘기지만, 클라우드 자격 증명 같은 다른 비밀 값은 그대로 넘어갑니다. 저장된 로그인 정보는 읽지 않습니다.

### 서비스 약관

본인 계정으로 본인 작업에만 쓰고, 연결하는 서비스의 약관을 확인하세요. 2026년 12월 기준입니다.

- [Antigravity](https://antigravity.google/terms)는 플러그인과 수정하지 않은 `agy` 호출을 허용합니다. 로그인을 다른 곳에서 쓰거나, 모델 프록시로 쓰거나, 계정을 공유하는 것은 금지합니다.
- [Claude Code](https://code.claude.com/docs/en/legal-and-compliance)는 구독 계정으로 다른 사용자의 요청을 중계하는 것을 금지합니다.
- [Codex](https://learn.chatgpt.com/docs/non-interactive-mode)는 자동화에 API 키를 권장합니다.
- [GLM Coding Plan](https://docs.z.ai/devpack/usage-policy)은 [지정된 도구](https://docs.z.ai/devpack/tool/others)에서만 쓸 수 있습니다. 그래서 `glm`은 Claude Code로 실행합니다.

## 기여하기

버그 제보, 다른 에이전트로 써 본 결과, 풀 리퀘스트를 환영합니다. 코드 구조와 테스트, 에이전트 추가 방법은 [CONTRIBUTING.md](CONTRIBUTING.md)에 있습니다.

[Orca의 orchestration](https://github.com/stablyai/orca/blob/main/docs/site/content/docs/cli/orchestration.mdx)과 Cursor의 [에이전트 확장 실험](https://cursor.com/blog/scaling-agents)에서 영감을 얻었습니다.

## 라이선스

[Apache-2.0](LICENSE)
