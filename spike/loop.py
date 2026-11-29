"""Feasibility spike: three harnesses finish a task by reading and writing shared objects only.

    python3 loop.py seeded WORKDIR        a buggy first version is planted, so the rework loop must run
    python3 loop.py full WORKDIR          from one paragraph of human requirement to merged code
    python3 loop.py seeded-hitl WORKDIR   as `seeded`, but a question for a human is open from the start
    python3 loop.py answer WORKDIR Q-1 CHOICE [--note TEXT] [--check TEXT]
                                          write a person's answer into the store, exactly as typed
    python3 loop.py resume WORKDIR        a new scheduler process picks the task up where it stands

Stopping and resuming. The scheduler keeps nothing in memory that matters: which step comes next
is read from task.status every time. So the chain can stop at any point (a human is needed, or
the process dies) and a new process carries on. Exit code 3 means "waiting for a human".

Roles      agy = planner (talks to the human), dsh = implementer, codex = reviewer.
Scheduler  looks only at task.status and starts the harness that status calls for. It never
           passes one agent's words to another: every prompt below is fixed text, and every
           session starts fresh, so whatever an agent knows it read from the store.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from adapters import Run, run_acp, run_codex, run_dsh
from onto.store import RuleError, Store

SCHEDULER = ("scheduler", "system")
MAX_STEPS = 12
MAX_STALLS = 2  # sessions in a row that end without moving the task

IMPLEMENTER = (
    "You are the implementer agent `dsh` in a multi-agent workflow. Nobody will send you instructions in "
    "prose: all task state lives behind the `onto` MCP tools. Call get_task first; it returns your task, "
    "the files it owns, its acceptance checks, and any open defects a reviewer filed. Work in the current "
    "directory, only in the task's files, with the Python standard library; run tests with "
    "`python3 -m unittest -q`. If there are open defects, fix each one and call mark_fixed for it. When "
    "every acceptance check holds, call submit_change with a one-sentence summary. If get_task returns "
    "human_answers, they are a person's exact words: follow them. Files may already hold unfinished work "
    "from an earlier session; continue from it. Do not use git: the system commits for you. Do not ask "
    "questions."
)
REVIEWER = (
    "You are the reviewer agent `codex` in a multi-agent workflow. Nobody will send you instructions in "
    "prose: all task state lives behind the `onto` MCP tools. Call get_task first. The current directory "
    "holds the change under review; you cannot edit it. Judge it against every acceptance check: read the "
    "code, run `python3 -B -m unittest -q`, and probe edge cases yourself with `python3 -B -c`. For each "
    "defect whose status is `fixed`, call verify_fix. For each acceptance check the change violates, call "
    "report_defect citing that check's id. If get_task returns human_answers, they are a person's exact "
    "words: follow them. Then call finish_review with `approve` or `request_changes`. Do not ask questions."
)
PLANNER = (
    "You are the planner agent in a multi-agent workflow, and the only one who talks to the human. Turn "
    "the human's requirement below into exactly one task by calling the `onto` MCP tool create_task. "
    "Write a spec an implementer can follow without seeing this message, list the files the task owns, "
    "and write acceptance checks that a reviewer can test one by one: one observable behaviour each, "
    "including the error cases. The project is a new, empty Python repository, so there is nothing to "
    "inspect: do not run shell commands, do not write code and do not create files. Reply with the task "
    "id only.\n\n"
    "Human requirement:\n"
)
REPORTER = (
    "You are the planner agent, and the only one who talks to the human. The task is merged. Call the "
    "`onto` MCP tool get_task, read the task's files in the current directory, and write the delivery "
    "report for the human in Chinese, at most six lines: what was delivered, whether each acceptance "
    "check is covered by the code, and anything the human still has to decide. Do not change any file."
)
REQUIREMENT = (
    "我需要一个分页工具模块 pager.py：给定一个列表、页码和每页条数，返回这一页的内容；再提供一个计算总页数的函数。"
    "页码从 1 开始。参数不合法时要报错而不是悄悄返回空结果。要有单元测试，只用 Python 标准库。"
)

SEED_TASK = {
    "title": "Pagination helpers in pager.py",
    "spec": ("Provide paginate(items, page, size) and page_count(total, size) in pager.py, with unit tests "
             "in test_pager.py. Pages are 1-based. Python standard library only."),
    "files": ["pager.py", "test_pager.py"],
    "checks": [
        "paginate(items, page, size) returns the items of 1-based page `page`, `size` items per page, in order.",
        "The last page may be shorter than `size`; a page past the end returns an empty list.",
        "paginate raises ValueError when page < 1 or size < 1.",
        "page_count(total, size) returns the number of pages needed (ceiling division), 0 when total is 0, "
        "and raises ValueError when size < 1 or total < 0.",
        "test_pager.py has at least one test for each check above, and `python3 -m unittest -q` passes.",
    ],
}
SEED_PAGER = '''def paginate(items, page, size):
    start = (page - 1) * size
    return items[start:start + size]


def page_count(total, size):
    return total // size
'''
SEED_TESTS = '''import unittest

from pager import page_count, paginate


class PagerTest(unittest.TestCase):
    def test_first_page(self):
        self.assertEqual(paginate([1, 2, 3, 4], 1, 2), [1, 2])

    def test_page_count_even(self):
        self.assertEqual(page_count(4, 2), 2)


if __name__ == "__main__":
    unittest.main()
'''


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True, text=True).stdout.strip()


def layout(work: str) -> dict:
    paths = {k: os.path.join(work, k) for k in ("repo", "impl", "review", "raw")}
    paths["db"] = os.path.join(work, "onto.db")
    return paths


def setup(work: str) -> dict:
    """One repository, a worktree for the implementer's branch, a detached worktree for review."""
    os.makedirs(work, exist_ok=False)
    paths = layout(work)
    os.makedirs(paths["repo"])
    os.makedirs(paths["raw"])
    git(paths["repo"], "init", "-q", "-b", "main")
    git(paths["repo"], "config", "user.name", "onto-scheduler")
    git(paths["repo"], "config", "user.email", "scheduler@example.invalid")
    with open(os.path.join(paths["repo"], ".gitignore"), "w") as f:
        f.write("__pycache__/\n")
    git(paths["repo"], "add", "-A")
    git(paths["repo"], "commit", "-q", "-m", "empty project")
    git(paths["repo"], "worktree", "add", "-q", "-b", "impl", paths["impl"])
    git(paths["repo"], "worktree", "add", "-q", "--detach", paths["review"])
    return paths


