# harness doctor — 진단 스크립트 점검 항목

```
python -X utf8 scripts/harness_doctor.py [--claude-home DIR] [--projects-root DIR] [--managed-dir DIR]
```

조사형이라 늘 exit 0 이다. 발견마다 심각도와, 사람이 정해야 하면 `판단` 표시가 붙는다. hook 을 실행하지 않는다.

| 점검 | 보는 것 | 출처 |
|---|---|---|
| D0 | **분석하지 않은** hook (명령에서 스크립트를 못 찾았거나, 경로에 풀 수 없는 변수가 있다 — 예: 전역 hook 의 `$CLAUDE_PROJECT_DIR`), 그리고 진단기가 읽지 못하는 YAML 로 쓴 frontmatter hook | 변이 검사에서 진단기 자신이 따옴표 경로의 hook 을 조용히 건너뛰고 있었다 |
| D1 | 실행 파일 · 스크립트 존재. 경로는 셸처럼 푼다: `~`, 환경과 settings `env` 의 `$VAR` / `${VAR}`, 프로젝트 hook 의 `$CLAUDE_PROJECT_DIR` 는 그 프로젝트 폴더 | 실험: 실행 파일이 없으면 호출마다 exit 127 |
| D2 | 넓은 `except` 가 exit 0 으로 삼키나 (최상위 HIGH / 내부 MED). reconfigure 와 stderr 쓰기만 감싼 try 는 제외. **stdout 쓰기는 본업이라 제외하지 않음**. 최상위 모양 셋은 HIGH 대신 MED: `reported`(handler 가 `systemMessage` 를 출력), `mixed`(`return block()` 처럼 계산된 종료 코드를 돌려줌), `continue`(try 뒤에 main() 이 계속 일하고, handler 가 `pass` 만이 아님). 0 아닌 상수를 돌려주는 main() handler 는 삼킴이 아니다 | 전역 hook 8개가 모두 삼키고 있었다. 프로젝트 hook 하나는 자기 stdout 쓰기를 삼켰다 |
| D3 | transcript 의 `hook_non_blocking_error` (모델에겐 안 보이는 사망 기록) | 실험: `exit 1` · 실행 파일 없음 둘 다 기록된다 — 단 hook 이 먼저 exit 0 으로 끝나지 않을 때만 |
| D4 | deny JSON 과 exit 2 혼용 · 차단 hook 에 TAG 가 없음 | 차단 hook 하나만 exit 2 를 쓰고 나머지는 deny JSON 이었다 |
| D5 | 다른 .py 가 hook 의 태그 또는 문장 조각(공백 포함 12자 이상)을 복제 | hook 을 문구로 세던 계기판. 첫 실행에서 식별자 한 단어가 36건 소음을 내서 뺐다 |
| D6 | 문서에 없고, 그 hook 범위의 settings `env` 블록도 정의하지 않은 `$CLAUDE_*` 를 읽음 | 포매터 hook 이 `$CLAUDE_TOOL_INPUT` 을 읽었다. 실험으로 **빈 값** 확인(입력 746바이트는 stdin 으로 온다) — 그 hook 은 한 번도 동작한 적이 없었다 |
| D7 | `hook_success` 주입 횟수 · 평균 크기 | 경고형 hook 후보와 컨텍스트 비용 |
| D8 | `wc -m` 이 바이트를 세나 · Python 기본 인코딩 · 스크립트 아닌 Bash PreToolUse hook (명령 재작성기) | 길이 규칙이 바이트로 오측정됐다. cp949 콘솔 크래시. 명령 재작성기의 grep 이 exit 0 으로 오탐을 냈다 |

## 만들 때 돌린 두 대상

| 대상 | HIGH | 나온 것 |
|---|---:|---|
| 1. 전역 hook 10개 (고친 뒤) | 0 | 경고 hook 의 상태 파일에 MED 2건 — 문서화된 보조 예외(판단) |
| 2. 프로젝트 hook 7개 (repo 6개) | 2 | repo 5개가 공유하는 SessionEnd hook 이 stderr 를 찍고 **exit 0** 으로 끝나 아무도 못 봤다. SessionStart hook 하나가 자기 stdout 쓰기를 `pass` 로 삼켰다. PostToolUse 포매터 hook 이 빈 `$CLAUDE_TOOL_INPUT` 을 읽어 **한 번도 동작하지 않았다** |

