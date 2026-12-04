"""The rows of the refinement catalogue (spec 9): Stage 1 (RN-01..RN-10), Refine Near in ordinary Studies, and Stage 2
(RN-S1..RN-S6), Refine Near in Studies with Symmetric Groups, Stage 3 (AG-01..AG-S2), Air Grading, and Stage 4
(SL-01..SL-10), Skin Layer, Swept Body Stages 1 to 4 (SW-01..SW-14, SW-S1..SW-S3), the Swept Body catalogue of the
swept section mesh's Stage 1 (SW-15..SW-25d), 3D prism layers (PL-01..PL-04, PL-S1) and the Skin Layer's size along the
surface (SA-01a..SA-10, SA-S1..SA-S3) and the 2D quad layers at corners (SC-01..SC-11, SC-R1..SC-R6,
SC-S1..SC-S10). Each row is (id, title, build,
expected, picture): build() makes the Study in a new document and returns it;
expected is "meshes" or a phrase of the refusal; picture holds the hints of render.render ({"clip": axis, "at": value}
cuts a 3D mesh at axis = value, {"zoom": (x0, y0, x1, y1)} shows that box of the drawing's plane). A row may also carry
after(folder) (see AFTER), a check of its meshes. Sizes in mm, default mesh size 4."""

import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "freecad_addon"))
sys.path.insert(0, ROOT)

import FreeCAD as App  # noqa: E402 - after the add-on path
import Part  # noqa: E402

# Importing FreeCAD puts its Mod folders first on sys.path, with the installed add-on (a junction to whichever checkout
# last ran install-addon). This checkout's copy goes in front of them again, so the catalogue meshes with this code.
sys.path.insert(0, os.path.join(ROOT, "freecad_addon"))
for _name in [n for n in sys.modules if n == "emsolution" or n.startswith("emsolution.")]:
    del sys.modules[_name]

from emsolution import airshapes, geometry, objects  # noqa: E402
from emsolution import jobwriter, validation  # noqa: E402
from emsolution import sweeps  # noqa: E402
from tests.freecad_addon import cases  # noqa: E402
from tests.freecad_addon import symcases  # noqa: E402
from tests.freecad_addon.test_sweeps import helix_pipe  # noqa: E402
from tests.freecad_addon import sweep_catalogue  # noqa: E402

V = App.Vector
SIZE = 4.0
SLIDE_R = 28.5  # RN-08's sliding circle, between the magnets (r 27) and the stator bore (r 30)


def study_of(name, dimension, shapes, size=SIZE, movement="No movement"):
    """A new document with a Study of the bodies [(name, shape)]. Returns (doc, study, bodies)."""
    doc = App.newDocument(name.replace("-", "_"))
    study, bodies = cases.new_study(doc, dimension, shapes)
    study.MeshSizesGroup.DefaultMeshSize = size
    study.Movement = movement
    return doc, study, bodies


def done(study, bodies, air):
    """One material on every body and the air (cases.finish), then a recompute so sub-element names are current."""
    cases.finish(study, bodies, air)
    study.Document.recompute()
    return study


def subs(body, kind, keep):
    """The names ("Edge3", ...) of body's sub-elements of kind ("Vertex", "Edge", "Face") for which keep(element)."""
    found = {"Vertex": body.Shape.Vertexes, "Edge": body.Shape.Edges, "Face": body.Shape.Faces}[kind]
    names = [f"{kind}{i}" for i, e in enumerate(found, 1) if keep(e)]
    assert names, f"no {kind} of {body.Label} matches"
    return names


def near(a, b, tol=1e-6):
    return abs(a - b) < tol


def centre(e):
    return e.BoundBox.Center


# --- 2D: the magnet of RN-01, RN-06, RN-07 and RN-09 ---------------------------------------------------------------


def magnet_2d(name):
    """A 40 x 10 magnet at the origin in a Padding Box Air Region (100 % on every side: 120 x 30)."""
    doc, study, (magnet,) = study_of(name, "2D", [("Magnet", cases.face(cases.rect(-20, -5, 20, 5)))])
    air = cases.fit_air(study, [magnet], 100)
    return done(study, [magnet], air), magnet, air


def corners(study, magnet, **sizes):
    refs = [(magnet, n) for n in subs(magnet, "Vertex", lambda v: True)]
    return objects.make_refine_near(study, refs, **sizes)


def rn01():
    study, magnet, _ = magnet_2d("RN-01")
    corners(study, magnet, fine=0.3, coarse=4, growth=8)
    return study


def rn06():
    study, magnet, _ = magnet_2d("RN-06")
    corners(study, magnet, fine=0.3, coarse=4, growth=8)
    top = subs(magnet, "Edge", lambda e: near(centre(e).y, 5) and near(e.Length, 40))
    bottom = subs(magnet, "Edge", lambda e: near(centre(e).y, -5) and near(e.Length, 40))
    objects.make_refine_near(study, [(magnet, top[0])], fine=0.6, coarse=4, growth=8)
    objects.make_mesh_size(study, 1, [(magnet, bottom[0])])
    return study


def rn07():
    study, magnet, air = magnet_2d("RN-07")
    xmax = air.Shape.BoundBox.XMax
    right = subs(air, "Edge", lambda e: near(e.BoundBox.XMin, xmax) and near(e.BoundBox.XMax, xmax))
    objects.make_refine_near(study, [(air, right[0])], fine=1, coarse=4, growth=20)
    return study


def rn09a():
    study, magnet, _ = magnet_2d("RN-09a")
    corners(study, magnet, fine=0.3, coarse=0.2, growth=8)
    return study


def rn09b():
    study, magnet, _ = magnet_2d("RN-09b")
    corners(study, magnet, fine=0.3, coarse=4, growth=0)
    return study


def rn09c():
    """RN-01 with a pole piece 10 x 10 beside the magnet; the Refine Near picks the pole's corners, then the pole is
    deleted (deleting the magnet would leave nothing to mesh, a refusal of its own)."""
    shapes = [("Magnet", cases.face(cases.rect(-20, -5, 20, 5))), ("Pole", cases.face(cases.rect(25, -5, 35, 5)))]
    doc, study, (magnet, pole) = study_of("RN-09c", "2D", shapes)
    done(study, [magnet, pole], cases.fit_air(study, [magnet, pole], 100))
    corners(study, pole, fine=0.3, coarse=4, growth=8)
    objects.unassign(study, [pole])
    doc.removeObject(pole.Name)
    doc.recompute()
    return study


# --- 2D: the stator of RN-03 and the sliding motor of RN-08 ---------------------------------------------------------


def rn03():
    """A yoke r 40..50 with 6 teeth (16 degrees wide) down to r 31, in a full-disc Sector Air Region r 60."""
    teeth = [cases.ring_face(31, 41, a - 8, a + 8) for a in range(0, 360, 60)]
    stator = cases.ring_face(40, 50, 0, 360).fuse(teeth).removeSplitter()
    assert len(stator.Faces) == 1
    doc, study, (body,) = study_of("RN-03", "2D", [("Stator", stator.Faces[0])])
    air = objects.make_air_region(study, "Sector", OuterRadius=60)
    done(study, [body], air)

    def tip(e):
        ends = (e.FirstParameter, (e.FirstParameter + e.LastParameter) / 2, e.LastParameter)
        return all(near(math.hypot(p.x, p.y), 31, 1e-4) for p in map(e.valueAt, ends))

    tips = subs(body, "Edge", lambda e: tip(e) and e.Length < 10)
    assert len(tips) == 6, tips
    objects.make_refine_near(study, [(body, n) for n in tips], fine=0.4, coarse=3, growth=6)
    return study


def sliding_motor(name, outer=60):
    """Rotor disc r 25 with 4 surface magnets r 25..27 (60 degrees each), stator ring r 30..50, a Sector Air Region
    r outer and a Rotational Sliding Interface at r 28.5 with 120 divisions. Returns (study, bodies, air)."""
    magnets = [(f"Magnet{k + 1}", cases.ring_face(25, 27, 90 * k - 30, 90 * k + 30)) for k in range(4)]
    shapes = [("Stator", cases.ring_face(30, 50, 0, 360)), ("Rotor", cases.ring_face(0, 25, 0, 360)), *magnets]
    doc, study, bodies = study_of(name, "2D", shapes, movement="Sliding motion")
    air = objects.make_air_region(study, "Sector", OuterRadius=outer)
    objects.make_sliding_interface(study, "Rotational", Radius=SLIDE_R, Divisions=120)
    return done(study, bodies, air), bodies, air


def rn08():
    """sliding_motor with its 4 magnets refined."""
    study, bodies, _ = sliding_motor("RN-08")
    objects.make_refine_near(study, [(b, "") for b in bodies[2:]], fine=0.4, coarse=2, growth=3)
    return study


def slide_nodes(msh, radius=SLIDE_R):
    """The nodes of a mesh file on a sliding circle of radius (RN-08's by default)."""
    import gmsh
    import numpy as np

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        xyz = np.reshape(gmsh.model.mesh.getNodes()[1], (-1, 3))
    finally:
        gmsh.finalize()
    return int(np.sum(np.abs(np.hypot(xyz[:, 0], xyz[:, 1]) - radius) < 1e-6))


def rn08_after(folder):
    """(passed, text): the nodes on the sliding circle are the same in new and today, in both mesh files."""
    counts = {}
    for which in ("new", "today"):
        for f in ("pre_geom2D.msh", "rotor_mesh2D.msh"):
            path = os.path.join(folder, which, f)
            counts[which, f] = slide_nodes(path) if os.path.exists(path) else -1
    same = all(counts["new", f] == counts["today", f] > 0 for f in ("pre_geom2D.msh", "rotor_mesh2D.msh"))
    text = ", ".join(
        f"{f}: new {counts['new', f]}, today {counts['today', f]}" for f in ("pre_geom2D.msh", "rotor_mesh2D.msh")
    )
    return same, "nodes on the sliding circle " + text


# --- 3D ---------------------------------------------------------------------------------------------------------------


def block(x0, y0, z0, x1, y1, z1):
    return Part.makeBox(x1 - x0, y1 - y0, z1 - z0, V(x0, y0, z0))


def rn02():
    """A 40 x 20 x 10 magnet in a Padding Box Air Region (50 %); the long edge at y = -10, z = 5."""
    doc, study, (magnet,) = study_of("RN-02", "3D", [("Magnet", block(-20, -10, -5, 20, 10, 5))])
    done(study, [magnet], cases.fit_air(study, [magnet], 50))
    edge = subs(magnet, "Edge", lambda e: near(e.Length, 40) and near(centre(e).y, -10) and near(centre(e).z, 5))
    objects.make_refine_near(study, [(magnet, edge[0])], fine=0.5, coarse=4, growth=10)
    return study


def rn04():
    """Iron x -20..0 and copper x 0..20 (both y -10..10, z -5..5) in air; their shared face x = 0, limited to copper."""
    shapes = [("Iron", block(-20, -10, -5, 0, 10, 5)), ("Copper", block(0, -10, -5, 20, 10, 5))]
    doc, study, bodies = study_of("RN-04", "3D", shapes)
    done(study, bodies, cases.fit_air(study, bodies, 50))
    copper = bodies[1]
    face = subs(copper, "Face", lambda f: near(f.BoundBox.XMin, 0) and near(f.BoundBox.XMax, 0))
    objects.make_refine_near(study, [(copper, face[0])], fine=0.5, coarse=4, growth=8, limit_to=[copper])
    return study


def rn05():
    """A 30 x 20 x 10 copper block in air; the whole block (its faces with the air)."""
    doc, study, (copper,) = study_of("RN-05", "3D", [("Copper", block(-15, -10, -5, 15, 10, 5))])
    done(study, [copper], cases.fit_air(study, [copper], 50))
    objects.make_refine_near(study, [(copper, "")], fine=0.5, coarse=4, growth=6)
    return study


PLATE_FINE = 2.0


def rn10():
    """A 200 x 200 x 10 plate in a Manual Box Air Region 220 x 220 x 30 (10 mm of air round it), default size 10; its
    top face z = 5. A large face: the Distance must sample it densely enough that the face gets the fine size."""
    doc, study, (plate,) = study_of("RN-10", "3D", [("Plate", block(-100, -100, -5, 100, 100, 5))], size=10)
    air = objects.make_air_region(study, "Box", SizeMode="Manual", Center=V(0, 0, 0), Length=220, Width=220, Height=30)
    done(study, [plate], air)
    top = subs(plate, "Face", lambda f: near(f.BoundBox.ZMin, 5) and near(f.BoundBox.ZMax, 5))
    objects.make_refine_near(study, [(plate, top[0])], fine=PLATE_FINE, coarse=10, growth=10)
    return study


def face_edges(msh, z=5.0, half=100.0):
    """(longest, mean) length of the mesh edges in the plane z inside |x|, |y| <= half: the edges of RN-10's top face
    triangles. Read from the tetrahedra, as the file holds only the volumes' elements."""
    import gmsh
    import numpy as np

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        types, _, nodes = gmsh.model.mesh.getElements(3)
    finally:
        gmsh.finalize()
    where = np.zeros(int(tags.max()) + 1, dtype=int)
    where[tags.astype(int)] = np.arange(len(tags))
    xyz = np.reshape(coords, (-1, 3))
    tets = np.reshape(nodes[list(types).index(4)], (-1, 4)).astype(int)
    pairs = np.concatenate([tets[:, [a, b]] for a in range(4) for b in range(a + 1, 4)])
    pairs = np.unique(np.sort(pairs, axis=1), axis=0)
    p, q = xyz[where[pairs[:, 0]]], xyz[where[pairs[:, 1]]]
    on = (np.abs(p[:, 2] - z) < 1e-6) & (np.abs(q[:, 2] - z) < 1e-6)
    on &= np.all(np.abs(p[:, :2]) <= half + 1e-6, axis=1) & np.all(np.abs(q[:, :2]) <= half + 1e-6, axis=1)
    lengths = np.linalg.norm(p[on] - q[on], axis=1)
    return (float(lengths.max()), float(lengths.mean())) if len(lengths) else (0.0, 0.0)


def rn10_after(folder):
    """(passed, text): the plate's top face is refined (its longest edge in new under half of today's); the text says
    whether the longest is within 1.5 x the fine size, which the Distance's Sampling (at most 100 per side of a
    surface) does not reach on a face this large."""
    worst, mean = face_edges(os.path.join(folder, "new", "pre_geom.msh"))
    today = face_edges(os.path.join(folder, "today", "pre_geom.msh"))
    within = "within" if worst <= 1.5 * PLATE_FINE else "NOT within"
    text = f"top face edges: new longest {worst:.2f} mean {mean:.2f}, today longest {today[0]:.2f} mean {today[1]:.2f}"
    return 0 < worst < today[0] / 2, text + f" mm; new longest {within} 1.5 x fine {PLATE_FINE:g}"


# --- Stage 2: Refine Near in Studies with Symmetric Groups (symcases' spike motor) ------------------------------------
# The stator cells span 0..15 deg (iron r 36..60 with a closed slot r 37..50 at 10..15, the coil, an air band r 35..36),
# mirrored at 15 deg and turned 12 times; the rotor cells 0..22.5 deg (iron r 10..30, the magnet r 30..34 at 4.5..22.5,
# the air r 30..35), mirrored at 22.5 deg and turned 8 times; a Rotational Sliding Interface at r 35, 144 divisions.

MOTOR_R = 35.0  # the motor's sliding circle
TIP_R = 36.0  # the stator's bore: the tooth tips


def polar(p):
    """(radius, angle in degrees 0..360) of a point."""
    return math.hypot(p.x, p.y), math.degrees(math.atan2(p.y, p.x)) % 360


def motor(name):
    """symcases.motor_study (default size 5) in a new document."""
    return symcases.motor_study(App.newDocument(name.replace("-", "_")))


def cell(study, name):
    return next(b for b in objects.cell_bodies(study) if b.Name == name)


def on_arc(e, r):
    """True when e is an arc of radius r about Z."""
    return isinstance(e.Curve, Part.Circle) and near(e.Curve.Radius, r) and near(e.Curve.Center.Length, 0)


def rns1():
    study = motor("RN-S1")
    corners(study, cell(study, "MagnetCell"), fine=0.3, coarse=2, growth=4)
    return study


RNS2_COPY = (90, 105)  # the copy of the stator cell the tooth tip is picked on (degrees)


def rns2():
    """The tooth tip of the copy at 90..105 deg, picked on the stator's drawing and mapped to the cells by to_cells
    as the command does: the arc r 36, 0..15 deg, that the iron cell and the air band share."""
    study = motor("RN-S2")
    stator = objects.symmetric_groups(study)[0]
    drawing = geometry.global_shape(stator)

    def tip(e):
        return on_arc(e, TIP_R) and RNS2_COPY[0] < polar(centre(e))[1] < RNS2_COPY[1]

    picks = [f"Edge{i}" for i, e in enumerate(drawing.Edges, 1) if tip(e)]
    assert picks, "no tooth tip on the copy"
    refs = objects.to_cells(study, [(stator, picks[0])])
    assert all(b.Name in {c.Name for c in stator.Cells} for b, _ in refs), refs
    objects.make_refine_near(study, refs, fine=0.3, coarse=2, growth=4)
    return study


def job_of(folder):
    """(job, its folder) of the Study saved in folder: the one job.json under its .pyemsi."""
    found = [os.path.join(d, "job.json") for d, _, f in os.walk(os.path.join(folder, ".pyemsi")) if "job.json" in f]
    assert len(found) == 1, found
    with open(found[0], encoding="utf-8") as fh:
        return json.load(fh), os.path.dirname(found[0])


def rns2_after(folder):
    """(passed, text): the job has one refine entry, in the stator's cell job, and its edges lie on the cell's tooth
    tip (r 36, 0..15 deg), not on the copy picked; the rotor's and the free jobs have none."""
    job, where = job_of(os.path.join(folder, "new"))
    sym = job["symmetric"]
    stator, rotor = (g["job"].get("refine") or [] for g in sym["groups"])
    free = [e for f in sym.get("free", []) for e in f["job"].get("refine") or []]
    places = []
    for entry in stator:
        for f in entry["files"]:
            for e in Part.read(os.path.join(where, f)).Edges:
                places.append((on_arc(e, TIP_R), round(polar(centre(e))[1], 2)))
    passed = len(stator) == 1 and not rotor and not free and places and all(ok and 0 < a < 15 for ok, a in places)
    angles = ", ".join(f"{a:g}" for _, a in places)
    text = (
        f"refine entries: stator cells {len(stator)}, rotor cells {len(rotor)}, free {len(free)}; the stator's entry"
        f" has {len(places)} edge(s), on r {TIP_R:g}: {all(ok for ok, _ in places)}, centred at {angles} deg (picked"
        f" on the copy at {RNS2_COPY[0]}..{RNS2_COPY[1]} deg)"
    )
    return bool(passed), text


SEAM = (10.0, 40.0, 30.0)  # RN-S3's cell: r 10..40, 0..30 deg, turned 12 times


def rns3():
    """A sector cell r 10..40, 0..30 deg, turned 12 times (its 0 and 30 deg sides are periodic seams), default size 4;
    the seam at 0 deg."""
    r1, r2, pitch = SEAM
    doc = App.newDocument("RN_S3")
    study = objects.make_study(doc, "2D")
    study.MeshSizesGroup.DefaultMeshSize = SIZE
    lib = symcases.libraries(study)
    body = symcases.feature(doc, "SectorCell", symcases.sector(r1, r2, 0, pitch))
    symcases.group(study, "Ring", [body], [symcases.rotate_rule(pitch, 12)], lib={body.Name: lib["Steel"]})
    seam = subs(body, "Edge", lambda e: not isinstance(e.Curve, Part.Circle) and near(centre(e).y, 0))
    objects.make_refine_near(study, [(body, seam[0])], fine=0.3, coarse=2, growth=3)
    return study


def mesh_nodes(msh):
    """The (n, 3) node coordinates of a mesh file."""
    import gmsh
    import numpy as np

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        return np.reshape(gmsh.model.mesh.getNodes()[1], (-1, 3))
    finally:
        gmsh.finalize()


def seam_nodes(xyz, deg):
    """The nodes of RN-S3's cell on its side at deg degrees (r 10..40)."""
    import numpy as np

    r1, r2, _ = SEAM
    u = np.array([math.cos(math.radians(deg)), math.sin(math.radians(deg))])
    along, off = xyz[:, :2] @ u, np.abs(xyz[:, :2] @ np.array([-u[1], u[0]]))
    return int(np.sum((off < 1e-6) & (along > r1 - 1e-6) & (along < r2 + 1e-6)))


def rns3_after(folder):
    """(passed, text): both seams of the cell (0 and 30 deg) have the same nodes, more than today."""
    counts = {}
    for which in ("new", "today"):
        xyz = mesh_nodes(os.path.join(folder, which, "pre_geom2D.msh"))
        counts[which] = (seam_nodes(xyz, 0), seam_nodes(xyz, SEAM[2]))
    new, today = counts["new"], counts["today"]
    passed = new[0] == new[1] > today[0] == today[1]
    return passed, f"nodes on the seams at 0 / {SEAM[2]:g} deg: new {new[0]} / {new[1]}, today {today[0]} / {today[1]}"


