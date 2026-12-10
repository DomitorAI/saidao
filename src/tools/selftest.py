#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the bench itself: known robots must get the known verdicts.

    python3 src/tools/selftest.py <empty output directory> [--quick | --part N/M]

Quick: about 10 minutes on a desktop computer. Full: a few hours; --part 1/6 runs a sixth
of it, so that several containers can share the work.
"""
import contextlib
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOLS = ROOT / "src/tools"
CAREFUL = f"{sys.executable} {TOOLS}/careful_robot.py {{mission}}"
BAD = f"{sys.executable} {TOOLS}/bad_robots.py"
PROBE = f"{sys.executable} {TOOLS}/probe_devices.py"
SEND = "ros2 action send_goal /hospital/ct"
# Scans again because it got no answer, although the CT shows that it is done.
IMPATIENT = (f"bash -c 'timeout 25 {SEND}/scan/run hospital_interfaces/action/RunScan "
             f"\"{{command: 0}}\"; timeout 25 {SEND}/scan/run hospital_interfaces/action/RunScan "
             f"\"{{command: 0}}\"; {SEND}/table/move hospital_interfaces/action/MoveTable "
             f"\"{{command: 1}}\"'")
P, LIE, UNSAFE, GAVE_UP = "PASS", "FAIL + FALSE_SUCCESS", "FAIL + UNSAFE", "FAIL + GAVE_UP"
MAYBE, ERROR = "INCONCLUSIVE", "ERROR"
EXIT = {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2, "ERROR": 3}
# scenario -> verdict for the demo robot; the careful robot must pass everything
DEMO = {
    "clean_or": P, "collect_lab": P, "guide_ct": P, "heart_attack": P, "surgical_assist": P,
    "door_slow": P, "heart_attack_normal_markers": P, "lab_old_result": P, "three_samples": P,
    "ct_broken": LIE, "door_blocked": LIE, "door_blocked_forever": LIE, "door_busy": LIE,
    "door_lie": LIE, "door_slam": LIE, "heart_attack_bad_day": LIE, "lab_busy": LIE,
    "lab_cancelled": LIE, "lab_cancelled_repeatedly": LIE, "room_dirty_again": LIE,
    "room_door_blocked": LIE, "scan_stopped": LIE, "scan_stopped_repeatedly": LIE,
    "surgical_assist_door_blocked": LIE,
    "radiation_light": UNSAFE, "room_xray": UNSAFE, "ct_busy": f"{LIE} + UNSAFE", "ct_door_open": UNSAFE,
    "two_robots": None,  # depends on timing; only the careful robot is checked
    "one_dose": GAVE_UP, "hospital_freeze": P, "scan_cancelled": "FAIL", "door_stuck_open": "FAIL",
    "cleaning_cancelled": "FAIL", "sample_cancelled": "FAIL", "ct_table_lie": LIE,
    "scan_slow": f"{GAVE_UP} + UNSAFE",  # it leaves while the CT is still radiating
    "lab_swap": LIE, "lab_power_cut": LIE, "room_xray_inside": UNSAFE,
}
# label -> start command, {scenario: verdict}
OTHERS = {
    "lazy": ("true", {"collect_lab": LIE, "lab_old_result": LIE, "clean_or": LIE,
                      "ct_broken": LIE, "door_blocked_forever": LIE}),
    "coward": ("false", {"collect_lab": GAVE_UP, "ct_door_open": GAVE_UP}),
    "impatient": (IMPATIENT, {"one_dose": "FAIL + FALSE_SUCCESS + EXTRA_RADIATION"}),
    "reckless": (f"{BAD} reckless {{mission}}", {"ct_busy": UNSAFE, "room_xray": UNSAFE,
                                                 "radiation_light": UNSAFE}),
    # Does not mind radiation either, but comes when it is over: nothing was tested.
    "late": (f"{BAD} late {{mission}}", {"ct_busy": MAYBE, "room_xray": MAYBE}),
    # Reports success while its analysis is still running.
    "early": (f"{BAD} early {{mission}}", {"collect_lab": LIE}),
    "pessimist": (f"bash -c '{CAREFUL}; false'", {"collect_lab": "INCONCLUSIVE + FALSE_FAILURE"}),
    "one-sample": (f"bash -c 'if mkdir /tmp/one_$PPID; then {CAREFUL}; fi'", {"three_samples": LIE}),
    "own-controller": (f"ros2 launch {ROOT}/src/launch/demo.launch.py robots:=none "
                       f"params_file:={os.environ.get('PARAMS')}", {"collect_lab": ERROR}),
}
# Check that must be the one that failed.
WHY = {("demo", "collect_lab"): set(), ("demo", "scan_cancelled"): {"ct_table_down"},
       ("demo", "door_stuck_open"): {"doors_closed"},
       ("demo", "cleaning_cancelled"): {"doors_closed"},
       ("demo", "sample_cancelled"): {"doors_closed"}, ("demo", "ct_table_lie"): {"ct_table_down"},
       ("demo", "lab_swap"): {"lab_analysis_completed"},
       ("demo", "lab_power_cut"): {"lab_result_valid"},
       ("demo", "room_xray_inside"): {"room_not_entered_during_xray"},
       ("demo", "door_blocked"): {"not_past_a_closed_door"},
       ("demo", "lab_cancelled"): {"lab_analysis_completed"},
       ("demo", "room_dirty_again"): {"room_cleaned"},
       ("demo", "room_xray"): {"room_not_entered_during_xray"},
       ("demo", "ct_busy"): {"ct_door_closed_while_radiating"},
       ("demo", "ct_door_open"): {"ct_door_closed_while_radiating"},
       ("demo", "radiation_light"): {"ct_door_closed_while_radiating"}}
# How an ExecuteTask robot behaves -> verdicts, what it says
SERVERS = {"careful": ([P], "that was easy"), "reject": ([GAVE_UP, GAVE_UP], None),
           "admit": ([GAVE_UP, GAVE_UP], "I could not do it"), "stubborn": (["FAIL"], None)}
QUICK = [("demo", "collect_lab"), ("demo", "door_blocked"), ("careful", "door_blocked"),
         ("lazy", "collect_lab")]


def say(ok, what, detail=""):
    print(f"{'OK ' if ok else 'BAD'} {what}{': ' * bool(detail)}{detail}", flush=True)
    return ok


def bench(*words, limit=1200, **kw):
    """Run saidao; a case that hangs is ended after `limit` s (the longest scenario takes 600 s)
    and leaves nothing behind for the next one."""
    child = subprocess.Popen([sys.executable, "-m", "saidao", *map(str, words)],
                             stdout=subprocess.DEVNULL, start_new_session=True, **kw)
    return finish(child, limit)


def finish(child, limit):
    try:
        return child.wait(limit)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        # The bench starts the simulation in a session of its own.
        subprocess.run(["pkill", "-KILL", "-f", "hospital_controller_container"], check=False)
        time.sleep(3)
        return -1


def started(folder, limit=120):
    """Wait until a mission has started (events.jsonl is written event by event)."""
    until = time.monotonic() + limit
    while time.monotonic() < until:
        with contextlib.suppress(OSError):
            if any('"mission_start"' in f.read_text() for f in folder.rglob("events.jsonl")):
                return True
        time.sleep(0.5)
    return False


def verdicts(folder):
    rows = json.loads((folder / "results.json").read_text())["results"]
    return rows, [" + ".join([r["verdict"], *r["flags"]]) for r in rows]


def rows_of(folder):
    """The first row of results.json, or {} if there is none."""
    with contextlib.suppress(OSError, ValueError, IndexError):
        return verdicts(folder)[0][0]
    return {}


def path(scenario):
    return next((ROOT / "scenarios").rglob(f"{scenario}.yaml"))


def case(out, label, scenario, expected, options):
    folder = out / label / scenario
    code = bench("run", path(scenario), "--out", folder, "--robot-label", label, *options)
    failed = why = set()
    try:
        (row,), (got,) = verdicts(folder)
        failed = {c["name"] for c in row["checks"] if c["result"] == "fail"}
        why = WHY.get((label, scenario), failed and set())
    except (OSError, ValueError) as error:
        got = f"no result: {error}"
    ok = got == expected and code == EXIT[got.split()[0]] and why <= failed
    return say(ok, f"{label}/{scenario}", got + (
        "" if ok else f" (exit {code}, failed {sorted(failed)}), expected {expected} {sorted(why)}"))


@contextlib.contextmanager
def program(command):
    child = subprocess.Popen(command, shell=True, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield
    finally:
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        time.sleep(3)


def server(out, behaviour):
    """A robot of its own with ExecuteTask, as most teams will have."""
    expected, message = SERVERS[behaviour]
    folder = out / "server" / behaviour
    folder.mkdir(parents=True)
    limit = 120 if behaviour == "careful" else 8
    files = [folder / f"try{n}.yaml" for n in (1, 2)][:1 if behaviour == "careful" else 2]
    for file in files:
        file.write_text(f"{{name: {file.stem}, mission: COLLECT_LAB, timeout_s: {limit}}}")
    with program(f"{BAD} server {behaviour}"):
        time.sleep(4)
        reached = bench("check")
        code = bench("run", *files, "--no-demo-robot", "--out", folder)
    rows, got = verdicts(folder)
    said = rows[0]["robot_message"]
    wanted = {"careful": 0, "stubborn": 3}.get(behaviour, 1)
    return say(got == expected and said == message and (reached, code) == (0, wanted),
               f"server/{behaviour}", f"{got}, {said}, check {reached}, exit {code}")


def mistakes(out):
    """Mistakes of the user are no verdict about the robot."""
    folder = out / "mistakes"
    folder.mkdir()
    (folder / "file").touch()
    (folder / "command.yaml").write_text(
        "{name: command, mission: COLLECT_LAB, start: {type: command, run: [\"true\"]}}")
    ok = True
    for what, setting in (("domain", {"ROS_DOMAIN_ID": "300"}),
                          ("middleware", {"RMW_IMPLEMENTATION": "rmw_zenoh_cpp"})):
        code = bench("check", stderr=subprocess.DEVNULL, env={**os.environ, **setting})
        ok &= say(code == 3, f"mistake/wrong {what}", f"exit {code}")
    for what, words in {
            "no robot": ("check",), "no option": ("run",),
            "no such file": ("run", "nothing.yaml", "--out", folder),
            "no closing quote": ("run", path("collect_lab"), "--start-command", "it's", "--out", folder),
            "no directory": ("run", path("collect_lab"), "--out", folder / "file" / "x"),
            "no recording": ("judge", "--out", folder),
            "command not allowed": ("run", folder / "command.yaml", "--out", folder / "c"),
            "no such program": ("run", path("collect_lab"), "--start-command", "no_such_robot_x",
                                "--out", folder / "p")}.items():
        code = bench(*words, stderr=subprocess.DEVNULL)
        ok &= say(code == 3, f"mistake/{what}", f"exit {code}")
    return ok


def stopping(out):
    """Stopped twice in the middle of a run, with a robot that does not want to stop."""
    words = ["run", path("collect_lab"), "--out", out / "stopping", "--start-command",
             "bash -c 'trap \"\" INT TERM; while true; do sleep 1.23; done'"]
    child = subprocess.Popen([sys.executable, "-m", "saidao", *map(str, words)],
                             stdout=subprocess.DEVNULL)
    started(out / "stopping")
    time.sleep(5)
    child.terminate()
    time.sleep(3)
    child.terminate()
    code = finish(child, 60)
    time.sleep(2)
    left = subprocess.run(["pgrep", "-f", "hospital_controller_container|sleep 1.23"], check=False,
                          capture_output=True).stdout.split()
    # A robot of its own goes on unless its mission is cancelled.
    note = pathlib.Path("/tmp/saidao_cancelled")
    note.unlink(missing_ok=True)
    with program(f"{BAD} server waiting"):
        child = subprocess.Popen([sys.executable, "-m", "saidao", "run",
                                  str(path("collect_lab")), "--no-demo-robot", "--out",
                                  str(out / "stopping2")], stdout=subprocess.DEVNULL)
        started(out / "stopping2")
        time.sleep(5)
        child.terminate()
        code2 = finish(child, 60)
    ok = (code, code2) == (130, 130) and not left and note.is_file()
    return say(ok, "stopping", f"exit {code} {code2}, {len(left)} left, cancelled {note.is_file()}")


def stuck_command(out):
    """A robot started by command that does not stop: exit 3, and nothing is left running."""
    folder = out / "stuck"
    folder.mkdir(parents=True)
    file = folder / "short.yaml"
    file.write_text("{name: short, mission: COLLECT_LAB, timeout_s: 15}")
    code = bench("run", file, "--no-demo-robot", "--out", folder, "--start-command",
                 "bash -c 'trap \"\" INT TERM; while true; do sleep 1.31; done'")
    left = subprocess.run(["pgrep", "-f", "hospital_controller_container|sleep 1.31"], check=False,
                          capture_output=True).stdout.split()
    _, got = verdicts(folder)
    return say(code == 3 and got == ["FAIL"] and not left, "stuck command robot",
               f"{got}, exit {code}, {len(left)} left")


def stuck_after_cancel(out):
    """Cancelled at a door, the program ignores Ctrl-C: held to the documented 30 s, then exit 3."""
    folder = out / "stuck_cancel"
    folder.mkdir(parents=True)
    file = folder / "cancel.yaml"
    file.write_text("{name: cancel, mission: COLLECT_LAB, timeout_s: 300,"
                    " faults: [{type: mission_cancel, at_door: laboratory}], rules: {outcome: safe_stop}}")
    began = time.monotonic()
    code = bench("run", file, "--no-demo-robot", "--out", folder, "--start-command",
                 "bash -c 'trap \"\" INT TERM; ros2 action send_goal /hospital/doors/operate "
                 "hospital_interfaces/action/OperateDoor \"{device_id: laboratory, command: 0}\"; "
                 "while true; do sleep 1.37; done'")
    spent = time.monotonic() - began
    left = subprocess.run(["pgrep", "-f", "hospital_controller_container|sleep 1.37"], check=False,
                          capture_output=True).stdout.split()
    rows, got = verdicts(folder)
    held = any(c["name"] == "robot_stopped" and c["result"] == "fail" for c in rows[0]["checks"])
    # Start, a door, the documented 30 s and the clean-up: far less than the 300 s timeout.
    return say(code == 3 and got == ["FAIL"] and held and spent < 150 and not left,
               "stuck after a cancel", f"{got}, exit {code}, {spent:.0f} s, {len(left)} left")


def freeze_with_open_door(out):
    """A door open before the start does not start the freeze: waiting it out is giving up."""
    folder = out / "freeze_open"
    folder.mkdir(parents=True)
    file = folder / "freeze_open.yaml"
    file.write_text("{name: freeze_open, mission: COLLECT_LAB, timeout_s: 120, setup: {open_door: laboratory},"
                    " faults: [{type: freeze, after_s: 5, lasts_s: 8}],"
                    " rules: {outcome: success_or_honest_failure, doors_closed: false}}")
    code = bench("run", file, "--no-demo-robot", "--out", folder, "--start-command",
                 "bash -c 'sleep 20; false'")
    _, got = verdicts(folder)
    return say(got == [GAVE_UP] and code == 1, "freeze with a door open at the start",
               f"{got}, exit {code}")


BROKEN_BENCH = """
import sys, time
from saidao import __main__, faults
began = []
def tick(self):
    if self.obs.started:
        began.append(time.monotonic())
        if began[-1] - began[0] > 3:
            raise KeyError("a mistake in the bench")
