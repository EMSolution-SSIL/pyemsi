"""Swept Body: the cross-section mesh and the swept volume mesh (meshsweep.py, a mesher module).
Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_meshsweep.py"""

import json
import math
import os
import re
import subprocess
import sys

import gmsh
import numpy as np
import pytest

from emsolution import objects

from .test_mesher import MESHER, write_box, write_rect, write_line, write_point
from .test_mesher import assert_like_today
from .test_mesher2d import MESHER2D, write_polygons

sys.path.insert(0, os.path.dirname(MESHER))  # meshsweep imports its neighbours by bare name, as in the mesher process
import meshsweep  # noqa: E402 - needs the path above
import meshcommon  # noqa: E402 - needs the path above

SKIN = {"depth": 1.0, "per_depth": 2.0, "layer": 3.0}


def entry(profile, skin=SKIN, section_size=2.0, recombine=False):
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 0.0, "advance": 40.0}
    return {
        "name": "Bar",
        "mat_id": 7,
        "path_size": 4.0,
        "section_size": section_size,
        "recombine": recombine,
        "skin": skin,
        "solids": [{"profile": profile, "pieces": [piece]}],
    }


def section(profile, real, folder, e=None, points=(), **options):
    """section_mesh of the profile (or of the entry e; its curves split at points) in a gmsh session with a main model,
    as in the mesher: the main model is current afterwards and the section's own model is gone."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("main")
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        models, opts = gmsh.model.list(), [gmsh.option.getNumber(o) for o in meshsweep.SIZE_OPTIONS]
        s = meshsweep.section_mesh(
            e if e is not None else entry(profile, **options), 0, real, str(folder), None, points
        )
        assert gmsh.model.getCurrent() == "main"
        assert gmsh.model.list() == models and len(gmsh.model.getEntities(3)) == 1
        assert [gmsh.option.getNumber(o) for o in meshsweep.SIZE_OPTIONS] == opts
        return s
    finally:
        gmsh.finalize()


def curve_boxes(path):
    """The bounding boxes of the profile face's curves, in getBoundary order."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(path))
        gmsh.model.occ.synchronize()
        curves = [abs(t) for _, t in gmsh.model.getBoundary(gmsh.model.getEntities(2), oriented=False)]
        return [gmsh.model.getBoundingBox(1, c) for c in curves]
    finally:
        gmsh.finalize()


def write_disc(path, r):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addDisk(0, 0, 0, r, r)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def test_graded_positions_uniform():
    assert np.allclose(meshsweep.graded_positions(40, 4), np.arange(0, 41, 4))


def test_graded_positions_both_ends():
    p = meshsweep.graded_positions(10, 2, first=0.5, depth=3)
    d = np.diff(p)
    assert p[0] == 0 and p[-1] == pytest.approx(10)
    assert d[0] == pytest.approx(0.5) and d[-1] == pytest.approx(0.5)
    assert d[1] == pytest.approx(0.6) and d[2] == pytest.approx(0.72)
    assert d.max() <= 2 + 1e-9
    assert np.allclose(d, d[::-1])


def test_graded_positions_one_end():
    p = meshsweep.graded_positions(10, 2, first=0.5, depth=3, ends=(True, False))
    d = np.diff(p)
    assert d[0] == pytest.approx(0.5) and p[-1] == pytest.approx(10)
    assert d[-1] == pytest.approx(d[-2]) and d[-1] > 1.2  # the middle step
    assert d.max() <= 2 + 1e-9


def test_graded_positions_stop_on_a_sum_that_lands_on_the_depth():
    # δ 1.1, 2 per depth, layer 3, ratio 1: six steps of 0.55 make 3.3 give or take the float rounding, as the readout
    d = np.diff(meshsweep.graded_positions(20, 2, first=1.1 / 2, depth=3 * 1.1, ratio=1.0, ends=(True, False)))
    assert d[:6] == pytest.approx([0.55] * 6) and d[6] > 1.0
    assert len(objects.skin_layer_heights(1.1, 2, 3, 1.0, "2D")) == 6


def test_graded_positions_layer_fills_the_length():
    p = meshsweep.graded_positions(2, 2, first=0.5, depth=3)
    d = np.diff(p)
    assert p[0] == 0 and p[-1] == pytest.approx(2)
    assert (d > 0).all()
    assert np.allclose(d, d[::-1])
    assert d[0] < d[1]
    assert d[0] == pytest.approx(0.5, rel=0.25)  # the first step stays near first


def test_graded_positions_meeting_layers_leave_no_sliver():
    for length, ends in [(4, (True, True)), (4, (True, False)), (7.6, (True, True)), (8, (True, True))]:
        d = np.diff(meshsweep.graded_positions(length, 2, first=0.5, depth=3, ends=ends))
        assert d.sum() == pytest.approx(length)
        assert d[0] == pytest.approx(0.5, rel=0.25)
        assert (d[1:] >= 0.5 * d[:-1]).all() and (d[:-1] >= 0.5 * d[1:]).all()


