"""Catalogue of swept bodies built with FreeCAD's Part API, for the recognition and mesh tests.

PROFILES makes the wires of a profile (first the outline, then the holes) in the XY plane about the origin, KINDS makes
a body from such wires, CASES lists the (kind, profile) pairs with what the recogniser must say about each."""

import json
import math
import os
import subprocess
import sys
import time
from collections import namedtuple

import FreeCAD as App
import gmsh
import Part

from emsolution import sweeps

from .test_mesher import MESHER, inner_free_faces

REFUSALS = (sweeps.NO_END, sweeps.PATH, sweeps.TWISTS, sweeps.SIDE_FACE, sweeps.VOLUME, sweeps.NO_AXIS)

Case = namedtuple("Case", "kind profile scale expect later")


def _vec(p):
    return App.Vector(*p) if len(p) == 3 else App.Vector(p[0], p[1], 0)


def _polygon(points):
    return Part.makePolygon([_vec(p) for p in points] + [_vec(points[0])])


def _circle(r):
    return Part.Wire(Part.Circle(App.Vector(0, 0, 0), App.Vector(0, 0, 1), r).toShape())


def _rect(s):
    return [_polygon([(-3 * s, -1.5 * s), (3 * s, -1.5 * s), (3 * s, 1.5 * s), (-3 * s, 1.5 * s)])]


def _rounded(s):
    """6 x 3 rectangle with corner radius 0.8: four lines and four arcs, counter-clockwise from the bottom edge."""
    w, h, r = 3 * s, 1.5 * s, 0.8 * s
    c = math.cos(math.pi / 4) * r
    lines = [
        ((-w + r, -h), (w - r, -h)),
        ((w, -h + r), (w, h - r)),
        ((w - r, h), (-w + r, h)),
        ((-w, h - r), (-w, -h + r)),
    ]
    centres = [(w - r, -h + r, 1, -1), (w - r, h - r, 1, 1), (-w + r, h - r, -1, 1), (-w + r, -h + r, -1, -1)]
    edges = []
    for k, ((a, b), (cx, cy, sx, sy)) in enumerate(zip(lines, centres)):
        edges.append(Part.makeLine(_vec(a), _vec(b)))
        edges.append(Part.Arc(_vec(b), _vec((cx + sx * c, cy + sy * c)), _vec(lines[(k + 1) % 4][0])).toShape())
    return [Part.Wire(edges)]


def _dee(s):
    arc = Part.Arc(_vec((0, -2 * s)), _vec((2 * s, 0)), _vec((0, 2 * s))).toShape()
    return [Part.Wire([arc, Part.makeLine(_vec((0, 2 * s)), _vec((0, -2 * s)))])]


def _spline(s):
    """A periodic B-spline through 12 points of a lobed ellipse (semi-axes 3 and 2, three lobes of 25 %)."""
    points = []
    for k in range(12):
        t = 2 * math.pi * k / 12
        f = 1 + 0.25 * math.cos(3 * t)
        points.append(App.Vector(3 * math.cos(t) * f * s, 2 * math.sin(t) * f * s, 0))
    curve = Part.BSplineCurve()
    curve.interpolate(points, PeriodicFlag=True)
    return [Part.Wire(curve.toShape())]


PROFILES = {
    "rect": _rect,
    "disc": lambda s: [_circle(1.5 * s)],
    "ellipse": lambda s: [Part.Wire(Part.Ellipse(App.Vector(0, 0, 0), 3 * s, 1.5 * s).toShape())],
    "rounded": _rounded,
    "L": lambda s: [_polygon([(x * s, y * s) for x, y in [(-3, -3), (3, -3), (3, -1), (-1, -1), (-1, 3), (-3, 3)]])],
    "tube": lambda s: [_circle(2 * s), _circle(1.2 * s)],
    "dee": _dee,
    "spline": _spline,
}


