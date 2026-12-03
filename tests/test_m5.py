"""M5 (design 7.6, section 13): the concurrent scheduler, with the fake harness and no model.

    parallel     several requirements run at once, never more than `config parallel` sessions
    held         two requirements on one file run one after the other, so the second never conflicts
    fuse         only steps that did something count: a requirement may wait while others run on
    D12          sessions run in threads, begun and ended in the main loop, each on its own connection
    D13          a failing goal check is reported in the run, not swallowed
    D14          Ctrl-C reaches every session through its cancel flag: harnesses and setsid'd
                 grandchildren die, sessions end as interrupted
    D15          a question on one task does not end its sibling's session
    D16          sessions running at once share one scan of the process table
    tokens       a session revokes the tokens of its own task only; a scheduler revokes all at start
    stalls       counted per task
    crash        a scheduler killed while several sessions run: the next one kills their harnesses
    abort        a person ending a requirement while its session runs: the session is cancelled

Run:  python3 -m unittest tests.test_m5 -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands import scheduler as sched  # noqa: E402
from freehands.adapters import base  # noqa: E402
from freehands.store import MAX_STALLS, Store  # noqa: E402
from tests import scenarios  # noqa: E402
from tests.test_flow import FlowCase, git  # noqa: E402
from tests.test_recovery import group_alive, wait_gone  # noqa: E402
from tests.test_rules import StoreCase  # noqa: E402

M = "fake:tests.test_m5:"


# --- scripted agents ----------------------------------------------------------------------------

def planner(agent) -> str:
    """Plans one task owning the file the requirement names (`FILE=name.py`)."""
    if agent.purpose != "plan":
        return scenarios.planner(agent)
    req = agent.call("get_requirement")["requirement"]["text"]
    name = req.split("FILE=", 1)[1].split()[0]
    return agent.call("create_task", title=f"write {name}", spec=f"Write {name}.", files=[name],
                      checks=[f"{name} exists.", f"{name} says done."], summary=f"我会写 {name}。")["task_id"]


def implementer(agent) -> str:
    """Takes FH_SLOW seconds, writes the task's files, submits."""
    task = agent.call("get_task")["task"]
    slow = dict(part.split(":") for part in os.environ.get("FH_SLOW_FOR", "").split(",") if part)
    time.sleep(float(next((slow[f] for f in task["files"] if f in slow), os.environ.get("FH_SLOW", "0"))))
    for name in task["files"]:
        agent.write(name, f"# {task['id']} done\n")
    agent.call("submit_change", summary="done")
    return "submitted"


def reviewer(agent) -> str:
    agent.call("get_task")
    agent.call("finish_review", verdict="approve")
    return "approved"


def sleeper(agent) -> str:
    """The first session of each task: records its process group in FH_MARKS/<task>, starts a grandchild
    in a session of its own (as dsh's shell does with setsid), and sleeps. A later session works."""
    task = agent.call("get_task")["task"]
    marks = os.environ["FH_MARKS"]
    mark = os.path.join(marks, task["id"])
    if os.path.exists(mark):
        return implementer(agent)
    child = subprocess.Popen(["sleep", "300"], start_new_session=True)
    with open(mark, "w") as f:
        json.dump({"pgid": os.getpgrp(), "grandchild": child.pid}, f)
    time.sleep(300)
    return "slept"


# --- helpers ------------------------------------------------------------------------------------

def requirement(name: str) -> str:
    return f"写一个文件。FILE={name}"


def intervals(store: Store, purposes=("implement", "review", "plan", "report", "ruling")) -> list[tuple[float, float]]:
    return [(s["started"], s["ended"]) for s in store.sessions() if s["purpose"] in purposes and s["ended"]]


def most_at_once(spans: list[tuple[float, float]]) -> int:
    events = sorted([(a, 1) for a, _ in spans] + [(b, -1) for _, b in spans])
    now = top = 0
    for _, step in events:
        now += step
        top = max(top, now)
    return top


