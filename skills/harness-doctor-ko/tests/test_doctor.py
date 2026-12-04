"""harness_doctor 시험 — 실제로 나왔던 결함 모양을 fixture 로 만들고, 잡아야 할 것과 잡으면 안 되는 것을 본다.
인자1 = 시험할 doctor 경로 (기본: ../scripts/harness_doctor.py — 변이본도 같은 시험으로 돌린다)."""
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
    # 고치기 전 hook 모양: 최상위 except 가 exit 0
    "old_swallow.py": 'import sys, json\n\ndef main():\n    json.load(sys.stdin)\n    return 0\n\nif __name__ == "__main__":\n    try:\n        sys.exit(main())\n    except Exception:\n        sys.exit(0)\n',
    # 입력 읽기를 내부 함수가 {} 로 삼키는 모양
    "inner_swallow.py": 'import sys, json\n\ndef _safe_load():\n    try:\n        return json.loads(sys.stdin.read())\n    except Exception:\n        return {}\n\ndef main():\n    _safe_load()\n    return 0\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    # 고친 뒤 모양: reconfigure/stderr 쓰기만 삼키고 죽음은 exit 1
    "clean.py": 'import sys, json\nTAG = "[clean]"\nif hasattr(sys.stdout, "reconfigure"):\n    try:\n        sys.stdout.reconfigure(encoding="utf-8")\n    except Exception:\n        pass\n\ndef main():\n    json.load(sys.stdin)\n    return 0\n\nif __name__ == "__main__":\n    try:\n        sys.exit(main())\n    except Exception as e:\n        try:\n            sys.stderr.write(f"{TAG} crashed: {e}")\n        except Exception:\n            pass\n        sys.exit(1)\n',
    # 본업(stdout 쓰기)을 pass 로 삼키는 모양
    "stdout_swallow.py": 'import sys\nPROMPT = "x"\n\ndef main():\n    try:\n        sys.stdout.buffer.write(PROMPT.encode("utf-8"))\n    except Exception:\n        pass\n    return 0\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    # 계약이 섞인 차단 hook, 태그 없음
    "mixed.py": 'import sys, json\n\ndef main():\n    print(json.dumps({"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "general-purpose subagent 호출 시 model 이 필수입니다"}}))\n    return 2\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
    # sys.exit(2) 로 막는 hook (return 2 와 다른 형태)
    "exit2.py":'import sys, json\nTAG = "[exit2]"\n\ndef main():\n    print(json.dumps({"hookSpecificOutput": {"permissionDecision": "deny"}}))\n\nif __name__ == "__main__":\n    main()\n    sys.exit(2)\n',
    # 태그 있는 차단 hook — 계기판이 문구를 복제할 대상
    "tagged.py": 'import sys, json\nTAG = "[tagged-block]"\nREASON = f"{TAG} 이 명령은 쓴 대로 실행되지 않는다 — 다시 써라"\n\ndef main():\n    print(json.dumps({"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": REASON}}))\n    return 0\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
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
        {"type": "command", "command": f'{PY} "{H}/clean.py"'},          # 따옴표 경로
        {"type": "command", "command": f"C:/nope/python.exe {H}/clean.py"},  # 없는 실행 파일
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
(proot / "proj" / "tools" / "dash.py").write_text('BLOCKED = "이 명령은 쓴 대로 실행되지 않는다"\n', encoding="utf-8")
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
    ("D2 HIGH 최상위 삼킴 (고치기 전 모양)", has("D2", "old_swallow.py") and any("HIGH D2 old_swallow.py" in l for l in lines)),
    ("D2 MED 내부 삼킴 (_safe_load → {})", any("MED  D2 inner_swallow.py" in l for l in lines)),
    ("D2 고친 모양은 안 잡힘 (보조 try 제외)", not has("D2", "clean.py")),
    ("D2 본업 stdout 쓰기를 삼킴 (main 최상위 try)", any("HIGH D2 stdout_swallow.py" in l for l in lines)),
    ("D1 없는 실행 파일", has("D1", "clean.py") or any("D1" in l for l in lines)),
    ("따옴표 경로 hook 도 분석됨 (clean.py 두 줄 · 건너뜀 없음)",
     sum(l.startswith("- [") and "SessionStart(*) clean.py" in l for l in out.splitlines()) == 2
     and not any(" D0 " in l and "clean.py" in l for l in lines)),
    ("D4 deny JSON + exit 2 혼용 (return 2)", has("D4", "mixed.py") and "함께" in out),
    ("D4 deny JSON + exit 2 혼용 (sys.exit(2))", has("D4", "exit2.py")),
    ("D4 태그 없는 차단", "태그(TAG 상수)가 없다" in out),
    ("D4 태그 있는 차단은 안 잡힘", not has("D4", "tagged.py")),
    ("D5 계기판이 문장 조각 복제", has("D5", "dash.py")),
    ("D5 태그 그대로 복제", has("D5", "dash_tag.py")),
    ("D5 식별자 한 단어는 안 잡힘", not has("D5", "dash_ident.py")),
    ("D6 $CLAUDE_TOOL_INPUT", "CLAUDE_TOOL_INPUT" in out and any(" D6 " in l for l in lines)),
    ("D6 문서에 있는 $CLAUDE_PROJECT_DIR 은 안 잡힘", "$CLAUDE_PROJECT_DIR 를 읽는다" not in out),  # 목록 줄의 명령 문자열이 아니라 발견 문구로 판정
    ("~ 경로를 푼다: D1 없음, 그 hook 의 삼킴을 찾음", not has("D1", "tilde_swallow.py") and any("HIGH D2 tilde_swallow.py" in l for l in lines)),
    ("D6 전역 settings env 가 정의한 변수는 안 잡힘 (프로젝트 hook 도)", not any(" D6 " in l and "CLAUDE_CONTEXT_WINDOW" in l for l in lines)),
    ("D6 프로젝트 env 는 그 프로젝트 hook 을 덮는다", not any(" D6 [proj]" in l and "CLAUDE_PROJ_ONLY" in l for l in lines)),
    ("D6 프로젝트 env 는 다른 프로젝트 hook 에 닿지 않는다", any(" D6 [other]" in l and "CLAUDE_PROJ_ONLY" in l for l in lines)),
    ("D6 두 프로젝트가 공유한 스크립트는 모든 등록처가 정의한 변수만 면제", has("D6", "shared_env.py")),
    ("프로젝트 hook 의 $CLAUDE_PROJECT_DIR 는 그 프로젝트로 푼다 (분석됨, D1 없음)", not any(" D1 [proj]" in l and "projdir_swallow.py" in l for l in lines) and any("HIGH D2 projdir_swallow.py" in l for l in lines)
     and any(" D1 [other]" in l and "projdir_swallow.py" in l for l in lines)),  # other has no hooks_p: resolved per project
    ("경로의 $HOME 은 환경에서 푼다", not has("D1", "home_swallow.py") and any("HIGH D2 home_swallow.py" in l for l in lines)),
    ("settings env 의 ${VAR} 를 경로에서 푼다", not has("D1", "envdir_swallow.py") and any("HIGH D2 envdir_swallow.py" in l for l in lines)),
    ("전역 hook 의 $CLAUDE_PROJECT_DIR 경로는 D1 이 아니라 D0 (풀 수 없음)", has("D0", "proj_rel.py") and not has("D1", "proj_rel.py")),
    ("managed settings 와 managed-settings.d 의 hook 을 분석", any("HIGH D2 managed_swallow.py" in l for l in lines) and any("HIGH D2 dropin_swallow.py" in l for l in lines)),
    ("managed env 는 모든 hook 에 적용", not any(" D6 " in l and "CLAUDE_MANAGED_VAR" in l for l in lines)),
    ("켜진 plugin 의 hook 을 분석 (hooks.json, plugin.json 경로, 인라인 맵)", all(any(f"HIGH D2 {n}" in l for l in lines) for n in ("plug_swallow.py", "plug_more.py", "plug_inline.py"))),
    ("plugin.json 에 다시 적힌 hooks.json 은 한 번만 읽음", sum(l == "- [plugin:good] Stop(*) plug_swallow.py" for l in out.splitlines()) == 1),
    ("꺼진 plugin (enabledPlugins false · defaultEnabled false) 은 분석하지 않고 이름만 출력", not any("plug_off.py" in l or "plug_dflt.py" in l for l in out.splitlines()) and "off@mk" in out and "dflt@mk" in out),
    ("사용자 스킬 frontmatter hook 을 분석 (라벨에 스킬 이름)", "- [global · skill fm] Stop(*) fm_swallow.py" in out.splitlines() and any("HIGH D2 fm_swallow.py" in l for l in lines)),
    ("plugin 스킬 frontmatter hook 에 ${CLAUDE_PLUGIN_ROOT} 를 준다", any("HIGH D2 plug_fm.py" in l for l in lines)),
    ("agent frontmatter 의 Stop hook 은 SubagentStop 으로 등록", "- [global · agent ag] SubagentStop(*) agent_swallow.py" in out.splitlines()),
    ("부분집합 밖의 frontmatter YAML 은 추측하지 않고 D0 · 본문의 'hooks:' 는 무시", has("D0", "[global · skill bad]") and not any("nofm" in l for l in out.splitlines())),
    ("YAML 부분집합 파서가 기대한 맵(PyYAML 이 있으면 그것과도)과 같고, 나머지는 거부", parser_ok),
    ("두 곳에 등록된 비 Python 스크립트는 한 번만 분석 (D6 하나, D2 INFO 하나)", sum(" D6 twice.sh" in l for l in lines) == 1 and sum(" D2 " in l and "twice.sh" in l for l in lines) == 1),
    ("D6 문서에 있는 plugin 변수는 안 잡힘 ($CLAUDE_PLUGIN_DATA, $CLAUDE_PLUGIN_OPTION_<KEY>)", not any(" D6 " in l and ("CLAUDE_PLUGIN_OPTION_TOKEN" in l or "CLAUDE_PLUGIN_DATA" in l) for l in lines)),
    ("D2 빠져나와 main() 이 계속 일하는 handler 는 HIGH 가 아니라 MED (continue)", any("MED  D2 continue_hook.py" in l for l in lines) and not any("HIGH D2 continue_hook.py" in l for l in lines)),
    ("D2 'except: pass' 뒤에 계속 일해도 여전히 HIGH", any("HIGH D2 pass_continue.py" in l for l in lines)),
    ("D2 helper 의 종료 코드를 돌려주는 handler 는 HIGH 가 아니라 MED (mixed)", any("MED  D2 mixed_exit.py" in l for l in lines) and not any("HIGH D2 mixed_exit.py" in l for l in lines)),
    ("D2 1 을 돌려주는 main() handler 는 삼킴이 아님", not any(" D2 return_one.py" in l for l in lines)),
    ("D2 systemMessage 로 알리는 handler 는 HIGH 가 아니라 MED (reported)", any("MED  D2 reported_hook.py" in l for l in lines) and not any("HIGH D2 reported_hook.py" in l for l in lines)),
    ("D3 hook_system_message 기록을 이벤트별로 센다", any(l.startswith("- hook_system_message") and "(Stop 1)" in l for l in out.splitlines())),
    ("D3 /compact 출력 속 PreCompact 죽음을 센다", any(" D3 PreCompact compact_hook.py" in l for l in lines) and not any("D3 PreCompact x.py" in l for l in lines)
     and "compact boom</local-command-stdout>" not in out),
    ("D3 subagent transcript 의 죽음을 센다", any(" D3 SubagentStop sub_hook.py" in l for l in lines)),
    ("D3 SessionEnd / InstructionsLoaded hook 은 표시: 죽어도 기록이 안 남는다", has("D3", "SessionEnd · 기록 안 됨") and has("D3", "InstructionsLoaded · 기록 안 됨")),
    ("D3 재지 않은 이벤트(Notification)는 '측정 안 함' 으로 표시", has("D3", "Notification · 측정 안 함")),
    ("D3 기록된다고 잰 이벤트(PreToolUse)에는 메모 없음", not any(" D3 " in l and l.split(" D3 ", 1)[1].startswith("PreToolUse ·") for l in lines)),
    ("D3 사망 이력", has("D3", "PreToolUse:Bash")),
    ("exit 0 (조사형)", p.returncode == 0),
]
fail = 0
for name, ok in CASES:
    fail += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
if fail:
    print("\n--- doctor 출력 ---\n" + out[-3000:] + p.stderr[-1000:])
shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{len(CASES) - fail}/{len(CASES)} passed")
sys.exit(3 if fail else 0)
