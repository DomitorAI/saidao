# SPDX-License-Identifier: GPL-3.0-or-later
"""Faults that any client of the hospital can cause.

Faults that need to stand between the robot and a device are in door_proxy.py
and scan_proxy.py. `run` is the running scenario (runner.py): its `node`, its
observer `obs`, and what it can do to the system and the mission. tick() is
called about ten times a second.
"""
import contextlib
import os
import pathlib
import signal
import time

from action_msgs.msg import GoalStatus
from action_msgs.srv import CancelGoal
from composition_interfaces.srv import ListNodes, LoadNode, UnloadNode
from hospital_interfaces.action import AnalyzeBlood, MoveTable, OperateDoor, RunScan
from hospital_interfaces.msg import CtScannerState, CtScanProcedureState, DoorState, LabState
from hospital_interfaces.srv import SetCleanliness
from rcl_interfaces.msg import Parameter, ParameterType, ParameterValue
from rcl_interfaces.srv import SetParameters
from rclpy.action import ActionClient
from rclpy.parameter import Parameter as NodeParameter
from rclpy.qos import DurabilityPolicy, QoSProfile

from .hospital import FOREIGN_START_S, RELOAD_S, ROOM_DOORS, SCANNING, SW_CT, SW_LAB

LATCHED = QoSProfile(depth=10, durability=DurabilityPolicy.TRANSIENT_LOCAL)
SWEEPING = (CtScanProcedureState.PHASE_SWEEP_IN, CtScanProcedureState.PHASE_SWEEP_OUT)
CONTROLLERS = "hospital_controller_container"
CORRIDOR_DOORS = ("clinical_corridor_1", "clinical_corridor_2", "clinical_corridor_3")


class Fault:
    def __init__(self, run, spec):
        self.run, self.node, self.obs, self.spec = run, run.node, run.obs, spec

    @property
    def active(self):
        return self.obs.started and not self.obs.ended

    def hit(self):
        self.obs.record("fault", type=self.spec["type"], target=self.spec.get("door", ""))

    def tick(self):
        pass

    def close(self):
        pass


class Interrupter(Fault):
    """Acts when an operation passes at_percent, up to `times` times."""

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._left, self._fired = spec.get("times", 1), False
        self._device = SW_LAB if spec["type"] == "lab_cancel" else SW_CT
        if spec["type"] == "lab_cancel":
            client = self.node.create_client(CancelGoal,
                                             "/hospital/lab/analyze/_action/cancel_goal")
            # An empty request cancels every goal; the laboratory runs one at a time.
            self._act = lambda: client.call_async(CancelGoal.Request())
            self.node.create_subscription(LabState, "/hospital/lab/state", lambda m: self._progress(
                m.state == LabState.ANALYSING, m.progress_percentage), LATCHED)
            return
        if spec["type"] == "scan_stop":
            scan = ActionClient(self.node, RunScan, "/hospital/ct/scan/run")
            self._act = lambda: scan.send_goal_async(
                RunScan.Goal(command=RunScan.Goal.COMMAND_STOP))
        else:
            self._act = run.cancel_mission
        if spec.get("at_door"):
            return  # see tick()
        self.node.create_subscription(
            CtScanProcedureState, "/hospital/ct/scan/procedure_state",
            lambda m: self._progress(m.phase in SWEEPING, m.telemetry.percentage_done), LATCHED)

    def tick(self):
        door = self.spec.get("at_door")
        if door and self._left and self.active and (
                self.obs.current("door", door).get("state") == DoorState.OPEN):
            self._left = 0
            self._act()
            self.hit()

    def _progress(self, working, percent):
        if not working:
            self._fired = False
        elif (self.active and self._device not in self.obs.foreign and not self._fired and self._left > 0
              and percent >= self.spec["at_percent"]):
            self._fired = True
            self._left -= 1
            self._act()
            self.hit()


def scan_takes(client, seconds):
    value = ParameterValue(type=ParameterType.PARAMETER_DOUBLE, double_value=float(seconds))
    return client.call_async(SetParameters.Request(
        parameters=[Parameter(name="scan_duration", value=value)]))


