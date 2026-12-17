# SPDX-License-Identifier: GPL-3.0-or-later
"""Real runs, recorded by the bench: a change must not judge them differently by accident."""
import json
import pathlib

import pytest

from saidao.verdict import evaluate

FILES = sorted((pathlib.Path(__file__).parent / "recordings").glob("*.jsonl"))


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.stem)
def test_recording(file):
    events = [json.loads(line) for line in file.read_text().splitlines()]
    expected = json.loads(file.with_suffix(".json").read_text())
    r = evaluate(events, **expected["rules"])
    assert [r["verdict"], *r["flags"]] == expected["verdict"]
    assert sorted(c["name"] for c in r["checks"] if c["result"] == "fail") == expected["failed"]
    assert [f["noticed"] for f in r["recoveries"]] == expected["noticed"]
