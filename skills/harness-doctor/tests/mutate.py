"""harness_doctor mutation — break one piece of check logic at a time and see whether test_doctor.py catches it."""
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
s = (HERE.parent / "scripts" / "harness_doctor.py").read_text(encoding="utf-8")
MUTANTS = {
    "top-level swallow not seen":            ('            return "continue"\n        return "swallow"\n', '            return "continue"\n        return "other"\n'),
    "auxiliary-try exclusion off":           ("if not isinstance(tr, ast.Try) or _aux_only(tr.body):", "if not isinstance(tr, ast.Try):"),
    "sentence-fragment filter off":          ('return len(s.strip()) >= 12 and " " in s.strip()', "return len(s.strip()) >= 10"),
    "stdout writes treated as aux (old rule)": ('(f.attr in ("write", "flush") and "stderr" in target)', '(f.attr in ("write", "flush") and "std" in target)'),
    "quoted-path handling off":              ('toks = shlex.split(cmd.replace("\\\\", "/"), posix=True)', 'toks = cmd.split()'),
    "documented-variable list emptied": ('"CLAUDE_EFFORT", "CLAUDE_CODE_BRIDGE_SESSION_ID"}', '"X"} and set()'),
    "documented variable prefix ignored": ('KNOWN_ENV_PREFIX = ("CLAUDE_PLUGIN_OPTION_",)', 'KNOWN_ENV_PREFIX = ("@",)'),
    "exit 2 detection off":                  ("_exit_value(n) == 2 for n in ast.walk(tree)) or \\", "False for n in ast.walk(tree)) or \\"),
    "~ expansion off": ("script = os.path.expanduser(expand_vars(script, env or {}))", "script = expand_vars(script, env or {})"),
    "settings env ignored": ('h["env"] = set(env)', 'h["env"] = set()'),
    "one project's env applied to every project": ('env = scope_env["global"] | scope_env[h["scope"]] | scope_env["managed"]', 'env = {k: v for e in scope_env.values() for k, v in e.items()} | scope_env["managed"]'),
    "shared script exempt if any registration defines it": ('script_env[sp][1] &= h["env"]', 'script_env[sp][1] |= h["env"]'),
    "scripts analyzed once per registration": ("        if sp in seen_scripts:\n", "        if False:\n"),
    "project dir not given to project hooks": ('h["vars"]["CLAUDE_PROJECT_DIR"] = str(roots[h["scope"]])', "pass"),
    "settings env not used to expand paths": (' | {k: str(v) for k, v in env.items()}', ""),
    "global hooks inherit the doctor's own CLAUDE_PROJECT_DIR": ('if k != "CLAUDE_PROJECT_DIR"', "if True"),
    "unresolved path reported as missing (D1)": ("if unresolved and not inline:", "if False:"),
    "unrecorded events treated as unmeasured": ('DEATH_UNRECORDED = {"SessionEnd", "InstructionsLoaded", "MessageDisplay", "CwdChanged"}', "DEATH_UNRECORDED = set()"),
    "unmeasured events assumed recorded": ("elif ev not in DEATH_RECORDED:", "elif False:"),
    "managed settings not read": ('files = [("managed", managed / "managed-settings.json")]', "files = []"),
    "managed env ignored": (' | scope_env[h["scope"]] | scope_env["managed"]', ' | scope_env[h["scope"]]'),
    "plugins not read": ('installed = ((read_json(reg) or {}).get("plugins") or {}) if reg.is_file() else {}', "installed = {}"),
    "disabled plugins analyzed": ("            if not on:\n", "            if False:\n"),
    "defaultEnabled ignored": ('manifest.get("defaultEnabled", True)', "True"),
    "plugin.json hooks ignored": ('decl = manifest.get("hooks")', "decl = None"),
    "CLAUDE_PLUGIN_ROOT not given": ('"CLAUDE_PLUGIN_ROOT": str(root)', '"X_ROOT": str(root)'),
    "frontmatter scan off": ('if m and re.search(r"^hooks:", m.group(1), re.M):', "if False:"),
    "'hooks:' searched in the whole file": ('re.search(r"^hooks:", m.group(1), re.M)', 're.search(r"^hooks:", txt, re.M)'),
    "compact-output deaths not read": ('if isinstance(c, str) and "<local-command-stdout>" in c:', "if False:"),
    "subagent transcripts not read": ('.rglob("*.jsonl")', '.glob("*/*.jsonl")'),
    "mixed shape off": ('            return "mixed"\n', '            return "swallow"\n'),
    "continue shape off": ('            return "continue"\n', '            return "swallow"\n'),
    "pass-only handler counted as continue": (' and not all(isinstance(st, ast.Pass) for st in h.body)', ""),
    "return of a nonzero constant read as swallow": ('if top and isinstance(n, ast.Return) and isinstance(n.value, ast.Constant)', "if False"),
    "reported shape off": ('            return "reported"\n', '            return "swallow"\n'),
    "hook_system_message not counted": ('sysmsg[a.get("hookEvent") or a.get("hookName") or "?"] += 1', "pass"),
    "block scalar accepted": ('if v[:1] in "|>{[&*!%@":', "if False:"),
    "agent Stop kept as Stop": ('if kind == "agent" and "Stop" in events:', "if False:"),
    "plugin vars not given to frontmatter hooks": ('{"origin": f"{kind} {name}", "plugin_vars": pvars}', '{"origin": f"{kind} {name}"}'),
    "frontmatter hooks not added": ("add_hooks(hooks, scope, events,", "None and add_hooks(hooks, scope, events,"),
    "single quotes kept": ('return m.group(1).replace("\'\'", "\'")', "return v"),
    "comment kept in a value": ('v = re.split(r"\\s#", v, 1)[0].rstrip()', "v = v"),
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
