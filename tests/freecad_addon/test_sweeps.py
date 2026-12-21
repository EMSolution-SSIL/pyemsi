"""Swept body recognition tests.
Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_sweeps.py"""

import math
import unittest
from unittest import mock

import FreeCAD as App
import Part

from emsolution import sweeps


def face_name(shape, test):
    """The FaceN of shape whose centre of mass passes test."""
    return next(f"Face{k}" for k, f in enumerate(shape.Faces, 1) if test(f.CenterOfMass))


class StraightSweepTest(unittest.TestCase):
    def assertVector(self, a, b):
        for p, q in zip(a, b):
            self.assertAlmostEqual(p, q, places=6)

    def test_box_is_a_straight_sweep(self):
        box = Part.makeBox(10, 4, 40)
        bottom = face_name(box, lambda c: abs(c.z) < 1e-9)
        sweep = sweeps.recognise(box, start_face=bottom)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(sweep.profile, bottom)
        self.assertTrue(sweep.face.isSame(box.getElement(bottom)))
        self.assertEqual(sweep.end, face_name(box, lambda c: abs(c.z - 40) < 1e-9))
        self.assertFalse(sweep.closed)
        self.assertEqual(len(sweep.pieces), 1)
        piece = sweep.pieces[0]
        self.assertVector(piece.axis, (0, 0, 1))
        self.assertVector(piece.origin, (5, 2, 0))
        self.assertEqual(piece.angle, 0)
        self.assertAlmostEqual(piece.advance, 40)

    def test_box_without_start_face(self):
        sweep = sweeps.recognise(Part.makeBox(10, 4, 40))
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertAlmostEqual(sweep.pieces[0].advance, 40)  # the longest of the three ways

    def test_round_wire_is_a_straight_sweep(self):
        wire = Part.makeCylinder(0.45, 20)
        sweep = sweeps.recognise(wire)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertAlmostEqual(sweep.pieces[0].advance, 20)
        self.assertEqual(sweep.profile, face_name(wire, lambda c: abs(c.z) < 1e-9))
        self.assertVector(sweep.pieces[0].axis, (0, 0, 1))

    def test_oblique_extrusion(self):
        rect = Part.Face(
            Part.makePolygon([App.Vector(*p) for p in ((0, 0, 0), (6, 0, 0), (6, 4, 0), (0, 4, 0), (0, 0, 0))])
        )
        solid = rect.extrude(App.Vector(3, 0, 40))
        bottom = face_name(solid, lambda c: abs(c.z) < 1e-9)
        sweep = sweeps.recognise(solid, start_face=bottom)
        self.assertIsInstance(sweep, sweeps.Sweep)
        length = math.sqrt(3**2 + 40**2)
        self.assertAlmostEqual(sweep.pieces[0].advance, length)
        self.assertVector(sweep.pieces[0].axis, (3 / length, 0, 40 / length))

    def test_ring_quarter_is_revolved(self):
        ring = Part.makeTorus(10, 2, App.Vector(0, 0, 0), App.Vector(0, 0, 1), 0, 360, 90)
        sweep = sweeps.recognise(ring)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertAlmostEqual(sweep.pieces[0].angle, 90)

    def test_loft_is_refused(self):
        def square(a, z):
            pts = [App.Vector(x, y, z) for x, y in ((-a, -a), (a, -a), (a, a), (-a, a), (-a, -a))]
            return Part.makePolygon(pts)

        loft = Part.makeLoft([square(5, 0), square(2.5, 10)], True, True)
        self.assertEqual(sweeps.recognise(loft), "it has no flat end face that matches another end face moved")

    def test_notched_bar_is_refused(self):
        bar = Part.makeBox(10, 4, 40).cut(Part.makeBox(2, 2, 10, App.Vector(8, 1, 15)))
        self.assertIn(
            sweeps.recognise(bar),
            (
                "a side face does not run straight from one end to the other",
                "its volume is not the section face swept to the end face",
            ),
        )

    def test_two_solids(self):
        boxes = Part.makeCompound([Part.makeBox(10, 4, 40), Part.makeBox(2, 2, 5, App.Vector(20, 0, 0))])
        result = sweeps.recognise_body(boxes)
        self.assertEqual(len(result), 2)
        self.assertAlmostEqual(result[0].pieces[0].advance, 40)
        self.assertAlmostEqual(result[1].pieces[0].advance, 5)
        mixed = Part.makeCompound([Part.makeBox(10, 4, 40), Part.makeSphere(3, App.Vector(30, 0, 0))])
        self.assertTrue(sweeps.recognise_body(mixed).startswith("solid 2: "))

    def test_start_faces_of_a_compound(self):
        boxes = Part.makeCompound([Part.makeBox(10, 4, 40), Part.makeBox(2, 2, 5, App.Vector(20, 0, 0))])
        side = face_name(boxes, lambda c: c.x > 15 and abs(c.y) < 1e-9)  # the second box's y = 0 face
        result = sweeps.recognise_body(boxes, start_faces=[side])
        self.assertAlmostEqual(result[0].pieces[0].advance, 40)
        self.assertVector(result[1].pieces[0].axis, (0, 1, 0))
        self.assertAlmostEqual(result[1].pieces[0].advance, 2)

    def test_start_face_not_an_end(self):
        wire = Part.makeCylinder(0.45, 20)
        side = next(f"Face{k}" for k, f in enumerate(wire.Faces, 1) if not isinstance(f.Surface, Part.Plane))
        self.assertEqual(
            sweeps.recognise(wire, start_face=side), f"the section face {side} is not a flat end face of it"
        )
        self.assertEqual(
            sweeps.recognise_body(wire, start_faces=[side]), f"the section face {side} is not a flat end face of it"
        )

    def test_volume_tolerance_stays_tight_without_free_form_faces(self):
        box = Part.makeBox(10, 4, 40)
        notched = box.cut(Part.makeBox(1, 1, 1, App.Vector(0, 0, 20)))  # 1 mm3 of 1600: 6e-4, far above 1e-6
        self.assertFalse(sweeps._volume_ok(notched, box.Volume, [sweeps.Piece((5, 2, 0), (0, 0, 1), 0, 40.0)], 1e-6))


