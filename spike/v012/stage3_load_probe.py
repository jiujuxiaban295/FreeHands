"""Stage 3 probe (2026-12-03): does a real agy go on from its earlier session through FreeHands' own adapter?

The spike verified ACP `session/load` across processes with no MCP server attached. What stage 3 adds, and what
this probe checks with the real scheduler, store and adapter (and a real agy, so it costs tokens):

1. Round one: a new `converse` session. The planner reads the requirement through the `onto` tools and replies.
2. The person says a turn. Round two: the scheduler asks the adapter to load round one's session. Each FreeHands
   session has a token of its own and the earlier one is revoked, so the MCP server handed over at `session/load`
   must be the one agy calls: if agy kept the server of round one, every call would be refused.
3. What agy replays of round one while loading must not be counted as round two's tool calls or text.

It runs the two `converse` sessions only (no plan is made), in an empty directory, on a throwaway home.

    python3 spike/v012/stage3_load_probe.py [OUT.json]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from freehands.home import init_home  # noqa: E402
from freehands.scheduler import Scheduler, open_home  # noqa: E402

REQ = "在 README.md 里加一行项目简介：「这是一个演示项目」。"
LATER = "对了，简介后面再加一行：「作者：演示」。"


def session_facts(store, n: int) -> dict:
    s = next(x for x in store.sessions("R-1") if x["n"] == n)
    calls = [(e["action"], bool(e["ok"]), json.loads(e["detail"]).get("refused", "")[:120])
             for e in store.events() if e["session"] == n]
    return {"purpose": s["purpose"], "ok": bool(s["ok"]), "resumed": bool(s["resumed"]),
            "harness_session": s["harness_session"], "seconds": round(s["seconds"] or 0, 1),
            "tokens_in": s["tokens_in"], "tokens_cached": s["tokens_cached"], "tokens_out": s["tokens_out"],
            "error": s["error"], "store_calls": calls, "final_text": (s["final_text"] or "")[:300]}


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "spike/v012/results/stage3-load-probe.json")
    tmp = tempfile.mkdtemp(prefix="fh-stage3-probe-")
    repo, home, empty = (os.path.join(tmp, x) for x in ("repo", "home", "empty"))
    os.makedirs(repo), os.makedirs(empty)
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(cmd, cwd=repo, check=True, env={**os.environ, "GIT_AUTHOR_NAME": "probe",
                       "GIT_AUTHOR_EMAIL": "probe@example.invalid", "GIT_COMMITTER_NAME": "probe",
                       "GIT_COMMITTER_EMAIL": "probe@example.invalid"})
    init_home(home, repo, None, {"planner": "agy", "implementer": None, "reviewer": None, "researcher": None})
    store, paths = open_home(home)
    store.set_config("timeout", "600")
    sched = Scheduler(store, paths)
    store.act("human", "human", "submit_requirement", text=REQ)

    result: dict = {"agy": subprocess.run(["agy", "--version"], capture_output=True, text=True).stdout.strip(),
                    "requirement": REQ, "said_later": LATER}
    sched.session("R-1", None, "planner", "converse", empty)
    result["round_1"] = session_facts(store, 1)
    result["after_round_1"] = {"status": store.requirement("R-1")["status"], "reading": store.reading("R-1"),
                               "turns": [(t["who"], t["kind"], t["text"]) for t in store.turns("R-1")]}
    if store.requirement("R-1")["status"] not in ("draft", "talking"):
        result["stopped"] = "round one did not end in the conversation"
    else:
        store.act("human", "human", "say", requirement_id="R-1", text=LATER)
        sched.session("R-1", None, "planner", "converse", empty)
        result["round_2"] = session_facts(store, 2)
        result["after_round_2"] = {"status": store.requirement("R-1")["status"], "reading": store.reading("R-1"),
                                   "turns": [(t["who"], t["kind"], t["text"]) for t in store.turns("R-1")]}
        two = result["round_2"]
        result["verdict"] = {
            "loaded_the_earlier_session": two["resumed"] and two["harness_session"] == result["round_1"]["harness_session"],
            "its_calls_carried_the_new_token": bool(two["store_calls"]) and all(ok for _, ok, _ in two["store_calls"]),
            "it_replied_again": any(a == "reply" and ok for a, ok, _ in two["store_calls"]),
            "the_later_turn_is_in_its_reading": "作者" in (store.reading("R-1") or "")
                                                or any("作者" in t[2] for t in result["after_round_2"]["turns"][-1:]),
        }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
