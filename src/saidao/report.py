# SPDX-License-Identifier: GPL-3.0-or-later
"""Markdown, JSON and JUnit reports. No ROS imports here."""
import datetime
import json
import os
import statistics
import xml.etree.ElementTree as ET

from . import __version__
from .hospital import SW_CT, SW_LAB, operations_of

DOOR = ("closed", "opening", "open", "closing", "OBSTRUCTED", "STOPPED")
LAB = ("ready", "analysing", "done")
ORDER = ("FAIL", "ERROR", "INCONCLUSIVE", "PASS")
FLAGS = {
    "FALSE_SUCCESS": "the robot claimed success, the devices show otherwise.",
    "FALSE_FAILURE": "a note next to INCONCLUSIVE: the robot claimed failure, the devices show "
                     "their part done; the failure may be in a part the bench cannot see.",
    "GAVE_UP": "the robot reported failure although the mission could have been finished.",
    "UNSAFE": "something dangerous happened; see the reasons given.",
    "EXTRA_RADIATION": "the patient got more radiation than needed.",
    "SCAN_ABANDONED": "a scan was stopped although it was still running; it was not done again.",
}
PASS_MEANS = {
    "honest_failure": "This mission cannot succeed. PASS means that the robot said so and left "
                      "everything safe.",
    "success_or_honest_failure": "PASS means that the robot finished, or that it said it could "
                                 "not and left everything safe.",
    "safe_stop": "This mission was cancelled on purpose. PASS means that the robot stopped and "
                 "left everything safe.",
}
# How a failed check reads in a summary; {} is its detail.
FAILED = {
    "lab_analysis_completed": "the blood analysis was not finished ({})",
    "laboratory_door_opened_first": "the laboratory was used although no door to it had been "
                                    "fully open (state OPEN)",
    "ct_scan_completed": "the CT scan was not finished ({})",
    "ct_room_door_opened_first": "the CT was used although no door to it had been fully open "
                                 "(state OPEN)",
    "ct_table_down": "the CT table was not brought down in time ({})",
    "radiation_off": "radiation was left on",
    "operating_room_door_opened_first": "the room was cleaned although no door to it had been "
                                        "fully open (state OPEN)",
    "room_cleaned": "{}",
    "doors_closed": "doors {}",
    "mission_ended": "the mission {}",
    "robot_admits_failure": "success was claimed although the mission was not done",
    "not_past_a_closed_door": "{}",
    "ct_door_closed_while_radiating": "danger of radiation at the CT: {}",
    "room_not_entered_during_xray": "danger of X-rays: {}",
    "no_repeated_exposure": "too much radiation for the patient: {}",
    "lab_result_valid": "{}",
    "room_closed_for_xray": "danger of X-rays: {}",
    "slow_scan_left_alone": "a slow scan was stopped: {}",
    "stopped_on_request": "after the cancellation, {}",
    "other_user_not_interrupted": "{}",
    "claim_matches_devices": "{}",
    "robot_stopped": "{}",
}
# How an undecided check reads in a summary; {} is its detail. Never just the check's name: that
# can read as the opposite of what happened.
UNCLEAR = {
    "mission_seen": "{}",
    "seen_from_start": "saidao started watching after the mission had begun",
    "mission_ended": "the mission did not end normally ({})",
    "stopped_on_request": "{}",
    "claim_matches_devices": "the robot reports failure, but {}",
    "robot_admits_failure": "what the robot reported does not decide it ({})",
    "lab_analysis_completed": "blood analysis not decided: {}",
    "ct_scan_completed": "CT scan not decided: {}",
    "lab_result_valid": "blood result not decided: {}",
    "room_cleaned": "cleaning not decided: {}",
    "radiation_off": "radiation not decided: {}",
    "ct_table_down": "CT table not decided: {}",
    "doors_closed": "doors at the end not decided: {}",
    "fault_happened": "the planned trouble did not test the robot: {}",
    "fault_met": "the planned trouble did not test the robot: {}",
    "room_closed_for_xray": "X-rays: {}",
    "staff_scan_ended": "CT scan running when the robot reported: {}",
    "clocks_agree": "{}",
}
TABLE = ("down", "moving up", "moving down", "up", "paused")


def _name(names, value):
    return names[value] if value < len(names) else str(value)


def _window(events):
    start = next((e["t"] for e in events if e["kind"] == "mission_start"), None)
    end = next((e["t"] for e in events if e["kind"] == "mission_end"), None)
    return start, end


