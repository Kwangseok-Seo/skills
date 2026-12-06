"""topic-routine 감시기: topic 의 task-routine 세션을 herdr 터미널로 띄우고 서로 조율한다.

usage: topic_watch.py watch     <topic-dir>
       topic_watch.py resolve   <topic-dir> <event-id> <choice>
       topic_watch.py status    <topic-dir>
       topic_watch.py integrate <topic-dir>

`watch` 는 master 나 사람이 할 일이 생길 때까지 돌고, 사유를 출력하고 종료 코드로 끝난다:
  0  topic 완료 (모든 task 가 끝났거나 버려졌고 모든 쌍이 정리됨) -> `integrate`
  10 사람이 답할 것이 있다 (세션이 blocked, 또는 평문으로 물음) -> 사람에게 알리고 `watch` 재기동
  11 세션 문제 (끝나지 않고 종료, checkpoint 를 못 읽음, 정체) -> 사람에게 묻고 `resolve`, 재기동
  12 쌍에 결정이 필요 (상류가 커밋 없음, 상류가 미완, 합치기 작업이 안 합침, 짝짓지 않은 충돌)
     -> 사람에게 묻고 `resolve`, 재기동
  13 앞선 이벤트가 정해질 때까지 도는 것도 열 것도 없다 -> `resolve`, 재기동
  20 도구·설정 오류 (hc, herdr, git, verify 명령) -> 조율을 멈추고 사람에게 알린다
  1 과 2 는 파이썬 자신의 것(크래시, 잘못된 인자): 감시기가 죽은 것이지 무엇을 판정한 것이 아니다.
이벤트는 한 번만 보고한다. 재기동해도 다시 보고하지 않는다. 한 일은 모두 <topic-dir>/events.log 에 남는다.
11 과 12 에는 다른 세션의 조율이 멈추지 않도록 `watch` 를 바로 다시 띄운다. `resolve` 는 사람의 선택을
<topic-dir>/resolutions.jsonl 에 덧붙이기만 하고, 감시기가 적용한다(돌고 있으면 poll 한 번 안에).
`resolve` 는 이벤트나 선택이 맞지 않으면 4 로 끝난다. `integrate` 는 merge 충돌, verify 실패·시간 초과면 14 로 끝난다.

읽고 쓰는 파일은 ../references/topic-format.md 에 있다.
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

DONE, PERSON, SESSION, PAIR, STUCK, ATTENTION, ERROR = 0, 10, 11, 12, 13, 14, 20
REFUSED = 4  # resolve: the event or the choice is not valid (2 stays argparse's)
FINISHED_UNIT = {"done", "capped", "skipped", "unverified"}  # task-routine checkpoint vocabulary; "pending" is the rest
CHOICES = {"dead": ("relaunch", "drop"), "nocheckpoint": ("relaunch", "drop"), "unreadable": ("ack", "drop"),
           "stalled": ("ack", "drop"), "uncommitted": ("ack", "drop"), "verifyfile": ("ack",),
           "nocommit": ("skip",), "unfinished": ("proceed", "skip"), "mergeunfinished": ("accept", "retry"),
           "mergemissing": ("retry", "skip"), "inferred": ("merge", "skip")}
SESSION_EVENTS = ("dead", "nocheckpoint", "unreadable", "stalled", "uncommitted")
SETTLE_POLLS, SEND_QUIET, UNREADABLE_POLLS, MAX_MSGS, CLIP_LINES = 2, 15, 3, 5, 200


class T:
    """이 스크립트가 출력하거나 보내는 모든 말. 영어판과 다른 곳은 여기뿐이다."""
    ev_blocked = "{task} ({name}) 가 사람을 기다린다 ({kind}): {msg} -- 그 herdr 탭에서 답한다"
    ev_prose = ("{task} ({name}) 가 질문을 평문으로 하고 멈췄다 (checkpoint pending_stop: {prompt}) "
                "-- 그 herdr 탭에서 답한다")
    ev_dead = "{task} ({name}) 가 끝나기 전에 종료됐다 (exit {code}, checkpoint: {verdict}) -- 선택: relaunch | drop"
    ev_nocheckpoint = ("{task} ({name}) 가 시작 뒤 checkpoint 를 하나도 쓰지 않고 종료됐다 (exit {code}) "
                       "-- 선택: relaunch | drop")
    ev_unreadable = "{task} ({name}): checkpoint 를 {n} 번 연속 읽지 못했다: {path} -- 선택: ack | drop"
    ev_stalled = ("{task} ({name}) 가 끝나지 않았는데 {minutes}분 동안 아무것도 바뀌지 않았다 "
                  "(checkpoint, HEAD, 파일, 턴) -- 선택: ack | drop")
    ev_uncommitted = ("{task} ({name}) 가 끝났지만 커밋하지 않은 변경을 남겼다: {files} -- 어떻게 할지는 사람이 정한다 "
                      "-- 선택: ack (처리함, 종료) | drop")
    ev_verifyfile = ("{task} 가 승인된 verify 명령이 실행하는 {files} 를 바꿨다. 감시기는 그 task 가 낀 merge 에 verify 를 "
                     "멈췄다 -- 사람에게 변경을 보인다 -- 선택: ack (승인)")
    ev_mergeunfinished = ("{down} 의 합치기 작업이 {branch} 를 합쳤지만 {statuses} 로 끝났다 -- 선택: accept | retry")
    ev_nocommit ="상류 {up} 가 커밋 없이 끝나 {down} 가 받을 것이 없다 -- 선택: skip"
    ev_unfinished = "상류 {up} 가 커밋은 했지만 {statuses} 로 끝났다 -- 선택: proceed | skip"
    ev_mergemissing = ("{down} 의 합치기 작업이 끝났는데 {branch}@{sha} 가 {down_branch} 에 없다 "
                       "-- 선택: retry | skip")
    ev_inferred = ("{up} 와 {down} 는 같은 repo 인데 짝짓지 않았고 충돌한다 ({kind}). 사실은 {down} 에 보냈다. "
                   "{down} 에 합치기 작업을 배정하려면 사람의 승인이 필요하다 -- 선택: merge | skip")
    ev_stuck = "이것들이 정해질 때까지 도는 것도 열 수 있는 것도 없다: {ids}"
    complete = "topic 완료: 모든 task 가 끝났거나 버려졌고 모든 쌍이 정리됐다 -- 다음: integrate"
    err = "ERROR {what} -- 조율을 멈춘다. 사람에게 알린다"
    err_hc = "hc {cmd} 실패 (exit {code}, {kind}): {text}"
    err_herdr = "herdr-app do {cmd} 실패 (exit {code}): {text}"
    err_git = "git {args} 실패 (exit {code}): {text}"
    err_config = "topic.json: {problem}"
    err_untrusted = "Claude Code 가 아직 신뢰하지 않은 repo (각각에서 Claude 를 한 번 열어 신뢰 창에 답한다): {paths}"
    err_baseline = ("verify 명령이 {repo} 의 시작 커밋 사본에서 실패한다. 이대로면 모든 쌍이 충돌로 읽힌다 "
                    "-- 고치거나, 그 repo 의 semantic_check 를 false 로:\n{tail}")
    err_verify_timeout = "{repo} 의 verify 명령이 사본에서 {seconds}초를 넘겼다"
    err_choice = "{eid}: 선택은 {choices} 중 하나다"
    err_event = "정해지지 않은 이벤트 {eid} 가 없다"
    err_pending = "{eid} 에는 적용을 기다리는 선택이 이미 있다"
    resolve_queued = "{eid}: {choice} 기록함. 도는 감시기는 poll 한 번 안에, 아니면 다음 시작 때 적용한다"
    p_case = "task id 는 대소문자만 다르면 안 된다 (터미널 이름, 그리고 Windows 의 브랜치·폴더가 구분하지 않는다)"
    p_max_open = "max_open 은 1 이상의 정수다"
    p_branch = "이 topic 이 시작하지 않은 task 의 브랜치 {branch} 가 이미 있다 -- 같은 id 의 옛 topic?"
    rule_read = "다음은 읽어도 된다(쓰지는 마라): {paths}."
    p_id = "id 는 a-z 0-9 1~10자다"
    p_auto = "auto 는 true 나 false 이고, 사람이 고른다 (결정 6)"
    p_verify = "repos.{repo}.verify 가 없다 (topic 시작 때 사람이 승인한다)"
    p_path = "repos.{repo}.path 가 폴더가 아니다"
    p_task_id = "task id {task!r} 는 A-Z a-z 0-9 1~8자다"
    p_task_repo = "task {task}: 모르는 repo {repo!r}"
    p_task_text = "task {task}: 본문 파일 {text!r} 이 없다"
    p_after = "task {task}: after {after!r} 는 앞에 나온 task 여야 한다"
    p_unique = "task id 는 겹치지 않고 하나 이상이다"
    p_pair = "쌍 {up}>{down}: 모르는 task 이거나 같은 task"
    p_order = ("쌍 {up}>{down}: 같은 repo 라 {up} (계약 짝 포함) 가 tasks 에서 {down} (계약 짝 포함) 보다 앞서야 한다: "
               "대기열은 상류부터 연다")
    p_cycle = "쌍이 순환한다 (서로가 서로를 부른다): 어느 쪽이 제공하는지 사람에게 묻는다"
    p_group = "계약 묶음 {group} 이 max_open 보다 많은 자리를 요구한다"
    st_dropped = "skipped (task 가 버려짐)"
    st_no_caller = "skipped (호출 쪽이 돌고 있지 않음)"
    st_held = "merged (이미 들어 있음)"
    st_merged = "merged"
    gone = "끝남"
    log_launch = "{task} 의 {name} ({kind}) 를 {where} 에서 띄움"
    log_finished = "{name} 끝남 ({statuses}). 세션 종료"
    log_held = "{name} 에 보낼 {what} 보류: 사람을 기다리는 중"
    log_sent = "메시지 #{n} 을 {name} 에 보냄 ({what})"
    log_dropped_msg = "{name} 에 보낼 {what} 버림: 세션이 없다 ({kind})"
    log_detect = "감지 {a}/{b}: {kind} {files}"
    log_pair = "쌍 {key}: {state}"
    log_resolved = "{eid} 정함: {choice}"
    log_side_fails = "감지 {a}/{b}: 합친 verify 가 실패하지만 한쪽도 혼자서 실패한다 -- 충돌이 아니다"
    log_recovered = "{eid} 닫음: 회복됨"
    log_blocked_end = "{name} 답함"
    log_start = "감시 시작 (열림 {open}, 대기 {queued})"
    integrate_ok = "{repo}: {branches} 를 {where} 의 {branch} 에 합쳤다. verify 통과"
    integrate_conflict = "{repo}: {branch} 를 합치면 {files} 에서 충돌한다 -- 여기서 풀지 말고 task 로 넘긴다"
    integrate_fail = "{repo}: {where} 의 {branch} 에서 verify 실패:\n{tail}"
    integrate_timeout = "{repo}: {where} 의 {branch} 에서 verify 가 {seconds}초를 넘겼다"
    # --- 세션에 가는 글 (실측된 문안) ---
    kind_textual = "텍스트 충돌이 난다"
    kind_semantic = "충돌 없이 합쳐지지만 테스트가 실패한다"
    detail_textual = "충돌 파일: {files}"
    detail_semantic = "합친 테스트 결과 끝부분:\n{tail}"
    msg_conflict = ("병렬로 진행 중인 다른 작업 {up} 의 지금 상태와 네 작업을 합쳐 보니 {kind}.\n"
                    "{detail}\n{up} 의 task 전문 (규칙 포함):\n{text}\n"
                    "{up} 이 지금까지 바꾼 코드 (시작 커밋 대비 diff, 테스트 제외):\n```diff\n{diff}\n```\n"
                    "최종 합치기 순서는 {up} 다음 네 작업이다. {up} 의 인터페이스와 **규칙**이 네 함수에도 걸리게 "
                    "작업하라.")
    msg_relay = ("연결된 작업 {src} (repo `{repo}`) 의 지금 변경 (시작 커밋 대비 diff, 테스트 제외):\n"
                 "```diff\n{diff}\n```\n두 작업이 만나는 부분(API 경로, 요청·응답 모양, 양쪽의 규칙)을 맞춰라.")
    msg_final = ("연결된 작업 {up} (repo `{repo}`) 이 끝나 커밋했다. 확정된 변경 (테스트 제외):\n"
                 "```diff\n{diff}\n```\n이것이 {up} 의 확정된 API 다. (사실 알림이며 승인이 아니다.)")
    clipped = "... ({n}줄 생략)"
    rules = "규칙:"
    rule_folder = ("이 폴더({where})가 작업 repo 다. 이 폴더 밖의 파일은 읽지도 쓰지도 마라. "
                   "예외: task-routine 스킬 파일과 그 상태 폴더(아래).")
    rule_verify = "검증 명령은 `{verify}` 다."
    rule_branch = "브랜치를 바꾸거나 push 하지 마라."
    rule_state = ("task-routine 의 상태 폴더는 `{state}` 다(환경변수 `TASK_ROUTINE_DIR` 과 같다). "
                  "config 와 결정 기록은 여기서 읽고 쓴다. `~/.claude/task-routine` 은 읽지도 쓰지도 마라.")
    rule_linked = "이 작업과 연결된 작업 {other} (repo `{repo}`, 다른 사람이 병렬로 진행 중) 의 task 전문:"
    rule_mediated_same = ("작업 중 `[master]` 로 시작하는 메시지가 올 수 있다. 같은 repo 에서 병렬로 진행 중인 "
                          "다른 작업에 대한 사실이다. 읽고 네 작업을 그에 맞춰라.")
    rule_mediated_cross = ("작업 중 `[master]` 로 시작하는 메시지가 올 수 있다. 다른 repo 에서 병렬로 진행 중인 "
                           "연결된 작업에 대한 사실이다. 읽고 네 작업을 그에 맞춰라.")
    merge_item = "상류 {up} 의 결과를 합치고 {up} 의 규칙을 적용한다"
    merge_lines = ("상류 작업 {up} 이 끝나 브랜치 `{branch}` 에 커밋했다. 이 항목은 그 결과를 이 브랜치(`{down_branch}`)에 "
                   "합치는 작업이다 —\n"
                   "사람이 이 쌍에 배정한 작업이고, 방법은 `git merge {branch}` (커밋 {sha}) 이다.\n"
                   "충돌은 {up} 과 이 브랜치의 기존 작업({down}) 의 요구와 규칙을 모두 살리도록 푼다. "
                   "특히 {up} 의 규칙이 {down} 이 추가한 함수에도 걸리게 한다.\n\n"
                   "{up} 의 task 전문:")


class ToolError(Exception):
    pass


class HcError(ToolError):
    def __init__(self, cmd, code, kind, text):
        super().__init__(T.err_hc.format(cmd=cmd, code=code, kind=kind, text=text))
        self.kind = kind


def error_kind(text):
    try:
        return json.loads(text)["error"]["kind"]
    except (ValueError, KeyError, TypeError):
        return None


class Io:
    """Everything outside git: herdr, the clock, Claude Code's trust record. Tests replace it."""

    def now(self):
        return time.time()

    def sleep(self, seconds):
        time.sleep(seconds)

    def hc(self, *args):
        p = subprocess.run(["hc", *args], capture_output=True, text=True, encoding="utf-8")
        return p.returncode, p.stdout, p.stderr

    def herdr(self, cmd, args):
        p = subprocess.run(["herdr-app", "do", cmd, json.dumps(args)], capture_output=True, text=True, encoding="utf-8")
        if p.returncode != 0:
            raise ToolError(T.err_herdr.format(cmd=cmd, code=p.returncode, text=(p.stderr or p.stdout).strip()))
        return json.loads(p.stdout) if p.stdout.strip() else {}

    def trusted(self):
        """Folders Claude Code has trusted. A git worktree has no entry and follows its repo (measured)."""
        cfg = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8"))
        return {k.replace("\\", "/").rstrip("/").lower() for k, v in cfg.get("projects", {}).items()
                if v.get("hasTrustDialogAccepted")}


