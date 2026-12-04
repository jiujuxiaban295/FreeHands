"""When an ACP session is over (design 8.3): acp.run driven against small scripted fake ACP agents.

The session ends when its goal is reached (here: a flag file the fake agent writes), not when a
turn ends. After a turn without the goal, acp.run settles (waits for the agent's background work
and for the agent to go quiet), then nudges it in the same session, at most `max_nudges` times.
Whatever the session started is killed at the end, setsid'd or re-parented processes included.

The fake agent (AGENT below) follows a plan, a JSON file:
    {"new": [actions run while answering session/new],
     "turns": [[actions for the 1st session/prompt], [actions for the 2nd], ...]}
Two more keys, for going on from an earlier session (design 5.13): "hello" is merged into the answer to
`initialize` (the agent's capabilities), and "load" says how `session/load` is answered: {"ok": true or false,
"replay": [texts replayed as message chunks], "replay_calls": [titles replayed as finished tool calls]}.
Actions: ["chunk", text], ["end"] (answers the prompt with end_turn; later actions in the same
turn run after it, as an agent going on by itself), ["sleep", s], ["goal"] (writes the flag),
["job", s, name] (a background job that sleeps s, then writes its end time to <dir>/<name>),
["spawn", argv, setsid], ["perm", title, kind] (asks permission; the answer goes to
<dir>/answers), ["exit"]. Every prompt it gets is logged to <dir>/prompts.jsonl, every pid it
starts to <dir>/pids.
"""

from __future__ import annotations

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

from freehands import prompts
from freehands.adapters import acp
from freehands.adapters.base import Launch

AGENT = r"""
import json, os, subprocess, sys, time
plan = json.load(open(sys.argv[1]))
d = sys.argv[2]
pending = []
def send(o): sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
def raw():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)  # the client closed our stdin: the session is over
    return json.loads(line)
def read():
    return pending.pop(0) if pending else raw()
def reply_to(rid):
    while True:
        m = raw()
        if m.get("id") == rid and "method" not in m:
            return m
        pending.append(m)
def note(name, text):
    with open(os.path.join(d, name), "a") as f: f.write(text + "\n")
def update(u): send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": u}})
def spawn(argv, setsid=False):
    p = subprocess.Popen(argv, start_new_session=setsid, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    note("pids", str(p.pid))
asks = [0]
def act(actions, rid):
    ended = False
    for a in actions:
        op = a[0]
        if op == "chunk":
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": a[1]}})
        elif op == "end":
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}}); ended = True
        elif op == "sleep":
            time.sleep(a[1])
        elif op == "goal":
            open(os.path.join(d, "goal"), "w").close()
        elif op == "job":
            code = "import sys, time; time.sleep(float(sys.argv[1])); open(sys.argv[2], 'w').write(repr(time.time()))"
            spawn([sys.executable, "-c", code, str(a[1]), os.path.join(d, a[2])])
        elif op == "spawn":
            spawn(a[1], a[2])
        elif op == "perm":
            asks[0] += 1
            cid, pid = f"c{asks[0]}", 1000 + asks[0]
            u = {"sessionUpdate": "tool_call", "toolCallId": cid, "title": a[1]}
            if a[2]:
                u["kind"] = a[2]
            update(u)
            send({"jsonrpc": "2.0", "id": pid, "method": "session/request_permission", "params": {
                "sessionId": "s1", "toolCall": {"toolCallId": cid},
                "options": [{"optionId": "a", "kind": "allow_once"}, {"optionId": "r", "kind": "reject_once"}]}})
            r = reply_to(pid)
            note("answers", str(r["result"]["outcome"].get("optionId")))
            update({"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": "completed"})
        elif op == "exit":
            sys.stdout.flush(); os._exit(0)
    if not ended:
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
turn = 0
while True:
    msg = read()
    m = msg.get("method")
    if m == "initialize":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": 1, **(plan.get("hello") or {})}})
    elif m == "session/load":
        note("loads.jsonl", json.dumps(msg["params"]))
        load = plan.get("load") or {}
        for text in load.get("replay") or []:  # an agent replays the loaded session's turns as updates
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})
        for title in load.get("replay_calls") or []:
            update({"sessionUpdate": "tool_call", "toolCallId": "old-" + title, "title": title})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "old-" + title, "status": "completed"})
        if load.get("ok", True):
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32002, "message": "session not found"}})
    elif m == "session/new":
        note("news.jsonl", json.dumps(msg["params"]))
        act_new = plan.get("new") or []
        for a in act_new:
            if a[0] == "spawn": spawn(a[1], a[2])
            elif a[0] == "sleep": time.sleep(a[1])
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"sessionId": "s1"}})
    elif m == "session/prompt":
        text = msg["params"]["prompt"][0]["text"]
        note("prompts.jsonl", json.dumps({"t": time.time(), "text": text}))
        turns = plan["turns"]
        act(turns[turn] if turn < len(turns) else [["chunk", "(extra turn)\n"], ["end"]], msg["id"])
        turn += 1
"""