V = App.Vector


def rect_xz(x0, x1, z0, z1):
    """A rectangle in the xz plane."""
    return Part.Face(Part.makePolygon([V(x0, 0, z0), V(x1, 0, z0), V(x1, 0, z1), V(x0, 0, z1), V(x0, 0, z0)]))


class RevolvedSweepTest(unittest.TestCase):
    def assertRevolved(self, sweep, angle):
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(len(sweep.pieces), 1)
        piece = sweep.pieces[0]
        self.assertAlmostEqual(piece.angle, angle, places=6)
        self.assertEqual(piece.advance, 0.0)
        self.assertAlmostEqual(abs(piece.axis[2]), 1, places=6)  # about z
        self.assertAlmostEqual(math.hypot(piece.origin[0], piece.origin[1]), 0, places=6)  # on the z axis
        return piece

    def assertTurnsOnto(self, sweep, solid):
        """The piece's turn by a positive angle maps the start face onto the end face."""
        piece = sweep.pieces[0]
        moved = sweep.face.copy()
        moved.rotate(V(*piece.origin), V(*piece.axis), piece.angle)
        self.assertLess(moved.CenterOfMass.distanceToPoint(solid.getElement(sweep.end).CenterOfMass), 1e-6)
        half = sweep.face.copy()  # half way round is inside the body
        half.rotate(V(*piece.origin), V(*piece.axis), piece.angle / 2)
        self.assertTrue(solid.isInside(half.CenterOfMass, 1e-6, False))

    def test_quarter_ring_is_revolved(self):
        ring = Part.makeTorus(20, 3, V(0, 0, 0), V(0, 0, 1), -180, 180, 90)
        sweep = sweeps.recognise(ring)
        self.assertRevolved(sweep, 90)
        self.assertFalse(sweep.closed)
        self.assertAlmostEqual(sweep.face.Area, math.pi * 9, places=6)
        self.assertTurnsOnto(sweep, ring)

    def test_rect_bend_is_revolved(self):
        bend = rect_xz(20, 30, -2, 2).revolve(V(0, 0, 0), V(0, 0, 1), 90)
        sweep = sweeps.recognise(bend)
        self.assertRevolved(sweep, 90)
        self.assertAlmostEqual(sweep.face.Area, 40, places=6)
        self.assertTurnsOnto(sweep, bend)

    def test_long_way_round(self):
        for angle in (180, 270):
            with self.subTest(angle=angle):
                bend = rect_xz(20, 30, -2, 2).revolve(V(0, 0, 0), V(0, 0, 1), angle)
                sweep = sweeps.recognise(bend)
                self.assertRevolved(sweep, angle)
                self.assertTurnsOnto(sweep, bend)

    def test_start_face_of_a_bend(self):
        bend = rect_xz(20, 30, -2, 2).revolve(V(0, 0, 0), V(0, 0, 1), 90)
        end = face_name(bend, lambda c: abs(c.x) < 1e-9)  # the face at 90 degrees
        sweep = sweeps.recognise(bend, start_face=end)
        self.assertEqual(sweep.profile, end)
        self.assertRevolved(sweep, 90)
        self.assertTurnsOnto(sweep, bend)

    def test_closed_torus_is_a_ring(self):
        sweep = sweeps.recognise(Part.makeTorus(20, 3))
        piece = self.assertRevolved(sweep, 360)
        self.assertTrue(sweep.closed)
        self.assertIsNone(sweep.profile)
        self.assertIsNone(sweep.end)
        self.assertAlmostEqual(sweep.face.Area, math.pi * 9, places=4)
        self.assertAlmostEqual(piece.origin[2], 0, places=6)

    def test_closed_rect_ring(self):
        ring = rect_xz(20, 30, -2, 2).revolve(V(0, 0, 0), V(0, 0, 1), 360)
        sweep = sweeps.recognise(ring)
        self.assertRevolved(sweep, 360)
        self.assertTrue(sweep.closed)
        face = sweep.face
        self.assertAlmostEqual(face.Area, 40, places=6)
        u0, u1, v0, v1 = face.ParameterRange
        normal = face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)  # in a plane through the axis
        self.assertAlmostEqual(normal.z, 0, places=6)
        self.assertAlmostEqual(normal.dot(face.CenterOfMass), 0, places=6)
        seam = [e for e in ring.Edges if isinstance(e.Curve, Part.Line)]  # the cut holds a seam vertex
        self.assertTrue(seam)
        corner = seam[0].Vertexes[0].Point
        self.assertTrue(any(v.Point.distanceToPoint(corner) < 1e-6 for v in face.Vertexes))

    def test_l_block_is_not_revolved(self):
        outline = [V(0, 0, 0), V(10, 0, 0), V(10, 4, 0), V(4, 4, 0), V(4, 10, 0), V(0, 10, 0), V(0, 0, 0)]
        block = Part.Face(Part.makePolygon(outline)).extrude(V(0, 0, 30))
        sweep = sweeps.recognise(block)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(sweep.pieces[0].angle, 0)
        self.assertAlmostEqual(sweep.pieces[0].advance, 30)
        cube = sweeps.recognise(Part.makeBox(10, 10, 10))  # equal faces at right angles everywhere
        self.assertEqual(cube.pieces[0].angle, 0)

    def test_cone_frustum_ring(self):
        pts = [V(20, 0, -2), V(30, 0, -1), V(30, 0, 1), V(20, 0, 2), V(20, 0, -2)]
        ring = Part.Face(Part.makePolygon(pts)).revolve(V(0, 0, 0), V(0, 0, 1), 360)
        self.assertTrue(any(isinstance(f.Surface, Part.Cone) for f in ring.Faces))
        sweep = sweeps.recognise(ring)
        self.assertRevolved(sweep, 360)
        self.assertTrue(sweep.closed)
        self.assertAlmostEqual(sweep.face.Area, 30, places=6)

    def test_sphere_is_refused(self):
        self.assertIsInstance(sweeps.recognise(Part.makeSphere(5)), str)

    def test_faces_not_about_one_axis(self):
        crossed = Part.makeTorus(20, 3).fuse(Part.makeTorus(20, 3, V(0, 0, 0), V(1, 0, 0)))  # two rings, two axes
        self.assertEqual(len(crossed.Solids), 1)
        self.assertEqual(sweeps.recognise(crossed.Solids[0]), "its faces do not all turn about one axis")

    def test_helix_pipe_is_a_helix(self):
        sweep = sweeps.recognise(helix_pipe(10, 25, 20, ("circle", 2)))
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(len(sweep.pieces), 1)
        self.assertAlmostEqual(sweep.pieces[0].angle, 900, places=4)
        self.assertAlmostEqual(abs(sweep.pieces[0].advance), 25, places=5)

    def test_whole_turn_helix_is_a_helix(self):
        for height in (20, 30):  # ends exactly opposite: a translation matches them too
            with self.subTest(height=height):
                sweep = sweeps.recognise(helix_pipe(10, height, 20, ("circle", 2)))
                self.assertIsInstance(sweep, sweeps.Sweep)
                self.assertAlmostEqual(sweep.pieces[0].angle, 36 * height, places=4)
                self.assertAlmostEqual(abs(sweep.pieces[0].advance), height, places=5)

    def test_bulged_wire_keeps_side_face(self):
        pts = [V(0, 0, 0), V(3, 0, 0), V(5, 0, 10), V(3, 0, 20), V(0, 0, 20), V(0, 0, 0)]
        barrel = Part.Face(Part.makePolygon(pts)).revolve(V(0, 0, 0), V(0, 0, 1), 360)
        self.assertEqual(sweeps.recognise(barrel), "a side face does not run straight from one end to the other")


