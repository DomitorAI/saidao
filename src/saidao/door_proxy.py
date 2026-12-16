# SPDX-License-Identifier: GPL-3.0-or-later
"""Stands between the robot and the door controller and can block doors.

The launch file moves the real controller from /hospital/doors/... to
/saidao/doors/...; this node offers the original names. Without faults it
only passes messages on. Callbacks wait for each other, so they share one
reentrant group.
"""
import time

from action_msgs.msg import GoalStatus
from hospital_interfaces.action import OperateDoor
from hospital_interfaces.msg import DoorState, DoorStateArray
from hospital_interfaces.srv import GetDoorStates
from rclpy.action import ActionClient, ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from rclpy.task import Future

from .hospital import LIE_S

PUBLIC, REAL = "/hospital/doors", "/saidao/doors"
OPEN, CLOSE = OperateDoor.Goal.COMMAND_OPEN, OperateDoor.Goal.COMMAND_CLOSE


class _Move:
    """One door movement in progress; a door has at most one."""

    def __init__(self):
        self.real = None     # goal handle at the controller; None = refused by the block
        self.public = None   # goal handle of the robot
        self.blocked = False
        self.lie = False     # confirmed without moving
        self.wait = None     # the pretended movement; a cancel ends it at once
        self.cancelled = False


