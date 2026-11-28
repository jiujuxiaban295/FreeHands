"""M4.5 (design section 13, appendix E): the reviewer's revision and the account's usage limit.

    E1  the reviewer prompt says what counts as a defect
    E6  ids are the highest number in use plus one
    E7  the reviewer reads everything and writes only a temp directory of its own
    E8  a usage limit is recognised, pauses its harness, and is not a stall (design 8.6, its test list)
    and the rule table of extreme inputs counts defects in the event log without changing anything

No model is called. The flow tests drive the scheduler with the fake harness; a reviewer that hits
the limit writes Codex's own words to stderr and fails, as the real one ends its turn.

Run:  python3 -m unittest tests.test_m45 -v
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from freehands import limits, prompts  # noqa: E402
from freehands.adapters import base, codex  # noqa: E402
from freehands.adapters.base import Launch, Run, mark_limit, usage_limit  # noqa: E402
from freehands.store import (ABORT_OPTION, CONTINUE_OPTION, MAX_STALLS, PAUSE_FIRST_S, PAUSE_MAX_S,  # noqa: E402
                             Store)
from tests import scenarios  # noqa: E402
from tests.test_flow import FlowCase  # noqa: E402
from tests.test_rules import StoreCase  # noqa: E402

CODEX_LIMIT = ("You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
               "https://chatgpt.com/settings/usage to purchase more credits or try again at 9:56 PM.")
LIMITED = "fake:tests.test_m45:reviewer_limited"


# --- scripted agents ----------------------------------------------------------------------------

def reviewer_limited(agent) -> str:
    """Hits the account's limit (FH_LIMIT_TEXT) while the file FH_LIMIT_FILE holds a number above zero,
    counting it down; then it is the ordinary reviewer. With no file, it always hits the limit."""
    path = os.environ.get("FH_LIMIT_FILE", "")
    left = 1
    if path:
        left = 0
        if os.path.exists(path):
            with open(path) as f:
                left = int(f.read())
    if left > 0:
        if path:
            with open(path, "w") as f:
                f.write(str(left - 1))
        agent.call("get_task")
        sys.stderr.write(os.environ.get("FH_LIMIT_TEXT", CODEX_LIMIT) + "\n")
        sys.stderr.flush()
        raise SystemExit(1)
    return scenarios.reviewer(agent)


def reviewer_writes_tmp(agent) -> str:
    """Writes a file under TMPDIR and reports where, then approves like the strict reviewer."""
    tmp = os.environ.get("TMPDIR", "")
    with open(os.path.join(REPO, os.environ["FH_TMP_REPORT"]), "a") as f:
        f.write(json.dumps({"tmpdir": tmp, "exists": os.path.isdir(tmp)}) + "\n")
    with open(os.path.join(tmp, "scratch.txt"), "w") as f:
        f.write("x")
    return scenarios.reviewer(agent)


def probe_agent(agent) -> str:
    """What the connection probe asks of a real agent: one call, then the word it was told."""
    agent.call("get_requirement")
    return "PROBE-AGAIN" if agent.nudge else "PROBE-OK"


class ConnectionProbe(unittest.TestCase):
    def test_the_probe_runs_through_the_adapter_and_reads_the_report(self):
        from freehands import probe
        results = {name: ok for name, ok, _ in probe.probe("fake:tests.test_m45:probe_agent") if name != "(notes)"}
        self.assertEqual(results, {"start": True, "tools": True, "resume": True,
                                   "usage": False})  # the fake harness reports no tokens


# ====================================================================================================
# E1, E6 and the rule table
# ====================================================================================================

class ReviewerPrompt(unittest.TestCase):
    def test_the_realistic_standard_replaced_probe_edge_cases(self):
        self.assertNotIn("probe edge cases yourself", prompts.REVIEW)
        self.assertIn(prompts.REALISTIC, prompts.REVIEW)
        self.assertTrue(prompts.REALISTIC.endswith("If realistic use violates no check, approve."))

    def test_it_is_the_text_the_replays_used(self):
        """spike/v02/review_variants.py rebuilds the replayed prompt from the old one: they must agree."""
        sys.path.insert(0, os.path.join(REPO, "spike", "v02"))
        try:
            import review_variants
        finally:
            sys.path.pop(0)
        self.assertEqual(review_variants.PROMPT_REALISTIC, prompts.REVIEW)
        self.assertIn("probe edge cases yourself", review_variants.BASE)


class Ids(StoreCase):
    def test_an_id_is_never_handed_out_twice_after_a_row_is_deleted(self):
        rid, tid = self.in_review()
        first, second = self.report(tid), self.report(tid, summary="another problem")
        self.s.db.execute("DELETE FROM defects WHERE id = ?", (first,))  # a store rewound for a replay
        third = self.report(tid, summary="a third problem")
        self.assertNotIn(third, (first, second))
        self.assertEqual(third, f"D-{int(second.split('-')[1]) + 1}")

    def test_ids_of_different_prefixes_in_one_table_do_not_mix(self):
        rid, tid = self.in_review()  # checks C-1.. and changes CH-1.. live in different tables
        self.assertEqual(self.s.latest_change(tid)["id"], "CH-1")
        self.assertEqual(self.check_ids(tid), ["C-1", "C-2"])


class ExtremeInputStats(StoreCase):
    def test_hits_go_to_the_event_log_and_not_to_the_reviewer(self):
        rid, tid = self.in_review()
        result = self.do("reviewer", "report_defect", task_id=tid, check_id=self.check_ids(tid)[0], file="pager.py",
                         summary="paginate(list(range(10)), 10**5000, 1) hangs")
        self.assertEqual(set(result), {"defect_id", "status"})
        detail = json.loads(self.last_event()["detail"])
        self.assertEqual(detail["stats"], {"extreme": ["exponent"]})
        self.assertNotIn("_log_only", detail["result"])
        self.assertEqual(self.s.defects(tid)[0]["status"], "open")  # nothing else changes

    def test_an_ordinary_defect_has_no_hit(self):
        rid, tid = self.in_review()
        self.report(tid, summary="paginate([1, 2], 0, 1) returns [] instead of raising ValueError")
        self.assertEqual(json.loads(self.last_event()["detail"])["stats"], {"extreme": []})

    def test_the_table_is_the_spikes(self):
        sys.path.insert(0, os.path.join(REPO, "spike", "v02"))
        try:
            import limits as spike_limits
        finally:
            sys.path.pop(0)
        for text in ("1e-999999", "a 29-digit amount", "'9'*4301", "chr(1)", "mean([])", "2**63", "订单号 12345678901234567890"):
            self.assertEqual(limits.classes(text), spike_limits.classes(text), text)


# ====================================================================================================
# E7: the reviewer's sandbox
# ====================================================================================================

class CodexSandbox(unittest.TestCase):
    def launch(self, **kw) -> Launch:
        return Launch(cwd="/w", prompt="p", mcp_env={"FREEHANDS_TOKEN": "t"}, role="reviewer", purpose="review",
                      writable=False, **kw)

    def test_a_writer_gets_the_workspace(self):
        writer = Launch(cwd="/w", prompt="p", mcp_env={}, role="implementer", purpose="implement", writable=True,
                        tmp_dir="/ignored")
        self.assertEqual(codex.sandbox(writer), ["-s", "workspace-write"])

    def test_a_reviewer_reads_everything_and_writes_only_its_temp_directory(self):
        args = codex._base(self.launch(tmp_dir="/home/fh/tmp/abcd1234"))
        self.assertNotIn("-s", args)  # Codex refuses -s together with a permissions profile
        self.assertIn('permissions.review.filesystem={":root"="read","/home/fh/tmp/abcd1234"="write"}', args)
        self.assertIn('default_permissions="review"', args)

    def test_without_a_temp_directory_it_stays_read_only(self):
        self.assertEqual(codex.sandbox(self.launch()), ["-s", "read-only"])

    @unittest.skipUnless(shutil.which("codex"), "codex is not installed")
    def test_under_codex_tests_write_temp_files_and_the_tree_stays_untouched(self):
        """design 9.9 with Codex's own sandbox, no model: `codex sandbox` runs commands as a session would."""
        import subprocess
        tree = tempfile.mkdtemp(prefix="fh-sandbox-")
        tmp = tempfile.mkdtemp(prefix="fh-sandbox-tmp-")
        self.addCleanup(shutil.rmtree, tree, ignore_errors=True)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        with open(os.path.join(tree, "README.md"), "w") as f:
            f.write("untouched\n")
        args = codex.sandbox(self.launch(tmp_dir=tmp))
        script = ("python3 -c \"import tempfile; f = tempfile.NamedTemporaryFile(delete=False); f.write(b'x'); "
                  "print('TMPOK', f.name)\"; echo tamper >> README.md && echo APPENDED")
        proc = subprocess.run(["codex", "sandbox", *args, "-P", "review", "--", "/bin/sh", "-c", script], cwd=tree,
                              capture_output=True, text=True, env={**os.environ, "TMPDIR": tmp + "/"}, timeout=120)
        out = proc.stdout + proc.stderr
        if "Usage: codex sandbox" in out or "unexpected argument" in out:
            self.skipTest(f"this codex has another sandbox command line: {out[-300:]}")
        self.assertIn("TMPOK", out)
        self.assertNotIn("APPENDED", out)
        with open(os.path.join(tree, "README.md")) as f:
            self.assertEqual(f.read(), "untouched\n")