def helix_pipe(pitch, height, radius, profile, frenet=True, left=False):
    """A PartDesign pipe along a Part Helix about z from (radius, 0, 0), made as litz1 was: the profile sketch
    attached FrenetNB to the helix start. profile: ("circle", r) or ("rect", w, h). frenet False: PartDesign's default
    Standard mode, whose profile turns about the path."""
    import Sketcher  # noqa: F401 - registers Sketcher::SketchObject
    import PartDesign  # noqa: F401 - registers PartDesign::AdditivePipe

    doc = App.newDocument("HelixPipe")
    try:
        helix = doc.addObject("Part::Helix", "Helix")
        helix.Pitch, helix.Height, helix.Radius = pitch, height, radius
        helix.LocalCoord = "Left-handed" if left else "Right-handed"
        body = doc.addObject("PartDesign::Body", "Body")
        body.BaseFeature = helix
        doc.recompute()
        base = body.Group[0]
        sketch = body.newObject("Sketcher::SketchObject", "Sketch")
        sketch.AttachmentSupport = [(base, ("Edge1",))]
        sketch.MapMode = "FrenetNB"
        if profile[0] == "circle":
            sketch.addGeometry(Part.Circle(V(0, 0, 0), V(0, 0, 1), profile[1]))
        else:
            w, h = profile[1] / 2, profile[2] / 2
            corners = [V(-w, -h, 0), V(w, -h, 0), V(w, h, 0), V(-w, h, 0)]
            for p, q in zip(corners, corners[1:] + corners[:1]):
                sketch.addGeometry(Part.LineSegment(p, q))
        pipe = body.newObject("PartDesign::AdditivePipe", "Pipe")
        pipe.Profile = sketch
        pipe.Spine = (base, ["Edge1"])
        pipe.Mode = "Frenet" if frenet else "Standard"
        pipe.Refine = True
        doc.recompute()
        return pipe.Shape.Solids[0].copy()
    finally:
        App.closeDocument(doc.Name)


