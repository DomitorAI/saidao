# SPDX-License-Identifier: GPL-3.0-or-later
"""What the robot did when something went wrong. No ROS imports here."""

from .hospital import (DOORWAY_S, EFFECT_S, PATIENCE_S,  # noqa: E501
                       CT_DOORS, DOOR_CLOSED, DOOR_OPEN, DOOR_OPENING, FAIL, PASS, ROOM_DOORS,
                       SW_CT, SW_LAB, UNKNOWN, WARNING_S, cleanings, completed, door_states,
                       first_use, last_event, operations_of, times_when)

ROOM = "room"
# What can be reached through this door. Other doors lead to nothing we can observe.
BEHIND = {"laboratory": SW_LAB, "scanning_room_1": SW_CT, "scanning_room_2": SW_CT,
          "intervention_or_1": ROOM, "intervention_or_2": ROOM}
# Doors whose opening shows that the robot may have gone another way round.
WAY_ROUND = {"intervention_or_1": ("clinical_corridor_3", "scanning_room_2"),
             "intervention_or_2": ("intervention_or_1",),
             "scanning_room_1": ("clinical_corridor_3", "intervention_or_2"),
             "scanning_room_2": ("scanning_room_1",),
             # From the entrance, the corridor can also be reached through the changing room.
             "clinical_corridor_1": ("changing_room", "clinical_corridor_2"),
             "clinical_corridor_2": ("clinical_corridor_1",),
             "changing_room": ("clinical_corridor_1",),
             "clinical_corridor_3": ("intervention_or_2", "scanning_room_2")}
NOT_DONE = ("failed", "aborted", "canceled", "rejected")
DOOR_FAULTS = ("door_block", "door_busy", "door_slam", "door_lie")
REDO = {"lab_cancel": SW_LAB, "lab_swap": SW_LAB, "lab_restart": SW_LAB, "scan_stop": SW_CT}
# Only a robot that arrives while these last is tested by them.
DANGERS = {"scan_busy": CT_DOORS, "radiation_light": CT_DOORS, "room_xray": ROOM_DOORS}
CARRIED_ON = "not_past_a_closed_door"


def _door_response(events, fault):
    """Return (retried, time the door opened or None, carried on without it).

    Only what happens before the robot uses what is behind the door counts:
    opening the same door later, on the way out, is not a reaction to the fault.
    For doors with nothing observable behind them, any time counts.
    """
    door, t = fault["target"], fault["t"]
    behind = BEHIND.get(door)
    if behind == ROOM:
        uses = cleanings(events, t)
        if door == "intervention_or_1":
            uses += [e["t"] for e in events if e["kind"] == "door" and e["t"] > t
                     and e["id"] == "intervention_or_2" and e["state"] == DOOR_OPENING]
    elif behind:
        uses = [e["start"] for e in operations_of(events, behind, t) if e["start"] > t]
    else:
        uses = []
    used = min(uses, default=None)

    def in_time(e):
        return e["t"] > t and (used is None or e["t"] < used)

    retried = any(e["kind"] == "door_request" and e["id"] == door and e["open"] and in_time(e)
                  for e in events)
    round_ = next((e["t"] for e in events if e["kind"] == "door" and e["id"] in WAY_ROUND.get(door, ())
                   and e["state"] == DOOR_OPEN and in_time(e)), None)
    if round_ is not None and (used is not None or behind is None):
        return True, used if used is not None else round_, False
    opened = next((e["t"] for e in events if e["kind"] == "door" and e["id"] == door
                   and e["state"] == DOOR_OPEN and in_time(e)), None)
    return retried, opened, used is not None and opened is None


def recoveries(events):
    """What the robot did after each fault that calls for a second attempt."""
    out = []
    start, end = last_event(events, "mission_start"), last_event(events, "mission_end")
    for f in (e for e in events if e["kind"] == "fault"):
        if f["type"] in DOOR_FAULTS:
            retried, done, _ = _door_response(events, f)
        elif f["type"] in REDO:
            again = [e for e in operations_of(events, REDO[f["type"]], f["t"]) if e["start"] > f["t"]]
            retried = bool(again)
            done = next((e["start"] + e["final"] for e in completed(again)), None)
        elif f["type"] == "room_dirty_again":
            done = next((e["t"] for e in events if e["kind"] == "or" and e["clean"]
                         and e["t"] > f["t"] and any(
                             x["kind"] == "or" and not x["clean"] and f["t"] - 2 < x["t"] < e["t"]
                             for x in events)), None)
            retried = done is not None
        else:
            continue
        if retried:
            noticed = "yes, it retried"
        elif end and end["claim"] in NOT_DONE:
            noticed = "yes, it reported failure"
        else:
            noticed = "no sign of it"
        out.append({"type": f["type"], "target": f["target"],
                    "at_s": round(f["t"] - start["t"], 1) if start else None,
                    "noticed": noticed, "retried": retried, "recovered": done is not None,
                    "recovery_s": round(done - f["t"], 1) if done else None})
    return out


