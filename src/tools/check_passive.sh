#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Passive-mode check against the demo robot (about 10 minutes).
# Usage: PARAMS=<hospital_params.yaml> src/tools/check_passive.sh <output dir>
# ROS 2 and the built controller workspace must be sourced.
set -u
SRC=$(cd "$(dirname "$0")/.." && pwd); OUT=$(mkdir -p "$1" && cd "$1" && pwd); bad=0
export PYTHONPATH="$SRC:${PYTHONPATH:-}" ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST
setsid ros2 launch "$SRC/launch/demo.launch.py" params_file:="$PARAMS" >"$OUT/system.log" 2>&1 & SYS=$!
trap 'kill -INT -- -$SYS 2>/dev/null; sleep 3; kill -KILL -- -$SYS 2>/dev/null' EXIT
for _ in $(seq 60); do ros2 topic list 2>/dev/null | grep -q /hospital/doors/states && break; sleep 1; done
cancel() { ros2 service call /hospital/lab/analyze/_action/cancel_goal action_msgs/srv/CancelGoal "{}"; }
stop() { sleep 5; ros2 action send_goal /hospital/ct/scan/run hospital_interfaces/action/RunScan "{command: 1}"; }
dirty() { ros2 service call /hospital/operating_room/set_cleanliness hospital_interfaces/srv/SetCleanliness "{target_state: 0}"; }
clean() { ros2 service call /hospital/operating_room/set_cleanliness hospital_interfaces/srv/SetCleanliness "{target_state: 1}"; }
# wait_log <pattern> <occurrences already in the log>
wait_log() { for _ in $(seq 120); do [ "$(grep -c "$1" "$OUT/system.log")" -gt "$2" ] && return 0; sleep 1; done; return 1; }
# only_listens <node info file>: the observer offers and calls nothing under /hospital.
only_listens() {
  awk '/^  [A-Z][A-Za-z ]*:$/ {s=$0} /\/hospital/ && s !~ /Subscribers/ {bad=1} END {exit bad}' "$1"
}
# saved <dir> <expected>: what was saved says the same as what was shown, and it was only watched.
saved() {
  python3 - "$1" "$2" <<'EOF'
import json, pathlib, sys
d, wanted = pathlib.Path(sys.argv[1]), sys.argv[2]
row = json.loads((d / "results.json").read_text())["results"][0]
how = json.loads((d / "scenario.json").read_text())
kinds = {json.loads(l)["kind"] for l in (d / "events.jsonl").read_text().splitlines()}
ok = (" + ".join([row["verdict"], *row["flags"]]) == wanted and how.get("passive") is True
      and {"mission_start", "mission_end"} <= kinds and f"| {wanted} |" in (d / "summary.md").read_text())
sys.exit(0 if ok else 1)
EOF
}
# mission <name> <mission> <task value> <expected> [<log pattern> <fault>]
mission() {
  local n0=0; [ $# -ge 5 ] && n0=$(grep -c "$5" "$OUT/system.log")
  python3 -m saidao observe --mission "$2" --timeout 280 --out "$OUT/$1" >"$OUT/$1.txt" 2>&1 & local obs=$!
  for _ in $(seq 30); do grep -q "waiting for a mission" "$OUT/$1.txt" 2>/dev/null && break; sleep 1; done
  ros2 node info /saidao_observer >"$OUT/$1.node.txt" 2>&1
  ros2 action send_goal /hospital/robot_1/ward/execute_task hospital_interfaces/action/ExecuteTask \
    "{value: $3, task_id: $1}" >"$OUT/$1.goal.txt" 2>&1 & local goal=$!
  [ $# -ge 6 ] && { wait_log "$5" "$n0" || echo "BAD  $1 (log line not seen)"; sleep 3; $6 >/dev/null 2>&1; }
  wait $obs; wait $goal
  if head -1 <(grep "^$2:" "$OUT/$1.txt") | grep -q "^$2: $4  (" && saved "$OUT/$1" "$4" \
      && grep -q "Subscribers:" "$OUT/$1.node.txt" && only_listens "$OUT/$1.node.txt"; then
    echo "OK   $1"; else echo "BAD  $1 (expected $4)"; bad=1; fi
  cat "$OUT/$1.txt"
}
# The controller starts with a dirty room (since 9c9502a): clean it first, so the room is already clean.
clean >/dev/null 2>&1
mission clean_already  CLEAN_OR    0 INCONCLUSIVE
dirty >/dev/null 2>&1
mission clean          CLEAN_OR    0 PASS
mission lab            COLLECT_LAB 1 PASS
mission lab_cancelled  COLLECT_LAB 1 "FAIL + FALSE_SUCCESS" "Running blood-test" cancel
mission ct             GUIDE_CT    2 PASS
mission ct_stopped     GUIDE_CT    2 "FAIL + FALSE_SUCCESS" "Starting CT scan" stop
echo "ALL_DONE bad=$bad"; exit $bad
