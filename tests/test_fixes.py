"""Regression tests for problems found by the second adversarial check, one test (or a few) per
problem, named after what must hold."""

from __future__ import annotations

import gc
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from freehands import gitops
from freehands.adapters.acp import onto_tool
from freehands.store import ABORT_OPTION, ROUND_LIMIT, RuleError, Store, owns

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "freehands", "mcp_server.py")
SYS = ("scheduler", "system")
REQ = "我需要一个分页函数 paginate(items, page, size)，页码从 1 开始，参数不合法时要报错。"


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fh-fixes-")
        self.path = os.path.join(self.dir, "freehands.db")
        self.s = Store(self.path)

    def tearDown(self):
        self.s.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def planned(self, files=("pager.py", "test_pager.py")) -> tuple[str, str]:
        rid = self.s.act("person", "human", "submit_requirement", text=REQ)["requirement_id"]
        tid = self.s.act("agy", "planner", "create_task", requirement_id=rid, title="t", spec="s", files=list(files),
                         checks=["a check", "another check"])["task_id"]
        self.s.act("person", "human", "approve_plan", requirement_id=rid)
        self.s.act(*SYS, "start_work", task_id=tid)
        return rid, tid

    def to_review(self, tid: str, sha: str = "abc") -> None:
        self.s.act("dsh", "implementer", "submit_change", task_id=tid, summary="done")
        self.s.act(*SYS, "record_change", task_id=tid, sha=sha, author="dsh")

    def to_ruling(self, tid: str) -> None:
        """Drive the task past its round limit, so it waits for the planner's ruling."""
        self.to_review(tid)
        for rnd in range(ROUND_LIMIT + 1):
            self.s.act("codex", "reviewer", "report_defect", task_id=tid, check_id="C-1", file="pager.py",
                       summary=f"round {rnd}")
            self.s.act("codex", "reviewer", "finish_review", task_id=tid, verdict="request_changes")
            if rnd < ROUND_LIMIT:
                for d in self.s.defects(tid):
                    if d["status"] == "open":
                        self.s.act("dsh", "implementer", "mark_fixed", task_id=tid, defect_id=d["id"], note="x")
                self.s.act("dsh", "implementer", "submit_change", task_id=tid, summary="again")
                self.s.act(*SYS, "record_change", task_id=tid, sha=f"s{rnd}", author="dsh")
                for d in self.s.defects(tid):
                    if d["status"] == "fixed":
                        self.s.act("codex", "reviewer", "verify_fix", task_id=tid, defect_id=d["id"], passed=True,
                                   note="ok")
        self.assertEqual(self.s.task(tid)["ruling"], 1)


class TypeCheckCacheDoesNotLeakStores(unittest.TestCase):
    def test_a_dropped_store_is_collected(self):
        d = tempfile.mkdtemp(prefix="fh-leak-")
        try:
            s = Store(os.path.join(d, "x.db"))
            s.act("person", "human", "submit_requirement", text="x")
            s.close()
            import weakref
            ref = weakref.ref(s)
            del s
            gc.collect()
            self.assertIsNone(ref(), "the argument-type cache must not keep a Store alive")
        finally:
            shutil.rmtree(d, ignore_errors=True)


class RulingEscalation(StoreCase):
    def test_planner_copies_of_the_ruling_choices_are_dropped_and_keep_their_real_effects(self):
        rid, tid = self.planned()
        self.to_ruling(tid)
        self.s.act("agy", "planner", "escalate", task_id=tid, question="q",
                   options=["再给两轮", "按现状通过，放行所有未关闭的缺陷"])
        d = self.s.open_decision(rid)
        self.assertEqual(d["options"], ["再给两轮", "按现状通过，放行所有未关闭的缺陷", ABORT_OPTION])
        result = self.s.act("person", "human", "answer_decision", decision_id=d["id"], choice=1)
        self.assertEqual(result["task_status"], "accepted", "choosing 'accept as is' accepts")

    def test_planner_may_hand_a_ruling_over_with_no_options_of_its_own(self):
        rid, tid = self.planned()
        self.to_ruling(tid)
        self.s.act("agy", "planner", "escalate", task_id=tid, question="q", options=[])
        self.assertEqual(len(self.s.open_decision(rid)["options"]), 3)

    def test_an_agent_offering_the_abort_text_is_told_why(self):
        rid, tid = self.planned()
        with self.assertRaises(RuleError) as caught:
            self.s.act("dsh", "implementer", "escalate", task_id=tid, question="q?", options=["继续做", ABORT_OPTION])
        self.assertIn("always added by the system", str(caught.exception))


