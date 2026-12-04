"""The scheduler: read the state, do what it calls for, repeat.

It never passes one agent's words to another. It keeps nothing in memory that matters: which
step comes next is read from the store every time, so the process may die at any moment and a
new one carries on. It stops when every requirement is finished or waits for a person.

Concurrent (design 7.6). Each round goes over every requirement, oldest first: the system's own
steps (start work, commit, merge) are done at once, in this, the main thread; a step that needs an
agent starts a session in a thread of its own, up to `config parallel` (default 3) at a time, and
one per task of a plan (the planner's sessions, one at a time per requirement). Then the loop waits for
any session to end, or a few seconds, and goes round again. Only the main thread writes git and begins or ends sessions in the store; a session's
thread runs the harness and reads the store on its own connection (SQLite connections stay in their
thread). Ctrl-C and SIGTERM reach the main thread only: it sets every session's cancel flag, waits
for each to stop its harness, ends them in the store as interrupted, then exits.

    exit code 0   every requirement is delivered or aborted
    exit code 3   something waits for a person (their turn in the conversation, a plan to approve, a question to
                  answer, or a delivery to accept)
    exit code 1   the step fuse blew, or something failed that needs looking at
    exit code 4   another scheduler is already running on this home
    exit code 5   what is left only waits for an account's usage limit to come back (design 8.6);
                  with `wait`, the scheduler sleeps until then instead and carries on
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

from . import adapters, gitops, prompts
from .adapters.base import DEFAULT_CHURN_S, DEFAULT_STALL_S, DEFAULT_TIMEOUT_S, Launch, Run, kill_group
from .adapters.dsh import FORBIDDEN
from .store import AWAITING, SCAN_OVER, TALKING, TERMINAL_REQUIREMENT, RuleError, Store

# A research session's hard limit: the person is waiting for the plan. Three minutes at first (E6); five since
# M10's real runs (2026-11-30), where two of four researchers were cut off at three, reading, with nothing recorded.
RESEARCH_TIMEOUT_S = 300
# The scan before the plan (design 5.14): the person is waiting for the plan here too. The one scan of the spike
# (E1, a large repository) took 101 seconds; ten minutes leaves room, and a scan cut off is tried once more.
SCAN_TIMEOUT_S = 600
SCAN_TRIES = 2  # scan sessions that end without a report before the plan is made without one
# Files that only tell git what to do. A repository with nothing else at its top has no code to scan: a project
# `freehands init` just made holds one .gitignore.
NOT_CODE = (".gitignore", ".gitattributes", ".gitkeep")

SYS = ("scheduler", "system")
WAITING = 3
BUSY = 4
QUOTA = 5
MAX_STEPS = 60  # a fuse for one process, not a rule: rules live in the store
PARALLEL = 3  # sessions at once, over all requirements (`config parallel`)
ROUND_S = 2.0  # the longest the loop waits for a session to end before it looks at everything again


class Paths:
    def __init__(self, home: str, repo: str | None = None):
        self.home = os.path.abspath(home)
        self.db = os.path.join(self.home, "freehands.db")
        self.lock = os.path.join(self.home, "scheduler.lock")
        self.raw = os.path.join(self.home, "raw")
        self.review = os.path.join(self.home, "worktrees", "review")
        self.tmp_root = os.path.join(self.home, "tmp")
        self.repo = repo

    def review_part(self, tid: str) -> str:
        """A review_first part is reviewed in a worktree of its own: two such parts may be reviewed at once."""
        return os.path.join(self.home, "worktrees", f"review-{tid}")

    def review_for(self, rid: str) -> str:
        """Each requirement reviews (and plans) in a worktree of its own: two may be reviewed at once."""
        return os.path.join(self.home, "worktrees", f"review-{rid}")

    def tmp(self, token: str) -> str:
        """A session's own temp directory: beside the worktrees, never inside one (design 7.3)."""
        return os.path.join(self.tmp_root, token[:8])

    def impl(self, task_id: str) -> str:
        return gitops.impl_path(self.home, task_id)


def open_home(home: str) -> tuple[Store, Paths]:
    paths = Paths(home)
    if not os.path.exists(paths.db):
        raise SystemExit(f"no FreeHands home at {paths.home}; run `freehands init` first")
    store = Store(paths.db)
    paths.repo = store.config("repo")
    return store, paths


class Busy(Exception):
    pass


class Paused(Exception):
    """The harness a session needs is paused by its account's usage limit: do something else."""

    def __init__(self, role: str, pause: dict):
        super().__init__(role)
        self.role, self.pause = role, pause


def harness_key(spec: str, model: str | None) -> str:
    """What an account's usage limit is counted against: the harness, and the model when one is set,
    since one harness can sell several quotas (agy: Gemini models and the "third-party" Claude ones)."""
    return f"{spec}@{model}" if model else spec


def reviewer_launch(paths: Paths, spec: str, role: str, writable: bool, token: str) -> dict:
    """How a read-only reviewer runs (design 7.3): it may run the project's tests, which need temp files,
    but must not change the code under review. So it gets a temp directory of its own (TMPDIR), the only
    place it may write. Codex enforces that with its own sandbox (see adapters/codex.py); any other
    harness runs under the OS sandbox: nothing in the FreeHands home or the repository may be written,
    except that temp directory and the store's files (its MCP server writes the store). Where the OS has
    no such sandbox, the harness is not confined, and its policy then lets it read only.
    Returns the Launch fields: tmp_dir, env, protect, allow."""
    if role != "reviewer" or writable:
        return {}
    tmp = paths.tmp(token)
    fields = {"tmp_dir": tmp, "env": {**os.environ, "TMPDIR": tmp + "/"}}
    if spec.split(":")[0] not in ("codex", "fake") or os.environ.get("FREEHANDS_CONFINE_FAKE"):
        fields["protect"] = tuple(p for p in (paths.home, paths.repo) if p)
        fields["allow"] = (tmp, *(paths.db + suffix for suffix in ("", "-wal", "-shm", "-journal")))
    return fields


def overlap(a: list[str], b: list[str]) -> bool:
    """Do two lists of paths (what two requirements' plans name) share a file? Folded for case (a default macOS
    disk does not tell Config.py from config.py), and a path overlaps everything under it (design 7.6). The
    lists are hints since v0.12, so the gate that asks this cannot see a file a plan did not name."""
    for x in a:
        for y in b:
            p, q = x.casefold().rstrip("/"), y.casefold().rstrip("/")
            if p == q or p.startswith(q + "/") or q.startswith(p + "/"):
                return True
    return False


def clock(ts: float) -> str:
    return time.strftime("%H:%M" if time.localtime(ts)[:3] == time.localtime()[:3] else "%m-%d %H:%M",
                         time.localtime(ts))


def hold_lock(paths: Paths):
    """One scheduler per home. Two would revoke each other's sessions and drive the same state.
    The kernel drops the lock when the process dies, so crash recovery is unaffected."""
    fd = os.open(paths.lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        holder = os.read(fd, 64).decode(errors="replace").strip()
        os.close(fd)
        raise Busy(f"another scheduler is running on this home (pid {holder or '?'})") from None
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode())
    return fd


def _ps(*args: str) -> str:
    return subprocess.run(["ps", *args], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}).stdout


def proc_start(pid: int) -> str:
    """When a process started, as `ps` prints it. Used to tell a process from a later one that reused its pid."""
    return _ps("-o", "lstart=", "-p", str(pid)).strip()


def _group(pgid: int) -> list[tuple[int, float]]:
    """(pid, start time) of every live process in a process group."""
    members = []
    for line in _ps("-axo", "pid=,pgid=,lstart=").splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[1] == str(pgid):
            try:
                members.append((int(parts[0]), time.mktime(time.strptime(parts[2].strip(), "%a %b %d %H:%M:%S %Y"))))
            except ValueError:
                pass
    return members


def reap(stale: list[dict]) -> list[int]:
    """Kill the process groups of revoked sessions that still have live processes.

    A group is ours if its leader is the harness we started (same pid, same start time), or, once
    the leader is gone, if what is left of the group started after the session did. A group whose
    leader pid now belongs to some later, unrelated process is left alone.
    """
    killed = []
    for s in stale:
        pgid = s.get("pgid")
        if not pgid:
            continue
        members = _group(pgid)
        if not members:
            continue
        leader = next((start for pid, start in members if pid == pgid), None)
        if leader is not None:
            ours = bool(s.get("proc_start")) and proc_start(pgid) == s["proc_start"]
        else:
            ours = all(start >= (s.get("started") or 0) - 2 for _, start in members)
        if ours:
            kill_group(pgid)
            killed.append(pgid)
    return killed


class Full(Exception):
    """No room for another session now: the step is taken up again in a later round."""


class Stopped(Exception):
    """Another thread asked this scheduler to stop (the web server shutting down): wind down as for Ctrl-C."""


class Gone(Exception):
    """The work ended (a person stopped the requirement) between reading its state and starting its session."""


class Live:
    """A session running in a thread of its own. Begun and ended by the main thread."""

    def __init__(self, rid: str, tid: str | None, role: str, purpose: str, token: str, spec: str, agent: str):
        self.rid, self.tid, self.role, self.purpose, self.token = rid, tid, role, purpose, token
        self.spec, self.agent = spec, agent
        self.cancel = threading.Event()
        self.run: Run | None = None
        self.thread: threading.Thread | None = None

    def done(self) -> bool:
        return self.thread is not None and not self.thread.is_alive()


