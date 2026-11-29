#!/bin/bash
# Stop for a human -> answer written straight into the store -> resume -> kill mid-session -> resume.
W=runs/hitl-1
rm -rf $W $W-*.log
echo "########## RUN 1: start; a question for a human is already open"
python3 -u loop.py seeded-hitl $W > $W-run1.log 2>&1; echo "run 1 exit code: $?"
grep -E 'scheduler process|^step|WAITING|\[[0-9]\]|sessions in this process' $W-run1.log

echo; echo "########## HUMAN ANSWER: written by the system, no model involved"
python3 loop.py answer $W Q-1 0 --note "要加，错误码用 PAGER-E42" \
  --check "paginate 和 page_count 抛出的每一个 ValueError，消息都必须以 PAGER-E42 开头"

echo; echo "########## RUN 2: resume, then kill the scheduler and its harness mid-rework"
SPIKE_OWN_GROUP=1 python3 -u loop.py resume $W > $W-run2.log 2>&1 &
PID=$!
for i in $(seq 1 300); do
  grep -q 'is `rework`' $W-run2.log 2>/dev/null && break
  kill -0 $PID 2>/dev/null || break
  sleep 1
done
sleep 8
if kill -0 $PID 2>/dev/null; then kill -9 -- -$PID; echo "killed process group $PID with SIGKILL, 8s into the rework session"; else echo "scheduler had already exited before the kill"; fi
wait $PID 2>/dev/null
sleep 3
grep -E 'scheduler process|resuming|^step|\[review\]|\[rework\]' $W-run2.log
echo "--- processes left over from the killed run:"
pgrep -fl "$W/raw/dsh.patch.yml" | cut -c1-120 || true
pgrep -fl "spike/onto/mcp_server.py" | cut -c1-120 || true
echo "(end of list)"
pkill -9 -f "$W/raw/dsh.patch.yml" 2>/dev/null; pkill -9 -f "spike/onto/mcp_server.py" 2>/dev/null
echo "--- what the store and the worktree hold after the kill:"
python3 - <<PY
from onto.store import Store
s = Store("$W/onto.db")
print("task status:", s.status("T-1"), "| submitted but uncommitted:", bool(s.pending_summary("T-1")))
for d in s._all("SELECT id, status, check_id FROM defects ORDER BY id"): print("  defect", d)
PY
echo "uncommitted files in the implementer's worktree:"; git -C $W/impl status --short

echo; echo "########## RUN 3: resume again with a new scheduler process"
python3 -u loop.py resume $W > $W-run3.log 2>&1; echo "run 3 exit code: $?"
cat $W-run3.log
echo; echo "########## CHECK: did the human's exact requirement reach the code?"
grep -n "PAGER-E42" $W/repo/pager.py | head -8
python3 -B -c "
import sys; sys.path.insert(0, '$W/repo')
import pager
for call in (lambda: pager.paginate([1], 0, 1), lambda: pager.page_count(1, 0)):
    try: call(); print('no error raised')
    except ValueError as e: print('ValueError message:', e)
"