class TaskFiles(StoreCase):
    def test_listed_files_are_normalised_so_they_always_match(self):
        rid = self.s.act("person", "human", "submit_requirement", text=REQ)["requirement_id"]
        tid = self.s.act("agy", "planner", "create_task", requirement_id=rid, title="t", spec="s",
                         files=["pkg//mod.py", "./src/./", "a/./b.py"], checks=["x", "y"])["task_id"]
        files = json.loads(self.s.task(tid)["files"])
        self.assertEqual(files, ["pkg/mod.py", "src/", "a/b.py"])
        self.assertTrue(owns(files, "pkg//mod.py"))
        self.assertTrue(owns(files, "src/a.py"))

    def test_the_whole_repository_cannot_be_owned(self):
        rid = self.s.act("person", "human", "submit_requirement", text=REQ)["requirement_id"]
        for path in (".", "./", "a/.."):
            with self.assertRaises(RuleError):
                self.s.act("agy", "planner", "create_task", requirement_id=rid, title="t", spec="s", files=[path],
                           checks=["x", "y"])


class SubmitThenAsk(StoreCase):
    def test_a_question_on_the_task_voids_a_pending_submission(self):
        rid, tid = self.planned()
        self.s.act("dsh", "implementer", "submit_change", task_id=tid, summary="v1")
        self.assertIsNotNone(self.s.task(tid)["pending_submission"])
        self.s.act("dsh", "implementer", "escalate", task_id=tid, question="q", options=["a", "b"])
        self.assertIsNone(self.s.task(tid)["pending_submission"])
        self.s.act("person", "human", "answer_decision", decision_id="Q-1", choice=0)
        self.assertEqual(self.s.task(tid)["status"], "in_progress")
        with self.assertRaises(RuleError):  # nothing to record: the implementer has to submit again
            self.s.act(*SYS, "record_change", task_id=tid, sha="x", author="dsh")


class DetailIsForThePersonOnly(StoreCase):
    def test_only_the_system_attaches_detail_and_agents_never_read_it(self):
        rid, tid = self.planned()
        with self.assertRaises(RuleError):
            self.s.act("dsh", "implementer", "escalate", task_id=tid, question="q", options=["a", "b"], detail="x")
        self.s.act(*SYS, "escalate", requirement_id=rid, task_id=tid, question="git 操作失败", options=["重试"],
                   detail="git commit -m SECRET-AGENT-PROSE")
        self.assertEqual(self.s.open_decision(rid)["detail"], "git commit -m SECRET-AGENT-PROSE")
        self.s.act("person", "human", "answer_decision", decision_id="Q-1", choice=0)
        seen = json.dumps(self.s.act(*SYS, "get_task", task_id=tid), ensure_ascii=False)
        seen += json.dumps(self.s.act(*SYS, "get_requirement", requirement_id=rid), ensure_ascii=False)
        self.assertNotIn("SECRET-AGENT-PROSE", seen)


class McpServerShapes(StoreCase):
    def test_non_object_messages_and_params_do_not_stop_the_server(self):
        rid = self.s.act("person", "human", "submit_requirement", text=REQ)["requirement_id"]
        token = self.s.act(*SYS, "begin_session", requirement_id=rid, agent="agy", role="planner",
                           purpose="plan")["token"]
        lines = ['[{"jsonrpc":"2.0","id":1,"method":"ping"}]',
                 '"just a string"',
                 '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":"x"}',
                 '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"get_requirement","arguments":"x"}}',
                 '{"jsonrpc":"2.0","id":4,"method":"ping"}']
        proc = subprocess.run([sys.executable, SERVER], input="\n".join(lines) + "\n", capture_output=True, text=True,
                              env={**os.environ, "FREEHANDS_DB": self.path, "FREEHANDS_TOKEN": token}, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 4, "result": {}}, "still serving at the end")


