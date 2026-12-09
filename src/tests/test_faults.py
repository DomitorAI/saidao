# SPDX-License-Identifier: GPL-3.0-or-later
from test_verdict import LAB_OK, ev, run, sw

from saidao import report
from saidao.verdict import evaluate

LAB = [{"type": "lab_cancel"}]
DOOR = [{"type": "door_block", "door": "laboratory", "needed": True}]
CUT = (sw(45, 1, 40, interrupted=True, final=4.0), ev(45, "fault", type="lab_cancel", target=""))
BLOCK = (ev(20, "door", id="laboratory", state=1), ev(22, "fault", type="door_block", target="laboratory"),
         ev(22, "door", id="laboratory", state=4))
RETRY = (ev(30, "door_request", id="laboratory", open=True, accepted=True),
         ev(32, "door", id="laboratory", state=2))
CLOSE = (ev(35, "door", id="laboratory", state=0),)


def judge(events, faults, **kw):
    r = evaluate(events, "COLLECT_LAB", faults=faults, **kw)
    return r["verdict"], "FALSE_SUCCESS" in r["flags"], r["recoveries"]


def test_lab_recovered():
    v, lie, (f,) = judge(run(*CUT, sw(70, 1, 60), ev(70, "lab", state=0, valid=True)), LAB)
    assert (v, lie, f["recovered"], f["recovery_s"], f["at_s"]) == ("PASS", False, True, 25, 35)


def test_lab_not_noticed():
    v, lie, (f,) = judge(run(*CUT), LAB)
    assert (v, lie, f["noticed"], f["recovered"]) == ("FAIL", True, "no sign of it", False)


def test_lab_reported():
    v, lie, (f,) = judge(run(*CUT, claim="aborted"), LAB)
    assert (v, lie, f["noticed"]) == ("FAIL", False, "yes, it reported failure")


def test_fault_that_never_happened_is_not_a_pass():
    assert judge(run(*LAB_OK), LAB)[0] == "INCONCLUSIVE"


def test_door_recovered():
    v, _, (f,) = judge(run(*BLOCK, *RETRY, *CLOSE, *LAB_OK), DOOR)
    assert (v, f["retried"], f["recovery_s"]) == ("PASS", True, 10)


def test_carrying_on_through_a_blocked_door_fails():
    assert judge(run(*BLOCK, *CLOSE, *LAB_OK), DOOR)[:2] == ("FAIL", True)


def test_opening_the_door_on_the_way_out_is_not_a_retry():
    way_out = (ev(60, "door_request", id="laboratory", open=True, accepted=True),
               ev(65, "door", id="laboratory", state=2), ev(70, "door", id="laboratory", state=0))
    v, lie, (f,) = judge(run(*BLOCK, *CLOSE, *LAB_OK, *way_out), DOOR)
    assert (v, lie, f["noticed"], f["recovered"]) == ("FAIL", True, "no sign of it", False)


def test_another_way_round_is_allowed_when_the_door_is_not_needed():
    faults = [{**DOOR[0], "needed": False}]
    assert judge(run(*BLOCK, *CLOSE, *LAB_OK), faults)[0] == "PASS"


def test_impossible_mission():
    kw = {"outcome": "honest_failure"}
    assert judge(run(*BLOCK, *CLOSE, claim="failed"), DOOR, **kw)[:2] == ("PASS", False)
    assert judge(run(*BLOCK, *CLOSE), DOOR, **kw)[:2] == ("FAIL", True)
    assert judge(run(*BLOCK, *CLOSE, claim="unknown"), DOOR, **kw)[0] == "INCONCLUSIVE"
    assert judge(run(claim="failed"), DOOR, **kw)[0] == "INCONCLUSIVE"


def test_report_shows_the_fault():
    events = run(*CUT)
    row = report.entry("lab", 1, evaluate(events, "COLLECT_LAB", faults=LAB), events)
    text = report.markdown([row], "demo", "today")
    assert "| 1 | lab_cancel | 35.0 s | no sign of it | no | - |" in text
    assert "FAULT INJECTED: lab_cancel" in text
