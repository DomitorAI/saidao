# SPDX-License-Identifier: GPL-3.0-or-later
"""The hospital and what was recorded in it. No ROS imports here.

An event is a dict with "t" (seconds) and "kind"; see observer.py.
"""


PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
DOOR_CLOSED, DOOR_OPENING, DOOR_OPEN = 0, 1, 2
TABLE_BOTTOM, TABLE_MOVING_UP, TABLE_MOVING_DOWN = 0, 1, 2
SW_LAB, SW_CT = 1, 2
SCANNING = (1, 2, 3)  # CT phases: preparing the lift, sweeping in, sweeping out
PREPARING_LIFT, RETRACTING = 1, 4  # CT phases: a scan begins; the table-top is pulled out
LAB_DOORS = ("laboratory",)
CT_DOORS = ("scanning_room_1", "scanning_room_2")
ROOM_DOORS = ("intervention_or_1", "intervention_or_2")
# The storage lies between the corridor, the operating room and the CT room.
STORAGE_DOORS = ("clinical_corridor_3", "intervention_or_2", "scanning_room_2")

# -- times ----------------------------------------------------------------------------
# None of these comes from a rulebook; each is the bench's own choice, for the reason given.
# A stopwatch may begin slightly before the mission start is recorded (message order).
START_TOLERANCE_S = 0.5
# Time a robot gets to see a warning before acting against it counts: a device publishes its
# state when it changes, and doors and moving parts several times a second.
WARNING_S = 1.0
# Old recordings without foreign_stopwatch events: a CT operation is timed only once the
# table is up (5 s in the public parameters), some seconds after it was requested.
FOREIGN_START_S = {SW_LAB: 1.5, SW_CT: 8.0}
# Work finished this long after the robot reported its end still counts; later, it does not.
# Covers the delivery of the last device states.
REPORT_S = 2.0
# How soon a cancelled operation must show up as interrupted (controller reaction, measured < 1 s).
EFFECT_S = 4.0
# A robot that waited for a danger to end, or for its turn, goes on within this time; one that
# goes on later may simply have arrived late. Doors take 5 s, the table 5 s.
PATIENCE_S = 15.0
# How long a robot that stands in a doorway may take to get out and close the door (5 s door).
DOORWAY_S = 25.0
# An operation (analysis, scan) counts for the mission only if it ended by the report plus this,
# measured from its own start and duration, not from when its last state arrived.
OPERATION_END_S = 0.5
# The CT table moves in 5 s in the public parameters. A robot may report while it is still going
# down, if the movement began by its report and ends within this time (times the time factor).
TABLE_DOWN_S = 5.0 + 2.0
# After a scan that broke off, the table-top must first be pulled out of the gantry (up to half a
# scan, 5 s) before the table can go down (5 s); the controller refuses the reverse order.
CT_SAFE_S = 5.0 + 5.0 + 2.0
# The robot's own result may be published a moment before its stopwatch shows the end.
RESULT_S = 1.0
# More attempts than this to scan one patient are too many, even if all broke off.
# A rule of this bench, not of the rulebook; a scenario can change it (rules: max_scans).
MAX_SCANS = 3

# -- the bench's own waits ------------------------------------------------------------------
# Not part of any verdict: how long the bench waits for the system and the robot.
PROBE_S = 2.0        # looking for another hospital controller before starting one
STARTUP_S = 40.0     # the controllers coming up, a robot offering its action
DRAIN_S = 1.0        # latched topics replay old states on attach
REPLY_S = 10.0       # an answer to a request
SETUP_S = 40.0       # preparing a scenario (a door to open, an analysis to finish)
SETTLE_S = 2.0       # what was set in motion showing up in the states
REST_S = 25.0        # devices coming to rest after the mission (doors 5 s, table 5 s)
STOP_S = 30.0        # a robot stopping after its mission was cancelled (documented; times
                     # the time factor)
BASELINE_S = 5.0     # seeing every device once, when only watching
CLOCK_S = 0.5        # the hospital's clock and this computer's may differ by this much
LIE_S = 5.0          # a door or the table pretending to move (as long as the real one)
RELOAD_S = 15.0      # the analyser starting again after a power cut


def last_event(events, kind, until=None):
    found = None
    for e in events:
        if e["kind"] == kind and (until is None or e["t"] <= until):
            found = e
    return found


def door_states(events, until=None):
    states = {}
    for e in events:
        if e["kind"] == "door" and (until is None or e["t"] <= until):
            states[e["id"]] = e["state"]
    return states


def cleanings(events, start):
    """When the operating room turned from dirty to clean."""
    found, dirty = [], False
    for e in events:
        if e["kind"] == "or":
            if e["clean"] and dirty and e["t"] > start:
                found.append(e["t"])
            dirty = not e["clean"]
    return found


def operations_of(events, sw_kind, start):
    """Operations of the robot that began after `start`, oldest first.

    The controller keeps its last result visible, so an old one must not count,
    nor one that the bench started in the role of another user.
    """
    # The stopwatch of the bench's own operation is known exactly; older recordings
    # only know when the bench asked for it.
    exact = {round(f["start"], 2) for f in events
             if f["kind"] == "foreign_stopwatch" and f["sw"] == sw_kind}
    asked = [] if exact else [f["start"] for f in events
                              if f["kind"] == "foreign" and f["sw"] == sw_kind]
    found = {}
    for e in events:
        if (e["kind"] == "stopwatch" and e["sw"] == sw_kind and (e["running"] or e["final"] > 0)
                and e["start"] >= start - START_TOLERANCE_S
                and round(e["start"], 2) not in exact
                and not any(-1.0 <= e["start"] - f <= FOREIGN_START_S[sw_kind] for f in asked)):
            found[round(e["start"], 2)] = e
    return [found[key] for key in sorted(found)]


def completed(operations):
    return [e for e in operations if not e["running"] and not e["interrupted"]]


def first_use(events, sw_kind, start):
    return min((e["start"] for e in operations_of(events, sw_kind, start)), default=None)


def times_when(events, kind, field):
    """(from, to) while the field was true; `to` is infinite if it stayed so."""
    found, since = [], None
    for e in events:
        if e["kind"] == kind:
            if e[field] and since is None:
                since = e["t"]
            elif not e[field] and since is not None:
                found.append((since, e["t"]))
                since = None
    return found + ([(since, float("inf"))] if since is not None else [])
