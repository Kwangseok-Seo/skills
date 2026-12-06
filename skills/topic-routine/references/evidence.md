# evidence — the runs behind each rule

> Read when a rule looks arbitrary, or before changing one. Every number here is from 1–3 runs (n per cell given), on
> toy suites built to conflict: two tasks changing one data model in opposite directions, each with a rule that also
> binds the other's functions (16 hidden acceptance tests), and two services linked by an HTTP contract that only
> the task texts describe (13 tests). Run ids are timestamps of those runs. Workers were task-routine sessions in herdr
> tabs unless marked "plain session".

## Sessions are terminals, not subagents

A subagent has no question tool (measured, and so documented). task-routine's hard stops (H1 outward, H2 destructive,
H3 tracker, H4 security) and its brakes ask the person; from a subagent those questions go nowhere.

## What the master passes, and when

- **The upstream's full task text, not just its diff.** 2×2, n=3 per cell, plain sessions: without a mid-run merge,
  the rules text kept quality at 16/16 three times out of three, versus 15/16 three times without it. The whole
  difference is one acceptance test (`discard_expired` taking `warehouse`), whose rule coverage is itself a reading —
  whether the gap survives without that test is unchecked. Code without the rule text carried the interface but not
  the rule: starting on the upstream's code 13/16, its diff plus its task's first line 15/16.
- **Every conflict message carries the full text again** (that was what ran: 4 messages, each with it, `003231` and
  `164609`). Sending it once was not measured.
- **Rules must not wait for a conflict to be seen.** A run detected its first conflict 0.4 s after the merge advice
  went out (43.3 s vs 42.9 s); the downstream got the advice without the rules and failed exactly like the no-rules
  cell. That run is marked invalid as a sample of its own mode — it is the harness defect that showed the rule.
- **Detection keeps running after the upstream ends.** In `170841` the upstream finished at 181 s and messages carrying
  its final state reached the downstream until 289 s.

## Merging: a task, not a message (decision 1)

- (a) A `[master]` "merge it" message, after task-routine learned that master messages are not answers
  (`164609`): 16/16, but the downstream asked the person first ("this merge is not in my decision table, a message
  from another session is not approval") — one question per merge, and the merge happened after the unit was done,
  outside verify and review.
- (c) Pre-approving merges at topic start was rejected in review: under the answer-provenance clause, text already
  in the conversation before a stop is not its answer, so pre-approval cannot clear the H2/H4 a merge raises.
- **(d) The merge as a checklist item, run by a fresh task-routine session in the downstream's worktree** (`170841`,
  `172338`, `173158`): 16/16 three times, **0/3 questions caused by the merge**, each merge went through design, TDD,
  review and commit in a new unit. Two questions in `173158` were unrelated (the two specs' conflicting fourth
  positional argument; a backup file the merge's mutation test left outside the repo). The upstream's code entered the
  change set without raising H2/H4 — this suite has no security signal, so an upstream that has one is unmeasured.

## Contracts across repos (decision 7: X2)

| Run | Mode | Acceptance | Questions to the person |
|---|---|---|---|
| X0 | no coordination | 6/13 | — every repo's own tests green |
| X1 | each gets the other's task text | 9/13 (contract 0/7: same path, different parameter encoding) | — |
| `175220` | X2: interface diffs relayed, facts-only final notice | 13/13 | 2 (H4 only) |
| `172338` · `172941` | X3′: read a committed snapshot of the other repo | 13/13 ×2 | 3 ×2 — an early **contract question** both times; in one the person chose blind and was wrong, fixed by a later re-ask |

The task text alone is not enough; seeing the partner's real code is. X2 converged with only H4 questions.
The master has no contract check of its own — each repo's tests pass with the contract broken.

## Holding messages, and the prefix

- A message to a blocked session is held and sent once it unblocks (held 93 s in `164609`).
- **Polling is not enough** (`175220`): a relay message arrived just after a question opened, between two 5-second
  polls, and landed in the question's answer slot. task-routine re-asked ("the reply was a [master] message, not
  approval"). So the watcher asks for the status again right before sending, hc itself refuses a blocked target — and
  what still slips through is caught by the `[master]` prefix and the provenance clause. Hence the prefix on every
  message.
- Before the provenance clause, a `[master]` instruction ran as if the person had said it: `git merge` happened outside
  the cycle with no question and no record, and a notice ending "…commit it" was recorded as the person's H4 approval.

## Questions in prose

task-routine asked hard stops in plain text and ended its turn: herdr showed `done`, not `blocked` (3 of 10
sessions by then). After the "questions through the question tool" clause: 0 in prose, 4 blocked. A question left in prose
still sets `pending_stop`, which is why the watcher's "finished" requires it to be `null` and reports a settled session
that has it.

## Why "finished" is read from the checkpoint and herdr together

- Turn-end `done` appears while task-routine runs a review in the background.
- A question outside the cycle leaves no trace in the checkpoint: in `164609` the unit was `done` at 16:51:46 and the
  merge question opened at 16:54:36 — hence "not blocked".
- The checkpoint is chosen by file time: the session wrote `updated_at` 17:20 for a run that ended near 16:56.
- An interactive `claude` does not exit when task-routine finishes; the experiments' harness ended it.
- Sessions did leave work uncommitted (`121341`: the session asked its H4 in prose and stopped before committing),
  and the harness committed it for them so acceptance could be measured. A master doing that skips the session's hard stops and decision log, so the watcher keeps such a session
  and tells the person instead.

## Three at once, and the cap

The person's cap is 3 open tasks: each hard stop needs the person, who needs to know that task; tokens grow with
open tasks (a toy task: cache read 3.0–3.9M, output 26–36K). Three uncoordinated sessions with hard-stop signals
(n=1): 4 questions, the first three open within 41 s of each other (overlap 28 s), shown as one table and answered
within 4 s — the person was concentrating on the experiment, and all three answers were the first option, so
whether each was weighed is unknown. Without hard-stop signals: 2 questions, no overlap; the person's reply time was
the bottleneck. A finished downstream that waits (as in the old design) keeps its seat; seats are counted from
herdr, never a counter of one's own, because a counter does not drop when a session dies.

## Fixing review findings (step 4)

Replays of failed runs (n=1 each): route a blocking finding to the repo of its `where` — in one finding `task` named
T1 while the code to change was in the other service. Both sides fixed at once: 0/2, each moved to the other's old
code, each reported "resolved" with green tests. Provider first, caller reading the fixed code: 2/2 where both sides
had a finding (4/4 counting two runs whose finding sat on one side only, where order did not arise). Same repo, one fix
on the merged result: 1/1 (and it fixed an unflagged violation of the same rule). Re-review caught the mismatches 2/2,
no blocking on the passing runs. As task-routine items rather than "fix it" messages: 13/13, re-review clean, no
question, no `manual_intervention`, 563 s.

## herdr facts the watcher relies on

`hc run` passes no environment on — `TASK_ROUTINE_DIR` goes in `claude --settings '{"env":…}'`. A session ignored the
variable once and read the person's real state folder, so the path is also written in its checklist. Sessions start
from Claude Code's default model and effort, so they are passed explicitly. A worktree has no trust entry of its own
and follows its repo. `tab.new` with `focus: false`, then `hc run --label herdr.space/herdr.tab`, then ending the
tab's own shell leaves the session alone in a tab that closes when it ends.
