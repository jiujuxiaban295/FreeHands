"""Making a FreeHands home for a repository: shared by `freehands init` and the web page."""

from __future__ import annotations

import os
import secrets

from . import adapters, gitops
from .scheduler import Paths
from .store import Store


class InitError(Exception):
    """Why a home cannot be made here, in words for the person."""


def init_home(home: str, repo: str | None = None, main: str | None = None,
              harness: dict | None = None) -> tuple[Store, str, str]:
    """Make a FreeHands home at `home` for `repo` (an existing repository), or for a new, empty
    repository inside the home when `repo` is None. Returns (store, repo, main branch).

    All git work happens before the store is created, so a failure leaves no half-made home.
    """
    paths = Paths(home)
    if os.path.exists(paths.db):
        raise InitError(f"{paths.home} is already a FreeHands home")
    if repo:
        repo = os.path.realpath(gitops.git(os.path.abspath(repo), "rev-parse", "--show-toplevel"))
    else:
        repo = os.path.join(paths.home, "repo")
    home_real = os.path.realpath(paths.home) if os.path.exists(paths.home) else os.path.abspath(paths.home)
    if home_real == repo:
        raise InitError("the FreeHands home cannot be the repository itself; pick a directory inside or outside it")
    existing = os.path.exists(os.path.join(repo, ".git"))
    main = main or (gitops.current_branch(repo) if existing else "main")
    if existing:
        if not main:
            raise InitError("the repository is on a detached HEAD; check out the branch work should merge into")
        if not gitops.ok(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{main}"):
            raise InitError(f"the repository has no branch `{main}`")
    os.makedirs(paths.home, exist_ok=True)
    if not existing:
        gitops.init_repo(repo, main)
    home_real = os.path.realpath(paths.home)
    if os.path.commonpath([repo, home_real]) == repo:  # home inside the repo: keep it out of the user's status
        common = gitops.git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        exclude = os.path.join(common, "info", "exclude")
        os.makedirs(os.path.dirname(exclude), exist_ok=True)
        line = f"/{os.path.relpath(home_real, repo)}/"
        current = open(exclude).read() if os.path.exists(exclude) else ""
        if line not in current.splitlines():
            with open(exclude, "a") as f:
                f.write(f"\n{line}\n")
    gitops.ensure_review_tree(repo, paths.review, main)
    store = Store(paths.db)
    store.set_config("repo", repo)
    store.set_config("main", main)
    store.set_config("home_id", secrets.token_hex(3))
    for role in ("planner", "implementer", "reviewer", "researcher"):
        spec = (harness or {}).get(role) or adapters.DEFAULTS[role]
        store.set_config(f"harness.{role}", spec)
        for key, table in (("model", adapters.MODELS), ("effort", adapters.EFFORTS)):
            value = table.get(role, {}).get(spec)
            if value:
                store.set_config(f"{key}.{role}", value)
    return store, repo, main
