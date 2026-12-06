# topic-format — the files the watcher reads and writes

> Read when writing `topic.json`, resolving an event, or reading what the watcher did.

## Layout

```
<topic-dir>/topic.json          written by the master, with the person's decisions
<topic-dir>/tasks/<id>.md       each task's full text — the first line becomes the checklist item
<topic-dir>/watch.json          the watcher's state; only the watcher writes it (resolve goes through the script)
<topic-dir>/events.log          everything the watcher did, one line each, append-only
<topic-dir>/resolutions.jsonl   the person's choices, appended by `resolve`, applied by the watcher
<topic-dir>/messages/NNN-<terminal>.md   every message sent, verbatim
<topic-dir>/state/<task>/       TASK_ROUTINE_DIR of that task's sessions (config.json, decision log, checkpoints)
<repo>-topic-<id>/<task>/       the task's worktree, branch topic/<id>/<task>
<repo>-topic-<id>/integrate/    made by `integrate`, branch topic/<id>/integrate
```

## topic.json

```jsonc
{
  "version": 1,
  "id": "a1206",                    // 1-10 of a-z 0-9; terminals are tp<id>-<task>, so it must be unique per topic
  "auto": true,                     // decision 6 — the person's explicit choice; required
  "model": "claude-opus-5-5",       // passed to every session (they do not inherit the master's)
  "effort": "medium",
  "max_open": 3,                    // the person's cap on open sessions
  "poll_seconds": 5, "detect_seconds": 20, "stall_minutes": 15,
  "repos": {
    "warehouse": {
      "path": "/abs/path/to/repo",
      "base": "main",               // where every task of this repo starts (default HEAD), resolved once
      "verify": "python -m pytest -q", // decision 5 — the resolved text the person approved, verbatim
      "verify_files": ["conftest.py"], // repo files that command runs; a task changing one stops the watcher's verify runs on it until approved
      "semantic_check": true,       // run verify on clean merges to catch "merges, but tests fail" (default true)
      "verify_timeout": 600,
      "diff_exclude": ["tests"],    // paths left out of the diffs sent to sessions (default ["tests"])
      "worktrees": "/abs/path"      // optional; default <path>-topic-<id>
    }
  },
  "tasks": [
    {"id": "T1", "repo": "warehouse", "text": "tasks/T1.md"},
    {"id": "T2", "repo": "warehouse", "text": "tasks/T2.md"},
    {"id": "F1", "repo": "warehouse", "text": "tasks/F1.md",
     "from": "topic/a1206/integrate", // optional: start from this ref instead of the base (fix tasks)
     "after": ["T2"],                 // optional: start only once these are complete (a caller's fix after the provider's)
     "read": ["/abs/provider/folder"]} // optional: folders outside its worktree the session may read, never write
  ],
  "pairs": [
    {"up": "T1", "down": "T2"}        // same repo -> a merge pair; different repos -> a contract pair (X2 relay)
  ]
}
```

Checked before anything starts (exit 20 otherwise): `id`, `auto` is a boolean, `max_open` is a whole number ≥ 1,
every repo has `verify` and is a folder, task ids are 1-8 of A-Z a-z 0-9 and unique even ignoring case, texts exist,
no task's branch exists before the topic starts it, pairs name known tasks and form no cycle, a same-repo
upstream (with its contract group) comes before its downstream, a contract group fits in `max_open`, `after` points
backwards, and every repo is trusted in Claude Code.

You may append tasks and pairs to `topic.json` between runs of the watcher (fix tasks in step 4). Do not edit
`watch.json`.

## Terminal names

`tp<id>-<task>` for a task's first session, `-m<n>` for a merge task, `-r<n>` for a relaunch. The watcher counts
seats as live herdr terminals starting with `tp<id>-`, so do not start terminals of your own with that prefix.

## Events

Each event is reported once, with an id. `resolve <topic-dir> <id> <choice>` appends the person's choice to
`resolutions.jsonl` (exit 4 if the event or choice is not valid, or a choice already waits); the watcher applies it at
its next poll or start. An `unreadable` or `stalled` event closes itself when the session recovers.

| Id | Code | Choices | Effect |
|---|---|---|---|
| `blocked:<terminal>:<n>` | 10 | — (the person answers in the tab) | closes itself when the session is no longer blocked |
| `prose:<terminal>:<hash>` | 10 | — | the session stopped with `pending_stop` set but no question open: the person answers in the tab |
| `dead:<terminal>` | 11 | `relaunch` · `drop` | relaunch: a new session in the same worktree and state folder with `--resume`; drop: the task is given up (a dropped merge task skips its pair) |
| `nocheckpoint:<terminal>` | 11 | `relaunch` · `drop` | as above, but relaunch starts afresh: there is no checkpoint to resume |
| `unreadable:<terminal>:<n>` | 11 | `ack` · `drop` | ack: keep watching |
| `stalled:<terminal>:<t>` | 11 | `ack` · `drop` | ack: restart the stall timer. Stalled = not finished, not blocked, turn ended, and checkpoint, HEAD, files and turn count unchanged for `stall_minutes` |
| `uncommitted:<terminal>` | 11 | `ack` · `drop` | finished with uncommitted changes in its worktree. ack: the person has dealt with them (had the session commit, or set them aside); the session is then ended |
| `verifyfile:<task>:<hash>` | 11 | `ack` | the task changed a `verify_files` file; until ack, merges involving it are checked for textual conflicts only. A later change is a new event |
| `nocommit:<up>><down>` | 12 | `skip` | the pair goes without a merge or final notice |
| `unfinished:<up>><down>` | 12 | `proceed` · `skip` | decision 3, for both kinds of pair: proceed = open the merge task / send the final notice anyway; skip = do not (a merge pair then expects a conflict in `integrate`). Stopping the topic is the master's, not a choice here |
| `mergeunfinished:<up>><down>:<n>` | 12 | `accept` · `retry` | the merge task merged but ended `capped`/`unverified`/`skipped`; accept counts it as merged |
| `mergemissing:<up>><down>:<n>` | 12 | `retry` · `skip` | retry: another merge task |
| `inferred:<up>><down>` | 12 | `merge` · `skip` | merge: the pair is treated as declared |
| `stuck` | 13 | — | lists the unresolved events everything waits on |

`drop` on a running session ends it — the person decided to give the task up.

## The finished verdict

The checkpoint is the newest `*/run-*.json` in the session's state folder **by file modification time**, among files
modified at or after the session's launch. (task-routine's own `--resume` picks the newest by filename; the watcher
cannot, because a merge task's session reuses the state folder and the previous run's checkpoint is already there.)

| Checkpoint | Verdict |
|---|---|
| none since launch | not started yet (alive) · `nocheckpoint` (ended) |
| not JSON, a missing `units`/`pending_stop`/`pending_completions`, an unknown status, no units | unreadable — fails closed |
| `pending_stop` not null | waiting for a person |
| a `pending` unit, or `pending_completions` not empty | running |
| otherwise | finished — ended once herdr shows it not blocked, turn ended on 2 polls in a row, nothing sent for 15 s, no message waiting for it, (a contract caller) the provider's final notice settled, and its worktree clean or the `uncommitted` event acknowledged |
