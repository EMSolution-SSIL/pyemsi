"""Recognising a body as a profile face swept along a path (Swept Body). No GUI or mesh generation here.

A sweep is its start face moved along a path of pieces, each a screw motion: straight (a translation), revolved (a turn
about a line) or helical (both). A face is invariant under a piece when its points, moved along the piece, stay on the
piece's side faces. Recognised are:
- one piece between two flat end faces: the end face is the start face moved by a translation, a turn or a helix
  (fitted to the side faces), and every other face is invariant under it;
- closed rings: no end faces, every face invariant under a whole turn about one line; the profile is the body cut by a
  half-plane through the line;
- chains: walked from the start face, each group of side faces touching the current section is a piece whose far
  boundary is a flat section congruent with the profile, the last one ending on a flat end face;
- closed chains (a racetrack): no end faces; cut at a joint, a flat section where the faces of two pieces meet
  without a corner, and walked as a chain until a piece ends back on that section."""

import hashlib
import math
from collections import OrderedDict, namedtuple

import numpy as np

import FreeCAD as App
import Part

from . import objects
from . import progress

# A screw motion: a turn by angle (degrees) about the axis through origin, then an advance (mm) along that axis. A
# straight piece has angle 0 and advance its length; origin is then the profile's centre of mass. A revolved piece has
# advance 0, a helical one both. For those, origin is the axis point nearest the profile's centre of mass, and the axis
# is turned so that a positive angle runs from the start face to the end face; a helix's advance is signed along it.
Piece = namedtuple("Piece", "origin axis angle advance")
# profile, end: face names of the solid (both None when closed); pieces: a list of Piece in path order, each starting
# where the last ended (a closed chain's last ending on its first's start); face: the profile as a Part.Face in the
# solid's coordinates (the start face, a closed ring's cut, or the joint a closed chain is cut at); rebuild: True when
# the side surfaces follow the pieces but an edge along them does not (a round pipe made without Frenet mode: its seam
# twists), so the solid is exported rebuilt; spanning: True when the chain was walked through faces that run across
# several pieces (a refined pipe's flat top and bottom), which takes longer than a chain with a face per piece.
Sweep = namedtuple("Sweep", "profile end pieces closed face rebuild spanning", defaults=(False, False))

NO_END = "it has no flat end face that matches another end face moved"
NOT_AN_END = "the section face {face} is not a flat end face of it"
PATH = "its path is not made of straight, arc and helical pieces"
TWISTS = "the profile twists along the path; make the pipe with Frenet mode"
SIDE_FACE = "a side face does not run straight from one end to the other"
VOLUME = "its volume is not the section face swept to the end face"
NO_AXIS = "its faces do not all turn about one axis"

FRACTIONS = (0.25, 0.5, 0.75)  # of a piece's motion, by which _invariant moves its samples
# A helix fit whose largest |n . v| / |v| is below this, but whose side faces are not invariant, is a profile that
# twists along a helix (a non-round pipe made without Frenet mode); its end then lies within this x size of the
# moved start face's centre and normal. Anything further off is not a helix at all.
TWIST_FIT = 0.02
# How far an edge along a helical piece may lie from the screw image of its start, times the body's size, before the
# solid is exported rebuilt: the mesher's tolerance (meshsweep.TOL), as it then still meets the edge.
FOLLOW_TOL = 2.5e-5
# The volume check's relative tolerance for a sweep with a helical piece: the mesher's, as a helix fit is only as good
# as the B-spline side surfaces (a plain makePipeShell helix is a few 1e-6 off). Straight and revolved sweeps: tol.
HELIX_VOLUME = 2.5e-5
# The volume check's relative tolerance for a solid with a free-form (B-spline) face: OCC's Shape.Volume of one is
# 0.3 to 0.9 % off (a spline profile extruded 20 mm: 387.44 against area x length 388.66; revolved 360 degrees:
# 1213.1 against 1222.9), the same every time the solid is made.
FREE_FORM_VOLUME = 2e-2
MAX_TURN = 2 * math.pi * 1000  # radians: a fitted helix turning further is a turn (a rise per radian of about 0)
SMOOTH = 1e-4  # 1 - the cosine of the largest angle between two faces' normals across an edge that is a joint
CLOSES = -1  # _edge_step's end when its piece ends back on a closed walk's start section
# {key: result} of recognise_body and rebuilt while jobwriter.write_job writes a job, so that its checks and the job
# then written share one recognition and one rebuild of each body (a coil of 20 turns takes seconds); None otherwise.
# Keyed by the shape's BREP, so a body changed in between is recognised anew.
memo = None


def _planar(face):
    return isinstance(face.Surface, Part.Plane)


def _normal(face):
    """The outward normal of a planar face of a solid."""
    u0, u1, v0, v1 = face.ParameterRange
    return face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)


def _array(v):
    return np.array([v.x, v.y, v.z])


def _samples(face, m):
    """(point, normal) at the points of face's m x m parameter grid that lie on the face (inside its trims); a finer
    grid when none does."""
    u0, u1, v0, v1 = face.ParameterRange
    out = []
    for i in range(m):
        for j in range(m):
            u, v = u0 + (u1 - u0) * (i + 0.5) / m, v0 + (v1 - v0) * (j + 0.5) / m
            if face.isPartOfDomain(u, v):
                out.append((face.valueAt(u, v), face.normalAt(u, v)))
    return out if out or m > 40 else _samples(face, 3 * m)


def _distance(face, q):
    """The distance of point q from face: by projection onto its surface when that lands inside the face
    (distToShape can miss the inside of a periodic face, such as a part of a torus), else by distToShape."""
    surface = face.Surface
    u, v = surface.parameter(q)
    if face.isPartOfDomain(u, v):
        return (surface.value(u, v) - q).Length
    return face.distToShape(Part.Vertex(q))[0]


def _move(p, piece, f):
    """Point p moved by the fraction f (negative: back) of piece's screw motion."""
    o, d = App.Vector(*piece.origin), App.Vector(*piece.axis)
    return o + App.Rotation(d, piece.angle * f).multVec(p - o) + d * (piece.advance * f)


def _moved(face, piece):
    """A copy of face moved by the whole of piece's screw motion."""
    out = face.copy()
    out.rotate(App.Vector(*piece.origin), App.Vector(*piece.axis), piece.angle)
    out.translate(App.Vector(*piece.axis) * piece.advance)
    return out


def _crossings(p, piece, c, n, reach):
    """The fractions s in about [0, 1] at which p, moved back by s of a turning piece's motion, crosses the plane (c,
    n) within reach of c."""
    if not piece.advance:
        return _turn_crossings(p, piece, c, n, reach)
    o, d = _array(App.Vector(*piece.origin)), _array(App.Vector(*piece.axis))
    theta, advance = math.radians(piece.angle), piece.advance
    q0 = _array(p) - o
    cross, along = np.cross(d, q0), d * d.dot(q0)
    c, n = _array(c) - o, _array(n)

    def back(s):
        cos, sin = np.cos(-theta * s)[:, None], np.sin(-theta * s)[:, None]
        return (q0 - along) * cos + cross * sin + along - d * (advance * s)[:, None]

    s = np.linspace(-0.01, 1.01, max(9, math.ceil(theta / 0.05) + 1))
    q = back(s)
    g = (q - c) @ n
    step = (np.linalg.norm(q0 - along) * theta + abs(advance)) * (s[1] - s[0])
    near = np.linalg.norm(q - c, axis=1) <= reach + step
    out = []
    for i in np.nonzero(np.sign(g[:-1]) != np.sign(g[1:]))[0]:
        if not (near[i] or near[i + 1]):
            continue
        lo, hi, low = s[i], s[i + 1], g[i] > 0
        for _ in range(50):
            mid = 0.5 * (lo + hi)
            if ((back(np.array([mid]))[0] - c) @ n > 0) == low:
                lo = mid
            else:
                hi = mid
        out.append(float(0.5 * (lo + hi)))
    return out


