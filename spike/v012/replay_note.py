"""S1 + S4 replay at the store and git level (no model, no tokens, no scheduler: the scheduler's steps are written
out here in the order _step_legacy/_step_plan would take them). Shaped on the api-workflow run, where
`wagtail/tests/actions/test_registry.py` was dropped twice.

    python3 spike/v012/replay_note.py

Runs the same story twice:
  today   freehands.store.Store, commit with owns() over the part's files
  v012    v012_store.V012Store, a two-round conversation first, commit without ownership, a note to the planner

Story: the person asks for a new action; the planner asks one question, the person answers, the planner makes a
plan of one part (files: actions.py) with one check drawn from the person's answer. The implementer adds the
action and also fixes tests/test_registry.py (the registry test lists every action), and, in v012, leaves a note.
The planner lets it through; the whole is reviewed and merged; the report is written. Then: is the test fix on main?
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from v012_store import V012Store  # noqa: E402
from commit_paths import hygiene  # noqa: E402

from freehands import gitops  # noqa: E402
from freehands.store import RuleError, Store, owns  # noqa: E402

H, SYS, P, I, R = ("human", "human"), ("system", "system"), ("agy", "planner"), ("dsh", "implementer"), ("codex", "reviewer")
ANSWER = "新的动作要在注册表里能查到，名字叫 publish_later。"


def g(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()


def run(v012: bool) -> dict:
    tmp = tempfile.mkdtemp(prefix="v012-replay-")
    repo = os.path.join(tmp, "repo")
    gitops.init_repo(repo, "main")
    g(repo, "config", "user.name", "spike")
    g(repo, "config", "user.email", "spike@example.invalid")
    os.makedirs(os.path.join(repo, "tests"))
    open(os.path.join(repo, "actions.py"), "w").write("ACTIONS = ['publish']\n")
    open(os.path.join(repo, "tests/test_registry.py"), "w").write("assert ACTIONS == ['publish']\n")
    g(repo, "add", "-A")
    g(repo, "commit", "-qm", "start")
    s = (V012Store if v012 else Store)(os.path.join(tmp, "fh.db"))
    out = {"refusals": []}
    rid = s.act(*H, "submit_requirement", text="加一个定时发布的动作。")["requirement_id"]
    check = "注册表里能查到 publish_later 这个动作。"
    if v012:
        # S1: round 1, the planner asks; the scheduler would exit 3 here (status `talking`)
        s.act(*P, "reply", requirement_id=rid, text="动作叫什么名字？要不要出现在注册表里？", ready=False)
        out["after_round_1"] = s.requirement(rid)["status"]
        try:  # the planner cannot plan while it is the person's turn
            s.act(*P, "create_plan", requirement_id=rid, summary="x", tasks=[])
        except RuleError as e:
            out["refusals"].append(str(e)[:80])
        s.act(*H, "say", requirement_id=rid, text=ANSWER)
        s.act(*P, "reply", requirement_id=rid, text="清楚了，我来写计划。", ready=True)
        checks = [{"text": check, "quote": "要在注册表里能查到"}, "已有的 publish 动作照旧可用。"]
    else:
        checks = [check, "已有的 publish 动作照旧可用。"]
    s.act(*P, "create_plan", requirement_id=rid, summary="加一个 publish_later 动作。",
          tasks=[{"name": "action", "title": "publish_later", "spec": "Add publish_later to ACTIONS in actions.py.",
                  "files": ["actions.py"], "checks": checks}])
    if v012:
        cid = s.checks("T-1")[0]["id"]
        try:  # rule 7: a check drawn from the person's words cannot be dropped by the planner
            s.act(*P, "drop_check", requirement_id=rid, task_id="T-1", check_id=cid, reason="too strict")
        except RuleError as e:
            out["refusals"].append(str(e)[:80])
    s.act(*H, "approve_plan", requirement_id=rid)
    # the scheduler: requirement branch and the part's worktree
    req_tree, part_tree = os.path.join(tmp, "req"), os.path.join(tmp, "part")
    g(repo, "branch", "R-1", "main")
    g(repo, "worktree", "add", "-q", req_tree, "R-1")
    g(repo, "worktree", "add", "-q", "-b", "T-1", part_tree, "R-1")
    s.act(*SYS, "start_work", task_id="T-1")
    # the implementer
    open(os.path.join(part_tree, "actions.py"), "w").write("ACTIONS = ['publish', 'publish_later']\n")
    open(os.path.join(part_tree, "tests/test_registry.py"), "w").write("assert ACTIONS == ['publish', 'publish_later']\n")
    if v012:
        s.act(*I, "leave_note", task_id="T-1", kind="ruling",
              text="tests/test_registry.py lists every action; adding one breaks it, so I changed it too.")
    s.act(*I, "submit_change", task_id="T-1", summary="add publish_later")
    t = s.task("T-1")
    base = g(part_tree, "merge-base", "R-1", "HEAD")
    allowed = (lambda p: hygiene(p, part_tree)) if v012 else (lambda p: owns(["actions.py"], p))
    sha, ignored = gitops.commit_submission(part_tree, allowed, "T-1 round 0", t["pending_submission"], base)
    rec = s.act(*SYS, "record_change", task_id="T-1", sha=sha, author="dsh", ignored=ignored)
    out["after_commit"], out["left_out"] = rec["status"], ignored
    if v012:  # the scheduler starts a planner `notes` session before the part goes on; it lets the change through
        memo = s.memos(rid)[0]["id"]
        out["ruling"] = s.act(*P, "rule_note", requirement_id=rid, task_id="T-1", memo_id=memo,
                              verdict="let_through", reason="the test must follow the registry")
    gitops.merge_into(req_tree, "T-1", "Merge T-1")
    s.act(*SYS, "merge", task_id="T-1")
    integ = s.act(*SYS, "create_integration", requirement_id=rid, sha=g(req_tree, "rev-parse", "HEAD"))["task_id"]
    s.act(*R, "finish_review", task_id=integ, verdict="approve")  # the reviewer would run the test here
    gitops.ensure_merged(repo, "R-1", "main")
    s.act(*SYS, "merge", task_id=integ)
    s.act(*P, "write_report", requirement_id=rid, text="交付了 publish_later。")
    main_test = g(repo, "show", "main:tests/test_registry.py")
    out["requirement"] = s.requirement(rid)["status"]
    out["test_fix_on_main"] = "publish_later" in main_test
    if v012:
        out["turns"] = [(x["who"], x["text"][:30]) for x in s.turns(rid)]
        out["from_person_checks"] = [c["id"] for c in s._all("SELECT id FROM checks WHERE from_person = 1")]
    s.close()
    g(repo, "worktree", "remove", "--force", req_tree)
    g(repo, "worktree", "remove", "--force", part_tree)
    shutil.rmtree(tmp)
    return out


def main() -> int:
    today, new = run(False), run(True)
    for name, out in (("today", today), ("v012", new)):
        print(f"--- {name}")
        for k, v in out.items():
            print(f"  {k}: {v}")
    ok = not today["test_fix_on_main"] and new["test_fix_on_main"] and len(new["refusals"]) == 2
    print("AS EXPECTED" if ok else "SOMETHING DIFFERED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