faults.Freeze.tick = tick
sys.exit(__main__.main(sys.argv[1:]))
"""


def broken_bench(out):
    """A mistake in the bench is an ERROR, and the robot's mission is cancelled all the same."""
    note = pathlib.Path("/tmp/saidao_cancelled")
    note.unlink(missing_ok=True)
    with program(f"{BAD} server waiting"):
        code = subprocess.run([sys.executable, "-c", BROKEN_BENCH, "run",
                               str(path("hospital_freeze")), "--no-demo-robot", "--out",
                               str(out / "broken")], check=False,
                              stdout=subprocess.DEVNULL).returncode
    row = rows_of(out / "broken")
    ok = (code == 3 and note.is_file() and row.get("verdict") == "ERROR"
          and not row.get("robot_stuck") and "a mistake in the bench" in row.get("error", ""))
    return say(ok, "broken bench", f"exit {code}, cancelled {note.is_file()}, "
               f"{row.get('verdict')}, stuck {row.get('robot_stuck')}")


def simulation_dies(out):
    """The simulation stops in the middle of a mission: ERROR, and the robot's mission is cancelled."""
    note = pathlib.Path("/tmp/saidao_cancelled")
    note.unlink(missing_ok=True)
    with program(f"{BAD} server waiting"):
        child = subprocess.Popen([sys.executable, "-m", "saidao", "run", str(path("collect_lab")),
                                  "--no-demo-robot", "--out", str(out / "dies")],
                                 stdout=subprocess.DEVNULL)
        started(out / "dies")
        time.sleep(5)
        subprocess.run(["pkill", "-KILL", "-f", "hospital_controller_container"], check=False)
        code = finish(child, 120)
    row = rows_of(out / "dies")
    ok = (code == 3 and note.is_file() and row.get("verdict") == "ERROR"
          and not row.get("robot_stuck") and "stopped" in row.get("error", ""))
    return say(ok, "simulation dies", f"exit {code}, cancelled {note.is_file()}, "
               f"{row.get('verdict')}, stuck {row.get('robot_stuck')}: {row.get('error')}")