def _turn_crossings(p, piece, c, n, reach):
    """_crossings of a revolved piece, in closed form: p turned back by the angle a lies on the plane where
    A cos a + B sin a = C, so at two angles in a turn."""
    o, d = App.Vector(*piece.origin), App.Vector(*piece.axis)
    theta = math.radians(piece.angle)
    q = p - o
    along = d * d.dot(q)
    radial, cross = q - along, d.cross(q)
    base = along - (c - o)
    size, middle = math.hypot(n.dot(radial), n.dot(cross)), math.atan2(-n.dot(cross), n.dot(radial))
    level = -n.dot(base)
    if size <= 1e-12 or abs(level) > size:  # p on the axis, or its circle does not reach the plane
        return []
    half = math.acos(level / size)
    out = []
    for first in {middle + half, middle - half}:
        a = first + 2 * math.pi * math.ceil((-0.01 * theta - first) / (2 * math.pi))
        while a <= 1.01 * theta:
            if (base + radial * math.cos(a) - cross * math.sin(a)).Length <= reach:
                out.append(a / theta)
            a += 2 * math.pi
    return sorted(out)


def _phase(p, piece, start, tol):
    """The fraction s in [0, 1] of piece's motion that moves a point of start (its planar start face) onto p: the
    nearest one, within tol. None when no point of start gets there."""
    c, n, reach = _plane_of(start)
    if piece.angle:
        found = _crossings(p, piece, c, n, reach + tol)
    else:
        rate = piece.advance * n.dot(App.Vector(*piece.axis))
        found = [n.dot(p - c) / rate] if abs(rate) > tol else []
    best = None
    for s in found:
        if -1e-6 <= s <= 1 + 1e-6:
            dist = _plane_distance(start, _move(p, piece, -s), tol)
            if dist <= tol and (best is None or dist < best[0]):
                best = (dist, min(max(s, 0.0), 1.0))
    return None if best is None else best[1]


_planes = {}  # face hashCode -> [(face, (centre, normal, diagonal))], cleared with _boxes


def _forget():
    """Drop the boxes, planes and outlines kept for one recognition."""
    _boxes.clear()
    _exact.clear()
    _planes.clear()
    _outlines.clear()
    _spread.clear()


_outlines = {}  # (face hashCode, tol) -> [(face, outline)], cleared with _boxes


def _outline(face, tol):
    """(centre, normal, u, v, starts, ends, margin, edges, owner) of the planar face: its edges as 2D segments (starts,
    ends: k x 2 arrays) in the frame (centre; u, v) of its plane, within margin / 2 - tol of the edges, owner[i] the
    index in edges of segment i's edge. Once per face while one body is recognised."""
    found = _outlines.setdefault((face.hashCode(), tol), [])
    for f, values in found:
        if f.isSame(face):
            return values
    c, n = face.CenterOfMass, _normal(face)
    u = n.cross(App.Vector(1, 0, 0))
    if u.Length < 0.5:
        u = n.cross(App.Vector(0, 1, 0))
    u.normalize()
    v = n.cross(u)
    step = max(1e-4 * face.BoundBox.DiagonalLength, tol)
    starts, ends, owner, edges = [], [], [], face.Edges
    for k, edge in enumerate(edges):
        xy = [((q - c).dot(u), (q - c).dot(v)) for q in edge.discretize(Deflection=step)]
        starts += xy[:-1]
        ends += xy[1:]
        owner += [k] * (len(xy) - 1)
    a, b = np.array(starts, float).reshape(-1, 2), np.array(ends, float).reshape(-1, 2)
    values = (c, n, u, v, a, b, 2 * step + tol, edges, np.array(owner, int))
    found.append((face, values))
    return values


def _edge_distance(edge, q):
    """The distance of point q from edge, by projection onto its curve (an upper bound where the projection falls
    outside the edge's range, so only a small result is exact enough to keep)."""
    try:
        u0, u1 = edge.ParameterRange
        return (edge.valueAt(min(max(edge.Curve.parameter(q), u0), u1)) - q).Length
    except Exception:  # a curve that cannot project
        return math.inf


def _plane_distance(face, q, tol):
    """_distance of point q from the planar face, exact within tol: from its plane where q lies over the face well
    inside its wires, infinite well outside them (farther than tol), else _distance. Face.isPartOfDomain takes about a
    millisecond on a face of a long outline, and _phase asks for tens of thousands of points."""
    c, n, u, v, a, b, margin, edges, owner = _outline(face, tol)
    w = q - c
    height = abs(w.dot(n))
    if height > tol or not len(a):  # no closer than its plane
        return height if len(a) else _distance(face, q)
    p = np.array([w.dot(u), w.dot(v)])
    ab = b - a
    t = np.clip(((p - a) * ab).sum(axis=1) / np.maximum((ab * ab).sum(axis=1), 1e-300), 0.0, 1.0)
    gap = np.linalg.norm(a + ab * t[:, None] - p, axis=1)
    if np.min(gap) <= margin:  # near an edge, where the outline is not exact: the samples _phase moves back land there
        near = min((_edge_distance(edges[k], q) for k in set(owner[gap <= margin].tolist())), default=math.inf)
        return near if near <= tol else _distance(face, q)
    up = (a[:, 1] > p[1]) != (b[:, 1] > p[1])  # segments crossing the horizontal line through p
    x = a[up, 0] + (p[1] - a[up, 1]) * ab[up, 0] / ab[up, 1]
    return height if np.count_nonzero(x > p[0]) % 2 else math.inf


def _plane_of(start):
    """(centre of mass, outward normal, bounding box diagonal) of the planar face start, once per face while one body
    is recognised: _phase asks for them for every sample point."""
    found = _planes.setdefault(start.hashCode(), [])
    for f, values in found:
        if f.isSame(start):
            return values
    values = (start.CenterOfMass, _normal(start), start.BoundBox.DiagonalLength)
    found.append((start, values))
    return values


def _invariant(face, piece, origin_state, tol):
    """True if face is invariant under piece's screw motion: each point sampled on face (5 x 5, inside its trims),
    moved by the fractions 0.25, 0.5 and 0.75 of the motion, lies within tol of the side faces. origin_state: (start,
    sides), start the piece's planar start face, or None for a closed ring (whole turns, moved forward), and sides a
    list of the piece's side faces. On an open piece each sample must trace back to start, at a fraction s of the
    motion; it is then moved forward, or back when forward would pass the end, and a fraction that fits neither way is
    skipped."""
    progress.tick()
    start, sides = origin_state
    boxed = _boxed(sides, tol, face)
    return all(_rides(p, piece, start, boxed, tol) for p, _ in _samples(face, 5))


_where = ""  # the part of the recognition _all_invariant's progress detail belongs to ("end face 1 of 2, try 3")


def _all_invariant(faces, piece, origin_state, tol):
    """True if every face of faces is _invariant under piece; reports which side face it is at."""
    for k, face in enumerate(faces):
        progress.detail(
            f"{_where}: side face {k + 1} of {len(faces)}" if _where else f"side face {k + 1} of {len(faces)}"
        )
        if not _invariant(face, piece, origin_state, tol):
            return False
    return True