def padded_busbar():
    """A bent busbar made as a Pad is: the plan of a band 10 wide along line 30 + arc r 20, 90 deg + line 30,
    extruded 4. Its top and bottom are single flat faces across all three pieces."""
    outline = Part.Wire(
        [
            Part.makeLine(V(0, -5, 0), V(30, -5, 0)),
            Part.Arc(V(30, -5, 0), V(30 + 25 * math.sqrt(0.5), 20 - 25 * math.sqrt(0.5), 0), V(55, 20, 0)).toShape(),
            Part.makeLine(V(55, 20, 0), V(55, 50, 0)),
            Part.makeLine(V(55, 50, 0), V(45, 50, 0)),
            Part.makeLine(V(45, 50, 0), V(45, 20, 0)),
            Part.Arc(V(45, 20, 0), V(30 + 15 * math.sqrt(0.5), 20 - 15 * math.sqrt(0.5), 0), V(30, 5, 0)).toShape(),
            Part.makeLine(V(30, 5, 0), V(0, 5, 0)),
            Part.makeLine(V(0, 5, 0), V(0, -5, 0)),
        ]
    )
    return Part.Face(outline).extrude(V(0, 0, 4))


def strip_path(corners, half=10.0, pitch=2.0, r=1.5, lead=4.0):
    """The centre line of a strip: from (-half, half + lead) down the -x side, then anticlockwise inward round a
    square spiral, corners of them rounded with tangent arcs of radius r (1: an L, 2: a U, 4: one turn)."""
    points, k = [V(-half, half + lead)], 0
    while len(points) < corners + 2:
        a = half - k * pitch
        points += [V(-a, -a), V(a, -a), V(a, a), V(-a + pitch, a)]
        k += 1
    points = points[: corners + 2]
    edges, at = [], points[0]
    for i in range(1, len(points) - 1):
        c = points[i]
        u, w = (points[i - 1] - c).normalize(), (points[i + 1] - c).normalize()
        start, end, centre = c + u * r, c + w * r, c + (u + w) * r
        edges.append(Part.makeLine(at, start))
        edges.append(Part.Arc(start, centre - (u + w).normalize() * r, end).toShape())
        at = end
    edges.append(Part.makeLine(at, points[-1]))
    return edges


def thin_strip(corners, refine=True, width=1.75, thick=0.035):
    """A PCB trace: a width x thick rectangle piped along strip_path. refine: as PartDesign's Refine leaves it, its
    flat top and bottom one face each across all the pieces (the side walls stay one face per piece)."""
    p0, w, t = V(-10, 14, 0), width / 2, thick / 2
    rect = Part.makePolygon([p0 + V(x, 0, z) for x, z in ((-w, -t), (w, -t), (w, t), (-w, t), (-w, -t))])
    solid = Part.Wire(strip_path(corners)).makePipeShell([rect], True, True)
    return solid.removeSplitter().Solids[0] if refine else solid


def strip_pipe_body(doc, corners, refine, name="Trace"):
    """thin_strip as a PartDesign Body named name in doc: a Pipe of a section sketch along a path sketch."""
    import Sketcher  # noqa: F401 - registers Sketcher::SketchObject
    import PartDesign  # noqa: F401 - registers PartDesign::AdditivePipe

    body = doc.addObject("PartDesign::Body", name)
    path = body.newObject("Sketcher::SketchObject", name + "Path")
    edges = strip_path(corners)
    for edge in edges:
        if isinstance(edge.Curve, Part.Line):
            path.addGeometry(Part.LineSegment(edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)))
        else:
            path.addGeometry(Part.ArcOfCircle(edge.Curve, edge.FirstParameter, edge.LastParameter))
    section = body.newObject("Sketcher::SketchObject", name + "Section")
    section.Placement = App.Placement(V(-10, 14, 0), App.Rotation(V(1, 0, 0), 90))
    corners_2d = [V(-0.875, -0.0175, 0), V(0.875, -0.0175, 0), V(0.875, 0.0175, 0), V(-0.875, 0.0175, 0)]
    for p, q in zip(corners_2d, corners_2d[1:] + corners_2d[:1]):
        section.addGeometry(Part.LineSegment(p, q))
    pipe = body.newObject("PartDesign::AdditivePipe", name + "Pipe")
    pipe.Profile = section
    pipe.Spine = (path, [f"Edge{k}" for k in range(1, len(edges) + 1)])
    pipe.Mode = "Frenet"
    pipe.Refine = refine
    doc.recompute()
    return body


def plain_pipe_coil(turns):
    """A 2 x 4 rectangle piped (makePipeShell, Frenet) along Part.makeHelix of pitch 6, r 20."""
    helix = Part.Wire(Part.makeHelix(6, 6 * turns, 20))
    edge = helix.Edges[0]
    p0, t = edge.valueAt(edge.FirstParameter), edge.tangentAt(edge.FirstParameter).normalize()
    u = V(1, 0, 0) - t * t.x
    u.normalize()
    w = t.cross(u)
    rect = Part.makePolygon([p0 + u * x + w * y for x, y in ((-1, -2), (1, -2), (1, 2), (-1, 2), (-1, -2))])
    return helix.makePipeShell([rect], True, True)


def racetrack(leg=30.0, r=10.0, w=4.0, h=2.0):
    """A closed racetrack pipe (makePipeShell, Frenet): along +x at y = -r for leg, a half circle about (leg, 0), back
    along -x at y = r and a half circle about the origin; a w x h section (w across the path in the plane z = 0)."""
    path = Part.Wire(
        [
            Part.makeLine(V(0, -r, 0), V(leg, -r, 0)),
            Part.Edge(Part.ArcOfCircle(Part.Circle(V(leg, 0, 0), V(0, 0, 1), r), -math.pi / 2, math.pi / 2)),
            Part.makeLine(V(leg, r, 0), V(0, r, 0)),
            Part.Edge(Part.ArcOfCircle(Part.Circle(V(0, 0, 0), V(0, 0, 1), r), math.pi / 2, 3 * math.pi / 2)),
        ]
    )
    corners = ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2), (-w / 2, -h / 2))
    return path.makePipeShell([Part.makePolygon([V(0, -r + y, z) for y, z in corners])], True, True).Solids[0]


