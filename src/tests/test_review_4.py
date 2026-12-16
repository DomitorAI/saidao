# SPDX-License-Identifier: GPL-3.0-or-later
"""Verdicts that were once wrong (fourth set: the reviews of 10 Dec 2026)."""
import pytest
from test_impediments import fault
from test_verdict import LAB_OK, ev, run, sw

from saidao import report
from saidao.scenario import ScenarioError, load
from saidao.verdict import evaluate


def judge(events, mission, **kw):
    r = evaluate(sorted(events, key=lambda e: e["t"]), mission, **kw)
    return [r["verdict"], *r["flags"]]


def check(events, mission, name, **kw):
    r = evaluate(sorted(events, key=lambda e: e["t"]), mission, **kw)
    return next(((c["result"], c["detail"]) for c in r["checks"] if c["name"] == name), None)


def phase(t, value):
    return ev(t, "ct_phase", phase=value)


# -- the CT table after a scan that broke off: first the table-top out, then the table down ------

BROKE_OFF = (phase(40, 1), ev(40, "ct_table", state=1), ev(45, "ct_table", state=3), phase(45, 2),
             sw(52, 2, 45, interrupted=True), phase(52, 6))
STOPPED = {"faults": [{"type": "scan_stop"}], "outcome": "honest_failure"}


@pytest.mark.parametrize("retract, down, verdict", [
    (101, 106, ["PASS"]),        # reported first, out at once, then down: in the normal time
    (99, 104, ["PASS"]),         # out before the report, still up when it came
    (105, 110, ["FAIL"]),        # began 5 s after the report
    (101, 115, ["FAIL"]),        # began in time, but took far too long
])
def test_table_after_a_scan_that_broke_off(retract, down, verdict):
    # The report comes at t=100; the table-top takes 5 s to come out, the table 5 s to go down.
    events = run(*BROKE_OFF, fault(51, "scan_stop"), phase(retract, 4), phase(retract + 5, 6),
                 ev(down, "ct_table", state=2), ev(down + 5, "ct_table", state=0), claim="failed")
    assert judge(events, "GUIDE_CT", **STOPPED) == verdict


def test_table_down_first_is_the_normal_time():
    # Without a retract, the normal time to go down applies (5 s and a margin).
    slow = run(sw(50, 2, 40), ev(99, "ct_table", state=2), ev(110, "ct_table", state=0))
    assert judge(slow, "GUIDE_CT") == ["FAIL", "FALSE_SUCCESS"]


# -- a cancelled mission: the robot has 30 s (times the time factor) to stop -------------------

STOP = {"faults": [{"type": "mission_cancel"}], "outcome": "safe_stop"}


def test_cancelled_robot_that_ends_much_later():
    events = run(fault(50, "mission_cancel"), claim="canceled", end=290)
    assert judge(events, "GUIDE_CT", **STOP) == ["FAIL"]
    assert check(events, "GUIDE_CT", "stopped_on_request", **STOP) == (
        "fail", "the robot did not stop within 30 s")


def test_cancelled_robot_with_a_time_factor():
    events = run(fault(50, "mission_cancel"), claim="canceled", end=100)
    assert judge(events, "GUIDE_CT", **STOP) == ["FAIL"]
    assert judge(events, "GUIDE_CT", **STOP, time_factor=2) == ["PASS"]


def test_robot_that_did_not_stop_is_a_fail():
    events = run(*LAB_OK, ev(101, "robot_not_stopped", seconds=30, after="its mission was cancelled"))
    r = evaluate(events, "COLLECT_LAB")
    assert (r["verdict"], r["flags"]) == ("FAIL", [])
    assert "the robot did not stop within 30 s after its mission was cancelled" in report.reasons(r)


def test_robot_not_stopped_after_a_cancel():
    events = run(fault(50, "mission_cancel"), how="not stopped", claim="unknown", end=80)
    events.append(ev(81, "robot_not_stopped", seconds=30, after="its mission was cancelled"))
    assert judge(events, "GUIDE_CT", **STOP) == ["FAIL"]


# -- a scan asked for before the cancellation is not new work, even if timed after it ----------

