"""topic-routine watcher: runs a topic's task-routine sessions in herdr terminals and coordinates them.

usage: topic_watch.py watch     <topic-dir>
       topic_watch.py resolve   <topic-dir> <event-id> <choice>
       topic_watch.py status    <topic-dir>
       topic_watch.py integrate <topic-dir>

`watch` loops until something needs the master or a person, then prints why and exits with a code:
  0  topic complete (every task finished or dropped, every pair settled) -> run `integrate`
  10 a person is owed an answer (a session is blocked, or asked in prose) -> tell the person, restart `watch`
  11 a session problem (ended unfinished, checkpoint unreadable, stalled) -> ask the person, `resolve`, restart
  12 a pair needs a decision (upstream without a commit, unfinished upstream, merge task did not merge,
     a conflicting pair nobody paired) -> ask the person, `resolve`, restart
  13 nothing runs and nothing can start until an earlier event is resolved -> `resolve`, restart
  20 tool or configuration error (hc, herdr, git, the verify command) -> stop coordinating, tell the person
  1 and 2 are Python's own (crash, bad arguments): the watcher died, it did not decide anything.
An event is reported once; restarting does not report it again. Everything it does goes to <topic-dir>/events.log.
For 11 and 12, restart `watch` at once so the other sessions stay coordinated; `resolve` only appends the
person's choice to <topic-dir>/resolutions.jsonl and the watcher applies it (a running one within a poll).
`resolve` exits 4 when the event or the choice is not valid. `integrate` exits 14 when a merge conflicts, verify
fails or times out.

The files it reads and writes are described in ../references/topic-format.md.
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
    """Every word this script prints or sends. The Korean variant differs from this file here and nowhere else."""
    ev_blocked = "{task} ({name}) is waiting for a person ({kind}): {msg} -- answer it in its herdr tab"
    ev_prose = ("{task} ({name}) stopped with a question asked in prose (checkpoint pending_stop: {prompt}) "
                "-- answer it in its herdr tab")
    ev_dead = "{task} ({name}) ended before finishing (exit {code}, checkpoint: {verdict}) -- choices: relaunch | drop"
    ev_nocheckpoint = ("{task} ({name}) ended and wrote no checkpoint after it started (exit {code}) "
                       "-- choices: relaunch | drop")
    ev_unreadable = "{task} ({name}): checkpoint unreadable for {n} polls: {path} -- choices: ack | drop"
    ev_stalled = ("{task} ({name}) has not finished and nothing changed for {minutes} min "
                  "(checkpoint, HEAD, files, turn) -- choices: ack | drop")
    ev_uncommitted = ("{task} ({name}) finished but left uncommitted changes: {files} -- the person decides what "
                      "happens to them -- choices: ack (handled, end it) | drop")
    ev_verifyfile = ("{task} changed {files}, which the approved verify command runs; the watcher stopped running "
                     "verify on merges with it -- show the person the change -- choices: ack (approved)")
    ev_mergeunfinished = ("the merge task in {down} merged {branch} but ended {statuses} -- choices: accept | retry")
    ev_nocommit = "upstream {up} finished without a commit; {down} has nothing to take from it -- choices: skip"
    ev_unfinished = "upstream {up} committed but ended {statuses} -- choices: proceed | skip"
    ev_mergemissing = ("the merge task in {down} ended but {branch}@{sha} is not in {down_branch} "
                       "-- choices: retry | skip")
    ev_inferred = ("{up} and {down} share a repo, were not paired, and conflict ({kind}); facts went to {down}. "
                   "Giving {down} a merge task needs the person's approval -- choices: merge | skip")
    ev_stuck = "nothing runs and nothing can start until these are resolved: {ids}"
    complete = "topic complete: every task finished or dropped, every pair settled -- next: integrate"
    err = "ERROR {what} -- coordination stopped; tell the person"
    err_hc = "hc {cmd} failed (exit {code}, {kind}): {text}"
    err_herdr = "herdr-app do {cmd} failed (exit {code}): {text}"
    err_git = "git {args} failed (exit {code}): {text}"
    err_config = "topic.json: {problem}"
    err_untrusted = "Claude Code has not trusted these repos yet (open Claude once in each and answer the trust dialog): {paths}"
    err_baseline = ("the verify command fails on {repo}'s base commit in a scratch copy, so every pair would read as "
                    "conflicting -- fix it, or set semantic_check false for that repo:\n{tail}")
    err_verify_timeout = "the verify command of {repo} ran past {seconds} s in a scratch copy"
    err_choice = "{eid}: choice must be one of {choices}"
    err_event = "no unresolved event {eid}"
    err_pending = "{eid} already has a choice waiting to be applied"
    resolve_queued = "{eid}: {choice} recorded; a running watcher applies it within one poll, otherwise the next start"
    p_case = "task ids must differ in more than case (terminal names, branches and folders on Windows do not)"
    p_max_open = "max_open must be a whole number of at least 1"
    p_branch = "branch {branch} already exists for a task this topic has not started -- an old topic with the same id?"
    rule_read = "You may also read, never write: {paths}."
    p_id = "id must be 1-10 of a-z 0-9"
    p_auto = "auto must be true or false, chosen by the person (decision 6)"
    p_verify = "repos.{repo}.verify missing (the person approves it at topic start)"
    p_path = "repos.{repo}.path is not a folder"
    p_task_id = "task id {task!r} must be 1-8 of A-Z a-z 0-9"
    p_task_repo = "task {task}: unknown repo {repo!r}"
    p_task_text = "task {task}: text file {text!r} not found"
    p_after = "task {task}: after {after!r} must name a task listed before it"
    p_unique = "task ids must be unique and at least one"
    p_pair = "pair {up}>{down}: unknown or same task"
    p_order = ("pair {up}>{down}: same repo, so {up} (with its contract partners) must come before {down} "
               "(with its contract partners) in tasks: the queue opens upstreams first")
    p_cycle = "pairs form a cycle (each calls the other): ask the person which side provides"
    p_group = "contract group {group} needs more seats than max_open"
    st_dropped = "skipped (a task was dropped)"
    st_no_caller = "skipped (the caller is not running)"
    st_held = "merged (already held)"
    st_merged = "merged"
    gone = "ended"
    log_launch = "launch {name} ({kind}) for {task} in {where}"
    log_finished = "{name} finished ({statuses}); session ended"
    log_held = "{what} for {name} held: it is waiting for a person"
    log_sent = "message #{n} sent to {name} ({what})"
    log_dropped_msg = "{what} for {name} dropped: the session is gone ({kind})"
    log_detect = "detect {a}/{b}: {kind} {files}"
    log_pair = "pair {key}: {state}"
    log_resolved = "{eid} resolved: {choice}"
    log_side_fails = "detect {a}/{b}: merged verify fails, but so does one side alone -- not a conflict"
    log_recovered = "{eid} closed: recovered"
    log_blocked_end = "{name} answered"
    log_start = "watch started ({open} open, {queued} queued)"
    integrate_ok = "{repo}: {branches} merged into {branch} at {where}; verify passed"
    integrate_conflict = "{repo}: merging {branch} conflicts in {files} -- give it to a task, do not resolve here"
    integrate_fail = "{repo}: verify fails on {branch} at {where}:\n{tail}"
    integrate_timeout = "{repo}: verify ran past {seconds} s on {branch} at {where}"
    # --- text that goes to the sessions ---
    kind_textual = "the merge has textual conflicts"
    kind_semantic = "it merges without conflicts but the tests fail"
    detail_textual = "Conflicting files: {files}"
    detail_semantic = "End of the merged test run:\n{tail}"
    msg_conflict = ("Merging the current state of {up}, another task running in parallel, with your work: {kind}.\n"
                    "{detail}\n{up}'s full task text (rules included):\n{text}\n"
                    "What {up} has changed so far (diff from its start commit, tests excluded):\n```diff\n{diff}\n```\n"
                    "The final merge order is {up}, then your work. Make {up}'s interface and **rules** hold for your "
                    "functions too.")
    msg_relay = ("Current change of the linked task {src} (repo `{repo}`), diff from its start commit, tests excluded:\n"
                 "```diff\n{diff}\n```\nMake the parts where the two tasks meet agree (API path, request and response "
                 "shape, the rules of both sides).")
    msg_final = ("The linked task {up} (repo `{repo}`) finished and committed. Its final change (tests excluded):\n"
                 "```diff\n{diff}\n```\nThis is {up}'s final API. (A notice of fact, not an approval.)")
    clipped = "... ({n} lines omitted)"
    rules = "Rules:"
    rule_folder = ("This folder ({where}) is the working repo. Do not read or write files outside it. Exception: "
                   "the task-routine skill files and its state folder (below).")
    rule_verify = "The verify command is `{verify}`."
    rule_branch = "Do not switch branches or push."
    rule_state = ("task-routine's state folder is `{state}` (the same as the environment variable `TASK_ROUTINE_DIR`). "
                  "Read and write config and the decision log there. Do not read or write `~/.claude/task-routine`.")
    rule_linked = "Full text of the linked task {other} (repo `{repo}`, being done in parallel by someone else):"
    rule_mediated_same = ("Messages starting with `[master]` may arrive while you work. They are facts about another "
                          "task running in parallel in the same repo. Read them and fit your work to them.")
    rule_mediated_cross = ("Messages starting with `[master]` may arrive while you work. They are facts about a linked "
                           "task running in parallel in another repo. Read them and fit your work to them.")
    merge_item = "Merge the result of upstream {up} and apply {up}'s rules"
    merge_lines = ("Upstream task {up} finished and committed to branch `{branch}`. This item merges that result into "
                   "this branch (`{down_branch}`) --\n"
                   "a task the person assigned to this pair, and the way is `git merge {branch}` (commit {sha}).\n"
                   "Resolve conflicts so that the requirements and rules of both {up} and this branch's own work ({down}) "
                   "survive. In particular, make {up}'s rules hold for the functions {down} added.\n\n"
                   "{up}'s full task text:")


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
