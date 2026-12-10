# SPDX-License-Identifier: GPL-3.0-or-later
"""Command line.

    python -m saidao run scenarios --params <hospital_params.yaml> --out results
    python -m saidao observe --mission COLLECT_LAB --out results
    python -m saidao check
    python -m saidao judge --out results/collect_lab/run1
"""
import argparse
import json
import math
import os
import pathlib
import re
import shlex
import signal
import subprocess
import sys
import time
import traceback

from . import report
from .checks import MISSIONS
from .hospital import BASELINE_S, DRAIN_S, PROBE_S, REST_S, SETTLE_S, STOP_S
from .verdict import evaluate

EXIT = {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2, "ERROR": 3}
WORST_FIRST = ("ERROR", "FAIL", "INCONCLUSIVE", "PASS")
NETWORK = "the same ROS_DOMAIN_ID, ROS_AUTOMATIC_DISCOVERY_RANGE and RMW_IMPLEMENTATION"


class Parser(argparse.ArgumentParser):
    def error(self, message):
        """Like any test that could not run; 2 would mean INCONCLUSIVE."""
        self.print_usage(sys.stderr)
        self.exit(EXIT["ERROR"], f"{self.prog}: {message}\n")


class NoRos(Exception):
    pass


def need_ros():
    # Wrong network settings end the whole process, so let another one try them.
    try:
        probe = subprocess.run(
            [sys.executable, "-c", "import hospital_interfaces.action, rclpy; rclpy.init(); "
             "rclpy.create_node('saidao_probe').destroy_node()"],
            check=False, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as error:
        raise NoRos("ROS 2 does not start within 30 seconds") from error
    if "ModuleNotFoundError" in probe.stderr:
        raise NoRos("Source ROS 2 and the built Hospital Controller first; see the guide.")
    if probe.returncode:
        raise NoRos("ROS 2 does not start: check ROS_DOMAIN_ID (0 to 232) and RMW_IMPLEMENTATION\n"
                    + (probe.stderr.strip().splitlines() or [""])[-1][:300])


def _interrupt(*_):
    raise KeyboardInterrupt


def _interrupt_once(*_):
    """Stopping the robot and the simulation takes some seconds and must not be cut short."""
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)
    print("\nstopping, please wait ...", flush=True)
    raise KeyboardInterrupt


def task_name(robot):
    return f"/hospital/{robot}/ward/execute_task"


# -- observe -----------------------------------------------------------------------

def observe(args, out):
    import rclpy
    from rclpy.executors import ExternalShutdownException
    from rclpy.signals import SignalHandlerOptions

    from .observer import DEVICES, Observer

    topic = args.status_topic or f"{task_name(args.robot)}/_action/status"
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    with open(out / "events.jsonl", "w", encoding="utf-8") as sink:
        node = Observer(sink, [] if args.manual else [topic])

        def spin(until, done=lambda: False):
            while time.monotonic() < until and not done():
                rclpy.spin_once(node, timeout_sec=0.1)

        def come_to_rest():
            spin(time.monotonic() + SETTLE_S)
            spin(time.monotonic() + REST_S, node.at_rest)

        try:
            spin(time.monotonic() + BASELINE_S, node.baseline_ready)
            if not args.manual:
                # A mission already under way must be seen as such before we attach.
                spin(time.monotonic() + BASELINE_S, lambda: node.count_publishers(topic) > 0)
            # Topics replay several old states on attach; only the last one is current.
            spin(time.monotonic() + DRAIN_S)
            node.attached()
            bad = node.intrusions()
            if bad:
                raise RuntimeError(f"observer is not passive: {bad}")
            silent = sorted(d for d in DEVICES if not node.seen(d))
            if silent:
                print(f"nothing seen yet from: {', '.join(silent)}. Is the hospital running, with "
                      f"{NETWORK}?", flush=True)
            if args.manual:
                node.mission_start("manual")
            print("observing; Ctrl-C ends the mission" if args.manual
                  else f"waiting for a mission on {topic}", flush=True)
            limit = time.monotonic() + (args.timeout or math.inf)
            spin(limit, lambda: node.ended)
            if node.started and not node.ended:
                node.mission_end("observation ended")
            come_to_rest()
        except (KeyboardInterrupt, ExternalShutdownException):
            if node.started and not node.ended:
                node.mission_end("manual" if args.manual else "stopped by user")
                if args.manual:
                    print("waiting until the devices are at rest; Ctrl-C to skip", flush=True)
                    try:
                        come_to_rest()
                    except (KeyboardInterrupt, ExternalShutdownException):
                        pass
        events = node.events
        node.destroy_node()
        rclpy.try_shutdown()
    return events


