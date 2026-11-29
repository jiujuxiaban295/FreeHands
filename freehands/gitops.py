"""Git, done only by the scheduler. Every operation is written as "make sure it is so", so
running it again after a crash is harmless.

Layout under the FreeHands home directory:

    repo                    the project repository (given at init, or created empty)
    worktrees/review        the reviewer's (and planner's) worktree, detached, read only to agents
    worktrees/impl-<task>   one implementer worktree per task, on that task's branch

One worktree per task means no task's uncommitted work is ever touched while another task
runs. Branches are named freehands/<home id>/<task id>, so two homes on one repository never
pick up each other's branches.

The scheduler commits as itself, never under the user's identity, hooks or signing setup, and
never writes the user's git configuration.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import stat
import subprocess

TRAILER = "FreeHands-Submission"
IDENTITY = {"GIT_AUTHOR_NAME": "freehands", "GIT_AUTHOR_EMAIL": "freehands@example.invalid",
            "GIT_COMMITTER_NAME": "freehands", "GIT_COMMITTER_EMAIL": "freehands@example.invalid"}
NO_HOOKS = ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


class GitError(Exception):
    """A git step failed. `str()` is a short line for anyone; `detail` holds git's full output for the person."""

    def __init__(self, summary: str, detail: str = ""):
        super().__init__(summary)
        self.detail = detail


# While git writes the user's own checkout, a signal must not kill it half way (it would leave
# index.lock and a half-moved tree there). Signal handlers check this and defer.
CRITICAL = {"depth": 0, "deferred": None}


@contextlib.contextmanager
def critical():
    CRITICAL["depth"] += 1
    try:
        yield
    finally:
        CRITICAL["depth"] -= 1
    if CRITICAL["depth"] == 0 and CRITICAL["deferred"] is not None:
        code, CRITICAL["deferred"] = CRITICAL["deferred"], None
        raise SystemExit(code)


def _env() -> dict:
    return {**os.environ, **IDENTITY}


def git(cwd: str, *args: str, check: bool = True, strip: bool = True) -> str:
    proc = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, env=_env())
    if check and proc.returncode != 0:
        verb = next((a for a in args if not a.startswith("-") and "=" not in a), "?")
        raise GitError(f"git {verb} failed in {os.path.basename(cwd.rstrip('/'))}",
                       f"git {' '.join(args)}\n{proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip() if strip else proc.stdout


def ok(cwd: str, *args: str) -> bool:
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, env=_env()).returncode == 0


def branch_name(home_id: str, task_id: str) -> str:
    return f"freehands/{home_id}/{task_id}" if home_id else f"freehands/{task_id}"


def impl_path(home: str, task_id: str) -> str:
    return os.path.join(home, "worktrees", f"impl-{task_id}")


def init_repo(path: str, main: str = "main") -> None:
    """A new, empty repository with one commit, so branches have something to start from.
    Running it again on a repository it already made is harmless."""
    os.makedirs(path, exist_ok=True)
    if os.path.exists(os.path.join(path, ".git")) and ok(path, "rev-parse", "--verify", "--quiet", "HEAD"):
        return
    git(path, "init", "-q", "-b", main)
    with open(os.path.join(path, ".gitignore"), "w") as f:
        f.write("__pycache__/\n*.pyc\n")
    git(path, "add", "-A")
    git(path, *NO_HOOKS, "commit", "-q", "-m", "empty project")


def current_branch(repo: str) -> str:
    """The checked-out branch, or "" on a detached HEAD."""
    return git(repo, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)


def _rmtree(path: str) -> None:
    """Remove a directory even if an agent left read-only parts in it. Links are never followed:
    only FreeHands' own directories get their modes changed, never what a link points to."""
    def retry(func, target, _exc):
        try:
            os.chmod(os.path.dirname(target), stat.S_IRWXU)  # a directory inside the tree being removed
            if not os.path.islink(target) and os.path.isdir(target):
                os.chmod(target, stat.S_IRWXU)
            func(target)
        except OSError as failure:
            # The summary names no path: paths in a worktree are chosen by an agent.
            raise GitError(f"cannot remove the worktree {os.path.basename(path)}", f"{target}: {failure}") from None
    shutil.rmtree(path, onexc=retry)


def remove_dir(path: str) -> None:
    """Best effort: remove a directory FreeHands made for itself (a session's temp directory), if any."""
    try:
        if os.path.islink(path):
            os.unlink(path)  # never what it points to
        elif os.path.lexists(path):
            _rmtree(path)
    except (OSError, GitError):
        pass


