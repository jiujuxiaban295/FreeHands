"""E2: a conflict between two parts, resolved by its own session, through the real scheduler and the fake harness.
No model, no tokens. Nothing under freehands/ changes: E2Scheduler subclasses Scheduler, E2Store subclasses Store.

    python3 spike/v012/e2_conflict.py            # all three cases, about a minute
    python3 spike/v012/e2_conflict.py extra      # one case: clean | extra | giveup

Each case, on a fresh repository and FreeHands home:
  1. The person submits; the planner plans two parts (French, German) with no dependency; the person approves.
  2. Both parts are built at once. Each adds its language to the same line of registry.py; neither owns that file.
  3. The first part merges into the requirement branch. The second conflicts. The scheduler merges the requirement
     branch into the second part's worktree and the store sends the part back to rework, marked, with both sides'
     titles, specs and commit summaries.
  4. A resolve session (implementer) resolves registry.py. The scheduler commits the merge, every path allowed but
     caches and big files, and merges the part into the requirement branch: this time it goes in.
  5. The review of the whole runs, the branch goes into main, the planner reports, the requirement is
     `awaiting_acceptance`. The person was never asked: the decisions table is empty.
Exits:
  extra   the resolver also changes tests/test_registry.py and leaves an info note: the file is in the commit
  giveup  the resolver leaves a ruling note and ends; the part stops at `noted`; the planner's notes session rules
          (refuse, with an instruction); a second resolve session follows it; then as above
  today   for comparison, today's Scheduler on the same story (run it by name: `e2_conflict.py today`)

Writes spike/v012/results/e2/<case>.json and prints a summary.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for p in (ROOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from e2_store import E2Store  # noqa: E402
from freehands import cli, gitops, prompts  # noqa: E402
from freehands.scheduler import SYS, Paths, Scheduler  # noqa: E402
from commit_paths import hygiene  # noqa: E402  (round one's filter: caches, logs, files over 1 MB)

M = "fake:e2_agents:"
# The notes session's prompt and the part resolver's prompt, as they would read (the fake harness ignores prompts).
prompts.BY_PURPOSE["notes"] = (
    "You are the planner agent. An implementer or reviewer left notes on a part, or the system did: `notes` in "
    "get_task. " + prompts.COMMON + " Call get_task first. Rule on every open note with rule_note: let_through, "
    "refuse with the instruction the part should follow next, or ask to put it to the person. Do not change files.")
RESOLVE_PART = (
    "You are the implementer agent. " + prompts.COMMON + " Call get_task first. Two parts of the same plan were "
    "built at once and git could not merge the files in `merge_conflict.files`: they hold conflict markers. "
    "`this_part` and `other_side` say what each side was doing: title, spec and commit summaries. Resolve every "
    "conflict so both sides' work is kept and the acceptance checks of both still hold. You may read every file and "
    "run the tests. If you must change a file that is not conflicted, change it and leave_note(kind=info) saying "
    "which and why. If both sides cannot be kept, leave_note(kind=ruling) saying why and end; never ask the person. "
    "When no marker is left and the tests pass, call submit_change.")
prompts.BY_PURPOSE["resolve_part"] = RESOLVE_PART


class E2Scheduler(Scheduler):
    """What changes in the scheduler (each marked "E2"); everything else is Scheduler's."""

    def commit(self, task, recovered=False, tree=None, start=None):
        if task["kind"] == "dev" and task["conflict"]:  # E2: a part's resolved merge
            return self.commit_part_resolution(task, tree)
        # E2: no ownership; every changed path but caches and big files (round one's step 0)
        impl = tree or self.task_tree(task["id"])
        latest = self.store.latest_change(task["id"])
        base = latest["sha"] if latest else gitops.git(impl, "merge-base", start or self.main, "HEAD")
        sha, ignored = gitops.commit_submission(impl, lambda p: hygiene(p, impl),
                                                f"{task['id']} round {task['round']}: {task['pending_summary']}",
                                                task["pending_submission"], base)
        self.store.act(*SYS, "record_change", task_id=task["id"], sha=sha, author="fake", ignored=ignored)
        self.say(f"  committed {sha[:10]} for {task['id']}" + (f"; filtered: {ignored}" if ignored else ""))

    def commit_part_resolution(self, task, tree):
        tid = task["id"]
        conflicted = json.loads(task["conflict"])
        left = gitops.conflict_markers(tree, conflicted)
        if left:  # E2: not the person; a note for the planner
            self.store.act(*SYS, "system_note", task_id=tid,
                           text="the resolution was submitted but these files still hold conflict markers: "
                                + ", ".join(left))
            return
        sha, ignored = gitops.commit_merge(tree, lambda p: hygiene(p, tree),
                                           f"{tid} round {task['round']}: merge the requirement branch, conflicts "
                                           f"resolved: {task['pending_summary']}", task["pending_submission"])
        self.store.act(*SYS, "record_change", task_id=tid, sha=sha, author="fake", ignored=ignored)
        self.say(f"  committed {tid}'s resolved merge {sha[:10]}")

    def _step_plan(self, rid, req, n):
        tasks = self.store._active_tasks(rid)
        if not self.store._open_on(rid, None):
            for t in tasks:
                if t["kind"] != "dev" or self.task_busy(rid, t["id"]):
                    continue
                if t["status"] == "noted":  # E2: the planner rules on the notes; the person is not asked
                    if self.running(rid, "planner"):
                        return "running"
                    self._scope = None
                    self.room("planner")
                    self.start(rid, t["id"], "planner", "notes", tempfile.mkdtemp(prefix="e2-planner-"))
                    return "started"
                if t["status"] == "developed":  # E2: a merge that conflicts goes back to the part
                    self._scope = None
                    try:
                        tip = gitops.merge_into(self.req_tree(rid), self.branch(t["id"]), f"Merge {t['id']}: {t['title']}")
                    except gitops.GitError:
                        return self.part_conflict(rid, t)
                    self.store.act(*SYS, "merge", task_id=t["id"])
                    self.say(f"  merged {t['id']} into {self.branch(rid)} at {tip[:10]}")
                    return "continue"
        return super()._step_plan(rid, req, n)

    def part_conflict(self, rid, t):
        tid = t["id"]
        self._scope = tid
        tree = self.part_tree(rid, tid)
        _, conflicted = gitops.merge_main_into(tree, self.branch(rid), f"Merge {self.branch(rid)} into {self.branch(tid)}")
        if not conflicted:  # git merged it after all: commit nothing new, the next step merges the part
            return "continue"
        # The other side: the parts whose commits on the requirement branch touch the conflicted files.
        log = gitops.git(self.req_tree(rid), "log", "--format=%s", self.branch(rid), "--", *conflicted)
        others = sorted({m.group(1) for m in re.finditer(r"^(T-\d+) round", log, re.M)} - {tid})
        self.store.act(*SYS, "record_conflict", task_id=tid, files=conflicted, conflict_with=others)
        self.say(f"  merging {tid} into {self.branch(rid)} conflicts in {', '.join(conflicted)} (other side: "
                 f"{', '.join(others)}); a resolve session takes it")
        return "continue"

    def start(self, rid, tid, role, purpose, cwd, writable=False, track=True):
        if purpose == "resolve" and tid and self.store.task(tid)["kind"] == "dev":
            prompts.BY_PURPOSE["resolve"] = RESOLVE_PART  # E2: the part resolver's prompt (same session type)
        return super().start(rid, tid, role, purpose, cwd, writable, track)

    def goal(self, rid, tid, purpose):
        if purpose == "notes":  # E2: done when the part is no longer waiting on the planner
            store = E2Store(self.paths.db)
            return lambda: store.task(tid)["status"] != "noted" or bool(store._open_on(rid, tid))
        return super().goal(rid, tid, purpose)


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def fh(home, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = cli.main(["--home", home, *argv])
    return code, out.getvalue()


def run(home, today: bool = False) -> tuple[int, str]:
    store = E2Store(os.path.join(home, "freehands.db"))
    paths = Paths(home)
    paths.repo = store.config("repo")
    out = io.StringIO()
    code = (Scheduler if today else E2Scheduler)(store, paths, out=out).run()
    return code, out.getvalue()


def case(mode: str) -> dict:
    tmp = tempfile.mkdtemp(prefix=f"e2-{mode}-")
    repo, home = os.path.join(tmp, "repo"), os.path.join(tmp, "home")
    os.makedirs(os.path.join(repo, "tests"))
    sh(tmp, "git", "init", "-q", "-b", "main", repo)
    with open(os.path.join(repo, "registry.py"), "w") as f:
        f.write('# the languages the app speaks\nLANGS = ["en"]\nDEFAULT = "en"\n')
    with open(os.path.join(repo, "tests", "test_registry.py"), "w") as f:
        f.write('from registry import LANGS\nEXPECTED = ["en"]\n\n\ndef test_langs():\n    assert LANGS == EXPECTED\n')
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "-c", "user.name=e2", "-c", "user.email=e2@example.invalid", "commit", "-qm", "start")
    for key in [k for k in os.environ if k.startswith(("FH_", "FREEHANDS_", "E2_"))]:
        del os.environ[key]
    os.environ["E2_RESOLVE"] = mode
    os.environ["E2_EVIDENCE"] = evidence = os.path.join(tmp, "evidence.jsonl")
    os.environ["PYTHONPATH"] = os.pathsep.join([ROOT, HERE])
    log = []
    code, out = fh(home, "init", "--repo", repo, "--planner", M + "planner", "--implementer", M + "implementer",
                   "--reviewer", M + "reviewer", "--researcher", M + "planner")
    assert code == 0, out
    fh(home, "config", "align", "off")
    code, out = fh(home, "submit", "让问候支持法语和德语。")
    log.append(out)
    code, out = run(home)
    log.append(out)
    assert code == 3, out  # waits for the person to approve the plan
    code, out = fh(home, "approve", "R-1")
    assert code == 0, out
    code, out = run(home, today=mode == "today")
    log.append(out)
    store = E2Store(os.path.join(home, "freehands.db"))
    req = store.requirement("R-1")
    main_registry = sh(repo, "git", "show", "main:registry.py")
    main_test = sh(repo, "git", "show", "main:tests/test_registry.py")
    events = [json.loads(line) for line in open(evidence)] if os.path.exists(evidence) else []
    result = {
        "case": mode, "exit": code, "requirement_status": req["status"],
        "decisions_for_the_person": store._one("SELECT COUNT(*) AS n FROM decisions")["n"],
        "tasks": [{k: t[k] for k in ("id", "kind", "title", "status", "round", "conflict", "conflict_with")}
                  for t in store._all("SELECT * FROM tasks ORDER BY id")],
        "sessions": [f"{s['role']}:{s['purpose']}:{s['task_id']}" for s in
                     store._all("SELECT role, purpose, task_id FROM sessions ORDER BY n")],
        "memos": [{k: m[k] for k in ("id", "task_id", "author", "kind", "text", "status", "verdict", "reason")}
                  for m in store.memos("R-1")],
        "main_registry": main_registry, "main_test": main_test,
        "resolver_saw": [e for e in events if e["purpose"] == "resolve"],
        "reviewer_saw": [e for e in events if e["purpose"] == "review"],
        "scheduler_log": "".join(log),
        "tests_on_main_pass": subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, '.'); "
                                              "from tests.test_registry import test_langs; test_langs()"],
                                             cwd=repo, capture_output=True).returncode == 0,
    }
    shutil.rmtree(tmp, ignore_errors=True)
    return result


def main() -> int:
    modes = sys.argv[1:] or ["clean", "extra", "giveup"]
    os.makedirs(os.path.join(HERE, "results", "e2"), exist_ok=True)
    for mode in modes:
        r = case(mode)
        text = json.dumps(r, ensure_ascii=False, indent=1)
        text = re.sub(r"/(private/)?(var|tmp)/[^\s\"']*?e2-[a-z]+-[A-Za-z0-9_]+", "<tmp>", text)
        with open(os.path.join(HERE, "results", "e2", f"{mode}.json"), "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"{mode}: exit {r['exit']}, {r['requirement_status']}, person asked {r['decisions_for_the_person']} "
              f"times, main LANGS: {r['main_registry'].splitlines()[1]}, test on main passes: {r['tests_on_main_pass']}")
        print("   sessions:", ", ".join(r["sessions"]))
        print("   memos:", [(m["author"], m["kind"], m["verdict"]) for m in r["memos"]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
