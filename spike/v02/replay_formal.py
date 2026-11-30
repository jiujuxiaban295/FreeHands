"""Replay the reviews of 9.8 and 9.9 with the formal code (M4.5): the same rewind as replay_review.py, but
each review runs through freehands' own `Scheduler.session()`, so the reviewer prompt, the temp-dir
sandbox, the usage-limit handling and the extreme-input statistic are the ones in freehands/, not a
variant patched in from here. Nothing in freehands/ is patched: this script does not import realrun.

    python3 spike/v02/replay_formal.py [--dry] [--reviewer SPEC] [--model M] [--effort E] [--variant MODULE]
        <out dir> <label> [<case>...]

--reviewer, --model and --effort set `harness.reviewer`, `model.reviewer` and `effort.reviewer` in each
copied store. Default: codex, with the model and effort a new home pins for it (gpt-6.1-terra, medium:
what Codex's global configuration gave the 9.8 and 9.9 replays and the first formal replay too).

--variant names a module in this directory with `PROMPT` (the reviewer prompt), optionally `SERVER` (an MCP
server to attach instead of freehands/mcp_server.py), `prepare(store, info)` (schema or seed rows in the
copied store) and `collect(db path, info)` (what to add to the result). It is patched in at runtime, in
this process only (prompts.BY_PURPOSE and the Codex adapter's server); without it nothing is patched.
Cases are <input>:<task>:<round> for any input in replay-inputs/, e.g. pomodoro:T-2:0 .. pomodoro:T-2:3.

With no case, the nine cases of 9.8 and 9.9. --dry only rewinds and checks out. All cases run at once,
each in a thread of its own with its own store connection and scheduler. COSTS REAL TOKENS (codex).
The result, in the shape replay_review.py writes, goes to <out dir>/replay-formal-<run label>.json.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, REPO)
from freehands import adapters, gitops  # noqa: E402
from freehands.scheduler import Paths, Scheduler  # noqa: E402
from freehands.store import Store  # noqa: E402

INPUTS = os.path.join(HERE, "replay-inputs")
CASES = ["p1:T-5:0", "ds:T-1:0", "ds:T-6:0", "ds:T-6:1", "ledger:T-1:0", "ledger:T-1:1", "ledger:T-1:2",
         "ledger:T-5:0", "ledger:T-5:1"]


def rewind(db_path: str, tid: str, rnd: int) -> str:
    """As replay_review.rewind: defects of earlier rounds back as the review found them, later ones gone."""
    db = sqlite3.connect(db_path)
    rounds = {r[0]: r[1] for r in db.execute("SELECT id, round FROM changes WHERE task_id = ?", (tid,))}
    sha = next(r[0] for r in db.execute("SELECT sha FROM changes WHERE task_id = ? AND round = ?", (tid, rnd)))
    for did, cid, task in list(db.execute("SELECT id, change_id, task_id FROM defects")):
        if task != tid or rounds[cid] >= rnd:
            db.execute("DELETE FROM defects WHERE id = ?", (did,))
        elif rounds[cid] == rnd - 1:
            db.execute("UPDATE defects SET status = 'fixed', verify_note = NULL, closed_by = NULL WHERE id = ?", (did,))
    left = [r[0] for r in db.execute("SELECT id FROM defects ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)")]
    for n, did in enumerate(left, 1):  # the same numbering the earlier replays saw
        db.execute("UPDATE defects SET id = ? WHERE id = ?", (f"D-{n}", did))
    db.execute("DELETE FROM changes WHERE task_id = ? AND round > ?", (tid, rnd))
    db.execute("UPDATE tasks SET status = 'in_review', round = ?, pending_submission = NULL, pending_summary = NULL "
               "WHERE id = ?", (rnd, tid))
    db.execute("UPDATE sessions SET valid = 0")
    db.execute("UPDATE decisions SET status = 'answered' WHERE status = 'open'")
    # A run archived after delivery (pomodoro): the requirement goes back to where it was during the review.
    db.execute("UPDATE requirements SET status = 'approved', report = NULL WHERE status = 'delivered' AND id = "
               "(SELECT requirement_id FROM tasks WHERE id = ?)", (tid,))
    db.commit()
    db.close()
    return sha


def restore_repo(src: str, out: str) -> str:
    repo = os.path.join(out, "_repos", os.path.basename(src))
    if not os.path.exists(os.path.join(repo, ".git")):
        os.makedirs(os.path.dirname(repo), exist_ok=True)
        gitops.git(os.path.dirname(repo), "clone", "-q", os.path.join(src, "repo.bundle"), repo)
    return repo


TEST_RUN = re.compile(r"Ran (\d+) tests?.*?\n\s*\n?(OK|FAILED \(([^)]*)\))", re.S)
NODE_RUN = re.compile(r"ℹ tests (\d+)\n.*?ℹ pass (\d+)\n.*?ℹ fail (\d+)", re.S)  # node --test


def test_runs(raw_path: str) -> list[dict]:
    runs = []
    if not raw_path or not os.path.exists(raw_path):
        return runs
    for line in open(raw_path, encoding="utf-8", errors="replace"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item") or {}
        update = (event.get("params") or {}).get("update") or {}
        if event.get("type") == "item.completed" and item.get("type") == "command_execution":  # Codex
            out = item.get("aggregated_output") or ""
        elif update.get("sessionUpdate") == "tool_call_update" and update.get("status") == "completed":  # ACP
            out = "\n".join(((c.get("content") or {}).get("text") or "") for c in update.get("content") or []
                            if isinstance(c, dict))
        else:
            continue
        for m in TEST_RUN.finditer(out):
            detail = m.group(3) or ""
            runs.append({"ran": int(m.group(1)), "ok": m.group(2) == "OK",
                         "errors": sum(int(x) for x in re.findall(r"errors=(\d+)", detail)),
                         "failures": sum(int(x) for x in re.findall(r"failures=(\d+)", detail)),
                         "tmp_errors": out.count("No usable temporary directory")})
        for m in NODE_RUN.finditer(out):
            runs.append({"ran": int(m.group(1)), "ok": m.group(3) == "0", "errors": 0, "failures": int(m.group(3)),
                         "tmp_errors": 0, "runner": "node"})
    return runs


def prepare(out: str, case: str, label: str, reviewer: str = "codex", model: str | None = None,
            effort: str | None = None, variant=None) -> dict:
    name, tid, rnd = case.rsplit(":", 2)
    rnd = int(rnd)
    src = os.path.join(INPUTS, name)
    home = os.path.join(out, f"{name}-{tid}-r{rnd}-formal-{label}")
    if os.path.exists(home):
        shutil.rmtree(home)
    os.makedirs(home)
    shutil.copy(os.path.join(src, "freehands.db"), os.path.join(home, "freehands.db"))
    sha = rewind(os.path.join(home, "freehands.db"), tid, rnd)
    store = Store(os.path.join(home, "freehands.db"))  # also brings the old store up to today's schema
    repo = restore_repo(src, out)
    store.set_config("repo", repo)
    store.set_config("harness.reviewer", reviewer)
    for key, value in (("model", model or adapters.MODELS["reviewer"].get(reviewer)),
                       ("effort", effort or adapters.EFFORTS["reviewer"].get(reviewer))):
        if value:
            store.set_config(f"{key}.reviewer", value)
    paths = Paths(home, repo)
    gitops.ensure_review_tree(repo, paths.review, store.config("main", "main"))
    gitops.checkout_review(paths.review, sha)
    rid = store.task(tid)["requirement_id"]
    info = {"case": case, "variant": getattr(variant, "__name__", "formal"), "label": f"{os.path.basename(home)}", "home": home, "tid": tid, "rid": rid, "sha": sha,
            "before": [d["id"] for d in store.defects(tid)],
            "prior": [(d["id"], d["status"]) for d in store.defects(tid)],
            "files": len(gitops.git(paths.review, "ls-files").split())}
    if variant is not None and hasattr(variant, "prepare"):
        variant.prepare(store, info)
    store.close()
    return info


def review(info: dict, results: dict, variant=None) -> None:
    """One review through the formal scheduler, in this thread, with this thread's own connection."""
    store = Store(os.path.join(info["home"], "freehands.db"))
    paths = Paths(info["home"], store.config("repo"))
    out = io.StringIO()
    scheduler = Scheduler(store, paths, out=out)
    started = time.time()
    try:
        run = scheduler.session(info["rid"], info["tid"], "reviewer", "review", paths.review)
        error = run.error
    except Exception as failure:  # recorded, so one broken case does not lose the others
        run, error = None, f"{type(failure).__name__}: {failure}"
    s = store.sessions(info["rid"])[-1]
    raw = next((os.path.join(paths.raw, f) for f in sorted(os.listdir(paths.raw)) if s["token"][:8] in f), None) \
        if os.path.isdir(paths.raw) else None
    filed = [d for d in store.defects(info["tid"]) if d["id"] not in info["before"]]
    stats = {}
    for e in store.events():
        if e["action"] == "report_defect" and e["ok"]:
            detail = json.loads(e["detail"])
            stats[(detail.get("result") or {}).get("defect_id")] = (detail.get("stats") or {}).get("extreme")
    results[info["case"]] = {
        "label": info["label"], "case": info["case"], "variant": info["variant"], "harness": store.config("harness.reviewer"),
        "model": store.config("model.reviewer"), "effort": store.config("effort.reviewer"), "purpose": "review",
        "ok": bool(run and run.ok), "seconds": round(time.time() - started, 1),
        "tokens_in": run.tokens_in if run else 0, "tokens_cached": run.tokens_cached if run else 0,
        "tokens_out": run.tokens_out if run else 0, "nudges": run.nudges if run else 0,
        "onto_calls": run.onto_calls() if run else [], "error": (error or "")[:600],
        "final_text": (run.text if run else "")[:300], "limited": run.limited if run else None,
        "task_status": store.task(info["tid"])["status"], "test_runs": test_runs(raw),
        "defects": [{k: d[k] for k in ("id", "check_id", "file", "summary", "status")} | {"extreme": stats.get(d["id"])}
                    for d in filed],
        "prior": [{"id": d["id"], "status": d["status"]} for d in store.defects(info["tid"]) if d["id"] in info["before"]],
        "tmp_left": os.listdir(paths.tmp_root) if os.path.isdir(paths.tmp_root) else [],
        "scheduler_output": out.getvalue()[-1500:],
    }
    if variant is not None and hasattr(variant, "collect"):
        results[info["case"]]["variant_data"] = variant.collect(os.path.join(info["home"], "freehands.db"), info)
    store.close()