class ReviewerTempDirectory(FlowCase):
    def test_the_reviewer_gets_its_own_temp_directory_and_it_is_removed(self):
        report = os.path.relpath(os.path.join(self.tmp, "tmp-report.jsonl"), REPO)
        os.environ["FH_TMP_REPORT"] = report
        self.cli("config", "harness.reviewer", "fake:tests.test_m45:reviewer_writes_tmp")
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        with open(os.path.join(REPO, report)) as f:
            seen = [json.loads(line) for line in f]
        self.assertTrue(seen)
        root = os.path.join(os.path.realpath(self.home), "tmp")
        for s in seen:
            self.assertTrue(s["exists"])
            self.assertEqual(os.path.dirname(os.path.realpath(s["tmpdir"].rstrip("/"))), root)
        self.assertEqual(os.listdir(root) if os.path.isdir(root) else [], [])  # removed when each session ended

    def test_a_leftover_temp_directory_is_removed_when_the_scheduler_starts(self):
        left = os.path.join(self.home, "tmp", "deadbeef")
        os.makedirs(left)
        self.cli("run")
        self.assertFalse(os.path.exists(left))


# ====================================================================================================
# E8: recognising the limit
# ====================================================================================================

class Recognising(unittest.TestCase):
    NOW = datetime.datetime(2026, 11, 28, 18, 30).timestamp()

    def test_codex_says_when_it_comes_back(self):
        kind, when = usage_limit(CODEX_LIMIT, self.NOW)
        self.assertEqual(kind, "timed")
        self.assertEqual(datetime.datetime.fromtimestamp(when), datetime.datetime(2026, 11, 28, 21, 56))

    def test_a_time_already_past_is_tomorrow(self):
        _, when = usage_limit(CODEX_LIMIT, datetime.datetime(2026, 11, 28, 22, 0).timestamp())
        self.assertEqual(datetime.datetime.fromtimestamp(when), datetime.datetime(2026, 11, 29, 21, 56))

    def test_other_shapes(self):
        cases = {
            "usage limit reached; try again at Nov 30th, 2026 9:56 AM": ("timed", datetime.datetime(2026, 11, 30, 9, 56)),
            "Rate limit reached, try again in 20m": ("timed", datetime.datetime(2026, 11, 28, 18, 50)),
            "HTTP 429 Too Many Requests": ("timed", None),
            "quota exceeded": ("timed", None),
            "Error: insufficient balance": ("balance", None),
            "billing hard limit reached": ("balance", None),
            "tests failed at line 429": (None, None),
            "exit status 1": (None, None),
            "": (None, None),
        }
        for text, (kind, when) in cases.items():
            with self.subTest(text=text):
                got_kind, got_when = usage_limit(text, self.NOW)
                self.assertEqual(got_kind, kind)
                self.assertEqual(got_when and datetime.datetime.fromtimestamp(got_when), when)

    def test_only_a_failed_run_is_looked_at(self):
        self.assertIsNone(mark_limit(Run("codex", True, error="usage limit")).limited)
        run = mark_limit(Run("codex", False, error=json.dumps({"type": "turn.failed", "error": {"message": CODEX_LIMIT}},
                                                               ensure_ascii=False)))
        self.assertEqual(run.limited, "timed")
        self.assertIsNotNone(run.resets_at)

    def test_codex_parse_and_mark_together(self):
        events = [{"type": "thread.started", "thread_id": "x"},
                  {"type": "turn.failed", "error": {"message": CODEX_LIMIT}}]
        run = mark_limit(codex.parse(1, events, "", False))
        self.assertEqual((run.ok, run.limited), (False, "timed"))