def placed(shape, point, tangent, x=None):
    """shape (made in XY about the origin) with its normal Z along tangent at point, its X along x if given."""
    t = App.Vector(tangent).normalize()
    if x is None:
        rot = App.Rotation(App.Vector(0, 0, 1), t)
    else:
        xx = App.Vector(x) - t * t.dot(App.Vector(x))
        xx.normalize()
        rot = App.Rotation(xx, t.cross(xx), t, "ZXY")
    out = shape.copy()
    out.Placement = App.Placement(App.Vector(point), rot)
    return out


def pipe(wires, path, frenet=True, transition=0, x=None, aux=None):
    """The solid of each wire piped along path (Part.BRepOffsetAPI.MakePipeShell), the holes cut from the first."""
    edge = path.Edges[0]
    point, tangent = edge.valueAt(edge.FirstParameter), edge.tangentAt(edge.FirstParameter)
    solids = []
    for w in wires:
        shell = Part.BRepOffsetAPI.MakePipeShell(path)
        shell.setFrenetMode(frenet)
        shell.setTransitionMode(transition)
        if aux is not None:
            shell.setAuxiliarySpine(aux, True, 0)
        shell.add(placed(w, point, tangent, x))
        shell.build()
        shell.makeSolid()
        solids.append(shell.shape())
    out = solids[0]
    for hole in solids[1:]:
        out = out.cut(hole)
    return out.Solids[0]


def _face(wires):
    return Part.makeFace(wires, "Part::FaceMakerBullseye")


def _extrude(dx):
    return lambda wires: _face(wires).extrude(App.Vector(dx, 0, 20))


def _revolve(angle):
    def make(wires):
        face = _face(wires)
        face.rotate(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 90)
        face.translate(App.Vector(10, 0, 0))
        return face.revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), angle)

    return make


def _line(a, b):
    return Part.makeLine(_vec(a), _vec(b))


def _arc(a, b, c):
    return Part.Arc(_vec(a), _vec(b), _vec(c)).toShape()


def _bend_path():
    mid = (10 - 10 * math.cos(math.pi / 4), 0, 20 + 10 * math.sin(math.pi / 4))
    return Part.Wire(
        [_line((0, 0, 0), (0, 0, 20)), _arc((0, 0, 20), mid, (10, 0, 30)), _line((10, 0, 30), (30, 0, 30))]
    )


def _racetrack_path():
    edges = [
        _line((0, 0, 0), (0, 0, 20)),
        _arc((0, 0, 20), (8, 0, 28), (16, 0, 20)),
        _line((16, 0, 20), (16, 0, 0)),
        _arc((16, 0, 0), (8, 0, -8), (0, 0, 0)),
    ]
    return Part.Wire(edges)


def _spline_path(points, **tangents):
    curve = Part.BSplineCurve()
    curve.interpolate([_vec(p) for p in points], **tangents)
    return Part.Wire(curve.toShape())


def _spiral_path():
    radii = [6 + 5 * k / 24 for k in range(49)]
    angles = [2 * math.pi * k / 24 for k in range(49)]
    return _spline_path([(r * math.cos(t), r * math.sin(t), 0) for r, t in zip(radii, angles)])


def _twisted(wires):
    line = Part.Wire(_line((0, 0, 0), (0, 0, 20)))
    return pipe(wires, line, frenet=False, aux=Part.Wire(Part.makeHelix(80, 20, 5)))


def _taper(wires):
    def ruled(w):
        top = w.copy()
        top.scale(0.6)
        top.translate(App.Vector(0, 0, 20))
        return Part.makeLoft([w, top], True, True)

    out = ruled(wires[0])
    for hole in wires[1:]:
        out = out.cut(ruled(hole))
    return out.Solids[0]


def _loft(_wires):
    top = PROFILES["disc"](1.0)[0]
    top.translate(App.Vector(0, 0, 20))
    return Part.makeLoft([PROFILES["rect"](1.0)[0], top], True, False)


def _moved_bend(wires):
    body = pipe(wires, _bend_path())
    body.rotate(App.Vector(1, 2, 3), App.Vector(1, 1, 0), 37)
    body.translate(App.Vector(50, -30, 20))
    return body


def _scaled_bend(factor):
    """The bend body scaled as a whole by factor about the origin."""

    def make(wires):
        body = pipe(wires, _bend_path())
        body.scale(factor, App.Vector(0, 0, 0))
        assert body.isValid()
        return body

    return make


