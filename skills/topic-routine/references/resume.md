# resume — continuing a stopped session without asking

> Read only when the person asked, at the start of the topic, for stopped sessions to be continued without asking.
> The default is to ask: tell the person and do nothing. Everything below is designed, not measured, except where a
> run is named. This is the only place the master types into a session itself (SKILL.md, Never).

What was measured: `/clear` followed by `/task-routine --resume --auto`, both typed as **keys** (`hc keys <t> / c l e a
r enter`, a space is the `space` key), continued the same checkpoint and committed the remaining task. `hc send`
pastes text, so a slash command arrives as words. In Git Bash, set `MSYS_NO_PATHCONV=1` or `/task-routine …` turns
into a path. `--auto` is per invocation, so the resume command carries it again.

Continue a session only when **all five** hold, each read from files, not from memory (you lose memory on compaction):

1. its checkpoint's `pending_stop` is `null` — no question is owed to the person, even one asked in prose;
2. its checkpoint has a `pending` unit;
3. `consecutive_failures` is below its config's cap — that stop means "the premise is wrong" and goes to the person;
4. the last `mode: "asked"` decision in its `decisions.jsonl` was not a choice to stop — continuing would overturn the
   person's answer. Hard stops are all recorded there; whether brake questions are is unknown, so also check the
   watcher's `events.log` for a `blocked` on that terminal since its last turn;
5. it has actually stopped: the watcher's `stalled` event, not a turn-end `done` (that shows during background
   reviews too). `/clear` on a session that is working kills its work. The session's own `--resume` hint is not a
   signal: it appears among a brake question's options, so seeing it means the person was already asked.

If any of the five cannot be read, ask. **If a resume makes no progress** (unit statuses and commits unchanged), do
not resume again — tell the person. Measured once: a resumed session re-asked the same prose question first instead
of committing, so an unchecked loop would resume forever while the question never reaches anyone.

A session being continued keeps its seat: it is not finished.
