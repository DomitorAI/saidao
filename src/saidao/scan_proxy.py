# SPDX-License-Identifier: GPL-3.0-or-later
"""Stands between the robot and the CT and can lose the confirmation of a scan.

The states of the CT are not touched: the robot can still see that it is done.
"""
from action_msgs.msg import GoalStatus
from hospital_interfaces.action import RunScan
from rclpy.action import ActionClient, ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.node import Node
from rclpy.task import Future

from .hospital import SW_CT

PUBLIC, REAL = "/hospital/ct/scan/run", "/saidao/ct/scan/run"


class _Scan:
    def __init__(self):
        self.real = None
        self.public = None
        self.released = Future()  # done when the robot gives up waiting
        self.goal = None  # kept, so that its id is not used again while it is in _scans


class ScanProxy(Node):
    def __init__(self, observer, lose):
        super().__init__("saidao_scan_proxy", enable_rosout=False,
                         start_parameter_services=False)
        self._observer = observer
        self._lost = not lose  # nothing left to lose
        self._scans = {}
        group = ReentrantCallbackGroup()
        self._real = ActionClient(self, RunScan, REAL, callback_group=group)
        self._server = ActionServer(
            self, RunScan, PUBLIC, execute_callback=self._execute, goal_callback=self._goal,
            cancel_callback=self._cancel, callback_group=group)

    def ready(self):
        return self._real.server_is_ready()

    def destroy_node(self):
        self._server.destroy()
        self._real.destroy()
        super().destroy_node()

    async def _goal(self, goal):
        scan = _Scan()

        def feedback(message):
            if scan.public is not None and scan.public.is_active:
                scan.public.publish_feedback(message.feedback)

        scan.real = await self._real.send_goal_async(goal, feedback_callback=feedback)
        if not scan.real.accepted:
            return GoalResponse.REJECT
        scan.goal = goal
        self._scans[id(goal)] = scan
        return GoalResponse.ACCEPT

    async def _cancel(self, public):
        scan = self._scans.get(id(public.request))
        if scan:
            await scan.real.cancel_goal_async()
            if not scan.released.done():
                scan.released.set_result(None)
        return CancelResponse.ACCEPT

    async def _execute(self, public):
        scan = self._scans[id(public.request)]
        scan.public = public
        lost = False
        try:
            reply = await scan.real.get_result_async()
            result, ok = reply.result, reply.status == GoalStatus.STATUS_SUCCEEDED
            if (ok and public.request.command == RunScan.Goal.COMMAND_START and not self._lost
                    and SW_CT not in self._observer.foreign
                    and self._observer.started and not self._observer.ended):
                self._lost = lost = True
                self._observer.record("fault", type="scan_unconfirmed", target="")
                await scan.released
        except Exception:  # the run is being shut down; the robot still gets an answer
            result, ok = RunScan.Result(), False
        finally:
            del self._scans[id(public.request)]
        if ok and not lost:
            public.succeed()
        elif public.is_cancel_requested:
            public.canceled()
        elif ok:
            public.succeed()
        else:
            public.abort()
        return result
