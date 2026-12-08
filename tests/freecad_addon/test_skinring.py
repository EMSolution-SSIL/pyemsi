"""The quad-layer ring of a 2D outline with corners (skinring.py, plain geometry: no FreeCAD, no gmsh).
Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_skinring.py"""

import dataclasses
import math

import pytest
from pytest import approx

from emsolution import skinring
from emsolution.skinring import Seg


def poly(points, layer=True):
    """A closed loop of lines through points (body on the left when they run counter-clockwise)."""
    n = len(points)
    pts = [(float(x), float(y)) for x, y in points]
    return [Seg("line", pts[i], pts[(i + 1) % n], layer=layer) for i in range(n)]


def cut(loop, *indices):
    """The loop with the segments at indices made cuts."""
    return [dataclasses.replace(s, layer=False) if i in indices else s for i, s in enumerate(loop)]


def rounded(w, h, r):
    """Counter-clockwise rectangle w x h centred on the origin, its corners rounded with radius r."""
    a, b = w / 2, h / 2
    pts = [(a - r, -b), (a, -b + r), (a, b - r), (a - r, b), (-a + r, b), (-a, b - r), (-a, -b + r), (-a + r, -b)]
    cs = [(a - r, -b + r), None, (a - r, b - r), None, (-a + r, b - r), None, (-a + r, -b + r), None]
    return [
        Seg("arc", pts[i], pts[(i + 1) % 8], centre=c) if c else Seg("line", pts[i], pts[(i + 1) % 8])
        for i, c in enumerate(cs)
    ]


def flat(x):
    """Nested tuples of numbers as one flat list."""
    return [v for item in x for v in flat(item)] if isinstance(x, (tuple, list)) else [x]


def convex(corners):
    """The four corners form a convex quad of positive area, counter-clockwise."""
    turns = [
        (corners[(k + 1) % 4][0] - corners[k][0]) * (corners[(k + 2) % 4][1] - corners[(k + 1) % 4][1])
        - (corners[(k + 1) % 4][1] - corners[k][1]) * (corners[(k + 2) % 4][0] - corners[(k + 1) % 4][0])
        for k in range(4)
    ]
    return all(t > 1e-9 for t in turns)


def on_line(p, a, b):
    """p lies on the segment a-b."""
    cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
    s = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / math.dist(a, b) ** 2
    return abs(cross) < 1e-9 and -1e-9 <= s <= 1 + 1e-9


def sweep(seg):
    """Angle swept by an arc, in degrees."""
    a0 = math.atan2(seg.start[1] - seg.centre[1], seg.start[0] - seg.centre[0])
    a1 = math.atan2(seg.end[1] - seg.centre[1], seg.end[0] - seg.centre[0])
    return math.degrees((a1 - a0 if seg.ccw else a0 - a1) % (2 * math.pi))


def reason(loops, depth):
    with pytest.raises(skinring.RingError) as err:
        skinring.build(loops, depth)
    return err.value.reason


def test_bar():
    ring = skinring.build([poly([(-20, -5), (20, -5), (20, 5), (-20, 5)])], 3.0)
    assert len(ring.pieces) == 4 and len(ring.ends) == 4
    assert flat(ring.pieces[0].corners) == approx(flat(((-20, -5), (20, -5), (17, -2), (-17, -2))))
    want = [((-20, -5), (-17, -2)), ((20, -5), (17, -2)), ((20, 5), (17, 2)), ((-20, 5), (-17, 2))]
    assert flat(sorted(ring.ends)) == approx(flat(sorted(want)))
    assert [p.inner for p in ring.pieces] == list(ring.inner)


def test_l_shape_inside_corner():
    ring = skinring.build([poly([(0, 0), (30, 0), (30, 10), (10, 10), (10, 30), (0, 30)])], 3.0)
    assert len(ring.pieces) == 6
    assert flat(ring.pieces[2].inner.end) == approx([7, 7])
    assert flat(ring.pieces[3].inner.start) == approx([7, 7])
    assert any(flat(e) == approx([10, 10, 7, 7]) for e in ring.ends)


def test_hexagon_and_trapezoid():
    hexagon = [(10 * math.cos(math.radians(60 * k)), 10 * math.sin(math.radians(60 * k))) for k in range(6)]
    trapezoid = [(-10, 0), (10, 0), (6, 8), (-6, 8)]
    for points, count in ((hexagon, 6), (trapezoid, 4)):
        ring = skinring.build([poly(points)], 2.0)
        assert len(ring.pieces) == count
        assert all(convex(p.corners) for p in ring.pieces)