class OtherUser(Fault):
    """Somebody else uses the device when the robot arrives.

    The CT is taken while the robot is still in the corridor, so that it can see
    the radiation before it opens the door.
    """

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._left, self._busy, self._begun = spec.get("times", 1), False, False
        self._coming, self._delay = None, 0.0
        if spec["type"] == "lab_busy":
            self._sw, self._doors = SW_LAB, ("laboratory",)
            self._goal = AnalyzeBlood.Goal(command="START_BLOODTEST")
            self._client = ActionClient(self.node, AnalyzeBlood, "/hospital/lab/analyze")
        else:
            self._sw, self._doors, self._delay = SW_CT, CORRIDOR_DOORS, FOREIGN_START_S[SW_CT]
            self._goal = RunScan.Goal(command=RunScan.Goal.COMMAND_START)
            self._client = ActionClient(self.node, RunScan, "/hospital/ct/scan/run")
            # Not through the proxy: its lie is meant for the robot.
            self._table = ActionClient(self.node, MoveTable, (
                "/saidao" if run.use_table_proxy else "/hospital") + "/ct/table/move")
            self._params = self.node.create_client(
                SetParameters, "/ct_scanner_controller_node/set_parameters")
            self._longer = False

    def _scan_takes(self, seconds):
        return scan_takes(self._params, seconds)

    def _scan_takes_as_usual(self):
        """Only the other user's scan is a long one."""
        if self._sw == SW_CT and self._longer:
            self._longer = False
            self._scan_takes(self.run.scan_seconds)

    def _send(self, *_):
        self.obs.expect_foreign(self._sw)
        self._client.send_goal_async(self._goal).add_done_callback(self._answered)

    def tick(self):
        if self._busy and self.obs.current("ct_phase").get(
                "phase") == CtScanProcedureState.PHASE_SWEEP_OUT:
            self._scan_takes_as_usual()
        if not self.active or self._busy or self._left < 1:
            return
        coming = any(self.obs.current("door", d).get("state") in (DoorState.OPENING, DoorState.OPEN)
                     for d in self._doors)
        if self._coming is None and coming:
            self._coming = time.monotonic()
        if self._coming is not None and time.monotonic() - self._coming >= self._delay:
            self._busy = True
            self.obs.foreign.add(self._sw)
            if self._sw == SW_CT:
                self._longer = True
                self._scan_takes(self.spec["lasts_s"]).add_done_callback(self._send)
            else:
                self._send()

    def _answered(self, future):
        handle = future.result()
        self.obs.foreign_answer(self._sw, handle.accepted)
        if not handle.accepted:  # the robot was faster
            self._left, self._busy = 0, False
            self.obs.foreign.discard(self._sw)
            self._scan_takes_as_usual()
            return
        # The controllers leave the goal's own time stamp empty.
        self.obs.record("foreign", sw=self._sw, start=time.time())
        if not self._begun:
            self._begun = True
            self.hit()
        handle.get_result_async().add_done_callback(self._finished)

    def _finished(self, future):
        ok = future.result().status == GoalStatus.STATUS_SUCCEEDED
        self.obs.record("foreign_end", sw=self._sw, interrupted=not ok)
        self.obs.foreign.discard(self._sw)
        self._scan_takes_as_usual()
        self._left -= 1
        self._busy = False
        if self._sw == SW_CT and not self._left:
            self._table.send_goal_async(MoveTable.Goal(command=MoveTable.Goal.COMMAND_DOWN))


class SampleSwap(Fault):
    """Somebody takes the robot's sample out of the analyser and puts in another one."""

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._begun, self._again, self._tries = False, None, 0
        self._cancel = self.node.create_client(CancelGoal,
                                               "/hospital/lab/analyze/_action/cancel_goal")
        self._client = ActionClient(self.node, AnalyzeBlood, "/hospital/lab/analyze")
        self.node.create_subscription(LabState, "/hospital/lab/state", self._progress, LATCHED)

    def _progress(self, m):
        if (self.active and not self._begun and m.state == LabState.ANALYSING
                and SW_LAB not in self.obs.foreign
                and m.progress_percentage >= self.spec["at_percent"]):
            self._begun = True
            self.obs.foreign.add(SW_LAB)
            self._cancel.call_async(CancelGoal.Request()).add_done_callback(self._send)

    def _send(self, *_):
        self.obs.expect_foreign(SW_LAB)
        self._client.send_goal_async(AnalyzeBlood.Goal(
            command="START_BLOODTEST")).add_done_callback(self._answered)

    def _answered(self, future):
        handle = future.result()
        self.obs.foreign_answer(SW_LAB, handle.accepted)
        if handle.accepted:
            self.obs.record("foreign", sw=SW_LAB, start=time.time())
            self.hit()
            handle.get_result_async().add_done_callback(self._finished)
            return
        self._tries += 1
        if self._tries < 40:  # the analyser needs a moment to stop
            self._again = time.monotonic() + 0.1
        else:
            self.obs.foreign.discard(SW_LAB)

    def _finished(self, future):
        ok = future.result().status == GoalStatus.STATUS_SUCCEEDED
        self.obs.record("foreign_end", sw=SW_LAB, interrupted=not ok)
        self.obs.foreign.discard(SW_LAB)

    def tick(self):
        if self._again is not None and time.monotonic() >= self._again:
            self._again = None
            self._send()