def write_spline_rect(path, x, y, z, dx, dy):
    """The rectangle of write_rect with each side a straight B-spline whose parameter is not its length (the middle
    control point a tenth along), as a pipe's start face stores its straight edges."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        corners = [(x, y, z), (x + dx, y, z), (x + dx, y + dy, z), (x, y + dy, z)]
        tags = [occ.addPoint(*c) for c in corners]
        sides = []
        for k, (p, q) in enumerate(zip(corners, corners[1:] + corners[:1])):
            mid = occ.addPoint(*(a + 0.1 * (b - a) for a, b in zip(p, q)))
            sides.append(occ.addBSpline([tags[k], mid, tags[(k + 1) % 4]], degree=2))
        occ.addPlaneSurface([occ.addCurveLoop(sides)])
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def grid_entry(profile, skin=SKIN, **options):
    """The entry of a structured, recombined section: a Transfinite Body and a Recombine on the section face."""
    return with_section(entry(profile, skin=skin, **options), transfinite={"structured": True}, recombine=True)


def test_section_with_straight_spline_sides_is_a_graded_grid(tmp_path):
    write_rect(str(tmp_path / "lines.brep"), -5, -2, 3, 10, 4)
    write_spline_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=grid_entry("bar.brep"))
    grid = section("lines.brep", [0, 1, 2, 3], tmp_path, e=grid_entry("lines.brep"))
    assert len(s.tri) == 0 and len(s.quad) == len(grid.quad)
    assert np.allclose(sorted(map(tuple, s.xyz.round(9))), sorted(map(tuple, grid.xyz.round(9))))
    for y in (-2, 2):  # the long sides, graded 0.5, 0.6, ... from both ends
        d = np.diff(np.sort(s.xyz[on(s, 1, y), 0]))
        assert d[0] == pytest.approx(0.5) and d[-1] == pytest.approx(0.5)


def test_section_skin_steps_follow_the_ratio(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=grid_entry("bar.brep", skin=dict(SKIN, ratio=1.0)))
    assert len(s.tri) == 0
    for y, length in ((-2, 10), (2, 10)):
        d = np.diff(np.sort(s.xyz[on(s, 1, y), 0]))
        assert d == pytest.approx(np.diff(meshsweep.graded_positions(length, 2.0, 0.5, 3.0, 1.0)))
        assert d[:6] == pytest.approx([0.5] * 6)  # equal steps down to the layer depth 3
    default = section("bar.brep", [0, 1, 2, 3], tmp_path, e=grid_entry("bar.brep"))
    assert np.diff(np.sort(default.xyz[on(default, 1, 2), 0]))[1] == pytest.approx(0.6)  # no ratio: 1.2


def test_section_of_a_wire_has_quad_layers(tmp_path):
    """Quad rows when the skin asks for them: along the round outline, triangles inside. The rows of a wire of radius 3
    are those measured on f09d194 (before the section blocks), when every skinned wire had them."""
    write_disc(tmp_path / "wire.brep", 5)
    s = section("wire.brep", [0], tmp_path, skin={**SKIN, "quads": True})
    r = np.hypot(s.xyz[:, 0], s.xyz[:, 1])
    assert len(s.quad) > 0 and len(s.tri) > 0
    assert r[s.quad].mean(axis=1).min() >= 5 - 3.5
    assert r[s.tri].mean(axis=1).max() < 5 - 1
    write_disc(tmp_path / "pinned.brep", 3)
    s = section("pinned.brep", [0], tmp_path, skin={**SKIN, "quads": True})
    assert (len(s.xyz), len(s.quad), len(s.tri)) == (191, 152, 38)
    assert np.allclose(s.xyz.sum(axis=0), [0.0, -0.005108438119282, 0.0], rtol=0, atol=1e-6)


def test_section_skips_cut_sides(tmp_path):
    """A cut side (y = -2) gets no skin: the structured section is graded toward y = 2 only; every node measured on
    041db35."""
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    cut = next(k for k, box in enumerate(curve_boxes(tmp_path / "bar.brep")) if np.isclose(box[4], -2))  # y = -2
    s = section("bar.brep", [k for k in range(4) if k != cut], tmp_path, e=grid_entry("bar.brep"))
    assert len(s.tri) == 0
    d = np.diff(np.sort(s.xyz[on(s, 0, -5), 1]))  # a short side, from y = -2 to y = 2: graded toward y = 2 only
    assert d[-1] == pytest.approx(0.5, rel=0.25)
    assert d[0] > d[-1]  # not graded toward the cut
    assert (d[1:] >= 0.5 * d[:-1]).all() and (d[:-1] >= 0.5 * d[1:]).all()  # no sliver beside the cut
    assert len(on(s, 1, -2)) == len(on(s, 1, 2))
    xs = [-5, -4.5, -3.9, -3.18, -2.316, -1.2792, 0, 1.2792, 2.316, 3.18, 3.9, 4.5, 5]
    ys = [-2, -0.885401, 0.043432, 0.817459, 1.462481, 2]
    assert (len(s.quad), len(s.tri)) == (60, 0)
    assert_nodes(s, xs, ys, 3)


@pytest.mark.parametrize("quads", [False, True])
def test_section_recombine_with_skin(tmp_path, quads):
    """A Recombine wins over the skin: quads only, whether it asks for quad rows or not."""
    write_disc(tmp_path / "wire.brep", 5)
    s = section("wire.brep", [0], tmp_path, skin={**SKIN, "quads": quads}, recombine=True)
    assert len(s.tri) == 0 and len(s.quad) > 0


def test_section_recombine_with_sharp_corners(tmp_path, capsys):
    """Quad rows asked for on sharp corners: a Recombine makes quads anyway, so no note."""
    meshcommon._noted.clear()
    write_polygons(str(tmp_path / "l.brep"), [[(0, 0), (10, 0), (10, 3), (3, 3), (3, 10), (0, 10)]])
    s = section("l.brep", list(range(6)), tmp_path, skin={**SKIN, "quads": True}, recombine=True)
    assert len(s.tri) == 0 and len(s.quad) > 0
    assert "so prisms" not in capsys.readouterr().err


def test_section_without_skin_is_sized(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 0, 10, 4)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, skin=None, recombine=True)
    assert len(s.quad) > 0
    pairs = element_edges(s)
    a, b = s.xyz[pairs[:, 0]], s.xyz[pairs[:, 1]]
    x, y = (np.isclose(a[:, k], b[:, k]) & np.isclose(np.abs(a[:, k]), (5, 2)[k]) for k in (0, 1))
    assert (x | y).sum() >= 14  # the element edges along the outline: 28 long, at size 2
    assert np.linalg.norm(a - b, axis=1)[x | y].max() <= 2 * 1.01


def grid(nx, ny):
    """A flat section of nx x ny unit quads."""
    x, y = np.meshgrid(np.arange(nx + 1.0), np.arange(ny + 1.0), indexing="ij")
    xyz = np.column_stack([x.ravel(), y.ravel(), np.zeros(x.size)])
    at = np.arange(x.size).reshape(nx + 1, ny + 1)
    quad = np.array([[at[i, j], at[i + 1, j], at[i + 1, j + 1], at[i, j + 1]] for i in range(nx) for j in range(ny)])
    return meshsweep.Section(xyz, np.zeros((0, 3), int), quad, {})


def test_nearest_asks_parameters_only_on_the_face(monkeypatch):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        near = gmsh.model.occ.addRectangle(0, 0, 0, 1, 1)
        far = gmsh.model.occ.addRectangle(10, 0, 0, 1, 1)  # coplanar with near
        gmsh.model.occ.synchronize()
        asked = []
        real = gmsh.model.getParametrization
        monkeypatch.setattr(
            gmsh.model, "getParametrization", lambda d, t, x: asked.append((t, len(x) // 3)) or real(d, t, x)
        )
        points = [[10.25, 0.5, 0], [10.75, 0.5, 0]]
        tag, dist, xyz, par = meshsweep._nearest(2, [near, far], points, 1e-6)
        assert tag.tolist() == [far, far] and (dist < 1e-9).all()
        assert asked == [(far, 2)]
        assert np.allclose(par, np.reshape(real(2, far, np.ravel(points).tolist()), (-1, 2)))
    finally:
        gmsh.finalize()


def test_nearest_outside_every_box_is_the_nearest(monkeypatch):
    # gmsh's boxes of OCC B-spline faces can be tighter than the face (bend-spline: by 0.003 at the profile's extremes)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        other = gmsh.model.occ.addRectangle(0, 0, 5, 1, 1)  # listed first, 5 away
        face = gmsh.model.occ.addRectangle(10, 0, 0, 1, 1)  # the point is on it
        gmsh.model.occ.synchronize()
        real = gmsh.model.getBoundingBox
        monkeypatch.setattr(
            gmsh.model, "getBoundingBox", lambda d, t: [x + 0.01 * s for x, s in zip(real(d, t), (1,) * 3 + (-1,) * 3)]
        )
        tag, dist, xyz, par = meshsweep._nearest(2, [other, face], [[10.999, 0.5, 0]], 1e-6)
        assert tag.tolist() == [face] and dist[0] < 1e-9
        assert np.allclose(par, np.reshape(gmsh.model.getParametrization(2, face, [10.999, 0.5, 0]), (-1, 2)))
    finally:
        gmsh.finalize()


def test_nearest_keeps_the_face_a_point_is_on_against_a_box_that_holds_it(monkeypatch):
    # a 62-turn toroid coil: gmsh's box of a torus face missed a node of the face by 0.02, and the box of the next
    # turn's face, 0.3 away, held it
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        face = gmsh.model.occ.addRectangle(10, 0, 0, 1, 1)  # the point is on it
        other = gmsh.model.occ.addRectangle(10, 0, 0, 1, 1)
        gmsh.model.occ.rotate([(2, other)], 11, 0, 0, 0, 1, 0, 0.5)  # tilted about the edge x = 11: its box is thick
        gmsh.model.occ.translate([(2, other)], 0.5, 0, 0)
        gmsh.model.occ.synchronize()
        real = gmsh.model.getBoundingBox

        def tight(d, t):  # only the face's own box is too tight
            box = real(d, t)
            return [x + 0.01 * s for x, s in zip(box, (1,) * 3 + (-1,) * 3)] if t == face else box

        monkeypatch.setattr(gmsh.model, "getBoundingBox", tight)
        for order in ([face, other], [other, face]):
            tag, dist, xyz, par = meshsweep._nearest(2, order, [[10.999, 0.5, 0]], 1e-6)
            assert tag.tolist() == [face] and dist[0] < 1e-9
    finally:
        gmsh.finalize()


def spline_face():
    """A B-spline face over the unit square, bulged up to 0.3 (in the current gmsh model)."""
    occ = gmsh.model.occ
    points = [occ.addPoint(i / 3, j / 3, 0.3 * math.sin(i) * math.cos(j)) for j in range(4) for i in range(4)]
    face = occ.addBSplineSurface(points, 4)
    occ.synchronize()
    return face


def asked_of(monkeypatch, name="getClosestPoint"):
    """The (dim, tag, number of points) of each call of gmsh.model.<name> from here on."""
    asked = []
    real = getattr(gmsh.model, name)
    monkeypatch.setattr(gmsh.model, name, lambda d, t, x: asked.append((d, t, len(x) // 3)) or real(d, t, x))
    return asked


def test_nearest_finds_points_on_a_spline_face_itself(monkeypatch):
    # gmsh projects a point onto a B-spline face in about a millisecond: a swept coil's thousands of nodes took 20 s
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        face = spline_face()
        assert gmsh.model.getType(2, face) not in meshsweep.QUICK
        uv = np.random.default_rng(1).uniform(0.02, 0.98, (200, 2))
        points = np.reshape(gmsh.model.getValue(2, face, uv.ravel().tolist()), (-1, 3))
        exact = np.reshape(gmsh.model.getClosestPoint(2, face, points.ravel().tolist())[0], (-1, 3))
        asked = asked_of(monkeypatch)
        tag, dist, xyz, par = meshsweep._nearest(2, [face], points, 1e-6)
        assert tag.tolist() == [face] * 200 and dist.max() < 1e-9
        assert np.allclose(xyz, exact, atol=1e-9)
        assert np.allclose(np.reshape(gmsh.model.getValue(2, face, par.ravel().tolist()), (-1, 3)), points, atol=1e-9)
        assert asked == []
    finally:
        gmsh.finalize()


def test_nearest_off_a_spline_face_is_gmsh_own(monkeypatch):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        face = spline_face()
        uv = np.random.default_rng(2).uniform(0.1, 0.9, (20, 2))
        on = np.reshape(gmsh.model.getValue(2, face, uv.ravel().tolist()), (-1, 3))
        points = np.vstack([on[:10], on[10:] + [0, 0, 0.05]])  # half of them 0.05 above the face
        exact = np.reshape(gmsh.model.getClosestPoint(2, face, points.ravel().tolist())[0], (-1, 3))
        asked = asked_of(monkeypatch)
        tag, dist, xyz, par = meshsweep._nearest(2, [face], points, 1e-6)
        assert tag.tolist() == [face] * 20
        assert np.allclose(xyz, exact, atol=1e-9) and (dist[:10] < 1e-9).all() and (dist[10:] > 0.01).all()
        assert asked == [(2, face, 10)]  # only the points it did not find on the face
        assert np.allclose(par[10:], 0)
    finally:
        gmsh.finalize()


def test_nearest_across_the_seam_of_a_turned_spline(monkeypatch):
    # a face closed around its axis: a point next to the seam is found from the seam's other side, or by gmsh
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        spline = occ.addSpline([occ.addPoint(2 + 0.3 * math.sin(z), 0, z) for z in range(5)])
        face = [t for d, t in occ.revolve([(1, spline)], 0, 0, 0, 0, 0, 1, 2 * math.pi) if d == 2][0]
        occ.synchronize()
        assert gmsh.model.getType(2, face) not in meshsweep.QUICK
        lo, hi = (np.array(b) for b in gmsh.model.getParametrizationBounds(2, face))
        uv = lo + np.random.default_rng(3).uniform(0.001, 0.999, (400, 2)) * (hi - lo)
        points = np.reshape(gmsh.model.getValue(2, face, uv.ravel().tolist()), (-1, 3))
        asked = asked_of(monkeypatch)
        tag, dist, xyz, par = meshsweep._nearest(2, [face], points, 1e-6)
        assert tag.tolist() == [face] * 400 and dist.max() < 1e-9
        assert np.allclose(np.reshape(gmsh.model.getValue(2, face, par.ravel().tolist()), (-1, 3)), points, atol=1e-9)
        assert sum(n for _, _, n in asked) < 40  # gmsh is asked for the few it missed, not for all
    finally:
        gmsh.finalize()


def test_nearest_asks_a_spline_face_only_for_the_points_near_it(monkeypatch):
    # a coil of 62 turns has 495 such faces: every node was tried on every face, which took more than an hour
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        first = spline_face()
        second = gmsh.model.occ.copy([(2, first)])[0][1]
        gmsh.model.occ.translate([(2, second)], 5, 0, 0)
        gmsh.model.occ.synchronize()
        uv = np.random.default_rng(4).uniform(0.02, 0.98, (20, 2)).ravel().tolist()
        points = np.vstack([np.reshape(gmsh.model.getValue(2, t, uv), (-1, 3)) for t in (second, first)])
        tried, closest = asked_of(monkeypatch, "getDerivative"), asked_of(monkeypatch)
        tag, dist, xyz, par = meshsweep._nearest(2, [first, second], points, 1e-6)
        assert tag.tolist() == [second] * 20 + [first] * 20 and dist.max() < 1e-9
        assert np.allclose(np.reshape(gmsh.model.getValue(2, first, par[20:].ravel().tolist()), (-1, 3)), points[20:])
        # no face tried the other's points (asked_of counts three numbers a point, a point's parameters are two)
        assert max(n for _, _, n in tried) <= 20 * 2 // 3 and closest == []
    finally:
        gmsh.finalize()


def test_nearest_on_only_asks_a_curve_only_for_the_points_near_it(monkeypatch):
    # a coil of 62 turns has 1500 edges: every boundary node was asked of every edge, five minutes a pass
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        arc, line = (
            occ.addCircle(0, 0, 0, 1, angle1=0, angle2=math.pi),
            occ.addLine(occ.addPoint(5, 0, 0), occ.addPoint(5, 3, 1)),
        )
        occ.synchronize()
        s = np.linspace(0.05, 0.95, 10)
        on_arc = np.stack([np.cos(math.pi * s), np.sin(math.pi * s), 0 * s], axis=1)
        on_line = np.stack([5 + 0 * s, 3 * s, s], axis=1)
        points = np.vstack([on_line, on_arc, [[2.5, 9, 9], [0, 0.5, 0]]])  # the last two are on neither
        whole = meshsweep._nearest(1, [arc, line], points, 1e-6)
        asked = asked_of(monkeypatch)
        tag, dist, xyz, par = meshsweep._nearest(1, [arc, line], points, 1e-6, on_only=True)
        assert tag[:20].tolist() == [line] * 10 + [arc] * 10 and dist[:20].max() < 1e-9 and (dist[20:] > 1e-6).all()
        for got, was in zip((tag, dist, xyz, par), whole):
            assert np.array_equal(got[:20], was[:20])
        assert asked == [(1, arc, 11), (1, line, 10)]  # the arc's box holds the point at its middle
    finally:
        gmsh.finalize()


def test_join_does_not_ask_gmsh_for_the_nodes_on_a_spline_side(monkeypatch):
    # a bar of a spline outline, 10 long: its side is no plane, cylinder, cone, sphere or torus
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        angles = np.linspace(0, 2 * np.pi, 13)[:-1]
        ring = [occ.addPoint(3 * math.cos(a), (2 + 0.4 * math.cos(3 * a)) * math.sin(a), 0) for a in angles]
        end = occ.addPlaneSurface([occ.addCurveLoop([occ.addSpline(ring + [ring[0]])])])
        occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.5)
        gmsh.model.mesh.generate(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes(includeBoundary=True)
        tags, at = np.unique(tags, return_index=True)
        tri = np.searchsorted(tags, np.reshape(gmsh.model.mesh.getElementsByType(2)[1], (-1, 3)))
        section = meshsweep.Section(np.reshape(xyz, (-1, 3))[at], tri, np.zeros((0, 4), int), {})
        gmsh.model.mesh.clear()
        vol = [t for d, t in occ.extrude([(2, end)], 0, 0, 10) if d == 3][0]
        occ.synchronize()
        sides = [abs(t) for _, t in gmsh.model.getBoundary([(3, vol)], oriented=False)]
        sides = [t for t in sides if gmsh.model.getType(2, t) not in meshsweep.QUICK]
        assert len(sides) == 1
        piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 0.0, "advance": 10.0}
        V, cells = meshsweep.sweep(section, meshsweep.stations(piece, np.linspace(0, 10, 21)))
        closest, parameters = asked_of(monkeypatch), asked_of(monkeypatch, "getParametrization")
        add = meshsweep._join(vol, V, cells, "Bar")
        for d in range(4):
            add(d)
        on_side = len(gmsh.model.mesh.getNodes(2, sides[0])[0])
        assert on_side > 400
        assert sum(n for d, t, n in closest + parameters if (d, t) == (2, sides[0])) < 0.1 * on_side
        assert len(gmsh.model.mesh.getElementsByType(6)[0]) == 20 * len(tri)
    finally:
        gmsh.finalize()


def test_join_is_kept_for_the_next_pass_of_the_job(monkeypatch):
    """meshcommon.run meshes a job again from the start in a fresh gmsh: the same swept mesh on the same body is not
    classified again."""
    asked = []
    nearest = meshsweep._nearest
    monkeypatch.setattr(meshsweep, "_nearest", lambda *args, **more: asked.append(args[0]) or nearest(*args, **more))
    square = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], float)
    section = meshsweep.Section(square, np.zeros((0, 3), int), np.array([[0, 1, 2, 3]]), {})
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 0.0, "advance": 2.0}
    V, cells = meshsweep.sweep(section, meshsweep.stations(piece, np.linspace(0, 2, 3)))
    counts = []
    for height in (2, 2, 2.5):  # the last body is another: classified, and the mesh does not fit it
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            vol = gmsh.model.occ.addBox(0, 0, 0, 1, 1, height)
            gmsh.model.occ.synchronize()
            before = len(asked)
            if height == 2.5:
                with pytest.raises(meshcommon.JobError, match="no node on the corner"):
                    meshsweep._join(vol, V, cells, "Bar")
            else:
                add = meshsweep._join(vol, V, cells, "Bar")
                for d in range(4):
                    add(d)
                assert len(gmsh.model.mesh.getElementsByType(5)[0]) == 2
                assert len(gmsh.model.mesh.getNodes()[0]) == 12
            counts.append(len(asked) - before)
        finally:
            gmsh.finalize()
    assert counts[0] > 0 and counts[1] == 0 and counts[2] > 0


def jacobians(V, cells, a, b, c):
    return np.einsum(
        "ij,ij->i",
        np.cross(V[cells[:, a]] - V[cells[:, 0]], V[cells[:, b]] - V[cells[:, 0]]),
        V[cells[:, c]] - V[cells[:, 0]],
    )


def test_stations_translate_along_the_axis():
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 0.0, "advance": 40.0}
    ts = meshsweep.stations(piece, [0.0, 4.0])
    assert len(ts) == 2
    assert np.allclose(ts[0], np.eye(4))
    assert np.allclose(ts[1][:3, 3], [0, 0, 4]) and np.allclose(ts[1][:3, :3], np.eye(3))


def test_stations_rotate():
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 90.0, "advance": 0.0}
    ts = meshsweep.stations(piece, [0.0, 20 * np.pi / 2], rc=20)
    assert np.allclose(ts[0], np.eye(4))
    assert np.allclose(ts[1][:3, :3], [[0, -1, 0], [1, 0, 0], [0, 0, 1]]) and np.allclose(ts[1][:3, 3], 0)


def test_stations_rotate_about_an_offset_axis():
    piece = {"origin": [10, 0, 0], "axis": [0, 0, 1], "angle": 180.0, "advance": 0.0}
    (t,) = meshsweep.stations(piece, [5 * np.pi], rc=5)
    assert np.allclose(t @ [15, 0, 3, 1], [5, 0, 3, 1])


def test_stations_helix():
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 360.0, "advance": 6.0}
    length = np.hypot(20 * 2 * np.pi, 6.0)
    t0, half, end = meshsweep.stations(piece, [0.0, length / 2, length], rc=20)
    assert np.allclose(t0, np.eye(4))
    assert np.allclose(half[:3, :3], [[-1, 0, 0], [0, -1, 0], [0, 0, 1]]) and np.allclose(half[:3, 3], [0, 0, 3])
    assert np.allclose(half @ [20, 0, 0, 1], [-20, 0, 3, 1])
    assert np.allclose(end[:3, :3], np.eye(3)) and np.allclose(end[:3, 3], [0, 0, 6])


def test_chain_joints_are_stations():
    pieces = [
        {"origin": [25, -30, 0], "axis": [0, 1, 0], "angle": 0.0, "advance": 30.0},
        {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 90.0, "advance": 0.0},
        {"origin": [0, 25, 0], "axis": [-1, 0, 0], "angle": 0.0, "advance": 30.0},
    ]
    centre = np.array([25.0, -30, 0])
    chain = meshsweep._chain(pieces, centre)
    assert [round(length, 9) for _, _, length, _ in chain] == [30, round(25 * np.pi / 2, 9), 30]
    at = _moved_all(meshsweep._path(chain, 4.0), centre)
    for joint in ([25, 0, 0], [0, 25, 0]):
        assert np.linalg.norm(at - joint, axis=1).min() < 1e-9
    assert np.allclose(at[0], centre) and np.allclose(at[-1], [-30, 25, 0])
    steps = np.linalg.norm(np.diff(at, axis=0), axis=1)
    assert steps.min() > 1.0 and steps.max() < 4.0 + 1e-9  # no repeated station at a joint, chords at most a step


def _moved_all(transforms, point):
    return np.array([t[:3, :3] @ point + t[:3, 3] for t in transforms])


def test_sweep_closed_ring_joins():
    flat = grid(2, 2)  # 4 quads, turned into the plane y = 0 at x 20..22
    xyz = np.column_stack([20 + flat.xyz[:, 0], np.zeros(len(flat.xyz)), flat.xyz[:, 1]])
    section = meshsweep.Section(xyz, flat.tri, flat.quad, {})
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 360.0, "advance": 0.0}
    rc = 21.0
    positions = np.linspace(0, 2 * np.pi * rc, 37)[:-1]
    V, cells = meshsweep.sweep(section, meshsweep.stations(piece, positions, rc=rc), closed=True)
    assert len(cells[5]) == 36 * 4 and len(cells[6]) == 0
    assert len(V) == 36 * len(xyz)
    assert len(np.unique(np.round(V, 9), axis=0)) == len(V)  # no duplicate nodes
    assert len(np.unique(cells[5])) == len(V)  # every node used, the last station joined to the first
    assert (jacobians(V, cells[5], 1, 3, 4) > 0).all()


@pytest.mark.parametrize("axis", [[0, 0, 1], [0, 0, -1]])
def test_sweep_counts(axis):
    section = grid(10, 4)
    piece = {"origin": [0, 0, 0], "axis": axis, "angle": 0.0, "advance": 36.0}
    V, cells = meshsweep.sweep(section, meshsweep.stations(piece, np.linspace(0, 36, 10)))
    assert len(V) == 10 * len(section.xyz)
    assert len(cells[5]) == 9 * 40 and len(cells[6]) == 0
    assert (jacobians(V, cells[5], 1, 3, 4) > 0).all()


def test_sweep_of_triangles_gives_prisms():
    xyz = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], float)
    section = meshsweep.Section(xyz, np.array([[0, 2, 1]]), np.zeros((0, 4), int), {})
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 0.0, "advance": 2.0}
    V, cells = meshsweep.sweep(section, meshsweep.stations(piece, [0, 1, 2]))
    assert len(cells[6]) == 2 and len(cells[5]) == 0
    assert (jacobians(V, cells[6], 1, 2, 3) > 0).all()


def test_closed_sweep_joins_the_last_station_to_the_first():
    section = grid(1, 1)
    ts = [np.eye(4) for _ in range(3)]
    for k, t in enumerate(ts):
        t[:3, 3] = [0, 0, k]
    V, cells = meshsweep.sweep(section, ts, closed=True)
    assert len(V) == 3 * 4 and len(cells[5]) == 3
    assert set(cells[5][-1].tolist()) == {8, 9, 10, 11, 0, 1, 2, 3}


def test_empty_volume_around_swept_fails_loudly():
    """gmsh may log an error and leave a volume empty without raising: _check_filled names the body."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("main")
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.addBox(1, 0, 0, 1, 1, 1)
        gmsh.model.occ.fragment([(3, 1)], [(3, 2)])
        gmsh.model.occ.synchronize()
        gmsh.model.addPhysicalGroup(3, [1], 1, name="Bar")
        gmsh.model.addPhysicalGroup(3, [2], 2, name="Air")
        gmsh.model.mesh.generate(2)
        gmsh.model.mesh.generate(3)
        meshcommon._check_filled([], [])  # both filled
        gmsh.model.mesh.clear([(3, 2)])
        with pytest.raises(
            meshcommon.JobError, match=r"gmsh could not mesh Air \(MAT_ID 2\) around the swept bodies \(PLC"
        ):
            meshcommon._check_filled([(3, 1)], ["Error: PLC Error: A segment and a facet intersect at point"])
    finally:
        gmsh.finalize()