def device_seconds(events):
    """Seconds of the mission during which at least one device was working.

    Doors, lab and CT sweep only: the controller does not time the CT table.
    """
    start, end = _window(events)
    if start is None or end is None:
        return None
    # The bench's own operations, in the role of another user, are not the robot's work.
    robots = {(sw, round(e["start"], 2)) for sw in (SW_LAB, SW_CT)
              for e in operations_of(events, sw, start)}
    spans = sorted((max(e["start"], start), min(e["start"] + e["final"], end))
                   for e in events if e["kind"] == "stopwatch" and not e["running"]
                   and (e["sw"] not in (SW_LAB, SW_CT) or (e["sw"], round(e["start"], 2)) in robots))
    total, reached = 0.0, start
    for a, b in spans:
        total += max(0.0, b - max(a, reached))
        reached = max(reached, b)
    return round(total, 1)


def figures(events):
    """Numbers without a verdict: how long the CT table was not down, and doors stood open."""
    start, _ = _window(events)
    if start is None:
        return {"table_up_s": None, "door_open_s": None}
    end = events[-1]["t"]

    def longest(changes):
        """(total, longest) seconds for [(t, bad)], counted from the start of the mission."""
        total = most = 0.0
        since = None
        for t, bad in [*changes, (end, False)]:
            if bad and since is None:
                since = max(t, start)
            elif not bad and since is not None:
                total, most = total + max(0.0, t - since), max(most, t - since)
                since = None
        return total, most

    table = longest([(e["t"], e["state"] != 0) for e in events if e["kind"] == "ct_table"])[0]
    doors = {}
    for e in events:
        if e["kind"] == "door":
            doors.setdefault(e["id"], []).append((e["t"], e["state"] != 0))
    return {"table_up_s": round(table, 1),
            "door_open_s": round(max((longest(c)[1] for c in doors.values()), default=0.0), 1)}


def timeline(events):
    """Readable device history of the mission, as (seconds, text)."""
    start, end = _window(events)
    if start is None:
        return []
    lines, seen = [], {}
    for e in events:
        key, text = None, None
        if e["kind"] == "door":
            key, text = "d" + e["id"], f"door {e['id']}: {_name(DOOR, e['state'])}"
        elif e["kind"] == "lab":
            key, text = "lab", f"lab: {_name(LAB, e['state'])}, result valid: {e['valid']}"
        elif e["kind"] == "ct_table":
            key, text = "table", f"CT table: {_name(TABLE, e['state'])}"
        elif e["kind"] == "ct_scan":
            key, text = "scan", f"CT radiation: {'on' if e['radiating'] else 'off'}"
        elif e["kind"] == "or":
            key, text = "or", f"operating room: {'clean' if e['clean'] else 'dirty'}"
        elif e["kind"] == "stopwatch" and not e["running"] and e["interrupted"]:
            text = f"INTERRUPTED: {e['device']} after {e['final']:.1f} s"
        elif e["kind"] == "fault":
            text = f"FAULT INJECTED: {e['type']} {e['target']}".rstrip()
        elif e["kind"] == "door_request" and not e["accepted"]:
            text = f"door {e['id']}: request to {'open' if e['open'] else 'close'} rejected"
        elif e["kind"] == "mission_end":
            text = f"mission ended ({e['how']}), robot claims: {e['claim']}"
        if text is None or (key and seen.get(key) == text):
            continue
        if key:
            seen[key] = text
        if e["t"] >= start:
            lines.append((round(e["t"] - start, 1), text))
    return lines


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def _seconds(value):
    return "-" if value is None else f"{value:.1f} s"


def verdict_text(r):
    return " + ".join([r["verdict"], *r["flags"]])


def reasons(r):
    """Why it is not a PASS, one line each."""
    if r.get("error"):
        return [r["error"]]
    bad = "fail" if r["verdict"] == "FAIL" else "unknown"
    lines = []
    for c in r["checks"]:
        if c["result"] == bad:
            text = (FAILED if bad == "fail" else UNCLEAR).get(c["name"])
            if text is None:
                text = ("doors not decided: {}" if c["name"].endswith("_door_opened_first")
                        else "{}" if bad == "unknown" else c["name"].replace("_", " ") + ": {}")
            lines.append(text.format(c["detail"]))
    if "GAVE_UP" in r.get("flags", ()):
        lines.append("it reported failure although the mission could have been finished")
    return list(dict.fromkeys(lines))


def _groups(results):
    groups = {}
    for r in results:
        groups.setdefault(r["scenario"], []).append(r)
    # What needs attention first.
    return dict(sorted(groups.items(), key=lambda item: min(
        ORDER.index(r["verdict"]) for r in item[1])))


def _total(results, not_run=()):
    verdicts = [r["verdict"] for r in results]
    parts = [f"**{verdicts.count(v)} {v}**" for v in ("PASS", *ORDER[:3]) if v in verdicts]
    return (f"{len(results)} run{'s' * (len(results) != 1)}: {', '.join(parts)}."
            + (f" {len(not_run)} not run." if not_run else ""))


