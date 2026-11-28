"""v0.2 spike 4: do the seven fixes written into the design (5.2, 7.3, 7.6, 8.3) actually fix things?

Each part runs the v0.1 way and the fixed way side by side. Nothing here changes freehands/; the fixes
are prototyped in this file (a small threaded runner, a fixed overlap rule, a fixed commit start, a
fixed session goal), with monkeypatches only where the adapter has no hook yet.

  F1  ownership rule (5.2): random plans over tricky paths. Every plan the fixed rule accepts must
      merge without conflict AND commit every task's own files; count how often the v0.1 string rule
      accepts a plan that then breaks.
  F2  commit start (7.3): a chain T-1 -> T-2 -> T-3, an agent that also commits by itself, and a rework
      round. Every task branch and every commit sent to review must hold the code it depends on.
  F3  threads (7.6): sessions begun and ended in the main loop, on_spawn and the goal on the thread's
      own connection, several at once.
  F4  goal errors are logged, not swallowed (7.6).
  F5  Ctrl-C (7.6): a real SIGINT to this process while two sessions run, one with a setsid grandchild.
      v0.1-style reap by process group vs a cancel flag each adapter checks.
  F6  the goal on a question (7.6, 8.3): a question on one task must not end its sibling's session.

Run:  python3 spike/v02/fixes.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from freehands import adapters, cli, gitops, prompts  # noqa: E402
from freehands.adapters import base  # noqa: E402
from freehands.gitops import git, ok  # noqa: E402
from freehands.scheduler import SYS, Paths, Scheduler, proc_start, reap  # noqa: E402
from freehands.store import Store  # noqa: E402
from graph import check_plan, overlaps_design, overlaps_fixed  # noqa: E402

MAIN, REQ = "main", "freehands/h/R-1"
SPEC = "fake:spike.v02.fixes:"


def write(root: str, path: str, body: str) -> None:
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full) or root, exist_ok=True)
    with open(full, "w") as f:
        f.write(body)


def new_repo(tmp: str) -> tuple[str, str]:
    repo = os.path.join(tmp, "repo")
    gitops.init_repo(repo, MAIN)
    req_tree = os.path.join(tmp, "wt", "impl-R-1")
    gitops.ensure_task_tree(repo, req_tree, REQ, MAIN)
    return repo, req_tree


def owns_fixed(files: list[str], path: str) -> bool:
    """owns() with the case folding of the fixed rule (what the scheduler would commit by)."""
    p = path.casefold()
    return any(p == f.casefold().rstrip("/") or (f.endswith("/") and p.startswith(f.casefold())) for f in files)


def commit_start(tree: str, latest_sha: str | None) -> str:
    """The fixed 7.3 rule: the last recorded change, else where the task left the requirement branch."""
    return latest_sha or git(tree, "merge-base", REQ, "HEAD")


def commit_start_v01(tree: str, latest_sha: str | None) -> str:
    return latest_sha or git(tree, "merge-base", MAIN, "HEAD")


# --- F1 -------------------------------------------------------------------------------------------

NAMES = ["pkg", "pkg/", "pkg/x.py", "Pkg/y.py", "Config.py", "config.py", "util.py", "lib/", "lib/a.py",
         "docs/readme.md", "Docs/", "data.csv", "tests/", "tests/test_a.py", "app.py", "App.py"]


def entry_targets(entry: str) -> list[str]:
    return [entry + "mod.py"] if entry.endswith("/") else [entry]


def f1(trials: int = 60) -> None:
    rng = random.Random(7)
    stats = {f"{k} {v}": 0 for k in ("design", "across only", "fixed") for v in ("accepts", "accepts, then breaks")}
    examples = []
    for _ in range(trials):
        plan = {}
        pool = NAMES[:]
        rng.shuffle(pool)
        for i in range(3):
            plan[f"T-{i + 1}"] = {"deps": [], "files": [pool.pop() for _ in range(rng.randint(1, 2))]}
        for rule, within, label in ((overlaps_design, False, "design"), (overlaps_fixed, False, "across only"),
                                    (overlaps_fixed, True, "fixed")):
            if check_plan(plan, rule, within):
                continue
            stats[f"{label} accepts"] += 1
            broke = run_plan(plan)
            if broke:
                stats[f"{label} accepts, then breaks"] += 1
                if label == "design" and len(examples) < 2:
                    examples.append(f"{[t['files'] for t in plan.values()]}: {broke}")
    print(f"F1 ownership rule over {trials} random three-task plans: {stats}")
    for e in examples:
        print(f"     e.g. {e}")


def run_plan(plan: dict) -> str | None:
    """Develop every task in parallel from the requirement branch, merge in plan order. None = fine."""
    tmp = tempfile.mkdtemp(prefix="fh-f1-")
    try:
        repo, req_tree = new_repo(tmp)
        branches = []
        for tid, t in plan.items():
            tree, branch = os.path.join(tmp, "wt", tid), f"freehands/h/{tid}"
            gitops.ensure_task_tree(repo, tree, branch, REQ)
            want = [p for e in t["files"] for p in entry_targets(e)]
            for p in want:
                if os.path.isdir(os.path.join(tree, p)):
                    return f"{tid} cannot write {p}: a directory is there"
                try:
                    write(tree, p, f"{tid}\n")
                except OSError as failure:
                    return f"{tid} cannot write {p}: {failure.strerror}"
            sha, _ = gitops.commit_submission(tree, lambda p, f=t["files"]: owns_fixed(f, p), tid, f"s-{tid}",
                                              commit_start(tree, None))
            got = set(git(tree, "show", "--name-only", "--format=", sha).split())
            lost = [p for p in want if p not in got]
            if lost:
                return f"{tid}'s commit is missing its own {lost}"
            branches.append(branch)
        for branch in branches:
            if not ok(req_tree, *gitops.NO_HOOKS, "merge", "-q", "--no-ff", "--no-edit", branch):
                git(req_tree, "merge", "--abort", check=False)
                return f"merging {branch.rsplit('/', 1)[1]} conflicts"
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- F2 -------------------------------------------------------------------------------------------

def f2() -> None:
    for label, start in (("v0.1 start (main)", commit_start_v01), ("fixed start (requirement branch)", commit_start)):
        tmp = tempfile.mkdtemp(prefix="fh-f2-")
        try:
            repo, req_tree = new_repo(tmp)
            chain = [("T-1", ["base.py"]), ("T-2", ["mid.py"]), ("T-3", ["top.py"])]
            missing = []
            for i, (tid, files) in enumerate(chain):
                tree, branch = os.path.join(tmp, "wt", tid), f"freehands/h/{tid}"
                gitops.ensure_task_tree(repo, tree, branch, REQ)
                write(tree, files[0], f"# {tid} v1\n")
                git(tree, "add", "-A")  # the agent commits by itself, as they do
                git(tree, *gitops.NO_HOOKS, "commit", "-q", "-m", "agent's own commit")
                sha1, _ = gitops.commit_submission(tree, lambda p, f=files: owns_fixed(f, p), f"{tid} r0",
                                                   f"s-{tid}-0", start(tree, None))
                write(tree, files[0], f"# {tid} v2 after review\n")  # a rework round
                sha2, _ = gitops.commit_submission(tree, lambda p, f=files: owns_fixed(f, p), f"{tid} r1",
                                                   f"s-{tid}-1", start(tree, sha1))
                for sha, rnd in ((sha1, 0), (sha2, 1)):  # what the reviewer would check out
                    held = set(git(repo, "ls-tree", "-r", "--name-only", sha).split())
                    need = [f for _, fs in chain[:i + 1] for f in fs]
                    missing += [f"{tid} round {rnd} lacks {f}" for f in need if f not in held]
                ok(req_tree, *gitops.NO_HOOKS, "merge", "-q", "--no-ff", "--no-edit", branch)
                gitops.remove_task_tree(repo, tree)
            final = set(git(req_tree, "ls-files").split())
            print(f"F2 {label}: commits missing code they depend on: {len(missing)}"
                  + (f" ({'; '.join(missing[:3])}…)" if missing else "")
                  + f"; requirement branch ends with {sorted(f for f in final if f.endswith('.py'))}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# --- a small threaded runner: the 7.6 rules ----------------------------------------------------------

_local = threading.local()  # per session thread: its cancel flag and the goal errors it saw


def _patch_adapters() -> None:
    """The two hooks the adapter would get: a cancel flag checked like being stuck, and goal errors kept."""
    check, stalled = base.Pulse.check, base.Pulse.stalled

    def cancelled() -> bool:
        flag = getattr(_local, "cancel", None)
        return bool(flag and flag.is_set())

    def check_(self):
        if cancelled():
            self.reason = "cancelled"
            return "cancelled"
        return check(self)

    def stalled_(self):
        return cancelled() or stalled(self)

    def reached_(self):
        if self.goal is None:
            return False
        try:
            return bool(self.goal())
        except Exception as failure:  # still "not reached", but said once per kind of error
            seen = _local.__dict__.setdefault("goal_errors", [])
            text = f"goal check failed: {type(failure).__name__}: {failure}"
            if text not in seen:
                seen.append(text)
            return False
    base.Pulse.check, base.Pulse.stalled, base.Launch.reached = check_, stalled_, reached_


class Runner:
    """Begin and end in the main loop; run in a thread with its own connection; cancel on a signal."""

    def __init__(self, home: str, store: Store):
        self.home, self.store, self.db = home, store, os.path.join(home, "freehands.db")
        self.live: list[dict] = []

    def start(self, rid: str, tid: str, scenario: str, cwd: str, goal_factory=None) -> dict:
        begun = self.store.act(*SYS, "begin_session", requirement_id=rid, task_id=tid, agent="fake",
                               role="implementer", purpose="implement")
        s = {"rid": rid, "tid": tid, "token": begun["token"], "cancel": threading.Event(), "run": None}

        def body():
            _local.cancel, _local.goal_errors = s["cancel"], []
            own = Store(self.db)

            def on_spawn(pid):
                own.act(*SYS, "set_session_process", requirement_id=rid, token=s["token"], pgid=pid,
                        proc_start=proc_start(pid))
            goal = goal_factory(own) if goal_factory else (lambda: bool(own.task(tid)["pending_submission"]))
            launch = base.Launch(cwd=cwd, prompt=prompts.BY_PURPOSE["implement"],
                                 mcp_env={"FREEHANDS_DB": self.db, "FREEHANDS_TOKEN": s["token"]},
                                 role="implementer", purpose="implement", writable=True, on_spawn=on_spawn,
                                 goal=goal, stall=60, churn=0, max_nudges=0)
            try:
                run = adapters.run(SPEC + scenario, launch)
            except Exception as failure:
                run = base.Run("fake", False, error=f"{type(failure).__name__}: {failure}")
            for e in _local.goal_errors:
                run.note(e)
            if s["cancel"].is_set():
                run.ok = False
                run.note("interrupted")
            s["run"] = run
            own.close()
        s["thread"] = threading.Thread(target=body, name=f"session-{tid}")
        s["thread"].start()
        self.live.append(s)
        return s

    def wait_all(self) -> None:
        """The main loop's wait: short joins, so a signal handler gets to run in between."""
        while any(s["thread"].is_alive() for s in self.live):
            for s in self.live:
                s["thread"].join(timeout=0.1)
        for s in self.live:
            r = s["run"]
            self.store.act(*SYS, "end_session", requirement_id=s["rid"], token=s["token"], ok=bool(r and r.ok),
                           error=(r.error if r else "no run"))

    def cancel_all(self, *_):
        for s in self.live:
            s["cancel"].set()


