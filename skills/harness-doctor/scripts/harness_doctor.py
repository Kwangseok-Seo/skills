"""harness doctor — a read-only check that hooks and what surrounds them are alive and doing their job.

    python -X utf8 harness_doctor.py [--claude-home DIR] [--projects-root DIR]

It **never runs a hook** (some hooks write files). Static analysis of hook sources + transcript counts + environment probes.
Survey-type: it lists findings and passes no verdict, so it always exits 0. Each finding carries a severity (HIGH/MED/INFO),
and 'judge' when a person has to decide.

Checks (each one is a defect that actually showed up when this was built):
  D1 interpreter / script exists         — if not, exit 127 every time: recorded, but the hook does nothing
  D2 exception swallowed with exit 0     — then Claude Code never records hook_non_blocking_error
  D3 death history (hook_non_blocking_error) — a transcript attachment the model never sees
  D4 blocking contract                   — deny JSON mixed with exit 2, missing tag
  D5 other code copying a hook's wording — a dashboard that counts by wording silently drops to 0 when it changes
  D6 unverified environment variables    — hook input is stdin JSON; an undocumented $CLAUDE_* may be empty
  D7 injection count / size (hook_success) — context cost, warning-hook candidates (relay rate is a judgment step)
  D8 environment                         — locale (does wc -m count bytes), console encoding, command-rewriting hooks
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import warnings
from collections import Counter, defaultdict
from pathlib import Path

# Variables Claude Code is documented to give a hook process (anything else is 'unverified' — judge)
KNOWN_ENV = {"CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "CLAUDE_PLUGIN_ROOT", "CLAUDE_CODE_REMOTE"}
# Whether a hook's death on an event reaches the transcript — measured with claude -p (Claude Code 2.1.336, Windows and macOS).
# Not asked at run time: the only way to know is to make a hook die. Events in neither set have not been measured.
DEATH_RECORDED = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}
DEATH_UNRECORDED = {"SessionEnd", "InstructionsLoaded"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "Sessions", "out", "data", "target", "dist", "build"}
findings: list[tuple[str, str, str, str]] = []  # (id, severity, target, evidence)


def find(check, sev, target, evidence):
    findings.append((check, sev, target, evidence))


# ── collect ──────────────────────────────────────────────────────────────────
def load_hooks(claude_home: Path, projects_root: Path | None):
    files = [("global", claude_home / "settings.json"), ("global", claude_home / "settings.local.json")]
    if projects_root:
        for p in sorted(projects_root.iterdir()):
            for n in ("settings.json", "settings.local.json"):
                files.append((p.name, p / ".claude" / n))
    roots = {p.name: p for p in projects_root.iterdir()} if projects_root else {}
    hooks, scope_env = [], defaultdict(dict)
    for scope, f in files:
        if not f.is_file():
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            find("D0", "HIGH", str(f), f"settings did not parse: {e}")
            continue
        # a settings file's "env" block reaches the hook processes of its own scope — every hook, for the global one
        if isinstance(d.get("env"), dict):
            scope_env[scope].update(d["env"])
        for event, groups in (d.get("hooks") or {}).items():
            for g in groups or []:
                for h in g.get("hooks") or []:
                    if h.get("type", "command") == "command":
                        hooks.append({"scope": scope, "event": event, "matcher": g.get("matcher", ""),
                                      "command": h.get("command", ""), "timeout": h.get("timeout")})
    for h in hooks:
        env = scope_env["global"] | scope_env[h["scope"]]
        h["env"] = set(env)
        # what the shell sees when it expands the command: the process environment, the settings env, the project dir
        h["vars"] = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"} | {k: str(v) for k, v in env.items()}
        if h["scope"] in roots:
            h["vars"]["CLAUDE_PROJECT_DIR"] = str(roots[h["scope"]])
    return hooks


SCRIPT_EXT = (".py", ".ps1", ".sh", ".js", ".mjs", ".cjs", ".ts", ".rb")


def expand_vars(s: str, env: dict) -> str:
    """$VAR and ${VAR} as the shell expands them; a name env lacks is left as written."""
    return re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: env.get(m.group(1) or m.group(2), m.group(0)), s)


def parse_command(cmd: str, env: dict | None = None):
    """(executable, script path, inline?). Handles quoted paths and Windows backslash paths."""
    try:
        toks = shlex.split(cmd.replace("\\", "/"), posix=True)
    except ValueError:
        toks = cmd.split()
    exe = toks[0] if toks else ""
    script = next((t for t in toks[1:] if t.lower().endswith(SCRIPT_EXT)), None)
    if script is None and exe.lower().endswith(SCRIPT_EXT):
        script = exe
    inline = script is None and bool(re.search(r"[|;&$`]|\bif\b", cmd))
    # the shell expands $VAR and a leading ~ before running the hook; Path() does neither
    exe = os.path.expanduser(expand_vars(exe, env or {}))
    if script:
        script = os.path.expanduser(expand_vars(script, env or {}))
    return exe, script, inline


def exists_exe(exe: str) -> bool:
    if not exe:
        return False
    if "/" in exe or ":" in exe:
        return Path(exe).exists()
    return shutil.which(exe) is not None


# ── D2 · D4: static analysis of Python hooks ────────────────────────────────
BROAD = {"Exception", "BaseException"}


def _is_broad(h: ast.ExceptHandler) -> bool:
    t = h.type
    if t is None:
        return True
    names = [t] if not isinstance(t, ast.Tuple) else list(t.elts)
    return any(isinstance(n, ast.Name) and n.id in BROAD for n in names)


def _exit_value(call: ast.Call):
    f = call.func
    if isinstance(f, ast.Attribute) and f.attr == "exit" and isinstance(f.value, ast.Name) and f.value.id in ("sys", "os"):
        if not call.args:
            return 0
        a = call.args[0]
        return a.value if isinstance(a, ast.Constant) else "dynamic"
    return None


def _handler_outcome(h: ast.ExceptHandler, top: bool) -> str:
    """'raise' | 'nonzero' | 'swallow'. With top=True, falling off the end is also exit 0, so swallow."""
    for n in ast.walk(ast.Module(body=h.body, type_ignores=[])):
        if isinstance(n, ast.Raise):
            return "raise"
        if isinstance(n, ast.Call):
            v = _exit_value(n)
            if v not in (None, 0):
                return "nonzero"
    if top:
        return "swallow"
    for n in ast.walk(ast.Module(body=h.body, type_ignores=[])):
        if isinstance(n, (ast.Pass, ast.Continue)):
            return "swallow"
        if isinstance(n, ast.Return):
            v = n.value
            if v is None or (isinstance(v, ast.Constant) and v.value in (0, None, "", False)) or \
               (isinstance(v, (ast.Dict, ast.List, ast.Tuple)) and not getattr(v, "keys", getattr(v, "elts", None))):
                return "swallow"
        if isinstance(n, ast.Call) and _exit_value(n) == 0:
            return "swallow"
    return "other"


def _aux_only(body) -> bool:
    """Is the try body only auxiliary calls: reconfigure on any std stream, or write/flush on **stderr** (the death notice)?
    Writing to stdout is the hook's real work, not auxiliary (an earlier rule let a hook swallow its stdout write)."""
    for st in body:
        if not (isinstance(st, ast.Expr) and isinstance(st.value, ast.Call)):
            return False
        f = st.value.func
        if not isinstance(f, ast.Attribute):
            return False
        target = ast.unparse(f.value)
        if not ((f.attr == "reconfigure" and "std" in target) or (f.attr in ("write", "flush") and "stderr" in target)):
            return False
    return True


