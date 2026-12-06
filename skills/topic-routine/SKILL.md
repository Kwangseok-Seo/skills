---
name: topic-routine
description: "Runs a topic — several related tasks, in one repo or across repos linked by an API or event contract — as parallel task-routine sessions in herdr terminals, from one master session the person watches. A bundled watcher script launches the sessions (at most 3 open), polls them every 5 seconds, tells a downstream session the rules and diff of a conflicting upstream, relays interface diffs between contract partners, gives a downstream a merge task once its upstream has committed, and exits with a reason code whenever the person or the master has to act. Questions stay between each session and the person; the master never answers them. Ends with an integration branch per repo and one cross review over every repo and task. Use when the user says: 'topic routine', 'run these tasks in parallel', 'coordinate several task-routine sessions', 'these tasks touch the same files', 'tasks across services with a shared API'."
argument-hint: "<task files or a description of the tasks> [--auto]"
---

# topic-routine — several task-routine sessions, coordinated as one topic

You are the **master**: the one session the person watches. Each task runs as its own `task-routine` session in a
herdr terminal (its own tab), so its questions reach the person directly. Between those sessions you do only what the
measurements below showed to work: pass an upstream's **full task text and diff** to a downstream that conflicts with
it, give the downstream a **merge task** once the upstream has committed, and relay **interface diffs** between tasks
linked by a contract. The mechanical part — polling, detecting, sending, ending finished sessions, the queue — is the
**watcher script**, not you: a session cannot wake itself every 5 seconds, and a long run inside a tool call dies when
that call expires.

Why each rule is here, with the runs behind it: [references/evidence.md](references/evidence.md). The files the
watcher reads and writes, and every event and choice: [references/topic-format.md](references/topic-format.md).
Most numbers come from 1–3 runs on toy suites; they show a direction, not a rate.

## Prerequisites

- **herdr** with its `hc` command, and the master running inside a herdr terminal. Sessions are herdr terminals, never
  subagents: a subagent has no question tool, so task-routine's hard stops could not reach the person.
- **task-routine** with the answer-provenance clause (a `[master]` message is information, never an answer) and the
  checkpoint field `pending_stop`. The watcher reads that field; without it every checkpoint is unreadable.
- git with `merge-tree --write-tree` (2.38+), Python 3.12+.
- Every repo opened once in Claude Code and trusted. Worktrees follow their repo's trust; the watcher refuses an
  untrusted repo rather than leave a session stuck at the trust dialog, which only a person may answer.
- Recommended: a hook that refuses `hc send` / `hc keys` / `hc interrupt` to a blocked terminal, for your own commands.

## What the master always keeps

- **Every message to a session starts with `[master]`.** The watcher adds it; never send one by hand. task-routine
  tells the master from the person by this prefix alone — unlabelled text is read as the person's answer.
- **No words that read as approval** ("commit", "proceed", "approved"). Facts, and what has become final. A notice that
  said "commit it" was once recorded as the person's approval of a hard stop.
- **Never type into a blocked session.** Its question is the person's. Do not answer it, summarise it, or recommend.
- **Do not design or implement for a session, and do not commit work it left uncommitted** — that skips its hard
  stops and decision log. Leftover work goes to the person.
- Decisions a session logs after a master message carry `manual_intervention: true`. Do not use them to raise its dial.

## 0. Start — what the person decides

Ask once, in one message, with what you resolved shown verbatim:

| Decision | What you show | Recorded in |
|---|---|---|
| The tasks | each task's full text (a file per task) and its repo | `tasks/<id>.md` |
| Verify command per repo (decision 5) | the **resolved command text and where it came from**; if it runs a repo file (`package.json`, `Makefile`, a script, `conftest.py`), name those files — a change to one means asking again. The watcher runs this command too (on merged snapshots), and stops doing so for a task that changes a named file until the person approves | `repos.<r>.verify`, `repos.<r>.verify_files` |
| `--auto` (decision 6) | yes or no, nothing pre-selected. Every command line and config is written by you, so this choice is the only thing standing for "the person chose unattended". Every measured run used `--auto`; without it, how many questions come and whether 3 open sessions is still the right cap are not measured — say so | `auto` |
| Merge tasks (decision 1) | the same-repo pairs from step 1: "may each downstream get a task to merge its upstream" — an assignment of work, not the answer to any hard stop | `pairs` |
| Model and effort | yours, passed on (sessions do not inherit `/model` or effort) | `model`, `effort` |

Resuming a stopped session is **not** automatic: when one stops and offers `--resume`, tell the person and do nothing.
If they ask at the start for sessions to be continued without asking, follow
[references/resume.md](references/resume.md) — its conditions are designed, not measured.

## 1. Pair the tasks

Put **the same two tests** to every pair of tasks, same repo or not:

- **Files:** predict each task's changed files (the one-line scan task-routine's Phase 1 does). Do they overlap?
  Always false across repos.