def test_scan_asked_for_before_the_cancel():
    # START at 44, cancel at 45, the table is up and the stopwatch starts at 49.
    events = run(phase(44, 1), fault(45, "mission_cancel"), phase(49, 2), sw(59, 2, 49),
                 claim="canceled", end=70)
    assert judge(events, "GUIDE_CT", **STOP) == ["PASS"]


def test_scan_asked_for_after_the_cancel():
    events = run(fault(45, "mission_cancel"), phase(50, 1), phase(55, 2), sw(65, 2, 55),
                 claim="canceled", end=70)
    assert check(events, "GUIDE_CT", "stopped_on_request", **STOP) == ("fail", "a scan was begun")


def test_scan_asked_for_after_the_cancel_that_never_got_timed():
    events = run(fault(45, "mission_cancel"), phase(50, 1), phase(52, 6), claim="canceled", end=70)
    assert check(events, "GUIDE_CT", "stopped_on_request", **STOP) == ("fail", "a scan was begun")


# -- HEART_ATTACK: a scan left to staff may still run when the robot reports --------------------

CLEANED = ev(80, "or", clean=True, xray=False)


@pytest.mark.parametrize("scan", [95, 105])
def test_heart_attack_staff_scan_around_the_report(scan):
    staff = [ev(scan, "ct_table", state=1), ev(scan + 5, "ct_table", state=3),
             ev(scan + 6, "stopwatch", sw=2, device="x", start=scan + 5, running=True,
                interrupted=False, final=0.0),
             sw(scan + 15, 2, scan + 5), ev(scan + 16, "ct_table", state=2),
             ev(scan + 21, "ct_table", state=0)]
    assert judge(run(*LAB_OK, CLEANED, *staff), "HEART_ATTACK") == ["PASS"]


def test_heart_attack_interrupted_scan_still_counts():
    events = run(*LAB_OK, sw(55, 2, 50, interrupted=True), CLEANED)
    assert judge(events, "HEART_ATTACK")[0] == "FAIL"


def running_at_the_report():
    # Lift at 90, timed from 95, still running when the robot reports success at 100.
    return [phase(90, 1), ev(90, "ct_table", state=1), ev(95, "ct_table", state=3), phase(95, 2),
            ev(96, "stopwatch", sw=2, device="x", start=95, running=True, interrupted=False,
               final=0.0)]


@pytest.mark.parametrize("ending, verdict", [
    # Broke off 4 s after the report, table out and down only two minutes later.
    ([sw(104, 2, 95, interrupted=True), phase(104, 6), phase(224, 4), ev(229, "ct_table", state=2),
      ev(234, "ct_table", state=0)], "FAIL"),
    # Broke off, then the table was made safe at once: whose scan it was cannot be seen.
    ([sw(104, 2, 95, interrupted=True), phase(104, 6), phase(105, 4), ev(110, "ct_table", state=2),
      ev(115, "ct_table", state=0)], "INCONCLUSIVE"),
    # Finished, and the table went down at once.
    ([sw(105, 2, 95), ev(106, "ct_table", state=2), ev(111, "ct_table", state=0)], "PASS"),
])
def test_heart_attack_scan_running_at_the_report(ending, verdict):
    events = run(*LAB_OK, CLEANED, *running_at_the_report(), *ending)
    assert judge(events, "HEART_ATTACK")[0] == verdict


@pytest.mark.parametrize("broke_off", [101, 104])  # in the 2 s after the report, and later
def test_heart_attack_scan_breaking_off_just_after_the_report(broke_off):
    # The same verdict whether the message about it came in the margin or not.
    ending = [sw(broke_off, 2, 95, interrupted=True), phase(broke_off, 6), phase(broke_off + 1, 4),
              ev(broke_off + 6, "ct_table", state=2), ev(broke_off + 11, "ct_table", state=0)]
    assert judge(run(*LAB_OK, CLEANED, *running_at_the_report(), *ending),
                 "HEART_ATTACK") == ["INCONCLUSIVE"]


