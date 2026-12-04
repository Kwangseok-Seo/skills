"""harness_doctor 변이 — 점검 로직을 하나씩 망가뜨려 test_doctor.py 가 잡는지 본다."""
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
s = (HERE.parent / "scripts" / "harness_doctor.py").read_text(encoding="utf-8")
MUTANTS = {
    "최상위 삼킴을 못 봄":           ('            return "continue"\n        return "swallow"\n', '            return "continue"\n        return "other"\n'),
    "보조 try 제외 끔":             ("if not isinstance(tr, ast.Try) or _aux_only(tr.body):", "if not isinstance(tr, ast.Try):"),
    "문장 조각 필터 끔 (식별자도 복제로)": ('return len(s.strip()) >= 12 and " " in s.strip()', "return len(s.strip()) >= 10"),
    "stdout 쓰기도 보조로 봄 (옛 규칙)": ('(f.attr in ("write", "flush") and "stderr" in target)', '(f.attr in ("write", "flush") and "std" in target)'),
    "따옴표 경로 처리 끔":            ('toks = shlex.split(cmd.replace("\\\\", "/"), posix=True)', 'toks = cmd.split()'),
    "문서 변수 허용 목록 비움": ('"CLAUDE_EFFORT", "CLAUDE_CODE_BRIDGE_SESSION_ID"}', '"X"} and set()'),
    "문서 변수 접두사 무시": ('KNOWN_ENV_PREFIX = ("CLAUDE_PLUGIN_OPTION_",)', 'KNOWN_ENV_PREFIX = ("@",)'),
    "exit 2 감지 끔":               ("_exit_value(n) == 2 for n in ast.walk(tree)) or \\", "False for n in ast.walk(tree)) or \\"),
    "~ 풀기 끔": ("script = os.path.expanduser(expand_vars(script, env or {}))", "script = expand_vars(script, env or {})"),
    "settings env 무시": ('h["env"] = set(env)', 'h["env"] = set()'),
    "한 프로젝트 env 를 모든 프로젝트에 적용": ('env = scope_env["global"] | scope_env[h["scope"]] | scope_env["managed"]', 'env = {k: v for e in scope_env.values() for k, v in e.items()} | scope_env["managed"]'),
    "공유 스크립트를 등록처 하나만 정의해도 면제": ('script_env[sp][1] &= h["env"]', 'script_env[sp][1] |= h["env"]'),
    "스크립트를 등록마다 분석": ("        if sp in seen_scripts:\n", "        if False:\n"),
    "프로젝트 hook 에 프로젝트 폴더를 안 줌": ('h["vars"]["CLAUDE_PROJECT_DIR"] = str(roots[h["scope"]])', "pass"),
    "경로를 풀 때 settings env 를 안 씀": (' | {k: str(v) for k, v in env.items()}', ""),
    "전역 hook 이 진단기 자신의 CLAUDE_PROJECT_DIR 를 물려받음": ('if k != "CLAUDE_PROJECT_DIR"', "if True"),
    "풀 수 없는 경로를 '없음'(D1)으로 보고": ("if unresolved and not inline:", "if False:"),
    "기록 안 되는 이벤트를 '측정 안 함' 으로 취급": ('DEATH_UNRECORDED = {"SessionEnd", "InstructionsLoaded", "MessageDisplay", "CwdChanged"}', "DEATH_UNRECORDED = set()"),
    "재지 않은 이벤트를 기록된다고 가정": ("elif ev not in DEATH_RECORDED:", "elif False:"),
    "managed settings 안 읽음": ('files = [("managed", managed / "managed-settings.json")]', "files = []"),
    "managed env 무시": (' | scope_env[h["scope"]] | scope_env["managed"]', ' | scope_env[h["scope"]]'),
    "plugin 안 읽음": ('installed = ((read_json(reg) or {}).get("plugins") or {}) if reg.is_file() else {}', "installed = {}"),
    "꺼진 plugin 도 분석": ("            if not on:\n", "            if False:\n"),
    "defaultEnabled 무시": ('manifest.get("defaultEnabled", True)', "True"),
    "plugin.json 의 hooks 무시": ('decl = manifest.get("hooks")', "decl = None"),
    "CLAUDE_PLUGIN_ROOT 안 줌": ('"CLAUDE_PLUGIN_ROOT": str(root)', '"X_ROOT": str(root)'),
    "frontmatter 검사 끔": ('if m and re.search(r"^hooks:", m.group(1), re.M):', "if False:"),
    "'hooks:' 를 파일 전체에서 찾음": ('re.search(r"^hooks:", m.group(1), re.M)', 're.search(r"^hooks:", txt, re.M)'),
    "compact 출력 속 죽음 안 읽음": ('if isinstance(c, str) and "<local-command-stdout>" in c:', "if False:"),
    "subagent transcript 안 읽음": ('.rglob("*.jsonl")', '.glob("*/*.jsonl")'),
    "mixed 모양 끔": ('            return "mixed"\n', '            return "swallow"\n'),
    "continue 모양 끔": ('            return "continue"\n', '            return "swallow"\n'),
    "pass 만 있는 handler 도 continue 로": (' and not all(isinstance(st, ast.Pass) for st in h.body)', ""),
    "0 아닌 상수 return 을 삼킴으로": ('if top and isinstance(n, ast.Return) and isinstance(n.value, ast.Constant)', "if False"),
    "reported 모양 끔": ('            return "reported"\n', '            return "swallow"\n'),
    "hook_system_message 안 셈": ('sysmsg[a.get("hookEvent") or a.get("hookName") or "?"] += 1', "pass"),
    "블록 스칼라 허용": ('if v[:1] in "|>{[&*!%@":', "if False:"),
    "agent Stop 을 그대로 둠": ('if kind == "agent" and "Stop" in events:', "if False:"),
    "frontmatter hook 에 plugin 변수 안 줌": ('{"origin": f"{kind} {name}", "plugin_vars": pvars}', '{"origin": f"{kind} {name}"}'),
    "frontmatter hook 등록 안 함": ("add_hooks(hooks, scope, events,", "None and add_hooks(hooks, scope, events,"),
    "작은따옴표 안 벗김": ('return m.group(1).replace("\'\'", "\'")', "return v"),
    "값 속 주석 안 지움": ('v = re.split(r"\\s#", v, 1)[0].rstrip()', "v = v"),
}
bad = 0
for label, (a, b) in MUTANTS.items():
    assert s.count(a) == 1, f"{label}: 변이 지점 {s.count(a)}곳"
    m = Path(tempfile.mkdtemp()) / "harness_doctor.py"
    m.write_text(s.replace(a, b), encoding="utf-8")
    rc = subprocess.run([sys.executable, "-X", "utf8", str(HERE / "test_doctor.py"), str(m)], capture_output=True).returncode
    bad += rc == 0
    print(f"{'killed  ' if rc else 'SURVIVED'}  {label}")
sys.exit(3 if bad else 0)
