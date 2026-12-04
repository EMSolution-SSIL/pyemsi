"""The quad-layer ring of a 2D outline with corners (a Skin Layer with "Quad layers" on a cornered body).

The body's layer curves are moved inward by the layer depth. Between the surface and that inset lies one piece per
layer curve, bounded by the curve, its inset and a line at each end: the mitre at a corner, the common normal at a
smooth joint, a piece of the cut where the layer curves end at a cut. Plain geometry on coordinates: this module
imports neither FreeCAD nor gmsh. Validate builds the ring with it (build, layer_heights for its "steps" refusal), the
job writer and Validate take an arc's angle from arc_sweep, and the mesher (meshcommon.ring_steps) and the Skin Layer
panel's readout (objects.skin_layer_heights) count the layers with layer_heights."""

import math
from dataclasses import dataclass

MAX_SWEEP = math.radians(120)  # longer arcs are split evenly into pieces of at most this
SAMPLE = math.radians(5)  # arcs are sampled at this step for the crossing tests, or finer (SAGITTA)
SAGITTA = 1 / 20  # times the layer depth: the most a sampled arc strays from its polyline
TANGENT = 1e-6  # rad: two directions closer than this make a smooth joint
ANGLE_TOL = 1e-9  # deg: so that exactly 30 degrees passes
CLEAR = 1e-6  # times the outline's largest extent: curves closer than this are touching (as gmsh/OCC see them)
SHARP_TURN = 150.0  # deg: the most the outline may turn at a corner between two layer curves
CUT_ANGLE = 30.0  # deg: the least angle at which a cut may meet the surface
LAYER_TOL = 1e-9  # relative: a sum of layer steps this much above the layer depth still fits (meshcommon.LAYER_TOL)


@dataclass(frozen=True)
class Seg:
    kind: str  # "line" or "arc"
    start: tuple[float, float]
    end: tuple[float, float]
    centre: tuple[float, float] | None = None  # arcs only
    ccw: bool = True  # arcs only: counter-clockwise from start to end
    layer: bool = True  # False: a cut (no layers along it)


@dataclass(frozen=True)
class Piece:
    outer: Seg  # the layer curve (after splitting long arcs)
    inner: Seg  # its inset, same direction
    corners: tuple  # (outer.start, outer.end, inner.end, inner.start)


@dataclass(frozen=True)
class Ring:
    pieces: tuple[Piece, ...]
    inner: tuple[Seg, ...]  # every inset curve to add to the geometry (the pieces' inner sides)
    ends: tuple[tuple, ...]  # ((x, y), (x, y)) end lines to add: mitres and normals, not the ones lying on a cut