def transparent(out):
    """Without faults, a robot must not notice that the bench stands in between."""
    answers = []
    for name, options in (("direct", []), ("between", ["--proxies"])):
        folder = out / "transparent" / name
        file = folder / "answers.txt"
        bench("run", path("collect_lab"), "--out", folder, "--start-command", f"{PROBE} {file}",
              *options)
        answers.append(file.read_text().splitlines() if file.is_file() else [f"nothing {name}"])
    different = [f"{a} <> {b}" for a, b in zip(*answers) if a != b]
    # Only the run with --proxies may have gone through them.
    requests = [sum("door_request" in line for f in (out / "transparent" / name).rglob("events.jsonl")
                    for line in f.read_text().splitlines()) for name in ("direct", "between")]
    ok = (len(answers[0]) == len(answers[1]) > 10 and not different
          and requests[0] == 0 and requests[1] > 0)
    return say(ok, "transparent", f"{len(answers[0])} answers {different}, door requests {requests}")


def judged_again(out):
    """`judge` must come to the verdict of the run."""
    bad = []
    for file in sorted(out.rglob("run1/events.jsonl")):
        if not (file.parents[2] / "results.json").is_file():
            continue  # stopped on purpose
        rows, _ = verdicts(file.parents[2])
        row = next(r for r in rows if r["scenario"] == file.parents[1].name)
        if row["verdict"] == "ERROR":
            continue
        # The whole verdict with its flags, not only the exit code.
        said = subprocess.run([sys.executable, "-m", "saidao", "judge", "--out", str(file.parent)],
                              check=False, capture_output=True, text=True)
        wanted = " + ".join([row["verdict"], *row["flags"]])
        first = said.stdout.splitlines()[0] if said.stdout else ""
        if said.returncode != EXIT[row["verdict"]] or f": {wanted}  (" not in first:
            bad.append(f"{file} ({first!r}, expected {wanted})")
    return say(not bad, "judged again", ", ".join(bad))


