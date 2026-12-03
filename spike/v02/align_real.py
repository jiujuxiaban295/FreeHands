"""M9's real-harness check (design 5.10): the plan check, before work starts, on the 2026-11-30 pomodoro plan.

That plan's spec for T-1 prescribed the order of internal steps for the timer tick ("if the day changed, first reset
today's counts, ... then subtract the elapsed seconds, not below 0"); the implementer followed it and three of the
four defects came from it. A copy of the run's store and repository is rewound to the moment the plan was approved
(T-1 not started, no integration task, the repository at its first commit), and only the plan check is run, with the
real harnesses the store names: the aligner on the reviewer's harness (Codex), the planner (agy) if points are raised.
Nothing is built.

    python3 spike/v02/align_real.py <work dir> [copies]      several copies at once (default 2)

COSTS REAL TOKENS (Codex, agy).
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from freehands import gitops  # noqa: E402
from freehands.scheduler import Full, Paused, Scheduler, hold_lock, open_home  # noqa: E402
from freehands.store import Store  # noqa: E402

SRC = os.path.join(HERE, "replay-inputs", "pomodoro")


def prepare(home_dir: str) -> str:
    if os.path.exists(home_dir):
        shutil.rmtree(home_dir)
    home = os.path.join(home_dir, "home")
    os.makedirs(home)
    shutil.copy(os.path.join(SRC, "freehands.db"), os.path.join(home, "freehands.db"))
    repo = os.path.join(home_dir, "repo")
    gitops.git(home_dir, "clone", "-q", os.path.join(SRC, "repo.bundle"), repo)
    root = gitops.git(repo, "rev-list", "--max-parents=0", "HEAD")
    gitops.git(repo, "checkout", "-q", "-B", "main", root)  # the empty project the plan was made for
    Store(os.path.join(home, "freehands.db")).close()  # brings the old store up to today's schema
    db = sqlite3.connect(os.path.join(home, "freehands.db"))
    db.execute("PRAGMA foreign_keys=OFF")
    for table in ("defects", "changes"):
        db.execute(f"DELETE FROM {table}")
    db.execute("DELETE FROM checks WHERE task_id != 'T-1'")
    db.execute("DELETE FROM tasks WHERE id != 'T-1'")
    db.execute("UPDATE tasks SET status = 'todo', round = 0, pending_summary = NULL, pending_submission = NULL "
               "WHERE id = 'T-1'")
    db.execute("UPDATE requirements SET status = 'approved', report = NULL WHERE id = 'R-1'")
    db.execute("DELETE FROM sessions")
    db.execute("DELETE FROM quota_pauses")
    db.execute("UPDATE config SET value = ? WHERE key = 'repo'", (repo,))
    db.commit()
    db.close()
    return home


def check(home: str, label: str) -> dict:
    store, paths = open_home(home)
    sch = Scheduler(store, paths, out=open(os.path.join(os.path.dirname(home), "scheduler.log"), "w"))
    lock = hold_lock(paths)
    started = time.time()
    try:
        while True:
            sch.collect()
            row = store.alignment("R-1")
            if row and row["status"] not in ("aligning", "settling") and not sch.live:
                break
            if sch.live:
                sch.wait_any()
                continue
            try:
                sch.step_align("R-1")
            except (Full, Paused) as held:
                print(f"[{label}] waiting: {type(held).__name__}", flush=True)
                time.sleep(30)
    finally:
        os.close(lock)
    sessions = [{k: s[k] for k in ("purpose", "agent", "ok", "seconds", "tokens_in", "tokens_cached", "tokens_out",
                                   "error")} for s in store.sessions("R-1")]
    result = {"label": label, "seconds": round(time.time() - started), "alignment": store.alignment("R-1"),
              "points": store.align_flags("R-1"), "revisions": store.spec_revisions("T-1"), "sessions": sessions,
              "spec": store.task("T-1")["spec"],
              "refused": [json.loads(e["detail"]) | {"action": e["action"]} for e in store.events()
                          if not e["ok"] and e["ts"] >= started]}
    print(f"[{label}] {result['alignment']['status']} in {result['seconds']}s: {len(result['points'])} points, "
          f"{len(result['revisions'])} revisions, {len(result['refused'])} refused", flush=True)
    return result


def main() -> None:
    work = os.path.abspath(sys.argv[1])
    copies = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    homes = [prepare(os.path.join(work, f"copy-{i}")) for i in range(1, copies + 1)]
    results: dict = {}

    def one(i: int, home: str) -> None:
        results[i] = check(home, f"copy-{i}")

    threads = [threading.Thread(target=one, args=(i, h)) for i, h in enumerate(homes, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with open(os.path.join(work, "align.json"), "w", encoding="utf-8") as f:
        json.dump([results[i] for i in sorted(results)], f, ensure_ascii=False, indent=1, default=str)
    print("written", os.path.join(work, "align.json"))


if __name__ == "__main__":
    main()
