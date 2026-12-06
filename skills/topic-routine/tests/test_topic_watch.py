"""Tests for scripts/topic_watch.py with a fake hc/herdr and real git.

Run: python -m pytest -q tests  (from the skill folder). Each test builds throwaway repos under pytest's tmp_path.
Where a behaviour has two directions (finished vs not, held vs sent, merged vs not) the tests here check both, and
failure inputs (unreadable checkpoint, hc errors, bad config) are checked to end in their own exit code. Which
decisions the suite actually pins down is what tests/mutate.py measures: each of its mutants must fail it.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import topic_watch as tw  # noqa: E402

PY = sys.executable.replace("\\", "/")


class FakeIo:
    """hc, herdr, the clock and the trust record, in memory."""

    def __init__(self, trusted):
        self.t = time.time()
        self.terms, self.n, self.sent, self.killed, self.trust = {}, 0, [], [], set(trusted)
        self.get_error = self.send_error = self.kill_error = self.get_error_for = None
        self.foreign = []
        self.sleeps = 0
        self.refuse_blocked = True  # real hc refuses to paste into a blocked program unless --force

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps += 1
        if self.sleeps > 50:
            raise AssertionError("watch() kept looping: the scenario never produced an exit")
        self.t += seconds

    def trusted(self):
        return self.trust

    def herdr(self, cmd, args):
        self.n += 1
        return {"tab": f"tb{self.n}", "space": "sp", "terminal": f"sh{self.n}"}

    def find(self, ref):
        return next((t for a, t in self.terms.items() if ref in (a, t["name"])), None)

    @staticmethod
    def err(code, kind):
        return code, "", json.dumps({"error": {"kind": kind, "message": kind}})

    def hc(self, *args):
        if "--json" in args[2:]:  # real hc: after `run`'s argv, --json is passed to the program
            raise AssertionError(f"--json not right after the subcommand: {args}")
        cmd, rest = args[0], [a for a in args[1:] if a != "--json"]
        if cmd == "run":
            name, cwd = rest[rest.index("--name") + 1], rest[rest.index("--cwd") + 1]
            self.n += 1
            addr = f"t{self.n}"
            self.terms[addr] = {"address": addr, "name": name, "cwd": cwd, "state": "live", "turn": 0,
                                "status": {"state": "working"}, "exit_code": None, "argv": rest}
            return 0, json.dumps({"address": addr, "name": name}), ""
        if cmd == "ls":
            terms = [{"name": t["name"], "state": t["state"]} for t in self.terms.values()] + self.foreign
            return 0, json.dumps({"terminals": terms}), ""
        if cmd == "get":
            t = self.find(rest[0])
            if self.get_error and (self.get_error_for is None or (t and t["name"] == self.get_error_for)):
                return self.err(5, self.get_error)
            return (0, json.dumps(t), "") if t else self.err(3, "not_found")
        if cmd == "send":
            if self.send_error:
                return self.err(7, self.send_error)
            t = self.find(rest[0])
            if not t:
                return self.err(3, "not_found")
            if t["state"] != "live":
                return self.err(11, "finished")
            if t["status"]["state"] == "blocked" and self.refuse_blocked:
                return self.err(9, "blocked")
            self.sent.append((t["name"], rest[1]))
            return 0, "{}", ""
        if cmd == "kill":
            if self.kill_error:
                return self.err(6, self.kill_error)
            t = self.find(rest[0])
            if t:
                t["state"] = "finished"
                self.killed.append(t["name"])
            return 0, "{}", ""
        raise AssertionError(f"unexpected hc {args}")

    # --- what a session does, as the watcher sees it ---
    def status(self, name, state, kind=None, turn=1):
        t = self.find(name)
        t["status"], t["turn"] = {"state": state, "kind": kind, "msg": "q?"}, turn

    def exit(self, name, code=1):
        t = self.find(name)
        t["state"], t["exit_code"] = "finished", code


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def make_repo(path):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "t")
    git(path, "config", "user.email", "t@example.invalid")
    (path / "base.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "seed")


def make_topic(tmp, tasks, pairs=(), max_open=3, semantic=False, verify=None, auto=True, stall=15, extra=None):
    """tasks: [(id, repo)]; pairs: [(up, down)]. Returns (topic dir, FakeIo)."""
    repos = {}
    for _t, r in tasks:
        if r not in repos:
            make_repo(tmp / r)
            repos[r] = {"path": (tmp / r).as_posix(), "verify": verify or f'"{PY}" -c "pass"',
                        "semantic_check": semantic}
    topic = tmp / "topic"
    (topic / "tasks").mkdir(parents=True)
    for t, _r in tasks:
        (topic / "tasks" / f"{t}.md").write_text(f"Do {t}.\n- rule of {t}\n", encoding="utf-8")
    cfg = {"version": 1, "id": "x1", "auto": auto, "max_open": max_open, "stall_minutes": stall,
           "repos": repos, "tasks": [{"id": t, "repo": r, "text": f"tasks/{t}.md", **(extra or {}).get(t, {})}
                                     for t, r in tasks],
           "pairs": [{"up": u, "down": d} for u, d in pairs]}
    (topic / "topic.json").write_text(json.dumps(cfg), encoding="utf-8")
    trusted = {(tmp / r).resolve().as_posix().lower() for r in repos}
    return topic, FakeIo(trusted)


def started(topic, io):
    w = tw.Watcher(topic, io)
    w.validate()
    w.prepare()
    return w


def name(task, suffix=""):
    return f"tpx1-{task.lower()}{suffix}"


def checkpoint(w, task, statuses=("done",), stop=None, held=(), run="20261206T0000Z-abc", at=None, raw=None):
    d = w.state_dir(task) / "proj-12345678"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"run-{run}.json"
    body = raw if raw is not None else json.dumps(
        {"version": 1, "units": [{"id": f"u{i}", "status": s} for i, s in enumerate(statuses)],
         "pending_stop": stop, "pending_completions": list(held)})
    p.write_text(body, encoding="utf-8")
    t = w.io.now() + 0.001 if at is None else at
    os.utime(p, (t, t))
    return p


def commit(w, task, fname, text):
    wt = w.worktree(task)
    (wt / fname).write_text(text, encoding="utf-8")
    git(wt, "add", fname)
    git(wt, "commit", "-q", "-m", f"{task} {fname}")


def finish(w, task, suffix="", **kw):
    """The session writes a finished checkpoint and its turn ends."""
    checkpoint(w, task, **kw)
    w.io.status(name(task, suffix), "done")


def ticks(w, n=1):
    for _ in range(n):
        w.tick()


# --- judge(): the definition of "finished" ----------------------------------------------
def test_judge_finished_and_each_reason_it_is_not(tmp_path):
    d = tmp_path / "s" / "slug"
    d.mkdir(parents=True)

    def write(units, stop=None, held=()):
        p = d / "run-a.json"
        p.write_text(json.dumps({"units": [{"status": s} for s in units], "pending_stop": stop,
                                 "pending_completions": list(held)}), encoding="utf-8")
        return tw.judge(tmp_path / "s", 0)[0]

    assert write(["done", "capped", "skipped", "unverified"]) == "finished"
    assert write(["done", "pending"]) == "running"
    assert write(["done"], held=[{"task": "x"}]) == "running"
    assert write(["done"], stop={"prompt": "H4-security"}) == "waiting"
    assert write(["pending"], stop={"prompt": "H4-security"}) == "waiting"


@pytest.mark.parametrize("raw", ["{not json", json.dumps({"units": [{"status": "done"}], "pending_completions": []}),
                                 json.dumps({"units": [{"status": "weird"}], "pending_stop": None,
                                             "pending_completions": []}),
                                 json.dumps({"units": [], "pending_stop": None, "pending_completions": []}),
                                 json.dumps({"units": [{"status": "done"}], "pending_stop": None,
                                             "pending_completions": {}})])
def test_judge_unreadable_fails_closed(tmp_path, raw):
    d = tmp_path / "slug"
    d.mkdir()
    (d / "run-a.json").write_text(raw, encoding="utf-8")
    assert tw.judge(tmp_path, 0)[0] == "unreadable"


def test_judge_takes_newest_by_mtime_not_by_name_and_ignores_files_before_start(tmp_path):
    d = tmp_path / "slug"
    d.mkdir()
    old, new = d / "run-20991231T0000Z-zzz.json", d / "run-20000101T0000Z-aaa.json"
    old.write_text(json.dumps({"units": [{"status": "pending"}], "pending_stop": None, "pending_completions": []}))
    new.write_text(json.dumps({"units": [{"status": "done"}], "pending_stop": None, "pending_completions": []}))
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    assert tw.judge(tmp_path, 0)[0] == "finished"  # the larger name is older
    os.utime(old, (3000, 3000))
    assert tw.judge(tmp_path, 0)[0] == "running"
    assert tw.judge(tmp_path, 3001)[0] == "none"  # both written before the session started


# --- seats and the queue ----------------------------------------------------------------
def test_seats_cap_and_count_from_herdr(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app"), ("T3", "app"), ("T4", "app")])
    io.foreign = [{"name": "someone-else", "state": "live"}, {"name": "tpx1-ghost", "state": "finished"}]
    w = started(topic, io)
    ticks(w)
    assert sorted(t["name"] for t in io.terms.values()) == [name("T1"), name("T2"), name("T3")]
    finish(w, "T1")
    ticks(w, 2)
    assert name("T1") in io.killed and name("T4") in [t["name"] for t in io.terms.values()]


def test_a_live_terminal_with_the_topic_prefix_takes_a_seat_even_if_not_ours(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app"), ("T3", "app")])
    io.foreign = [{"name": "tpx1-manual", "state": "live"}]
    w = started(topic, io)
    ticks(w)
    assert sorted(t["name"] for t in io.terms.values()) == [name("T1"), name("T2")]


def test_contract_pair_takes_two_seats_together_and_nobody_jumps_the_queue(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "a"), ("T2", "a"), ("T3", "b"), ("T4", "a")], pairs=[("T2", "T3")],
                           max_open=2)
    io.foreign = [{"name": "tpx1-manual", "state": "live"}]  # one seat taken from the start
    w = started(topic, io)
    ticks(w)
    assert [t["name"] for t in io.terms.values()] == [name("T1")]  # T2+T3 need 2, only 0 left; T4 waits behind them
    finish(w, "T1")
    io.foreign = []
    ticks(w, 2)
    assert {t["name"] for t in io.terms.values() if t["state"] == "live"} == {name("T2"), name("T3")}


def test_upstream_after_downstream_in_order_is_a_config_error(tmp_path):
    topic, io = make_topic(tmp_path, [("T2", "app"), ("T1", "app")], pairs=[("T1", "T2")])
    assert tw.Watcher(topic, io).watch() == tw.ERROR


def test_upstream_behind_a_contract_group_holding_its_downstream_is_a_config_error(tmp_path):
    """X-D are a contract pair (start together, at X's place); U>D is a merge pair. U after X would leave the
    group waiting on U and U waiting behind the group: nothing would ever start."""
    topic, io = make_topic(tmp_path, [("X", "b"), ("U", "a"), ("D", "a")], pairs=[("X", "D"), ("U", "D")])
    assert tw.Watcher(topic, io).watch() == tw.ERROR
    topic2, io2 = make_topic(tmp_path / "ok", [("U", "a"), ("X", "b"), ("D", "a")], pairs=[("X", "D"), ("U", "D")])
    w = started(topic2, io2)
    ticks(w)
    assert {t["name"] for t in io2.terms.values()} == {name("U"), name("X"), name("D")}


def test_cycle_is_a_config_error(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "a"), ("T2", "b")], pairs=[("T1", "T2"), ("T2", "T1")])
    assert tw.Watcher(topic, io).watch() == tw.ERROR


def test_untrusted_repo_is_an_error_before_anything_starts(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    io.trust = set()
    assert tw.Watcher(topic, io).watch() == tw.ERROR
    assert io.terms == {}


def test_auto_must_be_chosen(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")], auto=None)
    assert tw.Watcher(topic, io).watch() == tw.ERROR


def test_paths_handed_to_sessions_are_absolute(tmp_path, monkeypatch):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    monkeypatch.chdir(tmp_path)
    w = tw.Watcher("topic", io)  # the topic folder given relative to where the watcher runs
    w.validate()
    w.prepare()
    ticks(w)
    argv = io.find(name("T1"))["argv"]
    state = json.loads(argv[argv.index("--settings") + 1])["env"]["TASK_ROUTINE_DIR"]
    assert Path(state).is_absolute() and Path(state) == (tmp_path / "topic" / "state" / "T1").resolve()


def test_launch_brief_and_command(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")], auto=False)
    w = started(topic, io)
    ticks(w)
    argv = io.find(name("T1"))["argv"]
    assert argv[-1] == "/task-routine --source=TODO.md"  # no --auto: the person did not choose it
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5" and argv[argv.index("--effort") + 1] == "medium"
    assert json.loads(argv[argv.index("--settings") + 1])["env"]["TASK_ROUTINE_DIR"] == w.state_dir("T1").as_posix()
    todo = (w.worktree("T1") / "TODO.md").read_text(encoding="utf-8")
    assert todo.startswith("- [ ] Do T1.") and "rule of T1" in todo
    cfg = json.loads((w.state_dir("T1") / "config.json").read_text(encoding="utf-8"))
    assert cfg["verify"]["command"] == w.cfg["repos"]["app"]["verify"]
    assert subprocess.run(["git", "status", "--porcelain"], cwd=w.worktree("T1"), capture_output=True,
                          text=True).stdout == ""  # TODO.md is ignored


# --- finishing and ending sessions --------------------------------------------------------
def test_finished_session_is_ended_only_after_two_settled_polls_and_never_while_blocked(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    checkpoint(w, "T1")
    io.status(name("T1"), "blocked", kind="question")
    ticks(w, 3)
    assert name("T1") not in io.killed  # a question outside the cycle leaves no trace in the checkpoint
    assert any(k.startswith("blocked:") for k in w.st["events"])
    io.status(name("T1"), "done")
    ticks(w)
    assert name("T1") not in io.killed
    ticks(w)
    assert name("T1") in io.killed and w.st["tasks"]["T1"]["finished"]


def test_running_checkpoint_is_not_ended(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    finish(w, "T1", statuses=("done", "pending"))
    ticks(w, 3)
    assert name("T1") not in io.killed


def test_an_old_checkpoint_in_the_same_state_folder_does_not_finish_a_new_session(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    checkpoint(w, "T1", at=io.now() - 100)  # left by an earlier session
    ticks(w)
    io.status(name("T1"), "done")
    ticks(w, 3)
    assert name("T1") not in io.killed


def test_blocked_is_reported_once_per_episode_across_restarts(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    io.status(name("T1"), "blocked", kind="question")
    assert tw.Watcher(topic, io).watch() == tw.PERSON
    io.sleeps = 0
    io.status(name("T1"), "blocked", kind="question")
    w2 = tw.Watcher(topic, io)
    w2.validate()
    w2.prepare()
    ticks(w2)
    assert w2.new == []  # the same question, already reported
    io.status(name("T1"), "working")
    ticks(w2)
    io.status(name("T1"), "blocked", kind="permission")
    ticks(w2)
    assert [code for code, _e, _l in w2.new] == [tw.PERSON]  # a new question
    assert w2.st["events"][f"blocked:{name('T1')}:1"]["resolved"] == "answered"


def test_question_asked_in_prose_is_reported(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    finish(w, "T1", statuses=("pending",), stop={"prompt": "H4-security", "unit": "t1", "options": ["a", "b"]})
    ticks(w)
    assert w.new == []  # one settled poll is not yet "stopped"
    ticks(w)
    assert [code for code, _e, _l in w.new] == [tw.PERSON]


def test_open_question_is_reported_as_blocked_not_as_prose(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    checkpoint(w, "T1", statuses=("pending",), stop={"prompt": "H4-security", "unit": "t1", "options": ["a"]})
    io.status(name("T1"), "blocked", kind="question")
    ticks(w, 3)
    assert [e for _c, e, _l in w.new] == [f"blocked:{name('T1')}:1"]


def test_dead_and_no_checkpoint_and_relaunch(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")])
    w = started(topic, io)
    ticks(w)
    checkpoint(w, "T1", statuses=("pending",))
    io.exit(name("T1"))
    io.exit(name("T2"))
    ticks(w)
    assert {e for e in w.st["events"]} == {f"dead:{name('T1')}", f"nocheckpoint:{name('T2')}"}
    assert w.resolve(f"dead:{name('T1')}", "relaunch") == 0
    ticks(w)
    r = io.find(name("T1", "-r1"))
    assert r and r["argv"][-1] == "/task-routine --source=TODO.md --resume --auto"


def test_unreadable_checkpoint_while_alive_needs_three_polls(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    checkpoint(w, "T1", raw="{half written")
    ticks(w, 2)
    assert w.new == []
    ticks(w)
    assert [code for code, _e, _l in w.new] == [tw.SESSION]


def test_stalled_after_stall_minutes_and_ack_resets(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")], stall=1)
    w = started(topic, io)
    ticks(w)
    finish(w, "T1", statuses=("pending",))
    ticks(w)
    io.t += 30
    ticks(w)
    assert w.new == []
    io.t += 31
    ticks(w)
    eid = next(k for k in w.st["events"] if k.startswith("stalled:"))
    assert w.resolve(eid, "ack") == 0
    w.new = []
    ticks(w)
    assert w.new == []
    io.t += 61
    ticks(w)
    assert [e for _c, e, _l in w.new if e.startswith("stalled:")]  # still stuck after the ack: said again


def test_no_stall_while_a_question_is_open(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")], stall=1)
    w = started(topic, io)
    ticks(w)
    checkpoint(w, "T1", statuses=("pending",))
    io.status(name("T1"), "blocked", kind="question")
    ticks(w)
    io.t += 600
    ticks(w)
    assert not any(k.startswith("stalled:") for k in w.st["events"])


def test_hc_get_failure_is_a_tool_error(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    io.get_error = "unavailable"
    assert tw.Watcher(topic, io).watch() == tw.ERROR


# --- messages: prefix, hold, re-check -------------------------------------------------------
def conflicting(tmp_path, pairs=(("T1", "T2"),)):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")], pairs=pairs)
    w = started(topic, io)
    ticks(w)
    for task, word in (("T1", "uno"), ("T2", "eins")):
        (w.worktree(task) / "base.txt").write_text(f"{word}\ntwo\nthree\n", encoding="utf-8")
    io.t += 20
    return w, io


def test_conflict_message_goes_downstream_with_prefix_rules_and_diff(tmp_path):
    w, io = conflicting(tmp_path)
    ticks(w)
    assert [n for n, _m in io.sent] == [name("T2")]
    text = io.sent[0][1]
    assert text.startswith("[master] ") and "rule of T1" in text and "+uno" in text and "base.txt" in text


def test_message_is_held_while_blocked_and_sent_after(tmp_path):
    w, io = conflicting(tmp_path)
    io.status(name("T2"), "blocked", kind="question")
    ticks(w)
    assert io.sent == [] and len(w.st["outbox"]) == 1
    io.status(name("T2"), "working")
    ticks(w)
    assert len(io.sent) == 1 and w.st["outbox"] == {}


def test_status_is_asked_again_right_before_sending(tmp_path):
    """The poll can be seconds old. With hc's own refusal switched off, only the re-check stands in the way."""
    w, io = conflicting(tmp_path)
    io.refuse_blocked = False
    real_flush = w.flush

    def flush_after_question_opens():
        io.status(name("T2"), "blocked", kind="question")  # opened after observe(), before the send
        real_flush()
    w.flush = flush_after_question_opens
    ticks(w)
    assert io.sent == [] and len(w.st["outbox"]) == 1


def test_question_opening_between_check_and_send_holds_the_message(tmp_path):
    """hc refuses the paste: that refusal is a hold, not a tool error."""
    w, io = conflicting(tmp_path)
    real_get = w.get

    def flush_with_late_question():
        def get_then_block(addr):
            j = real_get(addr)
            io.status(name("T2"), "blocked", kind="question")  # opens right after the re-check
            return j
        w.get = get_then_block
        try:
            real_flush()
        finally:
            w.get = real_get
    real_flush = w.flush
    w.flush = flush_with_late_question
    ticks(w)
    assert io.sent == [] and len(w.st["outbox"]) == 1


def test_send_failure_other_than_blocked_is_a_tool_error(tmp_path):
    w, io = conflicting(tmp_path)
    w.save()
    io.send_error = "unavailable"
    assert tw.Watcher(w.dir, io).watch() == tw.ERROR


def test_unpaired_conflict_sends_facts_and_asks_before_a_merge_task(tmp_path):
    w, io = conflicting(tmp_path, pairs=())
    ticks(w)
    assert [code for code, _e, _l in w.new] == [tw.PAIR] and "inferred:T1>T2" in w.st["events"]
    assert [n for n, _m in io.sent] == [name("T2")]


def test_semantic_conflict_and_baseline(tmp_path):
    verify = f'"{PY}" -c "import os,sys; sys.exit(1 if os.path.exists(\'a.txt\') and os.path.exists(\'b.txt\') else 0)"'
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")], pairs=[("T1", "T2")], semantic=True,
                           verify=verify)
    w = started(topic, io)
    ticks(w)
    (w.worktree("T1") / "a.txt").write_text("a", encoding="utf-8")
    (w.worktree("T2") / "b.txt").write_text("b", encoding="utf-8")
    io.t += 20
    ticks(w)
    assert len(io.sent) == 1 and "a.txt" in io.sent[0][1]