def test_rounded_bar_tangent_joints():
    ring = skinring.build([rounded(40, 12, 4)], 3.0)
    assert len(ring.pieces) == 8
    arc = ring.pieces[0]
    assert arc.outer.kind == "arc" and arc.inner.kind == "arc"
    assert math.dist(arc.inner.start, arc.inner.centre) == approx(1)
    assert math.dist(arc.inner.end, arc.inner.centre) == approx(1)
    assert any(flat(e) == approx([16, -6, 16, -3]) for e in ring.ends)
    assert len(ring.ends) == 8


def test_line_into_arc_at_a_corner():
    # the cap of a circle of radius 10 above the chord y = 5: the arc spans 30 to 150 degrees
    x = 10 * math.cos(math.radians(30))
    loop = [Seg("line", (-x, 5.0), (x, 5.0)), Seg("arc", (x, 5.0), (-x, 5.0), centre=(0.0, 0.0))]
    ring = skinring.build([loop], 1.0)
    assert len(ring.pieces) == 2
    q = ring.pieces[0].inner.end
    assert q[1] == approx(6)  # on the offset chord
    assert math.hypot(*q) == approx(9)  # on the offset circle
    assert q[0] == approx(math.sqrt(81 - 36))


def test_long_arc_is_split():
    # a circle of radius 10 cut by the chord y = -10 sin 10 deg: the arc spans 200 degrees
    a0, a1 = math.radians(-10), math.radians(190)
    p, q = (10 * math.cos(a0), 10 * math.sin(a0)), (10 * math.cos(a1), 10 * math.sin(a1))
    ring = skinring.build([[Seg("line", q, p), Seg("arc", p, q, centre=(0.0, 0.0))]], 1.0)
    arcs = [piece.outer for piece in ring.pieces if piece.outer.kind == "arc"]
    assert len(arcs) >= 2
    assert all(sweep(a) <= 120 + 1e-9 for a in arcs)
    assert sum(sweep(a) for a in arcs) == approx(200)
    assert flat(arcs[0].start) == approx(flat(p)) and flat(arcs[-1].end) == approx(flat(q))


def test_half_bar_on_a_cut():
    ring = skinring.build([cut(poly([(0, -5), (20, -5), (20, 5), (0, 5)]), 3)], 3.0)
    assert len(ring.pieces) == 3
    assert flat(ring.pieces[0].corners) == approx(flat(((0, -5), (20, -5), (17, -2), (0, -2))))
    assert flat(ring.pieces[2].corners) == approx(flat(((20, 5), (0, 5), (0, 2), (17, 2))))
    assert flat(sorted(ring.ends)) == approx(flat(sorted([((20, -5), (17, -2)), ((20, 5), (17, 2))])))


def test_quarter_bar_two_cuts():
    ring = skinring.build([cut(poly([(0, 0), (20, 0), (20, 5), (0, 5)]), 0, 3)], 3.0)
    assert len(ring.pieces) == 2
    assert flat(ring.pieces[0].corners) == approx(flat(((20, 0), (20, 5), (17, 2), (17, 0))))
    assert flat(ring.pieces[1].corners) == approx(flat(((20, 5), (0, 5), (0, 2), (17, 2))))
    assert len(ring.ends) == 1 and flat(ring.ends[0]) == approx([20, 5, 17, 2])


def test_slanted_cut_60_degrees():
    x = 10 / math.tan(math.radians(60))
    loop = cut(poly([(0, -5), (20, -5), (20, 5), (x, 5)]), 3)
    ring = skinring.build([loop], 3.0)
    assert len(ring.pieces) == 3
    assert on_line(ring.pieces[0].inner.start, (x, 5), (0, -5))
    assert on_line(ring.pieces[2].inner.end, (x, 5), (0, -5))
    assert len(ring.ends) == 2


def test_hole_gets_its_own_ring():
    outer = poly([(-20, -20), (20, -20), (20, 20), (-20, 20)])
    hole = poly([(-5, -5), (-5, 5), (5, 5), (5, -5)])  # clockwise: the body on its left
    ring = skinring.build([outer, hole], 3.0)
    assert len(ring.pieces) == 8 and len(ring.ends) == 8
    inset = sorted(p for seg in ring.inner[4:] for p in (seg.start, seg.end))
    assert flat(sorted(set(inset))) == approx(flat([(-8, -8), (-8, 8), (8, -8), (8, 8)]))
    assert flat(sorted({p for seg in ring.inner[:4] for p in (seg.start, seg.end)})) == approx(
        flat([(-17, -17), (-17, 17), (17, -17), (17, 17)])
    )