def _add_worktree(repo: str, path: str, *args: str) -> None:
    if os.path.exists(os.path.join(path, ".git")):
        return
    if os.path.exists(path):  # a directory left from a worktree add that died half way
        _rmtree(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    git(repo, "worktree", "prune")
    git(repo, "worktree", "add", "-q", *args)


def ensure_review_tree(repo: str, review: str, main: str) -> None:
    _add_worktree(repo, review, "--detach", review, main)


def ensure_task_tree(repo: str, path: str, branch: str, main: str) -> None:
    """The task's own worktree exists and is on the task's branch, which starts from `main`.
    An existing worktree is never touched, so a crashed session's half-done work survives."""
    if not ok(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"):
        git(repo, "branch", branch, main)
    _add_worktree(repo, path, path, branch)
    if current_branch(path) != branch:
        raise GitError(f"the worktree {path} is not on {branch}; it was changed outside FreeHands")


def remove_task_tree(repo: str, path: str) -> None:
    if os.path.exists(path):
        git(repo, "worktree", "remove", "--force", path, check=False)
        if os.path.exists(path):
            _rmtree(path)
        git(repo, "worktree", "prune", check=False)


def clear_stale_lock(worktree: str) -> None:
    """A git process killed with the scheduler leaves index.lock behind, and every later git command
    in that worktree fails. Only called on FreeHands' own worktrees, while the scheduler lock is held,
    so no other git process of ours can be running there."""
    if not os.path.exists(os.path.join(worktree, ".git")):
        return
    lock = os.path.join(git(worktree, "rev-parse", "--absolute-git-dir"), "index.lock")
    if os.path.exists(lock):
        try:
            os.unlink(lock)
        except OSError as failure:
            raise GitError(f"cannot remove a stale lock in {os.path.basename(worktree)}", str(failure)) from None


def changed_paths(cwd: str) -> list[str]:
    out = git(cwd, "status", "--porcelain", "-z", "--untracked-files=all", strip=False)
    paths, entries = [], out.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        if not entry:
            i += 1
            continue
        status, path = entry[:2], entry[3:]
        paths.append(path)
        if "R" in status or "C" in status:  # a rename carries its old path as the next entry
            i += 1
        i += 1
    return paths


SMALL_FILE = 1 << 20  # untracked files up to this size are fingerprinted by content, larger ones by size and time


def tree_state(cwd: str) -> str:
    """A fingerprint of what the worktree holds: its HEAD, the diff of tracked files against it, and
    every untracked file that is not ignored. It changes when the code does, and comes back to an
    earlier value when an edit is undone. Read-only: no index lock is taken (an agent may be running
    git in the same worktree), nothing is written to the object store, and a big untracked file
    (data, a checkpoint) is not read, only its size and modification time are."""
    digest = hashlib.sha256()
    digest.update(git(cwd, "--no-optional-locks", "rev-parse", "HEAD", check=False).encode())
    digest.update(git(cwd, "--no-optional-locks", "diff", "HEAD", "--no-ext-diff", "--no-color", "--no-textconv",
                      check=False, strip=False).encode(errors="replace"))
    others = git(cwd, "--no-optional-locks", "ls-files", "--others", "--exclude-standard", "-z",
                 check=False, strip=False)
    for path in sorted(p for p in others.split("\0") if p):
        digest.update(b"\0" + path.encode(errors="replace"))
        try:
            st = os.stat(os.path.join(cwd, path))
            if st.st_size <= SMALL_FILE:
                with open(os.path.join(cwd, path), "rb") as f:
                    digest.update(hashlib.sha256(f.read()).digest())
            else:
                digest.update(f"{st.st_size}:{st.st_mtime_ns}".encode())
        except OSError:  # gone or unreadable since it was listed
            digest.update(b"?")
    return digest.hexdigest()


def commit_submission(impl: str, owns, message: str, submission: str, base: str | None = None) -> tuple[str, list[str]]:
    """Commit the task's own files for one submission. Returns (sha, paths left out).

    `base` is where the branch should stand: the last recorded change, or the branch's start.
    Only FreeHands commits, and only owned files: commits an agent made itself are folded back
    into the worktree, and whatever it staged is unstaged, before the owned paths are added.

    If the branch tip already carries this submission's trailer, the commit was made before a
    crash and only its registration was lost: reuse it instead of committing again. Paths left
    out are still in the worktree, so they are found again either way.
    """
    head = git(impl, "log", "-1", "--format=%B")
    if f"{TRAILER}: {submission}" in head:
        return git(impl, "rev-parse", "HEAD"), [p for p in changed_paths(impl) if not owns(p)]
    if base and git(impl, "rev-parse", "HEAD") != git(impl, "rev-parse", base):
        git(impl, "reset", "-q", "--soft", base)
    git(impl, "reset", "-q")  # the index is ours to fill
    ours, ignored = [], []
    for path in changed_paths(impl):
        (ours if owns(path) else ignored).append(path)
    if ours:
        git(impl, "add", "-A", "--", *ours)
    git(impl, *NO_HOOKS, "commit", "-q", "--allow-empty", "--no-verify", "-m", f"{message}\n\n{TRAILER}: {submission}")
    return git(impl, "rev-parse", "HEAD"), ignored


def merge_into(tree: str, branch: str, message: str) -> str:
    """Merge `branch` into the branch checked out in `tree`, one of FreeHands' own worktrees (a part into
    its requirement branch, design 7.3). Already merged is fine. A conflict undoes only this merge and
    raises. Returns the tree's new tip."""
    tip = git(tree, "rev-parse", branch)
    if ok(tree, "merge-base", "--is-ancestor", tip, "HEAD"):
        return git(tree, "rev-parse", "HEAD")
    proc = subprocess.run(["git", "-C", tree, *NO_HOOKS, "merge", "-q", "--no-ff", "--no-verify", "-m", message,
                           branch], capture_output=True, text=True, env=_env())
    if proc.returncode != 0:
        subprocess.run(["git", "-C", tree, "merge", "--abort"], capture_output=True, env=_env())
        raise GitError(f"merging {branch} into the requirement branch conflicts", proc.stderr.strip() or proc.stdout.strip())
    return git(tree, "rev-parse", "HEAD")


def checkout_review(review: str, sha: str) -> None:
    git(review, "checkout", "-q", "--detach", "-f", sha)
    git(review, "clean", "-q", "-fdx")


def _busy(repo: str) -> str | None:
    """Why the user's checkout must not be merged into right now, if it must not."""
    gitdir = git(repo, "rev-parse", "--absolute-git-dir")
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
        if os.path.exists(os.path.join(gitdir, marker)):
            return f"an unfinished {marker.lower().replace('_head', '').replace('-', ' ')} is in progress"
    if git(repo, "status", "--porcelain", "--untracked-files=no"):
        return "it has uncommitted changes"
    return None


def ensure_merged(repo: str, branch: str, main: str) -> str:
    """Bring the task's branch into `main`. Already merged is fine. Returns main's new tip.

    The repository's own checkout must be on `main`, clean, and not in the middle of anything,
    since a merge moves its files. If FreeHands' own merge attempt conflicts, only that attempt
    is undone; nothing the user started is ever aborted.
    """
    tip = git(repo, "rev-parse", branch)
    if ok(repo, "merge-base", "--is-ancestor", tip, main):
        return git(repo, "rev-parse", main)
    if current_branch(repo) != main:
        raise GitError(f"the repository is not on `{main}`; check out `{main}` so the work can be merged")
    busy = _busy(repo)
    if busy:
        raise GitError(f"the repository's checkout cannot be merged into: {busy}")
    def shielded(*args: str) -> subprocess.CompletedProcess:
        # Its own session: a Ctrl-C at the terminal goes to the whole foreground group and would kill git
        # half way through moving the user's files. The scheduler's handler defers instead (see critical()).
        return subprocess.run(["git", "-C", repo, *NO_HOOKS, *args], capture_output=True, text=True, env=_env(),
                              start_new_session=True)

    with critical():
        ff = shielded("merge", "-q", "--ff-only", branch)
        if ff.returncode < 0:
            raise GitError("git merge was killed", f"signal {-ff.returncode}")
        if ff.returncode != 0:
            proc = shielded("merge", "-q", "--no-ff", "--no-verify", "--no-edit", branch)
            if proc.returncode != 0:
                # MERGE_HEAD did not exist before this attempt (checked above), so it is ours to undo.
                subprocess.run(["git", "-C", repo, "merge", "--abort"], capture_output=True, env=_env())
                raise GitError(f"merging {branch} into {main} conflicts", proc.stderr.strip() or proc.stdout.strip())
    return git(repo, "rev-parse", main)
