"""2D mesher tests. Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_mesher2d.py"""

import json
import math
import os
import stat
import subprocess
import sys
import tempfile
import unittest

import gmsh
from pytest import approx

from emsolution import meshcommon, objects, skinring

from .test_mesher import air_grading, band_edge, facets, simplices, write_line, write_point, skin, depth_edge
from .test_mesher import assert_like_today
from .meshreport import report

MESHER2D = os.path.join(os.path.dirname(__file__), "..", "..", "freecad_addon", "emsolution", "mesher2d.py")


def write_rects(path, rects, plane="XY"):
    """One BREP holding rectangles (x, y, dx, dy) in the XY plane, or turned into the ZX plane (y = 0)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        tags = [gmsh.model.occ.addRectangle(x, y, 0, dx, dy) for x, y, dx, dy in rects]
        if plane == "ZX":
            gmsh.model.occ.rotate([(2, t) for t in tags], 0, 0, 0, 1, 0, 0, math.pi / 2)  # (x, y, 0) -> (x, 0, y)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_box(path):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_polygons(path, loops):
    """One BREP holding one plane face in z = 0 bounded by the point loops (first = outer, rest = holes)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        curve_loops = []
        for pts in loops:
            tags = [gmsh.model.occ.addPoint(x, y, 0) for x, y in pts]
            lines = [gmsh.model.occ.addLine(tags[k], tags[(k + 1) % len(tags)]) for k in range(len(tags))]
            curve_loops.append(gmsh.model.occ.addCurveLoop(lines))
        gmsh.model.occ.addPlaneSurface(curve_loops)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_faces(path, polygons):
    """One BREP holding one plane face in z = 0 per point loop (no holes)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for pts in polygons:
            tags = [gmsh.model.occ.addPoint(x, y, 0) for x, y in pts]
            lines = [gmsh.model.occ.addLine(tags[k], tags[(k + 1) % len(tags)]) for k in range(len(tags))]
            gmsh.model.occ.addPlaneSurface([gmsh.model.occ.addCurveLoop(lines)])
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def add_sector(inner, outer, a0=0.0, a1=360.0):
    """OCC face(s) of the ring (a disc when inner is 0) between the radii from angle a0 to a1 (degrees; under 180
    apart unless a full turn). Gmsh must be initialized."""
    occ = gmsh.model.occ
    face = [(2, occ.addDisk(0, 0, 0, outer, outer))]
    if inner:
        face = occ.cut(face, [(2, occ.addDisk(0, 0, 0, inner, inner))])[0]
    if a1 - a0 < 360:
        far = 4 * outer
        rays = [math.radians(a) for a in (a0, (a0 + a1) / 2, a1)]
        pts = [occ.addPoint(0, 0, 0)] + [occ.addPoint(far * math.cos(a), far * math.sin(a), 0) for a in rays]
        wedge = occ.addPlaneSurface([occ.addCurveLoop([occ.addLine(pts[k], pts[(k + 1) % 4]) for k in range(4)])])
        face = occ.intersect(face, [(2, wedge)])[0]
    return face


def write_sectors(path, *sectors):
    """One BREP holding the faces add_sector(*s) for each s."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for s in sectors:
            add_sector(*s)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_disks(path, *disks):
    """One BREP holding the discs (x, y, r)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for x, y, r in disks:
            gmsh.model.occ.addDisk(x, y, 0, r, r)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_arc(path, r, a0, a1):
    """A circle arc about the origin in z = 0 from angle a0 to a1 (degrees)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addCircle(0, 0, 0, r, angle1=math.radians(a0), angle2=math.radians(a1))
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def turn_over(path, centre=None):
    """Rewrite the BREP at path with its faces turned over: half a turn about the line through centre (default: the
    middle of their box) along X for faces in z = 0, along Z for faces in y = 0. Each normal then points the other
    way, as for a face drawn clockwise."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        faces = gmsh.model.occ.importShapes(path)
        gmsh.model.occ.synchronize()
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
        cx, cy, cz = centre or ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)
        axis = (0, 0, 1) if y1 - y0 < 1e-9 else (1, 0, 0)
        gmsh.model.occ.rotate(faces, cx, cy, cz, *axis, math.pi)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def clockwise(path, normal):
    """The 2D elements of a mesh file that are not counterclockwise seen from normal: a corner whose two edges turn
    the other way, or not at all."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        xyz = {int(t): coords[3 * k : 3 * k + 3] for k, t in enumerate(tags)}
        bad = 0
        for typ in gmsh.model.mesh.getElementTypes(2):
            corners = gmsh.model.mesh.getElementProperties(typ)[5]
            etags, enodes = gmsh.model.mesh.getElementsByType(typ)
            per = len(enodes) // len(etags)
            for k in range(len(etags)):
                p = [xyz[int(n)] for n in enodes[k * per : k * per + corners]]
                turns = [
                    sum(c * w for c, w in zip(_turn(p[i - 1], p[i], p[(i + 1) % corners]), normal))
                    for i in range(corners)
                ]
                bad += min(turns) <= 0
    finally:
        gmsh.finalize()
    return bad


def _turn(a, b, c):
    """(b - a) x (c - b)."""
    u = [b[i] - a[i] for i in range(3)]
    v = [c[i] - b[i] for i in range(3)]
    return u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]


def read_nodes(path):
    """{node tag: (x, y, z)} of a mesh file."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        tags, coords = gmsh.model.mesh.getNodes()[:2]
    finally:
        gmsh.finalize()
    return {int(t): tuple(coords[3 * k : 3 * k + 3]) for k, t in enumerate(tags)}


def polygon(points, cuts=()):
    """A skinring outline loop of lines through the points (the body on its left); the lines from points[k] for k in
    cuts are cuts."""
    n = len(points)
    return [skinring.Seg("line", points[k], points[(k + 1) % n], layer=k not in cuts) for k in range(n)]


def rounded(w, h, r):
    """A skinring outline loop: the rectangle w x h about the origin with its corners rounded to radius r."""
    a, b = w / 2, h / 2
    pts = [(a - r, -b), (a, -b + r), (a, b - r), (a - r, b), (-a + r, b), (-a, b - r), (-a, -b + r), (-a + r, -b)]
    centres = [(a - r, -b + r), None, (a - r, b - r), None, (-a + r, b - r), None, (-a + r, -b + r), None]
    return [
        skinring.Seg("arc", pts[k], pts[(k + 1) % 8], c) if c else skinring.Seg("line", pts[k], pts[(k + 1) % 8])
        for k, c in enumerate(centres)
    ]


def to_plane(p, plane):
    """A point (u, v) of a plane drawing in 3D: (u, v, 0), or in the ZX plane (v, 0, u), as the job writer maps a ZX
    Study's (z, x) (validation._plane_maps), so that counter-clockwise turns about +Y."""
    return (p[1], 0.0, p[0]) if plane == "ZX" else (p[0], p[1], 0.0)


def _add_seg(seg, plane, start=None, end=None):
    """An OCC line or arc (under 180 degrees) of a skinring Seg, from the points start and end when given."""
    occ = gmsh.model.occ
    a = start or occ.addPoint(*to_plane(seg.start, plane))
    b = end or occ.addPoint(*to_plane(seg.end, plane))
    if seg.kind == "line":
        return occ.addLine(a, b)
    return occ.addCircleArc(a, occ.addPoint(*to_plane(seg.centre, plane)), b)


def write_outline(path, loops, plane="XY"):
    """One BREP holding the plane face bounded by the skinring outline loops (the first the outer one)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        faces = []
        for loop in loops:
            pts = [occ.addPoint(*to_plane(s.start, plane)) for s in loop]
            curves = [_add_seg(s, plane, pts[k], pts[(k + 1) % len(loop)]) for k, s in enumerate(loop)]
            faces.append((2, occ.addPlaneSurface([occ.addCurveLoop(curves)])))
        if len(faces) > 1:  # a hole drawn clockwise is not cut out by addPlaneSurface: cut it
            occ.cut(faces[:1], faces[1:])
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_ring(path, ring, plane="XY"):
    """The BREP of a skinring Ring as the job writer makes it: its inset curves, then its end lines, sharing no
    vertices."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for seg in ring.inner:
            _add_seg(seg, plane)
        for a, b in ring.ends:
            _add_seg(skinring.Seg("line", a, b), plane)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


# the round wire's elements in the quad job of Mesher2DTest.quad_job on main before the ring (b530edb, 2026-12-04)
WIRE_COUNTS = {"Quadrilateral 4": 252, "Triangle 3": 95}


def square_lines(x=0.0, y=0.0, w=1.0, h=1.0):
    """Bottom, right, top, left edges of a rectangle in z = 0 as point pairs."""
    c = [(x, y, 0), (x + w, y, 0), (x + w, y + h, 0), (x, y + h, 0)]
    return [(c[k], c[(k + 1) % 4]) for k in range(4)]