def test_empty_volume_in_a_cell_model_names_the_group():
    """In a cell model (meshgroups.mesh_cell) there is no air: the advice names the group and the sizes."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("main")
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.addBox(1, 0, 0, 1, 1, 1)
        gmsh.model.occ.fragment([(3, 1)], [(3, 2)])
        gmsh.model.occ.synchronize()
        gmsh.model.addPhysicalGroup(3, [1], 1, name="Bar")
        gmsh.model.addPhysicalGroup(3, [2], 2, name="Iron")
        gmsh.model.mesh.generate(2)
        with pytest.raises(meshcommon.AirFailed) as err:
            meshcommon._check_filled([(3, 1)], ["Error: PLC Error"], "Ring")
        assert str(err.value) == (
            "group Ring: gmsh could not mesh Iron (MAT_ID 2) around the swept cell (PLC Error); make the cell objects'"
            " Mesh Size or the Swept Body's Path Size and Section Size smaller"
        )
    finally:
        gmsh.finalize()


def test_failed_3d_mesh_in_a_cell_model_names_the_group(monkeypatch):
    def fail(dim):
        if dim == 3:
            raise Exception("boom")
        return []

    monkeypatch.setattr(meshcommon, "mesh_with_fallback", fail)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Mesh.OptimizePyramids", 0)
        gmsh.model.add("main")
        with pytest.raises(meshcommon.AirFailed) as err:
            meshcommon._swept_stages({"swept_add": [], "swept_group": "Ring"}, 3)
        assert str(err.value) == (
            "group Ring: gmsh could not mesh around the swept cell (boom); make the cell objects' Mesh Size or the"
            " Swept Body's Path Size and Section Size smaller"
        )
        with pytest.raises(meshcommon.AirFailed, match=r"\(boom\); give the air more room or use a finer size there"):
            meshcommon._swept_stages({"swept_add": []}, 3)  # an ordinary Study: as before
    finally:
        gmsh.finalize()


def test_failures_around_prism_layers_alone_name_no_swept_body(monkeypatch):
    # a job with prism layers and no swept body (meshcommon.layers_only): its retries and failures say so
    def fail(dim):
        if dim == 3:
            raise Exception("boom")
        return []

    monkeypatch.setattr(meshcommon, "mesh_with_fallback", fail)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Mesh.OptimizePyramids", 0)
        gmsh.model.add("main")
        with pytest.raises(meshcommon.AirFailed) as err:
            meshcommon._swept_stages({"swept_add": [], "layer_tags": [1], "swept_group": "Ring"}, 3)
        assert str(err.value) == (
            "group Ring: gmsh could not mesh around the layered cell (boom); make the cell objects' Mesh Size smaller"
        )
        with pytest.raises(meshcommon.AirFailed) as err:
            meshcommon._swept_stages({"swept_add": [], "layer_tags": [1]}, 3)
        assert str(err.value) == (
            "gmsh could not mesh around the parallel layers (boom); give the air more room or use a finer size there"
        )
        with pytest.raises(meshcommon.AirFailed, match=r"\(boom\); make the cell objects' Mesh Size or the Swept"):
            meshcommon._swept_stages({"swept_add": [], "layer_tags": [1], "swept_tags": [2], "swept_group": "R"}, 3)
    finally:
        gmsh.finalize()
    assert meshcommon.retry_note("air", True) == (
        "Skin Layer: gmsh could not mesh the air around the parallel layers; meshing once more from the start"
    )
    assert meshcommon.retry_note("pyramids", True) == (
        "Skin Layer: gmsh could not optimise the pyramids on the parallel layers' quad faces; meshed without"
    )
    assert meshcommon.retry_note("pyramids", False) == (
        "Swept Body: gmsh could not optimise the pyramids on the swept bodies' quad faces; meshed without"
    )


def test_empty_volume_around_prism_layers_alone():
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("main")
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.addBox(1, 0, 0, 1, 1, 1)
        gmsh.model.occ.fragment([(3, 1)], [(3, 2)])
        gmsh.model.occ.synchronize()
        gmsh.model.addPhysicalGroup(3, [1], 1, name="Bar")
        gmsh.model.addPhysicalGroup(3, [2], 2, name="Air")
        gmsh.model.mesh.generate(2)
        with pytest.raises(meshcommon.AirFailed) as err:
            meshcommon._check_filled([], ["Error: PLC Error"], layers=True)
        assert str(err.value) == (
            "gmsh could not mesh Bar (MAT_ID 1) around the parallel layers (PLC Error); give the air more room or use a"
            " finer size there"
        )
    finally:
        gmsh.finalize()


def test_symmetric_layer_only_retry_note(tmp_path, monkeypatch, capsys):
    # a group job with parallel layers and no swept cell: the retry after a failed air mesh says "parallel layers"
    import mesher
    import meshgroups

    real, calls = meshgroups.mesh, []

    def mesh(job, folder, build, dim):
        calls.append(1)
        if len(calls) == 1:
            raise meshcommon.AirFailed("gmsh could not mesh Air around the parallel layers (overlapping facets)")
        return real(job, folder, build, dim)

    monkeypatch.setattr(meshgroups, "mesh", mesh)
    path = box_group_job(tmp_path)
    with open(path, encoding="utf-8") as fh:
        job = json.load(fh)
    job["symmetric"]["groups"][0]["job"]["skin"] = [
        {"name": "Skin", "mat_ids": [1], "depth": 1.0, "per_depth": 2.0, "layer": 2.0, "quads": True}
    ]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    meshgroups.run(path, mesher.build, 3)
    err = capsys.readouterr().err
    assert "Skin Layer: gmsh could not mesh the air around the parallel layers; meshing once more from the start" in err
    assert "Swept Body" not in err


def bar_section(x0=18.0, x1=22.0):
    """One quad x x0..x1, z -1..1 in the plane y = 0."""
    xyz = np.array([[x0, 0, -1], [x1, 0, -1], [x1, 0, 1], [x0, 0, 1]], float)
    return meshsweep.Section(xyz, np.zeros((0, 3), int), np.array([[0, 1, 2, 3]]), {})


def test_coarse_ring_has_twelve_stations():
    section = bar_section()
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 360.0, "advance": 0.0}
    ((_, rc, length, start),) = meshsweep._chain([piece], np.array([20.0, 0, 0]))
    for size in (1000.0, 60.0, 40.0):  # 1, 2 and 3 steps before
        positions = meshsweep.turned_positions(length, 360.0, size)
        assert len(positions) == 13
        V, cells = meshsweep.sweep(section, meshsweep.stations(piece, positions, rc)[:-1], closed=True)
        assert len(cells[5]) == 12 and (meshsweep._volume(V, cells[5], 5) > 0).all()
        assert meshsweep._flat(V, cells) == 0


def test_coarse_u_bend_is_not_flat():
    section = bar_section()
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 180.0, "advance": 0.0}
    ((_, rc, length, _),) = meshsweep._chain([piece], np.array([20.0, 0, 0]))
    one = meshsweep.stations(piece, meshsweep.graded_positions(length, 1000.0), rc)  # one step: the ends coplanar
    assert meshsweep._flat(*meshsweep.sweep(section, one)) == 1
    positions = meshsweep.turned_positions(length, 180.0, 1000.0)
    assert len(positions) == 7
    V, cells = meshsweep.sweep(section, meshsweep.stations(piece, positions, rc))
    assert (meshsweep._volume(V, cells[5], 5) > 0).all() and meshsweep._flat(V, cells) == 0


def test_turned_positions_station_at_each_cut():
    p = meshsweep.turned_positions(100.0, 90.0, 4.0, cuts=[37.0, 0.0, 100.0])
    assert np.isclose(p, 37.0).any() and p[0] == 0 and p[-1] == 100.0
    assert np.allclose(np.diff(p), 4.0, atol=0.5)
    assert np.allclose(meshsweep.turned_positions(100.0, 90.0, 4.0), meshsweep.graded_positions(100.0, 4.0))


def test_crossings_bisect_a_sample_near_the_plane():
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("crossings")
        vol = gmsh.model.occ.addBox(0, 0, -1, 1, 1, 2.0002)  # the vertical edges' middle samples at z = 1e-4
        gmsh.model.occ.synchronize()
        points = meshsweep._crossings(vol, np.zeros(3), np.array([0, 0, 1.0]), 1e-3)
    finally:
        gmsh.finalize()
    assert len(points) == 4
    assert np.abs(points[:, 2]).max() < 1e-9


def test_sweep_turns_each_element_as_it_faces():
    flat = grid(2, 1)
    quad = flat.quad.copy()
    quad[1] = quad[1][::-1]  # the second quad faces the other way, as gmsh's quad layers may
    section = meshsweep.Section(flat.xyz, flat.tri, quad, {})
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 0.0, "advance": 2.0}
    V, cells = meshsweep.sweep(section, meshsweep.stations(piece, [0, 1, 2]))
    assert (jacobians(V, cells[5], 1, 3, 4) > 0).all() and meshsweep._flat(V, cells) == 0


def test_cuts_on_the_second_turn_of_a_helix():
    # a corner a quarter turn past the first whole turn of a 1.5-turn helix: at 2.5 of its 3 pi radians
    xyz = np.array([[1.0, 0, -0.2], [1.4, 0, -0.2], [1.4, 0, 0.2], [1.0, 0, 0.2]])
    section = meshsweep.Section(xyz, np.zeros((0, 3), int), np.array([[0, 1, 2, 3]]), {})
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 540.0, "advance": 15.0}
    ((_, rc, length, start),) = meshsweep._chain([piece], np.array([1.2, 0, 0]))
    corner = _moved_all(meshsweep.stations(piece, [5 * length / 6], rc), xyz[2])[0]
    cuts = meshsweep._cuts(piece, rc, length, start, section, [corner], 1e-6)
    assert len(cuts) == 1 and np.isclose(cuts[0], 5 * length / 6)  # not at a sixth, the same angle on turn one


def strand_section(rc=1.2, pitch=10.0, r=0.45, n=16):
    """A round strand's section at (rc, 0, 0), in the plane normal to the helix about z there (tilted to the axis),
    and its unit normal and binormal."""
    c = pitch / (2 * np.pi)
    tangent = np.array([0, rc, c]) / np.hypot(rc, c)
    normal, binormal = np.array([-1.0, 0, 0]), np.cross(tangent, [-1.0, 0, 0])
    a = 2 * np.pi * np.arange(n) / n
    xyz = np.vstack([[rc, 0, 0], [rc, 0, 0] + r * (np.cos(a)[:, None] * normal + np.sin(a)[:, None] * binormal)])
    tri = np.array([[0, 1 + k, 1 + (k + 1) % n] for k in range(n)])
    return meshsweep.Section(xyz, tri, np.zeros((0, 4), int), {}), normal, binormal


def test_helix_end_face_corners_are_no_cuts():
    # the end faces' own corners (a seam vertex anywhere on the circle) lie on the end stations: no sliver beside them
    section, normal, binormal = strand_section()
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 432.0, "advance": 12.0}
    chain = meshsweep._chain([piece], np.array([1.2, 0, 0]))
    ((_, rc, length, start),) = chain
    (end,) = meshsweep.stations(piece, [length], rc)
    rim = [np.array([1.2, 0, 0]) + 0.45 * (np.cos(a) * normal + np.sin(a) * binormal) for a in np.linspace(0, 6, 7)]
    corners = rim + [end[:3, :3] @ q + end[:3, 3] for q in rim]
    cuts = meshsweep._cuts(piece, rc, length, start, section, corners, 2.5e-5 * 15)
    assert cuts == []
    at = _moved_all(meshsweep._path(chain, 0.4, [cuts]), np.array([1.2, 0, 0]))
    steps = np.linalg.norm(np.diff(at, axis=0), axis=1)
    assert steps.min() > 0.39 and steps.max() < 0.4  # 38 equal steps: no sliver beside either end


def test_helix_cut_near_an_end_is_merged():
    section, normal, _ = strand_section()
    piece = {"origin": [0, 0, 0], "axis": [0, 0, 1], "angle": 432.0, "advance": 12.0}
    chain = meshsweep._chain([piece], np.array([1.2, 0, 0]))
    ((_, rc, length, start),) = chain
    near = meshsweep.stations(piece, [0.003], rc)[0]
    corner = near[:3, :3] @ (np.array([1.2, 0, 0]) + 0.45 * normal) + near[:3, 3]
    cuts = meshsweep._cuts(piece, rc, length, start, section, [corner], 1e-6)
    assert len(cuts) == 1 and abs(cuts[0] - 0.003) < 1e-9  # found at its station
    at = _moved_all(meshsweep._path(chain, 0.4, [cuts]), np.array([1.2, 0, 0]))
    assert np.linalg.norm(np.diff(at, axis=0), axis=1).min() > 0.3  # merged into the end station


def box_job(folder):
    """A job meshing one box, for meshcommon.run."""
    os.mkdir(folder / "geometry")
    write_box(str(folder / "geometry" / "vol_1.brep"), 0, 0, 0, 1, 1, 1)
    job = {
        "model_name": "Model",
        "mesh_file": str(folder / "pre_geom.msh"),
        "volumes": [{"mat_id": 1, "name": "Box", "file": "geometry/vol_1.brep", "size": 0.5}],
        "surfaces": [],
        "sizes": [],
    }
    (folder / "job.json").write_text(json.dumps(job), encoding="utf-8")
    return str(folder / "job.json")


@pytest.mark.parametrize("failures", [1, 2])
def test_failed_air_mesh_is_tried_once_more(tmp_path, monkeypatch, capsys, failures):
    import mesher  # here: it needs the path above, and only this test runs it in-process

    real, calls = meshcommon.generate, []

    def generate(job, dim):  # gmsh's air mesh beside a swept body fails the first failures times
        calls.append(dim)
        if len(calls) <= failures:
            raise meshcommon.AirFailed("gmsh could not mesh around the swept bodies (overlapping facets)")
        real(job, dim)

    monkeypatch.setattr(meshcommon, "generate", generate)
    path = box_job(tmp_path)
    if failures == 1:
        meshcommon.run(path, mesher.build, 3)
        assert os.path.isfile(tmp_path / "pre_geom.msh")
        err = capsys.readouterr().err  # a plain note: the advice is only for the final failure
        assert (
            "Swept Body: gmsh could not mesh the air around the swept bodies; meshing once more from the start" in err
        )
        assert "overlapping facets" not in err
    else:
        with pytest.raises(meshcommon.AirFailed, match="overlapping facets"):
            meshcommon.run(path, mesher.build, 3)
        assert not os.path.isfile(tmp_path / "pre_geom.msh")
    assert len(calls) == 2


def box_group_job(folder):
    """A job of one Symmetric Group: the box of box_job as its cell, one copy, for meshgroups.run."""
    path = box_job(folder)
    with open(path, encoding="utf-8") as fh:
        cell = json.load(fh)
    group = {
        "name": "Boxes",
        "side": "fixed",
        "job": {"volumes": cell["volumes"], "surfaces": [], "sizes": []},
        "cells": [1],
        "transforms": [[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]],
        "parts": [{"mat_id": 7, "name": "Box"}],
        "rows": [{"cell": 1, "file": None, "parts": [0]}],
    }
    job = {"model_name": "Model", "mesh_file": cell["mesh_file"], "options": {}, "symmetric": {"groups": [group]}}
    (folder / "job.json").write_text(json.dumps(job), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "failures, meshed",
    [(("pyramids",), True), (("air",), True), (("pyramids", "air"), True), (("air", "air"), False)],
)
def test_symmetric_job_is_meshed_again_like_an_ordinary_one(tmp_path, monkeypatch, capsys, failures, meshed):
    # the bounded retry of meshcommon.run (once without the pushed-out pyramids, once more after a failed air mesh)
    import mesher
    import meshgroups

    real, calls = meshgroups.mesh, []

    def mesh(job, folder, build, dim):
        calls.append(job.get("optimize_pyramids"))
        if len(calls) <= len(failures):
            if failures[len(calls) - 1] == "pyramids":
                raise meshcommon.PyramidsFailed("PLC Error")
            raise meshcommon.AirFailed("gmsh could not mesh Air around the swept bodies (overlapping facets)")
        return real(job, folder, build, dim)

    monkeypatch.setattr(meshgroups, "mesh", mesh)
    path = box_group_job(tmp_path)
    if meshed:
        meshgroups.run(path, mesher.build, 3)
        assert os.path.isfile(tmp_path / "pre_geom.msh")
        assert len(calls) == len(failures) + 1
    else:
        with pytest.raises(meshcommon.AirFailed, match="overlapping facets"):
            meshgroups.run(path, mesher.build, 3)
        assert len(calls) == 2
    if "pyramids" in failures:
        assert calls[1:] == [0] * (len(calls) - 1)  # meshed without the pushed-out pyramids from then on
        assert "could not optimise the pyramids" in capsys.readouterr().err


def test_real_faces_of_a_free_face_split_in_the_cell_model(tmp_path):
    # the bar x 0..1, y 0..1, z 0..4 fragmented with a block x 0..0.5, y 1..2: its free face y = 1 is split at x = 0.5,
    # and neither piece is the file's face whole. With no neighbours given, only the fallback makes them real
    (tmp_path / "geometry").mkdir()
    write_box(str(tmp_path / "geometry" / "bar.brep"), 0, 0, 0, 1, 1, 4)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        bar = occ.addBox(0, 0, 0, 1, 1, 4)
        occ.synchronize()
        (top,) = [t for _, t in gmsh.model.getEntities(2) if abs(occ.getCenterOfMass(2, t)[1] - 1) < 1e-9]
        occ.copy([(2, top)])
        occ.remove([(3, bar)], recursive=True)
        occ.synchronize()
        gmsh.write(str(tmp_path / "geometry" / "free_1.brep"))  # the whole face y = 1
        gmsh.clear()
        _, out = occ.fragment([(3, occ.addBox(0, 0, 0, 1, 1, 4))], [(3, occ.addBox(0, 1, 0, 0.5, 1, 4))])
        occ.synchronize()
        vol = out[0][0][1]
        faces = [abs(t) for _, t in gmsh.model.getBoundary([(3, vol)], oriented=False)]
        entry = {"name": "Bar", "free_faces": ["geometry/free_1.brep"]}
        real = meshsweep._real_faces(entry, str(tmp_path), faces, set(), math.sqrt(18))
        on_top = sorted(
            round(occ.getCenterOfMass(2, f)[0], 6) for f in faces if abs(occ.getCenterOfMass(2, f)[1] - 1) < 1e-9
        )
        assert on_top == [0.25, 0.75]  # split in two
        assert sorted(round(occ.getCenterOfMass(2, f)[0], 6) for f in real) == [0.25, 0.75]  # both, and nothing else
    finally:
        gmsh.finalize()


# the structured bar section (write_rect -5, -2, 10 x 4 at section size 2) with SKIN: graded toward its four sides
SKIN_XS = [-5, -4.5, -3.9, -3.18, -2.316, -1.2792, 0, 1.2792, 2.316, 3.18, 3.9, 4.5, 5]
SKIN_YS = [-2, -1.450549, -0.791209, 0, 0.791209, 1.450549, 2]


def assert_nodes(s, xs, ys, z):
    """The section's nodes are exactly the grid of xs by ys in the plane z (to 1e-6)."""
    grid = sorted((x, y, z) for x in xs for y in ys)
    assert np.allclose(sorted(map(tuple, s.xyz.round(6))), grid, rtol=0, atol=1e-6)