**대상 2 가 점검 목록에 더한 것**: D0, D6, 따옴표 친 경로 파싱, 공유 hook 표시, D2 의 stdout 규칙. 대상 1 만으로 확정했다면 다섯 다 빠졌다.

## 어디서 hook 을 읽나

| 출처 | 읽나 | 방법 |
|---|---|---|
| managed settings | 읽음 | 시스템 폴더(`C:/Program Files/ClaudeCode`, `/Library/Application Support/ClaudeCode`, `/etc/claude-code`; `--managed-dir` 로 바꿈)의 `managed-settings.json` 과 `managed-settings.d/*.json`. 그 `env` 는 모든 hook 에 적용 |
| 전역 · 프로젝트 settings | 읽음 | `settings.json` 과 `settings.local.json` |
| plugin | 켜진 것 | `installed_plugins.json` 에서 목록을 얻는다. `enabledPlugins`(사용자 settings, 그다음 managed)로, 언급이 없으면 manifest 의 `defaultEnabled`(기본 true)로 켜짐을 정한다. hook 은 `hooks/hooks.json` 과 `plugin.json` 의 `hooks`(경로, 인라인 맵, 둘 다)에서, `${CLAUDE_PLUGIN_ROOT}` 는 풀어서 읽는다. hook 이 있는데 꺼진 plugin 은 이름만 출력 |
| 스킬 · agent frontmatter 의 `hooks:` | 읽음 | 사용자·프로젝트·켜진 plugin 의 스킬, 사용자·프로젝트 agent. 내장 YAML 부분집합(블록 맵·목록, 따옴표 없는 값과 따옴표 값, 주석)으로 읽는다. 그 밖(`|` `>` 블록, `{}` `[]` 인라인, anchor)은 추측하지 않고 D0. agent 의 `Stop` 은 `SubagentStop` 으로 등록. 라벨에 출처를 붙인다: `[global · skill fm]` |
| registry / plist / 서버 managed 정책, `--settings`, `--plugin-dir`, 프로젝트별 `enabledPlugins` | 안 읽음 | 실행할 때 이 목록을 출력한다 |

공식 marketplace 의 실제 plugin 4개(hook 22개)로 확인했다: 모두 파싱됐고, 꺼진 하나는 이름만 나왔고, 스킬 frontmatter 의 hook 을 분석했다. YAML 부분집합은 PyYAML 이 설치돼 있으면 시험에서 그것과 대조한다.

## 어느 이벤트가 hook 의 죽음을 기록하나

`claude -p` (Claude Code 2.1.336, Windows)로 쟀다. 문서에 있는 34개 이벤트 전부에 표식 줄을 쓰는 hook 을 걸고, 태그 붙은 stderr 와 함께 exit 1 하거나 stdout 과 함께 exit 0 하게 했다. 첫 실행은 파일 읽기, 없는 파일 읽기, `cd`, 권한이 필요한 명령, subagent 호출을 하고, 두 번째 실행은 그 세션을 `/compact` 로 이어 붙인다.

| 이벤트 | exit 0 | exit 1 | exit 1 일 때 다른 곳 |
|---|---|---|---|
| SessionStart · UserPromptSubmit · PreToolUse · PostToolUse · PostToolUseFailure · PostToolBatch · Stop · SubagentStart · SubagentStop | `hook_success` | `hook_non_blocking_error` | — |
| PreCompact · PostCompact (수동 `/compact`) | `/compact` 출력 속 `completed successfully` 줄 | 같은 자리의 `<이벤트> [<명령>] failed: <stderr>` 줄 — D3 이 읽는다 | — |
| SessionEnd | 없음 | 없음 | `claude -p` stderr 에 한 줄 |
| InstructionsLoaded (32번 발동) · MessageDisplay · CwdChanged | 없음 | 없음 | 없음 |
| 나머지 19개 (Setup, UserPromptExpansion, PermissionRequest, Notification, …) | `-p` 로 안 일어남 | | |