def rns4():
    """The 3D motor (10 mm high, default size 1.5); the magnet's outer face r 34 on the rotor cell."""
    study = symcases.motor_study_3d(App.newDocument("RN_S4"))
    magnet = cell(study, "MagnetCell")
    face = subs(magnet, "Face", lambda f: isinstance(f.Surface, Part.Cylinder) and near(f.Surface.Radius, 34))
    objects.make_refine_near(study, [(magnet, face[0])], fine=0.5, coarse=3, growth=5)
    return study


def rns5():
    """The 2D motor in a Sector Air Region r 60..90 (default size 5) with a free sensor block 6 x 6 in the air at
    x 72..78; the sensor whole, coarse the air's size."""
    study = motor("RN-S5")
    lib = symcases.libraries(study)
    symcases.add_air_region(study, lib["Air"], AirShape="Sector", InnerRadius=60, OuterRadius=90)
    sensor = symcases.add_free(study, "Sensor", cases.face(cases.rect(72, -3, 78, 3)), lib["Steel"])
    size = study.MeshSizesGroup.DefaultMeshSize.Value
    objects.make_refine_near(study, [(sensor, "")], fine=0.3, coarse=size, growth=10)
    return study


def rns6():
    """The 2D sliding motor with its stator air band (r 35..36, the gap's stator half) structured and recombined: 6
    elements on each arc (144 divisions over 24 cells), 2 across. Refined: the iron cell's corners on the bore (r 36)
    and the tooth's sides, the slot wall at 10 deg and the slot's arc r 37, next to the band but not its arcs, which
    are transfinite curves whose divisions win."""
    study = motor("RN-S6")
    band = cell(study, "StatorAirCell")
    by = {}
    for i, e in enumerate(band.Shape.Edges, 1):
        by.setdefault(6 if isinstance(e.Curve, Part.Circle) else 2, []).append((band, f"Edge{i}"))
    for n, edges in sorted(by.items()):
        objects.make_transfinite_edges(study, n, edges).Label = f"{band.Label} {n}"
    objects.make_transfinite_body(study, [band])
    objects.make_recombine(study, [band])
    iron = cell(study, "StatorIronCell")
    bore = subs(iron, "Vertex", lambda v: near(polar(v.Point)[0], TIP_R))
    sides = subs(iron, "Edge", lambda e: on_arc(e, TIP_R + 1) or (not isinstance(e.Curve, Part.Circle) and side(e)))
    refs = [(iron, n) for n in bore + sides]
    objects.make_refine_near(study, refs, fine=0.3, coarse=2, growth=RNS6_GROWTH)
    return study


RNS6_GROWTH = 3
IRON_FACTOR = 3  # the stator iron of new has at least this many times today's elements


def side(e):
    """True for the slot's wall at 10 deg, r 37..50: the side of the tooth."""
    return all(near(polar(v.Point)[1], 10, 1e-6) for v in e.Vertexes)


def part_elements(msh, name, dim=2):
    """The elements of the physical group name of dimension dim in a mesh file."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        return sum(
            len(t)
            for d, tag in gmsh.model.getPhysicalGroups(dim)
            if gmsh.model.getPhysicalName(d, tag) == name
            for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag)
            for t in gmsh.model.mesh.getElements(d, ent)[1]
        )
    finally:
        gmsh.finalize()


def rns6_after(folder):
    """(passed, text): the nodes on the sliding circle r 35 are the same in new and today, in both mesh files, the
    structured band keeps its elements, and the stator iron has IRON_FACTOR times today's elements or more."""
    files = ("pre_geom2D.msh", "rotor_mesh2D.msh")
    counts = {}
    for which in ("new", "today"):
        for f in files:
            path = os.path.join(folder, which, f)
            counts[which, f] = slide_nodes(path, MOTOR_R) if os.path.exists(path) else -1
        fixed = os.path.join(folder, which, files[0])
        counts[which, "iron"] = part_elements(fixed, "StatorIron")
        counts[which, "band"] = part_elements(fixed, "StatorAir")
    same = all(counts["new", f] == counts["today", f] > 0 for f in files)
    band = counts["new", "band"] == counts["today", "band"] > 0
    iron = counts["new", "iron"] >= IRON_FACTOR * counts["today", "iron"] > 0
    text = ", ".join(f"{f}: new {counts['new', f]}, today {counts['today', f]}" for f in files)
    text = f"nodes on the sliding circle r {MOTOR_R:g} {text}; structured band (StatorAir) elements: new"
    text += (
        f" {counts['new', 'band']}, today {counts['today', 'band']}; StatorIron elements: new {counts['new', 'iron']},"
    )
    text += f" today {counts['today', 'iron']} (needs x {IRON_FACTOR:g})"
    return same and band and iron, text


MAGNET = {"zoom": (-30, -15, 30, 15)}
CASES = [
    ("RN-01", "2D magnet 40 x 10, its 4 corners (0.3 to 4 over 8)", rn01, "meshes", MAGNET),
    (
        "RN-02",
        "3D magnet 40 x 20 x 10, one long edge (0.5 to 4 over 10), cut at x = 0",
        rn02,
        "meshes",
        {"clip": "x", "at": 0.0, "zoom": (-20, -10, 5, 10)},
    ),
    ("RN-03", "2D stator with 6 teeth, the tooth tips (0.4 to 3 over 6)", rn03, "meshes", {"zoom": (0, -8, 52, 40)}),
    (
        "RN-04",
        "3D iron and copper blocks, their shared face limited to the copper (0.5 to 4 over 8), cut at y = 0",
        rn04,
        "meshes",
        {"clip": "y", "at": 0.0, "zoom": (-16, -10, 16, 10)},
    ),
    (
        "RN-05",
        "3D copper block, the whole block (0.5 to 4 over 6), cut at y = 0",
        rn05,
        "meshes",
        {"clip": "y", "at": 0.0, "zoom": (-20, -12, 20, 12)},
    ),
    (
        "RN-06",
        "2D magnet: corners 0.3, top edge 0.6, Mesh Size 1 on the bottom edge (smallest wins)",
        rn06,
        "meshes",
        MAGNET,
    ),
    ("RN-07", "2D magnet: the right outer edge of the Air Region (1 to 4 over 20)", rn07, "meshes", {}),
    (
        "RN-08",
        "2D sliding motor: the 4 magnets whole (0.4 to 2 over 3), the sliding circle keeps 120 divisions",
        rn08,
        "meshes",
        {"zoom": (15, -14, 50, 14)},
    ),
    (
        "RN-09a",
        "RN-01 with coarse 0.2 < fine 0.3: refused",
        rn09a,
        "the coarse size must not be smaller than the fine size",
        {},
    ),
    ("RN-09b", "RN-01 with growth 0: refused", rn09b, "the growth distance must be greater than 0", {}),
    (
        "RN-09c",
        "RN-01 plus a pole piece whose corners are picked, the pole deleted: refused",
        rn09c,
        "refers to nothing (were its bodies deleted?)",
        {},
    ),
    (
        "RN-10",
        "3D plate 200 x 200 x 10, its top face (2 to 10 over 10, default 10): the whole face gets 2, cut at y = 0",
        rn10,
        "meshes",
        {"clip": "y", "at": 0.0, "zoom": (-110, -15, -60, 15)},
    ),
]
STATOR_TIP = {"zoom": (26, -4, 46, 16)}
CASES += [
    (
        "RN-S1",
        "2D motor: the rotor cell magnet's 4 corners (0.3 to 2 over 4)",
        rns1,
        "meshes",
        {"zoom": (12, -4, 44, 36)},
    ),
    (
        "RN-S2",
        "2D motor: a tooth tip picked on the stator copy at 90..105 deg, moved to the cell (0.3 to 2 over 4)",
        rns2,
        "meshes",
        STATOR_TIP,
    ),
    (
        "RN-S3",
        "2D sector cell r 10..40 turned 12 times: its seam at 0 deg (0.3 to 2 over 3) refines the partner seam too",
        rns3,
        "meshes",
        {"zoom": (0, -12, 44, 30)},
    ),
    (
        "RN-S4",
        "3D motor: the magnet's outer face on the rotor cell (0.5 to 3 over 5), cut at z = 5",
        rns4,
        "meshes",
        {"clip": "z", "at": 5.0, "zoom": (29, 1, 37, 11)},
    ),
    (
        "RN-S5",
        "2D motor in a Sector Air Region r 60..90: a free sensor block whole (0.3 to the air's 5 over 10)",
        rns5,
        "meshes",
        {"zoom": (56, -16, 94, 16)},
    ),
    (
        "RN-S6",
        "2D sliding motor with a structured stator air band: the teeth's bore corners and slot sides beside it (0.3"
        " to 2 over 3) grade the iron; the band and the sliding circle (144) keep their divisions",
        rns6,
        "meshes",
        STATOR_TIP,
    ),
]
AFTER = {"RN-08": rn08_after, "RN-10": rn10_after, "RN-S2": rns2_after, "RN-S3": rns3_after, "RN-S6": rns6_after}


# --- Stage 3: Air Grading --------------------------------------------------------------------------------------------
# Each row has a large air and a small body size; the air's size is a whole-body Mesh Size on the Air Region.


def ag_magnet(name, far=0.0):
    """The 40 x 10 magnet of RN-01 at size 2 (the default) in a Padding Box Air Region of 200 x 200 (80 / 95 mm on
    the sides) with a Mesh Size 20 on it; an Air Grading over 60 to far. Returns (study, magnet, air)."""
    doc, study, (magnet,) = study_of(name, "2D", [("Magnet", cases.face(cases.rect(-20, -5, 20, 5)))], size=2)
    pads = {"PadXPlus": 80, "PadXMinus": 80, "PadYPlus": 95, "PadYMinus": 95}
    air = objects.make_air_region(study, "Box", SizeMode="Padding", **pads)
    done(study, [magnet], air)
    box = air.Shape.BoundBox
    assert near(box.XLength, 200) and near(box.YLength, 200), box
    objects.make_mesh_size(study, 20, [(air, "")])
    objects.make_air_grading(study, growth=60, far=far)
    return study, magnet, air


def ag01():
    return ag_magnet("AG-01")[0]


def ag02():
    """The 40 x 20 x 10 magnet of RN-02 at size 3 (the default) in a Manual Box Air Region 300 x 300 x 300 with a Mesh
    Size 30 on it; an Air Grading over 80 to the air's size."""
    doc, study, (magnet,) = study_of("AG-02", "3D", [("Magnet", block(-20, -10, -5, 20, 10, 5))], size=3)
    air = objects.make_air_region(study, "Box", SizeMode="Manual", Center=V(0, 0, 0), Length=300, Width=300, Height=300)
    done(study, [magnet], air)
    objects.make_mesh_size(study, 30, [(air, "")])
    objects.make_air_grading(study, growth=80, far=0)
    return study


def ag03():
    return ag_magnet("AG-03", far=60)[0]


def ag04():
    """sliding_motor (default size 4) in a Sector Air Region r 150 with a Mesh Size 10 on it; an Air Grading over 30."""
    study, _, air = sliding_motor("AG-04", outer=150)
    objects.make_mesh_size(study, 10, [(air, "")])
    objects.make_air_grading(study, growth=30, far=0)
    return study


def ag05a():
    study, _, _ = ag_magnet("AG-05a")
    objects.make_air_grading(study, growth=30)
    return study


def ag05b():
    study, magnet, _ = ag_magnet("AG-05b")
    for item in objects.air_gradings(study):
        study.Document.removeObject(item.Name)
    objects.make_air_grading(study, [(magnet, "")], growth=60)
    return study


def ags1():
    """The 2D motor (default size 5) in a Sector Air Region r 60..150 round the copies with a Mesh Size 10 on it; an
    Air Grading over 30 to the air's size."""
    study = motor("AG-S1")
    lib = symcases.libraries(study)
    air = symcases.add_air_region(study, lib["Air"], AirShape="Sector", InnerRadius=60, OuterRadius=150)
    objects.make_mesh_size(study, 10, [(air, "")])
    objects.make_air_grading(study, growth=30, far=0)
    return study


def ags2():
    """The 3D motor of RN-S4 (10 mm high, default size 1.5) in a Sector Air Region r 60..120, z 0..10 round the
    copies (a Box would cross the sliding surface and the moving copies, which Validate refuses) with a Mesh Size 8 on
    it; an Air Grading over 25 to the air's size."""
    study = symcases.motor_study_3d(App.newDocument("AG_S2"))
    ring = {"InnerRadius": 60, "OuterRadius": 120, "ZMin": 0, "Height": 10}
    air = symcases.add_air_region(study, symcases.libraries(study)["Air"], AirShape="Sector", **ring)
    objects.make_mesh_size(study, 8, [(air, "")])
    objects.make_air_grading(study, growth=25, far=0)
    return study


def air_band(msh, keep, name="Air"):
    """(elements, mean edge length) of the 2D physical group name's elements whose centroid (x, y) passes keep."""
    import gmsh
    import numpy as np

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        where = np.zeros(int(tags.max()) + 1, dtype=int)
        where[tags.astype(int)] = np.arange(len(tags))
        xyz = np.reshape(coords, (-1, 3))[:, :2]
        lengths, count = [], 0
        for d, tag in gmsh.model.getPhysicalGroups(2):
            if gmsh.model.getPhysicalName(d, tag) != name:
                continue
            for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag):
                for etype, _, nodes in zip(*gmsh.model.mesh.getElements(2, ent)):
                    corners = gmsh.model.mesh.getElementProperties(etype)[5]
                    each = gmsh.model.mesh.getElementProperties(etype)[3]
                    pts = xyz[where[np.reshape(nodes, (-1, each))[:, :corners].astype(int)]]
                    mid = pts.mean(axis=1)
                    pts = pts[[keep(x, y) for x, y in mid]]
                    count += len(pts)
                    lengths += [np.linalg.norm(pts - np.roll(pts, 1, axis=1), axis=2).ravel()]
    finally:
        gmsh.finalize()
    lengths = np.concatenate(lengths) if lengths else np.zeros(0)
    return count, float(lengths.mean()) if len(lengths) else 0.0


def air_counts(folder, msh="pre_geom2D.msh"):
    """{"new": elements, "today": elements} of the Air in the mesh file msh of new and today."""
    return {w: part_elements(os.path.join(folder, w, msh), "Air") for w in ("new", "today")}


def ag01_after(folder):
    """(passed, text): the Air's elements in new and today, printed."""
    n = air_counts(folder)
    return n["new"] > 0 and n["today"] > 0, f"Air elements: new {n['new']}, today {n['today']}"


def ag03_after(folder):
    """(passed, text): the far size 60 gives the Air fewer elements than today."""
    n = air_counts(folder)
    return 0 < n["new"] < n["today"], f"Air elements: new {n['new']}, today {n['today']} (needs new < today)"


AGS1_BAND = (60, 90)  # the air within the growth distance of the stator (r 60)


def ags1_after(folder):
    """(passed, text): the Air's elements and the mean edge of the air in the band r 60..90 beside the copies, in new
    and today, printed."""
    lo, hi = AGS1_BAND
    out = {}
    for w in ("new", "today"):
        msh = os.path.join(folder, w, "pre_geom2D.msh")
        out[w] = (part_elements(msh, "Air"), air_band(msh, lambda x, y: lo <= math.hypot(x, y) <= hi))
    text = "; ".join(
        f"{w}: Air elements {n}, band r {lo}..{hi} {b} elements, mean edge {e:.2f}" for w, (n, (b, e)) in out.items()
    )
    return all(n > 0 and b > 0 for n, (b, _) in out.values()), text


ONE_PER_AIR = "already has Air Grading AirGrading; one per air."
NOT_AN_AIR = "is not an air. Pick the Air Region"
AIR_BOX = {"zoom": (-100, -100, 100, 100)}
CASES += [
    (
        "AG-01",
        "2D magnet (size 2) in a 200 x 200 air (size 20): Air Grading over 60 to the air's size",
        ag01,
        "meshes",
        AIR_BOX,
    ),
    (
        "AG-02",
        "3D magnet 40 x 20 x 10 (size 3) in a 300 mm air box (size 30): Air Grading over 80 to the air's size, cut at"
        " z = 0",
        ag02,
        "meshes",
        {"clip": "z", "at": 0.0, "zoom": (-100, -100, 100, 100)},
    ),
    ("AG-03", "AG-01 with far size 60: fewer air elements than today", ag03, "meshes", AIR_BOX),
    (
        "AG-04",
        "2D sliding motor (size 4) in an air r 150 (size 10): Air Grading over 30; the sliding circle keeps 120"
        " divisions",
        ag04,
        "meshes",
        {"zoom": (0, -75, 150, 75)},
    ),
    ("AG-05a", "AG-01 with a second Air Grading on the air: refused", ag05a, ONE_PER_AIR, {}),
    ("AG-05b", "AG-01 with the Air Grading on the magnet: refused", ag05b, NOT_AN_AIR, {}),
    (
        "AG-S1",
        "2D motor (size 5) in an air r 60..150 round the copies (size 10): Air Grading over 30 to the air's size",
        ags1,
        "meshes",
        {"zoom": (0, -80, 155, 80)},
    ),
    (
        "AG-S2",
        "3D motor (size 1.5) in an air r 60..120, z 0..10 round the copies (size 8): Air Grading over 25, cut at z = 5",
        ags2,
        "meshes",
        {"clip": "z", "at": 5.0, "zoom": (40, -50, 120, 50)},
    ),
]
AFTER.update({"AG-01": ag01_after, "AG-03": ag03_after, "AG-04": rn08_after, "AG-S1": ags1_after})


# --- Stage 4: Skin Layer ---------------------------------------------------------------------------------------------
# A calculator row sets Frequency, Conductivity and a relative permeability of 1 on the item, and its SkinDepth from
# objects.skin_depth, as the panel's calculator does.


def skin(study, body, depth=None, f=None, sigma=None, quads=False):
    """A Skin Layer on the whole body: depth in mm, or the calculator's depth at f Hz and sigma S/m (mu_r 1)."""
    item = objects.make_skin_layer(study, [(body, "")])
    if f is not None:
        item.Frequency, item.Conductivity, item.RelativePermeability = f, sigma, 1.0
        depth = objects.skin_depth(f, sigma, 1.0)
    item.SkinDepth = depth
    item.QuadLayers = quads
    study.Document.recompute()
    return item


def sl_block(name, f):
    """An aluminium block 40 x 40 x 20 at size 8 (the default) in a Padding Box Air Region (50 %); a Skin Layer at f
    Hz, sigma 3.5e7 (2/δ, 3δ)."""
    doc, study, (body,) = study_of(name, "3D", [("Block", block(-20, -20, -10, 20, 20, 10))], size=8)
    done(study, [body], cases.fit_air(study, [body], 50))
    skin(study, body, f=f, sigma=3.5e7)
    return study


def sl01():
    return sl_block("SL-01", 1000)


def sl02():
    return sl_block("SL-02", 5000)


def disc(r, x=0.0, y=0.0):
    return Part.Face(Part.Wire(Part.makeCircle(r, V(x, y, 0))))


def sl_wire(name, r, size, quads=False, **depth):
    """A 2D round wire of radius r at size (the default) in a Padding Box Air Region (50 %) with a Skin Layer."""
    doc, study, (wire,) = study_of(name, "2D", [("Wire", disc(r))], size=size)
    done(study, [wire], cases.fit_air(study, [wire], 50))
    skin(study, wire, quads=quads, **depth)
    return study


def sl03():
    return sl_wire("SL-03", 30, 10, f=1000, sigma=5.8e7)


def sl04():
    return sl_wire("SL-04", 30, 10, quads=True, f=1000, sigma=5.8e7)


def sl05():
    """A 2D bar 40 x 10 at size 6 in a Padding Box Air Region (50 %), δ 2 with quad layers: the 6 mm layers from its
    two long sides would meet."""
    doc, study, (bar,) = study_of("SL-05", "2D", [("Bar", cases.face(cases.rect(-20, -5, 20, 5)))], size=6)
    done(study, [bar], cases.fit_air(study, [bar], 50))
    skin(study, bar, depth=2, quads=True)
    return study


def sl07():
    return sl_wire("SL-07", 3, SIZE, depth=2)


def rounded_rect(w, h, r):
    """A face w x h centred at the origin with its corners rounded to radius r."""
    a, b = w / 2 - r, h / 2 - r
    edges = [
        Part.LineSegment(V(-a, -h / 2, 0), V(a, -h / 2, 0)).toShape(),
        Part.LineSegment(V(w / 2, -b, 0), V(w / 2, b, 0)).toShape(),
        Part.LineSegment(V(a, h / 2, 0), V(-a, h / 2, 0)).toShape(),
        Part.LineSegment(V(-w / 2, b, 0), V(-w / 2, -b, 0)).toShape(),
    ]
    for (x, y), start in (((a, -b), 270), ((a, b), 0), ((-a, b), 90), ((-a, -b), 180)):
        edges.append(Part.makeCircle(r, V(x, y, 0), V(0, 0, 1), start, start + 90))
    return Part.Face(Part.Wire(Part.__sortEdges__(edges)))


