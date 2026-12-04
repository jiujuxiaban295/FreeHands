"""Crash recovery: kill the scheduler at known points and check that a new scheduler process picks up
from the store alone, redoes nothing that was done, and leaves no process behind.

Every scheduler here is a real subprocess (`python3 -m freehands --home H run`) with FREEHANDS_OWN_GROUP=1,
so it leads its own process group. A deterministic crash uses FREEHANDS_TEST_KILL="<tool>:<n>": right after
the n-th successful call of that tool the MCP server SIGKILLs the scheduler's group (FREEHANDS_TEST_KILL_PGID,
which the scheduler fills in with its own pgrp) and then its own group, the harness's. Nothing of the session
survives the kill point.

Only the fake harness runs (tests/scenarios.py); no model is called.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from freehands import gitops  # noqa: E402
from freehands.adapters.base import SERVER  # noqa: E402
from freehands.store import RuleError, Store  # noqa: E402
from tests import scenarios  # noqa: E402

FAKE = "fake:tests.scenarios:"
RUN_TIMEOUT = 60


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def wait_gone(pgid: int, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not group_alive(pgid):
            return True
        time.sleep(0.05)
    return not group_alive(pgid)


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fh-recovery-")
        self.home = os.path.join(self.tmp, "home")
        self.db = os.path.join(self.home, "freehands.db")
        self.schedulers: list[subprocess.Popen] = []
        self.extra_groups: set[int] = set()
        self.logs = 0

    def tearDown(self):
        # Whatever a failed assertion left running goes now, then the files.
        for proc in self.schedulers:
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)
        for pgid in self.session_groups() | self.extra_groups:
            if group_alive(pgid):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(pgid, signal.SIGKILL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- running things -----------------------------------------------------------------------

    def env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FREEHANDS_", "FH_"))}
        env["PYTHONPATH"] = ROOT
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def cli(self, *args, **extra) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "freehands", "--home", self.home, *args], cwd=ROOT,
                              env=self.env(**extra), capture_output=True, text=True, timeout=RUN_TIMEOUT)

    def prepare(self, implementer: str = "implementer", **env) -> None:
        """A requirement with an approved plan, ready for work."""
        done = self.cli("init", "--planner", FAKE + "planner", "--implementer", FAKE + implementer,
                        "--reviewer", FAKE + "reviewer")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli("config", "timeout", "60").returncode, 0)
        self.assertEqual(self.cli("submit", scenarios.REQUIREMENT).returncode, 0)
        planned = self.cli("run", **env)
        self.assertEqual(planned.returncode, 3, planned.stdout + planned.stderr)
        approved = self.cli("approve", "R-1")
        self.assertEqual(approved.returncode, 0, approved.stdout + approved.stderr)

    def start(self, kill: str | None = None, **extra) -> tuple[subprocess.Popen, str]:
        self.logs += 1
        log = os.path.join(self.tmp, f"scheduler-{self.logs}.log")
        env = self.env(FREEHANDS_OWN_GROUP=1, **extra)
        cmd = [sys.executable, "-u", "-m", "freehands", "--home", self.home, "run"]
        if kill:
            env["FREEHANDS_TEST_KILL"] = kill  # the scheduler passes its own pgrp as the group to kill
        with open(log, "w") as out:
            proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL)
        self.schedulers.append(proc)
        return proc, log

    def finish(self, proc: subprocess.Popen, log: str) -> tuple[int, str]:
        code = proc.wait(timeout=RUN_TIMEOUT)
        with open(log) as f:
            out = f.read()
        first = out.splitlines()[0] if out else ""
        self.assertEqual(first, f"scheduler process {proc.pid} started", out)
        return code, out

    def run_scheduler(self, kill: str | None = None, **extra) -> tuple[int, str]:
        return self.finish(*self.start(kill, **extra))

    def crash(self, kill: str, **extra) -> dict:
        """Run the scheduler until the test hook kills it. The hook takes the harness's group down too,
        so the interrupted session's processes are gone at once. Returns that session."""
        code, out = self.run_scheduler(kill, **extra)
        self.assertEqual(code, -signal.SIGKILL, f"the scheduler was not killed by the hook:\n{out}")
        with self.store() as store:
            killed = store.sessions("R-1")[-1]
        self.assertIsNone(killed["ended"], "the killed session should never have been ended")
        self.assertTrue(killed["pgid"])
        self.assertTrue(wait_gone(killed["pgid"], 5), "the interrupted harness outlived the kill")
        return killed

    # --- looking at things --------------------------------------------------------------------

    @contextlib.contextmanager
    def store(self):
        store = Store(self.db)
        try:
            yield store
        finally:
            store.close()

    def session_groups(self) -> set[int]:
        if not os.path.exists(self.db):
            return set()
        with self.store() as store:
            return {s["pgid"] for s in store.sessions() if s["pgid"]}

    def max_event(self) -> int:
        with self.store() as store:
            events = store.events()
        return events[-1]["n"] if events else 0

    def events_after(self, n: int) -> list[dict]:
        with self.store() as store:
            return [e for e in store.events() if e["n"] > n]

    def repo(self) -> str:
        with self.store() as store:
            return store.config("repo")

    def impl(self, task_id: str = "T-1") -> str:
        return gitops.impl_path(self.home, task_id)

    def branch(self, task_id: str = "T-1") -> str:
        with self.store() as store:
            home_id = store.config("home_id")
        self.assertTrue(home_id, "init did not store a home_id")
        return gitops.branch_name(home_id, task_id)

    def trailer_commits(self, submission: str) -> list[str]:
        """Commits on the task branch whose message carries this submission's trailer."""
        out = gitops.git(self.repo(), "log", self.branch(), "--format=%H%x00%B%x01")
        shas = []
        for entry in out.split("\x01"):
            sha, _, body = entry.strip().partition("\x00")
            if f"{gitops.TRAILER}: {submission}" in body:
                shas.append(sha)
        return shas

    def assert_no_leftovers(self) -> None:
        for proc in self.schedulers:
            self.assertIsNotNone(proc.poll(), f"scheduler {proc.pid} is still running")
            self.assertTrue(wait_gone(proc.pid, 5), f"processes left in scheduler group {proc.pid}")
        for pgid in sorted(self.session_groups() | self.extra_groups):
            self.assertTrue(wait_gone(pgid, 5), f"harness process group {pgid} is still running")

    # --- (1) killed right after the first mark_fixed of a rework round -------------------------

    def test_kill_after_first_mark_fixed_in_rework_resumes_to_delivery(self):
        self.prepare()
        killed = self.crash("mark_fixed:1")
        self.assertEqual((killed["role"], killed["purpose"]), ("implementer", "implement"))
        with self.store() as store:
            task = store.task("T-1")
            defects = store.defects("T-1")
        self.assertEqual(task["status"], "rework")
        self.assertEqual([(d["id"], d["status"]) for d in defects], [("D-1", "fixed")])
        with open(os.path.join(self.impl(), "pager.py")) as f:
            self.assertIn("# fixed D-1", f.read(), "the half-done work in the worktree was lost")
        pending = task["pending_submission"]
        before = self.max_event()
        sessions_before = len(self.session_groups())

        code, out = self.run_scheduler()
        self.assertEqual(code, 0, out)
        with self.store() as store:
            self.assertEqual(store.requirement("R-1")["status"], "delivered")
            defects = store.defects("T-1")
            later = store.sessions("R-1")[sessions_before:]
            fixes = [e for e in store.events() if e["action"] == "mark_fixed" and e["ok"]]
        self.assertEqual([(d["id"], d["status"], d["failed_fixes"]) for d in defects], [("D-1", "closed", 0)],
                         "the defect fixed before the crash should be verified, not reopened or refiled")
        self.assertEqual(len(fixes), 1, "mark_fixed for D-1 was done again after the crash")
        self.assertEqual(json.loads(fixes[0]["detail"])["args"]["defect_id"], "D-1")
        if pending:  # the interrupted session got as far as submitting: only the commit is left to do
            self.assertIn("recovered", out)
            self.assertNotIn("implementer", [s["role"] for s in later], "the implementer was run again")
            self.assertEqual(len(self.trailer_commits(pending)), 1)
        self.assertFalse([e for e in self.events_after(before) if e["action"] == "mark_fixed"])
        self.assertIn("# fixed D-1", gitops.git(self.repo(), "show", "main:pager.py"))
        self.assert_no_leftovers()

    def test_kill_hook_stops_the_interrupted_session_at_the_kill_point(self):
        # The hook is meant to make the crash land at a known point. It kills the scheduler's group and then
        # the harness's own group, so the session cannot go on writing with its still-valid token.
        self.prepare()
        killed = self.crash("mark_fixed:1")
        with self.store() as store:
            mine = [e for e in store.events() if e["session"] == killed["n"]]
        cut = next(i for i, e in enumerate(mine) if e["action"] == "mark_fixed" and e["ok"])
        after = [e["action"] for e in mine[cut + 1:] if e["action"] not in ("get_task", "get_requirement")]
        self.assertEqual(after, [], f"the interrupted harness kept writing after the kill point: {after}")
        self.assert_no_leftovers()

    def test_after_the_kill_nothing_of_the_session_lives_and_nothing_more_is_written(self):
        self.prepare()
        code, out = self.run_scheduler("mark_fixed:1")
        self.assertEqual(code, -signal.SIGKILL, out)
        with self.store() as store:
            killed = store.sessions("R-1")[-1]
        self.assertTrue(killed["pgid"])
        self.extra_groups.add(killed["pgid"])
        # The harness's group goes down with the hook itself, not after a wait for it to finish on its own.
        self.assertTrue(wait_gone(killed["pgid"], 2), "a process of the killed session is still alive")
        with self.store() as store:
            events = store.events()
        cut = next(e for e in events if e["session"] == killed["n"] and e["action"] == "mark_fixed" and e["ok"])
        # Give anything that did survive the time to write, then check nobody wrote anything at all.
        time.sleep(1.0)
        later = [(e["n"], e["action"], e["session"]) for e in self.events_after(cut["n"])]
        self.assertEqual(later, [], "something wrote to the store after the kill point")
        with self.store() as store:
            self.assertEqual([(d["id"], d["status"]) for d in store.defects("T-1")], [("D-1", "fixed")])
            self.assertIsNone(store.task("T-1")["pending_submission"],
                              "the killed session got as far as submitting")
        self.assertFalse(group_alive(killed["pgid"]))
        self.assert_no_leftovers()

    # --- (2) killed right after submit_change ----------------------------------------------------

    def test_kill_after_submit_change_commits_without_a_new_implementer_session(self):
        self.prepare(FH_REVIEW_MODE="approve")
        killed = self.crash("submit_change:1", FH_REVIEW_MODE="approve")
        self.assertEqual(killed["role"], "implementer")
        with self.store() as store:
            task = store.task("T-1")
            self.assertIsNone(store.latest_change("T-1"))
        self.assertEqual(task["status"], "in_progress")
        submission = task["pending_submission"]
        self.assertTrue(submission, "submit_change succeeded but left no pending submission")
        self.assertEqual(self.trailer_commits(submission), [])
        before = self.max_event()

        code, out = self.run_scheduler(FH_REVIEW_MODE="approve")
        self.assertEqual(code, 0, out)
        self.assertIn("recovered", out)
        with self.store() as store:
            self.assertEqual(store.requirement("R-1")["status"], "delivered")
            implementers = [s for s in store.sessions("R-1") if s["role"] == "implementer"]
            change = store.latest_change("T-1")
        self.assertEqual([s["n"] for s in implementers], [killed["n"]],
                         "a new implementer session was started for work already submitted")
        actions = [e["action"] for e in self.events_after(before)]
        self.assertIn("record_change", actions)
        self.assertNotIn("begin_session", actions[:actions.index("record_change")],
                         "a session was started before the pending submission was committed")
        self.assertEqual(change["submission"], submission)
        self.assertEqual(self.trailer_commits(submission), [change["sha"]])
        committed = gitops.git(self.repo(), "show", "--name-only", "--format=", change["sha"]).split()
        # everything the session wrote before it was killed, notes.txt (outside the task's list) included: v0.12
        self.assertEqual(sorted(committed), ["notes.txt", "pager.py", "test_pager.py"])
        self.assert_no_leftovers()

    def test_stale_index_lock_in_the_task_worktree_does_not_block_the_next_run(self):
        # A git process killed with the scheduler leaves index.lock behind in the task's worktree, and every
        # later git command there would fail. The next run clears it (only FreeHands' own worktrees).
        self.prepare(FH_REVIEW_MODE="approve")
        self.crash("submit_change:1", FH_REVIEW_MODE="approve")
        gitdir = gitops.git(self.impl(), "rev-parse", "--absolute-git-dir")
        lock = os.path.join(gitdir, "index.lock")
        with open(lock, "w"):
            pass
        with self.assertRaises(gitops.GitError):  # the lock really does block a commit
            gitops.git(self.impl(), "add", "-A")

        code, out = self.run_scheduler(FH_REVIEW_MODE="approve")
        self.assertEqual(code, 0, out)
        self.assertNotIn("git failed", out)
        self.assertIn("recovered", out)
        with self.store() as store:
            self.assertEqual(store.requirement("R-1")["status"], "delivered")
            self.assertEqual(store.decisions("R-1"), [], "the stale lock was put to a person")
            change = store.latest_change("T-1")
        self.assertEqual(self.trailer_commits(change["submission"]), [change["sha"]])
        self.assertFalse(os.path.exists(self.impl()), "the merged task's worktree was not removed")
        self.assert_no_leftovers()

    # --- (3) committed, but the change was never recorded ----------------------------------------

    def commit_by_hand(self) -> tuple[str, str, list[str]]:
        """A submission is pending; make the scheduler's commit for it, then 'crash' before record_change."""
        with self.store() as store:
            task = store.task("T-1")
        submission = task["pending_submission"]
        self.assertTrue(submission)
        sha, ignored = gitops.commit_submission(
            self.impl(), gitops.hygiene(self.impl()),
            f"{task['id']} round {task['round']}: {task['pending_summary']}", submission)
        self.assertEqual(self.trailer_commits(submission), [sha])
        return submission, sha, ignored

    def test_commit_made_before_record_change_is_reused_not_repeated(self):
        self.prepare(FH_REVIEW_MODE="approve")
        self.crash("submit_change:1", FH_REVIEW_MODE="approve")
        submission, sha, _ = self.commit_by_hand()
        tip_before = gitops.git(self.repo(), "rev-parse", self.branch())
        self.assertEqual(tip_before, sha)

        code, out = self.run_scheduler(FH_REVIEW_MODE="approve")
        self.assertEqual(code, 0, out)
        self.assertIn("recovered", out)
        with self.store() as store:
            self.assertEqual(store.requirement("R-1")["status"], "delivered")
            changes = store._all("SELECT * FROM changes WHERE task_id = 'T-1'")
            implementers = [s for s in store.sessions("R-1") if s["role"] == "implementer"]
        self.assertEqual([(c["sha"], c["submission"]) for c in changes], [(sha, submission)])
        self.assertEqual(self.trailer_commits(submission), [sha], "the submission was committed a second time")
        self.assertEqual(gitops.git(self.repo(), "rev-parse", self.branch()), sha,
                         "the branch moved past the reused commit")
        self.assertEqual(len(implementers), 1)
        self.assert_no_leftovers()

    def test_reused_commit_still_records_what_it_left_out_and_what_the_plan_did_not_name(self):
        # The design keeps on the change the paths the commit left out and those the plan did not name. When the
        # commit is reused after a crash, the first is found again in the worktree and the second in the commit
        # itself, so the change still records both. (v0.12, stage 0: notes.txt, outside the task's list, is
        # committed now; a new .log file is what a commit leaves out.)
        self.prepare(FH_REVIEW_MODE="approve")
        self.crash("submit_change:1", FH_REVIEW_MODE="approve")
        with open(os.path.join(self.impl(), "debug.log"), "w", encoding="utf-8") as f:
            f.write("scratch\n")
        _, sha, ignored = self.commit_by_hand()
        self.assertEqual(ignored, ["debug.log"])
        self.assertIn("notes.txt", gitops.git(self.impl(), "show", "--name-only", "--format=", sha).splitlines())
        code, out = self.run_scheduler(FH_REVIEW_MODE="approve")
        self.assertEqual(code, 0, out)
        with self.store() as store:
            change = store._all("SELECT * FROM changes WHERE task_id = 'T-1'")[0]
        self.assertEqual(json.loads(change["ignored"]), ["debug.log"],
                         "the recovered change lost the record of the path it left out")
        self.assertEqual(json.loads(change["unplanned"]), ["notes.txt"],
                         "the recovered change lost the record of what the plan did not name")
        self.assert_no_leftovers()

    # --- (4) a harness outlives its scheduler ----------------------------------------------------

    def call_as(self, token: str, *calls: tuple[str, dict]) -> list[dict]:
        """Talk to a fresh MCP server holding `token`, as a harness would. Returns the tools/call results."""
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}]
        for i, (name, args) in enumerate(calls, start=2):
            lines.append({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}})
        done = subprocess.run([sys.executable, SERVER], input="".join(json.dumps(l) + "\n" for l in lines),
                              env={**self.env(), "FREEHANDS_DB": self.db, "FREEHANDS_TOKEN": token},
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        replies = [json.loads(l) for l in done.stdout.splitlines() if l.strip()]
        return [r["result"] for r in replies if r["id"] != 1]

    def test_leftover_harness_is_killed_and_its_token_refused(self):
        self.prepare(implementer="sleepy_implementer")
        marker = os.path.join(self.tmp, "sleeping")
        proc, log = self.start(FH_IMPL_SLEEP=120, FH_SLEEP_MARKER=marker)
        deadline = time.time() + 30
        while not os.path.exists(marker) and time.time() < deadline and proc.poll() is None:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(marker), "the sleeping implementer never started")
        with self.store() as store:
            old = store.sessions("R-1")[-1]
        self.assertEqual((old["role"], old["valid"]), ("implementer", 1))
        pgid = old["pgid"]
        self.extra_groups.add(pgid)
        with open(marker) as f:
            self.assertEqual(int(f.read()), pgid, "the recorded pgid is not the harness's process group")

        os.kill(proc.pid, signal.SIGKILL)  # the scheduler alone, not its harness
        self.assertEqual(proc.wait(timeout=10), -signal.SIGKILL)
        time.sleep(0.2)
        self.assertTrue(group_alive(pgid), "the harness should have outlived its scheduler")
        before = self.max_event()

        code, out = self.run_scheduler()
        self.assertEqual(code, 0, out)
        self.assertIn(f"killed leftover harness process groups: [{pgid}]", out)
        self.assertTrue(wait_gone(pgid, 5), "the leftover harness is still running")
        with self.store() as store:
            self.assertEqual(store.requirement("R-1")["status"], "delivered")
            old_now = store._one("SELECT * FROM sessions WHERE n = ?", old["n"])
            self.assertEqual(old_now["valid"], 0)
        actions = [e["action"] for e in self.events_after(before)]
        self.assertEqual(actions[0], "revoke_sessions", "the new scheduler did something before revoking")

        # The old token is refused, through the tool face and the store alike, and the refusal is logged.
        mark = self.max_event()
        read, write = self.call_as(old["token"], ("get_task", {}), ("submit_change", {"summary": "late"}))
        for result in (read, write):
            self.assertTrue(result["isError"])
            self.assertIn("revoked", result["content"][0]["text"])
        with self.store() as store:
            with self.assertRaisesRegex(RuleError, "revoked"):
                store.act_session(old["token"], "mark_fixed", defect_id="D-1", note="late")
        refused = [(e["action"], e["ok"], e["session"]) for e in self.events_after(mark)]
        self.assertEqual(refused, [("get_task", 0, old["n"]), ("submit_change", 0, old["n"]),
                                   ("mark_fixed", 0, old["n"])])
        self.assert_no_leftovers()


if __name__ == "__main__":
    unittest.main()
