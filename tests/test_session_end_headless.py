"""When a one-shot (headless) harness session is over (design 8.3, freehands/adapters/base.py).

A session ends when its goal is reached in the store, not when a turn ends. These tests drive
base.headless / run_once / Family / wait_background directly with stand-in harnesses (`sh -c ...`
or small Python scripts, no model), and the fake adapter end to end against a real store.

Every test checks that the processes it started are gone, and tearDown kills whatever is left.

Run:  python3 -m unittest tests.test_session_end_headless -v
"""

from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from freehands import gitops, prompts, scheduler  # noqa: E402
from freehands.adapters import base, fake  # noqa: E402
from freehands.adapters.base import Family, Launch, Run, headless, run_once, wait_background  # noqa: E402
from freehands.store import Store  # noqa: E402

NUDGE = "carry on"
REQ = "我需要一个分页函数 paginate(items, page, size)，页码从 1 开始，参数不合法时要报错。"
CHECKS = ["paginate returns the items of 1-based page `page`.", "paginate raises ValueError when page < 1."]
MODULE = "tests.test_session_end_headless"


# --- scenarios for the fake harness, used as "tests.test_session_end_headless:<name>" ----------

def _log(agent, **extra) -> None:
    entry = {"nudge": agent.nudge, "session": agent.session, "pid": os.getpid(), "t": time.time(), **extra}
    with open(os.path.join(agent.cwd, "log.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


BACKGROUND_JOB = ("import time; time.sleep(1.5)\n"
                  "open('result.txt.part', 'w').write('answer-42')\n"
                  "import os; os.replace('result.txt.part', 'result.txt')\n")


def planner_waits_for_background(agent) -> str:
    """First turn: start a job in the background and reply. Resumed: read what the job wrote, plan."""
    result = os.path.join(agent.cwd, "result.txt")
    _log(agent, result_exists=os.path.exists(result))
    if not agent.nudge:
        job = subprocess.Popen([sys.executable, "-c", BACKGROUND_JOB], cwd=agent.cwd, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(os.path.join(agent.cwd, "bg.pid"), "w") as f:
            f.write(str(job.pid))
        time.sleep(1.0)  # the reply comes a moment after the job starts, as an agent's would
        return "started the job; will look at its result"
    answer = agent.read("result.txt")
    agent.call("get_requirement")
    agent.call("create_task", title="paginate", spec=f"Write paginate(); the job said {answer}.",
               files=["pager.py"], checks=CHECKS)
    return f"planned with {answer}"


def planner_does_nothing(agent) -> str:
    _log(agent)
    return "I could not decide."


def planner_asks_then_lingers(agent) -> str:
    """Asks a person (the goal of any session), then keeps working a while before the turn ends."""
    _log(agent)
    agent.call("reply", kind="ask", text="页码从 0 还是 1 开始？")  # design 5.13: its turn in the conversation
    time.sleep(1.5)
    with open(os.path.join(agent.cwd, "after_goal.txt"), "w") as f:
        f.write("still ran")
    return "asked"


# --- helpers ------------------------------------------------------------------------------------

def emit(**event) -> str:
    """An sh command that prints one JSON event line."""
    return "echo " + shlex.quote(json.dumps(event))


def sh(script: str) -> list[str]:
    return ["sh", "-c", script]


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def parse(code: int, events: list[dict], stderr: str, timed_out: bool) -> Run:
    """A stand-in harness's events: session / text / tokens / tools, each optional."""
    run = Run("stand-in", code == 0 and not timed_out)
    for e in events:
        run.session = e.get("session", run.session)
        run.text = e.get("text", run.text)
        run.tokens_in += e.get("tin", 0)
        run.tokens_cached += e.get("tcached", 0)
        run.tokens_out += e.get("tout", 0)
        run.tools.extend((name, ok) for name, ok in e.get("tools", []))
    if timed_out:
        run.error = "cut off by FreeHands"
    elif code != 0:
        run.error = f"exit code {code}: {stderr[-300:]}"
    return run


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def ps_state(pid: int) -> str:
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                          env={**os.environ, "LC_ALL": "C"}).stdout.strip()


def is_gone(pid: int) -> bool:
    state = ps_state(pid)
    return state == "" or state.startswith("Z")  # a zombie is dead, only not yet reaped


def wait_gone(pid: int, within: float = 3.0) -> bool:
    end = time.time() + within
    while time.time() < end:
        if is_gone(pid):
            return True
        time.sleep(0.05)
    return is_gone(pid)


def group_gone(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    return False


def wait_for(check, within: float = 5.0) -> bool:
    end = time.time() + within
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())


class Case(unittest.TestCase):
    """A temp dir as the harness's cwd; every pid and process group started gets killed in tearDown."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fh-end-")
        self.pids: list[int] = []
        self.groups: list[int] = []
        self.procs: list[subprocess.Popen] = []
        self.resumes: list[dict] = []

    def tearDown(self):
        for name in os.listdir(self.dir):
            if name.endswith(".pid"):
                try:
                    self.pids.append(int(read(self.p(name)).strip()))
                except (OSError, ValueError):
                    pass
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        for pgid in self.groups:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if proc.stdout:
                proc.stdout.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def p(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def pid_file(self, name: str = "bg.pid", within: float = 3.0) -> int:
        self.assertTrue(wait_for(lambda: os.path.exists(self.p(name)) and read(self.p(name)).strip(), within),
                        f"{name} was never written")
        pid = int(read(self.p(name)).strip())
        self.pids.append(pid)
        return pid

    def goal(self) -> bool:
        return os.path.exists(self.p("goal"))

    def launch(self, **kw) -> Launch:
        defaults = dict(cwd=self.dir, prompt="go", mcp_env={}, role="implementer", purpose="implement",
                        writable=True, on_spawn=self.groups.append, goal=self.goal, nudge=NUDGE, max_nudges=2,
                        idle=0.5, stall=5, timeout=20)
        return Launch(**{**defaults, **kw})

    def resumer(self, *scripts: str, snapshot=None):
        """A resume(session, text) that records each call and runs the next script (the last one repeats)."""
        def resume(session: str, text: str) -> list[str]:
            entry = {"t": time.time(), "session": session, "text": text}
            if snapshot:
                entry.update(snapshot())
            self.resumes.append(entry)
            return sh(scripts[min(len(self.resumes), len(scripts)) - 1])
        return resume

    def headless(self, first: list[str], resume=None, launch: Launch | None = None, **kw) -> Run:
        return headless(launch or self.launch(**kw), "stand-in", first, resume, parse)

    def assert_gone(self, *pids: int) -> None:
        for pid in pids:
            self.assertTrue(wait_gone(pid), f"pid {pid} is still alive ({ps_state(pid)})")

    def assert_alive(self, pid: int) -> None:
        self.assertFalse(is_gone(pid), f"pid {pid} should still be running")


SESSION = emit(session="s1", text="first")
REACH = "touch goal; " + emit(text="done")


# --- the wait, then the nudge -------------------------------------------------------------------

class WaitThenNudge(Case):
    def test_a_turn_that_ends_with_sleep_running_waits_for_it_then_resumes_the_same_session(self):
        first = sh(f"(sleep 2; touch bg.done) >/dev/null 2>&1 & echo $! > bg.pid; {SESSION}; sleep 1")
        resume = self.resumer(REACH, snapshot=lambda: {"bg_done": os.path.exists(self.p("bg.done"))})
        run = self.headless(first, resume)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 1)
        self.assertEqual(len(self.resumes), 1)
        call = self.resumes[0]
        self.assertEqual((call["session"], call["text"]), ("s1", NUDGE), "the same session, with the nudge")
        self.assertTrue(call["bg_done"], "resumed only after the background job was done")
        finished = os.stat(self.p("bg.done")).st_mtime
        self.assertGreaterEqual(call["t"], finished - 0.05)
        self.assertLess(call["t"] - finished, 2.5, "resumed soon after the background job finished")
        self.assertEqual(run.text, "done")
        self.assertIn("nudged (1)", run.error)
        self.assert_gone(self.pid_file())

    def test_a_background_job_holding_the_harness_pipes_is_waited_for_too(self):
        first = sh(f"sleep 2 & echo $! > bg.pid; {SESSION}; sleep 1")  # stdout/stderr inherited by sleep
        resume = self.resumer(REACH, snapshot=lambda: {"bg_gone": is_gone(int(read(self.p("bg.pid"))))})
        run = self.headless(first, resume)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 1)
        self.assertTrue(self.resumes[0]["bg_gone"])
        self.assertEqual(run.text, "done")

    def test_a_job_started_by_a_shell_that_exits_at_once_is_waited_for(self):
        # How an agent's shell tool runs `cmd &`: a short-lived shell starts the job and returns at
        # once, the job is re-parented, and the harness carries on. The job is not detached: it stays
        # in the harness's process group (unlike the known setsid gap in design 8.3).
        first = sh(f"sh -c 'sleep 3 >/dev/null 2>&1 & echo $! > bg.pid'; {SESSION}; sleep 1.2")
        resume = self.resumer(REACH, snapshot=lambda: {"bg_gone": is_gone(int(read(self.p("bg.pid"))))})
        run = self.headless(first, resume)
        bg = self.pid_file()
        self.assertEqual(run.nudges, 1, run.error)
        self.assertTrue(self.resumes[0]["bg_gone"],
                        "resumed while the agent's `sleep 3 &` was still running: it was not waited for")
        self.assert_gone(bg)

    def test_the_goal_reached_by_the_background_job_ends_the_wait_without_a_nudge(self):
        first = sh(f"sh -c 'sleep 2; touch goal; exec sleep 30' >/dev/null 2>&1 & echo $! > bg.pid; {SESSION}; sleep 1")
        started = time.time()
        run = self.headless(first, self.resumer(REACH))
        self.assertEqual(self.resumes, [], "no nudge once the goal is reached")
        self.assertEqual(run.nudges, 0)
        self.assertTrue(run.ok, run.error)
        self.assertLess(time.time() - started, 6, "the wait stopped when the goal was reached, not after 30 s")
        self.assert_gone(self.pid_file())

    def test_nudges_are_capped_at_max_nudges(self):
        script = emit(session="s1", text="again")
        run = self.headless(sh(script), self.resumer(script), max_nudges=2)
        self.assertEqual(run.nudges, 2)
        self.assertEqual(len(self.resumes), 2)
        self.assertTrue(all(r["session"] == "s1" and r["text"] == NUDGE for r in self.resumes))
        self.assertIn("nudged (2)", run.error)
        self.assertNotIn("nudged (3)", run.error)

    def test_a_single_nudge_cap_is_respected(self):
        script = emit(session="s1")
        run = self.headless(sh(script), self.resumer(script), max_nudges=1)
        self.assertEqual((run.nudges, len(self.resumes)), (1, 1))

    def test_background_work_with_no_sign_of_life_is_nudged_anyway_with_a_note_and_killed_at_the_end(self):
        first = sh(f"sleep 30 >/dev/null 2>&1 & echo $! > bg.pid; {SESSION}; sleep 1")
        started = time.time()
        resume = self.resumer(REACH, snapshot=lambda: {"bg_gone": is_gone(int(read(self.p("bg.pid"))))})
        run = self.headless(first, resume, stall=1.5)
        bg = self.pid_file()
        self.assertEqual(len(self.resumes), 1)
        self.assertFalse(self.resumes[0]["bg_gone"], "nudged while it still ran")
        waited = self.resumes[0]["t"] - started
        self.assertGreater(waited, 2.0, "it waited for `stall` with no sign of life first")
        self.assertLess(waited, 6.0, "and no longer than about that")
        self.assertIn("background work still running but stuck", run.error)
        self.assertIn("nudging anyway", run.error)
        self.assertTrue(run.ok, run.error)
        self.assert_gone(bg)


# --- when no nudge is possible --------------------------------------------------------------------

class NoNudgeNoWait(Case):
    FIRST = f"sleep 5 >/dev/null 2>&1 & echo $! > bg.pid; {SESSION}; sleep 1"

    def check(self, run: Run, started: float) -> None:
        self.assertEqual(run.nudges, 0)
        self.assertEqual(self.resumes, [])
        self.assertLess(time.time() - started, 3.5, "did not wait for the 5 s background job")
        self.assert_gone(self.pid_file())

    def test_max_nudges_zero(self):
        started = time.time()
        self.check(self.headless(sh(self.FIRST), self.resumer(REACH), max_nudges=0), started)

    def test_no_session_id(self):
        started = time.time()
        first = f"sleep 5 >/dev/null 2>&1 & echo $! > bg.pid; {emit(text='no session')}; sleep 1"
        run = self.headless(sh(first), self.resumer(REACH))
        self.assertIsNone(run.session)
        self.check(run, started)

    def test_no_resume(self):
        started = time.time()
        self.check(self.headless(sh(self.FIRST), None), started)

    def test_no_nudge_text(self):
        started = time.time()
        self.check(self.headless(sh(self.FIRST), self.resumer(REACH), nudge=""), started)


# --- once the goal is reached --------------------------------------------------------------------

class GoalReached(Case):
    def test_the_turn_that_reached_the_goal_is_not_cut_off(self):
        first = sh(f"{SESSION}; touch goal; sleep 3; touch late.txt; " + emit(text="tidied up"))
        run = self.headless(first, self.resumer(REACH))
        self.assertTrue(os.path.exists(self.p("late.txt")), "the harness was killed before it finished by itself")
        self.assertEqual(run.text, "tidied up")
        self.assertEqual((run.nudges, self.resumes), (0, []))
        self.assertTrue(run.ok, run.error)

    def test_a_setsid_background_job_is_waited_for(self):
        harness = (
            "import json, subprocess, sys, time\n"
            "job = subprocess.Popen([sys.executable, '-c', \"import time; time.sleep(2); open('bg.done', 'w').close()\"],\n"
            "                       start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
            "                       stderr=subprocess.DEVNULL)\n"
            "open('bg.pid', 'w').write(str(job.pid))\n"
            "time.sleep(1)\n"
            "print(json.dumps({'session': 's1'}), flush=True)\n")
        pgids = {}

        def snapshot():
            return {"bg_done": os.path.exists(self.p("bg.done"))}

        def on_spawn(pid):
            self.groups.append(pid)
            pgids.setdefault("harness", pid)

        run = self.headless(py(harness), self.resumer(REACH, snapshot=snapshot), on_spawn=on_spawn)
        bg = self.pid_file()
        self.assertEqual(run.nudges, 1, run.error)
        self.assertTrue(self.resumes[0]["bg_done"], "the detached job was waited for before the nudge")
        self.assert_gone(bg)

    def test_a_setsid_job_still_running_at_the_end_is_killed(self):
        harness = (
            "import json, os, subprocess, sys, time\n"
            "job = subprocess.Popen(['sleep', '30'], start_new_session=True, stdin=subprocess.DEVNULL,\n"
            "                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "open('bg.pid', 'w').write(str(job.pid))\n"
            "open('bg.pgid', 'w').write(str(os.getpgid(job.pid)) + ' ' + str(os.getpgid(0)))\n"
            "time.sleep(1)\n"
            "open('goal', 'w').close()\n"
            "print(json.dumps({'session': 's1', 'text': 'submitted'}), flush=True)\n")
        run = self.headless(py(harness), self.resumer(REACH))
        bg = self.pid_file()
        job_group, harness_group = read(self.p("bg.pgid")).split()
        self.assertNotEqual(job_group, harness_group, "the job really left the harness's process group")
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 0)
        self.assert_gone(bg)

    def test_a_job_control_background_job_is_killed_at_the_end(self):
        # `set -m` gives the job its own process group; killing the harness's group would miss it.
        first = sh(f"set -m; sleep 30 >/dev/null 2>&1 & echo $! > bg.pid; sleep 1; touch goal; {SESSION}")
        run = self.headless(first, self.resumer(REACH))
        bg = self.pid_file()
        self.assertTrue(run.ok, run.error)
        self.assert_gone(bg)

    def test_a_dev_server_started_by_the_resumed_turn_is_killed_at_the_end(self):
        first = sh(SESSION)
        resumed = f"set -m; sleep 30 >/dev/null 2>&1 & echo $! > server.pid; sleep 1; {REACH}"
        run = self.headless(first, self.resumer(resumed))
        server = self.pid_file("server.pid")
        self.assertEqual(run.nudges, 1)
        self.assertTrue(run.ok, run.error)
        self.assert_gone(server)


# --- timeouts and interrupts ---------------------------------------------------------------------

class TimeoutsAndInterrupts(Case):
    def test_a_turn_running_past_the_session_timeout_is_stopped_and_everything_killed(self):
        first = sh(f"set -m; sleep 30 >/dev/null 2>&1 & echo $! > bg.pid; {SESSION}; sleep 30")
        started = time.time()
        run = self.headless(first, self.resumer(REACH), timeout=2)
        self.assertLess(time.time() - started, 6)
        self.assertFalse(run.ok)
        self.assertIn("timed out", run.error)
        self.assertEqual(self.resumes, [])
        self.assert_gone(self.pid_file(), self.groups[0])

    def test_a_timeout_while_waiting_for_background_work(self):
        first = sh(f"sleep 30 >/dev/null 2>&1 & echo $! > bg.pid; {SESSION}; sleep 1")
        started = time.time()
        run = self.headless(first, self.resumer(REACH), timeout=3, stall=30)
        elapsed = time.time() - started
        self.assertGreater(elapsed, 2.5)
        self.assertLess(elapsed, 7)
        self.assertFalse(run.ok)
        self.assertIn("timed out after 3s waiting for background work", run.error)
        self.assertEqual(self.resumes, [])
        self.assert_gone(self.pid_file())

    def interrupted(self, signum: int, handler, expected) -> None:
        first = sh(f"sleep 30 >/dev/null 2>&1 & echo $! > bg.pid; "
                   f"set -m; sleep 30 >/dev/null 2>&1 & echo $! > detached.pid; {SESSION}; sleep 1")
        old = signal.signal(signum, handler)
        timer = threading.Timer(2.0, lambda: os.kill(os.getpid(), signum))  # during the wait
        started = time.time()
        timer.start()
        try:
            with self.assertRaises(expected):
                self.headless(first, self.resumer(REACH), stall=30)
        finally:
            timer.cancel()
            signal.signal(signum, old)
        self.assertLess(time.time() - started, 6)
        self.assertEqual(self.resumes, [])
        self.assert_gone(self.pid_file(), self.pid_file("detached.pid"))
        self.assertTrue(wait_for(lambda: group_gone(self.groups[0]), 3), "the harness's process group is gone")

    def test_a_keyboard_interrupt_during_the_wait_kills_the_family_and_propagates(self):
        self.interrupted(signal.SIGINT, signal.default_int_handler, KeyboardInterrupt)

    def test_a_sigterm_handler_exit_during_the_wait_kills_the_family_and_propagates(self):
        self.interrupted(signal.SIGTERM, lambda *_: sys.exit(143), SystemExit)


# --- what counts as background work --------------------------------------------------------------

class WhatCounts(Case):
    def test_a_zombie_is_not_background_work(self):
        root = subprocess.Popen(py("import os, sys, time\n"
                                   "child = os.fork()\n"
                                   "if child == 0:\n    os._exit(0)\n"
                                   "print(child, flush=True)\n"
                                   "time.sleep(30)\n"),
                                stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.procs.append(root)
        zombie = int(root.stdout.readline())
        self.assertTrue(wait_for(lambda: ps_state(zombie).startswith("Z")), "the child became a zombie")
        family = Family(root.pid)
        self.assertIn(zombie, family.known, "the zombie is a known member")
        self.assertEqual(family.alive(), [root.pid])
        self.assertEqual(family.alive(exclude={root.pid}), [])
        started = time.time()
        self.assertTrue(wait_background(family, self.launch(), time.time() + 10, exclude={root.pid}))
        self.assertLess(time.time() - started, 2)
        family.kill()
        root.wait(timeout=5)

    def test_the_mcp_server_is_not_background_work_but_dies_with_the_session(self):
        fake_server = (f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(30)' "
                       f"{shlex.quote(base.SERVER)} >/dev/null 2>&1 & echo $! > server.pid")
        first = sh(f"{fake_server}; {SESSION}; sleep 1")
        started = time.time()
        run = self.headless(first, self.resumer(REACH))
        server = self.pid_file("server.pid")
        self.assertEqual(len(self.resumes), 1)
        self.assertLess(self.resumes[0]["t"] - started, 3.5, "the server was not waited for")
        self.assertTrue(run.ok, run.error)
        self.assert_gone(server)

    def test_the_same_process_under_another_path_is_waited_for(self):
        other = os.path.join(self.dir, "mcp_server.py")  # same name, not the ontology server
        open(other, "w").close()
        job = (f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(2)' {shlex.quote(other)} "
               ">/dev/null 2>&1 & echo $! > bg.pid")
        first = sh(f"{job}; {SESSION}; sleep 1")
        resume = self.resumer(REACH, snapshot=lambda: {"bg_gone": is_gone(int(read(self.p("bg.pid"))))})
        self.headless(first, resume)
        self.assertTrue(self.resumes[0]["bg_gone"])


# --- what a session adds up to ---------------------------------------------------------------------

class Absorb(Case):
    def test_tokens_tools_and_text_are_absorbed_across_invocations(self):
        first = emit(session="s1", text="first", tin=10, tcached=4, tout=3,
                     tools=[["get_task", True], ["submit_change", False]])
        second = emit(text="second", tin=5, tout=2, tools=[["submit_change", True]])
        third = emit(tin=1, tcached=1, tout=1) + "; touch goal"
        run = self.headless(sh(first), self.resumer(second, third), max_nudges=2)
        self.assertEqual(run.nudges, 2)
        self.assertEqual([r["session"] for r in self.resumes], ["s1", "s1"], "the session id is kept")
        self.assertEqual(run.session, "s1")
        self.assertEqual((run.tokens_in, run.tokens_cached, run.tokens_out), (16, 5, 6))
        self.assertEqual(run.tools, [("get_task", True), ("submit_change", False), ("submit_change", True)])
        self.assertEqual(run.text, "second", "the last non-empty text")
        self.assertTrue(run.ok, run.error)
        self.assertGreater(run.seconds, 0)

    def test_a_failed_resumed_invocation_makes_the_session_not_ok(self):
        run = self.headless(sh(SESSION), self.resumer("exit 3"), max_nudges=1)
        self.assertFalse(run.ok)
        self.assertIn("exit code 3", run.error)


# --- stuck, not slow ---------------------------------------------------------------------------------

def busy(seconds: float, then: str = "") -> str:
    """An sh command running a child that burns CPU for `seconds`, prints nothing, then runs `then` (Python)."""
    code = f"import time\nend = time.time() + {seconds}\nwhile time.time() < end: pass\n{then}"
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


class StuckNotSlow(Case):
    def test_no_hard_limit_by_default(self):
        launch = Launch(cwd=self.dir, prompt="go", mcp_env={}, role="implementer", purpose="implement", writable=True)
        self.assertEqual(launch.timeout, 0)
        self.assertEqual(launch.deadline(100.0), float("inf"))
        self.assertEqual(launch.stall, base.DEFAULT_STALL_S)
        self.assertEqual(self.launch(timeout=5).deadline(100.0), 105.0)

    def test_a_silent_idle_turn_is_stopped_as_stuck_and_everything_killed(self):
        first = sh(f"echo $$ > h.pid; sleep 30 >/dev/null 2>&1 & echo $! > bg.pid; {SESSION}; sleep 30")
        started = time.time()
        run = self.headless(first, self.resumer(REACH), stall=1.5, timeout=0)
        self.assertLess(time.time() - started, 6)
        self.assertFalse(run.ok)
        self.assertIn("stuck", run.error)
        self.assertNotIn("timed out", run.error)
        self.assertEqual(self.resumes, [], "a stuck turn is not resumed")
        self.assert_gone(self.pid_file("h.pid"), self.pid_file())

    def test_a_turn_that_keeps_printing_runs_well_past_stall(self):
        first = sh(f"{SESSION}; for i in 1 2 3 4 5 6 7 8; do echo .; sleep 0.5; done; {REACH}")
        started = time.time()
        run = self.headless(first, self.resumer(REACH), stall=1.5, timeout=0)
        self.assertGreater(time.time() - started, 3.5)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.text, "done")
        self.assertEqual(self.resumes, [])

    def test_a_silent_turn_busy_on_cpu_runs_well_past_stall(self):
        first = sh(f"{SESSION}; {busy(6)}; {REACH}")
        started = time.time()
        run = self.headless(first, self.resumer(REACH), stall=3, timeout=0)
        self.assertGreater(time.time() - started, 5.5)
        self.assertTrue(run.ok, run.error)
        self.assertNotIn("stuck", run.error)

    def test_background_work_busy_on_cpu_is_waited_for_past_stall(self):
        job = busy(6, "open('busy.done', 'w').close()")
        first = sh(f"{job} >/dev/null 2>&1 & echo $! > bg.pid; {SESSION}")
        resume = self.resumer(REACH, snapshot=lambda: {"done": os.path.exists(self.p("busy.done"))})
        run = self.headless(first, resume, stall=3, timeout=0)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(len(self.resumes), 1)
        self.assertTrue(self.resumes[0]["done"], "nudged only after the busy job finished")
        self.assertNotIn("nudging anyway", run.error)
        self.assert_gone(self.pid_file())

    def test_a_hard_timeout_still_applies_when_set(self):
        first = sh(f"{SESSION}; for i in $(seq 1 60); do echo .; sleep 0.2; done")
        started = time.time()
        run = self.headless(first, self.resumer(REACH), stall=30, timeout=2)
        self.assertLess(time.time() - started, 6)
        self.assertFalse(run.ok)
        self.assertIn("timed out after 2s", run.error)

    def test_cpu_time_as_ps_writes_it(self):
        self.assertEqual(base.cpu_seconds("0:00.46"), 0.46)
        self.assertAlmostEqual(base.cpu_seconds("135:32.77"), 8132.77)  # macOS: minutes past 60
        self.assertEqual(base.cpu_seconds("01:02:03"), 3723)  # Linux
        self.assertEqual(base.cpu_seconds("2-01:00:00"), 2 * 86400 + 3600)

    def test_cpu_ticks_too_small_to_count_never_add_up_across_signs_of_life(self):
        pulse = base.Pulse(stall=10)
        family = Family(os.getpid())
        pulse.watch(family)
        pulse.stalled()  # the first look takes the baseline
        family.cpu[-1] = 0.0  # a stand-in member that idles: 1.5 s of CPU, then 1.5 s more
        for tick in (1.5, 3.0):
            pulse.beat()  # output came meanwhile: CPU counts from here
            time.sleep(0.01)
            pulse.stalled()
            before = pulse.last
            family.cpu[-1] = tick
            time.sleep(0.01)
            pulse.stalled()
            self.assertEqual(pulse.last, before, f"{tick} s in all, 1.5 s since the last sign: not a sign")
        family.cpu[-1] = 3.0 + base.CPU_STEP
        pulse.stalled()
        self.assertGreater(pulse.last, before, "CPU_STEP since the last sign of life is one")


# --- alive, not progressing --------------------------------------------------------------------------

def chatter(seconds: float, every: float = 0.1, then: str = "", each: str = "") -> str:
    """An sh command that prints a line every `every` seconds for about `seconds`, running `each` per line."""
    n = max(1, int(seconds / every))
    return f"i=0; while [ $i -lt {n} ]; do i=$((i+1)); echo .; {each or ':'}; sleep {every}; done; {then or ':'}"


class Spinning(Case):
    def state(self) -> str:
        try:
            return read(self.p("state"))
        except FileNotFoundError:
            return ""

    def test_talk_with_no_progress_is_stopped_as_spinning(self):
        started = time.time()
        run = self.headless(sh(f"{SESSION}; {chatter(30)}"), self.resumer(REACH), stall=30, timeout=0,
                            progress=lambda: "the same", churn=2)
        self.assertLess(time.time() - started, 8)
        self.assertFalse(run.ok)
        self.assertIn("spinning", run.error)
        self.assertNotIn("stuck", run.error)
        self.assertEqual(self.resumes, [], "a spinning turn is not resumed")

    def test_talk_that_keeps_making_new_progress_runs_well_past_churn(self):
        first = sh(f"{SESSION}; {chatter(4, each='echo $i > state', then=REACH)}")
        started = time.time()
        run = self.headless(first, self.resumer(REACH), stall=30, timeout=0, progress=self.state, churn=1.5)
        self.assertGreater(time.time() - started, 3.5)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.text, "done")

    def test_undoing_and_redoing_the_same_edit_is_not_progress(self):
        first = sh(f"{SESSION}; {chatter(30, each='echo $((i % 2)) > state')}")
        started = time.time()
        run = self.headless(first, self.resumer(REACH), stall=30, timeout=0, progress=self.state, churn=2)
        self.assertLess(time.time() - started, 8)
        self.assertIn("spinning", run.error)

    def test_a_long_silent_step_is_never_spinning(self):
        first = sh(f"{SESSION}; {busy(5)}; {REACH}")
        run = self.headless(first, self.resumer(REACH), stall=3, timeout=0, progress=lambda: "the same", churn=1)
        self.assertTrue(run.ok, run.error)
        self.assertNotIn("spinning", run.error)

    def test_progress_that_cannot_be_read_holds_nothing_against_the_session(self):
        def broken():
            raise RuntimeError("database is locked")
        run = self.headless(sh(f"{SESSION}; {chatter(3, then=REACH)}"), self.resumer(REACH), stall=30, timeout=0,
                            progress=broken, churn=1)
        self.assertTrue(run.ok, run.error)

    def test_off_without_progress_or_with_churn_zero(self):
        for kw in ({"progress": None, "churn": 1}, {"progress": lambda: "the same", "churn": 0}):
            run = self.headless(sh(f"{SESSION}; {chatter(2.5, then=REACH)}"), self.resumer(REACH), stall=30,
                                timeout=0, **kw)
            self.assertTrue(run.ok, (kw, run.error))


class TreeState(Case):
    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.dir, "repo")
        gitops.init_repo(self.repo)
        with open(os.path.join(self.repo, "a.py"), "w") as f:
            f.write("a = 1\n")
        with open(os.path.join(self.repo, ".gitignore"), "w") as f:
            f.write("ignored/\n")
        gitops.git(self.repo, "add", "-A")
        gitops.git(self.repo, *gitops.NO_HOOKS, "commit", "-qm", "start")

    def write(self, path: str, body) -> None:
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb" if isinstance(body, bytes) else "w") as f:
            f.write(body)

    def test_an_edit_changes_it_and_undoing_the_edit_brings_it_back(self):
        start = gitops.tree_state(self.repo)
        self.write("a.py", "a = 2\n")
        edited = gitops.tree_state(self.repo)
        self.assertNotEqual(edited, start)
        self.write("a.py", "a = 1\n")
        self.assertEqual(gitops.tree_state(self.repo), start)

    def test_new_untracked_files_count_and_ignored_ones_do_not(self):
        start = gitops.tree_state(self.repo)
        self.write("ignored/log.txt", "noise")
        self.assertEqual(gitops.tree_state(self.repo), start)
        self.write("b.py", "b = 1\n")
        with_b = gitops.tree_state(self.repo)
        self.assertNotEqual(with_b, start)
        self.write("b.py", "b = 2\n")
        self.assertNotEqual(gitops.tree_state(self.repo), with_b, "a small untracked file counts by content")

    def test_a_big_untracked_file_is_not_read_but_its_growth_counts(self):
        self.write("big.bin", b"x" * (gitops.SMALL_FILE + 1))
        one = gitops.tree_state(self.repo)
        self.write("big.bin", b"x" * (gitops.SMALL_FILE + 2))
        self.assertNotEqual(gitops.tree_state(self.repo), one)

    def test_a_commit_counts(self):
        start = gitops.tree_state(self.repo)
        self.write("a.py", "a = 3\n")
        gitops.git(self.repo, *gitops.NO_HOOKS, "commit", "-qam", "agent commit")
        self.assertNotEqual(gitops.tree_state(self.repo), start)

    def test_read_only_even_while_an_agent_holds_the_index_lock(self):
        lock = os.path.join(self.repo, ".git", "index.lock")
        with open(lock, "w") as f:
            f.write("held")
        self.write("a.py", "a = 4\n")
        before = os.listdir(os.path.join(self.repo, ".git", "objects"))
        gitops.tree_state(self.repo)
        with open(lock) as f:
            self.assertEqual(f.read(), "held", "the lock was left alone")
        self.assertEqual(os.listdir(os.path.join(self.repo, ".git", "objects")), before, "nothing was written")


# --- the pieces on their own ------------------------------------------------------------------------

class Pieces(Case):
    def test_run_once_returns_when_the_harness_exits_even_if_its_pipe_is_held(self):
        families: list[Family] = []
        started = time.time()
        code, events, _stderr, timed_out = run_once(
            sh(f"sleep 10 2>/dev/null & echo $! > bg.pid; {emit(a=1)}; exit 7"), self.launch(),
            time.time() + 20, families)
        self.assertLess(time.time() - started, 6)
        self.assertEqual((code, events, timed_out), (7, [{"a": 1}], False))
        self.assertEqual(len(families), 1)
        bg = self.pid_file()
        self.assert_alive(bg)  # left alone: the caller decides
        families[0].kill()
        self.assert_gone(bg)

    def test_run_once_times_out_and_kills(self):
        families: list[Family] = []
        code, _events, _stderr, timed_out = run_once(sh("echo $$ > h.pid; sleep 30"), self.launch(),
                                                     time.time() + 1.5, families)
        self.assertTrue(timed_out)
        self.assert_gone(self.pid_file("h.pid"))

    def test_wait_background_returns_true_at_once_with_nothing_running(self):
        root = subprocess.Popen(["true"], start_new_session=True)
        root.wait()
        started = time.time()
        self.assertTrue(wait_background(Family(root.pid), self.launch(), time.time() + 10))
        self.assertLess(time.time() - started, 1.5)

    def test_wait_background_returns_false_at_the_deadline(self):
        root = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.procs.append(root)
        started = time.time()
        self.assertFalse(wait_background(Family(root.pid), self.launch(goal=None), time.time() + 1.5))
        self.assertGreater(time.time() - started, 1.2)

    def test_wait_background_stops_when_the_goal_is_reached(self):
        root = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.procs.append(root)
        threading.Timer(1.0, lambda: open(self.p("goal"), "w").close()).start()
        started = time.time()
        self.assertTrue(wait_background(Family(root.pid), self.launch(), time.time() + 10))
        self.assertLess(time.time() - started, 3)

    def test_a_goal_that_raises_is_not_reached(self):
        def broken():
            raise RuntimeError("database is locked")
        self.assertFalse(self.launch(goal=broken).reached())
        self.assertFalse(self.launch(goal=None).reached())


class FamilyTree(Case):
    def test_a_reparented_orphan_and_its_later_children_are_still_family(self):
        grandchild = ("import subprocess, time\n"
                      "time.sleep(1.5)\n"  # by now its parent is dead and it has been re-parented
                      "p = subprocess.Popen(['sleep', '30'])\n"
                      "open('ggc.pid', 'w').write(str(p.pid))\n"
                      "time.sleep(30)\n")
        root = subprocess.Popen(py("import subprocess, sys, time\n"
                                   f"gc = subprocess.Popen([sys.executable, '-c', {grandchild!r}], start_new_session=True,\n"
                                   "                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)\n"
                                   "print(gc.pid, flush=True)\n"
                                   "time.sleep(1)\n"),
                                cwd=self.dir, stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.procs.append(root)
        family = Family(root.pid)
        gc = int(root.stdout.readline())
        self.pids.append(gc)
        self.assertTrue(wait_for(lambda: family.poll() is not None and gc in family.known, 1), "seen while its parent lived")
        root.wait(timeout=5)
        self.assertTrue(wait_for(lambda: ps_state(gc) and int(subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(gc)], capture_output=True, text=True).stdout.strip() or 0) != root.pid))
        self.assertIn(gc, family.alive(), "the orphan is still known after re-parenting")
        ggc = self.pid_file("ggc.pid")
        self.assertTrue(wait_for(lambda: ggc in family.alive(), 2), "a child the orphan started later is family too")
        family.kill()
        self.assert_gone(gc, ggc)

    def test_a_recorded_pid_with_another_start_time_is_neither_alive_nor_killed(self):
        victim = subprocess.Popen(py("import subprocess, time\n"
                                     "c = subprocess.Popen(['sleep', '30'])\n"
                                     "print(c.pid, flush=True)\n"
                                     "time.sleep(30)\n"),
                                  stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.procs.append(victim)
        victim_child = int(victim.stdout.readline())
        self.pids.append(victim_child)
        root = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.procs.append(root)
        family = Family(root.pid)
        family.known[victim.pid] = "Thu Jan  1 00:00:00 1970"  # the pid, as an earlier process had it
        self.assertNotIn(victim.pid, family.alive())
        self.assertNotIn(victim_child, family.known, "the impostor's children are not adopted")
        family.kill()
        self.assert_gone(root.pid)
        time.sleep(0.3)
        self.assertIsNone(victim.poll(), "a later process that reused the pid was not touched")
        self.assert_alive(victim_child)

    def test_the_harness_group_is_killed_even_if_its_members_were_never_seen(self):
        root = subprocess.Popen(sh("sleep 30 & echo $! > bg.pid; wait"), cwd=self.dir, start_new_session=True)
        self.procs.append(root)
        family = Family(root.pid)
        bg = self.pid_file()
        family.known.pop(bg, None)
        family.kill()
        self.assert_gone(bg, root.pid)


# --- the fake adapter, end to end against a real store ---------------------------------------------

class FakeEndToEnd(Case):
    def setUp(self):
        super().setUp()
        self.home = tempfile.mkdtemp(prefix="fh-end-home-")
        self.paths = scheduler.Paths(self.home)
        self.store = Store(self.paths.db)
        self.rid = self.store.act("human", "human", "submit_requirement", text=REQ)["requirement_id"]
        self.store.act("agy", "planner", "reply", requirement_id=self.rid, kind="settled", reading=REQ)  # design 5.13
        self.store.act("scheduler", "system", "begin_scan", requirement_id=self.rid)  # design 5.14
        self.store.act("codex", "reviewer", "report_scan", requirement_id=self.rid, asked="P1", code="nothing yet")
        self.token = self.store.act("scheduler", "system", "begin_session", requirement_id=self.rid, task_id=None,
                                    agent="fake", role="planner", purpose="plan")["token"]
        self.sched = scheduler.Scheduler(self.store, self.paths, out=io.StringIO())

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.home, ignore_errors=True)
        super().tearDown()

    def run_fake(self, scenario: str, **kw) -> Run:
        launch = self.launch(role="planner", purpose="plan", writable=False, nudge=prompts.CONTINUE,
                             goal=self.sched.goal(self.rid, None, "plan"),
                             mcp_env={"FREEHANDS_DB": self.paths.db, "FREEHANDS_TOKEN": self.token},
                             timeout=40, stall=10, **kw)
        return fake.run(launch, f"{MODULE}:{scenario}")

    def log(self) -> list[dict]:
        with open(self.p("log.jsonl"), encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def test_reply_then_background_result_then_resumed_agent_reaches_the_goal(self):
        run = self.run_fake("planner_waits_for_background")
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 1)
        first, second = self.log()
        self.assertEqual(first["nudge"], "")
        self.assertFalse(first["result_exists"])
        self.assertEqual(second["nudge"], prompts.CONTINUE, "the resumed invocation got the nudge")
        self.assertEqual(second["session"], first["session"], "the same harness session")
        self.assertEqual(run.session, first["session"])
        self.assertNotEqual(second["pid"], first["pid"], "a new invocation of the one-shot harness")
        self.assertTrue(second["result_exists"], "the background job had written its result before the nudge")
        self.assertLessEqual(os.stat(self.p("result.txt")).st_mtime, second["t"])
        self.assertIn("answer-42", run.text)
        self.assertIn(("create_task", True), run.tools)
        self.assertEqual(self.store.requirement(self.rid)["status"], "awaiting_approval")
        self.assert_gone(self.pid_file())

    def test_an_agent_that_never_reaches_the_goal_is_nudged_max_nudges_times(self):
        run = self.run_fake("planner_does_nothing", max_nudges=2)
        self.assertEqual(run.nudges, 2)
        log = self.log()
        self.assertEqual([e["nudge"] for e in log], ["", prompts.CONTINUE, prompts.CONTINUE])
        self.assertEqual(len({e["session"] for e in log}), 1)
        self.assertEqual(self.store.requirement(self.rid)["status"], "draft")

    def test_asking_a_person_is_the_goal_and_the_turn_finishes_by_itself(self):
        run = self.run_fake("planner_asks_then_lingers")
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 0)
        self.assertEqual(len(self.log()), 1)
        self.assertTrue(os.path.exists(self.p("after_goal.txt")), "not cut off after the goal was reached")
        self.assertEqual(self.store.requirement(self.rid)["status"], "talking", "the person is next")
        self.assertEqual([t["kind"] for t in self.store.turns(self.rid)], ["ask"])


if __name__ == "__main__":
    unittest.main()
