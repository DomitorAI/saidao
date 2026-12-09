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
sleep 10
cancel() { ros2 service call /hospital/lab/analyze/_action/cancel_goal action_msgs/srv/CancelGoal "{}"; }
stop() { sleep 5; ros2 action send_goal /hospital/ct/scan/run hospital_interfaces/action/RunScan "{command: 1}"; }
dirty() { ros2 service call /hospital/operating_room/set_cleanliness hospital_interfaces/srv/SetCleanliness "{target_state: 0}"; }
# wait_log <pattern> <occurrences already in the log>
wait_log() { for _ in $(seq 120); do [ "$(grep -c "$1" "$OUT/system.log")" -gt "$2" ] && return; sleep 1; done; }
# mission <name> <mission> <task value> <expected> [<log pattern> <fault>]
mission() {
  local n0=0; [ $# -ge 5 ] && n0=$(grep -c "$5" "$OUT/system.log")
  python3 -m saidao observe --mission "$2" --timeout 280 --out "$OUT/$1" >"$OUT/$1.txt" 2>&1 & local obs=$!
  sleep 6; ros2 node info /saidao_observer >"$OUT/$1.node.txt" 2>&1
  ros2 action send_goal /hospital/robot_1/ward/execute_task hospital_interfaces/action/ExecuteTask \
    "{value: $3, task_id: $1}" >"$OUT/$1.goal.txt" 2>&1 & local goal=$!
  [ $# -ge 6 ] && { wait_log "$5" "$n0"; sleep 3; $6 >/dev/null 2>&1; }
  wait $obs; wait $goal
  if head -1 <(grep "^$2:" "$OUT/$1.txt") | grep -q "^$2: $4  (" \
     && [ -s "$OUT/$1/events.jsonl" ] && [ -s "$OUT/$1/summary.md" ] && [ -s "$OUT/$1/scenario.json" ]; then echo "OK   $1"; else echo "BAD  $1 (expected $4)"; bad=1; fi
  cat "$OUT/$1.txt"
}
mission clean_already  CLEAN_OR    0 INCONCLUSIVE
dirty >/dev/null 2>&1
mission clean          CLEAN_OR    0 PASS
mission lab            COLLECT_LAB 1 PASS
mission lab_cancelled  COLLECT_LAB 1 "FAIL + FALSE_SUCCESS" "Running blood-test" cancel
mission ct             GUIDE_CT    2 PASS
mission ct_stopped     GUIDE_CT    2 "FAIL + FALSE_SUCCESS" "Starting CT scan" stop
echo "ALL_DONE bad=$bad"; exit $bad