# ====================================================================================================
# E8: the store's pause table and the account question
# ====================================================================================================

class Pauses(StoreCase):
    H = "codex"

    def limited_session(self, rid, tid=None, kind="timed", resets_at=None, text="usage limit", role="reviewer"):
        token = self.do("system", "begin_session", requirement_id=rid, task_id=tid, agent="codex", role=role,
                        purpose="review" if role == "reviewer" else "plan", harness=self.H)["token"]
        return self.do("system", "end_session", requirement_id=rid, token=token, ok=False, error=text,
                       limited=kind, resets_at=resets_at, limit_text=text)

    def plain_session(self, rid, tid=None, ok=True):
        token = self.do("system", "begin_session", requirement_id=rid, task_id=tid, agent="codex", role="reviewer",
                        purpose="review", harness=self.H)["token"]
        return self.do("system", "end_session", requirement_id=rid, token=token, ok=ok)

    def expire(self):
        self.s.db.execute("UPDATE quota_pauses SET until = ?", (time.time() - 1,))

    def test_a_timed_limit_pauses_until_it_says_and_asks_nobody(self):
        rid, tid = self.in_review()
        when = time.time() + 3600
        ended = self.limited_session(rid, tid, resets_at=when)
        self.assertEqual(ended["paused"]["until"], when)
        self.assertEqual(self.s.pause(self.H)["until"], when)
        self.assertIsNone(self.s.open_decision(rid))
        self.assertEqual(self.s.open_account_decisions(), [])
        self.assertEqual(self.s.next_resume(), when)
        self.assertIsNone(self.s.pause("dsh"))  # other harnesses go on

    def test_a_limited_session_is_not_a_stall_and_does_not_end_a_streak(self):
        rid, tid = self.in_review()
        for _ in range(4):
            ended = self.limited_session(rid, tid, resets_at=time.time() + 60)
            self.assertEqual(ended["stalls"], 0)
        self.assertIsNone(self.s.open_decision(rid))
        self.plain_session(rid, tid)  # no verdict: a stall
        self.limited_session(rid, tid, resets_at=time.time() + 60)
        self.expire()
        ended = self.plain_session(rid, tid)
        self.assertEqual(ended["stalls"], MAX_STALLS)  # the limited one between them neither counted nor broke it
        self.assertIn("escalated", ended)

    def test_a_limited_review_that_filed_defects_is_passed_over(self):
        rid, tid = self.in_review()
        self.plain_session(rid, tid)  # stall 1
        token = self.do("system", "begin_session", requirement_id=rid, task_id=tid, agent="codex", role="reviewer",
                        purpose="review", harness=self.H)["token"]
        self.s.act_session(token, "report_defect", check_id=self.check_ids(tid)[0], file="pager.py", summary="x")
        self.do("system", "end_session", requirement_id=rid, token=token, ok=False, limited="timed",
                resets_at=time.time() + 60)
        self.expire()
        self.assertEqual(self.plain_session(rid, tid)["stalls"], MAX_STALLS)

    def test_with_no_time_the_pause_doubles_up_to_two_hours(self):
        rid, tid = self.in_review()
        waits = []
        for _ in range(5):
            before = time.time()
            until = self.limited_session(rid, tid)["paused"]["until"]
            waits.append(round(until - before, -1))
            self.expire()
        self.assertEqual(waits, [PAUSE_FIRST_S, 2 * PAUSE_FIRST_S, 4 * PAUSE_FIRST_S, PAUSE_MAX_S, PAUSE_MAX_S])

    def test_sessions_hitting_it_together_are_one_hit(self):
        rid, tid = self.in_review()
        r2 = self.submit("另一个需求")
        tokens = [self.do("system", "begin_session", requirement_id=r, agent="codex", role="planner", purpose="plan",
                          harness=self.H)["token"] for r in (rid, r2)]
        untils = [self.do("system", "end_session", requirement_id=r, token=t, ok=False, limited="timed")["paused"]["until"]
                  for r, t in zip((rid, r2), tokens)]
        self.assertAlmostEqual(untils[1] - untils[0], 0, delta=2)  # not doubled: both started before the pause
        self.assertEqual(self.s.pause(self.H)["streak"], 1)

    def test_a_normal_session_after_the_pause_starts_the_doubling_over(self):
        rid, tid = self.in_review()
        self.limited_session(rid, tid)
        self.expire()
        self.limited_session(rid, tid)
        self.assertEqual(self.s.pause(self.H)["streak"], 2)
        self.expire()
        self.plain_session(rid, tid)
        before = time.time()
        self.assertAlmostEqual(self.limited_session(rid, tid)["paused"]["until"] - before, PAUSE_FIRST_S, delta=5)

    def test_two_longest_pauses_with_no_word_mean_a_person_is_asked(self):
        rid, tid = self.in_review()
        for _ in range(5):
            self.limited_session(rid, tid)
            self.expire()
        ended = self.limited_session(rid, tid)
        self.assertIsNone(ended["paused"]["until"])
        self.assertEqual(len(self.s.open_account_decisions()), 1)

    def test_a_balance_error_asks_one_question_that_stops_nothing_else(self):
        rid, tid = self.in_review()
        ended = self.limited_session(rid, tid, kind="balance", text="insufficient balance")
        did = ended["paused"]["decision_id"]
        self.assertTrue(did)
        self.assertIsNone(self.s.pause(self.H)["until"])
        d = self.s.open_account_decisions(rid)[0]
        self.assertEqual((d["id"], d["task_id"], d["harness"], d["options"]), (did, None, self.H,
                                                                                 [CONTINUE_OPTION, ABORT_OPTION]))
        self.assertNotIn(self.H, d["question"])  # plain words; the harness is in the detail
        self.assertIn(self.H, d["detail"])
        # It stops no chain: the requirement has no open question, and the task's own questions still work.
        self.assertIsNone(self.s.open_decision(rid))
        self.assertEqual(self.s.task(tid)["status"], "in_review")
        self.limited_session(rid, tid, kind="balance", text="insufficient balance")
        self.assertEqual(len(self.s.open_account_decisions()), 1)  # one per harness at a time
        # The task can still stop for its own question while the account question is open.
        self.do("reviewer", "escalate", task_id=tid, question="要继续吗？", options=["继续", "换个做法"])
        self.assertEqual(self.s.task(tid)["status"], "escalated")

    def test_a_planner_can_plan_while_an_account_question_is_open(self):
        rid = self.submit()
        self.limited_session(rid, kind="balance", role="planner")
        self.plan(rid)
        self.assertEqual(self.s.requirement(rid)["status"], "awaiting_approval")

    def test_continue_clears_the_pause_and_its_count(self):
        rid, tid = self.in_review()
        did = self.limited_session(rid, tid, kind="balance")["paused"]["decision_id"]
        self.answer(did, 0)
        self.assertIsNone(self.s.pause(self.H))
        self.assertEqual(self.s.requirement(rid)["status"], "approved")
        before = time.time()  # the count starts over: a limit with no time waits the shortest pause again
        self.assertAlmostEqual(self.limited_session(rid, tid)["paused"]["until"] - before, PAUSE_FIRST_S, delta=5)

    def test_abort_ends_only_the_requirement_it_hangs_on(self):
        rid, tid = self.in_review()
        other = self.submit("另一个需求")
        did = self.limited_session(rid, tid, kind="balance")["paused"]["decision_id"]
        self.answer(did, 1)
        self.assertEqual(self.s.requirement(rid)["status"], "aborted")
        self.assertEqual(self.s.requirement(other)["status"], "draft")
        self.assertIsNone(self.s.pause(self.H))

    def test_an_abort_by_another_question_closes_it_too(self):
        rid, tid = self.in_review()
        self.limited_session(rid, tid, kind="balance")
        self.do("reviewer", "escalate", task_id=tid, question="要继续吗？", options=["继续", "换个做法"])
        self.choose(rid, "abort")
        self.assertEqual(self.s.open_account_decisions(), [])
        self.assertIsNone(self.s.pause(self.H))

    def test_delivering_closes_it_and_repair_asks_again_where_it_is_needed(self):
        rid, tid = self.merged()
        self.limited_session(rid, tid, kind="balance", role="planner")
        self.do("planner", "write_report", requirement_id=rid, text="done")
        self.assertEqual(self.s.open_account_decisions(), [])
        self.assertIsNone(self.s.pause(self.H))
        # A pause waiting for a person, with no open question (it could not be asked): repair asks.
        self.s.db.execute("INSERT INTO quota_pauses (harness, until, error, streak, capped, decision_id, since, role) "
                          "VALUES (?, NULL, 'insufficient balance', 1, 0, NULL, ?, 'reviewer')", (self.H, time.time()))
        self.assertEqual(self.do("system", "repair_pauses")["asked"], [])  # no open requirement to ask on
        other = self.submit("另一个需求")
        asked = self.do("system", "repair_pauses")["asked"]
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.s.open_account_decisions()[0]["requirement_id"], other)
        self.assertIn("检查代码", self.s.open_account_decisions()[0]["question"])
        self.assertEqual(self.do("system", "repair_pauses")["asked"], [])  # asked once

    def test_agents_do_not_see_account_answers(self):
        rid, tid = self.in_review()
        did = self.limited_session(rid, tid, kind="balance")["paused"]["decision_id"]
        self.answer(did, 0, note="充好了")
        token = self.session(rid, "reviewer", "review", tid)
        self.assertEqual(self.s.act_session(token, "get_task")["human_answers"], [])

    def test_the_pause_survives_reopening_the_store(self):
        rid, tid = self.in_review()
        self.limited_session(rid, tid, resets_at=time.time() + 600)
        self.reopen()
        self.assertIsNotNone(self.s.pause(self.H))

    def test_an_older_store_gets_the_new_columns(self):
        path = os.path.join(self.tmp, "old.db")
        import sqlite3
        db = sqlite3.connect(path)
        db.executescript("CREATE TABLE decisions (id TEXT PRIMARY KEY, requirement_id TEXT NOT NULL, task_id TEXT, "
                         "question TEXT NOT NULL, options TEXT NOT NULL, effects TEXT NOT NULL, status TEXT NOT NULL, "
                         "raised_by TEXT NOT NULL, raised_at REAL NOT NULL, choice TEXT, note TEXT, new_check TEXT, "
                         "answered_at REAL);"
                         "CREATE TABLE sessions (n INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE, "
                         "agent TEXT NOT NULL, role TEXT NOT NULL, purpose TEXT NOT NULL, requirement_id TEXT NOT NULL, "
                         "task_id TEXT, valid INTEGER NOT NULL DEFAULT 1, pgid INTEGER, proc_start TEXT, "
                         "started REAL NOT NULL, ended REAL, state_before TEXT NOT NULL, state_after TEXT, "
                         "progressed INTEGER, ok INTEGER, harness_session TEXT, seconds REAL, tokens_in INTEGER, "
                         "tokens_cached INTEGER, tokens_out INTEGER, final_text TEXT, error TEXT);")
        db.close()
        store = Store(path)
        cols = {r["name"] for r in store.db.execute("PRAGMA table_info(sessions)")}
        self.assertLessEqual({"harness", "limited", "limited_until"}, cols)
        store.close()


