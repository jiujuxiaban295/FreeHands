"""Direction 5 with real harnesses, through the formal scheduler (design 5.11, milestone M10): agy plans, dsh researches.

    python3 spike/v02/research_real.py <work dir> [--runs N]

Each run makes a fresh FreeHands home with an empty repository, submits the pomodoro requirement with
--research, and drives `freehands run` until the plan waits for the person's approval. A question from the planner
is answered with the web option, as the person did on 2026-11-30. It stops there: nothing is approved, so no
implementer or reviewer runs (no Codex). Runs go at the same time, one home each.

Written per run, as JSON: every session (purpose, harness, time, tokens, error), the research (focus, status,
note), the references, the plan summary, refused actions, and the tools the researcher's harness actually called
(read from its raw log), which shows whether anything but web search and fetch was used.
COSTS REAL TOKENS (agy, DeepSeek).
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from freehands.store import Store  # noqa: E402

REQUIREMENT = "帮我开发一个番茄钟"


def fh(home: str, *argv: str, timeout: float = 1800) -> tuple[int, str]:
    p = subprocess.run([sys.executable, "-m", "freehands", "--home", home, *argv], cwd=ROOT, capture_output=True,
                       text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def tools_called(raw_path: str) -> list[str]:
    names = []
    with open(raw_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("type") == "tool_call":
                names.append(str(e.get("tool")))
    return names


def run_once(work: str, i: int) -> dict:
    home = os.path.join(work, f"home-{i}")
    log = []
    code, out = fh(home, "init")
    assert code == 0, out
    code, out = fh(home, "submit", REQUIREMENT, "--research")
    assert code == 0, out
    started = time.time()
    for _ in range(4):
        code, out = fh(home, "run")
        log.append({"exit": code, "out": out[-3000:]})
        s = Store(os.path.join(home, "freehands.db"))
        req = s.requirement("R-1")
        decision = s.open_decision("R-1")
        if req["status"] == "awaiting_approval" or code not in (3,):
            s.close()
            break
        if decision:
            options = json.loads(decision["options"]) if isinstance(decision["options"], str) else decision["options"]
            pick = next((n for n, o in enumerate(options) if "网页" in o or "浏览器" in o), 0)
            log.append({"question": decision["question"], "options": options, "picked": pick})
            fh(home, "answer", decision["id"], str(pick))
        s.close()
    s = Store(os.path.join(home, "freehands.db"))
    sessions = s.sessions("R-1")
    research_tools = []
    for raw in glob.glob(os.path.join(home, "raw", "*-R-1-research-*.jsonl")):
        research_tools += tools_called(raw)
    result = {
        "run": i, "minutes": round((time.time() - started) / 60, 1),
        "status": s.requirement("R-1")["status"],
        "sessions": [{"purpose": x["purpose"], "harness": x["harness"], "ok": x["ok"], "seconds": round(x["seconds"] or 0),
                      "tokens_in": x["tokens_in"], "tokens_cached": x["tokens_cached"], "tokens_out": x["tokens_out"],
                      "error": (x["error"] or "")[:300]} for x in sessions],
        "research": s.research("R-1"), "references": s.references("R-1"),
        "summary": s.requirement("R-1")["summary"],
        "parts": [{"title": t["title"], "spec": t["spec"], "checks": [c["text"] for c in s.checks(t["id"])]}
                  for t in s._active_tasks("R-1")],
        "refused": [{"role": e["role"], "action": e["action"], "detail": e["detail"][:400]}
                    for e in s.events() if not e["ok"]],
        "research_tools": research_tools, "log": log}
    s.close()
    print(f"[{time.strftime('%H:%M:%S')}] run {i}: {result['status']} in {result['minutes']} min, "
          f"{len(result['references'])} references, research {result['research'] and result['research']['status']}, "
          f"tools {sorted(set(research_tools))}", flush=True)
    return result


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    work = os.path.abspath(sys.argv[1])
    runs = int(sys.argv[sys.argv.index("--runs") + 1]) if "--runs" in sys.argv else 1
    os.makedirs(work, exist_ok=True)
    results: dict[int, dict] = {}

    def one(i: int) -> None:
        try:
            results[i] = run_once(work, i)
        except Exception as e:  # keep the other runs going
            results[i] = {"run": i, "crashed": f"{type(e).__name__}: {e}"}

    threads = [threading.Thread(target=one, args=(i,)) for i in range(1, runs + 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    path = os.path.join(work, "m10-real-research.json")
    text = json.dumps([results[i] for i in sorted(results)], ensure_ascii=False, indent=1, default=str)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(os.path.expanduser("~"), "~") + "\n")
    print("written", path)


if __name__ == "__main__":
    main()
