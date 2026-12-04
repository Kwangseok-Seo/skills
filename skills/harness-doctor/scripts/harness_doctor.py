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

# Variables Claude Code is documented to give a hook process (hooks and plugins reference; anything else is 'unverified' — judge)
KNOWN_ENV = {"CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "CLAUDE_CODE_REMOTE",
             "CLAUDE_EFFORT", "CLAUDE_CODE_BRIDGE_SESSION_ID"}
KNOWN_ENV_PREFIX = ("CLAUDE_PLUGIN_OPTION_",)
# Whether a hook's death on an event reaches the transcript — measured with claude -p (Claude Code 2.1.336, Windows; InstructionsLoaded
# also macOS). PreCompact · PostCompact deaths appear as a 'failed:' line in /compact's output, not as an attachment.
# Not asked at run time: the only way to know is to make a hook die. Events in neither set have not been measured
# (most cannot be triggered in claude -p).
DEATH_RECORDED = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch",
                  "Stop", "SubagentStart", "SubagentStop", "PreCompact", "PostCompact"}
DEATH_UNRECORDED = {"SessionEnd", "InstructionsLoaded", "MessageDisplay", "CwdChanged"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "Sessions", "out", "data", "target", "dist", "build"}
findings: list[tuple[str, str, str, str]] = []  # (id, severity, target, evidence)


def undocumented(names):
    return {v for v in names if v not in KNOWN_ENV and not v.startswith(KNOWN_ENV_PREFIX)}


def find(check, sev, target, evidence):
    findings.append((check, sev, target, evidence))


# ── collect ──────────────────────────────────────────────────────────────────
def managed_dir() -> Path:
    # the documented system directory for file-based managed settings (registry · plist · server-managed policy are not read)
    return Path({"win32": "C:/Program Files/ClaudeCode", "darwin": "/Library/Application Support/ClaudeCode"}.get(sys.platform, "/etc/claude-code"))


def read_json(f: Path):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception as e:
        find("D0", "HIGH", str(f), f"settings did not parse: {e}")
        return None


def add_hooks(hooks, scope, event_map, extra):
    for event, groups in (event_map or {}).items():
        for g in groups or []:
            for h in g.get("hooks") or []:
                if h.get("type", "command") == "command":
                    hooks.append({"scope": scope, "event": event, "matcher": g.get("matcher", ""),
                                  "command": h.get("command", ""), "timeout": h.get("timeout"), **extra})


def plugin_hook_maps(root: Path, manifest: dict):
    """The hook event maps a plugin declares: hooks/hooks.json, plus plugin.json "hooks" (a ./path, an inline map, or a list of both)."""
    default = root / "hooks" / "hooks.json"
    maps = [(read_json(default) or {}).get("hooks")] if default.is_file() else []
    decl = manifest.get("hooks")
    for item in decl if isinstance(decl, list) else [decl]:
        if isinstance(item, dict):
            maps.append(item)
        elif isinstance(item, str) and (root / item).resolve() != default.resolve():
            maps.append((read_json(root / item) or {}).get("hooks"))
    return [m for m in maps if isinstance(m, dict)]


# ── frontmatter hooks: a YAML subset ───────────────────────────────────────────
# Block maps, block lists, plain / quoted scalars, comments — what hook declarations use. Anything else
# (| > blocks, {} [] flow, anchors, tags) raises ValueError and is reported as unread, never guessed.
def _yaml_scalar(v: str):
    v = v.strip()
    if v[:1] == '"':
        val, end = json.JSONDecoder().raw_decode(v)   # YAML double quotes read as JSON strings; anything else raises
        if v[end:].strip()[:1] not in ("", "#"):
            raise ValueError(f"text after a quoted value: {v[:20]}")
        return val
    if v[:1] == "'":
        m = re.fullmatch(r"'((?:[^']|'')*)'\s*(#.*)?", v)
        if not m:
            raise ValueError(f"unterminated quote: {v[:20]}")
        return m.group(1).replace("''", "'")
    if v[:1] in "|>{[&*!%@":
        raise ValueError(f"unsupported YAML: {v[:20]}")
    v = re.split(r"\s#", v, 1)[0].rstrip()
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return {"true": True, "false": False, "null": None, "~": None}.get(v, v)


