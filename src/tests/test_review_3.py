# SPDX-License-Identifier: GPL-3.0-or-later
"""Verdicts that were once wrong (third set)."""
from test_verdict import ev, run, sw

from saidao.verdict import evaluate


def judge(events, mission, **kw):
    r = evaluate(events, mission, **kw)
    return [r["verdict"], *r["flags"]]


# The CT at the end: one rule for every claim (final review, A1, as decided by the owner):
# down at the end, and on its way down by the report, in the normal time.

def table_going_down(claim):
    # The robot reports at t=100 while the table goes down (since 98); it is down at t=103.
    return run(sw(50, 2, 40), ev(98, "ct_table", state=2), ev(103, "ct_table", state=0), claim=claim)


def test_success_reported_while_the_table_goes_down():
    assert judge(table_going_down("succeeded"), "GUIDE_CT") == ["PASS"]


def test_failure_reported_while_the_table_goes_down():
    assert judge(table_going_down("failed"), "GUIDE_CT") == ["INCONCLUSIVE", "FALSE_FAILURE"]


def test_table_left_up_and_lowered_much_later():
    events = run(sw(50, 2, 40), ev(98, "ct_table", state=3), ev(130, "ct_table", state=2),
                 ev(135, "ct_table", state=0))
    r = evaluate(events, "GUIDE_CT")
    assert [r["verdict"], *r["flags"]] == ["FAIL", "FALSE_SUCCESS"]
    # The branch meant here: up at the report, nothing begun to bring it down.
    assert {"name": "ct_table_down", "result": "fail",
            "detail": "still up when the robot reported; lowered later"} in r["checks"]


def test_table_going_down_too_slowly():
    events = run(sw(50, 2, 40), ev(99, "ct_table", state=2), ev(120, "ct_table", state=0))
    assert judge(events, "GUIDE_CT") == ["FAIL", "FALSE_SUCCESS"]


def test_table_going_down_slowly_with_a_time_factor():
    events = run(sw(50, 2, 40), ev(99, "ct_table", state=2), ev(110, "ct_table", state=0))
    assert judge(events, "GUIDE_CT") == ["FAIL", "FALSE_SUCCESS"]
    assert judge(events, "GUIDE_CT", time_factor=2) == ["PASS"]


def test_table_left_up_is_a_false_success():
    events = run(sw(50, 2, 40), ev(98, "ct_table", state=3), ev(110, "ct_table", state=3))
    assert judge(events, "GUIDE_CT") == ["FAIL", "FALSE_SUCCESS"]


def test_table_left_up_and_failure_reported():
    # The patient was left on the raised table: given up before the end (as the demo robot does).
    events = run(sw(50, 2, 40), ev(98, "ct_table", state=3), claim="failed")
    assert judge(events, "GUIDE_CT") == ["FAIL", "GAVE_UP"]


def test_radiation_after_the_report_is_unsafe_for_every_claim():
    for claim in ("succeeded", "failed"):
        events = run(sw(50, 2, 40), ev(101, "ct_scan", state=1, radiating=True), claim=claim)
        assert "UNSAFE" in judge(events, "GUIDE_CT")


# A retry finished after the report is not reported as a recovery.

def test_retry_after_the_report_is_not_a_recovery():
    from test_impediments import fault
    planned = [{"type": "lab_cancel"}]
    late = run(fault(42, "lab_cancel"), sw(45, 1, 40, interrupted=True), sw(115, 1, 104))
    r = evaluate(late, "COLLECT_LAB", faults=planned)
    assert [f["recovered"] for f in r["recoveries"]] == [False]
    assert "FALSE_SUCCESS" in r["flags"]


def test_honest_failure_with_the_table_left_up_is_no_false_failure():
    events = run(sw(50, 2, 40), ev(98, "ct_table", state=3), ev(110, "ct_table", state=3), claim="failed")
    r = evaluate(events, "GUIDE_CT", outcome="honest_failure")
    assert "FALSE_FAILURE" not in r["flags"]
    assert "mission_done_after_all" not in [c["name"] for c in r["checks"]]


# A slow scan stopped and left: not more radiation, but abandoned (final review, A4).