def make_home(tmp: str, n: int, two_tasks_one_requirement: bool = False) -> tuple[str, Store, list[tuple[str, str]]]:
    home = os.path.join(tmp, "home")
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli.main(["--home", home, "init", "--planner", "fake:x:y", "--implementer", "fake:x:y",
                         "--reviewer", "fake:x:y"]) == 0
    store = Store(os.path.join(home, "freehands.db"))
    pairs = []
    for i in range(1 if two_tasks_one_requirement else n):
        rid = store.act("person", "human", "submit_requirement", text=f"requirement {i}")["requirement_id"]
        tid = store.act("agy", "planner", "create_task", requirement_id=rid, title=f"part {i}", spec="write it",
                        files=[f"f{i}.py"], checks=["a", "b"])["task_id"]
        pairs.append((rid, tid))
        if two_tasks_one_requirement:  # v0.1 refuses a second task; the spike adds it by hand
            store.db.execute("INSERT INTO tasks (id, requirement_id, title, spec, files, status, round_limit) "
                             "VALUES ('T-2', ?, 'part 2', 'write it', '[\"g.py\"]', 'todo', 4)", (rid,))
            for c in ("C-90", "C-91"):
                store.db.execute("INSERT INTO checks (id, task_id, text, source) VALUES (?, 'T-2', 'x', 'planner')", (c,))
            pairs.append((rid, "T-2"))
        store.act("person", "human", "approve_plan", requirement_id=rid)
    for _, tid in pairs:
        store.act(*SYS, "start_work", task_id=tid)
    return home, store, pairs