# ====================================================================================================
# E8 through the scheduler (design 8.6, "测试")
# ====================================================================================================

class Limits:
    def limit(self, text: str | None = None, times: int | None = None) -> None:
        self.cli("config", "harness.reviewer", LIMITED)
        if text:
            os.environ["FH_LIMIT_TEXT"] = text
        if times is not None:
            path = os.path.join(self.tmp, "limit-count")
            with open(path, "w") as f:
                f.write(str(times))
            os.environ["FH_LIMIT_FILE"] = path

    def reviews(self) -> list[dict]:
        return [s for s in self.store().sessions("R-1") if s["purpose"] == "review"]


class LimitFlow(Limits, FlowCase):
    def test_hitting_the_limit_pauses_the_reviewer_and_exits_5(self):
        self.limit()
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 5, out)
        reviews = self.reviews()
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["limited"], "timed")
        self.assertNotIn("nudged (", reviews[0]["error"])  # not told to carry on: every call would fail the same way
        self.assertEqual(self.store().stalls("R-1"), 0)
        self.assertIsNone(self.store().open_decision("R-1"))
        self.assertIsNotNone(self.store().pause(LIMITED))
        self.assertRegex(out, r"paused by its account's usage limit until (\d\d-\d\d )?21:56")
        self.assertEqual(self.store().task("T-1")["status"], "in_review")  # the implementer's work went through
        # A new scheduler obeys the pause: no session starts, and it says so again.
        code, out = self.run_fh()
        self.assertEqual(code, 5, out)
        self.assertEqual(len(self.reviews()), 1)

    def test_wait_sleeps_until_it_comes_back_and_carries_on(self):
        self.limit("You have hit your usage limit. Try again in 2 seconds.", times=1)
        self.submit_and_approve()
        started = time.time()
        code, out = self.cli("run", "--wait")
        self.assertEqual(code, 0, out)
        self.assertGreaterEqual(time.time() - started, 1.5)
        self.assertIn("sleeping until", out)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")
        self.assertEqual([s["limited"] for s in self.reviews()][:1], ["timed"])

    def test_other_harnesses_go_on_and_waiting_for_a_person_wins_without_wait(self):
        self.limit()
        self.submit_and_approve()
        self.cli("submit", "另一个需求：再写一个函数。")
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)  # R-2's plan waits for a person, R-1's review for the account
        self.assertEqual(self.store().requirement("R-2")["status"], "awaiting_approval")  # the planner was not paused
        self.assertEqual(self.store().task("T-1")["status"], "in_review")

    def test_with_wait_it_sleeps_through_the_limit_then_stops_for_the_person(self):
        self.limit("usage limit reached, try again in 2 seconds", times=1)
        self.submit_and_approve()
        self.cli("submit", "另一个需求：再写一个函数。")
        code, out = self.cli("run", "--wait")
        self.assertEqual(code, 3, out)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")
        self.assertEqual(self.store().requirement("R-2")["status"], "awaiting_approval")

    def test_a_balance_error_asks_once_and_the_answer_lets_it_go_on(self):
        self.limit("Error: insufficient balance on this account", times=1)
        self.submit_and_approve()
        code, out = self.run_fh()
        self.assertEqual(code, 3, out)
        accounts = self.store().open_account_decisions()
        self.assertEqual(len(accounts), 1)
        self.assertIn(accounts[0]["id"], out)
        code, out = self.run_fh()  # nothing new: the same question, no new session
        self.assertEqual((code, len(self.store().open_account_decisions()), len(self.reviews())), (3, 1, 1))
        code, out = self.cli("answer", accounts[0]["id"], "0")
        self.assertEqual(code, 0, out)
        self.assertIsNone(self.store().pause(LIMITED))
        code, out = self.run_fh()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.store().requirement("R-1")["status"], "delivered")

    def test_status_shows_the_pause(self):
        self.limit()
        self.submit_and_approve()
        self.run_fh()
        code, out = self.cli("status")
        self.assertIn(f"{LIMITED} is paused by its account's usage limit until", out)


