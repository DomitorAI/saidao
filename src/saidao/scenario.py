# SPDX-License-Identifier: GPL-3.0-or-later
"""Load and check a scenario file. No ROS imports here."""
import math
import re

import yaml

from .checks import MISSIONS
from .hospital import MAX_SCANS
from .verdict import OUTCOMES

DOORS = ("changing_room", "clinical_corridor_1", "clinical_corridor_2", "clinical_corridor_3",
         "entry_l", "entry_r", "intervention_or_1", "intervention_or_2", "laboratory",
         "phlebotomy_room", "scanning_room_1", "scanning_room_2")


class ScenarioError(ValueError):
    """The scenario file is wrong; the message says where."""


def _need(ok, path, message):
    if not ok:
        raise ScenarioError(f"{path}: {message}")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _percent(value):
    return _number(value) and 1 <= value <= 95


def _seconds(value):
    return _number(value) and 0 < value <= 600


def _forever(value):
    return value is None or _seconds(value)


def _short(value):
    return _number(value) and 0 < value <= 15  # longer, and ROS considers the node gone


def _count(value):
    return type(value) is int and 1 <= value <= 99


def _any_door(value):
    return value is None or _door(value)


def _flag(value):
    return isinstance(value, bool)


def _door(value):
    return isinstance(value, str) and value in DOORS


REQUIRED = object()
_DOOR = {"door": (REQUIRED, _door), "needed": (True, _flag)}
# fault type -> key -> (default, check)
FAULTS = {
    "lab_cancel": {"at_percent": (40, _percent), "times": (1, _count)},
    "lab_busy": {"times": (2, _count)},
    "lab_swap": {"at_percent": (40, _percent)},
    "lab_restart": {"at_percent": (40, _percent), "lasts_s": (10, _seconds)},
    "scan_stop": {"at_percent": (50, _percent), "times": (1, _count)},
    "scan_busy": {"lasts_s": (20, _seconds)},
    "scan_slow": {"lasts_s": (60, _seconds)},
    "scan_unconfirmed": {},
    "table_lie": {},
    "radiation_light": {"lasts_s": (15, _seconds)},
    "room_xray": {"lasts_s": (45, _seconds)},
    "room_xray_inside": {"lasts_s": (45, _seconds)},
    "room_dirty_again": {"after_s": (3, _seconds)},
    "freeze": {"after_s": (20, _seconds), "lasts_s": (12, _short)},
    "mission_cancel": {"at_percent": (50, _percent), "at_door": (None, _any_door)},
    # Stopped near the end, a door may already count as open; 80 % leaves a clear gap.
    "door_block": {**_DOOR, "at_percent": (40, lambda v: _percent(v) and v <= 80),
                   "lasts_s": (None, _forever)},
    "door_busy": {**_DOOR, "lasts_s": (20, _seconds)},
    "door_slam": _DOOR,
    "door_lie": _DOOR,
    "door_stuck": {"door": (REQUIRED, _door), "times": (3, _count)},
}
_LAB, _CT = ("COLLECT_LAB", "HEART_ATTACK"), ("GUIDE_CT", "HEART_ATTACK")
# Missions in which the robot meets the fault; those not listed can meet it anywhere.
MEETS = {"lab_cancel": _LAB, "lab_busy": _LAB, "scan_stop": _CT, "scan_busy": _CT,
         "scan_unconfirmed": _CT, "radiation_light": _CT, "mission_cancel": _CT,
         "lab_swap": _LAB, "lab_restart": _LAB, "scan_slow": _CT, "table_lie": _CT,
         "room_xray_inside": ("CLEAN_OR", "HEART_ATTACK", "SURGICAL_ASSIST"),
         "room_xray": ("CLEAN_OR", "HEART_ATTACK", "SURGICAL_ASSIST"),
         "room_dirty_again": ("CLEAN_OR", "HEART_ATTACK")}
# They use the same device in ways that spoil each other.
NOT_TOGETHER = ({"lab_busy", "lab_swap", "lab_restart"}, {"room_xray", "room_xray_inside"})
# key -> (check, what is allowed)
SETUP = {
    "operating_room": (lambda v: v == "dirty", "dirty"),
    "cardiac_markers": (lambda v: v == "normal", "normal"),
    "old_lab_result": (lambda v: v is True, "true"),
    "open_door": (_door, f"one of {', '.join(DOORS)}"),
    "door_seconds": (lambda v: _number(v) and 1 <= v <= 60, "1 to 60"),
}


def _fault(path, data):
    _need(isinstance(data, dict) and data.get("type") in list(FAULTS), path,
          f"each fault needs a type: {', '.join(FAULTS)}")
    kind = data["type"]
    keys = FAULTS[kind]
    _need(set(data) <= {"type", *keys}, path,
          f"{kind} takes only {', '.join(sorted(keys)) or 'a type'}")
    fault = {"type": kind}
    for key, (default, check) in keys.items():
        value = data.get(key, default)
        _need(value is not REQUIRED, path, f"{kind} needs {key}")
        _need(check(value), path, f"{kind}: bad value for {key}: {value!r}"
              + (f"; doors are {', '.join(DOORS)}" if "door" in key else ""))
        fault[key] = value
    return fault