# --- git ---------------------------------------------------------------------
def git(cwd, *args, env=None, check=True):
    p = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True)
    if check and p.returncode != 0:
        raise ToolError(T.err_git.format(args=" ".join(args), code=p.returncode,
                                         text=p.stderr.decode(errors="replace").strip()))
    return p


def out(cwd, *args, **kw):
    return git(cwd, *args, **kw).stdout.decode(errors="replace").strip()


def is_ancestor(repo, a, b):
    return git(repo, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def snapshot(worktree):
    """(commit, tree) of the worktree's files as they are now, through a throwaway index: the session's own
    staging area and refs are never touched."""
    fd, idx = tempfile.mkstemp(prefix="snapidx-")
    os.close(fd)
    os.remove(idx)  # git wants to create it itself
    env = {**os.environ, "GIT_INDEX_FILE": idx}
    try:
        git(worktree, "add", "-A", env=env)
        tree = out(worktree, "write-tree", env=env)
    finally:
        if os.path.exists(idx):
            os.remove(idx)
    head = out(worktree, "rev-parse", "HEAD")
    return out(worktree, "commit-tree", tree, "-p", head, "-m", "snapshot"), tree


def remove_tree(path):
    def clear_and_retry(func, p, _exc):  # git object files are read-only on Windows
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onexc=clear_and_retry)