def main() -> None:
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--dry", action="store_true")
    p.add_argument("--reviewer", default="codex")
    p.add_argument("--model")
    p.add_argument("--effort")
    p.add_argument("--variant")
    p.add_argument("out")
    p.add_argument("label")
    p.add_argument("cases", nargs="*")
    a = p.parse_args()
    dry, out, label, cases = a.dry, os.path.abspath(a.out), a.label, a.cases or CASES
    os.makedirs(out, exist_ok=True)
    variant = None
    if a.variant:
        sys.path.insert(0, HERE)
        import importlib
        from freehands import prompts
        from freehands.adapters import codex
        variant = importlib.import_module(a.variant)
        prompts.BY_PURPOSE["review"] = variant.PROMPT
        if getattr(variant, "SERVER", None):
            codex.server_spec = lambda: (sys.executable, [variant.SERVER])
    infos = [prepare(out, case, label, a.reviewer, a.model, a.effort, variant) for case in cases]
    for i in infos:
        print(f"{i['label']}: rewound to {i['sha'][:10]}, {i['files']} files, prior defects {i['prior']}", flush=True)
    if dry:
        return
    results: dict = {}
    threads = [threading.Thread(target=review, args=(i, results, variant), name=i["label"]) for i in infos]
    for t in threads:
        t.start()
        print(f"[{time.strftime('%H:%M:%S')}] started {t.name}", flush=True)
    for t in threads:
        t.join()
        r = results.get(next(i["case"] for i in infos if i["label"] == t.name))
        if r:
            print(f"[{time.strftime('%H:%M:%S')}] {r['label']}: {r['task_status']}, {len(r['defects'])} defects, "
                  f"in={r['tokens_in']:,}, tests {[(x['ran'], x['ok']) for x in r['test_runs']]}"
                  + (f", LIMITED ({r['limited']})" if r["limited"] else "") + (f", {r['error'][:120]}" if r["error"] else ""),
                  flush=True)
    path = os.path.join(out, f"replay-formal-{label}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump([results[c] for c in cases if c in results], f, ensure_ascii=False, indent=2)
    print("written", path)


if __name__ == "__main__":
    main()