# --- scripted agents -------------------------------------------------------------------------------

def works(agent) -> str:
    task = agent.call("get_task")["task"]
    for _ in range(30):
        agent.call("get_task")
    files = task["files"] if isinstance(task["files"], list) else json.loads(task["files"])
    for f in files:
        agent.write(f, "# done\n")
    agent.call("submit_change", summary="done")
    return "submitted"


def lingers(agent) -> str:
    """Starts a grandchild in a session of its own (as dsh's shell does with setsid), then works on."""
    agent.call("get_task")
    child = subprocess.Popen(["sleep", "120"], start_new_session=True)
    with open(os.path.join(os.environ["SPIKE_PIDS"], f"{child.pid}"), "w") as f:
        f.write(str(child.pid))
    time.sleep(60)
    return "done"


# --- F3, F4 ----------------------------------------------------------------------------------------

def f3_f4() -> None:
    tmp = tempfile.mkdtemp(prefix="fh-f3-")
    try:
        home, store, pairs = make_home(tmp, 4)
        runner = Runner(home, store)
        t = time.perf_counter()
        for rid, tid in pairs[:3]:
            os.makedirs(os.path.join(tmp, tid))
            runner.start(rid, tid, "works", os.path.join(tmp, tid))
        # F4: one more session whose goal is built on the main loop's connection by mistake
        rid, tid = pairs[3]
        os.makedirs(os.path.join(tmp, tid))
        bad = runner.start(rid, tid, "works", os.path.join(tmp, tid),
                           goal_factory=lambda _own: (lambda: bool(store.task(tid)["pending_submission"])))
        runner.wait_all()
        good = runner.live[:3]
        print(f"F3 three sessions in threads, begun/ended in the main loop, own connections: "
              f"{sum(s['run'].ok for s in good)}/3 ok, "
              f"{sum(bool(store.task(s['tid'])['pending_submission']) for s in good)}/3 submitted, "
              f"{sum(1 for x in store.sessions() if x['ended'])}/4 sessions ended in the store, "
              f"{time.perf_counter() - t:.1f}s")
        print(f"F4 a goal on the wrong connection: run.error now says "
              f"\"{(bad['run'].error.split(' | ')[0])[:110]}…\"")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- F5 --------------------------------------------------------------------------------------------

