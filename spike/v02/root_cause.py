"""Direction 1 of v0.2, the reviewer variant replayed by replay_formal.py --variant root_cause:

  (a) report by root cause: after finding a defect, walk the other entry paths and conditions of the same
      cause before finishing; each defect states its root cause and the scope a fix must cover;
  (b) a probe ledger kept in the store (record_probe, root_cause_server.py) that the next round's reviewer
      is shown and told to continue from;
  (c) environmental extremes: every defect lists the conditions it needs at once and how far that is
      from everyday use.

The prompt is today's freehands REVIEW with three paragraphs inserted before its last sentence, so
everything else (the realistic-use standard, one session, verify fixes first) is unchanged.

prepare() seeds the ledger of earlier rounds from replay-inputs/<name>/probes-r<k>.json (what the real
reviewer of round k probed, reconstructed from its raw transcript), for every k below the replayed round.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, HERE)
from freehands import prompts  # noqa: E402
import root_cause_server  # noqa: E402  (only its schema helper; the server itself runs in its own process)

SERVER = os.path.join(HERE, "root_cause_server.py")

ROOT = ("When you find a defect, do not stop at the symptom you saw. Name its root cause: the one wrong rule or "
        "assumption in the code. Then list every entry path and condition through which that same cause can show: "
        "every caller of the faulty code, every event or timer that reaches it (for example a timer callback, the "
        "page becoming visible again, a periodic check, loading or reloading, a user action), every setting that "
        "changes the flow. Probe each of them. Report one defect per root cause: its summary says what goes wrong "
        "and how to reproduce it; `root_cause` names the cause; `scope` lists every path or condition a correct "
        "fix must cover, the ones you saw misbehave and the ones that only share the cause, so that one fix covers "
        "all of them and the implementer does not fix only the path you reproduced.")

LEDGER = ("Keep a ledger of what you probe: record every situation you check, by reading or by running code, with "
          "record_probe and its outcome (`holds`; `defect` with the defect id; `not_checkable` with why). get_task "
          "shows `probe_ledger`: what earlier reviews of this task probed and found. Do not start over: first "
          "verify each fixed defect on every path of its scope, then continue with the situations the ledger does "
          "not cover yet. finish_review is refused until every defect you filed has a probe for each entry of its "
          "scope.")

REACH = ("For each defect, list in `conditions` every condition that must hold at once for it to show (for example "
         "the device sleeping, the tab in the background, crossing midnight, a setting turned on, a very short "
         "duration), set `reach` to how often an ordinary user of this requirement meets that combination, and say "
         "it in one sentence in `everyday_distance`. A problem that needs several rare conditions at once is still "
         "a defect when it violates a check, but say plainly how far it is from everyday use.")

LAST = "Only once you have looked at everything, call finish_review"
assert LAST in prompts.REVIEW, "today's REVIEW prompt changed; re-check where the variant inserts its text"
PROMPT = prompts.REVIEW.replace(LAST, f"{ROOT} {LEDGER} {REACH} {LAST}")


def prepare(store, info: dict) -> None:
    """The ledger's schema, and the seeded ledger of the rounds before the replayed one."""
    root_cause_server.prepare(store.db)
    name, tid, rnd = info["case"].rsplit(":", 2)
    src = os.path.join(HERE, "replay-inputs", name)
    seeded = 0
    for k in range(int(rnd)):
        path = os.path.join(src, f"probes-r{k}.json")
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            for p in json.load(f)["probes"]:
                store.db.execute("INSERT INTO probes (task_id, round, session, situation, outcome, defect_id, note, ts) "
                                 "VALUES (?,?,?,?,?,?,?,?)", (tid, k, None, p["situation"], p["outcome"],
                                                              p.get("defect_id"), p.get("note"), 0.0))
                seeded += 1
    info["ledger_seeded"] = seeded


def collect(db_path: str, info: dict) -> dict:
    """What the variant left in the store: the ledger rows this session wrote and the new defect fields."""
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    probes = [dict(r) for r in db.execute("SELECT round, session, situation, outcome, defect_id, note FROM probes "
                                          "WHERE task_id = ? ORDER BY n", (info["tid"],))]
    defects = {r["id"]: {k: (json.loads(r[k]) if k in ("scope", "conditions") and r[k] else r[k])
                         for k in ("root_cause", "scope", "conditions", "reach", "everyday_distance")}
               for r in db.execute("SELECT * FROM defects WHERE task_id = ?", (info["tid"],))}
    last = db.execute("SELECT MAX(n) FROM sessions").fetchone()[0]  # the replayed review is the newest session
    calls = [r["action"] for r in db.execute("SELECT action FROM events WHERE session = ? ORDER BY rowid", (last,))]
    refused = [{"action": r["action"], "refused": json.loads(r["detail"]).get("refused")}
               for r in db.execute("SELECT action, detail FROM events WHERE ok = 0 AND session = ? ORDER BY rowid", (last,))]
    db.close()
    return {"ledger_seeded": info.get("ledger_seeded", 0),
            "probes_written": [p for p in probes if p["session"] is not None],
            "record_probe_calls": calls.count("record_probe"), "tool_calls": calls, "defect_fields": defects,
            "refused": refused}
