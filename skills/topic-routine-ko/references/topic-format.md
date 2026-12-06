# topic-format — 감시기가 읽고 쓰는 파일

> `topic.json` 을 쓸 때, 이벤트를 정할 때, 감시기가 한 일을 읽을 때 본다.

## 배치

```
<topic-dir>/topic.json          master 가 사람의 결정과 함께 쓴다
<topic-dir>/tasks/<id>.md       각 task 전문 — 첫 줄이 체크리스트 항목이 된다
<topic-dir>/watch.json          감시기 상태. 감시기만 쓴다(resolve 도 스크립트를 거친다)
<topic-dir>/events.log          감시기가 한 모든 일, 한 줄씩, 추가만
<topic-dir>/resolutions.jsonl   사람의 선택. `resolve` 가 덧붙이고 감시기가 적용한다
<topic-dir>/messages/NNN-<terminal>.md   보낸 모든 메시지 원문
<topic-dir>/state/<task>/       그 task 세션들의 TASK_ROUTINE_DIR (config.json, 결정 기록, checkpoint)
<repo>-topic-<id>/<task>/       task 의 worktree, 브랜치 topic/<id>/<task>
<repo>-topic-<id>/integrate/    `integrate` 가 만든다, 브랜치 topic/<id>/integrate
```

## topic.json

```jsonc
{
  "version": 1,
  "id": "a1206",                    // a-z 0-9 1~10자. 터미널 이름이 tp<id>-<task> 라 topic 마다 달라야 한다
  "auto": true,                     // 결정 6 — 사람이 명시적으로 고른 것. 필수
  "model": "claude-opus-5-5",       // 모든 세션에 넘긴다(master 것을 물려받지 않는다)
  "effort": "medium",
  "max_open": 3,                    // 사람이 정한 동시 세션 상한
  "poll_seconds": 5, "detect_seconds": 20, "stall_minutes": 15,
  "repos": {
    "warehouse": {
      "path": "/abs/path/to/repo",
      "base": "main",               // 이 repo 의 모든 task 가 시작하는 곳(기본 HEAD), 한 번 해석
      "verify": "python -m pytest -q", // 결정 5 — 사람이 승인한 해석된 원문 그대로
      "verify_files": ["conftest.py"], // 그 명령이 실행하는 repo 파일. 이것을 바꾼 task 에는 승인 전까지 감시기가 verify 를 안 돌린다
      "semantic_check": true,       // 깨끗한 merge 에 verify 를 돌려 "합쳐지지만 테스트 실패" 를 잡는다(기본 true)
      "verify_timeout": 600,
      "diff_exclude": ["tests"],    // 세션에 보내는 diff 에서 뺄 경로(기본 ["tests"])
      "worktrees": "/abs/path"      // 선택. 기본 <path>-topic-<id>
    }
  },
  "tasks": [
    {"id": "T1", "repo": "warehouse", "text": "tasks/T1.md"},
    {"id": "T2", "repo": "warehouse", "text": "tasks/T2.md"},
    {"id": "F1", "repo": "warehouse", "text": "tasks/F1.md",
     "from": "topic/a1206/integrate", // 선택: 시작 커밋 대신 이 ref 에서 시작(수정 task)
     "after": ["T2"],                 // 선택: 이 task 들이 완료된 뒤에만 시작(제공 쪽 수정 뒤의 호출 쪽 수정)
     "read": ["/abs/provider/folder"]} // 선택: 세션이 worktree 밖에서 읽어도 되는(쓰지는 않는) 폴더
  ],
  "pairs": [
    {"up": "T1", "down": "T2"}        // 같은 repo -> 합치기 쌍, 다른 repo -> 계약 쌍(X2 중계)
  ]
}
```

아무것도 시작하기 전에 확인한다(아니면 exit 20): `id`, `auto` 가 boolean, `max_open` 이 1 이상의 정수, 모든 repo 에
`verify` 가 있고 폴더다, task id 는 A-Z a-z 0-9 1~8자이고 대소문자를 무시해도 겹치지 않는다, 본문이 있다, topic 이
시작하기 전에 task 브랜치가 이미 있지 않다, 쌍은 아는 task 이고 순환하지 않는다, 같은 repo 상류는
(계약 묶음째로) 하류보다 앞선다, 계약 묶음이 `max_open` 안에 든다, `after` 는 앞을 가리킨다, 모든 repo 가 Claude Code
에서 신뢰됐다.

감시기를 다시 띄우기 사이에 `topic.json` 에 task 와 쌍을 덧붙일 수 있다(4단계 수정 task). `watch.json` 은 고치지 않는다.

## 터미널 이름

task 의 첫 세션은 `tp<id>-<task>`, 합치기 작업은 `-m<n>`, relaunch 는 `-r<n>`. 감시기는 `tp<id>-` 로 시작하는 살아 있는
herdr 터미널을 자리로 세므로, 그 접두로 네 터미널을 띄우지 않는다.