class M5Flow(FlowCase):
    def init(self, **harness):
        super().init(planner=M + "planner", implementer=M + "implementer", reviewer=M + "reviewer")

    def submit_all(self, *names: str) -> None:
        for name in names:
            code, out = self.cli("submit", requirement(name))
            self.assertEqual(code, 0, out)

    def approve_all(self) -> None:
        for r in self.store().requirements():
            if r["status"] == "awaiting_approval":
                self.assertEqual(self.cli("approve", r["id"])[0], 0)


# ====================================================================================================
# requirements at once
# ====================================================================================================

class Parallel(M5Flow):
    def test_three_requirements_run_at_once_but_never_more_than_the_cap(self):
        self.cli("config", "parallel", "2")
        os.environ["FH_SLOW"] = "1.0"
        self.submit_all("a.py", "b.py", "c.py")
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual(most_at_once(intervals(self.store(), ("plan",))), 2)  # the planners too
        self.approve_all()
        started = time.time()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        store = self.store()
        self.assertEqual([r["status"] for r in store.requirements()], ["delivered"] * 3)
        work = [(a, b) for a, b in intervals(store, ("implement",)) if a >= started]
        self.assertEqual(most_at_once(work), 2, work)  # two implementers at once, the third waits for room
        self.assertEqual(most_at_once(intervals(store)), 2)
        self.assertLessEqual({"a.py", "b.py", "c.py"}, set(self.main_files()))
        self.assertLess(time.time() - started, 3 * 1.0 + 20)  # not one after the other with every step

    def test_each_requirement_reviews_in_a_worktree_of_its_own_and_it_goes_when_done(self):
        self.submit_all("a.py", "b.py")
        self.run_fh()
        self.approve_all()
        self.assertEqual(self.run_fh()[0], 0)
        for rid in ("R-1", "R-2"):
            self.assertFalse(os.path.exists(os.path.join(self.home, "worktrees", f"review-{rid}")), rid)


class Held(M5Flow):
    def test_two_requirements_on_one_file_go_one_after_the_other_and_never_conflict(self):
        os.environ["FH_SLOW"] = "0.5"
        self.submit_all("same.py", "same.py")
        self.run_fh()
        self.approve_all()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        self.assertIn("R-2 waits for R-1 to reach main", out)
        self.assertNotIn("git failed", out)
        store = self.store()
        self.assertEqual([r["status"] for r in store.requirements()], ["delivered", "delivered"])
        self.assertEqual(store.decisions(), [])
        t1_first = store.latest_change("T-1")["sha"]
        self.assertEqual(subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", t1_first,
                                         self.branch("T-2")]).returncode, 0, "T-2 did not start from T-1's work")

    def test_a_task_waiting_for_a_person_holds_nothing_up(self):
        self.store().set_config("harness.implementer", "fake:tests.test_flow:implementer_waits_on_t1")
        self.store().set_config("harness.planner", "fake:tests.scenarios:planner")
        self.store().set_config("harness.reviewer", "fake:tests.scenarios:reviewer")
        self.cli("submit", scenarios.REQUIREMENT)
        self.cli("submit", "第二个需求：同样的分页函数，再做一遍。")
        self.run_fh()
        self.approve_all()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        self.assertEqual([r["status"] for r in self.store().requirements()], ["approved", "delivered"])


class PausedWhileOthersRun(M5Flow):
    def test_a_paused_reviewer_is_said_once_while_another_requirement_works_on(self):
        os.environ["FH_SLOW_FOR"] = "b.py:6"
        self.submit_all("a.py", "b.py")
        self.run_fh()
        self.approve_all()
        store = self.store()
        store.db.execute("INSERT INTO quota_pauses (harness, until, error, streak, capped, decision_id, since, role) "
                         "VALUES (?, ?, 'usage limit', 1, 0, NULL, ?, 'reviewer')",
                         (store.config("harness.reviewer"), time.time() + 3600, time.time()))
        code, out = self.run_fh()
        self.assertEqual(code, 5, out)
        said = [line for line in out.splitlines() if "is paused" in line and "other work goes on" in line]
        self.assertEqual(len(said), 2, out)  # once for each requirement that reached its review, not every round
        self.assertEqual(len({line.split()[1] for line in said}), 1)
        self.assertEqual(self.store().task("T-2")["status"], "in_review", "the other requirement worked on")