def sl10():
    """A 2D bar 30 x 14 with corners rounded to r 6 (twice the layer depth) at size 3 in a Padding Box Air Region
    (50 %), δ 1 with quad layers: smooth, so it gets them."""
    doc, study, (bar,) = study_of("SL-10", "2D", [("Bar", rounded_rect(30, 14, 6))], size=3)
    done(study, [bar], cases.fit_air(study, [bar], 50))
    skin(study, bar, depth=1, quads=True)
    return study


BAR = (22.0, 11.25, 3.0)  # SL-06's round bar in the rotor iron cell: centred at r 22, 11.25 deg, radius 3
BAR_DEPTH = 0.5


def sl06(name="SL-06"):
    """The 2D motor of RN-S1 (default size 5) with a copper round bar in its rotor iron cell, a cell of its own in
    the rotor's Symmetric Group (16 copies); a Skin Layer δ 0.5 on the bar cell."""
    study = motor(name)
    doc = study.Document
    r, a, radius = BAR
    bar_face = disc(radius, r * math.cos(math.radians(a)), r * math.sin(math.radians(a)))
    iron = cell(study, "RotorIronCell")
    iron.Shape = iron.Shape.cut(bar_face).Faces[0]
    bar = symcases.feature(doc, "Bar", bar_face)
    bar.Visibility = False
    rotor = objects.symmetric_groups(study)[1]
    rotor.Cells = list(rotor.Cells) + [bar]
    objects.sync_rows(rotor)
    row = [x["cell"] for x in objects.rows_of(rotor)].index(bar.Name)
    objects.set_row_material(study, rotor, row, symcases.libraries(study)["Copper"])
    doc.recompute()
    objects.sync_parts(study)
    doc.recompute()
    skin(study, bar, depth=BAR_DEPTH)
    return study


OUTER_BAR = (55.0, 60.0, 2.0, 13.0)  # SL-09's bar in the stator iron cell: r 55..60, 2..13 deg, its arc r 60 outside
OUTER_DEPTH = 0.5


def sl09():
    """SL-06's set-up on the stator: the 2D motor of RN-S1 (default size 5) with a copper bar r 55..60 over 2..13 deg
    at the outer surface of its stator iron cell, a cell of its own in the stator's Symmetric Group (24 copies), in a
    Sector Air Region r 60..90 round the copies; a Skin Layer δ 0.5 on the bar cell. The bar's arc r 60 faces the air,
    which the cell job does not hold."""
    study = motor("SL-09")
    doc = study.Document
    bar_face = symcases.sector(*OUTER_BAR)
    iron = cell(study, "StatorIronCell")
    iron.Shape = iron.Shape.cut(bar_face).Faces[0]
    bar = symcases.feature(doc, "Bar", bar_face)
    bar.Visibility = False
    stator = objects.symmetric_groups(study)[0]
    stator.Cells = list(stator.Cells) + [bar]
    objects.sync_rows(stator)
    lib = symcases.libraries(study)
    row = [x["cell"] for x in objects.rows_of(stator)].index(bar.Name)
    objects.set_row_material(study, stator, row, lib["Copper"])
    doc.recompute()
    objects.sync_parts(study)
    symcases.add_air_region(study, lib["Air"], AirShape="Sector", InnerRadius=60, OuterRadius=90)
    skin(study, bar, depth=OUTER_DEPTH)
    return study


SENSOR_DEPTH = 0.6


def sl08():
    """The 3D motor of RN-S4 (default size 1.5) in a Sector Air Region r 60..90, z 0..10 round the copies, with RN-S5's
    free sensor block 6 x 6 (x 72..78) in the air as a copper conductor, z 2..8; a Skin Layer δ 0.6 on it."""
    study = symcases.motor_study_3d(App.newDocument("SL_08"))
    lib = symcases.libraries(study)
    ring = {"InnerRadius": 60, "OuterRadius": 90, "ZMin": 0, "Height": 10}
    symcases.add_air_region(study, lib["Air"], AirShape="Sector", **ring)
    sensor = symcases.add_free(study, "Sensor", block(72, -3, 2, 78, 3, 8), lib["Copper"])
    skin(study, sensor, depth=SENSOR_DEPTH)
    return study


def part_types(msh, name):
    """{gmsh element type: elements} of the 2D physical group name in a mesh file (3 is a quadrangle)."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        out = {}
        for d, tag in gmsh.model.getPhysicalGroups(2):
            if gmsh.model.getPhysicalName(d, tag) != name:
                continue
            for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag):
                for etype, elements, _ in zip(*gmsh.model.mesh.getElements(2, ent)):
                    out[int(etype)] = out.get(int(etype), 0) + len(elements)
        return out
    finally:
        gmsh.finalize()


def sl01_after(folder):
    """(passed, text): the block's elements in new and today, printed; new has more."""
    n = {w: part_elements(os.path.join(folder, w, "pre_geom.msh"), "Block", 3) for w in ("new", "today")}
    return n["new"] > n["today"] > 0, f"Block elements: new {n['new']}, today {n['today']}"


def sl04_after(folder):
    """(passed, text): the wire of new has quadrangles."""
    t = {w: part_types(os.path.join(folder, w, "pre_geom2D.msh"), "Wire") for w in ("new", "today")}
    quads = t["new"].get(3, 0)
    text = f"quads in the Wire: new {quads} of {sum(t['new'].values())}, today {t['today'].get(3, 0)}"
    return quads > 0, text


def new_warnings(folder, name):
    """The Validate warnings of the Study saved in folder/new/name.FCStd."""
    doc = App.openDocument(os.path.join(folder, "new", name + ".FCStd"))
    try:
        return [p.text for p in validation.validate(objects.find_study(doc)) if p.severity == validation.WARNING]
    finally:
        App.closeDocument(doc.Name)


def mesher_notes(folder):
    """The NOTE lines mesher2d prints for the job of the 2D Study saved in folder/new (the mesher is run again)."""
    import subprocess

    _, where = job_of(os.path.join(folder, "new"))
    script = os.path.join(os.path.dirname(jobwriter.__file__), "mesher2d.py")
    r = subprocess.run([sys.executable, script, os.path.join(where, "job.json")], capture_output=True, text=True)
    return [x[len("NOTE: ") :] for x in r.stderr.splitlines() if x.startswith("NOTE: ")]


SHARP_NOTE = "has a sharp corner on its surface; graded triangles instead of quad layers"
DEEPER = "is deeper than half of"


def sl05_after(folder):
    """(passed, text): no quadrangles in the bar, and the Validate warning that the bar is too thin for the layer
    depth (6 mm in a bar 10 thick) printed."""
    quads = part_types(os.path.join(folder, "new", "pre_geom2D.msh"), "Bar").get(3, 0)
    notes = [x for x in mesher_notes(folder) if "Skin Layer" in x]
    deep = ": Bar " + validation.RING_REASONS["deep"]
    warnings = [x for x in new_warnings(folder, "SL-05") if x.startswith("Skin Layer ")]
    text = (
        f"quads in the Bar: {quads}; mesher: {' | '.join(notes) or 'no note'}; Validate: {' | '.join(warnings) or '-'}"
    )
    return quads == 0 and any(x.endswith(deep) for x in warnings), text


def sl10_after(folder):
    """(passed, text): quadrangles in the bar, and no sharp-corner note or Validate Skin Layer warning."""
    quads = part_types(os.path.join(folder, "new", "pre_geom2D.msh"), "Bar").get(3, 0)
    notes = [x for x in mesher_notes(folder) if SHARP_NOTE in x]
    warnings = [x for x in new_warnings(folder, "SL-10") if x.startswith("Skin Layer ")]
    text = f"quads in the Bar: {quads}; sharp-corner note: {len(notes)}; Validate warning: {len(warnings)}"
    return quads > 0 and not notes and not warnings, text


def sl07_after(folder):
    """(passed, text): the "layer is deeper than half" warning printed."""
    warnings = [x for x in new_warnings(folder, "SL-07") if DEEPER in x]
    return bool(warnings), "Validate: " + (" | ".join(warnings) or "no warning")


def in_copy(k):
    """True for a point (x, y) in the rotor's k-th 22.5 deg sector."""
    return lambda x, y: 22.5 * k < math.degrees(math.atan2(y, x)) % 360 < 22.5 * (k + 1)


def stator_copy(k, band):
    """True for a point (x, y) in the stator's k-th 15 deg sector within band of the bar's arc r 60."""
    return lambda x, y: 15 * k < math.degrees(math.atan2(y, x)) % 360 < 15 * (k + 1) and math.hypot(x, y) > 60 - band


def sl09_after(folder):
    """(passed, text): in each of the 24 copies of the bar (one per 15 deg of the stator) the elements within δ of
    its arc r 60 are as many and as fine (mean edge below δ); today that band is as coarse as the bar."""
    out = {}
    for w in ("new", "today"):
        msh = os.path.join(folder, w, "pre_geom2D.msh")
        out[w] = [air_band(msh, stator_copy(k, OUTER_DEPTH), "Bar") for k in range(24)]
    new, today = out["new"], out["today"]
    counts = {n for n, _ in new}
    passed = len(counts) == 1 and min(counts) > 0 and max(e for _, e in new) < OUTER_DEPTH
    edges = sorted({round(e, 3) for _, e in new})
    text = (
        f"Bar elements within δ of r 60 per copy: new {sorted(counts)} (mean edge {edges}), today"
        f" {sorted({n for n, _ in today})} (mean edge {sorted({round(e, 3) for _, e in today})}), 24 copies"
    )
    return passed, text


def sl06_after(folder):
    """(passed, text): each of the 16 copies of the bar (one per 22.5 deg of the rotor) has the same elements, more
    than today."""
    out = {}
    for w in ("new", "today"):
        msh = os.path.join(folder, w, "rotor_mesh2D.msh")
        out[w] = [air_band(msh, in_copy(k), "Bar")[0] for k in range(16)]
    new, today = out["new"], out["today"]
    passed = len(set(new)) == 1 and len(set(today)) == 1 and new[0] > today[0] > 0
    return passed, f"Bar elements per copy: new {sorted(set(new))}, today {sorted(set(today))} (16 copies)"


WIRE = {"zoom": (-35, -35, 35, 35)}
BLOCK_CUT = {"clip": "y", "at": 0.0, "zoom": (-22, -12, 22, 12)}
CASES += [
    (
        "SL-01",
        "3D aluminium block 40 x 40 x 20 (size 8): Skin Layer from the calculator, 1 kHz, σ 3.5e7 (δ 2.69), 2/δ, 3δ,"
        " cut at y = 0",
        sl01,
        "meshes",
        BLOCK_CUT,
    ),
    ("SL-02", "SL-01 at 5 kHz (δ 1.20), cut at y = 0", sl02, "meshes", BLOCK_CUT),
    ("SL-03", "2D round copper wire r 30 (size 10): calculator 1 kHz, σ 5.8e7 (δ 2.09), graded", sl03, "meshes", WIRE),
    ("SL-04", "SL-03 with quad layers (3δ, about 6.3 mm)", sl04, "meshes", WIRE),
    (
        "SL-05",
        "2D bar 40 x 10 (size 6), δ 2 with quad layers (3δ, 6 mm): too thin for the layer depth, graded triangles"
        " instead (Validate warning)",
        sl05,
        "meshes",
        {"zoom": (-24, -8, 24, 8)},
    ),
    (
        "SL-06",
        "2D motor of RN-S1 with a copper round bar r 3 in the rotor iron cell: Skin Layer δ 0.5 on the bar cell, graded"
        " in every copy",
        sl06,
        "meshes",
        {"zoom": (8, -4, 34, 18)},
    ),
    (
        "SL-07",
        "2D wire r 3, δ 2, layer 3δ: the layer is deeper than half the wire",
        sl07,
        "meshes",
        {"zoom": (-8, -8, 8, 8)},
    ),
    (
        "SL-08",
        "3D motor in an air r 60..90 with RN-S5's free sensor block as a conductor (z 2..8): Skin Layer δ 0.6, cut at"
        " z = 5",
        sl08,
        "meshes",
        {"clip": "z", "at": 5.0, "zoom": (69, -4.5, 81, 4.5)},
    ),
    (
        "SL-09",
        "2D motor of RN-S1 with a copper bar r 55..60 at the outer surface of the stator iron cell, in a Sector Air"
        " Region r 60..90: Skin Layer δ 0.5 on the bar cell, graded along its arc toward the air in every copy",
        sl09,
        "meshes",
        {"zoom": (50, -1, 64, 16)},
    ),
    (
        "SL-10",
        "2D bar 30 x 14 with corners rounded to r 6 (size 3), δ 1 with quad layers: smooth, so the layers follow the"
        " corners",
        sl10,
        "meshes",
        {"zoom": (-18, -10, 18, 10)},
    ),
]
AFTER.update({"SL-01": sl01_after, "SL-04": sl04_after, "SL-05": sl05_after, "SL-06": sl06_after, "SL-07": sl07_after})
AFTER["SL-09"] = sl09_after
AFTER["SL-10"] = sl10_after


# --- Swept Body, Stage 1 ----------------------------------------------------------------------------------------------
# A busbar 10 x 4 x 100 (z 0..100) of the Study's size 4 in a Padding Box Air Region, swept along z. A section is meshed
# from the items on its section face only: a Skin Layer there, and a Transfinite Body and a Recombine for a grid of
# quads, so hexahedra. The after-checks print the element types of each part, today's and new, and the air's worst
# elements (min SICN, and how many are below 0.1): gmsh puts pyramids on the long thin skin quads, so those are poor.

POOR = 0.1


def pad_air(study, bodies, mm):
    """A Box Air Region in Padding mode, mm on every side (a thin air shell round a long thin body does not mesh)."""
    air = cases.fit_air(study, bodies, 0)
    sides = airshapes.padding_sides("Box", "3D")
    for key, _ in sides:
        setattr(air, f"Pad{key}", mm)
    return air


def bar_study(name, items, size=SIZE, pad=30, shape=None, air_size=None, label="Busbar"):
    """A busbar (or shape) in a Padding Box Air Region; items(study, body) adds the items."""
    shape = shape or block(-5, -2, 0, 5, 2, 100)
    doc, study, (body,) = study_of(name, "3D", [(label, shape)], size=size)
    air = pad_air(study, [body], pad)
    done(study, [body], air)
    if air_size:
        objects.make_mesh_size(study, air_size, [(air, "")])
    items(study, body)
    return study


def section_face(study, body):
    """The name of the section face of body (its first solid's) in a Swept Body of cases.swept."""
    study.Document.recompute()
    return validation.swept_sections(study)[body.Name][0].start


def quad_grid(study, body, face):
    """A Transfinite Body and a Recombine on the section face of body: a grid of quads, so hexahedra."""
    whole_pick(objects.make_transfinite_body(study, [body]), body, face)
    whole_pick(objects.make_recombine(study, [body]), body, face)


def sw01_items(study, body):
    cases.swept(study, [(body, "")], path_size=4.0)
    face = section_face(study, body)
    quad_grid(study, body, face)
    section_skin(study, body, face, 1000)


def sw01():
    return bar_study("SW-01", sw01_items)


def sw02():
    def items(study, body):
        cases.swept(study, [(body, "")])
        section_skin(study, body, section_face(study, body), 10000).QuadLayers = True

    return bar_study("SW-02", items, size=2, pad=20, shape=Part.makeCylinder(3, 100), air_size=8, label="Wire")


def sw03():
    def items(study, body):
        cases.swept(study, [(body, "")])
        section_skin(study, body, section_face(study, body), 1000, sigma=3.5e7)

    return bar_study("SW-03", items, size=10, pad=20, shape=block(-50, -50, 0, 50, 50, 2), label="Plate")


def sw04():
    def items(study, body):
        cases.swept(study, [(body, "")], path_size=4.0)
        quad_grid(study, body, section_face(study, body))

    return bar_study("SW-04", items)


def sw12():
    """SW-01's busbar with its end face (z = 0) on a 40 x 40 x 10 terminal block (z -10..0); both have a Skin Layer, the
    busbar's on its section face."""
    shapes = [("Busbar", block(-5, -2, 0, 5, 2, 100)), ("Terminal", block(-20, -20, -10, 20, 20, 0))]
    doc, study, (bar, term) = study_of("SW-12", "3D", shapes)
    done(study, [bar, term], pad_air(study, [bar, term], 12))
    sw01_items(study, bar)
    skin(study, term, f=1000, sigma=5.8e7)
    return study


def refusal(name, shapes, items):
    """A Study of the bodies [(name, shape)] in a Padding Box Air Region (12 mm); items(study, bodies, air) adds the
    items that are refused."""
    doc, study, bodies = study_of(name, "3D", shapes)
    air = pad_air(study, bodies, 12)
    done(study, bodies, air)
    items(study, bodies, air)
    return study


def bar_shape():
    return ("Busbar", block(-5, -2, 0, 5, 2, 100))


def sw05a():
    return refusal("SW-05a", [("Ball", Part.makeSphere(5))], lambda s, bodies, air: cases.swept(s, [(bodies[0], "")]))


def sw05b():
    return refusal("SW-05b", [bar_shape()], lambda s, bodies, air: objects.make_swept_body(s, [(air, "")]))


def sw05c():
    def items(study, bodies, air):
        cases.swept(study, [(bodies[0], "")])
        objects.make_transfinite_body(study, bodies)

    return refusal("SW-05c", [bar_shape()], items)


def sw05d():
    def items(study, bodies, air):
        for body in bodies:
            cases.swept(study, [(body, "")])

    return refusal("SW-05d", [bar_shape(), ("Next", block(5, -2, 0, 15, 2, 100))], items)


def sw05e():
    def items(study, bodies, air):
        cases.swept(study, [(bodies[0], "")])

    return refusal("SW-05e", [bar_shape(), ("Block", block(5, -2, 0, 15, 0, 50))], items)


def types3(msh, name):
    """{element type name: elements} of the 3D physical group name in a mesh file."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        out = {}
        for d, tag in gmsh.model.getPhysicalGroups(3):
            if gmsh.model.getPhysicalName(d, tag) != name:
                continue
            for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag):
                for etype, elements, _ in zip(*gmsh.model.mesh.getElements(3, ent)):
                    key = gmsh.model.mesh.getElementProperties(etype)[0]
                    out[key] = out.get(key, 0) + len(elements)
        return out
    finally:
        gmsh.finalize()


def air_quality(msh):
    """(minimum SICN, elements below POOR) of the 3D physical group Air of a mesh file."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        worst, poor = 1.0, 0
        for d, tag in gmsh.model.getPhysicalGroups(3):
            if gmsh.model.getPhysicalName(d, tag) != "Air":
                continue
            for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag):
                for etype, elements, _ in zip(*gmsh.model.mesh.getElements(3, ent)):
                    q = gmsh.model.mesh.getElementQualities(elements, "minSICN")
                    worst, poor = min(worst, float(min(q))), poor + int((q < POOR).sum())
        return worst, poor
    finally:
        gmsh.finalize()


FACES_3D = {  # gmsh element type: (nodes, its faces), as tests/freecad_addon/test_mesher.py
    4: (4, ((0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3))),
    5: (8, ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))),
    6: (6, ((0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5))),
    7: (5, ((0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4))),
}


def free_faces_inside(msh):
    """The faces of the 3D elements used once that are not on the model's bounding box: none in a conformal mesh."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        tags, coords = gmsh.model.mesh.getNodes()[:2]
        at = {int(t): coords[3 * k : 3 * k + 3] for k, t in enumerate(tags)}
        box = gmsh.model.getBoundingBox(-1, -1)
        count = {}
        for _, e in gmsh.model.getEntities(3):
            for typ, nodes in zip(*gmsh.model.mesh.getElements(3, e)[::2]):
                n, faces = FACES_3D[int(typ)]
                for k in range(0, len(nodes), n):
                    cell = nodes[k : k + n]
                    for f in faces:
                        key = tuple(sorted(int(cell[i]) for i in f))
                        count[key] = count.get(key, 0) + 1
        lo, hi = box[:3], box[3:]

        def on_box(f):
            return any(all(abs(at[n][i] - b[i]) < 1e-6 for n in f) for i in range(3) for b in (lo, hi))

        return [f for f, c in count.items() if c == 1 and not on_box(f)]
    finally:
        gmsh.finalize()


def z_steps(msh, name):
    """The steps between the z of the nodes of the 3D physical group name, from the lowest z up."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        z = set()
        for d, tag in gmsh.model.getPhysicalGroups(3):
            if gmsh.model.getPhysicalName(d, tag) == name:
                z |= {round(float(x), 6) for x in gmsh.model.mesh.getNodesForPhysicalGroup(d, tag)[1][2::3]}
        z = sorted(z)
        return [b - a for a, b in zip(z, z[1:])]
    finally:
        gmsh.finalize()