- **Contract:** does one task's text call, or provide, a function, service, API, message or event of the other? Calls
  happen inside one repo too. Files alone miss contract-linked pairs (measured: 6/13 with no coordination, every repo
  green).

Either true → a pair. **Upstream** = the providing side when one calls the other; otherwise the earlier task. Each calls
the other → ask the person which side provides. Order `tasks` so every upstream (with its contract partners) comes
before its downstream: the queue opens tasks strictly in that order. A wrong prediction is caught anyway — the watcher
runs conflict detection on **every** pair in a repo, and a conflict between tasks you did not pair becomes event
`inferred`: the later task gets the same conflict message a declared pair gets (the earlier task's full text,
rules included), and assigning it a merge task waits for the person. Not measured: no experiment had an unpaired
conflict.

## 2. Start the watcher

Write `<topic-dir>/topic.json` and `<topic-dir>/tasks/<id>.md` (format: references/topic-format.md). `<topic-dir>` is
`$TOPIC_ROUTINE_DIR/<id>`, else `~/.claude/topic-routine/<id>`. Then, **in the background** (a background shell, never
a foreground call or a monitor that expires):

```
python -X utf8 <this skill>/scripts/topic_watch.py watch <topic-dir>
```

It checks the config, the repos' trust and the verify command on each repo's base (in a scratch copy) before anything
starts. Per task it makes a worktree beside the repo (`<repo>-topic-<id>/<task>`, branch `topic/<id>/<task>`), a tab
that does not take the focus, a git-ignored `TODO.md` holding the task and its rules, a state folder with the approved
verify command, and `claude --model … --effort … "/task-routine --source=TODO.md [--auto]"`. At most `max_open` (3)
sessions are open; a contract group takes its seats together or not at all; seats are counted by asking herdr, so a
dead session frees its seat and a finished-but-held one keeps it.

**A session is finished** when its newest checkpoint written since it started (by file time) has no `pending` unit,
`pending_stop` is `null`, `pending_completions` is empty, and herdr does not show it blocked — then its turn must have
ended twice in a row with nothing sent to it for 15 s. Only then does the watcher end it — and not if its worktree
holds uncommitted changes: those go to the person (event `uncommitted`), never into a commit made for it. A turn
ending (`done`) alone means nothing: it also shows while a review runs in the background.

**A semantic conflict** is a merge of two snapshots that fails verify while **each side passes alone**. The
experiments tested the merge only; the extra condition is there because a task-routine session writes its tests
first, and a red snapshot would otherwise read as a conflict with whatever runs beside it. Each check runs the
verify command inside the poll loop: with a slow test suite, polls wait for it (not measured on a real suite; set
`semantic_check: false` for a repo whose suite takes minutes, and only textual conflicts are detected there).

## 3. When the watcher exits

Each exit prints `EVENT <code> <id> | <reason>` lines; the watcher never reports the same event twice. Choices are
recorded with `topic_watch.py resolve <topic-dir> <event-id> <choice>` — it only appends to `resolutions.jsonl`, and
the watcher applies it (a running one within a poll), so you can restart first and resolve when the person answers.

| Code | Meaning | What you do |
|---|---|---|
| 0 | every task finished or dropped, every pair settled | step 4 |
| 10 | a session waits for the person (blocked, or asked in prose) | restart at once, then tell the person which tab. Several at once: **one table**, each session's question **copied verbatim**, the tab named, a question spanning two tabs marked as such — no summary, no recommendation (the measured table was one the master had summarised; the verbatim one is not measured) |
| 11 | a session ended unfinished or with no checkpoint (`relaunch` / `drop`); its checkpoint is unreadable or it stalled (`ack` / `drop`); it finished with **uncommitted changes** (`ack` once the person has dealt with them / `drop`); it changed a file the verify command runs (`ack` once the person has seen the diff) | restart at once, show the person the line and its choices, `resolve` their answer |
| 12 | a pair needs a decision: upstream finished **without a commit** (`skip`); upstream committed but ended `capped`/`unverified`/`skipped`, decision 3 (`proceed` — merge it, or send the final notice — / `skip`, expect a conflict at the end / stop the topic); merge task ended without merging (`retry` / `skip`); merge task merged but ended `capped`… (`accept` / `retry`); unpaired conflict (`merge` / `skip`) | restart at once, ask the person, `resolve` |
| 13 | nothing runs and nothing can start until the listed events are resolved | resolve them, **then** restart |
| 20 | `hc`, herdr, git or the verify command failed, or the config is wrong. Events printed above the error line are real and already reported | **stop coordinating**, tell the person, restart only once it is fixed |
| 1, 2 | the watcher itself crashed | tell the person; `events.log` has what it did last |

`resolve` exits 4 when the event is unknown, already resolved, already has a choice waiting, or the choice is not one
of its own.

What the watcher sends, so you can tell the person: on a conflict between two same-repo tasks — the facts, the
upstream's **full task text** and its diff (every time the conflict changes, at most 5); for a contract pair — each
side's interface diff to the other when it changes (at most 5 each way), and once the provider has committed and
finished, its final diff as **a notice of fact, not an approval**. The caller is kept open until that notice is out.
A message to a blocked session is held; the status is asked again right before each send.