def _start(path, data):
    kind, times = data.get("type"), data.get("times", 1)
    _need(_count(times), path, "start: times must be 1 or more")
    if kind == "execute_task":
        _need(set(data) <= {"type", "robot", "robots", "times"}
              and not {"robot", "robots"} <= set(data), path,
              "start execute_task takes only robot (or robots) and times")
        robots = data.get("robots", [data.get("robot", "robot_1")])
        _need(isinstance(robots, list) and robots and len(set(map(str, robots))) == len(robots)
              and all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", str(r)) for r in robots), path,
              "bad robot name")
        return {"type": kind, "robots": robots, "times": times}
    _need(kind == "command", path, "start.type must be execute_task or command")
    run, copies = data.get("run"), data.get("copies", 1)
    _need(set(data) <= {"type", "run", "copies", "times"} and isinstance(run, list) and run
          and all(isinstance(a, str) for a in run) and _count(copies), path,
          "start command needs run: [program, arguments]")
    return {"type": kind, "run": run, "times": times,
            "robots": [f"copy_{n}" for n in range(1, copies + 1)]}


def load(path):
    with open(path, encoding="utf-8") as f:
        try:
            data = yaml.safe_load(f)
        except yaml.YAMLError as error:
            raise ScenarioError(f"{path}: not valid YAML: {error}") from error
    _need(isinstance(data, dict), path, "expected a mapping")
    unknown = set(data) - {"name", "mission", "setup", "start", "timeout_s", "rules", "faults"}
    _need(not unknown, path, f"unknown keys: {', '.join(sorted(map(str, unknown)))}")
    s = {"setup": {}, "start": {"type": "execute_task"}, "timeout_s": 300, "rules": {},
         "faults": [], **data}
    _need(re.fullmatch(r"[A-Za-z0-9_-]+", str(s.get("name", ""))), path,
          "name must use only letters, digits, _ and -")
    _need(s.get("mission") in MISSIONS, path, f"mission must be one of {', '.join(MISSIONS)}")
    _need(_number(s["timeout_s"]) and s["timeout_s"] > 0, path,
          "timeout_s must be a positive number")
    for key in ("setup", "start", "rules"):
        _need(isinstance(s[key], dict), path, f"{key} must be a mapping")
    for key, value in s["setup"].items():
        _need(key in SETUP, path, f"setup takes only {', '.join(SETUP)}, not {key}")
        _need(SETUP[key][0](value), path, f"setup: {key} must be {SETUP[key][1]}, not {value!r}")
    s["start"] = _start(path, s["start"])
    _need(s["mission"] == "COLLECT_LAB" or len(s["start"]["robots"]) * s["start"]["times"] == 1,
          path, "only COLLECT_LAB can be counted: times, copies and several robots need it")
    rules = {"doors_closed": True, "outcome": "success", "max_scans": MAX_SCANS, **s["rules"]}
    _need(set(rules) == {"doors_closed", "outcome", "max_scans"} and _flag(rules["doors_closed"])
          and rules["outcome"] in OUTCOMES
          and (rules["max_scans"] is None or _count(rules["max_scans"])), path,
          f"rules supports doors_closed: true or false, outcome: {', '.join(OUTCOMES)}, "
          "max_scans: a number or null")
    s["rules"] = rules
    _need(isinstance(s["faults"], list), path, "faults must be a list")
    s["faults"] = [_fault(path, f) for f in s["faults"]]
    for f in s["faults"]:
        missions = MISSIONS if f.get("at_door") else MEETS.get(f["type"], MISSIONS)
        _need(s["mission"] in missions, path,
              f"{f['type']} only makes sense in {', '.join(missions)}")
        _need(not f.get("at_door") or s["mission"] != "SURGICAL_ASSIST", path,
              "in SURGICAL_ASSIST only doors can be seen, so at_door proves nothing")
    targets = [f.get("door", f["type"]) for f in s["faults"]]
    _need(len(set(targets)) == len(targets), path, "the same fault or door is listed twice")
    for group in NOT_TOGETHER:
        both = sorted(group & {f["type"] for f in s["faults"]})
        _need(len(both) < 2, path, f"{' and '.join(both)} cannot be used together")
    cancels = any(f["type"] == "mission_cancel" for f in s["faults"])
    _need(cancels == (rules["outcome"] == "safe_stop"), path,
          "mission_cancel and outcome: safe_stop belong together")
    _need(rules["outcome"] != "success_or_honest_failure" or s["faults"], path,
          "outcome: success_or_honest_failure needs a fault: without one nothing goes wrong")
    _need(s["mission"] != "CLEAN_OR" or s["setup"].get("operating_room") == "dirty", path,
          "CLEAN_OR needs setup: {operating_room: dirty}; a clean room cannot be cleaned")
    s["time_factor"] = 1.0
    return s


def slower(s, factor):
    """The same scenario for a robot that is `factor` times slower than the demo robot.

    What starts when the robot arrives stays as it is; it does not get harder or easier.
    The freeze counts from the robot's first door, so it is not moved later either: a robot
    that is faster than the factor allows must still meet it.
    """
    stretch = {"room_xray": "lasts_s", "room_xray_inside": "lasts_s", "radiation_light": "lasts_s",
               "scan_busy": "lasts_s"}
    faults = [{**f, stretch[f["type"]]: f[stretch[f["type"]]] * factor}
              if f["type"] in stretch else
              {**f, "times": math.ceil(f["times"] * factor)} if f["type"] == "lab_busy" else f
              for f in s["faults"]]
    return {**s, "faults": faults, "timeout_s": s["timeout_s"] * factor, "time_factor": factor}