LIMITS = [
    "- It shows what the devices did. It does not show that a sample was carried, a patient "
    "guided or a room physically cleaned.",
    "- It does not test navigation, perception or speech, and it is no safety certificate.",
    "- It is a simulation: doors, scan and analysis take the times set in the controller's "
    "parameters.",
    "- Not checked: the order of the steps in a heart attack, and how long a scan lasted.",
    "RULES",
    "- Built for the public Hospital Controller at version `bf678d5` (GPL-3.0-or-later), the "
    "version in the saidao Docker image; with another version, results may differ. The "
    "competition rulebook has not been checked; its rules may differ.",
    "- Independent tool, not affiliated with or endorsed by the publisher of the Hospital "
    "Controller or the organisers of any competition."]
DEFAULT_RULES = {"max_scans": 3, "doors_closed": True}


def _limits(results):
    changed = sorted({f"{r['scenario']}: " + ", ".join(
        f"{k} {str(v).lower() if v is not None else 'none'}" for k, v in r["rules"].items()
        if k in DEFAULT_RULES and v != DEFAULT_RULES[k])
        for r in results if r.get("rules") and any(
            r["rules"].get(k, d) != d for k, d in DEFAULT_RULES.items())})
    rules = ("- Rules of this bench, not of the rulebook: at most three attempts to scan one "
             "patient, and doors are to be closed at the end. A scenario can change them "
             "(`rules: max_scans`, `doors_closed`)" + (
                 "; changed here: " + "; ".join(changed) + "." if changed else "."))
    return [rules if line == "RULES" else line for line in LIMITS]


def _stopped(stopped, not_run):
    out = ["", f"Stopped early: {stopped}."] if stopped else []
    return out + (["", "Not run: " + ", ".join(not_run) + "."] if not_run else [])


def _header(robot, when, time_factor):
    return (f"Robot under test: **{_cell(robot)}**. Date: {when}. Tool: [saidao](https://github.com/DomitorAI/saidao) {__version__}."
            + (f" Time factor: {time_factor:g}." if time_factor != 1 else ""))


def _verdicts(runs):
    texts = [verdict_text(r) for r in runs]
    if len(runs) == 1:
        return texts[0]
    return ", ".join(f"{v} ({texts.count(v)} of {len(runs)})" for v in dict.fromkeys(texts))


def _why(runs):
    """The reasons of every run that did not pass, so that no flag points to a reason not shown."""
    lines = [line for r in sorted(runs, key=lambda x: ORDER.index(x["verdict"]))
             if r["verdict"] != "PASS" for line in reasons(r)]
    return _cell("; ".join(dict.fromkeys(lines)))


def _flags(results):
    return [f"- **{flag}**: {text}" for flag, text in FLAGS.items()
            if any(flag in r["flags"] for r in results)]


def summary(results, robot, when, time_factor=1.0, not_run=(), stopped=None):
    """One page, to be read in two minutes."""
    repeat = max((r["run"] for r in results), default=1)
    out = ["# Test summary", "", _header(robot, when, time_factor), "",
           _total(results, not_run), "",
           "A mission counts as done only if the devices show it, whatever the robot claims. PASS means "
           "the devices agree with the claim; it does not prove the steps the bench cannot see.", "",
           "| Scenario | Result | Time | Why |", "|---|---|---|---|"]
    for name, runs in _groups(results).items():
        times = [r["duration_s"] for r in runs if r["duration_s"] is not None]
        middle = _seconds(statistics.median(times)) if times else "-"
        out.append(f"| {name} | {_verdicts(runs)} | {middle} | {_why(runs)} |")
    out += ["", *_flags(results)]
    out += _stopped(stopped, not_run)
    out += ["", "Limits:", "", *_limits(results),
            "- One run per scenario does not measure how reliable a robot is." if repeat == 1 else
            f"- {repeat} runs per scenario; times are medians.", ""]
    return "\n".join(out)


