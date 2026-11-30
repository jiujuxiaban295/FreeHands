"""Real-harness probe for direction 2: the reviewer aligns with the planner on an approved plan before any
code exists, through the prototype tool surface (align_server.py over align.py's AlignStore).

    align  <out> <label>=<plan.json> ...   one Codex reviewer session per plan, all at once, each on a
                                           fresh home seeded with the archived plan (approved as the
                                           person approved it) and an empty repository: no code
    revise <out> <label> <from-label>      one agy planner session on a copy of <from-label>'s home,
                                           deciding the points that aligner raised
    second <out> <label> <from-label>      the reviewer's second pass (objections only), if the planner
                                           kept something; Codex again

Writes <out>/<label>/home (the store, raw transcripts) and <out>/<label>.json (timings, tokens, every
point, criterion and spec revision). The reviewer runs as the pomodoro run's did: codex, model
gpt-6.1-terra, effort medium, read-only with a temp directory of its own. COSTS REAL TOKENS.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import realrun  # noqa: E402  (applies the cancel / goal-error hooks of fixes.py)
from realrun import base, dump  # noqa: E402
from freehands import adapters, gitops, tools  # noqa: E402
from freehands.adapters import acp, codex  # noqa: E402
from freehands.scheduler import SYS, Paths, reviewer_launch  # noqa: E402
import align  # noqa: E402

SERVER = os.path.join(HERE, "align_server.py")
codex.server_spec = lambda: (sys.executable, [SERVER])
acp.server_spec = lambda: (sys.executable, [SERVER])
tools.TOOLS.update({k: v for k, v in align.TOOLS.items() if k not in tools.TOOLS})  # ACP's policy approves them
REVIEWER = {"spec": "codex", "model": "gpt-6.1-terra", "effort": "medium"}  # the pomodoro run's config


def home_of(out: str, label: str) -> str:
    return os.path.join(out, label, "home")


def fresh(out: str, label: str, plan_path: str) -> tuple[align.AlignStore, str, str]:
    home = home_of(out, label)
    if os.path.exists(home):
        raise SystemExit(f"{home} exists; pick another label")
    repo = os.path.join(out, label, "repo")
    gitops.init_repo(repo)
    os.makedirs(os.path.join(home, "raw"))
    s = align.AlignStore(os.path.join(home, "freehands.db"))
    s.set_config("repo", repo)
    rid = align.seed(s, json.load(open(plan_path, encoding="utf-8")))
    s.act(*SYS, "begin_alignment", requirement_id=rid)
    return s, rid, repo


def copy_home(out: str, label: str, src: str) -> tuple[align.AlignStore, str, str]:
    home = home_of(out, label)
    if os.path.exists(home):
        raise SystemExit(f"{home} exists; pick another label")
    os.makedirs(os.path.join(home, "raw"))
    a = sqlite3.connect(os.path.join(home_of(out, src), "freehands.db"))
    b = sqlite3.connect(os.path.join(home, "freehands.db"))
    a.backup(b)
    a.close()
    b.close()
    s = align.AlignStore(os.path.join(home, "freehands.db"))
    return s, s.requirements()[-1]["id"], s.config("repo")


def session(s: align.AlignStore, rid: str, label: str, role: str, prompt: str, repo: str, out: str) -> dict:
    """One session, the 7.6 way: begun and ended here, the harness in a thread with its own connection."""
    home = os.path.dirname(s.path)
    spec = REVIEWER["spec"] if role == "reviewer" else "agy"
    token = s.act(*SYS, "begin_session", requirement_id=rid, agent=spec, role=role, purpose="align",
                  harness=spec)["token"]
    before = s._alignment(rid)[f"{role}_passes"]
    confine = reviewer_launch(Paths(home, repo), spec, role, False, token)
    if confine.get("tmp_dir"):
        os.makedirs(confine["tmp_dir"], exist_ok=True)
    box: dict = {}

    def body():
        realrun._local.cancel, realrun._local.goal_errors = threading.Event(), []
        own = align.AlignStore(s.path)
        launch = base.Launch(
            cwd=repo, prompt=prompt, mcp_env={"FREEHANDS_DB": s.path, "FREEHANDS_TOKEN": token}, role=role,
            purpose="align", writable=False, raw_path=os.path.join(home, "raw", f"{label}-{role}-{token[:8]}.jsonl"),
            goal=lambda: own._alignment(rid)[f"{role}_passes"] > before or own._alignment(rid)["status"] == "asking",
            nudge=realrun.prompts.CONTINUE, max_nudges=2, stall=900, churn=1800,
            model=REVIEWER["model"] if role == "reviewer" else None,
            effort=REVIEWER["effort"] if role == "reviewer" else None, **confine)
        started = time.time()
        try:
            box["run"] = adapters.run(spec, launch)
        except Exception as failure:
            box["run"] = base.Run(spec, False, error=f"{type(failure).__name__}: {failure}")
        box["wall"] = time.time() - started
        own.close()

    t = threading.Thread(target=body, daemon=True)
    t.start()
    while t.is_alive():
        t.join(timeout=0.5)
    r = box["run"]
    s.act(*SYS, "end_session", requirement_id=rid, token=token, ok=bool(r.ok), harness_session=r.session,
          seconds=r.seconds, tokens_in=r.tokens_in, tokens_cached=r.tokens_cached, tokens_out=r.tokens_out,
          final_text=r.text, error=r.error, limited=r.limited or "", resets_at=r.resets_at, limit_text=r.limit_text)
    if confine.get("tmp_dir"):
        gitops.remove_dir(confine["tmp_dir"])
    return {"label": label, "role": role, "harness": spec, "ok": r.ok, "seconds": round(r.seconds, 1),
            "minutes": round(r.seconds / 60, 2), "tokens_in": r.tokens_in, "tokens_cached": r.tokens_cached,
            "tokens_out": r.tokens_out, "nudges": r.nudges, "limited": r.limited, "error": (r.error or "")[:600],
            "onto_calls": r.onto_calls(), "final_text": (r.text or "")[:400]}


def snapshot(s: align.AlignStore, rid: str) -> dict:
    refused = [{"action": e["action"], "refused": json.loads(e["detail"]).get("refused")}
               for e in s._all("SELECT action, detail FROM events WHERE ok = 0 AND role IN ('reviewer', 'planner') "
                               "AND action NOT IN ('escalate', 'create_plan')")]
    return {"alignment": dict(s._alignment(rid)),
            "points": s._all("SELECT * FROM align_points WHERE requirement_id = ? ORDER BY CAST(SUBSTR(id, 3) AS "
                             "INTEGER)", rid),
            "criteria": s._all("SELECT j.id, j.check_id, c.text AS check_text, j.text, j.author, j.point_id, j.status "
                               "FROM criteria j JOIN checks c ON c.id = j.check_id ORDER BY CAST(SUBSTR(j.id, 3) AS "
                               "INTEGER)"),
            "spec_revisions": s._all("SELECT task_id, rev, author, reason, resolves, length(spec) AS chars FROM "
                                     "spec_revisions WHERE rev > 0"),
            "specs": {t["id"]: t["spec"] for t in s._active_tasks(rid)},
            "decisions": s._all("SELECT id, question, options, status, choice, note FROM decisions"),
            "refusals": refused}


def write(out: str, label: str, record: dict) -> None:
    dump(os.path.join(out, f"{label}.json"), record)
    print(f"[{time.strftime('%H:%M:%S')}] {label}: written", flush=True)


def cmd_align(out: str, pairs: list[str]) -> None:
    """Each plan in a thread of its own; each thread opens its own store (a connection never crosses threads)."""
    def one(label, plan):
        s, rid, repo = fresh(out, label, plan)
        r = session(s, rid, label, "reviewer", align.ALIGN_REVIEW, repo, out)
        print(f"[{time.strftime('%H:%M:%S')}] {label}: ok={r['ok']} {r['minutes']} min in={r['tokens_in']:,} "
              f"out={r['tokens_out']:,} {r['error'][:200]}", flush=True)
        write(out, label, {"step": "align", "plan": os.path.basename(plan), "session": r, **snapshot(s, rid)})
        s.close()

    threads = [threading.Thread(target=one, args=tuple(p.split("=", 1)), daemon=True) for p in pairs]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            t.join(timeout=0.5)


def cmd_followup(out: str, label: str, src: str, role: str) -> None:
    s, rid, repo = copy_home(out, label, src)
    prompt = align.ALIGN_PLAN if role == "planner" else align.ALIGN_REVIEW_2
    r = session(s, rid, label, role, prompt, repo, out)
    print(f"[{time.strftime('%H:%M:%S')}] {label}: ok={r['ok']} {r['minutes']} min in={r['tokens_in']:,} "
          f"out={r['tokens_out']:,} {r['error'][:200]}", flush=True)
    write(out, label, {"step": "revise" if role == "planner" else "second", "from": src, "session": r,
                       **snapshot(s, rid)})


def main() -> None:
    step, out = sys.argv[1], os.path.abspath(sys.argv[2])
    os.makedirs(out, exist_ok=True)
    if step == "align":
        cmd_align(out, sys.argv[3:])
    elif step == "revise":
        cmd_followup(out, sys.argv[3], sys.argv[4], "planner")
    elif step == "second":
        cmd_followup(out, sys.argv[3], sys.argv[4], "reviewer")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
