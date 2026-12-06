"""감시기 시험의 변이 검사: 변이마다 scripts/topic_watch.py 의 판정 하나를 뒤집고, 시험이 전부에서 실패해야 한다.
실행: python -X utf8 tests/mutate.py

임시 폴더의 스킬 사본에서 돈다. 실제 파일은 건드리지 않는다(끝에 확인).
"""
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
TARGET = "scripts/topic_watch.py"
# 등가라 뺐다 — `settled` 는 done/idle poll 만 세므로 blocked 동안은 이미 0 이다: killable() 의 `s["blocked"]`,
# 정체·평문 검사의 `not blocked`, killable() 의 outbox 검사(세션을 기다리는 메시지는 blocked 동안 보류된 것뿐).
MUTANTS = [
    ("pending_stop 을 무시", 'if stop is not None:\n        return "waiting"', 'if False:\n        return "waiting"'),
    ("시작 전 파일도 셈", "if m >= since:", "if True:"),
    ("mtime 이 아니라 이름으로 최신", "path = max(files)[1]", "path = max(files, key=lambda x: x[1].name)[1]"),
    ("첫 조용한 poll 에 종료", 's["settled"] < SETTLE_POLLS', 's["settled"] < 1'),
    ("[master] 접두 없음", 'text = "[master] " + m["text"]', 'text = m["text"]'),
    ("자리를 자기 기록으로 셈", 'if t.get("state") == "live" and (t.get("name") or "").startswith(self.prefix())',
     'if False'),
    ("계약 호출 쪽을 붙잡지 않음", 'if kind == "contract" and down == s["task"] and p["state"] not in ("sent", "skipped"):',
     "if False:"),
    ("합침 확인을 거꾸로", 'is_ancestor(repo, p["merge_sha"], self.branch(down))',
     'not is_ancestor(repo, p["merge_sha"], self.branch(down))'),
    ("상류 순서 검증 없음", "and pos[u] > pos[d]:", "and False:"),
    ("상류 순서를 묶음이 아니라 task 로", "and pos[u] > pos[d]:", "and idx[u] > idx[d]:"),
    ("blocked 거부를 오류로", 'if e.kind == "blocked":', 'if e.kind == "never":'),
    ("blocked 재확인 없음", 'if (j.get("status") or {}).get("state") == "blocked":', "if False:"),
    ("capped 상류를 묻지 않고 합침", 'if any(x != "done" for x in tu["statuses"]):', "if False:"),
    ("수정이 제공 쪽을 기다리지 않음", 'if not all(self.complete(a) for t in todo for a in self.task[t].get("after", [])):',
     "if False:"),
    ("충돌 메시지 상한 없음", 'or p["msgs"] >= MAX_MSGS:', ':'),
    ("충돌 서명 중복 제거 없음", 'if not to or sig == p["conflict_sig"] or', 'if not to or'),
    ("모델·effort 안 넘김",
     '"claude", "--model", self.c("model", "claude-opus-5-5"), "--effort", self.c("effort", "medium"),', '"claude",'),
    ("blocked 이벤트가 안 닫힘", 'self.close_event(f"blocked:{name}:{s[\'blocked_n\']}", "answered")', 'pass'),
    ("확정 알림 뒤에도 상류 중계", 'if src == p["up"] and p["state"] != "wait":', 'if False:'),
    ("worktree 하나에 합치기 작업 둘", 'if any(q["state"] == "open" and q["down"] == p["down"] for q in self.st["pairs"].values()):',
     'if False:'),
    ("브리프에서 상대 전문 빠짐", 'rules += [f"  > {ln}" for ln in self.task_text(other).splitlines()]', 'pass'),
    ("끝난 task 끼리도 비교", 'and (a in live or b in live):', ':'),
    ("SEND_QUIET 무시", 'or self.io.now() - s["last_sent"] < SEND_QUIET:', ':'),
    ("drop 한 합치기 작업이 계속 돎", 'self.st["pairs"][s["pair"]]["state"] = "skipped"\n                self.kill_if_live(s)',
     'self.st["pairs"][s["pair"]]["state"] = "skipped"'),
    ("relaunch 가 이어 가지 않음", '(" --resume" if resume else "")', '""'),
    ("추론된 merge 가 대기를 건너뜀", '"merge": "wait" if kind == "inferred" else "ready"', '"merge": "ready"'),
    ("integrate 의 verify 무시", 'if p.returncode == 0:\n                    print(T.integrate_ok',
     'if True:\n                    print(T.integrate_ok'),
    ("미커밋 작업을 조용히 종료", 'if not dirty or s.get("dirty_ok"):', 'if True:'),
    ("도구 오류 때 이벤트 유실", 'for code, eid, ev in self.new:  # recorded as reported', 'for code, eid, ev in []:  # recorded as reported'),
    ("resolve 가 상태를 직접 씀", 'self.apply_resolutions()\n        for name, s in list(self.live_sessions().items()):',
     'for name, s in list(self.live_sessions().items()):'),
    ("혼자 실패하는 쪽도 의미 충돌로", 'if any(check(out(repo, "rev-parse", f"{c}^{{tree}}"))[0] != 0 for c in (a, b)):',
     'if False:'),
    ("verify 파일 변경을 안 봄", 'if h and self.st["verify_ok"].get(t) != h:', 'if False:'),
    ("capped 합치기 작업을 합친 것으로", 'if any(x != "done" for x in s.get("statuses", [])):', 'if False:'),
    ("kill 실패 무시", 'if code != 0 and error_kind(e or o) not in ("finished", "not_found"):', 'if False:'),
    ("checkpoint 없이 relaunch 가 이어 감", 's["status"], s["resume"] = "relaunch", kind == "dead"',
     's["status"], s["resume"] = "relaunch", True'),
    ("읽기 허락 빠짐", 'if self.task[task].get("read"):', 'if False:'),
    ("기준 verify 확인 없음", "if code != 0:  # a verify that cannot pass here", "if False:  # a verify that cannot pass here"),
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
                print(f"잘못된 변이 {label!r}: 패턴이 {src.count(old)}번 나옴")
                survived.append(label)
                continue
            f.write_text(src.replace(old, new), encoding="utf-8")
            p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "tests"],
                               cwd=copy, capture_output=True, text=True)
            killed = p.returncode != 0
            print(f"{'잡힘    ' if killed else '살아남음'} {label}")
            if not killed:
                survived.append(label)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    assert digest_tree(SKILL) == before, "변이 중에 실제 스킬 폴더가 바뀌었다"
    print(f"{len(MUTANTS) - len(survived)}/{len(MUTANTS)} 잡힘")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