class Scheduler:
    def __init__(self, store: Store, paths: Paths, out=None):
        self.store, self.paths = store, paths
        self.main = store.config("main", "main")
        self.out = out or sys.stdout
        self.runs: list[tuple[str, Run]] = []
        self.steps: dict[str, int] = {}  # steps that did something, per requirement (the fuse counts them)
        self.sleep = time.sleep
        self.live: dict[tuple[str, str], Live] = {}  # (requirement, task id or "planner") -> its running session
        self.finished: set[str] = set()  # tasks whose session ended in this process (a commit is not a recovery)
        self.shown: set[tuple] = set()  # what was already told to the person, so a wait is said once
        self.cap = max(1, int(store.config("parallel", str(PARALLEL)) or PARALLEL))
        self.stop = threading.Event()  # set from another thread: stop every session and return
        self._line: str | None = None
        self._scope: str | None = None  # the task whose own worktree the step's git works in; None: the requirement's

    def say(self, line: str) -> None:
        if self._line:  # the step this line belongs to, said once there is something to say about it
            pending, self._line = self._line, None
            print(pending, file=self.out, flush=True)
        print(line, file=self.out, flush=True)

    # --- the loop -----------------------------------------------------------------------------

    def run(self, only: str | None = None, max_steps: int = MAX_STEPS, wait: bool = False) -> int:
        try:
            lock = hold_lock(self.paths)
        except Busy as busy:
            self.say(str(busy))
            return BUSY
        try:
            # Temp directories of sessions a dead scheduler left behind. With the lock held, none is in use
            # by a live session of ours; a leftover harness still in one is killed at its requirement's next step.
            if only and not any(r["id"] == only for r in self.store.requirements()):
                self.say(f"no requirement {only}")
                return 1
            # Every earlier scheduler is dead (the lock says so): nothing it started may go on writing.
            killed = reap(self.store.act(*SYS, "revoke_sessions")["revoked"])
            if killed:
                self.say(f"  killed leftover harness process groups: {killed}")
            gitops.remove_dir(self.paths.tmp_root)  # temp directories of those sessions
            try:
                return self._loop(only, max_steps, wait)
            except BaseException:
                self.stop_all()  # interrupted: every harness stops and every session is ended before we go
                raise
        finally:
            os.close(lock)

    def _loop(self, only: str | None, max_steps: int, wait: bool) -> int:
        while True:
            if self.stop.is_set():
                raise Stopped()
            self.collect()
            outcomes = {}
            for req in self.store.requirements():
                rid = req["id"]
                if only and rid != only:
                    continue
                outcomes[rid] = self.drive(rid, max_steps)
                if outcomes[rid] == "fail":
                    break  # no new session for the rest of the round: they would be stopped at once
            if "fail" in outcomes.values():
                self.stop_all()
                return 1
            if self.live:
                self.wait_any()
                continue
            if "started" in outcomes.values():  # it ended already: look again
                continue
            # A task held for another's files waits on that one: on a person only if nothing waits for quota.
            values = set(outcomes.values())
            quota = bool(values & {"quota", "quota-wait"})
            waiting = bool(values & {"wait", "quota-wait"}) or ("held" in values and not quota)
            if not quota:
                return WAITING if waiting else 0
            resume = self.store.next_resume()
            if resume is None:
                continue  # the pause ended meanwhile: go on (the step fuse counts every step that did something)
            for p in self.store.pauses():
                if p["until"]:
                    self.say(f"  {p['harness']} is paused by its account's usage limit until {clock(p['until'])}")
            if not wait:
                return WAITING if waiting else QUOTA
            self.say(f"  sleeping until {clock(resume)}, then carrying on (no tokens spent meanwhile)")
            while time.time() < resume and not self.stop.is_set():
                self.sleep(min(1.0, max(0.05, resume - time.time())))

    def drive(self, rid: str, max_steps: int) -> str:
        """Take the steps of `rid` until it waits, has started a session, or is finished. Only a step that
        did something counts towards the fuse: a requirement may wait for a person for days."""
        # The fuse counts per task (design 7.6): a plan of five parts takes about five times the steps of one.
        max_steps = max_steps * max(1, len(self.store._active_tasks(rid)))
        while True:
            n = self.steps.get(rid, 0) + 1
            if n > max_steps:
                quiet = self.quiet(rid)  # at the cap, waiting or being done is still fine: only acting is not
                if quiet:
                    return quiet
                break
            outcome = self.step(rid, n)
            if gitops.CRITICAL["deferred"] is not None:  # a signal came while git held the user's checkout
                raise SystemExit(gitops.CRITICAL["deferred"])
            if outcome in ("continue", "started"):
                self.steps[rid] = n
            if outcome != "continue":
                return outcome
        self.say(f"  step fuse ({max_steps}) blew on {rid}; run again to go on")
        return "fail"

    # --- sessions running at once --------------------------------------------------------------

    def wait_any(self) -> None:
        """Until a session ends, or ROUND_S passes (a person may have answered meanwhile). Short waits,
        so a signal reaches the main thread at once. A token revoked under a running session (a person
        ended its requirement) cancels it."""
        until = time.time() + ROUND_S
        while time.time() < until and not self.stop.is_set():
            for live in list(self.live.values()):
                row = self.store._one("SELECT valid FROM sessions WHERE token = ?", live.token)
                if row is not None and not row["valid"] and not live.cancel.is_set():
                    self.say(f"  {live.rid}: its session's token was revoked (a person ended it); stopping the session")
                    live.cancel.set()
                if live.done():
                    return
            time.sleep(0.1)

    def collect(self) -> None:
        """End, in the store, every session whose thread is over."""
        for key, live in list(self.live.items()):
            if live.done():
                self._end(key, live)

    def _end(self, key: tuple[str, str], live: Live, interrupted: bool = False) -> None:
        """End a session in the store, and only then stop tracking it: an interrupt in between leaves it
        tracked, to be ended on the next try. One the store cannot end (it failed, not an interrupt) is
        dropped with a word; the next scheduler revokes its token."""
        try:
            self.finish(live, interrupted)
        except Exception as failure:
            self.say(f"  could not end the session of {live.rid} in the store: {type(failure).__name__}: {failure}")
        del self.live[key]

    def stop_all(self) -> None:
        """Cancel every running session and end each once its harness is gone. Called on the way out.
        Sessions already over end as they are. Another Ctrl-C or SIGTERM meanwhile does not cut it short,
        since each adapter stops within a poll; the third gives up, and the next scheduler reaps the rest."""
        for key, live in list(self.live.items()):
            if live.done():
                self._end(key, live)
        for live in self.live.values():
            live.cancel.set()
        signals = 0
        while self.live and signals < 3:
            try:
                for key, live in list(self.live.items()):
                    live.thread.join(timeout=0.2)
                    if live.done():
                        self._end(key, live, interrupted=True)
            except BaseException:  # the first interrupt is the one run() raises again
                signals += 1

    def step(self, rid: str, n: int = 0) -> str:
        """Do the one thing the state of `rid` calls for. Returns continue | wait | done | fail.

        A git failure in FreeHands' own worktrees, or in merging, becomes a question for a person
        rather than a crash that would repeat on every run. Not a conflict between two parts of a plan:
        that goes to a resolve session (part_conflict)."""
        try:
            try:
                outcome = self._step(rid, n)
            except Gone:
                outcome = "continue"  # it ended while its session was being set up: the next step sees how
            if outcome in ("continue", "started"):
                self.say_line()
            self._line = None  # a quiet wait, or a step put off for want of room: nothing to say
            return outcome
        except Full:
            self._line = None
            return "full"
        except Paused as paused:
            self._line = None
            return self.paused(rid, paused)
        except (gitops.GitError, OSError) as failure:
            # The question names only the operation: git's output can carry an agent's words (a commit
            # message, a path), and answered questions are shown to agents. The person gets the full
            # output as the decision's detail, which no agent reads.
            if isinstance(failure, gitops.GitError):
                summary, detail = str(failure), failure.detail
            else:
                summary, detail = "a file operation failed", f"{type(failure).__name__}: {failure}"
            self.say(f"  git failed: {summary}" + (f"\n{detail}" if detail else ""))
            if self.store.requirement(rid)["status"] in TERMINAL_REQUIREMENT:
                return "done"
            if self.planned(rid):
                # Where it failed decides how much stops (design 7.3): a part's own worktree stops that part; the
                # requirement's worktree, which every part merges into, stops the whole requirement.
                tid = self._scope
                if self.store._open_on(rid, tid):
                    return "wait"
            else:
                if self.store.open_decision(rid):
                    return "wait"
                task = self.store.current_task(rid)
                tid = task["id"] if task and task["status"] not in ("merged", "aborted", "void") else None
            self.store.act(*SYS, "escalate", requirement_id=rid, task_id=tid,
                           question="提交或合并代码时 git 出了问题，需要你看一下仓库。处理好之后选第一项重试。",
                           options=["我已经处理好了，重试"], detail=f"{summary}\n{detail}".strip())
            self._line = None
            return "continue"

    def planned(self, rid: str) -> bool:
        """Is the requirement's work a plan of parts (v0.2), rather than v0.1's single task?"""
        return any(t["kind"] for t in self.store._active_tasks(rid))

    def running(self, rid: str, slot: str | None = None) -> bool:
        return any(key[0] == rid and (slot is None or key[1] == slot) for key in self.live)

    def task_busy(self, rid: str, tid: str) -> bool:
        """Is any session bound to this task running: its own, or the planner's ruling on it?"""
        return any(key[0] == rid and live.tid == tid for key, live in self.live.items())

    def _step(self, rid: str, n: int) -> str:
        self._scope = None
        req = self.store.requirement(rid)
        if req["status"] == AWAITING:
            if self.running(rid):  # the report's session is still ending: its worktree must not go yet
                return "running"
            return self._step_awaiting(rid, req, n)
        if req["status"] == "approved" and self.planned(rid):
            return self._step_plan(rid, req, n)
        if self.running(rid):  # v0.1's single task, and planning: one session at a time
            return "running"
        return self._step_legacy(rid, req, n)

    def _step_legacy(self, rid: str, req: dict, n: int) -> str:
        task = self.store.current_task(rid)
        where = f"{rid} `{req['status']}`" + (f", {task['id']} `{task['status']}`" if task else "")
        self._line = f"step {n}: {where}"  # said only if this step does or says something (not a quiet wait)

        if req["status"] in TERMINAL_REQUIREMENT:
            if ("done", rid) in self.shown:
                return "done"
            self.shown.add(("done", rid))
            self.say_line()
            # Best effort: nothing waits on them, and nobody can be asked about a finished requirement.
            # Every worktree of the requirement goes; its branches are kept.
            trees = [self.paths.impl(t["id"]) for t in self.store._all(
                "SELECT id FROM tasks WHERE requirement_id = ? AND status IN ('aborted', 'merged', 'developed', "
                "'accepted', 'void')", rid)]
            trees += [self.paths.review_part(t["id"]) for t in self.store._all(
                "SELECT id FROM tasks WHERE requirement_id = ? AND review_first = 1", rid)]
            trees += [self.paths.impl(rid), self.paths.review_for(rid)]
            for path in trees:
                if os.path.exists(path):
                    try:
                        gitops.remove_task_tree(self.paths.repo, path)
                    except (gitops.GitError, OSError) as failure:
                        self.say(f"  could not remove the worktree {os.path.basename(path)}: {failure}")
            return "done"
        decision = self.store.open_decision(rid)
        if decision:
            self.show_once(("decision", decision["id"]), lambda: self.show_decision(decision))
            return "wait"
        if req["status"] == TALKING:  # the planner asked: the person's turn in the conversation (design 5.13)
            self.show_once(("talk", rid, len(self.store.turns(rid))), lambda: self.show_talk(rid))
            return "wait"
        if req["status"] == "awaiting_approval":
            self.show_once(("plan", rid, task and task["id"]), lambda: self.show_plan(rid))
            return "wait"
        review = self.paths.review_for(rid)
        if req["status"] == "draft":
            under_way = self.store.scanning(rid)
            if under_way:
                # Design 5.14: a scan that began ends before anything else on the requirement, also when the
                # person has spoken meanwhile. Their words wait; the planner's turn comes after the scan.
                return self.step_scan(rid, under_way, waiting=not req["settled"])
        if req["status"] == "draft" and not req["settled"]:
            # The conversation before the plan: the planner reads what was said and replies, asking or saying
            # the direction is settled. One session per round; a later round loads the earlier session.
            self.room("planner")
            self.review_at_main(rid)
            self.start(rid, None, "planner", "converse", review)
            return "started"
        if req["status"] == "draft":
            scan = self.store.scan(rid)
            if scan is None or scan["status"] not in SCAN_OVER:  # design 5.14: settled, so the code is scanned first
                return self.step_scan(rid, scan)
            research = self.store.research(rid)
            if research and research["status"] == "researching":  # design 5.11: after the questions, before the plan
                return self.step_research(rid, research)
            self.room("planner")
            self.review_at_main(rid)
            self.start(rid, None, "planner", "plan", review)
            return "started"
        # approved: work on its task
        status, tid = task["status"], task["id"]
        if status == "todo":
            other = self.req_held_by(rid)
            if other:
                self.show_once(("held", rid, other), lambda: self.say(
                    f"  {rid} waits for {other} to reach {self.main} before it starts: they own the same files, and "
                    "starting now would end in a conflict when the second one merges"))
                return "held"
        if status in ("todo", "in_progress", "rework"):
            impl = self.task_tree(tid)
        if self.hold(task):
            return "continue"
        if status == "todo":
            self.store.act(*SYS, "start_work", task_id=tid)
        elif status in ("in_progress", "rework") and task["pending_submission"]:
            # The submission still stands (an agent that asked a person since voided it): commit it. Right
            # after its session ended here, or left over from a scheduler that died before it could.
            self.commit(task, recovered=tid not in self.finished)
        elif status == "noted":  # notes wait for the planner's ruling (design 5.12)
            self.start_ruling(rid, task)
            return "started"
        elif status in ("in_progress", "rework"):
            self.room("implementer")
            self.start(rid, tid, "implementer", "implement", impl, writable=True)
            return "started"
        elif status == "in_review":
            self.room("reviewer")
            self.review_at_change(rid, tid)
            self.start(rid, tid, "reviewer", "review", review)
            return "started"
        elif status == "accepted":
            sha = gitops.ensure_merged(self.paths.repo, self.branch(tid), self.main)
            self.store.act(*SYS, "merge", task_id=tid)
            self.say(f"  merged {self.branch(tid)} into {self.main} at {sha[:10]}")
        elif status == "merged":
            gitops.remove_task_tree(self.paths.repo, self.paths.impl(tid))
            self.room("planner")
            self.review_at_main(rid)
            self.start(rid, tid, "planner", "report", review)
            return "started"
        else:  # escalated without an open decision, or aborted while the requirement is not: should not happen
            self.say(f"  {tid} is `{status}` and nothing in the rules says what comes next")
            return "fail"
        return "continue"


    # --- after delivery: the person accepts or sends it back (direction 3, design 5.9) -------------------

    def _step_awaiting(self, rid: str, req: dict, n: int) -> str:
        """Nothing runs until the person answers, which may take days: the worktrees go (the branches stay;
        a send-back brings them back). It accepts by itself only if `acceptance.auto_accept_s` is set."""
        since = self.awaiting_since(rid)
        key = ("awaiting", rid, since)
        if key not in self.shown:
            self._line = f"step {n}: {rid} `{AWAITING}`"
            self.say_line()
            self.remove_trees(rid)
        try:
            auto = float(self.store.config("acceptance.auto_accept_s") or "nan")
        except ValueError:
            auto = float("nan")  # not a number: off, as when unset
        if auto == auto and since is not None and time.time() - since >= auto:
            self.store.act(*SYS, "accept_delivery", requirement_id=rid)
            self.say(f"  {rid}: nobody answered for {auto:.0f}s; accepted on the person's behalf (configured)")
            return "continue"
        self.show_once(key, lambda: self.say(
            f"  WAITING FOR A PERSON — {rid} is delivered; look at it, then\n"
            f"    accept it with: freehands accept {rid}\n"
            f"    or send it back with: freehands rework {rid} --note WHAT-IS-WRONG"))
        return "wait"

    def awaiting_since(self, rid: str) -> float | None:
        """When the requirement last began to wait for acceptance: its last report, or a send-back the person
        then made a new requirement of."""
        ts = [r["ts"] for r in self.store.reports(rid)]
        ts += [e["ts"] for e in self.store._all("SELECT ts, detail FROM events WHERE action = 'answer_decision' AND ok = 1")
               if json.loads(e["detail"]).get("requirement") == rid
               and (json.loads(e["detail"]).get("result") or {}).get("feedback") == "split"]
        return max(ts) if ts else None

    def remove_trees(self, rid: str) -> None:
        """Best effort, as at delivery: every worktree of the requirement goes, its branches stay."""
        tasks = self.store._all("SELECT * FROM tasks WHERE requirement_id = ?", rid)  # voided parts' too
        trees = [self.paths.impl(t["id"]) for t in tasks]
        trees += [self.paths.review_part(t["id"]) for t in tasks if t["review_first"]]
        trees += [self.paths.impl(rid), self.paths.review_for(rid)]
        for path in trees:
            if os.path.exists(path):
                try:
                    gitops.remove_task_tree(self.paths.repo, path)
                except (gitops.GitError, OSError) as failure:
                    self.say(f"  could not remove the worktree {os.path.basename(path)}: {failure}")

    def take_main(self, rid: str, integ: dict, feedback: bool = False) -> str:
        """Merge main into the requirement branch in its own worktree (design 7.3): recorded as a change when it
        merges cleanly, or, when it conflicts, the integration task goes to rework for an implementer to resolve
        the files. Returns "clean" or "conflict"."""
        self._scope = None
        tree = self.req_tree(rid)
        tip, conflicted = gitops.merge_main_into(tree, self.main, f"Merge {self.main} into {self.branch(rid)}")
        if conflicted:
            self.store.act(*SYS, "record_conflict", task_id=integ["id"], files=conflicted, feedback=feedback)
            self.say(f"  merging {self.main} into {self.branch(rid)} conflicts in {', '.join(conflicted)}; "
                     "an implementer resolves it, then it is reviewed again")
            return "conflict"
        made = self.store.act(*SYS, "record_main_merged", task_id=integ["id"], sha=tip, feedback=feedback)
        if made["change_id"]:
            self.say(f"  {self.main} merged into {self.branch(rid)}: {tip[:10]} (recorded as {made['change_id']})")
        return "clean"

    def align_off(self) -> bool:
        return (self.store.config("align", "on") or "on").strip().lower() in ("off", "false", "no", "0")

    def align_due(self, rid: str, dev: list[dict]) -> bool:
        """Is the plan to be checked before work starts (design 5.10)? Only before any part started, unless
        `config align off`; once checked (done or failed), never again. A check under way when it is turned off is
        still taken to its end, by step_align, which ends it at once."""
        if not dev:
            return False
        row = self.store.alignment(rid)
        if row is not None:
            return row["status"] in ("aligning", "settling")
        return not self.align_off() and all(t["status"] == "todo" for t in dev)

    def step_align(self, rid: str) -> str:
        """The aligner, then (if it raised points) the planner. A session of either that did not end as it should,
        twice, or once without being interrupted, fails the check: work then starts on the specs as they are."""
        if self.running(rid, "planner"):  # the aligner's and the planner's sessions share the requirement's slot
            return "running"
        row = self.store.alignment(rid)
        if row is None:
            self.store.act(*SYS, "begin_alignment", requirement_id=rid)
            self.say(f"  {rid}: checking the plan before work starts")
            return "continue"
        if self.align_off():  # turned off while under way: end it, and work starts
            self.store.act(*SYS, "end_alignment", requirement_id=rid, note="the check was turned off (config align off)")
            self.say(f"  {rid}: the plan check was turned off; work starts on the specs as they are")
            return "continue"
        purpose = "align" if row["status"] == "aligning" else "settle"
        # A session cut short by its account's usage limit is not a failure: the pause is waited out (design 8.6).
        done = [x for x in self.store.sessions(rid) if x["purpose"] == purpose and x["ended"] is not None
                and x["started"] >= row["started"] and not x["limited"]]
        if len(done) >= 2 or any("interrupted" not in (x["error"] or "") for x in done):
            self.store.act(*SYS, "end_alignment", requirement_id=rid,
                           note=f"the {purpose} session ended without finishing: " + ((done[-1]["error"] or "")[:300]))
            self.say(f"  {rid}: the plan check did not finish ({purpose}); work starts on the specs as they are")
            return "continue"
        self._scope = None
        if purpose == "align":
            self.room("reviewer")
            self.review_at_main(rid)
            self.start(rid, None, "reviewer", "align", self.paths.review_for(rid))
        else:
            self.room("planner")
            self.review_at_main(rid)
            self.start(rid, None, "planner", "settle", self.paths.review_for(rid))
        return "started"

    def step_scan(self, rid: str, scan: dict | None, waiting: bool = False) -> str:
        """The reviewer's scan of the code, between "the direction is settled" and the plan (design 5.14). It
        cannot hold the plan up for good, and it never sends anybody to the person: a repository with nothing in
        it is recorded as skipped; a session that ends without a report is tried once more; after that the scan
        is recorded as failed and the planner plans without it (the person is told so where they read the plan).
        An interrupted session and one cut short by a usage limit do not count as tries.

        `waiting`: the person has spoken since the scan began. A scan session that runs then is left to end (this
        is not reached while it runs: one session at a time before the plan). But no session is started for the
        scan any more, neither a first one nor another try: it was begun for a reading the planner is about to
        replace, so it is recorded as failed, and the planner reads the person's words next. Its new reading is
        scanned, since there is no report to keep."""
        has_code = self.has_code()
        if scan is None or scan["status"] == "cancelled":
            begun = self.store.act(*SYS, "begin_scan", requirement_id=rid)
            self.say(f"  {rid}: the direction is settled; the reviewer scans the code before the plan "
                     f"(scan #{begun['scan']}, for reading #{begun['reading']})")
            if has_code:
                return "continue"
        if not has_code:
            self.store.act(*SYS, "skip_scan", requirement_id=rid,
                           note="the repository holds no files yet: there is no code to read")
            self.say(f"  {rid}: no scan: the repository holds no files yet; planning goes on")
            return "continue"
        if waiting:
            ran = [x for x in self.store.sessions(rid) if x["purpose"] == "scan" and x["ended"] is not None
                   and x["started"] >= scan["started"]]
            how = (f"its session ended without a report ({(ran[-1]['error'] or 'no report handed in').strip()[:200]})"
                   if ran else "it had not run yet")
            self.store.act(*SYS, "end_scan", requirement_id=rid,
                           note=f"the person spoke after this scan began, and {how}: it is not run again for the "
                                "reading it was begun with")
            self.say(f"  {rid}: the person spoke, and the scan under way has no report ({'ended without one' if ran else 'not run yet'}); "
                     "it is not run again for the earlier reading, the planner reads their words next")
            return "continue"
        tried = [x for x in self.store.sessions(rid) if x["purpose"] == "scan" and x["ended"] is not None
                 and x["started"] >= scan["started"] and not x["limited"] and "interrupted" not in (x["error"] or "")]
        if len(tried) >= SCAN_TRIES:
            last = tried[-1]
            why = (last["error"] or "").strip()[:300] or "its session ended without handing in a report"
            self.store.act(*SYS, "end_scan", requirement_id=rid,
                           note=f"the reviewer's scan did not come back with a report, {len(tried)} times: {why}")
            self.say(f"  {rid}: the scan did not come back with a report ({len(tried)} tries); the plan is made "
                     "without it, and the person is told so with the plan")
            return "continue"
        self.room("reviewer")
        self.review_at_main(rid)
        self.start(rid, None, "reviewer", "scan", self.paths.review_for(rid))
        return "started"

    def has_code(self) -> bool:
        """Is there anything in the main branch for a reviewer to read? Not in a project that was just made: no
        files at all, or only the ones that tell git what to do."""
        top = gitops.git(self.paths.repo, "ls-tree", "--name-only", self.main).splitlines()
        return any(name not in NOT_CODE for name in top)

    def step_research(self, rid: str, row: dict) -> str:
        """The researcher, once the planner asked for it (design 5.11). It cannot hold the plan up: a session that
        did not finish (failed, cut off at its time limit) twice, or once without being interrupted, ends the
        research, and the planner plans with whatever was recorded. A usage-limit pause waits, as everywhere."""
        spec = self.store.config("harness.researcher", adapters.DEFAULTS["researcher"])
        if spec.split(":")[0] not in adapters.RESEARCH_HARNESSES:
            self.store.act(*SYS, "end_research", requirement_id=rid,
                           note=f"the researcher's harness {spec} cannot be held to web search alone")
            self.say(f"  {rid}: no research: the harness {spec} cannot be held to web search alone; planning goes on")
            return "continue"
        done = [x for x in self.store.sessions(rid) if x["purpose"] == "research" and x["ended"] is not None
                and x["started"] >= row["started"] and not x["limited"]]
        forbidden = any(FORBIDDEN in (x["error"] or "") for x in done)
        if forbidden or len(done) >= 2 or any("interrupted" not in (x["error"] or "") for x in done):
            # One that reached past web search may have been steered by a page: nothing it recorded is kept.
            self.store.act(*SYS, "end_research", requirement_id=rid, discard=forbidden,
                           note="the research session ended without finishing: " + ((done[-1]["error"] or "")[:300]))
            self.say(f"  {rid}: the research did not finish; planning goes on with "
                     + ("nothing from it" if forbidden else "what it found"))
            return "continue"
        self.room("researcher")
        # An empty directory outside every repository: a harness looks up from its working directory for project
        # instructions and git context, and the home usually sits inside the person's repository. Removed after.
        cwd = tempfile.mkdtemp(prefix=f"freehands-research-{rid}-")
        self.start(rid, None, "researcher", "research", cwd)
        return "started"

    def gate_on(self) -> bool:
        """Do requirements on the same files wait for each other (design 7.6, R12)? Off by default since
        direction 3 (C14): conflicts are resolved when main is merged in (7.3). v0.1's single task, which has no
        such resolution, always waits."""
        return self.store.config("gate", "off") == "on"

    # --- a plan of parts (v0.2, design 5.8, 7.1) ------------------------------------------------------

    def _step_plan(self, rid: str, req: dict, n: int) -> str:
        """One thing the plan calls for, or every session it can start now. The system's own steps come
        first, one per call: start a part whose dependencies are in, commit a submitted part, merge a done
        part into the requirement branch (a conflict there goes back to the part, for a resolve session),
        create the integration task, commit or merge it. Otherwise every
        task that needs an agent and has none gets a session, as far as there is room; a part waiting for
        a person stops only itself and what depends on it."""
        tasks = self.store._active_tasks(rid)
        dev = [t for t in tasks if t["kind"] == "dev"]
        integ = next((t for t in tasks if t["kind"] == "integration"), None)
        by_id = {t["id"]: t for t in tasks}
        self._line = f"step {n}: {rid} `{req['status']}`, " + ", ".join(f"{t['id']} `{t['status']}`" for t in tasks)
        asked = self.store._open_on(rid, None)
        if asked:  # a question on the requirement itself stops all of it
            self.show_once(("decision", asked["id"]), lambda: self.show_decision(
                dict(asked, options=json.loads(asked["options"]))))
            return "wait"
        fb = self.store.open_feedback(rid)
        if fb and integ and integ["status"] == "merged" and not self.task_busy(rid, integ["id"]):
            # The person sent the delivery back (design 5.9): main comes in first, then the planner takes it in.
            if not fb["refreshed"]:
                self.take_main(rid, integ, feedback=True)
                return "continue"
            if self.running(rid, "planner"):
                return "running"
            self._scope = None
            self.room("planner")
            self.review_at_change(rid, integ["id"])
            self.start(rid, integ["id"], "planner", "intake", self.paths.review_for(rid))
            return "started"
        held = False
        if not self.in_flight(rid):  # its branch is not cut yet: wait for a requirement on the same files if it must
            other = self.req_held_by(rid, legacy_only=not self.gate_on())
            if other:
                self.show_once(("held", rid, other), lambda: self.say(
                    f"  {rid} waits for {other} to reach {self.main} before it starts: they own the same files"))
                held = True
        if not held and self.align_due(rid, dev):  # design 5.10: checked right before its first part may start
            return self.step_align(rid)
        for t in dev:
            tid, status = t["id"], t["status"]
            if self.task_busy(rid, tid):
                continue
            if self.hold(t):
                return "continue"
            ready = all(by_id.get(d, self.store.task(d))["status"] == "merged" for d in json.loads(t["depends_on"] or "[]"))
            if status == "todo" and ready and not held:
                self._scope = None
                self.req_tree(rid)
                self._scope = tid
                self.part_tree(rid, tid)
                self.store.act(*SYS, "start_work", task_id=tid)
                self.say(f"  {tid} starts: {t['title']}")
                return "continue"
            if status in ("in_progress", "rework") and t["pending_submission"]:
                self._scope = tid
                if t["conflict"]:
                    return self.commit_resolution(rid, t)
                self.commit(t, recovered=tid not in self.finished, tree=self.part_tree(rid, tid), start=self.branch(rid))
                return "continue"
            if status == "developed" or (status == "accepted" and t["review_first"]):
                self._scope = None
                try:
                    tip = gitops.merge_into(self.req_tree(rid), self.branch(tid), f"Merge {tid}: {t['title']}")
                except gitops.Conflict:
                    return self.part_conflict(rid, t)
                self.store.act(*SYS, "merge", task_id=tid)
                self.say(f"  merged {tid} into {self.branch(rid)} at {tip[:10]}")
                for path in (self.paths.impl(tid), self.paths.review_part(tid)):
                    if os.path.exists(path):
                        try:  # best effort, as at delivery: the part is in, nothing waits on its worktree
                            gitops.remove_task_tree(self.paths.repo, path)
                        except (gitops.GitError, OSError) as failure:
                            self.say(f"  could not remove the worktree {os.path.basename(path)}: {failure}")
                return "continue"
        if dev and integ is None and all(t["status"] == "merged" for t in dev):
            self._scope = None
            sha = gitops.git(self.req_tree(rid), "rev-parse", "HEAD")
            made = self.store.act(*SYS, "create_integration", requirement_id=rid, sha=sha)
            self.say(f"  every part is in: {made['task_id']} reviews the whole at {sha[:10]}")
            return "continue"
        if integ and not self.task_busy(rid, integ["id"]):
            tid, status = integ["id"], integ["status"]
            if self.hold(integ):
                return "continue"
            if status in ("in_progress", "rework") and integ["pending_submission"]:
                self._scope = None
                if integ["conflict"]:
                    return self.commit_resolution(rid, integ)
                self.commit(integ, recovered=tid not in self.finished, tree=self.req_tree(rid))
                return "continue"
            if status == "accepted":
                # Main comes into the requirement branch first, in FreeHands' own worktree (design 7.3): a conflict
                # is resolved and reviewed there, and the person's checkout only ever sees a fast-forward.
                if self.take_main(rid, integ) == "conflict":
                    return "continue"
                self._scope = None
                if not gitops.ok(self.paths.repo, "merge-base", "--is-ancestor", self.main, self.branch(rid)):
                    return "continue"  # main moved meanwhile: take it in again, never merge in the person's checkout
                sha = gitops.ensure_merged(self.paths.repo, self.branch(rid), self.main)
                self.store.act(*SYS, "merge", task_id=tid)
                self.say(f"  merged {self.branch(rid)} into {self.main} at {sha[:10]}")
                return "continue"
            if status == "merged":
                if self.running(rid, "planner"):
                    return "running"
                self._scope = None
                self.room("planner")
                self.review_at_main(rid)
                self.start(rid, tid, "planner", "report", self.paths.review_for(rid))
                return "started"
        # Sessions: every task that needs an agent and has none, as far as there is room.
        started, waits, quota, full = 0, False, False, False
        for t in dev + ([integ] if integ else []):
            tid, status = t["id"], t["status"]
            if self.task_busy(rid, tid):
                continue
            if status == "escalated":
                d = self.store._open_on(rid, tid)
                if d:
                    self.show_once(("decision", d["id"]), lambda d=d: self.show_decision(
                        dict(d, options=json.loads(d["options"]))))
                waits = True
                continue
            if status == "noted" and self.store._open_on(rid, tid):
                # The planner asked the person about this task's notes: it rules once they have answered.
                d = self.store._open_on(rid, tid)
                self.show_once(("decision", d["id"]), lambda d=d: self.show_decision(
                    dict(d, options=json.loads(d["options"]))))
                waits = True
                continue
            if status not in ("in_progress", "rework", "in_review", "noted"):
                continue
            try:
                if status == "noted":  # notes wait for the planner's ruling (design 5.12)
                    if self.running(rid, "planner"):
                        continue  # one ruling at a time: the planner has one worktree (design 7.6)
                    self.start_ruling(rid, t)
                elif status in ("in_progress", "rework"):
                    self.room("implementer")
                    self._scope = tid if t["kind"] == "dev" else None
                    tree = self.part_tree(rid, tid) if t["kind"] == "dev" else self.req_tree(rid)
                    purpose = "resolve" if t["conflict"] else "implement"
                    self.start(rid, tid, "implementer", purpose, tree, writable=True)
                else:  # in_review: a review_first part in its own worktree, the integration in the requirement's
                    self.room("reviewer")
                    self._scope = tid if t["kind"] == "dev" else None
                    if t["kind"] == "dev":
                        tree = self.review_part_at_change(tid)
                    else:
                        self.review_at_change(rid, tid)
                        tree = self.paths.review_for(rid)
                    self.start(rid, tid, "reviewer", "review", tree)
                started += 1
            except Full:
                full = True
                break
            except Paused as paused:
                kind = self.paused(rid, paused)  # each said once; both kinds kept
                quota = quota or kind == "quota"
                waits = waits or kind == "wait"
            except Gone:
                return "continue"
        if started:
            return "started"
        self._line = None
        if full:
            return "full"
        if waits and quota:
            return "quota-wait"  # a person must act on one part, another only waits for an account to come back
        if waits:
            return "wait"
        if quota:
            return "quota"
        if held:
            return "held"
        if self.running(rid):
            return "running"
        self.say(f"  {rid}: nothing in the rules says what comes next: "
                 + ", ".join(f"{t['id']} `{t['status']}`" for t in tasks))
        return "fail"

    def part_conflict(self, rid: str, t: dict) -> str:
        """Merging a part into the requirement branch conflicted (design 7.3, v0.12): two parts built at once
        changed the same lines. Nobody is asked. The requirement branch is merged into the part's own worktree
        instead, where the same conflict shows as markers in the files, and the store sends the part back,
        marked with the files and the parts on the other side; a resolve session follows. The requirement's
        worktree stays clean meanwhile, so other parts go on merging into it.

        Safe to repeat: after a crash the part is still `developed`, merging it conflicts again, and the merge
        already in progress in its worktree is found, not started twice."""
        tid = t["id"]
        self._scope = tid  # from here on the git is in the part's own worktree: a failure stops that part only
        tree = self.part_tree(rid, tid)
        _, conflicted = gitops.merge_main_into(tree, self.branch(rid), f"Merge {self.branch(rid)} into {self.branch(tid)}")
        if not conflicted:  # git merged it this way round after all; the part's branch now holds both: merge it
            return "continue"
        others = gitops.others_in(tree, conflicted)
        made = self.store.act(*SYS, "record_conflict", task_id=tid, files=conflicted, conflict_with=others)
        self.say(f"  merging {tid} into {self.branch(rid)} conflicts in {', '.join(conflicted)}"
                 + (f" (the other side: {', '.join(made['conflict_with'])})" if made["conflict_with"] else "")
                 + "; an implementer resolves it in the part's worktree, then it is merged")
        return "continue"

    # --- pieces -------------------------------------------------------------------------------

    def hold(self, t: dict) -> bool:
        """A session on this task ended and left the planner a note to rule on, with nothing submitted and no
        verdict: the task stops for the planner, where it is (design 5.12). Asked before anything else is done
        for the task, and read from the store alone, so a scheduler that died in between loses nothing. A
        submission still to be committed comes first: its commit stops the task by itself."""
        if t["status"] not in ("in_progress", "rework", "in_review") or t["pending_submission"] \
                or not self.store.blocking_notes(t["id"]):
            return False
        self.store.act(*SYS, "hold_for_notes", task_id=t["id"])
        self.say(f"  {t['id']} stops where it is: a note waits for the planner's ruling")
        return True

    def start_ruling(self, rid: str, t: dict) -> None:
        """The planner's session that rules on a task's notes. It sees the code as of the task's latest change
        (or main, before the first one), as its rulings on rounds and disputes always did."""
        self.room("planner")
        self._scope = None
        if self.store.latest_change(t["id"]):
            self.review_at_change(rid, t["id"])
        else:
            self.review_at_main(rid)
        self.start(rid, t["id"], "planner", "ruling", self.paths.review_for(rid))

    def branch(self, tid: str) -> str:
        """A task's branch, or (given a requirement id) the requirement's branch: freehands/<home id>/R-n."""
        return gitops.branch_name(self.store.config("home_id"), tid)

    def req_tree(self, rid: str) -> str:
        """The requirement's worktree, on its branch, cut from main when the first part starts (design 7.3).
        Parts merge into it; the integration task works in it."""
        path = self.paths.impl(rid)
        gitops.clear_stale_lock(path)
        gitops.ensure_task_tree(self.paths.repo, path, self.branch(rid), self.main)
        return path

    def part_tree(self, rid: str, tid: str) -> str:
        """A part's worktree, on its branch, cut from the requirement branch: everything merged into it so
        far, which holds every part this one depends on, is in it."""
        scope, self._scope = self._scope, None  # the requirement's worktree failing is the whole requirement's
        self.req_tree(rid)
        self._scope = scope
        path = self.paths.impl(tid)
        gitops.clear_stale_lock(path)
        gitops.ensure_task_tree(self.paths.repo, path, self.branch(tid), self.branch(rid))
        return path

    def review_part_at_change(self, tid: str) -> str:
        path = self.paths.review_part(tid)
        gitops.clear_stale_lock(path)
        gitops.ensure_review_tree(self.paths.repo, path, self.main)
        gitops.checkout_review(path, self.store.latest_change(tid)["sha"])
        return path

    def task_tree(self, tid: str) -> str:
        path = self.paths.impl(tid)
        gitops.clear_stale_lock(path)
        gitops.ensure_task_tree(self.paths.repo, path, self.branch(tid), self.main)
        return path

    def _review_tree(self, rid: str) -> str:
        path = self.paths.review_for(rid)
        gitops.clear_stale_lock(path)
        gitops.ensure_review_tree(self.paths.repo, path, self.main)
        return path

    def review_at_main(self, rid: str) -> None:
        gitops.checkout_review(self._review_tree(rid), gitops.git(self.paths.repo, "rev-parse", self.main))

    def review_at_change(self, rid: str, tid: str) -> None:
        gitops.checkout_review(self._review_tree(rid), self.store.latest_change(tid)["sha"])

    def room(self, role: str) -> None:
        """Can a session for `role` start now? Asked before anything is done for it (no worktree checked
        out, nothing said each round): there must be a free place, and the role's harness not paused."""
        if len(self.live) >= self.cap:
            raise Full()
        self.check_pause(role)

    def paused(self, rid: str, paused: "Paused") -> str:
        """What a step whose session cannot start for an account's limit returns, said once."""
        p = paused.pause
        if p["until"] is not None:
            self.show_once(("pause", rid, p["harness"], p["until"]), lambda: self.say(
                f"  the {paused.role}'s harness {p['harness']} is paused by its account's usage limit until "
                f"{clock(p['until'])}; other work goes on"))
            return "quota"
        # It will not come back by itself: a person handles it, through its question.
        for d in self.store.open_account_decisions():
            if d["harness"] == p["harness"]:
                self.show_once(("decision", d["id"]), lambda d=d: self.show_decision(d))
        return "wait"

    def check_pause(self, role: str) -> tuple[str, str, str | None, str]:
        """Raise Paused if the account `role` runs on is paused. Returns (spec, agent, model, key)."""
        spec = self.store.config(f"harness.{role}", adapters.DEFAULTS[role])
        model = self.store.config(f"model.{role}")
        key = harness_key(spec, model)
        pause = self.store.pause(key)
        if pause:
            if pause["until"] is None:
                self.store.act(*SYS, "repair_pauses")  # make sure a person is being asked
                pause = self.store.pause(key) or pause
            raise Paused(role, pause)
        return spec, spec.split(":")[0], model, key

    def quiet(self, rid: str) -> str | None:
        """What a requirement that needs nothing done would return: done, or waiting for a person."""
        req = self.store.requirement(rid)
        if req["status"] in TERMINAL_REQUIREMENT:
            return "done"
        if req["status"] in (TALKING, "awaiting_approval", AWAITING):
            return "wait"
        if self.planned(rid):  # a question on one part leaves the others work to do
            return "wait" if self.store._open_on(rid, None) else None
        return "wait" if self.store.open_decision(rid) else None

    def files_of(self, rid: str) -> list[str]:
        return [f for t in self.store._active_tasks(rid) if t["kind"] != "integration" for f in json.loads(t["files"])]

    def in_flight(self, rid: str) -> bool:
        """Has the requirement cut its branch from main and not yet brought it back? v0.1's task from its start
        to its merge; a plan from its first part's start to the integration task's merge."""
        if self.store.requirement(rid)["status"] != "approved":
            return False
        tasks = self.store._active_tasks(rid)
        if not any(t["status"] != "todo" for t in tasks):
            return False
        if any(t["kind"] for t in tasks):
            return not any(t["kind"] == "integration" and t["status"] == "merged" for t in tasks)
        return any(t["status"] not in ("merged", "aborted") for t in tasks)

    def req_held_by(self, rid: str, legacy_only: bool = False) -> str | None:
        """Another requirement this one must wait for before it cuts its branch from main (design R12, 7.6):
        one in flight that owns a file this one owns, or an older one waiting to start on such a file. Two
        requirements on one file worked on at once both start from the same main, and the second to reach
        main conflicts; one after the other, the second starts from a main with the first in it. Decided
        for the whole requirement, once, before its branch is cut: a requirement in flight never waits for
        another, so no two can wait for each other. One that waits for a person holds nothing up, as in
        v0.1, where the others went on meanwhile."""
        mine = self.files_of(rid)
        mine_n = int(rid.split("-")[1])
        for other in self.store.requirements():
            oid = other["id"]
            if oid == rid or other["status"] != "approved" or self.store.open_decision(oid):
                continue
            if legacy_only and self.planned(oid):  # gate off (C14): only v0.1's task, which merges into main as is
                continue
            theirs = self.files_of(oid)
            if not overlap(mine, theirs):
                continue
            if self.in_flight(oid):
                return oid
            if int(oid.split("-")[1]) < mine_n:  # older, approved, not started: it goes first
                return oid
        return None

    def held_by(self, task: dict) -> dict | None:
        """v0.1's per-task form of the gate (kept for its callers): the first task of the requirement that
        holds this task's requirement back, or None."""
        other = self.req_held_by(task["requirement_id"])
        if not other:
            return None
        tasks = self.store._active_tasks(other)
        return tasks[0] if tasks else {"id": other, "requirement_id": other}

    def _held_by_task(self, task: dict) -> dict | None:
        """Another requirement's task, started and not yet merged, that owns a file this one owns (design R12).
        Two requirements on one file, worked on at once, both branch from the same main, and the second to
        merge conflicts; one after the other, the second starts from main with the first in it. A task
        that waits for a person holds nothing up, as in v0.1, where the others went on meanwhile."""
        mine = json.loads(task["files"])
        for other in self.store._all("SELECT * FROM tasks WHERE requirement_id != ? AND status IN "
                                     "('in_progress', 'in_review', 'rework', 'accepted') ORDER BY id",
                                     task["requirement_id"]):
            if overlap(mine, json.loads(other["files"])):
                return other
        # A part already in its requirement branch holds its files until that branch reaches main.
        for other in self.store._all("SELECT t.* FROM tasks t JOIN requirements r ON r.id = t.requirement_id "
                                     "WHERE t.kind = 'dev' AND t.status IN ('developed', 'merged') "
                                     "AND r.status = 'approved' AND t.requirement_id != ? AND NOT EXISTS "
                                     "(SELECT 1 FROM tasks i WHERE i.requirement_id = t.requirement_id AND "
                                     "i.kind = 'integration' AND i.status = 'merged') ORDER BY t.id",
                                     task["requirement_id"]):
            if overlap(mine, json.loads(other["files"])):
                return other
        # An older requirement's task held for the same files goes first: otherwise, the moment their blocker
        # merges, a newer one later in the same round would start and the older could wait for ever.
        # Unless that requirement waits for a person: it holds nothing up then.
        mine_n = int(task["requirement_id"].split("-")[1])
        for other in self.store._all("SELECT t.* FROM tasks t JOIN requirements r ON r.id = t.requirement_id "
                                     "WHERE t.status = 'todo' AND r.status = 'approved' AND t.requirement_id != ? "
                                     "ORDER BY t.id", task["requirement_id"]):
            older = int(other["requirement_id"].split("-")[1]) < mine_n
            if older and not self.store.open_decision(other["requirement_id"]) and \
                    overlap(mine, json.loads(other["files"])):
                return other
        return None

    def say_line(self) -> None:
        if self._line:
            pending, self._line = self._line, None
            print(pending, file=self.out, flush=True)

    def show_once(self, key: tuple, show) -> None:
        if key not in self.shown:
            self.shown.add(key)
            show()

    def commit(self, task: dict, recovered: bool = False, tree: str | None = None, start: str | None = None) -> None:
        """Commit a submitted change and send it on. Safe to repeat after a crash. Where a branch starts
        decides what its first commit is measured from: main for v0.1's task, the requirement branch for a
        part (D11: else the parts it depends on vanish from its branch), its last change for the integration.

        Everything the implementer changed is committed, whatever the plan named (v0.12, stage 0): only new
        caches, logs and big files are left out (gitops.hygiene). The change records what was left out, and
        what it changed that the plan did not name."""
        impl = tree or self.task_tree(task["id"])
        latest = self.store.latest_change(task["id"])
        base = latest["sha"] if latest else gitops.git(impl, "merge-base", start or self.main, "HEAD")
        sha, ignored = gitops.commit_submission(
            impl, gitops.hygiene(impl),
            f"{task['id']} round {task['round']}: {task['pending_summary']}", task["pending_submission"], base)
        made = self.store.act(*SYS, "record_change", task_id=task["id"], sha=sha, author=self.store.config(
            "harness.implementer", adapters.DEFAULTS["implementer"]).split(":")[0], ignored=ignored,
            changed=gitops.changed_in(impl, sha))
        note = " (recovered: submitted before a crash, committed now)" if recovered else ""
        where = {"in_review": "and sent to review", "noted": "; the planner rules on its notes before it goes on"}.get(
            made["status"], "(developed)")
        self.say(f"  committed {sha[:10]} {where}{note}" + self._left_out(ignored, made["unplanned"]))

    @staticmethod
    def _left_out(ignored: list[str], unplanned: list[str]) -> str:
        return ((f"; not committed (caches, logs, big files): {ignored}" if ignored else "")
                + (f"; changed though the plan did not name them: {unplanned}" if unplanned else ""))

    def commit_resolution(self, rid: str, task: dict) -> str:
        """Commit an implementer's resolution of a merge conflict (design 7.3): a merge commit with both parents.
        For the integration task, main was merged into the requirement branch, in the requirement's worktree; for
        a part (v0.12), the requirement branch into the part, in the part's own. Everything the resolver changed
        is committed, conflicted or not, but new caches, logs and big files.

        When it cannot be committed, the system leaves the planner a note (v0.12, stage 1; before that it asked
        the person): the planner refuses with how to resolve it, or lets another session try, or voids the part
        and plans its work again, or asks the person. Markers left in a file mean it is not resolved; a merge
        undone behind FreeHands' back is merged again first."""
        tid, part = task["id"], task["kind"] == "dev"
        tree = self.part_tree(rid, tid) if part else self.req_tree(rid)
        theirs = self.branch(rid) if part else self.main  # what was merged in
        mine = self.branch(tid) if part else self.branch(rid)
        conflicted = json.loads(task["conflict"])
        if not gitops.resolution_pending(tree, task["pending_submission"]):
            # The merge was undone or committed behind FreeHands' back (an agent ran git): back to the last recorded
            # change, merge again, and ask before another try, so this cannot go round unseen.
            latest = self.store.latest_change(tid)
            gitops.git(tree, "reset", "-q", "--hard", latest["sha"])
            gitops.git(tree, "clean", "-q", "-fd")
            _, again = gitops.merge_main_into(tree, theirs, f"Merge {theirs} into {mine}")
            if again and part:
                self.store.act(*SYS, "record_conflict", task_id=tid, files=again,
                               conflict_with=gitops.others_in(tree, again))
            elif again:
                self.store.act(*SYS, "record_conflict", task_id=tid, files=again)
            self.store.act(*SYS, "system_note", task_id=tid, topic="conflict", text=(
                "The session that was to resolve this merge conflict used git itself (it committed, or undid the "
                "merge). Its work was taken back and the merge made again, so the conflicted files hold their markers "
                "again. Rule on this note: either way another session resolves the conflict and reads your `reason`; "
                "or void this part and plan its work again (amend_plan); or ask the person with escalate."))
            self.say(f"  {tid}: the resolving session used git itself; its work was taken back, and the planner rules")
            return "continue"
        left = gitops.conflict_markers(tree, conflicted)
        if left:
            self.store.act(*SYS, "system_note", task_id=tid, topic="conflict", text=(
                "A session said it had resolved this merge conflict, but these files still hold conflict markers: "
                + ", ".join(left) + ". Nothing was committed. Rule on this note: either way another session "
                "resolves the conflict and reads your `reason` (say how the two sides should be put together); or "
                "void this part and plan its work again (amend_plan); or ask the person with escalate."))
            self.say(f"  {tid}: conflict markers are left in {', '.join(left)}; nothing committed, and the planner rules")
            return "continue"
        sha, ignored = gitops.commit_merge(
            tree, gitops.hygiene(tree),
            f"{tid} round {task['round']}: merge {theirs} into {mine}, conflicts resolved: {task['pending_summary']}",
            task["pending_submission"])
        made = self.store.act(*SYS, "record_change", task_id=tid, sha=sha, author=self.store.config(
            "harness.implementer", adapters.DEFAULTS["implementer"]).split(":")[0], ignored=ignored,
            changed=gitops.changed_in(tree, sha))
        where = {"in_review": "and sent it to review", "noted": "; the planner rules on its notes before it goes on"}.get(
            made["status"], "(developed again; it is merged next)")
        self.say(f"  committed the resolved merge {sha[:10]} {where}" + self._left_out(ignored, made["unplanned"]))
        return "continue"

    def goal(self, rid: str, tid: str | None, purpose: str):
        """What a session is for, as a check on the store. A reply is not the end of a session; this is.
        A question to a person counts everywhere: after that the session has nothing left to do. Only a question
        on this session's own task, or on the requirement itself, counts: a sibling task asking must not
        end this one (design 7.6). Opens its own connection, in the thread that calls this."""
        store = Store(self.paths.db)  # its own connection: adapters poll it while the harness writes

        def reached() -> bool:
            if store._one("SELECT 1 FROM decisions WHERE requirement_id = ? AND status = 'open' AND kind IS NULL "
                          "AND (task_id IS NULL OR task_id = ?)", rid, tid):
                return True
            req = store.requirement(rid)
            if req["status"] in TERMINAL_REQUIREMENT or (tid and store.task(tid)["status"] in ("aborted", "void")):
                return True  # finished meanwhile (e.g. a person aborted it): nothing left for the session
            if purpose == "converse":  # it replied: it asked (the person is next), or the direction is settled
                return req["status"] != "draft" or bool(req["settled"])
            if purpose == "plan":  # planned (or asked), or handed over to the researcher (design 5.11)
                research = store.research(rid)
                if req["status"] != "draft" or bool(research and research["status"] == "researching"):
                    return True
                # Or it gave a new reading in this session (the person spoke meanwhile): that reading is scanned
                # before any plan (design 5.14), so the session has nothing left to do.
                scan = store.scan(rid)
                return bool(req["settled"]) and (scan is None or scan["status"] not in SCAN_OVER)
            if purpose == "scan":  # handed in. Not when the person speaks meanwhile: the scan goes on (design 5.14)
                return not store._one("SELECT 1 FROM scans WHERE requirement_id = ? AND status = 'scanning'", rid)
            if purpose == "research":
                research = store.research(rid)
                return research is None or research["status"] != "researching"
            if purpose == "report":
                return req["status"] in ("delivered", AWAITING)
            if purpose in ("align", "settle"):  # its step of the plan check is over (design 5.10)
                row = store.alignment(rid)
                return row is None or row["status"] != ("aligning" if purpose == "align" else "settling")
            if purpose == "intake":  # the send-back is taken in, or the person is asked about it
                fb = store.open_feedback(rid)
                return fb is None or fb["status"] != "open" or store.task(tid)["status"] != "merged"
            task = store.task(tid)
            if purpose == "ruling":  # every note ruled (the task went on), or the person asked (above)
                return task["status"] != "noted"
            # A note that waits for the planner's ruling ends any other session on the task once its turn is
            # over (design 5.12): the planner is next, whether or not the session submitted or gave a verdict.
            # Except while a defect is still open beside one the implementer left a note about: that one is
            # still the implementer's to fix, or to leave a note about (as with disputes before v0.12).
            waiting = store.blocking_notes(tid)
            if waiting and (any(not n["defect_id"] for n in waiting) or purpose != "implement"
                            or not any(d["status"] == "open" for d in store.defects(tid))):
                return True
            if purpose == "resolve":
                return bool(task["pending_submission"]) or task["status"] != "rework" or not task["conflict"]
            if purpose == "implement":
                return bool(task["pending_submission"]) or task["status"] not in ("in_progress", "rework")
            if purpose == "review":
                return task["status"] != "in_review"
            return False
        return reached

    def progress(self, rid: str, cwd: str, writable: bool, tid: str | None = None):
        """What counts as the work moving, for the probe that tells a busy session from a spinning one:
        the store's view of the task (or, with none, the requirement), and, for a session that may write,
        the code in its worktree. Its own connection, as for the goal."""
        store = Store(self.paths.db)

        def marker() -> str:
            return store.fingerprint(rid, tid) + ("|" + gitops.tree_state(cwd) if writable else "")
        return marker

    def session(self, rid: str, tid: str | None, role: str, purpose: str, cwd: str, writable: bool = False) -> Run:
        """One session from start to end, here and now (for callers outside the loop, such as replays)."""
        live = self.start(rid, tid, role, purpose, cwd, writable, track=False)
        try:
            while not live.done():
                live.thread.join(timeout=0.2)
        except BaseException:
            live.cancel.set()
            signals = 0
            while not live.done() and signals < 3:
                try:
                    live.thread.join(timeout=0.2)
                except BaseException:
                    signals += 1
            if live.done():
                self.finish(live, interrupted=True)
            raise
        self.finish(live)
        return live.run

    def start(self, rid: str, tid: str | None, role: str, purpose: str, cwd: str, writable: bool = False,
              track: bool = True) -> Live:
        """Begin a session in the store (here, in the main thread) and run its harness in a thread of its own."""
        spec, agent, model, key = self.check_pause(role)
        try:
            begun = self.store.act(*SYS, "begin_session", requirement_id=rid, task_id=tid, agent=agent, role=role,
                                   purpose=purpose, harness=key)
        except RuleError as refusal:  # finished meanwhile: its tokens went with it, so no new one is issued
            self.say(f"  {rid}: not starting the {purpose} session: {refusal}")
            raise Gone() from None
        reap(begun["revoked"])
        token = begun["token"]
        live = Live(rid, tid, role, purpose, token, spec, agent)
        mcp_env = {"FREEHANDS_DB": self.paths.db, "FREEHANDS_TOKEN": token}
        if os.environ.get("FREEHANDS_TEST_KILL"):
            mcp_env["FREEHANDS_TEST_KILL"] = os.environ["FREEHANDS_TEST_KILL"]
            mcp_env["FREEHANDS_TEST_KILL_PGID"] = os.environ.get("FREEHANDS_TEST_KILL_PGID") or str(os.getpgrp())
        confine = reviewer_launch(self.paths, spec, role, writable, token)
        if purpose == "research":  # dsh's sandbox too, beside the plugins its adapter switches off
            confine = {"env": {**os.environ, "DSH_PERMISSION_MODE": "read-only"}}
        tmp = confine.get("tmp_dir")
        if tmp:
            os.makedirs(tmp, exist_ok=True)
        os.makedirs(self.paths.raw, exist_ok=True)
        raw = os.path.join(self.paths.raw, f"{time.strftime('%Y%m%d-%H%M%S')}-{rid}-{purpose}-{agent}-{token[:8]}.jsonl")
        resume = self.resume_of(rid, purpose, spec, key)
        settings = dict(timeout=float(self.store.config("timeout", str(DEFAULT_TIMEOUT_S))),
                        stall=float(self.store.config("stall", str(DEFAULT_STALL_S))),
                        churn=float(self.store.config("churn", str(DEFAULT_CHURN_S))),
                        max_nudges=int(self.store.config("nudges", "2")), model=model,
                        effort=self.store.config(f"effort.{role}"))
        if purpose == "research":
            settings["timeout"] = float(self.store.config("research.timeout", str(RESEARCH_TIMEOUT_S)))
        if purpose == "scan":
            settings["timeout"] = float(self.store.config("scan.timeout", str(SCAN_TIMEOUT_S)))

        def body() -> None:
            """The session's thread. Everything that reads or writes the store here does it on this
            thread's own connections; a failure the adapter did not catch is a failed session."""
            own = Store(self.paths.db)

            def on_spawn(pid: int) -> None:
                own.act(*SYS, "set_session_process", requirement_id=rid, token=token, pgid=pid,
                        proc_start=proc_start(pid))

            launch = None
            try:
                launch = Launch(cwd=cwd, prompt=prompts.BY_PURPOSE[purpose], mcp_env=mcp_env, role=role,
                                purpose=purpose, writable=writable, raw_path=raw, on_spawn=on_spawn,
                                progress=self.progress(rid, cwd, writable, tid), goal=self.goal(rid, tid, purpose),
                                nudge=prompts.CONTINUE, cancel=live.cancel, resume_session=resume and resume[0],
                                resume_prompt=resume[1] if resume else "", **settings, **confine)
                run = adapters.run(spec, launch)
            except Exception as exc:  # the harness would not even start: a failed session, not a crash
                run = Run(agent, False, error=f"{type(exc).__name__}: {exc}")
            for error in (launch.goal_errors if launch else []):
                run.note(error)
            if live.cancel.is_set():
                run.ok = False
                if "interrupted" not in run.error:
                    run.note("interrupted")
            live.run = run
            if purpose == "research":
                gitops.remove_dir(cwd)  # the researcher's empty directory (step_research)
            if tmp:
                gitops.remove_dir(tmp)  # the harness and everything it started are gone by now
            own.close()

        live.thread = threading.Thread(target=body, name=f"session-{rid}-{purpose}", daemon=True)
        if track:  # tracked before it runs: an interrupt right after still finds it
            self.live[(rid, "planner" if role == "planner" else (tid or "planner"))] = live
        live.thread.start()
        return live

    def resume_of(self, rid: str, purpose: str, spec: str, key: str) -> tuple[str, str] | None:
        """The harness session a planner's session before the plan goes on from, and what it is told there
        (design 5.13, decision 1). The first round is a new session; a later one loads the session of the round
        before, so the planner remembers what it read and said. Only when that one ended well and did what it
        was for, on the same harness and model, and the harness can load a session at all; in every other case,
        and whenever the load itself fails (the adapter then starts anew), a new session reads the stored
        conversation. The store is the truth either way. A session that already heard this purpose's
        instructions gets the short ones. `config resume off` turns loading off."""
        if purpose not in prompts.AGAIN or spec.split(":")[0] not in adapters.RESUMABLE or \
                (self.store.config("resume", "on") or "on").strip().lower() in ("off", "false", "no", "0"):
            return None
        last = self.store._one("SELECT * FROM sessions WHERE requirement_id = ? AND role = 'planner' AND purpose IN "
                               f"({','.join('?' * len(prompts.AGAIN))}) AND ended IS NOT NULL ORDER BY n DESC LIMIT 1",
                               rid, *prompts.AGAIN)
        if last is None or not last["ok"] or not last["progressed"] or not last["harness_session"] \
                or last["harness"] != key:
            return None  # one that failed, or did nothing, is not a session worth going on from
        heard = self.store._one("SELECT 1 FROM sessions WHERE requirement_id = ? AND harness_session = ? AND "
                                "purpose = ? AND ended IS NOT NULL", rid, last["harness_session"], purpose)
        return last["harness_session"], prompts.AGAIN[purpose] if heard else prompts.BY_PURPOSE[purpose]

    def finish(self, live: Live, interrupted: bool = False) -> None:
        """End a session in the store, here in the main thread, once its thread is over."""
        run = live.run or Run(live.agent, False, error="the session's thread ended without a report")
        if interrupted and "interrupted" not in run.error:
            run.ok = False
            run.note("interrupted")
        ended = self.store.act(*SYS, "end_session", requirement_id=live.rid, token=live.token, ok=run.ok,
                               harness_session=run.session, seconds=run.seconds, tokens_in=run.tokens_in,
                               tokens_cached=run.tokens_cached, tokens_out=run.tokens_out, final_text=run.text,
                               error=run.error, limited=run.limited or "", resets_at=run.resets_at,
                               limit_text=run.limit_text, resumed=run.resumed)
        if live.tid:
            self.finished.add(live.tid)
        self.runs.append((live.purpose, run))
        self.say(f"  [{live.rid} {live.purpose}] {run.harness}{' (went on from its earlier session)' if run.resumed else ''}"
                 f": {'ok' if run.ok else 'FAILED'} in {run.seconds:.0f}s, "
                 f"{run.tokens_in:,} in ({run.tokens_cached:,} cached) / {run.tokens_out:,} out tokens, "
                 f"onto calls: {', '.join(run.onto_calls()) or 'none'}"
                 + ("" if ended["progressed"] or run.limited else f" — no progress ({ended['stalls']} in a row)")
                 + (self._limit_line(ended["paused"]) if run.limited else "")
                 + (f"\n      error: {run.error}" if run.error else ""))
        if live.purpose == "report" and self.store.requirement(live.rid)["status"] in ("delivered", AWAITING):
            self.say("\n=== delivery report ===\n" + self.store.requirement(live.rid)["report"])

    @staticmethod
    def _limit_line(paused: dict) -> str:
        if paused["until"] is None:
            return f" — hit its account's limit; {paused['harness']} waits for a person ({paused['decision_id'] or 'asked later'})"
        return f" — hit its account's usage limit; {paused['harness']} paused until {clock(paused['until'])}"

    # --- what a person sees when it is their turn --------------------------------------------

    def show_decision(self, d: dict) -> None:
        where = d["task_id"] or d["requirement_id"]
        self.say(f"  WAITING FOR A PERSON — {d['id']} on {where}, raised by {d['raised_by']}:\n    {d['question']}")
        if d.get("detail"):
            self.say("    detail:\n      " + d["detail"].replace("\n", "\n      ")[:2000])
        last = (self.store.sessions(d["requirement_id"]) or [None])[-1]
        if d["raised_by"] == "system" and last and (last["final_text"] or last["error"]):
            self.say(f"    (the last session, #{last['n']}, ended with: {(last['final_text'] or last['error'])[:400]})")
        for i, option in enumerate(d["options"]):
            self.say(f"      [{i}] {option}")
        self.say(f"  answer with: freehands answer {d['id']} <choice> [--note TEXT] [--check TEXT]")
        if d.get("role") == "planner":
            self.say("  (the choices are words for the planner: it reads your answer and carries it out)")

    def show_talk(self, rid: str) -> None:
        asked = [t for t in self.store.turns(rid) if t["who"] == "planner"]
        self.say(f"  WAITING FOR A PERSON — the planner asks about {rid}:")
        for line in (asked[-1]["text"] if asked else "").splitlines():
            self.say("    " + line)
        self.say(f"  answer in your own words: freehands say {rid} TEXT")
        self.say(f"  or have it plan with what it has: freehands start {rid}")

    def show_plan(self, rid: str) -> None:
        self.say(f"  WAITING FOR A PERSON — the plan for {rid} needs approval:")
        for line in plan_lines(self.store, rid):
            self.say("    " + line)
        self.say(f"  approve with: freehands approve {rid}")
        self.say(f"  or say what should change, and the planner plans again: freehands say {rid} TEXT")