def _boxed(faces, tol, first=None):
    """[(face, its bounding box enlarged by tol)] for _rides, first (the face the points are sampled on: an invariant
    face keeps them) at the front. Only the faces whose box holds a point can be within tol of it, which spares most
    of the distance computations on a body of hundreds of faces."""
    return [(f, _box(f, tol)) for f in ([first] if first is not None else []) + [f for f in faces if f is not first]]


_boxes = {}  # (face hashCode, tol) -> [(face, box)], while one body is recognised (_forget clears it)
_exact = {}  # face hashCode -> [(face, its exact box)], cleared with _boxes: one recognition uses several tolerances


def _box(face, tol):
    """face's exact bounding box enlarged by tol (Face.BoundBox can be wrong before the face is tessellated: flat in z
    for a quarter torus), once per face while one body is recognised."""
    found = _boxes.setdefault((face.hashCode(), tol), [])
    for f, box in found:
        if f.isSame(face):
            return box
    exact = _exact.setdefault(face.hashCode(), [])
    box = next((b for f, b in exact if f.isSame(face)), None)
    if box is None:
        box = face.optimalBoundingBox(False, False)
        exact.append((face, box))
    box = App.BoundBox(box)
    box.enlarge(tol)
    found.append((face, box))
    return box


def _rides(p, piece, start, sides, tol):
    """True if point p traces back to start (None: a closed ring, from anywhere) along piece, and stays on sides when
    moved by the fractions of the piece that keep it within the piece: _invariant for one point. sides: _boxed's
    list of the side faces."""
    s = 0.0 if start is None else _phase(p, piece, start, tol)
    if s is None:
        return False
    for f in FRACTIONS:
        if start is not None and s + f > 1:
            if s - f < 0:
                continue
            f = -f
        q = _move(p, piece, f)
        if not any(box.isInside(q) and _distance(side, q) <= tol for side, box in sides):
            return False
    return True


def _swept_volume(face, piece):
    """The volume face sweeps along piece: A |n . (theta axis x (c - origin) + advance axis)|."""
    o, d = App.Vector(*piece.origin), App.Vector(*piece.axis)
    v = d.cross(face.CenterOfMass - o) * math.radians(piece.angle) + d * piece.advance
    return face.Area * abs(_normal(face).dot(v))


def _length(face, piece):
    """The length of the path of face's centre of mass along piece: sqrt((rc theta)^2 + advance^2)."""
    d = App.Vector(*piece.axis)
    q = face.CenterOfMass - App.Vector(*piece.origin)
    return math.hypot((q - d * d.dot(q)).Length * math.radians(piece.angle), piece.advance)


def _axis_line(face):
    """(point, unit direction) of the axis of face's surface of revolution, or None when it is not one."""
    s = face.Surface
    if isinstance(s, (Part.Cylinder, Part.Cone, Part.Toroid, Part.Sphere)):
        return App.Vector(s.Center), App.Vector(s.Axis).normalize()
    if isinstance(s, Part.SurfaceOfRevolution):
        return App.Vector(s.Location), App.Vector(s.Direction).normalize()
    return None


def _first_axis(faces):
    """The axis of the first face that is not planar (a sphere's only when no other face has one: any line through
    its centre is an axis), or None when there is none or that face is not a surface of revolution."""
    curved = sorted((f for f in faces if not _planar(f)), key=lambda f: isinstance(f.Surface, Part.Sphere))
    return _axis_line(curved[0]) if curved else None


def _nearest(point, axis, c):
    """The point of the line (point, axis) nearest c."""
    return point + axis * axis.dot(c - point)


def _touches(face, point, axis, length, length_tol):
    """True if face reaches the line (point, axis), length either side of point: a profile there would sweep into a
    degenerate centre."""
    return face.distToShape(Part.makeLine(point - axis * length, point + axis * length))[0] <= length_tol


def _rotation(a, b, others, na, nb, tol, length_tol):
    """The revolved Piece that turns face a onto face b about a line: origin is the line's point nearest a's centre,
    and the axis is turned so that the positive angle runs through the body. None when there is no such turn."""
    c = a.CenterOfMass
    axis = na.cross(-nb)
    if axis.Length >= tol:
        axis.normalize()
        angle = math.degrees(math.atan2(na.cross(-nb).Length, na.dot(-nb)))
        # A point on the line: on both planes, and on the plane through a's centre normal to the line.
        da, db, du = na.dot(c), nb.dot(b.CenterOfMass), axis.dot(c)
        point = (nb.cross(axis) * da + axis.cross(na) * db + na.cross(nb) * du) * (1.0 / na.dot(nb.cross(axis)))
    else:
        # Both faces in one plane (half way round): the line is the axis of the other faces, lying in that plane.
        line = _first_axis(others)
        if line is None or na.dot(nb) < 0 or abs(na.dot(b.CenterOfMass - c)) > length_tol:
            return None
        point, axis = line
        if abs(axis.dot(na)) > tol or abs(na.dot(point - c)) > length_tol:
            return None
        point, angle = _nearest(point, axis, c), 180.0
    moved = a.copy()
    moved.rotate(point, axis, angle)
    if not _lands(moved, b, length_tol):  # b may be bounded by a B-spline circle, whose box is loose
        return None
    if axis.cross(c - point).dot(na) > 0:  # the short turn leaves the body through a: it runs the long way round
        axis, angle = -axis, 360.0 - angle
    return Piece(tuple(point), tuple(axis), angle, 0.0)


def _screw_fit(faces, size):
    """(origin, unit axis, rise per radian, residual) of the screw motion whose velocity is tangent to faces at their
    10 x 10 samples: the least-squares null vector of the rows [(p - c) x n / size, n]. The residual is the largest
    |n . v| / |v| over the samples. None when there are too few samples or the motion does not turn."""
    at = [s for f in faces for s in _samples(f, 10)]
    if len(at) < 6:
        return None
    points, normals = np.array([_array(p) for p, _ in at]), np.array([_array(n) for _, n in at])
    c = points.mean(axis=0)
    x = np.linalg.svd(np.hstack([np.cross(points - c, normals) / size, normals]), full_matrices=False)[2][-1]
    k = np.linalg.norm(x[:3])
    if k < 1e-9:
        return None
    d, v = x[:3] / k, x[3:] * size / k
    origin, h = c + np.cross(d, v), float(d.dot(v))
    velocity = np.cross(d, points - origin) + h * d
    speed = np.maximum(np.linalg.norm(velocity, axis=1), 1e-300)
    residual = float(np.max(np.abs(np.einsum("ij,ij->i", normals, velocity)) / speed))
    return App.Vector(*map(float, origin)), App.Vector(*map(float, d)), h, residual


def _follows(a, b, others, piece, tol):
    """True if the edges along piece follow its screw motion: each vertex of a lands on a vertex of b, and points of
    the lateral edges (those of others not on a or b) trace back to vertices of a. A Frenet pipe's do; the seam of a
    round pipe made without Frenet mode twists, while its side surface does not."""
    starts, ends = [v.Point for v in a.Vertexes], [v.Point for v in b.Vertexes]
    for p in starts:
        q = _move(p, piece, 1.0)
        if not ends or min(q.distanceToPoint(e) for e in ends) > tol:
            return False
    for face in others:
        for edge in face.Edges:
            u0, u1 = edge.ParameterRange
            mid = Part.Vertex(edge.valueAt((u0 + u1) / 2))
            if a.distToShape(mid)[0] <= tol or b.distToShape(mid)[0] <= tol:
                continue
            for k in (1, 2, 3):
                p = edge.valueAt(u0 + (u1 - u0) * k / 4)
                s = _phase(p, piece, a, tol)
                if s is None:
                    return False
                q = _move(p, piece, -s)
                if not starts or min(q.distanceToPoint(x) for x in starts) > tol:
                    return False
    return True