class RingError(ValueError):
    """The ring cannot be built; reason is "sharp", "radius", "deep" or "cut" (rules 4 to 7 of the design)."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def layer_heights(first, total, ratio):
    """The cumulative heights in mm of the quad layers that fit in the layer depth total in 2D, yielded one by one:
    gmsh adds steps first * ratio**k while the sum stays within total, so none when first is already higher. A sum on
    total counts: the mesher gives gmsh a Thickness LAYER_TOL above it and the swept steps (meshsweep) stop LAYER_TOL
    below it, so this tolerance keeps the count what gmsh builds."""
    height, step = 0.0, first
    while height + step <= total * (1 + LAYER_TOL):
        height += step
        yield height
        step *= ratio


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def _add(a, b, s=1.0):
    return (a[0] + s * b[0], a[1] + s * b[1])


def _cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _unit(a):
    n = math.hypot(*a)
    return (a[0] / n, a[1] / n)


def _left(t):
    return (-t[1], t[0])


def _angle(c, p):
    return math.atan2(p[1] - c[1], p[0] - c[0])


def arc_sweep(seg):
    """The angle an arc sweeps from start to end in its direction, in (0, 2 pi]."""
    a0, a1 = _angle(seg.centre, seg.start), _angle(seg.centre, seg.end)
    d = ((a1 - a0) if seg.ccw else (a0 - a1)) % (2 * math.pi)
    return d if d > 1e-12 else 2 * math.pi


def _tangents(seg):
    """Unit directions of seg at its start and at its end."""
    if seg.kind == "line":
        t = _unit(_sub(seg.end, seg.start))
        return t, t
    sign = 1.0 if seg.ccw else -1.0
    ts, te = _left(_unit(_sub(seg.start, seg.centre))), _left(_unit(_sub(seg.end, seg.centre)))
    return (sign * ts[0], sign * ts[1]), (sign * te[0], sign * te[1])


def _split(seg):
    """A layer arc of more than MAX_SWEEP as even arcs of at most that; anything else as itself."""
    if seg.kind != "arc" or not seg.layer:
        return [seg]
    total = arc_sweep(seg)
    n = math.ceil(total / MAX_SWEEP - 1e-9)
    if n <= 1:
        return [seg]
    pts = _arc_points(seg, n)
    return [Seg("arc", pts[k], pts[k + 1], seg.centre, seg.ccw, seg.layer) for k in range(n)]


def _offset(seg, d):
    """The curve seg moved to its left by d: ("line", point, direction) or ("circle", centre, radius)."""
    if seg.kind == "line":
        t = _unit(_sub(seg.end, seg.start))
        return ("line", _add(seg.start, _left(t), d), t)
    r = math.dist(seg.start, seg.centre)
    return ("circle", seg.centre, r - d if seg.ccw else r + d)  # a ccw arc has its centre on its left


def _line_circle(a, t, c, r):
    f = _sub(a, c)
    b, q = _dot(f, t), _dot(f, f) - r * r
    disc = b * b - q
    if disc < 0:
        return []
    root = math.sqrt(disc)
    return [_add(a, t, -b - root), _add(a, t, -b + root)]


def _meet(c1, c2, near):
    """The meeting point of two offset curves nearest to near, or None."""
    if c1[0] == "line" and c2[0] == "line":
        den = _cross(c1[2], c2[2])
        if abs(den) < 1e-15:
            return None
        return _add(c1[1], c1[2], _cross(_sub(c2[1], c1[1]), c2[2]) / den)
    if c1[0] == "line" or c2[0] == "line":
        line, circle = (c1, c2) if c1[0] == "line" else (c2, c1)
        found = _line_circle(line[1], line[2], circle[1], circle[2])
    else:
        (_, p0, r0), (_, p1, r1) = c1, c2
        d = math.dist(p0, p1)
        if d < 1e-15:
            return None
        a = (r0 * r0 - r1 * r1 + d * d) / (2 * d)
        h2 = r0 * r0 - a * a
        if h2 < 0:
            return None
        e = _unit(_sub(p1, p0))
        m = _add(p0, e, a)
        h = math.sqrt(h2)
        found = [_add(m, _left(e), h), _add(m, _left(e), -h)]
    return min(found, key=lambda p: math.dist(p, near)) if found else None


def _on(seg, p):
    """p (known to lie on seg's line or circle) lies within seg."""
    if seg.kind == "line":
        v = _sub(seg.end, seg.start)
        s = _dot(_sub(p, seg.start), v) / _dot(v, v)
        return -1e-9 <= s <= 1 + 1e-9
    a0, a = _angle(seg.centre, seg.start), _angle(seg.centre, p)
    d = ((a - a0) if seg.ccw else (a0 - a)) % (2 * math.pi)
    return d <= arc_sweep(seg) + 1e-9 or d >= 2 * math.pi - 1e-9


def _arc_points(seg, n):
    """The arc seg's start, n - 1 evenly spaced points along it, and its end."""
    total, r, a0 = arc_sweep(seg), math.dist(seg.start, seg.centre), _angle(seg.centre, seg.start)
    step = (1.0 if seg.ccw else -1.0) * total / n
    mid = [
        (seg.centre[0] + r * math.cos(a0 + step * k), seg.centre[1] + r * math.sin(a0 + step * k)) for k in range(1, n)
    ]
    return [seg.start, *mid, seg.end]


def _points(seg, most=math.inf):
    """seg as a polyline and how far the curve may stray from it: a line by its ends (0), an arc sampled every SAMPLE,
    or finer so that it strays no more than most (the sagitta of one step)."""
    if seg.kind == "line":
        return [seg.start, seg.end], 0.0
    r, step = math.dist(seg.start, seg.centre), SAMPLE
    if most < r:
        step = min(step, 2 * math.acos(1 - most / r))
    n = max(1, math.ceil(arc_sweep(seg) / step))
    return _arc_points(seg, n), r * (1 - math.cos(arc_sweep(seg) / n / 2))


def _point_segment(p, a, b):
    v = _sub(b, a)
    vv = _dot(v, v)
    s = 0.0 if vv == 0 else min(1.0, max(0.0, _dot(_sub(p, a), v) / vv))
    return math.dist(p, _add(a, v, s))


def _segment_distance(p1, p2, q1, q2):
    """Least distance between the segments p1-p2 and q1-q2 (0 where they cross)."""
    d1, d2 = _cross(_sub(q2, q1), _sub(p1, q1)), _cross(_sub(q2, q1), _sub(p2, q1))
    d3, d4 = _cross(_sub(p2, p1), _sub(q1, p1)), _cross(_sub(p2, p1), _sub(q2, p1))
    if d1 * d2 < 0 and d3 * d4 < 0:
        return 0.0
    return min(
        _point_segment(p1, q1, q2), _point_segment(p2, q1, q2), _point_segment(q1, p1, p2), _point_segment(q2, p1, p2)
    )


def _box(points, grow=0.0):
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (min(xs) - grow, min(ys) - grow, max(xs) + grow, max(ys) + grow)


def _overlap(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _near(a, b, clear):
    """The curves a and b, each (polyline, sagitta) from _points, may come within clear of each other: the polylines'
    distance is measured and each curve's sagitta allowed for, so an arc is never taken as farther than it is. Boxes
    first: only segments whose boxes come that close are measured."""
    (pa, sa), (pb, sb) = a, b
    reach = clear + sa + sb
    if not _overlap(_box(pa, reach), _box(pb)):
        return False
    boxes = [_box(pb[j : j + 2]) for j in range(len(pb) - 1)]
    for i in range(len(pa) - 1):
        box = _box(pa[i : i + 2], reach)
        for j, other in enumerate(boxes):
            if _overlap(box, other) and _segment_distance(pa[i], pa[i + 1], pb[j], pb[j + 1]) <= reach:
                return True
    return False


def _area(points):
    return 0.5 * sum(_cross(points[i], points[(i + 1) % len(points)]) for i in range(len(points)))


def _deep():
    return RingError("deep", "the layer is deeper than the body allows")


def _turn(u, v):
    """Signed angle (deg) the outline turns from direction u to direction v, left positive."""
    return math.degrees(math.atan2(_cross(u, v), _dot(u, v)))


def _inset(seg, qs, qe, clear):
    """The inset of the layer curve seg between the inset points qs and qe; RingError "deep" when reversed or empty."""
    if seg.kind == "line":
        v = _sub(qe, qs)
        if math.hypot(*v) <= clear or _dot(v, _sub(seg.end, seg.start)) <= 0:
            raise _deep()
        return Seg("line", qs, qe)
    d = (_angle(seg.centre, qe) - _angle(seg.centre, qs) + math.pi) % (2 * math.pi) - math.pi
    if (d if seg.ccw else -d) * math.dist(qs, seg.centre) <= clear:
        raise _deep()
    return Seg("arc", qs, qe, seg.centre, seg.ccw)


def build(loops, depth):
    """The ring of the outline loops (each closed, the body on its left, consecutive segments sharing end points)
    moved inward by depth. Raises RingError for a corner sharper than 30 degrees, three layer curves in a point or a
    line of no length ("sharp"), an inward arc no larger than depth ("radius"), a cut meeting the surface at less than
    30 degrees ("cut"), and an inset that crosses itself, another inset or the outline ("deep")."""
    loops = [[part for seg in loop for part in _split(seg)] for loop in loops]
    xs = [p[0] for loop in loops for seg in loop for p in (seg.start, seg.end)]
    ys = [p[1] for loop in loops for seg in loop for p in (seg.start, seg.end)]
    clear = CLEAR * max(max(xs) - min(xs), max(ys) - min(ys)) if xs else 0.0
    for loop in loops:  # a line of no length: two corners in one point (and no direction to take)
        for seg in loop:
            if seg.kind == "line" and math.dist(seg.start, seg.end) <= clear:
                raise RingError("sharp", f"two corners meet at {seg.start}")
    turns = []
    for loop in loops:
        row = []
        for i, b in enumerate(loop):
            a = loop[i - 1]
            row.append(_turn(_tangents(a)[1], _tangents(b)[0]))
        turns.append(row)

    # Rule 4: corners between two layer curves, and no three layer curves in a point.
    joints = [loop[i].start for loop in loops for i in range(len(loop)) if loop[i].layer or loop[i - 1].layer]
    for loop, row in zip(loops, turns):
        for i, turn in enumerate(row):
            if loop[i].layer and loop[i - 1].layer and abs(turn) > SHARP_TURN + ANGLE_TOL:
                raise RingError("sharp", f"a corner at {loop[i].start} is sharper than 30 degrees")
    for k, p in enumerate(joints):
        if any(math.dist(p, q) <= clear for q in joints[k + 1 :]):
            raise RingError("sharp", f"more than two curves meet at {p}")
    # Rule 5: an arc curving toward the inside keeps an inset.
    for loop in loops:
        for seg in loop:
            if seg.layer and seg.kind == "arc" and seg.ccw:
                r = math.dist(seg.start, seg.centre)
                if r - depth <= 1e-6 * r:
                    raise RingError("radius", f"an arc of radius {r:g} is smaller than the layer depth {depth:g}")
    # Rule 7: a cut meets the surface at 30 degrees or more (interior angle 30 to 150).
    for loop, row in zip(loops, turns):
        for i, turn in enumerate(row):
            if loop[i].layer != loop[i - 1].layer and not (
                CUT_ANGLE - ANGLE_TOL <= 180.0 - turn <= 180.0 - CUT_ANGLE + ANGLE_TOL
            ):
                raise RingError("cut", f"a cut meets the surface at {loop[i].start} at less than 30 degrees")

    # The inset point at each outline point (None between two cuts).
    insets = []
    for loop, row in zip(loops, turns):
        qs = []
        for i, b in enumerate(loop):
            a, p = loop[i - 1], b.start
            if not a.layer and not b.layer:
                qs.append(None)
                continue
            if abs(math.radians(row[i])) < TANGENT:  # both layer curves: a cut never meets the surface smoothly
                q = _add(p, _left(_tangents(b)[0]), depth)
            else:
                q = _meet(_offset(a, depth if a.layer else 0.0), _offset(b, depth if b.layer else 0.0), p)
                if q is None or (not a.layer and not _on(a, q)) or (not b.layer and not _on(b, q)):
                    raise _deep()
            qs.append((float(q[0]), float(q[1])))
        insets.append(qs)

    pieces, ends, inner_of, end_of = [], [], [], []
    for li, (loop, qs) in enumerate(zip(loops, insets)):
        n = len(loop)
        for i, seg in enumerate(loop):
            if seg.layer and loop[i - 1].layer:
                ends.append((seg.start, qs[i]))
                end_of.append((li, i))
            if seg.layer:
                inner = _inset(seg, qs[i], qs[(i + 1) % n], clear)
                pieces.append(Piece(seg, inner, (seg.start, seg.end, inner.end, inner.start)))
                inner_of.append((li, i))

    # Rule 6: positive areas, nothing crossing. Arcs are sampled finely enough for the layer depth.
    most = SAGITTA * depth
    for piece in pieces:
        if _area(_points(piece.outer, most)[0] + _points(piece.inner, most)[0][::-1]) <= 0:
            raise _deep()
    inner_pts = [_points(p.inner, most) for p in pieces]
    outline_pts = [[_points(seg, most) for seg in loop] for loop in loops]
    for k, ((li, i), pts) in enumerate(zip(inner_of, inner_pts)):
        loop = loops[li]
        n = len(loop)
        for k2 in range(k + 1, len(pieces)):
            lj, j = inner_of[k2]
            neighbours = li == lj and (j == (i + 1) % n or i == (j + 1) % n)  # they share an inset point
            if not neighbours and _near(pts, inner_pts[k2], clear):
                raise _deep()
        for lj, row in enumerate(outline_pts):
            for j, seg_pts in enumerate(row):
                touching_cut = li == lj and not loops[lj][j].layer and j in ((i - 1) % n, (i + 1) % n)
                if not touching_cut and _near(pts, seg_pts, clear):
                    raise _deep()
    for k, ((li, i), end) in enumerate(zip(end_of, ends)):
        n = len(loops[li])
        for end2 in ends[k + 1 :]:
            if _near((list(end), 0.0), (list(end2), 0.0), clear):
                raise _deep()
        for (lj, j), pts in zip(inner_of, inner_pts):
            if not (li == lj and j in (i, (i - 1) % n)) and _near((list(end), 0.0), pts, clear):
                raise _deep()
        for lj, row in enumerate(outline_pts):
            for j, seg_pts in enumerate(row):
                if not (li == lj and j in (i, (i - 1) % n)) and _near((list(end), 0.0), seg_pts, clear):
                    raise _deep()

    return Ring(tuple(pieces), tuple(p.inner for p in pieces), tuple(ends))