def _yaml_node(lines, i, ind):
    is_item = lambda t: t == "-" or t.startswith("- ")
    if is_item(lines[i][1]):
        seq = []
        while i < len(lines) and lines[i][0] == ind and is_item(lines[i][1]):
            rest = lines[i][1][1:].lstrip()
            if not rest:
                if i + 1 >= len(lines) or lines[i + 1][0] <= ind:
                    raise ValueError("empty list item")
                v, i = _yaml_node(lines, i + 1, lines[i + 1][0])
            elif re.match(r"[A-Za-z_][\w.-]*:(\s|$)", rest):
                lines[i] = (ind + len(lines[i][1]) - len(rest), rest)   # the item's keys sit after '- '
                v, i = _yaml_node(lines, i, lines[i][0])
            else:
                v, i = _yaml_scalar(rest), i + 1
            seq.append(v)
        if i < len(lines) and lines[i][0] > ind:
            raise ValueError(f"bad indentation: {lines[i][1][:20]}")
        return seq, i
    node = {}
    while i < len(lines) and lines[i][0] == ind:
        text = lines[i][1]
        if not re.match(r"[A-Za-z_][\w.-]*:(\s|$)", text):
            raise ValueError(f"not a key: {text[:20]}")
        k, _, v = text.partition(":")
        i += 1
        if v.strip():
            node[k] = _yaml_scalar(v)
        elif i < len(lines) and (lines[i][0] > ind or (lines[i][0] == ind and is_item(lines[i][1]))):
            node[k], i = _yaml_node(lines, i, lines[i][0])
        else:
            node[k] = None
    if i < len(lines) and lines[i][0] > ind:
        raise ValueError(f"bad indentation: {lines[i][1][:20]}")
    return node, i


def parse_hooks_yaml(fm: str) -> dict:
    """The event map under a frontmatter's top-level `hooks:` key."""
    lines, inside = [], False
    for raw in fm.splitlines():
        if not inside:
            if re.fullmatch(r"hooks:\s*(#.*)?", raw):
                inside = True
            elif raw.startswith("hooks:"):
                raise ValueError(f"inline hooks value: {raw[:30]}")
            continue
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace() and not raw.startswith("-"):
            break
        lead = raw[:len(raw) - len(raw.lstrip())]
        if "\t" in lead:
            raise ValueError("tab indentation")
        lines.append((len(lead), raw.strip()))
    if not lines:
        raise ValueError("no hooks block")
    node, i = _yaml_node(lines, 0, lines[0][0])
    if i != len(lines) or not isinstance(node, dict):
        raise ValueError("not an event map")
    return node


