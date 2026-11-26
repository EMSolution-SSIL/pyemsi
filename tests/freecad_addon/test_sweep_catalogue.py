"""Recognition of the swept bodies of the catalogue.
Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_sweep_catalogue.py"""

import os
import sys

import pytest

from emsolution import sweeps

from .sweep_catalogue import CASES, REFUSALS, Case, build, case_id, mesh_case, pieces_text
from .test_mesher import GRID, MESHER

sys.path.insert(0, os.path.dirname(MESHER))  # meshsweep imports its neighbours by bare name, as in the mesher process
import meshsweep  # noqa: E402 - needs the path above


@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_recognised(case):
    result = sweeps.recognise_body(build(case))
    if isinstance(case.expect, str) and case.expect in REFUSALS:
        assert isinstance(result, str) and result.endswith(case.expect)
    else:
        assert not isinstance(result, str), result
        assert [pieces_text(s) for s in result] == [case.expect] * len(result)


OPEN = [c for c in CASES if c.expect not in REFUSALS and "closed" not in c.expect]


def _pieces(sweep):
    return [
        (
            tuple(round(x, 6) for x in p.origin),
            tuple(round(x, 6) for x in p.axis),
            round(p.angle, 6),
            round(p.advance, 6),
        )
        for p in sweep.pieces
    ]


@pytest.mark.parametrize("case", OPEN, ids=case_id)
def test_recognised_from_its_section_face(case):
    """A Study passes the section face the user selected: the start face of the recogniser's own choice gives the
    same pieces, and the other end face is a section face too, the start and the end swapped."""
    shape = build(case)
    first = sweeps.recognise_body(shape)
    names = sweeps.section_names(shape, first)
    given = sweeps.recognise_body(shape, [start for start, _ in names])
    assert not isinstance(given, str), given
    assert [(s.profile, s.end, _pieces(s)) for s in given] == [(s.profile, s.end, _pieces(s)) for s in first]
    back = sweeps.recognise_body(shape, [end for _, end in names])
    assert not isinstance(back, str), back
    assert [(s.profile, s.end) for s in back] == [(s.end, s.profile) for s in first]


def test_two_bars_are_two_sweeps():
    assert len(sweeps.recognise_body(build(Case("two_bars", "rect", 1.0, "straight", False)))) == 2


def test_bend_from_its_far_end():
    solid = build(Case("bend", "rect", 1.0, "straight+turn+straight", False))
    forward = sweeps.recognise_body(solid)[0]
    back = sweeps.recognise_body(solid, [forward.end])[0]
    assert back.profile == forward.end and back.end == forward.profile
    assert pieces_text(back) == "straight+turn+straight"
    assert [round(p.advance, 6) for p in back.pieces] == [round(p.advance, 6) for p in forward.pieces][::-1]


_BORE = (
    "extrude-tube spends about 245 s in gmsh's boundary recovery with Mesh.OptimizePyramids -0.6, which fails"
    " (could not recover boundary mesh: error 2), then the mesher's retry without it meshes 3D in 0.1 s;"
    " bend-tube was still in that first attempt after 900 s"
)
MESHED = [
    pytest.param(c, marks=pytest.mark.xfail(run=False, reason=_BORE))
    if case_id(c) in ("extrude-tube", "bend-tube")
    else c
    for c in CASES
    if c.expect not in REFUSALS and not c.later
]


@pytest.mark.parametrize("case", MESHED, ids=case_id)
def test_meshed(case, tmp_path):
    shape = build(case)
    r = mesh_case(shape, str(tmp_path))
    assert r.returncode == 0, (r.output or "")[-2000:]
    assert r.types <= {"Hexahedron 8", "Prism 6"} and r.types
    assert r.min_sj > 0
    assert r.off <= meshsweep.TOL
    assert abs(r.volume - shape.Volume) <= 0.06 * shape.Volume
    assert r.free == 0


def test_bend_meshes_without_failed_lookups(tmp_path):
    r = mesh_case(build(Case("bend", "rect", 1.0, "straight+turn+straight", False)), str(tmp_path), timeout=120)
    assert r.returncode == 0, (r.output or "timeout")[-2000:]
    assert "could not converge" not in r.output
    assert r.seconds < 60


def test_bend_with_a_skin_is_hexahedra(tmp_path):  # Review Focus 3
    skin = {"depth": 0.4, "per_depth": 2.0, "layer": 3.0}
    bend = build(Case("bend", "rect", 1.0, "straight+turn+straight", False))
    r = mesh_case(bend, str(tmp_path), skin=skin, section=GRID)  # a Transfinite Body and a Recombine on the section
    assert r.returncode == 0, r.output[-2000:]
    assert r.types == {"Hexahedron 8"} and r.min_sj > 0 and r.free == 0