def run_verify(repo, tree, command, timeout, repo_name):
    """Run the approved verify command on `tree`, extracted into a scratch folder. Returns (code, tail)."""
    tmp = tempfile.mkdtemp(prefix="topic-verify-")
    try:
        data = git(repo, "archive", "--format=tar", tree).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(tmp, filter="data")
        try:
            p = subprocess.run(command, shell=True, cwd=tmp, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ToolError(T.err_verify_timeout.format(repo=repo_name, seconds=timeout))
        text = (p.stdout + p.stderr).decode(errors="replace").strip()
        return p.returncode, "\n".join(text.splitlines()[-8:])
    finally:
        remove_tree(tmp)


def detect(repo, a, b, check):
    """Merge snapshot commits a and b over their merge base: textual / semantic / none / sidefails.

    `check(tree)` runs the approved verify command on a tree, None to skip the semantic check. "semantic" needs
    the merge to fail while each side passes alone: a task-routine session writes its tests first, so a snapshot
    taken between red and green fails on its own and is no evidence about the other task."""
    base = out(repo, "merge-base", a, b)
    p = git(repo, "merge-tree", "--write-tree", "--name-only", f"--merge-base={base}", a, b, check=False)
    lines = p.stdout.decode(errors="replace").splitlines()
    if p.returncode == 1:
        files = []
        for ln in lines[1:]:
            if not ln.strip():
                break
            files.append(ln.strip())
        return {"kind": "textual", "files": files, "tail": ""}
    if p.returncode != 0:
        raise ToolError(T.err_git.format(args="merge-tree", code=p.returncode,
                                         text=p.stderr.decode(errors="replace").strip()))
    if check is None:
        return {"kind": "none", "files": [], "tail": ""}
    code, tail = check(lines[0].strip())
    if code == 0:
        return {"kind": "none", "files": [], "tail": ""}
    if any(check(out(repo, "rev-parse", f"{c}^{{tree}}"))[0] != 0 for c in (a, b)):
        return {"kind": "sidefails", "files": [], "tail": ""}
    return {"kind": "semantic", "files": [], "tail": tail}


def mtime(path):
    try:
        return Path(path).stat().st_mtime if path else None
    except OSError:
        return None


def clip(text):
    lines = text.splitlines()
    if len(lines) <= CLIP_LINES:
        return text
    return "\n".join(lines[:CLIP_LINES]) + "\n" + T.clipped.format(n=len(lines) - CLIP_LINES)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# --- the checkpoint ------------------------------------------------------------
def judge(state_dir, since):
    """Read a session's newest task-routine checkpoint written since it started.

    Returns (verdict, statuses, path, pending_stop). verdict: none / unreadable / waiting / running / finished.
    "Newest" is by file modification time, not by the times written inside the file: a session writes those
    itself and was measured writing 17:20 for a run that ended near 16:56. Files older than `since` belong to an
    earlier session in the same state folder (a merge task reuses it) and are ignored."""
    files = []
    for f in Path(state_dir).glob("*/run-*.json"):
        try:
            m = f.stat().st_mtime
        except OSError:
            continue
        if m >= since:
            files.append((m, f))
    if not files:
        return "none", [], None, None
    path = max(files)[1]
    try:
        cp = json.loads(path.read_text(encoding="utf-8"))
        units, stop, held = cp["units"], cp["pending_stop"], cp["pending_completions"]
        statuses = [u["status"] for u in units]
    except (OSError, ValueError, KeyError, TypeError):
        return "unreadable", [], str(path), None
    if not statuses or not isinstance(held, list) or any(s not in FINISHED_UNIT | {"pending"} for s in statuses):
        return "unreadable", statuses, str(path), None
    if stop is not None:
        return "waiting", statuses, str(path), stop
    if "pending" in statuses or held:
        return "running", statuses, str(path), None
    return "finished", statuses, str(path), None


# --- the watcher ------------------------------------------------------------------
class Watcher:
    def __init__(self, topic_dir, io_=None):
        self.dir = Path(topic_dir).resolve()  # sessions run elsewhere: every path handed to them is absolute
        self.io = io_ or Io()
        self.cfg = json.loads((self.dir / "topic.json").read_text(encoding="utf-8"))
        p = self.dir / "watch.json"
        self.st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {
            "repos": {}, "tasks": {}, "pairs": {}, "sessions": {}, "outbox": {}, "events": {},
            "msg_count": 0, "detect_cache": {}, "last_detect": 0}
        for k, v in (("verify_cache", {}), ("verify_ok", {}), ("resolutions_applied", 0)):
            self.st.setdefault(k, v)
        self.new = []
        self.order = [t.get("id") for t in self.cfg.get("tasks", [])]
        self.task = {t.get("id"): t for t in self.cfg.get("tasks", [])}

    # --- small helpers ---
    def c(self, key, default):
        return self.cfg.get(key, default)

    def save(self):
        tmp = self.dir / "watch.json.tmp"
        tmp.write_text(json.dumps(self.st, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.dir / "watch.json")

    def log(self, line):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.io.now()))
        with open(self.dir / "events.log", "a", encoding="utf-8") as f:
            f.write(f"{stamp} {line}\n")

    def event(self, eid, code, line):
        if eid in self.st["events"]:
            return
        self.st["events"][eid] = {"code": code, "line": line, "at": self.io.now(), "resolved": None}
        self.new.append((code, eid, line))
        self.log(f"EVENT {code} {eid} | {line}")

    def close_event(self, eid, how):
        e = self.st["events"].get(eid)
        if e and e["resolved"] is None:
            e["resolved"] = how

    def unresolved(self):
        return [k for k, e in self.st["events"].items() if e["resolved"] is None and e["code"] != PERSON]

    def repo_of(self, task):
        return self.task[task]["repo"]

    def repo_cfg(self, task):
        return self.cfg["repos"][self.repo_of(task)]

    def repo_path(self, repo):
        return Path(self.cfg["repos"][repo]["path"])

    def branch(self, task):
        return f"topic/{self.cfg['id']}/{task}"

    def worktree(self, task):
        r = self.repo_of(task)
        root = self.cfg["repos"][r].get("worktrees") or f"{self.cfg['repos'][r]['path']}-topic-{self.cfg['id']}"
        return Path(root) / task

    def state_dir(self, task):
        return self.dir / "state" / task

    def prefix(self):
        return f"tp{self.cfg['id']}-"

    def pairs(self):
        """Declared pairs, then inferred ones, as (key, up, down, kind)."""
        for key, p in self.st["pairs"].items():
            yield key, p["up"], p["down"], p["kind"]

    def live_sessions(self):
        return {n: s for n, s in self.st["sessions"].items() if s["status"] == "open"}

    def session_of(self, task):
        for n, s in self.live_sessions().items():
            if s["task"] == task:
                return n, s
        return None, None

    # --- hc ---
    def hc_json(self, *args):
        # right after the subcommand: after `run`'s argv it would be the program's argument (it reached claude)
        code, o, e = self.io.hc(args[0], "--json", *args[1:])
        if code != 0:
            raise HcError(args[0], code, error_kind(e or o), (e or o).strip())
        return json.loads(o) if o.strip() else {}

    def get(self, addr):
        try:
            return self.hc_json("get", addr)
        except HcError as e:
            if e.kind == "not_found":
                return None
            raise

    def seats_taken(self):
        """Live terminals carrying this topic's prefix, as herdr counts them: a counter of our own would not
        drop when a session dies, and a finished-but-waiting session must keep its seat."""
        terms = self.hc_json("ls").get("terminals", [])
        return sum(1 for t in terms if t.get("state") == "live" and (t.get("name") or "").startswith(self.prefix()))

    # --- validation (exit 20 before anything starts) ---
    def validate(self):
        cfg = self.cfg
        problems = []
        if not re.fullmatch(r"[a-z0-9]{1,10}", str(cfg.get("id", ""))):
            problems.append(T.p_id)
        if not isinstance(cfg.get("auto"), bool):
            problems.append(T.p_auto)
        for r, rc in cfg.get("repos", {}).items():
            if not rc.get("verify"):
                problems.append(T.p_verify.format(repo=r))
            if not Path(rc.get("path", "")).is_dir():
                problems.append(T.p_path.format(repo=r))
        for t in cfg.get("tasks", []):
            if not re.fullmatch(r"[A-Za-z0-9]{1,8}", str(t.get("id", ""))):
                problems.append(T.p_task_id.format(task=t.get("id")))
            elif t.get("repo") not in cfg.get("repos", {}):
                problems.append(T.p_task_repo.format(task=t["id"], repo=t.get("repo")))
            elif not (self.dir / t.get("text", "")).is_file():
                problems.append(T.p_task_text.format(task=t["id"], text=t.get("text")))
        for t in cfg.get("tasks", []):
            for a in t.get("after", []):
                if a not in self.order or self.order.index(a) > self.order.index(t.get("id")):
                    problems.append(T.p_after.format(task=t.get("id"), after=a))
        if len(set(self.order)) != len(self.order) or not self.order:
            problems.append(T.p_unique)
        elif len({str(t).lower() for t in self.order}) != len(self.order):
            problems.append(T.p_case)
        if not isinstance(cfg.get("max_open", 3), int) or cfg.get("max_open", 3) < 1:
            problems.append(T.p_max_open)
        if problems:  # the checks below read task -> repo, which may be what is missing
            raise ToolError(T.err_config.format(problem="; ".join(problems)))
        idx = {t: i for i, t in enumerate(self.order)}
        # A contract group starts at its first member's place in the queue, so "upstream first" is about groups.
        pos = {t: min(idx[m] for m in g) for g in self.contract_groups() for t in g}
        edges = {}
        for p in cfg.get("pairs", []):
            u, d = p.get("up"), p.get("down")
            if u not in idx or d not in idx or u == d:
                problems.append(T.p_pair.format(up=u, down=d))
                continue
            edges.setdefault(u, set()).add(d)
            if self.repo_of(u) == self.repo_of(d) and pos[u] > pos[d]:
                problems.append(T.p_order.format(up=u, down=d))
        if self.cycle(edges):
            problems.append(T.p_cycle)
        for group in self.contract_groups():
            if len(group) > cfg.get("max_open", 3):
                problems.append(T.p_group.format(group=group))
        if problems:
            raise ToolError(T.err_config.format(problem="; ".join(problems)))
        trusted = self.io.trusted()
        missing = [rc["path"] for rc in cfg["repos"].values()
                   if Path(rc["path"]).resolve().as_posix().rstrip("/").lower() not in trusted]
        if missing:
            raise ToolError(T.err_untrusted.format(paths=", ".join(missing)))

    @staticmethod
    def cycle(edges):
        seen, stack = set(), set()

        def visit(n):
            if n in stack:
                return True
            if n in seen:
                return False
            seen.add(n)
            stack.add(n)
            hit = any(visit(m) for m in edges.get(n, ()))
            stack.discard(n)
            return hit
        return any(visit(n) for n in list(edges))

    def contract_groups(self):
        """Tasks joined by contract pairs (different repos) start together or not at all."""
        parent = {t: t for t in self.order}

        def find(x):
            while parent[x] != x:
                x = parent[x]
            return x
        for p in self.cfg.get("pairs", []):
            u, d = p.get("up"), p.get("down")
            if u in parent and d in parent and self.repo_of(u) != self.repo_of(d):
                parent[find(u)] = find(d)
        groups = {}
        for t in self.order:
            groups.setdefault(find(t), []).append(t)
        return list(groups.values())

    # --- start-up ---
    def prepare(self):
        for r, rc in self.cfg["repos"].items():
            rs = self.st["repos"].setdefault(r, {})
            if "base" not in rs:
                rs["base"] = out(rc["path"], "rev-parse", rc.get("base", "HEAD"))
            if rc.get("semantic_check", True) and rs.get("baseline") != rs["base"]:
                code, tail = run_verify(rc["path"], rs["base"], rc["verify"], rc.get("verify_timeout", 600), r)
                if code != 0:  # a verify that cannot pass here would turn every pair into a "conflict"
                    raise ToolError(T.err_baseline.format(repo=r, tail=tail))
                rs["baseline"] = rs["base"]
        for t in self.order:
            if t not in self.st["tasks"]:
                if git(self.repo_path(self.repo_of(t)), "rev-parse", "--verify", "--quiet",
                       f"refs/heads/{self.branch(t)}", check=False).returncode == 0:
                    raise ToolError(T.err_config.format(problem=T.p_branch.format(branch=self.branch(t))))
                ref = self.task[t].get("from")
                base = (out(self.repo_path(self.repo_of(t)), "rev-parse", ref) if ref
                        else self.st["repos"][self.repo_of(t)]["base"])
                self.st["tasks"][t] = {"launched": False, "finished": False, "dropped": False, "statuses": [],
                                       "base": base}
        for p in self.cfg.get("pairs", []):
            key = f"{p['up']}>{p['down']}"
            kind = "merge" if self.repo_of(p["up"]) == self.repo_of(p["down"]) else "contract"
            self.st["pairs"].setdefault(key, self.new_pair(p["up"], p["down"], kind, "wait"))
        self.apply_resolutions()
        self.log(T.log_start.format(open=len(self.live_sessions()),
                                    queued=sum(1 for t in self.st["tasks"].values() if not t["launched"])))

    @staticmethod
    def new_pair(up, down, kind, state):
        return {"up": up, "down": down, "kind": kind, "state": state, "conflict_sig": None, "msgs": 0,
                "relay": {}, "relay_sent": {}, "merges": 0}

    # --- launching ---
    def ensure_worktree(self, task):
        wt, repo = self.worktree(task), self.repo_path(self.repo_of(task))
        if not wt.exists():
            wt.parent.mkdir(parents=True, exist_ok=True)
            exists = git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{self.branch(task)}",
                         check=False).returncode == 0
            if exists:
                git(repo, "worktree", "add", "-q", str(wt), self.branch(task))
            else:
                git(repo, "worktree", "add", "-q", "-b", self.branch(task), str(wt), self.st["tasks"][task]["base"])
        common = Path(out(wt, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        exclude = common / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
        if "TODO.md" not in lines:  # a committed completion mark would collide in the final merge (add/add)
            with open(exclude, "a", encoding="utf-8") as f:
                f.write("\n# topic-routine: each session's checklist\nTODO.md\n")
        return wt

    def checklist(self, task, wt):
        """Where this session's checklist lives. TODO.md in the worktree, git-ignored, is what was measured;
        a repo that already tracks TODO.md gets it in the state folder instead (not measured)."""
        tracked = git(wt, "ls-files", "--error-unmatch", "TODO.md", check=False).returncode == 0
        return (self.state_dir(task) / "TODO.md") if tracked else (wt / "TODO.md")

    def task_text(self, task):
        return (self.dir / self.task[task]["text"]).read_text(encoding="utf-8").strip()

    def rules(self, task, wt):
        rc = self.repo_cfg(task)
        rules = [T.rule_folder.format(where=wt.as_posix()), T.rule_verify.format(verify=rc["verify"]),
                 T.rule_branch, T.rule_state.format(state=self.state_dir(task).as_posix())]
        if self.task[task].get("read"):
            rules.append(T.rule_read.format(paths=", ".join(f"`{x}`" for x in self.task[task]["read"])))
        same = cross = False
        for _key, up, down, kind in self.pairs():
            if task not in (up, down):
                continue
            other = down if task == up else up
            if kind == "contract":
                cross = True
                rules.append(T.rule_linked.format(other=other, repo=self.repo_of(other)))
                rules += [f"  > {ln}" for ln in self.task_text(other).splitlines()]
            else:
                same = True
        if same:
            rules.append(T.rule_mediated_same)
        if cross:
            rules.append(T.rule_mediated_cross)
        return rules

    def write_item(self, path, title, detail):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"- [ ] {title}\n" + "\n".join(f"  {ln}" if ln.strip() else "" for ln in detail) + "\n",
                        encoding="utf-8")

    def launch(self, task, kind, pair=None, resume=False, relaunch=False):
        wt = self.ensure_worktree(task)
        state = self.state_dir(task)
        state.mkdir(parents=True, exist_ok=True)
        todo = self.checklist(task, wt)
        rc = self.repo_cfg(task)
        source = "TODO.md" if todo.parent == wt else todo.as_posix()
        # The person approved this verify command at topic start (decision 5); this copies that approval.
        (state / "config.json").write_text(json.dumps(
            {"version": 1, "source": {"adapter": "markdown", "path": source},
             "verify": {"command": rc["verify"]}}, indent=2), encoding="utf-8")
        rules = self.rules(task, wt)
        if resume:
            pass  # the checklist is the one the ended session was working through
        elif kind == "main":
            first, *rest = self.task_text(task).splitlines()
            self.write_item(todo, first, rest + ["", T.rules] + [f"- {r}" if not r.startswith("  ") else r
                                                                  for r in rules])
        elif kind == "merge":
            p = self.st["pairs"][pair]
            up = p["up"]
            sha = out(self.repo_path(self.repo_of(up)), "rev-parse", self.branch(up))
            lines = T.merge_lines.format(up=up, down=task, branch=self.branch(up), down_branch=self.branch(task),
                                         sha=sha[:7]).splitlines()
            lines += [f"> {ln}" for ln in self.task_text(up).splitlines()]
            lines += ["", T.rules] + [f"- {r}" for r in rules[:4]]
            self.write_item(todo, T.merge_item.format(up=up), lines)
            p["merges"] += 1
            p["merge_sha"] = sha
        n = sum(1 for s in self.st["sessions"].values() if s["task"] == task)
        name = f"{self.prefix()}{task.lower()}" + ("" if n == 0 else f"-{'r' if relaunch else kind[0]}{n}")
        prompt = f"/task-routine --source={source}" + (" --resume" if resume else "") + \
                 (" --auto" if self.cfg["auto"] else "")
        settings = json.dumps({"env": {"TASK_ROUTINE_DIR": state.as_posix()}})
        tab = self.io.herdr("tab.new", {"name": name, "focus": False})
        launched_at = self.io.now()
        j = self.hc_json("run", "--bg", "--no-notify", "--name", name, "--cwd", str(wt),
                         "--label", f"herdr.space={tab['space']}", "--label", f"herdr.tab={tab['tab']}",
                         "claude", "--model", self.c("model", "claude-opus-5-5"), "--effort", self.c("effort", "medium"),
                         "--settings", settings, prompt)
        self.kill(tab["terminal"])  # the tab's own shell: the session stays alone in its tab
        self.st["sessions"][name] = {
            "task": task, "kind": kind, "pair": pair, "addr": j.get("address", name), "launched_at": launched_at,
            "status": "open", "blocked": False, "blocked_n": 0, "settled": 0, "unreadable": 0, "unreadable_n": 0,
            "fp": None, "fp_at": launched_at, "last_sent": 0, "turn": 0}
        self.st["tasks"][task]["launched"] = True
        self.log(T.log_launch.format(name=name, kind=kind, task=task, where=wt.as_posix()))
        return name

    # --- observing ---
    def observe(self, name, s):
        j = self.get(s["addr"])
        live = j is not None and j.get("state") == "live"
        st = (j or {}).get("status") or {}
        task = s["task"]
        verdict, statuses, path, stop = judge(self.state_dir(task), s["launched_at"])
        blocked = live and st.get("state") == "blocked"
        if blocked and not s["blocked"]:
            s["blocked_n"] += 1
            self.event(f"blocked:{name}:{s['blocked_n']}", PERSON,
                       T.ev_blocked.format(task=task, name=name, kind=st.get("kind"), msg=st.get("msg")))
        if not blocked and s["blocked"]:
            self.close_event(f"blocked:{name}:{s['blocked_n']}", "answered")
            self.log(T.log_blocked_end.format(name=name))
        s["blocked"] = blocked
        s["turn"] = (j or {}).get("turn", 0)
        settled = live and st.get("state") in ("done", "idle") and s["turn"] >= 1
        s["settled"] = s["settled"] + 1 if settled else 0
        if not live:
            if verdict == "finished":
                self.check_uncommitted(name, s)
                return self.finished(name, s, statuses)
            s["status"] = "dead"
            code = (j or {}).get("exit_code")
            if verdict == "none":
                self.event(f"nocheckpoint:{name}", SESSION, T.ev_nocheckpoint.format(task=task, name=name, code=code))
            else:
                self.event(f"dead:{name}", SESSION, T.ev_dead.format(task=task, name=name, code=code, verdict=verdict))
            return
        if verdict != "unreadable" and s["unreadable"] >= UNREADABLE_POLLS:
            self.recovered(f"unreadable:{name}:{s['unreadable_n']}")
        s["unreadable"] = s["unreadable"] + 1 if verdict == "unreadable" else 0
        if s["unreadable"] >= UNREADABLE_POLLS:
            if s["unreadable"] == UNREADABLE_POLLS:
                s["unreadable_n"] += 1
            self.event(f"unreadable:{name}:{s['unreadable_n']}", SESSION,
                       T.ev_unreadable.format(task=task, name=name, n=s["unreadable"], path=path))
        if verdict == "waiting" and not blocked and s["settled"] >= SETTLE_POLLS:
            self.event(f"prose:{name}:{int((mtime(path) or 0) * 1000)}", PERSON,
                       T.ev_prose.format(task=task, name=name, prompt=json.dumps(stop, ensure_ascii=False)))
        if verdict == "finished" and self.killable(name, s) and self.check_uncommitted(name, s):
            self.kill(s["addr"])
            return self.finished(name, s, statuses)
        fp = digest(json.dumps([path, mtime(path), self.head_and_files(task), s["turn"]]))
        if fp != s["fp"]:
            self.recovered(f"stalled:{name}:{int(s['fp_at'])}")
            s["fp"], s["fp_at"] = fp, self.io.now()
        minutes = self.c("stall_minutes", 15)
        if s["settled"] and not blocked and verdict != "finished" and self.io.now() - s["fp_at"] >= minutes * 60:
            self.event(f"stalled:{name}:{int(s['fp_at'])}", SESSION,
                       T.ev_stalled.format(task=task, name=name, minutes=minutes))

    def head_and_files(self, task):
        wt = self.worktree(task)
        return [out(wt, "rev-parse", "HEAD"), digest(self.porcelain(task))]

    def porcelain(self, task):
        # --no-optional-locks: the session commits in this worktree; a status that refreshes its index could
        # collide with that commit on index.lock
        return out(self.worktree(task), "--no-optional-locks", "status", "--porcelain")

    def check_uncommitted(self, name, s):
        """True when the session left nothing uncommitted (or the person has seen it). Work a session leaves
        uncommitted is never committed for it: that would skip its hard stops and decision log."""
        dirty = self.porcelain(s["task"])
        if not dirty or s.get("dirty_ok"):
            return True
        files = ", ".join(ln[3:] for ln in dirty.splitlines()[:5])
        self.event(f"uncommitted:{name}", SESSION, T.ev_uncommitted.format(task=s["task"], name=name, files=files))
        return False

    def recovered(self, eid):
        e = self.st["events"].get(eid)
        if e and e["resolved"] is None:
            e["resolved"] = "recovered"
            self.log(T.log_recovered.format(eid=eid))

    def kill(self, addr):
        code, o, e = self.io.hc("kill", "--json", addr)
        if code != 0 and error_kind(e or o) not in ("finished", "not_found"):
            raise HcError("kill", code, error_kind(e or o), (e or o).strip())

    def killable(self, name, s):
        """Finished by its checkpoint is not enough: the turn must have ended twice in a row, nothing may have
        been sent to it in the last SEND_QUIET seconds (it would answer that), no message may wait for it,
        and a contract caller stays until the provider's final notice is settled."""
        if s["blocked"] or s["settled"] < SETTLE_POLLS or self.io.now() - s["last_sent"] < SEND_QUIET:
            return False
        if any(m["to"] == name for m in self.st["outbox"].values()):
            return False
        for _key, up, down, kind in self.pairs():
            p = self.st["pairs"][_key]
            if kind == "contract" and down == s["task"] and p["state"] not in ("sent", "skipped"):
                return False
        return True

    def finished(self, name, s, statuses):
        s["status"] = "finished"
        t = self.st["tasks"][s["task"]]
        s["statuses"] = statuses
        if s["kind"] == "main":
            t["finished"], t["statuses"] = True, statuses
        self.log(T.log_finished.format(name=name, statuses=",".join(statuses)))

    # --- messages ---
    def queue(self, key, to, text, what, effects, on_drop=()):
        self.st["outbox"][key] = {"to": to, "text": text, "what": what, "effects": effects, "on_drop": list(on_drop)}

    def apply(self, effects):
        for path, value in effects:
            obj = self.st
            for part in path[:-1]:
                obj = obj.setdefault(part, {})
            obj[path[-1]] = obj.get(path[-1], 0) + 1 if value == "+1" else value

    def drop(self, key, kind):
        m = self.st["outbox"].pop(key)
        self.apply(m.get("on_drop", []))
        self.log(T.log_dropped_msg.format(what=m["what"], name=m["to"], kind=kind))

    def flush(self):
        for key in list(self.st["outbox"]):
            m = self.st["outbox"][key]
            s = self.st["sessions"].get(m["to"])
            if not s or s["status"] != "open":
                self.drop(key, T.gone)
                continue
            j = self.get(s["addr"])  # asked again right before sending: the poll may be seconds old
            if j is None or j.get("state") != "live":
                continue  # the next observe() records the ending
            if (j.get("status") or {}).get("state") == "blocked":
                self.log(T.log_held.format(what=m["what"], name=m["to"]))
                continue
            text = "[master] " + m["text"]  # task-routine tells the master from the person by this prefix alone
            try:
                self.hc_json("send", s["addr"], text)
            except HcError as e:
                if e.kind == "blocked":  # a question opened between the check and the send
                    self.log(T.log_held.format(what=m["what"], name=m["to"]))
                    continue
                if e.kind in ("finished", "not_found"):
                    self.drop(key, e.kind)
                    continue
                raise
            self.st["msg_count"] += 1
            n = self.st["msg_count"]
            (self.dir / "messages").mkdir(exist_ok=True)
            (self.dir / "messages" / f"{n:03d}-{m['to']}.md").write_text(text, encoding="utf-8")
            s["last_sent"] = self.io.now()
            self.apply(m["effects"])
            del self.st["outbox"][key]
            self.log(T.log_sent.format(n=n, name=m["to"], what=m["what"]))

    # --- detecting ---
    def diff(self, task, commit):
        wt = self.worktree(task)
        excl = [f":(exclude){x}" for x in self.repo_cfg(task).get("diff_exclude", ["tests"])]
        return out(wt, "diff", self.st["tasks"][task]["base"], commit, "--", ".", *excl)

    def detect_all(self):
        """Every pair of started tasks in one repo, while at least one of the two is running: a task that has
        finished is compared by what it left in its worktree (measured: messages kept going to T2 for 108 s
        after T1 ended, and they carried T1's final state)."""
        live = {s["task"] for s in self.live_sessions().values()}
        started = [t for t in self.order if self.st["tasks"][t]["launched"] and not self.st["tasks"][t]["dropped"]
                   and self.worktree(t).exists()]
        snaps = {t: snapshot(self.worktree(t)) for t in started}
        self.watch_verify_files(started, snaps)
        for i, a in enumerate(started):
            for b in started[i + 1:]:
                if self.repo_of(a) == self.repo_of(b) and (a in live or b in live):
                    self.detect_pair(a, b, snaps)
        for key, up, down, kind in self.pairs():
            if kind == "contract" and up in snaps and down in snaps:
                self.relay(key, snaps)

    def watch_verify_files(self, started, snaps):
        """Decision 5: the person approved the verify command's text, and through it the repo files it runs
        (`verify_files`). A session that changes one of those makes the watcher's own verify runs execute code
        nobody approved: stop the semantic check with that task until the person has seen the change."""
        for t in started:
            files = self.repo_cfg(t).get("verify_files", [])
            if not files:
                continue
            d = out(self.worktree(t), "diff", self.st["tasks"][t]["base"], snaps[t][0], "--", *files)
            h = digest(d) if d else None
            if h and self.st["verify_ok"].get(t) != h:
                names = out(self.worktree(t), "diff", "--name-only", self.st["tasks"][t]["base"], snaps[t][0],
                            "--", *files)
                self.event(f"verifyfile:{t}:{h}", SESSION, T.ev_verifyfile.format(task=t, files=names.replace("\n", ", ")))

    def verify_blocked(self, task):
        return any(k.startswith(f"verifyfile:{task}:") and e["resolved"] is None for k, e in self.st["events"].items())

    def check(self, repo_name, tree):
        """verify on a tree, cached by tree id (a tree's result never changes)."""
        hit = self.st["verify_cache"].get(tree)
        if hit is None:
            rc = self.cfg["repos"][repo_name]
            hit = list(run_verify(rc["path"], tree, rc["verify"], rc.get("verify_timeout", 600), repo_name))
            self.st["verify_cache"][tree] = hit
        return hit

    def detect_pair(self, a, b, snaps):
        cache_key = f"{a}/{b}"
        rc, r = self.repo_cfg(a), self.repo_of(a)
        semantic = rc.get("semantic_check", True) and not self.verify_blocked(a) and not self.verify_blocked(b)
        trees = [snaps[a][1], snaps[b][1], semantic]  # an approval that re-enables verify reruns the same trees
        if self.st["detect_cache"].get(cache_key) == trees:
            return
        d = detect(self.repo_path(r), snaps[a][0], snaps[b][0], (lambda tree: self.check(r, tree)) if semantic else None)
        self.st["detect_cache"][cache_key] = trees  # only once the detection has run through
        if d["kind"] == "sidefails":
            self.log(T.log_side_fails.format(a=a, b=b))
            return
        self.log(T.log_detect.format(a=a, b=b, kind=d["kind"], files=" ".join(d["files"])))
        if d["kind"] == "none":
            return
        key = next((k for k, u, dn, _ in self.pairs() if {u, dn} == {a, b}), None)
        if key is None:  # same repo, not paired at the start: tell the facts, ask before assigning a merge
            key = f"{a}>{b}"
            self.st["pairs"][key] = self.new_pair(a, b, "merge", "decide")
            self.event(f"inferred:{key}", PAIR, T.ev_inferred.format(up=a, down=b, kind=d["kind"]))
        p = self.st["pairs"][key]
        up, down = p["up"], p["down"]
        sig = [d["kind"], d["files"], snaps[up][1]]
        to, _s = self.session_of(down)
        if not to or sig == p["conflict_sig"] or p["msgs"] >= MAX_MSGS:
            return
        detail = (T.detail_textual.format(files=", ".join(d["files"])) if d["kind"] == "textual"
                  else T.detail_semantic.format(tail=d["tail"]))
        text = T.msg_conflict.format(up=up, kind=T.kind_textual if d["kind"] == "textual" else T.kind_semantic,
                                     detail=detail, text=self.task_text(up), diff=clip(self.diff(up, snaps[up][0])))
        self.queue(f"conflict:{key}", to, text, f"conflict {key}",
                   [[["pairs", key, "conflict_sig"], sig], [["pairs", key, "msgs"], "+1"]])

    def relay(self, key, snaps):
        """X2 (decision 7): each side's interface diff to the other, when it changed."""
        p = self.st["pairs"][key]
        for src, dst in ((p["up"], p["down"]), (p["down"], p["up"])):
            to, _s = self.session_of(dst)
            if not to or p["relay_sent"].get(dst, 0) >= MAX_MSGS:
                continue
            if src == p["up"] and p["state"] != "wait":
                continue  # the final notice is out or decided; a work-in-progress diff would contradict it
            d = self.diff(src, snaps[src][0])
            if not d or digest(d) == p["relay"].get(src):
                continue
            text = T.msg_relay.format(src=src, repo=self.repo_of(src), diff=clip(d))
            self.queue(f"relay:{key}:{src}", to, text, f"{src} diff",
                       [[["pairs", key, "relay", src], digest(d)], [["pairs", key, "relay_sent", dst], "+1"]])

    # --- pairs ---
    def complete(self, task):
        t = self.st["tasks"][task]
        if t["dropped"]:
            return True
        if not t["finished"] or self.session_of(task)[0]:
            return False
        return all(p["state"] in ("merged", "skipped") for k, u, d, kind in self.pairs()
                   for p in [self.st["pairs"][k]] if d == task and kind == "merge")

    def head(self, task):
        return out(self.repo_path(self.repo_of(task)), "rev-parse", self.branch(task))

    def advance(self):
        for key, up, down, kind in list(self.pairs()):
            p = self.st["pairs"][key]
            tu, td = self.st["tasks"][up], self.st["tasks"][down]
            if p["state"] in ("merged", "skipped", "sent", "decide"):
                continue
            if tu["dropped"] or td["dropped"]:
                p["state"] = "skipped"
                self.log(T.log_pair.format(key=key, state=T.st_dropped))
                continue
            if p["state"] == "wait":
                if not self.complete(up):
                    continue
                if self.head(up) == tu["base"]:
                    p["state"] = "decide"
                    self.event(f"nocommit:{key}", PAIR, T.ev_nocommit.format(up=up, down=down))
                    continue
                if any(x != "done" for x in tu["statuses"]):
                    p["state"] = "decide"
                    self.event(f"unfinished:{key}", PAIR,
                               T.ev_unfinished.format(up=up, statuses=",".join(tu["statuses"])))
                    continue
                p["state"] = "ready"
            if kind == "contract" and p["state"] == "ready":
                to, _s = self.session_of(down)
                if not to:
                    p["state"] = "skipped"
                    self.log(T.log_pair.format(key=key, state=T.st_no_caller))
                    continue
                final = self.diff(up, self.branch(up))
                self.queue(f"final:{key}", to, T.msg_final.format(up=up, repo=self.repo_of(up), diff=clip(final)),
                           f"{up} final", [[["pairs", key, "state"], "sent"]], [[["pairs", key, "state"], "skipped"]])
                p["state"] = "queued"
            if kind == "merge" and p["state"] == "open":
                name = p.get("merge_session")
                s = self.st["sessions"].get(name)
                if s and s["status"] == "open":
                    continue
                repo = self.repo_path(self.repo_of(down))
                if s and s["status"] == "finished" and is_ancestor(repo, p["merge_sha"], self.branch(down)):
                    td["statuses"] = td["statuses"] + s.get("statuses", [])  # a chain's next merge sees it
                    if any(x != "done" for x in s.get("statuses", [])):
                        p["state"] = "decide"
                        self.event(f"mergeunfinished:{key}:{p['merges']}", PAIR, T.ev_mergeunfinished.format(
                            down=down, branch=self.branch(up), statuses=",".join(s.get("statuses", []))))
                        continue
                    p["state"] = "merged"
                    self.log(T.log_pair.format(key=key, state=T.st_merged))
                elif s and s["status"] == "finished":
                    p["state"] = "decide"
                    self.event(f"mergemissing:{key}:{p['merges']}", PAIR, T.ev_mergemissing.format(
                        down=down, branch=self.branch(up), sha=p["merge_sha"][:7], down_branch=self.branch(down)))
                # a dead merge session is its own event; its resolution moves this pair

    def merge_ready(self):
        """Merge pairs whose downstream has finished and is not running: open a merge task, or note it is
        already merged. Returns the keys that need a session."""
        need = []
        for key, up, down, kind in self.pairs():
            p = self.st["pairs"][key]
            if kind != "merge" or p["state"] != "ready":
                continue
            td = self.st["tasks"][down]
            if not td["finished"] or self.session_of(down)[0] or self.session_of(up)[0]:
                continue
            repo = self.repo_path(self.repo_of(down))
            if is_ancestor(repo, self.head(up), self.branch(down)):
                p["state"] = "merged"
                self.log(T.log_pair.format(key=key, state=T.st_held))
                continue
            need.append(key)
        return need

    # --- the queue ---
    def fill_seats(self):
        free = self.c("max_open", 3) - self.seats_taken()
        for name, s in list(self.st["sessions"].items()):
            if s["status"] == "relaunch" and free >= 1:
                s["status"] = "relaunched"
                new = self.launch(s["task"], s["kind"], s["pair"], resume=s.get("resume", True), relaunch=True)
                if s["kind"] == "merge":
                    self.st["pairs"][s["pair"]]["merge_session"] = new
                free -= 1
        for key in self.merge_ready():
            if free < 1:
                return
            p = self.st["pairs"][key]
            if any(q["state"] == "open" and q["down"] == p["down"] for q in self.st["pairs"].values()):
                continue  # merge_ready() saw them all ready at once; still one session per worktree
            p["merge_session"] = self.launch(p["down"], "merge", key)
            p["state"] = "open"
            free -= 1
        groups = sorted(self.contract_groups(), key=lambda g: self.order.index(g[0]))
        for group in groups:
            todo = [t for t in group if not self.st["tasks"][t]["launched"] and not self.st["tasks"][t]["dropped"]]
            if not todo:
                continue
            if not all(self.complete(a) for t in todo for a in self.task[t].get("after", [])):
                return  # a fix on the calling side reads the provider's fixed code, so it waits for it
            # validate() put every upstream's group before its downstream's, so taking groups strictly in order
            # never opens a downstream before its upstream
            if len(todo) > free:
                return  # strict order: a later task does not jump the queue
            for t in todo:
                self.launch(t, "main")
                free -= 1

    # --- one tick ---
    def tick(self):
        self.apply_resolutions()
        for name, s in list(self.live_sessions().items()):
            self.observe(name, s)
        now = self.io.now()
        if now - self.st["last_detect"] >= self.c("detect_seconds", 20):
            self.st["last_detect"] = now
            self.detect_all()
        self.advance()
        self.flush()
        self.fill_seats()
        self.save()

    def all_complete(self):
        return (all(self.complete(t) for t in self.order) and not self.live_sessions()
                and all(p["state"] in ("merged", "skipped", "sent") for p in self.st["pairs"].values()))

    def watch(self):
        try:
            self.validate()
            self.prepare()
            while True:
                self.tick()
                if self.new:
                    for code, eid, line in self.new:
                        print(f"EVENT {code} {eid} | {line}", flush=True)
                    return max(code for code, _e, _l in self.new)
                if self.all_complete():
                    print(T.complete, flush=True)
                    self.log(T.complete)
                    return DONE
                if not self.live_sessions():
                    line = T.ev_stuck.format(ids=", ".join(self.unresolved()) or "-")
                    print(f"EVENT {STUCK} stuck | {line}", flush=True)
                    self.log(f"EVENT {STUCK} stuck | {line}")
                    return STUCK
                self.io.sleep(self.c("poll_seconds", 5))
        except ToolError as e:
            for code, eid, ev in self.new:  # recorded as reported: print them now or they are never seen
                print(f"EVENT {code} {eid} | {ev}", flush=True)
            line = T.err.format(what=e)
            print(line, flush=True)
            self.log(line)
            return ERROR
        finally:
            self.save()

    # --- resolve ---
    def resolutions(self):
        f = self.dir / "resolutions.jsonl"
        return [json.loads(ln) for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()] if f.exists() else []

    def resolve(self, eid, choice):
        """Record the person's choice. Only appended here; the watcher applies it (a running one within a poll),
        so a choice made while it runs is never overwritten by its next save."""
        e = self.st["events"].get(eid)
        if not e or e["resolved"] is not None or e["code"] == PERSON:
            print(T.err_event.format(eid=eid), file=sys.stderr)
            return REFUSED
        kind = eid.partition(":")[0]
        if choice not in CHOICES.get(kind, ()):
            print(T.err_choice.format(eid=eid, choices=" | ".join(CHOICES.get(kind, ()))), file=sys.stderr)
            return REFUSED
        if any(r["eid"] == eid for r in self.resolutions()[self.st["resolutions_applied"]:]):
            print(T.err_pending.format(eid=eid), file=sys.stderr)
            return REFUSED
        with open(self.dir / "resolutions.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"eid": eid, "choice": choice, "at": self.io.now()}) + "\n")
        print(T.resolve_queued.format(eid=eid, choice=choice))
        return 0

    def apply_resolutions(self):
        rs = self.resolutions()
        for r in rs[self.st["resolutions_applied"]:]:
            self.apply_resolution(r["eid"], r["choice"])
        self.st["resolutions_applied"] = len(rs)

    def apply_resolution(self, eid, choice):
        e = self.st["events"].get(eid)
        if not e or e["resolved"] is not None:
            return
        kind, _, rest = eid.partition(":")
        target = rest.split(":")[0]
        if kind in SESSION_EVENTS:
            s = self.st["sessions"][target]
            if choice == "ack":
                s["unreadable"], s["fp_at"], s["dirty_ok"] = 0, self.io.now(), kind == "uncommitted"
            elif choice == "relaunch":
                s["status"], s["resume"] = "relaunch", kind == "dead"  # no checkpoint: nothing to resume
            elif s["kind"] == "merge":  # drop a merge task: the pair goes without it
                self.st["pairs"][s["pair"]]["state"] = "skipped"
                self.kill_if_live(s)
            else:
                self.st["tasks"][s["task"]]["dropped"] = True
                self.kill_if_live(s)
        elif kind == "verifyfile":
            self.st["verify_ok"][target] = rest.split(":")[1]
        else:
            p = self.st["pairs"][target]
            p["state"] = {"skip": "skipped", "retry": "ready", "proceed": "ready", "accept": "merged",
                          "merge": "wait" if kind == "inferred" else "ready"}[choice]
        e["resolved"] = choice
        self.log(T.log_resolved.format(eid=eid, choice=choice))

    def kill_if_live(self, s):
        if s["status"] == "open":
            self.kill(s["addr"])
            s["status"] = "dropped"

    # --- integrate (decision 4) ---
    def integrate(self):
        """Per repo: an integration worktree from the base, every committed task branch merged in topic order
        (upstream first), then the verify command. Conflicts are reported, never resolved here."""
        code = DONE
        for r, rc in self.cfg["repos"].items():
            tasks = [t for t in self.order if self.repo_of(t) == r and not self.st["tasks"][t]["dropped"]
                     and self.head(t) != self.st["tasks"][t]["base"]]
            if not tasks:
                continue
            repo = self.repo_path(r)
            wt = Path(rc.get("worktrees") or f"{rc['path']}-topic-{self.cfg['id']}") / "integrate"
            branch = f"topic/{self.cfg['id']}/integrate"
            if wt.exists():
                git(repo, "worktree", "remove", "--force", str(wt))
            git(repo, "worktree", "add", "-q", "-B", branch, str(wt), self.st["repos"][r]["base"])
            merged = []
            for t in tasks:
                p = git(wt, "merge", "-q", "--no-ff", "-m", f"topic {self.cfg['id']}: merge {t}", self.branch(t),
                        check=False)
                if p.returncode != 0:
                    files = out(wt, "diff", "--name-only", "--diff-filter=U").split()
                    git(wt, "merge", "--abort", check=False)
                    print(T.integrate_conflict.format(repo=r, branch=self.branch(t), files=", ".join(files)))
                    code = ATTENTION
                    break
                merged.append(t)
            else:
                try:
                    p = subprocess.run(rc["verify"], shell=True, cwd=wt, capture_output=True,
                                       timeout=rc.get("verify_timeout", 600))
                except subprocess.TimeoutExpired:
                    print(T.integrate_timeout.format(repo=r, seconds=rc.get("verify_timeout", 600), branch=branch,
                                                     where=wt.as_posix()))
                    code = ATTENTION
                    continue
                tail = "\n".join((p.stdout + p.stderr).decode(errors="replace").strip().splitlines()[-8:])
                if p.returncode == 0:
                    print(T.integrate_ok.format(repo=r, branches=", ".join(merged), branch=branch, where=wt.as_posix()))
                else:
                    print(T.integrate_fail.format(repo=r, branch=branch, where=wt.as_posix(), tail=tail))
                    code = ATTENTION
        return code

    def status(self):
        print(json.dumps({"tasks": self.st["tasks"], "pairs": self.st["pairs"],
                          "sessions": {n: {k: s[k] for k in ("task", "kind", "status", "blocked_n")}
                                       for n, s in self.st["sessions"].items()},
                          "unresolved": self.unresolved(), "messages": self.st["msg_count"]},
                         indent=1, ensure_ascii=False))
        return 0


def main(argv=None, io_=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["watch", "resolve", "status", "integrate"])
    ap.add_argument("topic_dir")
    ap.add_argument("rest", nargs="*")
    a = ap.parse_args(argv)
    w = Watcher(a.topic_dir, io_)
    if a.command == "watch":
        return w.watch()
    if a.command == "resolve":
        if len(a.rest) != 2:
            ap.error("resolve <topic-dir> <event-id> <choice>")
        return w.resolve(*a.rest)
    if a.command == "integrate":
        try:
            return w.integrate()
        except ToolError as e:
            print(T.err.format(what=e))
            return ERROR
    return w.status()


if __name__ == "__main__":
    sys.exit(main())