class Mesher2DTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.mkdir(os.path.join(self.dir, "geometry"))

    def tearDown(self):
        self.tmp.cleanup()

    def geo(self, name):
        return os.path.join(self.dir, "geometry", name)

    def body(self, id_, name, file, size=0.5):
        return {"mat_id": id_, "name": name, "file": "geometry/" + file, "size": size}

    def run_job(
        self,
        bodies,
        sizes=(),
        options=None,
        mesh_file=None,
        transfinite=None,
        recombine=None,
        air=None,
        extra=None,
        patch=None,
    ):
        job = {
            "dimension": "2D",
            "model_name": "Model",
            "mesh_file": mesh_file or os.path.join(self.dir, "pre_geom2D.msh"),
            "bodies": list(bodies),
            "sizes": list(sizes),
        }
        if options is not None:
            job["options"] = options
        if transfinite is not None:
            job["transfinite"] = transfinite
        if recombine is not None:
            job["recombine"] = list(recombine)
        if air is not None:
            job["air"] = air
        job.update(extra or {})  # e.g. the slide keys
        path = os.path.join(self.dir, "job.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(job, fh)
        cmd = [sys.executable, MESHER2D, path]
        if patch:  # code run in the mesher process before it meshes, e.g. to replace a check
            folder = os.path.dirname(os.path.abspath(MESHER2D))
            code = (
                f"import runpy, sys; sys.path.insert(0, {folder!r}); import meshcommon; {patch}; "
                f"sys.argv = {cmd[1:]!r}; runpy.run_path({MESHER2D!r}, run_name='__main__')"
            )
            cmd = [sys.executable, "-c", code]
        return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")

    def open_msh(self):
        gmsh.initialize()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
        self.addCleanup(gmsh.finalize)

    def triangles(self, group):
        ents = gmsh.model.getEntitiesForPhysicalGroup(2, group)
        return sum(len(gmsh.model.mesh.getElements(2, e)[1][0]) for e in ents)

    def last_error(self, r):
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertTrue(last.startswith("ERROR:"), last)
        return last

    def edge_item(self, name, lines, n, distribution="Uniform", coef=1.0):
        """Write each (p, q) line as geometry/<name>_<k>.brep; returns the job's Transfinite Edges entry."""
        files = []
        for k, (p, q) in enumerate(lines, 1):
            write_line(self.geo(f"{name}_{k}.brep"), p, q)
            files.append(f"geometry/{name}_{k}.brep")
        return {"name": name, "nodes": n + 1, "distribution": distribution, "coef": coef, "files": files}

    def corner_files(self, name, points):
        files = []
        for k, p in enumerate(points, 1):
            write_point(self.geo(f"{name}_{k}.brep"), p)
            files.append(f"geometry/{name}_{k}.brep")
        return files

    def element_counts(self, group, dim=2):
        """{element name: count} in a physical group of the open mesh."""
        out = {}
        for e in gmsh.model.getEntitiesForPhysicalGroup(dim, group):
            types, tags = gmsh.model.mesh.getElements(dim, e)[:2]
            for t, ts in zip(types, tags):
                name = gmsh.model.mesh.getElementProperties(t)[0]
                out[name] = out.get(name, 0) + len(ts)
        return out

    def test_two_touching_squares_get_ids_names_triangles_and_shared_nodes(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 1)])
        r = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep"), self.body(2, "Air_Sq001", "vol_2.brep")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "mesh.unv")))
        self.open_msh()
        groups = {t: gmsh.model.getPhysicalName(2, t) for _, t in gmsh.model.getPhysicalGroups(2)}
        self.assertEqual(groups, {1: "Copper_Sq", 2: "Air_Sq001"})
        self.assertEqual(list(gmsh.model.mesh.getElementTypes(2)), [2], "only 3-node triangles")
        nodes1 = set(gmsh.model.mesh.getNodesForPhysicalGroup(2, 1)[0])
        nodes2 = set(gmsh.model.mesh.getNodesForPhysicalGroup(2, 2)[0])
        self.assertTrue(nodes1 & nodes2, "no shared nodes on the common edge")

    def test_body_of_several_faces_is_one_group(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1), (1, 0, 1, 1)])  # one body, two touching faces
        r = self.run_job([self.body(1, "Two_Part", "vol_1.brep")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(gmsh.model.getPhysicalName(2, 1), "Two_Part")
        self.assertEqual(len(gmsh.model.getEntitiesForPhysicalGroup(2, 1)), 2)

    def test_smaller_size_gives_denser_mesh(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 1)])
        r = self.run_job(
            [self.body(1, "Fine_Sq", "vol_1.brep", size=0.05), self.body(2, "Coarse_Sq", "vol_2.brep", size=0.5)]
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertGreater(self.triangles(1), 10 * self.triangles(2))

    def mesh_square_with_size(self, make=None, size=0.05):
        """Mesh a unit square at size 0.5, plus one size item from geometry/size_1_1.brep when make(path) writes it.
        Returns the node coordinates as (x, y, z) tuples."""
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        sizes = []
        if make:
            make(self.geo("size_1_1.brep"))
            sizes = [{"name": "Fine", "size": size, "files": ["geometry/size_1_1.brep"]}]
        r = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")], sizes=sizes)
        self.assertEqual(r.returncode, 0, r.stderr)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
            c = gmsh.model.mesh.getNodes()[1]
        finally:
            gmsh.finalize()
        return [tuple(c[i : i + 3]) for i in range(0, len(c), 3)]

    def refine(self, files=(), whole=(), fine=0.05, coarse=0.5, growth=0.3, fine_distance=0.0, limit_to=()):
        return {
            "name": "Near",
            "files": ["geometry/" + f for f in files],
            "whole": list(whole),
            "fine": fine,
            "fine_distance": fine_distance,
            "coarse": coarse,
            "growth": growth,
            "limit_to": list(limit_to),
        }

    def refined_nodes(self, entry, rects=((0, 0, 1, 1),), transfinite=None):
        """Mesh the rectangles (one body each, size 0.5) with one refine entry; returns the node coordinates."""
        bodies = []
        for k, rect in enumerate(rects, 1):
            write_rects(self.geo(f"vol_{k}.brep"), [rect])
            bodies.append(self.body(k, f"Sq{k}", f"vol_{k}.brep"))
        r = self.run_job(bodies, transfinite=transfinite, extra={"refine": [entry]})
        self.assertEqual(r.returncode, 0, r.stderr)
        return list(read_nodes(os.path.join(self.dir, "pre_geom2D.msh")).values())

    def test_refine_near_a_curve_grades_away_from_it_2d(self):
        write_line(self.geo("refine_1_1_1.brep"), (0, 0, 0), (1, 0, 0))
        nodes = self.refined_nodes(self.refine(["refine_1_1_1.brep"]))
        near = sum(y < 0.1 for x, y, z in nodes)
        far = sum(y > 0.9 for x, y, z in nodes)
        self.assertGreater(near, 5 * max(far, 1), (near, far))

    def test_refine_near_a_vertex_2d(self):
        write_point(self.geo("refine_1_1_1.brep"), (0, 0, 0))
        # a fine layer of 0.1: with none, only about 8 nodes fit within 0.1 of the corner however fine it is (growth 0.3)
        nodes = self.refined_nodes(self.refine(["refine_1_1_1.brep"], fine=0.02, fine_distance=0.1))
        self.assertGreaterEqual(sum(math.hypot(x, y) < 0.1 for x, y, z in nodes), 10)

    def test_transfinite_edge_keeps_its_count_next_to_a_refinement(self):
        write_line(self.geo("refine_1_1_1.brep"), (0, 0, 0), (0, 1, 0))  # the left edge
        top = self.edge_item("tedge_1", [square_lines()[2]], 4)
        nodes = self.refined_nodes(
            self.refine(["refine_1_1_1.brep"], growth=2.0), transfinite={"bodies": [], "edges": [top]}
        )
        self.assertEqual(sum(abs(y - 1) < 1e-9 for x, y, z in nodes), 5)

    @staticmethod
    def mid_edge(nodes, x):
        """The nodes in the middle of the edge at x of a square 0..1: 0.3 from its ends, beyond the reach of the others."""
        return sum(abs(a - x) < 1e-6 and 0.3 < y < 0.7 for a, y, z in nodes)

    def test_whole_body_pick_without_air_refines_the_whole_outline_2d(self):
        # no Air Region: the edges on the edge of the model are the body's surface, as the edge shared with square 2 is
        nodes = self.refined_nodes(self.refine(whole=[1]), rects=((0, 0, 1, 1), (1, 0, 1, 1)))
        shared, outer = self.mid_edge(nodes, 1), self.mid_edge(nodes, 0)
        self.assertGreater(shared, 5)
        self.assertGreater(outer, 0.5 * shared, (shared, outer))

    def test_whole_body_pick_leaves_out_a_cut_of_the_air_2d(self):
        # the air ends at x = 0, flush with the square: that edge is a cut of the domain (a symmetry line), not surface
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("air.brep"), [(0, -1, 3, 3)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.5}
        r = self.run_job([self.body(1, "Sq1", "vol_1.brep")], air=air, extra={"refine": [self.refine(whole=[1])]})
        self.assertEqual(r.returncode, 0, r.stderr)
        nodes = list(read_nodes(os.path.join(self.dir, "pre_geom2D.msh")).values())
        shared, cut = self.mid_edge(nodes, 1), self.mid_edge(nodes, 0)
        self.assertGreater(shared, 3 * max(cut, 1), (shared, cut))

    def test_whole_sliding_air_pick_leaves_out_the_surface_between_its_sides(self):
        def nodes_by(entries, same_body):
            """Squares x 0..1 and 1..2 (the two air sides, MAT_IDs 1 and 2) and a body x 2..3 (MAT_ID 3), size 0.5.
            Returns the node counts within 0.1 of x = 1 (between the sides) and of x = 2 (the air's outer face)."""
            gmsh.initialize()
            try:
                gmsh.option.setNumber("General.Terminal", 0)
                occ = gmsh.model.occ
                squares = [(2, occ.addRectangle(x, 0, 0, 1, 1)) for x in range(3)]
                _, out_map = occ.fragment(squares[:1], squares[1:])
                occ.synchronize()
                tags = {k: [t for _, t in dimtags] for k, dimtags in enumerate(out_map, 1)}
                meshcommon.apply_size_fields({0.5: {2: [t for v in tags.values() for t in v]}})
                meshcommon.apply_refinements([(e, {}) for e in entries], tags, 2, same_body)
                gmsh.model.mesh.generate(2)
                c = gmsh.model.mesh.getNodes()[1]
            finally:
                gmsh.finalize()
            xs = c[0::3]
            return sum(abs(x - 1) < 0.1 for x in xs), sum(abs(x - 2) < 0.1 for x in xs)

        plain = nodes_by([], [])
        joined = nodes_by([self.refine(whole=[1, 2])], [[1, 2]])
        apart = nodes_by([self.refine(whole=[1, 2])], [])
        self.assertLess(joined[0], 1.5 * plain[0] + 2, (plain, joined))
        self.assertGreater(joined[1], 5 * plain[1], (plain, joined))
        self.assertGreater(apart[0], 5 * plain[0], "without same_body the surface between the sides is a pick")

    def test_face_size_refines_that_face(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 1)])
        write_rects(self.geo("size_1_1.brep"), [(1, 0, 1, 1)])  # the second square, as a size item
        r = self.run_job(
            [self.body(1, "A_Sq", "vol_1.brep"), self.body(2, "B_Sq001", "vol_2.brep")],
            sizes=[{"name": "Fine", "size": 0.05, "files": ["geometry/size_1_1.brep"]}],
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertGreater(self.triangles(2), 10 * self.triangles(1))

    def test_edge_size_refines_that_edge(self):
        nodes = self.mesh_square_with_size(lambda p: write_line(p, (0, 0, 0), (1, 0, 0)))  # the bottom edge
        bottom = sum(abs(y) < 1e-9 for x, y, z in nodes)
        top = sum(abs(y - 1) < 1e-9 for x, y, z in nodes)
        self.assertGreaterEqual(bottom, 20)
        self.assertLess(top, 5)

    def test_vertex_size_refines_around_that_corner(self):
        def near_corner(nodes):
            return sum(0 < x * x + y * y < 0.3**2 for x, y, z in nodes)

        before = near_corner(self.mesh_square_with_size())
        after = near_corner(self.mesh_square_with_size(lambda p: write_point(p, (0, 0, 0))))
        self.assertGreater(after, before)

    def test_zx_plane_keeps_y_zero(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)], plane="ZX")
        r = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        coords = gmsh.model.mesh.getNodes()[1]
        self.assertTrue(len(coords) > 0)
        for y in coords[1::3]:
            self.assertAlmostEqual(y, 0.0, places=9)
        self.assertGreater(max(coords[2::3]), 0.9)  # the square really stands along z

    def test_a_face_drawn_clockwise_is_meshed_counterclockwise(self):  # +Z in XY, +Y (+theta) in ZX
        for plane, normal in (("XY", (0, 0, 1)), ("ZX", (0, 1, 0))):
            for recombine, tf in ((None, None), ([2], None), ([2], "structured")):
                with self.subTest(plane=plane, recombine=recombine, tf=tf):
                    write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)], plane=plane)
                    write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 1)], plane=plane)
                    turn_over(self.geo("vol_2.brep"))
                    if tf:
                        lines = square_lines(1)
                        if plane == "ZX":
                            lines = [((p[0], 0, p[1]), (q[0], 0, q[1])) for p, q in lines]
                        tf = {"bodies": self.structured(("B", 2)), "edges": [self.edge_item("tedge", lines, 4)]}
                    bodies = [self.body(1, "A", "vol_1.brep"), self.body(2, "B", "vol_2.brep")]
                    r = self.run_job(bodies, recombine=recombine, transfinite=tf)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(clockwise(os.path.join(self.dir, "pre_geom2D.msh"), normal), 0)

    def test_options_are_applied(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        plain = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")])
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.open_msh()
        before = self.triangles(1)
        finer = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")], options={"Mesh.MeshSizeFactor": 0.5})
        self.assertEqual(finer.returncode, 0, finer.stderr)
        gmsh.clear()
        gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
        self.assertGreater(self.triangles(1), 2 * before)

    def test_unknown_option_fails_cleanly(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        r = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")], options={"Mesh.NoSuchOption": 1})
        self.assertIn("NoSuchOption", self.last_error(r))

    def test_mesh_goes_to_mesh_file_and_unv_beside_the_job(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        target = os.path.join(self.dir, "run dir", "pre_geom2D.msh")
        os.mkdir(os.path.dirname(target))
        r = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")], mesh_file=target)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(target))
        self.assertTrue(os.path.isfile(os.path.join(self.dir, "mesh.unv")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "pre_geom2D.msh")))
        self.assertIn("MAT_ID", r.stdout)
        self.assertIn(f"Wrote {target}", r.stdout)

    def write_old_mesh(self):
        path = os.path.join(self.dir, "pre_geom2D.msh")
        with open(path, "w", encoding="ascii") as fh:
            fh.write("old")
        return path

    def read_text(self, path):
        with open(path, encoding="ascii") as fh:
            return fh.read()

    def test_existing_mesh_is_replaced(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        target = self.write_old_mesh()
        r = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.read_text(target).startswith("$MeshFormat"))

    def test_failed_run_keeps_the_existing_mesh(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(0.5, 0, 1, 1)])  # overlaps vol_1
        target = self.write_old_mesh()
        r = self.run_job([self.body(1, "A_Sq", "vol_1.brep"), self.body(2, "B_Sq001", "vol_2.brep")])
        self.last_error(r)
        self.assertEqual(self.read_text(target), "old")

    def test_read_only_mesh_fails_cleanly_and_stays(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        target = self.write_old_mesh()
        os.chmod(target, stat.S_IREAD)
        try:
            r = self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")])
        finally:
            os.chmod(target, stat.S_IREAD | stat.S_IWRITE)  # let the temporary folder be deleted
        self.assertEqual(
            self.last_error(r), f"ERROR: Could not replace {target}: it is read-only or open in another program."
        )
        self.assertEqual(self.read_text(target), "old")

    def test_overlapping_squares_fail(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(0.5, 0, 1, 1)])
        r = self.run_job([self.body(1, "A_Sq", "vol_1.brep"), self.body(2, "B_Sq001", "vol_2.brep")])
        self.assertIn("overlap", self.last_error(r))

    def test_size_item_off_the_bodies_fails(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("size_1_1.brep"), [(5, 5, 1, 1)])  # a square far from the body
        r = self.run_job(
            [self.body(1, "Copper_Sq", "vol_1.brep")],
            sizes=[{"name": "Fine", "size": 0.1, "files": ["geometry/size_1_1.brep"]}],
        )
        self.assertIn("Fine", self.last_error(r))

    def test_a_solid_body_fails(self):
        write_box(self.geo("vol_1.brep"))
        r = self.run_job([self.body(1, "Copper_Box", "vol_1.brep")])
        self.assertIn("vol_1.brep", self.last_error(r))

    def test_no_bodies_fails(self):
        self.assertIn("no bodies", self.last_error(self.run_job([])))

    def test_missing_geometry_file_fails_cleanly(self):
        self.last_error(self.run_job([self.body(1, "Copper_Sq", "vol_1.brep")]))

    def structured(self, *names_ids, corners=None):
        return [{"name": n, "mat_id": i, "corner_files": (corners or {}).get(n, [])} for n, i in names_ids]

    def test_structured_square_with_recombine_has_only_quads(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        tf = {"bodies": self.structured(("Core", 1)), "edges": [self.edge_item("tedge_1", square_lines(), 4)]}
        r = self.run_job([self.body(1, "Core", "vol_1.brep")], recombine=[1], transfinite=tf)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Quadrilateral 4": 16})

    def test_structured_square_without_recombine_has_structured_triangles(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        tf = {"bodies": self.structured(("Core", 1)), "edges": [self.edge_item("tedge_1", square_lines(), 4)]}
        r = self.run_job([self.body(1, "Core", "vol_1.brep")], transfinite=tf)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Triangle 3": 32})

    def test_bump_below_one_refines_the_edge_ends(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        edges = self.edge_item("tedge_1", square_lines(), 10, "Bump", 0.2)
        r = self.run_job([self.body(1, "Core", "vol_1.brep")], transfinite={"bodies": [], "edges": [edges]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        c = gmsh.model.mesh.getNodes()[1]
        xs = sorted(c[i] for i in range(0, len(c), 3) if abs(c[i + 1]) < 1e-9)  # nodes on the bottom edge
        gaps = [b - a for a, b in zip(xs, xs[1:])]
        self.assertEqual(len(gaps), 10)
        self.assertLess(gaps[0] * 2, gaps[5])

    def test_structured_square_next_to_an_unstructured_one_shares_nodes(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 1)])
        tf = {"bodies": self.structured(("Core", 1)), "edges": [self.edge_item("tedge_1", square_lines(), 4)]}
        r = self.run_job(
            [self.body(1, "Core", "vol_1.brep"), self.body(2, "Air", "vol_2.brep", size=0.1)], transfinite=tf
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Triangle 3": 32})
        nodes1 = set(gmsh.model.mesh.getNodesForPhysicalGroup(2, 1)[0])
        nodes2 = set(gmsh.model.mesh.getNodesForPhysicalGroup(2, 2)[0])
        self.assertEqual(len(nodes1 & nodes2), 5, "the shared edge has 4 elements, so 5 shared nodes")

    def test_five_point_face_with_chosen_corners(self):
        write_polygons(self.geo("vol_1.brep"), [[(0, 0), (0.5, 0), (1, 0), (1, 1), (0, 1)]])
        bottom = self.edge_item("tedge_1", [((0, 0, 0), (0.5, 0, 0)), ((0.5, 0, 0), (1, 0, 0))], 2)
        sides = self.edge_item("tedge_2", square_lines()[1:], 4)  # right, top, left
        corners = {"Core": self.corner_files("corner_1", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])}
        tf = {"bodies": self.structured(("Core", 1), corners=corners), "edges": [bottom, sides]}
        r = self.run_job([self.body(1, "Core", "vol_1.brep")], recombine=[1], transfinite=tf)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Quadrilateral 4": 16})

    def test_five_point_face_finds_corners_where_the_boundary_turns(self):
        write_polygons(self.geo("vol_1.brep"), [[(0, 0), (0.5, 0), (1, 0), (1, 1), (0, 1)]])
        bottom = self.edge_item("tedge_1", [((0, 0, 0), (0.5, 0, 0)), ((0.5, 0, 0), (1, 0, 0))], 2)
        sides = self.edge_item("tedge_2", square_lines()[1:], 4)
        tf = {"bodies": self.structured(("Core", 1)), "edges": [bottom, sides]}
        r = self.run_job([self.body(1, "Core", "vol_1.brep")], recombine=[1], transfinite=tf)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: structured body Core", r.stderr)
        self.assertIn("5 boundary points; using the 4 where the boundary turns", r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Quadrilateral 4": 16})

    def test_pentagon_without_corners_is_an_error(self):
        pts = [(0, 0), (1, 0), (1, 1), (0.5, 1.5), (0, 1)]
        write_polygons(self.geo("vol_1.brep"), [pts])
        lines = [((*pts[k], 0), (*pts[(k + 1) % 5], 0)) for k in range(5)]
        tf = {"bodies": self.structured(("Core", 1)), "edges": [self.edge_item("tedge_1", lines, 2)]}
        last = self.last_error(self.run_job([self.body(1, "Core", "vol_1.brep")], transfinite=tf))
        self.assertIn("structured body Core", last)
        self.assertIn("5 boundary points and 5 corners", last)

    def face_file(self, name, loop):
        write_polygons(self.geo(f"{name}.brep"), [loop])
        return f"geometry/{name}.brep"

    def face_types(self, x):
        """{element name: count} of the face of group 1 whose mesh nodes have mean x within 0.25 of x."""
        tags, coords = gmsh.model.mesh.getNodes()[:2]
        xs = {int(t): coords[3 * k] for k, t in enumerate(tags)}
        for e in gmsh.model.getEntitiesForPhysicalGroup(2, 1):
            types, elements, nodes = gmsh.model.mesh.getElements(2, e)
            used = {int(n) for ns in nodes for n in ns}
            if abs(sum(xs[n] for n in used) / len(used) - x) < 0.25:
                return {gmsh.model.mesh.getElementProperties(t)[0]: len(ts) for t, ts in zip(types, elements)}
        self.fail(f"no face of group 1 at x = {x}")

    def test_only_the_picked_face_is_structured(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1), (1, 0, 1, 1)])
        right = self.face_file("tface_1_1", [(1, 0), (2, 0), (2, 1), (1, 1)])
        tf = {
            "bodies": [{"name": "Core", "mat_id": 1, "corner_files": [], "faces": [{"face": "Face2", "file": right}]}],
            "edges": [self.edge_item("tedge_1", square_lines(1), 4)],
        }
        rface = {"name": "Core", "mat_id": 1, "face": "Face2", "file": right}
        r = self.run_job(
            [self.body(1, "Core", "vol_1.brep", size=0.1)], transfinite=tf, extra={"recombine_faces": [rface]}
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Structured      Core Face2", r.stdout)
        self.assertIn("Recombined      Core Face2", r.stdout)
        self.open_msh()
        self.assertEqual(self.face_types(1.5), {"Quadrilateral 4": 16})
        self.assertEqual(set(self.face_types(0.5)), {"Triangle 3"})

    def test_recombine_only_the_picked_face(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1), (1, 0, 1, 1)])
        right = self.face_file("rface_1_1", [(1, 0), (2, 0), (2, 1), (1, 1)])
        rface = {"name": "Core", "mat_id": 1, "face": "Face2", "file": right}
        r = self.run_job(
            [self.body(1, "Core", "vol_1.brep", size=0.1)],
            options={"Mesh.RecombinationAlgorithm": 1},
            extra={"recombine_faces": [rface]},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Recombined      Core Face2", r.stdout)
        self.open_msh()
        self.assertIn("Quadrilateral 4", self.face_types(1.5))  # Blossom may leave a few triangles
        self.assertEqual(set(self.face_types(0.5)), {"Triangle 3"})

    def test_picked_face_message_names_body_and_face(self):
        pentagon = [(1, 0), (2, 0), (2, 1), (1.5, 1.5), (1, 1)]
        write_faces(self.geo("vol_1.brep"), [[(0, 0), (1, 0), (1, 1), (0, 1)], pentagon])
        right = self.face_file("tface_1_1", pentagon)
        lines = [((*pentagon[k], 0), (*pentagon[(k + 1) % 5], 0)) for k in range(5)]
        tf = {
            "bodies": [{"name": "Core", "mat_id": 1, "corner_files": [], "faces": [{"face": "Face2", "file": right}]}],
            "edges": [self.edge_item("tedge_1", lines, 2)],
        }
        r = self.run_job([self.body(1, "Core", "vol_1.brep")], transfinite=tf)
        last = self.last_error(r)
        self.assertIn("structured body Core Face2: face at (", last)
        self.assertIn("it needs 3 or 4", last)

    def test_picked_face_with_a_split_edge_uses_the_turning_points(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1), (1, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1.4, 1, 0.2, 0.2)])  # splits Face2's top edge: 6 boundary points
        right = self.face_file("tface_1_1", [(1, 0), (2, 0), (2, 1), (1, 1)])
        tf = {
            "bodies": [{"name": "Core", "mat_id": 1, "corner_files": [], "faces": [{"face": "Face2", "file": right}]}],
            "edges": [self.edge_item("tedge_1", square_lines(1), 4)],
        }
        r = self.run_job([self.body(1, "Core", "vol_1.brep"), self.body(2, "Tooth", "vol_2.brep")], transfinite=tf)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: structured body Core Face2: face at (", r.stderr)
        self.assertIn("6 boundary points; using the 4 where the boundary turns as corners", r.stderr)

    def test_face_file_outside_its_body_is_an_error(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1), (1, 0, 1, 1)])
        far = self.face_file("tface_1_1", [(5, 5), (6, 5), (6, 6), (5, 6)])
        tf = {
            "bodies": [{"name": "Core", "mat_id": 1, "corner_files": [], "faces": [{"face": "Face2", "file": far}]}],
            "edges": [self.edge_item("tedge_1", square_lines(1), 4)],
        }
        last = self.last_error(self.run_job([self.body(1, "Core", "vol_1.brep")], transfinite=tf))
        self.assertIn("structured body Core Face2: tface_1_1.brep did not merge with the body", last)

    def test_opposite_sides_with_different_counts_are_an_error(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        b, r_, t, l_ = square_lines()
        tf = {
            "bodies": self.structured(("Core", 1)),
            "edges": [self.edge_item("tedge_1", [b, t, l_], 4), self.edge_item("tedge_2", [r_], 6)],
        }
        last = self.last_error(self.run_job([self.body(1, "Core", "vol_1.brep")], transfinite=tf))
        self.assertIn("opposite sides", last)

    def test_structured_face_edge_without_item_is_an_error(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        tf = {"bodies": self.structured(("Core", 1)), "edges": [self.edge_item("tedge_1", square_lines()[:3], 4)]}
        last = self.last_error(self.run_job([self.body(1, "Core", "vol_1.brep")], transfinite=tf))
        self.assertIn("without Transfinite Edges", last)

    def test_edge_that_did_not_merge_is_an_error(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        far = self.edge_item("tedge_1", [((5, 5, 0), (6, 5, 0))], 4)
        last = self.last_error(
            self.run_job([self.body(1, "Core", "vol_1.brep")], transfinite={"bodies": [], "edges": [far]})
        )
        self.assertIn("Transfinite Edges tedge_1", last)
        self.assertIn("did not merge", last)

    def test_shared_edge_with_two_settings_is_an_error(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 1)])
        tf = {
            "bodies": self.structured(("A", 1), ("B", 2)),
            "edges": [self.edge_item("tedge_1", square_lines(), 4), self.edge_item("tedge_2", square_lines(1), 6)],
        }
        last = self.last_error(
            self.run_job([self.body(1, "A", "vol_1.brep"), self.body(2, "B", "vol_2.brep")], transfinite=tf)
        )
        self.assertIn("different settings", last)

    def test_edge_split_by_a_touching_body_shares_its_elements(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 0.5)])  # its corner (1, 0.5) splits Core's right edge
        tf = {"bodies": self.structured(("Core", 1)), "edges": [self.edge_item("tedge_1", square_lines(), 4)]}
        r = self.run_job(
            [self.body(1, "Core", "vol_1.brep"), self.body(2, "Air", "vol_2.brep")],
            recombine=[1],
            transfinite=tf,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: Transfinite Edges tedge_1: tedge_1_2.brep was split into 2 pieces", r.stderr)
        self.assertIn("elements 2 + 2", r.stderr)
        self.assertIn("where the boundary turns", r.stderr)  # the split adds a 5th point to Core's face
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Quadrilateral 4": 16}, "the total stays 4 per side")

    def on_top(self, core_top, top_n, tops=((1, 1),)):
        """Core 4 x 1 with 2 elements up and core_top along x; each (x, w) in tops is a w x 1 body on Core's
        top edge with top_n elements on every edge. All structured and recombined."""
        write_rects(self.geo("vol_1.brep"), [(0, 0, 4, 1)])
        b, r_, t, l_ = square_lines(0, 0, 4, 1)
        edges = [self.edge_item("tedge_1", [b, t], core_top), self.edge_item("tedge_2", [r_, l_], 2)]
        bodies = [self.body(1, "Core", "vol_1.brep")]
        for k, (x, w) in enumerate(tops, 2):
            write_rects(self.geo(f"vol_{k}.brep"), [(x, 1, w, 1)])
            edges.append(self.edge_item(f"tedge_{k + 1}", square_lines(x, 1, w, 1), top_n))
            bodies.append(self.body(k, f"Top{k}", f"vol_{k}.brep"))
        ids = [(b_["name"], b_["mat_id"]) for b_ in bodies]
        tf = {"bodies": self.structured(*ids), "edges": edges}
        return self.run_job(bodies, recombine=[i for _, i in ids], transfinite=tf)

    def test_split_edge_keeps_the_piece_another_item_sets_and_shares_the_rest(self):
        r = self.on_top(8, 2)  # Core's top: 1 | 1 set to 2 by Top | 2 -> the other 6 shared by length: 2 + 4
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("split into 3 pieces", r.stderr)
        self.assertIn("(set by tedge_3)", r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Quadrilateral 4": 16}, "8 along x stays 8")
        self.assertEqual(self.element_counts(2), {"Quadrilateral 4": 4})
        c = gmsh.model.mesh.getNodes()[1]
        top = [c[i] for i in range(0, len(c), 3) if abs(c[i + 1] - 1) < 1e-9]
        self.assertEqual(len([x for x in top if 0 < x < 1]), 1, "first piece: 2 elements")
        self.assertEqual(len([x for x in top if 2 < x < 4]), 3, "last piece: 4 elements")

    def test_split_edge_with_too_few_elements_left_is_an_error(self):
        last = self.last_error(self.on_top(3, 2))  # 3 - 2 leaves 1 for 2 pieces
        self.assertIn("Transfinite Edges tedge_1", last)
        self.assertIn("2 of them set by tedge_3", last)
        self.assertIn("1 left for 2 pieces", last)

    def test_split_edge_set_fully_by_others_must_add_up(self):
        last = self.last_error(self.on_top(5, 2, tops=((0, 2), (2, 2))))  # 2 + 2 set, but 5 asked
        self.assertIn("Transfinite Edges tedge_1", last)
        self.assertIn("all its pieces are set by other Transfinite Edges (4 elements:", last)

    def test_split_edge_set_fully_by_others_that_add_up_meshes(self):
        r = self.on_top(4, 2, tops=((0, 2), (2, 2)))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_split_bump_edge_is_an_error(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 0.5)])
        edges = self.edge_item("tedge_1", square_lines(), 4, "Bump", 0.5)
        tf = {"bodies": self.structured(("Core", 1)), "edges": [edges]}
        last = self.last_error(
            self.run_job([self.body(1, "Core", "vol_1.brep"), self.body(2, "Air", "vol_2.brep")], transfinite=tf)
        )
        self.assertIn("split into 2 pieces", last)
        self.assertIn("Bump", last)

    def test_structured_face_with_a_hole_is_an_error(self):
        outer, inner = [(0, 0), (3, 0), (3, 3), (0, 3)], [(1, 1), (2, 1), (2, 2), (1, 2)]
        write_polygons(self.geo("vol_1.brep"), [outer, inner])
        lines = square_lines(0, 0, 3, 3) + square_lines(1, 1, 1, 1)
        corners = {"Frame": self.corner_files("corner_1", [(x, y, 0) for x, y in outer])}
        tf = {"bodies": self.structured(("Frame", 1), corners=corners), "edges": [self.edge_item("tedge_1", lines, 3)]}
        last = self.last_error(self.run_job([self.body(1, "Frame", "vol_1.brep")], transfinite=tf))
        self.assertIn("not one loop", last)

    def test_face_with_a_hole_and_no_corners_says_not_one_loop(self):
        outer, inner = [(0, 0), (3, 0), (3, 3), (0, 3)], [(1, 1), (2, 1), (2, 2), (1, 2)]
        write_polygons(self.geo("vol_1.brep"), [outer, inner])
        lines = square_lines(0, 0, 3, 3) + square_lines(1, 1, 1, 1)
        tf = {"bodies": self.structured(("Frame", 1)), "edges": [self.edge_item("tedge_1", lines, 3)]}
        last = self.last_error(self.run_job([self.body(1, "Frame", "vol_1.brep")], transfinite=tf))
        self.assertIn("structured body Frame", last)
        self.assertIn("not one loop", last)

    def triangle_job(self, bottom, slope, left, recombine=0):
        """Triangle (0, 0), (2, 0), (0, 1): structured, with these element counts on its three edges."""
        pts = [(0, 0), (2, 0), (0, 1)]
        write_polygons(self.geo("vol_1.brep"), [pts])
        p = [(x, y, 0) for x, y in pts]
        edges = [
            self.edge_item("tedge_1", [(p[0], p[1])], bottom),
            self.edge_item("tedge_2", [(p[1], p[2])], slope),
            self.edge_item("tedge_3", [(p[2], p[0])], left),
        ]
        tf = {"bodies": self.structured(("Tri", 1)), "edges": edges}
        return self.run_job([self.body(1, "Tri", "vol_1.brep")], recombine=[1] if recombine else None, transfinite=tf)

    def test_triangle_with_two_equal_sides_is_structured(self):
        for counts in ((4, 6, 4), (6, 4, 4), (4, 4, 6)):  # the equal sides meet at each of the three points
            with self.subTest(counts=counts):
                r = self.triangle_job(*counts, recombine=1)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("cannot be meshed", r.stdout + r.stderr)
                gmsh.initialize()
                try:
                    gmsh.option.setNumber("General.Terminal", 0)
                    gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
                    self.assertEqual(self.element_counts(1), {"Triangle 3": 6, "Quadrilateral 4": 18})
                finally:
                    gmsh.finalize()

    def test_triangle_without_two_equal_sides_is_an_error(self):
        last = self.last_error(self.triangle_job(2, 4, 6))
        self.assertIn("structured body Tri", last)
        self.assertIn("2/4/6", last)

    def test_recombine_gives_quads_only_in_the_chosen_body(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 1)])
        r = self.run_job(
            [self.body(1, "A", "vol_1.brep", 0.2), self.body(2, "B", "vol_2.brep", 0.2)],
            options={"Mesh.RecombinationAlgorithm": 3},
            recombine=[1],
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Recombined      A", r.stdout)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Quadrilateral 4"})
        self.assertEqual(set(self.element_counts(2)), {"Triangle 3"})

    def test_full_quad_algorithm_reaches_gmsh(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        counts = {}
        for alg in (1, 3):
            r = self.run_job(
                [self.body(1, "A", "vol_1.brep", 0.2)], options={"Mesh.RecombinationAlgorithm": alg}, recombine=[1]
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            gmsh.initialize()
            try:
                gmsh.option.setNumber("General.Terminal", 0)
                gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
                counts[alg] = self.element_counts(1)
            finally:
                gmsh.finalize()
        self.assertEqual(set(counts[3]), {"Quadrilateral 4"})
        self.assertGreater(counts[3]["Quadrilateral 4"], sum(counts[1].values()), "full-quad splits into more quads")

    def full_quad_core_and_air(self, n, recombine):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("vol_2.brep"), [(1, 0, 1, 1)])
        tf = {"bodies": self.structured(("Core", 1)), "edges": [self.edge_item("tedge_1", square_lines(), n)]}
        return self.run_job(
            [self.body(1, "Core", "vol_1.brep"), self.body(2, "Air", "vol_2.brep", 0.3)],
            options={"Mesh.RecombinationAlgorithm": 3},
            transfinite=tf,
            recombine=recombine,
        )

    def test_full_quad_with_an_odd_transfinite_count_next_to_a_recombined_body_is_an_error(self):
        for recombine in ([1, 2], [2]):
            with self.subTest(recombine=recombine):
                last = self.last_error(self.full_quad_core_and_air(3, recombine))
                self.assertTrue(last.startswith("ERROR: recombine: full-quad"), last)
                self.assertIn("Air", last)
                self.assertIn("tedge_1", last)

    def test_full_quad_with_an_even_transfinite_count_meshes(self):
        r = self.full_quad_core_and_air(4, [1, 2])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(2)), {"Quadrilateral 4"})

    def test_job_without_recombine_key_has_only_triangles(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        r = self.run_job([self.body(1, "A", "vol_1.brep", 0.2)], options={"Mesh.RecombinationAlgorithm": 1})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Triangle 3"})

    def air_area_and_nodes(self, group):
        """Total triangle area of a physical group, and its triangle corner points."""
        area, pts = 0.0, []
        for e in gmsh.model.getEntitiesForPhysicalGroup(2, group):
            _, tags, nodes = gmsh.model.mesh.getElements(2, e)
            coords = {n: gmsh.model.mesh.getNode(n)[0] for n in nodes[0]}
            for k in range(0, len(nodes[0]), 3):
                (x1, y1, _), (x2, y2, _), (x3, y3, _) = (coords[n] for n in nodes[0][k : k + 3])
                area += abs((x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)) / 2
                pts += [(x1, y1), (x2, y2), (x3, y3)]
        return area, pts

    def test_air_fills_around_body_and_body_wins(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("air.brep"), [(-1, -1, 3, 3)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.5}
        r = self.run_job([self.body(1, "Body", "vol_1.brep")], air=air)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MAT_ID       2  Air", r.stdout)
        self.open_msh()
        groups = {t: gmsh.model.getPhysicalName(2, t) for _, t in gmsh.model.getPhysicalGroups(2)}
        self.assertEqual(groups, {1: "Body", 2: "Air"})
        self.assertGreater(self.triangles(1), 0)
        self.assertGreater(self.triangles(2), 0)
        area, pts = self.air_area_and_nodes(2)
        self.assertAlmostEqual(area, 9 - 1, delta=1e-6)
        eps = 1e-9
        self.assertFalse([p for p in pts if eps < p[0] < 1 - eps and eps < p[1] < 1 - eps])

    def test_air_covered_by_bodies_fails_cleanly(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("air.brep"), [(0, 0, 1, 1)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.5}
        r = self.run_job([self.body(1, "Body", "vol_1.brep")], air=air)
        self.assertEqual(self.last_error(r), "ERROR: the air region is fully covered by bodies")

    def test_face_size_inside_the_air_merges(self):
        write_rects(self.geo("vol_1.brep"), [(0, 0, 1, 1)])
        write_rects(self.geo("air.brep"), [(-1, -1, 3, 3)])
        write_rects(self.geo("size_1.brep"), [(1, 0, 1, 1)])  # a face inside the air only
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.5}
        sizes = [{"name": "Fine", "size": 0.2, "files": ["geometry/size_1.brep"]}]
        r = self.run_job([self.body(1, "Body", "vol_1.brep")], sizes=sizes, air=air)
        self.assertEqual(r.returncode, 0, r.stderr)

    # ---- Air Grading. The numbers are the spike's (mean edge in bands 0-3 / 3-10 / 10-25 / 25-50 / 50-80 mm from the
    # rectangle), rectangle size 2, air size 20, growth 60

    def graded_rect(self, grading=None, rect=(-10, -5, 20, 10), square=(-100, -100, 200, 200), keys=None):
        """The rectangle (MAT_ID 1, size 2) in an air square (MAT_ID 2, size 20), with one Air Grading entry if given.
        keys: more job keys. Returns the triangles."""
        write_rects(self.geo("vol_1.brep"), [rect])
        write_rects(self.geo("air.brep"), [square])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 20.0}
        extra = dict(keys or {}, **({"air_grading": [grading]} if grading else {}))
        r = self.run_job([self.body(1, "Rect", "vol_1.brep", size=2.0)], air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return simplices(os.path.join(self.dir, "pre_geom2D.msh"), 2)

    def test_air_grading_grows_from_the_rectangle_2d(self):
        # band 3-10: today 10.8, graded 3.55
        half = (10, 5, 0)
        today = band_edge(self.graded_rect(), half, 3, 10)
        graded = self.graded_rect(air_grading())
        self.assertLess(band_edge(graded, half, 3, 10), 0.7 * today, today)
        self.assertGreater(band_edge(graded, half, 50, 80), 0.6 * 20)

    def test_air_face_on_the_domain_boundary_grades_2d(self):
        # a half model, the rectangle on the line y = 0; the air's line elements there: today 2.27 / 8.61 / 7.19 /
        # 13.8 / 19.1, graded 2.11 / 3.22 / 6.51 / 12.8 / 18.0 (the line is meshed before any curve mesh exists to
        # extend from: it needs the Distance on the points where it meets the rectangle)
        def plane(grading):
            triangles = self.graded_rect(grading, rect=(-10, 0, 20, 5), square=(-100, 0, 200, 100))
            return facets(triangles, lambda p: abs(p[1]) < 1e-9)

        half = (10, 0, 0)
        today = band_edge(plane(None), half, 3, 10)
        self.assertLess(band_edge(plane(air_grading()), half, 3, 10), 0.7 * today, today)

    def test_air_grading_and_refine_near_on_the_air_both_apply(self):
        write_line(self.geo("refine_1_1_1.brep"), (-100, -100, 0), (100, -100, 0))  # the air square's bottom edge
        refine = self.refine(["refine_1_1_1.brep"], fine=2.0, coarse=20.0, growth=30.0)

        def near_edge(keys):
            self.graded_rect(air_grading(), keys=keys)
            return sum(y < -95 for x, y, z in read_nodes(os.path.join(self.dir, "pre_geom2D.msh")).values())

        alone = near_edge(None)
        self.assertGreaterEqual(near_edge({"refine": [refine]}), 3 * alone, alone)

    def test_mesh_size_face_inside_a_graded_air_keeps_its_size(self):
        # the face splits the air, and its piece is one of the air's faces: it must keep the Mesh Size's 1, not get
        # the grading's sizes (about 6-12 there)
        write_rects(self.geo("size_1.brep"), [(30, -10, 20, 20)])
        sizes = [{"name": "Fine", "size": 1.0, "files": ["geometry/size_1.brep"]}]
        triangles = self.graded_rect(air_grading(), keys={"sizes": sizes})
        inside = [t for t in triangles if all(30 <= x <= 50 and -10 <= y <= 10 for x, y, z in t)]
        mean = sum(math.dist(t[0], t[1]) for t in inside) / len(inside)
        self.assertLess(mean, 1.5)

    def test_air_grading_with_no_body_notes(self):
        write_rects(self.geo("air.brep"), [(-100, -100, 200, 200)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 20.0}
        r = self.run_job([], air=air, extra={"air_grading": [air_grading(far=40.0)]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: Air Grading Grow: the air touches no body; it is meshed at the far size", r.stderr)

    # ---- Skin Layer: a round wire r 5 (MAT_ID 1), skin depth 1, body size 3, in an air square of 120 at size 6

    def skin_wire(self, entry=None, size=3.0, sizes=(), half=False):
        """The wire (the half above y = 0 when half) in the air, with one Skin Layer entry if given. Returns its
        triangles."""
        write_sectors(self.geo("vol_1.brep"), (0, 5, 0, 180) if half else (0, 5))
        write_rects(self.geo("air.brep"), [(-60, 0, 120, 60) if half else (-60, -60, 120, 120)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        extra = {"skin": [entry]} if entry else None
        r = self.run_job([self.body(1, "Wire", "vol_1.brep", size=size)], sizes=sizes, air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return simplices(os.path.join(self.dir, "pre_geom2D.msh"), 2, group=1)

    @staticmethod
    def wire_depth(c):
        return 5 - math.hypot(c[0], c[1])

    def test_skin_grades_the_wire_2d(self):
        # mean edge 0-1 / 1-2 / 2-3 / beyond 3: 0.47 / 0.70 / 1.32 / 2.13; without the skin about 2.6 throughout
        wire = self.skin_wire(skin())
        self.assertLess(depth_edge(wire, self.wire_depth, 0, 1), 0.6)
        self.assertGreater(depth_edge(wire, self.wire_depth, 3), 1.5)

    def test_skin_stays_inside_the_conductor_2d(self):
        # a bar 20 x 10 (MAT_ID 1) on an iron block (MAT_ID 3), both at size 3, in the air. Mean edge 0-1 / 1-2 mm from
        # the shared edge: the bar 0.50 / 0.70, the block 0.85 / 2.55 (2.59 / 2.64 without the skin). The block's row on
        # the edge must take the edge's 0.5 mm nodes; past it the block is at its own size (0.82 at 1-2 mm with no
        # Limit to: the grading leaks into it)
        write_rects(self.geo("vol_1.brep"), [(-10, 0, 20, 10)])
        write_rects(self.geo("vol_3.brep"), [(-30, -20, 60, 20)])
        write_rects(self.geo("air.brep"), [(-60, -60, 120, 120)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        bodies = [self.body(1, "Bar", "vol_1.brep", size=3.0), self.body(3, "Iron", "vol_3.brep", size=3.0)]
        r = self.run_job(bodies, air=air, extra={"skin": [skin()]})
        self.assertEqual(r.returncode, 0, r.stderr)
        path = os.path.join(self.dir, "pre_geom2D.msh")

        def from_edge(sign):  # depth from the shared edge y = 0, |x| < 9, into the bar (1) or the block (-1)
            return lambda c: sign * c[1] if abs(c[0]) < 9 else -1

        self.assertGreater(depth_edge(simplices(path, 2, group=3), from_edge(-1), 1, 2), 1.5)
        self.assertLess(depth_edge(simplices(path, 2, group=1), from_edge(1), 0, 1), 0.6)

    def test_skin_skips_the_symmetry_plane_2d(self):
        # the half wire on y = 0: the line there is not a surface, only the arc is. Its line elements: 0.48 within δ of the
        # arc, 1.55 at 3δ and more (the middle 4 mm, its ends graded); all would be 0.5 if the line were a surface
        on_plane = facets(self.skin_wire(skin(), half=True), lambda p: abs(p[1]) < 1e-9)
        self.assertGreater(depth_edge(on_plane, self.wire_depth, 3), 1.2)
        self.assertLess(depth_edge(on_plane, self.wire_depth, 0, 1), 0.75)

    def test_skin_layer_thinner_than_delta(self):
        # fine distance 0.5, no growth: 0.53 within 0.5, 0.78 at 0.5-1, 2.56 beyond 3
        wire = self.skin_wire(skin(layer=0.5))
        self.assertLess(depth_edge(wire, self.wire_depth, 0, 0.5), 0.75)

    def test_skin_grows_to_the_body_mesh_size(self):
        # beyond 3δ 1.76 at body size 2; with the whole wire at 0.3 the layer is 0.29
        beyond = depth_edge(self.skin_wire(skin(), size=2.0), self.wire_depth, 3)
        self.assertTrue(1.4 < beyond < 2.6, beyond)
        write_sectors(self.geo("size_1.brep"), (0, 5))  # the whole wire at 0.3, below the skin's fine size
        sizes = [{"name": "Fine", "size": 0.3, "files": ["geometry/size_1.brep"]}]
        wire = self.skin_wire(skin(), size=2.0, sizes=sizes)
        self.assertLess(depth_edge(wire, self.wire_depth, 0, 1), 0.4)

    def test_skin_without_air_grades_the_wire(self):
        # no Air Region: the wire's outline is the edge of the model, and its surface all the same (as in the air:
        # test_skin_grades_the_wire_2d)
        write_sectors(self.geo("vol_1.brep"), (0, 5))
        r = self.run_job([self.body(1, "Wire", "vol_1.brep", size=3.0)], extra={"skin": [skin()]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("has no face shared", r.stderr)
        wire = simplices(os.path.join(self.dir, "pre_geom2D.msh"), 2, group=1)
        self.assertLess(depth_edge(wire, self.wire_depth, 0, 1), 0.6)
        self.assertGreater(depth_edge(wire, self.wire_depth, 3), 1.5)

    # ---- quad layers: the Skin Layer with QuadLayers, a BoundaryLayer on smooth conductors (2D)

    def quads_of(self, group):
        """[(corner points)] of the quads of a physical group of the open mesh."""
        tags, coords = gmsh.model.mesh.getNodes()[:2]
        at = {int(t): tuple(coords[3 * k : 3 * k + 3]) for k, t in enumerate(tags)}
        out = []
        for e in gmsh.model.getEntitiesForPhysicalGroup(2, group):
            for typ, _, nodes in zip(*gmsh.model.mesh.getElements(2, e)):
                if gmsh.model.mesh.getElementProperties(typ)[0].startswith("Quadrilateral"):
                    out += [tuple(at[int(n)] for n in nodes[k : k + 4]) for k in range(0, len(nodes), 4)]
        return out

    def quad_job(self, bodies, mat_ids=(1,), recombine=None, patch=None):
        """Mesh the bodies [(mat_id, name, write(path))] in the air square of 120 at size 6, at body size 3, with a
        Skin Layer with quad layers on mat_ids. Returns the run."""
        made = []
        for id_, name, write in bodies:
            write(self.geo(f"vol_{id_}.brep"))
            made.append(self.body(id_, name, f"vol_{id_}.brep", size=3.0))
        write_rects(self.geo("air.brep"), [(-60, -60, 120, 120)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        entry = dict(skin(mat_ids=mat_ids), quads=True)
        return self.run_job(made, air=air, recombine=recombine, extra={"skin": [entry]}, patch=patch)

    WIRE = (1, "Wire", lambda path: write_sectors(path, (0, 5)))
    BAR = (1, "Bar", lambda path: write_rects(path, [(-10, -5, 20, 10)]))

    @staticmethod
    def bar_depth(c):  # below the surface of BAR
        return min(5 - abs(c[1]), 10 - abs(c[0]))

    def test_quad_layers_on_a_wire(self):
        r = self.quad_job([self.WIRE])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        counts = self.element_counts(1)
        self.assertGreater(counts.get("Quadrilateral 4", 0), 100, counts)  # spike: 252 quads, 95 triangles
        self.assertNotIn("Quadrilateral 4", self.element_counts(2))
        deepest = max(self.wire_depth(p) for q in self.quads_of(1) for p in q)
        self.assertLess(deepest, 3 + 0.5)

    def test_quad_layers_on_a_half_wire(self):
        write_sectors(self.geo("vol_1.brep"), (0, 5, 0, 180))
        write_rects(self.geo("air.brep"), [(-60, 0, 120, 60)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        entry = dict(skin(), quads=True)
        r = self.run_job([self.body(1, "Wire", "vol_1.brep", size=3.0)], air=air, extra={"skin": [entry]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertGreater(self.element_counts(1).get("Quadrilateral 4", 0), 50)  # spike: 128 quads

    def test_quad_layers_fall_back_on_a_bar(self):
        r = self.quad_job([self.BAR])
        self.assertEqual(r.returncode, 0, r.stderr)
        note = "Skin Layer Skin: MAT_ID 1 gets no quad layers here; graded triangles instead"
        self.assertIn(note, r.stderr)
        bar = simplices(os.path.join(self.dir, "pre_geom2D.msh"), 2, group=1)
        self.assertLess(depth_edge(bar, self.bar_depth, 0, 1), 0.6)  # the graded band, as without quad layers
        self.open_msh()
        self.assertNotIn("Quadrilateral 4", self.element_counts(1))

    def test_quad_layers_on_two_wires(self):
        left = (1, "Left", lambda path: write_disks(path, (-15, 0, 5)))
        right = (3, "Right", lambda path: write_disks(path, (15, 0, 5)))
        r = self.quad_job([left, right], mat_ids=(1, 3))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        for group in (1, 3):
            self.assertGreater(self.element_counts(group).get("Quadrilateral 4", 0), 100, group)

    def test_quad_layers_of_two_skins_on_one_wire(self):
        # two BoundaryLayer fields on the same curves leave the wire's core unmeshed (504 quads, no triangles): only the
        # first skin makes quad layers
        write_sectors(self.geo("vol_1.brep"), (0, 5))
        write_rects(self.geo("air.brep"), [(-60, -60, 120, 120)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        entry = dict(skin(), quads=True)
        skins = [entry, dict(entry, name="Skin2")]
        r = self.run_job([self.body(1, "Wire", "vol_1.brep", size=3.0)], air=air, extra={"skin": skins})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Skin Layer Skin2: MAT_ID 1 already has quad layers from Skin Layer Skin; graded only", r.stderr)
        self.open_msh()
        counts = self.element_counts(1)
        self.assertTrue(100 < counts.get("Quadrilateral 4", 0) < 400, counts)  # one skin: 252 quads
        self.assertGreater(counts.get("Triangle 3", 0), 0, counts)

    def check_wire_layers(self, ratio, depth=1.0, per_depth=2.0, layer=3.0, radius=5):
        """Mesh a round wire of radius with quad layers, with "ratio" on the skin entry unless it is None: the quad
        nodes lie at the layers of objects.skin_layer_heights (2D) below the surface, in rows of one quad per mesh edge
        of the wire's boundary."""
        write_sectors(self.geo("vol_1.brep"), (0, radius))
        write_rects(self.geo("air.brep"), [(-60, -60, 120, 120)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        entry = dict(skin(depth=depth, per_depth=per_depth, layer=layer), quads=True)
        if ratio is not None:
            entry["ratio"] = ratio
        r = self.run_job([self.body(1, "Wire", "vol_1.brep", size=3.0)], air=air, extra={"skin": [entry]})
        self.assertEqual(r.returncode, 0, r.stderr)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
            quads = self.quads_of(1)
        finally:
            gmsh.finalize()
        hs = objects.skin_layer_heights(depth, per_depth, layer, 1.2 if ratio is None else ratio, "2D")
        layers = len(hs)

        def below(p):
            return radius - math.hypot(p[0], p[1])

        def on_wire(p):
            return abs(below(p)) < 1e-6

        edges = sum(on_wire(q[k]) and on_wire(q[(k + 1) % 4]) for q in quads for k in range(4))
        # a full row of quads for each layer; gmsh may turn a few of the innermost row's into the core's triangles
        self.assertTrue((layers - 1) * edges < len(quads) <= layers * edges, (layers, edges, len(quads)))
        levels = {round(below(p), 6) for q in quads for p in q}
        self.assertEqual(len(levels), layers + 1, sorted(levels))
        return layers

    def test_quad_layers_with_ratio_1(self):
        self.assertEqual(self.check_wire_layers(1.0), 6)

    def test_quad_layers_with_ratio_1_5(self):
        self.assertEqual(self.check_wire_layers(1.5), 3)

    def test_quad_layers_without_a_ratio_grow_by_1_2(self):
        self.assertEqual(self.check_wire_layers(None), 4)

    def test_quad_layers_at_ratio_1_count_a_sum_on_the_layer_depth(self):
        # equal steps whose sum lands on the layer depth, give or take the float rounding: gmsh built one layer fewer
        # than the readout before the mesher gave it a Thickness a hair above layer * depth (measured 2026-12-04)
        for depth, per_depth, layer, radius, expected in (
            (0.62, 2.0, 3.0, 5, 6),
            (2.46, 2.0, 3.0, 10, 6),
            (1.12, 3.0, 3.0, 5, 9),
            (0.9, 4.0, 2.0, 5, 8),
            (3.1, 3.0, 1.0, 5, 3),
        ):
            with self.subTest(depth=depth, per_depth=per_depth, layer=layer):
                self.assertEqual(self.check_wire_layers(1.0, depth, per_depth, layer, radius), expected)

    # the mesher's first gmsh.model.mesh.generate raises, as gmsh does when it cannot build a layer at a corner. A bar
    # with its corners let through the smooth check does that only sometimes: as often it hangs in gmsh
    FAIL_ONCE = "exec(%r)" % (
        "import gmsh\n"
        "real = gmsh.model.mesh.generate\n"
        "def generate(dim):\n"
        "    gmsh.model.mesh.generate = real\n"
        "    raise Exception('Edge not recovered: 1 109 444444')\n"
        "gmsh.model.mesh.generate = generate\n"
    )

    def test_quad_layers_retry(self):
        r = self.quad_job([self.WIRE], patch=self.FAIL_ONCE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: Skin Layer: gmsh could not make the quad layers; graded triangles instead", r.stderr)
        wire = simplices(os.path.join(self.dir, "pre_geom2D.msh"), 2, group=1)
        self.assertLess(depth_edge(wire, self.wire_depth, 0, 1), 0.6)  # the graded fields are still the background
        self.open_msh()
        self.assertNotIn("Quadrilateral 4", self.element_counts(1))

    def test_a_gmsh_error_without_quad_layers_stays(self):
        write_sectors(self.geo("vol_1.brep"), (0, 5))
        r = self.run_job([self.body(1, "Wire", "vol_1.brep", size=3.0)], extra={"skin": [skin()]}, patch=self.FAIL_ONCE)
        self.assertEqual(self.last_error(r), "ERROR: Edge not recovered: 1 109 444444")

    def test_quad_layers_skip_a_recombined_wire(self):
        r = self.quad_job([self.WIRE], recombine=[1])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Skin Layer Skin: MAT_ID 1 is structured or recombined; no quad layers", r.stderr)

    # ---- the size along the surface ("along" on a Skin Layer with quad layers): long, flat quads (2D)

    def along_mesh(
        self, along=None, radius=20, half=False, write=None, depth=1.0, size=4.0, skins=(), job=None, patch=None
    ):
        """Mesh a round wire of radius (the half above y = 0, in the air above it, when half; or the body that write
        makes) at body size in the air, with a Skin Layer with quad layers (δ depth, 2/δ, 3δ) and "along" unless None,
        and skins after it; job: more job keys; patch: as run_job's. Returns (the run, the wire's 2D elements, their
        lowest minSICN, the wire's quads)."""
        if write:
            write(self.geo("vol_1.brep"))
        else:
            write_sectors(self.geo("vol_1.brep"), (0, radius, 0, 180) if half else (0, radius))
        write_rects(self.geo("air.brep"), [(-60, 0, 120, 60) if half else (-60, -60, 120, 120)])
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        entry = dict(skin(depth=depth), quads=True)
        if along is not None:
            entry["along"] = along
        extra = {"skin": [entry, *skins], **(job or {})}
        r = self.run_job([self.body(1, "Wire", "vol_1.brep", size=size)], air=air, extra=extra, patch=patch)
        self.assertEqual(r.returncode, 0, r.stderr)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
            tags = [
                t
                for e in gmsh.model.getEntitiesForPhysicalGroup(2, 1)
                for ts in gmsh.model.mesh.getElements(2, e)[1]
                for t in ts
            ]
            worst = min(gmsh.model.mesh.getElementQualities(tags, "minSICN"))
            quads = self.quads_of(1)
        finally:
            gmsh.finalize()
        return r, len(tags), worst, quads

    @staticmethod
    def wire_layers(quads, radius):
        """(levels of quad nodes below the surface, quads per mesh edge on the surface) of a round wire's quads."""

        def below(p):
            return radius - math.hypot(p[0], p[1])

        edges = sum(abs(below(q[k])) < 1e-6 and abs(below(q[(k + 1) % 4])) < 1e-6 for q in quads for k in range(4))
        return len({round(below(p), 6) for q in quads for p in q}) - 1, len(quads) / edges

    def test_along_makes_fewer_elements_same_layers(self):
        _, today, _, quads0 = self.along_mesh(0)
        _, fewer, worst, quads2 = self.along_mesh(2)
        layers0, rows0 = self.wire_layers(quads0, 20)
        layers2, rows2 = self.wire_layers(quads2, 20)
        self.assertEqual((layers0, layers2), (4, 4))  # the layer count does not change
        self.assertTrue(3 < rows0 <= 4 and 3 < rows2 <= 4, (rows0, rows2))
        self.assertLess(fewer, 0.4 * today, (fewer, today))  # spike: 1436 -> 421
        self.assertGreater(worst, 0)

    def test_along_missing_or_zero_is_today(self):
        counts = {along: self.along_mesh(along)[1] for along in (None, 0, 0.5)}  # 0.5: the first layer height
        self.assertEqual(len(set(counts.values())), 1, counts)

    def test_along_clamped_to_body_size(self):
        self.assertEqual(self.along_mesh(50)[1], self.along_mesh(4)[1])

    def test_along_ignored_on_cornered_body(self):
        def bar(path):
            write_rects(path, [(-10, -5, 20, 10)])

        r, long, _, quads = self.along_mesh(2, write=bar)
        self.assertIn("gets no quad layers here; graded triangles", r.stderr)
        self.assertEqual(quads, [])
        self.assertEqual(long, self.along_mesh(0, write=bar)[1])

    def test_along_ignored_with_two_skins_on_one_body(self):
        second = dict(skin(name="Skin2"), quads=True)
        r, elements, _, _ = self.along_mesh(2, skins=[second])
        self.assertEqual(elements, self.along_mesh(None, skins=[second])[1])
        self.assertNotIn("meshed again", r.stderr)

    def test_along_half_wire_has_no_inverted_element(self):
        # lowest minSICN at R 20 with the field from where the cut meets the layers 0.44 (2 mm) and 0.25 (4 mm); without
        # it 0.04 and 0.007, the rows of the layers broken at the cut. Elements at R 20: 758 today, 363 (2 mm), 266 (4
        # mm); a field along the whole cut line made 1383 and 1318 (measured 2026-12-04)
        for radius in (5, 10, 20):
            _, today, _, _ = self.along_mesh(0, radius=radius, half=True)
            for along in (2, 4):
                with self.subTest(radius=radius, along=along):
                    _, elements, worst, quads = self.along_mesh(along, radius=radius, half=True)
                    self.assertGreater(worst, 0.1)
                    self.assertGreater(len(quads), 0)
                    self.assertLess(elements, today)

    def test_along_faceting_note(self):
        note = (
            "Skin Layer Skin: MAT_ID 1: the size along the surface (2 mm) is more than half the tightest radius of its"
            " surface (3 mm); the surface will look faceted"
        )
        self.assertIn(note, self.along_mesh(2, radius=3, depth=0.2)[0].stderr)
        self.assertNotIn("faceted", self.along_mesh(2)[0].stderr)

    def test_along_sizes_rules(self):
        along_sizes = meshcommon.along_sizes
        e = {"name": "S", "mat_ids": [1, 2], "depth": 1.0, "per_depth": 2.0, "layer": 3.0, "quads": True, "along": 2.0}
        self.assertEqual(along_sizes([e], {1: 4.0, 2: 1.5}, {1, 2}), {1: 2.0, 2: 1.5})
        self.assertEqual(along_sizes([e], {1: 4.0, 2: 0.4}, {1, 2}), {1: 2.0})  # not at or below the first height
        self.assertEqual(along_sizes([e], {1: 4.0, 2: 1.5}, {1}), {1: 2.0})  # 2 gets no layers
        self.assertEqual(along_sizes([e], {1: 4.0, 2: 1.5}, {1, 2}, off=[1]), {2: 1.5})
        self.assertEqual(along_sizes([e, dict(e, mat_ids=[1], along=0)], {1: 4.0, 2: 1.5}, {1, 2}), {2: 1.5})
        self.assertEqual(along_sizes([dict(e, quads=False)], {1: 4.0, 2: 1.5}, {1, 2}), {})
        self.assertEqual(along_sizes([dict(e, along=0.5)], {1: 4.0, 2: 1.5}, {1, 2}), {})

    ALONG_NOTE = (
        "NOTE: Skin Layer Skin: MAT_ID 1 got no clean layers with the size along the surface; meshed again without it"
    )
    # prints the job["along"] that the check after meshing sees
    SEE_ALONG = "exec(%r)" % (
        "real = meshcommon.check_along\n"
        "def check_along(job, dim):\n"
        "    print('ALONG', job.get('along'), file=sys.stderr)\n"
        "    real(job, dim)\n"
        "meshcommon.check_along = check_along\n"
    )
    # the check after meshing finds an inverted element once
    INVERTED_ONCE = "exec(%r)" % (
        "real = meshcommon._worst\n"
        "def worst(dim, tags):\n"
        "    meshcommon._worst = real\n"
        "    return -0.1\n"
        "meshcommon._worst = worst\n"
    )
    # the first pass fails on the size along the surface, the second on the air; each pass prints what it was given
    ALONG_THEN_AIR = "exec(%r)" % (
        "real = meshcommon.generate\n"
        "calls = []\n"
        "def generate(job, dim):\n"
        "    calls.append(1)\n"
        "    print('PASS', len(calls), job.get('along_off'), sorted(job.get('along', {})), file=sys.stderr)\n"
        "    if len(calls) == 1:\n"
        "        raise meshcommon.AlongFailed({1: 'Skin'})\n"
        "    if len(calls) == 2:\n"
        "        raise meshcommon.AirFailed('air')\n"
        "    real(job, dim)\n"
        "meshcommon.generate = generate\n"
    )

    def test_along_check_passes_a_clean_job(self):
        r, _, _, _ = self.along_mesh(2, patch=self.SEE_ALONG)
        self.assertIn("ALONG {1: 'Skin'}", r.stderr)
        self.assertNotIn("meshed again", r.stderr)

    def test_along_restart_when_gmsh_fails_the_quads(self):
        today, long = self.along_mesh(0)[1], self.along_mesh(2)[1]
        r, elements, worst, quads = self.along_mesh(2, patch=self.FAIL_ONCE)
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
        self.assertNotIn("graded triangles instead", r.stderr)  # the fallback does not run with the long size
        assert_like_today(elements, today, long)
        self.assertGreater(len(quads), 0)  # the second pass builds them
        self.assertGreater(worst, 0)

    def test_along_restart_on_inverted_element(self):
        today, long = self.along_mesh(0)[1], self.along_mesh(2)[1]
        r, elements, _, quads = self.along_mesh(2, patch=self.INVERTED_ONCE)
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
        assert_like_today(elements, today, long)
        self.assertGreater(len(quads), 0)

    def test_along_off_survives_the_air_restart(self):
        today, long = self.along_mesh(0)[1], self.along_mesh(2)[1]
        r, elements, _, _ = self.along_mesh(2, patch=self.ALONG_THEN_AIR)
        self.assertIn("PASS 1 None [1]", r.stderr)
        self.assertIn("PASS 2 [1] []", r.stderr)
        self.assertIn("PASS 3 [1] []", r.stderr)  # the air's restart keeps it
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
        assert_like_today(elements, today, long)

    # every pass fails on the size along the surface of MAT_ID 1, even once it is off
    ALONG_ALWAYS = "exec(%r)" % (
        "def generate(job, dim):\n    raise meshcommon.AlongFailed({1: 'Skin'})\nmeshcommon.generate = generate\n"
    )

    def test_along_failing_again_is_an_error(self):
        # the second failure names no MAT_ID that is not off already: the job fails instead of meshing again forever
        write_sectors(self.geo("vol_1.brep"), (0, 20))
        entry = dict(skin(), quads=True, along=2.0)
        r = self.run_job(
            [self.body(1, "Wire", "vol_1.brep", size=4.0)], extra={"skin": [entry]}, patch=self.ALONG_ALWAYS
        )
        want = (
            "ERROR: Skin Layer Skin: MAT_ID 1 failed the size along the surface again after it was turned off; a limit"
            " of the tool, not of the drawing"
        )
        self.assertEqual(self.last_error(r), want)
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)

    def test_along_off_key_in_job_is_today(self):
        today = self.along_mesh(0)[1]
        r, elements, _, _ = self.along_mesh(2, job={"along_off": [1]})
        self.assertEqual(elements, today)
        self.assertNotIn("meshed again", r.stderr)

    def test_along_ring_and_core_keeps_the_long_size(self):
        # a wire R 20 drawn as a ring and a core r 10 under one MAT_ID: the core touches no layer curve, so it needs no
        # quads; the long size stays (along 2 ended on along 0's 1512 elements, meshed again, before)
        def ring_and_core(path):
            write_sectors(path, (0, 10), (10, 20))

        _, today, _, _ = self.along_mesh(0, write=ring_and_core)
        r, elements, worst, quads = self.along_mesh(2, write=ring_and_core)
        self.assertNotIn("meshed again", r.stderr)
        self.assertLess(elements, today)
        self.assertGreater(len(quads), 0)
        self.assertGreater(worst, 0)

    def test_along_faceting_note_not_kept_after_a_restart(self):
        # the restart meshes without the long size: the final mesh is not faceted, so no faceting note
        r = self.along_mesh(2, radius=3, depth=0.2, patch=self.INVERTED_ONCE)[0]
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
        self.assertNotIn("faceted", r.stderr)

    # the first pass fails on the size along the surface; each pass prints whether its job is bare (no air)
    BARE_ONCE = "exec(%r)" % (
        "real = meshcommon.generate\n"
        "calls = []\n"
        "def generate(job, dim):\n"
        "    calls.append(1)\n"
        "    print('PASS', len(calls), 'bare', job.get('bare'), file=sys.stderr)\n"
        "    if len(calls) == 1:\n"
        "        raise meshcommon.AlongFailed({1: 'Skin'})\n"
        "    real(job, dim)\n"
        "meshcommon.generate = generate\n"
    )

    def test_along_restart_keeps_a_bare_job_bare(self):
        write_sectors(self.geo("vol_1.brep"), (0, 20))
        entry = dict(skin(), quads=True, along=2.0)
        r = self.run_job([self.body(1, "Wire", "vol_1.brep", size=4.0)], extra={"skin": [entry]}, patch=self.BARE_ONCE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PASS 1 bare True", r.stderr)
        self.assertIn("PASS 2 bare True", r.stderr)
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)

    # ---- the quad-layer ring of a cornered body ("ring" in a skin entry): δ 1, 2/δ, 3δ, ratio 1.2, body size 4, air 8

    BAR_40 = polygon([(-20, -5), (20, -5), (20, 5), (-20, 5)])
    FIT_NOTE = (
        "Skin Layer Skin: MAT_ID 1: the quad-layer ring did not fit the meshed geometry; graded triangles instead"
    )
    # prints the types of the size fields that the mesher made, before it meshes
    SEE_FIELDS = "exec(%r)" % (
        "import gmsh\n"
        "real = meshcommon.generate\n"
        "def generate(job, dim):\n"
        "    f = gmsh.model.mesh.field\n"
        "    print('FIELDS', sorted(f.getType(t) for t in f.list()), file=sys.stderr)\n"
        "    print('RINGED', sorted(job.get('ringed', {})), file=sys.stderr)\n"
        "    real(job, dim)\n"
        "meshcommon.generate = generate\n"
    )

    def ring_job(self, loops, box, along=0.0, ring=True, ring_loops=None, plane="XY", patch=None, job=None):
        """Mesh the body bounded by the skinring outline loops at size 4 in the air rectangle box (x, y, w, h) at size
        8, with a Skin Layer with quad layers (δ 1, 2/δ, 3δ, ratio 1.2) and "along", and, when ring, the "ring" that
        skinring.build makes of ring_loops (default: loops). plane "ZX" turns everything into y = 0; job: more job keys.
        Returns (the run, the ring)."""
        built = skinring.build(ring_loops or loops, 3.0)
        write_outline(self.geo("vol_1.brep"), loops, plane)
        x, y, w, h = (box[1], box[0], box[3], box[2]) if plane == "ZX" else box  # write_rects: (x, y) -> (x, 0, y)
        write_rects(self.geo("air.brep"), [(x, y, w, h)], plane)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 8.0}
        entry = dict(skin(), quads=True, ratio=1.2, along=along)
        if ring:
            write_ring(self.geo("skin_ring_1_1.brep"), built, plane)
            pieces = [{"corners": [list(to_plane(c, plane)) for c in p.corners]} for p in built.pieces]
            entry["ring"] = [{"mat_id": 1, "file": "geometry/skin_ring_1_1.brep", "pieces": pieces}]
        body = self.body(1, "Body", "vol_1.brep", size=4.0)
        return self.run_job([body], air=air, extra={"skin": [entry], **(job or {})}, patch=patch), built

    def ring_stats(self):
        """Of the mesh: {"elements" of the body, "quads", "pieces": its faces holding quads, "mixed": its faces
        holding quads and triangles, "worst" minSICN in the "pieces" / "core" (its other faces) / "air"}."""
        out = {"elements": 0, "quads": 0, "pieces": 0, "mixed": 0}
        worst = {"pieces": math.inf, "core": math.inf, "air": math.inf}
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
            self._ring_stats(out, worst)
        finally:
            gmsh.finalize()
        return out | {"worst": worst}

    @staticmethod
    def _ring_stats(out, worst):
        for group in (1, 2):
            for e in gmsh.model.getEntitiesForPhysicalGroup(2, group):
                types, tags = gmsh.model.mesh.getElements(2, e)[:2]
                names = [gmsh.model.mesh.getElementProperties(t)[0] for t in types]
                quads = sum(len(ts) for n, ts in zip(names, tags) if n.startswith("Quadrilateral"))
                every = [int(t) for ts in tags for t in ts]
                where = "air" if group == 2 else "pieces" if quads else "core"
                if every:
                    worst[where] = min(worst[where], min(gmsh.model.mesh.getElementQualities(every, "minSICN")))
                if group == 1:
                    out["elements"] += len(every)
                    out["quads"] += quads
                    out["pieces"] += bool(quads)
                    out["mixed"] += bool(quads) and quads < len(every)

    def assert_clean(self, stats):
        """No element of the body below minSICN 0.15 (the spike's quads: 0.20 and more), none inverted in the air."""
        self.assertGreater(min(stats["worst"]["pieces"], stats["worst"]["core"]), 0.15, stats)
        self.assertGreater(stats["worst"]["air"], 0, stats)

    def test_ring_bar_has_four_layers_of_quads(self):
        r, ring = self.ring_job([self.BAR_40], (-40, -25, 80, 50), patch=self.SEE_FIELDS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("graded triangles", r.stderr)
        self.assertNotIn("BoundaryLayer", r.stderr)
        self.assertIn("RINGED [1]", r.stderr)
        stats = self.ring_stats()
        self.assertEqual((stats["pieces"], stats["mixed"]), (4, 0), stats)
        self.assertEqual(stats["quads"], 4 * (2 * 80 + 2 * 20), stats)  # 4 layers, 0.5 mm along the surface
        self.assert_clean(stats)  # spike: 0.20 in the pieces

    def test_ring_steps_follow_the_ratio(self):
        ring_steps = meshcommon.ring_steps
        self.assertEqual(ring_steps(1.0, 2.0, 3.0, 1.2), approx([x / 2.684 for x in (0.5, 1.1, 1.82, 2.684)]))
        self.assertEqual(ring_steps(1.0, 1.0, 3.0, 1.0), approx([1 / 3, 2 / 3, 1.0]))
        self.assertEqual(ring_steps(1.0, 0.2, 3.0, 1.2), [])
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        corner, inset = (20, -5, 0), (17, -2, 0)  # the mitre at the corner (20, -5)
        length = math.dist(corner, inset)
        nodes = {p for q in self.quads_of(1) for p in q}
        on = sorted(math.dist(p, corner) / length for p in nodes if abs(p[0] + p[1] - 15) < 1e-6 and p[0] >= 17 - 1e-9)
        self.assertEqual(on, approx([0.0] + ring_steps(1.0, 2.0, 3.0, 1.2), abs=1e-6))

    def test_ring_steps_with_smoothing(self):
        # the user's Smoothing Steps (10) do not move the ring's layers
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), job={"options": {"Mesh.Smoothing": 10}})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        steps = [0.0] + meshcommon.ring_steps(1.0, 2.0, 3.0, 1.2)
        nodes = {p for q in self.quads_of(1) for p in q}
        corner, inset = (20, -5, 0), (17, -2, 0)  # the mitre at the corner (20, -5)
        length = math.dist(corner, inset)
        on = sorted(math.dist(p, corner) / length for p in nodes if abs(p[0] + p[1] - 15) < 1e-6 and p[0] >= 17 - 1e-9)
        self.assertEqual(on, approx(steps, abs=1e-6))
        mid = sorted(p[0] + 20 for p in nodes if abs(p[1]) < 1e-6 and p[0] < 0)  # across the left side at mid height
        self.assertEqual(mid, approx([3 * x for x in steps], abs=1e-6))

    def test_ring_takes_the_size_along(self):
        counts = {}
        for along in (0.0, 2.0):
            r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), along=along)
            self.assertEqual(r.returncode, 0, r.stderr)
            stats = self.ring_stats()
            self.assertEqual(stats["quads"], 4 * (2 * 40 / max(along, 0.5) + 2 * 10 / max(along, 0.5)), stats)
            self.assert_clean(stats)
            counts[along] = stats["elements"]
        # 1214 -> 284 (measured 2026-12-04): the quads alone go from 800 to 200. The spike's 2840 -> 336 grew the core
        # over 8 mm, the mesher over 2 skin depths
        self.assertLess(counts[2.0], 0.3 * counts[0.0], counts)

    def test_ring_shapes(self):
        hexagon = [(15 * math.cos(math.radians(60 * k)), 15 * math.sin(math.radians(60 * k))) for k in range(6)]
        cases = {
            "L": ([polygon([(0, 0), (30, 0), (30, 10), (10, 10), (10, 30), (0, 30)])], (-20, -20, 70, 70)),
            "hexagon": ([polygon(hexagon)], (-35, -35, 70, 70)),
            "trapezoid": ([polygon([(-6, 0), (6, 0), (4, 20), (-4, 20)])], (-25, -20, 50, 60)),
            "rounded bar": ([rounded(40, 12, 4)], (-40, -26, 80, 52)),
            "half bar": ([polygon([(0, -5), (20, -5), (20, 5), (0, 5)], cuts={3})], (0, -25, 40, 50)),
            "quarter bar": ([polygon([(0, 0), (20, 0), (20, 5), (0, 5)], cuts={0, 3})], (0, 0, 40, 25)),
            "tube": (
                [polygon([(-15, -15), (15, -15), (15, 15), (-15, 15)]), polygon([(-5, -5), (-5, 5), (5, 5), (5, -5)])],
                (-35, -35, 70, 70),
            ),
            "bar in ZX": ([self.BAR_40], (-40, -25, 80, 50)),
            "half bar in ZX": ([polygon([(0, -5), (20, -5), (20, 5), (0, 5)], cuts={3})], (0, -25, 40, 50)),
        }
        for name, (loops, box) in cases.items():
            with self.subTest(name):
                zx = "ZX" in name
                r, ring = self.ring_job(loops, box, plane="ZX" if zx else "XY")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("graded triangles", r.stderr)
                normal = (0, 1, 0) if zx else (0, 0, 1)
                self.assertEqual(clockwise(os.path.join(self.dir, "pre_geom2D.msh"), normal), 0)
                stats = self.ring_stats()
                self.assertEqual((stats["pieces"], stats["mixed"]), (len(ring.pieces), 0), stats)
                self.assert_clean(stats)

    def test_ring_sharp_corners_keep_their_quads(self):
        # wedges with a corner sharper than 30 degrees: the quads at the mitre are skewed (their least angle half the
        # corner's: minSICN 0.015 at 20 degrees, 0.001 at 5, spike of 2026-12-08), none turned over
        for angle, length in ((20, 40), (5, 150)):
            with self.subTest(angle):
                top = (length, length * math.tan(math.radians(angle)))
                box = (-length / 2, -length / 2, 2 * length, 2 * length)
                r, ring = self.ring_job([polygon([(0, 0), (length, 0), top])], box)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("graded triangles", r.stderr)
                self.assertEqual(clockwise(os.path.join(self.dir, "pre_geom2D.msh"), (0, 0, 1)), 0)
                stats = self.ring_stats()
                self.assertEqual((stats["pieces"], stats["mixed"]), (3, 0), stats)
                self.assertGreater(min(stats["worst"].values()), 0, stats)

    def test_ring_that_does_not_fit_falls_back(self):
        wider = polygon([(-21, -6), (21, -6), (21, 6), (-21, 6)])
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), ring_loops=[wider], patch=self.SEE_FIELDS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count(self.FIT_NOTE), 1, r.stderr)
        self.assertNotIn(self.RING_NOTE, r.stderr)
        self.assertNotIn("BoundaryLayer", r.stderr)
        self.assertIn("RINGED []", r.stderr)
        fallback = self.ring_stats()
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), ring=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        today = self.ring_stats()
        self.assertEqual((fallback["quads"], today["quads"]), (0, 0))
        # meshed again without the ring's curves: today's mesh, 1276 elements (measured 2026-12-04)
        self.assertEqual(fallback["elements"], today["elements"], (fallback, today))
        self.assert_clean(fallback)

    def test_smooth_wire_job_is_unchanged(self):
        # counts and notes of the round wire's quad job on main before the ring (b530edb, 2026-12-04)
        r = self.quad_job([self.WIRE])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("NOTE", r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), WIRE_COUNTS)

    def test_job_without_ring_key_is_today(self):
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), ring=False, patch=self.SEE_FIELDS)
        self.assertEqual(r.returncode, 0, r.stderr)
        note = "Skin Layer Skin: MAT_ID 1 gets no quad layers here; graded triangles instead"
        self.assertIn(note, r.stderr)
        self.assertNotIn("did not fit", r.stderr)
        self.assertIn("RINGED []", r.stderr)
        self.assertEqual(self.ring_stats()["quads"], 0)

    RING_NOTE = (
        "NOTE: Skin Layer Skin: MAT_ID 1 got no clean quad layers at its corners; meshed again with graded triangles"
    )
    # the check after meshing finds an inverted element on the first two calls; each pass prints the keys it was given
    INVERTED_TWICE = "exec(%r)" % (
        "real = meshcommon._worst\n"
        "seen = []\n"
        "def worst(dim, tags):\n"
        "    seen.append(1)\n"
        "    return -0.1 if len(seen) <= 2 else real(dim, tags)\n"
        "meshcommon._worst = worst\n"
        "real_generate = meshcommon.generate\n"
        "calls = []\n"
        "def generate(job, dim):\n"
        "    calls.append(1)\n"
        "    print('PASS', len(calls), job.get('along_off'), job.get('ring_off'), file=sys.stderr)\n"
        "    real_generate(job, dim)\n"
        "meshcommon.generate = generate\n"
    )
    # every pass fails the ring of MAT_ID 1, even once it is off
    RING_ALWAYS = "exec(%r)" % (
        "def generate(job, dim):\n    raise meshcommon.RingFailed({1: 'Skin'})\nmeshcommon.generate = generate\n"
    )
    # the first pass fails on the size along the surface of the wire (2), the second on the ring of the bar (1)
    ALONG_THEN_RING = "exec(%r)" % (
        "real = meshcommon.generate\n"
        "calls = []\n"
        "def generate(job, dim):\n"
        "    calls.append(1)\n"
        "    print('PASS', len(calls), job.get('along_off'), job.get('ring_off'), file=sys.stderr)\n"
        "    if len(calls) == 1:\n"
        "        raise meshcommon.AlongFailed({2: 'Skin'})\n"
        "    if len(calls) == 2:\n"
        "        raise meshcommon.RingFailed({1: 'Skin'})\n"
        "    real(job, dim)\n"
        "meshcommon.generate = generate\n"
    )

    def test_ring_restart_on_inverted_element(self):
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), patch=self.INVERTED_ONCE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count(self.RING_NOTE), 1, r.stderr)
        self.assertNotIn("did not fit", r.stderr)
        stats = self.ring_stats()
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), ring=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        today = self.ring_stats()
        self.assertEqual((stats["quads"], today["quads"]), (0, 0))
        assert_like_today(stats["elements"], today["elements"])
        self.assert_clean(stats)

    def test_ring_restart_when_gmsh_names_no_body(self):
        # gmsh fails once (FAIL_ONCE) and does not say which body: one note for the rings of both bars, no note blaming
        # each MAT_ID
        bars = [self.BAR_40, polygon([(-20, 15), (20, 15), (20, 25), (-20, 25)])]
        bodies, rings = [], []
        for m, bar in enumerate(bars, 1):
            built = skinring.build([bar], 3.0)
            write_outline(self.geo(f"vol_{m}.brep"), [bar])
            write_ring(self.geo(f"skin_ring_1_{m}.brep"), built)
            pieces = [{"corners": [list(to_plane(c, "XY")) for c in p.corners]} for p in built.pieces]
            rings.append({"mat_id": m, "file": f"geometry/skin_ring_1_{m}.brep", "pieces": pieces})
            bodies.append(self.body(m, f"Bar{m}", f"vol_{m}.brep", size=4.0))
        write_rects(self.geo("air.brep"), [(-40, -25, 80, 75)])
        air = {"name": "Air", "mat_id": 3, "file": "geometry/air.brep", "size": 8.0}
        entry = dict(skin(mat_ids=(1, 2)), quads=True, ratio=1.2, along=0.0, ring=rings)
        r = self.run_job(bodies, air=air, extra={"skin": [entry]}, patch=self.FAIL_ONCE)
        self.assertEqual(r.returncode, 0, r.stderr)
        note = (
            "NOTE: Skin Layer: the meshing failed without naming a body, so the quad layers at the corners of all 2"
            " bodies with them were turned off; meshed again with graded triangles"
        )
        self.assertEqual(r.stderr.count(note), 1, r.stderr)
        self.assertNotIn("got no clean quad layers", r.stderr)
        self.assertEqual(self.ring_stats()["quads"], 0)

    def test_ring_with_along_fails_first_to_no_along_then_to_triangles(self):
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), along=2.0, patch=self.INVERTED_TWICE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PASS 1 None None", r.stderr)
        self.assertIn("PASS 2 [1] None", r.stderr)
        self.assertIn("PASS 3 [1] [1]", r.stderr)
        self.assertNotIn("PASS 4", r.stderr)
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
        self.assertEqual(r.stderr.count(self.RING_NOTE), 1, r.stderr)
        self.assertLess(r.stderr.index(self.ALONG_NOTE), r.stderr.index(self.RING_NOTE))
        stats = self.ring_stats()
        self.assertEqual(stats["quads"], 0)
        self.assert_clean(stats)

    def test_ring_failing_again_is_an_error(self):
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), patch=self.RING_ALWAYS)
        want = (
            "ERROR: Skin Layer Skin: MAT_ID 1 failed again after its quad layers were turned off; a limit of the tool,"
            " not of the drawing"
        )
        self.assertEqual(self.last_error(r), want)
        self.assertEqual(r.stderr.count(self.RING_NOTE), 1, r.stderr)

    def test_ring_off_key_is_today(self):
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), job={"ring_off": [1]}, patch=self.SEE_FIELDS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("RINGED []", r.stderr)
        self.assertNotIn("meshed again", r.stderr)
        self.assertNotIn("did not fit", r.stderr)
        off = self.ring_stats()
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), ring=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(off, self.ring_stats())

    def test_ring_restart_keeps_along_off_of_another_body(self):
        # a bar (1) with its ring and a round wire (2) with the size along the surface, under one Skin Layer
        built = skinring.build([self.BAR_40], 3.0)
        write_outline(self.geo("vol_1.brep"), [self.BAR_40])
        write_disks(self.geo("vol_2.brep"), (0, 20, 5))
        write_rects(self.geo("air.brep"), [(-40, -25, 80, 70)])
        write_ring(self.geo("skin_ring_1_1.brep"), built)
        air = {"name": "Air", "mat_id": 3, "file": "geometry/air.brep", "size": 8.0}
        entry = dict(skin(mat_ids=(1, 2)), quads=True, ratio=1.2, along=2.0)
        pieces = [{"corners": [list(to_plane(c, "XY")) for c in p.corners]} for p in built.pieces]
        entry["ring"] = [{"mat_id": 1, "file": "geometry/skin_ring_1_1.brep", "pieces": pieces}]
        bodies = [self.body(1, "Bar", "vol_1.brep", size=4.0), self.body(2, "Wire", "vol_2.brep", size=4.0)]
        r = self.run_job(bodies, air=air, extra={"skin": [entry]}, patch=self.ALONG_THEN_RING)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PASS 1 None None", r.stderr)
        self.assertIn("PASS 2 [2] None", r.stderr)
        self.assertIn("PASS 3 [2] [1]", r.stderr)
        self.assertEqual(r.stderr.count(self.RING_NOTE), 1, r.stderr)
        self.open_msh()
        self.assertNotIn("Quadrilateral 4", self.element_counts(1))

    # ---- the ring's neighbours

    def ringed_bar(self, m, loops, along=0.0):
        """Write the body bounded by the skinring outline loops (geometry/vol_<m>.brep, size 4) and its ring
        (geometry/skin_ring_<m>.brep); returns (the body, its own Skin Layer entry Skin<m> with the ring: δ 1, 2/δ,
        3δ, ratio 1.2, along)."""
        built = skinring.build(loops, 3.0)
        write_outline(self.geo(f"vol_{m}.brep"), loops)
        write_ring(self.geo(f"skin_ring_{m}.brep"), built)
        entry = dict(skin(f"Skin{m}", mat_ids=(m,)), quads=True, ratio=1.2, along=along)
        pieces = [{"corners": [list(to_plane(c, "XY")) for c in p.corners]} for p in built.pieces]
        entry["ring"] = [{"mat_id": m, "file": f"geometry/skin_ring_{m}.brep", "pieces": pieces}]
        return self.body(m, f"Body{m}", f"vol_{m}.brep", size=4.0), entry

    def group_stats(self, *groups):
        """{group: (its quads, its lowest minSICN)} of the open mesh."""
        out = {}
        for group in groups:
            quads, every = 0, []
            for e in gmsh.model.getEntitiesForPhysicalGroup(2, group):
                types, tags = gmsh.model.mesh.getElements(2, e)[:2]
                for t, ts in zip(types, tags):
                    quads += len(ts) if gmsh.model.mesh.getElementProperties(t)[0].startswith("Quadrilateral") else 0
                    every += [int(x) for x in ts]
            out[group] = (quads, min(gmsh.model.mesh.getElementQualities(every, "minSICN")))
        return out

    def nodes_on(self, test):
        """The nodes of the open mesh whose (x, y, z) passes test."""
        tags, coords = gmsh.model.mesh.getNodes()[:2]
        return [coords[3 * k : 3 * k + 3] for k in range(len(tags)) if test(coords[3 * k : 3 * k + 3])]

    def test_two_ringed_bars_touching(self):
        # bar 1 below y = 5 with 2 mm along its surface, bar 2 above it with 1 mm: the shared side takes 1 mm on both
        one, skin1 = self.ringed_bar(1, [self.BAR_40], along=2.0)
        two, skin2 = self.ringed_bar(2, [polygon([(-20, 5), (20, 5), (20, 15), (-20, 15)])], along=1.0)
        write_rects(self.geo("air.brep"), [(-40, -25, 80, 60)])
        air = {"name": "Air", "mat_id": 9, "file": "geometry/air.brep", "size": 8.0}
        r = self.run_job([one, two], air=air, extra={"skin": [skin1, skin2]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("NOTE", r.stderr)
        self.open_msh()
        shared = self.nodes_on(lambda p: abs(p[1] - 5) < 1e-9 and -20 - 1e-9 <= p[0] <= 20 + 1e-9)
        self.assertEqual(len(shared), 41)  # 40 elements of 1 mm
        stats = self.group_stats(1, 2, 9)
        # 4 layers: bar 1 has 40 + 20 + 2 x 5 along its sides, bar 2 40 + 40 + 2 x 10
        self.assertEqual((stats[1][0], stats[2][0]), (4 * 70, 4 * 100), stats)
        self.assertGreater(min(stats[1][1], stats[2][1]), 0.15, stats)
        self.assertGreater(stats[9][1], 0, stats)

    def test_transfinite_edges_on_a_layer_curve(self):
        # 11 nodes asked on the bar's bottom side: 10 quads along that piece, 0.5 mm along the others
        edge = self.edge_item("Long", [((-20, -5, 0), (20, -5, 0))], 10)
        r, _ = self.ring_job([self.BAR_40], (-40, -25, 80, 50), job={"transfinite": {"bodies": [], "edges": [edge]}})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("NOTE", r.stderr)
        stats = self.ring_stats()
        self.assertEqual((stats["pieces"], stats["mixed"]), (4, 0), stats)
        self.assertEqual(stats["quads"], 4 * (10 + 80 + 2 * 20), stats)
        # the core's triangles grow from 0.5 mm and meet the 4 mm steps of that inset: 0.10 there (measured
        # 2026-12-04), 0.20 in the pieces
        self.assertGreater(stats["worst"]["pieces"], 0.15, stats)
        self.assertGreater(min(stats["worst"]["core"], stats["worst"]["air"]), 0, stats)
        self.open_msh()
        self.assertEqual(len(self.nodes_on(lambda p: abs(p[1] + 5) < 1e-9 and abs(p[0]) <= 20 + 1e-9)), 11)
        self.assertEqual(len(self.nodes_on(lambda p: abs(p[1] + 2) < 1e-9 and abs(p[0]) <= 17 + 1e-9)), 11)

    HALF_BAR = polygon([(0, -5), (20, -5), (20, 5), (0, 5)], cuts={3})
    STEPS_ON_CUT = (
        "NOTE: Skin Layer Skin: MAT_ID 1: the layers' steps are used on the cut where a Transfinite Edges item is set"
    )

    def cut_item_job(self, patch=None):
        """The half bar on the model's edge x = 0 with a Transfinite Edges item of 10 elements on that cut, which the
        ring splits into three curves (3 + 4 + 3)."""
        edge = self.edge_item("Cut", [((0, -5, 0), (0, 5, 0))], 10)
        job = {"transfinite": {"bodies": [], "edges": [edge]}}
        return self.ring_job([self.HALF_BAR], (0, -25, 40, 50), job=job, patch=patch)[0]

    def test_transfinite_edges_on_a_cut_keeps_the_layers_steps(self):
        r = self.cut_item_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count(self.STEPS_ON_CUT), 1, r.stderr)
        self.assertNotIn("graded triangles", r.stderr)
        self.assertEqual(clockwise(os.path.join(self.dir, "pre_geom2D.msh"), (0, 0, 1)), 0)
        stats = self.ring_stats()
        self.assertEqual((stats["pieces"], stats["mixed"]), (3, 0), stats)
        self.assertGreater(min(stats["worst"]["pieces"], stats["worst"]["core"], stats["worst"]["air"]), 0, stats)
        self.open_msh()
        # the cut: 4 layers on each piece's end and the item's 4 elements between them
        self.assertEqual(len(self.nodes_on(lambda p: abs(p[0]) < 1e-9 and abs(p[1]) <= 5 + 1e-9)), 13)

    def test_transfinite_failure_of_a_ring_is_meshed_again_as_triangles(self):
        # without the fix of the cut's counts gmsh cannot make a piece transfinite: the ring is turned off, not an error
        r = self.cut_item_job(patch="meshcommon.ring_counts = lambda ringed, tf_curves: None")
        self.assertEqual(r.returncode, 0, r.stderr)
        # gmsh's warning names a face, not a body: the one note, not MAT_ID 1's
        note = (
            "NOTE: Skin Layer: the meshing failed without naming a body, so the quad layers at the corners of the body"
            " with them were turned off; meshed again with graded triangles"
        )
        self.assertEqual(r.stderr.count(note), 1, r.stderr)
        self.assertNotIn(self.RING_NOTE, r.stderr)
        self.assertNotIn("ERROR", r.stderr)
        self.assertEqual(self.ring_stats()["quads"], 0)

    def test_ring_whose_first_layer_is_higher_than_its_depth(self):
        bar, entry = self.ringed_bar(1, [self.BAR_40])
        entry["per_depth"] = 0.2  # a first layer of 5 mm in a 3 mm layer
        write_rects(self.geo("air.brep"), [(-40, -25, 80, 50)])
        air = {"name": "Air", "mat_id": 9, "file": "geometry/air.brep", "size": 8.0}
        r = self.run_job([bar], air=air, extra={"skin": [entry]})
        self.assertEqual(r.returncode, 0, r.stderr)
        note = "Skin Layer Skin1: MAT_ID 1: the first layer is higher than the layer depth; graded triangles instead"
        self.assertEqual(r.stderr.count(note), 1, r.stderr)
        self.assertNotIn("did not fit", r.stderr)
        self.open_msh()
        self.assertNotIn("Quadrilateral 4", self.element_counts(1))

    def test_structured_neighbour_sets_the_count(self):
        # a structured block 10 x 10 (5 elements a side) against the bar's right side: the piece there takes its 5
        bar, entry = self.ringed_bar(1, [self.BAR_40])
        write_rects(self.geo("vol_3.brep"), [(20, -5, 10, 10)])
        write_rects(self.geo("air.brep"), [(-40, -25, 90, 50)])
        air = {"name": "Air", "mat_id": 9, "file": "geometry/air.brep", "size": 8.0}
        tf = {
            "bodies": self.structured(("Block", 3)),
            "edges": [self.edge_item("tedge_1", square_lines(20, -5, 10, 10), 5)],
        }
        block = self.body(3, "Block", "vol_3.brep", size=4.0)
        r = self.run_job([bar, block], air=air, transfinite=tf, recombine=[3], extra={"skin": [entry]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("NOTE", r.stderr)
        self.open_msh()
        nodes1 = set(gmsh.model.mesh.getNodesForPhysicalGroup(2, 1)[0])
        nodes3 = set(gmsh.model.mesh.getNodesForPhysicalGroup(2, 3)[0])
        self.assertEqual(len(nodes1 & nodes3), 6, "the shared side has the block's 5 elements")
        stats = self.group_stats(1, 3)
        self.assertEqual(stats[3][0], 25, stats)
        self.assertEqual(stats[1][0], 4 * (80 + 80 + 20 + 5), stats)  # the right piece takes the block's 5
        self.assertGreater(stats[1][1], 0.15, stats)

    def test_recombined_neighbour_conforms(self):
        # a recombined block against the bar's right side sees the ring's nodes there, as the air does; with Blossom
        # full-quad too, which halves the steps of the block's own edges only
        bar, entry = self.ringed_bar(1, [self.BAR_40])
        write_rects(self.geo("vol_3.brep"), [(20, -5, 10, 10)])
        write_rects(self.geo("air.brep"), [(-40, -25, 90, 50)])
        air = {"name": "Air", "mat_id": 9, "file": "geometry/air.brep", "size": 8.0}
        block = self.body(3, "Block", "vol_3.brep", size=4.0)
        for algorithm in (1, 3):  # Blossom, Blossom full-quad
            with self.subTest(algorithm=algorithm):
                options = {"Mesh.RecombinationAlgorithm": algorithm}
                r = self.run_job([bar, block], air=air, recombine=[3], options=options, extra={"skin": [entry]})
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("NOTE", r.stderr)
                gmsh.initialize()
                try:
                    gmsh.option.setNumber("General.Terminal", 0)
                    gmsh.open(os.path.join(self.dir, "pre_geom2D.msh"))
                    stats = self.group_stats(1, 3)
                    shared = set(gmsh.model.mesh.getNodesForPhysicalGroup(2, 1)[0])
                    shared &= set(gmsh.model.mesh.getNodesForPhysicalGroup(2, 3)[0])
                finally:
                    gmsh.finalize()
                self.assertEqual(stats[1][0], 4 * (80 + 80 + 20 + 20), stats)
                self.assertGreater(min(stats[1][1], stats[3][1]), 0.15, stats)
                self.assertEqual(len(shared), 21, "the ring's 20 steps of 0.5 mm on the shared side")

    # ---- sliding motion: the fixed side goes to pre_geom2D.msh, the moving side to rotor_mesh2D.msh

    def files(self):
        return os.path.join(self.dir, "pre_geom2D.msh"), os.path.join(self.dir, "rotor_mesh2D.msh")

    def slide(self, name, id_, files, n, full=False, kind="rotational"):
        """A slide entry; its marker is geometry/marker_<id_>.brep."""
        return {
            "name": name,
            "kind": kind,
            "files": ["geometry/" + f for f in files],
            "marker": f"geometry/marker_{id_}.brep",
            "divisions": n,
            "slide_mat_id": id_,
            "full": full,
        }

    def slide_job(self, bodies, moving, slides, periodic=None, fine=None, keys=None):
        """Run a slide job: air from geometry/air.brep (fixed ID 10, moving 11), moving cell geometry/cell_1.brep.
        fine: (p, q), a line on the second periodic boundary meshed at size 1; the period must undo it.
        keys: more job keys."""
        sides = {"fixed": {"mat_id": 10, "name": "Air_fixed"}, "moving": {"mat_id": 11, "name": "Air_moving"}}
        air = {"sides": sides, "file": "geometry/air.brep", "size": 5.0}
        extra = {
            "rotor_file": self.files()[1],
            "moving": moving,
            "moving_cells": ["geometry/cell_1.brep"],
            "slides": slides,
            **(keys or {}),
        }
        if periodic:
            extra["periodic"] = periodic
        sizes = []
        if fine:
            write_line(self.geo("size_1.brep"), *fine)
            sizes = [{"name": "Fine", "size": 1.0, "files": ["geometry/size_1.brep"]}]
        return self.run_job(bodies, sizes=sizes, air=air, extra=extra)

    def motor_job(self, tooth=None, rotor=40, keys=None):
        """Full turn: stator ring 45..80 fixed (tooth: plus a tooth 42.5..45 between these two angles), rotor disc r 40
        (rotor) moving, air disc r 100, slide circle r 42.5 in two halves with 72 divisions, slide point at (42.5, 0).
        keys: more job keys."""
        write_sectors(self.geo("vol_1.brep"), (45, 80), *([(42.5, 45, *tooth)] if tooth else []))
        write_sectors(self.geo("vol_2.brep"), (0, rotor))
        write_sectors(self.geo("air.brep"), (0, 100))
        write_sectors(self.geo("cell_1.brep"), (0, 42.5))
        write_arc(self.geo("slide_20_1.brep"), 42.5, 0, 180)
        write_arc(self.geo("slide_20_2.brep"), 42.5, 180, 360)
        write_point(self.geo("marker_20.brep"), (42.5, 0, 0))
        bodies = [self.body(1, "Stator", "vol_1.brep", 5), self.body(2, "Rotor", "vol_2.brep", 5)]
        slide = self.slide("Slide", 20, ["slide_20_1.brep", "slide_20_2.brep"], 72, True)
        return self.slide_job(bodies, [2], [slide], keys=keys)

    def sector_job(self, stator=(82, 149, 0, 45)):
        """The 45° machine: shaft r < 30 and rotor 30..78 moving, stator fixed, air sector r 200, slide arc
        r 80.575 with 90 divisions, rotation period 45°."""
        write_sectors(self.geo("vol_1.brep"), stator)
        write_sectors(self.geo("vol_2.brep"), (0, 30, 0, 45))
        write_sectors(self.geo("vol_3.brep"), (30, 78, 0, 45))
        write_sectors(self.geo("air.brep"), (0, 200, 0, 45))
        write_sectors(self.geo("cell_1.brep"), (0, 80.575, 0, 45))
        write_arc(self.geo("slide_20_1.brep"), 80.575, 0, 45)
        write_point(self.geo("marker_20.brep"), (80.575, 0, 0))
        bodies = [self.body(k, n, f"vol_{k}.brep", 5) for k, n in ((1, "Stator"), (2, "Shaft"), (3, "Rotor"))]
        c = math.cos(math.pi / 4)
        fine = ((149 * c, 149 * c, 0), (200 * c, 200 * c, 0))  # the air edge at 45°
        period = {"kind": "rotation", "angle": 45.0, "start": 0.0}
        return self.slide_job(bodies, [2, 3], [self.slide("Slide", 20, ["slide_20_1.brep"], 90)], period, fine=fine)

    def on_circle(self, path, r):
        return sorted(
            tuple(round(x, 9) for x in p) for p in read_nodes(path).values() if abs(math.hypot(*p) - r) < 1e-6
        )

    def angles(self, points):
        return sorted(round(math.degrees(math.atan2(y, x)), 6) % 360 for x, y, _ in points)

    def test_full_circle_slide_has_n_nodes_on_both_sides(self):
        r = self.motor_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = (self.on_circle(f, 42.5) for f in self.files())
        self.assertEqual(len(fixed), 72)
        self.assertEqual(fixed, moving)
        for got, want in zip(self.angles(fixed), range(0, 360, 5)):
            self.assertAlmostEqual(got, want, places=6)

    def test_sliding_divisions_unchanged_with_air_grading(self):
        def on_slide(keys):
            r = self.motor_job(keys=keys)
            self.assertEqual(r.returncode, 0, r.stderr)
            return [len(self.on_circle(f, 42.5)) for f in self.files()]

        plain = on_slide(None)
        self.assertEqual(on_slide({"air_grading": [air_grading(mat_ids=(10, 11))]}), plain)
        self.assertEqual(plain, [72, 72])

    def test_rotor_file_has_slide_point_at_start_angle(self):
        r = self.motor_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, rotor = self.files()
        gmsh.initialize()
        self.addCleanup(gmsh.finalize)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(rotor)
        self.assertEqual(gmsh.model.getPhysicalGroups(0), [(0, 20)])
        self.assertEqual(gmsh.model.getPhysicalName(0, 20), "Slide")
        (point,) = gmsh.model.getEntitiesForPhysicalGroup(0, 20)
        types, _, nodes = gmsh.model.mesh.getElements(0, point)
        self.assertEqual((list(types), len(nodes[0])), ([15], 1))
        x, y, z = gmsh.model.mesh.getNode(nodes[0][0])[0]
        self.assertEqual((round(x, 9), round(y, 9) + 0.0, z), (42.5, 0, 0))
        gmsh.open(fixed)
        self.assertEqual(gmsh.model.getPhysicalGroups(0), [])

    def test_each_file_numbers_nodes_from_one(self):
        r = self.motor_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        for path in self.files():
            tags = read_nodes(path)
            self.assertEqual((min(tags), max(tags)), (1, len(tags)), path)

    def test_air_split_by_side(self):
        r = self.motor_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MAT_ID      10  Air_fixed", r.stdout)
        self.assertIn("MAT_ID      11  Air_moving", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "mesh.msh")))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "mesh.unv")))
        found = []
        for path in self.files():
            gmsh.initialize()
            try:
                gmsh.option.setNumber("General.Terminal", 0)
                gmsh.open(path)
                found.append({t: gmsh.model.getPhysicalName(2, t) for _, t in gmsh.model.getPhysicalGroups(2)})
                self.assertTrue(all(self.triangles(t) for t in found[-1]))
            finally:
                gmsh.finalize()
        self.assertEqual(found, [{1: "Stator", 10: "Air_fixed"}, {2: "Rotor", 11: "Air_moving"}])

    def test_air_side_without_elements_is_not_listed(self):
        r = self.motor_job(rotor=42.5)  # the rotor fills the moving cell: no moving air
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MAT_ID      10  Air_fixed", r.stdout)
        self.assertNotIn("Air_moving", r.stdout)
        fixed, moving = (self.on_circle(f, 42.5) for f in self.files())
        self.assertEqual(len(fixed), 72)
        self.assertEqual(fixed, moving)
        text = report(self.dir, os.path.join(self.dir, "job.json"))  # must not raise "has no elements"
        self.assertIn("no Air_moving", text)

    def test_sector_slide_and_periodic_edges_match(self):
        r = self.sector_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = (self.on_circle(f, 80.575) for f in self.files())
        self.assertEqual(len(fixed), 91)
        self.assertEqual(fixed, moving)
        for got, want in zip(self.angles(fixed), [k / 2 for k in range(91)]):
            self.assertAlmostEqual(got, want, places=6)
        for path in self.files():
            pts = read_nodes(path).values()
            start = sorted(round(x, 6) for x, y, _ in pts if abs(y) < 1e-9)
            end = sorted(round(math.hypot(x, y), 6) for x, y, _ in pts if abs(x - y) < 1e-7)
            self.assertGreater(len(start), 10)
            self.assertEqual(start, end, path)

    def test_body_vertex_on_slide_circle_keeps_n_nodes(self):
        r = self.motor_job(tooth=(10, 20))  # on the 5° grid
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = (self.on_circle(f, 42.5) for f in self.files())
        self.assertEqual(len(fixed), 72)
        self.assertEqual(fixed, moving)
        for got, want in zip(self.angles(fixed), range(0, 360, 5)):
            self.assertAlmostEqual(got, want, places=6)

    def test_body_vertex_between_two_divisions_fails_cleanly(self):
        last = self.last_error(self.motor_job(tooth=(12, 20)))
        self.assertIn("sliding interface Slide: slide_20_1.brep: the point at (41.571", last)
        self.assertIn("at 12° lies between two divisions along the motion", last)
        self.assertIn("seam of a round body face", last)
        self.assertIn("(every 5°)", last)

    def test_nonperiodic_geometry_fails_cleanly(self):
        r = self.sector_job(stator=(82, 149, 0, 30))  # cut by 0° but not by 45°
        self.assertTrue(self.last_error(r).startswith("ERROR: periodic boundaries do not match"), r.stderr)

    def test_linear_two_slides_and_translation_period(self):
        """Case 16: a mover between two stators, two slide lines, the period is the 80 mm air box length."""
        write_rects(self.geo("vol_1.brep"), [(0, 0, 80, 20)])
        write_rects(self.geo("vol_2.brep"), [(0, 40, 80, 20)])
        write_rects(self.geo("vol_3.brep"), [(0, 24, 80, 12)])
        write_rects(self.geo("air.brep"), [(0, 0, 80, 60)])
        write_rects(self.geo("cell_1.brep"), [(0, 22, 80, 16)])
        slides = []
        for id_, y in ((20, 22), (21, 38)):
            write_line(self.geo(f"slide_{id_}_1.brep"), (0, y, 0), (80, y, 0))
            write_point(self.geo(f"marker_{id_}.brep"), (0, y, 0))
            slides.append(self.slide(f"Slide_{y}", id_, [f"slide_{id_}_1.brep"], 32, kind="linear"))
        bodies = [self.body(k, n, f"vol_{k}.brep", 5) for k, n in ((1, "Bottom"), (2, "Top"), (3, "Mover"))]
        period = {"kind": "translation", "vector": [80.0, 0.0, 0.0], "start": 0.0}
        r = self.slide_job(bodies, [3], slides, period, fine=((80, 0, 0), (80, 20, 0)))
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = []
        for path in self.files():
            pts = [tuple(round(x, 9) for x in p) for p in read_nodes(path).values()]
            lines.append([sorted(p for p in pts if abs(p[1] - y) < 1e-9) for y in (22, 38)])
            self.assertEqual([len(line) for line in lines[-1]], [33, 33], path)
            left = sorted(round(y, 6) for x, y, _ in pts if abs(x) < 1e-9)
            right = sorted(round(y, 6) for x, y, _ in pts if abs(x - 80) < 1e-9)
            self.assertGreater(len(left), 4)
            self.assertEqual(left, right, path)
        self.assertEqual(lines[0], lines[1])
        self.assertIn("DXYZ 0.08 0 0", r.stdout)

    def test_slide_report_lines(self):
        r = self.sector_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        for text in ("SLIDE_NDIV 90", "SLIDE_MAT_ID 20", "ANGLE 45", '"CYCLIC": 2', "UNIT = 1"):
            self.assertIn(text, r.stdout)
        self.assertLess(r.stdout.index("MAT_ID      10  Air_fixed"), r.stdout.index("SLIDE_NDIV 90"))

    def test_slide_report_half_turn_separates_the_boundaries(self):
        """ANGLE = 180 needs SEPARATE_ANGLE (handbook 14): the middle of the meshed half turn."""
        job = {"slides": [{"name": "Gap", "divisions": 90, "slide_mat_id": 20}]}
        job["periodic"] = {"kind": "rotation", "angle": 180.0, "start": 300.0}
        text = "\n".join(meshcommon.slide_report(job))
        self.assertIn("SEPARATE_ANGLE 30", text)
        self.assertIn('"SEPARATE_ANGLE": 30.0', text)
        job["periodic"]["angle"] = 90.0
        self.assertNotIn("SEPARATE_ANGLE", "\n".join(meshcommon.slide_report(job)))


if __name__ == "__main__":
    unittest.main()
