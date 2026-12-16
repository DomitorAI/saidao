# SPDX-License-Identifier: GPL-3.0-or-later
import pathlib

import pytest

from saidao.scenario import FAULTS, ScenarioError, load, slower

SCENARIOS = pathlib.Path(__file__).resolve().parents[2] / "scenarios"


@pytest.mark.parametrize("path", sorted(SCENARIOS.rglob("*.yaml")), ids=lambda p: p.stem)
def test_shipped_scenarios_load(path):
    assert load(path)["name"] == path.stem


def test_short_names(tmp_path, monkeypatch):
    from saidao.__main__ import _files
    monkeypatch.chdir(tmp_path)
    first = _files(pathlib.Path("first"))
    assert len(first) == 8 and all(p.is_file() for p in first)
    advanced = {p.stem for p in _files(pathlib.Path("advanced"))}
    assert "lab_swap" in advanced and "two_robots" not in advanced  # only for one robot
    (tmp_path / "first").mkdir()  # a directory of the user's own wins
    (tmp_path / "first" / "mine.yaml").touch()
    assert [p.name for p in _files(pathlib.Path("first"))] == ["mine.yaml"]


def test_list_of_first_scenarios():
    assert all((SCENARIOS / line).is_file() for line in
               (SCENARIOS / "first.txt").read_text().splitlines() if not line.startswith("#"))


def test_every_fault_is_implemented():
    """Read from the source: importing the faults needs ROS."""
    text = (SCENARIOS.parent / "src/saidao/faults.py").read_text(encoding="utf-8")
    assert all(f'"{kind}"' in text[text.index("TYPES = {"):] for kind in FAULTS)


def test_slower_robot(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text("{name: a, mission: HEART_ATTACK, faults: [{type: room_xray}, {type: lab_busy}, "
                 "{type: freeze}, {type: door_busy, door: laboratory}]}")
    s = slower(load(f), 3)
    xray, lab, freeze, door = s["faults"]
    assert (s["timeout_s"], xray["lasts_s"], lab["times"]) == (900, 135, 6)
    # The freeze counts from the first door and is not moved later (review b, item 4).
    assert (freeze["after_s"], freeze["lasts_s"], door["lasts_s"]) == (20, 12, 20)


def test_defaults(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text("{name: a, mission: GUIDE_CT}")
    s = load(f)
    assert s["start"] == {"type": "execute_task", "robots": ["robot_1"], "times": 1}
    assert s["rules"] == {"doors_closed": True, "outcome": "success",
                          "max_scans": 3}


@pytest.mark.parametrize("text, message", [
    ("[]", "mapping"),
    ("{name: a", "not valid YAML"),
    ("{name: ../x, mission: GUIDE_CT}", "name must"),
    ("{name: a, mission: FLY}", "mission must"),
    ("{name: a, mission: GUIDE_CT, timeout_s: 0}", "timeout_s"),
    ("{name: a, mission: GUIDE_CT, timeout_s: true}", "timeout_s"),
    ("{name: a, mission: GUIDE_CT, fautls: []}", "unknown keys: fautls"),
    ("{name: a, mission: GUIDE_CT, setup: {x: 1}}", "setup"),
    ("{name: a, mission: GUIDE_CT, rules: {x: true}}", "rules"),
    ("{name: a, mission: GUIDE_CT, start: {type: magic}}", "start.type"),
    ("{name: a, mission: GUIDE_CT, start: {type: command, run: ls}}", "run:"),
    ("{name: a, mission: GUIDE_CT, start: {type: execute_task, robot: a/b}}", "robot"),
    ("{name: a, mission: GUIDE_CT, faults: [{type: fire}]}", "each fault"),
    ("{name: a, mission: GUIDE_CT, faults: [{type: door_block}]}", "needs door"),
    ("{name: a, mission: GUIDE_CT, faults: [{type: lab_cancel, times: 0}]}", "times"),
    ("{name: a, mission: GUIDE_CT, faults: [{type: lab_cancel, at_percent: 100}]}", "at_percent"),
    ("{name: a, mission: GUIDE_CT, faults: [{type: lab_cancel, door: x}]}", "takes only"),
    ("{name: a, mission: GUIDE_CT, faults: [{type: scan_stop}, {type: scan_stop}]}", "twice"),
    ("{name: a, mission: GUIDE_CT, rules: {outcome: maybe}}", "rules"),
    ("{name: a, mission: COLLECT_LAB, faults: [{type: lab_busy}, {type: lab_swap}]}", "together"),
    ("{name: a, mission: SURGICAL_ASSIST, rules: {outcome: safe_stop}, "
     "faults: [{type: mission_cancel, at_door: entry_l}]}", "proves nothing"),
])
def test_mistakes_are_explained(tmp_path, text, message):
    f = tmp_path / "a.yaml"
    f.write_text(text)
    with pytest.raises(ScenarioError, match=message):
        load(f)