def env_for(paths: dict, agent: str, role: str, task_id: str = "") -> dict:
    env = {"ONTO_DB": paths["db"], "ONTO_AGENT": agent, "ONTO_ROLE": role, "ONTO_TASK": task_id}
    if os.environ.get("SPIKE_KILL_AT"):  # crash test: see _test_kill in onto/mcp_server.py
        env.update(ONTO_TEST_KILL=os.environ["SPIKE_KILL_AT"], ONTO_TEST_KILL_PGID=str(os.getpgrp()))
    return env


def commit(paths: dict, message: str) -> str:
    git(paths["impl"], "add", "-A")
    git(paths["impl"], "commit", "-q", "--allow-empty", "-m", message)
    return git(paths["impl"], "rev-parse", "HEAD")


def show(label: str, run: Run) -> None:
    print(f"  [{label}] {run.harness}: {'ok' if run.ok else 'FAILED'} in {run.seconds:.0f}s, "
          f"{run.tokens_in:,} in / {run.tokens_out:,} out tokens, onto calls: {', '.join(run.onto_calls()) or 'none'}"
          + (f"\n      error: {run.error}" if run.error else ""), flush=True)


def drive(store: Store, paths: dict, task_id: str, runs: list) -> None:
    """Move the task forward by status until it is merged or waiting for a human."""
    stalls = 0
    for step in range(1, MAX_STEPS + 1):
        status = store.status(task_id)
        print(f"step {step}: task {task_id} is `{status}`", flush=True)
        if status == "todo":
            store.act(*SCHEDULER, "start_work", task_id=task_id)
        elif status in ("in_progress", "rework") and store.pending_summary(task_id):
            # The implementer had declared its work done, then the scheduler died before committing.
            sha = commit(paths, f"{task_id}: {status} by dsh (recovered)")
            store.act(*SCHEDULER, "record_change", task_id=task_id, sha=sha, author="dsh")
            print("  recovered a change that was submitted but never committed")
        elif status in ("in_progress", "rework"):
            run = run_dsh(paths["impl"], env_for(paths, "dsh", "implementer", task_id), IMPLEMENTER,
                          patch_path=os.path.join(paths["raw"], "dsh.patch.yml"),
                          raw=os.path.join(paths["raw"], f"p{os.getpid()}-step{step}-dsh.jsonl"))
            runs.append((status, run))
            show("implement" if status == "in_progress" else "rework", run)
            try:
                sha = commit(paths, f"{task_id}: {status} by dsh")
                store.act(*SCHEDULER, "record_change", task_id=task_id, sha=sha, author="dsh")
                stalls = 0
            except RuleError as refusal:
                stalls += 1
                print(f"  not sent to review: {refusal}")
        elif status == "in_review":
            sha = store.act(*SCHEDULER, "get_task", task_id=task_id)["latest_change"]["sha"]
            git(paths["review"], "checkout", "-q", "--detach", sha)
            run = run_codex(paths["review"], env_for(paths, "codex", "reviewer", task_id), REVIEWER,
                            raw=os.path.join(paths["raw"], f"p{os.getpid()}-step{step}-codex.jsonl"))
            runs.append((status, run))
            show("review", run)
            stalls = stalls + 1 if store.status(task_id) == "in_review" else 0
        elif status == "accepted":
            git(paths["repo"], "merge", "-q", "--ff-only", "impl")
            store.act(*SCHEDULER, "merge", task_id=task_id)
        elif status == "escalated":
            for d in store.decisions():
                if d["status"] == "open":
                    print(f"  WAITING FOR A HUMAN — {d['id']} raised by {d['raised_by']}: {d['question']}")
                    for i, option in enumerate(json.loads(d["options"])):
                        print(f"      [{i}] {option}")
            return
        else:  # merged or aborted
            return
        if stalls >= MAX_STALLS:
            print(f"  {stalls} sessions made no progress; stopping for a human")
            return
    print("  step limit reached")