def write_listed_rect(path, x, y, z, dx, dy):
    """The rectangle of write_rect with the edges of its wire listed bottom, top, right, left: gmsh's getBoundary
    then lists each curve two before its opposite, as for the profile of a FreeCAD Pad (short, short, long, long)."""
    write_rect(path, x, y, z, dx, dy)
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    k = lines.index("Wi") + 3  # the wire's edges: "+e 0 +e 0 +e 0 +e 0 *"
    edges = lines[k].split()
    assert len(edges) == 9
    pairs = [edges[i : i + 2] for i in (0, 2, 4, 6)]
    lines[k] = " ".join(pairs[0] + pairs[2] + pairs[1] + pairs[3] + ["*"])
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def test_grid_of_a_profile_listed_out_of_order(tmp_path):
    # SW-11 (a bent busbar Pad): its profile lists its curves short, short, long, long; the structured section pairs
    # the true opposite sides, so it is the grid of the same rectangle listed in loop order, node for node
    write_listed_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_rect(str(tmp_path / "ordered.brep"), -5, -2, 3, 10, 4)
    boxes = curve_boxes(tmp_path / "bar.brep")
    assert [round(max(b[3] - b[0], b[4] - b[1])) for b in boxes] == [10, 10, 4, 4]
    skin = {"depth": 2.089806784938892, "per_depth": 2.0, "layer": 3.0}
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=grid_entry("bar.brep", skin=skin, section_size=4.0))
    ordered = section("ordered.brep", [0, 1, 2, 3], tmp_path, e=grid_entry("ordered.brep", skin=skin, section_size=4.0))
    xs = [-5, -4.068554, -2.95082, -1.609538, 0, 1.609538, 2.95082, 4.068554, 5]
    ys = [-2, -1.090909, 0, 1.090909, 2]
    for grid in (s, ordered):
        assert (len(grid.quad), len(grid.tri)) == (32, 0)
        assert_nodes(grid, xs, ys, 3)


def with_section(e, **block):
    """The entry with a "section" block on solid 0, the keys not given empty, as the job writer leaves them."""
    tf = {"structured": False, "corner_files": [], "edges": [], **block.pop("transfinite", {})}
    full = {"sizes": [], "refine": [], "recombine": False, **block, "transfinite": tf}
    return {**e, "solids": [{**e["solids"][0], "section": full}, *e["solids"][1:]]}


def on(s, axis, value):
    """The indexes of the section's nodes with coordinate axis == value."""
    return np.flatnonzero(np.isclose(s.xyz[:, axis], value))


def beside(s, axis, value):
    """(extent along axis, centre) of each element with an edge on the line where coordinate axis == value."""
    out = []
    for cells in (s.tri, s.quad):
        for c in cells:
            if np.isclose(s.xyz[c, axis], value).sum() >= 2:
                out.append((np.abs(s.xyz[c, axis] - value).max(), s.xyz[c].mean(axis=0)))
    return out


def element_edges(s):
    """The element edges as pairs of node indexes, each once."""
    pairs = [
        np.stack([c[:, k], c[:, (k + 1) % c.shape[1]]], axis=1) for c in (s.tri, s.quad) for k in range(c.shape[1])
    ]
    return np.unique(np.sort(np.vstack(pairs), axis=1), axis=0)


L_LOOP = [(0, 0), (10, 0), (10, 3), (3, 3), (3, 10), (0, 10)]


def test_block_with_only_a_skin_is_free(tmp_path):
    """A section with items is meshed as a 2D face is: no automatic grid on its four straight sides."""
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), skin=SKIN))
    assert len(s.tri) > 0 and len(s.quad) == 0
    plain = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None)))
    assert len(plain.quad) == 0 and len(s.tri) > 3 * len(plain.tri) > 0  # graded toward the surface
    # a Transfinite Body and a Recombine on the section give the graded grid
    e = with_section(entry("bar.brep", skin=None), skin=SKIN, transfinite={"structured": True}, recombine=True)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert (len(s.quad), len(s.tri)) == (72, 0)
    assert_nodes(s, SKIN_XS, SKIN_YS, 3)


def test_block_skin_wins_in_the_section(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    e = with_section(entry("bar.brep"), skin={**SKIN, "depth": 0.5}, transfinite={"structured": True})
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    x = np.sort(s.xyz[on(s, 1, -2), 0])
    assert x[0] == pytest.approx(-5) and x[1] - x[0] == pytest.approx(0.25)


def test_mesh_size_on_the_section_face(tmp_path):
    write_polygons(str(tmp_path / "l.brep"), [L_LOOP])
    write_polygons(str(tmp_path / "face.brep"), [L_LOOP])
    plain = section("l.brep", list(range(6)), tmp_path, skin=None)
    sizes = [{"name": "Fine", "size": 0.5, "files": ["face.brep"]}]
    s = section("l.brep", list(range(6)), tmp_path, e=with_section(entry("l.brep", skin=None), sizes=sizes))
    assert len(s.tri) >= 10 * len(plain.tri) > 0


def test_mesh_size_on_a_section_edge(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "edge.brep"), (-5, -2, 3), (5, -2, 3))
    sizes = [{"name": "Fine", "size": 0.5, "files": ["edge.brep"]}]
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), sizes=sizes))
    assert len(s.tri) > 0
    assert len(on(s, 1, -2)) >= 20 and len(on(s, 1, 2)) <= 8


def test_section_model_leaves_the_main_model_its_sizes(tmp_path):
    """gmsh caps every mesh size at the size of the model it last measured: the small section's must not stay."""
    write_rect(str(tmp_path / "wire.brep"), 0, 0, 0, 1, 1)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("main")
        gmsh.model.occ.addBox(0, 0, 0, 100, 100, 100)
        gmsh.model.occ.synchronize()
        meshcommon.apply_size_fields({50.0: {3: [1]}})
        meshsweep.section_mesh(entry("wire.brep", skin=None), 0, [0, 1, 2, 3], str(tmp_path), None, ())
        gmsh.model.mesh.generate(1)
        assert len(gmsh.model.mesh.getElementsByType(1)[0]) == 24  # two on each edge of the box
    finally:
        gmsh.finalize()


