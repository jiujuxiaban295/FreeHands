"""Project folders for the web page, the way an editor opens folders.

A project is a git repository on this machine. Its FreeHands data lives inside it, in
`<repository>/.freehands` (kept out of `git status` through .git/info/exclude), so moving or
deleting the repository takes its history with it. The page remembers the folders opened
recently in a small registry, `~/.freehands/projects.json` (or $FREEHANDS_REGISTRY).

Which folders can be opened:
    a git repository with at least one commit, on a branch    used as it is; work merges into that branch
    a folder inside a repository                              the whole repository is the project
    an empty folder, or a path that does not exist yet        a new repository is made there
    a non-empty folder that is not a repository               refused: agents only see committed files, and
                                                              committing someone's files for them is not ours to do
"""

from __future__ import annotations

import hashlib
import json
import os
import time

from .. import gitops
from ..home import InitError, init_home

HOME_DIR = ".freehands"
IGNORED = {".DS_Store", "Thumbs.db"}


class FolderError(Exception):
    """Why this folder cannot be a project, in words for the person. `code` names the case."""

    def __init__(self, message: str, code: str = "invalid"):
        super().__init__(message)
        self.code = code


def registry_path() -> str:
    return os.environ.get("FREEHANDS_REGISTRY") or os.path.join(os.path.expanduser("~"), ".freehands", "projects.json")


def project_id(home: str) -> str:
    return hashlib.sha1(os.path.realpath(home).encode()).hexdigest()[:10]


def load() -> list[dict]:
    try:
        with open(registry_path(), encoding="utf-8") as f:
            data = json.load(f)
        return [p for p in data if isinstance(p, dict) and isinstance(p.get("path"), str)]
    except (OSError, ValueError):
        return []


def save(projects: list[dict]) -> None:
    path = registry_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(projects, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def describe(entry: dict) -> dict:
    repo = entry["path"]
    home = entry.get("home") or os.path.join(repo, HOME_DIR)
    return {"id": project_id(home), "path": repo, "name": os.path.basename(repo.rstrip("/")) or repo,
            "home": home, "exists": os.path.exists(os.path.join(home, "freehands.db")),
            "opened": entry.get("opened", 0)}


def listing() -> list[dict]:
    return [describe(p) for p in sorted(load(), key=lambda p: -p.get("opened", 0))]


def remember(repo: str, home: str | None = None) -> dict:
    """Put a project at the top of the recent list. `home` only when it is not `<repo>/.freehands`."""
    repo = os.path.realpath(repo)
    entry = {"path": repo, "opened": time.time()}
    if home and os.path.realpath(home) != os.path.realpath(os.path.join(repo, HOME_DIR)):
        entry["home"] = os.path.realpath(home)
    pid = describe(entry)["id"]
    save([p for p in load() if describe(p)["id"] != pid] + [entry])
    return describe(entry)


def remember_home(home: str, repo: str) -> dict:
    return remember(repo, home)


def forget(pid: str) -> None:
    save([p for p in load() if describe(p)["id"] != pid])


def _empty(path: str) -> bool:
    return all(name in IGNORED for name in os.listdir(path))


def open_folder(path: str) -> dict:
    """Make `path` a project (see the module doc) and remember it. Returns the project."""
    path = os.path.abspath(os.path.expanduser((path or "").strip()))
    if not path or path == os.sep:
        raise FolderError("请选一个文件夹")
    if os.path.exists(path) and not os.path.isdir(path):
        raise FolderError(f"{path} 是一个文件，不是文件夹")
    if not os.path.exists(path):
        parent = os.path.dirname(path)
        if not os.path.isdir(parent):
            raise FolderError(f"{parent} 不存在")
        os.makedirs(path)
    top = gitops.git(path, "rev-parse", "--show-toplevel", check=False) if _inside_repo(path) else ""
    repo = os.path.realpath(top) if top else os.path.realpath(path)
    has_commit = bool(top) and gitops.ok(repo, "rev-parse", "--verify", "--quiet", "HEAD")
    if not top and not _empty(repo):
        raise FolderError("这个文件夹还不是 git 仓库，里面已经有文件。请先在里面执行 git init 并提交一次：agent 只能看到"
                          "已经提交的代码，替你提交你的文件不是 FreeHands 该做的事。", "not_git")
    if top and not has_commit:
        if any(name not in IGNORED and name != ".git" for name in os.listdir(repo)):
            raise FolderError("这个仓库还没有任何提交。请先提交一次，agent 才能看到里面的代码。", "no_commit")
    if top and has_commit and not gitops.current_branch(repo):
        raise FolderError("这个仓库当前不在任何分支上（detached HEAD）。请先切到要合并进去的分支。", "detached")
    home = os.path.join(repo, HOME_DIR)
    if not os.path.exists(os.path.join(home, "freehands.db")):
        if not has_commit:
            gitops.init_repo(repo)  # empty: a new repository with one commit
        try:
            store, _, _ = init_home(home, repo)
            store.close()
        except (InitError, gitops.GitError) as problem:
            raise FolderError(str(problem)) from None
    return remember(repo)


def _inside_repo(path: str) -> bool:
    return gitops.ok(path, "rev-parse", "--is-inside-work-tree")


def browse(path: str | None) -> dict:
    """One folder's sub-folders, for the page's folder picker."""
    path = os.path.abspath(os.path.expanduser(path or "~"))
    if not os.path.isdir(path):
        raise FolderError(f"{path} 不是文件夹")
    try:
        names = sorted(os.listdir(path), key=str.lower)
    except PermissionError:
        raise FolderError(f"没有权限读取 {path}") from None
    dirs = []
    for name in names:
        full = os.path.join(path, name)
        if name.startswith(".") or not os.path.isdir(full):
            continue
        dirs.append({"name": name, "path": full, "git": os.path.exists(os.path.join(full, ".git")),
                     "project": os.path.exists(os.path.join(full, HOME_DIR, "freehands.db"))})
    parent = os.path.dirname(path)
    return {"path": path, "parent": parent if parent != path else None, "dirs": dirs,
            "git": _inside_repo(path), "empty": _empty(path),
            "project": os.path.exists(os.path.join(path, HOME_DIR, "freehands.db"))}