class StopFromAnotherThread(M5Flow):
    def test_a_stop_request_winds_every_session_down(self):
        os.environ["FH_SLOW"] = "60"
        self.submit_all("a.py", "b.py")
        self.run_fh()
        self.approve_all()
        made, caught = [], []

        def run():
            store = Store(os.path.join(self.home, "freehands.db"))  # in the thread that uses it
            s = sched.Scheduler(store, sched.Paths(self.home, store.config("repo")), out=io.StringIO())
            made.append(s)
            try:
                s.run()
            except BaseException as e:  # noqa: BLE001
                caught.append(e)
            finally:
                store.close()
        t = threading.Thread(target=run)
        t.start()
        deadline = time.time() + 20
        while len([x for x in self.store().sessions() if x["purpose"] == "implement"]) < 2 and time.time() < deadline:
            time.sleep(0.1)
        made[0].stop.set()
        t.join(30)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(caught[0], sched.Stopped)
        work = [x for x in self.store().sessions() if x["purpose"] == "implement"]
        self.assertEqual(len(work), 2)
        for x in work:
            self.assertIn("interrupted", x["error"])
            self.assertIsNotNone(x["ended"])


class Fuse(M5Flow):
    def test_a_requirement_waiting_for_a_person_does_not_blow_the_fuse_while_another_runs(self):
        os.environ["FH_SLOW"] = "1.5"  # many rounds of the loop while R-2 works
        self.submit_all("a.py")
        self.run_fh()  # R-1 waits for its plan to be approved, and stays so
        self.submit_all("b.py")
        self.run_fh()
        self.assertEqual(self.cli("approve", "R-2")[0], 0)
        code, out = self.cli("run", "--max-steps", "12")
        self.assertEqual(code, 3, out)
        self.assertNotIn("step fuse", out)
        self.assertEqual(self.store().requirement("R-2")["status"], "delivered")
        self.assertEqual(out.count("needs approval"), 1, "a wait is told once, not every round")


# ====================================================================================================
# the four rules threads brought (D12-D15) and the shared scan (D16)
# ====================================================================================================

class GoalErrors(unittest.TestCase):
    def test_a_failing_goal_check_is_reported_once_per_kind(self):
        launch = base.Launch(cwd="/", prompt="p", mcp_env={}, role="implementer", purpose="implement", writable=True,
                             goal=lambda: 1 / 0)
        self.assertFalse(launch.reached())
        self.assertFalse(launch.reached())
        self.assertEqual(launch.goal_errors, ["goal check failed: ZeroDivisionError: division by zero"])


class GoalErrorsInARun(M5Flow):
    def test_the_scheduler_puts_goal_errors_in_the_run_report(self):
        self.submit_all("a.py")
        self.run_fh()
        self.approve_all()
        store = self.store()
        paths = sched.Paths(self.home, store.config("repo"))
        s = sched.Scheduler(store, paths, out=open(os.devnull, "w"))
        self.addCleanup(s.out.close)
        s.goal = lambda rid, tid, purpose: (lambda: (_ for _ in ()).throw(RuntimeError("wrong connection")))
        store.act(*sched.SYS, "start_work", task_id="T-1")
        os.environ["FH_SLOW"] = "0"
        run = s.session("R-1", "T-1", "implementer", "implement", s.task_tree("T-1"), writable=True)
        self.assertIn("goal check failed: RuntimeError: wrong connection", run.error)


