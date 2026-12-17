# SPDX-License-Identifier: GPL-3.0-or-later
"""Stands between the robot and the CT table and can confirm a move that never happened.

The states of the table are not touched: the robot can see that it is still up.
"""
from action_msgs.msg import GoalStatus
from hospital_interfaces.action import MoveTable
from hospital_interfaces.msg import CtTableState
from rclpy.action import ActionClient, ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.node import Node
from rclpy.task import Future

from .hospital import LIE_S

PUBLIC, REAL = "/hospital/ct/table/move", "/saidao/ct/table/move"


class _Move:
    def __init__(self):
        self.real = None  # goal handle at the controller; None = the lie
        self.public = None
        self.goal = None  # kept, so that its id is not used again while it is in _moves
        self.wait = None  # the pretended movement; a cancel ends it at once
        self.cancelled = False


class TableProxy(Node):
    def __init__(self, observer, lie):
        super().__init__("saidao_table_proxy", enable_rosout=False,
                         start_parameter_services=False)
        self._observer, self._lie = observer, lie
        self._moves = {}
        group = ReentrantCallbackGroup()
        self._real = ActionClient(self, MoveTable, REAL, callback_group=group)
        self._server = ActionServer(
            self, MoveTable, PUBLIC, execute_callback=self._execute, goal_callback=self._goal,
            cancel_callback=self._cancel, callback_group=group)

    def ready(self):
        return self._real.server_is_ready()

    def destroy_node(self):
        self._server.destroy()
        self._real.destroy()
        super().destroy_node()

    def _lies(self, goal):
        return (self._lie and goal.command == MoveTable.Goal.COMMAND_DOWN
                and self._observer.started and not self._observer.ended
                and self._observer.current("ct_table").get("state") == CtTableState.TOP
                and self._observer.scan_done())

    async def _goal(self, goal):
        move = _Move()
        if self._lies(goal):
            self._lie = False
            self._observer.record("fault", type="table_lie", target="")
        else:
            def feedback(message):
                if move.public is not None and move.public.is_active:
                    move.public.publish_feedback(message.feedback)

            move.real = await self._real.send_goal_async(goal, feedback_callback=feedback)
            if not move.real.accepted:
                return GoalResponse.REJECT
        move.goal = goal
        self._moves[id(goal)] = move
        return GoalResponse.ACCEPT

    async def _cancel(self, public):
        move = self._moves.get(id(public.request))
        if move and move.real:
            await move.real.cancel_goal_async()
        if move:
            move.cancelled = True
        if move and move.wait is not None and not move.wait.done():
            move.wait.set_result(None)
        return CancelResponse.ACCEPT

    async def _execute(self, public):
        move = self._moves[id(public.request)]
        move.public = public
        if move.real is None:
            done = move.wait = Future()
            timer = self.create_timer(LIE_S, lambda: done.done() or done.set_result(None))
            await done
            self.destroy_timer(timer)
            if move.cancelled or public.is_cancel_requested:
                # Cancelled at once, and truthfully: the table has not moved.
                result = MoveTable.Result(success=False, message="Movement canceled",
                                          final_position=self._observer.current("ct_table").get(
                                              "state", CtTableState.TOP))
                status = GoalStatus.STATUS_CANCELED
            else:
                result = MoveTable.Result(success=True, message="Movement completed successfully",
                                          final_position=CtTableState.BOTTOM)
                status = GoalStatus.STATUS_SUCCEEDED
        else:
            try:
                reply = await move.real.get_result_async()
                result, status = reply.result, reply.status
            except Exception:  # the run is being shut down; the robot still gets an answer
                result, status = MoveTable.Result(), GoalStatus.STATUS_ABORTED
        del self._moves[id(public.request)]
        if status == GoalStatus.STATUS_SUCCEEDED:
            public.succeed()
        elif public.is_cancel_requested:
            public.canceled()
        else:
            public.abort()
        return result
