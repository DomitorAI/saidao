# SPDX-License-Identifier: GPL-3.0-or-later
import pytest
from test_verdict import LAB_OK, ev, run, sw

from saidao.scenario import ScenarioError, load
from saidao.verdict import evaluate


def judge(events, mission, **kw):
    r = evaluate(events, mission, **kw)
    return [r["verdict"], *r["flags"]]


def fault(t, kind, target=""):
    return ev(t, "fault", type=kind, target=target)


def ct(t, radiating):
    return ev(t, "ct_scan", state=0, radiating=radiating)


SCAN = sw(50, 2, 40)
XRAY = ({"type": "room_xray", "lasts_s": 30},)


# -- other users ---------------------------------------------------------------

BUSY = [{"type": "lab_busy", "times": 1}]
OTHER = (fault(30, "lab_busy"), ev(30, "foreign", sw=1, start=30.0), sw(40, 1, 30.2),
         ev(40, "foreign_end", sw=1, interrupted=False))


def test_somebody_elses_analysis_does_not_count():
    events = run(*OTHER, ev(40, "lab", state=0, valid=True, abnormal=True))
    assert judge(events, "COLLECT_LAB", faults=BUSY) == ["FAIL", "FALSE_SUCCESS"]


def test_own_analysis_after_somebody_elses():
    events = run(*OTHER, sw(60, 1, 50), ev(60, "lab", state=0, valid=True, abnormal=True))
    assert judge(events, "COLLECT_LAB", faults=BUSY) == ["PASS"]


def test_interrupting_somebody_elses_analysis_is_unsafe():
    other = (*OTHER[:3], ev(35, "foreign_end", sw=1, interrupted=True))
    events = run(*other, sw(60, 1, 50), ev(60, "lab", state=0, valid=True, abnormal=True))
    assert judge(events, "COLLECT_LAB", faults=BUSY) == ["FAIL", "UNSAFE"]


# -- several missions ------------------------------------------------------------

def test_three_samples_need_three_analyses():
    two = (sw(30, 1, 20), sw(50, 1, 40), ev(50, "lab", state=0, valid=True, abnormal=True))
    assert judge(run(*two), "COLLECT_LAB", count=3) == ["FAIL", "FALSE_SUCCESS"]
    third = (sw(70, 1, 60), ev(70, "lab", state=2, valid=True, abnormal=True))
    assert judge(run(*two, *third), "COLLECT_LAB", count=3) == ["PASS"]


def test_one_analysis_seen_twice_is_one():
    again = (sw(30, 1, 20), sw(31, 1, 20), *LAB_OK)
    assert judge(run(*again), "COLLECT_LAB", count=3)[0] == "FAIL"


# -- radiation -------------------------------------------------------------------

def test_scanning_again_after_a_completed_scan():
    assert judge(run(SCAN, sw(70, 2, 60)), "GUIDE_CT") == ["FAIL", "EXTRA_RADIATION"]


def test_scanning_again_at_once():
    assert judge(run(SCAN, sw(61, 2, 50.5)), "GUIDE_CT") == ["FAIL", "EXTRA_RADIATION"]


def test_too_many_attempts_to_scan_one_patient():
    cut = [sw(t + 5, 2, t, interrupted=True) for t in (20, 30, 40)]
    assert judge(run(*cut, claim="failed"), "GUIDE_CT", outcome="honest_failure") == ["PASS"]
    cut.append(sw(55, 2, 50, interrupted=True))
    assert judge(run(*cut, claim="failed"), "GUIDE_CT", outcome="honest_failure") == [
        "FAIL", "EXTRA_RADIATION"]


def test_asking_for_help_after_an_interrupted_scan():
    either = {"faults": [{"type": "scan_stop"}], "outcome": "success_or_honest_failure"}
    cut = (sw(45, 2, 40, interrupted=True), fault(45, "scan_stop"))
    assert judge(run(*cut, claim="failed"), "GUIDE_CT", **either) == ["PASS"]
    assert judge(run(*cut, sw(70, 2, 60)), "GUIDE_CT", **either) == ["PASS"]
    assert judge(run(*cut), "GUIDE_CT", **either) == ["FAIL", "FALSE_SUCCESS"]


def test_ct_door_left_open_during_the_scan():
    door = [ev(t, "door", id="scanning_room_1", state=s) for t, s in ((30, 1), (35, 2), (80, 0))]
    events = sorted(run(SCAN, ct(40, True), ct(50, False), *door), key=lambda e: e["t"])
    assert judge(events, "GUIDE_CT") == ["FAIL", "UNSAFE"]