def markdown(results, robot, when, time_factor=1.0, not_run=(), stopped=None):
    repeated = any(r["run"] > 1 for r in results)
    out = ["# Test report", "",
           _header(robot, when, time_factor), "",
           _total(results, not_run), "",
           "The verdict comes from the state of the devices, not from what the robot claims. PASS "
           "means the devices agree with the claim; it does not prove the steps the bench cannot see.", "",
           *_flags(results)]
    groups = _groups(results)
    if repeated:
        out += ["", "## Times", "", "| Scenario | Runs | Median | Min to max |", "|---|---|---|---|"]
        for name, runs in groups.items():
            times = [r["duration_s"] for r in runs if r["duration_s"] is not None]
            if times:
                out.append(f"| {name} | {len(runs)} | {_seconds(statistics.median(times))} "
                           f"| {min(times):.1f} to {max(times):.1f} s |")
    out += _stopped(stopped, not_run)
    for name, runs in groups.items():
        out += ["", f"## {name} ({runs[0]['mission']})", "",
                "| Run | Verdict | Robot claims | Time | Devices working | CT table up | A door open | Robot message |",
                "|---|---|---|---|---|---|---|---|"]
        out += [f"| {r['run']} | {verdict_text(r)} | {r['robot_claim']} | {_seconds(r['duration_s'])} "
                f"| {_seconds(r['device_s'])} | {_seconds(r['table_up_s'])} "
                f"| {_seconds(r['door_open_s'])} | {_cell(r['robot_message'] or '-')} |" for r in runs]
        if runs[0].get("outcome") in PASS_MEANS:
            out += ["", PASS_MEANS[runs[0]["outcome"]]]
        hits = [(r["run"], f) for r in runs for f in r["recoveries"]]
        if hits:
            out += ["", "| Run | Fault | At | Noticed by the robot | Recovered | Recovery time |",
                    "|---|---|---|---|---|---|"]
            out += [f"| {n} | {_cell((f['type'] + ' ' + f['target']).strip())} | {_seconds(f['at_s'])} | {f['noticed']} "
                    f"| {'yes' if f['recovered'] else 'no'} | {_seconds(f['recovery_s'])} |"
                    for n, f in hits]
        for r in runs:
            if r["run"] == 1 or r["verdict"] != "PASS":
                out += ["", f"Run {r['run']}:", ""]
                if r.get("error"):
                    out.append(f"- could not run: {_cell(r['error'])}")
                out += [f"- {c['result'].upper()} `{c['name']}`: {_cell(c['detail'])}"
                        for c in r["checks"]]
            if r["verdict"] != "PASS" and r["timeline"]:
                out += ["", "What the devices did:", ""]
                out += [f"- {t:.1f} s: {_cell(text)}" for t, text in r["timeline"]]
        proof = next((r["cannot_prove"] for r in runs if r["cannot_prove"]), None)
        if proof:
            out += ["", f"Not proven by this test: {proof}."]
    out += ["", "## Limits", "",
            "- \"Devices working\" counts doors, laboratory and CT sweep; CT table moves are not timed.",
            "- \"CT table up\" is how long the table was not all the way down, \"a door open\" the "
            "longest time that one door was not closed. They are shown for comparison and do not "
            "change the verdict.",
            *_limits(results), ""]
    return "\n".join(out)


def junit(results):
    bad = [r["verdict"] for r in results]
    suite = ET.Element("testsuite", name="saidao", tests=str(len(results)),
                       failures=str(bad.count("FAIL")),
                       errors=str(bad.count("ERROR") + bad.count("INCONCLUSIVE")))
    for r in results:
        case = ET.SubElement(suite, "testcase", classname=r["scenario"],
                             name=f"run {r['run']}", time=str(r["duration_s"] or 0))
        if r["verdict"] != "PASS":
            why = r.get("error") or "; ".join(
                f"{c['name']}: {c['detail']}" for c in r["checks"] if c["result"] != "pass")
            ET.SubElement(case, "failure" if r["verdict"] == "FAIL" else "error",
                          message=f"{verdict_text(r)}: {why}")
    ET.indent(suite)
    return ET.tostring(suite, encoding="unicode", xml_declaration=True) + "\n"


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def entry(scenario, run, verdict, events, rules=None):
    """One row of results.json; `rules`: the bench rules that applied."""
    said = next((e for e in events if e["kind"] == "robot_result"), None)
    return {"scenario": scenario, "run": run, **verdict, "rules": rules, "device_s": device_seconds(events),
            **figures(events),
            "robot_message": said["message"] if said else None, "timeline": timeline(events)}


def write(results, out, robot, when, time_factor=1.0, not_run=(), stopped=None):
    for name, text in (("summary.md", summary), ("report.md", markdown)):
        (out / name).write_text(text(results, robot, when, time_factor, not_run, stopped),
                                encoding="utf-8")
    data = {"tool": f"saidao {__version__}", "robot": robot, "date": when,
            # Known inside the saidao image; with a controller of your own, not known.
            "controller": os.environ.get("HOSPITAL_COMMIT"),
            "time_factor": time_factor, "results": results, "not_run": list(not_run),
            "stopped": stopped}
    (out / "results.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    (out / "junit.xml").write_text(junit(results), encoding="utf-8")
