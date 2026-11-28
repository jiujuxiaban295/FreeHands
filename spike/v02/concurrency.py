"""v0.2 spike 2: several sessions at once, with the real adapter, MCP server and SQLite store, no model.

Questions:
  C1  Can the v0.1 Scheduler.session() simply be run in a thread? (It uses self.store, created in
      the main thread, from inside the adapter: on_spawn, and the goal/progress closures.)
  C2  N fake-harness sessions in threads, each with its own MCP server writing to one SQLite file,
      while the main loop keeps writing too: any "database is locked", and how long do writes wait?
  C3  Ctrl-C reaches only the main thread. What happens to harnesses running in session threads,
      and does the session table (pgid + start time) let the main loop clean them up?

Run:  python3 spike/v02/concurrency.py [N]
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from freehands import adapters, cli, prompts  # noqa: E402
from freehands.adapters.base import Launch  # noqa: E402
from freehands.scheduler import SYS, proc_start, reap  # noqa: E402
from freehands.store import Store  # noqa: E402

CALLS = int(os.environ.get("SPIKE_CALLS", "40"))  # tool calls per session, every one of them a logged write


# --- scripted agents, used as "fake:spike.v02.concurrency:<name>" -----------------------------

def busy(agent) -> str:
    """Reads its task over and over (each call is logged, so each is a write), writes its files, submits."""
    lat = []
    for _ in range(CALLS):
        t = time.perf_counter()
        task = agent.call("get_task")
        lat.append(time.perf_counter() - t)
    for f in __import__("json").loads(task["task"]["files"]) if isinstance(task["task"]["files"], str) \
            else task["task"]["files"]:
        agent.write(f, f"# {task['task']['id']}\n")
    agent.call("submit_change", summary="done")
    with open(os.path.join(os.environ["SPIKE_OUT"], f"{task['task']['id']}.lat"), "w") as out:
        out.write("\n".join(f"{x:.6f}" for x in lat))
    return "submitted"


def sleeper(agent) -> str:
    agent.call("get_task")
    time.sleep(30)
    return "slept"


# --- setup --------------------------------------------------------------------------------------

def make_home(tmp: str, n: int, impl: str) -> tuple[str, Store, list[tuple[str, str]]]:
    home = os.path.join(tmp, "home")
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli.main(["--home", home, "init", "--planner", "fake:x:y", "--implementer", impl,
                         "--reviewer", "fake:x:y"]) == 0
    store = Store(os.path.join(home, "freehands.db"))
    pairs = []
    for i in range(n):
        rid = store.act("person", "human", "submit_requirement", text=f"requirement {i}")["requirement_id"]
        tid = store.act("agy", "planner", "create_task", requirement_id=rid, title=f"part {i}", spec="write it",
                        files=[f"f{i}.py"], checks=["a", "b"])["task_id"]
        store.act("person", "human", "approve_plan", requirement_id=rid)
        store.act(*SYS, "start_work", task_id=tid)
        pairs.append((rid, tid))
    return home, store, pairs


def launch_for(home: str, token: str, cwd: str, on_spawn, goal=None) -> Launch:
    return Launch(cwd=cwd, prompt=prompts.BY_PURPOSE["implement"],
                  mcp_env={"FREEHANDS_DB": os.path.join(home, "freehands.db"), "FREEHANDS_TOKEN": token},
                  role="implementer", purpose="implement", writable=True, on_spawn=on_spawn, goal=goal,
                  stall=60, churn=0, max_nudges=0)


# --- C1 -----------------------------------------------------------------------------------------

def c1() -> None:
    tmp = tempfile.mkdtemp(prefix="fh-c1-")
    try:
        home, store, [(rid, tid)] = make_home(tmp, 1, "fake:spike.v02.concurrency:busy")
        seen = {}

        def in_thread():
            try:
                store.task(tid)  # what a goal closure built on the scheduler's own Store would do
                seen["error"] = None
            except Exception as failure:
                seen["error"] = f"{type(failure).__name__}: {failure}"
            launch = launch_for(home, "x", tmp, None, goal=lambda: store.task(tid)["pending_submission"])
            seen["reached"] = launch.reached()  # Launch.reached swallows the error
        t = threading.Thread(target=in_thread)
        t.start()
        t.join()
        print(f"C1 the scheduler's Store used from a session thread: {seen['error']}")
        print(f"   Launch.reached() then returns {seen['reached']} silently: the goal can never be seen as reached")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- C2 -----------------------------------------------------------------------------------------

def c2(n: int) -> None:
    tmp = tempfile.mkdtemp(prefix="fh-c2-")
    out_dir = os.path.join(tmp, "lat")
    os.makedirs(out_dir)
    os.environ["SPIKE_OUT"] = out_dir
    try:
        home, store, pairs = make_home(tmp, n, "fake:spike.v02.concurrency:busy")
        db = os.path.join(home, "freehands.db")
        runs: dict[str, object] = {}
        errors: list[str] = []
        sessions = []
        for rid, tid in pairs:  # begin in the main loop
            begun = store.act(*SYS, "begin_session", requirement_id=rid, task_id=tid, agent="fake",
                              role="implementer", purpose="implement")
            cwd = os.path.join(tmp, f"wt-{tid}")
            os.makedirs(cwd)
            sessions.append((rid, tid, begun["token"], cwd))

        def worker(rid, tid, token, cwd):
            own = Store(db)  # the thread's own connection, for on_spawn and the goal

            def on_spawn(pid):
                own.act(*SYS, "set_session_process", requirement_id=rid, token=token, pgid=pid,
                        proc_start=proc_start(pid))
            goal = lambda: bool(own.task(tid)["pending_submission"])  # noqa: E731
            try:
                runs[tid] = adapters.run("fake:spike.v02.concurrency:busy", launch_for(home, token, cwd, on_spawn, goal))
            except Exception as failure:
                errors.append(f"{tid}: {failure}")
            finally:
                own.close()

        main_lat: list[float] = []
        started = time.perf_counter()
        threads = [threading.Thread(target=worker, args=s) for s in sessions]
        for t in threads:
            t.start()
        while any(t.is_alive() for t in threads):
            t0 = time.perf_counter()
            store.act(*SYS, "get_task", task_id=pairs[0][1])
            main_lat.append(time.perf_counter() - t0)
            time.sleep(0.01)
        wall = time.perf_counter() - started
        for rid, tid, token, _ in sessions:  # end in the main loop
            r = runs.get(tid)
            store.act(*SYS, "end_session", requirement_id=rid, token=token, ok=bool(r and r.ok))
        agent_lat = []
        for f in os.listdir(out_dir):
            with open(os.path.join(out_dir, f)) as fh:
                agent_lat += [float(x) for x in fh.read().split()]
        ok_runs = sum(1 for r in runs.values() if r.ok)
        submitted = sum(1 for _, tid in pairs if store.task(tid)["pending_submission"])
        refused = [e for e in store.events() if not e["ok"]]
        q = lambda xs, p: sorted(xs)[min(len(xs) - 1, int(len(xs) * p))] * 1000  # noqa: E731
        print(f"C2 {n} sessions at once, {CALLS} logged tool calls each, wall {wall:.1f}s: "
              f"{ok_runs}/{n} ok, {submitted}/{n} submitted, refused {len(refused)}, errors {errors or 0}")
        print(f"   agent tool call ms: median {statistics.median(agent_lat)*1000:.1f}, p99 {q(agent_lat, .99):.1f}, "
              f"max {max(agent_lat)*1000:.1f} ({len(agent_lat)} calls)")
        print(f"   main-loop write ms: median {statistics.median(main_lat)*1000:.1f}, p99 {q(main_lat, .99):.1f}, "
              f"max {max(main_lat)*1000:.1f} ({len(main_lat)} writes)")
        for r in runs.values():
            if not r.ok:
                print("   failed run:", r.error[:300])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- C3 -----------------------------------------------------------------------------------------

def c3() -> None:
    tmp = tempfile.mkdtemp(prefix="fh-c3-")
    try:
        home, store, pairs = make_home(tmp, 2, "fake:spike.v02.concurrency:sleeper")
        db = os.path.join(home, "freehands.db")
        tokens = []
        for rid, tid in pairs:
            begun = store.act(*SYS, "begin_session", requirement_id=rid, task_id=tid, agent="fake",
                              role="implementer", purpose="implement")
            tokens.append((rid, tid, begun["token"]))

        def worker(rid, tid, token):
            own = Store(db)
            on_spawn = lambda pid: own.act(*SYS, "set_session_process", requirement_id=rid, token=token,  # noqa
                                           pgid=pid, proc_start=proc_start(pid))
            try:
                adapters.run("fake:spike.v02.concurrency:sleeper", launch_for(home, token, tmp, on_spawn))
            except BaseException:
                pass
        threads = [threading.Thread(target=worker, args=t, daemon=True) for t in tokens]
        for t in threads:
            t.start()
        time.sleep(3)
        # Ctrl-C now: KeyboardInterrupt is raised in the main thread only. The adapters in the
        # session threads never see it, so nothing kills their harnesses.
        pgids = [s["pgid"] for s in store.sessions() if s["pgid"]]
        alive = [p for p in pgids if _alive(p)]
        print(f"C3 after Ctrl-C in the main thread: harness groups still alive {len(alive)}/{len(pgids)}")
        stale = []
        for rid, _, _ in tokens:  # the remedy: revoke and reap from the session table
            stale += store.act(*SYS, "revoke_sessions", requirement_id=rid)["revoked"]
        killed = reap(stale)
        time.sleep(0.5)
        print(f"   revoke + reap from the session table killed {len(killed)}; alive after: "
              f"{sum(_alive(p) for p in pgids)}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    c1()
    for k in sorted({1, n, 2 * n}):
        c2(k)
    c3()