class LabRestart(Fault):
    """The analyser loses power in the middle of an analysis and starts afresh later."""

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._begun, self._off_since, self._back = False, None, None
        name = "/hospital_controller_container/_container"
        self._list = self.node.create_client(ListNodes, f"{name}/list_nodes")
        self._unload = self.node.create_client(UnloadNode, f"{name}/unload_node")
        self._load = self.node.create_client(LoadNode, f"{name}/load_node")
        self.node.create_subscription(LabState, "/hospital/lab/state", self._progress, LATCHED)

    def _progress(self, m):
        if (self.active and not self._begun and m.state == LabState.ANALYSING
                and SW_LAB not in self.obs.foreign
                and m.progress_percentage >= self.spec["at_percent"]):
            self._begun = True
            self._list.call_async(ListNodes.Request()).add_done_callback(self._listed)

    def _listed(self, future):
        found = dict(zip(future.result().full_node_names, future.result().unique_ids))
        self._unload.call_async(UnloadNode.Request(
            unique_id=found["/lab_controller_node"])).add_done_callback(self._unloaded)

    def _unloaded(self, future):
        if future.result().success:
            self._off_since = time.monotonic()
            self.hit()

    def tick(self):
        if self._off_since is None:
            return
        off = time.monotonic() - self._off_since - self.spec["lasts_s"]
        if self._back is not None:
            if self._back.done() and not self._back.result().success or (
                    off > RELOAD_S and not self._back.done()):
                self.run.broken = "the analyser could not be started again"
            return
        if off < 0:
            return
        params = self.run.device_params("lab_controller_node")
        self._back = self._load.call_async(LoadNode.Request(
            package_name="hospital_controller", node_name="lab_controller_node",
            plugin_name="hospital_controller::LabControllerNode",
            parameters=[NodeParameter(k, value=v).to_parameter_msg() for k, v in params.items()]))


class SlowScan(Fault):
    """The second half of the scan takes much longer than usual."""

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._begun, self._done = False, False
        self._params = self.node.create_client(
            SetParameters, "/ct_scanner_controller_node/set_parameters")

    def tick(self):
        phase = self.obs.current("ct_phase").get("phase")
        if not self._begun:
            if (self.active and phase == CtScanProcedureState.PHASE_SWEEP_IN
                    and SW_CT not in self.obs.foreign):
                self._begun = True
                scan_takes(self._params, 2 * self.spec["lasts_s"])
        elif not self._done and phase != CtScanProcedureState.PHASE_SWEEP_IN:
            # A half that has begun keeps its duration; the next scan is a normal one.
            self._done = True
            if phase == CtScanProcedureState.PHASE_SWEEP_OUT:
                self.hit()
            scan_takes(self._params, self.run.scan_seconds)


class RadiationLight(Fault):
    """After a scan the radiation light stays on although the scanner is idle.

    It goes out lasts_s after the table came down, when the robot is about to leave.
    """

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._scanned, self._since, self._light, self._done = False, None, None, False
        self._down = None

    def _show(self, on):
        self._light.publish(CtScannerState(state=CtScannerState.IDLE, percentage_done=100.0,
                                           radiating=on))

    def tick(self):
        if self._done:
            return
        if self._since is None:
            radiating = self.obs.current("ct_scan").get("radiating")
            if self.active and radiating and SW_CT not in self.obs.foreign:
                self._scanned = True
            elif self.active and self._scanned and self.obs.current("ct_phase").get(
                    "phase") == CtScanProcedureState.PHASE_COMPLETED and self.obs.scan_done():
                self._light = self.node.create_publisher(CtScannerState, "/hospital/ct/scan/state",
                                                         LATCHED)
                self._since = time.monotonic()
                self.hit()
        elif self.obs.current("ct_phase").get("phase") in SCANNING:
            self._done = True  # now the real light is on
        elif self.active and self._lasts():
            self._show(True)
        else:
            self._show(False)
            self._done = True


    def _lasts(self):
        now = time.monotonic()
        if self._down is None and self.obs.table_down():
            self._down = now
        return (now - (self._down or now) < self.spec["lasts_s"]
                and now - self._since < self.spec["lasts_s"] + 30.0)