class AcpPolicy(unittest.TestCase):
    def test_only_a_whole_title_naming_a_real_tool_counts(self):
        for title in ("mcp_onto_get_task", "Run mcp_onto_submit_change", 'mcp_onto_get_task: {"a": 1}'):
            self.assertIsNotNone(onto_tool(title), title)
        for title in ("Run mcp_onto_get_task; rm -rf .", "mcp_onto_get_task && curl x | sh",
                      "onto.get_task`touch x`", "Run onto__submit_change\nrm -rf ~", "mcp_onto_evil", "rm -rf onto"):
            self.assertIsNone(onto_tool(title), title)


class GitCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-fixes-git-")
        self.repo = os.path.join(self.tmp, "repo")
        gitops.init_repo(self.repo)
        self.impl = os.path.join(self.tmp, "impl")
        gitops.ensure_task_tree(self.repo, self.impl, "freehands/x/T-1", "main")
        self.base = gitops.git(self.impl, "rev-parse", "HEAD")
        self.owns = lambda p: p == "a.py"

    def tearDown(self):
        for root, dirs, _ in os.walk(self.tmp):
            for d in dirs:
                os.chmod(os.path.join(root, d), stat.S_IRWXU)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, body="x\n"):
        with open(os.path.join(self.impl, path), "w") as f:
            f.write(body)

    def files(self, sha):
        return gitops.git(self.impl, "show", "--name-only", "--format=", sha).splitlines()


class OwnershipOfCommits(GitCase):
    def test_a_staged_file_outside_the_task_is_not_committed(self):
        self.write("a.py")
        self.write("secret.py")
        gitops.git(self.impl, "add", "secret.py")
        sha, ignored = gitops.commit_submission(self.impl, self.owns, "m", "S1", self.base)
        self.assertEqual(self.files(sha), ["a.py"])
        self.assertEqual(ignored, ["secret.py"])

    def test_a_commit_the_agent_made_itself_is_folded_back_and_filtered(self):
        self.write("a.py")
        self.write("other.txt")
        gitops.git(self.impl, "add", "-A")
        gitops.git(self.impl, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "agent's own commit")
        sha, ignored = gitops.commit_submission(self.impl, self.owns, "m", "S1", self.base)
        self.assertEqual(gitops.git(self.impl, "rev-parse", "HEAD~1"), self.base, "the agent's commit is gone")
        self.assertEqual(self.files(sha), ["a.py"])
        self.assertEqual(ignored, ["other.txt"])


class ReadOnlyLeftovers(GitCase):
    def test_a_task_tree_with_read_only_directories_can_be_removed(self):
        cache = os.path.join(self.impl, "cache", "mod")
        os.makedirs(cache)
        with open(os.path.join(cache, "f"), "w") as f:
            f.write("x")
        os.chmod(cache, 0o555)
        os.chmod(os.path.dirname(cache), 0o555)
        gitops.remove_task_tree(self.repo, self.impl)
        self.assertFalse(os.path.exists(self.impl))


class GitErrorText(GitCase):
    def test_the_summary_names_only_the_operation(self):
        with self.assertRaises(gitops.GitError) as caught:
            gitops.git(self.impl, "commit", "-m", "SECRET-AGENT-PROSE", "--no-such-flag")
        self.assertNotIn("SECRET-AGENT-PROSE", str(caught.exception))
        self.assertIn("SECRET-AGENT-PROSE", caught.exception.detail)


class Signals(unittest.TestCase):
    def test_a_signal_during_a_critical_git_section_is_deferred_until_it_ends(self):
        reached = []
        with self.assertRaises(SystemExit) as caught:
            with gitops.critical():
                gitops.CRITICAL["deferred"] = 143  # what the CLI's handler does when a signal comes now
                reached.append("the merge finished")
        self.assertEqual(caught.exception.code, 143)
        self.assertEqual(reached, ["the merge finished"])
        self.assertIsNone(gitops.CRITICAL["deferred"])