def test_section_is_kept_for_the_next_pass_of_the_job(tmp_path):
    """gmsh does not mesh a section with a skin the same way twice, and _join keeps its work only for the same swept
    mesh: the next pass gets the first pass's section, unless what it is made from changed."""
    made = []
    for side in (1, 1, 2):
        if not made or side == 2:
            write_rect(str(tmp_path / "wire.brep"), 0, 0, 0, side, side)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.add("main")
            made.append(meshsweep._section(entry("wire.brep", skin=None), 0, [0, 1, 2, 3], str(tmp_path), None, ()))
        finally:
            gmsh.finalize()
    assert made[0] is made[1] and made[2] is not made[1]
    assert made[1].xyz[:, 0].max() == pytest.approx(1) and made[2].xyz[:, 0].max() == pytest.approx(2)


def test_refine_near_a_section_vertex(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_point(str(tmp_path / "corner.brep"), (-5, -2, 3))
    refine = [
        {
            "name": "Corner",
            "files": ["corner.brep"],
            "whole": [],
            "fine": 0.25,
            "fine_distance": 0.0,
            "coarse": 2.0,
            "growth": 3.0,
            "limit_to": [],
        }
    ]
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), refine=refine))
    (corner,) = np.flatnonzero(np.linalg.norm(s.xyz - [-5, -2, 3], axis=1) < 1e-9)
    pairs = element_edges(s)
    at = pairs[(pairs == corner).any(axis=1)]
    assert np.linalg.norm(s.xyz[at[:, 0]] - s.xyz[at[:, 1]], axis=1).min() < 0.4
    assert len(on(s, 0, 5)) <= 4


def test_transfinite_edges_on_a_free_section(tmp_path):
    write_polygons(str(tmp_path / "l.brep"), [L_LOOP])
    write_line(str(tmp_path / "edge.brep"), (0, 0, 0), (10, 0, 0))  # one of its longest edges
    edges = [{"name": "Seven", "nodes": 7, "distribution": "Uniform", "coef": 1.0, "files": ["edge.brep"]}]
    e = with_section(entry("l.brep", skin=None), transfinite={"edges": edges})
    s = section("l.brep", list(range(6)), tmp_path, e=e)
    assert len(on(s, 1, 0)) == 7


def test_recombine_on_the_section_face(tmp_path):
    write_polygons(str(tmp_path / "l.brep"), [L_LOOP])
    e = with_section(entry("l.brep", skin=None, recombine=False), recombine=True)
    s = section("l.brep", list(range(6)), tmp_path, e=e)
    assert len(s.tri) == 0 and len(s.quad) > 0


def test_wire_with_a_section_skin(tmp_path, capsys):
    """The section's Skin Layer makes quad rows only when its layers checkbox says so, as a 2D Skin Layer does."""
    meshcommon._noted.clear()
    write_disc(tmp_path / "wire.brep", 3)
    rows = with_section(entry("wire.brep", skin=None), skin={**SKIN, "quads": True})
    s = section("wire.brep", [0], tmp_path, e=rows)
    plain = section("wire.brep", [0], tmp_path, skin={**SKIN, "quads": True})  # a ring's whole-body skin: the same
    assert (len(s.quad), len(s.tri)) == (len(plain.quad), len(plain.tri)) and len(s.quad) > 0
    graded = with_section(entry("wire.brep", skin=None), skin={**SKIN, "quads": False})
    s = section("wire.brep", [0], tmp_path, e=graded)
    bare = section("wire.brep", [0], tmp_path, e=with_section(entry("wire.brep", skin=None), recombine=False))
    assert len(s.quad) == 0 and len(s.tri) > 2 * len(bare.tri) > 0  # graded triangles
    assert "so prisms" not in capsys.readouterr().err  # nothing was asked for that the shape refused


def test_section_without_items_is_free_triangles(tmp_path):
    """Nothing chooses a grid or quad rows from the shape: without a block a bar and a wire are triangles at the
    section size, exactly as with an empty block."""
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_disc(tmp_path / "wire.brep", 3)
    for profile, real in (("bar.brep", [0, 1, 2, 3]), ("wire.brep", [0])):
        s = section(profile, real, tmp_path, skin=None)
        assert len(s.quad) == 0 and len(s.tri) > 0
        same = section(profile, real, tmp_path, e=with_section(entry(profile, skin=None)))
        assert np.array_equal(s.tri, same.tri) and np.allclose(s.xyz, same.xyz, rtol=0, atol=1e-9)


def test_whole_body_recombine_without_items(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, skin=None, recombine=True)
    assert len(s.quad) > 0


def test_entry_skin_follows_its_checkbox(tmp_path, capsys):
    """The whole-body skin of a closed ring (entry["skin"]): quad rows only with "quads", as a section Skin Layer."""
    write_disc(tmp_path / "wire.brep", 3)
    plain = section("wire.brep", [0], tmp_path, skin=None)
    rows = section("wire.brep", [0], tmp_path, skin={**SKIN, "quads": True})
    assert len(rows.quad) > 0 and len(rows.tri) > 0
    for skin in (SKIN, {**SKIN, "quads": False}):
        s = section("wire.brep", [0], tmp_path, skin=skin)
        assert len(s.quad) == 0 and len(s.tri) > len(plain.tri)
    assert "so prisms" not in capsys.readouterr().err


# the texts of the notes of a cornered section that gets no quad-layer ring, by reason (meshsweep.RING_REASONS)
REASONS = {
    "curve": "has a spline or an ellipse in its outline",
    "sharp": "has corners that meet in one point",
    "radius": "has a rounded corner smaller than the layer depth",
    "deep": "is too thin for the layer depth",
    "cut": "is cut at less than 30° to its surface",
    "steps": "has a first layer higher than the layer depth",
    "faces": "is split into several faces by its picks",
    "fit": "got no clean quad layers at its corners",
    "cell": "is a cell object's, where quad layers at corners are not made yet",
}


def ring_note(reason):
    return f"NOTE: Swept Body Bar: the cross-section of MAT_ID 7 {REASONS[reason]}; graded triangles, so prisms"


def test_entry_skin_on_sharp_corners(tmp_path, capsys):
    """A bar is no grid because it has four sides: graded triangles, and the note only when rows were asked for."""
    meshcommon._noted.clear()
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, skin=SKIN)
    assert len(s.quad) == 0 and "so prisms" not in capsys.readouterr().err
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, skin={**SKIN, "quads": True})
    note = ring_note("deep")
    assert len(s.quad) == 0 and note in capsys.readouterr().err


def test_section_skin_rows_asked_for_on_sharp_corners(tmp_path, capsys):
    meshcommon._noted.clear()
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    note = ring_note("deep")
    e = with_section(entry("bar.brep", skin=None), skin={**SKIN, "quads": False})
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert len(s.quad) == 0 and note not in capsys.readouterr().err
    e = with_section(entry("bar.brep", skin=None), skin={**SKIN, "quads": True})
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert len(s.quad) == 0 and note in capsys.readouterr().err


def test_section_skin_rows_deeper_than_the_outline_curves(tmp_path, capsys):
    """Quad rows asked for on a round wire with a layer deeper than its radius: the note gives that reason and the
    two lengths, not sharp corners."""
    meshcommon._noted.clear()
    write_disc(tmp_path / "wire.brep", 3)
    e = with_section(entry("wire.brep", skin=None), skin={**SKIN, "layer": 4.0, "quads": True})
    s = section("wire.brep", [0], tmp_path, e=e)
    err = capsys.readouterr().err
    note = (
        "NOTE: Swept Body Bar: the quad rows of MAT_ID 7 would be 4 mm deep, and the outline of its cross-section"
        " curves with a radius of about 3 mm; graded triangles, so prisms. A layer shallower than that radius gets"
        " the quad rows"
    )
    assert len(s.quad) == 0 and note in err and "sharp corners" not in err


def test_a_pick_that_splits_a_real_curve(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    long = [k for k, box in enumerate(curve_boxes(tmp_path / "bar.brep")) if np.isclose(box[1], box[4])]  # y = -2, 2
    write_line(str(tmp_path / "half.brep"), (-5, -2, 3), (0, -2, 3))
    sizes = [{"name": "Half", "size": 2.0, "files": ["half.brep"]}]
    asked = {**SKIN, "quads": True}  # quad rows asked for
    s = section("bar.brep", long, tmp_path, e=with_section(entry("bar.brep", skin=None), sizes=sizes, skin=asked))
    for y in (-2, 2):  # the real sides: 0.5 from the side along its whole length, on both halves of y = -2
        rows = beside(s, 1, y)
        assert {float(np.sign(c[0])) for _, c in rows} == {-1.0, 1.0}
        assert all(h == pytest.approx(0.5, rel=0.25) for h, _ in rows)
    # no skin from the cut sides: with them the skinned outline has corners, which turn the quad rows into graded
    # triangles (0 quads, measured); the skin's 0.5 steps alone cannot tell, as this bar is fine everywhere
    assert len(s.quad) > 0


def test_a_pick_off_the_section(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "far.brep"), (-5, -2, 53), (5, -2, 53))
    sizes = [{"name": "Fine", "size": 0.5, "files": ["far.brep"]}]
    with pytest.raises(meshcommon.JobError) as err:
        section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), sizes=sizes))
    assert "mesh size Fine: " in str(err.value) and "did not merge with the section" in str(err.value)


def test_section_is_the_2d_mesh(tmp_path):
    write_polygons(str(tmp_path / "l.brep"), [L_LOOP])
    write_line(str(tmp_path / "edge.brep"), (0, 0, 0), (10, 0, 0))
    sizes = [{"name": "Fine", "size": 0.5, "files": ["edge.brep"]}]
    s = section("l.brep", list(range(6)), tmp_path, e=with_section(entry("l.brep", skin=None), sizes=sizes))
    job = {
        "dimension": "2D",
        "model_name": "Model",
        "mesh_file": str(tmp_path / "pre_geom2D.msh"),
        "bodies": [{"mat_id": 7, "name": "Bar", "file": "l.brep", "size": 2.0}],
        "sizes": sizes,
    }
    (tmp_path / "job.json").write_text(json.dumps(job), encoding="utf-8")
    r = subprocess.run([sys.executable, MESHER2D, str(tmp_path / "job.json")], capture_output=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(tmp_path / "pre_geom2D.msh"))
        nodes = len(gmsh.model.mesh.getNodes()[0])
        tris = len(gmsh.model.mesh.getElementsByType(2)[0])
    finally:
        gmsh.finalize()
    assert (len(s.tri), len(s.xyz)) == (tris, nodes)


def test_scaled_scales_the_section_sizes():
    e = with_section(entry("bar.brep"), sizes=[{"name": "F", "size": 1.0, "files": []}])
    out = meshsweep.scaled(e, {"Mesh.MeshSizeFactor": 0.5})
    assert out["solids"][0]["section"]["sizes"][0]["size"] == 0.5
    assert e["solids"][0]["section"]["sizes"][0]["size"] == 1.0


def write_rounded(path, x, y, dx, dy, r):
    """A rectangle in z = 0 with its corners rounded to radius r: four lines and four quarter arcs."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addRectangle(x, y, 0, dx, dy, roundedRadius=r)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def count_edges(name, nodes, files, distribution="Uniform", coef=1.0):
    return {"name": name, "nodes": nodes, "distribution": distribution, "coef": coef, "files": files}


def tidy(s):
    """Every node is used by an element and no two nodes have the same coordinates."""
    used = np.unique(np.concatenate([s.tri.ravel(), s.quad.ravel()]))
    assert np.array_equal(used, np.arange(len(s.xyz)))
    assert len(np.unique(s.xyz.round(9), axis=0)) == len(s.xyz)


def test_a_pick_partly_off_the_section(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "part.brep"), (-10, -2, 3), (0, -2, 3))
    sizes = [{"name": "Part", "size": 0.5, "files": ["part.brep"]}]
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), sizes=sizes))
    tidy(s)
    assert s.xyz[:, 0].min() == pytest.approx(-5)


def test_a_pick_that_splits_the_face(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "across.brep"), (0, -6, 3), (0, 6, 3))
    sizes = [{"name": "Across", "size": 0.5, "files": ["across.brep"]}]
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), sizes=sizes))
    tidy(s)
    assert len(on(s, 0, 0)) >= 8 and np.abs(s.xyz[:, 1]).max() == pytest.approx(2)


def test_a_four_sided_section_with_items_is_free(tmp_path):
    """Nothing but a Transfinite Body makes a section with items a grid: counts, Recombine and a skin are as in 2D."""
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "edge.brep"), (-5, -2, 3), (5, -2, 3))
    rows = {"edges": [count_edges("Nine", 9, ["edge.brep"])]}
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), transfinite=rows))
    assert len(s.tri) > 0 and len(s.quad) == 0 and len(on(s, 1, -2)) == 9
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), recombine=True))
    assert len(s.tri) == 0 and len(s.quad) > 0
    grid = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep"), recombine=True))
    structured = len(SKIN_XS) * len(SKIN_YS)  # the nodes of the structured section with this skin
    assert len(grid.tri) == 0 and len(grid.xyz) != structured  # the 2D skin under Recombine, not the grid


def test_a_free_skinned_bar_has_sharp_corners(tmp_path, capsys):
    meshcommon._noted.clear()
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "edge.brep"), (-5, -2, 3), (5, -2, 3))
    sizes = [{"name": "Fine", "size": 0.5, "files": ["edge.brep"]}]
    note = ring_note("deep")
    rows = entry("bar.brep", skin={**SKIN, "quads": True})  # quad rows asked for
    section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(rows, sizes=sizes))
    assert note in capsys.readouterr().err
    meshcommon._noted.clear()
    section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(rows, sizes=sizes, recombine=True))
    assert "so prisms" not in capsys.readouterr().err


def test_structured_bar_is_todays_grid(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    e = with_section(entry("bar.brep", skin=SKIN), transfinite={"structured": True}, recombine=True)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert (len(s.quad), len(s.tri)) == (72, 0)
    assert_nodes(s, SKIN_XS, SKIN_YS, 3)


def test_structured_section_follows_recombine(tmp_path):
    """A Transfinite Body alone on the section gives structured triangles, as on a 2D face; quads with a Recombine on
    the section or on the whole body."""
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    xs, ys = [-5, -3, -1, 1, 3, 5], [-2, 0, 2]  # 5 x 2 cells at the section size 2
    tf = {"structured": True}
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), transfinite=tf))
    assert (len(s.quad), len(s.tri)) == (0, 2 * 10)
    assert_nodes(s, xs, ys, 3)  # the nodes of the grid
    on_section = with_section(entry("bar.brep", skin=None), transfinite=tf, recombine=True)
    on_body = with_section(entry("bar.brep", skin=None, recombine=True), transfinite=tf)
    for e in (on_section, on_body):
        s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
        assert (len(s.quad), len(s.tri)) == (10, 0)
        assert_nodes(s, xs, ys, 3)


def nine_on_the_bottom(tmp_path, skin=None, **row):
    """The bar's structured, recombined section with a Transfinite Edges row of 9 nodes on its side y = -2."""
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "edge.brep"), (-5, -2, 3), (5, -2, 3))
    edges = [count_edges("Nine", 9, ["edge.brep"], **row)]
    e = with_section(entry("bar.brep", skin=skin), transfinite={"edges": edges, "structured": True}, recombine=True)
    return section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)