def running(pid: int) -> bool:
    """Alive and not a zombie."""
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


class AcpCase(unittest.TestCase):
    """A scripted ACP agent in a directory of its own, and acp.run driven against it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fh-acp-end-")
        self.agent = os.path.join(self.dir, "agent.py")
        with open(self.agent, "w") as f:
            f.write(AGENT)
        self.goal_path = os.path.join(self.dir, "goal")
        self.spawned: list[int] = []

    def tearDown(self):
        for pid in self.all_pids():  # never leave anything behind, even after a failure
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        shutil.rmtree(self.dir, ignore_errors=True)

    # helpers

    def path(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def lines(self, name: str) -> list[str]:
        try:
            with open(self.path(name)) as f:
                return [line.strip() for line in f if line.strip()]
        except FileNotFoundError:
            return []

    def prompts(self) -> list[dict]:
        return [json.loads(line) for line in self.lines("prompts.jsonl")]

    def all_pids(self) -> list[int]:
        return self.spawned + [int(p) for p in self.lines("pids")]

    def launch(self, **kw) -> Launch:
        params = dict(cwd=self.dir, prompt="go", mcp_env={}, role="implementer", purpose="implement",
                      writable=False, timeout=20, goal=lambda: os.path.exists(self.goal_path),
                      nudge=prompts.CONTINUE, max_nudges=2, idle=0.5, stall=5)
        params.update(kw)
        launch = Launch(**params)
        launch.on_spawn = self.spawned.append
        return launch

    def run_plan(self, plan: dict, **kw):
        with open(self.path("plan.json"), "w") as f:
            json.dump(plan, f)
        started = time.time()
        run = acp.run(self.launch(**kw), [sys.executable, self.agent, self.path("plan.json"), self.dir], "fake-acp")
        return run, time.time() - started

    def assert_all_dead(self, extra: list[int] = ()):
        pids = self.all_pids() + list(extra)
        self.assertTrue(pids)
        until = time.time() + 3
        while time.time() < until and any(running(p) for p in pids):
            time.sleep(0.1)
        self.assertEqual([p for p in pids if running(p)], [], "every process the session started is dead")


class AcpSessionEnd(AcpCase):

    def test_background_job_is_waited_for_then_one_continue_nudge_follows(self):
        run, _ = self.run_plan({"turns": [
            [["job", 2, "job-done"], ["chunk", "started the tests\n"], ["end"]],
            [["chunk", "saw the results\n"], ["goal"], ["end"]],
        ]})
        self.assertTrue(run.ok, run.error)
        got = self.prompts()
        self.assertEqual([p["text"] for p in got], ["go", prompts.CONTINUE], "exactly one CONTINUE nudge")
        self.assertEqual(run.nudges, 1)
        with open(self.path("job-done")) as f:
            job_done = float(f.read())
        self.assertGreaterEqual(got[1]["t"], job_done, "the nudge came only after the background job ended")
        self.assertIn("started the tests", run.text)
        self.assertIn("saw the results", run.text)
        self.assertNotIn("nudging anyway", run.error)
        self.assert_all_dead()

    def test_an_agent_going_on_by_itself_after_end_turn_is_not_nudged_and_its_text_is_kept(self):
        run, _ = self.run_plan({"turns": [
            [["chunk", "first\n"], ["end"], ["sleep", 0.7], ["chunk", "second\n"], ["sleep", 0.7],
             ["chunk", "third\n"], ["goal"]],
        ]}, idle=2)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(len(self.prompts()), 1, "no nudge")
        self.assertEqual(run.nudges, 0)
        for word in ("first", "second", "third"):
            self.assertIn(word, run.text)
        self.assert_all_dead()

    def test_goal_reached_during_settle_still_waits_for_quiet(self):
        run, _ = self.run_plan({"turns": [
            [["job", 1, "job-done"], ["chunk", "working\n"], ["end"], ["sleep", 0.3], ["goal"],
             ["sleep", 0.7], ["chunk", "wrap-up one\n"], ["sleep", 0.7], ["chunk", "wrap-up two\n"]],
        ]}, idle=2)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 0)
        self.assertEqual(len(self.prompts()), 1)
        self.assertIn("wrap-up one", run.text)
        self.assertIn("wrap-up two", run.text)
        self.assert_all_dead()

    def test_a_permission_request_during_settle_is_answered(self):
        run, _ = self.run_plan({"turns": [
            [["chunk", "done for now\n"], ["end"], ["sleep", 0.3], ["perm", "mcp_onto_get_task", None],
             ["perm", "rm -rf build", "execute"], ["chunk", "after asking\n"], ["goal"]],
        ]}, idle=1.5)
        self.assertEqual(self.lines("answers"), ["a", "r"], "the ontology call allowed, the shell call rejected")
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 0)
        self.assertIn("after asking", run.text)
        self.assertIn(("get_task", True), run.tools)
        self.assert_all_dead()

    def test_an_agent_that_exits_after_its_turn_is_not_nudged(self):
        run, _ = self.run_plan({"turns": [
            [["chunk", "bye\n"], ["end"], ["sleep", 0.2], ["exit"]],
        ]})
        self.assertEqual(len(self.prompts()), 1, "no nudge to an agent that is gone")
        self.assertEqual(run.nudges, 0)
        self.assertIn("the agent exited", run.error)
        self.assertEqual(run.text, "bye")
        self.assertFalse(run.ok, "an ACP agent that exits without reaching its goal did not finish its session")
        self.assert_all_dead()

    def test_helpers_started_before_the_first_prompt_are_not_waited_for(self):
        run, elapsed = self.run_plan({
            "new": [["spawn", ["sleep", "30"], False]],
            "turns": [[["chunk", "one\n"], ["end"]], [["chunk", "two\n"], ["goal"], ["end"]]],
        }, stall=12)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 1)
        self.assertNotIn("nudging anyway", run.error)
        self.assertLess(elapsed, 8, "the helper started during session/new was not waited for")
        got = self.prompts()
        self.assertLess(got[1]["t"] - got[0]["t"], 5)
        self.assert_all_dead()

    def test_a_job_outliving_the_wait_is_nudged_anyway_then_treated_as_a_helper(self):
        run, _ = self.run_plan({"turns": [
            [["spawn", ["sleep", "30"], False], ["chunk", "started a server\n"], ["end"]],
            [["chunk", "still going\n"], ["end"]],
            [["chunk", "done\n"], ["goal"], ["end"]],
        ]}, stall=3)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 2)
        self.assertIn("nudging anyway", run.error)
        got = self.prompts()
        self.assertEqual([p["text"] for p in got], ["go", prompts.CONTINUE, prompts.CONTINUE])
        self.assertGreaterEqual(got[1]["t"] - got[0]["t"], 2.7, "waited about `stall` the first time")
        self.assertLess(got[2]["t"] - got[1]["t"], 2.5, "not waited for again: it is a helper now")
        self.assertEqual(run.error.count("nudging anyway"), 1)
        self.assert_all_dead()

    def test_a_rejected_call_with_no_text_gets_the_rejection_nudge_not_continue(self):
        run, _ = self.run_plan({"turns": [
            [["perm", "rm -rf build", "execute"], ["end"]],
            [["chunk", "finished without it\n"], ["goal"], ["end"]],
        ]})
        self.assertTrue(run.ok, run.error)
        got = self.prompts()
        self.assertEqual(len(got), 2)
        self.assertEqual(got[1]["text"], acp.NUDGE.format(what="rm -rf build"))
        self.assertNotEqual(got[1]["text"], prompts.CONTINUE)
        self.assertEqual(run.nudges, 1)
        self.assert_all_dead()

    def test_a_rejected_call_with_text_gets_continue(self):
        run, _ = self.run_plan({"turns": [
            [["perm", "rm -rf build", "execute"], ["chunk", "I could not delete it\n"], ["end"]],
            [["goal"], ["end"]],
        ]})
        self.assertEqual([p["text"] for p in self.prompts()], ["go", prompts.CONTINUE])
        self.assertTrue(run.ok, run.error)
        self.assert_all_dead()

    def test_max_nudges_is_respected(self):
        run, _ = self.run_plan({"turns": []}, max_nudges=2)  # every turn ends without the goal
        self.assertEqual([p["text"] for p in self.prompts()], ["go", prompts.CONTINUE, prompts.CONTINUE])
        self.assertEqual(run.nudges, 2)
        self.assert_all_dead()

    def test_no_nudge_at_all_when_max_nudges_is_zero_or_nudge_is_empty(self):
        run, _ = self.run_plan({"turns": []}, max_nudges=0)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(run.nudges, 0)
        os.remove(self.path("prompts.jsonl"))
        run, _ = self.run_plan({"turns": []}, nudge="")
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(run.nudges, 0)
        self.assert_all_dead()

    def test_a_settle_that_runs_into_the_session_timeout_fails(self):
        run, elapsed = self.run_plan({"turns": [
            [["spawn", ["sleep", "30"], False], ["chunk", "waiting on it\n"], ["end"]],
        ]}, timeout=4, stall=30)
        self.assertFalse(run.ok)
        self.assertIn("timed out", run.error)
        self.assertEqual(run.nudges, 0)
        self.assertEqual(len(self.prompts()), 1)
        self.assertIn("waiting on it", run.text)
        self.assertLess(elapsed, 12)
        self.assert_all_dead()

    def test_every_process_the_agent_started_is_dead_at_the_end_setsid_and_orphans_included(self):
        orphan = (f"sleep 30 & echo $! >> {self.path('pids')}; sleep 1.5")  # its parent exits; it is re-parented
        run, _ = self.run_plan({"turns": [
            [["spawn", ["sleep", "30"], True], ["spawn", ["sh", "-c", orphan], False],
             ["spawn", ["sleep", "30"], False], ["chunk", "started things\n"], ["sleep", 2.5], ["goal"], ["end"]],
        ]})
        self.assertTrue(run.ok, run.error)
        self.assertEqual(len(self.lines("pids")), 4, "three spawned by the agent, one by its shell")
        self.assert_all_dead()

    def test_goal_reached_mid_turn_does_not_cut_the_turn_short(self):
        run, _ = self.run_plan({"turns": [
            [["chunk", "submitted\n"], ["goal"], ["sleep", 2], ["chunk", "and checked again\n"], ["end"]],
        ]})
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.nudges, 0)
        self.assertIn("and checked again", run.text)
        self.assert_all_dead()

    def test_a_silent_idle_turn_is_stuck_even_with_a_busy_helper(self):
        burn = [sys.executable, "-c", "while True: pass"]  # a helper that never idles: not the agent's work
        run, elapsed = self.run_plan({
            "new": [["spawn", burn, False]],
            "turns": [[["chunk", "thinking\n"], ["sleep", 30], ["goal"], ["end"]]],
        }, stall=3, timeout=0)
        self.assertFalse(run.ok)
        self.assertIn("stuck", run.error)
        self.assertLess(elapsed, 12)
        self.assertEqual(run.nudges, 0)
        self.assert_all_dead()

    def test_a_turn_whose_job_is_busy_on_cpu_runs_well_past_stall(self):
        burn = [sys.executable, "-c", "import time\nend = time.time() + 6\nwhile time.time() < end: pass"]
        run, elapsed = self.run_plan({"turns": [
            [["chunk", "training\n"], ["spawn", burn, False], ["sleep", 6.5], ["goal"], ["chunk", "done\n"], ["end"]],
        ]}, stall=3, timeout=0)
        self.assertTrue(run.ok, run.error)
        self.assertGreater(elapsed, 6)
        self.assertIn("done", run.text)
        self.assert_all_dead()

    def test_talk_with_no_progress_mid_turn_is_spinning(self):
        chatter = [a for _ in range(300) for a in (["chunk", "."], ["sleep", 0.1])]
        run, elapsed = self.run_plan({"turns": [chatter + [["goal"], ["end"]]]},
                                     stall=30, timeout=0, progress=lambda: "the same", churn=2)
        self.assertFalse(run.ok)
        self.assertIn("spinning", run.error)
        self.assertLess(elapsed, 10)
        self.assert_all_dead()

    def test_talking_on_by_itself_after_the_turn_with_no_progress_is_spinning(self):
        chatter = [a for _ in range(300) for a in (["chunk", "."], ["sleep", 0.1])]
        run, elapsed = self.run_plan({"turns": [[["chunk", "done?\n"], ["end"]] + chatter]},
                                     stall=30, timeout=0, progress=lambda: "the same", churn=2, idle=2)
        self.assertFalse(run.ok)
        self.assertIn("spinning", run.error)
        self.assertEqual(run.nudges, 0)
        self.assertLess(elapsed, 10)
        self.assert_all_dead()

    def test_talk_that_makes_progress_is_not_spinning(self):
        counter = iter(range(10 ** 6))
        chatter = [a for _ in range(30) for a in (["chunk", "."], ["sleep", 0.1])]
        run, elapsed = self.run_plan({"turns": [chatter + [["goal"], ["end"]]]},
                                     stall=30, timeout=0, progress=lambda: str(next(counter)), churn=1)
        self.assertTrue(run.ok, run.error)
        self.assertGreater(elapsed, 2.5)
        self.assert_all_dead()

    def test_an_interrupt_during_settle_kills_the_family_and_propagates(self):
        old = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        timer = threading.Timer(1.5, lambda: os.kill(os.getpid(), signal.SIGTERM))
        timer.start()
        try:
            with self.assertRaises(SystemExit):
                self.run_plan({"turns": [
                    [["spawn", ["sleep", "30"], True], ["chunk", "waiting\n"], ["end"]],
                ]}, stall=30)
        finally:
            timer.cancel()
            signal.signal(signal.SIGTERM, old)
        self.assertEqual(len(self.prompts()), 1)
        self.assert_all_dead()


class AcpLoad(AcpCase):
    """Design 5.13, decision 1: a later round of the planner's goes on from the session of the round before
    (`Launch.resume_session`, ACP `session/load`); when that cannot be loaded, a new session starts instead."""

    TURN = {"turns": [[["chunk", "settled"], ["goal"], ["end"]]]}

    def loads(self) -> list[dict]:
        return [json.loads(line) for line in self.lines("loads.jsonl")]

    def test_it_loads_the_earlier_session_and_says_only_that_it_is_its_turn_again(self):
        run, _ = self.run_plan({**self.TURN, "load": {"ok": True}}, prompt="the full instructions",
                               resume_session="earlier-1", resume_prompt="your turn again",
                               mcp_env={"FREEHANDS_TOKEN": "the-new-token"})
        self.assertTrue(run.ok, run.error)
        self.assertTrue(run.resumed)
        self.assertEqual(run.session, "earlier-1", "the same harness session goes on")
        self.assertEqual([p["text"] for p in self.prompts()], ["your turn again"])
        self.assertEqual(self.lines("news.jsonl"), [], "no new session was started")
        (load,) = self.loads()
        self.assertEqual((load["sessionId"], load["cwd"]), ("earlier-1", os.path.abspath(self.dir)))
        # The MCP server is handed over again: it carries this session's token, the earlier one's was revoked.
        (server,) = load["mcpServers"]
        self.assertEqual(server["name"], "onto")
        self.assertIn({"name": "FREEHANDS_TOKEN", "value": "the-new-token"}, server["env"])

    def test_what_the_agent_replays_of_the_earlier_turns_is_not_this_sessions(self):
        run, _ = self.run_plan({**self.TURN, "load": {"ok": True, "replay": ["an old question"],
                                                      "replay_calls": ["mcp_onto_get_requirement", "mcp_onto_reply"]}},
                               resume_session="earlier-1", resume_prompt="your turn again")
        self.assertTrue(run.resumed)
        self.assertEqual(run.text, "settled")
        self.assertEqual(run.tools, [])

    def test_a_session_that_cannot_be_loaded_falls_back_to_a_new_one_with_the_full_instructions(self):
        run, _ = self.run_plan({**self.TURN, "load": {"ok": False}}, prompt="the full instructions",
                               resume_session="gone-1", resume_prompt="your turn again")
        self.assertTrue(run.ok, run.error)
        self.assertFalse(run.resumed)
        self.assertEqual(run.session, "s1", "a new harness session")
        self.assertEqual([p["text"] for p in self.prompts()], ["the full instructions"])
        self.assertEqual(len(self.lines("news.jsonl")), 1)
        self.assertIn("could not load the earlier session", run.error)
        self.assertIn("session not found", run.error)

    def test_an_agent_that_says_it_cannot_load_is_not_asked_to(self):
        run, _ = self.run_plan({**self.TURN, "hello": {"agentCapabilities": {"loadSession": False}}},
                               prompt="the full instructions", resume_session="earlier-1",
                               resume_prompt="your turn again")
        self.assertTrue(run.ok, run.error)
        self.assertFalse(run.resumed)
        self.assertEqual(self.loads(), [])
        self.assertEqual([p["text"] for p in self.prompts()], ["the full instructions"])
        self.assertIn("cannot load an earlier session", run.error)

    def test_without_an_earlier_session_nothing_is_loaded(self):
        run, _ = self.run_plan(self.TURN, prompt="the full instructions")
        self.assertTrue(run.ok, run.error)
        self.assertFalse(run.resumed)
        self.assertEqual(self.loads(), [])
        self.assertEqual(run.error, "")


if __name__ == "__main__":
    unittest.main()
