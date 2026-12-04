# harness doctor — what the diagnostic script checks

```
python -X utf8 scripts/harness_doctor.py [--claude-home DIR] [--projects-root DIR] [--managed-dir DIR]
```

Survey-type: always exits 0. Every finding carries a severity, and `judge` when a person has to decide. It never runs a hook.

| Check | Looks at | Where it came from |
|---|---|---|
| D0 | hooks it **could not analyze** (no script path in the command, or a path variable it cannot resolve — e.g. `$CLAUDE_PROJECT_DIR` in a global hook), and frontmatter hooks written in YAML the doctor does not read | a mutation test found the checker itself silently skipping a hook with a quoted path |
| D1 | interpreter · script exists. Paths are expanded as the shell does: `~`, `$VAR` / `${VAR}` from the environment and the settings `env`, and `$CLAUDE_PROJECT_DIR` as the project a project hook belongs to | an experiment: a missing interpreter exits 127 on every call |
| D2 | a broad `except` that swallows with exit 0 (top level HIGH / inner MED). A try wrapping only reconfigure or a stderr write is excluded. **A stdout write is the hook's real work and is not excluded**. Three top-level shapes are MED instead of HIGH: `reported` (the handler prints a `systemMessage`), `mixed` (a `return` hands back a computed exit code, e.g. `return block()`) and `continue` (main() keeps working after the try, and the handler does more than `pass`). A main() handler that returns a nonzero constant is not a swallow | eight global hooks that all swallowed; a project hook that swallowed its own stdout write |
| D3 | `hook_non_blocking_error` in transcripts (death records the model never sees) | an experiment: `exit 1` and a missing interpreter are both recorded — but only if the hook does not exit 0 first |
| D4 | deny JSON mixed with exit 2 · a blocking hook with no TAG | one blocking hook used exit 2 while the rest used deny JSON |
| D5 | another .py copying a hook's tag, or a sentence fragment of its wording (contains a space, 12+ characters) | a dashboard counting a hook by its wording; single identifiers were dropped after the first run produced 36 noisy hits |
| D6 | reading an undocumented `$CLAUDE_*` that no settings `env` block in the hook's scope defines | a formatter hook read `$CLAUDE_TOOL_INPUT`; an experiment showed it is **empty** (the input, 746 bytes, arrives on stdin), so the hook had never worked |
| D7 | `hook_success` injection count · average size | warning-hook candidates and context cost |
| D8 | does `wc -m` count bytes · Python's default encoding · a Bash PreToolUse hook that is not a script (a command rewriter) | a length rule mismeasured in bytes; a cp949 console crash; a command rewriter whose grep gave a false hit with exit 0 |

## The two targets it was built against

| Target | HIGH | What came out |
|---|---:|---|
| 1. global hooks, 10 (after fixing) | 0 | 2 MED for a warning hook's state file — a documented auxiliary exception (judge) |
| 2. project hooks, 7 across 6 repositories | 2 | a SessionEnd hook shared by 5 repositories printed to stderr and then **exited 0**, so nobody ever saw it; a SessionStart hook swallowed its own stdout write with `pass`; a PostToolUse formatter hook read an empty `$CLAUDE_TOOL_INPUT` and **never ran once** |

**What target 2 added to the checklist**: D0, D6, quoted-path parsing, the shared-hook note, D2's stdout rule. A checklist built from target 1 alone would have missed all five.

## Where it reads hooks

| Source | Read | How |
|---|---|---|
| managed settings | yes | `managed-settings.json` and `managed-settings.d/*.json` in the system folder (`C:/Program Files/ClaudeCode`, `/Library/Application Support/ClaudeCode`, `/etc/claude-code`; override with `--managed-dir`). Its `env` counts for every hook |
| global · project settings | yes | `settings.json` and `settings.local.json` |
| plugins | enabled ones | `installed_plugins.json` lists them. A plugin is on per `enabledPlugins` (user settings, then managed), otherwise per its manifest's `defaultEnabled` (true). Hooks come from `hooks/hooks.json` and `plugin.json`'s `hooks` (path, inline map, or both); `${CLAUDE_PLUGIN_ROOT}` is resolved. Disabled plugins with hooks are only named |
| skill · agent frontmatter `hooks:` | yes | user, project and enabled plugins' skills; user and project agents. Read with a built-in YAML subset (block maps and lists, plain and quoted scalars, comments). Anything else (`|` `>` blocks, `{}` `[]` flow, anchors) is D0, never guessed. An agent's `Stop` is registered as `SubagentStop`. The label names the source: `[global · skill fm]` |
| registry / plist / server-managed policy, `--settings`, `--plugin-dir`, project-level `enabledPlugins` | no | the run prints this list |