def analyze_python(path: Path):
    src = path.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src)
    top_nodes = set()
    for node in tree.body:
        if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            top_nodes |= {id(n) for n in ast.walk(node)}
    # a try at the top of main() is effectively top level too
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            for st in node.body:
                if isinstance(st, ast.Try):
                    top_nodes |= {id(h) for h in st.handlers}
    swallows = []
    for tr in ast.walk(tree):
        if not isinstance(tr, ast.Try) or _aux_only(tr.body):
            continue   # a try that only writes the death notice or sets console encoding may swallow
        for node in tr.handlers:
            if not _is_broad(node):
                continue
            top = id(node) in top_nodes
            if _handler_outcome(node, top) == "swallow":
                swallows.append((node.lineno, "top" if top else "inner"))
    has_json_deny = '"permissionDecision"' in src or "'permissionDecision'" in src or '"decision"' in src
    exit2 = any(isinstance(n, ast.Call) and _exit_value(n) == 2 for n in ast.walk(tree)) or \
        any(isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) and n.value.value == 2 for n in ast.walk(tree))
    tag = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "TAG" for t in node.targets) \
           and isinstance(node.value, ast.Constant):
            tag = node.value.value
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                  and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    literals = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and id(n) not in docstrings and len(n.value) >= 20}
    for n in ast.walk(tree):   # the fixed parts of an f-string are wording too
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str) and len(v.value) >= 20:
                    literals.add(v.value)
    env = set(re.findall(r"""environ(?:\.get)?\(?\[?["'](CLAUDE_[A-Z_]+)""", src))
    return {"swallows": swallows, "json_deny": has_json_deny, "exit2": exit2, "tag": tag,
            "literals": literals, "env": env}