def test_verify_failing_on_the_base_is_an_error_not_a_conflict(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")], semantic=True, verify=f'"{PY}" -c "exit(1)"')
    assert tw.Watcher(topic, io).watch() == tw.ERROR
    assert io.terms == {}


# --- decision 1 (d): the merge is a task -----------------------------------------------------
def both_finished(tmp_path, t1_statuses=("done",), t1_commit=True):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")], pairs=[("T1", "T2")])
    w = started(topic, io)
    ticks(w)
    if t1_commit:
        commit(w, "T1", "a.txt", "a")
    commit(w, "T2", "b.txt", "b")
    finish(w, "T1", statuses=t1_statuses)
    finish(w, "T2")
    ticks(w, 2)
    return w, io


def test_merge_task_opens_after_both_finish_and_settles_when_merged(tmp_path):
    w, io = both_finished(tmp_path)
    m = io.find(name("T2", "-m1"))
    assert m and m["cwd"] == str(w.worktree("T2"))
    todo = (w.worktree("T2") / "TODO.md").read_text(encoding="utf-8")
    assert "git merge topic/x1/T1" in todo and "rule of T1" in todo
    git(w.worktree("T2"), "merge", "-q", "--no-edit", "topic/x1/T1")
    finish(w, "T2", suffix="-m1", run="20261206T0100Z-mmm")
    ticks(w, 2)
    assert w.st["pairs"]["T1>T2"]["state"] == "merged"
    w.save()
    assert tw.Watcher(w.dir, io).watch() == tw.DONE


def test_merge_task_that_did_not_merge_is_reported(tmp_path):
    w, io = both_finished(tmp_path)
    finish(w, "T2", suffix="-m1", run="20261206T0100Z-mmm")
    ticks(w, 2)
    assert [code for code, _e, _l in w.new] == [tw.PAIR] and any(k.startswith("mergemissing:") for k in w.new[0][1:2])
    assert w.resolve(w.new[0][1], "retry") == 0
    ticks(w)
    assert io.find(name("T2", "-m2"))


def test_upstream_without_commit_asks_then_stuck_until_resolved(tmp_path):
    w, io = both_finished(tmp_path, t1_commit=False)
    assert [e for _c, e, _l in w.new] == ["nocommit:T1>T2"]
    w.save()
    assert tw.Watcher(w.dir, io).watch() == tw.STUCK
    assert tw.Watcher(w.dir, io).resolve("nocommit:T1>T2", "merge") == tw.REFUSED  # not a choice for this event
    assert tw.Watcher(w.dir, io).resolve("nocommit:T1>T2", "skip") == 0
    assert tw.Watcher(w.dir, io).watch() == tw.DONE


def test_capped_upstream_with_commit_asks_and_merge_opens_the_task(tmp_path):
    w, io = both_finished(tmp_path, t1_statuses=("capped",))
    assert [e for _c, e, _l in w.new] == ["unfinished:T1>T2"]
    assert io.find(name("T2", "-m1")) is None
    assert w.resolve("unfinished:T1>T2", "proceed") == 0
    ticks(w)
    assert io.find(name("T2", "-m1"))


def test_downstream_already_holding_upstream_needs_no_merge_task(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")], pairs=[("T1", "T2")])
    w = started(topic, io)
    ticks(w)
    commit(w, "T1", "a.txt", "a")
    git(w.worktree("T2"), "merge", "-q", "--no-edit", "topic/x1/T1")
    finish(w, "T1")
    finish(w, "T2")
    ticks(w, 2)
    assert w.st["pairs"]["T1>T2"]["state"] == "merged" and io.find(name("T2", "-m1")) is None


def test_resolve_refuses_unknown_events_and_person_events(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    io.status(name("T1"), "blocked", kind="question")
    ticks(w)
    assert w.resolve("nope", "skip") == tw.REFUSED
    assert w.resolve(next(iter(w.st["events"])), "ack") == tw.REFUSED  # a person answers in the tab, not here


# --- contract pairs (decision 7, X2) -------------------------------------------------------
def test_contract_caller_is_held_until_the_final_notice(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "inv"), ("T2", "ord")], pairs=[("T1", "T2")])
    w = started(topic, io)
    ticks(w)
    commit(w, "T1", "api.txt", "GET /stock")
    finish(w, "T2")
    ticks(w, 3)
    assert name("T2") not in io.killed  # the provider has not finished
    finish(w, "T1")
    ticks(w, 2)
    final = [m for n, m in io.sent if n == name("T2") and "GET /stock" in m]
    assert final and all(m.startswith("[master] ") for _n, m in io.sent)
    assert w.st["pairs"]["T1>T2"]["state"] == "sent" and name("T2") not in io.killed  # it may answer the notice
    io.t += tw.SEND_QUIET
    ticks(w, 2)
    assert name("T2") in io.killed


def test_relay_sends_each_side_its_partners_diff(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "inv"), ("T2", "ord")], pairs=[("T1", "T2")])
    w = started(topic, io)
    ticks(w)
    (w.worktree("T1") / "api.txt").write_text("GET /stock\n", encoding="utf-8")
    (w.worktree("T2") / "call.txt").write_text("call GET /stock\n", encoding="utf-8")
    io.t += 20
    ticks(w)
    got = {n: m for n, m in io.sent}
    assert "+GET /stock" in got[name("T2")] and "+call GET /stock" in got[name("T1")]
    io.t += 20
    ticks(w)
    assert len(io.sent) == 2  # unchanged diffs are not sent again


