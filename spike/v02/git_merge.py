"""v0.2 spike 1: the git side of a task graph, with no model.

Questions:
  G1  Disjoint file ownership: do task branches cut from the requirement branch at different times
      always merge back without conflicts, whatever order they finish in?
  G2  commit_submission's `base`: v0.1 uses merge-base(main, HEAD). What happens to a task branched
      from the requirement branch if that is kept?
  G3  Ownership that is disjoint as strings but not on disk: `pkg` (a file) vs `pkg/x.py`, and
      `Config.py` vs `config.py` on a case-insensitive file system.
  G4  Concurrent git on one repository: agents running git in their own worktrees while the main
      loop merges into the requirement worktree and adds/removes worktrees.
  G5  The integration task: rework committed in the requirement worktree with the union of files.

Run:  python3 spike/v02/git_merge.py
"""

from __future__ import annotations

import os
import random
import shutil
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from freehands import gitops  # noqa: E402
from freehands.gitops import git, ok  # noqa: E402
from freehands.store import owns  # noqa: E402

MAIN = "main"
REQ = "freehands/h/R-1"

# The example graph of design 5.8: 1 -> (2, 3, 4) -> 5
GRAPH = {
    "T-1": {"deps": [], "files": ["data.py", "api.py", "requirements.txt"]},
    "T-2": {"deps": ["T-1"], "files": ["model_a.py", "tests/test_a.py"]},
    "T-3": {"deps": ["T-1"], "files": ["model_b.py", "tests/test_b.py"]},
    "T-4": {"deps": ["T-1"], "files": ["stats/"]},
    "T-5": {"deps": ["T-2", "T-3", "T-4"], "files": ["report.py", "README.md"]},
}


def write(root: str, path: str, body: str) -> None:
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full) or root, exist_ok=True)
    with open(full, "w") as f:
        f.write(body)


def setup(tmp: str) -> tuple[str, str]:
    repo = os.path.join(tmp, "repo")
    gitops.init_repo(repo, MAIN)
    write(repo, "README.md", "# project\n")
    git(repo, "add", "-A")
    git(repo, *gitops.NO_HOOKS, "commit", "-q", "-m", "readme")
    req_tree = os.path.join(tmp, "worktrees", "impl-R-1")
    gitops.ensure_task_tree(repo, req_tree, REQ, MAIN)  # the requirement branch, cut from main
    return repo, req_tree


def merge_into_req(req_tree: str, branch: str) -> bool:
    """What the v0.2 scheduler would do: merge a task branch into the requirement branch. True = clean."""
    tip = git(req_tree, "rev-parse", branch)
    if ok(req_tree, "merge-base", "--is-ancestor", tip, "HEAD"):
        return True
    if ok(req_tree, *gitops.NO_HOOKS, "merge", "-q", "--no-ff", "--no-edit", branch):
        return True
    git(req_tree, "merge", "--abort", check=False)
    return False


def develop(repo: str, tmp: str, tid: str, base_ref: str, extra: dict | None = None,
            base_mode: str = "req") -> tuple[str, str]:
    """Cut the task branch from the requirement branch, let an 'agent' write its files (and, as agents
    do, one file it does not own), commit only owned files. Returns (worktree, branch)."""
    branch = f"freehands/h/{tid}"
    tree = os.path.join(tmp, "worktrees", f"impl-{tid}")
    gitops.ensure_task_tree(repo, tree, branch, base_ref)
    files = GRAPH[tid]["files"] if extra is None else extra["files"]
    for f in files:
        target = f + "core.py" if f.endswith("/") else f
        write(tree, target, f"# {tid} wrote {target}\n{random.random()}\n")
    write(tree, "scratch.txt", "agent notes\n")  # outside ownership: must be left out
    base = git(tree, "merge-base", MAIN if base_mode == "main" else REQ, "HEAD")
    gitops.commit_submission(tree, lambda p: owns(files, p), f"{tid}: work", f"sub-{tid}", base)
    return tree, branch


