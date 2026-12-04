"""harness_doctor 변이 — 점검 로직을 하나씩 망가뜨려 test_doctor.py 가 잡는지 본다."""
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
s = (HERE.parent / "scripts" / "harness_doctor.py").read_text(encoding="utf-8")
MUTANTS = {
    "최상위 삼킴을 못 봄":           ('    if top:\n        return "swallow"\n', '    if top:\n        return "other"\n'),
    "보조 try 제외 끔":             ("if not isinstance(tr, ast.Try) or _aux_only(tr.body):", "if not isinstance(tr, ast.Try):"),
    "문장 조각 필터 끔 (식별자도 복제로)": ('return len(s.strip()) >= 12 and " " in s.strip()', "return len(s.strip()) >= 10"),
    "stdout 쓰기도 보조로 봄 (옛 규칙)": ('(f.attr in ("write", "flush") and "stderr" in target)', '(f.attr in ("write", "flush") and "std" in target)'),
    "따옴표 경로 처리 끔":            ('toks = shlex.split(cmd.replace("\\\\", "/"), posix=True)', 'toks = cmd.split()'),
    "문서 변수 허용 목록 비움":        ('KNOWN_ENV = {"CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "CLAUDE_PLUGIN_ROOT", "CLAUDE_CODE_REMOTE"}', "KNOWN_ENV = set()"),
    "exit 2 감지 끔":               ("_exit_value(n) == 2 for n in ast.walk(tree)) or \\", "False for n in ast.walk(tree)) or \\"),
    "~ 풀기 끔": ("        script = os.path.expanduser(script)\n", "        script = script\n"),
    "settings env 무시": ('h["env"] = scope_env["global"] | scope_env[h["scope"]]', 'h["env"] = set()'),
    "한 프로젝트 env 를 모든 프로젝트에 적용": ('h["env"] = scope_env["global"] | scope_env[h["scope"]]', 'h["env"] = set().union(*scope_env.values())'),
    "공유 스크립트를 등록처 하나만 정의해도 면제": ('py_env[sp][1] &= h["env"]', 'py_env[sp][1] |= h["env"]'),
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
