"""Real-harness probe 1: can one machine and one model account run several harness sessions at once?

  A  one dsh implementer alone (the baseline)
  B  three dsh implementers at once, each on its own small task and worktree
  C  one of each at once: agy planning, codex reviewing, dsh implementing

Each session is a real FreeHands session: real store, real MCP tool surface, real adapter, its goal
read from the store. Afterwards the implementers' work is committed the way the scheduler would,
to check that each task got exactly its own files. COSTS REAL TOKENS on all three accounts.

Run:  python3 spike/v02/real_concurrency.py <empty dir for the home>
"""

from __future__ import annotations

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import realrun  # noqa: E402
from realrun import SYS, Runner, Session, describe, dump, gitops  # noqa: E402
from freehands.store import owns  # noqa: E402

TASK = ("在 {mod}.py 里写一个函数 {fn}(values)：{what}。在 test_{mod}.py 里用 unittest 写测试，"
        "覆盖正常情况和空列表。")
JOBS = [("stats_mean", "mean", "返回列表的平均值，空列表抛 ValueError"),
        ("stats_span", "span", "返回最大值减最小值，空列表抛 ValueError"),
        ("stats_mode", "mode", "返回出现次数最多的值，并列时返回最小的那个，空列表抛 ValueError"),
        ("stats_median", "median", "返回中位数，空列表抛 ValueError"),
        ("stats_iqr", "iqr", "返回四分位距（用 statistics.quantiles 的默认方法），少于两个值抛 ValueError")]
LIMITS = re.compile(r"429|rate.?limit|too many requests|quota|overloaded|locked|EBUSY|busy", re.I)