def _lands(moved, b, tol):
    """True if face moved lies on face b within tol: the same area and centre, and each one's boundary, sampled at 8
    points an edge, on the other (coincident_faces compares bounding boxes, which are loose about curved edges)."""
    if abs(moved.Area - b.Area) > tol * max(1.0, b.Area) or moved.CenterOfMass.distanceToPoint(b.CenterOfMass) > tol:
        return False
    for f, g in ((moved, b), (b, moved)):
        for edge in f.Edges:
            u0, u1 = edge.ParameterRange
            if any(_distance(g, edge.valueAt(u0 + (u1 - u0) * k / 8)) > tol for k in range(8)):
                return False
    return True


def _ends_screw(a, b, na, nb, origin, d, theta, advance):
    """The helical Piece from face a to face b about the fitted axis (origin, d), turning about theta radians: the
    angle and the axis position refined from the end faces, which are exact where the fit is only as good as the side
    surfaces. The angle turns a's normal into b's, the whole turns taken from theta. The position comes from the
    centres, unless the turn is about whole turns (the centres then do not fix it)."""
    pa, pb = -na - d * d.dot(-na), nb - d * d.dot(nb)
    if pa.Length > 1e-3 and pb.Length > 1e-3:
        part = math.atan2(d.dot(pa.cross(pb)), pa.dot(pb))
        theta = part + 2 * math.pi * round((theta - part) / (2 * math.pi))
    ca, cb = a.CenterOfMass, b.CenterOfMass
    if abs(math.sin(theta / 2)) > 0.05:
        # o + R (ca - o) = cb - advance d, in the plane normal to d: (I - R) o = w
        w = cb - d * advance - App.Rotation(d, math.degrees(theta)).multVec(ca)
        w -= d * d.dot(w)
        e1 = d.cross(App.Vector(0, 0, 1) if abs(d.z) < 0.9 else App.Vector(1, 0, 0)).normalize()
        e2 = d.cross(e1)
        c, s = math.cos(theta), math.sin(theta)
        x, y, det = w.dot(e1), w.dot(e2), (1 - c) ** 2 + s**2
        origin = (e1 * ((1 - c) * x - s * y) + e2 * (s * x + (1 - c) * y)) * (1 / det)
    return Piece(tuple(_nearest(origin, d, ca)), tuple(d), math.degrees(theta), advance)


def _helix(a, b, na, nb, others, state, length_tol, size):
    """(helical Piece, rebuild) from face a to face b, fitted to others (the side faces, all curved); TWISTS when the
    fit is close but the profile turns about its normal along the way (the moved start face misses the end face);
    SIDE_FACE (fit close) or PATH when it lands but a side face does not follow the helix; None when it is no helix.
    The side faces are checked at FOLLOW_TOL x size: B-spline side surfaces of a coil of many turns lie a few 1e-4
    off the screw."""
    fit = _screw_fit(others, size)
    if fit is None:
        return None
    origin, d, h, residual = fit
    ca, cb = a.CenterOfMass, b.CenterOfMass
    advance = d.dot(cb - ca)
    if abs(advance) <= length_tol or abs(h) <= length_tol or abs(advance / h) > MAX_TURN:
        return None  # a translation or a turn: not a helix
    theta = advance / h
    if theta < 0:
        d, theta, advance = -d, -theta, -advance
    piece = _ends_screw(a, b, na, nb, origin, d, theta, advance)
    close = residual < TWIST_FIT
    moved = _moved(a, piece)
    if not _lands(moved, b, length_tol):
        lands = moved.CenterOfMass.distanceToPoint(cb) <= TWIST_FIT * size and _normal(moved).dot(nb) < -1 + TWIST_FIT
        return TWISTS if close and lands else None
    if not _all_invariant(others, piece, state, FOLLOW_TOL * size):
        return SIDE_FACE if close else PATH
    return piece, not _follows(a, b, others, piece, FOLLOW_TOL * size)


def _screw_maps(a, b, na, nb, length_tol):
    """True if face a, turned into face b's plane and moved onto b's centre, lies on b: the ends of a path that is not
    one translation or turn."""
    moved = a.copy()
    axis = na.cross(-nb)
    if axis.Length > 1e-12:
        moved.rotate(a.CenterOfMass, axis, math.degrees(math.atan2(axis.Length, na.dot(-nb))))
    moved.translate(b.CenterOfMass - a.CenterOfMass)
    return _lands(moved, b, length_tol)


def _leaves_line(solid, a, others, d, length_tol):
    """True if, of end faces a and a moved by the translation d, every other face is curved and the straight line
    between their centres leaves solid: a path that is not straight (a straight body with a bulge or a groove keeps
    its centre line inside)."""
    if any(_planar(f) for f in others):
        return False
    c = a.CenterOfMass
    return any(not solid.isInside(c + d * (k / 8), length_tol, True) for k in range(1, 8))


def _piece(solid, a, b, na, nb, others, tol, length_tol, size):
    """(Piece, rebuild) of the screw motion that moves face a onto face b, every face of others (the side faces)
    invariant under it: a translation (when the normals are opposite), a turn, or a helix fitted to curved side faces.
    Else the reason it is no piece (PATH, TWISTS or SIDE_FACE), or None when the ends do not match. na, nb: the outward
    normals of a and b (a's points back along the path, b's forward)."""
    state = (a, others)
    curved = not any(_planar(f) for f in others)
    reason = None
    if na.dot(nb) <= -1 + tol:
        d = b.CenterOfMass - a.CenterOfMass
        moved = a.copy()
        moved.translate(d)
        if d.Length >= length_tol and objects.coincident_faces(moved, b, length_tol):
            piece = Piece(tuple(a.CenterOfMass), tuple(App.Vector(d).normalize()), 0, d.Length)
            if _all_invariant(others, piece, state, length_tol):
                return piece, False
            reason = PATH if _leaves_line(solid, a, others, d, length_tol) else SIDE_FACE
    else:
        piece = _rotation(a, b, others, na, nb, tol, length_tol)
        if piece is not None and _all_invariant(others, piece, state, length_tol):
            return piece, False
        if curved and _screw_maps(a, b, na, nb, length_tol):
            reason = PATH
    if curved:
        helix = _helix(a, b, na, nb, others, state, length_tol, size)
        if helix is not None:
            return helix
    return reason


def _meridian(solid, point, axis, length_tol):
    """The unit direction, normal to axis, of a half-plane bounded by the line (point, axis) that holds an edge of
    solid (a seam, or the joint of two half rings), or None when no edge lies in such a half-plane."""
    for edge in solid.Edges:
        if edge.Length <= length_tol:
            continue
        u0, u1 = edge.ParameterRange
        radial = []
        for k in range(7):
            q = edge.valueAt(u0 + (u1 - u0) * k / 6) - point
            radial.append(q - axis * axis.dot(q))
        r0 = max(radial, key=lambda r: r.Length)
        if r0.Length <= length_tol:
            continue
        r0 = App.Vector(r0).normalize()
        m = axis.cross(r0)
        if all(abs(m.dot(r)) <= length_tol and r.dot(r0) >= -length_tol for r in radial):
            return r0
    return None


