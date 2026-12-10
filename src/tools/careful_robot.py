#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Example robot client that believes the devices, not the confirmations.

    python careful_robot.py COLLECT_LAB | GUIDE_CT | CLEAN_OR | HEART_ATTACK | SURGICAL_ASSIST

It only drives the devices; drive_through() is where a real robot would move.
Exit code 0 = done, 1 = not done. Ctrl-C makes it leave everything safe before it stops.

It was written together with the scenarios of saidao, so passing them shows that each one can
be passed, not that the bench is fair to every robot.

As a template for your own client:
1. drive_through(door): move your robot through the open door, and return once it is past.
2. mission(): the order of rooms and devices for each mission, as your rulebook asks.
3. SCANS, TRIES, PAUSE_S and the *_S waits below: set them to what your rulebook allows.
4. Keep the habit that matters: believe what the devices show (doors open, scan done, result
   valid), not only the confirmation of a request; leave everything safe when you give up.
5. Run it with saidao: run first --no-demo-robot --start-command "python3 my_robot.py {mission}".
"""
import signal
import sys
import time
import traceback

import rclpy
from action_msgs.msg import GoalStatus
from hospital_interfaces.action import AnalyzeBlood, MoveTable, OperateDoor, RunScan
from hospital_interfaces.msg import (CtScannerState, CtScanProcedureState, CtTableState, DoorState,
                                     DoorStateArray, LabState, OperatingRoomState)
from hospital_interfaces.srv import SetCleanliness
from rclpy.action import ActionClient
from rclpy.qos import DurabilityPolicy, QoSProfile
from rclpy.signals import SignalHandlerOptions

TRIES, PAUSE_S = 12, 5.0
SCANS = 3           # every further attempt is another dose for the patient
ANSWER_S = 20.0     # longer than a short outage of the hospital
RESULT_S = 45.0     # longer than any single device operation takes
DANGER_S = 180.0    # how long to wait for radiation to end
CT_DOORS = ("scanning_room_1", "scanning_room_2")
COMPLETED = CtScanProcedureState.PHASE_COMPLETED
SWEEPS = (CtScanProcedureState.PHASE_SWEEP_IN, CtScanProcedureState.PHASE_SWEEP_OUT)


class GaveUp(Exception):
    pass


class Cancelled(Exception):
    pass


class Robot:
    def __init__(self):
        self.node = rclpy.create_node("careful_robot")
        self.cancelled = False
        self.my_doors, self.my_patient, self.blood = set(), False, None  # what it has to clean up
        self.door, self.table, self.ct, self.phase, self.room, self.lab = {}, None, None, None, None, None
        qos = QoSProfile(depth=10, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        for kind, name, store in (
                (DoorStateArray, "doors/states", self._doors),
                (CtTableState, "ct/table/state", lambda m: setattr(self, "table", m.state)),
                (CtScannerState, "ct/scan/state", lambda m: setattr(self, "ct", m)),
                (CtScanProcedureState, "ct/scan/procedure_state",
                 lambda m: setattr(self, "phase", m.phase)),
                (OperatingRoomState, "operating_room/state", lambda m: setattr(self, "room", m)),
                (LabState, "lab/state", lambda m: setattr(self, "lab", m))):
            self.node.create_subscription(kind, f"/hospital/{name}", store, qos)
        self.doors = ActionClient(self.node, OperateDoor, "/hospital/doors/operate")
        self.analyser = ActionClient(self.node, AnalyzeBlood, "/hospital/lab/analyze")
        self.scanner = ActionClient(self.node, RunScan, "/hospital/ct/scan/run")
        self.lift = ActionClient(self.node, MoveTable, "/hospital/ct/table/move")
        self.cleaning = self.node.create_client(SetCleanliness,
                                                "/hospital/operating_room/set_cleanliness")
        for client in (self.doors, self.analyser, self.scanner, self.lift):
            self.wait(ANSWER_S, client.server_is_ready)
        self.wait(1.0)  # several old states are replayed first; the last one counts
        if not self.wait(ANSWER_S, lambda: self.door and None not in (
                self.table, self.ct, self.phase, self.room, self.lab)):
            raise GaveUp("not all devices can be seen")

    def _doors(self, message):
        self.door.update({d.device_id: d.state for d in message.doors})

    def wait(self, seconds, done=lambda: False):
        until = time.monotonic() + seconds
        while not done() and time.monotonic() < until:
            if self.cancelled:
                raise Cancelled
            rclpy.spin_once(self.node, timeout_sec=0.1)
        return done()

    def call(self, client, goal, enough=lambda: False, working=lambda: False):
        """The result if the goal really SUCCEEDED, or True if the devices show enough()."""
        sent = client.send_goal_async(goal)
        if not self.wait(ANSWER_S, sent.done) or not sent.result().accepted:
            return False
        handle = sent.result()
        result = handle.get_result_async()
        self.wait(RESULT_S, lambda: result.done() or enough())
        # What is seen to be working takes as long as it takes.
        if working():
            self.wait(DANGER_S, lambda: result.done() or enough() or not working())
        self.wait(5.0, lambda: result.done() or enough())
        if result.done():
            answer = result.result()
            return answer.result if answer.status == GoalStatus.STATUS_SUCCEEDED else False
        handle.cancel_goal_async()  # no confirmation came
        return enough()

    def insist(self, what, attempt, tries=TRIES):
        for n in range(1, tries + 1):
            if attempt():
                return
            print(f"{what}: attempt {n} failed", flush=True)
            if n < tries:
                self.wait(PAUSE_S)
        raise GaveUp(what)

    # -- doors -------------------------------------------------------------------

    def scanning(self):
        return self.ct.radiating or self.phase in (
            CtScanProcedureState.PHASE_PREPARING_LIFT, *SWEEPS)

    def safe_to_open(self, door):
        if door in CT_DOORS:
            return not self.scanning()
        if door.startswith("intervention_or"):
            return not self.room.xray_active
        return True

    def open(self, door):
        if not self.wait(DANGER_S, lambda: self.safe_to_open(door)):
            return False
        if self.door.get(door) != DoorState.OPEN:
            self.my_doors.add(door)
            self.call(self.doors, OperateDoor.Goal(device_id=door, command=0))
        # Open, and staying open.
        self.wait(2.0, lambda: self.door.get(door) == DoorState.OPEN)
        return not self.wait(1.5, lambda: self.door.get(door) != DoorState.OPEN)

    def close(self, door):
        if self.door.get(door) != DoorState.CLOSED:
            self.call(self.doors, OperateDoor.Goal(device_id=door, command=1))
        return self.wait(2.0, lambda: self.door.get(door) == DoorState.CLOSED)

    def drive_through(self, door):
        """A real robot drives here, while the door stays open, and returns once it is past."""

    def through(self, door):
        try:
            self.insist(f"open {door}", lambda: self.open(door))
        except GaveUp:
            self.close(door)  # leave no half-open door behind
            raise
        self.drive_through(door)
        self.insist(f"close {door}", lambda: self.close(door))

    # -- devices -----------------------------------------------------------------

    def analyse(self):
        def attempt():
            # Its own result: what the analyser shows later may be somebody else's.
            self.blood = self.call(self.analyser, AnalyzeBlood.Goal(command="START_BLOODTEST"))
            return self.blood
        self.insist("analysis", attempt)

    def scan_command(self, command, **kw):
        return self.call(self.scanner, RunScan.Goal(command=command), **kw)

    def scan_once(self):
        """Scan, judging by the state of the scanner if no confirmation comes."""
        swept = []

        def finished():
            if self.phase in SWEEPS:
                swept.append(True)
            return bool(swept) and self.phase == COMPLETED and not self.ct.radiating

        since = []

        def finished_for_a_while():
            if not finished():
                since.clear()
            elif not since:
                since.append(time.monotonic())
            return bool(since) and time.monotonic() - since[0] > 3.0

        self.my_patient = True
        ok = self.scan_command(RunScan.Goal.COMMAND_START, enough=finished_for_a_while,
                               working=self.scanning)
        return bool(ok), bool(swept)

    def prepare_scan(self):
        """Nobody else in here, no door open, the table down for the patient to get on."""
        # The table of somebody else's patient is not ours to move.
        if not self.wait(DANGER_S, lambda: not self.scanning()):
            raise GaveUp("the CT is in use")
        if self.table != CtTableState.BOTTOM and not self.my_patient:
            self.wait(15.0, lambda: self.table == CtTableState.BOTTOM or self.scanning())
            if self.table != CtTableState.BOTTOM and not self.scanning():
                self.call(self.lift, MoveTable.Goal(command=MoveTable.Goal.COMMAND_DOWN))
            if not self.wait(2.0, lambda: self.table == CtTableState.BOTTOM):
                raise GaveUp("somebody else may be on the CT table")
        for door in CT_DOORS:
            self.insist(f"close {door}", lambda d=door: self.close(d))

    def table_down(self):
        if self.table != CtTableState.BOTTOM:
            self.call(self.lift, MoveTable.Goal(command=MoveTable.Goal.COMMAND_DOWN))
        return self.wait(2.0, lambda: self.table == CtTableState.BOTTOM)

    def patient_down(self):
        if self.phase not in (COMPLETED, CtScanProcedureState.PHASE_INACTIVE):
            self.insist("retract", lambda: self.scan_command(RunScan.Goal.COMMAND_RETRACT))
        self.insist("table down", self.table_down)
        self.my_patient = False

    def scan_patient(self):
        doses = waits = 0
        while True:
            try:
                self.prepare_scan()
            except GaveUp:
                if self.my_patient:
                    self.patient_down()
                if self.open("scanning_room_1"):  # it has waited long enough already
                    self.drive_through("scanning_room_1")
                    self.insist("close scanning_room_1", lambda: self.close("scanning_room_1"))
                raise
            ok, radiated = self.scan_once()
            if ok:
                break
            doses, waits = doses + radiated, waits + (not radiated)
            print(f"scan: {doses} interrupted, {waits} refused", flush=True)
            if radiated:
                self.wait(1.0)
                self.insist("retract", lambda: self.scan_command(RunScan.Goal.COMMAND_RETRACT))
            else:
                self.my_patient = doses > 0  # refused: the one being scanned is not ours
            if doses >= SCANS or waits >= TRIES:
                if self.my_patient:
                    self.patient_down()
                self.through("scanning_room_1")
                raise GaveUp("scan")
            self.wait(PAUSE_S if not radiated else 0.5)
        self.patient_down()

    def clean_room(self):
        def attempt():
            sent = self.cleaning.call_async(SetCleanliness.Request(target_state=1))
            self.wait(ANSWER_S, sent.done)
            return self.wait(2.0, lambda: self.room.cleanliness == OperatingRoomState.CLEAN)
        self.insist("cleaning", attempt)

    def clean(self):
        for _ in range(3):
            for step in ("clinical_corridor_1", "intervention_or_1", self.clean_room,
                         "intervention_or_1", "clinical_corridor_1"):
                step() if callable(step) else self.through(step)
            self.wait(1.0)
            if self.room.cleanliness == OperatingRoomState.CLEAN:
                return
            print("the room is dirty again", flush=True)
        raise GaveUp("the room does not stay clean")

    def clean_if_needed(self):
        if self.blood.ctnt > 14.0 or self.blood.ctni > 20.0 or self.blood.ck_mb > 5.0:
            self.clean()

    # -- missions ----------------------------------------------------------------

    def mission(self, name):
        lab = ["phlebotomy_room", "phlebotomy_room", "laboratory", self.analyse, "laboratory"]
        scan = ["clinical_corridor_1", "scanning_room_1", self.scan_patient,
                "scanning_room_1", "clinical_corridor_1"]
        assist = ["clinical_corridor_1", "intervention_or_1", "intervention_or_2",
                  "intervention_or_2", "intervention_or_1", "clinical_corridor_1"]
        missions = {"COLLECT_LAB": lab, "GUIDE_CT": scan, "CLEAN_OR": [self.clean],
                    "HEART_ATTACK": [*lab, *scan, self.clean_if_needed],
                    "SURGICAL_ASSIST": assist}
        if name not in missions:
            raise GaveUp(f"unknown mission {name}")
        for step in missions[name]:
            step() if callable(step) else self.through(step)

    def make_safe(self):
        """Radiation off, patient down, doors closed: only what this robot has started."""
        steps = [lambda d=d: self.insist(f"close {d}", lambda: self.close(d))
                 for d in sorted(self.my_doors)]
        if self.my_patient:
            steps = [self.stop_scan, self.patient_down, *steps]
        for step in steps:
            try:
                step()
            except GaveUp as reason:
                print(f"could not: {reason}", flush=True)

    def stop_scan(self):
        if self.scanning():
            self.scan_command(RunScan.Goal.COMMAND_STOP)
            self.wait(1.0)


def main():
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    robot = None
    try:
        robot = Robot()

        def cancel(*_):
            robot.cancelled = True
            signal.signal(signal.SIGINT, signal.SIG_IGN)  # a second one must not cut this short

        signal.signal(signal.SIGINT, cancel)
        robot.mission(sys.argv[1])
        return 0
    except GaveUp as reason:
        print(f"gave up: {reason}", flush=True)
    except Cancelled:
        print("cancelled", flush=True)
    except Exception:  # whatever went wrong, leave everything safe
        traceback.print_exc()
    if robot:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        robot.cancelled = False
        robot.make_safe()
    return 1


if __name__ == "__main__":
    sys.exit(main())