class Probe:
    def __init__(self, home: str):
        self.home = home
        self.store = realrun.init_home(home)
        self.repo = self.store.config("repo")
        self.home_id = self.store.config("home_id")
        self.runner = Runner(home, self.store, stall=600)
        self.runner.install_sigint()
        self.jobs = iter(JOBS)

    def task(self, approve: bool = True, job: tuple | None = None) -> tuple[str, str, list[str]]:
        mod, fn, what = job or next(self.jobs)
        text = TASK.format(mod=mod, fn=fn, what=what)
        rid = self.store.act("person", "human", "submit_requirement", text=text)["requirement_id"]
        files = [f"{mod}.py", f"test_{mod}.py"]
        tid = self.store.act("probe", "planner", "create_task", requirement_id=rid, title=f"{fn} 函数",
                             spec=text, files=files,
                             checks=[f"{fn} 对正常输入返回正确结果", "空输入时按需求抛出 ValueError"])["task_id"]
        if approve:
            self.store.act("person", "human", "approve_plan", requirement_id=rid)
            self.store.act(*SYS, "start_work", task_id=tid)
        return rid, tid, files

    def worktree(self, tid: str) -> str:
        path = gitops.impl_path(self.home, tid)
        gitops.ensure_task_tree(self.repo, path, gitops.branch_name(self.home_id, tid), "main")
        return path

    def implementer(self, label: str) -> Session:
        rid, tid, files = self.task()
        s = Session(label, rid, tid, "implementer", "implement", self.worktree(tid), True)
        s.files = files
        return s

    def reviewer(self, label: str) -> Session:
        rid, tid, files = self.task(job=("stats_avg", "mean", "返回列表的平均值，空列表抛 ValueError"))
        tree = self.worktree(tid)
        with open(os.path.join(tree, files[0]), "w") as f:  # a hand-written change with one real bug in it
            f.write("def mean(values):\n    return sum(values) / len(values)\n")
        with open(os.path.join(tree, files[1]), "w") as f:
            f.write("import unittest\nfrom stats_avg import mean\n\nclass T(unittest.TestCase):\n"
                    "    def test_ok(self):\n        self.assertEqual(mean([1, 2, 3]), 2)\n")
        self.store.act("probe", "implementer", "submit_change", task_id=tid, summary="mean")
        sub = self.store.task(tid)["pending_submission"]
        sha, _ = gitops.commit_submission(tree, lambda p: owns(files, p), f"{tid} round 0", sub,
                                          gitops.git(tree, "merge-base", "main", "HEAD"))
        self.store.act(*SYS, "record_change", task_id=tid, sha=sha, author="probe")
        review = os.path.join(self.home, "worktrees", f"review-{tid}")
        gitops.ensure_review_tree(self.repo, review, "main")
        gitops.checkout_review(review, sha)
        return Session(label, rid, tid, "reviewer", "review", review, False)

    def planner(self, label: str) -> Session:
        rid = self.store.act("person", "human", "submit_requirement",
                             text="写一个函数 clamp(x, lo, hi)，把 x 限制在 [lo, hi] 里；lo 大于 hi 时报错。")["requirement_id"]
        review = os.path.join(self.home, "worktrees", f"review-plan-{rid}")
        gitops.ensure_review_tree(self.repo, review, "main")
        return Session(label, rid, None, "planner", "plan", review, False)

    def round(self, name: str, sessions: list[Session]) -> dict:
        print(f"[{time.strftime('%H:%M:%S')}] round {name}: starting {', '.join(s.label for s in sessions)}", flush=True)
        t0 = time.time()
        for s in sessions:
            self.runner.start(s)
        self.runner.wait(sessions, on_done=lambda s: print(
            f"[{time.strftime('%H:%M:%S')}]   {s.label} done: ok={s.run.ok} {s.run.seconds:.0f}s "
            f"in={s.run.tokens_in:,} out={s.run.tokens_out:,} calls={s.run.onto_calls()} "
            f"{('error=' + s.run.error[:200]) if s.run.error else ''}", flush=True))
        wall = time.time() - t0
        rows = []
        for s in sessions:
            row = describe(s)
            row["start_offset"] = round(s.started - t0, 1)
            row["goal_reached"] = realrun.goal_for(self.store, s.rid, s.tid, s.purpose)()
            row["limit_words_in_error"] = bool(LIMITS.search(row["error"]))
            raw = os.path.join(self.home, "raw", f"{s.label}-{s.token[:8]}.jsonl")
            row["limit_words_in_raw"] = sorted(set(m.group(0).lower() for m in LIMITS.finditer(
                open(raw, encoding="utf-8", errors="replace").read()))) if os.path.exists(raw) else []
            if s.purpose == "implement" and self.store.task(s.tid)["pending_submission"]:
                task = self.store.task(s.tid)
                sha, ignored = gitops.commit_submission(
                    s.cwd, lambda p, f=s.files: owns(f, p), f"{s.tid} round 0", task["pending_submission"],
                    gitops.git(s.cwd, "merge-base", "main", "HEAD"))
                row["committed"] = sorted(gitops.git(s.cwd, "show", "--name-only", "--format=", sha).split())
                row["left_out"] = ignored
                tests = gitops.subprocess.run([sys.executable, "-B", "-m", "unittest", "-q"], cwd=s.cwd,
                                              capture_output=True, text=True, timeout=120)
                row["tests_pass"] = tests.returncode == 0
            if s.purpose == "review":
                row["defects"] = [d["summary"][:160] for d in self.store.defects(s.tid)]
                row["task_status"] = self.store.task(s.tid)["status"]
            if s.purpose == "plan":
                row["requirement_status"] = self.store.requirement(s.rid)["status"]
            rows.append(row)
        return {"round": name, "wall_seconds": round(wall, 1), "sessions": rows}


def main() -> None:
    home = os.path.abspath(sys.argv[1])
    probe = Probe(home)
    results = []
    results.append(probe.round("A: one dsh alone", [probe.implementer("A-dsh")]))
    results.append(probe.round("B: three dsh at once", [probe.implementer(f"B-dsh{i}") for i in (1, 2, 3)]))
    results.append(probe.round("C: agy + codex + dsh at once",
                               [probe.planner("C-agy"), probe.reviewer("C-codex"), probe.implementer("C-dsh")]))
    dump(os.path.join(home, "results.json"), results)
    print(json.dumps(results, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