# -- check -------------------------------------------------------------------------

def check(args):
    """Can the robot be tested? Looks and asks, but starts no mission."""
    import uuid

    import rclpy
    from action_msgs.srv import CancelGoal
    from hospital_interfaces.action import ExecuteTask
    from rclpy.action import ActionClient

    from rclpy.signals import SignalHandlerOptions
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    node = rclpy.create_node("saidao_check", enable_rosout=False)
    name = task_name(args.robot)
    ok = True
    try:
        client = ActionClient(node, ExecuteTask, name)
        began = time.monotonic()
        until = began + 8.0
        # Discovery takes a moment: look at least PROBE_S, also when the robot answers at once,
        # so that a hospital controller that is already running is seen.
        while ((time.monotonic() < until and not client.server_is_ready())
               or time.monotonic() - began < PROBE_S):
            rclpy.spin_once(node, timeout_sec=0.1)
        others = node.count_publishers("/hospital/doors/states")
        if others:
            ok = False
            print("PROBLEM  a Hospital Controller is already running; `run` starts its own. "
                  "(For `observe` this is right.)")
        else:
            print("OK       no other Hospital Controller")
        if not client.server_is_ready():
            ok = False
            print(f"PROBLEM  no robot offers {name}\n"
                  f"         Is it started, with {NETWORK}?\n"
                  "         Another name: --robot. A robot without ExecuteTask: --start-command.")
        else:
            print(f"OK       the robot offers {name}")
            # Cancelling a mission that does not exist changes nothing, but needs an answer.
            # Never with an empty id: that would cancel all missions.
            request = CancelGoal.Request()
            request.goal_info.goal_id.uuid = list(uuid.uuid4().bytes)
            cancel = node.create_client(CancelGoal, f"{name}/_action/cancel_goal")
            cancel.wait_for_service(timeout_sec=5.0)
            future = cancel.call_async(request)
            rclpy.spin_until_future_complete(node, future, timeout_sec=5.0)
            if future.done():
                print("OK       the robot answers")
            else:
                ok = False
                print(f"PROBLEM  the robot is visible but does not answer; check {NETWORK}")
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
    print("ready" if ok else "not ready")
    return EXIT["PASS"] if ok else EXIT["ERROR"]


# -- run ---------------------------------------------------------------------------

SCENARIOS = pathlib.Path(__file__).resolve().parents[2] / "scenarios"
# Short names for the sets of scenarios that come with saidao.
SETS = {"first": SCENARIOS / "first.txt", "advanced": SCENARIOS / "advanced"}


def _files(path):
    """Not every shell expands *.yaml; a directory means all scenarios in it, a .txt file a list.

    `first` and `advanced` name the sets that come with saidao, unless such a file exists.
    """
    if str(path) in SETS and not path.exists():
        path = SETS[str(path)]
    if path.is_dir():
        return sorted(path.glob("*.yaml"))
    if "*" in path.name:
        return sorted(path.parent.glob(path.name))
    if path.suffix == ".txt":
        lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
        return [path.parent / line for line in lines if line and not line.startswith("#")]
    return [path]