def _corner_path():
    return Part.Wire([_line((0, 0, 0), (0, 0, 20)), _line((0, 0, 20), (20, 0, 20))])


def _facets(wires):
    """The extruded body of wires as a faceted solid: one planar face per triangle of its tessellation."""
    points, triangles = _extrude(0)(wires).tessellate(0.2)
    faces = [Part.Face(Part.makePolygon([points[i] for i in (a, b, c, a)])) for a, b, c in triangles]
    solid = Part.Solid(Part.Shell(faces))
    assert solid.isValid()
    return solid


def _two_bars(wires):
    bar = _extrude(0)(wires)
    other = bar.copy()
    other.translate(App.Vector(20, 0, 0))
    return Part.makeCompound([bar, other])


_SPLINE2D = [(0, 0, 0), (2, 0, 10), (8, 0, 20), (10, 0, 30)]
_SPLINE3D = [(0, 0, 0), (3, 2, 10), (8, 8, 18), (6, 14, 28), (0, 16, 40)]
_UP = App.Vector(0, 0, 1)

KINDS = {
    "extrude": _extrude(0),
    "oblique": _extrude(4),
    "revolve90": _revolve(90),
    "revolve180": _revolve(180),
    "revolve270": _revolve(270),
    "ring": _revolve(360),
    "bend": lambda wires: pipe(wires, _bend_path()),
    "bend_nofrenet": lambda wires: pipe(wires, _bend_path(), frenet=False),
    "racetrack": lambda wires: pipe(wires, _racetrack_path(), x=(0, 1, 0)),
    "helix": lambda wires: pipe(wires, Part.makeHelix(6, 12, 10), x=(1, 0, 0)),
    "helix_nofrenet": lambda wires: pipe(wires, Part.makeHelix(6, 12, 10), frenet=False, x=(1, 0, 0)),
    "twisted": _twisted,
    "spline2d": lambda wires: pipe(wires, _spline_path(_SPLINE2D, InitialTangent=_UP, FinalTangent=_UP)),
    "spline2d_nofrenet": lambda wires: pipe(
        wires, _spline_path(_SPLINE2D, InitialTangent=_UP, FinalTangent=_UP), frenet=False
    ),
    "spline3d": lambda wires: pipe(wires, _spline_path(_SPLINE3D, InitialTangent=_UP)),
    "spline3d_nofrenet": lambda wires: pipe(wires, _spline_path(_SPLINE3D, InitialTangent=_UP), frenet=False),
    "conical_helix": lambda wires: pipe(wires, Part.makeHelix(6, 12, 10, 15), x=(1, 0, 0)),
    "spiral": lambda wires: pipe(wires, _spiral_path(), x=(0, 0, 1)),
    "ellipse_arc": lambda wires: pipe(
        wires, Part.Wire(Part.Ellipse(App.Vector(15, 0, 0), 15, 8).toShape(math.pi, 1.5 * math.pi))
    ),
    "taper": _taper,
    "loft": _loft,
    "moved_bend": _moved_bend,
    "bend_big": _scaled_bend(50.0),
    "bend_small": _scaled_bend(0.02),
    "corner_transformed": lambda wires: pipe(wires, _corner_path(), frenet=False, transition=0),
    "corner_right": lambda wires: pipe(wires, _corner_path(), frenet=False, transition=1),
    "corner_round": lambda wires: pipe(wires, _corner_path(), frenet=False, transition=2),
    "facets": _facets,
    "two_bars": _two_bars,
}


def _cases(kind, profiles, expect, scale=1.0, later=False):
    return [Case(kind, p, scale, expect, later) for p in profiles]


_BEND = "straight+turn+straight"
_RACETRACK = "straight+turn+straight+turn closed"