def report(store: Store, paths: dict, task_id: str, runs: list, started: float) -> None:
    events = store.events()
    print("\n=== timeline (every action taken on the store) ===")
    for e in events:
        detail = json.loads(e["detail"])
        if e["action"] == "get_task":
            continue
        args = {k: v for k, v in detail.get("args", {}).items() if k not in ("task_id", "spec", "checks", "sha")}
        line = f"{e['n']:>3} {e['actor']:<10} {e['action']:<14} {'ok     ' if e['ok'] else 'REFUSED'} "
        line += json.dumps(args, ensure_ascii=False)[:150]
        if not e["ok"]:
            line += f"\n      -> {detail['refused'][:200]}"
        print(line)
    defects = store._all("SELECT id, check_id, file, summary, status, failed_fixes FROM defects ORDER BY id")
    print("\n=== defects ===")
    for d in defects:
        print(f"  {d['id']} [{d['status']}] cites {d['check_id']} in {d['file']}: {d['summary'][:150]}")
    print("\n=== outcome ===")
    task = store._task(task_id)
    print(f"  final status: {task['status']} | review rounds: {task['round'] + 1} | defects filed: {len(defects)} | "
          f"refused actions: {sum(1 for e in events if not e['ok'])} | decisions raised for a human: {len(store.decisions())}")
    print(f"  sessions in this process: {len(runs)} | wall time of this process: {time.time() - started:.0f}s | "
          f"tokens in/out: {sum(r.tokens_in for _, r in runs):,} / {sum(r.tokens_out for _, r in runs):,}")
    if task["status"] == "merged":
        test = subprocess.run([sys.executable, "-B", "-m", "unittest", "-q"], cwd=paths["repo"],
                              capture_output=True, text=True)
        print(f"  tests on main after merge: {'pass' if test.returncode == 0 else 'FAIL'} "
              f"({test.stderr.strip().splitlines()[-1] if test.stderr.strip() else ''})")


