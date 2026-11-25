"""Recognition of the swept bodies of the catalogue.
Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_sweep_catalogue.py"""

import pytest

from emsolution import sweeps

from .sweep_catalogue import CASES, REFUSALS, Case, build, case_id, pieces_text


@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_recognised(case):
    result = sweeps.recognise_body(build(case))
    if isinstance(case.expect, str) and case.expect in REFUSALS:
        assert isinstance(result, str) and result.endswith(case.expect)
    else:
        assert not isinstance(result, str), result
        assert [pieces_text(s) for s in result] == [case.expect] * len(result)


def test_two_bars_are_two_sweeps():
    assert len(sweeps.recognise_body(build(Case("two_bars", "rect", 1.0, "straight", False)))) == 2


def test_bend_from_its_far_end():
    solid = build(Case("bend", "rect", 1.0, "straight+turn+straight", False))
    forward = sweeps.recognise_body(solid)[0]
    back = sweeps.recognise_body(solid, [forward.end])[0]
    assert back.profile == forward.end and back.end == forward.profile
    assert pieces_text(back) == "straight+turn+straight"
    assert [round(p.advance, 6) for p in back.pieces] == [round(p.advance, 6) for p in forward.pieces][::-1]