def coil_with_leads(turns=3, pitch=20.0, radius=32.0, wire=5.0, bend=15.0, lead=40.0):
    """A round wire piped (makePipeShell, Frenet) along a helix about z with a lead at each end: a quarter circle in
    the plane of the helix's tangent and normal that turns the path straight out, then a straight line, as a Part
    Sweep along a Helix and two lead sketches makes it. The joint of one bend and the helix comes out a B-spline."""
    helix = Part.makeHelix(pitch, pitch * turns, radius)
    e0, e1 = helix.Edges[0], helix.Edges[-1]
    leads = []
    for edge, at, sign in ((e0, e0.FirstParameter, -1), (e1, e1.LastParameter, 1)):
        p, t = edge.valueAt(at), edge.tangentAt(at).normalize()
        n = V(p.x, p.y, 0).normalize()  # outward, away from the axis
        c = p + n * bend
        knee = c + t * (sign * bend)
        mid = c + (t * sign - n) * (bend * math.sqrt(0.5))
        far = knee + n * lead
        leads.append((Part.Arc(p, mid, knee).toShape(), Part.makeLine(knee, far)))
    (arc_in, line_in), (arc_out, line_out) = leads
    path = Part.Wire([line_in.reversed(), arc_in.reversed(), *helix.Edges, arc_out, line_out])
    start = path.Edges[0]
    p0, t0 = start.valueAt(start.FirstParameter), start.tangentAt(start.FirstParameter)
    profile = Part.Wire(Part.makeCircle(wire, p0, t0))
    return path.makePipeShell([profile], True, True).Solids[0]


def end_faces(solid):
    """(start, end) face names: the planar faces, the one nearer the origin first."""
    flat = [(f.CenterOfMass.Length, k) for k, f in enumerate(solid.Faces, 1) if isinstance(f.Surface, Part.Plane)]
    return tuple(f"Face{k}" for _, k in sorted(flat))