def _ring(solid, tol, length_tol):
    """The Sweep of solid as a closed ring, the reason it is not one, or None when it has no curved face to turn
    about or its cut does not make a ring (it touches the axis: a body of revolution without a hole, a sphere)."""
    faces = solid.Faces
    if all(_planar(f) for f in faces):
        return None
    line = _first_axis(faces)
    if line is None:
        return NO_AXIS
    point, axis = line
    turn = Piece(tuple(point), tuple(axis), 360.0, 0.0)
    global _where
    _where = "body of revolution"
    if not _all_invariant(faces, turn, (None, faces), length_tol):
        return NO_AXIS
    u = _meridian(solid, point, axis, length_tol)
    if u is None:  # no seam: angle 0 about the axis
        ref = App.Vector(1, 0, 0) if abs(axis.x) < 0.9 else App.Vector(0, 1, 0)
        u = (ref - axis * axis.dot(ref)).normalize()
    box = solid.BoundBox
    length = 2 * box.DiagonalLength + (box.Center - point).Length
    low, high = point - axis * length, point + axis * length
    half = Part.Face(Part.makePolygon([low, high, high + u * length, low + u * length, low]))
    cut = solid.common(half).Faces
    if len(cut) != 1:
        return None
    face = cut[0]
    c = face.CenterOfMass
    origin = _nearest(point, axis, c)
    if _touches(face, point, axis, length, length_tol):
        return None
    piece = Piece(tuple(origin), tuple(axis), 360.0, 0.0)
    if not _volume_ok(solid, _swept_volume(face, piece), [piece], tol):
        return VOLUME
    if axis.cross(c - origin).dot(_normal(face)) > 0:  # turn against the cut's normal, as from a start face
        axis = -axis
    return Sweep(None, None, [Piece(tuple(origin), tuple(axis), 360.0, 0.0)], True, face)


def _forward(d, tol):
    """True if d's first component that is not about 0 is positive: of a pair of end faces matched both ways
    without a start face, the sweep runs this way (from the z = 0 end of an upright bar)."""
    return next((c > 0 for c in d if abs(c) > tol), True)


def _topology(solid):
    """(owners, face_edges, faces, edges): the set of face indexes holding each edge of solid, and of edge indexes of
    each face; then solid.Faces and solid.Edges, kept, as a walk asks for them at each step."""
    edges, faces = solid.Edges, solid.Faces
    index = {}  # hashCode -> edge indexes: the same edge hashes alike, so each face looks up its edges directly
    for n, e in enumerate(edges):
        index.setdefault(e.hashCode(), []).append(n)
    face_edges = [{n for g in f.Edges for n in index.get(g.hashCode(), ()) if edges[n].isSame(g)} for f in faces]
    owners = [{k for k, held in enumerate(face_edges) if n in held} for n in range(len(edges))]
    return owners, face_edges, faces, edges


def holed(solid):
    """True if solid's surface has a hole through it, as a closed sweep's has (a torus, or one in another): its Euler
    number V - E + F, each face counted 2 less its wires (1 without holes in it), is not above 0. A body in one piece
    without a hole has 2, so it cannot be a closed ring, which spares recognising it to find that out."""
    return len(solid.Vertexes) - len(solid.Edges) + sum(2 - len(f.Wires) for f in solid.Faces) <= 0


def _section(edges):
    """The planar face bounded by edges (closed wires, holes inside the outer one), or None when they bound none."""
    try:
        wires = [Part.Wire(group) for group in Part.sortEdges(edges)]
        if not all(w.isClosed() for w in wires):
            return None
        faces = Part.makeFace(wires, "Part::FaceMakerBullseye").Faces
    except (Part.OCCError, RuntimeError):  # edges that make no closed wires, or wires in different planes
        return None
    return faces[0] if len(faces) == 1 and _planar(faces[0]) else None


def _onward(face, lateral, back, tol):
    """face's normal turned away from the piece that ends on it: along the lateral edges where they reach it (back:
    the piece's start section, whose centre gives the way when no lateral edge does)."""
    n = _normal(face)
    for edge in lateral:
        u0, u1 = edge.ParameterRange
        for end, inner in ((u1, u1 - 0.01 * (u1 - u0)), (u0, u0 + 0.01 * (u1 - u0))):
            p = edge.valueAt(end)
            if face.distToShape(Part.Vertex(p))[0] <= tol:
                return n if n.dot(p - edge.valueAt(inner)) > 0 else -n
    return n if n.dot(face.CenterOfMass - back.CenterOfMass) > 0 else -n


def _merged(pieces, tol, length_tol):
    """pieces with each run of one screw motion joined (a path edge split in two, a helix made of several edges)."""
    out = [pieces[0]]
    for q in pieces[1:]:
        p = out[-1]
        axis = App.Vector(*p.axis)
        same = axis.dot(App.Vector(*q.axis)) >= 1 - tol and bool(p.angle) == bool(q.angle)
        if same and p.angle:
            off = App.Vector(*q.origin) - App.Vector(*p.origin)
            rise = abs(p.advance / p.angle - q.advance / q.angle) * 360
            same = (off - axis * axis.dot(off)).Length <= length_tol and rise <= length_tol
        out[-1:] = [Piece(p.origin, p.axis, p.angle + q.angle, p.advance + q.advance)] if same else [p, q]
    return out


_ANALYTIC = (Part.Plane, Part.Cylinder, Part.Cone, Part.Sphere, Part.Toroid)


def _volume_ok(solid, volume, pieces, tol):
    """True if volume, swept by pieces, is solid's within the relative tolerance (HELIX_VOLUME with a helical piece,
    FREE_FORM_VOLUME when a face of solid is free-form). A sweep with a helical piece is judged at HELIX_VOLUME only,
    deliberately: a helix's side faces are B-splines, so FREE_FORM_VOLUME would loosen every helix 800-fold
    (test_plain_pipe_helix_is_a_helix pins this)."""
    if any(p.angle and p.advance for p in pieces):
        tol = max(tol, HELIX_VOLUME)
    elif any(not isinstance(f.Surface, _ANALYTIC) for f in solid.Faces):  # a helical piece's own faces are B-splines
        tol = max(tol, FREE_FORM_VOLUME)
    return abs(solid.Volume - volume) <= tol * solid.Volume


_spread = {}  # face hashCode -> [(face, samples)], cleared with _boxes


def _spread_samples(face, m):
    """_samples of face on a grid made finer (3 m, 9 m) until half of m x m points lie on it: a face that runs along
    a whole strip fills little of its parameter rectangle, and the few grid points on it can lie on one line, about
    which the strip may then seem to tilt. Once per face while one body is recognised (a point on a face of a long
    outline takes about a millisecond to place)."""
    found = _spread.setdefault(face.hashCode(), [])
    for f, values in found:
        if f.isSame(face):
            return values
    values, n = _samples(face, m), m
    while 2 * len(values) < m * m and n < 50:
        n *= 3
        values = _samples(face, n)
    found.append((face, values))
    return values