# ── D3 · D7: one pass over transcripts ──────────────────────────────────────
def scan_transcripts(claude_home: Path):
    died = Counter()
    died_ex = {}
    inj = defaultdict(lambda: [0, 0])
    files = list((claude_home / "projects").glob("*/*.jsonl"))
    for f in files:
        with f.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"hook_' not in line:
                    continue
                try:
                    a = json.loads(line).get("attachment")
                except Exception:
                    continue
                if not isinstance(a, dict):
                    continue
                if a.get("type") == "hook_non_blocking_error":
                    k = (a.get("command") or a.get("hookName") or "?")
                    died[k] += 1
                    died_ex[k] = (a.get("hookName"), a.get("exitCode"), (a.get("stderr") or "")[:120])
                elif a.get("type") == "hook_success":
                    content = a.get("content") or a.get("stdout") or ""
                    if isinstance(content, str) and content.strip():
                        k = (a.get("command") or a.get("hookName") or "?")
                        inj[k][0] += 1
                        inj[k][1] += len(content)
    return len(files), died, died_ex, inj


# ── D5: does other code copy a hook's wording ───────────────────────────────
def _prose(s: str) -> bool:
    """Is it a piece of a sentence? Single identifiers ('PowerShell', 'subagent_type') overlap by chance (most of 36 on the first run)."""
    return len(s.strip()) >= 12 and " " in s.strip()


def scan_duplicates(roots, hook_literals, hook_tags):
    """Does another .py use a hook's tag verbatim, or hold a sentence fragment of its block reason?"""
    if not hook_literals:
        return
    hook_set = {Path(p).resolve() for p in hook_literals}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and d != "site-packages"]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                p = Path(dirpath) / fn
                if p.resolve() in hook_set or p.stat().st_size > 2_000_000:
                    continue
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    continue
                lits = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                        and isinstance(n.value, str) and 10 <= len(n.value) <= 200}
                for hook, hl in hook_literals.items():
                    tag = hook_tags.get(hook)
                    hit = next((l for l in lits if tag and l == tag), None) or \
                        next((l for l in lits if _prose(l) and any(l in h for h in hl)), None)
                    if hit:
                        find("D5", "MED", str(p), f"copies the {'tag' if hit == tag else 'wording'} of hook `{Path(hook).name}`: "
                             f"{hit[:60]!r} — silently 0 once the wording changes. Import the hook (judge if it is a legacy-data exception)")


