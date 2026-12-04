---
name: harness-doctor-ko
description: "Claude Code 하니스(hook · 그 hook 이 집행하는 rule · hook 을 세는 계기판 · 측정 환경)가 살아서 일하는지 진단한다. hook 을 실행하지 않는 읽기 전용 진단 스크립트로 시작하고, 판단이 필요한 발견은 작은 실험으로 확정하며, 경고형 hook 이 사용자에게 닿는지 transcript 에서 재고, 고치기는 항목마다 사용자 승인 뒤에만 한다. 사용 시점: '하니스 진단', 'hook 점검해줘', 'hook 이 살아 있나', 'hook 이 조용히 죽었나', '이 경고가 먹히나', '이 머신 hook 점검', 'harness doctor'."
---

# harness doctor — 방어물이 살아서 일하는지 본다

hook 은 결정론적이지만 **죽거나 어긋나면 조용하다.** 예외를 `exit 0` 으로 삼킨 hook, 아무도 안 채우는 환경변수를 읽는 hook,
rule 과 다른 문턱으로 울리는 경고, hook 문구를 복제해 세는 계기판 — 모두 정상 출력과 exit 0 을 낸다.
이 스킬은 그것을 기계 진단(스크립트) → 실험 확정 → 사용자 결정 순서로 다룬다.

점검 항목과 그 출처는 [CHECKS.md](CHECKS.md). 스크립트 경로는 이 파일이 있는 폴더 기준이다.
아래 명령은 `python` 으로 적었다. macOS/Linux 에서는 `python3` 일 수 있다.

## 원칙

- **기본은 읽기 전용.** 진단은 hook 을 실행하지 않는다 (draft 를 쓰는 hook 이 있다)
- **고치기는 항목마다 사용자 승인 뒤.** 다른 repo 의 hook 은 보고만 하고, 고칠지 묻는다
- **증거를 붙여 묻는다.** 선택지마다 실험 출력이나 측정 수치를 붙인다 — 설명만으로 묻지 않는다
- **측정 코드는 파일로 쓰고 `python -X utf8` 로 돈다.** 명령줄 인라인은 명령 재작성 hook 에 바뀔 수 있다

## 1. 진단 — 스크립트

```
python -X utf8 scripts/harness_doctor.py --projects-root <프로젝트들의 부모 폴더>
```

`--claude-home` 기본값은 `~/.claude`. 출력의 hook 목록 · 주입 상위 10 · 발견(HIGH/MED/INFO)을 사용자에게 표로 옮긴다.
`판단` 이 붙은 발견은 2단계로, 경고형 hook 후보(주입 상위 10 중 SessionStart · UserPromptSubmit)는 3단계로 넘긴다.

## 2. 판단 항목 확정 — 실험

`판단` 발견은 문서나 추측으로 닫지 않는다. 아래 실험 중 맞는 것을 돌린다.

| 의문 | 실험 | 판정 |
|---|---|---|
| hook 이 읽는 환경변수가 채워지나 (D6) | 임시 `PostToolUse` hook 을 이 세션에 있는 도구의 matcher(예: `Read`)에 건다 (명령은 표 아래) → 그 도구를 한 번 호출 → transcript 의 `hook_success` 첨부에서 `[probe-env]` 줄을 찾는다 | `len=0` 이면 그 hook 은 동작한 적이 없다 |
| hook 이 죽으면 기록되나 (D2 · D3) | **그 hook 이 쓰는 이벤트**에 임시 hook 두 개(`exit 1`, 없는 실행 파일)를 건다 → transcript 에서 `hook_non_blocking_error` 확인. 이미 잰 이벤트는 CHECKS.md 에 있다 | 기록되면 삼킴만 없애면 된다. 아무것도 안 남는 이벤트(SessionEnd · InstructionsLoaded · MessageDisplay · CwdChanged)면 hook 이 자기 로그를 남겨야 한다 |
| 명령 재작성 hook 이 결과를 바꾸나 (D8) | 같은 검색을 Bash 명령줄 그대로 / 원본 바이너리 경로(`/usr/bin/grep`)로 돌려 대조 | 결과가 다르면 재작성기가 조용히 바꾼다 |
| SessionStart 출력이 사용자 화면에 보이나 | 사용자에게 대상 repo 에서 새 세션을 열어 달라고 하고, 화면과 첫 응답을 붙여 달라고 한다 | 이 세션 안에서는 SessionStart 를 다시 못 띄운다 |

환경변수 프로브의 `settings.json` 항목 (`X` 를 확인할 변수 이름으로 바꾼다):

```json
{"matcher": "Read", "hooks": [{"type": "command",
  "command": "echo \"[probe-env] X len=${#X} stdin_len=$(cat | wc -c)\""}]}
```