- SubagentStop 은 두 번 발동했는데 기록은 한 건이다. 어느 쪽이 안 남았는지는 가리지 못했다.
- PermissionRequest 는 이 머신의 기본 권한 모드가 `auto` 라 발동하지 않았다. 다른 모드는 안 해 봤다.
- InstructionsLoaded 는 macOS 결과와 같다. 대화형 모드와 자동 compaction 은 재지 않았다.
- D3 은 subagent transcript(`<세션>/subagents/`)도 읽는다.

진단기는 두 집합을 `DEATH_RECORDED` / `DEATH_UNRECORDED` 로 들고, `DEATH_RECORDED` 밖 이벤트의 hook 에는 전부 D3 INFO 를 단다 — '기록된 사망 0건' 이 그 이벤트까지 덮는 것으로 읽히지 않게.

## hook 의 systemMessage 는 어디에 나타나나

`{"systemMessage": "..."}` 를 출력하고 exit 0 하는 hook(hookify 의 실패 처리 모양)을 UserPromptSubmit · PreToolUse · PostToolUse · Stop 에 걸고 `claude -p` 로 쟀다 (Claude Code 2.1.336, Windows):

| 어디 | 나타나나 |
|---|---|
| 일반 `claude -p` 출력 (stdout · stderr) | 안 나타남 |
| `claude -p --output-format stream-json --verbose` | 나타남 — `system/informational` 이벤트 |
| transcript | 나타남 — 이벤트는 있지만 명령은 없는 `hook_system_message` 첨부 |
| 대화형 화면 | 재지 않음 |

그래서 `systemMessage` 로 알리는 handler 는 기록을 남긴다. D2 는 HIGH 대신 MED(`reported`)로 매기고, D3 은 `hook_system_message` 를 이벤트별로 센다.

## 시험

- `tests/test_doctor.py` 49/49: 위 결함 모양의 fixture 를 잡고, 고친 모양은 안 잡는다
- `tests/mutate.py` 42/42: 점검 로직을 하나씩 망가뜨리면 시험이 실패한다. 변이 검사가 진단기의 구멍 2개(따옴표 경로를 조용히 건너뜀, `sys.exit(2)` 미검증)를 찾았다

## 한계

- Python hook 만 정적 분석한다. `.ps1` · `.sh` 는 `$CLAUDE_*` 만 읽는다(등록처가 몇 곳이든 스크립트당 한 번). 이들과 외부 바이너리는 D0/D2 INFO 로 넘긴다
- `KNOWN_ENV` 는 hooks · plugins reference 에 있는 변수 7개와 `CLAUDE_PLUGIN_OPTION_` 접두사다. 문서에 새로 생기면 D6 이 오탐한다(판단 표시)
- settings 의 `env` 블록은 그 범위의 hook 에 적용한다: 전역 settings 는 모든 hook, 프로젝트 settings 는 그 프로젝트 hook. 여러 곳에 등록된 스크립트는 그 모든 곳이 정의한 변수만 면제한다
- D2 `continue` 는 handler 가 무엇이 실패했는지 남기는지 모르고, `mixed` 는 어느 가지가 exit 0 인지 모른다 — 둘 다 판단. `reported` 는 `hook_system_message` 를 어느 hook 이 보냈는지 모른다 — 기록에 명령이 없다
- D3 은 SessionEnd · InstructionsLoaded · MessageDisplay · CwdChanged 의 죽음을 못 보고, 19개 이벤트는 재지 못했다 — 위 표. 그 이벤트들에선 hook 이 직접 쓰는 로그 파일이 유일한 통로다
- D5 는 문자열 리터럴만 본다. 정규식이나 조립된 문구는 못 잡는다
- 경고 전달률, 문턱과 rule 대조, 조항 원장은 판단 단계라 여기 없다 — SKILL.md 에 있다
- Windows + Git Bash + Anaconda 와 macOS(Python 3.14 — 수정 없이 시험·변이 검사 통과)에서 돌렸다
