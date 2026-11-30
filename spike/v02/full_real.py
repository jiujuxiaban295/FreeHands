"""One requirement from submission to delivery with real harnesses, through the formal scheduler: agy plans and
reports, dsh researches and implements, Codex aligns and reviews (the defaults of `freehands init`).

    python3 spike/v02/full_real.py <work dir> "<requirement>" [--research] [--keep <replay-inputs dir>]

A fresh FreeHands home with an empty repository. It drives `freehands run --wait` and stands in for the person
where the flow needs one, the same way each time, and logs every such step:
  * a question: the first option that is not stopping the requirement;
  * the plan: approved as it is;
  * the delivery: left waiting for acceptance (nobody accepts for the person); the run ends there.
It also ends on a finished requirement, or after MAX_ROUNDS calls to `run`.

Writes <work dir>/full-real.json: every session (purpose, harness, time, tokens, error), the research and its
references, the plan (summary, parts, checks), the plan check (points, revisions), defects by task, the report,
every stand-in step, refused actions, totals per harness, and the delivered repository's files and test run.
With --keep, the store and a git bundle of the repository go there, for replays.
COSTS REAL TOKENS (agy, DeepSeek, Codex).
"""

from __future__ import annotations

import collections
import glob
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from freehands.store import ABORT_OPTION, Store  # noqa: E402

MAX_ROUNDS = 25