def g1(trials: int = 40) -> None:
    conflicts = 0
    for trial in range(trials):
        tmp = tempfile.mkdtemp(prefix="fh-g1-")
        try:
            repo, req_tree = setup(tmp)
            merged: set[str] = set()
            running: dict[str, tuple[str, str]] = {}
            rng = random.Random(trial)
            while len(merged) < len(GRAPH):
                for tid, node in GRAPH.items():  # start everything whose deps are merged
                    if tid not in merged and tid not in running and all(d in merged for d in node["deps"]):
                        running[tid] = develop(repo, tmp, tid, REQ)
                tid = rng.choice(sorted(running))  # some task finishes, in random order
                tree, branch = running.pop(tid)
                if not merge_into_req(req_tree, branch):
                    conflicts += 1
                gitops.remove_task_tree(repo, tree)
                merged.add(tid)
            files = set(git(req_tree, "ls-files").split())
            want = {"README.md", "data.py", "api.py", "requirements.txt", "model_a.py", "tests/test_a.py",
                    "model_b.py", "tests/test_b.py", "stats/core.py", "report.py", "README.md", ".gitignore"}
            assert files == want, files ^ want
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"G1 disjoint ownership, {trials} random finishing orders: {conflicts} conflicts; "
          f"requirement branch has exactly the owned files every time")


