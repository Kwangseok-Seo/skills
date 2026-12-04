"""harness_doctor mutation — break one piece of check logic at a time and see whether test_doctor.py catches it."""
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
s = (HERE.parent / "scripts" / "harness_doctor.py").read_text(encoding="utf-8")
MUTANTS = {
    "top-level swallow not seen":            ('    if top:\n        return "swallow"\n', '    if top:\n        return "other"\n'),
    "auxiliary-try exclusion off":           ("if not isinstance(tr, ast.Try) or _aux_only(tr.body):", "if not isinstance(tr, ast.Try):"),
    "sentence-fragment filter off":          ('return len(s.strip()) >= 12 and " " in s.strip()', "return len(s.strip()) >= 10"),
    "stdout writes treated as aux (old rule)": ('(f.attr in ("write", "flush") and "stderr" in target)', '(f.attr in ("write", "flush") and "std" in target)'),
    "quoted-path handling off":              ('toks = shlex.split(cmd.replace("\\\\", "/"), posix=True)', 'toks = cmd.split()'),
    "documented-variable list emptied":      ('KNOWN_ENV = {"CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "CLAUDE_PLUGIN_ROOT", "CLAUDE_CODE_REMOTE"}', "KNOWN_ENV = set()"),
    "exit 2 detection off":                  ("_exit_value(n) == 2 for n in ast.walk(tree)) or \\", "False for n in ast.walk(tree)) or \\"),
    "~ expansion off": ("        script = os.path.expanduser(script)\n", "        script = script\n"),
    "settings env ignored": ('h["env"] = scope_env["global"] | scope_env[h["scope"]]', 'h["env"] = set()'),
    "one project's env applied to every project": ('h["env"] = scope_env["global"] | scope_env[h["scope"]]', 'h["env"] = set().union(*scope_env.values())'),
    "shared script exempt if any registration defines it": ('py_env[sp][1] &= h["env"]', 'py_env[sp][1] |= h["env"]'),
}
bad = 0
for label, (a, b) in MUTANTS.items():
    assert s.count(a) == 1, f"{label}: {s.count(a)} mutation sites"
    m = Path(tempfile.mkdtemp()) / "harness_doctor.py"
    m.write_text(s.replace(a, b), encoding="utf-8")
    rc = subprocess.run([sys.executable, "-X", "utf8", str(HERE / "test_doctor.py"), str(m)], capture_output=True).returncode
    bad += rc == 0
    print(f"{'killed  ' if rc else 'SURVIVED'}  {label}")
sys.exit(3 if bad else 0)
