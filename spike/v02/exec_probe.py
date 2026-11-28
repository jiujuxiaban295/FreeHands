"""Real-harness probe 3: carry out a plan from plan_probe.py the v0.2 way, with real harnesses.

  * a requirement branch cut from main; every part branches from it when its dependencies are in
  * dsh implementers run in parallel (cap 3), each in its own worktree; commits start from the
    requirement branch (the 7.3 fix); finished parts are merged into the requirement branch
  * a part marked review_first goes through codex review and dsh rework before it is merged
  * then one integration task over the requirement branch: files and checks are the union, codex
    reviews, dsh reworks in the requirement worktree, up to MAX_ROUNDS rounds

Each part runs as its own requirement in the v0.1 store (which allows one task per requirement), so
the real tools, rules and adapters are used unchanged; the part's spec is given the titles and specs
of the parts it depends on, as 5.8 says get_task would. COSTS REAL TOKENS (dsh, codex).

Run:  python3 spike/v02/exec_probe.py [--reviewer SPEC] [--model M] [--effort E] <plans.json> <key> <empty home dir>
(without --model/--effort: what a new home pins for that reviewer, gpt-6.1-terra and medium for codex)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import realrun  # noqa: E402
from realrun import SYS, Runner, Session, describe, dump, gitops  # noqa: E402
from freehands.store import owns  # noqa: E402

CAP = 3
MAX_ROUNDS = 3
git = gitops.git


def say(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def loc(tree: str) -> dict:
    files = [f for f in git(tree, "ls-files").split("\n") if f]
    lines = 0
    for f in files:
        try:
            with open(os.path.join(tree, f), encoding="utf-8", errors="replace") as fh:
                lines += sum(1 for _ in fh)
        except OSError:
            pass
    return {"files": len(files), "lines": lines}


class Exec:
    def __init__(self, plan: dict, requirement: str, home: str):
        self.plan, self.requirement, self.home = plan, requirement, home
        self.store = realrun.init_home(home)
        self.repo, self.hid = self.store.config("repo"), self.store.config("home_id")
        self.runner = Runner(home, self.store, stall=900, churn=1800, reviewer_tmp=True)  # as the scheduler since M4.5
        self.runner.install_sigint()
        self.req_branch = f"freehands/{self.hid}/R-int"
        self.req_tree = os.path.join(home, "worktrees", "impl-R-int")
        gitops.ensure_task_tree(self.repo, self.req_tree, self.req_branch, "main")
        self.parts = {p["name"]: p for p in plan["tasks"]}
        self.state = {n: "todo" for n in self.parts}  # todo | running | reviewing | merged | failed
        self.ids: dict[str, tuple[str, str]] = {}
        self.sessions: list[dict] = []
        self.events: list[str] = []

    def log(self, msg: str) -> None:
        say(msg)
        self.events.append(f"{time.strftime('%H:%M:%S')} {msg}")

    # --- store objects ---------------------------------------------------------------------------

    def make_task(self, title: str, spec: str, files: list[str], checks: list[str]) -> tuple[str, str]:
        rid = self.store.act("person", "human", "submit_requirement", text=self.requirement)["requirement_id"]
        tid = self.store.act("agy", "planner", "create_task", requirement_id=rid, title=title, spec=spec,
                             files=files, checks=checks)["task_id"]
        self.store.act("person", "human", "approve_plan", requirement_id=rid)
        self.store.act(*SYS, "start_work", task_id=tid)
        return rid, tid

    def part_spec(self, p: dict) -> str:
        deps = [self.parts[d] for d in p["depends_on"]]
        text = p["spec"]
        if deps:
            text += "\n\n--- Parts this one depends on (read only; their code is already in the repository) ---\n"
            text += "\n\n".join(f"## {d['title']}\n{d['spec']}" for d in deps)
        text += ("\n\n--- The whole plan, for orientation (other parts are built by others at the same time; "
                 "do not write their files) ---\n" + "\n".join(f"- {q['title']}: owns {', '.join(q['files'])}"
                                                            for q in self.plan["tasks"]))
        return text

    # --- sessions ---------------------------------------------------------------------------------

    def start(self, label: str, rid: str, tid: str, role: str, purpose: str, cwd: str, scope: str) -> Session:
        s = Session(label, rid, tid, role, purpose, cwd, role == "implementer")
        s.scope = scope
        s.size_before = loc(cwd)
        self.runner.start(s)
        self.log(f"start {label} ({role}/{purpose})")
        return s

    def record(self, s: Session) -> None:
        row = describe(s)
        row.update({"scope": s.scope, "code_at_start": s.size_before})
        self.sessions.append(row)
        self.log(f"done {s.label}: ok={row['ok']} {row['seconds']}s in={row['tokens_in']:,} "
                 f"(cached {row['tokens_cached']:,}) out={row['tokens_out']:,} calls={row['onto_calls']}"
                 + (f" error={row['error'][:160]}" if row["error"] else ""))

    def commit(self, tid: str, tree: str, files: list[str], base: str) -> str:
        task = self.store.task(tid)
        sha, ignored = gitops.commit_submission(tree, lambda p: owns(files, p),
                                                f"{tid} round {task['round']}: {task['pending_summary']}",
                                                task["pending_submission"], base)
        self.store.act(*SYS, "record_change", task_id=tid, sha=sha, author="dsh", ignored=ignored)
        if ignored:
            self.log(f"  {tid}: left out, outside its files: {ignored}")
        return sha

    def review_tree(self, name: str, sha: str) -> str:
        path = os.path.join(self.home, "worktrees", f"review-{name}")
        gitops.ensure_review_tree(self.repo, path, "main")
        gitops.checkout_review(path, sha)
        return path

    def review_loop(self, name: str, rid: str, tid: str, impl_tree: str, files: list[str], scope: str) -> bool:
        """v0.1's loop on one task: review, rework, review... True if approved."""
        rnd, tries = 0, 0
        while rnd <= MAX_ROUNDS:
            sha = self.store.latest_change(tid)["sha"]
            r = self.start(f"{name}-review{rnd}" + (f"-retry{tries}" if tries else ""), rid, tid, "reviewer", "review",
                           self.review_tree(name, sha), scope)
            self.runner.wait([r], on_done=self.record)
            if r.run and r.run.limited and self.store.task(tid)["status"] == "in_review" and tries < 3:
                # The account's usage limit (design 8.6): wait for it as `run --wait` would, then redo this round.
                until = r.run.resets_at or time.time() + 900
                self.log(f"  {name} review round {rnd}: the reviewer's account hit its usage limit; sleeping until "
                         f"{time.strftime('%H:%M', time.localtime(until))}")
                time.sleep(max(0.0, until - time.time()) + 30)
                tries += 1
                continue
            tries = 0
            status = self.store.task(tid)["status"]
            self.log(f"  {name} review round {rnd}: {status}; defects "
                     f"{[(d['id'], d['status']) for d in self.store.defects(tid)]}")
            if status == "accepted":
                return True
            if status != "rework" or rnd == MAX_ROUNDS:
                return False
            w = self.start(f"{name}-rework{rnd + 1}", rid, tid, "implementer", "implement", impl_tree, scope)
            self.runner.wait([w], on_done=self.record)
            if not self.store.task(tid)["pending_submission"]:
                self.log(f"  {name} rework {rnd + 1}: not submitted ({self.store.task(tid)['status']})")
                return False
            self.commit(tid, impl_tree, files, self.store.latest_change(tid)["sha"])
            rnd += 1
        return False

    # --- development phase ------------------------------------------------------------------------

    def develop(self) -> bool:
        running: dict[str, Session] = {}
        while any(v not in ("merged", "failed") for v in self.state.values()):
            for n, p in self.parts.items():
                if len(running) >= CAP:
                    break
                if self.state[n] == "todo" and all(self.state[d] == "merged" for d in p["depends_on"]):
                    rid, tid = self.make_task(p["title"], self.part_spec(p), p["files"], p["checks"])
                    self.ids[n] = (rid, tid)
                    tree = gitops.impl_path(self.home, tid)
                    gitops.ensure_task_tree(self.repo, tree, f"freehands/{self.hid}/{tid}", self.req_branch)
                    running[n] = self.start(f"dev-{n}", rid, tid, "implementer", "implement", tree, "development")
                    self.state[n] = "running"
            if not running:
                blocked = [n for n, v in self.state.items() if v == "todo"]
                self.log(f"nothing can start; blocked: {blocked}")
                return False
            done = None
            while done is None:
                for n, s in running.items():
                    s.thread.join(timeout=0.2)
                    if not s.thread.is_alive():
                        done = n
                        break
            s = running.pop(done)
            self.runner.finish(s)
            self.record(s)
            self.finish_part(done, s)
        return all(v == "merged" for v in self.state.values())

    def finish_part(self, n: str, s: Session) -> None:
        p, (rid, tid) = self.parts[n], self.ids[n]
        if not self.store.task(tid)["pending_submission"]:
            self.state[n] = "failed"
            self.log(f"  {n}: the implementer did not submit ({self.store.task(tid)['status']})")
            return
        self.commit(tid, s.cwd, p["files"], git(s.cwd, "merge-base", self.req_branch, "HEAD"))
        if p.get("review_first"):
            self.log(f"  {n} is review_first: reviewing before release")
            if not self.review_loop(n, rid, tid, s.cwd, p["files"], "review_first"):
                self.state[n] = "failed"
                return
        branch = f"freehands/{self.hid}/{tid}"
        if not gitops.ok(self.req_tree, *gitops.NO_HOOKS, "merge", "-q", "--no-ff", "--no-edit", branch):
            git(self.req_tree, "merge", "--abort", check=False)
            self.state[n] = "failed"
            self.log(f"  {n}: merging into the requirement branch CONFLICTS")
            return
        gitops.remove_task_tree(self.repo, s.cwd)
        self.state[n] = "merged"
        self.log(f"  {n} merged into the requirement branch")

    # --- integration phase ------------------------------------------------------------------------

    def integrate(self) -> dict:
        files = sorted({f for p in self.plan["tasks"] for f in p["files"]})
        checks = [c for p in self.plan["tasks"] for c in p["checks"]]
        spec = ("Integration of the whole plan: the parts below were built separately and merged; make them work "
                "together. You may change any of the plan's files.\n\n"
                + "\n\n".join(f"## {p['title']}\n{p['spec']}" for p in self.plan["tasks"]))
        rid, tid = self.make_task("整体验收", spec, files, checks)
        self.store.act("probe", "implementer", "submit_change", task_id=tid, summary="the merged parts")
        sub = self.store.task(tid)["pending_submission"]
        gitops.commit_submission(self.req_tree, lambda p: owns(files, p), f"{tid}: integration", sub,
                                 git(self.req_tree, "rev-parse", "HEAD"))  # nothing to add: an empty marker commit
        self.store.act(*SYS, "record_change", task_id=tid, sha=git(self.req_tree, "rev-parse", "HEAD"), author="system")
        self.log(f"integration task {tid}: {len(files)} files, {len(checks)} checks, code {loc(self.req_tree)}")
        accepted = self.review_loop("integration", rid, tid, self.req_tree, files, "integration")
        return {"accepted": accepted, "rounds": self.store.task(tid)["round"],
                "defects": [{"id": d["id"], "status": d["status"], "file": d["file"], "summary": d["summary"]}
                            for d in self.store.defects(tid)], "checks": len(checks), "files": len(files)}