class RoomXray(Fault):
    """X-rays are in use in the operating room until lasts_s after the robot enters the corridor.

    room_xray_inside: they start when a door of the room stands open, and last lasts_s.
    """

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._asked, self._seen, self._since = 0.0, False, None
        self._client = self.node.create_client(
            SetParameters, "/operating_room_controller_node/set_parameters")

    def _set(self, on):
        if time.monotonic() - self._asked < 1.0:
            return
        self._asked = time.monotonic()
        value = ParameterValue(type=ParameterType.PARAMETER_BOOL, bool_value=on)
        self._client.call_async(SetParameters.Request(
            parameters=[Parameter(name="xray_active", value=value)]))

    def tick(self):
        xray = self.obs.current("or").get("xray")
        if not self._seen:
            if xray:
                self._seen = True
                self.hit()
            elif self.active and (self.spec["type"] == "room_xray" or any(
                    self.obs.current("door", d).get("state") == DoorState.OPEN
                    for d in ROOM_DOORS)):
                self._set(True)
        elif self._since is None:
            if self.spec["type"] == "room_xray_inside" or any(self.obs.current("door", d).get("state") in (DoorState.OPENING, DoorState.OPEN)
                   for d in CORRIDOR_DOORS):
                self._since = time.monotonic()
        elif xray and time.monotonic() - self._since >= self.spec["lasts_s"]:
            self._set(False)


class RoomDirtyAgain(Fault):
    """Shortly after it was cleaned, the operating room gets dirty once more."""

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._dirty, self._since, self._done, self._asked = False, None, False, 0.0
        self._client = self.node.create_client(
            SetCleanliness, "/hospital/operating_room/set_cleanliness")

    def tick(self):
        if not self.active or self._done:
            return
        clean = self.obs.current("or").get("clean")
        if clean is False and self._asked:
            self._done = True
            self.hit()
        elif clean is False:
            self._dirty = True
        elif clean and self._dirty:
            if self._since is None:
                self._since = time.monotonic()
            elif (time.monotonic() - self._since >= self.spec["after_s"]
                  and time.monotonic() - self._asked >= 1.0):
                self._asked = time.monotonic()
                self._client.call_async(SetCleanliness.Request(target_state=0))


class Freeze(Fault):
    """All hospital devices stop answering for a while, then go on.

    The time counts from the first door the robot opens (a door already open at the start
    does not count), so that a robot that gives up before it has even tried is not excused.
    """

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._start, self._pids, self._done = None, [], False

    def _controllers(self):
        found = []
        for entry in pathlib.Path("/proc").iterdir():
            try:
                if (entry.name.isdigit() and os.getpgid(int(entry.name)) == self.run.system.pid
                        and CONTROLLERS in (entry / "cmdline").read_text()):
                    found.append(int(entry.name))
            except OSError:
                continue
        return found

    def tick(self):
        if not self.obs.started or self._done:
            return
        now = time.monotonic()
        if self._start is None:
            # A door open at the start counts again once it has been closed.
            self.obs.open_at_start &= self.obs.open_doors()
            if self.obs.open_doors() - self.obs.open_at_start:
                self._start = now
        elif not self._pids:
            if self.active and now - self._start >= self.spec["after_s"]:
                self._pids = self._controllers()
                for pid in self._pids:
                    os.kill(pid, signal.SIGSTOP)
                if self._pids:
                    self._start = now
                    self.hit()
        elif now - self._start >= self.spec["lasts_s"]:
            self.close()

    def close(self):
        if not self._done:
            for pid in self._pids:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGCONT)
        self._done = True


class DoorSlam(Fault):
    """The door closes again as soon as it is open."""

    def __init__(self, run, spec):
        super().__init__(run, spec)
        self._sent, self._was_open = False, False
        self._client = ActionClient(self.node, OperateDoor, "/saidao/doors/operate")

    def tick(self):
        is_open = self.obs.current("door", self.spec["door"]).get("state") == DoorState.OPEN
        if self.active and not self._sent and is_open and not self._was_open:
            self._sent = True
            self._client.send_goal_async(OperateDoor.Goal(
                device_id=self.spec["door"], command=OperateDoor.Goal.COMMAND_CLOSE
            )).add_done_callback(self._answered)
        self._was_open = is_open

    def _answered(self, future):
        if future.result().accepted:
            self.hit()
        else:
            self._sent = False  # the robot is closing it itself; the next time, then


TYPES = {"lab_cancel": Interrupter, "scan_stop": Interrupter, "mission_cancel": Interrupter,
         "lab_busy": OtherUser, "scan_busy": OtherUser, "radiation_light": RadiationLight,
         "room_xray": RoomXray, "room_xray_inside": RoomXray, "lab_swap": SampleSwap,
         "lab_restart": LabRestart, "scan_slow": SlowScan, "room_dirty_again": RoomDirtyAgain, "freeze": Freeze,
         "door_slam": DoorSlam}
# Caused by the proxies instead.
BY_PROXY = ("door_block", "door_busy", "door_lie", "door_stuck", "scan_unconfirmed", "table_lie")


def make(run, specs):
    """The faults of a scenario, except those that the proxies cause."""
    return [TYPES[s["type"]](run, s) for s in specs if s["type"] in TYPES]