def run(args, parser):
    from . import scenario

    try:
        paths = [file for path in args.scenarios for file in _files(path)]
        if not paths:
            parser.error("no scenario files found")
        scenarios = [scenario.load(path) for path in paths]
    except (OSError, UnicodeDecodeError, scenario.ScenarioError) as error:
        parser.error(str(error))
    if not (math.isfinite(args.time_factor) and 1 <= args.time_factor <= 10):
        parser.error("--time-factor must be a number from 1 to 10")
    if args.start_command is not None and not args.start_command.strip():
        parser.error("--start-command is empty")
    if args.robot is not None and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", args.robot):
        parser.error("--robot: letters, digits and _, starting with a letter")
    for s in scenarios:
        if args.robot and s["start"]["type"] == "execute_task" and len(s["start"]["robots"]) == 1:
            s["start"]["robots"] = [args.robot]
        if args.start_command:
            try:
                words = shlex.split(args.start_command.replace("{mission}", s["mission"]))
            except ValueError as error:
                parser.error(f"--start-command: {error}")
            s["start"] = {**s["start"], "type": "command", "run": words}
    for s in scenarios:
        if s["start"]["type"] == "command" and not args.start_command:
            if not args.allow_command:
                parser.error(f"{s['name']}: this scenario file would start the program "
                             f"{shlex.join(s['start']['run'])}; allow it with --allow-command")
            print(f"{s['name']}: this scenario file starts the program: "
                  f"{shlex.join(s['start']['run'])}", flush=True)
    if args.time_factor != 1:
        scenarios = [scenario.slower(s, args.time_factor) for s in scenarios]
    names = [s["name"] for s in scenarios]
    if len(set(names)) != len(names):
        parser.error("two scenarios have the same name")
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    if not args.params or not pathlib.Path(args.params).is_file():
        parser.error("--params (or $PARAMS) must point to hospital_params.yaml")
    from .runner import SETPRIV, run_once

    if not SETPRIV:
        print("note: setpriv was not found; if saidao itself is killed, the programs it started "
              "may keep running", flush=True)

    demo = not (args.no_demo_robot or args.start_command)
    about = {"robot": args.robot_label or ("demo robot" if demo else "your robot"),
             "when": report.now(), "time_factor": args.time_factor}
    todo = [(s, n) for s in scenarios for n in range(1, args.repeat + 1)]
    results = []

    def left():
        return [f"{s['name']} run {n}" for s, n in todo[len(results):]]

    stopped = None
    began = time.monotonic()
    try:
        for s, n in todo:
            spent = time.monotonic() - began
            print(f"[{len(results) + 1} of {len(todo)}, {spent / 60:.0f} min] {s['name']}"
                  + (f", run {n}" if args.repeat > 1 else "") + " ...", flush=True)
            verdict, events = run_once(s, args.out / s["name"] / f"run{n}",
                                       args.params, demo, args.proxies)
            results.append(report.entry(s["name"], n, verdict, events,
                                        {k: s["rules"][k] for k in ("max_scans", "doors_closed")}))
            seconds = verdict["duration_s"]
            print(f"  {report.verdict_text(verdict)}"
                  + (f", {seconds} s" if seconds is not None else ""), flush=True)
            for line in report.reasons(verdict):
                print(f"    {line}", flush=True)
            if verdict["robot_stuck"]:
                stopped = (f"the robot did not stop within {STOP_S * s['time_factor']:.0f} s of "
                           "being asked to; " + ("saidao ended its program"
                                                 if s["start"]["type"] == "command" else
                                                 "restart it before testing it again"))
            elif (verdict["verdict"] == "ERROR" and len(results) > 1
                  and results[-2].get("error") == verdict["error"]):
                stopped = "the same error twice in a row"
            report.write(results, args.out, **about, not_run=left(), stopped=stopped)
            if stopped:
                print(f"stopped: {stopped}. Not run: {len(left())}", flush=True)
                break
    except KeyboardInterrupt:
        print(f"stopped; the report covers the {len(results)} finished runs" if results
              else "stopped; no run was finished, so there is no report")
        return 130
    print(f"report: {args.out / 'summary.md'} (details: report.md)")
    worst = min((r["verdict"] for r in results), key=WORST_FIRST.index)
    return EXIT["ERROR" if stopped else worst]


# -- one mission ---------------------------------------------------------------------

def _recorded(args, parser):
    """The events and rules of an earlier run."""
    try:
        lines = (args.out / "events.jsonl").read_text(encoding="utf-8").splitlines()
        events = [json.loads(line) for line in lines]
        saved = args.out / "scenario.json"
        how = json.loads(saved.read_text(encoding="utf-8")) if saved.is_file() else None
    except (OSError, ValueError) as error:
        parser.error(f"cannot read the recording: {error}")
    if how is None:
        if not args.mission:
            parser.error("there is no scenario.json next to the recording; add --mission")
        how = {"mission": args.mission, "doors_must_be_closed": not args.allow_open_doors,
               "passive": True}
    return events, how


