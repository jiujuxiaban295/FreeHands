"""M8's second real-harness check (design 7.3, 7.6): two requirements on the same files, at once, with the gate off.

A new FreeHands home on the pomodoro built in direction 5's end-to-end run (replay-inputs/pomodoro-refs), with the
real harnesses (agy plans and reports, dsh implements and resolves, Codex reviews) and the formal scheduler. Two
follow-up requirements that both change the core, the page and its script (gate_probe.py showed every such pair
conflicts) are submitted together. The driver plays the person only where the scheduler stops for one: it
approves each plan as it is and answers any question with its first option, printing both. It stops when both
wait for acceptance (or after a few rounds).

    python3 spike/v02/conflict_real.py <work dir>

COSTS REAL TOKENS (agy, dsh, Codex).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from freehands import gitops  # noqa: E402
from freehands.store import Store  # noqa: E402

BUNDLE = os.path.join(HERE, "replay-inputs", "pomodoro-refs", "repo.bundle")
REQUIREMENTS = [
    "长休息的默认时长改成 20 分钟；设置里可以在三种提示音之间选择（铃声、木鱼、电子音），选择保存在本地。",
    "加英文界面：设置里可以在中文和英文之间切换，界面上所有文字（按钮、阶段名、提示、设置项）都跟着切换，选择保存在本地。",
]


def main() -> None:
    work = os.path.abspath(sys.argv[1])
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(work)
    repo = os.path.join(work, "repo")
    gitops.git(work, "clone", "-q", BUNDLE, repo)
    gitops.git(repo, "checkout", "-q", "-B", "main")
    home = os.path.join(work, "home")
    env = {**os.environ, "PYTHONPATH": ROOT}

    def fh(*argv: str, show: bool = True) -> int:
        p = subprocess.run([sys.executable, "-m", "freehands", "--home", home, *argv], env=env,
                           capture_output=not show, text=True)
        return p.returncode

    fh("init", "--repo", repo, "--planner", "agy", "--implementer", "dsh", "--reviewer", "codex")
    for text in REQUIREMENTS:
        fh("submit", text)
    for attempt in range(8):
        code = fh("run")
        print(f"\n### driver: run {attempt + 1} ended with exit code {code}", flush=True)
        store = Store(os.path.join(home, "freehands.db"))
        reqs = store.requirements()
        if all(r["status"] in ("awaiting_acceptance", "delivered", "aborted") for r in reqs) or code not in (3,):
            store.close()
            break
        for r in reqs:
            for d in store.decisions(r["id"]):
                if d["status"] == "open" and not d.get("kind"):
                    options = json.loads(d["options"])
                    print(f"### driver: {d['id']} on {r['id']}: {d['question']} -> {options[0]}", flush=True)
                    fh("answer", d["id"], "0")
            if r["status"] == "awaiting_approval":
                print(f"### driver: approving the plan of {r['id']} as it is", flush=True)
                fh("approve", r["id"])
        store.close()
    print("\n### driver: done", flush=True)
    fh("status")


if __name__ == "__main__":
    main()