# --- fix tasks (step 5): `from` a finished branch, `after` the provider's fix ----------------------
def test_fix_task_starts_from_a_branch_and_waits_for_its_provider(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "inv"), ("F1", "inv"), ("F2", "ord")],
                           extra={"F1": {"from": "main"}, "F2": {"after": ["F1"]}})
    git(tmp_path / "inv", "checkout", "-q", "-b", "done-work")
    (tmp_path / "inv" / "api.txt").write_text("v2", encoding="utf-8")
    git(tmp_path / "inv", "add", "-A")
    git(tmp_path / "inv", "commit", "-q", "-m", "work")
    git(tmp_path / "inv", "checkout", "-q", "main")
    cfg = json.loads((topic / "topic.json").read_text(encoding="utf-8"))
    cfg["tasks"][1]["from"] = "done-work"
    (topic / "topic.json").write_text(json.dumps(cfg), encoding="utf-8")
    w = started(topic, io)
    ticks(w)
    assert (w.worktree("F1") / "api.txt").read_text(encoding="utf-8") == "v2"
    assert io.find(name("F2")) is None  # its provider's fix has not finished
    finish(w, "F1")
    ticks(w, 2)
    assert io.find(name("F2"))


def test_after_must_point_backwards(tmp_path):
    topic, io = make_topic(tmp_path, [("F2", "ord"), ("F1", "inv")], extra={"F2": {"after": ["F1"]}})
    assert tw.Watcher(topic, io).watch() == tw.ERROR


