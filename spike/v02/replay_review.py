"""Replay a real review: put a copy of a probe's store back to the moment a review round began, and run
the real Codex reviewer again on the very same commit, with the same task, checks and earlier defects.

    python3 spike/v02/replay_review.py [--dry] <out dir> <variant> <case>...

A case is <source home>:<task id>:<round>. The source home is a probe's FreeHands home, or one of the
archived inputs in replay-inputs/ (a store and a git bundle of its repository; the bundle is cloned
into <out dir>/_repos and the copied store is pointed at it). The cases of 9.8 and 9.9:

    replay-inputs/p1:T-5:0  replay-inputs/ds:T-1:0  replay-inputs/ds:T-6:0  replay-inputs/ds:T-6:1
    replay-inputs/ledger:T-1:0  replay-inputs/ledger:T-1:1  replay-inputs/ledger:T-1:2
    replay-inputs/ledger:T-5:0  replay-inputs/ledger:T-5:1

--dry rewinds every case and checks out its review worktree, then stops: no harness, no tokens. A variant is "baseline" (today's prompt and tools) or the
name of a module in this directory with `PROMPT` (the reviewer prompt) and optionally `SERVER` (path
of an MCP server to attach instead of freehands/mcp_server.py) and `prepare(store)` (store schema
changes the server expects). All cases of one call run at once. COSTS REAL TOKENS (codex).

Rewinding: defects found in rounds before <round> are put back to how the review found them (the
ones the last rework marked fixed become `fixed`, older ones stay closed); defects and changes from
<round> on are deleted; the task is `in_review` at <round>.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import realrun  # noqa: E402
from realrun import Runner, Session, describe, dump, gitops  # noqa: E402
from freehands.adapters import codex  # noqa: E402
from freehands.store import Store  # noqa: E402


def rewind(db_path: str, tid: str, rnd: int) -> str:
    db = sqlite3.connect(db_path)
    rounds = {r[0]: r[1] for r in db.execute("SELECT id, round FROM changes WHERE task_id = ?", (tid,))}
    sha = next(r[0] for r in db.execute("SELECT sha FROM changes WHERE task_id = ? AND round = ?", (tid, rnd)))
    # Defect ids are COUNT+1, so only this task's earlier defects may stay: any other row could collide.
    for did, cid, task in list(db.execute("SELECT id, change_id, task_id FROM defects")):
        if task != tid or rounds[cid] >= rnd:
            db.execute("DELETE FROM defects WHERE id = ?", (did,))
        elif rounds[cid] == rnd - 1:
            db.execute("UPDATE defects SET status = 'fixed', verify_note = NULL, closed_by = NULL WHERE id = ?", (did,))
    left = [r[0] for r in db.execute("SELECT id FROM defects ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)")]
    for n, did in enumerate(left, 1):  # renumber D-1..D-k so the next COUNT+1 id is free
        db.execute("UPDATE defects SET id = ? WHERE id = ?", (f"D-{n}", did))
    db.execute("DELETE FROM changes WHERE task_id = ? AND round > ?", (tid, rnd))
    db.execute("UPDATE tasks SET status = 'in_review', round = ?, pending_submission = NULL, pending_summary = NULL "
               "WHERE id = ?", (rnd, tid))
    db.execute("UPDATE sessions SET valid = 0")
    db.execute("UPDATE decisions SET status = 'answered' WHERE status = 'open'")
    db.commit()
    db.close()
    return sha


def _writable_tmp() -> None:
    """Give every Codex session a temp directory of its own, the only place it may write (review_variants)."""
    from review_variants import sandbox_args
    original = codex._base

    def base(launch):
        args = original(launch)
        i = args.index("-s")
        assert args[i + 1] == "read-only", "only the reviewer's read-only sandbox is replaced"
        tmp = os.path.join(os.path.dirname(os.path.abspath(launch.cwd)), "tmp-" + launch.mcp_env["FREEHANDS_TOKEN"][:8])
        os.makedirs(tmp, exist_ok=True)
        launch.env = {**os.environ, "TMPDIR": tmp + "/"}
        return args[:i] + sandbox_args(tmp) + args[i + 2:]
    codex._base = base


TEST_RUN = __import__("re").compile(r"Ran (\d+) tests?.*?\n\s*\n?(OK|FAILED \(([^)]*)\))", __import__("re").S)


def test_runs(raw_path: str) -> list[dict]:
    """Every unittest/pytest run the reviewer made, from Codex's raw events: how many ran, and the outcome."""
    runs = []
    if not os.path.exists(raw_path):
        return runs
    for line in open(raw_path, encoding="utf-8", errors="replace"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item") or {}
        if event.get("type") != "item.completed" or item.get("type") != "command_execution":
            continue
        out = item.get("aggregated_output") or ""
        for m in TEST_RUN.finditer(out):
            detail = m.group(3) or ""
            errors = sum(int(x) for x in __import__("re").findall(r"errors=(\d+)", detail))
            failures = sum(int(x) for x in __import__("re").findall(r"failures=(\d+)", detail))
            runs.append({"ran": int(m.group(1)), "ok": m.group(2) == "OK", "errors": errors, "failures": failures,
                         "tmp_errors": out.count("No usable temporary directory") + out.count("FileNotFoundError: [Errno 2] No usable")})
    return runs


def restore_repo(home_src: str, out: str) -> str | None:
    """For an archived input (replay-inputs/<name>/repo.bundle): clone it once, return the clone's path."""
    bundle = os.path.join(home_src, "repo.bundle")
    if not os.path.exists(bundle):
        return None
    repo = os.path.join(out, "_repos", os.path.basename(home_src.rstrip("/")))
    if not os.path.exists(os.path.join(repo, ".git")):
        os.makedirs(os.path.dirname(repo), exist_ok=True)
        gitops.git(os.path.dirname(repo), "clone", "-q", os.path.abspath(bundle), repo)
    return repo


def main() -> None:
    args = sys.argv[1:]
    dry = args[:1] == ["--dry"]
    args = args[1:] if dry else args
    out, variant_name, cases = os.path.abspath(args[0]), args[1], args[2:]
    if dry and os.path.isdir(out) and any(f.startswith("replay-") for f in os.listdir(out)):
        raise SystemExit(f"{out} already holds replay results; --dry would delete them. Use a fresh directory.")
    if variant_name == "baseline":
        variant = None
    elif ":" in variant_name:  # module:attribute, e.g. review_variants:tmp_only
        module, _, attr = variant_name.partition(":")
        variant = getattr(importlib.import_module(module), attr)
    else:
        variant = importlib.import_module(variant_name)
    variant_name = variant_name.replace(":", "-")
    if variant is not None and getattr(variant, "SERVER", None):
        codex.server_spec = lambda: (sys.executable, [variant.SERVER])
    if variant is not None and getattr(variant, "TMP_WRITABLE", False):
        _writable_tmp()
    runner_by_case, sessions = {}, []
    for case in cases:
        home_src, tid, rnd = case.rsplit(":", 2)
        rnd = int(rnd)
        name = f"{os.path.basename(home_src.rstrip('/'))}-{tid}-r{rnd}-{variant_name}"
        home = os.path.join(out, name)
        if os.path.exists(home):
            shutil.rmtree(home)
        os.makedirs(home)
        shutil.copy(os.path.join(home_src, "freehands.db"), os.path.join(home, "freehands.db"))
        sha = rewind(os.path.join(home, "freehands.db"), tid, rnd)
        store = Store(os.path.join(home, "freehands.db"))
        restored = restore_repo(home_src, out)
        if restored:
            store.set_config("repo", restored)
        if variant is not None and hasattr(variant, "prepare"):
            variant.prepare(store)
        before = {d["id"] for d in store.defects(tid)}
        repo = store.config("repo")
        tree = os.path.join(home, "review")
        gitops.ensure_review_tree(repo, tree, "main")
        gitops.checkout_review(tree, sha)
        rid = store.task(tid)["requirement_id"]
        if dry:
            files = len(gitops.git(tree, "ls-files").split())
            print(f"{name}: rewound to round {rnd} at {sha[:10]}, {files} files, prior defects "
                  f"{[(d['id'], d['status']) for d in store.defects(tid)]}, task {store.task(tid)['status']}")
            continue
        runner = Runner(home, store, stall=900)
        prompt = variant.PROMPT if variant is not None else realrun.prompts.BY_PURPOSE["review"]
        s = runner.start(Session(name, rid, tid, "reviewer", "review", tree, False, prompt=prompt))
        s.case, s.before, s.store, s.home = case, before, store, home
        runner_by_case[case] = runner
        sessions.append(s)
        print(f"[{time.strftime('%H:%M:%S')}] started {name} at {sha[:10]}", flush=True)
    if dry:
        return
    results = []
    for s in sessions:
        runner_by_case[s.case].wait([s])
        filed = [d for d in s.store.defects(s.tid) if d["id"] not in s.before]
        extra = {}
        db = sqlite3.connect(os.path.join(s.home, "freehands.db"))
        db.row_factory = sqlite3.Row
        cols = [r[1] for r in db.execute("PRAGMA table_info(defects)")]
        for d in filed:
            row = db.execute("SELECT * FROM defects WHERE id = ?", (d["id"],)).fetchone()
            extra[d["id"]] = {c: row[c] for c in cols if c not in ("task_id", "change_id")}
        notes = [dict(r) for r in db.execute("SELECT * FROM review_notes")] \
            if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'review_notes'").fetchone() else []
        refused = [json.loads(e["detail"]) | {"action": e["action"]} for e in s.store.events()
                   if not e["ok"] and e["session"] is not None]
        row = describe(s)
        raw = os.path.join(s.home, "raw", f"{s.label}-{s.token[:8]}.jsonl")
        row["test_runs"] = test_runs(raw)
        row.update({"case": s.case, "variant": variant_name, "task_status": s.store.task(s.tid)["status"],
                    "defects": list(extra.values()), "notes": notes, "refused": refused,
                    "prior": [{"id": d["id"], "status": d["status"]} for d in s.store.defects(s.tid) if d["id"] in s.before]})
        results.append(row)
        print(f"[{time.strftime('%H:%M:%S')}] {s.label}: {row['task_status']}, {len(filed)} defects, "
              f"{len(notes)} notes, {len(refused)} refused, in={row['tokens_in']:,} {row['error'][:120]}", flush=True)
    dump(os.path.join(out, f"replay-{variant_name}.json"), results)


if __name__ == "__main__":
    main()