def _motion_fit(faces, size):
    """The one screw motion (up to its extent) that keeps every face of faces invariant, as (origin, unit axis, rise
    per radian) with origin None for a translation (axis its direction) and rise 0 for a turn; fitted as _screw_fit
    does, None when no motion or more than one fits (a round straight wire turns and translates)."""
    at = [s for f in faces for s in _spread_samples(f, 6)]
    if len(at) < 6:
        return None
    points, normals = np.array([_array(p) for p, _ in at]), np.array([_array(n) for _, n in at])
    c = points.mean(axis=0)
    sv, vt = np.linalg.svd(np.hstack([np.cross(points - c, normals) / size, normals]), full_matrices=False)[1:]
    if sv[-1] > 1e-6 * sv[0] or sv[-2] < 1e-4 * sv[0]:
        return None
    x = vt[-1]
    k = np.linalg.norm(x[:3])
    if k < 1e-9:
        return None, App.Vector(*map(float, x[3:] / np.linalg.norm(x[3:]))), 0.0
    d, v = x[:3] / k, x[3:] * size / k
    origin, h = c + np.cross(d, v), float(d.dot(v))
    return App.Vector(*map(float, origin)), App.Vector(*map(float, d)), h


def _span_step(solid, cur, consumed, length_tol, size):
    """The next piece of a chain from section cur through faces that may span several pieces (a padded bent busbar's
    flat top and bottom): (piece, rebuild, end, used, far) or None. The piece's motion is the one that keeps the faces
    touching cur's boundary invariant; it reaches as far as the shortest of them (the largest fraction at which one of
    a face's vertices traces back to cur). used: the faces it holds whole; far: cur moved by the piece, or the end face
    (index end) it lands on."""
    faces = solid.Faces
    rim = Part.Compound(cur.Edges)
    group = [k for k, f in enumerate(faces) if k not in consumed and f.distToShape(rim)[0] <= length_tol]
    fit = _motion_fit([faces[k] for k in group], size) if group else None
    if fit is None:
        return None
    origin, d, h = fit
    c, inward = cur.CenterOfMass, -_normal(cur)
    reach = 2 * solid.BoundBox.DiagonalLength
    if origin is None:
        d = d if d.dot(inward) > 0 else -d
        whole = Piece(tuple(c), tuple(d), 0, reach)
    else:
        origin = _nearest(origin, d, c)
        if abs(h) * 2 * math.pi <= length_tol:
            h = 0.0
        if (d.cross(c - origin) + d * h).dot(inward) < 0:
            d = -d
        theta = 2 * math.pi if not h else min(MAX_TURN, reach / abs(h))
        whole = Piece(tuple(origin), tuple(d), math.degrees(theta), h * theta)
    reaches, used = [], []
    for k in group:
        phases = [_phase(v.Point, whole, cur, length_tol) for v in faces[k].Vertexes]
        if whole.angle == 360 and not whole.advance:
            # a whole turn brings a vertex of cur back onto it: its fraction 1 is the fraction 0, and which of the two
            # _phase finds nearer is rounding noise
            phases = [0.0 if s is not None and s > 1 - 1e-9 else s for s in phases]
        far = max((s for s in phases if s is not None), default=0.0)
        if far > 1e-9:
            reaches.append(far)
        if all(s is not None for s in phases):
            used.append((k, far))
    if not reaches:
        return None
    s = min(reaches)
    piece = Piece(whole.origin, whole.axis, whole.angle * s if whole.angle else 0, whole.advance * s)
    used = [k for k, far in used if far <= s + 1e-9]
    b = _moved(cur, piece)
    end = next((j for j, f in enumerate(faces) if j not in consumed and _planar(f) and _lands(b, f, length_tol)), None)
    bent = False
    if piece.angle and piece.advance:
        whole_faces = [faces[k] for k in used]
        bent = not _follows(cur, b, whole_faces, piece, FOLLOW_TOL * size)
    return piece, bent, end, used, b if end is None else faces[end]


def _covered(solid, skip, pieces, starts, tol):
    """True if each sample of each face of solid but those in skip rides one of pieces (from its start section)."""
    faces = solid.Faces
    boxed = _boxed(faces, tol)
    return all(
        any(_rides(p, piece, start, boxed, tol) for piece, start in zip(pieces, starts))
        for k, f in enumerate(faces)
        if k not in skip
        for p, _ in _samples(f, 5)
    )


def _walk(solid, i, topology, tol, length_tol, size):
    """(path length, Sweep) of solid as a chain of pieces walked from its flat face i to a flat end face. The reason
    the walk stops when it found a piece before (PATH, or the next piece's reason); None when face i starts no chain.
    Each step's piece is the faces not yet used that touch the current section; its far boundary, the edges it shares
    with other faces, is the next section (or the end face). Where those edges make no section (a face spans several
    pieces), the walk goes on by _span_step, and every face must then ride one of the pieces."""
    face_edges, faces = topology[1], topology[2]
    used, boundary, cur = {i}, face_edges[i], faces[i]
    pieces, starts, rebuild, volume, length, end, spanning = [], [], False, 0.0, 0.0, None, False
    global _where
    while end is None:
        _where = f"walking the path: piece {len(pieces) + 1}, {len(used)} of {len(faces)} faces"
        progress.detail(_where)
        step = _span_step(solid, cur, used, length_tol, size) if spanning else None
        if step is None and not spanning:
            step = _edge_step(solid, cur, used, boundary, topology, tol, length_tol, size)
            if step is None:
                spanning = True
                step = _span_step(solid, cur, used, length_tol, size)
        if step is None or isinstance(step, str):
            return (step or PATH) if pieces else None
        piece, bent, end, group, far = step
        if not group and end is None:
            return PATH if pieces else None
        pieces.append(piece)
        starts.append(cur)
        rebuild = rebuild or bent
        volume += _swept_volume(cur, piece)
        length += _length(cur, piece)
        used |= set(group)
        if not spanning:
            boundary = far
            cur = _moved(cur, piece)
        else:
            cur = far
    if spanning:
        if not _covered(solid, {i, end}, pieces, starts, length_tol):
            return PATH
    elif len(used) + 1 != len(faces):
        return PATH
    if not _volume_ok(solid, volume, pieces, tol):
        return VOLUME
    return length, Sweep(
        f"Face{i + 1}", f"Face{end + 1}", _merged(pieces, tol, length_tol), False, faces[i], rebuild, spanning
    )


def _edge_step(solid, cur, used, boundary, topology, tol, length_tol, size, closing=None, behind=()):
    """The next piece of a chain from section cur whose far boundary is made of edges (_walk): (piece, rebuild, end,
    group, far edges), a piece's reason, or None when the edges make no section. closing: (edges, face) of a closed
    walk's start section; a piece whose far boundary is those edges ends on it, with end CLOSES. behind: faces left
    out of the piece but not used (the closed walk's first step, which goes one way from its start section)."""
    owners, face_edges, faces, edges = topology
    end = None
    group = {k for k in range(len(faces)) if k not in used and k not in behind and face_edges[k] & boundary}
    inner = set().union(*(face_edges[k] for k in group))
    far = {n for n in inner - boundary if not owners[n] <= group}
    beyond = set().union(*(owners[n] for n in far)) - group
    if closing is not None and far and far == closing[0]:
        end, b = CLOSES, closing[1]
        nb = -_normal(b)
    elif not far or beyond & used:
        return None
    elif len(beyond) == 1 and face_edges[min(beyond)] == far and _planar(faces[min(beyond)]):
        end = min(beyond)
        b = faces[end]
        nb = _normal(b)
    else:
        b = _section([edges[n] for n in far])
        if b is None:
            return None
        nb = _onward(b, [edges[n] for n in inner - boundary - far], cur, length_tol)
    result = _piece(solid, cur, b, _normal(cur), nb, [faces[k] for k in sorted(group)], tol, length_tol, size)
    if not isinstance(result, tuple):
        return result or PATH
    piece, bent = result
    return piece, bent, end, group, far