def load_hooks(claude_home: Path, projects_root: Path | None, managed: Path):
    files = [("managed", managed / "managed-settings.json")]
    files += [("managed", f) for f in sorted((managed / "managed-settings.d").glob("*.json")) if not f.name.startswith(".")]
    files += [("global", claude_home / "settings.json"), ("global", claude_home / "settings.local.json")]
    if projects_root:
        for p in sorted(projects_root.iterdir()):
            for n in ("settings.json", "settings.local.json"):
                files.append((p.name, p / ".claude" / n))
    roots = {p.name: p for p in projects_root.iterdir()} if projects_root else {}
    hooks, scope_env, settings = [], defaultdict(dict), {}
    for scope, f in files:
        if not f.is_file():
            continue
        d = read_json(f)
        if not isinstance(d, dict):
            continue
        settings[f] = d
        # a settings file's "env" block reaches the hook processes of its own scope — every hook, for the global one
        if isinstance(d.get("env"), dict):
            scope_env[scope].update(d["env"])
        add_hooks(hooks, scope, d.get("hooks"), {})
    plugins = Path(os.environ.get("CLAUDE_CODE_PLUGIN_CACHE_DIR") or claude_home / "plugins")
    # enabledPlugins: user settings, then managed (higher precedence). A plugin not mentioned follows its manifest's defaultEnabled (true)
    enabled = {}
    for f in [claude_home / "settings.json"] + [f for s, f in files if s == "managed"]:
        enabled.update((settings.get(f) or {}).get("enabledPlugins") or {})
    reg = plugins / "installed_plugins.json"
    installed = ((read_json(reg) or {}).get("plugins") or {}) if reg.is_file() else {}
    off, skill_dirs = [], []
    for pid, entries in sorted(installed.items()):
        for e in entries if isinstance(entries, list) else []:
            root = Path(e.get("installPath") or "")
            if not e.get("installPath") or not root.is_dir():
                continue
            mf = root / ".claude-plugin" / "plugin.json"
            manifest = (read_json(mf) or {}) if mf.is_file() else {}
            maps = plugin_hook_maps(root, manifest)
            on = enabled.get(pid, manifest.get("defaultEnabled", True))
            if not on:
                if maps:
                    off.append(pid)
                continue
            scope = f"plugin:{pid.split('@')[0]}"
            pvars = {"CLAUDE_PLUGIN_ROOT": str(root), "CLAUDE_PLUGIN_DATA": str(plugins / "data" / pid.replace("@", "-"))}  # observed layout: data/<name>-<marketplace>

            for m in maps:
                add_hooks(hooks, scope, m, {"plugin_vars": pvars})
            skill_dirs.append((scope, root / "skills", pvars))
    # skill and agent frontmatter hooks, parsed — an agent's Stop runs as SubagentStop (sub-agents doc)
    unparsed = []
    for scope, f, fm, pvars in frontmatter_hooks(claude_home, projects_root, skill_dirs):
        kind, name = ("skill", f.parent.name) if f.name == "SKILL.md" else ("agent", f.stem)
        try:
            events = parse_hooks_yaml(fm)
        except ValueError as e:
            unparsed.append((scope, f"{kind} {name}", f, str(e)))
            continue
        if kind == "agent" and "Stop" in events:
            events["SubagentStop"] = (events.get("SubagentStop") or []) + (events.pop("Stop") or [])
        add_hooks(hooks, scope, events, {"origin": f"{kind} {name}", "plugin_vars": pvars})
    for h in hooks:
        # managed env reaches every hook and wins over the rest
        env = scope_env["global"] | scope_env[h["scope"]] | scope_env["managed"]
        h["env"] = set(env)
        # what the shell sees when it expands the command: the process environment, the settings env, the project dir
        h["vars"] = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"} | {k: str(v) for k, v in env.items()} | h.pop("plugin_vars", {})
        if h["scope"] in roots:
            h["vars"]["CLAUDE_PROJECT_DIR"] = str(roots[h["scope"]])
    return hooks, off, unparsed


def frontmatter_hooks(claude_home: Path, projects_root: Path | None, plugin_skill_dirs):
    """Skills and agents whose frontmatter declares hooks (user, project, enabled plugins' skills — plugin agents ignore hooks)."""
    cands = [("global", f, {}) for f in sorted(claude_home.glob("skills/*/SKILL.md")) + sorted(claude_home.glob("agents/**/*.md"))]
    for p in sorted(projects_root.iterdir()) if projects_root else []:
        cands += [(p.name, f, {}) for f in sorted(p.glob(".claude/skills/*/SKILL.md")) + sorted(p.glob(".claude/agents/**/*.md"))]
    for scope, d, pvars in plugin_skill_dirs:
        cands += [(scope, f, pvars) for f in sorted(d.glob("*/SKILL.md"))]
    out = []
    for scope, f, pvars in cands:
        try:
            txt = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.match(r"---\r?\n(.*?)\r?\n---", txt, re.S)
        if m and re.search(r"^hooks:", m.group(1), re.M):
            out.append((scope, f, m.group(1), pvars))
    return out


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


D2_SHAPES = {
    "reported": "a top-level handler reports through systemMessage — recorded as hook_system_message in the transcript (without the command), shown in stream-json, not in plain claude -p output · judge",
    "mixed": "a top-level handler returns a computed exit code — some branches may exit 0 and swallow, others not. Check each branch · judge",
    "continue": "a top-level handler falls through and main() keeps working — a handled failure rather than a death, if the handler records what failed · judge",
}