def test_sharp_corner_keeps_its_layers():
    ring = skinring.build([poly([(0, 0), (30, 0), (5, 12)])], 1.0)  # about 26 degrees at (30, 0)
    assert len(ring.pieces) == 3 and all(convex(p.corners) for p in ring.pieces)


@pytest.mark.parametrize("apex", [30, 29, 20, 10, 5, 3])
def test_corner_is_mitred_however_sharp(apex):
    h = math.radians(apex / 2)
    ring = skinring.build(
        [poly([(0, 0), (100 * math.cos(h), -100 * math.sin(h)), (100 * math.cos(h), 100 * math.sin(h))])], 1.0
    )
    assert len(ring.pieces) == 3 and all(convex(p.corners) for p in ring.pieces)
    tip, inset = ring.ends[0]  # the mitre at the apex: along the bisector, 1 / sin(apex / 2) long
    assert tip == (0, 0) and flat(inset) == approx([1 / math.sin(h), 0], abs=1e-9)


def test_sharp_wedge_too_slender_for_the_mitre_is_deep():
    h = math.radians(5 / 2)  # 5 degrees, 100 long: the largest circle in it has a radius of 4.2
    wedge = [poly([(0, 0), (100 * math.cos(h), -100 * math.sin(h)), (100 * math.cos(h), 100 * math.sin(h))])]
    assert len(skinring.build(wedge, 4.0).pieces) == 3
    assert reason(wedge, 4.5) == "deep"


def test_refuses_deep_bar():
    assert reason([poly([(-20, -2), (20, -2), (20, 2), (-20, 2)])], 3.0) == "deep"


def test_refuses_deep_between_hole_and_outline():
    outer = poly([(-20, -20), (20, -20), (20, 20), (-20, 20)])
    hole = poly([(5, -5), (5, 5), (15, 5), (15, -5)])  # 5 mm from the right side
    assert reason([outer, hole], 3.0) == "deep"
    assert len(skinring.build([outer, hole], 2.0).pieces) == 8


def test_refuses_inward_arc_smaller_than_depth():
    assert reason([rounded(40, 12, 2)], 3.0) == "radius"


def test_refuses_shallow_cut():
    x = 10 / math.tan(math.radians(20))
    assert reason([cut(poly([(0, -5), (40, -5), (40, 5), (x, 5)]), 3)], 1.0) == "cut"


def dented_bar(gap):
    """Bar 40 wide from y = 0 up, its top dented by a clockwise arc of radius 20 sweeping 55 degrees (11 samples of
    5 degrees: the dent's lowest point is not a sample). With depth 2 the dent's inset (radius 22) clears the bottom's
    inset y = 2 by gap (negative: crosses it)."""
    h = math.radians(27.5)
    rise, w = 20 * math.cos(h), 20 * math.sin(h)
    top = 2 + gap + 22 - rise
    cx, cy = 3.0, top + rise
    return [
        Seg("line", (-20.0, 0.0), (20.0, 0.0)),
        Seg("line", (20.0, 0.0), (20.0, top)),
        Seg("line", (20.0, top), (cx + w, top)),
        Seg("arc", (cx + w, top), (cx - w, top), centre=(cx, cy), ccw=False),
        Seg("line", (cx - w, top), (-20.0, top)),
        Seg("line", (-20.0, top), (-20.0, 0.0)),
    ]


def test_refuses_dent_whose_inset_crosses_between_samples():
    # crosses by 0.01, less than the inset arc's sagitta between samples (22 (1 - cos 2.5 deg) = 0.021)
    assert reason([dented_bar(-0.01)], 2.0) == "deep"


def test_accepts_dent_just_clear():
    ring = skinring.build([dented_bar(0.03)], 2.0)
    assert len(ring.pieces) == 6