**Merges (decision 1 (d)).** When an upstream has finished with a commit and its downstream has finished too, the
watcher puts one item into the downstream's checklist — "merge `topic/<id>/<up>`@sha and apply the upstream's rules",
with the upstream's full text — and starts a new task-routine session in the same worktree and state folder. The merge
and its conflict resolution go through design, verify, review and commit like any task. When that session finishes,
the watcher checks the upstream commit is in the downstream branch, and that the session ended `done`; otherwise
event 12. One merge session per worktree at a time. Measured 3/3: acceptance 16/16 and no question caused by the merge.

**Stopped by the person.** If the person answers a hard stop with "stop", the session sits with a `pending` unit and
no question open. The watcher sees that as `stalled` after `stall_minutes` (the design read the stop choice from the
session's `decisions.jsonl` instead; neither is measured).

## 4. Finish: integrate, cross-review, fix (decision 4)

1. `topic_watch.py integrate <topic-dir>` — per repo, a worktree `…/integrate` on branch `topic/<id>/integrate`
   from the base, every committed task branch merged upstream first, then the verify command. Exit 14 when a merge
   conflicts or verify fails. **Do not resolve a conflict here**: report it and give it to a fix task (below). Repos
   linked only by contract have nothing to merge; each is verified on its own.
2. **Cross review — one reviewer over everything.** Give one reviewer subagent every repo's final state (integration
   worktree, or the task branch where a repo has one task) and every task's full text, and ask: *"Do each task's
   requirements and rules hold across the whole merged result? Do the points where the tasks meet — signatures, paths,
   parameters, response shapes — agree? For each finding give severity (blocking / minor / boundary), the task, and
   `where` (file)."* One reviewer over all repos found 4/4 cross-repo contract breaks, with no false alarm on runs
   that passed; reviewing each repo alone found 2/4.
3. **After the review:**
   - minor → into the report, not fixed. **boundary** (how far a rule reaches is a reading) → ask the person; if
     their answer is "it covers that", treat it as blocking.
   - blocking → a **fix task in the repo of `where`** (not the finding's `task`: the code to change can sit in the other
     repo). Write the finding verbatim and the related tasks' full texts into a new `tasks/<F>.md`; add the task to
     `topic.json` with `from` (the branch to fix — the integration branch for a same-repo finding, the task branch
     otherwise) and, for a caller, `read` (the provider's folder, read only), then restart the watcher. Do not send
     "fix it" to a session: that skips the cycle.
   - across repos: **provider first**; the caller's fix gets `"after": ["<provider fix>"]` so it reads the fixed code.
     Fixed at the same time, the two sides moved to each other's old code (0/2); in order, 2/2 where both sides had a
     finding (4/4 counting two runs whose finding was on one side only, so order did not arise).
   - same repo: one fix task on the integration result.
   - **Review again** with the same question after the fixes. Blocking left → the person (a second round is not
     measured). Then `integrate` once more.
4. The person approves moving `main` to the integration branch. You never push, merge to `main`, or open a PR.

## 5. Report

Per session, its task-routine summary; the messages the watcher sent (`<topic-dir>/messages/`); the blocked and
other events with how each was resolved (`topic_watch.py status`); the integration and review results; and what is
left for the person.

## Never

- ❌ Run a task as a subagent, or the watcher inside a call that can expire
- ❌ Answer, summarise or pre-empt a session's question, or type into a blocked session
- ❌ Send a session anything yourself: the watcher's templates are what was measured, with the `[master]` prefix.
  The one exception is continuing a stopped session when the person asked for it at the start —
  [references/resume.md](references/resume.md), keys typed only under its five conditions
- ❌ Tell a session to merge, commit or fix; give it a task instead
- ❌ Commit what a session left uncommitted, push, merge to `main`, or open a PR
- ❌ Pre-write a verify command the person has not seen, or turn on `--auto` without their choice
- ❌ Use the turn-end `done` as "finished"

## Not measured

Said here so they are not read as established: the checkpoint-based "finished" (the experiments ended sessions on
turn-end plus quiet); the stall timer (15 min) and using it for a person's "stop"; inferred pairs and the message
they get; "each side passes alone" before a semantic conflict, and verify running inside the poll loop; the
`uncommitted` and `verifyfile` checks; the English wording of the messages (measured in Korean); a repo that already
tracks `TODO.md` (the checklist then lives in the state folder); running without `--auto`; the verbatim question
table; continuous resume; a chain of three or more tasks and a task with two upstreams; whether the merge task asks
again when the upstream carries a security signal; 3 open sessions **with** coordination (3 were measured without
it); same-repo fixes as tasks; a second review round. The watcher adds `TODO.md` to the repo's `.git/info/exclude`
(shared by all its worktrees, the main one included) and leaves it there.