def g2() -> None:
    tmp = tempfile.mkdtemp(prefix="fh-g2-")
    try:
        repo, req_tree = setup(tmp)
        tree, branch = develop(repo, tmp, "T-1", REQ)
        merge_into_req(req_tree, branch)
        for mode in ("main", "req"):
            tid = "T-2"
            t2_tree, t2_branch = develop(repo, tmp, tid, REQ, base_mode=mode)
            has_t1 = ok(repo, "merge-base", "--is-ancestor", git(repo, "rev-parse", REQ), t2_branch)
            at_commit = git(repo, "ls-tree", "-r", "--name-only", t2_branch).split()
            print(f"G2 base=merge-base({mode}, HEAD): T-2 branch contains the requirement branch: {has_t1}; "
                  f"T-2's commit has api.py (T-1's code): {'api.py' in at_commit}")
            gitops.remove_task_tree(repo, t2_tree)
            git(repo, "branch", "-D", t2_branch)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def g3() -> None:
    # (a) a file in one task, a directory with the same name in another
    tmp = tempfile.mkdtemp(prefix="fh-g3-")
    try:
        repo, req_tree = setup(tmp)
        a = develop(repo, tmp, "T-A", REQ, extra={"files": ["pkg"]})
        b = develop(repo, tmp, "T-B", REQ, extra={"files": ["pkg/x.py"]})
        r1 = merge_into_req(req_tree, a[1])
        r2 = merge_into_req(req_tree, b[1])
        print(f"G3a `pkg` (file) vs `pkg/x.py`: disjoint by the v0.2 string rule; merges clean: {r1}, {r2}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # (b) case: does this file system fold case?
    tmp = tempfile.mkdtemp(prefix="fh-g3b-")
    try:
        write(tmp, "Probe", "x")
        folds = os.path.exists(os.path.join(tmp, "probe"))
        repo, req_tree = setup(tmp)
        a_tree, a_branch = develop(repo, tmp, "T-A", REQ, extra={"files": ["Config.py"]})
        merge_into_req(req_tree, a_branch)
        b_branch = "freehands/h/T-B"
        b_tree = os.path.join(tmp, "worktrees", "impl-T-B")
        gitops.ensure_task_tree(repo, b_tree, b_branch, REQ)
        write(b_tree, "config.py", "# T-B's own file\n")
        changed = gitops.changed_paths(b_tree)
        sha, ignored = gitops.commit_submission(b_tree, lambda p: owns(["config.py"], p), "T-B", "sub-b",
                                                git(b_tree, "merge-base", REQ, "HEAD"))
        committed = git(b_tree, "show", "--name-only", "--format=", sha).split()
        print(f"G3b case-insensitive FS: {folds}. `Config.py` (T-A) vs `config.py` (T-B): git sees {changed} "
              f"changed; T-B's commit holds {committed or 'nothing'}; left out: {ignored}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def g4(seconds: float = 8.0) -> None:
    tmp = tempfile.mkdtemp(prefix="fh-g4-")
    errors: list[str] = []
    counts = {"agent commits": 0, "merges": 0, "worktree add/remove": 0}
    stop = threading.Event()
    try:
        repo, req_tree = setup(tmp)
        trees = []
        for i in range(3):
            branch, tree = f"freehands/h/A-{i}", os.path.join(tmp, "worktrees", f"impl-A-{i}")
            gitops.ensure_task_tree(repo, tree, branch, REQ)
            trees.append((tree, branch))

        def agent(tree: str, i: int) -> None:  # an agent that ignores "do not use git"
            n = 0
            while not stop.is_set():
                n += 1
                write(tree, f"a{i}.py", f"{n}\n")
                for cmd in (["add", "-A"], ["commit", "-q", "-m", f"wip {n}"], ["gc", "--auto", "-q"]):
                    proc = gitops.subprocess.run(["git", "-C", tree, *gitops.NO_HOOKS, *cmd],
                                                 capture_output=True, text=True, env=gitops._env())
                    if proc.returncode:
                        errors.append(f"agent {i} {cmd[0]}: {proc.stderr.strip()[:120]}")
                counts["agent commits"] += 1

        def main_loop() -> None:  # the scheduler: merge, add and remove worktrees, read fingerprints
            k = 0
            while not stop.is_set():
                k += 1
                try:
                    tree, branch = develop(repo, tmp, f"M-{k}", REQ, extra={"files": [f"m{k}.py"]})
                    if not merge_into_req(req_tree, branch):
                        errors.append(f"merge M-{k} conflicted")
                    counts["merges"] += 1
                    gitops.remove_task_tree(repo, tree)
                    counts["worktree add/remove"] += 1
                    for t, _ in trees:
                        gitops.tree_state(t)
                except gitops.GitError as failure:
                    errors.append(f"main: {failure} | {failure.detail[-160:]}")

        threads = [threading.Thread(target=agent, args=(t, i)) for i, (t, _) in enumerate(trees)]
        threads.append(threading.Thread(target=main_loop))
        for t in threads:
            t.start()
        stop.wait(seconds)
        stop.set()
        for t in threads:
            t.join()
        print(f"G4 concurrent git for {seconds:.0f}s: {counts}; errors: {len(errors)}")
        for e in errors[:8]:
            print("     ", e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def g5() -> None:
    tmp = tempfile.mkdtemp(prefix="fh-g5-")
    try:
        repo, req_tree = setup(tmp)
        union: list[str] = []
        for tid in ("T-1", "T-2", "T-3", "T-4", "T-5"):
            tree, branch = develop(repo, tmp, tid, REQ)
            merge_into_req(req_tree, branch)
            gitops.remove_task_tree(repo, tree)
            union += GRAPH[tid]["files"]
        first = git(req_tree, "rev-parse", "HEAD")  # registered as the integration task's first change
        write(req_tree, "api.py", "# fixed interface\n")
        write(req_tree, "model_b.py", "# caller updated\n")
        write(req_tree, "stats/new_helper.py", "# under an owned directory\n")
        write(req_tree, "scratch.txt", "notes\n")
        sha, ignored = gitops.commit_submission(req_tree, lambda p: owns(union, p), "integration round 1",
                                                "sub-int-1", first)
        committed = sorted(git(req_tree, "show", "--name-only", "--format=", sha).split())
        print(f"G5 integration rework in the requirement worktree: committed {committed}; left out {ignored}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    g1()
    g2()
    g3()
    g4()
    g5()