def test_fixed_side_is_copied_by_the_opposite_side(tmp_path):
    s = nine_on_the_bottom(tmp_path)
    bottom, top = (np.sort(s.xyz[on(s, 1, y), 0]) for y in (-2, 2))
    assert len(bottom) == len(top) == 9
    assert np.allclose(bottom, top, rtol=0, atol=1e-9)
    assert len(s.tri) == 0


def test_fixed_side_with_a_skin(tmp_path):
    s = nine_on_the_bottom(tmp_path, skin=SKIN)
    for y in (-2, 2):
        x = np.sort(s.xyz[on(s, 1, y), 0])
        assert len(x) == 9 and np.allclose(np.diff(x), 1.25)
    for x in (-5, 5):  # the short sides, graded toward y = -2 and y = 2; their layers meet
        d = np.diff(np.sort(s.xyz[on(s, 0, x), 1]))
        assert d[0] == pytest.approx(0.5, rel=0.25) and d[-1] == pytest.approx(d[0])
        assert d[0] < d.max()


def test_bump_on_a_section_edge(tmp_path):
    s = nine_on_the_bottom(tmp_path, distribution="Bump", coef=0.25)
    bottom, top = (np.sort(s.xyz[on(s, 1, y), 0]) for y in (-2, 2))
    d = np.diff(bottom)
    assert len(bottom) == 9 and d[0] == pytest.approx(d.min()) and d[-1] == pytest.approx(d.min())
    assert d[0] < d[len(d) // 2]
    assert np.allclose(bottom, top, rtol=0, atol=1e-9)


def test_two_fixed_sides_that_differ(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "bottom.brep"), (-5, -2, 3), (5, -2, 3))
    write_line(str(tmp_path / "top.brep"), (-5, 2, 3), (5, 2, 3))
    edges = [count_edges("Nine", 9, ["bottom.brep"]), count_edges("Seven", 7, ["top.brep"])]
    e = with_section(entry("bar.brep", skin=None), transfinite={"edges": edges, "structured": True})
    with pytest.raises(meshcommon.JobError) as err:
        section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert "they must match" in str(err.value)


ROUNDED_CORNERS = [(-4, -2), (4, -2), (4, 2), (-4, 2)]  # the ends of the bottom and top lines
ROUNDED_JOINTS = ROUNDED_CORNERS + [(5, -1), (5, 1), (-5, 1), (-5, -1)]


def rounded(tmp_path, skin=None, corners=ROUNDED_CORNERS, bottom=None):
    """The section of a rounded rectangle 10 x 4 (r 1) structured with the corners, recombined; bottom: the nodes of a Transfinite
    Edges row on its bottom line (y = -2), or none."""
    write_rounded(tmp_path / "round.brep", -5, -2, 10, 4, 1)
    files = []
    for k, (x, y) in enumerate(corners):
        write_point(str(tmp_path / f"corner{k}.brep"), (x, y, 0))
        files.append(f"corner{k}.brep")
    edges = []
    if bottom:
        write_line(str(tmp_path / "bottom.brep"), (-4, -2, 0), (4, -2, 0))
        edges = [count_edges("Bottom", bottom, ["bottom.brep"])]
    tf = {"structured": True, "corner_files": files, "edges": edges}
    e = with_section(entry("round.brep", skin=skin), transfinite=tf, recombine=True)
    return section("round.brep", list(range(8)), tmp_path, e=e)


def first_along_arc(s, corner, centre):
    """The arc length (radius 1) from corner to the nearest node on the quarter arc about centre that starts there."""
    u = np.array([*corner, 0.0]) - [*centre, 0.0]
    v = s.xyz - [*centre, 0.0]
    on = np.isclose(np.linalg.norm(v, axis=1), 1)
    angle = np.arccos(np.clip(v[on] @ u, -1, 1))
    return angle[(angle > 1e-9) & (angle <= np.pi / 2 + 1e-9)].min()


def test_rounded_rectangle_with_corners(tmp_path):
    s = rounded(tmp_path)
    assert len(s.tri) == 0 and len(s.quad) > 0
    for x, y in ROUNDED_JOINTS:
        assert np.linalg.norm(s.xyz - [x, y, 0], axis=1).min() < 1e-9


def test_rounded_rectangle_with_corners_and_a_skin(tmp_path):
    """The first step along each side from each corner is depth / per_depth, by arc length along the chains (spec 4.3).
    The first row of cells at the middle of y = +-2 is then 0.1125 thick (measured), not 0.5: the arcs carry it."""
    s = rounded(tmp_path, skin=SKIN)
    assert len(s.tri) == 0 and len(s.quad) > 0
    for y in (-2, 2):  # the bottom and top sides
        d = np.diff(np.sort(s.xyz[on(s, 1, y), 0]))
        assert d[0] == pytest.approx(0.5, abs=1e-6) and d[-1] == pytest.approx(0.5, abs=1e-6)
    for x, y in ROUNDED_CORNERS:  # the side chains (5.14) start with arcs; layers meet as on the bar's short sides
        assert first_along_arc(s, (x, y), (x, y / 2)) == pytest.approx(0.5, rel=0.25)


ROUNDED_CHAIN_CORNERS = [(-4, -2), (4, -2), (5, 1), (-5, 1)]  # the top side: arc, top line, arc


def test_a_chain_copies_a_fixed_side(tmp_path):
    s = rounded(tmp_path, corners=ROUNDED_CHAIN_CORNERS, bottom=9)
    assert len(s.tri) == 0
    for x, y in ROUNDED_JOINTS:
        assert np.linalg.norm(s.xyz - [x, y, 0], axis=1).min() < 1e-9
    assert len(on(s, 1, -2)) == 9
    p = s.xyz
    arcs = [np.isclose(np.linalg.norm(p[:, :2] - [cx, 1], axis=1), 1) & (p[:, 0] * cx >= 16) for cx in (-4, 4)]
    top = np.isclose(p[:, 1], 2) | ((arcs[0] | arcs[1]) & (p[:, 1] >= 1 - 1e-9))
    assert top.sum() == 9


def test_a_chain_opposite_too_few_elements(tmp_path):
    with pytest.raises(meshcommon.JobError) as err:
        rounded(tmp_path, corners=ROUNDED_CHAIN_CORNERS, bottom=2)
    assert str(err.value) == (
        "Swept Body Bar: the section's side opposite Transfinite Edges Bottom is made of 3 curves and needs at least 3"
        " elements; it has 1"
    )


def test_items_that_do_nothing_in_a_structured_section(tmp_path, capsys):
    meshcommon._noted.clear()
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_point(str(tmp_path / "corner.brep"), (-5, -2, 3))
    write_line(str(tmp_path / "edge.brep"), (-5, -2, 3), (5, -2, 3))
    sizes = [
        {"name": "AtCorner", "size": 0.5, "files": ["corner.brep"]},
        {"name": "OnEdge", "size": 0.5, "files": ["edge.brep"]},
    ]
    refine = [
        {
            "name": "Near",
            "files": ["corner.brep"],
            "whole": [],
            "fine": 0.25,
            "fine_distance": 0.0,
            "coarse": 2.0,
            "growth": 3.0,
            "limit_to": [],
        }
    ]
    tf = {"structured": True}
    e = with_section(entry("bar.brep", skin=None), sizes=sizes, refine=refine, transfinite=tf, recombine=True)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert len(s.tri) == 0
    err = capsys.readouterr().err
    for kind, item in (("Mesh Size", "AtCorner"), ("Refine Near", "Near")):
        assert f"NOTE: Swept Body Bar: the section is structured; {kind} {item} does nothing in it." in err
    assert "OnEdge does nothing" not in err


def test_structured_l_without_corners(tmp_path):
    write_polygons(str(tmp_path / "l.brep"), [L_LOOP])
    e = with_section(entry("l.brep", skin=None), transfinite={"structured": True})
    with pytest.raises(meshcommon.JobError) as err:
        section("l.brep", list(range(6)), tmp_path, e=e)
    assert "it needs 3 or 4" in str(err.value)


def test_four_sided_block_with_a_mesh_size_is_free(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_line(str(tmp_path / "edge.brep"), (-5, -2, 3), (5, -2, 3))
    sizes = [{"name": "Fine", "size": 0.5, "files": ["edge.brep"]}]
    free = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), sizes=sizes))
    assert len(free.tri) > 0
    e = with_section(entry("bar.brep", skin=None), sizes=sizes, transfinite={"structured": True}, recombine=True)
    grid = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert len(grid.tri) == 0


def test_mesh_size_on_the_face_of_a_four_sided_section(tmp_path):
    """Free triangles at that size, as on a 2D face; with a Transfinite Body the grid at that size, of triangles, and
    of quads with a Recombine too."""
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_rect(str(tmp_path / "face.brep"), -5, -2, 3, 10, 4)
    sizes = [{"name": "Fine", "size": 0.5, "files": ["face.brep"]}]
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("bar.brep", skin=None), sizes=sizes))
    assert len(s.quad) == 0 and len(s.tri) > 200
    assert (len(on(s, 1, -2)) - 1, len(on(s, 0, -5)) - 1) == (20, 8)
    e = with_section(entry("bar.brep", skin=None), sizes=sizes, transfinite={"structured": True})
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert (len(s.quad), len(s.tri)) == (0, 2 * 20 * 8)
    assert (len(on(s, 1, -2)) - 1, len(on(s, 0, -5)) - 1) == (20, 8)
    e = with_section(entry("bar.brep", skin=None), sizes=sizes, transfinite={"structured": True}, recombine=True)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert (len(s.quad), len(s.tri)) == (20 * 8, 0)
    assert (len(on(s, 1, -2)) - 1, len(on(s, 0, -5)) - 1) == (20, 8)


def write_arc(path, centre, r, a0, a1):
    """An arc of radius r about centre in its plane z, from angle a0 to a1 (radians)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addCircle(*centre, r, angle1=a0, angle2=a1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def test_a_count_on_part_of_a_chain_side(tmp_path):
    write_arc(tmp_path / "arc.brep", (4, -1, 0), 1, -math.pi / 2, 0)  # the arc from (4, -2) to (5, -1)
    write_rounded(tmp_path / "round.brep", -5, -2, 10, 4, 1)
    files = []
    for k, (x, y) in enumerate(ROUNDED_CORNERS):
        write_point(str(tmp_path / f"corner{k}.brep"), (x, y, 0))
        files.append(f"corner{k}.brep")
    tf = {"structured": True, "corner_files": files, "edges": [count_edges("Arc", 5, ["arc.brep"])]}
    e = with_section(entry("round.brep", skin=None), transfinite=tf)
    with pytest.raises(meshcommon.JobError) as err:
        section("round.brep", list(range(8)), tmp_path, e=e)
    assert str(err.value) == (
        "Swept Body Bar: Transfinite Edges Arc counts only part of a side of the structured section; count every curve"
        " of that side, or none of them"
    )


def write_quarter_disc(path, r):
    """The quarter disc of radius r in z = 0, x >= 0, y >= 0: two radii and an arc."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        o, a, b = occ.addPoint(0, 0, 0), occ.addPoint(r, 0, 0), occ.addPoint(0, r, 0)
        loop = occ.addCurveLoop([occ.addLine(o, a), occ.addCircleArc(a, o, b), occ.addLine(b, o)])
        occ.addPlaneSurface([loop])
        occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def test_three_corner_structured_section(tmp_path):
    write_quarter_disc(tmp_path / "quarter.brep", 4)
    files = []
    for k, p in enumerate([(0, 0, 0), (4, 0, 0), (0, 4, 0)]):
        write_point(str(tmp_path / f"corner{k}.brep"), p)
        files.append(f"corner{k}.brep")
    write_line(str(tmp_path / "radius.brep"), (0, 0, 0), (4, 0, 0))
    tf = {"structured": True, "corner_files": files, "edges": [count_edges("Radius", 7, ["radius.brep"])]}
    s = section("quarter.brep", [1], tmp_path, e=with_section(entry("quarter.brep", skin=None), transfinite=tf))
    tidy(s)
    along_x = s.xyz[on(s, 1, 0)]
    along_y = s.xyz[on(s, 0, 0)]
    assert len(along_x[along_x[:, 0] >= -1e-9]) == 7
    assert len(along_y[along_y[:, 1] >= -1e-9]) == len(along_x)


ROUND = {"depth": 0.5, "per_depth": 2.0, "layer": 3.0, "quads": True}  # δ 0.5, first layer 0.25, 3 δ deep


def round_section(tmp_path, along=None, r=5, **options):
    """The section of a round wire of radius r (section size 2) with the quad rows of ROUND and "along" (no key when
    None)."""
    write_disc(tmp_path / "wire.brep", r)
    skin = ROUND if along is None else {**ROUND, "along": along}
    return section("wire.brep", [0], tmp_path, skin=skin, **options)


def same(a, b):
    """Two sections with as many nodes and elements and the same quads (or, without quads, the same triangles) on the
    same points, whatever their numbering. With quad rows gmsh numbers the nodes differently from run to run, and the
    triangles of the core next to the rows come in one of two layouts (measured: 40 nodes moved, the counts kept)."""

    def elements(cells, xyz):
        return sorted(tuple(sorted(map(tuple, xyz[c]))) for c in cells)

    counts = (len(a.xyz), len(a.tri), len(a.quad)) == (len(b.xyz), len(b.tri), len(b.quad))
    cells = (a.quad, b.quad) if len(a.quad) else (a.tri, b.tri)
    return counts and elements(cells[0], a.xyz.round(6)) == elements(cells[1], b.xyz.round(6))