class HelixAndChainTest(unittest.TestCase):
    def assertHelix(self, sweep, angle, advance):
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(len(sweep.pieces), 1)
        piece = sweep.pieces[0]
        self.assertAlmostEqual(piece.angle, angle, places=4)
        self.assertAlmostEqual(piece.advance, advance, places=5)
        self.assertAlmostEqual(abs(piece.axis[2]), 1, places=6)  # along the helix axis z
        self.assertAlmostEqual(math.hypot(piece.origin[0], piece.origin[1]), 0, places=5)  # on it
        return piece

    def assertScrewsOnto(self, sweep, solid):
        """Each piece's screw motion maps its start section onto the next; the last one lands on the end face."""
        face = sweep.face.copy()
        for piece in sweep.pieces:
            face.rotate(V(*piece.origin), V(*piece.axis), piece.angle)
            face.translate(V(*piece.axis) * piece.advance)
        end = solid.getElement(sweep.end)
        self.assertLess(face.CenterOfMass.distanceToPoint(end.CenterOfMass), 1e-5)

    def test_helix_strand_is_a_helix(self):
        strand = helix_pipe(10, 15, 1.2, ("circle", 0.45))
        start, _ = end_faces(strand)
        sweep = sweeps.recognise(strand, start_face=start)
        piece = self.assertHelix(sweep, 540, 15)
        self.assertGreater(piece.axis[2], 0)  # right-handed: turns positively about +z while it rises
        self.assertFalse(sweep.rebuild)  # a Frenet pipe's seam follows the screw
        self.assertScrewsOnto(sweep, strand)

    def test_left_handed_helix(self):
        strand = helix_pipe(10, 15, 1.2, ("circle", 0.45), left=True)
        start, _ = end_faces(strand)
        sweep = sweeps.recognise(strand, start_face=start)
        self.assertIsInstance(sweep, sweeps.Sweep)
        piece = sweep.pieces[0]
        self.assertAlmostEqual(piece.angle, 540, places=4)
        self.assertAlmostEqual(piece.axis[2], -1, places=6)  # a positive turn about -z
        self.assertAlmostEqual(piece.advance, -15, places=5)  # the rise is along -axis
        self.assertScrewsOnto(sweep, strand)

    def test_whole_turn_coil_is_a_helix(self):
        coil = helix_pipe(6, 6, 20, ("rect", 2, 4))
        start, _ = end_faces(coil)
        sweep = sweeps.recognise(coil, start_face=start)
        self.assertHelix(sweep, 360, 6)
        self.assertScrewsOnto(sweep, coil)
        self.assertAlmostEqual(sweeps.recognise(coil).pieces[0].angle, 360, places=4)  # without a start face

    def test_bent_busbar_is_a_chain(self):
        path = Part.Wire(
            [
                Part.makeLine(V(0, 0, 0), V(30, 0, 0)),
                Part.Edge(Part.ArcOfCircle(Part.Circle(V(30, 20, 0), V(0, 0, 1), 20), -math.pi / 2, 0)),
                Part.makeLine(V(50, 20, 0), V(50, 50, 0)),
            ]
        )
        profile = Part.makePolygon([V(0, y, z) for y, z in ((-5, -2), (5, -2), (5, 2), (-5, 2), (-5, -2))])
        bar = path.makePipeShell([profile], True, True)
        start = face_name(bar, lambda c: abs(c.x) < 1e-9)
        sweep = sweeps.recognise(bar, start_face=start)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(sweep.end, face_name(bar, lambda c: abs(c.y - 50) < 1e-9))
        self.assertFalse(sweep.rebuild)
        first, arc, last = sweep.pieces
        self.assertEqual((first.angle, last.angle), (0, 0))
        self.assertAlmostEqual(first.advance, 30)
        self.assertAlmostEqual(last.advance, 30)
        for p, q in zip(first.axis + last.axis, (1, 0, 0, 0, 1, 0)):
            self.assertAlmostEqual(p, q, places=6)
        self.assertAlmostEqual(arc.angle, 90, places=6)
        self.assertEqual(arc.advance, 0.0)
        for p, q in zip(arc.origin, (30, 20, 0)):
            self.assertAlmostEqual(p, q, places=6)
        self.assertScrewsOnto(sweep, bar)
        both = sweeps.recognise(bar)  # without a start face: the same chain, from either end
        self.assertEqual(len(both.pieces), 3)

    def test_coil_with_leads_from_either_end(self):
        coil = coil_with_leads()
        self.assertTrue(any(isinstance(e.Curve, Part.BSplineCurve) and e.isClosed() for e in coil.Edges))
        ends = [k for k, f in enumerate(coil.Faces, 1) if isinstance(f.Surface, Part.Plane)]
        self.assertEqual(len(ends), 2)
        for k in ends:
            with self.subTest(start=f"Face{k}"):
                sweep = sweeps.recognise(coil, start_face=f"Face{k}")
                self.assertIsInstance(sweep, sweeps.Sweep)  # the joint's B-spline circle once refused one end
                self.assertEqual([round(p.angle) for p in sweep.pieces], [0, 90, 1080, 90, 0])
                self.assertAlmostEqual(sweep.pieces[2].advance, 60, places=4)

    def test_spline_path_is_refused(self):
        spline = Part.BSplineCurve()
        spline.interpolate([V(0, 0, 0), V(10, 5, 0), V(20, 0, 5), V(30, 8, 3)])
        edge = spline.toShape()
        circle = Part.Wire(Part.makeCircle(1, edge.valueAt(edge.FirstParameter), edge.tangentAt(edge.FirstParameter)))
        bent = Part.Wire(edge).makePipeShell([circle], True, True)
        self.assertEqual(sweeps.recognise(bent), "its path is not made of straight, arc and helical pieces")

    def test_non_frenet_strand(self):
        """A round strand along a helix in PartDesign's Standard mode: its side surface follows the screw but its seam
        twists, so the solid is exported rebuilt."""
        strand = helix_pipe(10, 15, 1.2, ("circle", 0.45), frenet=False)
        start, _ = end_faces(strand)
        sweep = sweeps.recognise(strand, start_face=start)
        self.assertHelix(sweep, 540, 15)
        self.assertTrue(sweep.rebuild)

    def test_twisting_rectangle_is_refused(self):
        coil = helix_pipe(6, 6, 20, ("rect", 2, 4), frenet=False)
        self.assertEqual(sweeps.recognise(coil), "the profile twists along the path; make the pipe with Frenet mode")

    def test_loft_is_still_refused(self):
        def square(z, turn):
            c, s = math.cos(turn), math.sin(turn)
            corners = ((-5, -5), (5, -5), (5, 5), (-5, 5), (-5, -5))
            return Part.makePolygon([V(c * x - s * y, s * x + c * y, z) for x, y in corners])

        twisted = Part.makeLoft([square(0, 0), square(10, math.pi / 4)], True, True)  # equal ends, a screw apart
        self.assertIsInstance(sweeps.recognise(twisted), str)

    def test_ten_turn_plain_pipe_coil_is_a_helix(self):
        """A 10-turn makePipeShell coil: its B-spline side faces lie about 5e-4 off the fitted helix, within
        FOLLOW_TOL x size, not the straight and revolved tolerance."""
        coil = plain_pipe_coil(10)
        sweep = sweeps.recognise(coil)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(len(sweep.pieces), 1)
        self.assertAlmostEqual(sweep.pieces[0].angle, 3600, places=2)
        self.assertAlmostEqual(abs(sweep.pieces[0].advance), 60, places=3)

    def test_plain_pipe_helix_is_a_helix(self):
        """A Part workbench pipe (makePipeShell, Frenet) along Part.makeHelix: its volume is a few 1e-6 off the fitted
        helix's, within the helical tolerance."""
        helix = Part.Wire(Part.makeHelix(6, 6, 20))
        edge = helix.Edges[0]
        p0, t = edge.valueAt(edge.FirstParameter), edge.tangentAt(edge.FirstParameter).normalize()
        u = V(1, 0, 0) - t * t.x
        u.normalize()
        w = t.cross(u)
        rect = Part.makePolygon([p0 + u * x + w * y for x, y in ((-1, -2), (1, -2), (1, 2), (-1, 2), (-1, -2))])
        coil = helix.makePipeShell([rect], True, True)
        with mock.patch.object(sweeps, "HELIX_VOLUME", 1e-6):  # the straight and revolved tolerance refuses it
            self.assertEqual(sweeps.recognise(coil), "its volume is not the section face swept to the end face")
        sweep = sweeps.recognise(coil)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertAlmostEqual(sweep.pieces[0].angle, 360, places=3)
        self.assertAlmostEqual(abs(sweep.pieces[0].advance), 6, places=4)

    def test_padded_bent_busbar_is_a_chain(self):
        bar = padded_busbar()
        start = face_name(bar, lambda c: abs(c.x) < 1e-9)
        for sweep in (sweeps.recognise(bar, start_face=start), sweeps.recognise(bar)):
            self.assertIsInstance(sweep, sweeps.Sweep)
            first, arc, last = sweep.pieces
            self.assertEqual((first.angle, last.angle), (0, 0))
            self.assertAlmostEqual(first.advance, 30)
            self.assertAlmostEqual(last.advance, 30)
            self.assertAlmostEqual(arc.angle, 90, places=6)
            self.assertEqual(arc.advance, 0.0)
            self.assertAlmostEqual(math.hypot(arc.origin[0] - 30, arc.origin[1] - 20), 0, places=6)
        sweep = sweeps.recognise(bar, start_face=start)
        self.assertEqual(sweep.end, face_name(bar, lambda c: abs(c.y - 50) < 1e-9))
        self.assertScrewsOnto(sweep, bar)

    def test_refined_thin_strip_is_a_chain(self):
        """A PCB trace with Refine on: its top and bottom are one face each along the whole path. An L, a U and two
        turns are walked through them, from the end face of the lead."""
        for corners in (1, 2, 8):
            with self.subTest(corners=corners):
                strip = thin_strip(corners)
                self.assertEqual(len(strip.Faces), 4 * corners + 6)  # 2 walls per piece, top, bottom and 2 ends
                sweep = sweeps.recognise(strip, start_face=face_name(strip, lambda c: abs(c.y - 14) < 1e-9))
                self.assertIsInstance(sweep, sweeps.Sweep)
                self.assertTrue(sweep.spanning)
                self.assertEqual(len(sweep.pieces), 2 * corners + 1)
                self.assertEqual([round(p.angle, 6) for p in sweep.pieces], [0, *[90, 0] * corners])
                self.assertScrewsOnto(sweep, strip)

    def test_thin_strip_with_a_face_per_piece_is_not_spanning(self):
        strip = thin_strip(2, refine=False)
        sweep = sweeps.recognise(strip, start_face=face_name(strip, lambda c: abs(c.y - 14) < 1e-9))
        self.assertEqual(len(sweep.pieces), 5)
        self.assertFalse(sweep.spanning)

    def test_whole_turn_back_onto_the_section_counts_as_no_turn(self):
        """An arc is tried as a whole turn, which brings a vertex of the current section back onto it: the fraction 1
        of the turn, or 0. Whichever _phase returns (here always 1), the arc's walls are held whole."""
        phase = sweeps._phase

        def back_round(p, piece, start, tol):
            s = phase(p, piece, start, tol)
            return 1.0 if s is not None and s < 1e-9 and piece.angle == 360 else s

        strip = thin_strip(2)
        with mock.patch.object(sweeps, "_phase", back_round):
            sweep = sweeps.recognise(strip, start_face=face_name(strip, lambda c: abs(c.y - 14) < 1e-9))
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(len(sweep.pieces), 5)

    def test_padded_bent_busbar_start_face_top_is_straight(self):
        bar = padded_busbar()
        top = face_name(bar, lambda c: abs(c.z - 4) < 1e-9)
        sweep = sweeps.recognise(bar, start_face=top)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertEqual(len(sweep.pieces), 1)
        self.assertEqual(sweep.pieces[0].angle, 0)
        self.assertAlmostEqual(sweep.pieces[0].advance, 4)

    def test_racetrack_is_a_closed_chain(self):
        """A racetrack coil turn: lines of 30 and half circles of r 10 piped with a 4 x 2 section, no end faces. It is
        cut at a joint and walked back round to it."""
        track = racetrack()
        sweep = sweeps.recognise(track)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertTrue(sweep.closed)
        self.assertEqual((sweep.profile, sweep.end), (None, None))
        self.assertEqual(len(sweep.pieces), 4)
        self.assertEqual(sorted(round(p.advance, 6) for p in sweep.pieces), [0, 0, 30, 30])
        self.assertEqual(sorted(round(p.angle, 6) for p in sweep.pieces), [0, 0, 180, 180])
        self.assertAlmostEqual(sweep.face.Area, 8, places=6)
        face = sweep.face.copy()  # the pieces take the section once round, back onto itself
        for piece in sweep.pieces:
            face.rotate(V(*piece.origin), V(*piece.axis), piece.angle)
            face.translate(V(*piece.axis) * piece.advance)
        self.assertLess(face.CenterOfMass.distanceToPoint(sweep.face.CenterOfMass), 1e-6)

    def test_holed_tells_a_body_with_a_hole_through_it(self):
        tube = Part.makeCylinder(5, 20).cut(Part.makeCylinder(3, 20))
        hollow = Part.makeTorus(20, 3).cut(Part.makeTorus(20, 2))  # a closed ring of a pipe section: two shells
        for solid in (tube, Part.makeTorus(20, 3), hollow, racetrack()):
            self.assertTrue(sweeps.holed(solid))
        for solid in (Part.makeBox(10, 4, 40), Part.makeCylinder(3, 20), helix_pipe(5, 20, 10, ("circle", 1))):
            self.assertFalse(sweeps.holed(solid))

    def test_crossings_finds_an_orbit_that_only_just_passes_the_plane(self):
        """A point turning about Z at radius 10 passes the plane x = 10 cos(0.01) twice, 0.02 radians apart."""
        piece = sweeps.Piece((0, 0, 0), (0, 0, 1), 90.0, 0.0)
        c, n = V(10 * math.cos(0.01), 0, 0), V(1, 0, 0)
        at = 0.4  # radians: p is turned this far past x = 10
        p = V(10 * math.cos(at), 10 * math.sin(at), 0)
        found = [s * math.pi / 2 for s in sweeps._crossings(p, piece, c, n, 5)]
        self.assertEqual(len(found), 2)
        self.assertAlmostEqual(found[0], at - 0.01)
        self.assertAlmostEqual(found[1], at + 0.01)

    def test_crossings_put_the_point_back_on_the_plane(self):
        o, d = V(3, -2, 1), V(1, 2, 2).normalize()
        c, n = V(9, 4, 2), V(2, -1, 3).normalize()
        p = V(-1, 5, 8)
        for angle, advance, count in ((350.0, 0.0, 2), (360.0, 0.0, 2), (350.0, 4.0, 2)):  # turns and a helix
            piece = sweeps.Piece(tuple(o), tuple(d), angle, advance)
            found = sweeps._crossings(p, piece, c, n, 1000)
            self.assertEqual(len(found), count)
            self.assertEqual(found, sorted(found))
            for s in found:
                self.assertAlmostEqual(n.dot(sweeps._move(p, piece, -s) - c), 0, places=9)
            self.assertEqual(sweeps._crossings(p, piece, c + V(0, 0, 50), n, 1000), [])  # the plane is out of reach
            self.assertEqual(sweeps._crossings(p, piece, c, n, 0.01), [])  # it passes far from c

    def test_a_face_box_is_measured_once_for_every_tolerance(self):
        face, calls = Part.makeBox(1, 2, 3).Faces[0], []

        class Counted:
            def hashCode(self):
                return face.hashCode()

            def isSame(self, other):
                return self is other

            def optimalBoundingBox(self, *args):
                calls.append(args)
                return face.optimalBoundingBox(*args)

        sweeps._forget()
        self.addCleanup(sweeps._forget)
        counted = Counted()
        wide, narrow = sweeps._box(counted, 0.5), sweeps._box(counted, 0.1)
        self.assertEqual(len(calls), 1)
        self.assertAlmostEqual(wide.ZLength, 4)
        self.assertAlmostEqual(narrow.ZLength, 3.2)
        self.assertIs(sweeps._box(counted, 0.5), wide)

    def test_stage_1_and_2_sweeps_do_not_rebuild(self):
        for solid in (Part.makeBox(10, 4, 40), Part.makeCylinder(0.45, 20), Part.makeTorus(20, 3)):
            self.assertFalse(sweeps.recognise(solid).rebuild)


