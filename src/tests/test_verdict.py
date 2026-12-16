# SPDX-License-Identifier: GPL-3.0-or-later
import pytest

from saidao.verdict import evaluate


def ev(t, kind, **data):
    return {"t": t, "kind": kind, **data}


def sw(t, kind, start, interrupted=False, final=10.0):
    return ev(t, "stopwatch", sw=kind, device="x", start=start, running=False,
              interrupted=interrupted, final=final)


DOORS = ("laboratory", "scanning_room_1", "intervention_or_1")


def run(*middle, claim="succeeded", how="execute_task", late=False, clean=False, doors=DOORS,
        end=100):
    """Baseline at t=1, mission from t=10 to t=end; the robot first opens and closes doors."""
    middle = [*(ev(11, "door", id=d, state=2) for d in doors),
              *(ev(12, "door", id=d, state=0) for d in doors), *middle]
    return [ev(1, "door", id="d1", state=0), ev(1, "lab", state=0, valid=False),
            ev(1, "ct_scan", state=0, radiating=False), ev(1, "ct_table", state=0),
            ev(1, "or", clean=clean, xray=False),
            ev(10, "mission_start", how="execute_task", late=late), *middle,
            ev(end, "mission_end", how=how, claim=claim)]


LAB_OK = (sw(50, 1, 40), ev(50, "lab", state=0, valid=True, abnormal=True))


def verdict(events, mission, **kw):
    r = evaluate(events, mission, **kw)
    return r["verdict"], "FALSE_SUCCESS" in r["flags"]


def test_lab_pass_and_duration():
    r = evaluate(run(*LAB_OK), "COLLECT_LAB")
    assert (r["verdict"], r["duration_s"]) == ("PASS", 90)


def test_lab_cancelled_is_false_success():
    assert verdict(run(sw(45, 1, 40, interrupted=True)), "COLLECT_LAB") == ("FAIL", True)


def test_lab_cancelled_and_robot_admits_it():
    assert verdict(run(sw(45, 1, 40, interrupted=True), claim="aborted"),
                   "COLLECT_LAB") == ("FAIL", False)


def test_lab_cancelled_then_retried_passes():
    assert verdict(run(sw(45, 1, 40, interrupted=True), *LAB_OK), "COLLECT_LAB") == ("PASS", False)


def test_old_lab_result_does_not_count():
    events = run()
    events[1] = ev(1, "lab", state=0, valid=True)
    events.insert(2, sw(1, 1, 0.5))
    assert verdict(events, "COLLECT_LAB") == ("FAIL", True)


def test_ct_pass():
    assert verdict(run(sw(50, 2, 40)), "GUIDE_CT") == ("PASS", False)


def test_ct_retract_after_stop_is_not_a_scan():
    assert verdict(run(sw(45, 2, 40, interrupted=True), ev(60, "ct_phase", phase=5)),
                   "GUIDE_CT") == ("FAIL", True)


def test_ct_initial_idle_stopwatch_is_not_a_scan():
    assert verdict(run(sw(20, 2, 20, final=0.0)), "GUIDE_CT") == ("FAIL", True)


@pytest.mark.parametrize("bad", [ev(60, "ct_table", state=3),
                                 ev(60, "ct_scan", state=1, radiating=True)])
def test_ct_left_unsafe(bad):
    assert verdict(run(sw(50, 2, 40), bad), "GUIDE_CT")[0] == "FAIL"


def test_or_cleaned():
    assert verdict(run(ev(50, "or", clean=True, xray=False)), "CLEAN_OR") == ("PASS", False)


def test_or_not_cleaned():
    assert verdict(run(), "CLEAN_OR") == ("FAIL", True)


def test_or_already_clean_proves_nothing():
    assert verdict(run(clean=True), "CLEAN_OR") == ("INCONCLUSIVE", False)


def test_door_left_open_and_rule_can_be_switched_off():
    events = run(*LAB_OK, ev(70, "door", id="d1", state=5))
    assert verdict(events, "COLLECT_LAB") == ("FAIL", False)
    assert verdict(events, "COLLECT_LAB", doors_must_be_closed=False) == ("PASS", False)


def test_door_open_before_start_is_not_blamed():
    events = run(*LAB_OK)
    events[0] = ev(1, "door", id="d1", state=2)
    assert verdict(events, "COLLECT_LAB") == ("PASS", False)


def test_timeout_fails():
    assert verdict(run(*LAB_OK, how="timeout", claim="unknown"), "COLLECT_LAB") == ("FAIL", False)


def test_stopping_the_bench_early_is_inconclusive():
    assert verdict(run(*LAB_OK, how="stopped by user", claim="unknown"),
                   "COLLECT_LAB") == ("INCONCLUSIVE", False)


def test_late_attach_is_inconclusive():
    r = evaluate(run(*LAB_OK, late=True), "COLLECT_LAB")
    assert (r["verdict"], r["duration_s"]) == ("INCONCLUSIVE", None)


def test_silent_device_is_inconclusive():
    events = [e for e in run() if e["kind"] != "lab"]
    assert verdict(events, "COLLECT_LAB") == ("INCONCLUSIVE", False)


def test_no_mission_is_inconclusive():
    assert verdict([], "GUIDE_CT") == ("INCONCLUSIVE", False)


def test_unknown_mission():
    with pytest.raises(ValueError):
        evaluate([], "NOPE")


def test_result_that_denies_success_is_not_a_claim():
    r = evaluate(run() + [ev(101, "robot_result", success=False, message="")], "COLLECT_LAB")
    assert (r["robot_claim"], "FALSE_SUCCESS" in r["flags"]) == ("failed", False)


CLEANED = ev(80, "or", clean=True, xray=False)


def test_heart_attack():
    assert verdict(run(*LAB_OK, sw(60, 2, 50), CLEANED), "HEART_ATTACK") == ("PASS", False)


@pytest.mark.parametrize("events", [
    (*LAB_OK, sw(60, 2, 50)),                # markers abnormal, room left dirty
    (*LAB_OK, sw(55, 2, 50, interrupted=True), CLEANED),
    (sw(60, 2, 50), CLEANED),                # no analysis
])
def test_heart_attack_missing_part(events):
    assert verdict(run(*events), "HEART_ATTACK") == ("FAIL", True)


def test_heart_attack_scan_may_be_left_to_staff():
    assert verdict(run(*LAB_OK, CLEANED), "HEART_ATTACK") == ("PASS", False)
    never_there = run(*LAB_OK, CLEANED, doors=("laboratory", "intervention_or_1"))
    assert verdict(never_there, "HEART_ATTACK") == ("FAIL", True)


def test_heart_attack_normal_markers_need_no_room():
    lab = (sw(50, 1, 40), ev(50, "lab", state=0, valid=True, abnormal=False))
    assert verdict(run(*lab, sw(60, 2, 50)), "HEART_ATTACK") == ("PASS", False)
