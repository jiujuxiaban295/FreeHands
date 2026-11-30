"""M8's real-harness check (design 5.9, section 13): send a real delivery back, in a person's words.

A copy of the 2026-11-30 pomodoro run (replay-inputs/pomodoro: its store and repository) is set up as if it had
just been delivered under direction 3: requirement R-1 waits for acceptance. Then the person's words on A4, the
problem still in that delivery (reload during the long break; the next focus counts a fifth), send it back, and
the real harnesses the store names (agy plans and reports, dsh implements, Codex reviews) take it from there.

    python3 spike/v02/acceptance_real.py <work dir>          set up the copy, send back, run the scheduler

COSTS REAL TOKENS (agy, dsh, Codex). Afterwards: node spike/v02/pomodoro_repro.js <work>/repo <new sha>.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from freehands import gitops  # noqa: E402
from freehands.store import Store  # noqa: E402

SRC = os.path.join(HERE, "replay-inputs", "pomodoro")
WORDS = ("长休息的时候刷新一下页面，它就跳回专注了，进度还显示 4/4；接着再做完一个番茄，又进了一次长休息，"
         "这一轮其实已经满了。刷新之后应该还在长休息里，长休息结束后新的一轮从头算。")


def prepare(work: str) -> str:
    home = os.path.join(work, "home")
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(home)
    shutil.copy(os.path.join(SRC, "freehands.db"), os.path.join(home, "freehands.db"))
    repo = os.path.join(work, "repo")
    gitops.git(work, "clone", "-q", os.path.join(SRC, "repo.bundle"), repo)
    store = Store(os.path.join(home, "freehands.db"))  # brings the old store up to today's schema
    store.set_config("repo", repo)
    # Delivered under direction 3: the last report is the first in `reports`, and the requirement waits.
    req = store.requirement("R-1")
    db = sqlite3.connect(os.path.join(home, "freehands.db"))
    db.execute("INSERT OR IGNORE INTO reports (requirement_id, n, text, ts) VALUES ('R-1', 1, ?, ?)",
               (req["report"], time.time()))
    db.execute("UPDATE requirements SET status = 'awaiting_acceptance' WHERE id = 'R-1'")
    db.commit()
    db.close()
    store.close()
    return home


def main() -> None:
    work = os.path.abspath(sys.argv[1])
    home = prepare(work)
    cli = [sys.executable, "-m", "freehands", "--home", home]
    env = {**os.environ, "PYTHONPATH": ROOT}
    print(subprocess.run([*cli, "status"], capture_output=True, text=True, env=env).stdout[-600:])
    sent = subprocess.run([*cli, "rework", "R-1", "--note", WORDS], capture_output=True, text=True, env=env)
    print(sent.stdout, sent.stderr)
    run = subprocess.run([*cli, "run"], env=env)
    print("scheduler exit code", run.returncode)


if __name__ == "__main__":
    main()
