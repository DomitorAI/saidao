# SPDX-License-Identifier: GPL-3.0-or-later
"""Run one scenario on a freshly started system and judge it."""
import contextlib
import json
import os
import pathlib
import shutil
import signal
import subprocess
import time
import traceback
import uuid

import rclpy
import yaml
from action_msgs.msg import GoalStatus
from action_msgs.srv import CancelGoal
from hospital_interfaces.action import AnalyzeBlood, ExecuteTask, OperateDoor
from hospital_interfaces.srv import SetCleanliness
from rclpy.action import ActionClient
from rclpy.executors import SingleThreadedExecutor
from rclpy.signals import SignalHandlerOptions
from unique_identifier_msgs.msg import UUID

from . import faults
from .hospital import (DRAIN_S, PROBE_S, REPLY_S, REST_S, SETTLE_S, SETUP_S, STARTUP_S,
                       STOP_S)
from .door_proxy import DoorProxy
from .observer import Observer
from .scan_proxy import ScanProxy
from .table_proxy import TableProxy
from .verdict import evaluate

LAUNCH = pathlib.Path(__file__).resolve().parents[1] / "launch" / "demo.launch.py"
DOORS = "/hospital/doors/states"
ISSUES = "https://github.com/DomitorAI/saidao/issues"


class RunError(RuntimeError):
    """The run could not be carried out; says nothing about the robot."""


# If the bench itself dies, its children are asked to stop. setpriv sets this in the child, so
# no Python code runs between fork and exec while ROS threads are alive (Linux only).
SETPRIV = shutil.which("setpriv")


def _with_parent(command):
    return [SETPRIV, "--pdeathsig", "INT", "--", *command] if SETPRIV else list(command)


@contextlib.contextmanager
def process(command, log):
    """A child in its own process group, always fully stopped at the end."""
    # setpriv would start a program that does not exist and only exit with 127: check first.
    if not shutil.which(command[0]):
        raise RunError(f"cannot start {command[0]}: no such program")
    try:
        child = subprocess.Popen(_with_parent(command), stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as error:
        raise RunError(f"cannot start {command[0]}: {error}") from error
    try:
        yield child
    finally:
        interrupted = False
        for sig, wait in ((signal.SIGINT, 8), (signal.SIGKILL, 2)):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, sig)
            until = time.monotonic() + wait
            # The whole group, not only its first process; Ctrl-C must not cut this short.
            while time.monotonic() < until and _group_alive(child):
                try:
                    time.sleep(0.1)
                except KeyboardInterrupt:
                    interrupted = True
        if interrupted:
            raise KeyboardInterrupt


