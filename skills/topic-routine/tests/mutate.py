"""Mutation check for the watcher's tests: each mutant flips one decision in scripts/topic_watch.py; the test
suite must fail on every one. Run from anywhere: python -X utf8 tests/mutate.py

Works on a copy of the skill folder in a temp directory; the real files are never touched (checked at the end).
"""
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
TARGET = "scripts/topic_watch.py"
# Left out as equivalent, because `settled` counts only done/idle polls and so is already 0 while blocked:
# dropping `s["blocked"]` from killable(), `not blocked` from the stall and prose checks, and the outbox check in
# killable() (a message still waiting for a session is one held while it was blocked).
MUTANTS = [
    ("pending_stop is ignored", 'if stop is not None:\n        return "waiting"', 'if False:\n        return "waiting"'),
    ("files written before the start count", "if m >= since:", "if True:"),
    ("newest by name, not mtime", "path = max(files)[1]", "path = max(files, key=lambda x: x[1].name)[1]"),
    ("ended on the first settled poll", 's["settled"] < SETTLE_POLLS', 's["settled"] < 1'),
    ("no [master] prefix", 'text = "[master] " + m["text"]', 'text = m["text"]'),
    ("seats counted from our own records", 'if t.get("state") == "live" and (t.get("name") or "").startswith(self.prefix())',
     'if False'),
    ("contract caller not held", 'if kind == "contract" and down == s["task"] and p["state"] not in ("sent", "skipped"):',
     "if False:"),
    ("merge checked the wrong way", 'is_ancestor(repo, p["merge_sha"], self.branch(down))',
     'not is_ancestor(repo, p["merge_sha"], self.branch(down))'),
    ("upstream order not validated", "and pos[u] > pos[d]:", "and False:"),
    ("upstream order by task, not by group", "and pos[u] > pos[d]:", "and idx[u] > idx[d]:"),
    ("send refused as blocked is an error", 'if e.kind == "blocked":', 'if e.kind == "never":'),
    ("held while blocked is not checked", 'if (j.get("status") or {}).get("state") == "blocked":', "if False:"),
    ("capped upstream merged without asking", 'if any(x != "done" for x in tu["statuses"]):', "if False:"),
    ("fix does not wait for its provider", 'if not all(self.complete(a) for t in todo for a in self.task[t].get("after", [])):',
     "if False:"),
    ("no cap on conflict messages", 'or p["msgs"] >= MAX_MSGS:', ':'),
    ("conflict signature not deduplicated", 'if not to or sig == p["conflict_sig"] or', 'if not to or'),
    ("model and effort not passed",
     '"claude", "--model", self.c("model", "claude-opus-5-5"), "--effort", self.c("effort", "medium"),', '"claude",'),
    ("blocked event never closes", 'self.close_event(f"blocked:{name}:{s[\'blocked_n\']}", "answered")', 'pass'),
    ("upstream relayed after its final notice", 'if src == p["up"] and p["state"] != "wait":', 'if False:'),
    ("two merge tasks in one worktree", 'if any(q["state"] == "open" and q["down"] == p["down"] for q in self.st["pairs"].values()):',
     'if False:'),
    ("partner text left out of the brief", 'rules += [f"  > {ln}" for ln in self.task_text(other).splitlines()]', 'pass'),
    ("finished tasks compared too", 'and (a in live or b in live):', ':'),
    ("SEND_QUIET ignored", 'or self.io.now() - s["last_sent"] < SEND_QUIET:', ':'),
    ("dropped merge task left running", 'self.st["pairs"][s["pair"]]["state"] = "skipped"\n                self.kill_if_live(s)',
     'self.st["pairs"][s["pair"]]["state"] = "skipped"'),
    ("relaunch never resumes", '(" --resume" if resume else "")', '""'),
    ("inferred merge skips the wait", '"merge": "wait" if kind == "inferred" else "ready"', '"merge": "ready"'),
    ("integrate verify ignored", 'if p.returncode == 0:\n                    print(T.integrate_ok',
     'if True:\n                    print(T.integrate_ok'),
    ("uncommitted work ended silently", 'if not dirty or s.get("dirty_ok"):', 'if True:'),
    ("events lost on a tool error", 'for code, eid, ev in self.new:  # recorded as reported', 'for code, eid, ev in []:  # recorded as reported'),
    ("resolve writes the state directly", 'self.apply_resolutions()\n        for name, s in list(self.live_sessions().items()):',
     'for name, s in list(self.live_sessions().items()):'),
    ("a side failing alone counts as semantic", 'if any(check(out(repo, "rev-parse", f"{c}^{{tree}}"))[0] != 0 for c in (a, b)):',
     'if False:'),
    ("verify file change not watched", 'if h and self.st["verify_ok"].get(t) != h:', 'if False:'),
    ("capped merge task counted as merged", 'if any(x != "done" for x in s.get("statuses", [])):', 'if False:'),
    ("kill failure ignored", 'if code != 0 and error_kind(e or o) not in ("finished", "not_found"):', 'if False:'),
    ("relaunch without checkpoint resumes", 's["status"], s["resume"] = "relaunch", kind == "dead"',
     's["status"], s["resume"] = "relaunch", True'),
    ("read access left out", 'if self.task[task].get("read"):', 'if False:'),
    ("baseline not checked", "if code != 0:  # a verify that cannot pass here", "if False:  # a verify that cannot pass here"),
]


def digest_tree(root):
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts:
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


def main():
    before = digest_tree(SKILL)
    survived = []
    for label, old, new in MUTANTS:
        tmp = Path(tempfile.mkdtemp(prefix="tw-mut-"))
        try:
            copy = tmp / "skill"
            shutil.copytree(SKILL, copy, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
            f = copy / TARGET
            src = f.read_text(encoding="utf-8")
            if src.count(old) != 1:
                print(f"BAD MUTANT {label!r}: pattern found {src.count(old)} times")
                survived.append(label)
                continue
            f.write_text(src.replace(old, new), encoding="utf-8")
            p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "tests"],
                               cwd=copy, capture_output=True, text=True)
            killed = p.returncode != 0
            print(f"{'killed  ' if killed else 'SURVIVED'} {label}")
            if not killed:
                survived.append(label)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    assert digest_tree(SKILL) == before, "the real skill folder changed during mutation"
    print(f"{len(MUTANTS) - len(survived)}/{len(MUTANTS)} killed")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