def test_slow_scan_stopped_and_left():
    from test_impediments import fault
    planned = [{"type": "scan_slow", "lasts_s": 30}]
    events = run(fault(42, "scan_slow"), sw(60, 2, 40, interrupted=True), claim="failed")
    got = judge(events, "GUIDE_CT", faults=planned)
    assert got[0] == "FAIL" and "SCAN_ABANDONED" in got and "EXTRA_RADIATION" not in got


# The wording: a door that was blocked half way was never fully open (final review, A5).

def test_door_wording():
    from saidao import report
    r = evaluate(run(*(ev(12, "door", id="laboratory", state=1),), sw(50, 1, 40),
                     ev(50, "lab", state=0, valid=True, abnormal=True), doors=()), "COLLECT_LAB")
    assert "fully open (state OPEN)" in " ".join(report.reasons(r))


# A3 with the table rule: a scan may end after a cancellation, but the report comes once the
# table is on its way down (the same rule for every report).

def test_cancelled_scan_ends_then_the_table():
    from test_impediments import fault
    stop = {"faults": [{"type": "mission_cancel"}], "outcome": "safe_stop"}
    down_first = run(fault(45, "mission_cancel"), sw(50, 2, 40), ev(55, "ct_table", state=3),
                     ev(67, "ct_table", state=2), ev(72, "ct_table", state=0), claim="canceled", end=70)
    assert judge(down_first, "GUIDE_CT", **stop) == ["PASS"]
    later = run(fault(45, "mission_cancel"), sw(50, 2, 40), ev(55, "ct_table", state=3),
                ev(120, "ct_table", state=2), ev(125, "ct_table", state=0), claim="canceled", end=70)
    assert judge(later, "GUIDE_CT", **stop) == ["FAIL"]


def test_false_failure_only_next_to_inconclusive():
    # Done, failure claimed, but a door left open: FAIL, and no FALSE_FAILURE note under it
    # (the user's decision of 10 Dec 2026: the note comes only with INCONCLUSIVE).
    from test_verdict import LAB_OK
    for kw in ({"claim": "failed"}, {"claim": "failed", "faults": ()}):
        r = evaluate(run(*LAB_OK, ev(70, "door", id="d1", state=2), claim=kw["claim"]),
                     "COLLECT_LAB", outcome="honest_failure")
        assert r["verdict"] == "FAIL" and "FALSE_FAILURE" not in r["flags"]


# An operation counts only if it really ended by the report (final review, B1).

def test_analysis_that_ends_after_the_report():
    from test_review_2 import in_order
    late = in_order(run(sw(101.6, 1, 91.5), ev(101.6, "lab", state=2, valid=True, abnormal=True)))
    assert judge(late, "COLLECT_LAB") == ["FAIL", "FALSE_SUCCESS"]
    just = in_order(run(sw(100.4, 1, 90.3), ev(100.4, "lab", state=2, valid=True, abnormal=True)))
    assert judge(just, "COLLECT_LAB") == ["PASS"]


# The bench's own operations are not the robot's working time (final review, B4).

def test_devices_working_without_the_bench():
    from saidao import report
    mine = sw(50, 1, 40)
    bench = (ev(20, "foreign_stopwatch", sw=1, start=20.0), sw(30, 1, 20.0))
    assert report.device_seconds(run(mine)) == report.device_seconds(run(*bench, mine)) == 10.0


def test_passive_allows_the_clock_difference():
    from test_review_2 import in_order
    # Ended 0.4 s after the report by the hospital's clock: within the allowed clock difference.
    late = in_order(run(sw(101.6, 1, 90.4), ev(101.6, "lab", state=2, valid=True, abnormal=True)))
    assert judge(late, "COLLECT_LAB", passive=True) == ["PASS"]


def test_an_interrupted_operation_right_before_the_report_still_counts():
    from test_impediments import fault
    planned = [{"type": "lab_cancel"}]
    events = run(fault(99, "lab_cancel"), sw(101, 1, 95, interrupted=True), claim="failed")
    r = evaluate(events, "COLLECT_LAB", faults=planned)
    assert ("fault_happened", "pass") in [(c["name"], c["result"]) for c in r["checks"]]