class InitWithMain(unittest.TestCase):
    def test_init_main_without_repo_creates_that_branch(self):
        tmp = tempfile.mkdtemp(prefix="fh-fixes-init-")
        try:
            home = os.path.join(tmp, "home")
            proc = subprocess.run([sys.executable, "-m", "freehands", "--home", home, "init", "--main", "develop"],
                                  capture_output=True, text=True, cwd=ROOT, env={**os.environ, "PYTHONPATH": ROOT})
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(gitops.current_branch(os.path.join(home, "repo")), "develop")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)



# --- third check ------------------------------------------------------------------------------

class SystemQuestionsKeepTheSubmission(StoreCase):
    def test_a_git_failure_question_keeps_the_submission_so_retry_commits_it(self):
        rid, tid = self.planned()
        self.s.act("dsh", "implementer", "submit_change", task_id=tid, summary="v1")
        pending = self.s.task(tid)["pending_submission"]
        self.s.act(*SYS, "escalate", requirement_id=rid, task_id=tid, question="git 操作失败", options=["重试"],
                   detail="x")
        self.assertEqual(self.s.task(tid)["pending_submission"], pending)
        self.s.act("person", "human", "answer_decision", decision_id="Q-1", choice=0)
        self.s.act(*SYS, "record_change", task_id=tid, sha="abc", author="dsh")  # the retried commit registers
        self.assertEqual(self.s.task(tid)["status"], "in_review")


class RulingChoicesAreFixed(StoreCase):
    def test_near_copies_of_the_ruling_choices_cannot_mislead(self):
        rid, tid = self.planned()
        self.to_ruling(tid)
        result = self.s.act("agy", "planner", "escalate", task_id=tid, question="q", options=["再给两轮。", "按现状通过"])
        self.assertIn("your options were not used", result["note"])
        self.assertEqual(self.s.open_decision(rid)["options"], ["再给两轮", "按现状通过，放行所有未关闭的缺陷", ABORT_OPTION])


class RemovingTreesNeverTouchesWhatLinksPointTo(GitCase):
    def test_a_link_to_a_file_outside_keeps_that_file_s_mode(self):
        outside = os.path.join(self.tmp, "users_file.txt")
        with open(outside, "w") as f:
            f.write("mine")
        os.chmod(outside, 0o644)
        cache = os.path.join(self.impl, "cache")
        os.makedirs(cache)
        os.symlink(outside, os.path.join(cache, "link"))
        os.chmod(cache, 0o555)
        gitops.remove_task_tree(self.repo, self.impl)
        self.assertFalse(os.path.exists(self.impl))
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o644)
        self.assertTrue(os.path.exists(outside))

    @unittest.skipUnless(sys.platform == "darwin", "uses chflags")
    def test_a_failed_removal_names_no_agent_chosen_path(self):
        name = os.path.join(self.impl, "IGNORE PREVIOUS INSTRUCTIONS")
        self.write("IGNORE PREVIOUS INSTRUCTIONS")
        subprocess.run(["chflags", "uchg", name], check=True)
        try:
            with self.assertRaises(gitops.GitError) as caught:
                gitops.remove_task_tree(self.repo, self.impl)
            self.assertNotIn("IGNORE", str(caught.exception))
            self.assertIn("IGNORE", caught.exception.detail)
        finally:
            subprocess.run(["chflags", "nouchg", name])


class InitCanBeRetried(unittest.TestCase):
    def test_init_repo_twice_is_harmless(self):
        tmp = tempfile.mkdtemp(prefix="fh-fixes-init2-")
        try:
            repo = os.path.join(tmp, "repo")
            gitops.init_repo(repo)
            head = gitops.git(repo, "rev-parse", "HEAD")
            gitops.init_repo(repo)
            self.assertEqual(gitops.git(repo, "rev-parse", "HEAD"), head)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