## 이벤트

이벤트마다 id 와 함께 한 번 보고된다. `resolve <topic-dir> <id> <choice>` 는 사람의 선택을 `resolutions.jsonl` 에
덧붙이고(이벤트·선택이 맞지 않거나 기다리는 선택이 이미 있으면 exit 4), 감시기가 다음 poll 이나 시작 때 적용한다.
`unreadable`·`stalled` 이벤트는 세션이 회복되면 스스로 닫힌다.

| Id | 코드 | 선택 | 효과 |
|---|---|---|---|
| `blocked:<terminal>:<n>` | 10 | — (사람이 탭에서 답한다) | 세션이 blocked 가 아니게 되면 스스로 닫힌다 |
| `prose:<terminal>:<hash>` | 10 | — | `pending_stop` 은 있는데 열린 질문 없이 멈췄다: 사람이 탭에서 답한다 |
| `dead:<terminal>` | 11 | `relaunch` · `drop` | relaunch: 같은 worktree·상태 폴더에서 `--resume` 으로 새 세션. drop: task 를 포기(합치기 작업을 drop 하면 그 쌍은 skip) |
| `nocheckpoint:<terminal>` | 11 | `relaunch` · `drop` | 위와 같되 relaunch 는 새로 시작한다: 이어 갈 checkpoint 가 없다 |
| `unreadable:<terminal>:<n>` | 11 | `ack` · `drop` | ack: 계속 본다 |
| `stalled:<terminal>:<t>` | 11 | `ack` · `drop` | ack: 정체 타이머를 다시 잰다. 정체 = 안 끝났고, blocked 아니고, 턴이 끝났고, checkpoint·HEAD·파일·턴 수가 `stall_minutes` 동안 그대로 |
| `uncommitted:<terminal>` | 11 | `ack` · `drop` | worktree 에 미커밋 변경을 남기고 끝났다. ack: 사람이 처리했다(세션에게 커밋하게 했거나 치워 뒀다). 그 뒤 세션을 종료한다 |
| `verifyfile:<task>:<hash>` | 11 | `ack` | task 가 `verify_files` 파일을 바꿨다. ack 전까지 그 task 가 낀 merge 는 텍스트 충돌만 본다. 다음 변경은 새 이벤트 |
| `nocommit:<up>><down>` | 12 | `skip` | 그 쌍은 합치기나 확정 알림 없이 간다 |
| `unfinished:<up>><down>` | 12 | `proceed` · `skip` | 결정 3, 두 종류 쌍 모두: proceed = 그래도 합치기 작업을 연다 / 확정 알림을 보낸다. skip = 안 한다(합치기 쌍은 `integrate` 에서 충돌 예상). topic 중단은 여기 선택지가 아니라 master 의 몫 |
| `mergeunfinished:<up>><down>:<n>` | 12 | `accept` · `retry` | 합치기 작업이 합쳤지만 `capped`/`unverified`/`skipped` 로 끝났다. accept 면 합친 것으로 친다 |
| `mergemissing:<up>><down>:<n>` | 12 | `retry` · `skip` | retry: 합치기 작업을 한 번 더 |
| `inferred:<up>><down>` | 12 | `merge` · `skip` | merge: 그 쌍을 선언된 것처럼 다룬다 |
| `stuck` | 13 | — | 모든 것이 기다리는 미정 이벤트를 적는다 |

돌고 있는 세션에 `drop` 을 고르면 그 세션을 끝낸다 — 사람이 그 task 를 포기하기로 했다.

## 끝남 판정

checkpoint 는 세션 상태 폴더의 `*/run-*.json` 중 세션이 뜬 시각 이후에 고쳐진 파일에서 **파일 수정 시각**이 가장 늦은
것이다. (task-routine 의 `--resume` 은 파일 이름으로 최신을 고르지만, 감시기는 그럴 수 없다 — 합치기 작업 세션이
상태 폴더를 재사용해서 이전 실행의 checkpoint 가 이미 거기 있다.)

| checkpoint | 판정 |
|---|---|
| 뜬 뒤로 없음 | 아직 시작 전(살아 있음) · `nocheckpoint`(종료됨) |
| JSON 이 아님, `units`/`pending_stop`/`pending_completions` 없음, 모르는 상태, unit 없음 | 못 읽음 — 닫힌 쪽으로 |
| `pending_stop` 이 null 아님 | 사람을 기다림 |
| `pending` unit 이 있거나 `pending_completions` 가 비지 않음 | 진행 중 |
| 그 밖 | 끝남 — herdr 가 blocked 아님, 턴 끝이 2 poll 연속, 15초 동안 보낸 것 없음, 기다리는 메시지 없음, (계약 호출 쪽이면) 제공 쪽 확정 알림이 정리됨, worktree 가 깨끗하거나 `uncommitted` 이벤트를 ack 함, 이 모두일 때 종료 |
