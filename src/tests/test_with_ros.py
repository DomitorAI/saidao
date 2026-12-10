# SPDX-License-Identifier: GPL-3.0-or-later
"""What needs ROS messages, but no running system."""
import io
from types import SimpleNamespace

import os

import pytest

if os.environ.get("SAIDAO_NEED_ROS"):  # in the self-test: a missing ROS is an error
    import hospital_interfaces  # noqa: F401
    import rclpy
else:
    rclpy = pytest.importorskip("rclpy")
    pytest.importorskip("hospital_interfaces")
from action_msgs.msg import GoalStatus, GoalStatusArray  # noqa: E402
from hospital_interfaces.msg import Stopwatch  # noqa: E402

from saidao import faults  # noqa: E402
from saidao.observer import Observer  # noqa: E402


@pytest.fixture
def observer():
    rclpy.init()
    node = Observer(io.StringIO())
    yield node
    node.destroy_node()
    rclpy.try_shutdown()


def status(number, state):
    s = GoalStatus(status=state)
    s.goal_info.goal_id.uuid = [number] * 16
    return s


def kinds(node):
    return [e["kind"] for e in node.events]


def test_old_missions_are_ignored(observer):
    observer._on_status(GoalStatusArray(status_list=[status(1, 4)]))
    observer.attached()
    observer._on_status(GoalStatusArray(status_list=[status(1, 4), status(2, 2)]))
    assert [e["late"] for e in observer.events if e["kind"] == "mission_start"] == [False]
    observer._on_status(GoalStatusArray(status_list=[status(1, 4), status(2, 6)]))
    assert (observer.ended, observer.end_claim) == (True, "aborted")


def test_attaching_in_the_middle_of_a_mission(observer):
    observer._on_status(GoalStatusArray(status_list=[status(1, 2)]))
    assert observer.events[-1]["late"]


@pytest.mark.parametrize("seconds, differ", [(0, False), (60, True)])
def test_clocks(observer, seconds, differ):
    import time
    watch = Stopwatch(kind=1, device_id="lab", running=True, elapsed_seconds=1.0)
    began = time.time() - 1 - seconds  # with its fraction: the allowed difference is 0.5 s
    watch.start_stamp.sec, watch.start_stamp.nanosec = int(began), int(began % 1 * 1e9)
    observer._on_stopwatch(watch)   # an old message, replayed on attach
    assert "clocks_differ" not in kinds(observer)
    observer.attached()
    for _ in range(5):  # judged on several messages, not on one that came late
        observer._on_stopwatch(watch)
    assert ("clocks_differ" in kinds(observer)) == differ


def test_the_benchs_own_stopwatch(observer):
    watch = Stopwatch(kind=2, device_id="ct", running=True)
    for answer_first in (False, True):
        observer.expect_foreign(2)
        watch.start_stamp.sec += 10
        if answer_first:
            observer.foreign_answer(2, True)
            observer._on_stopwatch(watch)
        else:
            observer._on_stopwatch(watch)
            observer.foreign_answer(2, True)
        assert observer.events[-1]["kind"] == "foreign_stopwatch"
        assert observer.events[-1]["start"] == watch.start_stamp.sec
    observer.expect_foreign(2)
    watch.start_stamp.sec += 10
    observer._on_stopwatch(watch)  # the robot's own scan, and the bench was refused
    observer.foreign_answer(2, False)
    assert observer.events[-1]["kind"] != "foreign_stopwatch"


def test_no_radiation_light_after_a_retract(observer):
    observer.started = True
    run = SimpleNamespace(node=observer, obs=observer)
    fault = faults.RadiationLight(run, {"type": "radiation_light", "lasts_s": 5})
    observer._change("ct_scan", state=1, radiating=True)
    fault.tick()
    observer._change("ct_scan", state=0, radiating=False)
    observer._change("ct_phase", phase=5)
    watch = Stopwatch(kind=2, device_id="ct", final_seconds=4.0, interrupted=True)
    observer._on_stopwatch(watch)
    fault.tick()
    assert "fault" not in kinds(observer)
    watch.interrupted = False
    observer._on_stopwatch(watch)
    fault.tick()
    assert "fault" in kinds(observer)


def test_the_bench_does_not_interrupt_itself(observer):
    observer.started = True
    acted = []
    run = SimpleNamespace(node=observer, obs=observer, cancel_mission=lambda: acted.append(1))
    fault = faults.Interrupter(run, {"type": "mission_cancel", "at_percent": 50})
    observer.foreign.add(2)
    fault._progress(True, 60)
    assert not acted
    observer.foreign.clear()
    fault._progress(True, 60)
    assert acted