def sw_report(folder, name):
    """(text, new types of the part, new msh): the part's element types, today's and new, and the air's worst elements."""
    msh = {w: os.path.join(folder, w, "pre_geom.msh") for w in ("new", "today")}
    types = {w: types3(msh[w], name) for w in msh}
    air = {w: air_quality(msh[w]) for w in msh}
    text = (
        f"{name} elements: new {sum(types['new'].values())} {types['new']}, today {sum(types['today'].values())}"
        f" {types['today']}; Air minimum SICN: new {air['new'][0]:.3f} ({air['new'][1]} elements below {POOR}),"
        f" today {air['today'][0]:.3f} ({air['today'][1]} below {POOR})"
    )
    return text, types["new"], msh["new"]


def sw01_after(folder):
    """(passed, text): the busbar is hexahedra only; the counts today and new and the air's quality printed."""
    text, types, msh = sw_report(folder, "Busbar")
    return set(types) == {"Hexahedron 8"}, text + f"; free faces inside: {len(free_faces_inside(msh))}"


def sw02_after(folder):
    """(passed, text): hexahedra (the quads of the section) and prisms."""
    text, types, msh = sw_report(folder, "Wire")
    return types.get("Hexahedron 8", 0) > 0 and types.get("Prism 6", 0) > 0, text


def sw03_after(folder):
    """(passed, text): the "deeper than half" warning printed."""
    warnings = [x for x in new_warnings(folder, "SW-03") if DEEPER in x]
    text, _, _ = sw_report(folder, "Plate")
    return bool(warnings), "Validate: " + (" | ".join(warnings) or "no warning") + "; " + text


def sw04_after(folder):
    """(passed, text): hexahedra only, every step along the path the same."""
    text, types, msh = sw_report(folder, "Busbar")
    steps = z_steps(msh, "Busbar")
    ok = set(types) == {"Hexahedron 8"} and max(steps) - min(steps) < 1e-6
    return ok, text + f"; steps along z {min(steps):.2f}..{max(steps):.2f}"


def sw12_after(folder):
    """(passed, text): no free faces inside, and every step of the busbar along z the same, at the terminal end (z 0)
    as at the free end (z 100)."""
    text, types, msh = sw_report(folder, "Busbar")
    free = free_faces_inside(msh)
    steps = z_steps(msh, "Busbar")
    ok = not free and max(steps) - min(steps) < 1e-6
    text += (
        f"; free faces inside: {len(free)}; first step at the terminal {steps[0]:.2f}, at the free end {steps[-1]:.2f}"
    )
    return ok, text


SW_CUT = {
    "clip": "y",
    "at": 0.0,
    "zoom": (-12, -6, 12, 106),
    "across": {"clip": "z", "at": 50.0, "zoom": (-12, -8, 12, 8)},
}
CASES += [
    (
        "SW-01",
        "3D copper busbar 10 x 4 x 100 (size 4) in a Padding Box Air Region: Swept Body (path size 4) with a"
        " Transfinite Body, a Recombine and a Skin Layer 1 kHz (δ 2.09) on its section face: a grid of quads graded"
        " toward the skin, hexahedra; cut at y = 0",
        sw01,
        "meshes",
        SW_CUT,
    ),
    (
        "SW-02",
        "3D round wire r 3 x 100 (size 2): Swept Body with a Skin Layer 10 kHz (δ 0.66) on its section face, Prism"
        " layers ticked: quad rows along the circle and triangles inside, hexahedra and prisms; cut at y = 0",
        sw02,
        "meshes",
        {
            "clip": "y",
            "at": 0.0,
            "zoom": (-8, -4, 8, 104),
            "across": {"clip": "z", "at": 50.0, "zoom": (-10, -8, 10, 8)},
        },
    ),
    (
        "SW-03",
        "3D aluminium plate 100 x 100 x 2 (size 10): Swept Body with a Skin Layer 1 kHz (δ 2.69, fills the plate) on"
        " its section face (an end face 100 x 2: the plate is swept 100 along x): Validate's 'deeper than half'"
        " warning; triangles of the skin's size all through the section, prisms; cut at y = 0 and across at x = 0"
        " (the edge at y = 50)",
        sw03,
        "meshes",
        {
            "clip": "y",
            "at": 0.0,
            "zoom": (-30, -3, 30, 5),
            "across": {"clip": "x", "at": 0.0, "zoom": (28, -3, 52, 5)},
        },
    ),
    (
        "SW-04",
        "SW-01's busbar: Swept Body with a Transfinite Body and a Recombine on its section face, no Skin Layer: a grid"
        " of quads, uniform hexahedra; cut at y = 0",
        sw04,
        "meshes",
        SW_CUT,
    ),
    ("SW-05a", "A swept sphere: refused", sw05a, "is not a sweep", {}),
    ("SW-05b", "The Air Region swept: refused", sw05b, "cannot be a Swept Body", {}),
    ("SW-05c", "A swept bar with a Transfinite Body: refused", sw05c, "a body is swept or structured, not both", {}),
    ("SW-05d", "Two swept bars touching: refused", sw05d, "which is swept", {}),
    ("SW-05e", "A block on half of a swept bar's side: refused", sw05e, "touches only part of", {}),
    (
        "SW-12",
        "SW-01's busbar with its end on a 40 x 40 x 10 terminal block (own Skin Layer): conformal with the block,"
        " equal steps along z at both ends; cut at y = 0",
        sw12,
        "meshes",
        {
            "clip": "y",
            "at": 0.0,
            "zoom": (-25, -14, 25, 106),
            "across": {"clip": "z", "at": 50.0, "zoom": (-12, -8, 12, 8)},
        },
    ),
]
AFTER.update({"SW-01": sw01_after, "SW-02": sw02_after, "SW-03": sw03_after, "SW-04": sw04_after, "SW-12": sw12_after})


# --- Swept Body, Stage 2: revolved and closed sweeps --------------------------------------------------------------------
# A rectangle in the XZ plane revolved about an axis parallel to z, as a user would make it. The rings are meshed with a
# Swept Body (stations by angle) and compared with the graded Skin Layer alone. A closed ring has no section face to
# pick yet, so its Skin Layer picks the whole body and follows its Prism layers checkbox.


def revolved(x0, x1, z0, z1, angle, about_x=0.0):
    """The rectangle x x0..x1, z z0..z1 (y = 0) revolved by angle degrees about the line parallel to z through
    (about_x, 0)."""
    pts = [V(x0, 0, z0), V(x1, 0, z0), V(x1, 0, z1), V(x0, 0, z1), V(x0, 0, z0)]
    return Part.Face(Part.makePolygon(pts)).revolve(V(about_x, 0, 0), V(0, 0, 1), angle)


def sw06():
    """A winding turn: a closed ring of 10 x 4 section (radius 20..30, z 0..4), copper, size 4, Padding Box air."""

    def items(study, body):
        skin(study, body, f=1000, sigma=5.8e7)
        cases.swept(study, [(body, "")])

    return bar_study("SW-06", items, pad=10, shape=revolved(20, 30, 0, 4, 360), label="Turn")


def sw07():
    """A toroidal conductor: torus R 20, r 3 (size 2) with a Skin Layer at 10 kHz."""

    def items(study, body):
        skin(study, body, f=10000, sigma=5.8e7, quads=True)
        cases.swept(study, [(body, "")])

    return bar_study("SW-07", items, size=2, pad=8, shape=Part.makeTorus(20, 3), air_size=6, label="Torus")


def sw08():
    """A busbar bend: 10 x 4 section revolved 90 deg about an axis 30 from its inner side (axis through x = -30)."""
    shape = revolved(0, 10, 0, 4, 90, about_x=-30)
    return bar_study("SW-08", swept_items(1000, grid=True), pad=10, shape=shape, label="Bend")


def angle_steps(msh, name, cx, rc):
    """The steps of arc length (at the radius rc) between the angles about (cx, 0) of the nodes of the 3D physical
    group name, from the lowest angle up."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        a = set()
        for d, tag in gmsh.model.getPhysicalGroups(3):
            if gmsh.model.getPhysicalName(d, tag) == name:
                xyz = gmsh.model.mesh.getNodesForPhysicalGroup(d, tag)[1]
                a |= {round(math.atan2(xyz[k + 1], xyz[k] - cx), 5) for k in range(0, len(xyz), 3)}
        a = sorted(a)
        return [rc * (y - x) for x, y in zip(a, a[1:])]
    finally:
        gmsh.finalize()


def ring_text(folder, name):
    text, types, msh = sw_report(folder, name)
    free = free_faces_inside(msh)
    return text + f"; free faces inside: {len(free)}", types, msh, free


def sw06_after(folder):
    """(passed, text): prisms only (a ring's whole-body Skin Layer without Prism layers grades triangles), no free faces
    inside."""
    text, types, _, free = ring_text(folder, "Turn")
    return set(types) == {"Prism 6"} and not free, text


def sw07_after(folder):
    """(passed, text): hexahedra and prisms, no free faces inside."""
    text, types, _, free = ring_text(folder, "Torus")
    return types.get("Hexahedron 8", 0) > 0 and types.get("Prism 6", 0) > 0 and not free, text


def sw08_after(folder):
    """(passed, text): hexahedra only, no free faces inside; every step along the arc the same, at the ends too."""
    text, types, msh, free = ring_text(folder, "Bend")
    steps = angle_steps(msh, "Bend", -30.0, 35.0)  # rc: the section x 0..10 is 30..40 from the axis
    ok = set(types) == {"Hexahedron 8"} and not free and max(steps) - min(steps) < 1e-2  # angles kept to 1e-5 rad
    return ok, text + f"; arc steps first {steps[0]:.2f}, last {steps[-1]:.2f}, largest {max(steps):.2f} ({len(steps)})"


RING_ACROSS = {"clip": "y", "at": 0.0, "zoom": (8, -10, 42, 14)}
CASES += [
    (
        "SW-06",
        "3D copper winding turn: closed ring, section 10 x 4, inner radius 20 (size 4) in a Padding Box Air Region:"
        " Swept Body and a Skin Layer 1 kHz (δ 2.09) on the whole body (a ring has no section face), Prism layers not"
        " ticked: graded triangles in the section (3 δ fills the 4 mm thickness, so they are fine all through),"
        " prisms; cut at z = 2",
        sw06,
        "meshes",
        {"clip": "z", "at": 2.0, "zoom": (-40, -40, 40, 40), "across": RING_ACROSS},
    ),
    (
        "SW-07",
        "3D toroidal conductor R 20, r 3 (size 2): Swept Body and a Skin Layer 10 kHz (δ 0.66) on the whole body (a"
        " ring has no section face), Prism layers ticked: quad rows along the circle and triangles inside, hexahedra"
        " and prisms; cut at z = 0",
        sw07,
        "meshes",
        {
            "clip": "z",
            "at": 0.0,
            "zoom": (-34, -34, 34, 34),
            "across": {"clip": "y", "at": 0.0, "zoom": (10, -8, 34, 8)},
        },
    ),
    (
        "SW-08",
        "3D copper busbar bend: 10 x 4 section revolved 90 deg about an axis 30 from its inner side (size 4): Swept"
        " Body with a Transfinite Body, a Recombine and a Skin Layer 1 kHz on its section face: a graded grid of quads,"
        " hexahedra, equal steps along the arc; cut at z = 2",
        sw08,
        "meshes",
        {
            "clip": "z",
            "at": 2.0,
            "zoom": (-52, -12, 12, 52),
            "across": {"clip": "y", "at": 1.5, "zoom": (-12, -10, 22, 14)},
        },
    ),
]
AFTER.update({"SW-06": sw06_after, "SW-07": sw07_after, "SW-08": sw08_after})


# --- Swept Body, Stage 3: helical and chained sweeps -------------------------------------------------------------------
# Strands and coil turns are PartDesign pipes along a Part Helix about z in Frenet mode (test_sweeps.helix_pipe, made as
# litz1 was), the bent busbar a Pad of a plan-view sketch, as a user would make them. The after-checks print the counts,
# the air's worst elements, the free faces inside and the steps along the path. The air's min SICN next to a skinned
# swept body is low (about 0.008 by a strand): a known limit of gmsh's air mesh on the thin skin quads, printed only.

COPPER = 5.8e7  # S/m
LITZ1 = r"C:\Users\hamed\Desktop\delme\litz\litz1.FCStd"
# A strand's air does not always mesh at its sizes 0.3: gmsh's air mesh sometimes stops at "overlapping facets" on the
# stretched quads (path 0.6, section 0.15 failed in about half the runs). Path 0.4, section 0.2 meet it every time.
STRAND_SIZES = {"path_size": 0.4, "section_size": 0.2}


def swept_items(f, path_size=0.0, section_size=0.0, then=None, layer=None, quads=False, grid=False):
    """items(study, body) of bar_study: a Swept Body and a copper Skin Layer at f Hz on its section face (layer: its
    Layer Depth in δ, else the default 3; quads: Prism layers ticked, quad rows along a smooth outline; grid: a
    Transfinite Body and a Recombine on the face too, a graded grid of quads); then(study, body) adds more."""

    def items(study, body):
        item = cases.swept(study, [(body, "")], path_size=path_size)
        item.SectionSize = section_size
        face = section_face(study, body)
        if grid:
            quad_grid(study, body, face)
        item = section_skin(study, body, face, f)
        item.QuadLayers = quads
        if layer:
            item.LayerDepth = layer
        study.Document.recompute()
        if then:
            then(study, body)

    return items


def strand_study(name, shape, then=None):
    """A litz strand (round r 0.45 on a helix r 1.2) of size 0.3 in a Padding Box Air Region (3 mm, size 0.6): a Swept
    Body of STRAND_SIZES and a Skin Layer 100 kHz (δ 0.21) 2 δ deep on its section face, Prism layers ticked (the
    default 3 δ is deeper than the radius: graded triangles, prisms only)."""
    items = swept_items(100000, then=then, layer=2.0, quads=True, **STRAND_SIZES)
    return bar_study(name, items, size=0.3, pad=3, shape=shape, air_size=0.6, label="Strand")


def sw09():
    return strand_study("SW-09", helix_pipe(10, 15, 1.2, ("circle", 0.45)))


def sw10():
    """A coil turn: a 2 x 4 rectangle on a Frenet helix r 20, pitch 6, one turn, size 1."""
    coil = helix_pipe(6, 6, 20, ("rect", 2, 4))
    return bar_study("SW-10", swept_items(10000, grid=True), size=1, pad=6, shape=coil, air_size=4, label="Coil")


def padded_bend():
    """A bent busbar made as a Pad of a plan-view sketch on the XY plane: a band 10 wide along line 30 + arc r 20, 90
    deg + line 30 (centre line from (0, 0) along x, about (30, 20), then along y to (50, 50)), padded 4."""
    import Sketcher  # noqa: F401 - registers Sketcher::SketchObject
    import PartDesign  # noqa: F401 - registers PartDesign::Pad

    def arc(r):
        return Part.ArcOfCircle(Part.Circle(V(30, 20, 0), V(0, 0, 1), r), -math.pi / 2, 0)

    line = Part.LineSegment
    doc = App.newDocument("PaddedBend")
    try:
        body = doc.addObject("PartDesign::Body", "Body")
        sketch = body.newObject("Sketcher::SketchObject", "Sketch")
        sketch.AttachmentSupport = [(next(f for f in body.Origin.OriginFeatures if f.Role == "XY_Plane"), "")]
        sketch.MapMode = "FlatFace"
        for g in (
            line(V(0, -5, 0), V(30, -5, 0)),
            arc(25),
            line(V(55, 20, 0), V(55, 50, 0)),
            line(V(55, 50, 0), V(45, 50, 0)),
            line(V(45, 50, 0), V(45, 20, 0)),
            arc(15),
            line(V(30, 5, 0), V(0, 5, 0)),
            line(V(0, 5, 0), V(0, -5, 0)),
        ):
            sketch.addGeometry(g)
        pad = body.newObject("PartDesign::Pad", "Pad")
        pad.Profile = sketch
        pad.Length = 4
        doc.recompute()
        return pad.Shape.Solids[0].copy()
    finally:
        App.closeDocument(doc.Name)


def sw11():
    return bar_study("SW-11", swept_items(1000, grid=True), pad=10, shape=padded_bend(), label="Bend")


def litz1_strand():
    """litz1's strand as the user built it (a PartDesign AdditivePipe, Frenet, 1.2 turns): its solid, read from a copy
    of the file, so the file itself is never opened or saved."""
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "litz1.FCStd")
        shutil.copyfile(LITZ1, copy)
        doc = App.openDocument(copy)
        try:
            return doc.getObject("AdditivePipe").Shape.Solids[0].copy()
        finally:
            App.closeDocument(doc.Name)


def sw13():
    return strand_study("SW-13", litz1_strand())


def far_end(body):
    """(name, face) of the body's flat face highest in z: a strand's far end."""
    return max(
        ((f"Face{k}", f) for k, f in enumerate(body.Shape.Faces, 1) if f.Surface.TypeId == "Part::GeomPlane"),
        key=lambda nf: nf[1].CenterOfMass.z,
    )


def sw14():
    """SW-13's strand made in PartDesign's Standard mode (its seam twists: exported rebuilt), with an excitation on the
    original body's far end face."""

    def excitation(study, body):
        objects.make_excitation(study, "In", [(body, far_end(body)[0])])
        study.Document.recompute()

    return strand_study("SW-14", helix_pipe(10, 12, 1.2, ("circle", 0.45), frenet=False), then=excitation)


def helix_steps(msh, angle, length):
    """The steps along the path (mm, at the profile's centre, of length) between the stations of a sweep along a helix
    about z turning angle degrees, read off the first curve of the mesh that turns by angle about z: a lateral edge
    or the seam of the swept body, with a node at each station."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        for _, c in gmsh.model.getEntities(1):
            xyz = gmsh.model.mesh.getNodes(1, c, includeBoundary=True)[1]
            z_phi = sorted((xyz[k + 2], math.atan2(xyz[k + 1], xyz[k])) for k in range(0, len(xyz), 3))
            turns = [z_phi[0][1]] if z_phi else []
            for _, p in z_phi[1:]:
                turns.append(turns[-1] + (p - turns[-1] + math.pi) % (2 * math.pi) - math.pi)
            if len(turns) > 2 and abs(abs(math.degrees(turns[-1] - turns[0])) - angle) < 1:
                return [abs(b - a) * length / math.radians(angle) for a, b in zip(turns, turns[1:])]
        return []
    finally:
        gmsh.finalize()


def helix_text(folder, name, angle, advance, rc):
    """(text, types, free, steps): ring_text with the steps along the helix printed; steps is None when they do not
    add up to the path's length."""
    text, types, msh, free = ring_text(folder, name)
    length = math.hypot(rc * math.radians(angle), advance)
    steps = helix_steps(msh, angle, length)
    if not steps:
        return text + "; no curve of the mesh runs along the helix", types, free, None
    text += (
        f"; {len(steps)} steps along the path ({length:.2f}): first {steps[0]:.3f}, last {steps[-1]:.3f}, largest"
        f" {max(steps):.3f}"
    )
    return text, types, free, steps if abs(sum(steps) - length) < 1e-3 * length else None


def strand_after(angle, advance):
    def after(folder):
        """(passed, text): hexahedra and prisms, no free faces inside, stations all along the helix, no step shorter
        than half the skin's first (δ 0.21 / 2 per δ)."""
        text, types, free, steps = helix_text(folder, "Strand", angle, advance, 1.2)
        ok = types.get("Hexahedron 8", 0) > 0 and types.get("Prism 6", 0) > 0 and not free and steps is not None
        ok = ok and min(steps) > 0.05
        return ok, text

    return after


def sw10_after(folder):
    """(passed, text): hexahedra only, no free faces inside, stations all along the helix."""
    text, types, free, steps = helix_text(folder, "Coil", 360, 6, 20)
    return set(types) == {"Hexahedron 8"} and not free and steps is not None, text


JOINTS = (30.0, 30.0 + 10 * math.pi)  # along SW-11's centre line: where the arc starts and ends


def bend_path(x, y):
    """The distance along SW-11's centre line of the station through (x, y)."""
    if x <= 30:
        return x
    if y <= 20:
        return 30 + 20 * (math.atan2(y - 20, x - 30) + math.pi / 2)
    return JOINTS[1] + y - 20


def sw11_after(folder):
    """(passed, text): hexahedra only, no free faces inside, a station at each joint, the steps of each piece (line,
    arc, line) the same and none longer than the size, at the ends too."""
    import gmsh

    text, types, msh, free = ring_text(folder, "Bend")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        s = set()
        for d, tag in gmsh.model.getPhysicalGroups(3):
            if gmsh.model.getPhysicalName(d, tag) == "Bend":
                xyz = gmsh.model.mesh.getNodesForPhysicalGroup(d, tag)[1]
                s |= {round(bend_path(xyz[k], xyz[k + 1]), 5) for k in range(0, len(xyz), 3)}
    finally:
        gmsh.finalize()
    s = sorted(s)
    steps = [b - a for a, b in zip(s, s[1:])]
    joints = [bool(min(abs(x - j) for x in s) < 1e-4) for j in JOINTS]
    cuts = [s[0], *JOINTS, s[-1]]
    per_piece = [[b - a for a, b in zip(s, s[1:]) if lo - 1e-4 < a and b < hi + 1e-4] for lo, hi in zip(cuts, cuts[1:])]
    even = all(p and max(p) - min(p) < 1e-3 for p in per_piece) and max(steps) < SIZE + 1e-6
    ok = set(types) == {"Hexahedron 8"} and not free and all(joints) and even
    text += (
        f"; {len(steps)} steps along the path ({s[-1] - s[0]:.2f}): first {steps[0]:.2f}, last {steps[-1]:.2f},"
        f" largest {max(steps):.2f}; a station at the joints {JOINTS[0]:.2f} and {JOINTS[1]:.2f}: {joints}"
    )
    return ok, text


def sw14_after(folder):
    """(passed, text): rebuilt, then SW-13's check; the excitation's nodes lie on the strand's far end face; the air's
    min SICN at least 0.005 (the pyramids' fallback left slivers of 0.0004)."""
    import gmsh

    doc = App.openDocument(os.path.join(folder, "new", "SW-14.FCStd"))
    try:
        body = doc.getObject("Strand")
        rebuilt = sweeps.recognise(body.Shape.Solids[0]).rebuild
        end = far_end(body)[1]
        centre, normal = end.CenterOfMass, end.normalAt(*end.Surface.parameter(end.CenterOfMass))
    finally:
        App.closeDocument(doc.Name)
    ok, text = strand_after(432, 12)(folder)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(os.path.join(folder, "new", "pre_geom.msh"))
        tag = next(t for d, t in gmsh.model.getPhysicalGroups(2) if gmsh.model.getPhysicalName(d, t).startswith("In"))
        xyz = gmsh.model.mesh.getNodesForPhysicalGroup(2, tag)[1]
    finally:
        gmsh.finalize()
    points = [V(*xyz[k : k + 3]) for k in range(0, len(xyz), 3)]
    on_end = all(abs((p - centre).dot(normal)) < 1e-4 and (p - centre).Length < 0.45 + 1e-4 for p in points)
    text = (
        f"rebuilt: {rebuilt}; {text}; excitation In (picked on the original end face): {len(points)} nodes, all on"
        f" the end face: {on_end}"
    )
    worst, poor = air_quality(os.path.join(folder, "new", "pre_geom.msh"))
    text += f"; Air min SICN {worst:.4f} ({poor} below {POOR})"
    return ok and rebuilt and on_end and len(points) > 10 and worst >= 0.005, text


def helix_cut(top, across_z, across_box):
    """The picture hints of a strand: cut through the helix axis (y = 0), and across the strand at z = across_z."""
    return {
        "clip": "y",
        "at": 0.0,
        "zoom": (-2.4, -1.0, 2.4, top + 1.0),
        "across": {"clip": "z", "at": across_z, "zoom": across_box},
    }


CASES += [
    (
        "SW-09",
        "3D litz strand: round r 0.45 on a Frenet helix r 1.2, pitch 10, 1.5 turns (size 0.3): Swept Body (path 0.4,"
        " section 0.2: gmsh's air mesh is not reliable at 0.6 / 0.15) with a Skin Layer 100 kHz (δ 0.21) 2 δ deep on"
        " its section face, Prism layers ticked: quad rows along the circle, hexahedra and prisms; cut through the"
        " helix axis",
        sw09,
        "meshes",
        helix_cut(15, 7.5, (-1.8, -2.0, 1.8, -0.4)),
    ),
    (
        "SW-10",
        "3D copper coil turn: 2 x 4 rectangle on a Frenet helix r 20, pitch 6, 1 turn (size 1): Swept Body with a"
        " Transfinite Body, a Recombine and a Skin Layer 10 kHz (δ 0.66) on its section face: a graded grid of quads,"
        " hexahedra; cut at z = 3",
        sw10,
        "meshes",
        {
            "clip": "z",
            "at": 3.0,
            "zoom": (-25, -25, 25, 25),
            "across": {"clip": "x", "at": 0.0, "zoom": (14, -3, 26, 7)},
        },
    ),
    (
        "SW-11",
        "3D copper bent busbar, a Pad 4 thick of a plan sketch 10 wide along line 30 + arc r 20, 90 deg + line 30"
        " (size 4): Swept Body with a Transfinite Body, a Recombine and a Skin Layer 1 kHz (δ 2.09) on its section"
        " face: a graded grid of quads, hexahedra, a station at each joint; cut at z = 2",
        sw11,
        "meshes",
        {
            "clip": "z",
            "at": 2.0,
            "zoom": (-5, -10, 60, 55),
            "across": {"clip": "x", "at": 15.0, "zoom": (-9, -4, 9, 8)},
        },
    ),
    (
        "SW-13",
        "litz1's strand as the user built it (PartDesign pipe, Frenet, 1.2 turns), copied into a new Study: SW-09's"
        " Swept Body and Skin Layer on its section face (Prism layers ticked): quad rows, hexahedra and prisms; cut"
        " through the helix axis",
        sw13,
        "meshes",
        helix_cut(12, 6.0, (-2.0, -1.5, 0.0, 1.0)),
    ),
    (
        "SW-14",
        "SW-13's strand made in PartDesign's Standard mode (its seam twists: meshed rebuilt as a Frenet pipe), the"
        " same items, with an excitation picked on its far end face; cut through the helix axis",
        sw14,
        "meshes",
        helix_cut(12, 6.0, (-2.0, -1.5, 0.0, 1.0)),
    ),
]
AFTER.update({"SW-09": strand_after(540, 15), "SW-10": sw10_after, "SW-11": sw11_after, "SW-13": strand_after(432, 12)})
AFTER["SW-14"] = sw14_after


# --- Swept Body, Stage 4: swept cells in Studies with Symmetric Groups ----------------------------------------------
# The cell of a Symmetric Group is swept, its copies copied and the air meshed round them. Today is the same Study with
# the Skin Layer on the whole cell as graded tetrahedra and no Swept Body. The after-checks print the counts, the air's
# worst elements, the free faces inside and the copies meshed.


def sws1():
    """litz1 as the user built it, opened from a temporary copy (the file itself is never opened or saved): its
    Symmetric Group of 6 strands (the Body rotated by 60 deg), size 0.3, in a Padding Box Air Region (3 mm, size 0.6);
    a Swept Body of STRAND_SIZES on the strand cell and a copper Skin Layer at 100 kHz, 2 δ deep, on its section face,
    Prism layers ticked. litz1 has no Excitations."""
    import atexit
    import shutil
    import tempfile

    tmp = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, tmp, True)  # the catalogue saves the Study elsewhere before it ends
    copy = os.path.join(tmp, "litz1.FCStd")
    shutil.copyfile(LITZ1, copy)
    doc = App.openDocument(copy)
    study, body = doc.getObject("Study"), doc.getObject("Body")
    assert not objects.excitations(study), "litz1 has Excitations now: check that they land on every strand end"
    (ring,) = objects.symmetric_groups(study)
    assert [c.Name for c in ring.Cells] == ["Body"] and len(objects.group_transforms(ring)) == 6
    study.MeshSizesGroup.DefaultMeshSize = 0.3
    air = pad_air(study, [body], 3)
    objects.assign(study, [air], symcases.libraries(study)["Air"], 0, name="Air")
    objects.make_mesh_size(study, 0.6, [(air, "")])
    swept_items(100000, layer=2.0, quads=True, **STRAND_SIZES)(study, body)
    doc.recompute()
    return study


