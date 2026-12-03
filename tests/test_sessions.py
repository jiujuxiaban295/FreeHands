"""Sessions, tokens and the MCP tool surface (design 5.1, 7.5; revisions C2 and C3).

No model is involved. Store-level tests drive the store directly; the MCP tests spawn the real
stdio server as a subprocess; the scheduler tests use the fake harness through the command line.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from freehands import scheduler, store as store_module
from freehands.store import ABORT_OPTION, MAX_STALLS, RuleError, Store
from freehands.tools import BY_PURPOSE, TOOLS, tools_for

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "freehands", "mcp_server.py")
SYS = ("scheduler", "system")
HUMAN = ("human", "human")
REQ = "我需要一个分页函数 paginate(items, page, size)，页码从 1 开始，参数不合法时要报错。"


def settle(store, rid: str) -> None:
    """Design 5.13: a plan needs a settled direction. Here the planner says so at once, with nothing asked."""
    store.act("agy", "planner", "reply", requirement_id=rid, kind="settled", reading="Build what the requirement says.")
    # Design 5.14: the reviewer's scan of the code comes between the settled direction and the plan.
    store.act("scheduler", "system", "begin_scan", requirement_id=rid)
    store.act("codex", "reviewer", "report_scan", requirement_id=rid, asked="P1: what the requirement says",
              code="nothing in the repository bears on it yet")
CHECKS = ["paginate returns the items of page `page`.", "paginate raises ValueError when page < 1."]
REVOKED = "token was revoked"
FAKE = {"planner": "fake:tests.scenarios:planner", "implementer": "fake:tests.scenarios:implementer",
        "reviewer": "fake:tests.scenarios:reviewer"}


class StoreCase(unittest.TestCase):
    """A fresh store in a temporary directory, with helpers that play the scheduler and the person."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fh-sessions-")
        self.path = os.path.join(self.dir, "freehands.db")
        self.s = Store(self.path)

    def tearDown(self):
        self.s.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def reopen(self) -> None:
        """What a new scheduler process sees: the same file, nothing kept in memory."""
        self.s.close()
        self.s = Store(self.path)

    def submit(self, text: str = REQ) -> str:
        rid = self.s.act(*HUMAN, "submit_requirement", text=text)["requirement_id"]
        settle(self.s, rid)  # design 5.13: the conversation before the plan is over, nothing was asked
        return rid

    def begin(self, rid: str, role: str = "planner", purpose: str = "plan", tid: str | None = None,
              agent: str = "fake") -> dict:
        return self.s.act(*SYS, "begin_session", requirement_id=rid, task_id=tid, agent=agent, role=role,
                          purpose=purpose)

    def end(self, rid: str, token: str, ok: bool = True, text: str = "") -> dict:
        return self.s.act(*SYS, "end_session", requirement_id=rid, token=token, ok=ok, final_text=text)

    def planned(self, text: str = REQ) -> tuple[str, str]:
        """A requirement whose one-task plan a person approved."""
        rid = self.submit(text)
        token = self.begin(rid)["token"]
        tid = self.s.act_session(token, "create_task", title="paginate", spec="write paginate()",
                                 files=["pager.py"], checks=CHECKS)["task_id"]
        self.end(rid, token)
        self.s.act(*HUMAN, "approve_plan", requirement_id=rid)
        return rid, tid

    def started(self) -> tuple[str, str]:
        rid, tid = self.planned()
        self.s.act(*SYS, "start_work", task_id=tid)
        return rid, tid

    def in_review(self, rid: str, tid: str) -> None:
        """The implementer submits and the scheduler records the commit, outside any session."""
        self.s.act("dsh", "implementer", "submit_change", requirement_id=rid, task_id=tid, summary="done")
        self.s.act(*SYS, "record_change", requirement_id=rid, task_id=tid, sha="abc123", author="dsh")

    def row(self, token: str) -> dict:
        return dict(self.s._one("SELECT * FROM sessions WHERE token = ?", token))

    def last_event(self) -> dict:
        return self.s.events()[-1]

    def refused(self, token: str, action: str, **args) -> str:
        with self.assertRaises(RuleError) as caught:
            self.s.act_session(token, action, **args)
        return str(caught.exception)

    def idle_session(self, rid: str, role: str = "planner", purpose: str = "plan", tid: str | None = None) -> dict:
        """A session that starts and ends without touching anything."""
        token = self.begin(rid, role, purpose, tid)["token"]
        return self.end(rid, token, text="I could not decide.")


# --- tokens ---------------------------------------------------------------------------------------