def _smooth(edge, f, g):
    """True if faces f and g meet along edge (at its middle) without a corner: their outward normals agree."""
    u0, u1 = edge.ParameterRange
    p = edge.valueAt((u0 + u1) / 2)
    n = [face.normalAt(*face.Surface.parameter(p)) for face in (f, g)]
    return n[0].dot(n[1]) >= 1 - SMOOTH


def _joints(solid, topology, length_tol):
    """The flat sections of solid bounded by edges along which two faces meet without a corner (the joints of a closed
    chain), none a face of solid: [(section face, its edge indexes)], each once."""
    owners, face_edges, faces, edges = topology
    vertexes = solid.Vertexes
    smooth = [
        n
        for n, e in enumerate(edges)
        if len(owners[n]) == 2 and e.Length > length_tol and _smooth(e, *(faces[k] for k in owners[n]))
    ]
    ends = {n: {next(i for i, w in enumerate(vertexes) if w.isSame(v)) for v in edges[n].Vertexes} for n in smooth}
    at = {}  # vertex index -> the smooth edges there
    for n in smooth:
        for i in ends[n]:
            at.setdefault(i, []).append(n)
    # the planes to look in: of each curved smooth edge, and of each two that meet
    seeds = [(n,) for n in smooth if not isinstance(edges[n].Curve, Part.Line)]
    seeds += [(a, b) for there in at.values() for k, a in enumerate(there) for b in there[k + 1 :]]
    out, seen = [], set()
    for seed in seeds:
        plane = Part.Compound([edges[n] for n in seed]).findPlane()
        if plane is None:
            continue
        c, normal = plane.Position, plane.Axis
        members = set()
        for n in smooth:
            u0, u1 = edges[n].ParameterRange
            if all(abs(normal.dot(edges[n].valueAt(u0 + (u1 - u0) * k / 4) - c)) <= length_tol for k in range(5)):
                members.add(n)
        while members:  # each connected loop of them
            loop, todo = set(), [members.pop()]
            while todo:
                n = todo.pop()
                loop.add(n)
                near = {m for m in members if ends[m] & ends[n]}
                members -= near
                todo.extend(near)
            key = frozenset(loop)
            if key in seen or key in face_edges:
                continue
            seen.add(key)
            section = _section([edges[n] for n in loop])
            if section is not None:
                out.append((section, set(loop)))
    return out


def _closed_walk(solid, section, edges, topology, tol, length_tol, size):
    """(path length, Sweep) of solid as a closed chain walked from section (a joint from _joints, edges its edge
    indexes) the way its normal points, until a piece ends back on it. The reason the walk stops when it found a piece
    before; None when section starts no closed chain (an open chain's joint: the walk reaches an end face)."""
    face_edges, faces = topology[1], topology[2]
    c, forward = section.CenterOfMass, _normal(section)
    behind = {k for k, f in enumerate(faces) if face_edges[k] & edges and forward.dot(f.CenterOfMass - c) < 0}
    start = section.copy()
    start.reverse()  # its outward normal back along the path, as a start face's
    used, boundary, cur = set(), edges, start
    pieces, rebuild, volume, length = [], False, 0.0, 0.0
    while True:
        step = _edge_step(solid, cur, used, boundary, topology, tol, length_tol, size, (edges, start), behind)
        if step is None or isinstance(step, str):
            return (step or PATH) if pieces else None
        piece, bent, end, group, far = step
        if end not in (None, CLOSES) or not group:
            return None
        pieces.append(piece)
        rebuild = rebuild or bent
        volume += _swept_volume(cur, piece)
        length += _length(cur, piece)
        used |= set(group)
        behind = ()
        if end == CLOSES:
            break
        boundary = far
        cur = _moved(cur, piece)
    if len(used) != len(faces):
        return PATH
    if not _volume_ok(solid, volume, pieces, tol):
        return VOLUME
    return length, Sweep(None, None, _merged(pieces, tol, length_tol), True, start, rebuild)


def _recognise(solid, start, label, tol):
    """recognise with start a 0-based face index or None; label names the start face in the reason. Of several
    sweeps the longest path wins, measured at the profile's centre of mass, chains included (a padded bent busbar
    is a chain along its path, not a straight sweep through its thickness)."""
    faces = solid.Faces
    size = max(1.0, solid.BoundBox.DiagonalLength)
    length_tol = tol * size
    reach = 2 * solid.BoundBox.DiagonalLength
    planar = [k for k, f in enumerate(faces) if _planar(f)]
    if start is not None and start not in planar:
        return NOT_AN_END.format(face=label)
    starts = planar if start is None else [start]
    reasons, best = [], None  # best: (path length, Sweep)
    global _where
    tries = 0  # end face pairs tried as one piece, for the progress detail
    for n, i in enumerate(starts):
        _where = f"end face {n + 1} of {len(starts)}"
        progress.detail(_where)
        a = faces[i]
        na = _normal(a)
        for j in planar:
            b = faces[j]
            if j == i or abs(a.Area - b.Area) > tol * max(a.Area, b.Area):
                continue
            nb = _normal(b)
            if na.dot(nb) <= -1 + tol:
                d = b.CenterOfMass - a.CenterOfMass
                if d.Length < length_tol or (start is None and not _forward(d, length_tol)):
                    continue  # without a start face, each pair is tried one way: the other is the same sweep reversed
            others = [f for k, f in enumerate(faces) if k not in (i, j)]
            tries += 1
            _where = f"end face {n + 1} of {len(starts)}, try {tries}"
            result = _piece(solid, a, b, na, nb, others, tol, length_tol, size)
            if not isinstance(result, tuple):
                if result:
                    reasons.append(result)
                continue
            piece, rebuild = result
            if piece.angle and not piece.advance:
                point, axis = App.Vector(*piece.origin), App.Vector(*piece.axis)
                if _touches(a, point, axis, reach + (a.CenterOfMass - point).Length, length_tol):
                    continue
            if not _volume_ok(solid, _swept_volume(a, piece), [piece], tol):
                reasons.append(VOLUME)
                continue
            path = _length(a, piece)
            if best is None or path > best[0] + length_tol:
                best = (path, Sweep(f"Face{i + 1}", f"Face{j + 1}", [piece], False, a, rebuild))
    if start is None:
        ring = _ring(solid, tol, length_tol)
        if isinstance(ring, Sweep):
            path = _length(ring.face, ring.pieces[0])
            if best is None or path > best[0] + length_tol:
                best = (path, ring)
        elif ring is not None and not (ring == NO_AXIS and planar):  # with flat faces, the end faces are wrong
            reasons.append(ring)
    if planar:
        topology, stops = _topology(solid), []
        for i in starts:
            chain = _walk(solid, i, topology, tol, length_tol, size)
            if isinstance(chain, str):
                stops.append(chain)
            elif chain is not None and (best is None or chain[0] > best[0] + length_tol):
                best = chain
        reasons = reasons or stops  # a walk's reason only when no single piece gave one
    if start is None and best is None:  # no end faces: a closed chain, cut at a joint
        topology = _topology(solid)
        for section, edges in _joints(solid, topology, length_tol):
            chain = _closed_walk(solid, section, edges, topology, tol, length_tol, size)
            if isinstance(chain, str):
                reasons.append(chain)
            elif chain is not None:
                best = chain
                break
    if best:
        return best[1]
    for reason in (TWISTS, PATH, SIDE_FACE, VOLUME, NO_AXIS):
        if reason in reasons:
            return reason
    return NO_END if start is None else NOT_AN_END.format(face=label)