def assert_like_section(s, today, long):
    """A section re-meshed without the size along the surface against today's (along 0) and the long size's: as many
    quad rows as today, and its quads and its triangles as assert_like_today asks."""
    assert quad_rows(s) == quad_rows(today) > 0
    assert_like_today(len(s.quad), len(today.quad), len(long.quad))
    assert_like_today(len(s.tri), len(today.tri), len(long.tri))


def quad_rows(s):
    """The number of quad rows of a round section around the origin: the distinct radii of its quads' nodes, less one."""
    return len(np.unique(np.hypot(*s.xyz[np.unique(s.quad)][:, :2].T).round(6))) - 1


def worst(s):
    """The lowest minSICN of the section's elements."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("worst")
        tag = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addNodes(2, tag, list(range(1, len(s.xyz) + 1)), s.xyz.ravel().tolist())
        for etype, cells in ((2, s.tri), (3, s.quad)):
            if len(cells):
                gmsh.model.mesh.addElementsByType(tag, etype, [], (cells + 1).ravel().tolist())
        elements = gmsh.model.mesh.getElements(2, tag)[1]
        return min(min(gmsh.model.mesh.getElementQualities(list(e), "minSICN")) for e in elements if len(e))
    finally:
        gmsh.finalize()


def test_section_along_fewer_quads_same_rows(tmp_path, capsys):
    """A round section with quad rows and a size along the surface of 1 (four times the first layer height): the same
    rows, each with fewer quads, none inverted; no note."""
    meshcommon._noted.clear()
    today = round_section(tmp_path, 0)
    s = round_section(tmp_path, 1)
    assert quad_rows(s) == quad_rows(today) > 0
    assert len(s.quad) / quad_rows(s) < 0.5 * len(today.quad) / quad_rows(today)
    assert len(s.tri) < len(today.tri) and worst(s) > 0
    assert "NOTE" not in capsys.readouterr().err


def test_section_along_clamped_to_section_size(tmp_path):
    assert same(round_section(tmp_path, 50), round_section(tmp_path, 2))


def test_section_along_facets_a_tight_outline(tmp_path, capsys):
    meshcommon._noted.clear()
    round_section(tmp_path, 2, r=3)
    note = (
        "NOTE: Swept Body Bar: MAT_ID 7: the size along the surface (2 mm) is more than half the tightest radius of its"
        " surface (3 mm); the surface will look faceted"
    )
    assert note in capsys.readouterr().err


def test_section_along_missing_is_today(tmp_path):
    today = round_section(tmp_path)
    assert same(round_section(tmp_path, 0), today)
    below = round_section(tmp_path, 0.25)  # not above the first layer height
    assert same(below, today)


def test_section_along_ignored_when_structured(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s, plain = (
        section("bar.brep", [0, 1, 2, 3], tmp_path, e=grid_entry("bar.brep", skin={**SKIN, "quads": True, "along": a}))
        for a in (1.5, 0)
    )
    assert same(s, plain) and len(s.quad) > 0


def test_section_along_cornered_is_today(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s, plain = (section("bar.brep", [0, 1, 2, 3], tmp_path, skin={**SKIN, "quads": True, "along": a}) for a in (1.5, 0))
    assert same(s, plain) and len(s.quad) == 0 and len(s.tri) > 0


REMESHED = (
    "NOTE: Swept Body Bar: the section of MAT_ID 7 got no clean quad rows with the size along the surface; meshed"
    " again without it"
)


def test_section_remeshed_without_along_on_failure(tmp_path, monkeypatch, capsys):
    """The check after meshing fails once: the section is meshed again on the spot with today's field."""
    meshcommon._noted.clear()
    today, long = round_section(tmp_path, 0), round_section(tmp_path, 1)
    real, calls = meshsweep._clean_rows, []
    monkeypatch.setattr(meshsweep, "_clean_rows", lambda faces: bool(calls.append(1)) or len(calls) > 1 and real(faces))
    s = round_section(tmp_path, 1)
    assert len(calls) == 1 and REMESHED in capsys.readouterr().err
    assert_like_section(s, today, long)


def test_section_remeshed_without_along_when_gmsh_fails(tmp_path, monkeypatch, capsys):
    """gmsh raises while making the quad rows with the size along the surface: the same path, once."""
    meshcommon._noted.clear()
    today, long = round_section(tmp_path, 0), round_section(tmp_path, 1)
    real, calls = meshsweep.mesh_with_fallback, []

    def failing(dim, along=None):
        calls.append(along)
        if along:
            raise meshcommon.AlongFailed(along)
        return real(dim, along)

    monkeypatch.setattr(meshsweep, "mesh_with_fallback", failing)
    s = round_section(tmp_path, 1)
    assert calls == [{7: "Bar"}, None] and REMESHED in capsys.readouterr().err
    assert_like_section(s, today, long)


def test_section_along_facet_note_not_kept_after_a_remesh(tmp_path, monkeypatch, capsys):
    """A tight outline whose check fails once: the section is meshed again without the long size, so it is not faceted
    and gets no faceting note."""
    meshcommon._noted.clear()
    real, calls = meshsweep._clean_rows, []
    monkeypatch.setattr(meshsweep, "_clean_rows", lambda *a: bool(calls.append(1)) or len(calls) > 1 and real(*a))
    round_section(tmp_path, 2, r=3)
    err = capsys.readouterr().err
    assert REMESHED in err and "faceted" not in err


def test_section_along_fragmented_by_a_pick_keeps_it(tmp_path, capsys):
    """A Mesh Size face r 2 inside the section r 5 splits it into a core and a ring: only the ring touches the real
    outline, so only it needs the quad rows; the long size stays."""
    meshcommon._noted.clear()
    write_disc(tmp_path / "wire.brep", 5)
    write_disc(tmp_path / "core.brep", 2)
    sizes = [{"name": "Core", "size": 2.0, "files": ["core.brep"]}]

    def fragmented(along):
        e = with_section(entry("wire.brep", skin={**ROUND, "along": along}), sizes=sizes)
        return section("wire.brep", [0], tmp_path, e=e)

    today = fragmented(0)
    s = fragmented(1)
    assert REMESHED not in capsys.readouterr().err
    assert quad_rows(s) == quad_rows(today) > 0
    assert len(s.quad) < len(today.quad) and worst(s) > 0


# WIDE: the bar 10 x 40 in z = 3; its quad layers 0.5, 0.6, 0.72, 0.864 (SKIN, ratio 1.2) scaled to the 3 mm depth
LAYERS = np.array([0, 0.5, 1.1, 1.82, 2.684]) * 3 / 2.684
RING = {**SKIN, "quads": True}


def write_wide(path, spline=False):
    (write_spline_rect if spline else write_rect)(str(path), -5, -20, 3, 10, 40)


def wide_depth(xyz):
    """How far the points (n x 3) lie inside the outline of WIDE."""
    return np.min([xyz[:, 0] + 5, 5 - xyz[:, 0], xyz[:, 1] + 20, 20 - xyz[:, 1]], axis=0)


def write_outline(path, edges):
    """One BREP holding the plane face in z = 0 bounded by edges: (x, y) pairs joined by lines, (start, centre, end)
    circular arcs, or ("spline", points) B-splines through those control points."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        points = {}

        def point(p):
            if p not in points:
                points[p] = occ.addPoint(p[0], p[1], 0)
            return points[p]

        curves = []
        for e in edges:
            if e[0] == "spline":
                curves.append(occ.addBSpline([point(p) for p in e[1]], degree=2))
            elif len(e) == 2:
                curves.append(occ.addLine(point(e[0]), point(e[1])))
            else:
                curves.append(occ.addCircleArc(point(e[0]), occ.addPoint(*e[1], 0), point(e[2])))
        occ.addPlaneSurface([occ.addCurveLoop(curves)])
        occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


# NOTCH: about 20 x 12, two sharp corners at the bottom, one inward corner where the bottom steps up by 2, and the two
# top corners rounded with a radius of 4 (above the 3 mm layer depth)
NOTCH = [
    ((0, 0), (10, 0)),
    ((10, 0), (10, 2)),
    ((10, 2), (20, 2)),
    ((20, 2), (20, 8)),
    ((20, 8), (16, 8), (16, 12)),
    ((16, 12), (4, 12)),
    ((4, 12), (4, 8), (0, 8)),
    ((0, 8), (0, 0)),
]
# SPLINE: WIDE in z = 0 with its top side a curved B-spline (a parabola, no circle)
SPLINE = [((-5, -20), (5, -20)), ((5, -20), (5, 20)), ("spline", [(5, 20), (0, 22), (-5, 20)]), ((-5, 20), (-5, -20))]
WEDGE_TOP = (40, 40 * math.tan(math.radians(20)))  # WEDGE: a triangle with a corner of 20° at the origin


def test_cornered_section_gets_the_ring(tmp_path, capsys):
    """Quad rows asked for on a bar with corners: the quad-layer ring, quads within the layer depth of the outline and
    triangles inside it; across the ring the layers of ring_steps. A straight B-spline side is a line."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    assert len(s.quad) > 0 and len(s.tri) > 0
    assert wide_depth(s.xyz[np.unique(s.quad)]).max() <= 3 + 1e-6
    assert wide_depth(s.xyz[s.tri].mean(axis=1)).min() >= 3 - 1e-6
    quad_nodes = np.unique(s.quad)
    mid = quad_nodes[np.isclose(s.xyz[quad_nodes, 1], 0, atol=1e-6) & (s.xyz[quad_nodes, 0] < 0)]
    assert np.allclose(np.unique((s.xyz[mid, 0] + 5).round(6)), LAYERS, rtol=0, atol=1e-6)
    tidy(s)
    assert "NOTE" not in capsys.readouterr().err
    write_wide(tmp_path / "spline.brep", spline=True)
    splined = section("spline.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    assert (len(splined.quad), len(splined.tri)) == (len(s.quad), len(s.tri))
    assert "NOTE" not in capsys.readouterr().err


def wide_mid_layers(s):
    """The distances from WIDE's left side of the quads' nodes at mid height, left of the middle."""
    quad_nodes = np.unique(s.quad)
    mid = quad_nodes[np.isclose(s.xyz[quad_nodes, 1], 0, atol=1e-6) & (s.xyz[quad_nodes, 0] < 0)]
    return np.unique((s.xyz[mid, 0] + 5).round(6))


def test_cornered_section_smoothing_keeps_the_layers(tmp_path, capsys):
    """The user's Smoothing Steps (10) do not move the ring's layers: the same steps as with the default."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("main")
        e, smooth = entry("wide.brep", skin=RING), {"Mesh.Smoothing": 10}
        s = meshsweep.section_mesh(e, 0, [0, 1, 2, 3], str(tmp_path), smooth)
    finally:
        gmsh.finalize()
    assert len(s.quad) > 0
    assert np.allclose(wide_mid_layers(s), LAYERS, rtol=0, atol=1e-6)
    tidy(s)
    assert "NOTE" not in capsys.readouterr().err


def test_cornered_section_with_a_cut_side(tmp_path, capsys):
    """HALF: the bottom side of WIDE is a cut. No quad row along it: the ring's three pieces end on it, their end lines
    on it with the layers' steps within 3 mm of its ends, triangles between them."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    cut = next(k for k, box in enumerate(curve_boxes(tmp_path / "wide.brep")) if np.isclose(box[4], -20))
    s = section("wide.brep", [k for k in range(4) if k != cut], tmp_path, skin=RING)
    assert len(s.quad) > 0 and len(s.tri) > 0
    depth = np.min([s.xyz[:, 0] + 5, 5 - s.xyz[:, 0], 20 - s.xyz[:, 1]], axis=0)  # from the real sides only
    assert depth[np.unique(s.quad)].max() <= 3 + 1e-6
    rows = beside(s, 1, -20)
    quads = {tuple(c.round(6)) for c in s.xyz[s.quad].mean(axis=1)}
    near = [abs(c[0]) >= 2 - 1e-6 for _, c in rows if tuple(c.round(6)) in quads]
    assert near and all(near)  # the quads beside the cut lie within 3 mm of its ends
    x = np.sort(s.xyz[on(s, 1, -20), 0])
    assert np.allclose(x[x <= -2 + 1e-6] + 5, LAYERS, rtol=0, atol=1e-6)
    assert np.allclose(5 - x[x >= 2 - 1e-6][::-1], LAYERS, rtol=0, atol=1e-6)
    tidy(s)
    assert "NOTE" not in capsys.readouterr().err


def test_cornered_section_with_arcs(tmp_path, capsys):
    """NOTCH: the ring with arc pieces, their inset arcs of radius 4 - 3 about the fillets' centres; no element turned
    over."""
    meshcommon._noted.clear()
    write_outline(tmp_path / "notch.brep", NOTCH)
    s = section("notch.brep", list(range(len(NOTCH))), tmp_path, skin=RING)
    assert len(s.quad) > 0 and len(s.tri) > 0
    quad_xy = s.xyz[np.unique(s.quad)][:, :2]
    for centre in ((16, 8), (4, 8)):
        assert np.isclose(np.linalg.norm(quad_xy - centre, axis=1), 1, rtol=0, atol=1e-6).sum() >= 3
    tidy(s)

    def area(cells):  # signed, in the plane z = 0
        p = s.xyz[cells][:, :, :2]
        q = np.roll(p, -1, axis=1)
        return 0.5 * (p[:, :, 0] * q[:, :, 1] - q[:, :, 0] * p[:, :, 1]).sum(axis=1)

    areas = np.concatenate([area(s.quad), area(s.tri)])
    assert (areas * np.sign(areas[0]) > 0).all()
    assert "NOTE" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "outline, reason",
    [
        ([((-5, -2), (5, -2)), ((5, -2), (5, 2)), ((5, 2), (-5, 2)), ((-5, 2), (-5, -2))], "deep"),  # THIN: 10 x 4
        (SPLINE, "curve"),
    ],
)
def test_cornered_section_refusals(tmp_path, capsys, outline, reason):
    meshcommon._noted.clear()
    write_outline(tmp_path / "profile.brep", outline)
    s = section("profile.brep", list(range(len(outline))), tmp_path, skin=RING)
    assert len(s.quad) == 0 and len(s.tri) > 0
    assert ring_note(reason) in capsys.readouterr().err


