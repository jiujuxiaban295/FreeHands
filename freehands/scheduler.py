"""The scheduler: read the state, do what it calls for, repeat.

It never passes one agent's words to another. It keeps nothing in memory that matters: which
step comes next is read from the store every time, so the process may die at any moment and a
new one carries on. It stops when every requirement is finished or waits for a person.

Concurrent (design 7.6). Each round goes over every requirement, oldest first: the system's own
steps (start work, commit, merge) are done at once, in this, the main thread; a step that needs an
agent starts a session in a thread of its own, up to `config parallel` (default 3) at a time, and
at most one per requirement. Then the loop waits for any session to end, or a few seconds, and goes
round again. Only the main thread writes git and begins or ends sessions in the store; a session's
thread runs the harness and reads the store on its own connection (SQLite connections stay in their
thread). Ctrl-C and SIGTERM reach the main thread only: it sets every session's cancel flag, waits
for each to stop its harness, ends them in the store as interrupted, then exits.

    exit code 0   every requirement is delivered or aborted
    exit code 3   something waits for a person (a plan to approve, or a question to answer)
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
import threading
import time

from . import adapters, gitops, prompts
from .adapters.base import DEFAULT_CHURN_S, DEFAULT_STALL_S, DEFAULT_TIMEOUT_S, Launch, Run, kill_group
from .store import TERMINAL_REQUIREMENT, RuleError, Store, owns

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
    """Do two lists of owned paths claim a common file? Folded for case (a default macOS disk does not tell
    Config.py from config.py), and a path overlaps everything under it (design 5.2)."""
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
        self.live: dict[str, Live] = {}  # requirement -> its running session
        self.finished: set[str] = set()  # tasks whose session ended in this process (a commit is not a recovery)
        self.shown: set[tuple] = set()  # what was already told to the person, so a wait is said once
        self.cap = max(1, int(store.config("parallel", str(PARALLEL)) or PARALLEL))
        self.stop = threading.Event()  # set from another thread: stop every session and return
        self._line: str | None = None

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
                if rid in self.live:
                    outcomes[rid] = "running"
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
            waiting = "wait" in outcomes.values() or ("held" in outcomes.values() and "quota" not in outcomes.values())
            if "quota" not in outcomes.values():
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
        for rid, live in list(self.live.items()):
            if live.done():
                self._end(rid, live)

    def _end(self, rid: str, live: Live, interrupted: bool = False) -> None:
        """End a session in the store, and only then stop tracking it: an interrupt in between leaves it
        tracked, to be ended on the next try. One the store cannot end (it failed, not an interrupt) is
        dropped with a word; the next scheduler revokes its token."""
        try:
            self.finish(live, interrupted)
        except Exception as failure:
            self.say(f"  could not end the session of {rid} in the store: {type(failure).__name__}: {failure}")
        del self.live[rid]

    def stop_all(self) -> None:
        """Cancel every running session and end each once its harness is gone. Called on the way out.
        Sessions already over end as they are. Another Ctrl-C or SIGTERM meanwhile does not cut it short,
        since each adapter stops within a poll; the third gives up, and the next scheduler reaps the rest."""
        for rid, live in list(self.live.items()):
            if live.done():
                self._end(rid, live)
        for live in self.live.values():
            live.cancel.set()
        signals = 0
        while self.live and signals < 3:
            try:
                for rid, live in list(self.live.items()):
                    live.thread.join(timeout=0.2)
                    if live.done():
                        self._end(rid, live, interrupted=True)
            except BaseException:  # the first interrupt is the one run() raises again
                signals += 1

    def step(self, rid: str, n: int = 0) -> str:
        """Do the one thing the state of `rid` calls for. Returns continue | wait | done | fail.

        A git failure in FreeHands' own worktrees, or in merging, becomes a question for a person
        rather than a crash that would repeat on every run."""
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
            p = paused.pause
            if p["until"] is not None:
                self.show_once(("pause", rid, p["harness"], p["until"]), lambda: self.say(
                    f"  the {paused.role}'s harness {p['harness']} is paused by its account's usage limit until "
                    f"{clock(p['until'])}; other work goes on"))
                self._line = None
                return "quota"
            # It will not come back by itself: a person handles it, through its question.
            for d in self.store.open_account_decisions():
                if d["harness"] == p["harness"]:
                    self.show_once(("decision", d["id"]), lambda d=d: self.show_decision(d))
            self._line = None
            return "wait"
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
            if self.store.open_decision(rid):
                return "wait"
            task = self.store.current_task(rid)
            tid = task["id"] if task and task["status"] not in ("merged", "aborted", "void") else None
            self.store.act(*SYS, "escalate", requirement_id=rid, task_id=tid,
                           question="提交或合并代码时 git 出了问题，需要你看一下仓库。处理好之后选第一项重试。",
                           options=["我已经处理好了，重试"], detail=f"{summary}\n{detail}".strip())
            self._line = None
            return "continue"

    def _step(self, rid: str, n: int) -> str:
        req = self.store.requirement(rid)
        task = self.store.current_task(rid)
        where = f"{rid} `{req['status']}`" + (f", {task['id']} `{task['status']}`" if task else "")
        self._line = f"step {n}: {where}"  # said only if this step does or says something (not a quiet wait)

        if req["status"] in TERMINAL_REQUIREMENT:
            if ("done", rid) in self.shown:
                return "done"
            self.shown.add(("done", rid))
            self.say_line()
            for t in self.store._all("SELECT id FROM tasks WHERE requirement_id = ? AND status = 'aborted'", rid):
                try:  # best effort: nothing waits on it, and nobody can be asked about a finished requirement
                    gitops.remove_task_tree(self.paths.repo, self.paths.impl(t["id"]))  # the branch is kept
                except (gitops.GitError, OSError) as failure:
                    self.say(f"  could not remove the worktree of {t['id']}: {failure}")
            try:
                gitops.remove_task_tree(self.paths.repo, self.paths.review_for(rid))
            except (gitops.GitError, OSError) as failure:
                self.say(f"  could not remove the review worktree of {rid}: {failure}")
            return "done"
        decision = self.store.open_decision(rid)
        if decision:
            self.show_once(("decision", decision["id"]), lambda: self.show_decision(decision))
            return "wait"
        if req["status"] == "awaiting_approval":
            self.show_once(("plan", rid, task and task["id"]), lambda: self.show_plan(rid))
            return "wait"
        review = self.paths.review_for(rid)
        if req["status"] == "draft":
            self.room("planner")
            self.review_at_main(rid)
            self.start(rid, None, "planner", "plan", review)
            return "started"
        # approved: work on its task
        status, tid = task["status"], task["id"]
        if status == "todo":
            blocker = self.held_by(task)
            if blocker:
                self.show_once(("held", tid, blocker["id"]), lambda: self.say(
                    f"  {tid} waits for {blocker['id']} of {blocker['requirement_id']} to be merged: they own the same "
                    "files, and starting now would end in a conflict when the second one merges"))
                return "held"
        if status in ("todo", "in_progress", "rework"):
            impl = self.task_tree(tid)
        if status == "todo":
            self.store.act(*SYS, "start_work", task_id=tid)
        elif status in ("in_progress", "rework") and task["pending_submission"]:
            # The submission still stands (an agent that asked a person since voided it): commit it. Right
            # after its session ended here, or left over from a scheduler that died before it could.
            self.commit(task, recovered=tid not in self.finished)
        elif status == "rework" and (task["ruling"] or self.store.has_disputes(tid)):
            self.room("planner")
            self.review_at_change(rid, tid)
            self.start(rid, tid, "planner", "ruling", review)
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

    # --- pieces -------------------------------------------------------------------------------

    def branch(self, tid: str) -> str:
        return gitops.branch_name(self.store.config("home_id"), tid)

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
        if req["status"] == "awaiting_approval" or self.store.open_decision(rid):
            return "wait"
        return None

    def held_by(self, task: dict) -> dict | None:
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

    def commit(self, task: dict, recovered: bool = False) -> None:
        """Commit a submitted change and send it to review. Safe to repeat after a crash."""
        files = json.loads(task["files"])
        impl = self.task_tree(task["id"])
        latest = self.store.latest_change(task["id"])
        base = latest["sha"] if latest else gitops.git(impl, "merge-base", self.main, "HEAD")
        sha, ignored = gitops.commit_submission(
            impl, lambda p: owns(files, p),
            f"{task['id']} round {task['round']}: {task['pending_summary']}", task["pending_submission"], base)
        self.store.act(*SYS, "record_change", task_id=task["id"], sha=sha, author=self.store.config(
            "harness.implementer", adapters.DEFAULTS["implementer"]).split(":")[0], ignored=ignored)
        note = " (recovered: submitted before a crash, committed now)" if recovered else ""
        self.say(f"  committed {sha[:10]} and sent to review{note}"
                 + (f"; not committed, outside the task: {ignored}" if ignored else ""))

    def goal(self, rid: str, tid: str | None, purpose: str):
        """What a session is for, as a check on the store. A reply is not the end of a session; this is.
        Asking a person counts everywhere: after that the session has nothing left to do. Only a question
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
            if purpose == "plan":
                return req["status"] != "draft"
            if purpose == "report":
                return req["status"] == "delivered"
            task = store.task(tid)
            if purpose == "implement":
                if task["pending_submission"] or task["status"] not in ("in_progress", "rework"):
                    return True
                # Disputed, with nothing else left open: the planner rules next; the session is done.
                defects = store.defects(tid)
                return any(d["status"] == "disputed" for d in defects) and \
                    not any(d["status"] == "open" for d in defects)
            if purpose == "review":
                return task["status"] != "in_review"
            if purpose == "ruling":
                return not task["ruling"] and not store.has_disputes(tid)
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
        tmp = confine.get("tmp_dir")
        if tmp:
            os.makedirs(tmp, exist_ok=True)
        os.makedirs(self.paths.raw, exist_ok=True)
        raw = os.path.join(self.paths.raw, f"{time.strftime('%Y%m%d-%H%M%S')}-{rid}-{purpose}-{agent}-{token[:8]}.jsonl")
        settings = dict(timeout=float(self.store.config("timeout", str(DEFAULT_TIMEOUT_S))),
                        stall=float(self.store.config("stall", str(DEFAULT_STALL_S))),
                        churn=float(self.store.config("churn", str(DEFAULT_CHURN_S))),
                        max_nudges=int(self.store.config("nudges", "2")), model=model,
                        effort=self.store.config(f"effort.{role}"))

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
                                nudge=prompts.CONTINUE, cancel=live.cancel, **settings, **confine)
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
            if tmp:
                gitops.remove_dir(tmp)  # the harness and everything it started are gone by now
            own.close()

        live.thread = threading.Thread(target=body, name=f"session-{rid}-{purpose}", daemon=True)
        if track:
            self.live[rid] = live  # tracked before it runs: an interrupt right after still finds it
        live.thread.start()
        return live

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
                               limit_text=run.limit_text)
        if live.tid:
            self.finished.add(live.tid)
        self.runs.append((live.purpose, run))
        self.say(f"  [{live.rid} {live.purpose}] {run.harness}: {'ok' if run.ok else 'FAILED'} in {run.seconds:.0f}s, "
                 f"{run.tokens_in:,} in ({run.tokens_cached:,} cached) / {run.tokens_out:,} out tokens, "
                 f"onto calls: {', '.join(run.onto_calls()) or 'none'}"
                 + ("" if ended["progressed"] or run.limited else f" — no progress ({ended['stalls']} in a row)")
                 + (self._limit_line(ended["paused"]) if run.limited else "")
                 + (f"\n      error: {run.error}" if run.error else ""))
        if live.purpose == "report" and self.store.requirement(live.rid)["status"] == "delivered":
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

    def show_plan(self, rid: str) -> None:
        self.say(f"  WAITING FOR A PERSON — the plan for {rid} needs approval:")
        for line in plan_lines(self.store, rid):
            self.say("    " + line)
        self.say(f"  approve with: freehands approve {rid} [--add TEXT] [--drop CHECK] [--edit CHECK TEXT]")
        self.say(f"  or send back: freehands replan {rid} --note WHY")


def plan_lines(store: Store, rid: str) -> list[str]:
    lines = []
    task = store.current_task(rid)
    if not task:
        return ["(no task yet)"]
    lines.append(f"{task['id']}: {task['title']}  [files: {', '.join(json.loads(task['files']))}]")
    lines.extend("  " + l for l in task["spec"].splitlines())
    for c in store.checks(task["id"]):
        lines.append(f"  {c['id']} ({c['source']}): {c['text']}")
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