CASES = (
    _cases("extrude", ["rect", "disc", "ellipse", "L", "tube", "dee", "rounded"], "straight")
    + _cases("extrude", ["spline"], "straight")
    + _cases("oblique", ["rect"], "straight")
    + _cases("revolve90", ["rect"], "turn")
    + _cases("revolve180", ["L"], "turn")
    + _cases("revolve270", ["spline"], "turn")
    + _cases("ring", ["rect", "disc", "tube", "spline"], "turn closed")
    + _cases("twisted", ["rect", "L"], "helix")
    + _cases("bend", ["rect", "disc", "L", "tube", "rounded", "spline"], _BEND)
    + _cases("bend_nofrenet", ["rect", "disc"], _BEND)
    + _cases("moved_bend", ["rect"], _BEND)
    + _cases("bend_big", ["rect"], _BEND)
    + _cases("bend_small", ["rect"], _BEND)
    + _cases("racetrack", ["rect"], _RACETRACK, 0.5)
    + _cases("racetrack", ["disc"], _RACETRACK, 0.6)
    + _cases("helix", ["rect"], "helix", 0.25)
    + _cases("helix", ["disc"], "helix", 0.5)
    + _cases("helix_nofrenet", ["disc"], "helix rebuild", 0.5)
    + _cases("helix_nofrenet", ["rect"], sweeps.TWISTS, 0.25, True)
    + _cases("two_bars", ["rect"], "straight")
    + _cases("spline2d", ["rect"], sweeps.SIDE_FACE, later=True)
    + _cases("spline2d", ["disc"], sweeps.PATH, later=True)  # exact face boxes: the ends match, the path is the reason
    + _cases("spline2d_nofrenet", ["rect"], sweeps.SIDE_FACE, later=True)
    + _cases("spline3d", ["rect"], sweeps.NO_END, later=True)
    + _cases("spline3d_nofrenet", ["rect"], sweeps.NO_END, later=True)
    + _cases("spline3d_nofrenet", ["disc"], sweeps.PATH, later=True)
    + _cases("conical_helix", ["rect"], sweeps.NO_END, 0.25, True)
    + _cases("spiral", ["rect"], sweeps.NO_END, 0.25, True)
    + _cases("spiral", ["disc"], sweeps.PATH, 0.5, True)
    + _cases("ellipse_arc", ["rect"], "straight", later=True)
    + _cases("taper", ["rect", "disc"], sweeps.NO_END)
    + _cases("loft", ["rect"], sweeps.NO_END)
    + _cases("corner_transformed", ["rect"], sweeps.SIDE_FACE)
    + _cases("corner_transformed", ["disc"], sweeps.PATH)
    + _cases("corner_right", ["rect"], sweeps.SIDE_FACE)
    + _cases("corner_right", ["disc"], sweeps.PATH)
    + _cases("corner_round", ["rect"], sweeps.SIDE_FACE)
    + _cases("corner_round", ["disc"], sweeps.PATH)
    + _cases("facets", ["rect"], sweeps.SIDE_FACE)
)


def case_id(case):
    """ "bend-rect", with "-x0.25" appended for a profile scale other than 1."""
    return f"{case.kind}-{case.profile}" + ("" if case.scale == 1 else f"-x{case.scale:g}")


def build(case):
    """The body of the case."""
    return KINDS[case.kind](PROFILES[case.profile](case.scale))


def pieces_text(sweep):
    """The piece kinds joined by +: straight (angle 0), turn (advance 0) or helix; then closed and rebuild if so."""
    names = ["straight" if p.angle == 0 else "turn" if p.advance == 0 else "helix" for p in sweep.pieces]
    return "+".join(names) + (" closed" if sweep.closed else "") + (" rebuild" if sweep.rebuild else "")


MeshResult = namedtuple("MeshResult", "returncode output seconds types min_sj volume off free")


