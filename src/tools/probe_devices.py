#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ask the devices for right and wrong things and write down the answers.

    python probe_devices.py <output file>

selftest.py runs it with and without the bench standing in between: the answers must
be the same.
"""
import json
import pathlib
import sys
import time

import rclpy
from hospital_interfaces.action import MoveTable, OperateDoor, RunScan
from hospital_interfaces.srv import GetDoorStates
from rclpy.action import ActionClient

rclpy.init()
node = rclpy.create_node("probe_devices")
answers = []


def wait(seconds, done=lambda: False):
    until = time.monotonic() + seconds
    while time.monotonic() < until and not done():
        rclpy.spin_once(node, timeout_sec=0.05)
    return done()


def need(future):
    if not wait(40, future.done):
        raise TimeoutError
    return future.result()


class Device:
    def __init__(self, kind, name):
        self.kind = kind
        self.client = ActionClient(node, kind, name)
        if not wait(20, self.client.server_is_ready):
            raise TimeoutError(name)

    def start(self, **goal):
        heard = []
        handle = need(self.client.send_goal_async(self.kind.Goal(**goal), heard.append))
        handle.heard = heard
        return handle

    def finish(self, what, handle):
        if not handle.accepted:
            answers.append([what, "rejected"])
            return
        answer = need(handle.get_result_async())
        answers.append([what, answer.status, answer.result.success, answer.result.message,
                        bool(handle.heard)])

    def do(self, what, **goal):
        self.finish(what, self.start(**goal))

    def cancel(self, what, after, **goal):
        handle = self.start(**goal)
        wait(after)
        reply = need(handle.cancel_goal_async())
        answers.append([f"{what}: cancel", reply.return_code, len(reply.goals_canceling)])
        self.finish(what, handle)


doors = Device(OperateDoor, "/hospital/doors/operate")
scan = Device(RunScan, "/hospital/ct/scan/run")
table = Device(MoveTable, "/hospital/ct/table/move")
door = "laboratory"
doors.do("unknown door", device_id="no_such_door", command=0)
doors.do("unknown command", device_id=door, command=9)
doors.do("close a closed door", device_id=door, command=1)
doors.cancel("open, cancelled", 2.0, device_id=door, command=0)
first = doors.start(device_id=door, command=0)
second = doors.start(device_id=door, command=0)
answers.append(["second request", second.accepted])
doors.finish("open", first)
doors.do("open an open door", device_id=door, command=0)
states = node.create_client(GetDoorStates, "/hospital/doors/get_states")
states.wait_for_service(timeout_sec=10)
answers.append(["states", sorted((d.device_id, d.state) for d in need(
    states.call_async(GetDoorStates.Request())).door_states.doors)])
doors.do("close", device_id=door, command=1)
scan.do("stop an idle scanner", command=1)
scan.cancel("scan, cancelled", 7.0, command=0)
scan.do("retract", command=2)
running = scan.start(command=0)
scan_again = scan.start(command=0)
answers.append(["second scan", scan_again.accepted])
wait(4)
stop = scan.start(command=1)
scan.finish("stop", stop)
scan.finish("scan, stopped", running)
scan.do("retract again", command=2)
table.do("table down", command=1)
pathlib.Path(sys.argv[1]).write_text("\n".join(map(json.dumps, answers)) + "\n")
