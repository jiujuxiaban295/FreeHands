"""Direction 2, B3: does one sentence in the planner's prompt stop it prescribing the order of internal steps?

In the 2026-11-30 pomodoro run the planner's spec said, for the timer tick: "if the day changed, first reset
today's counts, then subtract the elapsed seconds (not below 0)". The implementer did exactly that, and three
of the four defects came from it. B3's proposal: specs keep interfaces down to the signature, but describe
time, date and state behaviour by the results a user can observe, never by the order of internal steps.

The pomodoro requirement (with the person's answer: a web page) is planned by fresh agy sessions at once, with
the production planner prompt (freehands.prompts.PLAN) and the prototype plan surface (plan_server.py):

  base    the production prompt as it is
  b3-1    the production prompt plus B3's sentence
  b3-2    the same, a second time

    python3 spike/v02/b3_plan.py <work dir> [variant ...]      (default: base b3-1 b3-2; also b3v2-1 b3v2-2)

The sentence's example is deliberately not about timers, midnight or sleep. COSTS REAL TOKENS (agy).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import realrun  # noqa: E402
from realrun import dump  # noqa: E402
import plan_probe  # noqa: E402,F401  (attaches plan_server.py to the ACP adapter)
from freehands import adapters, gitops, prompts  # noqa: E402
from freehands.adapters import base  # noqa: E402
from research import ANSWERS, REQUIREMENT  # noqa: E402

B3 = (" In a part's spec, describe behaviour that depends on time, dates or state by the results a user can observe, "
      "and leave the order of internal steps to the implementer: write \"a payment made before the cut-off counts "
      "on that day, however late it is processed\", not \"first roll the date over, then add the payment\". "
      "Interfaces between parts are still written down to the signature.")
# Second wording, after the first run (2026-11-30): with "interfaces between parts" only, a one-part plan lost every
# function signature. Signatures stay for the functions the tests call too.
B3V2 = (" In a part's spec, describe behaviour that depends on time, dates or state by the results a user can observe, "
        "and leave the order of internal steps to the implementer: write \"a payment made before the cut-off counts "
        "on that day, however late it is processed\", not \"first roll the date over, then add the payment\". "
        "Still write down to the signature every interface between parts and every function the tests call, even "
        "when the plan has one part.")
# The production prompt took B3V2 in as prompts.OUTCOMES (2026-11-30); the probes ran on the prompt before that.
BEFORE = prompts.PLAN.replace(" " + getattr(prompts, "OUTCOMES", "\0"), "")
VARIANTS = {"base": BEFORE, "b3-1": BEFORE + B3, "b3-2": BEFORE + B3, "b3v2-1": BEFORE + B3V2, "b3v2-2": BEFORE + B3V2}


def plan_once(work: str, key: str, prompt: str) -> dict:
    d = os.path.join(work, key)
    os.makedirs(d, exist_ok=True)
    req, out, logf = (os.path.join(d, n) for n in ("requirement.json", "plan.json", "calls.jsonl"))
    with open(req, "w", encoding="utf-8") as f:
        json.dump({"text": REQUIREMENT, "human_answers": ANSWERS}, f, ensure_ascii=False)
    repo = os.path.join(d, "repo")
    gitops.init_repo(repo)
    realrun._local.cancel, realrun._local.goal_errors = threading.Event(), []
    launch = base.Launch(cwd=repo, prompt=prompt, role="planner", purpose="plan", writable=False,
                         mcp_env={"PLAN_REQ": req, "PLAN_OUT": out, "PLAN_LOG": logf},
                         raw_path=os.path.join(d, "raw.jsonl"),
                         goal=lambda: os.path.exists(out) or os.path.exists(out + ".question"),
                         nudge=prompts.CONTINUE, max_nudges=2, stall=900, churn=2400)
    run = adapters.run("agy", launch)
    result = {"key": key, "ok": run.ok, "seconds": round(run.seconds), "tokens_in": run.tokens_in,
              "tokens_out": run.tokens_out, "error": run.error[:400],
              "plan": json.load(open(out, encoding="utf-8")) if os.path.exists(out) else None,
              "question": json.load(open(out + ".question", encoding="utf-8")) if os.path.exists(out + ".question") else None}
    print(f"[{time.strftime('%H:%M:%S')}] {key}: ok={run.ok} {run.seconds:.0f}s in={run.tokens_in:,} "
          f"plan={'yes' if result['plan'] else 'no'} question={'yes' if result['question'] else 'no'} {run.error[:120]}",
          flush=True)
    return result


def main() -> None:
    work = os.path.abspath(sys.argv[1])
    os.makedirs(work, exist_ok=True)
    results: dict = {}

    def one(key: str) -> None:
        results[key] = plan_once(work, key, VARIANTS[key])

    keys = sys.argv[2:] or ["base", "b3-1", "b3-2"]
    threads = [threading.Thread(target=one, args=(k,), daemon=True) for k in keys]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            t.join(timeout=0.5)
    dump(os.path.join(work, "plans.json"), {"requirement": REQUIREMENT, "answers": ANSWERS, "b3": B3, "b3v2": B3V2,
                                            "results": results})
    print("written", os.path.join(work, "plans.json"))


if __name__ == "__main__":
    main()