SECTOR_RING = (19.0, 21.0, -2.0, 2.0, 45.0)  # r 19..21 (rc 20), z -2..2, 0..45 deg, turned 8 times


def sector_study(name, free_bar=False):
    """A copper winding sector: the 2 x 4 rectangle r 19..21, z -2..2 revolved 45 deg about z, the cell of 8 rotations
    by 45 deg, size 1, in a Padding Box Air Region (6 mm on every side, so its top and bottom are no cuts of the
    domain; Mesh Size 4 on it); a Swept Body on the cell with a Transfinite Body, a Recombine and a Skin Layer 10 kHz
    (δ 0.66) on its section face. free_bar: a free copper bar 4 x 4 x 4 at x 30..34 in the same Swept Body. Returns
    (study, Swept Body)."""
    r1, r2, z1, z2, pitch = SECTOR_RING
    shapes = [("Sector", revolved(r1, r2, z1, z2, pitch))]
    if free_bar:
        shapes.append(("Bar", block(30, -2, -2, 34, 2, 2)))
    doc = App.newDocument(name.replace("-", "_"))
    study, bodies = cases.new_study(doc, "3D", shapes)
    study.MeshSizesGroup.DefaultMeshSize = 1.0
    lib = symcases.libraries(study)
    sector = bodies[0]
    symcases.group(study, "Ring", [sector], [symcases.rotate_rule(pitch, 8)], lib={sector.Name: lib["Copper"]})
    if free_bar:
        objects.assign(study, bodies[1:], lib["Copper"], 0)
    air = pad_air(study, bodies, 6)
    objects.assign(study, [air], lib["Air"], 0, name="Air")
    objects.make_mesh_size(study, 4.0, [(air, "")])
    item = cases.swept(study, [(b, "") for b in bodies])
    face = section_face(study, sector)
    quad_grid(study, sector, face)
    section_skin(study, sector, face, 10000)
    doc.recompute()
    return study, item


def sws2():
    return sector_study("SW-S2")[0]


FREE_SWEPT = "is a free object; in a Study with Symmetric Groups only cell objects are swept."


def sws3():
    """SW-S2 with a free bar in the same Swept Body: Validate refuses the bar, and only the bar (the cell is still
    swept: no text on the Sector, which SW-S2 meshes swept)."""
    study, item = sector_study("SW-S3", free_bar=True)
    objects.sync_parts(study)  # as symcases.finish does before the catalogue validates
    study.Document.recompute()
    texts = [p.text for p in validation.errors(validation.validate(study))]
    want = f"Swept Body {item.Label}: Bar {FREE_SWEPT}"
    shown = [t.replace(FREE_SWEPT, "(the free-object text)") for t in texts]  # so a failure never matches the row
    assert texts == [want], f"Validate gave {shown}, not the free bar's refusal alone"
    return study


def part_cells(msh, name):
    """[(corner node tags, centroid)] of the 3D elements of the physical group name in a mesh file."""
    import gmsh
    import numpy as np

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(msh)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        at = dict(zip(tags.astype(int), np.reshape(coords, (-1, 3))))
        out = []
        for d, tag in gmsh.model.getPhysicalGroups(3):
            if gmsh.model.getPhysicalName(d, tag) != name:
                continue
            for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag):
                for etype, _, nodes in zip(*gmsh.model.mesh.getElements(3, ent)):
                    each = gmsh.model.mesh.getElementProperties(etype)[3]
                    for cell_nodes in np.reshape(nodes, (-1, each)).astype(int):
                        out.append((list(cell_nodes), np.mean([at[n] for n in cell_nodes], axis=0)))
        return out
    finally:
        gmsh.finalize()


def pieces(cells):
    """The element counts of the connected pieces (elements sharing a node) of cells, largest first."""
    parent = {}

    def root(n):
        while parent.setdefault(n, n) != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for nodes, _ in cells:
        for n in nodes[1:]:
            parent[root(n)] = root(nodes[0])
    count = {}
    for nodes, _ in cells:
        count[root(nodes[0])] = count.get(root(nodes[0]), 0) + 1
    return sorted(count.values(), reverse=True)


def sws1_after(folder):
    """(passed, text): the strands are hexahedra and prisms, 6 separate copies of the same elements, no free faces
    inside, the air's min SICN above 0."""
    text, types, msh, free = ring_text(folder, PART_S1)
    copies = pieces(part_cells(msh, PART_S1))
    worst = air_quality(msh)[0]
    ok = types.get("Hexahedron 8", 0) > 0 and types.get("Prism 6", 0) > 0 and not free and worst > 0
    ok = ok and len(copies) == 6 and len(set(copies)) == 1
    return ok, text + f"; copies meshed: {len(copies)} of {sorted(set(copies))} elements; litz1 has no Excitations"


def sws2_after(folder):
    """(passed, text): hexahedra only, no free faces inside, 8 copies of the same elements (one per 45 deg); the
    skin's first layer (about δ / 2) at the inner and outer radius and at the top and bottom; every step along the
    path the same (no grading at the cuts)."""
    import numpy as np

    text, types, msh, free = ring_text(folder, PART_S2)
    cells = part_cells(msh, PART_S2)
    per_copy = [
        sum(1 for _, c in cells if 45 * k < math.degrees(math.atan2(c[1], c[0])) % 360 < 45 * (k + 1)) for k in range(8)
    ]
    r1, r2, z1, z2, _ = SECTOR_RING
    xyz = mesh_nodes(msh)
    r = np.hypot(xyz[:, 0], xyz[:, 1])
    xyz = xyz[(r > r1 - 1e-6) & (r < r2 + 1e-6) & (xyz[:, 2] > z1 - 1e-6) & (xyz[:, 2] < z2 + 1e-6)]
    radii = sorted({round(float(math.hypot(x, y)), 6) for x, y in xyz[:, :2]})
    z = sorted({round(float(v), 6) for v in xyz[:, 2]})
    angles = sorted({round(math.degrees(math.atan2(y, x)) % 360, 5) for x, y in xyz[:, :2]})
    steps = [b - a for a, b in zip(angles, angles[1:] + [angles[0] + 360])]
    first = (radii[1] - radii[0], radii[-1] - radii[-2], z[1] - z[0], z[-1] - z[-2])
    ok = set(types) == {"Hexahedron 8"} and not free and len(set(per_copy)) == 1 and per_copy[0] > 0
    ok = ok and all(s < 0.5 for s in first) and max(steps) - min(steps) < 1e-4
    text += (
        f"; copies meshed: 8 sectors of {sorted(set(per_copy))} elements; first layer at r {r1:g} / {r2:g} and z"
        f" {z1:g} / {z2:g}: {', '.join(f'{s:.2f}' for s in first)}; {len(steps)} steps along the path,"
        f" {min(steps):.4f}..{max(steps):.4f} deg"
    )
    return ok, text


PART_S1, PART_S2 = "Body", "Sector"
CASES += [
    (
        "SW-S1",
        "litz1 whole, opened from a temporary copy: its Symmetric Group of 6 strands (size 0.3) in a Padding Box Air"
        " Region (3 mm, size 0.6), Swept Body (path 0.4, section 0.2) on the strand cell with a copper Skin Layer"
        " 100 kHz 2 δ deep on its section face, Prism layers ticked: quad rows, hexahedra and prisms; litz1 has no"
        " Excitations; cut through the helix axis and across the 6 strands at z = 6",
        sws1,
        "meshes",
        {**helix_cut(12, 6.0, None), "across": {"clip": "z", "at": 6.0, "zoom": (-2.0, -2.0, 2.0, 2.0)}},
    ),
    (
        "SW-S2",
        "3D copper winding sector: 2 x 4 rectangle r 19..21 (rc 20) revolved 45 deg, the cell of 8 rotations (size 1)"
        " in a Padding Box Air Region (6 mm, size 4): Swept Body with a Transfinite Body, a Recombine and a Skin Layer"
        " 10 kHz (δ 0.66) on its section face: a graded grid of quads, hexahedra; cut at z = 0.3 and through the seams"
        " at 0 and 180 deg (y = 0)",
        sws2,
        "meshes",
        {
            "clip": "z",
            "at": 0.3,
            "zoom": (-24, -24, 24, 24),
            "across": {"clip": "y", "at": 0.0, "zoom": (17, -4, 23, 4)},
        },
    ),
    (
        "SW-S3",
        "SW-S2 with a free copper bar in the same Swept Body: refused for the bar only (the cell is still swept)",
        sws3,
        FREE_SWEPT,
        {},
    ),
]
AFTER.update({"SW-S1": sws1_after, "SW-S2": sws2_after})


# --- Swept Body catalogue (swept section mesh, Stage 1) ---------------------------------------------------------------
# Bodies of tests/freecad_addon/sweep_catalogue.py (a profile in the XY plane about the origin, extruded, revolved or
# piped), each alone in a Padding Box Air Region with a Swept Body. SW-15 to SW-23 did not mesh before this stage (a
# spline-shaped profile was refused, an open pipe bend never finished) or took minutes (the racetrack, the rectangular
# helix). SW-24a to SW-24f are paths the recogniser does not follow yet, SW-25a to SW-25d are not sweeps of one
# section. A section with no items is free triangles, so prisms; SW-19 puts a grid and a Skin Layer on its section face.
# The after-checks print the counts, the air's worst elements and the free faces inside.

HEXAHEDRA = {"Hexahedron 8"}
PRISMS = {"Prism 6"}
SWEPT_CELLS = {"Hexahedron 8", "Prism 6"}


def swept_shape(kind, profile, scale=1.0):
    """The body of the test catalogue: the profile (scaled) made into a body of kind."""
    return sweep_catalogue.KINDS[kind](sweep_catalogue.PROFILES[profile](scale))


def swept_only(study, body):
    cases.swept(study, [(body, "")])


def catalogue_study(name, kind, profile, scale=1.0, size=1.0, items=swept_only):
    """The catalogue body of Study size `size` in a Padding Box Air Region (8 sizes wide, air size 4 sizes)."""
    shape = swept_shape(kind, profile, scale)
    return bar_study(name, items, size=size, pad=8 * size, shape=shape, air_size=4 * size, label="Body")


def catalogue_refusal(name, kind, profile, scale=1.0):
    shapes = [("Body", swept_shape(kind, profile, scale))]
    return refusal(name, shapes, lambda s, bodies, air: cases.swept(s, [(bodies[0], "")]))


def catalogue_after(kinds):
    def after(folder):
        """(passed, text): the body holds only the element types kinds, no free faces inside."""
        text, types, _, free = ring_text(folder, "Body")
        return bool(types) and set(types) <= kinds and not free, text

    return after


def helix_path_half(study, body):
    cases.swept(study, [(body, "")], path_size=0.5)