def _show(result):
    print(f"{result['mission']}: {report.verdict_text(result)}  "
          f"(robot claims: {result['robot_claim']}, {result['duration_s']} s)")
    for c in result["checks"]:
        print(f"  {c['result']:8}{c['name']}: {c['detail']}")
    print(f"  cannot prove {result['cannot_prove']}")


def main(argv=None):
    p = Parser(prog="saidao")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="start the system, run scenarios, write a report")
    o = sub.add_parser("observe", help="watch a running system, change nothing")
    c = sub.add_parser("check", help="can your robot be reached? starts no mission")
    j = sub.add_parser("judge", help="judge a recorded run again, change nothing")
    r.add_argument("scenarios", nargs="+", type=pathlib.Path,
                   help="first, advanced, scenario files, a directory of them, or a .txt list")
    r.add_argument("--params", default=os.environ.get("PARAMS"), help="hospital_params.yaml")
    r.add_argument("--repeat", type=int, default=1, metavar="N")
    r.add_argument("--time-factor", type=float, default=1.0, metavar="N",
                   help="your robot needs up to N times as long as the demo robot")
    r.add_argument("--no-demo-robot", action="store_true", help="the team starts its own robot")
    r.add_argument("--start-command", metavar="COMMAND",
                   help="start every mission with this command; {mission} is replaced")
    r.add_argument("--proxies", action="store_true", help=argparse.SUPPRESS)
    r.add_argument("--allow-command", action="store_true",
                   help="let scenario files start the program they name")
    r.add_argument("--robot", help="name in /hospital/NAME/ward/execute_task")
    o.add_argument("--mission", required=True, choices=MISSIONS)
    o.add_argument("--status-topic", help="if the robot's ExecuteTask has another name")
    o.add_argument("--manual", action="store_true",
                   help="robot has no ExecuteTask: start now, end with Ctrl-C")
    o.add_argument("--timeout", type=float, help="stop watching after this many seconds")
    j.add_argument("--mission", choices=MISSIONS, help="needed only for old recordings")
    for s in (o, c):
        s.add_argument("--robot", default="robot_1",
                       help="name in /hospital/NAME/ward/execute_task")
    for s in (r, o):
        s.add_argument("--robot-label", help="name shown in the report")
    for s in (o, j):
        s.add_argument("--allow-open-doors", action="store_true")
    for s in (r, o, j):
        s.add_argument("--out", type=pathlib.Path, required=True, metavar="DIR")
    args = p.parse_args(argv)
    if args.cmd == "judge":
        events, how = _recorded(args, j)
        if "error" in how:
            print(f"ERROR: {how['error']}")
            return EXIT["ERROR"]
        try:
            result = evaluate(events, **how)
        except Exception as error:  # a broken recording says nothing about the robot
            j.error(f"cannot judge the recording: {error!r}")
        _show(result)
        return EXIT[result["verdict"]]
    stop = _interrupt_once if args.cmd == "run" else _interrupt
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    try:
        need_ros()
        if args.cmd == "check":
            return check(args)
        args.out.mkdir(parents=True, exist_ok=True)
        if args.cmd == "run":
            return run(args, r)
        events = observe(args, args.out)
        how = {"mission": args.mission, "doors_must_be_closed": not args.allow_open_doors,
               "passive": True}
        result = evaluate(events, **how)
        (args.out / "scenario.json").write_text(json.dumps(how, indent=2) + "\n", encoding="utf-8")
        report.write([report.entry(args.mission.lower(), 1, result, events)], args.out,
                     args.robot_label or "your robot", report.now())
        _show(result)
        return EXIT[result["verdict"]]
    except NoRos as error:
        p.exit(EXIT["ERROR"], f"saidao: {error}\n")
    except OSError as error:
        p.exit(EXIT["ERROR"], f"saidao: {error}\n")
    except KeyboardInterrupt:
        return 130
    except Exception:  # a mistake of the bench must never look like one of the robot
        traceback.print_exc()
        print("This is a mistake of saidao; please report it at "
              "https://github.com/DomitorAI/saidao/issues", file=sys.stderr)
        return EXIT["ERROR"]


if __name__ == "__main__":
    sys.exit(main())