def test_arc_curving_away_from_the_body():
    # a rectangle with a clockwise semicircular notch in its top: inset radius r + depth
    loop = [
        Seg("line", (0.0, 0.0), (30.0, 0.0)),
        Seg("line", (30.0, 0.0), (30.0, 10.0)),
        Seg("line", (30.0, 10.0), (20.0, 10.0)),
        Seg("arc", (20.0, 10.0), (10.0, 10.0), centre=(15.0, 10.0), ccw=False),
        Seg("line", (10.0, 10.0), (0.0, 10.0)),
        Seg("line", (0.0, 10.0), (0.0, 0.0)),
    ]
    ring = skinring.build([loop], 1.5)
    assert len(ring.pieces) == 7  # the 180 degree notch is split in two
    arcs = [p.inner for p in ring.pieces if p.inner.kind == "arc"]
    assert len(arcs) == 2 and all(not a.ccw for a in arcs)
    assert all(math.dist(a.start, a.centre) == approx(6.5) and math.dist(a.end, a.centre) == approx(6.5) for a in arcs)
    assert all(convex(p.corners) for p in ring.pieces if p.outer.kind == "line")


def test_refuses_cut_at_a_reflex_angle():
    # the cut leaves the bottom side turning right by 90 degrees: the inset cannot end on it
    loop = cut(poly([(0, 0), (10, 0), (10, -10), (20, -10), (20, 10), (0, 10)]), 1)
    assert reason([loop], 1.0) == "cut"


def test_radius_boundary():
    r = 4.0
    below = r - 0.5e-6 * r  # r - depth = 0.5e-6 r: no inset
    above = r - 2e-6 * r  # r - depth = 2e-6 r: an inset exists (too short to be a piece)
    assert reason([rounded(40, 12, r)], below) == "radius"
    try:
        skinring.build([rounded(40, 12, r)], above)
    except skinring.RingError as err:
        assert err.reason != "radius"
    assert len(skinring.build([rounded(40, 12, r)], 3.9).pieces) == 8


def test_refuses_coincident_joints():
    # two triangles touching at the origin, as one loop: four layer curves meet there
    assert reason([poly([(0, 0), (10, -5), (10, 5), (0, 0), (-10, 5), (-10, -5)])], 1.0) == "sharp"


def test_cut_that_is_an_arc():
    # a quarter disc of radius 10 whose arc is a cut: the insets of the two radii end on that circle
    loop = [Seg("line", (0.0, 0.0), (10.0, 0.0)), Seg("arc", (10.0, 0.0), (0.0, 10.0), centre=(0.0, 0.0), layer=False)]
    loop.append(Seg("line", (0.0, 10.0), (0.0, 0.0)))
    ring = skinring.build([loop], 1.0)
    assert len(ring.pieces) == 2 and len(ring.ends) == 1
    end, start = ring.pieces[0].inner.end, ring.pieces[1].inner.start
    assert math.hypot(*end) == approx(10) and end[1] == approx(1)
    assert math.hypot(*start) == approx(10) and start[0] == approx(1)


def test_no_layer_segment_gives_empty_ring():
    ring = skinring.build([poly([(0, 0), (10, 0), (10, 5), (0, 5)], layer=False)], 1.0)
    assert ring.pieces == () and ring.inner == () and ring.ends == ()


def test_refuses_zero_length_segment():
    # a repeated point: a line of length 0 between two corners
    assert reason([poly([(0, 0), (40, 0), (40, 10), (40, 10), (0, 10)])], 3.0) == "sharp"


def sector(r0, r1, half):
    """An annular sector about the origin between the radii r0 < r1, from -half to +half degrees."""
    a = math.radians(half)

    def p(r, s):
        return (r * math.cos(s * a), r * math.sin(s * a))

    return [
        Seg("line", p(r0, -1), p(r1, -1)),
        Seg("arc", p(r1, -1), p(r1, 1), centre=(0.0, 0.0)),
        Seg("line", p(r1, 1), p(r0, 1)),
        Seg("arc", p(r0, 1), p(r0, -1), centre=(0.0, 0.0), ccw=False),
    ]


def test_large_radius_arc_is_not_taken_for_thin():
    # 20 mm thick sectors: an arc's sagitta between 5 degree samples (0.0019 r) once exceeded the layer depth
    for r1, depth in ((100, 3.0), (100, 0.3), (100, 0.15), (500, 0.9), (1000, 1.0)):
        assert len(skinring.build([sector(r1 - 20, r1, 10)], depth).pieces) == 4, (r1, depth)


def test_large_radius_sector_too_thin_is_still_deep():
    assert reason([sector(995, 1000, 10)], 3.0) == "deep"