def recognise(solid, start_face=None, tol=1e-6):
    """The Sweep solid is, or the reason it is not one (a string). start_face: a face name of solid ("Face3") to
    sweep from; without it, any flat end face (the longest sweep when several match), or a closed ring's cut."""
    start = None if start_face is None else int(start_face[4:]) - 1
    _forget()
    try:
        return _recognise(solid, start, start_face, tol)
    finally:
        _forget()


def _piece_solid(face, piece):
    """face swept along piece: extruded, revolved, or piped along a helix in Frenet mode (each wire of face piped, the
    holes cut out)."""
    o, d = App.Vector(*piece.origin), App.Vector(*piece.axis)
    if not piece.angle:
        return face.extrude(d * piece.advance)
    if not piece.advance:
        return face.revolve(o, d, piece.angle)
    c = face.CenterOfMass
    o = _nearest(o, d, c)
    x = c - o
    rc = x.Length
    x.normalize()
    up = d if piece.advance > 0 else -d
    y = up.cross(x)
    pitch = 2 * math.pi * abs(piece.advance / math.radians(piece.angle))
    helix = Part.makeHelix(float(pitch), float(abs(piece.advance)), float(rc), 0.0, bool(piece.advance < 0))
    helix.transformShape(App.Matrix(x.x, y.x, up.x, o.x, x.y, y.y, up.y, o.y, x.z, y.z, up.z, o.z, 0, 0, 0, 1))
    spine = Part.Wire(helix.Edges)
    outer = face.OuterWire
    solids = []
    for wire in [outer] + [w for w in face.Wires if not w.isSame(outer)]:
        mk = Part.BRepOffsetAPI.MakePipeShell(spine)
        mk.setFrenetMode(True)
        mk.setTolerance(1e-7, 1e-7, 1e-9)
        mk.add(wire, False, False)
        mk.build()
        mk.makeSolid()
        solids.append(mk.shape())
    out = solids[0]
    for hole in solids[1:]:
        out = out.cut(hole)
    return out


def _apart(a, b):
    """The largest distance of points sampled on the faces of a (8 x 8, inside their trims) from b's faces, and of
    b's from a's."""
    worst = 0.0
    for p, q in ((a, b), (b, a)):
        faces = Part.Compound(q.Faces)
        for f in p.Faces:
            for point, _ in _samples(f, 8):
                worst = max(worst, faces.distToShape(Part.Vertex(point))[0])
    return worst


def rebuilt(solid, sweep):
    """solid made anew from sweep's profile along its pieces (a helical one piped in Frenet mode, so that its edges
    follow the screw), or None when that solid is not solid: a point of one more than FOLLOW_TOL x size from the
    other. Once per solid and Sweep while memo is kept (the Sweep then comes from memo, which keeps it)."""
    if memo is None:
        return _rebuilt(solid, sweep)
    return remembered(("rebuilt", solid.exportBrepToString(), id(sweep)), lambda: _rebuilt(solid, sweep))


def _rebuilt(solid, sweep):
    """rebuilt, not remembered."""
    size = max(1.0, solid.BoundBox.DiagonalLength)
    try:
        face, parts = sweep.face, []
        for piece in sweep.pieces:
            parts.append(_piece_solid(face, piece))
            moved = _moved(face, piece)
            if piece.angle and piece.advance:
                # the next piece starts from the pipe's own end face: the screw puts the vertices 2e-5 from the pipe's
                # after 2 turns, and the fuse then split the joint's edges in two (a corner without a swept node)
                ends = [f for f in parts[-1].Faces if isinstance(f.Surface, Part.Plane)]
                c = moved.CenterOfMass
                moved = min(ends, key=lambda f: f.CenterOfMass.distanceToPoint(c), default=moved)
            face = moved
        out = parts[0] if len(parts) == 1 else parts[0].multiFuse(parts[1:])
    except (Part.OCCError, RuntimeError):
        return None
    if len(out.Solids) != 1 or not out.isValid():
        return None
    out = out.Solids[0]
    return out if _apart(out, solid) <= FOLLOW_TOL * size else None


def rebuilt_shape(shape, result):
    """shape with each solid whose Sweep (result: recognise_body's list) is to be rebuilt replaced by rebuilt; shape
    itself when none is. A rebuild that does not match keeps its solid (validation refuses such a body)."""
    if not any(s.rebuild for s in result):
        return shape
    solids = [(rebuilt(solid, s) or solid) if s.rebuild else solid for solid, s in zip(shape.Solids, result)]
    return solids[0] if len(solids) == 1 else Part.makeCompound(solids)


def remembered(key, make):
    """make() once per key while memo is kept (else every time)."""
    if memo is None:
        return make()
    if key not in memo:
        memo[key] = make()
    return memo[key]


RECENT = 16  # recognitions kept between calls, the least recently used dropped first
_recent = OrderedDict()  # recognise_body's key -> its result


def recognise_body(shape, start_faces=(), tol=1e-6):
    """One Sweep per solid of shape, in shape.Solids order, or the first refusal (a string, prefixed "solid k: " when
    there are several solids). start_faces: face names of shape, each matched to the solid holding it. Once per shape
    (its BREP): recognising a body of hundreds of faces takes long, and Validate, Generate mesh and the job each ask."""
    key = ("recognise", hashlib.sha1(shape.exportBrepToString().encode()).hexdigest(), tuple(start_faces), tol)
    if memo is not None and key in memo:
        return memo[key]
    if key in _recent:
        _recent.move_to_end(key)
    else:
        _forget()
        try:
            _recent[key] = _recognise_body(shape, start_faces, tol)
        finally:
            _forget()
        while len(_recent) > RECENT:
            _recent.popitem(last=False)
    if memo is not None:
        memo[key] = _recent[key]
    return _recent[key]


def _recognise_body(shape, start_faces, tol):
    """recognise_body, not remembered."""
    solids = shape.Solids
    starts = {}
    for name in start_faces:
        face = shape.getElement(name)
        owner = next(
            ((s, k) for s, solid in enumerate(solids) for k, f in enumerate(solid.Faces) if f.isSame(face)), None
        )
        if owner is None:
            return NOT_AN_END.format(face=name)
        starts.setdefault(owner[0], (owner[1], name))
    if not solids:
        return NO_END
    result = []
    for s, solid in enumerate(solids):
        start, label = starts.get(s, (None, None))
        sweep = _recognise(solid, start, label, tol)
        if isinstance(sweep, str):
            return f"solid {s + 1}: {sweep}" if len(solids) > 1 else sweep
        result.append(sweep)
    return result


def section_names(shape, found):
    """[(start, end)] per Sweep of found (recognise_body's list for shape): the names in shape of that solid's start
    and end face; (None, None) for a closed sweep, which has no end faces."""
    names = []
    for solid, sweep in zip(shape.Solids, found):
        if sweep.closed:
            names.append((None, None))
            continue
        pair = []
        for label in (sweep.profile, sweep.end):
            face = solid.Faces[int(label[4:]) - 1]  # Sweep names index the solid's own faces
            pair.append(next(f"Face{k}" for k, f in enumerate(shape.Faces, 1) if f.isSame(face)))
        names.append(tuple(pair))
    return names


def on_face(shape, face_name, sub):
    """True when sub (a FaceN, EdgeN or VertexN of shape) is the face face_name, or an edge or vertex of it."""
    face, element = shape.getElement(face_name), shape.getElement(sub)
    if element.ShapeType == "Face":
        return element.isSame(face)
    parts = face.Edges if element.ShapeType == "Edge" else face.Vertexes
    return any(element.isSame(p) for p in parts)