# --- review findings (2026-12-06) --------------------------------------------------------------
def test_uncommitted_work_is_reported_and_the_session_kept(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    (w.worktree("T1") / "work.py").write_text("x = 1\n", encoding="utf-8")
    finish(w, "T1")
    ticks(w, 3)
    assert name("T1") not in io.killed and f"uncommitted:{name('T1')}" in w.st["events"]
    assert "work.py" in w.st["events"][f"uncommitted:{name('T1')}"]["line"]
    assert w.resolve(f"uncommitted:{name('T1')}", "ack") == 0
    ticks(w)
    assert name("T1") in io.killed


def test_events_recorded_before_a_tool_error_are_still_printed(tmp_path, capsys):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")])
    w = started(topic, io)
    ticks(w)
    w.save()
    io.status(name("T1"), "blocked", kind="question")
    io.get_error, io.get_error_for = "unavailable", name("T2")
    assert tw.Watcher(topic, io).watch() == tw.ERROR
    printed = capsys.readouterr().out
    assert f"EVENT 10 blocked:{name('T1')}:1" in printed and "ERROR" in printed


def test_resolve_while_the_watcher_runs_is_applied_not_overwritten(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")])
    w = started(topic, io)  # the running watcher
    ticks(w)
    io.exit(name("T1"))
    ticks(w)
    assert tw.Watcher(topic, io).resolve(f"nocheckpoint:{name('T1')}", "drop") == 0  # another process
    ticks(w)  # the running watcher saves after this tick
    st = json.loads((topic / "watch.json").read_text(encoding="utf-8"))
    assert st["tasks"]["T1"]["dropped"] and st["events"][f"nocheckpoint:{name('T1')}"]["resolved"] == "drop"
    assert tw.Watcher(topic, io).resolve(f"nocheckpoint:{name('T1')}", "drop") == tw.REFUSED  # once


def test_a_side_that_fails_alone_is_not_a_semantic_conflict(tmp_path):
    verify = (f'"{PY}" -c "import os,sys; sys.exit(1 if os.path.exists(\'red.txt\') or '
              f'(os.path.exists(\'a.txt\') and os.path.exists(\'b.txt\')) else 0)"')
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")], semantic=True, verify=verify)
    w = started(topic, io)
    ticks(w)
    (w.worktree("T1") / "red.txt").write_text("a test written before its code", encoding="utf-8")
    (w.worktree("T2") / "b.txt").write_text("b", encoding="utf-8")
    io.t += 20
    ticks(w)
    assert io.sent == [] and w.new == []


def test_verify_file_change_pauses_the_semantic_check_until_approved(tmp_path):
    verify = f'"{PY}" -c "import os,sys; sys.exit(1 if os.path.exists(\'a.txt\') and os.path.exists(\'b.txt\') else 0)"'
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")], pairs=[("T1", "T2")], semantic=True,
                           verify=verify)
    cfg = json.loads((topic / "topic.json").read_text(encoding="utf-8"))
    cfg["repos"]["app"]["verify_files"] = ["base.txt"]
    (topic / "topic.json").write_text(json.dumps(cfg), encoding="utf-8")
    w = started(topic, io)
    ticks(w)
    (w.worktree("T1") / "base.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    (w.worktree("T1") / "a.txt").write_text("a", encoding="utf-8")
    (w.worktree("T2") / "b.txt").write_text("b", encoding="utf-8")
    io.t += 20
    ticks(w)
    eid = next(e for _c, e, _l in w.new if e.startswith("verifyfile:T1:"))
    assert io.sent == []  # verify was not run on code nobody approved
    assert w.resolve(eid, "ack") == 0
    io.t += 20
    ticks(w)
    assert len(io.sent) == 1 and "a.txt" in io.sent[0][1]


def test_capped_merge_task_is_asked_before_it_counts_as_merged(tmp_path):
    w, io = both_finished(tmp_path)
    git(w.worktree("T2"), "merge", "-q", "--no-edit", "topic/x1/T1")
    finish(w, "T2", suffix="-m1", run="20261206T0100Z-mmm", statuses=("capped",))
    ticks(w, 2)
    eid = next(e for _c, e, _l in w.new if e.startswith("mergeunfinished:"))
    assert w.st["pairs"]["T1>T2"]["state"] == "decide"
    assert w.resolve(eid, "accept") == 0
    ticks(w)
    assert w.st["pairs"]["T1>T2"]["state"] == "merged"


def test_capped_contract_provider_is_asked_before_its_final_notice(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "inv"), ("T2", "ord")], pairs=[("T1", "T2")])
    w = started(topic, io)
    ticks(w)
    commit(w, "T1", "api.txt", "GET /stock")
    finish(w, "T1", statuses=("capped",))
    ticks(w, 2)
    assert "unfinished:T1>T2" in w.st["events"] and not any("GET /stock" in m for _n, m in io.sent)
    assert w.resolve("unfinished:T1>T2", "proceed") == 0
    ticks(w)
    assert any("GET /stock" in m for _n, m in io.sent)