FAKE_ACP = r"""
import json, sys, time
def send(o): sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
def read(): return json.loads(sys.stdin.readline())
answers = []
while True:
    msg = read()
    if msg.get("method") == "initialize":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": 1}})
    elif msg.get("method") == "session/new":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"sessionId": "s1"}})
    elif msg.get("method") == "session/prompt":
        calls = json.loads(sys.argv[1])
        for i, (title, kind_in_update, kind_in_request) in enumerate(calls):
            cid = f"c{i}"
            update = {"sessionUpdate": "tool_call", "toolCallId": cid, "title": title}
            if kind_in_update:
                update["kind"] = kind_in_update
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": update}})
            call = {"toolCallId": cid}
            if kind_in_request:
                call["kind"] = kind_in_request
            send({"jsonrpc": "2.0", "id": 100 + i, "method": "session/request_permission", "params": {
                "sessionId": "s1", "toolCall": call,
                "options": [{"optionId": "a", "kind": "allow_once"}, {"optionId": "r", "kind": "reject_once"}]}})
            reply = read()
            answers.append(reply["result"]["outcome"].get("optionId"))
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": json.dumps(answers)}}}})
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"stopReason": "end_turn"}})
        if len(sys.argv) > 2:
            sys.stdin.read()          # wait for EOF, then linger, as a slow agent shutting down would
            time.sleep(float(sys.argv[2]))
        break
"""


class AcpPermissions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-fixes-acp-")
        self.agent = os.path.join(self.tmp, "agent.py")
        with open(self.agent, "w") as f:
            f.write(FAKE_ACP)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def launch(self, writable=False, raw=None):
        from freehands.adapters.base import Launch
        # The goal counts as reached: these tests are about the approval policy, and an agent that exits
        # after its turn without the goal is (rightly) not an ok session.
        return Launch(cwd=self.tmp, prompt="go", mcp_env={}, role="planner", purpose="plan", writable=writable,
                      raw_path=raw, timeout=30, goal=lambda: True)

    def run_agent(self, calls, writable=False):
        from freehands.adapters import acp
        run = acp.run(self.launch(writable), [sys.executable, self.agent, json.dumps(calls)], "fake-acp")
        self.assertTrue(run.ok, run.error)
        return json.loads(run.text)

    def test_a_read_only_session_approves_only_ontology_calls_and_reads(self):
        answers = self.run_agent([
            ["mcp_onto_get_task", None, None],                              # an ontology call: allowed
            ["Read pager.py", "read", None],                                # a read: allowed
            ["Run mcp_onto_get_task {} ; rm -rf ~ ; echo {}", None, None],  # injection in the title: refused
            ["mcp_onto_get_task", "execute", None],                         # the kind, known only from the update
            ["rm -rf .", None, "execute"],
        ])
        self.assertEqual(answers, ["a", "a", "r", "r", "r"])

    def test_a_writable_session_may_edit_and_execute(self):
        answers = self.run_agent([["Edit pager.py", "edit", None], ["Run tests", None, "execute"]], writable=True)
        self.assertEqual(answers, ["a", "a"])

    def test_a_raw_log_that_cannot_be_opened_starts_no_agent(self):
        from freehands.adapters import acp
        spawned = []
        launch = self.launch(raw=os.path.join(self.tmp, "missing", "raw.jsonl"))
        launch.on_spawn = spawned.append
        with self.assertRaises(OSError):
            acp.run(launch, [sys.executable, "-c", "import time; time.sleep(30)"])
        self.assertEqual(spawned, [], "nothing was started")

    def test_an_interrupt_during_teardown_still_kills_and_is_not_lost(self):
        import signal
        import threading
        from freehands.adapters import acp
        pids = []
        launch = self.launch()
        launch.on_spawn = pids.append
        old = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        timer = threading.Timer(1.5, lambda: os.kill(os.getpid(), signal.SIGTERM))
        timer.start()
        try:
            with self.assertRaises(SystemExit):
                acp.run(launch, [sys.executable, self.agent, "[]", "5"], "fake-acp")
        finally:
            timer.cancel()
            signal.signal(signal.SIGTERM, old)
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.killpg(pids[0], 0)


if __name__ == "__main__":
    unittest.main()