def fh(home: str, *argv: str, timeout: float = 4 * 3600) -> tuple[int, str]:
    p = subprocess.run([sys.executable, "-m", "freehands", "--home", home, *argv], cwd=ROOT, capture_output=True,
                       text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def tools_called(paths: list[str]) -> dict:
    count = collections.Counter()
    for raw in paths:
        with open(raw, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and e.get("type") == "tool_call":
                    count[str(e.get("tool"))] += 1
    return dict(count)


def stamp(text: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)


def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    work, requirement = os.path.abspath(sys.argv[1]), sys.argv[2]
    research = "--research" in sys.argv
    keep = os.path.abspath(sys.argv[sys.argv.index("--keep") + 1]) if "--keep" in sys.argv else None
    home = os.path.join(work, "home")
    os.makedirs(work, exist_ok=True)
    steps: list[dict] = []
    code, out = fh(home, "init")
    assert code == 0, out
    code, out = fh(home, "submit", requirement, *(["--research"] if research else []))
    assert code == 0, out
    started = time.time()
    db = os.path.join(home, "freehands.db")
    for n in range(MAX_ROUNDS):
        code, out = fh(home, "run", "--wait")
        s = Store(db)
        req = s.requirement("R-1")
        open_qs = [d for d in s.decisions("R-1") if d["status"] == "open"]
        steps.append({"round": n, "exit": code, "status": req["status"], "minutes": round((time.time() - started) / 60, 1),
                      "out": out[-2000:]})
        stamp(f"run {n}: exit {code}, {req['status']}, {len(open_qs)} open question(s)")
        if req["status"] in ("awaiting_acceptance", "delivered", "aborted"):
            s.close()
            break
        if open_qs:
            for d in open_qs:
                options = json.loads(d["options"]) if isinstance(d["options"], str) else d["options"]
                pick = next(i for i, o in enumerate(options) if o != ABORT_OPTION)
                steps.append({"answer": d["id"], "question": d["question"], "options": options, "picked": pick,
                              "detail": (d["detail"] or "")[:500]})
                stamp(f"  answer {d['id']} with {options[pick]!r}: {d['question'][:80]}")
                fh(home, "answer", d["id"], str(pick))
        elif req["status"] == "awaiting_approval":
            steps.append({"approve": "R-1"})
            stamp("  approve the plan as it is")
            c, o = fh(home, "approve", "R-1")
            assert c == 0, o
        elif code not in (0, 3):
            stamp(f"  run exited {code} with nothing for the person to do; trying again")
        s.close()

    s = Store(db)
    sessions = s.sessions("R-1")
    totals = collections.defaultdict(lambda: collections.Counter())
    for x in sessions:
        t = totals[x["harness"] or x["agent"]]
        t["sessions"] += 1
        t["seconds"] += round(x["seconds"] or 0)
        t["tokens_in"] += x["tokens_in"] or 0
        t["tokens_cached"] += x["tokens_cached"] or 0
        t["tokens_out"] += x["tokens_out"] or 0
    tasks = s._all("SELECT * FROM tasks WHERE requirement_id = 'R-1' ORDER BY CAST(SUBSTR(id, 3) AS INTEGER)")
    repo = s.config("repo")
    files = subprocess.run(["git", "-C", repo, "ls-files"], capture_output=True, text=True).stdout.split()
    result = {
        "requirement": requirement, "research_asked": research, "minutes": round((time.time() - started) / 60, 1),
        "status": s.requirement("R-1")["status"],
        "sessions": [{"n": x["n"], "purpose": x["purpose"], "task": x["task_id"], "harness": x["harness"],
                      "ok": x["ok"], "seconds": round(x["seconds"] or 0), "tokens_in": x["tokens_in"],
                      "tokens_cached": x["tokens_cached"], "tokens_out": x["tokens_out"],
                      "error": (x["error"] or "")[:300]} for x in sessions],
        "totals": {k: dict(v) for k, v in totals.items()},
        "research": s.research("R-1"), "references": s.references("R-1"),
        "research_tools": tools_called(glob.glob(os.path.join(home, "raw", "*-R-1-research-*.jsonl"))),
        "summary": s.requirement("R-1")["summary"],
        "tasks": [{"id": t["id"], "kind": t["kind"], "title": t["title"], "status": t["status"], "round": t["round"],
                   "files": json.loads(t["files"]), "spec": t["spec"],
                   "checks": [{"id": c["id"], "text": c["text"], "source": c["source"], "status": c["status"]}
                              for c in s.checks(t["id"], active_only=False)],
                   "defects": [{"id": d["id"], "status": d["status"], "check": d["check_id"], "summary": d["summary"],
                                "round": d.get("round")} for d in s.defects(t["id"])],
                   "spec_revisions": s.spec_revisions(t["id"])} for t in tasks],
        "alignment": s.alignment("R-1"), "align_flags": s.align_flags("R-1"),
        "report": s.requirement("R-1")["report"],
        "decisions": [{"id": d["id"], "question": d["question"], "status": d["status"], "choice": d["choice"],
                       "raised_by": d["raised_by"]} for d in s.decisions("R-1")],
        "refused": [{"role": e["role"], "action": e["action"], "detail": e["detail"][:400]}
                    for e in s.events() if not e["ok"]],
        "steps": steps, "files": files,
    }
    s.close()
    # The delivered project's own tests, if it has any we know how to run.
    if any(f.endswith("package.json") for f in files) and shutil.which("npm"):
        p = subprocess.run(["npm", "test", "--silent"], cwd=repo, capture_output=True, text=True, timeout=600)
        result["tests"] = {"command": "npm test", "exit": p.returncode, "tail": (p.stdout + p.stderr)[-1500:]}
    elif any(f.endswith(".py") for f in files):
        p = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=repo, capture_output=True, text=True, timeout=600)
        if "No module named pytest" in p.stderr:
            p = subprocess.run([sys.executable, "-m", "unittest", "discover"], cwd=repo, capture_output=True, text=True,
                               timeout=600)
        result["tests"] = {"command": " ".join(p.args[1:]), "exit": p.returncode, "tail": (p.stdout + p.stderr)[-1500:]}
    path = os.path.join(work, "full-real.json")
    text = json.dumps(result, ensure_ascii=False, indent=1, default=str)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(os.path.expanduser("~"), "~") + "\n")
    if keep:
        os.makedirs(keep, exist_ok=True)
        shutil.copy(db, os.path.join(keep, "freehands.db"))
        subprocess.run(["git", "-C", repo, "bundle", "create", os.path.join(keep, "repo.bundle"), "--all"],
                       capture_output=True)
    stamp(f"{result['status']} in {result['minutes']} min; written {path}")


if __name__ == "__main__":
    main()