def plan_lines(store: Store, rid: str) -> list[str]:
    lines = []
    tasks = [t for t in store._active_tasks(rid) if t["kind"] != "integration"]
    if not tasks:
        return ["(no task yet)"]
    scan = store.scan(rid)
    if scan and scan["status"] == "failed":  # design 5.14: said to the person where they read the plan
        lines += ["NOTE: this plan was made without the reviewer's scan of the existing code: the scan did not come "
                  "back with a report. It rests on the conversation alone.", ""]
    summary = store.requirement(rid).get("summary")
    if summary:
        lines.extend(summary.splitlines())
        lines.append("")
    for task in tasks:
        deps = json.loads(task["depends_on"] or "[]")
        files = json.loads(task["files"])  # a hint: what the plan expects the part to change
        lines.append(f"{task['id']}: {task['title']}" + (f"  [files: {', '.join(files)}]" if files else "")
                     + (f"  [after: {', '.join(deps)}]" if deps else "")
                     + ("  [reviewed before the parts after it start]" if task["review_first"] else ""))
        lines.extend("  " + l for l in task["spec"].splitlines())
        for c in store.checks(task["id"]):
            lines.append(f"  {c['id']} ({c['source']}): {c['text']}"
                         + (f"  [the person's words: \"{c['quote']}\"]" if c["quote"] else ""))
    return lines


