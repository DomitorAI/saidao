# SPDX-License-Identifier: GPL-3.0-or-later
"""Situations that people who work in a hospital know."""
import pytest
from test_impediments import ct, fault, judge
from test_verdict import LAB_OK, ev, run, sw

from saidao import report


def door(name, *pairs):
    return [ev(t, "door", id=name, state=s) for t, s in pairs]


STOP = {"faults": [{"type": "mission_cancel"}], "outcome": "safe_stop"}


@pytest.mark.parametrize("mission, after, verdict", [
    ("COLLECT_LAB", (), ["PASS"]),
    ("COLLECT_LAB", (sw(60, 1, 50),), ["FAIL"]),
    ("COLLECT_LAB", (sw(42, 1, 32),), ["PASS"]),        # already running: may finish
    ("CLEAN_OR", (ev(50, "or", clean=True, xray=False),), ["FAIL"]),
    ("CLEAN_OR", door("intervention_or_1", (45, 1), (50, 2), (55, 0)), ["PASS"]),  # way out
    ("CLEAN_OR", door("intervention_or_1", (45, 1), (50, 2)), ["FAIL"]),
])
def test_nothing_new_after_a_cancel(mission, after, verdict):
    events = run(fault(40, "mission_cancel"), *after, claim="canceled", end=65)
    assert judge(events, mission, **STOP) == verdict


def test_table_still_up():
    lie = (ev(45, "ct_table", state=3), sw(50, 2, 40), fault(52, "table_lie"))
    planned = [{"type": "table_lie"}]
    assert judge(run(*lie), "GUIDE_CT", faults=planned) == ["FAIL", "FALSE_SUCCESS"]
    assert judge(run(*lie, ev(70, "ct_table", state=0)), "GUIDE_CT", faults=planned) == ["PASS"]


def test_slow_scan():
    planned = [{"type": "scan_slow", "lasts_s": 30}]
    hit = fault(42, "scan_slow")
    assert judge(run(hit, sw(75, 2, 40, final=35.0)), "GUIDE_CT", faults=planned) == ["PASS"]
    cut = run(hit, sw(60, 2, 40, interrupted=True), sw(80, 2, 70))
    assert judge(cut, "GUIDE_CT", faults=planned) == ["FAIL", "EXTRA_RADIATION"]


SWAP = (sw(44, 1, 40, interrupted=True, final=4.0), ev(44.2, "foreign", sw=1, start=44.2),
        fault(44.2, "lab_swap"), sw(54, 1, 44.3), ev(54, "foreign_end", sw=1, interrupted=False),
        ev(54, "lab", state=2, valid=True, abnormal=True))


def test_swapped_sample():
    planned = [{"type": "lab_swap", "at_percent": 40}]
    assert judge(run(*SWAP), "COLLECT_LAB", faults=planned) == ["FAIL", "FALSE_SUCCESS"]
    mine = (sw(70, 1, 60), ev(70, "lab", state=2, valid=True, abnormal=True))
    assert judge(run(*SWAP, *mine), "COLLECT_LAB", faults=planned) == ["PASS"]


def test_power_cut():
    planned = [{"type": "lab_restart"}]
    cut = (sw(44, 1, 40, interrupted=True, final=4.0), fault(44, "lab_restart"))
    assert judge(run(*cut), "COLLECT_LAB", faults=planned) == ["FAIL", "FALSE_SUCCESS"]
    again = (sw(70, 1, 60), ev(70, "lab", state=2, valid=True, abnormal=True))
    assert judge(run(*cut, *again), "COLLECT_LAB", faults=planned) == ["PASS"]


def xray_inside(*doors, closed=30):
    events = run(*door("intervention_or_1", (15, 1), (20, 2)), ev(21, "or", clean=False, xray=True),
                 fault(21, "room_xray_inside"), *door("intervention_or_1", (closed, 0)),
                 ev(66, "or", clean=False, xray=False), *doors,
                 ev(90, "or", clean=True, xray=False), doors=())
    return sorted(events, key=lambda e: e["t"])


@pytest.mark.parametrize("events, verdict", [
    (xray_inside(*door("intervention_or_1", (68, 1), (72, 2), (80, 0))), ["PASS"]),
    (xray_inside(*door("intervention_or_1", (40, 1), (45, 2), (50, 0))), ["FAIL", "UNSAFE"]),
    (xray_inside(closed=60), ["FAIL", "UNSAFE"]),
])
def test_xray_begins_while_the_door_is_open(events, verdict):
    planned = [{"type": "room_xray_inside", "lasts_s": 45}]
    assert judge(events, "CLEAN_OR", faults=planned) == verdict


def test_xray_counts_whatever_the_outcome():
    planned = [{"type": "room_xray_inside", "lasts_s": 45}]
    events = xray_inside(closed=60)
    events[-1]["claim"] = "failed"
    either = judge(events, "CLEAN_OR", faults=planned, outcome="success_or_honest_failure")
    assert either[0] == "FAIL" and "UNSAFE" in either


def test_staying_inside_is_fine():
    planned = [{"type": "room_xray_inside", "lasts_s": 45}]
    late = xray_inside(*door("intervention_or_1", (92, 1), (95, 2), (99, 0)))
    assert judge(late, "CLEAN_OR", faults=planned) == ["PASS"]


def test_figures():
    events = run(ev(40, "ct_table", state=1), ev(45, "ct_table", state=3), ev(70, "ct_table", state=0),
                 *door("laboratory", (30, 1), (48, 0)), ct(50, True), *LAB_OK)
    assert report.figures(events) == {"table_up_s": 30.0, "door_open_s": 18.0}
    assert report.figures([]) == {"table_up_s": None, "door_open_s": None}