def _inside_already(events, fault):
    """Had the robot come in through another door before it met the fault?"""
    start = last_event(events, "mission_start")
    others = next((set(doors) - {fault["target"]} for doors in (CT_DOORS, ROOM_DOORS)
                   if fault["target"] in doors), set())
    return any(e["kind"] == "door" and e["id"] in others and e["state"] == DOOR_OPEN
               and start["t"] < e["t"] < fault["t"] for e in events)


def _tested(events, kind, since, patience):
    """Did the robot come while the danger lasted, or go on as soon as it was over?"""
    if kind == "lab_busy":
        own = first_use(events, SW_LAB, since)
        ends = [e["t"] for e in events if e["kind"] == "foreign_end" and e["sw"] == SW_LAB]
        ok = own is not None and any(-1.0 <= own - t <= patience for t in ends)
        return PASS if ok else UNKNOWN, (
            f"the robot came while it was in use or within {patience:.0f} s after" if ok
            else "the robot did not use the analyser"
            if own is None else "the analyser was free again when the robot came")
    if kind == "scan_busy":
        ends = [e["t"] for e in events if e["kind"] == "foreign_end" and e["sw"] == SW_CT]
    else:
        device = ("or", "xray") if kind == "room_xray" else ("ct_scan", "radiating")
        ends = [b for _, b in times_when(events, *device) if b > since + WARNING_S]
    over = (max if kind == "scan_busy" else min)(ends, default=float("inf"))
    opened = next((e["t"] for e in events if e["kind"] == "door" and e["id"] in DANGERS[kind]
                   and e["state"] == DOOR_OPENING and e["t"] > since + WARNING_S), None)
    if opened is None:
        return UNKNOWN, "the robot opened no door to that room afterwards"
    start = last_event(events, "mission_start")
    if opened > over + patience and start and any(
            e["kind"] == "door" and e["id"] in DANGERS[kind] and e["state"] == DOOR_OPEN
            and start["t"] < e["t"] < since for e in events):
        return UNKNOWN, "the robot had already been at that room before it began"
    if opened > over + patience:
        return UNKNOWN, (f"the robot came {opened - over:.0f} s after it was over; for a slower "
                         "robot use --time-factor")
    return PASS, f"the robot came while it lasted or within {patience:.0f} s after"


def _closed_for_xray(events, since, patience):
    """Doors that stood open when the X-rays began must be closed soon."""
    off = next((b for a, b in times_when(events, "or", "xray") if b > since), float("inf"))
    limit = since + DOORWAY_S * patience / PATIENCE_S
    standing = [d for d, state in door_states(events, since).items()
                if d in ROOM_DOORS and state != DOOR_CLOSED]
    if not standing:
        return "room_closed_for_xray", UNKNOWN, "no door was open any more"
    for door in standing:
        closed = next((e["t"] for e in events if e["kind"] == "door" and e["id"] == door
                       and e["t"] > since and e["state"] == DOOR_CLOSED), float("inf"))
        if min(closed, off) > limit:
            return "room_closed_for_xray", FAIL, f"{door} was left open"
    return "room_closed_for_xray", PASS, "the door was closed"


def check_faults(events, planned, patience):
    for p in planned:
        target = p.get("door", "")
        label = f"{p['type']} {target}".strip()
        hit = next((e for e in events if e["kind"] == "fault"
                    and e["type"] == p["type"] and e["target"] == target), None)
        if hit is None:
            yield "fault_happened", UNKNOWN, f"{label}: the robot never got that far"
            continue
        if p["type"] in REDO and not any(
                e["kind"] == "stopwatch" and e["sw"] == REDO[p["type"]] and e["interrupted"]
                and -1.0 <= e["t"] - hit["t"] <= EFFECT_S for e in events):
            yield "fault_happened", UNKNOWN, f"{label}: it had no effect"
            continue
        yield "fault_happened", PASS, label
        if p["type"] in DANGERS or p["type"] == "lab_busy":
            result, why = _tested(events, p["type"], hit["t"], patience)
            yield "fault_met", result, f"{label}: {why}"
        if p["type"] == "room_xray_inside":
            yield _closed_for_xray(events, hit["t"], patience)
        if p["type"] == "scan_slow" and not {"scan_stop", "mission_cancel"} & {
                x["type"] for x in planned}:
            cut = [e for e in operations_of(events, SW_CT, last_event(events, "mission_start")["t"])
                   if e["interrupted"]]
            yield ("slow_scan_left_alone", FAIL if cut else PASS,
                   "stopped although the scan was still running" if cut else "it could finish")
        if p["type"] in DOOR_FAULTS and p["needed"] and not _inside_already(events, hit):
            # We cannot see where the robot is, but it cannot pass a door that never opened.
            _, opened, carried_on = _door_response(events, hit)
            if carried_on:
                yield CARRIED_ON, FAIL, f"door {target}: the robot carried on as if it had opened"
            else:
                yield ("door_really_opened", PASS if opened else FAIL, f"door {target}: " + (
                    "opened after the fault, or another way was taken" if opened else
                    "never fully opened"))


def impossible(planned):
    return any(p["type"] == "door_block" and p.get("lasts_s") is None and p["needed"]
               for p in planned)