def report(store: Store, rid: str | None = None) -> list[str]:
    """A summary of what happened, from the store alone."""
    lines = []
    for req in store.requirements():
        if rid and req["id"] != rid:
            continue
        lines.append(f"{req['id']} `{req['status']}`: {req['text'][:120]}")
        for t in store._all("SELECT * FROM tasks WHERE requirement_id = ? ORDER BY id", req["id"]):
            defects = store.defects(t["id"])
            lines.append(f"  {t['id']} `{t['status']}` round {t['round']}/{t['round_limit']}: {t['title']}"
                         + (f" | defects: {', '.join(f'{d['id']}={d['status']}' for d in defects)}" if defects else ""))
        sessions = store.sessions(req["id"])
        if sessions:
            tin = sum(s["tokens_in"] or 0 for s in sessions)
            tcached = sum(s["tokens_cached"] or 0 for s in sessions)
            tout = sum(s["tokens_out"] or 0 for s in sessions)
            lines.append(f"  sessions: {len(sessions)} | tokens in {tin:,} ({tcached:,} cached) / out {tout:,} | "
                         f"questions to a person: {len(store.decisions(req['id']))}")
        turns = store.turns(req["id"])
        if turns:  # design 5.13: the conversation before the plan
            lines.append(f"  conversation: the person spoke {sum(t['who'] == 'person' and t['kind'] == 'say' for t in turns)} "
                         f"time(s), the planner asked {sum(t['who'] == 'planner' for t in turns)} time(s)"
                         + (", the person said start" if any(t["kind"] == "start" for t in turns) else "")
                         + f" | planner sessions that went on from an earlier one: {sum(bool(x['resumed']) for x in sessions)}")
        scans = store.scans(req["id"])
        if scans:  # design 5.14: the scans of the code before the plan, and what they cost
            made_for = {x["n"]: x["reading"] for x in scans}
            kept = sum(1 for r in store.readings(req["id"]) if r["scan"] and made_for.get(r["scan"]) != r["n"])
            ran = [x for x in sessions if x["purpose"] == "scan"]
            lines.append(f"  scans of the code before the plan: {len(scans)} (" + ", ".join(
                f"{sum(x['status'] == k for x in scans)} {k}" for k in ("done", "skipped", "failed", "cancelled", "scanning")
                if any(x["status"] == k for x in scans)) + f"), kept for a later reading {kept} time(s) | scan sessions: "
                f"{len(ran)}, {sum(x['seconds'] or 0 for x in ran):.0f}s, {sum(x['tokens_in'] or 0 for x in ran):,} tokens in")
        notes = [m for m in store.memos(req["id"]) if m["kind"] != "info"]
        if notes:  # design 5.12: what stopped for the planner, and how it ruled
            ruled = {v: sum(1 for m in notes if m["verdict"] == v) for v in ("let_through", "refuse")}
            lines.append(f"  notes for the planner: {len(notes)} ({sum(m['author'] == 'system' for m in notes)} from the "
                         f"system) | let through {ruled['let_through']}, refused {ruled['refuse']} | changes to the "
                         f"plan: {len(store.plan_changes(req['id']))}")
    filed = [json.loads(e["detail"]) for e in store.events() if e["action"] == "report_defect" and e["ok"]]
    filed = [d for d in filed if not rid or d.get("requirement") == rid]
    if filed:  # design 5.4: what this share does decides whether the "known limits" gate comes back
        hits = sum(1 for d in filed if (d.get("stats") or {}).get("extreme"))
        lines.append(f"defects relying on extreme input: {hits}/{len(filed)}")
    refused = [e for e in store.events() if not e["ok"]]
    lines.append(f"refused actions: {len(refused)}")
    for e in refused[-10:]:
        lines.append(f"  #{e['n']} {e['actor']}/{e['role']} {e['action']}: {json.loads(e['detail']).get('refused', '')[:160]}")
    return lines


__all__ = ["BUSY", "Paths", "QUOTA", "Scheduler", "open_home", "plan_lines", "report", "RuleError", "WAITING"]