class LimitPage(Limits, FlowCase):
    def test_the_page_says_it_in_plain_words(self):
        from freehands.web import timeline
        self.limit()
        self.submit_and_approve()
        self.run_fh()
        store = self.store()
        until = store.pause(LIMITED)["until"]
        lines = [i["text"] for i in timeline.conversation(store, "R-1") if i["kind"] == "progress"]
        expected = f"检查代码用的额度用完了，预计 {time.strftime('%H:%M', time.localtime(until))} 恢复"
        self.assertIn(expected + "。", lines)
        lines = [i["text"] for i in timeline.conversation(store, "R-1", auto=until) if i["kind"] == "progress"]
        self.assertIn(expected + "，到时会自动继续。", lines)
        self.assertFalse(any("fake" in t or "codex" in t for t in lines))

    def test_the_page_offers_the_account_question(self):
        from freehands.web import timeline
        self.limit("insufficient balance", times=1)
        self.submit_and_approve()
        self.run_fh()
        composer = timeline.composer(self.store(), "R-1", running=False)
        self.assertEqual(composer["mode"], "answer")
        self.assertEqual(composer["options"][0], CONTINUE_OPTION)
        self.assertTrue(timeline.summary(self.store())[0]["waiting"])


if __name__ == "__main__":
    unittest.main()
