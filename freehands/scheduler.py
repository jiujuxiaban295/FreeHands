"""The scheduler: read the state, do the one thing it calls for, repeat.

It never passes one agent's words to another. It keeps nothing in memory that matters: which
step comes next is read from the store every time, so the process may die at any moment and a
new one carries on. It stops when every requirement is finished or waits for a person.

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
import time

from . import adapters, gitops, prompts
from .adapters.base import DEFAULT_CHURN_S, DEFAULT_STALL_S, DEFAULT_TIMEOUT_S, Launch, Run, kill_group
from .store import TERMINAL_REQUIREMENT, RuleError, Store, owns

SYS = ("scheduler", "system")
WAITING = 3
BUSY = 4
QUOTA = 5
MAX_STEPS = 60  # a fuse for one process, not a rule: rules live in the store


class Paths:
    def __init__(self, home: str, repo: str | None = None):
        self.home = os.path.abspath(home)
        self.db = os.path.join(self.home, "freehands.db")
        self.lock = os.path.join(self.home, "scheduler.lock")
        self.raw = os.path.join(self.home, "raw")
        self.review = os.path.join(self.home, "worktrees", "review")
        self.tmp_root = os.path.join(self.home, "tmp")
        self.repo = repo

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


class Scheduler:
    def __init__(self, store: Store, paths: Paths, out=None):
        self.store, self.paths = store, paths
        self.main = store.config("main", "main")
        self.out = out or sys.stdout
        self.runs: list[tuple[str, Run]] = []
        self.steps: dict[str, int] = {}  # steps taken per requirement in this process (the fuse counts them)
        self.sleep = time.sleep

    def say(self, line: str) -> None:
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
            gitops.remove_dir(self.paths.tmp_root)
            if only and not any(r["id"] == only for r in self.store.requirements()):
                self.say(f"no requirement {only}")
                return 1
            while True:
                outcomes = []
                for req in self.store.requirements():
                    if only and req["id"] != only:
                        continue
                    outcome = self.drive(req["id"], max_steps)
                    if outcome == "fail":
                        return 1
                    outcomes.append(outcome)
                waiting = "wait" in outcomes
                if "quota" not in outcomes:
                    return WAITING if waiting else 0
                resume = self.store.next_resume()
                if resume is None:
                    continue  # the pause ended meanwhile: go on (the step fuse still counts every step)
                for p in self.store.pauses():
                    if p["until"]:
                        self.say(f"  {p['harness']} is paused by its account's usage limit until {clock(p['until'])}")
                if not wait:
                    return WAITING if waiting else QUOTA
                self.say(f"  sleeping until {clock(resume)}, then carrying on (no tokens spent meanwhile)")
                while time.time() < resume:
                    self.sleep(min(30.0, max(0.05, resume - time.time())))
        finally:
            os.close(lock)

    def drive(self, rid: str, max_steps: int) -> str:
        while self.steps.get(rid, 0) < max_steps:
            self.steps[rid] = n = self.steps.get(rid, 0) + 1
            outcome = self.step(rid, n)
            if gitops.CRITICAL["deferred"] is not None:  # a signal came while git held the user's checkout
                raise SystemExit(gitops.CRITICAL["deferred"])
            if outcome != "continue":
                return outcome
        self.say(f"  step fuse ({max_steps}) blew on {rid}; run again to go on")
        return "fail"

    def step(self, rid: str, n: int = 0) -> str:
        """Do the one thing the state of `rid` calls for. Returns continue | wait | done | fail.

        A git failure in FreeHands' own worktrees, or in merging, becomes a question for a person
        rather than a crash that would repeat on every run."""
        try:
            return self._step(rid, n)
        except Paused as paused:
            p = paused.pause
            if p["until"] is not None:
                self.say(f"  the {paused.role}'s harness {p['harness']} is paused by its account's usage limit until "
                         f"{clock(p['until'])}; other work goes on")
                return "quota"
            # It will not come back by itself: a person handles it, through its question.
            for d in self.store.open_account_decisions():
                if d["harness"] == p["harness"]:
                    self.show_decision(d)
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
            return "continue"

    def _step(self, rid: str, n: int) -> str:
        req = self.store.requirement(rid)
        task = self.store.current_task(rid)
        where = f"{rid} `{req['status']}`" + (f", {task['id']} `{task['status']}`" if task else "")
        self.say(f"step {n}: {where}")
        # Whatever ran before this step is over: make sure nothing from it still writes.
        killed = reap(self.store.act(*SYS, "revoke_sessions", requirement_id=rid)["revoked"])
        if killed:
            self.say(f"  killed leftover harness process groups: {killed}")

        if req["status"] in TERMINAL_REQUIREMENT:
            for t in self.store._all("SELECT id FROM tasks WHERE requirement_id = ? AND status = 'aborted'", rid):
                try:  # best effort: nothing waits on it, and nobody can be asked about a finished requirement
                    gitops.remove_task_tree(self.paths.repo, self.paths.impl(t["id"]))  # the branch is kept
                except (gitops.GitError, OSError) as failure:
                    self.say(f"  could not remove the worktree of {t['id']}: {failure}")
            return "done"
        decision = self.store.open_decision(rid)
        if decision:
            self.show_decision(decision)
            return "wait"
        if req["status"] == "draft":
            self.review_at_main()
            self.session(rid, None, "planner", "plan", self.paths.review)
            return "continue"
        if req["status"] == "awaiting_approval":
            self.show_plan(rid)
            return "wait"
        # approved: work on its task
        status, tid = task["status"], task["id"]
        if status in ("todo", "in_progress", "rework"):
            impl = self.task_tree(tid)
        if status == "todo":
            self.store.act(*SYS, "start_work", task_id=tid)
        elif status in ("in_progress", "rework") and task["pending_submission"]:
            self.commit(task, recovered=True)
        elif status == "rework" and (task["ruling"] or self.store.has_disputes(tid)):
            self.review_at_change(tid)
            self.session(rid, tid, "planner", "ruling", self.paths.review)
        elif status in ("in_progress", "rework"):
            self.session(rid, tid, "implementer", "implement", impl, writable=True)
            after = self.store.task(tid)
            # Commit only if the submission still stands: the agent may have asked a person since.
            if after["pending_submission"] and after["status"] in ("in_progress", "rework"):
                self.commit(after)
        elif status == "in_review":
            self.review_at_change(tid)
            self.session(rid, tid, "reviewer", "review", self.paths.review)
        elif status == "accepted":
            sha = gitops.ensure_merged(self.paths.repo, self.branch(tid), self.main)
            self.store.act(*SYS, "merge", task_id=tid)
            self.say(f"  merged {self.branch(tid)} into {self.main} at {sha[:10]}")
        elif status == "merged":
            gitops.remove_task_tree(self.paths.repo, self.paths.impl(tid))
            self.review_at_main()
            self.session(rid, tid, "planner", "report", self.paths.review)
            if self.store.requirement(rid)["status"] == "delivered":
                self.say("\n=== delivery report ===\n" + self.store.requirement(rid)["report"])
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

    def _review_tree(self) -> None:
        gitops.clear_stale_lock(self.paths.review)
        gitops.ensure_review_tree(self.paths.repo, self.paths.review, self.main)

    def review_at_main(self) -> None:
        self._review_tree()
        gitops.checkout_review(self.paths.review, gitops.git(self.paths.repo, "rev-parse", self.main))

    def review_at_change(self, tid: str) -> None:
        self._review_tree()
        gitops.checkout_review(self.paths.review, self.store.latest_change(tid)["sha"])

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
        Asking a person counts everywhere: after that the session has nothing left to do."""
        store = Store(self.paths.db)  # its own connection: adapters poll it while the harness writes

        def reached() -> bool:
            if store.open_decision(rid):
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

    def progress(self, rid: str, cwd: str, writable: bool):
        """What counts as the work moving, for the probe that tells a busy session from a spinning one:
        the store's view of the requirement, and, for a session that may write, the code in its worktree."""
        store = Store(self.paths.db)  # its own connection, as for the goal

        def marker() -> str:
            return store.fingerprint(rid) + ("|" + gitops.tree_state(cwd) if writable else "")
        return marker

    def session(self, rid: str, tid: str | None, role: str, purpose: str, cwd: str, writable: bool = False) -> Run:
        spec = self.store.config(f"harness.{role}", adapters.DEFAULTS[role])
        agent = spec.split(":")[0]
        model = self.store.config(f"model.{role}")
        key = harness_key(spec, model)
        pause = self.store.pause(key)
        if pause:
            if pause["until"] is None:
                self.store.act(*SYS, "repair_pauses")  # make sure a person is being asked
                pause = self.store.pause(key) or pause
            raise Paused(role, pause)
        begun = self.store.act(*SYS, "begin_session", requirement_id=rid, task_id=tid, agent=agent, role=role,
                               purpose=purpose, harness=key)
        reap(begun["revoked"])
        token = begun["token"]
        mcp_env = {"FREEHANDS_DB": self.paths.db, "FREEHANDS_TOKEN": token}
        if os.environ.get("FREEHANDS_TEST_KILL"):
            mcp_env["FREEHANDS_TEST_KILL"] = os.environ["FREEHANDS_TEST_KILL"]
            mcp_env["FREEHANDS_TEST_KILL_PGID"] = os.environ.get("FREEHANDS_TEST_KILL_PGID") or str(os.getpgrp())

        def on_spawn(pid: int) -> None:
            self.store.act(*SYS, "set_session_process", requirement_id=rid, token=token, pgid=pid,
                           proc_start=proc_start(pid))

        confine = reviewer_launch(self.paths, spec, role, writable, token)
        tmp = confine.get("tmp_dir")
        if tmp:
            os.makedirs(tmp, exist_ok=True)
        os.makedirs(self.paths.raw, exist_ok=True)
        raw = os.path.join(self.paths.raw, f"{time.strftime('%Y%m%d-%H%M%S')}-{rid}-{purpose}-{agent}-{token[:8]}.jsonl")
        launch = Launch(cwd=cwd, prompt=prompts.BY_PURPOSE[purpose], mcp_env=mcp_env, role=role, purpose=purpose,
                        writable=writable, raw_path=raw, on_spawn=on_spawn,
                        timeout=float(self.store.config("timeout", str(DEFAULT_TIMEOUT_S))),
                        stall=float(self.store.config("stall", str(DEFAULT_STALL_S))),
                        progress=self.progress(rid, cwd, writable),
                        churn=float(self.store.config("churn", str(DEFAULT_CHURN_S))),
                        goal=self.goal(rid, tid, purpose), nudge=prompts.CONTINUE,
                        max_nudges=int(self.store.config("nudges", "2")), model=model,
                        effort=self.store.config(f"effort.{role}"),
                        **confine)
        try:
            run = adapters.run(spec, launch)
        except Exception as exc:  # the harness would not even start: a failed session, not a crash
            run = Run(agent, False, error=f"{type(exc).__name__}: {exc}")
        except BaseException:  # interrupted (Ctrl-C, SIGTERM): the adapter killed the harness; close the session
            self.store.act(*SYS, "end_session", requirement_id=rid, token=token, ok=False, error="interrupted")
            raise
        finally:
            if tmp:
                gitops.remove_dir(tmp)  # the harness and everything it started are gone by now
        ended = self.store.act(*SYS, "end_session", requirement_id=rid, token=token, ok=run.ok,
                               harness_session=run.session, seconds=run.seconds, tokens_in=run.tokens_in,
                               tokens_cached=run.tokens_cached, tokens_out=run.tokens_out, final_text=run.text,
                               error=run.error, limited=run.limited or "", resets_at=run.resets_at,
                               limit_text=run.limit_text)
        self.runs.append((purpose, run))
        self.say(f"  [{purpose}] {run.harness}: {'ok' if run.ok else 'FAILED'} in {run.seconds:.0f}s, "
                 f"{run.tokens_in:,} in ({run.tokens_cached:,} cached) / {run.tokens_out:,} out tokens, "
                 f"onto calls: {', '.join(run.onto_calls()) or 'none'}"
                 + ("" if ended["progressed"] or run.limited else f" — no progress ({ended['stalls']} in a row)")
                 + (self._limit_line(ended["paused"]) if run.limited else "")
                 + (f"\n      error: {run.error}" if run.error else ""))
        return run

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