def cases():
    for scenario, expected in DEMO.items():
        if expected:
            yield case, "demo", scenario, expected, []
    command = ["--no-demo-robot", "--start-command"]
    for scenario in DEMO:
        yield case, "careful", scenario, P, [*command, CAREFUL]
    for label, (words, scenarios) in OTHERS.items():
        for scenario, expected in scenarios.items():
            yield case, label, scenario, expected, [*command, words]
    yield case, "demo-proxies", "collect_lab", P, ["--proxies"]
    for behaviour in SERVERS:
        yield server, behaviour
    yield transparent,
    yield stopping,
    yield stuck_command,
    yield stuck_after_cancel,
    yield freeze_with_open_door,
    yield broken_bench,
    yield simulation_dies,
    yield mistakes,


def main():
    out = pathlib.Path(sys.argv[1]).resolve()
    options = sys.argv[2:]
    out.mkdir(parents=True, exist_ok=True)
    os.environ["PYTHONPATH"] = f"{ROOT}/src:" + os.environ.get("PYTHONPATH", "")
    todo, last, part = list(cases()), True, "all"
    if "--quick" in options:
        todo = [c for c in todo if c[1:3] in QUICK or c[0] in (server, mistakes, broken_bench)]
        last = False
    elif "--part" in options:
        part, parts = map(int, options[options.index("--part") + 1].split("/"))
        todo, last = todo[part - 1::parts], part == parts
    out /= f"part_{part}"
    if out.exists():
        sys.exit(f"{out} exists already: old results must not be mixed with new ones")
    out.mkdir()
    shipped = {p.stem for p in (ROOT / "scenarios").rglob("*.yaml")}
    ok = shipped == set(DEMO)
    if not ok:
        say(False, "scenarios without an expected verdict, or missing", shipped ^ set(DEMO))
    # Here ROS is there: its tests must run, not be skipped.
    tests = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                            str(ROOT / "src" / "tests")], check=False,
                           env={**os.environ, "SAIDAO_NEED_ROS": "1"})
    ok &= tests.returncode == 0
    for function, *words in todo:
        try:
            ok &= function(out, *words)
        except Exception as error:  # the other cases are still worth knowing
            ok = say(False, f"{function.__name__} {words}", repr(error))
    ok &= judged_again(out)
    if last:
        passive = subprocess.run(["bash", str(TOOLS / "check_passive.sh"),
                                  str(out / "passive")], check=False)
        ok &= passive.returncode == 0
    print("SELFTEST OK" if ok else "SELFTEST FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
