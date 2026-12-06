# skills

> 다국어 Claude Code skills 모음. 메모리 통합용 `dream`, 이어받기 가능한 세션 봉인용 `session-seal`, GATE 기반 세션 회고용 `session-retro`, 가치 판정 후 HTML 시각화 변환용 `to-html`, 자율성 다이얼로 체크리스트를 커밋까지 몰고 가는 `task-routine`, 변경의 줄마다 뜻을 비교하는 `meaning-diff`, hook 이 살아서 일하는지 진단하는 `harness-doctor`, task-routine 세션 여럿을 한 topic 으로 병렬 조율하는 `topic-routine`.

[Claude Code](https://docs.claude.com/en/docs/claude-code) 용 skills 모음을 단일 plugin 으로 publish 한 저장소. 각 skill 은 영어판과 한국어판 두 변형으로 제공되어, 실제로 에이전트에게 말하는 언어에 맞춰 깔끔하게 트리거된다.

[English README](README.md)

## 빠른 시작

Claude Code 안에서 이 repo 를 plugin marketplace 로 추가하고 install:

```text
/plugin marketplace add Kwangseok-Seo/skills
/plugin install kwangseok-seo-skills@Kwangseok-Seo/skills
```

또는 skills 디렉토리를 수동 복사:

bash (macOS / Linux / Git Bash):

```bash
git clone https://github.com/Kwangseok-Seo/skills.git
cp -r skills/skills/dream            ~/.claude/skills/dream
cp -r skills/skills/dream-ko         ~/.claude/skills/dream-ko
cp -r skills/skills/session-seal     ~/.claude/skills/session-seal
cp -r skills/skills/session-seal-ko  ~/.claude/skills/session-seal-ko
cp -r skills/skills/session-retro    ~/.claude/skills/session-retro
cp -r skills/skills/session-retro-ko ~/.claude/skills/session-retro-ko
cp -r skills/skills/to-html          ~/.claude/skills/to-html
cp -r skills/skills/to-html-ko       ~/.claude/skills/to-html-ko
cp -r skills/skills/task-routine     ~/.claude/skills/task-routine
cp -r skills/skills/task-routine-ko  ~/.claude/skills/task-routine-ko
cp -r skills/skills/meaning-diff     ~/.claude/skills/meaning-diff
cp -r skills/skills/meaning-diff-ko  ~/.claude/skills/meaning-diff-ko
cp -r skills/skills/harness-doctor     ~/.claude/skills/harness-doctor
cp -r skills/skills/harness-doctor-ko  ~/.claude/skills/harness-doctor-ko
cp -r skills/skills/topic-routine      ~/.claude/skills/topic-routine
cp -r skills/skills/topic-routine-ko   ~/.claude/skills/topic-routine-ko
```

PowerShell (Windows):

```powershell
git clone https://github.com/Kwangseok-Seo/skills.git
Copy-Item -Recurse skills/skills/dream            ~/.claude/skills/dream
Copy-Item -Recurse skills/skills/dream-ko         ~/.claude/skills/dream-ko
Copy-Item -Recurse skills/skills/session-seal     ~/.claude/skills/session-seal
Copy-Item -Recurse skills/skills/session-seal-ko  ~/.claude/skills/session-seal-ko
Copy-Item -Recurse skills/skills/session-retro    ~/.claude/skills/session-retro
Copy-Item -Recurse skills/skills/session-retro-ko ~/.claude/skills/session-retro-ko
Copy-Item -Recurse skills/skills/to-html          ~/.claude/skills/to-html
Copy-Item -Recurse skills/skills/to-html-ko       ~/.claude/skills/to-html-ko
Copy-Item -Recurse skills/skills/task-routine     ~/.claude/skills/task-routine
Copy-Item -Recurse skills/skills/task-routine-ko  ~/.claude/skills/task-routine-ko
Copy-Item -Recurse skills/skills/meaning-diff     ~/.claude/skills/meaning-diff
Copy-Item -Recurse skills/skills/meaning-diff-ko  ~/.claude/skills/meaning-diff-ko
Copy-Item -Recurse skills/skills/harness-doctor     ~/.claude/skills/harness-doctor
Copy-Item -Recurse skills/skills/harness-doctor-ko  ~/.claude/skills/harness-doctor-ko
Copy-Item -Recurse skills/skills/topic-routine      ~/.claude/skills/topic-routine
Copy-Item -Recurse skills/skills/topic-routine-ko   ~/.claude/skills/topic-routine-ko
```

## 제공 Skills

| Skill              | 언어 | 설명                                                                                |
|--------------------|:----:|-------------------------------------------------------------------------------------|
| `dream`            | en   | `~/.claude/memory/` 에 대한 메모리 통합 pass                                        |
| `dream-ko`         | ko   | `dream` 의 한국어 변형                                                              |
| `session-seal`     | en   | 현재 세션을 `<cwd>/.claude/sessions/<제목>.md` 로 Why/How frontmatter 와 함께 봉인  |
| `session-seal-ko`  | ko   | `session-seal` 의 한국어 변형                                                       |
| `session-retro`    | en   | GATE 기반 세션 회고 — 원장 근거로 rule 을 덜어내고, accept 된 것만 발행            |
| `session-retro-ko` | ko   | `session-retro` 의 한국어 변형                                                      |
| `to-html`          | en   | 가치 판정 후 HTML 시각화 변환 (Compare / Tune / Learn 패턴, 토큰 비용 경고 포함)   |
| `to-html-ko`       | ko   | `to-html` 의 한국어 변형                                                            |
| `task-routine`     | en   | 작업 체크리스트를 하나씩 커밋까지 몰고 가는 개발 루프 (자율성 다이얼 포함)          |
| `task-routine-ko`  | ko   | `task-routine` 의 한국어 변형                                                       |
| `meaning-diff`     | en   | 변경의 줄마다 전/후 뜻을 비교 — HTML 리뷰 페이지 또는 PR 본문, 테스트로 뒷받침      |
| `meaning-diff-ko`  | ko   | `meaning-diff` 의 한국어 변형                                                       |
| `harness-doctor`   | en   | hook 이 살아 있는지 진단 — 읽기 전용 진단, 판단 항목은 실험으로, 경고 전달률 측정    |
| `harness-doctor-ko`| ko   | `harness-doctor` 의 한국어 변형                                                     |
| `topic-routine`    | en   | 연관 task 를 herdr 탭의 병렬 task-routine 세션으로, 감시기 스크립트가 조율      |
| `topic-routine-ko` | ko   | `topic-routine` 의 한국어 변형                                                      |

### `dream` 이 무엇을 하는가

`dream` 은 **수동** reflective pass 다. 실행하면 에이전트가:

1. **Orient** — 기존 `MEMORY.md` 인덱스와 topic 파일들의 frontmatter 만 스캔 (본문 전수 read 금지).
2. **Gather signal** — 최근 수정된 1~3 개 transcript 에서 저장 가치 있는 새 정보를 찾는다.
3. **Consolidate** — 새 신호를 기존 topic 파일에 병합, 상대 날짜를 절대 날짜로 변환, 반박된 사실 삭제.
4. **Prune & index** — `MEMORY.md` 를 200 줄 미만으로 유지, 노후 파일 포인터 제거.

세 모드:

| Args     | 범위                                                              |
|----------|-------------------------------------------------------------------|
| (없음)   | 현재 프로젝트 메모리 디렉토리                                     |
| `user`   | `~/.claude/memory/` (cross-project 신호만)                        |
| `all`    | `user` 패스 + 모든 프로젝트 메모리 디렉토리 각각 1회씩            |

### `session-seal` 이 무엇을 하는가

`session-seal` 도 **수동** 이다. 호출하면 (예: `/session-seal`, "이 세션 봉인해줘") 에이전트가:

1. **Locate** — `~/.claude/projects/` 에서 현재 세션의 활성 JSONL transcript 를 찾는다.
2. **Convert** — 동봉된 `convert_transcript.py` 로 읽기 좋은 markdown 으로 변환.
3. **Scan** — 저장 디렉토리의 최근 sealed 스냅샷 3개의 frontmatter 만 스캔해 chain 후보를 본다.
4. **Propose** — Why / How / 파일명 / tags / chain 링크를 한 번의 라운드에 제시하고 사용자 확인을 기다린다.
5. **Write** — `<cwd>/.claude/sessions/YYYY-MM-DD - {짧은 why}.md` 로 봉인 파일을 쓴다. 본문은 원본 대화 그대로.

Why / How 는 미래 세션이 즉시 이어받게 해주는 두 줄 abstraction — `Why` 는 세션의 의도, `How` 는 접근. `continues-why` / `continues-how` 는 그 의도/접근이 이어지는 직전 sealed 스냅샷으로의 옵션 wikilink.

스냅샷을 다른 곳 (예: 개인 위키) 에 두려면 환경변수 `SESSION_SEAL_DIR` 을 설정. 새 세션 시작 시 자동 주입은 단순함을 위해 포함하지 않음 — 원하면 skill 의 "커스터마이즈" 섹션 참조.

### `session-retro` 가 무엇을 하는가

`session-retro` 는 세션을 닫기 전에 도는 **수동** 패스다. 세션 봉인도 함께 쓴다면 `/session-seal` **전**에 돈다. rule 은 매 세션 컨텍스트를 먹으므로, 무엇을 *덜어낼지*를 더할 것만큼 신중하게 정한다. 실행하면 에이전트가:

1. **rule 마다 판정을 기록한다** — 이번 세션에 관련된 rule 과 격리 중인 rule 전부를 작동 / 부분작동 / 미작동(격리 rule 은 무관 포함)으로, 구체 사건과 함께. 동봉된 `ledger.py` 가 CSV 원장에 덧붙인다.
2. **4축 × 2렌즈로 분석하고 이진으로 판정한다** — 잘한 것 / 실수한 것 / 어려웠던 것 / 배운 것, 모두 관찰 가능한 사건에 앵커(**실수 축은 비울 수 없다**). 각 노드는 🟢 후보 아니면 사유가 적힌 `미분류`. 여기까지는 읽지 않아도 되는 작업 텍스트다.
3. **표 두 개를 보인다, 빼기가 먼저** — 빼기 행은 에이전트의 짐작이 아니라 `ledger.py cards` 에서 나온다: 계속 작동하는 rule 은 *격리*(컨텍스트에서 빼고 rule 없이 행동이 유지되는지 관측), 계속 실패하는 rule 은 *고치거나빼기*, 격리 중 실패한 rule 은 *복귀*, 격리를 버틴 rule 은 *보관*, 회고가 거의 건드리지 않는 rule 은 *관련드묾*. 격리·고치거나빼기 행에는 원장에서 평균 rule 대비로 센 확률이 붙는다. 그다음이 더하기 — 신규 rule 과 보강.
4. **사람 GATE 에서 멈춘다** — 번호별로 답한다. 반려·문구 수정도 명시적으로 정당한 결과이고, 반려는 기록돼 같은 제안이 매 회고 다시 올라오지 않는다.
5. **accept 된 것만 실행한다** — rule 파일을 `~/.claude/rules/` · `rules-probation/` · `rules-archive/` 사이에서 옮기고(위치가 곧 상태), rule 은 동봉된 `RULE-FORMAT.md` 를 따라 발행한다(목표 1.5~3K chars).

동봉 파일: `RETRO-FORMAT.md`(출력 형태), `RULE-FORMAT.md`(rule 파일 형태), `ledger.py` 와 테스트(Python 3.8+), `examples/worked-example.md`(실제 회고 1패스 전문). `~/.claude/rules/` 아래 rule 하나 = 파일 하나를 전제로 한다. 원장이 비어 있는 동안은 기준이 없어 확률 제안이 나오지 않고, 판정이 쌓이면서 생긴다. 원장은 영어판이 `~/.claude/session-retro/`, 한국어판이 `~/.claude/session-retro-ko/` 로 따로다 — 판정값이 각 언어로 저장되기 때문이다. 선택: `SESSION_RETRO_DIR` 는 원장 위치, `SESSION_SEAL_DIR` 는 봉인 세션 수, `SESSION_RETRO_CORPUS` 는 세션을 가로지르는 회고 코퍼스(8단계, 기본은 건너뜀).

### `to-html` 이 무엇을 하는가

`to-html` 은 콘텐츠를 **단일 self-contained HTML 파일** 로 변환한다 — 단, *시각화가 실제로 가치를 더할 때만*. 실행하면 에이전트가:

1. **입력 식별** — 파일 경로, 직전 assistant 응답, 붙여 넣은 텍스트를 받는다. 아무것도 주어지지 않으면 한 번만 묻는다.
2. **분류 + 추산** — 콘텐츠를 세 패턴 중 하나로 분류(**Compare** 그리드 비교 / **Tune** 슬라이더로 값 조정 / **Learn** 다이어그램+코드+주의사항 한 페이지), 토큰 크기를 추산하고, HTML 출력이 보통 마크다운 대비 ~5배(Pascal Filiteri 측정) 라는 경고를 띄운다.
3. **Gate** — 가치가 낮거나 어떤 패턴에도 안 맞으면 대안(마크다운 요약 / ASCII 표 / Mermaid 만 / 그대로 진행) 을 제시하고 **사용자 결정을 기다린다.** 조용히 fallback 하지 않는다.
4. **도구 선호 한 번만 묻기** — 기본은 Tailwind CDN (+ 필요 시 Mermaid / Chart.js); 사용자가 명시한 도구셋(예: 오프라인용 inline-only) 우선.
5. **HTML 파일 하나 쓰기** — `<cwd>/.claude/to-html/YYYY-MM-DD-HHmm-{슬러그}.html`. CDN 의존성만, 더블클릭으로 열림. **자동으로 열지 않는다.**

저장 디렉토리는 환경변수 `TO_HTML_DIR` 로 override. 세 패턴과 5배 비용 경고 framing 은 Anthropic / Tariq Sipha 의 공개 가이드에서 직접 가져옴 — 스킬의 "출처" 섹션 참조.

### `task-routine` 이 무엇을 하는가

`task-routine` 은 체크리스트를 받아 각 항목을 **설계 루프 → 구현 루프 → 커밋** 으로 몰고 간다. 첫 실행에서 질문 넷을 하고 config 를 쓴 뒤로는:

1. **프로브** — 실제로 설치된 것(CLI·스킬·에이전트·플러그인)을 매 실행 확인한다. 저장된 능력 목록은 사용자가 뭘 깔거나 지운 순간 썩기 때문이다.
2. **작업 해석** — 교체 가능한 소스 어댑터로: 로컬 마크다운 체크리스트 또는 GitHub 이슈. 어댑터의 `locality`(`local`/`remote`)가 완료 표시를 파일 편집으로 볼지 트래커 쓰기로 볼지를 결정한다.
3. **검토 루프가 붙은 설계** — *독립* 검토자(다른 벤더 CLI → 다른 모델 → 새 컨텍스트)가 plan 을 받되 설계 대화는 절대 받지 않는다. 설계자의 논증을 받아 든 검토자는 검토가 아니라 동의를 돌려준다.
4. **한 루프로 구현** — 구현 → 검증 → 리뷰가 예산 3을 공유하고, 리뷰는 검증이 통과한 뒤에만 돈다. 정리는 출구에, 루프를 2회 이상 돈 경우에만 나타난다.
5. **커밋하고 거기서 멈춘다.** push·PR·머지·회고는 하지 않는다.

핵심은 **자율성 다이얼** 이다: `manual` / `assisted`(기본) / `auto`. 무인 실행은 *레벨이 허용* **∧** *위험 등급이 auto-eligible* 일 때만 성립한다. 네 부류는 `auto` 를 포함한 모든 레벨에서 묻는다 — 밖으로 나가는 행위, 파괴적 로컬 작업, 트래커 쓰기, 그리고 security 5신호. 그리고 **검사 자체를 돌릴 수 없으면 통과가 아니라 정지다.**

모든 추천·선택·결과는 결정 로그에 각각 한 줄로 append 된다(제자리 수정 없음). `task-routine report` 가 그 로그를 결정 지점별 성적표로 바꾸는데, 동의율은 **사람이 답한 결정만** 세고 계산한다 — 무인 실행된 것을 넣으면 "자동화했으니 자동화해도 됐다" 를 증명하는 분석이 된다. 다이얼을 올리는 것은 언제나 사용자의 몫이다.

상태 디렉토리는 `TASK_ROUTINE_DIR` 로 override. 상태를 repo 밖에 두는 것은 의도다 — 무인 실행이 자기 로그를 커밋할 수 있으면 안 된다.

### `meaning-diff` 가 무엇을 하는가

diff 는 글자가 바뀐 줄을 보여 준다. 리뷰어에게 필요한 것은 **뜻**이 바뀐 줄이고, 그중엔 글자가 그대로인 줄도 있다: 안 바뀐 `return` 위에 새 가드가 생기면 그 `return` 이 언제 실행되는지가 바뀌지만, 그 `return` 은 diff 에 나오지 않는다. `meaning-diff` 는 바뀐 함수를 행으로 다시 짓고 줄마다 전/후 문장을 하나씩 적은 뒤, 모든 행에 두 축으로 태그를 붙인다:

| | 뜻 동일 | 뜻 변경 |
|---|---|---|
| 후에만 / 전에만 있음 | — | `신규` / `삭제` |
| 글자 동일 | `동일` | **`★ 글자 동일·뜻 변경`** |
| 글자 변경 | `글자만 변경` | `변경` |

여기에 diff 만으로는 옳고 그름이 정해지지 않는 행에 `⚠` 를 단다. 각 태그는 전 코드, 후 코드, 최대 세 개의 변이 코드에 돌린 테스트로 뒷받침한다; 돌리지 않은 태그는 *(추정)* 으로 찍고, 매개변수가 없어서 난 전 코드 실패는 증명이 아니라 약한 증거로 부른다.

| 모드 | 누구를 위해 | 출력 |
|---|---|---|
| `review <대상>` (기본) — 커밋, 범위, 브랜치, `#PR` | 남의 변경을 읽는 리뷰어 | 단일 HTML 페이지: 범위, 줄 의미 diff, 경로 그림, diff 밖의 맥락, 테스트 행렬, 작성자에게 물을 것 |
| `pr [<base>]` | PR 을 여는 작성자 | GitHub PR 본문 Markdown: `동일` 이 아닌 행만, 그림, 테스트 행렬, *묻기 전에 답함*; 게시와 테스트 커밋은 각각 따로 승인 |

트레이딩 봇의 "세 번째 진입가 아래에선 청산하지 않는다" 가드에서, 첫 시제품은 포지션 조회가 DB 오류 때 `[]` 를 돌려줘 DB 가 흔들리는 바로 그 순간 가드가 스스로 꺼진다는 것을 찾았다 — 조용한 폴백을 고정한 테스트가 뒷받침하는 ⚠ 행이다. 같은 커밋에 스킬을 시험 실행해 보니 두 곳에서 시제품보다 나아갔다: ★ 행을 안 바뀐 호출부를 통해 확인했고(매개변수 부재 에러가 아니라 옛 코드의 단언 실패), `elif` 에서 중첩 `if` 안으로 옮겨지기만 한 `close_all()` 호출을 잡았다 — 파이썬에선 진짜 `변경` 행인데 `git diff -w` 는 안 바뀐 것으로 보고한다.

### `harness-doctor` 가 무엇을 하는가

hook 은 결정론적이지만 죽거나 어긋나면 조용하다: 예외를 `exit 0` 으로 삼킨 hook, 아무도 안 채우는 환경변수를 읽는 hook, 집행하는 rule 과 다른 문턱으로 울리는 경고, hook 문구를 복제해 세는 계기판 — 모두 정상 출력과 exit 0 을 낸다. `harness-doctor` 는 hook 을 실행하지 않는 읽기 전용 스크립트로 시작해(hook 소스 정적 분석, transcript 의 `hook_non_blocking_error` 집계, 환경 프로브), 판단이 필요한 항목은 작은 실험으로 확정하고, 경고형 hook 이 사용자에게 닿는지 transcript 에서 재며, 고치기는 항목마다 승인받은 것만 한다.

한 머신의 두 대상에 돌려 가며 만들었다. 두 번째 대상인 프로젝트 hook 이 첫 대상에선 필요 없던 점검 다섯 개를 더했고, repo 다섯 개가 공유하는 SessionEnd hook 이 오류를 stderr 에 찍고 exit 0 으로 끝나 아무도 본 적이 없다는 것, 포매터 hook 이 읽던 `$CLAUDE_TOOL_INPUT` 이 실험해 보니 늘 비어 있어 그 hook 이 한 번도 돈 적이 없다는 것을 찾았다. 점검 항목과 그 출처는 스킬 안의 `CHECKS.md` 에 있다.

### `topic-routine` 이 무엇을 하는가

`topic-routine` 은 연관된 task 여럿 — 한 repo 안이거나, API·이벤트 계약으로 이어진 여러 repo 에 걸친 — 을 병렬 `task-routine` 세션으로 돌린다. 세션마다 herdr 터미널 탭 하나이고, 사람이 보는 master 세션 하나가 조율한다. 세션이 subagent 가 아니라 터미널이라 hard stop 질문이 사람에게 바로 오고, master 는 그 질문에 답하지 않는다. 함께 실린 감시기 스크립트(파이썬, 의존성 없음)가 기계적인 일을 한다: 세션을 최대 셋까지 열고, 5초마다 살피고, 충돌하는 상류의 task 전문과 diff 를 하류 세션에 보내고, 계약 짝 사이에 인터페이스 diff 를 중계하고, 상류가 커밋하면 하류에 *합치기 작업*을 준다 — 그 작업은 task-routine 자신의 설계·verify·리뷰·커밋을 거친다. 사람이나 master 가 할 일(질문, 죽은 세션, 커밋 없는 상류)이 생기면 사유 코드로 끝나고, master 는 처리한 뒤 다시 띄운다. 마지막은 repo 별 통합 브랜치와, 모든 repo·task 를 한 번에 보는 교차 리뷰다. blocking 지적은 제공 쪽부터 새 task 로 돌려보낸다.

herdr(`hc`)와 checkpoint 에 `pending_stop` 을 기록하는 `task-routine` 이 필요하다. 스킬의 규칙은 모두 충돌하도록 만든 장난감 과제의 실측에서 왔다(각 1~3회, `references/evidence.md`): 합치기를 task 로 주자 수용 16/16 을 세 번 지키며 merge 때문의 질문이 0이었고, "합쳐라" 메시지는 매번 질문 하나를 낳았다. 인터페이스 diff 중계는 두 서비스의 계약을 조율 없는 6/13 에서 13/13 으로 올렸다.

## 왜 ko / en 을 따로 분리했나?

skill 은 `description` 키워드로 트리거된다. 한 SKILL.md 에 두 언어를 같이 넣으면 prompt 비용이 두 배가 되고 매칭도 흐려진다. description 이 분리된 두 skill 로 두면 각 언어에서 깔끔하게 트리거되고 유지보수도 쉽다. 영어판 (`dream`) 이 **ground truth** 이고, 한국어판 (`dream-ko`) 은 그 미러다. 양쪽은 항상 동기화되어야 한다 — [docs/adding-a-skill.md](docs/adding-a-skill.md#kken-sync-rules) 참조.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md), [docs/adding-a-skill.md](docs/adding-a-skill.md) 참조.

## License

[MIT](LICENSE) © Kwangseok-Seo
