"""S3: the commit path without file lists. No model, no tokens; real git through freehands/gitops.py.

    python3 spike/v012/commit_paths.py

Cases (each on a fresh throwaway repository):
  A  today: a part owns `app.py`; its implementer also fixes `tests/test_registry.py`. commit_submission with the
     owns() rule leaves that file out, silently (D1, as in the api-workflow run).
  B  no ownership: the same submission committed with every changed path, minus a hygiene filter (caches, files
     over 1 MB). The test fix is in the commit; the junk is not.
  C  two parts built in parallel change the same file in different places: merging both into the requirement
     branch (gitops.merge_into, as _step_plan does) succeeds; git merges the hunks.
  D  two parts change the same lines: today the second merge_into raises GitError (the scheduler turns that into
     a question to the person). Proposed: merge the requirement branch into the second part's own worktree
     (merge_main_into with the requirement branch in place of main), an implementer resolves, commit_merge with
     every path allowed, then merge_into succeeds and both parts' intent is in the requirement branch.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from freehands import gitops  # noqa: E402
from freehands.store import owns  # noqa: E402

JUNK = ("__pycache__/", ".pytest_cache/", ".DS_Store", ".coverage")


def hygiene(path: str, tree: str) -> bool:
    """What a commit without ownership still leaves out: caches and big files (proposal, not tuned)."""
    if any(j in path for j in JUNK) or path.endswith((".pyc", ".log")):
        return False
    full = os.path.join(tree, path)
    return not (os.path.isfile(full) and os.path.getsize(full) > 1 << 20)


def g(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()


def repo() -> str:
    path = tempfile.mkdtemp(prefix="v012-commit-")
    gitops.init_repo(path, "main")
    for k, v in (("user.name", "spike"), ("user.email", "spike@example.invalid")):
        g(path, "config", k, v)
    os.makedirs(os.path.join(path, "tests"))
    with open(os.path.join(path, "app.py"), "w") as f:
        f.write("".join(f"line {i}\n" for i in range(1, 21)))
    with open(os.path.join(path, "tests/test_registry.py"), "w") as f:
        f.write("EXPECTED = ['a', 'b']\n")
    g(path, "add", "-A")
    g(path, "commit", "-qm", "start")
    return path


def write(tree, path, text):
    os.makedirs(os.path.dirname(os.path.join(tree, path)) or tree, exist_ok=True)
    with open(os.path.join(tree, path), "w") as f:
        f.write(text)


def edit_line(tree, n, text):
    p = os.path.join(tree, "app.py")
    lines = open(p).read().splitlines(keepends=True)
    lines[n - 1] = text + "\n"
    open(p, "w").write("".join(lines))


def submission(tree):
    edit_line(tree, 3, "line 3 changed by the part")
    write(tree, "tests/test_registry.py", "EXPECTED = ['a', 'b', 'c']\n")  # the test the change broke, fixed
    write(tree, "__pycache__/app.cpython-312.pyc", "junk")
    write(tree, "scratch.log", "debug output\n")


def changed_in(tree, sha):
    return sorted(g(tree, "show", "--name-only", "--format=", sha).split())


def main() -> int:
    ok = True
    # A
    r = repo()
    submission(r)
    base = g(r, "rev-parse", "HEAD")
    sha, ignored = gitops.commit_submission(r, lambda p: owns(["app.py"], p), "T-1 round 0", "T-1.0.a", base)
    print("A today (owns app.py):  committed", changed_in(r, sha), " left out", sorted(ignored))
    ok &= "tests/test_registry.py" in ignored
    shutil.rmtree(r)
    # B
    r = repo()
    submission(r)
    base = g(r, "rev-parse", "HEAD")
    sha, ignored = gitops.commit_submission(r, lambda p: hygiene(p, r), "T-1 round 0", "T-1.0.b", base)
    print("B no ownership:         committed", changed_in(r, sha), " left out", sorted(ignored))
    ok &= "tests/test_registry.py" in changed_in(r, sha) and not any("pycache" in p for p in changed_in(r, sha))
    shutil.rmtree(r)
    # C and D: a requirement branch, two part branches, worktrees as the scheduler makes them
    for case, (n1, n2) in (("C", (3, 17)), ("D", (3, 3))):
        r = repo()
        req = os.path.join(r + "-wt", "req")
        p1 = os.path.join(r + "-wt", "p1")
        p2 = os.path.join(r + "-wt", "p2")
        g(r, "branch", "R-1", "main")
        g(r, "worktree", "add", "-q", req, "R-1")
        for tree, br in ((p1, "T-1"), (p2, "T-2")):
            g(r, "worktree", "add", "-q", "-b", br, tree, "R-1")
        edit_line(p1, n1, "part 1 was here")
        gitops.commit_submission(p1, lambda p: hygiene(p, p1), "T-1", "T-1.0.x", g(p1, "rev-parse", "HEAD"))
        edit_line(p2, n2, "part 2 was here")
        gitops.commit_submission(p2, lambda p: hygiene(p, p2), "T-2", "T-2.0.x", g(p2, "rev-parse", "HEAD"))
        gitops.merge_into(req, "T-1", "Merge T-1")
        try:
            gitops.merge_into(req, "T-2", "Merge T-2")
            text = open(os.path.join(req, "app.py")).read()
            print(f"{case} same file, lines {n1} and {n2}: merged cleanly; both edits in:",
                  "part 1 was here" in text and "part 2 was here" in text)
            ok &= case == "C"
        except gitops.GitError as conflict:
            print(f"{case} same file, lines {n1} and {n2}: today merge_into raises: {conflict}")
            # Proposed: the part takes the requirement branch in, in its own worktree, and resolves there.
            tip, conflicted = gitops.merge_main_into(p2, "R-1", "Merge R-1 into T-2")
            print(f"   proposed: R-1 merged into T-2's worktree, conflicted: {conflicted}")
            # what a resolver session would write: R-1's file with both parts' intent on line 3
            write(p2, "app.py", g(p2, "show", "R-1:app.py") + "\n")
            edit_line(p2, 3, "part 1 was here; part 2 was here")
            left = gitops.conflict_markers(p2, conflicted)
            sha, out = gitops.commit_merge(p2, lambda p: True, "T-2: resolved", "T-2.1.y")
            gitops.merge_into(req, "T-2", "Merge T-2")
            final = open(os.path.join(req, "app.py")).read()
            print(f"   markers left {left}; commit_merge {sha[:8]} (parents: "
                  f"{len(g(p2, 'log', '-1', '--format=%P').split())}); then merge_into R-1 ok;"
                  f" R-1 line 3 = {final.splitlines()[2]!r}")
            ok &= case == "D" and "part 1 was here; part 2 was here" in final
        shutil.rmtree(r + "-wt")
        g(r, "worktree", "prune")
        shutil.rmtree(r)
    print("ALL AS EXPECTED" if ok else "SOMETHING DIFFERED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