def _at(shapes, kind, coords):
    """The kindN of shape whose centre passes every x=, y=, z= of coords."""
    shape, items = shapes
    for k, e in enumerate(items, 1):
        c = e.Point if kind == "Vertex" else e.CenterOfMass
        if all(abs(getattr(c, axis) - value) < 1e-9 for axis, value in coords.items()):
            return f"{kind}{k}"
    raise AssertionError(f"no {kind} at {coords}")


def face_at(shape, **coords):
    return _at((shape, shape.Faces), "Face", coords)


def edge_at(shape, **coords):
    return _at((shape, shape.Edges), "Edge", coords)


def vertex_at(shape, x, y, z):
    return _at((shape, shape.Vertexes), "Vertex", {"x": x, "y": y, "z": z})


class SectionNamesTest(unittest.TestCase):
    def test_section_names_of_a_bar(self):
        bar = Part.makeBox(10, 4, 100)
        found = sweeps.recognise_body(bar, [face_at(bar, z=0)])
        ((start, end),) = sweeps.section_names(bar, found)
        self.assertEqual((start, end), (face_at(bar, z=0), face_at(bar, z=100)))

    def test_section_names_of_two_bars(self):
        two = Part.makeCompound([Part.makeBox(10, 4, 100), Part.makeBox(10, 4, 100, App.Vector(20, 0, 0))])
        names = sweeps.section_names(two, sweeps.recognise_body(two))
        self.assertEqual(len(names), 2)
        self.assertGreater(two.getElement(names[1][0]).CenterOfMass.x, 15)  # the second solid's own face

    def test_section_names_of_a_ring_are_none(self):
        ring = Part.makeTorus(20, 3)
        self.assertEqual(sweeps.section_names(ring, sweeps.recognise_body(ring)), [(None, None)])

    def test_on_face(self):
        bar = Part.makeBox(10, 4, 100)
        start = face_at(bar, z=0)
        self.assertTrue(sweeps.on_face(bar, start, start))
        self.assertTrue(sweeps.on_face(bar, start, edge_at(bar, z=0, y=0)))
        self.assertTrue(sweeps.on_face(bar, start, vertex_at(bar, 0, 0, 0)))
        self.assertFalse(sweeps.on_face(bar, start, edge_at(bar, z=100, y=0)))
        self.assertFalse(sweeps.on_face(bar, start, face_at(bar, y=0)))


if __name__ == "__main__":
    unittest.main()
