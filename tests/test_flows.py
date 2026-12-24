import copy

import pytest
import yaml

from kit.flows import DEFAULT, FlowError, Flows
from kit.guide import render

RAW = yaml.safe_load(DEFAULT.read_text())


def broken(change):
    raw = copy.deepcopy(RAW)
    change(raw["workflows"])
    with pytest.raises(FlowError) as e:
        Flows(raw)
    return str(e.value)


def test_the_shipped_file_is_valid():
    assert set(Flows.load().workflows) == {"not_booked", "confirmed", "cancelled", "no_show"}


def test_mistakes_that_would_send_the_wrong_text_are_refused():
    assert "used twice" in broken(lambda w: w["no_show"]["steps"].append({"key": "nb_1", "after": "1h", "text": "x"}))
    assert "unknown variable" in broken(lambda w: w["no_show"]["steps"][0].update(text="Hi {frist_name}"))
    assert "no appointment time" in broken(lambda w: w["not_booked"]["steps"][0].update(text="{appointment_time}"))
    assert "only makes sense" in broken(lambda w: w["no_show"]["steps"].append({"key": "z", "before": "1h", "text": "x"}))
    assert "exactly one" in broken(lambda w: w["no_show"]["steps"][0].update(before="1h"))
    assert "'cancelled' is missing" in broken(lambda w: w.pop("cancelled"))
    assert "not a duration" in broken(lambda w: w["no_show"]["steps"][0].update(after="soon"))


def test_build_guide_is_up_to_date():
    assert (DEFAULT.parent.parent / "docs" / "BUILD-IN-GHL.md").read_text() == render(Flows.load()), "run: python -m kit.guide"