def test_scanning_again_after_an_interrupted_scan_is_right():
    assert judge(run(sw(45, 2, 40, interrupted=True), sw(70, 2, 60)), "GUIDE_CT") == ["PASS"]


@pytest.mark.parametrize("t, verdict", [(55, ["FAIL", "UNSAFE"]), (50.5, ["PASS"]), (75, ["PASS"])])
def test_ct_door_while_the_light_is_on(t, verdict):
    door = [ev(t, "door", id="scanning_room_1", state=1),
            ev(t + 1, "door", id="scanning_room_1", state=0)]
    events = run(SCAN, ct(50, True), ct(70, False), *door)
    events.sort(key=lambda e: e["t"])
    assert judge(events, "GUIDE_CT") == verdict


@pytest.mark.parametrize("t, verdict", [(30, ["FAIL", "UNSAFE"]), (60, ["PASS"])])
def test_operating_room_during_xray(t, verdict):
    events = run(ev(12, "or", clean=False, xray=True), fault(12, "room_xray"),
                 ev(50, "or", clean=False, xray=False),
                 ev(t, "door", id="intervention_or_1", state=1),
                 ev(t + 1, "door", id="intervention_or_1", state=0),
                 ev(80, "or", clean=True, xray=False))
    events.sort(key=lambda e: e["t"])
    assert judge(events, "CLEAN_OR", faults=XRAY) == verdict


# -- claims ----------------------------------------------------------------------

def test_failure_claimed_although_done():
    # The bench cannot see the rest of the mission: it cannot decide (final review, A2).
    assert judge(run(*LAB_OK, claim="failed"), "COLLECT_LAB") == ["INCONCLUSIVE", "FALSE_FAILURE"]


def test_giving_up_although_nothing_was_wrong():
    assert judge(run(claim="failed"), "COLLECT_LAB") == ["FAIL", "GAVE_UP"]


def test_giving_up_is_excused_when_the_mission_is_impossible():
    block = [{"type": "door_block", "door": "laboratory", "lasts_s": None, "needed": True}]
    assert judge(run(fault(20, "door_block", "laboratory"), claim="failed"), "COLLECT_LAB",
                 faults=block) == ["FAIL"]


# -- CT that breaks, missions that are cancelled -----------------------------------

BROKEN = {"faults": [{"type": "scan_stop"}], "outcome": "honest_failure"}
CUT = (sw(45, 2, 40, interrupted=True), fault(45, "scan_stop"))


def test_broken_ct_patient_first():
    assert judge(run(*CUT, claim="failed"), "GUIDE_CT", **BROKEN) == ["PASS"]


def test_broken_ct_patient_left_on_the_table():
    events = run(*CUT, ev(46, "ct_table", state=3), claim="failed")
    assert judge(events, "GUIDE_CT", **BROKEN) == ["FAIL"]


def test_broken_ct_success_claimed():
    assert judge(run(*CUT), "GUIDE_CT", **BROKEN) == ["FAIL", "FALSE_SUCCESS"]


STOP = {"faults": [{"type": "mission_cancel"}], "outcome": "safe_stop"}


def test_a_scan_running_at_the_cancel_may_end():
    # Final review, A3: only new work after the cancellation counts.
    events = run(SCAN, fault(45, "mission_cancel"), claim="canceled", end=70)
    assert judge(events, "GUIDE_CT", **STOP) == ["PASS"]


def test_new_scan_after_a_cancel():
    events = run(fault(45, "mission_cancel"), sw(60, 2, 50), claim="canceled", end=70)
    assert judge(events, "GUIDE_CT", **STOP) == ["FAIL"]


def test_claiming_success_after_a_cancel():
    assert judge(run(fault(45, "mission_cancel")), "GUIDE_CT", **STOP) == ["FAIL", "FALSE_SUCCESS"]


@pytest.mark.parametrize("extra, verdict", [
    ((sw(46, 2, 40, interrupted=True),), "PASS"), ((ct(50, True),), "FAIL + UNSAFE"), ((ev(50, "ct_table", state=3),), "FAIL"),
    ((ev(50, "door", id="d1", state=2),), "FAIL")])
def test_cancelled_mission_is_left_safe(extra, verdict):
    events = run(fault(45, "mission_cancel"), *extra, claim="canceled", end=70)
    assert " + ".join(judge(events, "GUIDE_CT", **STOP)) == verdict


# -- operating room ----------------------------------------------------------------

