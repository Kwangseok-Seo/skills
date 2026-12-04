---
name: harness-doctor
description: "Checks whether a Claude Code harness — hooks, the rules they enforce, dashboards that count them, the measurement environment — is alive and doing its job. Starts from a read-only diagnostic script that never runs a hook, settles judgment calls with small experiments, measures from transcripts whether warning hooks ever reach the user, and fixes only what the user approves, item by item. Use when the user says: 'harness doctor', 'check my hooks', 'are my hooks alive', 'did a hook die silently', 'is this warning working', 'audit hooks on this machine'."
---

# harness doctor — check that your guards are alive and working

Hooks are deterministic, but **when they die or drift they are silent.** A hook that swallows its exception with `exit 0`,
one that reads an environment variable nobody sets, a warning that fires on a different threshold than its rule,
a dashboard that counts a hook by copying its wording — all of them print normal output and exit 0.
This skill handles them in order: machine diagnosis (script) → settle by experiment → the user's decision.

What each check looks for and where it came from: [CHECKS.md](CHECKS.md). Script paths are relative to this file's folder.
Commands below use `python`; on macOS/Linux that may be `python3`.

## Principles

- **Read-only by default.** The diagnosis never runs a hook (some hooks write files)
- **Fix only with the user's approval, item by item.** For hooks in other repositories, report and ask
- **Ask with evidence attached.** Every option carries an experiment's output or a measured number — never a description alone
- **Write measurement code to a file and run it with `python -X utf8`.** An inline command line can be changed by a command-rewriting hook

## 1. Diagnose — script

```
python -X utf8 scripts/harness_doctor.py --projects-root <parent folder of your projects>
```

`--claude-home` defaults to `~/.claude`. Put the hook list, the top-10 injections and the findings (HIGH/MED/INFO) in a table for the user.
Findings marked `judge` go to step 2; warning-hook candidates (SessionStart · UserPromptSubmit among the top-10 injections) go to step 3.

## 2. Settle judgment calls — experiments

Do not close a `judge` finding from docs or a guess. Run whichever experiment fits.

| Question | Experiment | Verdict |
|---|---|---|
| Is the environment variable a hook reads actually set (D6) | Attach a temporary `PostToolUse` hook to the matcher of a tool this session has, e.g. `Read` (command below the table) → call that tool once → find the `[probe-env]` line in the transcript's `hook_success` attachment | `len=0` means that hook has never worked |
| Is a hook's death recorded (D2 · D3) | On **the event the hook uses**, attach two temporary hooks: one that `exit 1`s and one with a missing interpreter → look for `hook_non_blocking_error` in the transcript. CHECKS.md lists the events already measured | If recorded, removing the swallow is enough. If the event leaves nothing (SessionEnd · InstructionsLoaded · MessageDisplay · CwdChanged), the hook has to write its own log |
| Does a command-rewriting hook change results (D8) | Run the same search as typed on the Bash tool command line, and through the original binary's path (e.g. `/usr/bin/grep`), and compare | If they differ, the rewriter changes results silently |
| Is SessionStart output visible to the user | Ask the user to open a new session in the target repository and paste the screen and the first reply | SessionStart cannot be re-fired inside the current session |

The environment-variable probe as a `settings.json` entry (replace `X` with the variable to check):

```json
{"matcher": "Read", "hooks": [{"type": "command",
  "command": "echo \"[probe-env] X len=${#X} stdin_len=$(cat | wc -c)\""}]}
```

Rules for temporary hooks:
- Back up `settings.json` before editing; **remove the hook right after** the experiment and check the JSON still parses
- The experiment's records **stay in the transcript for good** and show up in any dashboard that counts hook deaths — tell the user so
- A change to a command-rewriting hook's settings **does not apply on the same command line** (the hook rewrites before it runs). Change and check in separate calls

## 3. Warning hooks — four conditions

A warning only works if someone reads it and acts. For each hook that injects text, check four conditions.

| Condition | How to check |
|---|---|
| **The threshold matches the rule** | Read the hook's condition constant next to the rule sentence it enforces. If they differ, false alarms bury the real ones |
| **It names a recipient** | Does the wording say who does what, like "tell the user"? |
| **The time is now** | No deferring wording such as "recommended in another kind of session" |
| **Repeats are counted** | Does the wording or a state file say how many times this warning has fired? |

Measure the relay rate from transcripts:

```
python -X utf8 scripts/relay.py --marker "<unique string in the injected text>" --reply-regex "<trace of relay in the reply>" --hook <SessionStart|UserPromptSubmit> [--timeline]
```

Keep `--reply-regex` narrow (a common word counts unrelated replies). Without `--hook`, a marker that appears in another hook's output counts too.
Use `--timeline` to see which repositories it fired in, and check one by one whether each was a violation under the rule — threshold mismatches show up here.

## 4. (Optional) rule clause ledger

If the user wants it, split rules into clauses and tabulate "can a machine judge it · who enforces it now · actual violation count".
- **Check the unit before measuring** — with an empty `LANG`, `wc -m` counts bytes. Count characters with Python
- If most targets violate a clause, **suspect the measurement before the clause** (a mismeasure has been read as "the clause is wrong")
- Measure once more from the opposite direction to see what the measure misses (a search for supersede relations by the superseding ADR's verb once missed 12 pairs that the superseded side's banner revealed)
- Ask the user where each clause should live (stay as text, or move down into a hook)

## 5. Report and decide

One row per finding: what · where · evidence (experiment output or number) · proposed fix · reversible or not. Then ask, item by item, whether to fix.

A hook the user asks you to fix follows this contract:
- **Block** = `permissionDecision: deny` JSON + `exit 0` + a unique tag in front of the reason (a `TAG = "[name]"` constant)
- **Death** = a top-level `except Exception as e` writes `[tag] crashed: ...` to stderr and exits 1 (a non-blocking failure — the session goes on and the transcript records it). A try that only wraps reconfigure or a stderr write may swallow. **Never swallow the real work (a stdout write and the like)**
- **Dashboards** import the hook module's `TAG` instead of copying its wording
- **Tests** run a copy of the hook with log and state paths pointed at a temp folder (never pollute real logs). After the fix, check that a mutant restoring the old behavior fails the tests

After fixing, run the step-1 script again and show that the finding is gone.

## Testing this skill

```
python -X utf8 tests/test_doctor.py     # fixtures: catches the defect shapes that occurred, not the fixed shapes
python -X utf8 tests/mutate.py          # breaking each piece of check logic must fail the tests
```

## Limits

- The diagnostic script statically analyzes Python hooks only. `.ps1` · `.sh` · external binaries are passed on as INFO
- The relay rate is a keyword proxy. With a small sample, report the direction only
- Built on one Windows + Git Bash machine, against two targets (global hooks · project hooks). Since run on macOS: tests passed unmodified, and the first run there found two false positives (a `~` in the hook path, variables from a settings `env` block), now fixed. On another OS the first run is the test