class TwoTasks(StoreCase):
    """A requirement with two tasks, made by hand: v0.1's rules allow one, M6 brings more."""

    def setUp(self):
        super().setUp()
        self.rid, self.t1 = self.approved()
        self.s.db.execute("INSERT INTO tasks (id, requirement_id, title, spec, files, status, round_limit) "
                          "VALUES ('T-2', ?, 'part 2', 'write it', '[\"g.py\"]', 'todo', 4)", (self.rid,))
        for c in ("C-90", "C-91"):
            self.s.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?, 'T-2', 'x', 'planner')", (c,))
        self.t2 = "T-2"
        for tid in (self.t1, self.t2):
            self.do("system", "start_work", task_id=tid)
        self.paths = sched.Paths(self.tmp)
        self.paths.db = self.path
        self.sched = sched.Scheduler(self.s, self.paths, out=open(os.devnull, "w"))
        self.addCleanup(self.sched.out.close)

    def begin(self, tid):
        return self.do("system", "begin_session", requirement_id=self.rid, task_id=tid, agent="dsh",
                       role="implementer", purpose="implement")

    def end(self, token):
        return self.do("system", "end_session", requirement_id=self.rid, token=token, ok=True)

    def test_a_question_on_one_task_does_not_end_its_siblings_session(self):
        goal1 = self.sched.goal(self.rid, self.t1, "implement")
        goal2 = self.sched.goal(self.rid, self.t2, "implement")
        self.do("system", "escalate", task_id=self.t1, question="git 出了问题", options=["重试"])
        self.assertTrue(goal1())
        self.assertFalse(goal2(), "a sibling's question ended this session")
        self.choose(self.rid, "resume")
        self.assertFalse(goal1())
        # A note that waits for the planner ends the session of its own task, and of no other (design 5.12).
        self.do("implementer", "leave_note", task_id=self.t1, kind="ruling", text="哪种分页？")
        self.assertTrue(goal1())
        self.assertFalse(goal2(), "a sibling's note ended this session")
        self.do("planner", "escalate", requirement_id=self.rid, question="整个需求要先停吗？", options=["继续", "先停"])
        self.assertTrue(goal1() and goal2(), "a question on the requirement itself ends every session")

    def test_a_session_revokes_its_own_tasks_tokens_only(self):
        first = self.begin(self.t1)["token"]
        sibling = self.begin(self.t2)["token"]
        self.assertTrue(self.s.act_session(first, "get_task"))  # still valid
        again = self.begin(self.t1)
        self.assertEqual(self.s.act_session(sibling, "get_task")["task"]["id"], self.t2)
        with self.assertRaisesRegex(Exception, "revoked"):
            self.s.act_session(first, "get_task")
        self.assertTrue(again["token"])

    def test_a_scheduler_starting_revokes_every_token_and_reaps_every_unended_session(self):
        t1 = self.begin(self.t1)["token"]
        t2 = self.begin(self.t2)["token"]
        self.do("system", "set_session_process", requirement_id=self.rid, token=t1, pgid=11111, proc_start="x")
        self.do("system", "set_session_process", requirement_id=self.rid, token=t2, pgid=22222, proc_start="y")
        self.s.db.execute("UPDATE sessions SET valid = 0 WHERE token = ?", (t2,))  # revoked by a person's abort
        revoked = self.do("system", "revoke_sessions")["revoked"]
        self.assertEqual(sorted(s["pgid"] for s in revoked), [11111, 22222])  # by "not ended", not "valid"
        for token in (t1, t2):
            with self.assertRaisesRegex(Exception, "revoked"):
                self.s.act_session(token, "get_task")

    def test_no_progress_is_counted_per_task(self):
        for _ in range(MAX_STALLS - 1):
            self.end(self.begin(self.t1)["token"])  # T-1 goes nowhere
            moving = self.begin(self.t2)["token"]  # T-2 moves in between
            self.s.act_session(moving, "submit_change", summary="done")
            self.do("system", "record_change", task_id=self.t2, sha=f"s{time.time_ns()}", author="dsh")
            self.end(moving)
        self.assertEqual(self.s.stalls(self.rid, self.t1), MAX_STALLS - 1)
        ended = self.end(self.begin(self.t1)["token"])
        self.assertEqual(ended["stalls"], MAX_STALLS)
        (note,) = self.s.memos(self.rid)
        self.assertEqual((note["id"], note["task_id"], note["topic"]), (ended["noted"], self.t1, "stalled"),
                         "the note is about the task that went nowhere")
        self.assertEqual((self.s.task(self.t1)["status"], self.s.task(self.t2)["status"]), ("noted", "in_review"))
        self.assertIsNone(self.s.open_decision(self.rid), "the planner decides, not the person (v0.12)")


    def test_an_unended_session_is_reaped_once_not_at_every_start(self):
        token = self.begin(self.t1)["token"]
        self.do("system", "set_session_process", requirement_id=self.rid, token=token, pgid=33333, proc_start="z")
        self.assertEqual([s["pgid"] for s in self.do("system", "revoke_sessions")["revoked"]], [33333])
        self.assertEqual(self.do("system", "revoke_sessions")["revoked"], [], "weeks later the pgid may be another's")
        self.assertIsNone(self.s._one("SELECT ended FROM sessions WHERE token = ?", token)["ended"])

    def test_no_session_starts_on_a_requirement_a_person_ended(self):
        self.do("system", "escalate", requirement_id=self.rid, question="要继续吗？", options=["继续"])
        self.choose(self.rid, "abort")
        with self.assertRaisesRegex(Exception, "finished"):
            self.begin(self.t1)

    def test_a_question_on_the_requirement_counts_as_progress_for_a_task_bound_session(self):
        token = self.begin(self.t1)["token"]
        self.s.act_session(token, "get_task")
        self.do("system", "escalate", requirement_id=self.rid, question="写报告前要问一句？", options=["好"])
        self.assertTrue(self.end(token)["progressed"])


