"""harness_doctor tests — fixtures shaped like defects that actually occurred: what must be caught and what must not.
Arg 1 = the doctor to test (default: ../scripts/harness_doctor.py — mutants run through the same tests)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DOCTOR = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent.parent / "scripts" / "harness_doctor.py"
tmp = Path(tempfile.mkdtemp(prefix="doctor_"))
home, proot = tmp / "claude", tmp / "projects"
hooks = home / "hooks"
for d in (hooks, home / "projects" / "p", proot / "proj" / ".claude", proot / "proj" / "tools", proot / "other" / ".claude", proot / "proj" / "hooks_p"):
    d.mkdir(parents=True)
PY = sys.executable.replace("\\", "/")
H = hooks.as_posix()

files = {
    # the shape before the fix: a top-level except that exits 0
    "old_swallow.py": 'import sys, json\n\ndef main():\n    json.load(sys.stdin)\n    return 0\n\nif __name__ == "__main__":\n    try:\n        sys.exit(main())\n    except Exception:\n        sys.exit(0)\n',
    # an inner helper that swallows the input read into {}
    "inner_swallow.py": 'import sys, json\n\ndef _safe_load():\n    try:\n        return json.loads(sys.stdin.read())\n    except Exception:\n        return {}\n\ndef main():\n    _safe_load()\n    return 0\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    # the shape after the fix: only reconfigure / stderr writes swallowed, death is exit 1
    "clean.py": 'import sys, json\nTAG = "[clean]"\nif hasattr(sys.stdout, "reconfigure"):\n    try:\n        sys.stdout.reconfigure(encoding="utf-8")\n    except Exception:\n        pass\n\ndef main():\n    json.load(sys.stdin)\n    return 0\n\nif __name__ == "__main__":\n    try:\n        sys.exit(main())\n    except Exception as e:\n        try:\n            sys.stderr.write(f"{TAG} crashed: {e}")\n        except Exception:\n            pass\n        sys.exit(1)\n',
    # swallowing the real work (a stdout write) with pass
    "stdout_swallow.py": 'import sys\nPROMPT = "x"\n\ndef main():\n    try:\n        sys.stdout.buffer.write(PROMPT.encode("utf-8"))\n    except Exception:\n        pass\n    return 0\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    # a blocking hook with a mixed contract and no tag
    "mixed.py": 'import sys, json\n\ndef main():\n    print(json.dumps({"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "a general-purpose subagent call needs a model parameter"}}))\n    return 2\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    # a hook that blocks with sys.exit(2) (a different shape from return 2)
    "exit2.py": 'import sys, json\nTAG = "[exit2]"\n\ndef main():\n    print(json.dumps({"hookSpecificOutput": {"permissionDecision": "deny"}}))\n\nif __name__ == "__main__":\n    main()\n    sys.exit(2)\n',
    # a tagged blocking hook — the one a dashboard will copy wording from
    "tagged.py": 'import sys, json\nTAG = "[tagged-block]"\nREASON = f"{TAG} this command will not run as written — rewrite it"\n\ndef main():\n    print(json.dumps({"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": REASON}}))\n    return 0\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    "tilde_swallow.py": 'import sys, json\n\ndef main():\n    json.load(sys.stdin)\n    return 0\n\nif __name__ == "__main__":\n    try:\n        sys.exit(main())\n    except Exception:\n        sys.exit(0)\n',
    "shared_env.py": 'import os, sys\nos.environ.get("CLAUDE_PROJ_ONLY")\nsys.exit(0)\n',
    # main() keeps working after a handled failure (the macOS report's first shape)
    "continue_hook.py": 'import sys, json\n\ndef main():\n    raw = sys.stdin.read()\n    try:\n        payload, parsed = json.loads(raw), True\n'
                        '    except Exception:\n        payload, parsed = raw[:200], False\n    sys.stderr.write(str(parsed))\n    return 0\n\n'
                        'if __name__ == "__main__":\n    sys.exit(main())\n',
    # except: pass, then more work — still a swallow
    "pass_continue.py": 'import sys, json\n\ndef main():\n    try:\n        json.load(sys.stdin)\n    except Exception:\n        pass\n'
                        '    sys.stderr.write("x")\n    return 0\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    # fail-closed on one branch through a helper's return value (the second shape)
    "mixed_exit.py": 'import sys, json\nTAG = "[mixed-exit]"\n\ndef block():\n    print(json.dumps({"decision": "block", "reason": TAG}))\n    return 2\n\n'
                     'def main():\n    kind = "exec"\n    try:\n        json.load(sys.stdin)\n    except Exception:\n'
                     '        if kind == "exec":\n            return block()\n        return 0\n    return 0\n\n'
                     'if __name__ == "__main__":\n    sys.exit(main())\n',
    # a main() handler that returns 1 dies visibly
    "return_one.py": 'import sys, json\n\ndef main():\n    try:\n        json.load(sys.stdin)\n    except Exception as e:\n'
                     '        sys.stderr.write(str(e))\n        return 1\n    return 0\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    # hookify's error path: report through systemMessage, then exit 0
    "reported_hook.py": 'import sys, json\n\ndef main():\n    try:\n        json.load(sys.stdin)\n    except Exception as e:\n'
                        '        print(json.dumps({"systemMessage": f"x error: {e}"}))\n\nif __name__ == "__main__":\n    main()\n    sys.exit(0)\n',
}
for n in ("home_swallow.py", "envdir_swallow.py", "managed_swallow.py", "dropin_swallow.py", "fm_swallow.py", "agent_swallow.py"):
    files[n] = files["old_swallow.py"]
for n, s in files.items():
    (hooks / n).write_text(s, encoding="utf-8")
(hooks / "twice.sh").write_text('echo "$CLAUDE_SH_ONLY"\n', encoding="utf-8")
(proot / "proj" / "hooks_p" / "projdir_swallow.py").write_text(files["old_swallow.py"], encoding="utf-8")

settings = {"env": {"CLAUDE_CONTEXT_WINDOW": "1000000", "HOOKS_DIR": H}, "enabledPlugins": {"off@mk": False}, "hooks": {
    "SessionStart": [{"matcher": "", "hooks": [
        {"type": "command", "command": f"{PY} {H}/old_swallow.py"},
        {"type": "command", "command": f'{PY} "{H}/clean.py"'},          # quoted path
        {"type": "command", "command": f"C:/nope/python.exe {H}/clean.py"},  # missing interpreter
        {"type": "command", "command": f"{PY} {H}/stdout_swallow.py"},
        {"type": "command", "command": f"bash {H}/twice.sh"},
        {"type": "command", "command": f"{PY} {H}/continue_hook.py"},
        {"type": "command", "command": f"{PY} {H}/pass_continue.py"},
        {"type": "command", "command": f"{PY} {H}/mixed_exit.py"},
        {"type": "command", "command": f"{PY} {H}/return_one.py"},
        {"type": "command", "command": f"{PY} {H}/reported_hook.py"},
        {"type": "command", "command": f"bash {H}/twice.sh one"},
        {"type": "command", "command": f"{PY} $HOME/claude/hooks/home_swallow.py"},
        {"type": "command", "command": f'{PY} "${{HOOKS_DIR}}/envdir_swallow.py"'},
        {"type": "command", "command": f'{PY} "$CLAUDE_PROJECT_DIR"/hooks_p/proj_rel.py'},
    ]}],
    "SessionEnd": [{"hooks": [{"type": "command", "command": f"{PY} {H}/clean.py"}]}],
    "InstructionsLoaded": [{"hooks": [{"type": "command", "command": f"{PY} {H}/clean.py"}]}],
    "Notification": [{"hooks": [{"type": "command", "command": f"{PY} {H}/clean.py"}]}],
    "PreToolUse": [
        {"matcher": "Agent", "hooks": [{"type": "command", "command": f"{PY} {H}/inner_swallow.py"},
                                       {"type": "command", "command": f"{PY} {H}/mixed.py"}]},
        {"matcher": "Bash", "hooks": [{"type": "command", "command": f"{PY} {H}/tagged.py"},
                                      {"type": "command", "command": f"{PY} {H}/exit2.py"},
                                      {"type": "command", "command": f"{PY} ~/claude/hooks/tilde_swallow.py"}]},
    ],
}}
(home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
proj = {"env": {"CLAUDE_PROJ_ONLY": "1"}, "hooks": {"PostToolUse": [{"matcher": "Write", "hooks": [
    {"type": "command", "command": 'F=$(echo "$CLAUDE_TOOL_INPUT" | head -1); [ -n "$F" ] && echo x'},
    {"type": "command", "command": 'cd "$CLAUDE_PROJECT_DIR" && echo ok'},
    {"type": "command", "command": 'echo "$CLAUDE_PROJ_ONLY" | head -1'},
    {"type": "command", "command": 'echo "$CLAUDE_CONTEXT_WINDOW" | head -1'},
    {"type": "command", "command": 'echo "$CLAUDE_MANAGED_VAR" | head -1'},
    {"type": "command", "command": 'echo "$CLAUDE_PLUGIN_DATA"'},
    {"type": "command", "command": 'echo "$CLAUDE_PLUGIN_OPTION_TOKEN"'},
    {"type": "command", "command": f"{PY} {H}/shared_env.py"},
    {"type": "command", "command": f'{PY} "$CLAUDE_PROJECT_DIR"/hooks_p/projdir_swallow.py'},
]}]}}
(proot / "proj" / ".claude" / "settings.json").write_text(json.dumps(proj), encoding="utf-8")
other = {"hooks": {"PostToolUse": [{"matcher": "Write", "hooks": [
    {"type": "command", "command": 'echo "$CLAUDE_PROJ_ONLY" | head -1'},
    {"type": "command", "command": f"{PY} {H}/shared_env.py"},
    {"type": "command", "command": f'{PY} "$CLAUDE_PROJECT_DIR"/hooks_p/projdir_swallow.py'},
]}]}}
(proot / "other" / ".claude" / "settings.json").write_text(json.dumps(other), encoding="utf-8")
(proot / "proj" / "tools" / "dash.py").write_text('BLOCKED = "this command will not run as written"\n', encoding="utf-8")
(proot / "proj" / "tools" / "dash_ident.py").write_text('KEY = "permissionDecisionReason"\nNAME = "subagent_type_field"\n', encoding="utf-8")
(proot / "proj" / "tools" / "dash_tag.py").write_text('T = "[tagged-block]"\n', encoding="utf-8")
(home / "projects" / "p" / "s.jsonl").write_text(json.dumps({"type": "attachment", "attachment": {
    "type": "hook_non_blocking_error", "hookName": "PreToolUse:Bash", "exitCode": 1,
    "stderr": "boom", "command": f"{PY} {H}/x.py"}}) + "\n", encoding="utf-8")

# managed settings (its own folder, passed with --managed-dir) and plugins
managed = tmp / "managed"
(managed / "managed-settings.d").mkdir(parents=True)
(managed / "managed-settings.json").write_text(json.dumps({"env": {"CLAUDE_MANAGED_VAR": "1"}, "hooks": {"SessionStart": [{"hooks": [
    {"type": "command", "command": f"{PY} {H}/managed_swallow.py"}]}]}}), encoding="utf-8")
(managed / "managed-settings.d" / "10-team.json").write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
    {"type": "command", "command": f"{PY} {H}/dropin_swallow.py"}]}]}}), encoding="utf-8")
plug = tmp / "plug"
SW = files["old_swallow.py"]
for name, manifest, hooks_json, extra in (
    ("good", {"name": "good", "hooks": ["./hooks/hooks.json", "./more.json",
                                        {"PreToolUse": [{"hooks": [{"type": "command", "command": f'{PY} "${{CLAUDE_PLUGIN_ROOT}}/plug_inline.py"'}]}]}]},
     {"Stop": [{"hooks": [{"type": "command", "command": f'{PY} "${{CLAUDE_PLUGIN_ROOT}}/plug_swallow.py"'}]}]},
     {"more.json": json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": f'{PY} "${{CLAUDE_PLUGIN_ROOT}}/plug_more.py"'}]}]}}),
      "plug_swallow.py": SW, "plug_more.py": SW, "plug_inline.py": SW,
      "plug_fm.py": SW,
      "skills/s1/SKILL.md": f"---\nname: s1\nhooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n        - type: command\n          command: {PY} \"${{CLAUDE_PLUGIN_ROOT}}/plug_fm.py\"\n---\nbody\n"}),
    ("off", {"name": "off"}, {"Stop": [{"hooks": [{"type": "command", "command": f'{PY} "${{CLAUDE_PLUGIN_ROOT}}/plug_off.py"'}]}]},
     {"plug_off.py": SW}),
    ("dflt", {"name": "dflt", "defaultEnabled": False},
     {"Stop": [{"hooks": [{"type": "command", "command": f'{PY} "${{CLAUDE_PLUGIN_ROOT}}/plug_dflt.py"'}]}]}, {"plug_dflt.py": SW}),
):
    (plug / name / ".claude-plugin").mkdir(parents=True)
    (plug / name / "hooks").mkdir()
    (plug / name / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (plug / name / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks_json}), encoding="utf-8")
    for rel, body in extra.items():
        (plug / name / rel).parent.mkdir(parents=True, exist_ok=True)
        (plug / name / rel).write_text(body, encoding="utf-8")
(home / "plugins").mkdir()
(home / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
    f"{n}@mk": [{"scope": "user", "installPath": str(plug / n), "version": "1"}] for n in ("good", "off", "dflt")}}), encoding="utf-8")
# frontmatter hooks in a user skill; 'hooks:' only in the body of another
FM_USER = f"name: fm\nhooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: {PY} {H}/fm_swallow.py\n          timeout: 10\n"
FM_AGENT = f"name: ag\nhooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: '{PY} {H}/agent_swallow.py'\n"
FM_BAD = "name: bad\nhooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: |\n            echo hi\n"
for n, body in (("fm", f"---\n{FM_USER}---\n"), ("bad", f"---\n{FM_BAD}---\n"),
                ("nofm", "---\nname: nofm\n---\nhooks: in the body\n")):
    (home / "skills" / n).mkdir(parents=True)
    (home / "skills" / n / "SKILL.md").write_text(body, encoding="utf-8")
(home / "agents").mkdir()
(home / "agents" / "ag.md").write_text(f"---\n{FM_AGENT}---\nbody\n", encoding="utf-8")

# a /compact run whose PreCompact hook died, and a subagent transcript with its own death
(home / "projects" / "p" / "c.jsonl").write_text(json.dumps({"type": "user", "message": {"role": "user", "content":
    "<local-command-stdout>Compacted\nPreCompact [x.py] completed successfully\nPreCompact [compact_hook.py] failed: compact boom</local-command-stdout>"}}) + "\n",
    encoding="utf-8")
(home / "projects" / "p" / "sid" / "subagents").mkdir(parents=True)
(home / "projects" / "p" / "sid" / "subagents" / "agent-1.jsonl").write_text(json.dumps({"type": "attachment", "attachment": {
    "type": "hook_non_blocking_error", "hookName": "SubagentStop", "exitCode": 1, "stderr": "sub boom", "command": "sub_hook.py"}}) + "\n",
    encoding="utf-8")

(home / "projects" / "p" / "m.jsonl").write_text(json.dumps({"type": "attachment", "attachment": {
    "type": "hook_system_message", "content": "x error", "hookName": "Stop", "hookEvent": "Stop"}}) + "\n", encoding="utf-8")

# the YAML-subset parser, imported from the doctor under test: expected maps, PyYAML when installed, and rejections
import importlib.util
_spec = importlib.util.spec_from_file_location("doctor_under_test", DOCTOR)
hd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hd)
PARSE_OK = [
    (FM_USER, {"Stop": [{"hooks": [{"type": "command", "command": f"{PY} {H}/fm_swallow.py", "timeout": 10}]}]}),
    (FM_AGENT, {"Stop": [{"hooks": [{"type": "command", "command": f"{PY} {H}/agent_swallow.py"}]}]}),
    ('hooks:\n  PreToolUse:\n    - matcher: "Write|Edit"  # quoted, then a comment\n      hooks:\n        - type: command\n'
     "          command: echo 'it''s' ok # trailing comment\n          enabled: true\n  Stop:\n  - hooks:\n    - type: command\n      command: 'a ''b'' c'\n",
     {"PreToolUse": [{"matcher": "Write|Edit", "hooks": [{"type": "command", "command": "echo 'it''s' ok", "enabled": True}]}],
      "Stop": [{"hooks": [{"type": "command", "command": "a 'b' c"}]}]}),
]
PARSE_BAD = [FM_BAD, "hooks: {Stop: []}\n", "hooks:\n  Stop: &a []\n", "hooks:\n  Stop:\n    - hooks:\n      - type: command\n     command: x\n", "name: x\n"]
try:
    import yaml
except ImportError:
    yaml = None


def _rejects(text):
    try:
        hd.parse_hooks_yaml(text)
    except ValueError:
        return True
    return False


parser_ok = all(hd.parse_hooks_yaml(text) == want and (yaml is None or yaml.safe_load(text)["hooks"] == want) for text, want in PARSE_OK) \
    and all(_rejects(text) for text in PARSE_BAD)
print(f"(YAML-subset parser cross-checked against PyYAML: {'yes' if yaml else 'no — PyYAML not installed'})")

p = subprocess.run([sys.executable, "-X", "utf8", str(DOCTOR), "--claude-home", str(home), "--projects-root", str(proot), "--managed-dir", str(managed)],
                   capture_output=True, text=True, encoding="utf-8",
                   env={**os.environ, "HOME": str(tmp), "USERPROFILE": str(tmp), "CLAUDE_PROJECT_DIR": str(tmp)})  # ~ = tmp (Windows Python reads USERPROFILE)
out = p.stdout
lines = [l for l in out.splitlines() if l.startswith("- ") and (" D" in l[:12])]


def has(check, needle):
    return any(f" {check} " in l and needle in l for l in lines)


CASES = [
    ("D2 HIGH top-level swallow (shape before the fix)", has("D2", "old_swallow.py") and any("HIGH D2 old_swallow.py" in l for l in lines)),
    ("D2 MED inner swallow (_safe_load → {})", any("MED  D2 inner_swallow.py" in l for l in lines)),
    ("D2 the fixed shape is not caught (auxiliary try excluded)", not has("D2", "clean.py")),
    ("D2 swallowing the real stdout write (top-level try in main)", any("HIGH D2 stdout_swallow.py" in l for l in lines)),
    ("D1 missing interpreter", has("D1", "clean.py") or any("D1" in l for l in lines)),
    ("a quoted-path hook is analyzed too (two clean.py lines · nothing skipped)",
     sum(l.startswith("- [") and "SessionStart(*) clean.py" in l for l in out.splitlines()) == 2
     and not any(" D0 " in l and "clean.py" in l for l in lines)),
    ("D4 deny JSON mixed with exit 2 (return 2)", has("D4", "mixed.py") and "together" in out),
    ("D4 deny JSON mixed with exit 2 (sys.exit(2))", has("D4", "exit2.py")),
    ("D4 block without a tag", "no unique tag (TAG constant)" in out),
    ("D4 a tagged block is not caught", not has("D4", "tagged.py")),
    ("D5 a dashboard copies a sentence fragment", has("D5", "dash.py")),
    ("D5 the tag copied verbatim", has("D5", "dash_tag.py")),
    ("D5 a single identifier is not caught", not has("D5", "dash_ident.py")),
    ("D6 $CLAUDE_TOOL_INPUT", "CLAUDE_TOOL_INPUT" in out and any(" D6 " in l for l in lines)),
    ("D6 documented $CLAUDE_PROJECT_DIR is not caught", "reads $CLAUDE_PROJECT_DIR" not in out),  # judged on the finding text, not the command in the hook list
    ("a ~ path is expanded: no D1, and its swallow is found", not has("D1", "tilde_swallow.py") and any("HIGH D2 tilde_swallow.py" in l for l in lines)),
    ("D6 a variable the global settings env defines is not caught (project hooks too)", not any(" D6 " in l and "CLAUDE_CONTEXT_WINDOW" in l for l in lines)),
    ("D6 a project's env covers its own hooks", not any(" D6 [proj]" in l and "CLAUDE_PROJ_ONLY" in l for l in lines)),
    ("D6 a project's env does not reach another project's hooks", any(" D6 [other]" in l and "CLAUDE_PROJ_ONLY" in l for l in lines)),
    ("D6 a script shared by two projects is exempt only where every registration defines the variable", has("D6", "shared_env.py")),
    ("$CLAUDE_PROJECT_DIR in a project hook resolves to that project (analyzed, no D1)", not any(" D1 [proj]" in l and "projdir_swallow.py" in l for l in lines) and any("HIGH D2 projdir_swallow.py" in l for l in lines)
     and any(" D1 [other]" in l and "projdir_swallow.py" in l for l in lines)),  # other has no hooks_p: resolved per project
    ("$HOME in a path resolves from the environment", not has("D1", "home_swallow.py") and any("HIGH D2 home_swallow.py" in l for l in lines)),
    ("${VAR} from the settings env resolves in a path", not has("D1", "envdir_swallow.py") and any("HIGH D2 envdir_swallow.py" in l for l in lines)),
    ("a global hook's $CLAUDE_PROJECT_DIR path is D0 (unresolved), not D1", has("D0", "proj_rel.py") and not has("D1", "proj_rel.py")),
    ("managed settings and managed-settings.d hooks are analyzed", any("HIGH D2 managed_swallow.py" in l for l in lines) and any("HIGH D2 dropin_swallow.py" in l for l in lines)),
    ("managed env counts for every hook", not any(" D6 " in l and "CLAUDE_MANAGED_VAR" in l for l in lines)),
    ("an enabled plugin's hooks are analyzed (hooks.json, a plugin.json path, an inline map)", all(any(f"HIGH D2 {n}" in l for l in lines) for n in ("plug_swallow.py", "plug_more.py", "plug_inline.py"))),
    ("hooks.json listed again in plugin.json is read once", sum(l == "- [plugin:good] Stop(*) plug_swallow.py" for l in out.splitlines()) == 1),
    ("a disabled plugin (enabledPlugins false · defaultEnabled false) is not analyzed, only named", not any("plug_off.py" in l or "plug_dflt.py" in l for l in out.splitlines()) and "off@mk" in out and "dflt@mk" in out),
    ("a user skill's frontmatter hook is analyzed (label names the skill)", "- [global · skill fm] Stop(*) fm_swallow.py" in out.splitlines() and any("HIGH D2 fm_swallow.py" in l for l in lines)),
    ("a plugin skill's frontmatter hook gets ${CLAUDE_PLUGIN_ROOT}", any("HIGH D2 plug_fm.py" in l for l in lines)),
    ("an agent's frontmatter Stop hook is registered as SubagentStop", "- [global · agent ag] SubagentStop(*) agent_swallow.py" in out.splitlines()),
    ("frontmatter YAML outside the subset is D0, not guessed · 'hooks:' in the body is ignored", has("D0", "[global · skill bad]") and not any("nofm" in l for l in out.splitlines())),
    ("the YAML-subset parser matches the expected maps (and PyYAML, when installed), and rejects the rest", parser_ok),
    ("a non-Python script registered twice is analyzed once (one D6, one D2 INFO)", sum(" D6 twice.sh" in l for l in lines) == 1 and sum(" D2 " in l and "twice.sh" in l for l in lines) == 1),
    ("D6 documented plugin variables are not caught ($CLAUDE_PLUGIN_DATA, $CLAUDE_PLUGIN_OPTION_<KEY>)", not any(" D6 " in l and ("CLAUDE_PLUGIN_OPTION_TOKEN" in l or "CLAUDE_PLUGIN_DATA" in l) for l in lines)),
    ("D2 a handler that falls through and main() keeps working is MED (continue), not HIGH", any("MED  D2 continue_hook.py" in l for l in lines) and not any("HIGH D2 continue_hook.py" in l for l in lines)),
    ("D2 'except: pass' followed by more work is still HIGH", any("HIGH D2 pass_continue.py" in l for l in lines)),
    ("D2 a handler returning a helper's exit code is MED (mixed), not HIGH", any("MED  D2 mixed_exit.py" in l for l in lines) and not any("HIGH D2 mixed_exit.py" in l for l in lines)),
    ("D2 a main() handler that returns 1 is not a swallow", not any(" D2 return_one.py" in l for l in lines)),
    ("D2 a handler reporting through systemMessage is MED (reported), not HIGH", any("MED  D2 reported_hook.py" in l for l in lines) and not any("HIGH D2 reported_hook.py" in l for l in lines)),
    ("D3 hook_system_message records are counted by event", any(l.startswith("- hook_system_message") and "(Stop 1)" in l for l in out.splitlines())),
    ("D3 a PreCompact death in /compact's output is counted", any(" D3 PreCompact compact_hook.py" in l for l in lines) and not any("D3 PreCompact x.py" in l for l in lines)
     and "compact boom</local-command-stdout>" not in out),
    ("D3 a death in a subagent transcript is counted", any(" D3 SubagentStop sub_hook.py" in l for l in lines)),
    ("D3 a SessionEnd / InstructionsLoaded hook is flagged: its death is never recorded", has("D3", "SessionEnd · not recorded") and has("D3", "InstructionsLoaded · not recorded")),
    ("D3 an unmeasured event (Notification) is flagged as not measured", has("D3", "Notification · not measured")),
    ("D3 a measured, recorded event (PreToolUse) gets no note", not any(" D3 " in l and l.split(" D3 ", 1)[1].startswith("PreToolUse ·") for l in lines)),
    ("D3 death history", has("D3", "PreToolUse:Bash")),
    ("exit 0 (survey-type)", p.returncode == 0),
]
fail = 0
for name, ok in CASES:
    fail += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
if fail:
    print("\n--- doctor output ---\n" + out[-3000:] + p.stderr[-1000:])
shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{len(CASES) - fail}/{len(CASES)} passed")
sys.exit(3 if fail else 0)