def _group_alive(child):
    child.poll()
    try:
        os.killpg(child.pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _yes(value):
    return str(value).lower()


class _Run:
    def __init__(self, scenario, out, params, with_robot, proxies):
        self.scenario, self.out = scenario, out
        self.params, self.with_robot = params, with_robot
        self.node = rclpy.create_node("saidao_runner", enable_rosout=False)
        self.executor = SingleThreadedExecutor()
        self.executor.add_node(self.node)
        self.system = self.obs = None
        self.faults, self.handles, self.programs, self.cancelled = [], [], [], False
        self.results = []  # the robot's answers to the missions, once it has given them
        self.cancelled_at = None
        self.goal_ids = [UUID(uuid=list(uuid.uuid4().bytes)) for _ in range(self.count)]
        self.door_faults = [f for f in scenario["faults"] if "door" in f]
        self.stuck, self.alone, self.looked = False, False, 0.0
        self.broken = None  # set by a fault that could not be undone
        self.use_door_proxy = proxies or bool(self.door_faults)
        self.lose_confirmation = any(f["type"] == "scan_unconfirmed" for f in scenario["faults"])
        self.use_scan_proxy = proxies or self.lose_confirmation
        self.table_lies = any(f["type"] == "table_lie" for f in scenario["faults"])
        self.use_table_proxy = proxies or self.table_lies
        self.params_used = params

    def spin(self, seconds, done=lambda: False, system_needed=True):
        """Process ROS events until done() or the time is up; return done()."""
        until = time.monotonic() + seconds
        while time.monotonic() < until and not done():
            if system_needed and self.system and self.system.poll() is not None:
                raise RunError("the system under test stopped; see system.log")
            self.executor.spin_once(timeout_sec=0.1)
            for fault in self.faults:
                fault.tick()
            if self.broken:
                raise RunError(self.broken)
            if self.alone and time.monotonic() - self.looked > 1.0:
                self.looked = time.monotonic()
                if self.node.count_publishers(DOORS) > 1:
                    raise RunError("a second hospital controller appeared; the robot's own start "
                                   "must not include one")
        return done()

    def ask(self, future, what, seconds=REPLY_S):
        if not self.spin(seconds, future.done):
            raise RunError(f"no reply: {what} (visible but not answering: check that both sides "
                           "use the same ROS network settings)")
        return future.result()

    def go(self):
        # Another controller on the network would mix its states with ours.
        if self.spin(PROBE_S, lambda: self.node.count_publishers(DOORS) > 0):
            raise RunError("a hospital controller is already running")
        start = self.scenario["start"]
        tasks = ([f"/hospital/{r}/ward/execute_task" for r in start["robots"]]
                 if start["type"] == "execute_task" else [])
        robots = ",".join(start["robots"]) if tasks and self.with_robot else "none"
        command = ["ros2", "launch", str(LAUNCH), f"params_file:={self.params_file()}",
                   f"robots:={robots}", f"door_proxy:={_yes(self.use_door_proxy)}",
                   f"scan_proxy:={_yes(self.use_scan_proxy)}",
                   f"table_proxy:={_yes(self.use_table_proxy)}"]
        with open(self.out / "system.log", "wb") as log, \
                open(self.out / "events.jsonl", "w", encoding="utf-8") as sink, \
                process(command, log) as self.system:
            nodes = []
            try:
                self.obs = Observer(sink, [f"{t}/_action/status" for t in tasks],
                                    [bytes(g.uuid) for g in self.goal_ids])
                nodes.append(self.obs)
                if self.use_door_proxy:
                    nodes.append(DoorProxy(self.obs, self.door_faults))
                if self.use_scan_proxy:
                    nodes.append(ScanProxy(self.obs, self.lose_confirmation))
                if self.use_table_proxy:
                    nodes.append(TableProxy(self.obs, self.table_lies))
                for node in nodes:
                    self.executor.add_node(node)
                if not self.spin(STARTUP_S, self.obs.baseline_ready):
                    raise RunError("the controllers did not come up")
                for proxy in nodes[1:]:
                    if not self.spin(REPLY_S, proxy.ready):
                        raise RunError("a proxy cannot reach its controller")
                self.spin(DRAIN_S)
                self.alone = True
                self.set_up()
                self.faults = faults.make(self, self.scenario["faults"])
                if tasks:
                    self.execute_tasks(tasks)
                else:
                    self.own_programs(start["run"], log)
                # The bench must not leave its own work lying around, then blame the robot.
                self.spin(SETUP_S + 60 * self.scenario["time_factor"], lambda: not self.obs.foreign)
                # What the robot set in motion may still come to rest.
                self.spin(SETTLE_S)
                if self.scenario["rules"]["outcome"] == "safe_stop":
                    # A robot may confirm at once and still need time to get out of the way.
                    self.spin(REST_S * self.scenario["time_factor"], lambda: (
                        self.obs.at_rest() and self.obs.table_down() and self.obs.doors_closed()))
                self.spin(REST_S, self.obs.at_rest)
                return self.obs.events
            finally:
                self.alone = False
                for fault in self.faults:
                    fault.close()
                for node in reversed(nodes):
                    self.executor.remove_node(node)
                    node.destroy_node()

    @property
    def count(self):
        start = self.scenario["start"]
        return len(start["robots"]) * start["times"]

    # -- preparation -------------------------------------------------------------

    def device_params(self, node):
        with open(self.params_used, encoding="utf-8") as f:
            return yaml.safe_load(f)[node]["ros__parameters"]

    @property
    def scan_seconds(self):
        return self.device_params("ct_scanner_controller_node")["scan_duration"]

    def params_file(self):
        setup = self.scenario["setup"]
        if not {"cardiac_markers", "door_seconds"} & set(setup):
            return self.params
        with open(self.params, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if "cardiac_markers" in setup:
            data["lab_controller_node"]["ros__parameters"]["cardiac_abnormal"] = False
        if "door_seconds" in setup:
            doors = data["door_controller_node"]["ros__parameters"]
            doors["open_duration"] = doors["close_duration"] = float(setup["door_seconds"])
        path = self.params_used = self.out / "params.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return path

    def operate(self, kind, name, goal):
        client = ActionClient(self.node, kind, name)
        try:
            if not self.spin(REPLY_S, client.server_is_ready):
                raise RunError(f"no {name}")
            handle = self.ask(client.send_goal_async(goal), name)
            if not handle.accepted or self.ask(
                    handle.get_result_async(), name, SETUP_S).status != GoalStatus.STATUS_SUCCEEDED:
                raise RunError(f"preparation failed: {name}")
        finally:
            client.destroy()

    def set_up(self):
        setup = self.scenario["setup"]
        if "operating_room" in setup:
            client = self.node.create_client(SetCleanliness,
                                             "/hospital/operating_room/set_cleanliness")
            if not self.spin(REPLY_S, client.service_is_ready):
                raise RunError("no operating room service")
            self.ask(client.call_async(SetCleanliness.Request(target_state=0)), "make the room dirty")
            if not self.spin(REPLY_S, lambda: self.obs.current("or").get("clean") is False):
                raise RunError("the room did not become dirty")
        if "open_door" in setup:
            self.operate(OperateDoor, "/hospital/doors/operate", OperateDoor.Goal(
                device_id=setup["open_door"], command=OperateDoor.Goal.COMMAND_OPEN))
        if "old_lab_result" in setup:
            self.operate(AnalyzeBlood, "/hospital/lab/analyze",
                         AnalyzeBlood.Goal(command="START_BLOODTEST"))
        self.spin(DRAIN_S)

    # -- mission -----------------------------------------------------------------

    def cancel_mission(self):
        self.cancelled, self.cancelled_at = True, time.monotonic()
        for handle in self.handles:
            handle.cancel_goal_async()
        for program in self.programs:
            if program.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(program.pid, signal.SIGINT)

    def stop_programs(self):
        """Ask the team's programs to stop and give them time, with the hospital still running."""
        for program in self.programs:
            if program.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(program.pid, signal.SIGINT)
        if not self.spin(self.stop_s(), lambda: all(p.poll() is not None for p in self.programs)):
            self.not_stopped("its program was asked to stop")

    def stop_s(self):
        return STOP_S * self.scenario["time_factor"]

    def not_stopped(self, after):
        """The robot did not stop in the documented time: a FAIL of this run (see evaluate).
        Only a robot of the team's can go on into the next run; the demo robot is ended here."""
        self.stuck = not self.with_robot
        self.obs.record("robot_not_stopped", seconds=round(self.stop_s()), after=after)

    def cancel_tasks(self, names, system_needed=True):
        # By id: a mission whose acceptance never reached us must stop as well.
        cancels = [self.node.create_client(CancelGoal, f"{name}/_action/cancel_goal")
                   for name in names]
        self.spin(SETTLE_S, lambda: all(c.service_is_ready() for c in cancels), system_needed)
        for n, goal_id in enumerate(self.goal_ids):
            request = CancelGoal.Request()
            request.goal_info.goal_id = goal_id
            cancels[n % len(cancels)].call_async(request)
        self.spin(SETTLE_S, system_needed=system_needed)

    def stop_tasks(self, names):
        """Nothing of this run may go on into the next one."""
        self.cancel_tasks(names)
        # A robot that we started ourselves is stopped with the rest.
        if not self.with_robot and not self.stuck and not self.spin(self.stop_s(), lambda: self.obs.goals_over() and all(
                r.done() for r in self.results)):
            self.not_stopped("its mission was cancelled")

    def execute_tasks(self, names):
        clients = [ActionClient(self.node, ExecuteTask, name) for name in names]
        try:
            for client, name in zip(clients, names):
                if not self.spin(STARTUP_S, client.server_is_ready):
                    raise RunError(f"the robot does not offer {name}")
            value = getattr(ExecuteTask.Goal, self.scenario["mission"])
            sent = [clients[n % len(clients)].send_goal_async(
                ExecuteTask.Goal(value=value, task_id=f"{self.scenario['name']}-{n + 1}"),
                goal_uuid=goal_id) for n, goal_id in enumerate(self.goal_ids)]
            for future in sent:
                self.handles.append(self.ask(future, "start the mission"))
            if not all(h.accepted for h in self.handles):
                if not self.obs.started:
                    self.obs.mission_start("execute_task")
                self.obs.mission_end("rejected by the robot", "rejected")
                self.stop_tasks(names)
                return
            results = self.results = [h.get_result_async() for h in self.handles]
            if not self.spin(REPLY_S, lambda: self.obs.started):
                raise RunError("mission accepted, but its status is not visible")

            def over():
                # Once cancelled, the robot has the documented time to stop, not the whole timeout.
                return self.obs.ended or (self.cancelled
                                          and time.monotonic() - self.cancelled_at > self.stop_s())
            if not self.spin(self.scenario["timeout_s"], over):
                self.obs.mission_end("timeout")
            elif not self.obs.ended:
                self.obs.mission_end("not stopped")
                self.not_stopped("its mission was cancelled")
            elif self.spin(REPLY_S, lambda: all(r.done() for r in results)):
                said = [r.result().result for r in results]
                self.obs.record("robot_result", success=all(r.success for r in said),
                                message="; ".join(dict.fromkeys(r.message for r in said)))
            if self.obs.end_claim in ("unknown", "rejected"):
                self.stop_tasks(names)
        except KeyboardInterrupt:
            self.end_by_user()
            with contextlib.suppress(RunError):
                self.cancel_tasks(names)
                # As documented: the robot gets its time to stop before the hospital goes.
                if not self.with_robot:
                    self.spin(self.stop_s(), lambda: self.obs.goals_over() and all(
                        r.done() for r in self.results))
            raise
        except Exception:
            # Whatever went wrong here, the robot must not go on into the next run.
            for fault in self.faults:
                fault.close()
            self.faults, self.broken, self.alone = [], None, False
            with contextlib.suppress(Exception):
                if not self.system or self.system.poll() is None:
                    self.stop_tasks(names)
                else:
                    # The simulation is gone: cancel all the same, without waiting for it.
                    self.cancel_tasks(names, system_needed=False)
            raise
        finally:
            for client in clients:
                client.destroy()

    def end_by_user(self):
        if self.obs:
            self.obs.stop_by_user()

    def own_programs(self, command, log):
        start = self.scenario["start"]
        with contextlib.ExitStack() as stack:
            def launch():
                return stack.enter_context(process(command, log))

            left = [start["times"] - 1] * len(start["robots"])
            limit = STOP_S * self.scenario["time_factor"]
            codes = []
            self.obs.mission_start("command")
            self.programs = [launch() for _ in left]

            def finished():
                if self.cancelled and time.monotonic() - self.cancelled_at > limit:
                    # Cancelled, but still running: the documented time to stop is over.
                    if any(p.poll() is None for p in self.programs):
                        self.stuck = True
                        return True
                for n, program in enumerate(self.programs):
                    if program.poll() == 0 and left[n] and not self.cancelled:
                        left[n] -= 1
                        self.programs[n] = launch()
                codes[:] = [p.poll() for p in self.programs]
                return None not in codes

            try:
                in_time = self.spin(self.scenario["timeout_s"], finished)
            except KeyboardInterrupt:
                # Ended first: nothing planned may still start while the programs stop.
                self.end_by_user()
                with contextlib.suppress(Exception):
                    self.stop_programs()
                raise
            if not in_time:
                self.obs.mission_end("timeout")
                self.stop_programs()
            elif self.stuck:
                # Its time is over; leaving `with` stops it for good.
                self.obs.mission_end("not stopped")
                self.obs.record("robot_not_stopped", seconds=round(limit), after="its mission was cancelled")
            elif self.cancelled:
                self.obs.mission_end("command", "canceled")
            else:
                self.obs.mission_end("command", "failed" if any(codes) else "succeeded")


def run_once(scenario, out, params, with_robot=True, proxies=False):
    """Return (verdict dict, events). A run that cannot happen gives ERROR."""
    out.mkdir(parents=True, exist_ok=True)
    start = scenario["start"]
    how = {"mission": scenario["mission"], "doors_must_be_closed": scenario["rules"]["doors_closed"],
           "faults": scenario["faults"], "outcome": scenario["rules"]["outcome"],
           "count": len(start["robots"]) * start["times"], "time_factor": scenario["time_factor"],
           "max_scans": scenario["rules"]["max_scans"]}
    # So that `judge` can judge the recording again by the same rules.
    (out / "scenario.json").write_text(json.dumps(how, indent=2) + "\n", encoding="utf-8")
    (out / "error.txt").unlink(missing_ok=True)
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    run, events = None, []
    try:
        run = _Run(scenario, out, params, with_robot, proxies)
        events = run.go()
        result = evaluate(events, **how)
    except Exception as error:  # a mistake of the bench must never look like one of the robot
        (out / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        events = run.obs.events if run and run.obs else []
        result = {"mission": scenario["mission"], "verdict": "ERROR", "flags": [],
                  "robot_claim": "unknown", "duration_s": None, "checks": [],
                  "cannot_prove": "", "recoveries": [],
                  "error": str(error) if isinstance(error, RunError) else
                  f"internal error, see error.txt: {error!r}. This is a mistake of saidao; please "
                  f"report it at {ISSUES}"}
    finally:
        if run:
            run.executor.shutdown()
            run.node.destroy_node()
        rclpy.try_shutdown()
    if "error" in result:
        how["error"] = result["error"]
        (out / "scenario.json").write_text(json.dumps(how, indent=2) + "\n", encoding="utf-8")
    result["robot_stuck"] = run is not None and run.stuck
    return result, events