임시 hook 규칙:
- `settings.json` 을 고치기 전에 백업하고, 실험이 끝나면 **즉시 제거**한 뒤 JSON 이 파싱되는지 확인한다
- 실험 기록은 transcript 에 **영구로 남아** hook 죽음을 세는 계기판에 잡힌다 — 사용자에게 그렇게 알린다
- 재작성 hook 의 설정 변경은 **같은 명령줄에서는 안 먹는다** (hook 이 실행 전에 재작성한다). 변경과 확인은 다른 호출로

## 3. 경고형 hook — 네 조건

경고는 누군가 읽고 움직여야 효과가 난다. 텍스트를 주입하는 hook 마다 네 조건을 대조한다.

| 조건 | 확인 방법 |
|---|---|
| **문턱이 rule 과 같다** | hook 의 조건 상수와 그 hook 이 집행하는 rule 문장을 나란히 읽는다. 다르면 가짜 경보가 진짜를 묻는다 |
| **수신자를 지정한다** | 문구가 "사용자에게 알려라" 처럼 누가 무엇을 할지 말하나 |
| **시점이 지금이다** | "다른 종류의 세션에서 권장" 같은 미루기 문구가 없나 |
| **반복을 센다** | 같은 경고가 몇 번째인지 문구나 상태 파일에 남나 |

전달률은 transcript 에서 잰다:

```
python -X utf8 scripts/relay.py --marker "<주입 본문의 고유 문자열>" --reply-regex "<응답의 전달 흔적>" --hook <SessionStart|UserPromptSubmit> [--timeline]
```

`--reply-regex` 는 좁게 쓴다 (흔한 단어는 무관한 응답을 센다). `--hook` 을 빼면 다른 hook 출력에 섞인 marker 까지 센다.
`--timeline` 으로 어느 repo 에서 울렸는지 보고, 그 repo 가 rule 상 위반인지 하나씩 확인한다 — 문턱 불일치는 여기서 드러난다.

## 4. (선택) rule 조항 원장

사용자가 원하면 rule 을 조항 단위로 쪼개 "기계로 판정 가능한가 · 지금 누가 집행하나 · 실제 위반 수" 를 표로 만든다.
- 측정 전에 **단위를 확인한다** — `wc -m` 은 `LANG` 이 비면 바이트를 센다. 문자 수는 Python 으로
- 위반이 대부분이면 조항을 의심하기 **전에 측정을 의심한다** (오측정이 "조항이 틀렸다" 로 읽힌 적이 있다)
- 측정기가 실물에서 무엇을 놓치는지 반대 방향으로 한 번 더 잰다 (대체 관계를 대체자 쪽 동사로만 찾다가 피대체자 쪽 배너에서 12쌍을 더 찾은 적이 있다)
- 층 결정(문장으로 둘지 · hook 으로 내릴지)은 사용자에게 묻는다

## 5. 보고와 결정

발견마다 한 행: 무엇이 · 어디서 · 증거(실험 출력이나 수치) · 고치는 안 · 되돌릴 수 있나. 그다음 항목별로 고칠지 묻는다.

사용자가 고치라고 한 hook 은 이 계약에 맞춘다:
- **차단** = `permissionDecision: deny` JSON + `exit 0` + 이유 앞에 고유 태그(`TAG = "[이름]"` 상수)
- **죽음** = 최상위 `except Exception as e` 에서 stderr `[태그] crashed: ...` + `exit 1` (비차단 실패 — 흐름은 진행되고 transcript 에 기록됨). reconfigure 와 stderr 쓰기만 감싼 try 는 삼켜도 된다. **본업(stdout 쓰기 등)은 삼키지 않는다**
- **계기판**은 hook 문구를 복제하지 말고 hook 모듈의 `TAG` 를 import 한다
- **시험**은 hook 사본에 로그 · 상태 경로를 임시 폴더로 바꿔서 돈다 (실제 로그를 오염시키지 않는다). 고친 뒤 옛 동작으로 되돌린 변이를 시험이 잡는지 본다

고친 뒤 1단계 스크립트를 다시 돌려 그 발견이 사라졌는지 보여준다.

## 이 스킬 자체의 시험

```
python -X utf8 tests/test_doctor.py     # fixture: 실제로 나온 결함 모양을 잡고 고친 모양은 안 잡는다
python -X utf8 tests/mutate.py          # 점검 로직을 하나씩 망가뜨리면 시험이 실패해야 한다
```

## 한계

- 진단 스크립트는 Python hook 만 정적 분석한다. `.ps1` · `.sh` · 외부 바이너리는 INFO 로 넘긴다
- 전달률은 키워드 대리값이다. 표본이 작으면 방향만 말한다
- Windows + Git Bash 한 머신, 대상 둘(전역 hook · 프로젝트 hook)에서 만들었다. 이후 macOS 에서도 돌렸다: 시험은 수정 없이 통과했고, 첫 실행이 오탐 둘(hook 경로의 `~`, settings `env` 블록의 변수)을 찾아 고쳤다. 다른 OS 에서는 첫 실행이 곧 시험이다