def main() -> None:
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--reviewer", default="codex")
    p.add_argument("--model")
    p.add_argument("--effort")
    p.add_argument("plans")
    p.add_argument("key")
    p.add_argument("home")
    a = p.parse_args()
    plans, key, home = a.plans, a.key, os.path.abspath(a.home)
    realrun.SPEC["reviewer"] = a.reviewer
    from freehands import adapters
    for table, given, defaults in ((realrun.MODELS, a.model, adapters.MODELS), (realrun.EFFORTS, a.effort, adapters.EFFORTS)):
        value = given or defaults["reviewer"].get(a.reviewer)
        if value:
            table["reviewer"] = value
    data = json.load(open(plans, encoding="utf-8"))
    tries = data["results"][key]
    plan = next(t["plan"] for t in reversed(tries) if t["plan"])
    ex = Exec(plan, data["requirements"][key], home)
    say(f"plan {key}: {[(p['name'], p['depends_on'], p.get('review_first')) for p in plan['tasks']]}")
    t0 = time.time()
    developed = ex.develop()
    t_dev = time.time() - t0
    integration = ex.integrate() if developed else None
    tests = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q"] if
                           subprocess.run([sys.executable, "-c", "import pytest"], capture_output=True).returncode == 0
                           else [sys.executable, "-B", "-m", "unittest", "discover", "-q"],
                           cwd=ex.req_tree, capture_output=True, text=True, timeout=600)
    result = {"key": key, "reviewer": a.reviewer, "reviewer_model": realrun.MODELS.get("reviewer"),
              "reviewer_effort": realrun.EFFORTS.get("reviewer"), "developed": developed, "dev_wall_seconds": round(t_dev),
              "total_wall_seconds": round(time.time() - t0), "states": ex.state, "integration": integration,
              "final_code": loc(ex.req_tree), "final_tests_rc": tests.returncode,
              "final_tests_tail": (tests.stdout + tests.stderr)[-1500:], "sessions": ex.sessions, "events": ex.events}
    dump(os.path.join(home, "exec.json"), result)
    say(f"done: developed={developed} integration={integration and integration['accepted']} tests rc={tests.returncode}")


if __name__ == "__main__":
    main()
