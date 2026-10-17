#!/bin/bash
# Crash at two known points, each followed by a resume in a new scheduler process.
W=runs/crash-1
rm -rf $W $W-*.log
state() {
python3 - <<PY
from onto.store import Store
s = Store("$W/onto.db")
print("  task status:", s.status("T-1"), "| declared done but not committed:", bool(s.pending_summary("T-1")))
print("  defects:", ", ".join(f"{d['id']}={d['status']}" for d in s._all("SELECT id, status FROM defects ORDER BY id")))
PY
echo "  uncommitted files in the implementer's worktree: $(git -C $W/impl status --short | tr '\n' ' ')"
echo "  leftover processes: $( (pgrep -f "$W/raw/dsh.patch.yml"; pgrep -f "spike/onto/mcp_server.py") | wc -l | tr -d ' ')"
pkill -9 -f "$W/raw/dsh.patch.yml" 2>/dev/null; pkill -9 -f "spike/onto/mcp_server.py" 2>/dev/null
}
show() { grep -E 'scheduler process|resuming|recovered|^step|\[review\]|\[rework\]|final status|tests on main' $1; }

echo "########## PROCESS 1: crash right after the implementer marks its 2nd defect fixed"
SPIKE_OWN_GROUP=1 SPIKE_KILL_AT=mark_fixed:2 python3 -u loop.py seeded $W > $W-p1.log 2>&1
echo "process 1 exit code: $? (137 = killed by SIGKILL)"; show $W-p1.log; sleep 2; state

echo; echo "########## PROCESS 2: resume; crash right after the implementer declares its work done"
SPIKE_OWN_GROUP=1 SPIKE_KILL_AT=submit_change:1 python3 -u loop.py resume $W > $W-p2.log 2>&1
echo "process 2 exit code: $?"; show $W-p2.log; sleep 2; state

echo; echo "########## PROCESS 3: resume, no more crashes"
python3 -u loop.py resume $W > $W-p3.log 2>&1
echo "process 3 exit code: $?"; show $W-p3.log