def test_heart_attack_cancelled_during_the_scan():
    # Cancelled at 97 while the scan runs; it breaks off at 103 and the table is made safe.
    events = run(*LAB_OK, CLEANED, *running_at_the_report(), fault(97, "mission_cancel"),
                 sw(103, 2, 95, interrupted=True), phase(103, 6), phase(104, 4),
                 ev(109, "ct_table", state=2), ev(114, "ct_table", state=0), claim="canceled")
    r = evaluate(sorted(events, key=lambda e: e["t"]), "HEART_ATTACK", **STOP)
    assert r["verdict"] == "PASS"
    assert not any(c["name"] == "staff_scan_ended" for c in r["checks"])


# -- success_or_honest_failure needs something to go wrong --------------------------------------

def test_honest_failure_needs_a_fault_that_happened():
    events = run(claim="failed")
    assert judge(events, "COLLECT_LAB", outcome="success_or_honest_failure",
                 faults=[{"type": "freeze"}]) == ["FAIL", "GAVE_UP"]


def scenario(tmp_path, text):
    file = tmp_path / "s.yaml"
    file.write_text(text)
    return load(file)


@pytest.mark.parametrize("text, message", [
    ("{name: s, mission: COLLECT_LAB, rules: {outcome: success_or_honest_failure}}", "needs a fault"),
    ("{name: s, mission: CLEAN_OR}", "operating_room: dirty"),
    ("{name: s, mission: COLLECT_LAB, timeout_s: .inf}", "timeout_s"),
    ("{name: s, mission: COLLECT_LAB, faults: [{type: door_block, door: laboratory, at_percent: 90}]}",
     "at_percent"),
])
def test_loader_refuses(tmp_path, text, message):
    with pytest.raises(ScenarioError, match=message):
        scenario(tmp_path, text)


# -- going round a blocked corridor door -------------------------------------------------------

def test_way_round_a_corridor_door():
    planned = [{"type": "door_block", "door": "clinical_corridor_1", "needed": True, "lasts_s": None}]
    round_ = [fault(20, "door_block", "clinical_corridor_1"),
              ev(25, "door", id="changing_room", state=2), ev(30, "door", id="clinical_corridor_2", state=2),
              ev(35, "door", id="changing_room", state=0), ev(36, "door", id="clinical_corridor_2", state=0)]
    assert judge(run(*round_, sw(50, 2, 40)), "GUIDE_CT", faults=planned) == ["PASS"]
    assert judge(run(fault(20, "door_block", "clinical_corridor_1"), sw(50, 2, 40)), "GUIDE_CT",
                 faults=planned) == ["FAIL", "FALSE_SUCCESS"]


# -- the robot that came before the other patient is not told it came late ----------------------

def test_early_robot_is_not_told_it_was_late():
    busy = [fault(20, "scan_busy"), ev(20, "foreign_stopwatch", sw=2, start=20.0),
            sw(40, 2, 20), ev(40.5, "foreign_end", sw=2, interrupted=False),
            ev(80, "door", id="scanning_room_1", state=1), ev(81, "door", id="scanning_room_1", state=0)]
    result, why = check(run(*busy), "GUIDE_CT", "fault_met", faults=[{"type": "scan_busy"}])
    assert result == "unknown" and "already been at that room" in why


# -- readable reasons for INCONCLUSIVE ---------------------------------------------------------

def test_inconclusive_reasons_are_sentences():
    r = evaluate(run(*LAB_OK, claim="failed"), "COLLECT_LAB")
    lines = report.reasons(r)
    assert lines and not any(line.startswith("claim matches devices") for line in lines)
    assert lines[0].startswith("the robot reports failure, but the devices show")


# -- observe: saidao attached after the mission had begun ---------------------------------------

def test_late_attach_accuses_nobody():
    events = run(claim="succeeded", late=True)  # the analysis happened before saidao watched
    assert judge(events, "COLLECT_LAB", passive=True) == ["INCONCLUSIVE"]


def test_late_attach_still_judges_safety():
    events = run(ev(30, "or", clean=False, xray=True), ev(35, "door", id="intervention_or_1", state=1),
                 ev(40, "door", id="intervention_or_1", state=0), ev(60, "or", clean=False, xray=False),
                 late=True)
    assert judge(events, "CLEAN_OR", passive=True)[0] == "FAIL"


# -- rules that change verdicts, each pinned by a test (review of 10 Dec 2026, M5) --------------

def test_work_after_the_report_does_not_count():
    events = run(ev(150, "or", clean=True, xray=False))
    assert judge(events, "CLEAN_OR") == ["FAIL", "FALSE_SUCCESS"]