def _write_job(shape, folder, skin, section=None):
    """The job of one swept body in an air box, as jobwriter writes it; returns the job's path and the air box.
    section: the "section" block of each solid (the items on its section face), or none."""
    result = sweeps.recognise_body(shape)
    assert not isinstance(result, str), result
    geometry = os.path.join(folder, "geometry")
    os.makedirs(geometry, exist_ok=True)
    sweeps.rebuilt_shape(shape, result).exportBrep(os.path.join(geometry, "vol_1.brep"))
    box = result[0].face.BoundBox
    d = sorted([box.XLength, box.YLength, box.ZLength])[1]  # a flat face: its thinnest extent is about 0
    solids = []
    for k, sweep in enumerate(result, 1):
        sweep.face.exportBrep(os.path.join(geometry, f"sweep_1_{k}.brep"))
        pieces = [
            {"origin": list(p.origin), "axis": list(p.axis), "angle": p.angle, "advance": p.advance}
            for p in sweep.pieces
        ]
        solids.append({"profile": f"geometry/sweep_1_{k}.brep", "closed": sweep.closed, "pieces": pieces})
        if section:
            solids[-1]["section"] = section
    bb = shape.BoundBox
    pad = bb.DiagonalLength / 2
    air_box = (
        bb.XMin - pad,
        bb.YMin - pad,
        bb.ZMin - pad,
        bb.XLength + 2 * pad,
        bb.YLength + 2 * pad,
        bb.ZLength + 2 * pad,
    )
    air = Part.makeBox(*air_box[3:], App.Vector(*air_box[:3]))
    air.exportBrep(os.path.join(geometry, "air.brep"))
    job = {
        "model_name": "Model",
        "mesh_file": os.path.join(folder, "pre_geom.msh"),
        "volumes": [{"mat_id": 1, "name": "Body", "file": "geometry/vol_1.brep", "size": 0.2 * d}],
        "surfaces": [],
        "sizes": [],
        "air": {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.25 * bb.DiagonalLength},
        "swept": [
            {
                "name": "Body",
                "mat_id": 1,
                "path_size": 4 * 0.15 * d,
                "section_size": 0.15 * d,
                "recombine": False,
                "skin": skin,
                "solids": solids,
            }
        ],
    }
    path = os.path.join(folder, "job.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    return path, air_box


def _read_mesh(path, shape, air_box):
    """(types, min_sj, volume, off, free) of the mesh file."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        # the body is MAT_ID 1 in the job _write_job writes, and the mesher names physical groups by MAT_ID
        entities = gmsh.model.getEntitiesForPhysicalGroup(3, 1)
        types, quality, volume = set(), [], 0.0
        for e in entities:
            kinds, tags = gmsh.model.mesh.getElements(3, e)[:2]
            for kind, ts in zip(kinds, tags):
                types.add(gmsh.model.mesh.getElementProperties(int(kind))[0])
                quality += list(gmsh.model.mesh.getElementQualities(ts, "minSJ"))
                volume += float(sum(gmsh.model.mesh.getElementQualities(ts, "volume")))
        nodes = []
        for _, f in gmsh.model.getBoundary([(3, e) for e in entities], combined=True, oriented=False):
            nodes += list(gmsh.model.mesh.getNodes(2, f, True)[1].reshape(-1, 3))
        far = 0.0
        for xyz in nodes[:: max(1, len(nodes) // 200)][:200]:
            vertex = Part.Vertex(App.Vector(*[float(x) for x in xyz]))
            far = max(far, min(vertex.distToShape(shell)[0] for shell in shape.Shells))
        return types, min(quality), volume, far / shape.BoundBox.DiagonalLength, len(inner_free_faces(air_box))
    finally:
        gmsh.finalize()


def mesh_case(shape, folder, skin=None, timeout=180, section=None):
    """Mesh shape (one swept body) in an air box with the mesher process, in folder; a MeshResult (section: as in
    _write_job). A timeout gives returncode None and None for the mesh fields."""
    path, air_box = _write_job(shape, folder, skin, section)
    start = time.time()
    try:
        run = subprocess.run(
            [sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except subprocess.TimeoutExpired as e:
        out = e.stdout or b""
        out = out if isinstance(out, str) else out.decode(errors="replace")
        return MeshResult(None, out, time.time() - start, None, None, None, None, None)
    output = run.stdout + run.stderr
    if run.returncode != 0:
        return MeshResult(run.returncode, output, time.time() - start, None, None, None, None, None)
    seconds = time.time() - start
    return MeshResult(0, output, seconds, *_read_mesh(os.path.join(folder, "pre_geom.msh"), shape, air_box))
