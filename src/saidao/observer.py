# SPDX-License-Identifier: GPL-3.0-or-later
"""Passive observer: subscribes to device states and records changes.

It creates no publisher, service client or action client under /hospital.
The topic names are those of the public controller; the rulebook may differ.
"""
import json
import time

from action_msgs.msg import GoalStatusArray
from hospital_interfaces.msg import (CtScanProcedureState, CtScannerState, CtTableState,
                                     DoorState, DoorStateArray, LabState, OperatingRoomState, Stopwatch)
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy

from .hospital import CLOCK_S

# action_msgs/GoalStatus: 4 succeeded, 5 canceled, 6 aborted
TERMINAL = {4: "succeeded", 5: "canceled", 6: "aborted"}
DEVICES = {"door", "lab", "ct_scan", "ct_table", "or"}


def abnormal(lab):
    """Cardiac markers above the limits documented in the public controller."""
    return lab.ctnt > 14.0 or lab.ctni > 20.0 or lab.ck_mb > 5.0


class Observer(Node):
    def __init__(self, sink, status_topics=(), goals=()):
        super().__init__("saidao_observer", enable_rosout=False,
                         start_parameter_services=False)
        self._sink = sink
        self._last = {}
        self._goals, self._wanted = {}, set(goals)
        # Until attached() is called, goals are old ones that the topic replays.
        self._attaching, self._old = not goals, set()
        self._passive, self._clocks_differ = not goals, False
        self._offset, self._samples = float("inf"), 0  # our clock minus the hospital's, + delays
        self.foreign = set()  # devices that the bench uses in the role of another user
        self._asking, self._claim, self._began = {}, set(), {}
        self.events = []
        self.started = self.stopped_by_user = False
        self.open_at_start = set()
        self.ended, self.end_claim = False, "unknown"
        qos = QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE,
                         durability=DurabilityPolicy.TRANSIENT_LOCAL)

        def sub(msg_type, topic, callback):
            self.create_subscription(msg_type, topic, callback, qos)

        sub(DoorStateArray, "/hospital/doors/states", self._on_doors)
        sub(LabState, "/hospital/lab/state", lambda m: self._change(
            "lab", state=m.state, valid=m.result_valid, abnormal=abnormal(m)))
        sub(CtTableState, "/hospital/ct/table/state", lambda m: self._change(
            "ct_table", state=m.state))
        sub(CtScannerState, "/hospital/ct/scan/state", lambda m: self._change(
            "ct_scan", state=m.state, radiating=m.radiating))
        sub(CtScanProcedureState, "/hospital/ct/scan/procedure_state", lambda m: self._change(
            "ct_phase", phase=m.phase))
        sub(OperatingRoomState, "/hospital/operating_room/state", lambda m: self._change(
            "or", clean=m.cleanliness == OperatingRoomState.CLEAN, xray=m.xray_active))
        sub(Stopwatch, "/hospital/stopwatch", self._on_stopwatch)
        for topic in status_topics:
            sub(GoalStatusArray, topic, self._on_status)

    def record(self, kind, **data):
        event = {"t": time.time(), "kind": kind, **data}
        self.events.append(event)
        self._sink.write(json.dumps(event) + "\n")
        self._sink.flush()

    def _change(self, kind, key=None, **data):
        slot = (kind, key)
        if self._last.get(slot) != data:
            self._last[slot] = data
            self.record(kind, **data)

    def _on_doors(self, msg):
        for door in msg.doors:
            self._change("door", key=door.device_id, id=door.device_id, state=door.state)

    def _on_stopwatch(self, m):
        start = m.start_stamp.sec + m.start_stamp.nanosec * 1e-9
        self._change("stopwatch", key=(m.kind, m.device_id), sw=m.kind, device=m.device_id,
                     start=start, running=m.running, interrupted=m.interrupted,
                     final=m.final_seconds)
        if m.running and self._began.get(m.kind) != start:
            self._began[m.kind] = start
            self._mark_foreign(m.kind, start)
        if self._passive and not self._attaching and m.running and not self._clocks_differ:
            # Delays only add, so the smallest value is the best guess of the clock difference.
            self._offset = min(self._offset, time.time() - start - m.elapsed_seconds)
            self._samples += 1
            if self._samples >= 5 and abs(self._offset) > CLOCK_S:
                self._clocks_differ = True
                self.record("clocks_differ", seconds=round(self._offset, 1))

    def expect_foreign(self, sw):
        """The bench asks a device for an operation of its own; see foreign_answer."""
        self._asking[sw] = None

    def foreign_answer(self, sw, accepted):
        start = self._asking.pop(sw, None)
        if not accepted:
            return
        if start is None:
            self._claim.add(sw)  # its stopwatch has not come yet
        else:
            self.record("foreign_stopwatch", sw=sw, start=start)

    def foreign_done(self, sw):
        """The bench's own operation is over; one that broke off before its stopwatch came must
        not make the robot's next operation look like the bench's."""
        self.foreign.discard(sw)
        self._claim.discard(sw)
        if self._asking.get(sw, 0) is None:
            del self._asking[sw]

    def _mark_foreign(self, sw, start):
        """A device runs one operation at a time: the next one after an accepted request is ours."""
        if sw in self._asking and self._asking[sw] is None:
            self._asking[sw] = start
        elif sw in self._claim:
            self._claim.discard(sw)
            self.record("foreign_stopwatch", sw=sw, start=start)

    def attached(self):
        """From now on, a goal not seen before is a new one."""
        self._attaching = False

    def _on_status(self, msg):
        """Follow the given goals, or else the first that is new or active when we attach."""
        for status in msg.status_list:
            info = status.goal_info
            goal = bytes(info.goal_id.uuid)
            if goal not in self._goals:
                if (goal not in self._wanted if self._wanted else
                        self._goals or goal in self._old or status.status in TERMINAL):
                    self._old.add(goal)
                    continue
                self._goals[goal] = None
                if not self.started:
                    self.mission_start("execute_task", late=self._attaching)
            if status.status in TERMINAL:
                self._goals[goal] = TERMINAL[status.status]
        claims = list(self._goals.values())
        if len(claims) == max(1, len(self._wanted)) and None not in claims and not self.ended:
            self.mission_end("execute_task", next((c for c in claims if c != "succeeded"),
                                                  "succeeded"))

    def goals_over(self):
        return None not in self._goals.values()

    def seen(self, kind):
        return any(k == kind for k, _ in self._last)

    def current(self, kind, key=None):
        return self._last.get((kind, key), {})

    def baseline_ready(self):
        return DEVICES <= {kind for kind, _ in self._last}

    def at_rest(self):
        """Nothing is moving or radiating any more."""
        moving = any(kind == "door" and data["state"] in (DoorState.OPENING, DoorState.CLOSING)
                     for (kind, _), data in self._last.items())
        return not (moving or self.current("ct_scan").get("radiating") or self.current(
            "ct_table").get("state") in (CtTableState.MOVING_UP, CtTableState.MOVING_DOWN))

    def scan_done(self):
        """Did the last scan run to its end? A retract shows the same phase."""
        return any(kind == "stopwatch" and d["sw"] == Stopwatch.KIND_CT_SCAN and d["final"] > 0
                   and not d["running"] and not d["interrupted"]
                   for (kind, _), d in self._last.items())

    def doors_closed(self):
        return not self.open_doors()

    def open_doors(self):
        return {key for (kind, key), data in self._last.items()
                if kind == "door" and data["state"] != DoorState.CLOSED}

    def table_down(self):
        return self.current("ct_table").get("state") == CtTableState.BOTTOM

    def mission_start(self, how, late=False):
        self.started = True
        self.open_at_start = self.open_doors()
        self.record("mission_start", how=how, late=late)
        if self.stopped_by_user:  # its status arrived after Ctrl-C
            self.mission_end("stopped by user")

    def stop_by_user(self):
        """Ctrl-C: the mission ends now, or as soon as it is seen to start."""
        self.stopped_by_user = True
        if self.started and not self.ended:
            self.mission_end("stopped by user")

    def mission_end(self, how, claim="unknown"):
        self.ended, self.end_claim = True, claim
        self.record("mission_end", how=how, claim=claim)

    def intrusions(self):
        """Anything this node offers or calls under /hospital; must be empty."""
        name, ns = self.get_name(), self.get_namespace()
        found = []
        for query in (self.get_publisher_names_and_types_by_node,
                      self.get_client_names_and_types_by_node,
                      self.get_service_names_and_types_by_node):
            found += [topic for topic, _ in query(name, ns) if topic.startswith("/hospital")]
        return found