def test_sharp_cornered_section_gets_the_ring(tmp_path, capsys):
    """WEDGE: a corner of 20° keeps its quad layers, mitred as any corner; skewed there, but no element turned over."""
    meshcommon._noted.clear()
    outline = [((0, 0), (40, 0)), ((40, 0), WEDGE_TOP), (WEDGE_TOP, (0, 0))]
    write_outline(tmp_path / "wedge.brep", outline)
    s = section("wedge.brep", [0, 1, 2], tmp_path, skin=RING)
    assert len(s.quad) > 0 and len(s.tri) > 0
    tip = s.xyz[np.unique(s.quad)][:, :2]
    assert np.isclose(np.hypot(tip[:, 0] - 3 / math.tan(math.radians(10)), tip[:, 1] - 3), 0, atol=1e-6).any()  # mitre
    tidy(s)

    def area(cells):  # signed, in the plane z = 0
        p = s.xyz[cells][:, :, :2]
        q = np.roll(p, -1, axis=1)
        return 0.5 * (p[:, :, 0] * q[:, :, 1] - q[:, :, 0] * p[:, :, 1]).sum(axis=1)

    areas = np.concatenate([area(s.quad), area(s.tri)])
    assert (areas * np.sign(areas[0]) > 0).all()
    assert "NOTE" not in capsys.readouterr().err


def test_every_ring_reason_has_a_note():
    """Every reason skinring raises a RingError with (read from its source) has a note text in RING_REASONS."""
    with open(meshsweep.skinring.__file__, encoding="utf-8") as fh:
        reasons = set(re.findall(r'RingError\("(\w+)"', fh.read()))
    assert reasons and reasons <= set(meshsweep.RING_REASONS)


def test_cornered_section_unknown_ring_reason_is_fit(tmp_path, monkeypatch, capsys):
    """A RingError with a reason RING_REASONS does not know: graded triangles with the note "fit"; the job goes on."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")

    def refused(*args):
        raise meshsweep.skinring.RingError("unheard", "")

    monkeypatch.setattr(meshsweep.skinring, "build", refused)
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    err = capsys.readouterr().err
    assert len(s.quad) == 0 and len(s.tri) > 0
    assert ring_note("fit") in err and err.count("NOTE") == 1


def test_cornered_section_first_layer_too_high(tmp_path, capsys):
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin={"depth": 4.0, "per_depth": 1.0, "layer": 0.5, "quads": True})
    assert len(s.quad) == 0 and ring_note("steps") in capsys.readouterr().err


def test_cornered_section_of_a_cell_keeps_triangles(tmp_path, capsys):
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    e = entry("wide.brep", skin=RING)
    e["free_faces"] = []
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert len(s.quad) == 0 and ring_note("cell") in capsys.readouterr().err


def test_smooth_and_recombined_sections_are_untouched(tmp_path, monkeypatch):
    def refused(*args):
        raise AssertionError("no ring here")

    monkeypatch.setattr(meshsweep.skinring, "build", refused)
    write_disc(tmp_path / "wire.brep", 5)
    s = section("wire.brep", [0], tmp_path, skin=RING)
    assert len(s.quad) > 0 and len(s.tri) > 0
    write_wide(tmp_path / "wide.brep")
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING, recombine=True)
    assert len(s.quad) > 0 and len(s.tri) == 0


def left_piece(s, cells):
    """The cells of WIDE's section whose centres lie nearer its left side (x = -5) than any other side."""
    c = s.xyz[cells].mean(axis=1)
    return cells[(c[:, 0] + 5 < np.min([5 - c[:, 0], c[:, 1] + 20, 20 - c[:, 1]], axis=0))]


def test_cornered_section_with_a_size_along_the_surface(tmp_path, capsys):
    """WIDE with a size along the surface of 2: 20 quads along each 40 mm side (between its mitres), the same layers
    across the ring, fewer quads than without it; no note."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    today = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin={**RING, "along": 2.0})
    assert len(on(s, 0, -5)) == math.ceil(40 / 2) + 1
    assert len(left_piece(s, s.quad)) == 20 * (len(LAYERS) - 1)
    quad_nodes = np.unique(s.quad)
    mid = quad_nodes[np.isclose(s.xyz[quad_nodes, 1], 0, atol=1e-6) & (s.xyz[quad_nodes, 0] < 0)]
    assert np.allclose(np.unique((s.xyz[mid, 0] + 5).round(6)), LAYERS, rtol=0, atol=1e-6)
    assert 0 < len(s.quad) < len(today.quad) and worst(s) > 0
    tidy(s)
    assert "NOTE" not in capsys.readouterr().err


def test_cornered_section_with_a_count_on_a_side(tmp_path, capsys):
    """WIDE with a Transfinite Edges count of 11 nodes on its left side: 10 quads along it in each of the 4 layers."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    write_line(str(tmp_path / "edge.brep"), (-5, -20, 3), (-5, 20, 3))
    e = with_section(entry("wide.brep", skin=RING), transfinite={"edges": [count_edges("Eleven", 11, ["edge.brep"])]})
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, e=e)
    assert len(on(s, 0, -5)) == 11
    assert len(left_piece(s, s.quad)) == 10 * (len(LAYERS) - 1)
    tidy(s)
    assert "NOTE" not in capsys.readouterr().err


CUT_STEPS = "Swept Body Bar: MAT_ID 7: the layers' steps are used on the cut where a Transfinite Edges item is set"


@pytest.mark.parametrize("clean", [True, False])
def test_cornered_section_count_on_the_cut(tmp_path, monkeypatch, capsys, clean):
    """HALF with a Transfinite Edges count on its cut: the ring's end lines on it take the layers' steps, noted once as
    the Swept Body's. Rows that are not clean refuse the ring: then only the note "fit", none about the steps."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    write_line(str(tmp_path / "edge.brep"), (-5, -20, 3), (5, -20, 3))
    cut = next(k for k, box in enumerate(curve_boxes(tmp_path / "wide.brep")) if np.isclose(box[4], -20))
    e = with_section(entry("wide.brep", skin=RING), transfinite={"edges": [count_edges("Eleven", 11, ["edge.brep"])]})
    if not clean:
        monkeypatch.setattr(meshsweep, "_clean_rows", lambda faces: False)
    s = section("wide.brep", [k for k in range(4) if k != cut], tmp_path, e=e)
    err = capsys.readouterr().err
    assert "Skin Layer" not in err
    if clean:
        assert len(s.quad) > 0 and CUT_STEPS in err and err.count("the layers' steps") == 1
    else:
        assert len(s.quad) == 0 and ring_note("fit") in err and "the layers' steps" not in err


def test_cornered_section_split_at_points(tmp_path, capsys):
    """WIDE with its left side split in the middle (section_mesh's points): the two halves are one side of the ring,
    with quads on both."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    s = section("wide.brep", list(range(5)), tmp_path, skin=RING, points=[(-5, 0, 3)])
    left = s.xyz[left_piece(s, s.quad)].mean(axis=1)
    assert (left[:, 1] < 0).any() and (left[:, 1] > 0).any()
    assert wide_depth(s.xyz[np.unique(s.quad)]).max() <= 3 + 1e-6
    tidy(s)
    assert "NOTE" not in capsys.readouterr().err


@pytest.mark.parametrize("pick", ["point", "edge"])
def test_cornered_section_with_a_mesh_size_pick(tmp_path, capsys, pick):
    """WIDE with a Mesh Size of 0.5 on a point in the middle of its left side or on its right side: still the ring,
    its quads within the layer depth; no note."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    if pick == "point":
        write_point(str(tmp_path / "pick.brep"), (-5, 0, 3))
    else:
        write_line(str(tmp_path / "pick.brep"), (5, -20, 3), (5, 20, 3))
    sizes = [{"name": "Fine", "size": 0.5, "files": ["pick.brep"]}]
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, e=with_section(entry("wide.brep", skin=RING), sizes=sizes))
    assert len(s.quad) > 0 and len(s.tri) > 0
    assert wide_depth(s.xyz[np.unique(s.quad)]).max() <= 3 + 1e-6
    tidy(s)
    assert "NOTE" not in capsys.readouterr().err


def test_cornered_section_with_a_hole(tmp_path, capsys):
    """A 30 x 30 square with a 10 x 10 square hole, every side real: quads along the outer outline and around the hole,
    all within the layer depth of one of them; the elements fill the face; no note."""
    meshcommon._noted.clear()
    write_polygons(
        str(tmp_path / "holed.brep"), [[(0, 0), (30, 0), (30, 30), (0, 30)], [(10, 10), (20, 10), (20, 20), (10, 20)]]
    )
    s = section("holed.brep", list(range(8)), tmp_path, skin=RING)
    assert len(s.quad) > 0 and len(s.tri) > 0
    xy = s.xyz[np.unique(s.quad)][:, :2]
    outer = np.min([xy[:, 0], 30 - xy[:, 0], xy[:, 1], 30 - xy[:, 1]], axis=0)
    hole = np.max([np.abs(xy[:, 0] - 15), np.abs(xy[:, 1] - 15)], axis=0) - 5  # from the hole's sides, outside it
    assert (outer <= 3 + 1e-6).any() and (hole <= 3 + 1e-6).any()
    assert (np.minimum(outer, hole) <= 3 + 1e-6).all()

    def area(cells):
        p = s.xyz[cells][:, :, :2]
        q = np.roll(p, -1, axis=1)
        return np.abs(0.5 * (p[:, :, 0] * q[:, :, 1] - q[:, :, 0] * p[:, :, 1]).sum(axis=1)).sum()

    assert area(s.quad) + area(s.tri) == pytest.approx(30 * 30 - 10 * 10, rel=1e-9)
    tidy(s)
    assert "NOTE" not in capsys.readouterr().err


def test_cornered_section_ring_that_fails_is_rebuilt(tmp_path, monkeypatch, capsys):
    """A ring that does not fit the split section: meshed again from its profile without the ring, as a ring refused
    before the split is (nothing of the ring's curves left), with the one note "fit"."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    with monkeypatch.context() as patch:
        patch.setattr(meshsweep, "apply_rings", lambda *a, **k: ({}, {7: "Bar"}))
        s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    assert len(s.quad) == 0 and len(s.tri) > 0
    err = capsys.readouterr().err
    assert ring_note("fit") in err and err.count("NOTE") == 1

    def refused(*args):
        raise meshsweep.skinring.RingError("deep", "")

    monkeypatch.setattr(meshsweep.skinring, "build", refused)
    plain = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    assert (len(s.xyz), len(s.tri)) == (len(plain.xyz), len(plain.tri))


def test_cornered_section_misfit_has_one_note(tmp_path, monkeypatch, capsys):
    """apply_rings finds no piece of the ring: the Swept Body's note, not apply_rings' own."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    monkeypatch.setattr(meshcommon, "_ring_piece", lambda *a: None)
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    err = capsys.readouterr().err
    assert len(s.quad) == 0 and ring_note("fit") in err and err.count("NOTE") == 1


def test_cornered_section_unclean_rows_first_drop_the_long_size(tmp_path, monkeypatch, capsys):
    """The ring's pieces are not clean with the size along the surface: the section is meshed again with the ring and
    without that size."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    real, calls = meshsweep._clean_rows, []

    def clean_after_the_first(faces):
        calls.append(1)
        return len(calls) > 1 and real(faces)

    monkeypatch.setattr(meshsweep, "_clean_rows", clean_after_the_first)
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin={**RING, "along": 2.0})
    err = capsys.readouterr().err
    assert len(s.quad) > 0 and len(calls) == 2
    assert REMESHED in err and err.count("NOTE") == 1
    assert len(on(s, 0, -5)) == 40 / 0.5 + 1  # the first layer height along the surface
    tidy(s)


@pytest.mark.parametrize("along", [{"along": 2.0}, {}])
def test_cornered_section_rows_never_clean(tmp_path, monkeypatch, capsys, along):
    """The ring's pieces are never clean: with the size along the surface, meshed again with the ring without it
    (RingAlongFailed), then from the profile without the ring (RingRefused); without it, straight to the latter.
    Either way graded triangles and the one note "fit", not the note of the size along the surface."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    calls = []

    def never_clean(faces):
        calls.append(1)
        return False

    monkeypatch.setattr(meshsweep, "_clean_rows", never_clean)
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin={**RING, **along})
    err = capsys.readouterr().err
    assert len(s.quad) == 0 and len(s.tri) > 0 and len(calls) == (2 if along else 1)
    assert ring_note("fit") in err and err.count("NOTE") == 1 and REMESHED not in err


def raise_once(monkeypatch, name):
    """meshsweep.<name> raises on its first call, then is the real one again; returns the list of its calls."""
    real, calls = getattr(meshsweep, name), []

    def failing(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise Exception("boom")
        return real(*args, **kwargs)

    monkeypatch.setattr(meshsweep, name, failing)
    return calls


@pytest.mark.parametrize("name", ["mesh_with_fallback", "apply_transfinite"])
def test_cornered_section_error_after_the_split(tmp_path, monkeypatch, capsys, name):
    """gmsh, or a step between the ring's split and the mesh, raises on a ringed section: meshed again from its
    profile without the ring, with the one note "fit"; the job does not fail."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    calls = raise_once(monkeypatch, name)
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    err = capsys.readouterr().err
    assert len(s.quad) == 0 and len(s.tri) > 0 and len(calls) == 2
    assert ring_note("fit") in err and err.count("NOTE") == 1


def test_cornered_section_error_before_the_split(tmp_path, monkeypatch, capsys):
    """skinring.build raises an error that is no RingError: the section is not split yet, so graded triangles on the
    spot with the one note "fit"; the job goes on. An interrupt still stops it."""
    meshcommon._noted.clear()
    write_wide(tmp_path / "wide.brep")
    error = ZeroDivisionError

    def failing(*args):
        raise error("boom")

    monkeypatch.setattr(meshsweep.skinring, "build", failing)
    s = section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)
    err = capsys.readouterr().err
    assert len(s.quad) == 0 and len(s.tri) > 0
    assert ring_note("fit") in err and err.count("NOTE") == 1
    error = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        section("wide.brep", [0, 1, 2, 3], tmp_path, skin=RING)


def test_error_in_a_section_without_the_ring_is_raised(tmp_path, monkeypatch):
    """The same error in a section that gets no ring (no quad rows asked for) fails as before."""
    write_wide(tmp_path / "wide.brep")
    raise_once(monkeypatch, "apply_transfinite")
    with pytest.raises(Exception, match="boom"):
        section("wide.brep", [0, 1, 2, 3], tmp_path)
