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
}
for n in ("home_swallow.py", "envdir_swallow.py"):
    files[n] = files["old_swallow.py"]
for n, s in files.items():
    (hooks / n).write_text(s, encoding="utf-8")
(proot / "proj" / "hooks_p" / "projdir_swallow.py").write_text(files["old_swallow.py"], encoding="utf-8")

settings = {"env": {"CLAUDE_CONTEXT_WINDOW": "1000000", "HOOKS_DIR": H}, "hooks": {
    "SessionStart": [{"matcher": "", "hooks": [
        {"type": "command", "command": f"{PY} {H}/old_swallow.py"},
        {"type": "command", "command": f'{PY} "{H}/clean.py"'},          # 따옴표 경로
        {"type": "command", "command": f"C:/nope/python.exe {H}/clean.py"},  # 없는 실행 파일
        {"type": "command", "command": f"{PY} {H}/stdout_swallow.py"},
        {"type": "command", "command": f"{PY} $HOME/claude/hooks/home_swallow.py"},
        {"type": "command", "command": f'{PY} "${{HOOKS_DIR}}/envdir_swallow.py"'},
        {"type": "command", "command": f'{PY} "$CLAUDE_PROJECT_DIR"/hooks_p/proj_rel.py'},
    ]}],
    "SessionEnd": [{"hooks": [{"type": "command", "command": f"{PY} {H}/clean.py"}]}],
    "InstructionsLoaded": [{"hooks": [{"type": "command", "command": f"{PY} {H}/clean.py"}]}],
    "PreCompact": [{"hooks": [{"type": "command", "command": f"{PY} {H}/clean.py"}]}],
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

p = subprocess.run([sys.executable, "-X", "utf8", str(DOCTOR), "--claude-home", str(home), "--projects-root", str(proot)],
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
    ("D3 SessionEnd / InstructionsLoaded hook 은 표시: 죽어도 기록이 안 남는다", has("D3", "SessionEnd · 기록 안 됨") and has("D3", "InstructionsLoaded · 기록 안 됨")),
    ("D3 재지 않은 이벤트(PreCompact)는 '측정 안 함' 으로 표시", has("D3", "PreCompact · 측정 안 함")),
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
