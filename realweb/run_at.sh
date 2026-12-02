#!/bin/bash
# Part L: wait until HH:MM UTC, wait for any other run_l.py to finish, restart the server cold, then run.
# usage: [COLD=1] realweb/run_at.sh HH:MM run_name sites_csv out_json   (HH:MM in the past = start now)
set -u
cd /workspaces/paybrake
target=$(date -u -d "today $1" +%s); now=$(date -u +%s)
[ $target -gt $now ] && sleep $((target - now))
# wait for any other run to finish (runs never overlap)
while pgrep -f "realweb/run_l.py" > /dev/null; do sleep 10; done
PID=$(ss -ltnp 2>/dev/null | grep ':8000 ' | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
[ -n "$PID" ] && kill $PID && sleep 3
if [ "${COLD:-0}" = "1" ]; then  # a true cold-cache run: no judge verdicts or CT ages from earlier runs
  rm -f judge_cache.db ct_cache.db
  echo "cold: deleted judge_cache.db and ct_cache.db (in-memory caches are cleared by the restart)"
fi
setsid nohup paybrake serve > /tmp/paybrake_server_$2.log 2>&1 < /dev/null &
for i in $(seq 1 90); do curl -s -o /dev/null http://127.0.0.1:8000/decisions && break; sleep 1; done
echo "start $(date -u +%H:%M:%S)"
python realweb/run_l.py --run "$2" --sites "$3" --out "$4"
echo "end $(date -u +%H:%M:%S)"