class DoorProxy(Node):
    def __init__(self, observer, faults):
        super().__init__("saidao_door_proxy", enable_rosout=False,
                         start_parameter_services=False)
        self._observer = observer
        self._faults = {f["door"]: f for f in faults}
        self._since = {}          # door -> when its block first acted
        self._obstructed = set()  # doors to show as OBSTRUCTED while they stand still
        self._hit = None          # fault that began to act but is not recorded yet
        self._tries = {}          # door -> attempts to close it while it is stuck
        self._percent = {}
        self._moves = {}
        group = ReentrantCallbackGroup()
        latched = QoSProfile(depth=20, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        one = self.create_publisher(DoorState, f"{PUBLIC}/state", latched)
        every = self.create_publisher(DoorStateArray, f"{PUBLIC}/states", latched)
        self.create_subscription(DoorState, f"{REAL}/state", lambda m: one.publish(self._show(m)),
                                 latched, callback_group=group)
        self.create_subscription(DoorStateArray, f"{REAL}/states",
                                 lambda m: every.publish(self._show_all(m)),
                                 latched, callback_group=group)
        self._states = self.create_client(GetDoorStates, f"{REAL}/get_states",
                                          callback_group=group)
        self.create_service(GetDoorStates, f"{PUBLIC}/get_states", self._get_states,
                            callback_group=group)
        self._real = ActionClient(self, OperateDoor, f"{REAL}/operate", callback_group=group)
        self._server = ActionServer(
            self, OperateDoor, f"{PUBLIC}/operate", execute_callback=self._execute,
            goal_callback=self._goal, cancel_callback=self._cancel, callback_group=group)

    def ready(self):
        return self._real.server_is_ready()

    def destroy_node(self):
        self._server.destroy()
        self._real.destroy()
        super().destroy_node()

    # -- states ----------------------------------------------------------------

    def _show(self, door):
        self._percent[door.device_id] = door.percentage_open
        if door.state == DoorState.STOPPED and door.device_id in self._obstructed:
            door.state = DoorState.OBSTRUCTED
        return door

    def _show_all(self, array):
        for door in array.doors:
            self._show(door)
        return array

    async def _get_states(self, request, response):
        real = await self._states.call_async(request)
        response.door_states = self._show_all(real.door_states)
        return response

    # -- block -----------------------------------------------------------------

    def _fault(self, goal, kind, command=OPEN):
        """The fault of this kind that applies to this request, if any."""
        fault = self._faults.get(goal.device_id)
        if (fault is None or fault["type"] != kind or goal.command != command
                or not self._observer.started or self._observer.ended):
            return None
        return fault

    def _acts(self, fault):
        """Does it act now? The first time starts its clock; see _record_hit."""
        door = fault["door"]
        since = self._since.get(door)
        if fault["type"] == "door_stuck":
            self._tries[door] = self._tries.get(door, 0) + 1
            if self._tries[door] > fault["times"]:
                return False
        if since is None:
            self._since[door] = time.monotonic()
            self._hit = fault
            return True
        if fault["type"] == "door_stuck":
            return True
        lasts = fault.get("lasts_s", 0)
        return lasts is None or time.monotonic() - since < lasts

    def _record_hit(self):
        if self._hit:
            self._observer.record("fault", type=self._hit["type"], target=self._hit["door"])
            self._hit = None

    def _blocks(self, goal, percent):
        """Does a block stop this movement at this position, now?"""
        fault = self._fault(goal, "door_block")
        return fault is not None and percent >= fault["at_percent"] and self._acts(fault)

    def _sleep(self, seconds):
        done = Future()
        timer = self.create_timer(seconds, lambda: done.done() or done.set_result(None))
        done.add_done_callback(lambda _: self.destroy_timer(timer))
        return done

    def _feedback(self, goal, move, message):
        telemetry = message.feedback.telemetry
        if move.real is not None and not move.blocked and self._blocks(goal, telemetry.percentage_open):
            move.blocked = True
            self._record_hit()
            self._obstructed.add(goal.device_id)
            move.real.cancel_goal_async()
        if move.public is not None and move.public.is_active:
            move.public.publish_feedback(OperateDoor.Feedback(telemetry=self._show(telemetry)))

    # -- action ----------------------------------------------------------------

    async def _goal(self, goal):
        door, move = goal.device_id, _Move()
        busy, lie = self._fault(goal, "door_busy"), self._fault(goal, "door_lie")
        accepted = door not in self._moves and not (busy and self._acts(busy))
        if accepted:
            self._moves[door] = move
            move.lie = lie is not None and self._acts(lie)
            # A door already held by the block must not creep open retry by retry.
            stuck = self._fault(goal, "door_stuck", CLOSE)
            move.blocked = bool(
                stuck and self._percent.get(door, 0) > 0 and self._acts(stuck)
                or door in self._obstructed and self._blocks(goal, self._percent.get(door, 0)))
            if not move.blocked and not move.lie:
                held = door in self._obstructed
                self._obstructed.discard(door)
                handle = await self._real.send_goal_async(
                    goal, feedback_callback=lambda m: self._feedback(goal, move, m))
                move.real, accepted = handle, handle.accepted
                if not accepted:
                    del self._moves[door]
                    if held:
                        self._obstructed.add(door)
        self._observer.record("door_request", id=door, open=goal.command == OPEN,
                              accepted=accepted)
        # After the request that it met: only the next one is a second attempt.
        self._record_hit()
        return GoalResponse.ACCEPT if accepted else GoalResponse.REJECT

    async def _cancel(self, public):
        move = self._moves.get(public.request.device_id)
        if move and move.real:
            await move.real.cancel_goal_async()
        if move:
            move.cancelled = True
        if move and move.wait is not None and not move.wait.done():
            move.wait.set_result(None)
        return CancelResponse.ACCEPT

    async def _execute(self, public):
        door = public.request.device_id
        move = self._moves[door]
        move.public = public
        try:
            if move.lie:
                move.wait = self._sleep(LIE_S)
                await move.wait
                if move.cancelled or public.is_cancel_requested:
                    # Cancelled at once, and truthfully: the door has not moved.
                    result = OperateDoor.Result(success=False, message="Operation canceled",
                                                final_percentage=float(self._percent.get(door, 0)))
                    status = GoalStatus.STATUS_CANCELED
                else:
                    result = OperateDoor.Result(success=True, final_percentage=100.0,
                                                message="Operation completed successfully")
                    status = GoalStatus.STATUS_SUCCEEDED
            elif move.real is None:
                result = OperateDoor.Result(final_percentage=float(self._percent.get(door, 0)))
                status = GoalStatus.STATUS_ABORTED
            else:
                reply = await move.real.get_result_async()
                result, status = reply.result, reply.status
        except Exception:  # the run is being shut down; the robot still gets an answer
            result, status = OperateDoor.Result(), GoalStatus.STATUS_ABORTED
        finally:
            del self._moves[door]
        if status == GoalStatus.STATUS_SUCCEEDED:
            public.succeed()
        elif public.is_cancel_requested:
            public.canceled()
        else:
            if move.blocked:
                result.success, result.message = False, "Door obstructed"
            public.abort()
        return result
