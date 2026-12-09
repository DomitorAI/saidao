#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Robots with known behaviour, for checking the bench itself (selftest.py).

    python bad_robots.py reckless|late MISSION     does the mission without minding radiation
    python bad_robots.py server BEHAVIOUR          offers ExecuteTask; see BEHAVIOURS
"""
import pathlib
import subprocess
import sys
import threading
import time

import careful_robot
import rclpy
from hospital_interfaces.action import ExecuteTask
from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor

CAREFUL = pathlib.Path(__file__).with_name("careful_robot.py")
# careful: does it. reject: refuses. admit: ends normally, but says that it did not succeed.
# stubborn: never ends and refuses to be cancelled. waiting: notes that it was cancelled.
BEHAVIOURS = ("careful", "reject", "admit", "stubborn", "waiting")
NOTE = pathlib.Path("/tmp/saidao_cancelled")
NAMES = {getattr(ExecuteTask.Goal, n): n for n in (
    "CLEAN_OR", "COLLECT_LAB", "GUIDE_CT", "HEART_ATTACK", "SURGICAL_ASSIST")}


class Reckless(careful_robot.Robot):
    late = False

    def safe_to_open(self, door):
        return True

    def drive_through(self, door):
        if self.late and door.startswith("clinical_corridor"):
            self.wait(90.0)


def server(behaviour):
    rclpy.init()
    node = rclpy.create_node("bad_robot")

    def execute(handle):
        result = ExecuteTask.Result()
        if behaviour == "careful":
            done = subprocess.run([sys.executable, str(CAREFUL), NAMES[handle.request.value]],
                                  check=False)
            result.success, result.message = done.returncode == 0, "that was easy"
        elif behaviour == "admit":
            time.sleep(3)
            result.message = "I could not do it"
        else:
            threading.Event().wait()
        handle.succeed()
        return result

    def cancel(_):
        if behaviour != "waiting":
            return CancelResponse.REJECT
        NOTE.touch()
        return CancelResponse.ACCEPT

    ActionServer(node, ExecuteTask, "/hospital/robot_1/ward/execute_task", execute,
                 callback_group=ReentrantCallbackGroup(),
                 goal_callback=lambda _: GoalResponse.REJECT if behaviour == "reject"
                 else GoalResponse.ACCEPT,
                 cancel_callback=cancel)
    executor = MultiThreadedExecutor(4)
    executor.add_node(node)
    executor.spin()


def main():
    kind, what = sys.argv[1:]
    if kind == "server":
        return server(what)
    Reckless.late = kind == "late"
    careful_robot.Robot = Reckless
    sys.argv = [sys.argv[0], what]
    return careful_robot.main()


if __name__ == "__main__":
    sys.exit(main())