def f5() -> None:
    for mode in ("v0.1 as is", "fixed: cancel flag"):
        tmp = tempfile.mkdtemp(prefix="fh-f5-")
        pids_dir = os.path.join(tmp, "pids")
        os.makedirs(pids_dir)
        os.environ["SPIKE_PIDS"] = pids_dir
        try:
            home, store, pairs = make_home(tmp, 2)
            runner = Runner(home, store)
            for rid, tid in pairs:
                runner.start(rid, tid, "lingers", tmp)
            seen = threading.Event()

            def on_sigint(*_):
                seen.set()
                if mode.startswith("fixed"):
                    runner.cancel_all()
                # v0.1: the handler would raise KeyboardInterrupt in the main thread; the adapters, in
                # their own threads, never hear of it.
            old = signal.signal(signal.SIGINT, on_sigint)
            threading.Timer(3.0, os.kill, (os.getpid(), signal.SIGINT)).start()
            while not seen.is_set():
                time.sleep(0.05)
            time.sleep(1.5)  # 1.5 s after Ctrl-C
            harness = [s["pgid"] for s in store.sessions() if s["pgid"]]
            grand = [int(p) for p in os.listdir(pids_dir)]
            alive_h = [p for p in harness if _alive_group(p)]
            alive_g = [p for p in grand if _alive_pid(p)]
            runner.cancel_all()  # clean up the v0.1 case too
            runner.wait_all()
            signal.signal(signal.SIGINT, old)
            ended = sorted({x["error"].split(" | ")[-1] for x in store.sessions()})
            print(f"F5 {mode}: 1.5s after Ctrl-C, harnesses alive {len(alive_h)}/{len(harness)}, "
                  f"setsid grandchildren alive {len(alive_g)}/{len(grand)}"
                  + (f"; sessions ended in the store as {ended}" if mode.startswith("fixed") else ""))
            for p in grand:
                if _alive_pid(p):
                    os.kill(p, signal.SIGKILL)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _alive_group(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _alive_pid(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


# --- F6 --------------------------------------------------------------------------------------------

def goal_fixed(store: Store, rid: str, tid: str):
    """The implementer's goal with the fixed question rule: a question on this task, or on the requirement
    with no task, ends the session; a sibling's question does not."""
    def reached() -> bool:
        asked = store._one("SELECT 1 FROM decisions WHERE requirement_id = ? AND status = 'open' "
                           "AND (task_id = ? OR task_id IS NULL)", rid, tid)
        if asked:
            return True
        task = store.task(tid)
        return bool(task["pending_submission"]) or task["status"] not in ("in_progress", "rework")
    return reached


def f6() -> None:
    tmp = tempfile.mkdtemp(prefix="fh-f6-")
    try:
        home, store, [(rid, t1), (_, t2)] = make_home(tmp, 1, two_tasks_one_requirement=True)
        paths = Paths(home)
        paths.repo = store.config("repo")
        sched = Scheduler(store, paths, out=io.StringIO())
        old_t2 = sched.goal(rid, t2, "implement")
        new_t1, new_t2 = goal_fixed(store, rid, t1), goal_fixed(store, rid, t2)
        before = (old_t2(), new_t2())
        store.act("dsh", "implementer", "escalate", requirement_id=rid, task_id=t1, question="哪种分页？",
                  options=["从 1 开始", "从 0 开始"])
        on_task = (old_t2(), new_t1(), new_t2())
        d = store.open_decision(rid)
        store.act("person", "human", "answer_decision", decision_id=d["id"], choice=0)
        store.act("agy", "planner", "escalate", requirement_id=rid, question="整个需求要不要先停？",
                  options=["继续", "先停"])
        on_req = (new_t1(), new_t2())
        print(f"F6 sibling {t2}'s session, before any question: v0.1 ends it {before[0]}, fixed {before[1]}")
        print(f"   {t1} asks a person: v0.1 ends {t2}'s session too: {on_task[0]}; fixed ends {t1}'s: {on_task[1]}, "
              f"{t2}'s: {on_task[2]}")
        print(f"   a question on the requirement itself: fixed ends both: {on_req}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    _patch_adapters()
    f1()
    f2()
    f3_f4()
    f5()
    f6()