BEND_CUT = {"clip": "y", "at": 0.0, "zoom": (-8, -4, 34, 38)}
TURN_CUT = {
    "clip": "z",
    "at": 0.0,
    "zoom": (-17, -17, 17, 17),
    "across": {"clip": "x", "at": 0.0, "zoom": (4, -5, 16, 5)},
}
BEND = "line 20 + arc r 10, 90 deg + line 20"
CASES += [
    (
        "SW-15",
        "A spline-shaped profile (lobed, 7.5 x 5) extruded 20 (size 0.75): Swept Body, no section items: free"
        " triangles, prisms; was refused (volume), cut at y = 0",
        lambda: catalogue_study("SW-15", "extrude", "spline", size=0.75),
        "meshes",
        {
            "clip": "y",
            "at": 0.0,
            "zoom": (-9, -3, 9, 23),
            "across": {"clip": "z", "at": 10.0, "zoom": (-6, -4.5, 6, 4.5)},
        },
    ),
    (
        "SW-16",
        "The spline-shaped profile revolved 270 deg at radius 10 (size 0.75): Swept Body, no section items: free"
        " triangles, prisms; was refused (volume), cut at z = 0",
        lambda: catalogue_study("SW-16", "revolve270", "spline", size=0.75),
        "meshes",
        TURN_CUT,
    ),
    (
        "SW-17",
        "The spline-shaped profile as a closed ring of radius 10 (size 0.75): Swept Body, no section items: free"
        " triangles, prisms; was refused (volume), cut at z = 0. Without the Swept Body gmsh does not mesh the ring's"
        " periodic surface: no picture of today",
        lambda: catalogue_study("SW-17", "ring", "spline", size=0.75),
        "today's copy did not: ERROR: Impossible to mesh periodic surface",
        TURN_CUT,
    ),
    (
        "SW-18",
        f"An open Part Sweep of a 6 x 3 rectangle along {BEND} (size 0.75): Swept Body, no section items: free"
        " triangles, prisms; never finished before, cut at y = 0",
        lambda: catalogue_study("SW-18", "bend", "rect", size=0.75),
        "meshes",
        {**BEND_CUT, "across": {"clip": "z", "at": 10.0, "zoom": (-5, -4, 5, 4)}},
    ),
    (
        "SW-19",
        "SW-18's bend with a Transfinite Body, a Recombine and a copper Skin Layer at 100 kHz (δ 0.21) on its section"
        " face: a graded grid of quads, hexahedra with the skin's layers round the bend; cut at y = 0",
        lambda: catalogue_study("SW-19", "bend", "rect", size=0.75, items=swept_items(100000, grid=True)),
        "meshes",
        {**BEND_CUT, "across": {"clip": "z", "at": 10.0, "zoom": (-5, -4, 5, 4)}},
    ),
    (
        "SW-20",
        f"An open Part Sweep of a round wire r 1.5 along {BEND} (size 0.5): Swept Body, no section items: free"
        " triangles, prisms; never finished before, cut at y = 0",
        lambda: catalogue_study("SW-20", "bend", "disc", size=0.5),
        "meshes",
        {**BEND_CUT, "across": {"clip": "z", "at": 10.0, "zoom": (-3, -2.4, 3, 2.4)}},
    ),
    (
        "SW-21",
        f"An open Part Sweep of the spline-shaped profile along {BEND} (size 0.75): Swept Body, no section items: free"
        " triangles, prisms; was refused (volume), cut at y = 0",
        lambda: catalogue_study("SW-21", "bend", "spline", size=0.75),
        "meshes",
        {**BEND_CUT, "across": {"clip": "z", "at": 10.0, "zoom": (-6, -4.5, 6, 4.5)}},
    ),
    (
        "SW-22",
        "A closed racetrack: a 1.5 x 3 rectangle along two lines 20 and two half circles r 8 (size 0.4): Swept Body,"
        " no section items (a ring has no section face): free triangles, prisms; took 11 minutes before, cut at y = 0",
        lambda: catalogue_study("SW-22", "racetrack", "rect", scale=0.5, size=0.4),
        "meshes",
        {
            "clip": "y",
            "at": 0.0,
            "zoom": (-6, -12, 22, 32),
            "across": {"clip": "z", "at": 10.0, "zoom": (-2.5, -2, 2.5, 2)},
        },
    ),
    (
        "SW-23",
        "A Part Sweep of a 1.5 x 0.75 rectangle along a helix r 10, pitch 6, 2 turns, Frenet (size 0.25, path 0.5):"
        " Swept Body, no section items: free triangles, prisms; never finished before, cut at z = 6",
        lambda: catalogue_study("SW-23", "helix", "rect", scale=0.25, size=0.25, items=helix_path_half),
        "meshes",
        {
            "clip": "z",
            "at": 6.0,
            "zoom": (4, -6, 14, 6),
            "across": {"clip": "x", "at": 0.0, "zoom": (8, -1, 12, 9)},
        },
    ),
    (
        "SW-24a",
        "A rectangle piped along a planar S-shaped spline: not followed yet (Stage 4), refused",
        lambda: catalogue_refusal("SW-24a", "spline2d", "rect"),
        sweeps.SIDE_FACE,
        {},
    ),
    (
        "SW-24b",
        "A rectangle piped along a 3D spline: not followed yet (Stage 4), refused",
        lambda: catalogue_refusal("SW-24b", "spline3d", "rect"),
        sweeps.NO_END,
        {},
    ),
    (
        "SW-24c",
        "A rectangle piped along a flat spiral (a pancake coil): not followed yet (Stage 4), refused",
        lambda: catalogue_refusal("SW-24c", "spiral", "rect", 0.25),
        sweeps.NO_END,
        {},
    ),
    (
        "SW-24d",
        "A rectangle piped along a conical helix: not followed yet (Stage 4), refused",
        lambda: catalogue_refusal("SW-24d", "conical_helix", "rect", 0.25),
        sweeps.NO_END,
        {},
    ),
    (
        "SW-24e",
        "A rectangle piped along a helix without Frenet mode (it twists): not followed yet (Stage 4), refused",
        lambda: catalogue_refusal("SW-24e", "helix_nofrenet", "rect", 0.25),
        sweeps.TWISTS,
        {},
    ),
    (
        "SW-24f",
        "A 6 x 3 rectangle piped along an elliptical arc: taken as an extrusion through its 3 mm thickness, not along"
        " the arc (the path is not followed yet, Stage 4); no section items: free triangles, prisms; cut at z = 0",
        lambda: catalogue_study("SW-24f", "ellipse_arc", "rect", size=0.75),
        "meshes",
        {
            "clip": "z",
            "at": 0.0,
            "zoom": (-6, -14, 20, 6),
            "across": {"clip": "x", "at": 7.5, "zoom": (-12, -4, -2, 4)},
        },
    ),
    (
        "SW-25a",
        "A tapered bar (the section shrinks to 60 %): not a sweep of one section, refused",
        lambda: catalogue_refusal("SW-25a", "taper", "rect"),
        sweeps.NO_END,
        {},
    ),
    (
        "SW-25b",
        "A loft from a rectangle to a circle: not a sweep of one section, refused",
        lambda: catalogue_refusal("SW-25b", "loft", "rect"),
        sweeps.NO_END,
        {},
    ),
    (
        "SW-25c",
        "A rectangle piped round a sharp 90 deg corner (right-corner transition): refused",
        lambda: catalogue_refusal("SW-25c", "corner_right", "rect"),
        sweeps.SIDE_FACE,
        {},
    ),
    (
        "SW-25d",
        "A faceted bar (one flat face per triangle, as an STL gives): refused",
        lambda: catalogue_refusal("SW-25d", "facets", "rect"),
        sweeps.SIDE_FACE,
        {},
    ),
]
AFTER["SW-19"] = catalogue_after(HEXAHEDRA)
AFTER.update(
    {name: catalogue_after(PRISMS) for name in ("SW-15", "SW-16", "SW-18", "SW-20", "SW-21", "SW-22", "SW-23")}
)
AFTER["SW-24f"] = catalogue_after(PRISMS)


# --- 3D prism layers, Stage 5 ---------------------------------------------------------------------------------------
# A copper Skin Layer at 10 kHz (δ 0.66, 2 per δ, 3 δ deep) with Prism layers ticked: prisms grown inward from the
# body's surface round a tetrahedral core. Today is the same Study with Prism layers off (the graded Skin Layer). The
# after-checks print the counts, the air's worst elements and the free faces inside.

SWEEP_WARNING = "is a sweep; a Swept Body on it gives fewer and better elements than prism layers."
SHARP_3D = "has sharp edges on its surface; prism layers need a smooth surface, so it gets graded tetrahedra."
SHARP_NOTE_3D = "has a sharp edge on its surface; graded tetrahedra instead of prism layers"


def pl_items(study, body):
    skin(study, body, f=10000, sigma=COPPER, quads=True)


def pl01():
    """SW-02's wire with prism layers, its Padding Box 0 along z: the wire's ends lie on the Air Region's faces."""

    def items(study, body):
        (air,) = [o for o in study.Document.Objects if hasattr(o, "PadZPlus")]
        air.PadZPlus = air.PadZMinus = 0
        pl_items(study, body)

    return bar_study("PL-01", items, size=2, pad=20, shape=Part.makeCylinder(3, 100), air_size=8, label="Wire")


def pl02():
    """A rounded busbar. The plan's 12 x 6 with r 2 (and r 2.5) folds at size 2 (note N3): the 1.98 mm layer is 99 %
    (79 %) of the fillet radius. 12 x 8 with r 3 keeps the wire's ratio of layer to radius (2/3)."""
    bar = block(-6, -4, 0, 6, 4, 60)
    return bar_study("PL-02", pl_items, size=2, pad=20, shape=bar.makeFillet(3, bar.Edges), air_size=8)


def pl03():
    return bar_study("PL-03", pl_items, size=2, pad=20, shape=Part.makeSphere(5), air_size=8, label="Ball")


def pl04():
    return bar_study("PL-04", pl_items, size=2, pad=20, shape=Part.makeCylinder(6, 3), air_size=8, label="Disc")


def pls1(name="PL-S1"):
    """A copper round ring R 20, r 3: its quarter (0..90 deg) the cell of 4 rotations by 90 deg, size 1, in a Padding
    Box Air Region (6 mm, Mesh Size 4), with prism layers on the cell."""
    section = Part.Face(Part.Wire(Part.makeCircle(3, V(20, 0, 0), V(0, 1, 0))))
    doc = App.newDocument(name.replace("-", "_"))
    study, (ring,) = cases.new_study(doc, "3D", [("Ring", section.revolve(V(0, 0, 0), V(0, 0, 1), 90))])
    study.MeshSizesGroup.DefaultMeshSize = 1.0
    lib = symcases.libraries(study)
    symcases.group(study, "Quarters", [ring], [symcases.rotate_rule(90, 4)], lib={ring.Name: lib["Copper"]})
    air = pad_air(study, [ring], 6)
    objects.assign(study, [air], lib["Air"], 0, name="Air")
    objects.make_mesh_size(study, 4.0, [(air, "")])
    pl_items(study, ring)
    doc.recompute()
    return study


def pl_report(folder, name):
    """(text, new types, new msh, free faces inside) of the part name."""
    text, types, msh = sw_report(folder, name)
    free = free_faces_inside(msh)
    return text + f"; free faces inside: {len(free)}", types, msh, free


def layered(types):
    return types.get("Prism 6", 0) > 0 and types.get("Tetrahedron 4", 0) > 0


def pl01_after(folder):
    """(passed, text): prisms and tetrahedra in the wire, no free faces inside, Validate's sweep warning; SW-02's swept
    count (from the catalogue's last build of it, beside this row) for comparison."""
    text, types, _, free = pl_report(folder, "Wire")
    warnings = [x for x in new_warnings(folder, "PL-01") if SWEEP_WARNING in x]
    sw02 = os.path.join(os.path.dirname(folder), "SW-02", "new", "pre_geom.msh")
    swept = f"{sum(types3(sw02, 'Wire').values())} elements" if os.path.exists(sw02) else "not built, see that row"
    text += f"; SW-02 (the same wire swept): {swept}"
    ok = layered(types) and not free and bool(warnings)
    return ok, "Validate: " + (" | ".join(warnings) or "no warning") + "; " + text


def pl02_after(folder):
    """(passed, text): prisms in the busbar, no free faces inside."""
    text, types, _, free = pl_report(folder, "Busbar")
    return types.get("Prism 6", 0) > 0 and not free, text


def pl03_after(folder):
    """(passed, text): prisms = layers x the sphere's surface triangles (2 V - 4 of its V surface nodes), no free faces
    inside."""
    import numpy as np

    sys.path.insert(0, os.path.dirname(jobwriter.__file__))
    import meshlayers  # a mesher module, imported by plain name: its layer count

    text, types, msh, free = pl_report(folder, "Ball")
    xyz = mesh_nodes(msh)
    triangles = 2 * int((abs(np.linalg.norm(xyz, axis=1) - 5.0) < 1e-6).sum()) - 4
    n = len(meshlayers.heights(objects.skin_depth(10000, COPPER, 1.0), 2.0, 3.0))
    ok = types.get("Prism 6", 0) == n * triangles and not free
    return ok, text + f"; {triangles} surface triangles x {n} layers = {n * triangles} prisms"


def mesher_notes_3d(folder):
    """The NOTE lines mesher.py prints for the job of the 3D Study saved in folder/new (the mesher is run again)."""
    import subprocess

    _, where = job_of(os.path.join(folder, "new"))
    script = os.path.join(os.path.dirname(jobwriter.__file__), "mesher.py")
    r = subprocess.run([sys.executable, script, os.path.join(where, "job.json")], capture_output=True, text=True)
    return [x[len("NOTE: ") :] for x in r.stderr.splitlines() if x.startswith("NOTE: ")]


def pl04_after(folder):
    """(passed, text): Validate's sharp-edge warning, the mesher's note, tetrahedra only, no free faces inside."""
    text, types, _, free = pl_report(folder, "Disc")
    warnings = [x for x in new_warnings(folder, "PL-04") if SHARP_3D in x]
    notes = [x for x in mesher_notes_3d(folder) if SHARP_NOTE_3D in x]
    ok = bool(warnings) and bool(notes) and set(types) == {"Tetrahedron 4"} and not free
    return ok, f"Validate: {' | '.join(warnings) or 'no warning'}; mesher: {' | '.join(notes) or 'no note'}; " + text