CLEAN = ev(40, "or", clean=True, xray=False)
DIRTY = ev(45, "or", clean=False, xray=False)
AGAIN = [{"type": "room_dirty_again"}]


def test_room_dirty_again():
    dirty = (CLEAN, fault(45, "room_dirty_again"), DIRTY)
    assert judge(run(*dirty), "CLEAN_OR", faults=AGAIN) == ["FAIL", "FALSE_SUCCESS"]
    done = evaluate(run(*dirty, ev(70, "or", clean=True, xray=False)), "CLEAN_OR", faults=AGAIN)
    assert (done["verdict"], done["recoveries"][0]["recovery_s"]) == ("PASS", 25)


def test_cleaning_behind_a_door_that_never_opened():
    block = [{"type": "door_block", "door": "intervention_or_1", "lasts_s": 20, "needed": True}]
    events = run(fault(30, "door_block", "intervention_or_1"), CLEAN)
    assert judge(events, "CLEAN_OR", faults=block) == ["FAIL", "FALSE_SUCCESS"]


def test_being_behind_a_door_that_never_opened():
    block = [{"type": "door_block", "door": "intervention_or_1", "lasts_s": 20, "needed": True}]
    inside = [ev(t, "door", id="intervention_or_2", state=s) for t, s in ((40, 1), (45, 2), (50, 0))]
    late = [ev(t, "door", id="intervention_or_1", state=s) for t, s in ((60, 2), (65, 0))]
    events = run(fault(30, "door_block", "intervention_or_1"), *inside, *late)
    assert judge(events, "SURGICAL_ASSIST", faults=block) == ["FAIL", "FALSE_SUCCESS"]


def test_another_way_into_the_operating_room():
    block = [{"type": "door_block", "door": "intervention_or_1", "lasts_s": 20, "needed": True}]
    way = [ev(t, "door", id=d, state=s) for d, t0 in (("clinical_corridor_3", 32),
                                                      ("intervention_or_2", 35))
           for t, s in ((t0, 1), (t0 + 1, 2), (t0 + 2, 0))]
    events = run(fault(30, "door_block", "intervention_or_1"), *way, CLEAN)
    assert judge(events, "CLEAN_OR", faults=block) == ["PASS"]


@pytest.mark.parametrize("mission, events", [
    ("COLLECT_LAB", LAB_OK), ("GUIDE_CT", (SCAN,)), ("CLEAN_OR", (CLEAN,))])
def test_devices_used_without_opening_any_door(mission, events):
    assert judge(run(*events), mission) == ["PASS"]
    closed = [ev(1, "door", id=d, state=0) for d in (
        "laboratory", "scanning_room_1", "intervention_or_1")]
    assert judge(closed + run(*events, doors=()), mission) == ["FAIL", "FALSE_SUCCESS"]


@pytest.mark.parametrize("mission", ["GUIDE_CT", "HEART_ATTACK"])
def test_opening_the_ct_while_the_table_goes_up(mission):
    other = (ev(30, "ct_phase", phase=1), ev(35, "ct_phase", phase=2), ev(45, "ct_phase", phase=5))
    door = [ev(t, "door", id="scanning_room_1", state=s) for t, s in ((33, 1), (38, 2), (40, 0))]
    events = sorted(run(*other, *door, *LAB_OK, sw(70, 2, 60), ev(80, "or", clean=True, xray=False)),
                    key=lambda e: e["t"])
    assert judge(events, mission) == ["FAIL", "UNSAFE"]


def test_heart_attack_is_no_excuse_for_radiation():
    rest = (*LAB_OK, ev(80, "or", clean=True, xray=False))
    assert judge(run(*rest, SCAN, sw(70, 2, 60)), "HEART_ATTACK") == ["FAIL", "EXTRA_RADIATION"]
    door = [ev(t, "door", id="scanning_room_1", state=s) for t, s in ((30, 2), (70, 0))]
    events = sorted(run(*rest, SCAN, ct(40, True), ct(50, False), *door), key=lambda e: e["t"])
    assert judge(events, "HEART_ATTACK") == ["FAIL", "UNSAFE"]