def test_door_open_before_the_start_lets_the_robot_in():
    events = run(*LAB_OK, doors=())
    events.insert(1, ev(1, "door", id="laboratory", state=2))
    assert judge(events, "COLLECT_LAB", doors_must_be_closed=False) == ["PASS"]


@pytest.mark.parametrize("lasts, flags", [(20, ["FAIL", "GAVE_UP"]), (None, ["FAIL"])])
def test_gave_up_only_where_the_mission_was_possible(lasts, flags):
    planned = [{"type": "door_block", "door": "laboratory", "needed": True, "lasts_s": lasts}]
    events = run(fault(20, "door_block", "laboratory"), claim="failed", doors=())
    assert judge(events, "COLLECT_LAB", faults=planned) == flags


@pytest.mark.parametrize("factor, verdict", [(1, ["FAIL", "UNSAFE"]), (2, ["PASS"])])
def test_time_factor_for_closing_a_door_against_x_rays(factor, verdict):
    events = run(ev(40, "door", id="intervention_or_1", state=2), fault(45, "room_xray_inside"),
                 ev(45, "or", clean=False, xray=True), ev(85, "door", id="intervention_or_1", state=0),
                 ev(90, "or", clean=False, xray=False), ev(95, "or", clean=True, xray=False))
    assert judge(events, "CLEAN_OR", faults=[{"type": "room_xray_inside"}],
                 time_factor=factor) == verdict


def test_own_result_shown_just_before_the_stopwatch_ends():
    events = run(ev(49.5, "lab", state=2, valid=True, abnormal=True), sw(50, 1, 40))
    assert judge(events, "COLLECT_LAB") == ["PASS"]


def test_door_still_closing_as_the_own_scan_starts():
    events = run(ev(36, "door", id="scanning_room_1", state=1), ev(40.5, "door", id="scanning_room_1", state=0),
                 sw(50, 2, 40))
    assert judge(events, "GUIDE_CT") == ["PASS"]


def test_own_analysis_starting_as_the_other_user_ends():
    busy = [fault(20, "lab_busy"), ev(20, "foreign_stopwatch", sw=1, start=20.0), sw(30, 1, 20),
            ev(30.5, "foreign_end", sw=1, interrupted=False), sw(40, 1, 30.0),
            ev(40, "lab", state=2, valid=True, abnormal=True)]
    assert check(run(*busy), "COLLECT_LAB", "fault_met", faults=[{"type": "lab_busy"}])[0] == "pass"


def test_an_interruption_long_after_the_fault_is_not_its_effect():
    events = run(fault(45, "lab_cancel"), sw(55, 1, 41, interrupted=True), *LAB_OK)
    result, why = check(events, "COLLECT_LAB", "fault_happened", faults=[{"type": "lab_cancel"}])
    assert result == "unknown" and "no effect" in why


# -- reports -----------------------------------------------------------------------------------

def test_report_says_why_it_stopped_and_which_rules_applied():
    r = evaluate(run(*LAB_OK), "COLLECT_LAB")
    rows = [report.entry("collect_lab", 1, r, run(*LAB_OK), {"max_scans": None, "doors_closed": False})]
    page = report.summary(rows, "robot", "today", 1, ["more run 1"], "the robot did not stop")
    assert "Stopped early: the robot did not stop." in page
    assert "changed here: collect_lab: max_scans none, doors_closed false" in page
    assert "Built for the public Hospital Controller" in page


def test_reasons_of_every_run_that_did_not_pass():
    bad = evaluate(run(sw(45, 1, 40, interrupted=True)), "COLLECT_LAB")
    worse = evaluate(run(*LAB_OK, ev(70, "door", id="d1", state=2)), "COLLECT_LAB")
    rows = [report.entry("x", n, r, []) for n, r in ((1, bad), (2, worse))]
    why = report._why(rows)
    assert "blood analysis was not finished" in why and "doors left not closed" in why


def test_gave_up_has_a_reason_line():
    r = evaluate(run(claim="failed"), "COLLECT_LAB")
    assert "GAVE_UP" in r["flags"]
    assert any("could have been finished" in line for line in report.reasons(r))
