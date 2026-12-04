"""harness doctor — hook 과 그 주변이 살아서 일하는지 읽기 전용으로 진단한다.

    python -X utf8 harness_doctor.py [--claude-home DIR] [--projects-root DIR]

hook 을 **실행하지 않는다**(draft 를 쓰는 hook 도 있다). 소스 정적 분석 + transcript 집계 + 환경 프로브.
조사형: 판정을 내리지 않고 발견을 나열하므로 늘 exit 0. 발견마다 심각도(HIGH/MED/INFO)와
'판단' 표시(사람이 정해야 함)를 붙인다.

점검 (모두 이 도구를 만들면서 실제로 나온 결함):
  D1 실행 파일 · 스크립트가 존재하나        — 없으면 매번 exit 127, 기록은 남지만 기능은 0
  D2 예외를 exit 0 으로 삼키나 (Python)     — 삼키면 Claude Code 의 hook_non_blocking_error 기록이 안 생긴다
  D3 사망 이력 (hook_non_blocking_error)   — transcript 첨부. 모델에겐 안 보인다
  D4 차단 계약                             — deny JSON + exit 0 과 exit 2 가 섞였나, 태그가 있나
  D5 hook 문구를 다른 코드가 복제하나       — 계기판이 문구로 세면 문구를 고칠 때 조용히 0
  D6 확인 안 된 환경변수                    — hook 입력은 stdin JSON. 문서에 없는 $CLAUDE_* 는 비어 있을 수 있다
  D7 주입 빈도 · 크기 (hook_success)        — 컨텍스트 비용, 경고형 hook 후보 (전달률은 판단 단계)
  D8 환경                                  — locale(wc -m 이 바이트를 세나), 콘솔 인코딩, 명령 재작성 hook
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

# Claude Code 가 hook 프로세스에 주는 것으로 문서(hooks · plugins reference)에서 확인된 변수 (그 밖은 '확인 안 됨' — 판단)
KNOWN_ENV = {"CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "CLAUDE_CODE_REMOTE",
             "CLAUDE_EFFORT", "CLAUDE_CODE_BRIDGE_SESSION_ID"}
KNOWN_ENV_PREFIX = ("CLAUDE_PLUGIN_OPTION_",)
# 이벤트별로 hook 의 죽음이 transcript 에 남는지 — claude -p 로 측정 (Claude Code 2.1.336, Windows; InstructionsLoaded 는
# macOS 도). PreCompact · PostCompact 의 죽음은 첨부가 아니라 /compact 출력 속 'failed:' 줄로 남는다.
# 실행 중에 물어볼 수 없다: hook 을 실제로 죽여 봐야만 안다. 두 집합 어디에도 없는 이벤트는 재지 않았다
# (대부분 claude -p 로는 일으킬 수 없다).
DEATH_RECORDED = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch",
                  "Stop", "SubagentStart", "SubagentStop", "PreCompact", "PostCompact"}
DEATH_UNRECORDED = {"SessionEnd", "InstructionsLoaded", "MessageDisplay", "CwdChanged"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "Sessions", "out", "data", "target", "dist", "build"}
findings: list[tuple[str, str, str, str]] = []  # (id, severity, target, evidence)


def undocumented(names):
    return {v for v in names if v not in KNOWN_ENV and not v.startswith(KNOWN_ENV_PREFIX)}


def find(check, sev, target, evidence):
    findings.append((check, sev, target, evidence))


# ── 수집 ─────────────────────────────────────────────────────────────────────
def managed_dir() -> Path:
    # 파일 방식 managed settings 의 문서상 시스템 폴더 (registry · plist · 서버 managed 정책은 읽지 않는다)
    return Path({"win32": "C:/Program Files/ClaudeCode", "darwin": "/Library/Application Support/ClaudeCode"}.get(sys.platform, "/etc/claude-code"))


def read_json(f: Path):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception as e:
        find("D0", "HIGH", str(f), f"settings 파싱 실패: {e}")
        return None


def add_hooks(hooks, scope, event_map, extra):
    for event, groups in (event_map or {}).items():
        for g in groups or []:
            for h in g.get("hooks") or []:
                if h.get("type", "command") == "command":
                    hooks.append({"scope": scope, "event": event, "matcher": g.get("matcher", ""),
                                  "command": h.get("command", ""), "timeout": h.get("timeout"), **extra})


def plugin_hook_maps(root: Path, manifest: dict):
    """plugin 이 선언한 hook 이벤트 맵: hooks/hooks.json, 그리고 plugin.json 의 "hooks" (./경로, 인라인 맵, 또는 둘을 섞은 목록)."""
    default = root / "hooks" / "hooks.json"
    maps = [(read_json(default) or {}).get("hooks")] if default.is_file() else []
    decl = manifest.get("hooks")
    for item in decl if isinstance(decl, list) else [decl]:
        if isinstance(item, dict):
            maps.append(item)
        elif isinstance(item, str) and (root / item).resolve() != default.resolve():
            maps.append((read_json(root / item) or {}).get("hooks"))
    return [m for m in maps if isinstance(m, dict)]


# ── frontmatter hook: YAML 부분집합 ─────────────────────────────────────────────
# 블록 맵, 블록 목록, 따옴표 없는 값과 따옴표 값, 주석 — hook 선언이 쓰는 만큼. 그 밖(| > 블록, {} [] 인라인,
# anchor, tag)은 ValueError 를 내고 '읽지 못함' 으로 보고한다 — 추측하지 않는다.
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
    """frontmatter 의 최상위 `hooks:` 키 아래 이벤트 맵."""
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
        # settings 의 "env" 블록은 그 범위의 hook 프로세스에 닿는다 — 전역 settings 면 모든 hook 에
        if isinstance(d.get("env"), dict):
            scope_env[scope].update(d["env"])
        add_hooks(hooks, scope, d.get("hooks"), {})
    plugins = Path(os.environ.get("CLAUDE_CODE_PLUGIN_CACHE_DIR") or claude_home / "plugins")
    # enabledPlugins: 사용자 settings, 그다음 managed (우선). 언급되지 않은 plugin 은 manifest 의 defaultEnabled(기본 true)를 따른다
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
            pvars = {"CLAUDE_PLUGIN_ROOT": str(root), "CLAUDE_PLUGIN_DATA": str(plugins / "data" / pid.replace("@", "-"))}  # 실제 배치: data/<이름>-<marketplace>

            for m in maps:
                add_hooks(hooks, scope, m, {"plugin_vars": pvars})
            skill_dirs.append((scope, root / "skills", pvars))
    # 스킬·agent frontmatter 의 hook 을 파싱한다 — agent 의 Stop 은 SubagentStop 으로 돈다 (sub-agents 문서)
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
        # managed env 는 모든 hook 에 닿고 나머지보다 우선한다
        env = scope_env["global"] | scope_env[h["scope"]] | scope_env["managed"]
        h["env"] = set(env)
        # 셸이 명령을 풀 때 보는 것: 프로세스 환경, settings env, 프로젝트 폴더
        h["vars"] = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"} | {k: str(v) for k, v in env.items()} | h.pop("plugin_vars", {})
        if h["scope"] in roots:
            h["vars"]["CLAUDE_PROJECT_DIR"] = str(roots[h["scope"]])
    return hooks, off, unparsed


def frontmatter_hooks(claude_home: Path, projects_root: Path | None, plugin_skill_dirs):
    """frontmatter 에 hook 을 선언한 스킬·agent (사용자, 프로젝트, 켜진 plugin 의 스킬 — plugin agent 는 hook 을 무시한다)."""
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
    """셸처럼 $VAR 와 ${VAR} 를 푼다. env 에 없는 이름은 쓴 그대로 둔다."""
    return re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: env.get(m.group(1) or m.group(2), m.group(0)), s)


def parse_command(cmd: str, env: dict | None = None):
    """(실행 파일, 스크립트 경로, inline 여부). 따옴표 경로 · Windows 역슬래시 경로를 다룬다."""
    try:
        toks = shlex.split(cmd.replace("\\", "/"), posix=True)
    except ValueError:
        toks = cmd.split()
    exe = toks[0] if toks else ""
    script = next((t for t in toks[1:] if t.lower().endswith(SCRIPT_EXT)), None)
    if script is None and exe.lower().endswith(SCRIPT_EXT):
        script = exe
    inline = script is None and bool(re.search(r"[|;&$`]|\bif\b", cmd))
    # hook 을 실행하는 셸은 $VAR 와 앞의 ~ 를 풀지만 Path() 는 둘 다 풀지 않는다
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


# ── D2 · D4: Python 정적 분석 ────────────────────────────────────────────────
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
    "reported": "최상위 handler 가 systemMessage 로 알린다 — transcript 에 hook_system_message 로 남고(명령 이름 없이) stream-json 에는 나오지만 일반 claude -p 출력에는 안 나온다 · 판단",
    "mixed": "최상위 handler 가 계산된 종료 코드를 돌려준다 — 어떤 가지는 exit 0 으로 삼키고 어떤 가지는 아니다. 가지마다 확인 · 판단",
    "continue": "최상위 handler 가 빠져나와 main() 이 계속 일한다 — handler 가 무엇이 실패했는지 남긴다면 죽음이 아니라 처리된 실패다 · 판단",
}


def _handler_outcome(h: ast.ExceptHandler, top: bool, continues: bool = False) -> str:
    """'raise' | 'nonzero' | 'mixed' | 'continue' | 'swallow' | 'other'. top=True 면 끝까지 흘러가도 exit 0 이므로 삼킴 —
    단 return 이 계산된 종료 코드를 돌려주면(mixed), 또는 try 뒤에 main() 이 계속 일하면(continue) 아니다."""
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
    """try 본문이 보조 호출뿐인가: 아무 std 스트림의 reconfigure, 또는 **stderr** 의 write·flush(사망 알림).
    stdout 쓰기는 hook 의 본업이라 보조가 아니다 (이전 규칙은 stdout 쓰기를 삼키는 hook 을 놓쳤다)."""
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
    # main() 의 최상위 try 도 사실상 최상위다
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
            continue   # 사망 알림 쓰기 · 콘솔 인코딩 설정만 감싼 try 는 삼켜도 된다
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
    for n in ast.walk(tree):   # f-string 의 고정 조각도 문구다
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str) and len(v.value) >= 20:
                    literals.add(v.value)
    env = set(re.findall(r"""environ(?:\.get)?\(?\[?["'](CLAUDE_[A-Z_]+)""", src))
    return {"swallows": swallows, "json_deny": has_json_deny, "exit2": exit2, "tag": tag,
            "literals": literals, "env": env}


# ── D3 · D7: transcript 한 번 훑기 ───────────────────────────────────────────
def scan_transcripts(claude_home: Path):
    died = Counter()
    died_ex = {}
    sysmsg = Counter()
    inj = defaultdict(lambda: [0, 0])
    # subagent transcript(<세션>/subagents/)는 자기 hook 의 죽음을 따로 기록한다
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
                # /compact 는 자기 hook 결과를 명령 출력 안에 적는다: '<이벤트> [<명령>] failed: <stderr>'
                    for m in re.finditer(r"^(?:<local-command-stdout>)?([A-Za-z]+) \[(.*)\] failed: (.*?)(?:</local-command-stdout>)?$", c, re.M):
                        died[m.group(2)] += 1
                        died_ex[m.group(2)] = (m.group(1), "?", m.group(3)[:120])
                if not isinstance(a, dict):
                    continue
                if a.get("type") == "hook_non_blocking_error":
                    k = (a.get("command") or a.get("hookName") or "?")
                    died[k] += 1
                    died_ex[k] = (a.get("hookName"), a.get("exitCode"), (a.get("stderr") or "")[:120])
                elif a.get("type") == "hook_system_message":   # hook 의 systemMessage: 이벤트는 남지만 명령은 안 남는다
                    sysmsg[a.get("hookEvent") or a.get("hookName") or "?"] += 1
                elif a.get("type") == "hook_success":
                    content = a.get("content") or a.get("stdout") or ""
                    if isinstance(content, str) and content.strip():
                        k = (a.get("command") or a.get("hookName") or "?")
                        inj[k][0] += 1
                        inj[k][1] += len(content)
    return len(files), died, died_ex, inj, sysmsg


# ── D5: 다른 코드가 hook 문구를 복제하나 ─────────────────────────────────────
def _prose(s: str) -> bool:
    """문장 조각인가 — 식별자 한 단어('PowerShell', 'subagent_type')는 우연히 겹친다 (첫 실행 36건 중 대부분)."""
    return len(s.strip()) >= 12 and " " in s.strip()


def scan_duplicates(roots, hook_literals, hook_tags):
    """다른 .py 가 hook 의 태그를 그대로 쓰거나, 차단 문구의 문장 조각을 갖고 있나."""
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
                        find("D5", "MED", str(p), f"hook `{Path(hook).name}` 의 {'태그' if hit == tag else '문구'}를 복제: "
                             f"{hit[:60]!r} — 문구가 바뀌면 조용히 0. hook 을 import 하라 (과거 데이터용 예외면 판단)")


# ── D8: 환경 ────────────────────────────────────────────────────────────────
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
            find("D8", "MED", "wc -m", f"'가나다'(3자)를 {n} 으로 센다 (LANG={lang!r}) — 문자 수는 Python 이나 LANG=C.UTF-8 로")
    enc = subprocess.run([sys.executable, "-c", "import sys;print(sys.stdout.encoding)"],
                         capture_output=True, text=True).stdout.strip()
    if enc.lower().replace("-", "") not in ("utf8",):
        find("D8", "MED", "python stdout", f"기본 인코딩 {enc} — 비ASCII 출력에서 크래시 가능. -X utf8 로 돌린다")
    for h in hooks:
        if h["event"] == "PreToolUse" and re.search(r"Bash", h["matcher"] or "") and not parse_command(h["command"])[1]:
            find("D8", "INFO", h["command"][:60], "스크립트가 아닌 Bash PreToolUse hook — 명령 재작성기일 수 있다. "
                 "Bash 도구 명령줄로 재현 프로브를 돌릴 것 (파일 안 명령은 재작성되지 않는다) · 판단")


# ── 실행 ────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--claude-home", default=str(Path.home() / ".claude"))
    ap.add_argument("--projects-root", default=None)
    ap.add_argument("--managed-dir", default=str(managed_dir()))
    a = ap.parse_args()
    home = Path(a.claude_home)
    proot = Path(a.projects_root) if a.projects_root else None

    hooks, plugins_off, fm_unparsed = load_hooks(home, proot, Path(a.managed_dir))
    print(f"# harness doctor\nclaude-home={home}  projects-root={proot}\n\n## hook {len(hooks)}개")
    print("- 읽음: managed-settings.json + managed-settings.d, 전역·프로젝트 settings, 켜진 plugin 의 hook · 안 읽음: registry / plist / 서버 managed 정책, --settings, --plugin-dir, 프로젝트별 enabledPlugins")
    if plugins_off:
        print(f"- hook 이 있지만 꺼진 plugin (분석 안 함): {', '.join(plugins_off)}")
    for scope, origin, f, why in fm_unparsed:
        find("D0", "INFO", f"[{scope} · {origin}]", f"{f}: frontmatter 의 hook 을 읽지 못했다 ({why}) — 진단기는 YAML 부분집합(블록 맵·목록, 따옴표 없는 값과 따옴표 값)만 읽는다 · 판단")
    literals, tags = {}, {}
    seen_scripts, script_env = {}, {}
    for h in hooks:
        exe, script, inline = parse_command(h["command"], h["vars"])
        label = f"[{h['scope']}{' · ' + h['origin'] if h.get('origin') else ''}] {h['event']}({h['matcher'] or '*'}) {Path(script).name if script else h['command'][:50]}"
        print(f"- {label}")
        unresolved = [x for x in (exe, script) if x and "$" in x]
        if unresolved and not inline:
            find("D0", "INFO", label, f"경로에 진단기가 풀 수 없는 변수가 있다: {' '.join(unresolved)} — 분석하지 않았다 (전역 hook 의 $CLAUDE_PROJECT_DIR 는 실행되는 프로젝트에 따라 다르다) · 판단")
            continue
        if not exists_exe(exe) and not inline:
            find("D1", "HIGH", label, f"실행 파일 없음: {exe} — 매번 exit 127")
        if script and not Path(script).exists():
            find("D1", "HIGH", label, f"스크립트 없음: {script}")
            continue
        if inline:
            for v in sorted(undocumented(re.findall(r"\$\{?(CLAUDE_[A-Z_]+)", h["command"])) - h["env"]):
                find("D6", "MED", label, f"인라인 명령이 ${v} 를 읽는다 — 문서에 없는 변수. hook 입력은 stdin JSON · 판단(실제로 채워지는지 transcript 로 확인)")
            continue
        if not script:
            # 분석 못 한 hook 을 조용히 건너뛰지 않는다 — 진단기 자신의 조용한 실패 (변이 검사에서 발견)
            find("D0", "INFO", label, "스크립트 경로를 명령에서 찾지 못해 분석하지 않았다 (외부 바이너리면 정상) · 판단")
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
            find("D2", "INFO", label, f"{sp.suffix} 는 정적 분석 안 함 — 실패 시 종료 코드를 사람이 확인 · 판단")
            continue
        try:
            r = analyze_python(sp)
        except SyntaxError as e:
            find("D2", "HIGH", label, f"파싱 실패 {e}")
            continue
        for line, where in r["swallows"]:
            sev = "HIGH" if where == "top" else "MED"
            if where in D2_SHAPES:
                find("D2", sev, f"{sp.name}:{line}", D2_SHAPES[where])
                continue
            find("D2", sev, f"{sp.name}:{line}", f"넓은 except 가 exit 0 으로 삼킨다 ({'최상위' if where == 'top' else '내부'}) "
                 f"— 죽어도 hook_non_blocking_error 가 안 남는다. stderr + exit 1 로")
        can_block = h["event"] in ("PreToolUse", "UserPromptSubmit", "Stop", "SubagentStop", "PostToolUse", "PermissionRequest")
        if r["json_deny"] and r["exit2"]:
            find("D4", "MED", sp.name, "deny JSON 과 exit 2 를 함께 쓴다 — 다른 hook 과 계약이 갈린다")
        if can_block and (r["json_deny"] or r["exit2"]) and not r["tag"]:
            find("D4", "MED", sp.name, "차단 이유에 고유 태그(TAG 상수)가 없다 — 계기판이 문구로 세게 된다")
        script_env[sp] = [r["env"], set(h["env"])]
        if r["json_deny"] or r["exit2"]:
            literals[str(sp)] = r["literals"]
            if r["tag"]:
                tags[str(sp)] = r["tag"]
    # 여러 곳에 등록된 스크립트는 그 모든 곳이 정의한 변수만 면제한다
    for sp, (reads, allowed) in script_env.items():
        for v in sorted(undocumented(reads) - allowed):
            find("D6", "MED", sp.name, f"os.environ[{v!r}] — 문서에 없는 변수 · 판단" if sp.suffix == ".py" else f"${v} 를 읽는다 — 문서에 없는 변수 · 판단")
    # 기록된다고 잰 이벤트가 아니면 전부 메모를 단다 — '기록된 사망 0건' 이 그 이벤트까지 덮는 것으로 읽히지 않게
    for ev, n in sorted(Counter(h["event"] for h in hooks).items()):
        if ev in DEATH_UNRECORDED:
            find("D3", "INFO", f"{ev} · 기록 안 됨", f"hook {n}개. 이 이벤트에서 죽으면 transcript 에 아무것도 안 남는다 — hook_non_blocking_error 도, hook_success 도 — 그래서 D3 · D7 이 못 본다. hook 이 직접 쓰는 로그 파일이 유일한 통로다 · 판단")
        elif ev not in DEATH_RECORDED:
            find("D3", "INFO", f"{ev} · 측정 안 함", f"hook {n}개. 이 이벤트에서 죽으면 기록되는지 재지 않았다 — 사망 0건을 믿기 전에 SKILL.md 의 D2 · D3 실험을 돌린다 · 판단")
    for sp, scopes in seen_scripts.items():
        if len(scopes) > 1:
            print(f"  (공유 hook) {sp.name}: {len(scopes)}곳 — {', '.join(scopes)}")

    nfiles, died, died_ex, inj, sysmsg = scan_transcripts(home)
    print(f"\n## transcript {nfiles}개")
    print(f"- hook_non_blocking_error {sum(died.values())}건")
    print(f"- hook_system_message {sum(sysmsg.values())}건 ({', '.join(f'{k} {v}' for k, v in sorted(sysmsg.items()))})")
    for k, n in died.most_common():
        hn, ec, err = died_ex[k]
        find("D3", "MED", f"{hn} {str(k)[:50]}", f"{n}회 죽음 (exit={ec}) {err}")
    if not died:
        find("D3", "INFO", "transcripts", f"기록된 hook 죽음 0건 — D2 의 삼킴이 있으면 '안 죽음' 과 '안 보임' 을 구분할 수 없다. {', '.join(sorted(DEATH_UNRECORDED))} 의 죽음은 아예 기록되지 않는다 · 판단")
    print("- hook_success 주입 (상위 10, 횟수 · 평균 글자):")
    for k, (n, total) in sorted(inj.items(), key=lambda kv: -kv[1][1])[:10]:
        print(f"    {n:5}  avg {total // max(n, 1):6}  {str(k)[:70]}")

    roots = [home / "hooks"] + ([proot] if proot else [])
    scan_duplicates(roots, literals, tags)
    check_env(hooks)

    print(f"\n## 발견 {len(findings)}건")
    sev_order = {"HIGH": 0, "MED": 1, "INFO": 2}
    for c, s, t, e in sorted(findings, key=lambda x: (sev_order[x[1]], x[0])):
        print(f"- {s:4} {c} {t}\n      {e}")
    print("\n" + " · ".join(f"{k}={v}" for k, v in sorted(Counter(f[1] for f in findings).items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