class HeldOrder(StoreCase):
    def test_an_older_held_task_goes_before_a_newer_one_once_their_blocker_merges(self):
        tasks = []
        for i in range(3):
            rid = self.submit(f"需求 {i}")
            tid = self.plan(rid, files=["a.py"])
            self.do("human", "approve_plan", requirement_id=rid)
            tasks.append(tid)
        t1, t2, t3 = tasks
        self.do("system", "start_work", task_id=t2)  # R-2 started first
        s = sched.Scheduler(self.s, sched.Paths(self.tmp), out=open(os.devnull, "w"))
        self.addCleanup(s.out.close)
        self.assertEqual(s.req_held_by("R-1"), "R-2")  # R-2 is in flight on the same file
        self.assertIn(s.req_held_by("R-3"), ("R-1", "R-2"))
        self.s.db.execute("UPDATE tasks SET status = 'merged' WHERE id = ?", (t2,))
        self.assertIsNone(s.req_held_by("R-1"), "the oldest goes")
        self.assertEqual(s.req_held_by("R-3"), "R-1", "the newer one waits for the older, not overtakes it")

    def test_at_the_fuse_a_requirement_may_still_wait(self):
        rid = self.submit()
        self.plan(rid)
        s = sched.Scheduler(self.s, sched.Paths(self.tmp), out=open(os.devnull, "w"))
        self.addCleanup(s.out.close)
        s.steps[rid] = 5
        self.assertEqual(s.drive(rid, 5), "wait")