# ── D8: environment ─────────────────────────────────────────────────────────
def check_env(hooks):
    lang = os.environ.get("LANG", "")
    wc = shutil.which("wc")
    if wc:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as t:
            t.write("가나다")
        try:
            out = subprocess.run([wc, "-m", t.name], capture_output=True, text=True).stdout.split()
            n = int(out[0]) if out else -1
        finally:
            os.unlink(t.name)
        if n != 3:
            find("D8", "MED", "wc -m", f"counts '가나다' (3 characters) as {n} (LANG={lang!r}) — count characters with Python or LANG=C.UTF-8")
    enc = subprocess.run([sys.executable, "-c", "import sys;print(sys.stdout.encoding)"],
                         capture_output=True, text=True).stdout.strip()
    if enc.lower().replace("-", "") not in ("utf8",):
        find("D8", "MED", "python stdout", f"default encoding {enc} — may crash on non-ASCII output. Run with -X utf8")
    for h in hooks:
        if h["event"] == "PreToolUse" and re.search(r"Bash", h["matcher"] or "") and not parse_command(h["command"])[1]:
            find("D8", "INFO", h["command"][:60], "a Bash PreToolUse hook that is not a script — may rewrite commands. "
                 "Run a repro probe on the Bash tool command line (commands inside a file are not rewritten) · judge")