def pls1_after(folder):
    """(passed, text): prisms and tetrahedra, no free faces inside, the same prisms in each of the 4 quarters."""
    text, types, msh, free = pl_report(folder, "Ring")
    quarter = [int(math.degrees(math.atan2(c[1], c[0])) % 360 // 90) for nodes, c in part_cells(msh, "Ring")]
    kinds = [len(nodes) for nodes, _ in part_cells(msh, "Ring")]
    prisms = [sum(1 for q, k in zip(quarter, kinds) if q == j and k == 6) for j in range(4)]
    ok = layered(types) and not free and len(set(prisms)) == 1 and prisms[0] > 0
    return ok, text + f"; prisms per quarter: {prisms}"


PL_CUT = {
    "clip": "y",
    "at": 0.0,
    "zoom": (-12, -6, 12, 66),
    "across": {"clip": "z", "at": 30.0, "zoom": (-9, -5, 9, 5)},
}
CASES += [
    (
        "PL-01",
        "3D copper round wire r 3 x 100 (size 2) as SW-02, its Padding Box 0 along z (the ends are cuts): Skin Layer"
        " 10 kHz (δ 0.66) with prism layers, no Swept Body; cut at y = 0",
        pl01,
        "meshes",
        {
            "clip": "y",
            "at": 0.0,
            "zoom": (-8, -4, 8, 104),
            "across": {"clip": "z", "at": 50.0, "zoom": (-10, -8, 10, 8)},
        },
    ),
    (
        "PL-02",
        "3D copper busbar 12 x 8 x 60, all edges filleted r 3 (size 2), Padding Box 20: Skin Layer 10 kHz (δ 0.66, the"
        " layer 3 δ = 2/3 of r) with prism layers; cut at y = 0",
        pl02,
        "meshes",
        PL_CUT,
    ),
    (
        "PL-03",
        "3D copper sphere r 5 (size 2), Padding Box 20: Skin Layer 10 kHz with prism layers; cut through the centre",
        pl03,
        "meshes",
        {"clip": "y", "at": 0.0, "zoom": (-8, -8, 8, 8)},
    ),
    (
        "PL-04",
        "3D copper disc r 6 x 3 (size 2), Padding Box 20: Skin Layer 10 kHz with prism layers; its sharp rims give"
        " graded tetrahedra (Validate warning, mesher note)",
        pl04,
        "meshes",
        {"clip": "y", "at": 0.0, "zoom": (-9, -3, 9, 6)},
    ),
    (
        "PL-S1",
        "3D copper round ring R 20, r 3: a quarter the cell of a Symmetric Group of 4 (size 1) in a Padding Box Air"
        " Region (6 mm, size 4): Skin Layer 10 kHz with prism layers; cut at z = 0 and across at y = 0",
        pls1,
        "meshes",
        {
            "clip": "z",
            "at": 0.0,
            "zoom": (-25, -25, 25, 25),
            "across": {"clip": "y", "at": 0.0, "zoom": (16, -4, 24, 4)},
        },
    ),
]
AFTER.update({"PL-01": pl01_after, "PL-02": pl02_after, "PL-03": pl03_after, "PL-04": pl04_after, "PL-S1": pls1_after})


# --- Section items (swept section mesh, Stage 2) -----------------------------------------------------------------------
# A Swept Body whose section face carries mesh items: Skin Layer, Transfinite Body, Transfinite Edges, Recombine, Mesh
# Size, Refine Near. Today's copy (build_catalogue) deletes those items and keeps the Swept Body, so the left picture is
# the section with no items (free triangles at the Section size, prisms), the right one the section the items ask for.
# A closed ring (SS-13, SS-14) has no section face yet; its whole-body Skin Layer is its section's item.


def section_study(then, path_size=0.0):
    """items(study, body) of bar_study: a Swept Body, then then(study, body, start) with the name of its section face."""

    def items(study, body):
        cases.swept(study, [(body, "")], path_size=path_size)
        study.Document.recompute()
        (section,) = validation.swept_sections(study)[body.Name]
        then(study, body, section.start)

    return items


def section_skin(study, body, face, f, sigma=COPPER):
    """A Skin Layer at f Hz, sigma S/m (copper unless given) on the section face of body."""
    item = objects.make_skin_layer(study, [(body, face)])
    item.Frequency, item.Conductivity, item.RelativePermeability = f, sigma, 1.0
    item.SkinDepth = objects.skin_depth(f, sigma, 1.0)
    study.Document.recompute()
    return item


def whole_pick(item, body, face):
    """item (a Transfinite Body or Recombine of the whole body) picking only face of body."""
    item.References = [(body, face)]
    item.Document.recompute()
    return item


def section_subs(body, face, kind):
    """The names of the Edges or Vertexes of face of body, in the face's order."""
    shape = geometry.global_shape(body)
    pool = shape.Edges if kind == "Edge" else shape.Vertexes
    parts = shape.getElement(face).Edges if kind == "Edge" else shape.getElement(face).Vertexes
    return [f"{kind}{next(k for k, p in enumerate(pool, 1) if p.isSame(part))}" for part in parts]


def ss_bar(name, then):
    return bar_study(name, section_study(then, 4.0), size=2, pad=30, air_size=8, label="Body")


def ss_wire(name, then):
    shape = Part.makeCylinder(3, 100)
    return bar_study(name, section_study(then, 5.0), size=2, pad=20, shape=shape, air_size=8, label="Body")


def ss01():
    return ss_bar("SS-01", lambda study, body, start: section_skin(study, body, start, 1000))


def ss07():
    return ss_bar("SS-07", lambda study, body, start: objects.make_mesh_size(study, 1.0, [(body, start)]))


def ss12():
    return ss_bar("SS-12", lambda study, body, start: None)


def ss_ring(name, quads):
    """SW-07's torus R 20, r 3 of copper (size 2) in a Padding Box Air Region (8 mm, size 6): a Swept Body (a closed
    ring: no section face) and a Skin Layer 10 kHz (δ 0.66) on the whole body, Prism layers ticked when quads."""

    def items(study, body):
        skin(study, body, f=10000, sigma=COPPER, quads=quads)
        cases.swept(study, [(body, "")])

    return bar_study(name, items, size=2, pad=8, shape=Part.makeTorus(20, 3), air_size=6, label="Body")


def ss08():
    def then(study, body, start):
        whole_pick(objects.make_transfinite_body(study, [body]), body, start)
        whole_pick(objects.make_recombine(study, [body]), body, start)
        section_skin(study, body, start, 1000)

    return ss_bar("SS-08", then)


def ss11():
    def then(study, body, start):
        whole_pick(objects.make_transfinite_body(study, [body]), body, start)

    return ss_bar("SS-11", then)


def ss09():
    return ss_wire("SS-09", lambda study, body, start: section_skin(study, body, start, 10000))


def ss10():
    def then(study, body, start):
        section_skin(study, body, start, 10000).QuadLayers = True

    return ss_wire("SS-10", then)


def ss15():
    """A round wire r 10 x 20 turned 90 degrees about x (along -y, its section in the plane y = 0), as PartDesign leaves
    a body by its placement: a Skin Layer 1 kHz on its section face with Prism layers."""

    def then(study, body, start):
        section_skin(study, body, start, 1000).QuadLayers = True

    shape = Part.makeCylinder(10, 20)
    shape.Placement = App.Placement(App.Vector(), App.Rotation(App.Vector(1, 0, 0), 90))
    return bar_study("SS-15", section_study(then, 5.0), size=4, pad=10, shape=shape, air_size=8, label="Body")


def ss15_after(folder):
    """(passed, text): hexahedra and prisms, no free faces inside, and whole quad rows: per path step (4) the hexahedra
    are 4 rows (δ/2 growing by 1.2 to 3 δ) of the same columns all round, about 2 pi 10 / (δ/2) = 60 of them. With rows
    broken up in sectors (gmsh's 2D BoundaryLayer on a section off the XY plane) they were not."""
    text, types, _, free = ring_text(folder, "Body")
    hexahedra = types.get("Hexahedron 8", 0)
    columns = hexahedra / (4 * 4)
    ok = set(types) == SWEPT_CELLS and not free and columns == int(columns) and 55 <= columns <= 66
    return ok, text + f"; columns of quad rows: {columns:g}"


def ss10_after(folder):
    """(passed, text): hexahedra (the quad rows) and prisms, no free faces inside."""
    text, types, _, free = ring_text(folder, "Body")
    return set(types) == SWEPT_CELLS and not free, text


def ss02():
    def then(study, body, start):
        whole_pick(objects.make_transfinite_body(study, [body]), body, start)
        whole_pick(objects.make_recombine(study, [body]), body, start)
        shape = geometry.global_shape(body)
        long_edge = next(n for n in section_subs(body, start, "Edge") if abs(shape.getElement(n).Length - 10) < 1e-6)
        objects.make_transfinite_edges(study, 9, [(body, long_edge)])

    return ss_bar("SS-02", then)


def ss03():
    def then(study, body, start):
        whole_pick(objects.make_transfinite_body(study, [body]), body, start)
        whole_pick(objects.make_recombine(study, [body]), body, start)
        section_skin(study, body, start, 100000)

    return catalogue_study("SS-03", "bend", "rect", size=0.75, items=section_study(then))


def ss04():
    return ss_wire("SS-04", lambda study, body, start: whole_pick(objects.make_recombine(study, [body]), body, start))


def ss05():
    def then(study, body, start):
        objects.make_mesh_size(study, 0.3, [(body, section_subs(body, start, "Edge")[0])])

    return ss_wire("SS-05", then)


def ss06():
    def then(study, body, start):
        objects.make_mesh_size(study, 0.3, [(body, section_subs(body, start, "Edge")[0])])
        corner = section_subs(body, start, "Vertex")[2]  # a corner away from that edge
        objects.make_refine_near(study, [(body, corner)], fine=0.2, coarse=0.75, growth=2.0)

    return catalogue_study("SS-06", "bend", "rect", size=0.75, items=section_study(then))


SS_BAR_CUT = {**SW_CUT, "across": {"clip": "z", "at": 50.0, "zoom": (-8, -5, 8, 5)}}
SS_WIRE_CUT = {
    "clip": "y",
    "at": 0.0,
    "zoom": (-8, -4, 8, 104),
    "across": {"clip": "z", "at": 50.0, "zoom": (-6, -6, 6, 6)},
}
SS_BEND_CUT = {**BEND_CUT, "across": {"clip": "z", "at": 10.0, "zoom": (-5, -4, 5, 4)}}
SS_RING_CUT = {
    "clip": "z",
    "at": 0.0,
    "zoom": (-34, -34, 34, 34),
    "across": {"clip": "y", "at": 0.0, "zoom": (14, -5, 26, 5)},
}
CASES += [
    (
        "SS-01",
        "3D copper busbar 10 x 4 x 100 (size 2, path 4) in a Padding Box Air Region: Swept Body and a Skin Layer 1 kHz"
        " (δ 2.09) picking its section face: the section is meshed as a 2D face with that Skin Layer is (graded"
        " triangles, its corners are sharp), so prisms; the steps along z stay equal; cut at y = 0 and across at"
        " z = 50",
        ss01,
        "meshes",
        SS_BAR_CUT,
    ),
    (
        "SS-02",
        "SS-01's busbar: Transfinite Body and Recombine on the section face and Transfinite Edges 9 elements on one"
        " long edge of it: a grid of 9 across, hexahedra; cut at y = 0 and across at z = 50",
        ss02,
        "meshes",
        SS_BAR_CUT,
    ),
    (
        "SS-03",
        f"An open Part Sweep of a 6 x 3 rectangle along {BEND} (size 0.75): Transfinite Body, Recombine and a copper"
        " Skin Layer at 100 kHz (δ 0.21) on the section face: a structured, skinned section round the bend,"
        " hexahedra; cut at y = 0",
        ss03,
        "meshes",
        SS_BEND_CUT,
    ),
    (
        "SS-04",
        "3D round wire r 3 x 100 (size 2, path 5): Recombine on the section face: hexahedra, not prisms; cut at y = 0",
        ss04,
        "meshes",
        SS_WIRE_CUT,
    ),
    (
        "SS-05",
        "SS-04's wire: Mesh Size 0.3 on the circle of the section face: free triangles, a fine rim graded in, prisms;"
        " cut at y = 0",
        ss05,
        "meshes",
        SS_WIRE_CUT,
    ),
    (
        "SS-06",
        f"SW-18's bend ({BEND}, size 0.75): Mesh Size 0.3 on one edge of the section face and Refine Near (fine 0.2)"
        " on a corner of it: free triangles, fine near both, prisms; cut at y = 0",
        ss06,
        "meshes",
        SS_BEND_CUT,
    ),
    (
        "SS-07",
        "SS-01's busbar: a Mesh Size 1 on the section face and nothing else: free triangles of 1 in the section, as on"
        " a 2D face, so prisms; cut at y = 0 and across at z = 50",
        ss07,
        "meshes",
        SS_BAR_CUT,
    ),
    (
        "SS-08",
        "SS-01's busbar: Transfinite Body, Recombine and the Skin Layer 1 kHz on the section face: the graded grid,"
        " hexahedra; cut at y = 0 and across at z = 50",
        ss08,
        "meshes",
        SS_BAR_CUT,
    ),
    (
        "SS-09",
        "SS-04's wire: a Skin Layer 10 kHz (δ 0.66) on the section face, Prism layers not ticked: graded triangles in"
        " the section, as a 2D Skin Layer without Quad layers, so prisms; cut at y = 0 and across at z = 50",
        ss09,
        "meshes",
        SS_WIRE_CUT,
    ),
    (
        "SS-10",
        "SS-09 with Prism layers ticked: quad rows along the circle and triangles inside, so hexahedra and prisms;"
        " cut at y = 0 and across at z = 50",
        ss10,
        "meshes",
        SS_WIRE_CUT,
    ),
    (
        "SS-11",
        "SS-01's busbar: a Transfinite Body on the section face and nothing else: a grid of triangles, as a structured"
        " 2D face without Recombine, so prisms; cut at y = 0 and across at z = 50",
        ss11,
        "meshes",
        SS_BAR_CUT,
    ),
    (
        "SS-12",
        "SS-01's busbar: a Swept Body with no items on its section face: free triangles at the Section size, as a"
        " 2D face with no items, so prisms (no automatic grid; today's copy is the same); cut at y = 0 and across at"
        " z = 50",
        ss12,
        "meshes",
        SS_BAR_CUT,
    ),
    (
        "SS-13",
        "3D copper torus R 20, r 3 (size 2): a closed ring of round wire, so no section face; Swept Body and a Skin"
        " Layer 10 kHz (δ 0.66) on the whole body, Prism layers not ticked: graded triangles in the section, prisms;"
        " cut at z = 0 and across at y = 0",
        lambda: ss_ring("SS-13", False),
        "meshes",
        SS_RING_CUT,
    ),
    (
        "SS-14",
        "SS-13 with Prism layers ticked: quad rows along the circle and triangles inside, so hexahedra and prisms;"
        " cut at z = 0 and across at y = 0",
        lambda: ss_ring("SS-14", True),
        "meshes",
        SS_RING_CUT,
    ),
    (
        "SS-15",
        "3D copper round wire r 10 x 20 (size 4, Padding Box 10) turned 90 degrees about x, so along -y as a"
        " PartDesign body placed by a rotation: Skin Layer 1 kHz (δ 2.1) on the section face with Prism layers: 4 whole"
        " quad rows all round, so hexahedra and prisms; cut at z = 0 and across at y = -10",
        ss15,
        "meshes",
        {
            "clip": "z",
            "at": 0.0,
            "zoom": (-14, -24, 14, 4),
            "across": {"clip": "y", "at": -10.0, "zoom": (-12, -12, 12, 12)},
        },
    ),
]
AFTER.update(
    {
        "SS-01": catalogue_after({"Prism 6"}),
        "SS-07": catalogue_after({"Prism 6"}),
        "SS-08": catalogue_after(HEXAHEDRA),
        "SS-09": catalogue_after({"Prism 6"}),
        "SS-10": ss10_after,
        "SS-11": catalogue_after({"Prism 6"}),
        "SS-02": catalogue_after(HEXAHEDRA),
        "SS-03": catalogue_after(HEXAHEDRA),
        "SS-04": catalogue_after(HEXAHEDRA),
        "SS-05": catalogue_after(PRISMS),
        "SS-06": catalogue_after(PRISMS),
        "SS-12": catalogue_after(PRISMS),
        "SS-13": catalogue_after(PRISMS),
        "SS-14": ss10_after,
        "SS-15": ss15_after,
    }
)


# --- Skin Layer: size along the surface ------------------------------------------------------------------------------
# A Skin Layer with Quad layers (2D) or Prism layers (3D) ticked and a Size along surface (SurfaceSize): the layers keep
# their heights and get long, flat elements along the surface. Today's copy (build_catalogue) is the same Study with
# every SurfaceSize 0. The after-checks print the conductor's elements, new and today, its lowest minSICN in new, the
# Validate warnings about the size and the mesher's Skin Layer notes (the mesher is run again on the new job); they fail
# on an inverted element, and on a "meshed again" note unless the row expects one.

AGAIN = "meshed again without it"
FACETED = "the surface will look faceted"
LARGER = "that size is used"


def along(item, size):
    """item (a Skin Layer) with Quad / Prism layers ticked and its size along the surface size mm."""
    item.QuadLayers = True
    item.SurfaceSize = size
    item.Document.recompute()
    return item


def first_height(item):
    return item.SkinDepth.Value / item.ElementsPerDepth


def sa_wire(name, size_along, r=20.0, depth=1.0):
    """A 2D round wire of radius r at size 4 in a Padding Box Air Region (50 %), Skin Layer δ depth, 2/δ, 3δ."""
    study = sl_wire(name, r, SIZE, depth=depth)
    along(objects.skin_layers(study)[0], size_along)
    return study


def sa02():
    """The half of the wire R 20 above y = 0, its straight edge on the Air Region's side (Padding 0 below)."""
    edges = [Part.makeCircle(20, V(0, 0, 0), V(0, 0, 1), 0, 180), Part.makeLine((-20, 0, 0), (20, 0, 0))]
    doc, study, (wire,) = study_of("SA-02", "2D", [("Wire", Part.Face(Part.Wire(edges)))])
    air = cases.fit_air(study, [wire], 50)
    air.PadYMinusPercent = 0
    done(study, [wire], air)
    along(skin(study, wire, depth=1), 2)
    return study


def sa03():
    """Two wires R 10 at x -10.25 and 10.25 (0.5 mm apart), one Skin Layer on both."""
    shapes = [("WireA", disc(10, -10.25)), ("WireB", disc(10, 10.25))]
    doc, study, bodies = study_of("SA-03", "2D", shapes)
    done(study, bodies, cases.fit_air(study, bodies, 50))
    item = objects.make_skin_layer(study, [(b, "") for b in bodies], 1.0)
    along(item, 2)
    return study


def sa04():
    """A 2D bar 40 x 10 at size 4, δ 1 with Quad layers, along 2: the quad-layer ring at its corners, long along."""
    doc, study, (bar,) = study_of("SA-04", "2D", [("Bar", cases.face(cases.rect(-20, -5, 20, 5)))])
    done(study, [bar], cases.fit_air(study, [bar], 50))
    along(skin(study, bar, depth=1), 2)
    return study


def sa_sphere(name, size_along):
    """A 3D sphere R 10 at size 4 in a Padding Box Air Region (10 mm, size 8), Skin Layer δ 1, 2/δ, 3δ."""

    def items(study, body):
        along(skin(study, body, depth=1), size_along)

    return bar_study(name, items, size=4, pad=10, shape=Part.makeSphere(10), air_size=8, label="Sphere")


def sa08():
    """A 3D torus R 20, r 3 at size 2 in a Padding Box Air Region (8 mm, size 6), Skin Layer δ 0.5 (first 0.25)."""

    def items(study, body):
        along(skin(study, body, depth=0.5), 2)

    return bar_study("SA-08", items, size=2, pad=8, shape=Part.makeTorus(20, 3), air_size=6, label="Ring")


def sa09():
    """A 3D wire r 5 x 40 (z 0..40) at size 4, its ends on the Air Region's faces (Padding 0 along z), Skin Layer δ 1."""

    def items(study, body):
        (air,) = [o for o in study.Document.Objects if hasattr(o, "PadZPlus")]
        air.PadZPlus = air.PadZMinus = 0
        along(skin(study, body, depth=1), 2)

    return bar_study("SA-09", items, size=4, pad=10, shape=Part.makeCylinder(5, 40), air_size=8, label="Wire")


def sa10():
    """SS-10's swept wire r 3 x 100 (size 2, path 5): the section's Skin Layer 10 kHz with Prism layers, along 2 x its
    first layer height."""

    def then(study, body, start):
        item = section_skin(study, body, start, 10000)
        along(item, 2 * first_height(item))

    return ss_wire("SA-10", then)


def sas1():
    """SL-06 (the 2D motor with a copper round bar r 3 in its rotor iron cell, Skin Layer δ 0.5 on the bar cell) with
    Quad layers, along 4 x the first layer height (1 mm)."""
    study = sl06("SA-S1")
    item = objects.skin_layers(study)[0]
    along(item, 4 * first_height(item))
    return study


def sas2():
    """PL-S1's Study (the ring R 20, r 3 in quarters, size 1, Skin Layer 10 kHz with Prism layers), along 4 x the first
    layer height (1.32 mm, above the ring's size 1, which is used)."""
    study = pls1("SA-S2")
    item = objects.skin_layers(study)[0]
    along(item, 4 * first_height(item))
    return study


def sas3():
    """The 2D motor of RN-S1 in a Sector Air Region r 60..90 with a free copper wire r 5 at x 75 in the air: Skin Layer
    δ 0.5 with Quad layers, along 2. A free object of a Study with Symmetric Groups gets no layers: today's grading."""
    study = motor("SA-S3")
    lib = symcases.libraries(study)
    symcases.add_air_region(study, lib["Air"], AirShape="Sector", InnerRadius=60, OuterRadius=90)
    wire = symcases.add_free(study, "Wire", disc(5, 75), lib["Copper"])
    along(skin(study, wire, depth=0.5), 2)
    return study


def sa_files(folder, which, dim):
    """The mesh files of folder/which: the 3D mesh, or the 2D mesh and the sliding rotor's when there is one."""
    names = ("pre_geom.msh",) if dim == 3 else ("pre_geom2D.msh", "rotor_mesh2D.msh")
    return [p for p in (os.path.join(folder, which, n) for n in names) if os.path.exists(p)]


def part_quality(msh_files, names, dim):
    """(elements, lowest minSICN, {element type name: elements}) of the physical groups names of dimension dim."""
    import gmsh

    count, worst, types = 0, 1.0, {}
    for msh in msh_files:
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(msh)
            for d, tag in gmsh.model.getPhysicalGroups(dim):
                if gmsh.model.getPhysicalName(d, tag) not in names:
                    continue
                for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag):
                    for etype, elements, _ in zip(*gmsh.model.mesh.getElements(dim, ent)):
                        if not len(elements):
                            continue
                        key = gmsh.model.mesh.getElementProperties(etype)[0]
                        types[key] = types.get(key, 0) + len(elements)
                        count += len(elements)
                        worst = min(worst, float(min(gmsh.model.mesh.getElementQualities(elements, "minSICN"))))
        finally:
            gmsh.finalize()
    return count, worst, types


def sa_after(names, dim=2, fewer=True, again=False, extra=None):
    """after(folder) of an SA row: the elements of the parts names (the conductor) new and today, the lowest minSICN in
    new, the Validate warnings about the size, and the mesher's Skin Layer notes. Passes with no inverted element, new
    fewer than today when fewer (the same when not), a "meshed again" note only when again, and extra(folder, info)
    when given: (passed, text) of info {"new", "today", "types", "notes", "warnings"}."""

    def after(folder):
        name = os.path.basename(folder)
        new, worst, types = part_quality(sa_files(folder, "new", dim), names, dim)
        today, _, today_types = part_quality(sa_files(folder, "today", dim), names, dim)
        warnings = [x for x in new_warnings(folder, name) if "along the surface" in x]
        notes = [x for x in (mesher_notes if dim == 2 else mesher_notes_3d)(folder) if "Skin Layer" in x]
        restarted = any(AGAIN in x for x in notes)
        ok = new > 0 and worst > 0 and restarted == again and (new < today if fewer else new == today)
        text = (
            f"{' + '.join(names)} elements: new {new} {types}, today {today} {today_types}; lowest minSICN new"
            f" {worst:.3f}; meshed again: {'yes' if restarted else 'no'}; Validate: {' | '.join(warnings) or '-'};"
            f" mesher: {' | '.join(notes) or '-'}"
        )
        if extra is not None:
            info = {"new": new, "today": today, "types": types, "notes": notes, "warnings": warnings}
            passed, more = extra(folder, info)
            ok, text = ok and passed, text + "; " + more
        return ok, text

    return after


def sa_quads(folder, info):
    quads = info["types"].get("Quadrilateral 4", 0)
    return quads > 0, f"quads: {quads}"


def sa04_extra(folder, info):
    """Quads in the bar, and no Skin Layer note or Validate Skin Layer warning."""
    quads = info["types"].get("Quadrilateral 4", 0)
    skin = [x for x in new_warnings(folder, "SA-04") if x.startswith("Skin Layer ")]
    return quads > 0 and not info["notes"] and not skin, f"quads: {quads}; Skin Layer warnings: {len(skin)}"


def sa05_extra(folder, info):
    """The size 6 is clamped to the wire's 4: the same elements as SA-01d (from its last build, beside this row)."""
    other = sa_files(os.path.join(os.path.dirname(folder), "SA-01d"), "new", 2)
    larger = any(LARGER in x for x in info["warnings"])
    if not other:  # the warning alone does not show the clamp
        return False, "the comparison row SA-01d is not built: build it first"
    n = part_quality(other, ("Wire",), 2)[0]
    return larger and n == info["new"], f"SA-01d (along 4): {n} elements"


def sa06_extra(folder, info):
    return any(FACETED in x for x in info["notes"]), "faceting note: " + str(any(FACETED in x for x in info["notes"]))


def sa_prisms(folder, info):
    prisms = info["types"].get("Prism 6", 0)
    return prisms > 0, f"prisms: {prisms}"


def sa_hexahedra(folder, info):
    hexahedra = info["types"].get("Hexahedron 8", 0)
    return hexahedra > 0, f"hexahedra (the quad rows swept): {hexahedra}"


SA_WIRE = {"zoom": (2, 2, 22, 22)}
SA_SPHERE = {"clip": "y", "at": 0.0, "zoom": (-12, -12, 12, 12)}
SA_ROUND = "2D round wire R 20 (size 4), Skin Layer δ 1, 2/δ, 3δ with Quad layers"
SA_BALL = "3D sphere R 10 (size 4), Skin Layer δ 1, 2/δ, 3δ with Prism layers"
CASES += [
    (
        "SA-01a",
        f"{SA_ROUND}, along 0: today's quads (the baseline; both sides the same)",
        lambda: sa_wire("SA-01a", 0),
        "meshes",
        SA_WIRE,
    ),
    ("SA-01b", f"{SA_ROUND}, along 1 (2 : 1)", lambda: sa_wire("SA-01b", 1), "meshes", SA_WIRE),
    ("SA-01c", f"{SA_ROUND}, along 2 (4 : 1)", lambda: sa_wire("SA-01c", 2), "meshes", SA_WIRE),
    ("SA-01d", f"{SA_ROUND}, along 4 (8 : 1, the wire's size)", lambda: sa_wire("SA-01d", 4), "meshes", SA_WIRE),
    (
        "SA-02",
        "2D half wire R 20 on the Air Region's side y = 0 (a symmetry line), δ 1 with Quad layers, along 2: the cut"
        " line keeps the first layer height where it meets the layers, no inverted element",
        sa02,
        "meshes",
        {"zoom": (-24, -2, 24, 22)},
    ),
    (
        "SA-03",
        "2D two wires R 10, 0.5 mm apart, one Skin Layer δ 1 with Quad layers, along 2; the gap",
        sa03,
        "meshes",
        {"zoom": (-6, -4.8, 6, 4.8)},
    ),
    (
        "SA-04",
        "2D bar 40 x 10 (size 4), δ 1 with Quad layers, along 2: the quad layers at its corners, long along the surface",
        sa04,
        "meshes",
        {"zoom": (-24, -8, 24, 8)},
    ),
    (
        "SA-05",
        f"{SA_ROUND}, along 6: larger than the wire's size 4, so 4 is used (Validate warning); meshes as SA-01d",
        lambda: sa_wire("SA-05", 6),
        "meshes",
        SA_WIRE,
    ),
    (
        "SA-06",
        "2D wire R 3 (size 4), δ 0.2 with Quad layers, along 2: more than half the radius, the faceting note",
        lambda: sa_wire("SA-06", 2, r=3, depth=0.2),
        "meshes",
        {"zoom": (-4, -3.2, 4, 3.2)},
    ),
    (
        "SA-07a",
        f"{SA_BALL}, along 0 (the baseline; both sides the same); cut at y = 0",
        lambda: sa_sphere("SA-07a", 0),
        "meshes",
        SA_SPHERE,
    ),
    ("SA-07b", f"{SA_BALL}, along 2 (4 : 1); cut at y = 0", lambda: sa_sphere("SA-07b", 2), "meshes", SA_SPHERE),
    (
        "SA-07c",
        f"{SA_BALL}, along 4 (8 : 1, the sphere's size); cut at y = 0",
        lambda: sa_sphere("SA-07c", 4),
        "meshes",
        SA_SPHERE,
    ),
    (
        "SA-08",
        "3D torus R 20, r 3 (size 2), Skin Layer δ 0.5 with Prism layers, along 2 (8 : 1); cut at z = 0 and across at"
        " y = 0",
        sa08,
        "meshes",
        {
            "clip": "z",
            "at": 0.0,
            "zoom": (-25, -25, 25, 25),
            "across": {"clip": "y", "at": 0.0, "zoom": (16, -4, 24, 4)},
        },
    ),
    (
        "SA-09",
        "3D wire r 5 x 40 (size 4) cut by the Air Region's faces at z 0 and 40, Skin Layer δ 1 with Prism layers, along"
        " 2; cut at y = 0 and across at z = 20",
        sa09,
        "meshes",
        {
            "clip": "y",
            "at": 0.0,
            "zoom": (-8, -2, 8, 42),
            "across": {"clip": "z", "at": 20.0, "zoom": (-6, -6, 6, 6)},
        },
    ),
    (
        "SA-10",
        "SS-10's swept wire r 3 x 100 (size 2, path 5): the section's Skin Layer 10 kHz (δ 0.66) with Prism layers,"
        " along 2 x the first layer height (0.66): flat quad rows swept to hexahedra; cut at y = 0 and across at z = 50",
        sa10,
        "meshes",
        SS_WIRE_CUT,
    ),
    (
        "SA-S1",
        "SL-06 (2D motor, copper round bar r 3 in the rotor iron cell, 16 copies) with Quad layers on the bar cell, along"
        " 4 x the first layer height (1 mm); the row says whether the job was meshed again",
        sas1,
        "meshes",
        {"zoom": (17, 0, 26, 7.2)},
    ),
    (
        "SA-S2",
        "PL-S1's Study (3D ring R 20, r 3 in quarters, size 1) with the Skin Layer along 4 x the first layer height"
        " (1.32, so the ring's size 1 is used); the row says whether the job was meshed again; cut at z = 0 and across"
        " at y = 0",
        sas2,
        "meshes",
        {
            "clip": "z",
            "at": 0.0,
            "zoom": (-25, -25, 25, 25),
            "across": {"clip": "y", "at": 0.0, "zoom": (16, -4, 24, 4)},
        },
    ),
    (
        "SA-S3",
        "2D motor in a Sector Air Region r 60..90 with a free copper wire r 5 in the air: Skin Layer δ 0.5 with Quad"
        " layers, along 2: a free object gets no layers, so today's count",
        sas3,
        "meshes",
        {"zoom": (68, -5.6, 82, 5.6)},
    ),
]
AFTER.update(
    {
        "SA-01a": sa_after(("Wire",), fewer=False, extra=sa_quads),
        "SA-01b": sa_after(("Wire",), extra=sa_quads),
        "SA-01c": sa_after(("Wire",), extra=sa_quads),
        "SA-01d": sa_after(("Wire",), extra=sa_quads),
        "SA-02": sa_after(("Wire",), extra=sa_quads),
        "SA-03": sa_after(("WireA", "WireB"), extra=sa_quads),
        "SA-04": sa_after(("Bar",), extra=sa04_extra),
        "SA-05": sa_after(("Wire",), extra=sa05_extra),
        "SA-06": sa_after(("Wire",), extra=sa06_extra),
        "SA-07a": sa_after(("Sphere",), dim=3, fewer=False, extra=sa_prisms),
        "SA-07b": sa_after(("Sphere",), dim=3, extra=sa_prisms),
        "SA-07c": sa_after(("Sphere",), dim=3, extra=sa_prisms),
        "SA-08": sa_after(("Ring",), dim=3, extra=sa_prisms),
        "SA-09": sa_after(("Wire",), dim=3, extra=sa_prisms),
        "SA-10": sa_after(("Body",), dim=3, extra=sa_hexahedra),
        "SA-S1": sa_after(("Bar",), extra=sa_quads),
        "SA-S2": sa_after(("Ring",), dim=3, extra=sa_prisms),
        "SA-S3": sa_after(("Wire",), fewer=False),
    }
)


# --- Skin Layer at corners -------------------------------------------------------------------------------------------
# A 2D Skin Layer with Quad layers ticked on a body whose outline has corners: a ring of structured four-cornered pieces
# (the outline moved inward by the layer depth, a mitre line at each corner) and free triangles in the core. δ 1, 2/δ,
# 3δ, growth 1.2; the conductors size 4 (a Mesh Size), the rest 8. Today's copy (build_catalogue) is the same Study with
# Quad layers unticked: the graded triangles the body got before. A body the ring is refused for keeps the graded
# triangles with a Validate warning that says why (validation.RING_REASONS). The after-checks print the body's elements
# new and today, its quads, the Validate Skin Layer warnings and the mesher's Skin Layer notes (the mesher is run again
# on the new job).

SC_SIZE = 4.0


def sc_skin(study, bodies, along=0.0):
    """A Skin Layer δ 1, 2/δ, 3δ, growth 1.2 with Quad layers on the whole bodies, along mm along the surface."""
    item = objects.make_skin_layer(study, [(b, "") for b in bodies], 1.0)
    item.ElementsPerDepth, item.LayerDepth, item.GrowthRatio, item.QuadLayers = 2, 3.0, 1.2, True
    item.SurfaceSize = along
    study.Document.recompute()
    return item


def sc_study(name, shapes, air=(0, 0, 120, 60), skinned=None, along=0.0):
    """A 2D Study (size 8) of the bodies [(name, face)], each with a Mesh Size 4, in a Box Air Region (centre x, y,
    length, width; none when None), and sc_skin on the bodies named in skinned (all when None). Returns (study,
    bodies)."""
    doc, study, bodies = study_of(name, "2D", shapes, size=8)
    region = None
    if air is not None:
        x, y, length, width = air
        region = objects.make_air_region(study, Center=V(x, y, 0), Length=length, Width=width)
    every = bodies + ([region] if region else [])
    cases.finish(study, every[:-1], every[-1])  # one material on every body and the air
    objects.make_mesh_size(study, SC_SIZE, [(b, "") for b in bodies])
    sc_skin(study, [b for b in bodies if skinned is None or b.Label in skinned], along)
    return study, bodies


def sc(name, *shapes, **kw):
    """sc_study's Study alone, of the bodies shapes (name, face)."""
    return sc_study(name, list(shapes), **kw)[0]


def sc_poly(*points):
    return cases.face(list(points))


def sc_bar():
    return cases.face(cases.rect(-20, -5, 20, 5))


def sc_hexagon(r=10.0):
    return sc_poly(*[(r * math.cos(math.radians(a)), r * math.sin(math.radians(a))) for a in range(0, 360, 60)])


def sc_tube():
    """A rectangle 40 x 30 with a rectangular hole 20 x 10 in its middle: walls 10 thick."""
    return cases.face(cases.rect(-20, -15, 20, 15)).cut(cases.face(cases.rect(-10, -5, 10, 5))).Faces[0]


def sc_round_end():
    """A bar 40 x 10 (x -20..20) whose right end is a half circle r 5 (centre x 15) joined to the straight sides."""
    p = [V(-20, -5, 0), V(15, -5, 0), V(20, 0, 0), V(15, 5, 0), V(-20, 5, 0)]
    edges = [Part.LineSegment(p[0], p[1]).toShape(), Part.Arc(p[1], p[2], p[3]).toShape()]
    edges += [Part.LineSegment(p[3], p[4]).toShape(), Part.LineSegment(p[4], p[0]).toShape()]
    return Part.Face(Part.Wire(edges))


def sc_spline():
    """A bar 40 x 10 whose top is a spline through (0, 9)."""
    spline = Part.BSplineCurve()
    spline.interpolate([V(20, 5, 0), V(0, 9, 0), V(-20, 5, 0)])
    p = [V(-20, -5, 0), V(20, -5, 0), V(20, 5, 0)]
    edges = [Part.LineSegment(p[0], p[1]).toShape(), Part.LineSegment(p[1], p[2]).toShape(), spline.toShape()]
    edges.append(Part.LineSegment(V(-20, 5, 0), p[0]).toShape())
    return Part.Face(Part.Wire(edges))


def sc10():
    """SC-01 with a Transfinite Edges item of 10 elements on the bar's top side."""
    study, (bar,) = sc_study("SC-10", [("Bar", sc_bar())])
    top = subs(bar, "Edge", lambda e: near(centre(e).y, 5) and near(e.Length, 40))
    objects.make_transfinite_edges(study, 10, [(bar, top[0])])
    study.Document.recompute()
    return study


def sc_cut():
    """The test's "cut" body: its right side on the Air Region's outline x = 50, its top meeting it at 20 degrees."""
    slant = math.radians(20)
    return cases.face([(0, 0), (50, 0), (50, 10), (50 - 20 * math.sin(slant), 10 + 20 * math.cos(slant))])


def sc_case(name, case, along=0.0):
    """The Study of case (A to G, "slot") of tests/freecad_addon/test_symmetric_study.py's _case: a Symmetric Group
    (size 8) with its conductor cell objects at size 4 and a Skin Layer δ 1, 2/δ, 3δ with Quad layers on them; along mm
    along the surface."""
    from tests.freecad_addon.test_symmetric_study import _case

    study, _, item = _case(App.newDocument(name.replace("-", "_")), case)
    item.SurfaceSize = along
    study.Document.recompute()
    return study


def sc_texts(folder, names, reason):
    """(the Skin Layer warnings of Validate for the Study saved in folder/new, the warnings a refusal for reason gives
    the bodies labelled names: "Skin Layer <label>: <body> <RING_REASONS[reason]>"; none when reason is None)."""
    doc = App.openDocument(os.path.join(folder, "new", os.path.basename(folder) + ".FCStd"))
    try:
        study = objects.find_study(doc)
        problems = validation.validate(study)
        got = [p.text for p in problems if p.severity == validation.WARNING and p.text.startswith("Skin Layer ")]
        want = []
        if reason is not None:
            (item,) = objects.skin_layers(study)
            for n in names:
                body = objects.display_name(doc.getObjectsByLabel(n)[0])
                want.append(f"Skin Layer {item.Label}: {body} {validation.RING_REASONS[reason]}")
        return got, want
    finally:
        App.closeDocument(doc.Name)


def sc_after(names, reason=None, compare=None, labels=None):
    """after(folder) of an SC row: the elements of the bodies names new and today and their quads. An accepted row
    (reason None) passes with quads, no inverted element, no mesher Skin Layer note and no Validate Skin Layer warning;
    a refused one with no quads and the Validate warning of reason (validation.RING_REASONS) for each body (labelled
    labels, names when None; a cell object's part is named by its row). compare: a row whose new mesh has more than
    twice the elements (from its last build, beside this row)."""

    def after(folder):
        new, worst, types = part_quality(sa_files(folder, "new", 2), names, 2)
        today = part_quality(sa_files(folder, "today", 2), names, 2)[0]
        quads = types.get("Quadrilateral 4", 0)
        got, want = sc_texts(folder, labels or names, reason)
        notes = [x for x in mesher_notes(folder) if "Skin Layer" in x]
        if reason is None:
            ok = new > 0 and quads > 0 and worst > 0 and not notes and not got
        else:
            ok = new > 0 and quads == 0 and worst > 0 and all(w in got for w in want)
        text = (
            f"{' + '.join(names)} elements: new {new} ({quads} quads), today {today}; lowest minSICN new {worst:.3f};"
            f" Validate: {' | '.join(got) or '-'}; mesher: {' | '.join(notes) or '-'}"
        )
        if compare is not None:
            other = sa_files(os.path.join(os.path.dirname(folder), compare), "new", 2)
            if not other:
                return False, text + f"; the comparison row {compare} is not built: build it first"
            n = part_quality(other, names, 2)[0]
            ok = ok and new < n / 2
            text += f"; {compare}: {n} elements"
        return ok, text

    return after


SC_STACKED = (("BarA", cases.face(cases.rect(-20, -10, 20, 0))), ("BarB", cases.face(cases.rect(-20, 0, 20, 10))))
SC_ON_BLOCK = (("Bar", cases.face(cases.rect(-20, 0, 20, 10))), ("Block", cases.face(cases.rect(-10, -10, 10, 0))))
SC_BAR = {"zoom": (-22, -17.6, 22, 17.6)}
SC_ROOF = {"zoom": (8, -4, 36, 18.4)}  # case C: the 30 degree cell, both of its sides
SC_BASE = "δ 1, 2/δ, 3δ with Quad layers"
SC_TRI = "so graded triangles (Validate warning)"
CASES += [
    (
        "SC-01",
        f"2D bar 40 x 10 (size 4), {SC_BASE}: quad layers all round, a mitre line at each of the four corners",
        lambda: sc("SC-01", ("Bar", sc_bar())),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-02",
        "SC-01 with 2 mm along the surface: far fewer elements, the same layers",
        lambda: sc("SC-02", ("Bar", sc_bar()), along=2),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-03",
        f"2D L shape 40 x 30, arms 10 thick, {SC_BASE}: mitres at every corner, the inner corner too",
        lambda: sc("SC-03", ("Bar", sc_poly((-20, -15), (20, -15), (20, -5), (-10, -5), (-10, 15), (-20, 15)))),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-04",
        f"2D trapezoid slot conductor 10..16 wide, 24 high, {SC_BASE}: mitres at its four slanted corners",
        lambda: sc("SC-04", ("Bar", sc_poly((-5, -12), (5, -12), (8, 12), (-8, 12))), air=(0, 0, 60, 60)),
        "meshes",
        {"zoom": (-17.5, -14, 17.5, 14)},
    ),
    (
        "SC-05",
        f"2D hexagon r 10, {SC_BASE}: a mitre at each of its six 120° corners",
        lambda: sc("SC-05", ("Bar", sc_hexagon()), air=(0, 0, 60, 60)),
        "meshes",
        {"zoom": (-12.5, -10, 12.5, 10)},
    ),
    (
        "SC-06",
        f"2D tube section 40 x 30 with a hole 20 x 10 (walls 10), {SC_BASE}: a ring outside and a ring round the hole",
        lambda: sc("SC-06", ("Bar", sc_tube()), air=(0, 0, 100, 80)),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-07",
        f"2D bar 40 x 10 with its right end a half circle r 5, square corners at the left, {SC_BASE}: the arc's layers"
        " and the mitres in one ring",
        lambda: sc("SC-07", ("Bar", sc_round_end())),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-08",
        f"2D half bar 40 x 5 on the Air Region's side y = 0 (the cut, not surface), {SC_BASE}: the layers end on the"
        " cut; its left end",
        lambda: sc("SC-08", ("Bar", cases.face(cases.rect(-20, 0, 20, 5))), air=(0, 30, 120, 60)),
        "meshes",
        {"zoom": (-23, -2, -3, 14)},
    ),
    (
        "SC-09",
        f"2D two bars 40 x 10 touching along a whole side, one Skin Layer on both, {SC_BASE}: a ring in each, the"
        " shared side surface for both",
        lambda: sc("SC-09", *SC_STACKED, air=(0, 0, 120, 80)),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-10",
        "SC-01 with a Transfinite Edges item of 10 elements on its top side: that piece takes the 10 steps along",
        sc10,
        "meshes",
        SC_BAR,
    ),
    (
        "SC-11",
        f"SC-01 in a Study with no Air Region (every side is surface), {SC_BASE}: quad layers all round",
        lambda: sc("SC-11", ("Bar", sc_bar()), air=None),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-R1",
        f"2D wedge 40 long with a 20° corner, {SC_BASE}: a corner sharper than 30°, {SC_TRI}",
        lambda: sc("SC-R1", ("Bar", sc_poly((-20, -7), (20, -7), (20, -7 + 40 * math.tan(math.radians(20)))))),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-R2",
        f"2D bar 40 x 4, {SC_BASE} (3 mm): the layers from two sides would meet, {SC_TRI}",
        lambda: sc("SC-R2", ("Bar", cases.face(cases.rect(-20, -2, 20, 2)))),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-R3",
        f"2D bar 40 x 10 with corners rounded to r 1, {SC_BASE} (3 mm): a rounded corner smaller than the layer depth,"
        f" {SC_TRI}",
        lambda: sc("SC-R3", ("Bar", rounded_rect(40, 10, 1))),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-R4",
        f"2D bar 40 x 10 resting on a block 20 x 10, {SC_BASE} on the bar: the block's corners split its bottom side,"
        f" {SC_TRI}",
        lambda: sc("SC-R4", *SC_ON_BLOCK, air=(0, 0, 120, 80), skinned=["Bar"]),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-R5",
        f"2D bar 40 x 10 whose top is a spline, {SC_BASE}: not lines and circular arcs, {SC_TRI}",
        lambda: sc("SC-R5", ("Bar", sc_spline())),
        "meshes",
        SC_BAR,
    ),
    (
        "SC-R6",
        f"2D body on the Air Region's side x = 50, its top meeting it at 20°, {SC_BASE}: cut at less than 30°, {SC_TRI}",
        lambda: sc("SC-R6", ("Bar", sc_cut()), air=(0, 0, 100, 100)),
        "meshes",
        {"zoom": (-5, -6, 55, 42)},
    ),
    (
        "SC-S1",
        f"Symmetric Group: half bar 16 x 6 on a mirror line in an iron cell (case A), {SC_BASE}: the layers end on the"
        " mirror and meet those of the copy",
        lambda: sc_case("SC-S1", "A"),
        "meshes",
        {"zoom": (-12, -7.2, 12, 12)},
    ),
    (
        "SC-S2",
        f"Symmetric Group, 12 rotation cells of 30°: a cornered conductor from one side of the cell to the other (case"
        f" C), {SC_BASE}: its layers meet those of the copies across the sides",
        lambda: sc_case("SC-S2", "C"),
        "meshes",
        SC_ROOF,
    ),
    (
        "SC-S3",
        "SC-S2 with 2 mm along the surface: far fewer elements, the same layers",
        lambda: sc_case("SC-S3", "C", along=2),
        "meshes",
        SC_ROOF,
    ),
    (
        "SC-S4",
        f"Symmetric Group: two conductor cell objects touching along an edge (case D), {SC_BASE}: a ring in each",
        lambda: sc_case("SC-S4", "D"),
        "meshes",
        {"zoom": (7, 0.5, 35, 22.9)},
    ),
    (
        "SC-S5",
        f"Symmetric Group: a row of 4 cells closed by an Air Region, a conductor cut by both sides of the cell (case"
        f" F_air), {SC_BASE}: its layers meet across the seams",
        lambda: sc_case("SC-S5", "F_air"),
        "meshes",
        {"zoom": (-3, 2, 27, 26)},
    ),
    (
        "SC-S6",
        f"Symmetric Group (mirror and 6 rotations) in an Air Region: a bar r 20..30 with a face toward the air and a"
        f" side on a mirror (case G), {SC_BASE}",
        lambda: sc_case("SC-S6", "G"),
        "meshes",
        {"zoom": (14, -6, 36, 11.6)},
    ),
    (
        "SC-S7",
        f"Case C with the conductor not symmetric between the cell's sides (case C_asym), {SC_BASE}: its layers would not"
        f" meet those of its copy, {SC_TRI}",
        lambda: sc_case("SC-S7", "C_asym"),
        "meshes",
        SC_ROOF,
    ),
    (
        "SC-S8",
        f"Symmetric Group, 30° cells: a bar on the cell's side where the iron's copy lies (case E), {SC_BASE}: cut where"
        f" another cell object's copy lies, {SC_TRI}",
        lambda: sc_case("SC-S8", "E"),
        "meshes",
        {"zoom": (16, -6, 34, 8.4)},
    ),
    (
        "SC-S9",
        f"Case F_air without the Air Region: the open row (case F), {SC_BASE}: a face that is surface in one copy and a"
        f" seam in the others, {SC_TRI}",
        lambda: sc_case("SC-S9", "F"),
        "meshes",
        {"zoom": (-3, 2, 27, 26)},
    ),
    (
        "SC-S10",
        f"Symmetric Group: a bar in a semi-closed slot on a mirror, under two tooth tips with the opening between them"
        f" (case slot), {SC_BASE}: its top side is surface only along the opening, {SC_TRI}",
        lambda: sc_case("SC-S10", "slot"),
        "meshes",
        {"zoom": (-12, 2, 12, 21.2)},
    ),
]
AFTER.update(
    {
        "SC-01": sc_after(("Bar",)),
        "SC-02": sc_after(("Bar",), compare="SC-01"),
        "SC-03": sc_after(("Bar",)),
        "SC-04": sc_after(("Bar",)),
        "SC-05": sc_after(("Bar",)),
        "SC-06": sc_after(("Bar",)),
        "SC-07": sc_after(("Bar",)),
        "SC-08": sc_after(("Bar",)),
        "SC-09": sc_after(("BarA", "BarB")),
        "SC-10": sc_after(("Bar",)),
        "SC-11": sc_after(("Bar",)),
        "SC-R1": sc_after(("Bar",), "sharp"),
        "SC-R2": sc_after(("Bar",), "deep"),
        "SC-R3": sc_after(("Bar",), "radius"),
        "SC-R4": sc_after(("Bar",), "split"),
        "SC-R5": sc_after(("Bar",), "curve"),
        "SC-R6": sc_after(("Bar",), "cut"),
        "SC-S1": sc_after(("Bar",)),
        "SC-S2": sc_after(("Bar",)),
        "SC-S3": sc_after(("Bar",), compare="SC-S2"),
        "SC-S4": sc_after(("Lower", "Upper")),
        "SC-S5": sc_after(("Bar",)),
        "SC-S6": sc_after(("Bar",)),
        "SC-S7": sc_after(("Bar",), "ends", labels=("BarCell",)),
        "SC-S8": sc_after(("Bar",), "copy", labels=("BarCell",)),
        "SC-S9": sc_after(("Bar",), "row", labels=("BarCell",)),
        "SC-S10": sc_after(("Bar",), "split", labels=("BarCell",)),
    }
)