class StopAll(unittest.TestCase):
    """Ending sessions on the way out, without a real harness."""

    def scheduler(self):
        tmp = tempfile.mkdtemp(prefix="fh-stop-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        store = Store(os.path.join(tmp, "db"))
        self.addCleanup(store.close)
        s = sched.Scheduler(store, sched.Paths(tmp), out=open(os.devnull, "w"))
        self.addCleanup(s.out.close)
        self.ended: list[tuple[str, bool]] = []
        return s

    def live(self, s, rid: str, seconds: float) -> sched.Live:
        live = sched.Live(rid, None, "implementer", "implement", f"tok-{rid}", "fake:x", "fake")

        def body():
            end = time.time() + seconds
            while time.time() < end and not live.cancel.is_set():
                time.sleep(0.02)
            live.run = base.Run("fake", True)
        live.thread = threading.Thread(target=body, daemon=True)
        live.thread.start()
        s.live[rid] = live
        return live

    def test_a_session_already_over_ends_as_it_is_and_the_rest_as_interrupted(self):
        s = self.scheduler()
        self.live(s, "R-1", 0)
        self.live(s, "R-2", 30)
        time.sleep(0.2)
        s.finish = lambda live, interrupted=False: self.ended.append((live.rid, interrupted))
        s.stop_all()
        self.assertEqual(sorted(self.ended), [("R-1", False), ("R-2", True)])
        self.assertEqual(s.live, {})

    def test_an_interrupt_while_one_is_being_ended_does_not_lose_it(self):
        s = self.scheduler()
        self.live(s, "R-1", 30)
        self.live(s, "R-2", 30)
        hits = []

        def finish(live, interrupted=False):
            hits.append(live.rid)
            if len(hits) == 1:
                raise SystemExit(143)  # a SIGTERM lands while the first is being ended
            self.ended.append((live.rid, interrupted))
        s.finish = finish
        s.stop_all()
        self.assertEqual(sorted(r for r, _ in self.ended), ["R-1", "R-2"], "a session was dropped unended")
        self.assertEqual(s.live, {})


class SharedScan(unittest.TestCase):
    def test_three_sessions_polling_cost_no_more_than_one_and_a_half(self):
        def count(families: int, seconds: float = 2.0) -> int:
            procs = [subprocess.Popen(["sleep", "30"], start_new_session=True) for _ in range(families)]
            try:
                fams = [base.Family(p.pid) for p in procs]
                before = base._SCAN["count"]
                stop = time.time() + seconds

                def poll(f):
                    while time.time() < stop:
                        f.poll(fresh=False)
                        time.sleep(base.POLL_S)
                threads = [threading.Thread(target=poll, args=(f,)) for f in fams]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                return base._SCAN["count"] - before
            finally:
                for p in procs:
                    p.kill()
                    p.wait()
        one, three = count(1), count(3)
        self.assertLessEqual(three, one * 1.5 + 1, (one, three))


# ====================================================================================================
# signals, crashes and a person ending a requirement, with a real scheduler process
# ====================================================================================================

class Processes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-m5-")
        self.home = os.path.join(self.tmp, "home")
        self.marks = os.path.join(self.tmp, "marks")
        os.makedirs(self.marks)
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for proc in self.procs:
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)
        for mark in self.read_marks().values():
            for kill, target in ((os.killpg, mark["pgid"]), (os.kill, mark["grandchild"])):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    kill(target, signal.SIGKILL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FREEHANDS_", "FH_"))}
        env.update(PYTHONPATH=ROOT, FH_MARKS=self.marks, FREEHANDS_OWN_GROUP="1")
        return env

    def cli(self, *args) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "freehands", "--home", self.home, *args], cwd=ROOT,
                              env=self.env(), capture_output=True, text=True, timeout=60)

    def prepare(self, *names: str) -> None:
        self.assertEqual(self.cli("init", "--planner", M + "planner", "--implementer", M + "sleeper",
                                  "--reviewer", M + "reviewer").returncode, 0)
        for name in names:
            self.cli("submit", requirement(name))
        self.assertEqual(self.cli("run").returncode, 3)
        for i in range(len(names)):
            self.assertEqual(self.cli("approve", f"R-{i + 1}").returncode, 0)

    def start(self) -> tuple[subprocess.Popen, str]:
        log = os.path.join(self.tmp, f"run-{len(self.procs)}.log")
        with open(log, "w") as out:
            proc = subprocess.Popen([sys.executable, "-u", "-m", "freehands", "--home", self.home, "run"], cwd=ROOT,
                                    env=self.env(), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        self.procs.append(proc)
        return proc, log

    def read_marks(self) -> dict:
        marks = {}
        for name in os.listdir(self.marks) if os.path.isdir(self.marks) else []:
            with open(os.path.join(self.marks, name)) as f:
                marks[name] = json.load(f)
        return marks

    def wait_marks(self, n: int, proc: subprocess.Popen) -> dict:
        deadline = time.time() + 30
        while len(self.read_marks()) < n and time.time() < deadline and proc.poll() is None:
            time.sleep(0.05)
        marks = self.read_marks()
        self.assertEqual(len(marks), n, "the sleeping implementers never all started")
        return marks

    def store(self) -> Store:
        store = Store(os.path.join(self.home, "freehands.db"))
        self.addCleanup(store.close)
        return store

    def test_ctrl_c_stops_every_session_and_what_it_started(self):
        self.prepare("a.py", "b.py")
        proc, log = self.start()
        marks = self.wait_marks(2, proc)
        os.kill(proc.pid, signal.SIGINT)
        code = proc.wait(timeout=15)
        self.assertIn(code, (130, -signal.SIGINT), read(log))
        for mark in marks.values():
            self.assertTrue(wait_gone(mark["pgid"], 5), "a harness outlived Ctrl-C")
            self.assertTrue(wait_gone_pid(mark["grandchild"], 5), "a setsid'd grandchild outlived Ctrl-C")
        work = [s for s in self.store().sessions() if s["purpose"] == "implement"]
        self.assertEqual(len(work), 2)
        for s in work:
            self.assertIsNotNone(s["ended"], "a session was left unended")
            self.assertIn("interrupted", s["error"])

    def test_a_scheduler_killed_with_sessions_running_is_cleaned_up_by_the_next_one(self):
        self.prepare("a.py", "b.py")
        proc, _ = self.start()
        marks = self.wait_marks(2, proc)
        os.kill(proc.pid, signal.SIGKILL)  # the scheduler alone: its harnesses live on
        proc.wait(timeout=10)
        time.sleep(0.2)
        for mark in marks.values():
            self.assertTrue(group_alive(mark["pgid"]))
        again, log = self.start()
        code = again.wait(timeout=60)
        out = read(log)
        self.assertEqual(code, 0, out)
        for mark in marks.values():
            self.assertIn(str(mark["pgid"]), out.split("killed leftover harness process groups:", 1)[1].split("\n")[0])
            self.assertTrue(wait_gone(mark["pgid"], 5))
        self.assertEqual([r["status"] for r in self.store().requirements()], ["delivered", "delivered"])

    def test_a_person_ending_a_requirement_while_its_session_runs_cancels_that_session(self):
        self.prepare("a.py", "b.py")
        proc, log = self.start()
        marks = self.wait_marks(2, proc)
        store = self.store()
        # A question that does not stop the work: the account question (design 8.6), raised by hand.
        store.db.execute("BEGIN IMMEDIATE")
        did = store._raise_account("R-1", "fake", "reviewer", "insufficient balance")
        store.db.execute("COMMIT")
        store.act("human", "human", "answer_decision", decision_id=did, choice=1)  # 终止这个需求
        deadline = time.time() + 15
        while time.time() < deadline and group_alive(marks["T-1"]["pgid"]):
            time.sleep(0.1)
        self.assertFalse(group_alive(marks["T-1"]["pgid"]), "the ended requirement's harness still runs")
        self.assertTrue(group_alive(marks["T-2"]["pgid"]), "the other requirement's session was stopped too")
        os.kill(proc.pid, signal.SIGINT)
        proc.wait(timeout=15)
        first = [s for s in self.store().sessions("R-1") if s["purpose"] == "implement"][0]
        self.assertIn("interrupted", first["error"])
        self.assertEqual(self.store().requirement("R-1")["status"], "aborted")
        self.assertIn("token was revoked", read(log))


def read(path: str) -> str:
    with open(path) as f:
        return f.read()


def wait_gone_pid(pid: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            return True
        time.sleep(0.05)
    return False


if __name__ == "__main__":
    unittest.main()