class BeginSession(StoreCase):
    def test_begin_session_issues_a_valid_token_bound_to_role_purpose_requirement_and_task(self):
        rid, tid = self.started()
        begun = self.begin(rid, "implementer", "implement", tid, agent="dsh")
        row = self.row(begun["token"])
        self.assertTrue(begun["token"])
        self.assertEqual((row["agent"], row["role"], row["purpose"], row["requirement_id"], row["task_id"]),
                         ("dsh", "implementer", "implement", rid, tid))
        self.assertEqual(row["valid"], 1)
        self.assertIsNone(row["ended"])
        self.assertEqual(row["state_before"], self.s.fingerprint(rid, tid))  # a task-bound session: its task's

    def test_each_session_gets_a_different_token(self):
        rid = self.submit()
        tokens = {self.begin(rid)["token"] for _ in range(5)}
        self.assertEqual(len(tokens), 5)

    def test_begin_session_revokes_every_earlier_valid_token_on_the_same_requirement(self):
        rid = self.submit()
        first, second = self.begin(rid)["token"], self.begin(rid)["token"]
        third = self.begin(rid)["token"]
        self.assertEqual([self.row(t)["valid"] for t in (first, second, third)], [0, 0, 1])

    def test_begin_session_leaves_tokens_of_other_requirements_valid(self):
        r1, r2 = self.submit("first requirement"), self.submit("second requirement")
        t1 = self.begin(r1)["token"]
        self.begin(r2)
        self.assertEqual(self.row(t1)["valid"], 1)
        self.assertEqual(self.s.act_session(t1, "get_requirement")["requirement"]["id"], r1)

    def test_begin_session_returns_only_revoked_sessions_that_have_a_process(self):
        rid = self.submit()
        with_process = self.begin(rid)["token"]
        self.s.act(*SYS, "set_session_process", requirement_id=rid, token=with_process, pgid=424242,
                   proc_start="Thu Nov 26 10:00:00 2026")
        begun = self.begin(rid)
        row = self.row(with_process)
        self.assertEqual(begun["revoked"], [{"n": row["n"], "pgid": 424242, "proc_start": "Thu Nov 26 10:00:00 2026",
                                             "started": row["started"]}])
        without = begun["token"]  # never got a process
        self.assertEqual(self.begin(rid)["revoked"], [])
        self.assertEqual(self.row(without)["valid"], 0)

    def test_revoked_processes_are_reported_only_once(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.s.act(*SYS, "set_session_process", requirement_id=rid, token=token, pgid=424242, proc_start="x")
        self.assertEqual(len(self.begin(rid)["revoked"]), 1)
        self.assertEqual(self.begin(rid)["revoked"], [])

    def test_revoke_sessions_revokes_every_live_token_without_issuing_one(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.s.act(*SYS, "set_session_process", requirement_id=rid, token=token, pgid=4242, proc_start="then")
        before = len(self.s.sessions(rid))
        revoked = self.s.act(*SYS, "revoke_sessions", requirement_id=rid)["revoked"]
        self.assertEqual([r["pgid"] for r in revoked], [4242])
        self.assertEqual(set(revoked[0]), {"n", "pgid", "proc_start", "started"})
        self.assertEqual(revoked[0]["started"], self.row(token)["started"])
        self.assertEqual(self.row(token)["valid"], 0)
        self.assertEqual(len(self.s.sessions(rid)), before)

    def test_only_the_scheduler_may_begin_a_session(self):
        rid = self.submit()
        for role in ("human", "planner", "implementer", "reviewer"):
            with self.subTest(role=role), self.assertRaises(RuleError) as caught:
                self.s.act("someone", role, "begin_session", requirement_id=rid, agent="x", role="planner",
                           purpose="plan")
            self.assertIn("may not begin_session", str(caught.exception))
        self.assertEqual(self.s.sessions(rid), [])

    def test_an_agent_cannot_begin_a_session_with_its_token(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.assertIn("may not begin_session", self.refused(token, "begin_session", agent="x", role="system",
                                                            purpose="plan"))
        self.assertEqual(len(self.s.sessions(rid)), 1)


class IdentityFromToken(StoreCase):
    def test_requirement_comes_from_the_token_not_from_the_caller(self):
        self.submit("first requirement")
        r2 = self.submit("second requirement")
        token = self.begin(r2)["token"]
        got = self.s.act_session(token, "get_requirement")
        self.assertEqual(got["requirement"]["id"], r2)
        self.assertEqual(got["requirement"]["text"], "second requirement")

    def test_task_comes_from_the_token(self):
        rid, tid = self.started()
        token = self.begin(rid, "implementer", "implement", tid)["token"]
        self.assertEqual(self.s.act_session(token, "get_task")["task"]["id"], tid)

    def test_event_records_actor_role_and_session_number_from_the_token(self):
        rid, tid = self.started()
        token = self.begin(rid, "implementer", "implement", tid, agent="dsh")["token"]
        self.s.act_session(token, "get_task")
        e = self.last_event()
        self.assertEqual((e["actor"], e["role"], e["action"], e["ok"], e["session"]),
                         ("dsh", "implementer", "get_task", 1, self.row(token)["n"]))

    def test_role_comes_from_the_token(self):
        rid, tid = self.started()
        token = self.begin(rid, "reviewer", "review", tid, agent="codex")["token"]
        self.assertIn("role `reviewer` may not submit_change", self.refused(token, "submit_change", summary="x"))
        e = self.last_event()
        self.assertEqual((e["actor"], e["role"], e["ok"], e["session"]), ("codex", "reviewer", 0, self.row(token)["n"]))
        self.assertIsNone(self.s.task(tid)["pending_submission"])

    def test_a_session_without_a_task_cannot_read_one(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.assertIn("none is bound to this session", self.refused(token, "get_task"))

    def test_passing_task_id_is_refused_and_logged(self):
        rid, tid = self.started()
        token = self.begin(rid, "implementer", "implement", tid)["token"]
        message = self.refused(token, "get_task", task_id=tid)
        self.assertIn("fixed by your session; do not pass them", message)
        e = self.last_event()
        self.assertEqual((e["ok"], e["session"]), (0, self.row(token)["n"]))
        self.assertEqual(json.loads(e["detail"])["refused"], "bound argument passed")

    def test_passing_requirement_id_is_refused(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.assertIn("do not pass them", self.refused(token, "get_requirement", requirement_id=rid))

    def test_passing_another_task_id_does_not_reach_that_task(self):
        r1, t1 = self.started()
        r2 = self.submit("second requirement")
        token = self.begin(r2)["token"]
        before = self.s.task(t1)
        self.assertIn("do not pass them", self.refused(token, "escalate", task_id=t1, question="q",
                                                       options=["a", "b"]))
        self.assertEqual(self.s.task(t1), before)
        self.assertEqual(self.s.decisions(), [])

    def test_bound_arguments_are_refused_even_with_value_none(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.assertIn("do not pass them", self.refused(token, "get_requirement", task_id=None))


class RevokedAndUnknownTokens(StoreCase):
    def test_revoked_token_is_refused_for_reads(self):
        rid, tid = self.started()
        old = self.begin(rid, "implementer", "implement", tid)["token"]
        self.begin(rid, "implementer", "implement", tid)
        self.assertIn(REVOKED, self.refused(old, "get_task"))

    def test_revoked_token_is_refused_for_writes_and_nothing_changes(self):
        rid, tid = self.started()
        old = self.begin(rid, "implementer", "implement", tid)["token"]
        self.begin(rid, "implementer", "implement", tid)
        before = self.s.fingerprint(rid)
        self.assertIn(REVOKED, self.refused(old, "submit_change", summary="late write"))
        self.assertIn(REVOKED, self.refused(old, "leave_note", kind="person", text="still here?"))
        self.assertEqual(self.s.fingerprint(rid), before)
        self.assertIsNone(self.s.task(tid)["pending_submission"])
        self.assertEqual(self.s.memos(rid), [])

    def test_revoked_token_refusal_is_logged_with_its_session_number(self):
        rid = self.submit()
        old = self.begin(rid, agent="agy")["token"]
        self.begin(rid)
        self.refused(old, "get_requirement")
        e = self.last_event()
        self.assertEqual((e["actor"], e["role"], e["action"], e["ok"], e["session"]),
                         ("agy", "planner", "get_requirement", 0, self.row(old)["n"]))
        self.assertIn(REVOKED, json.loads(e["detail"])["refused"])

    def test_token_of_an_ended_session_is_refused(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.end(rid, token)
        self.assertIn(REVOKED, self.refused(token, "get_requirement"))
        self.assertIn(REVOKED, self.refused(token, "create_task", title="t", spec="s", files=["a.py"],
                                            checks=CHECKS))
        self.assertEqual(self.s.requirement(rid)["status"], "draft")

    def test_token_revoked_by_revoke_sessions_is_refused(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.s.act(*SYS, "revoke_sessions", requirement_id=rid)
        self.assertIn(REVOKED, self.refused(token, "get_requirement"))

    def test_a_token_revoked_by_another_connection_after_the_call_began_is_refused(self):
        # The race: act_session has looked the token up, then another scheduler process revokes it
        # before this call takes the write lock. The check inside the transaction must see the revoke.
        rid = self.submit()
        token = self.begin(rid)["token"]
        other = Store(self.path)
        self.addCleanup(other.close)
        real_check = store_module._check_types
        raced = []

        def revoke_then_check(handler, args):
            if not raced:
                raced.append("revoking")  # set first: the other store's own call goes through this hook too
                raced.append(other.act(*SYS, "revoke_sessions", requirement_id=rid))
            return real_check(handler, args)

        with mock.patch.object(store_module, "_check_types", revoke_then_check):
            with self.assertRaises(RuleError) as caught:
                self.s.act_session(token, "create_task", title="t", spec="s", files=["a.py"], checks=CHECKS)
        self.assertEqual(len(raced), 2)
        self.assertEqual(self.row(token)["valid"], 0)
        self.assertIn(REVOKED, str(caught.exception))
        self.assertIn("Stop now.", str(caught.exception))
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        self.assertIsNone(self.s.current_task(rid))
        e = self.last_event()
        self.assertEqual((e["action"], e["ok"], e["session"]), ("create_task", 0, self.row(token)["n"]))

    def test_unknown_token_is_refused_for_reads_and_writes(self):
        rid = self.submit()
        self.begin(rid)
        self.assertEqual(self.refused("not-a-token", "get_requirement"), "unknown session token")
        self.assertEqual(self.refused("not-a-token", "escalate", question="q", options=["a", "b"]),
                         "unknown session token")
        self.assertEqual(self.refused("", "get_requirement"), "unknown session token")
        self.assertEqual(self.s.decisions(rid), [])

    def test_unknown_token_refusal_is_logged_without_a_session(self):
        self.submit()
        self.refused("not-a-token", "get_task")
        e = self.last_event()
        self.assertEqual((e["actor"], e["role"], e["action"], e["ok"], e["session"]),
                         ("unknown", "unknown", "get_task", 0, None))
        self.assertEqual(json.loads(e["detail"])["refused"], "unknown session token")

    def test_revocation_survives_reopening_the_store(self):
        rid = self.submit()
        old = self.begin(rid)["token"]
        self.begin(rid)
        self.reopen()
        self.assertIn(REVOKED, self.refused(old, "get_requirement"))


# --- ending a session, and C3: stalls --------------------------------------------------------------


class EndSession(StoreCase):
    def test_a_session_that_changes_nothing_records_progressed_0(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.s.act_session(token, "get_requirement")  # reading is not progress
        ended = self.end(rid, token)
        row = self.row(token)
        self.assertFalse(ended["progressed"])
        self.assertEqual(row["progressed"], 0)
        self.assertEqual(row["state_after"], row["state_before"])

    def test_a_session_that_moves_the_state_records_progressed_1(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.s.act_session(token, "create_task", title="t", spec="s", files=["a.py"], checks=CHECKS)
        ended = self.end(rid, token)
        row = self.row(token)
        self.assertTrue(ended["progressed"])
        self.assertEqual(row["progressed"], 1)
        self.assertNotEqual(row["state_after"], row["state_before"])
        self.assertEqual(row["state_after"], self.s.fingerprint(rid))

    def test_a_refused_write_is_not_progress(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.refused(token, "create_task", title="t", spec="s", files=["a.py"], checks=["only one"])
        self.assertFalse(self.end(rid, token)["progressed"])

    def test_asking_a_person_counts_as_progress(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.s.act_session(token, "reply", kind="ask", text="ValueError 还是 TypeError？")  # design 5.13
        self.assertTrue(self.end(rid, token)["progressed"])

    def test_saying_the_direction_is_settled_counts_as_progress(self):
        rid = self.s.act(*HUMAN, "submit_requirement", text=REQ)["requirement_id"]
        token = self.begin(rid)["token"]
        self.s.act_session(token, "reply", kind="settled", reading="paginate, 1-based")
        self.assertTrue(self.end(rid, token)["progressed"])

    def test_a_review_that_files_defects_without_a_verdict_is_not_progress(self):
        rid, tid = self.started()
        self.in_review(rid, tid)
        token = self.begin(rid, "reviewer", "review", tid, agent="codex")["token"]
        check = self.s.checks(tid)[0]["id"]
        self.s.act_session(token, "report_defect", check_id=check, file="pager.py", summary="page 0 is accepted")
        self.assertEqual(self.s.task(tid)["status"], "in_review")
        ended = self.end(rid, token)
        self.assertIs(ended["progressed"], False)
        self.assertEqual(ended["stalls"], 1)
        self.assertEqual(self.row(token)["progressed"], 0)

    def test_end_session_closes_the_row_and_records_the_run(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.s.act(*SYS, "end_session", requirement_id=rid, token=token, ok=False, harness_session="h-1",
                   seconds=1.5, tokens_in=100, tokens_cached=40, tokens_out=7, final_text="bye", error="boom")
        row = self.row(token)
        self.assertEqual(row["valid"], 0)
        self.assertIsNotNone(row["ended"])
        self.assertEqual((row["ok"], row["harness_session"], row["seconds"], row["tokens_in"], row["tokens_cached"],
                          row["tokens_out"], row["final_text"], row["error"]),
                         (0, "h-1", 1.5, 100, 40, 7, "bye", "boom"))

    def test_end_session_with_an_unknown_token_is_refused(self):
        rid = self.submit()
        with self.assertRaises(RuleError) as caught:
            self.end(rid, "not-a-token")
        self.assertIn("unknown session token", str(caught.exception))


class Stalls(StoreCase):
    def test_stalls_counts_trailing_sessions_without_progress(self):
        rid = self.submit()
        self.assertEqual(self.s.stalls(rid), 0)
        self.assertEqual(self.idle_session(rid)["stalls"], 1)
        self.assertEqual(self.s.stalls(rid), 1)

    def test_a_session_that_progressed_resets_the_count(self):
        rid = self.submit()
        self.idle_session(rid)
        token = self.begin(rid)["token"]
        self.s.act_session(token, "create_task", title="t", spec="s", files=["a.py"], checks=CHECKS)
        self.assertEqual(self.end(rid, token)["stalls"], 0)
        self.s.act(*HUMAN, "approve_plan", requirement_id=rid)
        tid = self.s.current_task(rid)["id"]
        self.s.act(*SYS, "start_work", task_id=tid)
        self.assertEqual(self.idle_session(rid, "implementer", "implement", tid)["stalls"], 1)

    def test_a_session_still_running_ends_the_streak(self):
        # Changed behaviour: a session that never ended (running, or interrupted by a crash) is not
        # skipped; it ends the streak, so the sessions before it no longer count.
        rid = self.submit()
        self.idle_session(rid)
        self.begin(rid)  # begun, not ended
        self.assertEqual(self.s.stalls(rid), 0)

    def test_an_interrupted_session_between_idle_ones_ends_the_streak(self):
        rid = self.submit()
        self.idle_session(rid)
        self.begin(rid)  # interrupted: the next begin revokes it and it never ends
        ended = self.idle_session(rid)
        self.assertEqual(ended["stalls"], 1)
        self.assertNotIn("escalated", ended)
        self.assertIsNone(self.s.open_decision(rid))

    def test_a_state_change_between_two_sessions_ends_the_streak(self):
        # Something outside the sessions moved the requirement (e.g. the scheduler recovered a commit):
        # the idle session before it and the idle session after it are not one streak.
        rid, tid = self.started()
        self.idle_session(rid, "implementer", "implement", tid)
        self.in_review(rid, tid)  # e.g. a submission the scheduler recovered and committed
        self.assertEqual(self.s.task(tid)["status"], "in_review")
        ended = self.idle_session(rid, "reviewer", "review", tid)
        self.assertEqual(ended["stalls"], 1)
        self.assertNotIn("escalated", ended)
        self.assertIsNone(self.s.open_decision(rid))

    def test_stalls_are_counted_per_requirement(self):
        r1, r2 = self.submit("first requirement"), self.submit("second requirement")
        self.idle_session(r1)
        self.idle_session(r2)
        self.assertEqual((self.s.stalls(r1), self.s.stalls(r2)), (1, 1))
        self.assertEqual(self.s.decisions(), [])

    def test_stall_count_survives_reopening_the_store(self):
        rid = self.submit()
        self.idle_session(rid)
        self.reopen()
        self.assertEqual(self.s.stalls(rid), 1)
        ended = self.idle_session(rid)
        self.assertEqual(ended["stalls"], MAX_STALLS)
        self.assertIn("escalated", ended)
        self.assertIsNotNone(self.s.open_decision(rid))

    def test_one_stall_does_not_ask_a_person(self):
        rid = self.submit()
        ended = self.idle_session(rid)
        self.assertNotIn("escalated", ended)
        self.assertIsNone(self.s.open_decision(rid))

    def test_max_stalls_without_a_task_raise_a_requirement_level_decision(self):
        rid = self.submit()
        for _ in range(MAX_STALLS - 1):
            self.idle_session(rid)
        ended = self.idle_session(rid)
        d = self.s.open_decision(rid)
        self.assertEqual(ended["escalated"], d["id"])
        self.assertIsNone(d["task_id"])
        self.assertEqual(d["raised_by"], "system")
        last = self.s.sessions(rid)[-1]
        self.assertEqual(d["question"], f"连续 {MAX_STALLS} 次尝试都没有任何进展，可能卡住了。要再试一次吗？")
        self.assertEqual(d["detail"], f"最后一次：fake / plan，会话 #{last['n']}")
        # Changed behaviour: an agent's final text never reaches the question; it stays on the session row.
        self.assertNotIn("I could not decide.", d["question"])
        self.assertEqual(last["final_text"], "I could not decide.")
        self.assertEqual(d["options"], ["再试一次", ABORT_OPTION])
        self.assertEqual(self.s.requirement(rid)["status"], "draft")

    def test_max_stalls_with_an_active_task_leave_the_planner_a_note_on_that_task(self):
        # v0.12 (design 5.12, D11): an implementer going nowhere used to ask the person. Now the planner decides.
        rid, tid = self.started()
        for _ in range(MAX_STALLS):
            ended = self.idle_session(rid, "implementer", "implement", tid)
        self.assertIsNone(self.s.open_decision(rid))
        (note,) = self.s.blocking_notes(tid)
        self.assertEqual((ended["noted"], note["author"], note["topic"]), (note["id"], "system", "stalled"))
        task = self.s.task(tid)
        self.assertEqual((task["status"], task["resume_status"]), ("noted", "in_progress"))

    def test_after_the_plan_is_set_aside_the_stall_decision_is_requirement_level(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        self.s.act_session(token, "create_task", title="t", spec="s", files=["a.py"], checks=CHECKS)
        self.end(rid, token)
        self.s.act(*HUMAN, "say", requirement_id=rid, text="太复杂了，重做")  # instead of approving (design 5.13)
        for _ in range(MAX_STALLS):
            self.idle_session(rid)
        self.assertIsNone(self.s.open_decision(rid)["task_id"])
        self.assertEqual(self.s.task("T-1")["status"], "void")

    def test_stall_decision_names_the_last_session(self):
        rid = self.submit()
        self.idle_session(rid)
        token = self.begin(rid, agent="agy")["token"]
        self.end(rid, token, ok=False, text="")
        question = self.s.open_decision(rid)["question"]
        self.assertIn("最后一次：agy / plan，会话 #", self.s.open_decision(rid)["detail"])
        self.assertTrue(self.s.open_decision(rid)["detail"].endswith(f"会话 #{self.row(token)['n']}"))
        self.assertNotIn("（没有输出）", question)  # the command line shows the last output, not the question

    def test_stall_count_restarts_after_the_planner_rules(self):
        rid, tid = self.started()
        for _ in range(MAX_STALLS):
            first = self.idle_session(rid, "implementer", "implement", tid)
        ruled = self.s.act("agy", "planner", "rule_note", task_id=tid, note_id=first["noted"], verdict="let_through",
                           reason="once more")
        self.assertEqual(ruled["task_status"], "in_progress")
        ended = self.idle_session(rid, "implementer", "implement", tid)
        self.assertEqual(ended["stalls"], 1)
        self.assertNotIn("noted", ended)
        ended = self.idle_session(rid, "implementer", "implement", tid)
        self.assertEqual(ended["stalls"], MAX_STALLS)
        self.assertNotEqual(ended["noted"], first["noted"])
        self.assertEqual(self.s.decisions(rid), [], "nobody asked the person")

    def test_stall_count_restarts_after_a_person_answers(self):
        rid = self.submit()
        for _ in range(MAX_STALLS):
            self.idle_session(rid)  # the planner's own sessions: the system still asks the person
        did = self.s.open_decision(rid)["id"]
        self.s.act(*HUMAN, "answer_decision", decision_id=did, choice=0)
        self.assertEqual(self.s.stalls(rid), 0)
        ended = self.idle_session(rid)
        self.assertEqual(ended["stalls"], 1)
        self.assertNotIn("escalated", ended)
        self.assertIsNone(self.s.open_decision(rid))
        ended = self.idle_session(rid)
        self.assertEqual(ended["stalls"], MAX_STALLS)
        self.assertNotEqual(ended["escalated"], did)
        self.assertEqual(len(self.s.decisions(rid)), 2)

    def test_stall_count_restart_survives_reopening_the_store(self):
        rid = self.submit()
        for _ in range(MAX_STALLS):
            self.idle_session(rid)
        self.s.act(*HUMAN, "answer_decision", decision_id=self.s.open_decision(rid)["id"], choice=0)
        self.reopen()
        self.assertEqual(self.s.stalls(rid), 0)
        self.assertNotIn("escalated", self.idle_session(rid))

    def test_no_stall_decision_on_a_finished_requirement(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        did = self.s.act(*SYS, "escalate", requirement_id=rid, question="go on?", options=["yes", "no"])["decision_id"]
        self.end(rid, token)
        # Sessions that were running when the person ended it (a scheduler running them at once) end after.
        running = [self.begin(rid)["token"] for _ in range(MAX_STALLS)]
        self.s.act(*HUMAN, "answer_decision", decision_id=did, choice=2)  # the abort option the store adds
        self.assertEqual(self.s.requirement(rid)["status"], "aborted")
        for token in running:
            ended = self.end(rid, token, text="I could not decide.")
        self.assertNotIn("escalated", ended)
        self.assertIsNone(self.s.open_decision(rid))
        with self.assertRaisesRegex(RuleError, "finished"):  # and no new session starts on it
            self.begin(rid)


# --- the MCP server -------------------------------------------------------------------------------


class McpClient:
    """Speaks JSON-RPC lines to a real `mcp_server.py` process."""

    def __init__(self, db: str, token: str):
        env = {"PATH": os.environ.get("PATH", ""), "FREEHANDS_DB": db, "FREEHANDS_TOKEN": token}
        self.proc = subprocess.Popen([sys.executable, SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, env=env)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self.n = 0

    def _pump(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def send(self, msg: dict) -> None:
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def recv(self, timeout: float = 15) -> dict:
        line = self.lines.get(timeout=timeout)
        if line is None:
            self.proc.wait(timeout=5)
            raise AssertionError(f"the MCP server exited (code {self.proc.returncode}): "
                                 f"{self.proc.stderr.read()[-800:]}")
        return json.loads(line)

    def request(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        reply = self.recv()
        assert reply.get("id") == self.n, reply
        return reply

    def call(self, name: str, **args) -> dict:
        return self.request("tools/call", {"name": name, "arguments": args})["result"]

    def tool_names(self) -> list[str]:
        return [t["name"] for t in self.request("tools/list")["result"]["tools"]]

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()


class McpServer(StoreCase):
    def server(self, token: str) -> McpClient:
        client = McpClient(self.path, token)
        self.addCleanup(client.close)
        return client

    def test_initialize_echoes_the_protocol_version_and_offers_tools(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        reply = client.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                              "clientInfo": {"name": "test", "version": "0"}})
        self.assertEqual(reply["jsonrpc"], "2.0")
        result = reply["result"]
        self.assertEqual(result["protocolVersion"], "2025-03-26")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["serverInfo"]["name"], "onto")

    def test_notifications_get_no_reply(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(client.request("ping")["result"], {})

    def test_unknown_method_is_a_jsonrpc_error(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        reply = client.request("resources/list")
        self.assertEqual(reply["error"]["code"], -32601)

    def test_tools_list_is_exactly_tools_for_role_and_purpose(self):
        rid, tid = self.started()
        for (role, purpose), expected in BY_PURPOSE.items():
            with self.subTest(role=role, purpose=purpose):
                token = self.begin(rid, role, purpose, None if purpose == "plan" else tid)["token"]
                client = self.server(token)
                self.assertEqual(client.tool_names(), tools_for(role, purpose))
                self.assertEqual(client.tool_names(), expected)
                client.close()

    def test_every_listed_tool_has_annotations_and_a_closed_input_schema(self):
        rid, tid = self.started()
        for role, purpose in BY_PURPOSE:
            client = self.server(self.begin(rid, role, purpose, tid)["token"])
            for tool in client.request("tools/list")["result"]["tools"]:
                with self.subTest(role=role, purpose=purpose, tool=tool["name"]):
                    hints = tool["annotations"]
                    self.assertEqual(set(hints), {"readOnlyHint", "destructiveHint", "openWorldHint"})
                    self.assertEqual(hints["readOnlyHint"], tool["name"].startswith("get_"))
                    self.assertIs(hints["openWorldHint"], False)
                    self.assertEqual(tool["inputSchema"]["type"], "object")
                    self.assertIs(tool["inputSchema"]["additionalProperties"], False)
                    self.assertEqual(tool, TOOLS[tool["name"]])
            client.close()

    def test_a_listed_read_tool_returns_its_result_as_json_text(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        result = client.call("get_requirement")
        self.assertIs(result["isError"], False)
        self.assertEqual(result["content"][0]["type"], "text")
        self.assertEqual(json.loads(result["content"][0]["text"])["requirement"]["text"], REQ)

    def test_a_listed_write_tool_changes_the_store(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        result = client.call("create_task", title="t", spec="s", files=["pager.py"], checks=CHECKS)
        self.assertIs(result["isError"], False)
        self.assertEqual(json.loads(result["content"][0]["text"])["task_id"], "T-1")
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")

    def test_a_tool_outside_the_list_is_refused_and_does_not_reach_the_store(self):
        rid, tid = self.started()
        client = self.server(self.begin(rid, "implementer", "implement", tid)["token"])
        events = len(self.s.events())
        for name in ("report_defect", "write_report", "begin_session", "merge", "no_such_tool"):
            with self.subTest(tool=name):
                result = client.call(name)
                self.assertIs(result["isError"], True)
                self.assertIn("not available in this session", result["content"][0]["text"])
        self.assertEqual(len(self.s.events()), events)

    def test_a_planner_in_a_plan_session_cannot_call_ruling_tools(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        result = client.call("extend_rounds", reason="x")
        self.assertIs(result["isError"], True)
        self.assertIn("not available", result["content"][0]["text"])

    def test_a_rule_refusal_comes_back_as_an_error_starting_with_refused(self):
        rid = self.submit()
        token = self.begin(rid)["token"]
        client = self.server(token)
        result = client.call("create_task", title="t", spec="s", files=["a.py"], checks=["only one"])
        self.assertIs(result["isError"], True)
        body = result["content"][0]["text"]
        self.assertTrue(body.startswith("Refused: "), body)
        self.assertIn("at least two acceptance checks", body)
        e = self.last_event()
        self.assertEqual((e["action"], e["ok"], e["session"]), ("create_task", 0, self.row(token)["n"]))

    def test_bound_arguments_through_mcp_are_refused(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        result = client.call("get_requirement", requirement_id="R-9")
        self.assertIs(result["isError"], True)
        self.assertTrue(result["content"][0]["text"].startswith("Refused: "))
        self.assertIn("do not pass them", result["content"][0]["text"])

    def test_missing_arguments_come_back_as_a_refusal(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        result = client.call("reply", text="only the text, no kind")
        self.assertIs(result["isError"], True)
        self.assertTrue(result["content"][0]["text"].startswith("Refused: bad arguments"))

    def test_a_wrongly_typed_argument_is_a_refusal_not_a_dead_server(self):
        # A model can send a number where the schema says string; the server must answer, not crash.
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        result = client.call("reply", kind="ask", text=123)
        self.assertIs(result["isError"], True)
        self.assertTrue(result["content"][0]["text"].startswith("Refused: "))
        self.assertIn("`text` must be a string, got int", result["content"][0]["text"])
        self.assertEqual(client.request("ping")["result"], {})

    def test_the_server_keeps_serving_valid_calls_after_bad_typed_ones(self):
        rid = self.submit()
        client = self.server(self.begin(rid)["token"])
        for args in ({"title": "t", "spec": "s", "files": "pager.py", "checks": CHECKS},  # a string, not a list
                     {"title": "t", "spec": "s", "files": ["pager.py"], "checks": "two checks"},
                     {"title": ["t"], "spec": "s", "files": ["pager.py"], "checks": CHECKS},
                     {"title": "t", "spec": "s", "files": [1, 2], "checks": CHECKS}):
            with self.subTest(args=args):
                result = client.call("create_task", **args)
                self.assertIs(result["isError"], True)
                self.assertTrue(result["content"][0]["text"].startswith("Refused: "), result)
                self.assertIn("must be", result["content"][0]["text"])
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        read = client.call("get_requirement")
        self.assertIs(read["isError"], False)
        self.assertEqual(json.loads(read["content"][0]["text"])["requirement"]["id"], rid)
        wrote = client.call("create_task", title="t", spec="s", files=["pager.py"], checks=CHECKS)
        self.assertIs(wrote["isError"], False, wrote)
        self.assertEqual(json.loads(wrote["content"][0]["text"])["task_id"], "T-1")
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")

    def test_a_token_revoked_while_the_server_runs_is_refused(self):
        rid = self.submit()
        old = self.begin(rid, agent="agy")["token"]
        client = self.server(old)
        self.assertIs(client.call("get_requirement")["isError"], False)
        new = self.begin(rid)["token"]  # a newer session takes over the requirement
        for name, args in (("get_requirement", {}),
                           ("reply", {"kind": "ask", "text": "q"}),
                           ("create_task", {"title": "t", "spec": "s", "files": ["a.py"], "checks": CHECKS})):
            with self.subTest(tool=name):
                result = client.call(name, **args)
                self.assertIs(result["isError"], True)
                self.assertTrue(result["content"][0]["text"].startswith("Refused: "))
                self.assertIn(REVOKED, result["content"][0]["text"])
        refused = [e for e in self.s.events() if e["session"] == self.row(old)["n"] and not e["ok"]]
        self.assertEqual([e["action"] for e in refused], ["get_requirement", "reply", "create_task"])
        self.assertEqual(self.s.requirement(rid)["status"], "draft")
        self.assertEqual(self.s.decisions(rid), [])
        self.assertEqual(self.s.turns(rid), [])
        self.assertIs(self.server(new).call("get_requirement")["isError"], False)

    def test_a_server_started_with_a_revoked_token_refuses_its_calls(self):
        rid = self.submit()
        old = self.begin(rid)["token"]
        self.begin(rid)
        result = self.server(old).call("get_requirement")
        self.assertIs(result["isError"], True)
        self.assertIn(REVOKED, result["content"][0]["text"])

    def test_an_unknown_token_gets_no_tools(self):
        self.submit()
        client = self.server("not-a-token")
        self.assertEqual(client.tool_names(), [])
        result = client.call("get_requirement")
        self.assertIs(result["isError"], True)

    def test_identity_comes_only_from_the_token(self):
        r1, t1 = self.started()
        r2 = self.submit("second requirement")
        client = self.server(self.begin(r2)["token"])
        got = json.loads(client.call("get_requirement")["content"][0]["text"])
        self.assertEqual(got["requirement"]["id"], r2)
        self.assertEqual(got["plans"], [])


# --- reaping leftover harness processes (C2) -----------------------------------------------------


class Reap(unittest.TestCase):
    def spawn(self) -> subprocess.Popen:
        proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(self._cleanup, proc)
        deadline = time.time() + 5
        while not scheduler.proc_start(proc.pid) and time.time() < deadline:
            time.sleep(0.02)
        return proc

    @staticmethod
    def _cleanup(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    def assert_killed(self, proc: subprocess.Popen) -> None:
        self.assertEqual(proc.wait(timeout=5), -signal.SIGKILL)

    def assert_alive(self, proc: subprocess.Popen) -> None:
        time.sleep(0.2)
        self.assertIsNone(proc.poll())

    def test_proc_start_reads_the_start_time_of_a_live_process(self):
        proc = self.spawn()
        self.assertTrue(scheduler.proc_start(proc.pid))
        self.assertEqual(scheduler.proc_start(proc.pid), scheduler.proc_start(proc.pid))

    def test_reap_kills_a_process_group_whose_start_time_matches(self):
        proc = self.spawn()
        killed = scheduler.reap([{"n": 1, "pgid": proc.pid, "proc_start": scheduler.proc_start(proc.pid)}])
        self.assertEqual(killed, [proc.pid])
        self.assert_killed(proc)

    def test_reap_does_not_kill_when_the_start_time_differs(self):
        proc = self.spawn()
        killed = scheduler.reap([{"n": 1, "pgid": proc.pid, "proc_start": "Mon Jan  1 00:00:00 2001"}])
        self.assertEqual(killed, [])
        self.assert_alive(proc)

    def test_reap_does_not_kill_without_a_recorded_start_time(self):
        proc = self.spawn()
        self.assertEqual(scheduler.reap([{"n": 1, "pgid": proc.pid, "proc_start": None}]), [])
        self.assertEqual(scheduler.reap([{"n": 1, "pgid": proc.pid, "proc_start": ""}]), [])
        self.assert_alive(proc)

    def test_reap_skips_a_process_that_is_gone(self):
        proc = self.spawn()
        start = scheduler.proc_start(proc.pid)
        proc.kill()
        proc.wait()
        self.assertEqual(scheduler.reap([{"n": 1, "pgid": proc.pid, "proc_start": start}]), [])

    def test_reap_kills_the_whole_group(self):
        leader = subprocess.Popen(["sh", "-c", "sleep 60 & echo $!; wait"], start_new_session=True,
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(self._cleanup, leader)
        child = int(leader.stdout.readline())
        leader.stdout.close()
        start = scheduler.proc_start(leader.pid)
        self.assertEqual(scheduler.reap([{"n": 1, "pgid": leader.pid, "proc_start": start}]), [leader.pid])
        self.assert_killed(leader)
        deadline = time.time() + 5
        while scheduler.proc_start(child) and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(scheduler.proc_start(child), "")

    def leaderless_group(self) -> tuple[int, int]:
        """A process group whose leader has exited (and been waited for), leaving one child alive."""
        leader = subprocess.Popen(["sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!"], start_new_session=True,
                                  stdout=subprocess.PIPE, text=True)
        child = int(leader.stdout.readline())
        leader.stdout.close()
        leader.wait(timeout=5)  # reaped: no zombie keeps the leader pid in the process table
        self.addCleanup(self._kill_pid, child)
        deadline = time.time() + 5
        while not scheduler.proc_start(child) and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(scheduler.proc_start(leader.pid), "")
        self.assertTrue(scheduler.proc_start(child))
        return leader.pid, child

    @staticmethod
    def _kill_pid(pid: int) -> None:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def wait_gone(self, pid: int) -> None:
        deadline = time.time() + 5
        while scheduler.proc_start(pid) and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(scheduler.proc_start(pid), "")

    def test_reap_kills_a_group_whose_leader_exited_but_whose_child_started_after_the_session(self):
        started = time.time()
        pgid, child = self.leaderless_group()
        killed = scheduler.reap([{"n": 1, "pgid": pgid, "proc_start": "Mon Jan  1 00:00:00 2001",
                                  "started": started}])
        self.assertEqual(killed, [pgid])
        self.wait_gone(child)

    def test_reap_leaves_a_leaderless_group_alone_when_its_members_predate_the_session(self):
        pgid, child = self.leaderless_group()
        killed = scheduler.reap([{"n": 1, "pgid": pgid, "proc_start": "x", "started": time.time() + 3600}])
        self.assertEqual(killed, [])
        time.sleep(0.2)
        self.assertTrue(scheduler.proc_start(child))

    def test_reap_leaves_alone_a_group_whose_leader_pid_has_a_different_start_time(self):
        # The leader pid is alive but belongs to some later process: its start time decides, even though
        # every member started after the (recorded) session start.
        leader = subprocess.Popen(["sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!; wait"], start_new_session=True,
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(self._cleanup, leader)
        child = int(leader.stdout.readline())
        leader.stdout.close()
        self.addCleanup(self._kill_pid, child)
        killed = scheduler.reap([{"n": 1, "pgid": leader.pid, "proc_start": "Mon Jan  1 00:00:00 2001",
                                  "started": 0}])
        self.assertEqual(killed, [])
        self.assert_alive(leader)
        self.assertTrue(scheduler.proc_start(child))

    def test_begin_session_hands_back_a_revoked_process_that_reap_kills(self):
        d = tempfile.mkdtemp(prefix="fh-reap-")
        self.addCleanup(shutil.rmtree, d, True)
        store = Store(os.path.join(d, "freehands.db"))
        self.addCleanup(store.close)
        rid = store.act(*HUMAN, "submit_requirement", text=REQ)["requirement_id"]
        settle(store, rid)
        token = store.act(*SYS, "begin_session", requirement_id=rid, agent="dsh", role="planner",
                          purpose="plan")["token"]
        proc = self.spawn()
        store.act(*SYS, "set_session_process", requirement_id=rid, token=token, pgid=proc.pid,
                  proc_start=scheduler.proc_start(proc.pid))
        revoked = store.act(*SYS, "begin_session", requirement_id=rid, agent="dsh", role="planner",
                            purpose="plan")["revoked"]
        self.assertEqual(scheduler.reap(revoked), [proc.pid])
        self.assert_killed(proc)


# --- through the scheduler, with the fake harness --------------------------------------------------


class SchedulerCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fh-sessions-cli-")
        self.home = os.path.join(self.dir, "home")
        self.modes: dict[str, str] = {}
        self.assertEqual(self.cli("init", "--planner", FAKE["planner"], "--implementer", FAKE["implementer"],
                                  "--reviewer", FAKE["reviewer"]).returncode, 0)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FH_", "FREEHANDS_"))}
        env.update(FREEHANDS_HOME=self.home, PYTHONPATH=ROOT, **self.modes)
        return subprocess.run([sys.executable, "-m", "freehands", *args], cwd=ROOT, env=env, capture_output=True,
                              text=True, timeout=60)

    def store(self) -> Store:
        store = Store(os.path.join(self.home, "freehands.db"))
        self.addCleanup(store.close)
        return store


class SchedulerStalls(SchedulerCase):
    def test_a_planner_that_never_acts_raises_a_requirement_level_decision(self):
        self.modes["FH_PLAN_MODE"] = "lazy"
        self.cli("submit", REQ)
        run = self.cli("run")
        self.assertEqual(run.returncode, 3, run.stdout + run.stderr)
        store = self.store()
        sessions = store.sessions("R-1")
        # The direction is settled first (design 5.13: the fake does that for a planner with nothing to ask).
        self.assertEqual([(s["purpose"], s["progressed"]) for s in sessions],
                         [("converse", 1)] + [("plan", 0)] * MAX_STALLS)
        d = store.open_decision("R-1")
        self.assertIsNone(d["task_id"])
        self.assertEqual(d["raised_by"], "system")
        self.assertIn("WAITING FOR A PERSON", run.stdout)

    def test_stalls_add_up_across_scheduler_processes(self):
        self.modes["FH_PLAN_MODE"] = "lazy"
        self.cli("submit", REQ)
        self.cli("run", "--max-steps", "1")  # the direction is settled (design 5.13), then the fuse stops it
        self.cli("run", "--max-steps", "1")  # the scan before the plan (design 5.14): a new project, so it is skipped
        first = self.cli("run", "--max-steps", "1")  # one lazy session, then the fuse stops this process
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        self.assertIsNone(self.store().open_decision("R-1"))
        second = self.cli("run", "--max-steps", "1")  # a new process: the second lazy session
        self.assertIn("no progress (2 in a row)", second.stdout)
        self.assertIsNotNone(self.store().open_decision("R-1"))
        self.assertEqual(self.cli("run").returncode, 3)
        self.assertEqual(len(self.store().sessions("R-1")), 1 + MAX_STALLS)

    def test_a_lazy_implementer_goes_to_the_planner_then_to_a_person_and_the_count_restarts_after_an_answer(self):
        self.cli("submit", REQ)
        self.assertEqual(self.cli("run").returncode, 3)
        self.assertEqual(self.cli("approve", "R-1").returncode, 0)
        self.modes["FH_IMPL_MODE"] = "lazy"
        self.assertEqual(self.cli("run").returncode, 3)
        store = self.store()
        d = store.open_decision("R-1")
        self.assertEqual((d["task_id"], d["role"]), ("T-1", "planner"), "the second time, the planner asks")
        self.assertEqual([m["topic"] for m in store.memos("R-1")], ["stalled", "stalled"])
        self.assertEqual(store.task("T-1")["resume_status"], "in_progress")
        self.assertEqual(self.cli("answer", d["id"], "0").returncode, 0)
        self.assertEqual(store.stalls("R-1"), 0)
        self.assertEqual(store.task("T-1")["status"], "noted", "the answer goes to the planner, who rules")
        self.assertEqual(self.cli("run").returncode, 3)
        self.assertNotEqual(store.open_decision("R-1")["id"], d["id"])
        self.assertEqual(len(store.decisions("R-1")), 2)

    def test_a_finished_session_leaves_no_valid_token(self):
        self.cli("submit", REQ)
        self.cli("run")
        self.assertEqual([s["valid"] for s in self.store().sessions("R-1")], [0, 0])

    def test_each_step_reaps_a_leftover_harness_from_an_earlier_scheduler(self):
        self.cli("submit", REQ)
        ghost = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(lambda: (ghost.poll() is None and ghost.kill(), ghost.wait()))
        deadline = time.time() + 5
        while not scheduler.proc_start(ghost.pid) and time.time() < deadline:
            time.sleep(0.02)
        store = self.store()
        token = store.act(*SYS, "begin_session", requirement_id="R-1", agent="dsh", role="planner",
                          purpose="plan")["token"]
        store.act(*SYS, "set_session_process", requirement_id="R-1", token=token, pgid=ghost.pid,
                  proc_start=scheduler.proc_start(ghost.pid))
        run = self.cli("run")
        self.assertEqual(run.returncode, 3, run.stdout + run.stderr)
        self.assertIn(f"killed leftover harness process groups: [{ghost.pid}]", run.stdout)
        self.assertEqual(ghost.wait(timeout=5), -signal.SIGKILL)
        self.assertIn(REVOKED, str(self._refusal(store, token)))

    @staticmethod
    def _refusal(store: Store, token: str) -> str:
        try:
            store.act_session(token, "get_requirement")
        except RuleError as refusal:
            return str(refusal)
        return "not refused"


if __name__ == "__main__":
    unittest.main()