Checked against four real plugins from the official marketplace (22 hooks): all parsed, a disabled one named, a skill's frontmatter hook analyzed. The YAML subset is checked against PyYAML in the tests when PyYAML is installed.

## Which events record a hook's death

Measured with `claude -p` (Claude Code 2.1.336, Windows): a hook on all 34 documented events that writes a marker line, then either exits 1 with a tagged stderr line or exits 0 with a stdout line. One run reads a file, reads a missing file, runs `cd`, tries a command that needs permission and calls a subagent; a second run resumes it with `/compact`.

| Event | exit 0 | exit 1 | exit 1 elsewhere |
|---|---|---|---|
| SessionStart · UserPromptSubmit · PreToolUse · PostToolUse · PostToolUseFailure · PostToolBatch · Stop · SubagentStart · SubagentStop | `hook_success` | `hook_non_blocking_error` | — |
| PreCompact · PostCompact (manual `/compact`) | a `completed successfully` line in `/compact`'s output | a `<Event> [<command>] failed: <stderr>` line there — D3 reads it | — |
| SessionEnd | nothing | nothing | one line on `claude -p` stderr |
| InstructionsLoaded (fired 32 times) · MessageDisplay · CwdChanged | nothing | nothing | nothing |
| the other 19 (Setup, UserPromptExpansion, PermissionRequest, Notification, …) | not triggered in `-p` | | |

- SubagentStop fired twice and left one record. Which run went unrecorded was not pinned down.
- PermissionRequest did not fire because the machine's default permission mode is `auto`. Other modes were not tried.
- InstructionsLoaded agrees with macOS. Interactive mode and automatic compaction were not measured.
- D3 reads subagent transcripts (`<session>/subagents/`) too.

The doctor holds the sets as `DEATH_RECORDED` / `DEATH_UNRECORDED`. Every hook on an event outside `DEATH_RECORDED` gets a D3 INFO, so "0 recorded deaths" is never read as covering it.

## Where a hook's systemMessage shows up

A hook printing `{"systemMessage": "..."}` and exiting 0 (hookify's error path), on UserPromptSubmit · PreToolUse · PostToolUse · Stop, `claude -p`, Claude Code 2.1.336, Windows:

| Where | Shown |
|---|---|
| plain `claude -p` output (stdout · stderr) | no |
| `claude -p --output-format stream-json --verbose` | yes, as `system/informational` events |
| transcript | yes, as a `hook_system_message` attachment that names the event but not the command |
| interactive screen | not measured |

So a handler that reports through `systemMessage` leaves a record. D2 rates it MED (`reported`) rather than HIGH, and D3 counts `hook_system_message` by event.

## Tests

- `tests/test_doctor.py` 49/49: catches fixtures shaped like the defects above, not the fixed shapes
- `tests/mutate.py` 42/42: breaking each piece of check logic fails the tests. Mutation found two holes in the checker (it silently skipped quoted paths; `sys.exit(2)` was untested)

## Limits

- Only Python hooks are analyzed statically. `.ps1` · `.sh` are read only for `$CLAUDE_*` (once per script, however many places register it); they and external binaries are passed on as D0/D2 INFO
- `KNOWN_ENV` holds the 7 variables in the hooks and plugins reference, plus the `CLAUDE_PLUGIN_OPTION_` prefix. If the docs add one, D6 raises a false hit (marked `judge`)
- A settings file's `env` block counts for the hooks of its own scope: the global one for every hook, a project's for that project's hooks. A script registered in several places is exempt only from the variables every one of those places defines
- D2 `continue` cannot tell whether the handler records what failed, and `mixed` cannot tell which branches exit 0 — both are `judge`. `reported` cannot tell which hook sent a `hook_system_message`, since the record carries no command
- D3 cannot see deaths on SessionEnd, InstructionsLoaded, MessageDisplay or CwdChanged, and 19 events could not be measured — see the table above. On those events the hook's own log file is the only channel
- D5 sees string literals only. It misses regexes and assembled wording
- Relay rates, threshold-vs-rule checks and the clause ledger are judgment steps, not here — they are in SKILL.md
- Run on Windows + Git Bash + Anaconda, and on macOS (Python 3.14 — tests and mutation passed unmodified)