def test_kill_failure_is_a_tool_error_not_a_finished_session(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    finish(w, "T1")
    w.save()
    io.kill_error = "unavailable"
    assert tw.Watcher(topic, io).watch() == tw.ERROR
    assert io.find(name("T1"))["state"] == "live"


def test_relaunch_without_a_checkpoint_starts_fresh(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    io.exit(name("T1"))
    ticks(w)
    assert w.resolve(f"nocheckpoint:{name('T1')}", "relaunch") == 0
    ticks(w)
    assert io.find(name("T1", "-r1"))["argv"][-1] == "/task-routine --source=TODO.md --auto"


def test_read_access_goes_into_the_brief(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")], extra={"T1": {"read": ["/peer/repo"]}})
    w = started(topic, io)
    ticks(w)
    assert "`/peer/repo`" in (w.worktree("T1") / "TODO.md").read_text(encoding="utf-8")


def test_message_waiting_for_a_finished_session_is_delivered_before_it_ends(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app")])
    w = started(topic, io)
    ticks(w)
    io.status(name("T1"), "blocked", kind="question")
    w.queue("k", name("T1"), "fact", "test", [])
    ticks(w)
    assert io.sent == []
    finish(w, "T1")
    ticks(w, 3)
    assert len(io.sent) == 1 and name("T1") not in io.killed  # sent, then SEND_QUIET keeps it
    io.t += tw.SEND_QUIET
    ticks(w, 2)
    assert name("T1") in io.killed


def test_conflict_messages_are_capped_and_not_repeated(tmp_path):
    w, io = conflicting(tmp_path)
    ticks(w)
    assert len(io.sent) == 1
    (w.worktree("T2") / "base.txt").write_text("zwei\ntwo\nthree\n", encoding="utf-8")  # same upstream state
    io.t += 20
    ticks(w)
    assert len(io.sent) == 1
    for word in ("dos", "tres", "cuatro", "cinco", "seis", "siete"):
        (w.worktree("T1") / "base.txt").write_text(f"{word}\ntwo\nthree\n", encoding="utf-8")
        io.t += 20
        ticks(w)
    assert len(io.sent) == tw.MAX_MSGS


def test_inferred_pair_approved_waits_like_a_declared_one(tmp_path):
    w, io = conflicting(tmp_path, pairs=())
    ticks(w)
    assert w.resolve("inferred:T1>T2", "merge") == 0
    ticks(w)
    assert w.st["pairs"]["T1>T2"]["state"] == "wait"


def test_finished_tasks_alone_are_not_compared(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")])
    w = started(topic, io)
    ticks(w)
    commit(w, "T1", "base.txt", "uno\ntwo\nthree\n")
    commit(w, "T2", "base.txt", "eins\ntwo\nthree\n")
    finish(w, "T1")
    finish(w, "T2")
    ticks(w, 2)
    io.t += 20
    ticks(w)
    assert not any(k.startswith("inferred:") for k in w.st["events"])  # integrate reports it instead


def test_one_merge_task_at_a_time_per_worktree(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app"), ("T3", "app")], pairs=[("T1", "T3"), ("T2", "T3")])
    w = started(topic, io)
    ticks(w)
    for t, f in (("T1", "a.txt"), ("T2", "b.txt"), ("T3", "c.txt")):
        commit(w, t, f, t)
        finish(w, t)
    ticks(w, 2)
    assert io.find(name("T3", "-m1")) and io.find(name("T3", "-m2")) is None


def test_drop_of_a_merge_task_ends_it_and_skips_the_pair(tmp_path):
    w, io = both_finished(tmp_path)
    finish(w, "T2", suffix="-m1", statuses=("pending",), run="20261206T0100Z-mmm")
    w.cfg["stall_minutes"] = 1
    ticks(w)
    io.t += 61
    ticks(w)
    eid = next(e for _c, e, _l in w.new if e.startswith("stalled:"))
    assert w.resolve(eid, "drop") == 0
    ticks(w)
    assert name("T2", "-m1") in io.killed and w.st["pairs"]["T1>T2"]["state"] == "skipped"


def test_contract_brief_carries_the_partner_text_and_relay_stops_after_final(tmp_path):
    topic, io = make_topic(tmp_path, [("T1", "inv"), ("T2", "ord")], pairs=[("T1", "T2")])
    w = started(topic, io)
    ticks(w)
    assert "rule of T1" in (w.worktree("T2") / "TODO.md").read_text(encoding="utf-8")
    commit(w, "T1", "api.txt", "GET /stock")
    finish(w, "T1")
    ticks(w, 2)
    assert w.st["pairs"]["T1>T2"]["state"] == "sent"
    n = len(io.sent)
    (w.worktree("T1") / "api.txt").write_text("GET /changed-after-final", encoding="utf-8")
    io.t += 20
    ticks(w)
    assert len(io.sent) == n


def test_integrate_reports_a_failing_verify(tmp_path, capsys):
    verify = f'"{PY}" -c "import os,sys; sys.exit(1 if os.path.exists(\'b.txt\') else 0)"'
    topic, io = make_topic(tmp_path, [("T1", "app"), ("T2", "app")], verify=verify)
    w = started(topic, io)
    ticks(w)
    commit(w, "T1", "a.txt", "a")
    commit(w, "T2", "b.txt", "b")
    w.save()
    assert tw.Watcher(topic, io).integrate() == tw.ATTENTION
    assert "verify" in capsys.readouterr().out


# --- integrate (decision 4) --------------------------------------------------------------------
def test_integrate_merges_upstream_first_and_reports_conflicts(tmp_path, capsys):
    w, io = both_finished(tmp_path)
    git(w.worktree("T2"), "merge", "-q", "--no-edit", "topic/x1/T1")
    w.save()
    assert tw.Watcher(w.dir, io).integrate() == tw.DONE
    wt = Path(w.cfg["repos"]["app"]["path"] + "-topic-x1") / "integrate"
    assert (wt / "a.txt").exists() and (wt / "b.txt").exists()
    w2, io2 = conflicting(tmp_path / "c")
    commit(w2, "T1", "base.txt", "uno\ntwo\nthree\n")
    commit(w2, "T2", "base.txt", "eins\ntwo\nthree\n")
    w2.save()
    assert tw.Watcher(w2.dir, io2).integrate() == tw.ATTENTION
    assert "base.txt" in capsys.readouterr().out
