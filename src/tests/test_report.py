# SPDX-License-Identifier: GPL-3.0-or-later
import json
import pathlib
import xml.etree.ElementTree as ET

from test_verdict import LAB_OK, ev, run, sw

from saidao import report
from saidao.verdict import evaluate

GOOD = run(*LAB_OK)
BAD = run(sw(45, 1, 40, interrupted=True, final=4.0)) + [
    ev(101, "robot_result", success=True, message="a|b")]
ERROR = {"mission": "COLLECT_LAB", "verdict": "ERROR", "flags": [],
         "robot_claim": "unknown", "duration_s": None, "checks": [], "cannot_prove": "",
         "recoveries": [], "error": "broken"}


def entries():
    rows = [report.entry("lab", n, evaluate(e, "COLLECT_LAB"), e) for n, e in ((1, GOOD), (2, BAD))]
    return rows + [report.entry("lab", 3, ERROR, [])]


def test_device_seconds_merges_overlaps_and_clips():
    events = run(sw(30, 0, 20), sw(35, 0, 25), sw(105, 1, 95))
    assert report.device_seconds(events) == 20.0


def test_device_seconds_needs_a_whole_mission():
    assert report.device_seconds([]) is None


def test_timeline_starts_with_the_mission():
    lines = report.timeline(BAD)
    assert lines[0][0] > 0 and (35, "INTERRUPTED: x after 4.0 s") in lines
    assert lines[-1][1].endswith("robot claims: succeeded")


def test_files(tmp_path):
    report.write(entries(), tmp_path, "demo", "today")
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "3 runs: **1 PASS**, **1 FAIL**, **1 ERROR**." in text
    page = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "PASS (1 of 3), FAIL + FALSE_SUCCESS (1 of 3), ERROR (1 of 3)" in page
    assert "the blood analysis was not finished (1 interrupted)" in page
    assert "a\\|b" in text and "could not run: broken" in text
    assert "Not proven by this test" in text
    assert len(json.loads((tmp_path / "results.json").read_text())["results"]) == 3
    suite = ET.parse(tmp_path / "junit.xml").getroot()
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors")) == ("3", "1", "1")


def test_a_mistake_of_the_bench_says_where_to_report_it():
    text = (pathlib.Path(__file__).parents[1] / "saidao/runner.py").read_text(encoding="utf-8")
    assert 'ISSUES = "https://github.com/DomitorAI/saidao/issues"' in text


def test_reports_say_where_the_tool_comes_from():
    text = report.summary(entries(), "demo", "today")
    assert "Tool: [saidao](https://github.com/DomitorAI/saidao)" in text


def test_attention_first_and_nothing_hidden():
    rows = [report.entry(name, 1, evaluate(e, "COLLECT_LAB"), e) for name, e in (
        ("good", GOOD), ("bad", BAD), ("unsure", run(*LAB_OK, late=True)))]
    page = report.summary(rows, "robot", "today", 2, ["more run 1"])
    assert page.index("| bad |") < page.index("| unsure |") < page.index("| good | PASS |")
    assert "1 not run" in page and "more run 1" in page and "Time factor: 2" in page
    assert "saidao started watching after the mission had begun" in page


def test_what_pass_means_and_recoveries():
    from test_faults import BLOCK, CLOSE, DOOR
    events = run(*BLOCK, *CLOSE, claim="failed")
    verdict = evaluate(events, "COLLECT_LAB", faults=DOOR, outcome="honest_failure")
    text = report.markdown([report.entry("x", 1, verdict, events)], "robot", "today")
    assert "This mission cannot succeed" in text and "yes, it reported failure" in text


def test_inconclusive_is_an_error_for_junit():
    events = run(*LAB_OK, late=True)
    row = report.entry("x", 1, evaluate(events, "COLLECT_LAB"), events)
    assert ET.fromstring(report.junit([row]).encode()).get("errors") == "1"