def answer(work: str, argv: list[str]) -> int:
    """A person's answer goes straight into the store. No model reads or rewrites it on the way."""
    decision_id, choice, rest = argv[0], int(argv[1]), argv[2:]
    note = rest[rest.index("--note") + 1] if "--note" in rest else ""
    check = rest[rest.index("--check") + 1] if "--check" in rest else ""
    store = Store(layout(work)["db"])
    result = store.act("human", "human", "answer_decision", decision_id=decision_id, choice=choice,
                       note=note, new_check=check)
    print("answer stored:", json.dumps(result, ensure_ascii=False))
    return 0


def main() -> int:
    scenario, work = sys.argv[1], os.path.abspath(sys.argv[2])
    if os.environ.get("SPIKE_OWN_GROUP"):
        os.setpgrp()  # so a test can kill this process and every harness it started in one go
    if scenario == "answer":
        return answer(work, sys.argv[3:])
    paths = layout(work) if scenario == "resume" else setup(work)
    store = Store(paths["db"])
    runs: list = []
    started = time.time()
    print(f"scheduler process {os.getpid()} started ({scenario})", flush=True)

    if scenario == "resume":
        task_id = store.last_task()
        print(f"resuming {task_id}: found it `{store.status(task_id)}` in the store")
    elif scenario in ("seeded", "seeded-hitl"):
        task_id = store.act("hand-written", "planner", "create_task", **SEED_TASK)["task_id"]
        store.act(*SCHEDULER, "start_work", task_id=task_id)
        for name, body in (("pager.py", SEED_PAGER), ("test_pager.py", SEED_TESTS)):
            with open(os.path.join(paths["impl"], name), "w") as f:
                f.write(body)
        store.act("seed", "implementer", "submit_change", task_id=task_id, summary="First version of the pager helpers.")
        store.act(*SCHEDULER, "record_change", task_id=task_id, sha=commit(paths, f"{task_id}: seeded first version"),
                  author="seed")
        print(f"seeded {task_id} with a planted buggy first version; starting at review")
        if scenario == "seeded-hitl":
            # Scripted, so the test does not depend on a model deciding to ask: the point under test
            # is what happens after a question is open, not whether one gets raised.
            store.act("seed", "implementer", "escalate", task_id=task_id,
                      question="Callers need to tell pager errors apart from other ValueErrors. Should the "
                               "error messages carry a fixed code?",
                      options=["yes, the human will give the code", "no, plain messages are fine"])
    else:
        print("step 0: human requirement goes to the planner")
        run = run_acp(["agy", "acp"], paths["repo"], env_for(paths, "agy", "planner"), PLANNER + REQUIREMENT,
                      raw=os.path.join(paths["raw"], "step0-agy.jsonl"))
        runs.append(("plan", run))
        show("plan", run)
        created = [json.loads(e["detail"]) for e in store.events() if e["action"] == "create_task" and e["ok"]]
        if not created:
            print("planner created no task; stopping")
            return 1
        task_id = created[-1]["result"]["task_id"]
        plan = store.act(*SCHEDULER, "get_task", task_id=task_id)
        print(f"  planner created {task_id}: {plan['task']['title']} | files {plan['task']['files']}")
        for check in plan["acceptance_checks"]:
            print(f"    {check['id']}: {check['text']}")

    drive(store, paths, task_id, runs)

    if scenario == "full" and store.status(task_id) == "merged":
        run = run_acp(["agy", "acp"], paths["repo"], env_for(paths, "agy", "planner", task_id), REPORTER,
                      raw=os.path.join(paths["raw"], "final-agy.jsonl"))
        runs.append(("report", run))
        show("report", run)
        print("\n=== delivery report from the planner to the human ===\n" + run.text)

    report(store, paths, task_id, runs, started)
    return 3 if store.status(task_id) == "escalated" else 0


if __name__ == "__main__":
    sys.exit(main())
