# harness doctor — what the diagnostic script checks

```
python -X utf8 scripts/harness_doctor.py [--claude-home DIR] [--projects-root DIR]
```

Survey-type: always exits 0. Every finding carries a severity, and `judge` when a person has to decide. It never runs a hook.

| Check | Looks at | Where it came from |
|---|---|---|
| D0 | hooks it **could not analyze** (no script path in the command) | a mutation test found the checker itself silently skipping a hook with a quoted path |
| D1 | interpreter · script exists | an experiment: a missing interpreter exits 127 on every call |
| D2 | a broad `except` that swallows with exit 0 (top level HIGH / inner MED). A try wrapping only reconfigure or a stderr write is excluded. **A stdout write is the hook's real work and is not excluded** | eight global hooks that all swallowed; a project hook that swallowed its own stdout write |
| D3 | `hook_non_blocking_error` in transcripts (death records the model never sees) | an experiment: `exit 1` and a missing interpreter are both recorded — but only if the hook does not exit 0 first |
| D4 | deny JSON mixed with exit 2 · a blocking hook with no TAG | one blocking hook used exit 2 while the rest used deny JSON |
| D5 | another .py copying a hook's tag, or a sentence fragment of its wording (contains a space, 12+ characters) | a dashboard counting a hook by its wording; single identifiers were dropped after the first run produced 36 noisy hits |
| D6 | reading an undocumented `$CLAUDE_*` | a formatter hook read `$CLAUDE_TOOL_INPUT`; an experiment showed it is **empty** (the input, 746 bytes, arrives on stdin), so the hook had never worked |
| D7 | `hook_success` injection count · average size | warning-hook candidates and context cost |
| D8 | does `wc -m` count bytes · Python's default encoding · a Bash PreToolUse hook that is not a script (a command rewriter) | a length rule mismeasured in bytes; a cp949 console crash; a command rewriter whose grep gave a false hit with exit 0 |

## The two targets it was built against

| Target | HIGH | What came out |
|---|---:|---|
| 1. global hooks, 10 (after fixing) | 0 | 2 MED for a warning hook's state file — a documented auxiliary exception (judge) |
| 2. project hooks, 7 across 6 repositories | 2 | a SessionEnd hook shared by 5 repositories printed to stderr and then **exited 0**, so nobody ever saw it; a SessionStart hook swallowed its own stdout write with `pass`; a PostToolUse formatter hook read an empty `$CLAUDE_TOOL_INPUT` and **never ran once** |

**What target 2 added to the checklist**: D0, D6, quoted-path parsing, the shared-hook note, D2's stdout rule. A checklist built from target 1 alone would have missed all five.

## Tests

- `tests/test_doctor.py` 17/17: catches fixtures shaped like the defects above, not the fixed shapes
- `tests/mutate.py` 7/7: breaking each piece of check logic fails the tests. Mutation found two holes in the checker (it silently skipped quoted paths; `sys.exit(2)` was untested)

## Limits

- Only Python hooks are analyzed statically. `.ps1` · `.sh` · external binaries are passed on as D0/D2 INFO
- `KNOWN_ENV` holds the 4 variables confirmed in the docs. If one is missing, D6 raises a false hit (marked `judge`)
- D5 sees string literals only. It misses regexes and assembled wording
- Relay rates, threshold-vs-rule checks and the clause ledger are judgment steps, not here — they are in SKILL.md
- Run on one Windows + Git Bash + Anaconda machine only