def _handler_outcome(h: ast.ExceptHandler, top: bool, continues: bool = False) -> str:
    """'raise' | 'nonzero' | 'mixed' | 'continue' | 'swallow' | 'other'. With top=True, falling off the end is also exit 0,
    so swallow — unless a return hands back a computed exit code (mixed), or main() keeps working after the try (continue)."""
    nodes = list(ast.walk(ast.Module(body=h.body, type_ignores=[])))
    for n in nodes:
        if isinstance(n, ast.Raise):
            return "raise"
        if isinstance(n, ast.Call):
            v = _exit_value(n)
            if v not in (None, 0):
                return "nonzero"
        if top and isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) and n.value.value not in (0, None, "", False):
            return "nonzero"
    if top:
        if any(isinstance(n, ast.Return) and n.value is not None and not isinstance(n.value, ast.Constant) for n in nodes):
            return "mixed"
        if any(isinstance(n, ast.Constant) and n.value == "systemMessage" for n in nodes):
            return "reported"
        ends = any(isinstance(n, ast.Return) or (isinstance(n, ast.Call) and _exit_value(n) is not None) for n in nodes)
        if continues and not ends and not all(isinstance(st, ast.Pass) for st in h.body):
            return "continue"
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
    top_nodes, continues = set(), set()
    for node in tree.body:
        if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            top_nodes |= {id(n) for n in ast.walk(node)}
    # a try at the top of main() is effectively top level too
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            for i, st in enumerate(node.body):
                if isinstance(st, ast.Try):
                    top_nodes |= {id(h) for h in st.handlers}
                    if i < len(node.body) - 1:
                        continues |= {id(h) for h in st.handlers}
    swallows = []
    for tr in ast.walk(tree):
        if not isinstance(tr, ast.Try) or _aux_only(tr.body):
            continue   # a try that only writes the death notice or sets console encoding may swallow
        for node in tr.handlers:
            if not _is_broad(node):
                continue
            top = id(node) in top_nodes
            outcome = _handler_outcome(node, top, id(node) in continues)
            if outcome == "swallow":
                swallows.append((node.lineno, "top" if top else "inner"))
            elif outcome in D2_SHAPES:
                swallows.append((node.lineno, outcome))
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
    sysmsg = Counter()
    inj = defaultdict(lambda: [0, 0])
    # subagent transcripts (<session>/subagents/) record their own hook deaths
    files = list((claude_home / "projects").rglob("*.jsonl"))
    for f in files:
        with f.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"hook_' not in line and "] failed: " not in line:
                    continue
                try:
                    o = json.loads(line)
                    a = o.get("attachment")
                except Exception:
                    continue
                c = (o.get("message") or {}).get("content") if isinstance(o.get("message"), dict) else None
                if isinstance(c, str) and "<local-command-stdout>" in c:
                # /compact reports its hooks inside the command output: '<Event> [<command>] failed: <stderr>'
                    for m in re.finditer(r"^(?:<local-command-stdout>)?([A-Za-z]+) \[(.*)\] failed: (.*?)(?:</local-command-stdout>)?$", c, re.M):
                        died[m.group(2)] += 1
                        died_ex[m.group(2)] = (m.group(1), "?", m.group(3)[:120])
                if not isinstance(a, dict):
                    continue
                if a.get("type") == "hook_non_blocking_error":
                    k = (a.get("command") or a.get("hookName") or "?")
                    died[k] += 1
                    died_ex[k] = (a.get("hookName"), a.get("exitCode"), (a.get("stderr") or "")[:120])
                elif a.get("type") == "hook_system_message":   # a hook's systemMessage: names the event, not the command
                    sysmsg[a.get("hookEvent") or a.get("hookName") or "?"] += 1
                elif a.get("type") == "hook_success":
                    content = a.get("content") or a.get("stdout") or ""
                    if isinstance(content, str) and content.strip():
                        k = (a.get("command") or a.get("hookName") or "?")
                        inj[k][0] += 1
                        inj[k][1] += len(content)
    return len(files), died, died_ex, inj, sysmsg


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
    ap.add_argument("--managed-dir", default=str(managed_dir()))
    a = ap.parse_args()
    home = Path(a.claude_home)
    proot = Path(a.projects_root) if a.projects_root else None

    hooks, plugins_off, fm_unparsed = load_hooks(home, proot, Path(a.managed_dir))
    print(f"# harness doctor\nclaude-home={home}  projects-root={proot}\n\n## {len(hooks)} hooks")
    print("- read: managed-settings.json + managed-settings.d, global and project settings, enabled plugins' hooks · not read: registry / plist / server-managed policy, --settings, --plugin-dir, project-level enabledPlugins")
    if plugins_off:
        print(f"- plugins with hooks that are disabled (not analyzed): {', '.join(plugins_off)}")
    for scope, origin, f, why in fm_unparsed:
        find("D0", "INFO", f"[{scope} · {origin}]", f"{f}: its frontmatter hooks could not be read ({why}) — the doctor reads a YAML subset (block maps and lists, plain and quoted scalars) · judge")
    literals, tags = {}, {}
    seen_scripts, script_env = {}, {}
    for h in hooks:
        exe, script, inline = parse_command(h["command"], h["vars"])
        label = f"[{h['scope']}{' · ' + h['origin'] if h.get('origin') else ''}] {h['event']}({h['matcher'] or '*'}) {Path(script).name if script else h['command'][:50]}"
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
            for v in sorted(undocumented(re.findall(r"\$\{?(CLAUDE_[A-Z_]+)", h["command"])) - h["env"]):
                find("D6", "MED", label, f"inline command reads ${v} — not a documented variable. Hook input is stdin JSON · judge (check in a transcript whether it is set)")
            continue
        if not script:
            # do not skip an unanalyzed hook in silence — the checker's own silent failure (found by mutation)
            find("D0", "INFO", label, "found no script path in the command, so it was not analyzed (normal for an external binary) · judge")
            continue
        sp = Path(script)
        if sp in seen_scripts:
            seen_scripts[sp].append(h["scope"])
            if sp in script_env:
                script_env[sp][1] &= h["env"]
            continue
        seen_scripts[sp] = [h["scope"]]
        if sp.suffix != ".py":
            txt = sp.read_text(encoding="utf-8", errors="replace")
            script_env[sp] = [set(re.findall(r"(?:\$env:|\$\{?)(CLAUDE_[A-Z_]+)", txt)), set(h["env"])]
            find("D2", "INFO", label, f"{sp.suffix} is not analyzed — a person checks its exit code on failure · judge")
            continue
        try:
            r = analyze_python(sp)
        except SyntaxError as e:
            find("D2", "HIGH", label, f"did not parse {e}")
            continue
        for line, where in r["swallows"]:
            sev = "HIGH" if where == "top" else "MED"
            if where in D2_SHAPES:
                find("D2", sev, f"{sp.name}:{line}", D2_SHAPES[where])
                continue
            find("D2", sev, f"{sp.name}:{line}", f"a broad except swallows with exit 0 ({'top level' if where == 'top' else 'inner'}) "
                 f"— its death leaves no hook_non_blocking_error. Use stderr + exit 1")
        can_block = h["event"] in ("PreToolUse", "UserPromptSubmit", "Stop", "SubagentStop", "PostToolUse", "PermissionRequest")
        if r["json_deny"] and r["exit2"]:
            find("D4", "MED", sp.name, "uses deny JSON and exit 2 together — its contract differs from other hooks")
        if can_block and (r["json_deny"] or r["exit2"]) and not r["tag"]:
            find("D4", "MED", sp.name, "the block reason has no unique tag (TAG constant) — dashboards end up counting by wording")
        script_env[sp] = [r["env"], set(h["env"])]
        if r["json_deny"] or r["exit2"]:
            literals[str(sp)] = r["literals"]
            if r["tag"]:
                tags[str(sp)] = r["tag"]
    # a script registered in several places is exempt only from the variables every one of those places defines
    for sp, (reads, allowed) in script_env.items():
        for v in sorted(undocumented(reads) - allowed):
            find("D6", "MED", sp.name, f"os.environ[{v!r}] — not a documented variable · judge" if sp.suffix == ".py" else f"reads ${v} — not a documented variable · judge")
    # every event not measured as recorded gets a note, so '0 recorded deaths' is never read as covering it
    for ev, n in sorted(Counter(h["event"] for h in hooks).items()):
        if ev in DEATH_UNRECORDED:
            find("D3", "INFO", f"{ev} · not recorded", f"{n} hook(s). A death on this event leaves nothing in the transcript — no hook_non_blocking_error, and no hook_success either — so D3 and D7 cannot see it. The hook's own log file is the only channel · judge")
        elif ev not in DEATH_RECORDED:
            find("D3", "INFO", f"{ev} · not measured", f"{n} hook(s). Whether a death on this event is recorded has not been measured — run the D2 · D3 experiment in SKILL.md before trusting 0 deaths · judge")
    for sp, scopes in seen_scripts.items():
        if len(scopes) > 1:
            print(f"  (shared hook) {sp.name}: {len(scopes)} places — {', '.join(scopes)}")

    nfiles, died, died_ex, inj, sysmsg = scan_transcripts(home)
    print(f"\n## {nfiles} transcripts")
    print(f"- hook_non_blocking_error: {sum(died.values())}")
    print(f"- hook_system_message: {sum(sysmsg.values())} ({', '.join(f'{k} {v}' for k, v in sorted(sysmsg.items()))})")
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