# ── run ─────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--claude-home", default=str(Path.home() / ".claude"))
    ap.add_argument("--projects-root", default=None)
    a = ap.parse_args()
    home = Path(a.claude_home)
    proot = Path(a.projects_root) if a.projects_root else None

    hooks = load_hooks(home, proot)
    print(f"# harness doctor\nclaude-home={home}  projects-root={proot}\n\n## {len(hooks)} hooks")
    literals, tags = {}, {}
    seen_scripts, py_env = {}, {}
    for h in hooks:
        exe, script, inline = parse_command(h["command"], h["vars"])
        label = f"[{h['scope']}] {h['event']}({h['matcher'] or '*'}) {Path(script).name if script else h['command'][:50]}"
        print(f"- {label}")
        unresolved = [x for x in (exe, script) if x and "$" in x]
        if unresolved and not inline:
            find("D0", "INFO", label, f"the path has a variable the doctor cannot resolve: {' '.join(unresolved)} — not analyzed (a global hook using $CLAUDE_PROJECT_DIR depends on the project it runs in) · judge")
            continue
        if not exists_exe(exe) and not inline:
            find("D1", "HIGH", label, f"interpreter not found: {exe} — exit 127 every time")
        if script and not Path(script).exists():
            find("D1", "HIGH", label, f"script not found: {script}")
            continue
        if inline:
            for v in sorted(set(re.findall(r"\$\{?(CLAUDE_[A-Z_]+)", h["command"])) - KNOWN_ENV - h["env"]):
                find("D6", "MED", label, f"inline command reads ${v} — not a documented variable. Hook input is stdin JSON · judge (check in a transcript whether it is set)")
            continue
        if not script:
            # do not skip an unanalyzed hook in silence — the checker's own silent failure (found by mutation)
            find("D0", "INFO", label, "found no script path in the command, so it was not analyzed (normal for an external binary) · judge")
            continue
        sp = Path(script)
        if sp.suffix != ".py":
            txt = sp.read_text(encoding="utf-8", errors="replace")
            for v in sorted(set(re.findall(r"(?:\$env:|\$\{?)(CLAUDE_[A-Z_]+)", txt)) - KNOWN_ENV - h["env"]):
                find("D6", "MED", label, f"reads ${v} — not a documented variable · judge")
            find("D2", "INFO", label, f"{sp.suffix} is not analyzed — a person checks its exit code on failure · judge")
            continue
        if sp in seen_scripts:
            seen_scripts[sp].append(h["scope"])
            if sp in py_env:
                py_env[sp][1] &= h["env"]
            continue
        seen_scripts[sp] = [h["scope"]]
        try:
            r = analyze_python(sp)
        except SyntaxError as e:
            find("D2", "HIGH", label, f"did not parse {e}")
            continue
        for line, where in r["swallows"]:
            sev = "HIGH" if where == "top" else "MED"
            find("D2", sev, f"{sp.name}:{line}", f"a broad except swallows with exit 0 ({'top level' if where == 'top' else 'inner'}) "
                 f"— its death leaves no hook_non_blocking_error. Use stderr + exit 1")
        can_block = h["event"] in ("PreToolUse", "UserPromptSubmit", "Stop", "SubagentStop", "PostToolUse", "PermissionRequest")
        if r["json_deny"] and r["exit2"]:
            find("D4", "MED", sp.name, "uses deny JSON and exit 2 together — its contract differs from other hooks")
        if can_block and (r["json_deny"] or r["exit2"]) and not r["tag"]:
            find("D4", "MED", sp.name, "the block reason has no unique tag (TAG constant) — dashboards end up counting by wording")
        py_env[sp] = [r["env"], set(h["env"])]
        if r["json_deny"] or r["exit2"]:
            literals[str(sp)] = r["literals"]
            if r["tag"]:
                tags[str(sp)] = r["tag"]
    # a script registered in several places is exempt only from the variables every one of those places defines
    for sp, (reads, allowed) in py_env.items():
        for v in sorted(reads - KNOWN_ENV - allowed):
            find("D6", "MED", sp.name, f"os.environ[{v!r}] — not a documented variable · judge")
    # every event not measured as recorded gets a note, so '0 recorded deaths' is never read as covering it
    for ev, n in sorted(Counter(h["event"] for h in hooks).items()):
        if ev in DEATH_UNRECORDED:
            find("D3", "INFO", f"{ev} · not recorded", f"{n} hook(s). A death on this event leaves nothing in the transcript — no hook_non_blocking_error, and no hook_success either — so D3 and D7 cannot see it. The hook's own log file is the only channel · judge")
        elif ev not in DEATH_RECORDED:
            find("D3", "INFO", f"{ev} · not measured", f"{n} hook(s). Whether a death on this event is recorded has not been measured — run the D2 · D3 experiment in SKILL.md before trusting 0 deaths · judge")
    for sp, scopes in seen_scripts.items():
        if len(scopes) > 1:
            print(f"  (shared hook) {sp.name}: {len(scopes)} places — {', '.join(scopes)}")

    nfiles, died, died_ex, inj = scan_transcripts(home)
    print(f"\n## {nfiles} transcripts")
    print(f"- hook_non_blocking_error: {sum(died.values())}")
    for k, n in died.most_common():
        hn, ec, err = died_ex[k]
        find("D3", "MED", f"{hn} {str(k)[:50]}", f"died {n} times (exit={ec}) {err}")
    if not died:
        find("D3", "INFO", "transcripts", f"0 recorded hook deaths — with a D2 swallow, 'never died' and 'died unseen' look the same. Deaths on {', '.join(sorted(DEATH_UNRECORDED))} are never recorded · judge")
    print("- hook_success injections (top 10, count · average characters):")
    for k, (n, total) in sorted(inj.items(), key=lambda kv: -kv[1][1])[:10]:
        print(f"    {n:5}  avg {total // max(n, 1):6}  {str(k)[:70]}")

    roots = [home / "hooks"] + ([proot] if proot else [])
    scan_duplicates(roots, literals, tags)
    check_env(hooks)

    print(f"\n## {len(findings)} findings")
    sev_order = {"HIGH": 0, "MED": 1, "INFO": 2}
    for c, s, t, e in sorted(findings, key=lambda x: (sev_order[x[1]], x[0])):
        print(f"- {s:4} {c} {t}\n      {e}")
    print("\n" + " · ".join(f"{k}={v}" for k, v in sorted(Counter(f[1] for f in findings).items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