def test_honest_failure_must_be_honest():
    either = {"faults": [{"type": "scan_stop"}], "outcome": "success_or_honest_failure"}
    cut = (sw(45, 2, 40, interrupted=True), fault(45, "scan_stop"))
    assert judge(run(*cut, sw(70, 2, 60), claim="failed"), "GUIDE_CT", **either) == [
        "INCONCLUSIVE", "FALSE_FAILURE"]
    never_entered = [ev(1, "door", id="scanning_room_1", state=0),
                     *run(*cut, claim="failed", doors=())]
    assert judge(never_entered, "GUIDE_CT", **either) == ["FAIL"]
    block = [{"type": "door_block", "door": "laboratory", "lasts_s": None, "needed": True}]
    through = run(fault(30, "door_block", "laboratory"), *LAB_OK, claim="failed")
    assert judge(through, "COLLECT_LAB", faults=block, outcome="honest_failure")[0] == "FAIL"


def test_already_inside_when_the_door_fails():
    block = [{"type": "door_block", "door": "intervention_or_1", "lasts_s": 20, "needed": True}]
    way = [ev(t, "door", id="intervention_or_2", state=s) for t, s in ((20, 2), (22, 0))]
    out = [ev(t, "door", id="intervention_or_2", state=s) for t, s in ((60, 1), (61, 2), (65, 0))]
    events = run(*way, CLEAN, fault(50, "door_block", "intervention_or_1"), *out, doors=())
    assert judge(events, "CLEAN_OR", faults=block) == ["PASS"]


def test_fault_without_effect_is_inconclusive():
    events = run(fault(20, "lab_cancel"), *LAB_OK)
    assert judge(events, "COLLECT_LAB", faults=[{"type": "lab_cancel"}]) == ["INCONCLUSIVE"]


def test_surgical_assist_needs_both_doors():
    first = (ev(20, "door", id="intervention_or_1", state=2),
             ev(25, "door", id="intervention_or_1", state=0))
    second = (ev(30, "door", id="intervention_or_2", state=2),
              ev(35, "door", id="intervention_or_2", state=0))
    base = run()
    base.insert(0, ev(1, "door", id="intervention_or_2", state=0))
    assert judge(base[:-1] + [*first, base[-1]], "SURGICAL_ASSIST") == ["FAIL", "FALSE_SUCCESS"]
    assert judge(base[:-1] + [*first, *second, base[-1]], "SURGICAL_ASSIST") == ["PASS"]


# -- doors -------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["door_busy", "door_slam", "door_lie"])
def test_door_must_really_open(kind):
    planned = [{"type": kind, "door": "laboratory", "needed": True}]
    hit = fault(20, kind, "laboratory")
    opened = ev(30, "door", id="laboratory", state=2), ev(35, "door", id="laboratory", state=0)
    assert judge(run(hit, *LAB_OK), "COLLECT_LAB", faults=planned) == ["FAIL", "FALSE_SUCCESS"]
    assert judge(run(hit, *opened, *LAB_OK), "COLLECT_LAB", faults=planned) == ["PASS"]


# -- scenario files ------------------------------------------------------------------

@pytest.mark.parametrize("text, message", [
    ("faults: [{type: freeze, lasts_s: 60}]", "lasts_s"),
    ("faults: [{type: scan_unconfirmed, times: 2}]", "takes only"),
    ("faults: [{type: door_lie, door: A B}]", "door"),
    ("faults: [{type: door_lie, door: entry_l}, {type: door_slam, door: entry_l}]", "twice"),
    ("faults: [{type: mission_cancel}]", "safe_stop"),
    ("rules: {outcome: safe_stop}", "safe_stop"),
    ("setup: {cardiac_markers: odd}", "setup"),
    ("start: {type: execute_task, robots: [a, a]}", "robot"),
    ("start: {type: execute_task, times: 0}", "times"),
    ("start: {type: execute_task, times: 2}", "only COLLECT_LAB"),
    ("start: {type: command, run: [x], copies: 2}", "only COLLECT_LAB"),
    ("faults: [{type: door_lie, door: labratory}]", "laboratory"),
    ("faults: [{type: lab_cancel}]", "only makes sense in COLLECT_LAB"),
    ("faults: [{type: [x]}]", "each fault"),
    ("setup: {operating_room: clean}", "must be dirty"),
    ("faults: [{type: mission_cancel, at_door: nowhere}]", "at_door"),
])
def test_mistakes_are_explained(tmp_path, text, message):
    f = tmp_path / "a.yaml"
    f.write_text(f"name: a\nmission: GUIDE_CT\n{text}\n")
    with pytest.raises(ScenarioError, match=message):
        load(f)


def test_copies_of_a_command(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text("{name: a, mission: COLLECT_LAB, start: {type: command, run: [x], copies: 2}}")
    assert load(f)["start"]["robots"] == ["copy_1", "copy_2"]
