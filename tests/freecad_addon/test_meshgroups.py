"""Group jobs: the mesher meshes each group's cell, copies it by the group's transforms and gives every copy the part its
row names. Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_meshgroups.py"""

import json
import math
import os
import subprocess
import sys
import tempfile
import unittest

import gmsh
import numpy as np
import pytest

import FreeCAD as App

from emsolution import meshfrozen
from emsolution import objects
from . import symcases
from .test_mesher import MESHER, write_line, write_point
from .test_mesher import assert_like_today
from .test_mesher2d import MESHER2D, clockwise, turn_over, write_arc, write_sectors, add_sector
from .test_mesher2d import write_rects as write_plane_rects
from .test_meshsym import chain, compose, mesh_check, mirror_line, rotation
from .test_meshsym3d import mesh_check_3d, slide_nodes, surface_group, write_face, write_sector_solids
from .meshreport import groups
from .test_symmetric_study import _case, _poly, _ring_bodies, _skin_texts, _skinned_group

sys.path.insert(0, os.path.dirname(MESHER))  # meshgroups imports its neighbours by bare name, as in the mesher process
import meshcommon  # noqa: E402 - needs the path above
import meshgroups  # noqa: E402 - needs the path above

ID = rotation(0)
MIRROR_Z = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1]


def read_mesh(path):
    """(xyz[n, 3], {element type: connectivity[n, k]}) of the elements of highest dimension of a mesh file, nodes
    0-based into xyz."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        dim = max(d for d, _ in gmsh.model.getEntities())
        tags, coords, _ = gmsh.model.mesh.getNodes()
        where = {int(t): k for k, t in enumerate(tags)}
        xyz = np.asarray(coords).reshape(-1, 3)
        found = {}
        for typ in gmsh.model.mesh.getElementTypes(dim):
            etags, nodes = gmsh.model.mesh.getElementsByType(typ)
            per = len(nodes) // len(etags)
            found[typ] = np.array([where[int(n)] for n in nodes]).reshape(-1, per)
        return xyz, found
    finally:
        gmsh.finalize()


def element_count(path):
    return sum(len(c) for c in read_mesh(path)[1].values())


def node_count(path):
    return len(read_mesh(path)[0])


def element_names(path):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        dim = max(d for d, _ in gmsh.model.getEntities())
        return {gmsh.model.mesh.getElementProperties(t)[0] for t in gmsh.model.mesh.getElementTypes(dim)}
    finally:
        gmsh.finalize()


def z_range(path):
    z = read_mesh(path)[0][:, 2]
    return round(float(z.min()), 6), round(float(z.max()), 6)


def volume(path):
    xyz, found = read_mesh(path)
    t = xyz[found[4]]  # tetrahedra
    return float(
        np.abs(np.einsum("ij,ij->i", np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), t[:, 3] - t[:, 0])).sum() / 6
    )


def faces_in_three(path):
    xyz, found = read_mesh(path)
    return meshfrozen.boundary(xyz, [found], 3).over_used


def translation(x, y=0):
    return [1, 0, 0, x, 0, 1, 0, y, 0, 0, 1, 0, 0, 0, 0, 1]


def write_boxes(path, *boxes):
    """One BREP holding a solid per (x, y, z, dx, dy, dz)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for box in boxes:
            gmsh.model.occ.addBox(*box)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_rects(path, *rects):
    """One BREP holding a face per (x, y, dx, dy)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for x, y, dx, dy in rects:
            gmsh.model.occ.addRectangle(x, y, 0, dx, dy)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def _polar(r, degrees):
    return r * math.cos(math.radians(degrees)), r * math.sin(math.radians(degrees))


def _write_loop(path, edges):
    """One BREP holding the plane face bounded by edges: (x, y) pairs joined by lines, or (start, centre, end) arcs."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        points = {}

        def point(p):
            key = (round(p[0], 9), round(p[1], 9))
            if key not in points:
                points[key] = occ.addPoint(p[0], p[1], 0)
            return points[key]

        curves = [
            occ.addLine(point(e[0]), point(e[1]))
            if len(e) == 2
            else occ.addCircleArc(point(e[0]), point(e[1]), point(e[2]))
            for e in edges
        ]
        occ.addPlaneSurface([occ.addCurveLoop(curves)])
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_sector_split_seam(path, inner, outer, angle, split):
    """The sector from 0 to angle between the radii; its side at angle is two lines that meet at radius split."""
    start, end = _polar(inner, 0), _polar(outer, 0)
    middle = _polar(split, angle)
    arc_out = (end, (0, 0), _polar(outer, angle))
    arc_in = (_polar(inner, angle), (0, 0), start)
    _write_loop(path, [(start, end), arc_out, (_polar(outer, angle), middle), (middle, _polar(inner, angle)), arc_in])


def write_sector_curved_seams(path, inner, outer, angle):
    """A sector from 0 to angle whose two sides are the same circle arc, bulging towards increasing angle."""
    bulge = (inner + outer) / 2
    centre = (bulge, -(outer - inner))
    turned = _polar(math.hypot(*centre), math.degrees(math.atan2(centre[1], centre[0])) + angle)
    arc_out = (_polar(outer, 0), (0, 0), _polar(outer, angle))
    arc_in = (_polar(inner, angle), (0, 0), _polar(inner, 0))
    side_0 = (_polar(inner, 0), centre, _polar(outer, 0))
    side_angle = (_polar(outer, angle), turned, _polar(inner, angle))
    _write_loop(path, [side_0, arc_out, side_angle, arc_in])


def _physical_mesh(path, ids):
    """(xyz, {id: elements of dimension dim of that physical group}, dim): the nodes of ids together, so shared."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        dim = max(d for d, _ in gmsh.model.getEntities())
        entities = {i: list(gmsh.model.getEntitiesForPhysicalGroup(dim, i)) for i in ids}
        xyz, elements = meshfrozen.read_model(dim, entities)
    finally:
        gmsh.finalize()
    return xyz, elements, dim


def shared_area(path, a, b):
    """The area (length in 2D) that the elements of physical groups a and b share."""
    xyz, elements, dim = _physical_mesh(path, (a, b))
    both = meshfrozen.boundary(xyz, [elements[a], elements[b]], dim).shared_area
    return both - sum(meshfrozen.boundary(xyz, [elements[k]], dim).shared_area for k in (a, b))


def free_length(path):
    """The total length of the element edges used by one element, of a 2D mesh in one physical group."""
    xyz, found = read_mesh(path)
    edges = meshfrozen.boundary(xyz, [found], 2).edge
    return float(np.linalg.norm(xyz[edges[:, 1]] - xyz[edges[:, 0]], axis=1).sum())


def free_area(path):
    """The total area of the element faces used by one element, of a 3D mesh."""
    xyz, found = read_mesh(path)
    b = meshfrozen.boundary(xyz, [found], 3)
    return float(meshfrozen._area(xyz, b.tri).sum() + meshfrozen._area(xyz, b.quad).sum())


def _facet_keys(xyz, b):
    """The facets of a Boundary, each as its sorted rounded corner coordinates: comparable between meshes."""
    return {
        tuple(sorted(tuple(np.round(p, 6) + 0.0) for p in xyz[f])) for facets in (b.tri, b.quad, b.edge) for f in facets
    }


def frozen_facets(path):
    """The facets on the outside of the whole mesh of a job with no free object."""
    xyz, found = read_mesh(path)
    return _facet_keys(xyz, meshfrozen.boundary(xyz, [found], 3 if any(t > 3 for t in found) else 2))


def boundary_of(path, id_):
    """(the facets used by one element among the elements of physical group id_, its elements)."""
    xyz, elements, dim = _physical_mesh(path, (id_,))
    return _facet_keys(xyz, meshfrozen.boundary(xyz, [elements[id_]], dim)), elements[id_]


def area(path, id_=None):
    """The total area of the elements of physical group id_, or of the whole 2D mesh."""
    if id_ is None:
        xyz, found = read_mesh(path)
    else:
        xyz, elements, _ = _physical_mesh(path, (id_,))
        found = elements[id_]
    return sum(float(meshfrozen._area(xyz, c).sum()) for c in found.values())


def area_or_volume_of_air(path):
    """The volume of the tetrahedra of physical group 20."""
    xyz, elements, _ = _physical_mesh(path, (20,))
    t = xyz[elements[20][4]]
    return float(
        np.abs(np.einsum("ij,ij->i", np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), t[:, 3] - t[:, 0])).sum() / 6
    )


def y_range(path):
    y = read_mesh(path)[0][:, 1]
    return round(float(y.min()), 6), round(float(y.max()), 6)


def write_disc(path, r):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addDisk(0, 0, 0, r, r)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_ring(path, inner, outer, z0, z1):
    """One BREP holding the solid ring between the radii, from z0 to z1."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        whole = occ.addCylinder(0, 0, z0, 0, 0, z1 - z0, outer)
        hole = occ.addCylinder(0, 0, z0, 0, 0, z1 - z0, inner)
        occ.cut([(3, whole)], [(3, hole)])
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_cylinders(path, *cylinders):
    """One BREP holding a solid per (x, y, z, height, radius), axis along Z."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for x, y, z, height, radius in cylinders:
            gmsh.model.occ.addCylinder(x, y, z, 0, 0, height, radius)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def regions_of(path, id_):
    """How many connected regions the tetrahedra of physical group id_ form."""
    _, elements, _ = _physical_mesh(path, (id_,))
    tets = elements[id_][4]
    faces = np.vstack([np.sort(tets[:, local], axis=1) for local in meshfrozen.TRI_FACES[4]])
    owner = np.tile(np.arange(len(tets)), 4)
    inverse = np.unique(faces, axis=0, return_inverse=True)[1].ravel()
    order = np.argsort(inverse, kind="stable")
    twice = np.flatnonzero(np.diff(inverse[order]) == 0)
    pairs = np.column_stack([owner[order[twice]], owner[order[twice + 1]]])
    return len(np.unique(meshfrozen._components(len(tets), pairs)))


def edges_in_three(path):
    xyz, found = read_mesh(path)
    return meshfrozen.boundary(xyz, [found], 2).over_used


def contact_table_of(group, folder, dim):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        return meshgroups.contact_table(group, group["job"], folder, dim)
    finally:
        gmsh.finalize()


class GroupJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.mkdir(os.path.join(self.dir, "geometry"))
        self.count = 0
        self.result = None

    def tearDown(self):
        self.tmp.cleanup()

    def mesh_file(self):
        return os.path.join(self.dir, "pre_geom2D.msh")

    def rotor_file(self):
        return os.path.join(self.dir, "rotor_mesh2D.msh")

    def sector_group(self, sector, transforms, parts, name="Stator", size=2.0, rows=None, extra=None, side="fixed"):
        """A group of one cell: the annular sector (inner, outer, a0, a1); rows default to one row, copy c taking
        parts[c % len(parts)]."""
        self.count += 1
        rel = f"geometry/cell_{self.count}.brep"
        write_sectors(os.path.join(self.dir, rel), sector)
        job = {"bodies": [{"mat_id": 1, "name": "Cell", "file": rel, "size": size}], "sizes": []}
        job.update(extra or {})
        rows = rows or [{"cell": 1, "file": None, "parts": [k % len(parts) for k in range(len(transforms))]}]
        return {
            "name": name,
            "side": side,
            "job": job,
            "cells": [1],
            "transforms": transforms,
            "parts": parts,
            "rows": rows,
        }

    def run_job(self, groups, free=(), slide=None, dim=2, check=False, patch=""):
        """Run the mesher on the job (--check when check); patch: Python run on the mesher modules first."""
        mesher = MESHER2D if dim == 2 else MESHER
        job = {
            "model_name": "Model",
            "mesh_file": self.mesh_file(),
            "options": {},
            "symmetric": {"groups": groups},
        }
        if dim == 2:
            job["dimension"] = "2D"
        if free:
            job["symmetric"]["free"] = list(free)
        if slide:
            job["symmetric"]["slide"] = slide
            job["rotor_file"] = self.rotor_file()
        path = os.path.join(self.dir, "job.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(job, fh)
        cmd = [sys.executable, mesher, path] + (["--check"] if check else [])
        if patch:
            code = (
                f"import runpy, sys; sys.path.insert(0, {os.path.dirname(mesher)!r}); import meshgroups; {patch}; "
                f"sys.argv = {cmd[1:]!r}; runpy.run_path({mesher!r}, run_name='__main__')"
            )
            cmd = [sys.executable, "-c", code]
        self.result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")
        return self.result

    def meshed(self, *args, **kw):
        r = self.run_job(*args, **kw)
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.mesh_file()

    def count_of(self, *args, **kw):
        """The elements of the mesh of the job."""
        return element_count(self.meshed(*args, **kw))

    IRON = [{"mat_id": 7, "name": "Iron"}]
    TWELVE = [rotation(30 * k) for k in range(12)]

    def test_one_part_over_twelve_copies(self):
        one = self.count_of([self.sector_group((10, 20, 0, 30), [ID], self.IRON)])
        mesh = self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)])
        found = groups(mesh)
        self.assertEqual(list(found), [7])
        self.assertEqual(found[7][0], "Iron")
        self.assertEqual(found[7][1], 12 * one)
        self.assertEqual(mesh_check(mesh, [10, 20])[1:], (0, 0))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "mesh.vtk")))

    TWO = [{"mat_id": 7, "name": "North"}, {"mat_id": 8, "name": "South"}]

    def test_rows_give_parts_by_copy(self):
        mesh = self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.TWO)])
        self.assertEqual({k: v[0] for k, v in groups(mesh).items()}, {7: "North", 8: "South"})
        self.assertEqual(groups(mesh)[7][1], groups(mesh)[8][1])

    def test_parts_do_not_change_the_mesh(self):
        mesh = self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)])
        one = element_count(mesh), node_count(mesh)
        mesh = self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.TWO)])
        self.assertEqual((element_count(mesh), node_count(mesh)), one)

    def test_cell_with_two_rows_splits_by_solid(self):  # one body of two faces, a file per row
        group = self.sector_group((10, 20, 0, 15), self.TWELVE, self.TWO)
        write_sectors(os.path.join(self.dir, "geometry", "cell_two.brep"), (10, 20, 0, 15), (10, 20, 15, 30))
        group["job"]["bodies"][0]["file"] = "geometry/cell_two.brep"
        for k, sector in enumerate(((10, 20, 0, 15), (10, 20, 15, 30))):
            write_sectors(os.path.join(self.dir, "geometry", f"row_{k}.brep"), sector)
        group["rows"] = [
            {"cell": 1, "file": f"geometry/row_{k}.brep", "parts": [k] * len(self.TWELVE)} for k in range(2)
        ]
        found = groups(self.meshed([group]))
        whole = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)
        whole["job"]["bodies"][0]["file"] = "geometry/cell_two.brep"
        self.assertEqual(found[7][1] + found[8][1], self.count_of([whole]))
        self.assertGreater(found[7][1], 0)
        self.assertGreater(found[8][1], 0)

    def test_structured_and_free_cells_in_one_group(self):  # a transfinite recombined sector beside a free one
        self.count += 1
        write_sectors(os.path.join(self.dir, "geometry", "both.brep"), (10, 20, 0, 45), (20, 30, 0, 45))
        write_sectors(os.path.join(self.dir, "geometry", "core.brep"), (10, 20, 0, 45))
        write_sectors(os.path.join(self.dir, "geometry", "free.brep"), (20, 30, 0, 45))
        c, s = math.cos(math.radians(45)), math.sin(math.radians(45))
        geo = lambda n: os.path.join(self.dir, "geometry", n)  # noqa: E731
        write_line(geo("tedge_1.brep"), (10, 0, 0), (20, 0, 0))
        write_line(geo("tedge_2.brep"), (10 * c, 10 * s, 0), (20 * c, 20 * s, 0))
        write_arc(geo("tedge_3.brep"), 10, 0, 45)
        write_arc(geo("tedge_4.brep"), 20, 0, 45)
        edges = [f"geometry/tedge_{k}.brep" for k in range(1, 5)]
        edge = {"name": "Edges", "nodes": 7, "distribution": "Uniform", "coef": 1.0, "files": edges}
        job = {
            "bodies": [
                {"mat_id": 1, "name": "Core", "file": "geometry/core.brep", "size": 2.0},
                {"mat_id": 2, "name": "Free", "file": "geometry/free.brep", "size": 2.0},
            ],
            "sizes": [],
            "transfinite": {"bodies": [{"name": "Core", "mat_id": 1, "corner_files": []}], "edges": [edge]},
            "recombine": [1],
        }
        transforms = [compose(rotation(90 * k), m) for k in range(4) for m in (ID, mirror_line(45))]
        rows = [{"cell": k, "file": None, "parts": [0] * len(transforms)} for k in (1, 2)]
        group = {
            "name": "Mixed",
            "side": "fixed",
            "job": job,
            "cells": [1, 2],
            "transforms": transforms,
            "parts": [{"mat_id": 4, "name": "Iron"}],
            "rows": rows,
        }
        mesh = self.meshed([group])
        self.assertEqual(element_names(mesh), {"Quadrilateral 4", "Triangle 3"})
        self.assertEqual(mesh_check(mesh, [10, 30])[1:], (0, 0))
        self.assertEqual(list(groups(mesh)), [4])

    def test_z_mirror_3d(self):
        write_sector_solids(os.path.join(self.dir, "geometry", "cell3d.brep"), (10, 20, 0, 30, 0, 5))
        job = {
            "volumes": [{"mat_id": 1, "name": "Cell", "file": "geometry/cell3d.brep", "size": 3.0}],
            "surfaces": [],
            "sizes": [],
        }
        transforms = [compose(rotation(30 * k), m) for k in range(12) for m in (ID, MIRROR_Z)]
        group = {
            "name": "Ring",
            "side": "fixed",
            "job": job,
            "cells": [1],
            "transforms": transforms,
            "parts": self.IRON,
            "rows": [{"cell": 1, "file": None, "parts": [0] * len(transforms)}],
        }
        mesh = self.meshed([group], dim=3)
        self.assertEqual(z_range(mesh), (-5, 5))
        self.assertAlmostEqual(volume(mesh) / (math.pi * 300 * 10), 1, delta=1e-2)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual(list(groups(mesh)), [7])

    def ring_3d(self, transforms, tops):
        """A 3D group: the solid sector (10, 20, 0, 30, 0, 5) copied by transforms, with the excitation Exc (SMAT_ID
        101) on the top faces (z = 5) of the sectors starting at the angles tops."""
        write_sector_solids(os.path.join(self.dir, "geometry", "cell3d.brep"), (10, 20, 0, 30, 0, 5))
        files = []
        for k, a in enumerate(tops):
            write_face(os.path.join(self.dir, "geometry", f"exc_{k}.brep"), sector=(10, 20, a, a + 30), z=5)
            files.append(f"geometry/exc_{k}.brep")
        job = {
            "volumes": [{"mat_id": 1, "name": "Cell", "file": "geometry/cell3d.brep", "size": 3.0}],
            "surfaces": [],
            "sizes": [],
        }
        return {
            "name": "Ring",
            "side": "fixed",
            "job": job,
            "cells": [1],
            "transforms": transforms,
            "parts": self.IRON,
            "rows": [{"cell": 1, "file": None, "parts": [0] * len(transforms)}],
            "excitations": [{"smat_id": 101, "name": "Exc", "files": files}],
        }

    def test_excitation_on_end_faces_of_copies(self):
        group = self.ring_3d(self.TWELVE, (0, 60))
        before = groups(self.meshed([self.ring_3d(self.TWELVE, ())], dim=3))
        mesh = self.meshed([group], dim=3)
        name, count, area = surface_group(mesh, 101)
        self.assertEqual(name, "Exc")
        self.assertGreater(count, 0)
        self.assertAlmostEqual(area / (2 * math.pi * 300 / 12), 1, delta=1e-2)
        self.assertEqual(groups(mesh), before)
        self.assertIn("SMAT_ID    101  Exc", self.result.stdout)

    def test_excitation_with_a_mirror(self):  # the mirrored copies are reversed; only the top at z = 5 is the face
        transforms = [compose(rotation(30 * k), m) for k in range(12) for m in (ID, MIRROR_Z)]
        mesh = self.meshed([self.ring_3d(transforms, (0, 60))], dim=3)
        name, count, area = surface_group(mesh, 101)
        self.assertEqual(name, "Exc")
        self.assertAlmostEqual(area / (2 * math.pi * 300 / 12), 1, delta=1e-2)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual(groups(mesh)[7][1], groups(self.meshed([self.ring_3d(transforms, ())], dim=3))[7][1])

    def test_excitation_on_a_mirrored_copy_is_reversed(self):  # the copy at 30..60 degrees is the mirror of the cell
        transforms = [compose(rotation(60 * k), m) for k in range(6) for m in (ID, mirror_line(30))]
        mesh = self.meshed([self.ring_3d(transforms, (30,))], dim=3)
        self.assertAlmostEqual(surface_group(mesh, 101)[2] / (math.pi * 300 / 12), 1, delta=1e-2)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(mesh)
            tags, coords, _ = gmsh.model.mesh.getNodes()
            xyz = {int(t): np.array(coords[3 * k : 3 * k + 3]) for k, t in enumerate(tags)}
            down = 0
            for e in gmsh.model.getEntitiesForPhysicalGroup(2, 101):
                for etype, _, nodes in zip(*gmsh.model.mesh.getElements(2, e)):
                    n = np.reshape(nodes, (-1, 3 if etype == 2 else 4))
                    for a, b, c, *_ in n:
                        down += np.cross(xyz[int(b)] - xyz[int(a)], xyz[int(c)] - xyz[int(a)])[2] <= 0
        finally:
            gmsh.finalize()
        self.assertEqual(down, 0)  # the face normals point up, out of the solid, as for an unmirrored copy

    def test_groups_do_not_influence_each_other(self):
        a = lambda: self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON, "A", size=2.0)  # noqa: E731
        b = lambda: self.sector_group(  # noqa: E731
            (40, 50, 0, 45), [rotation(45 * k) for k in range(8)], [{"mat_id": 8, "name": "Far"}], "B", size=3.0
        )
        only_a, only_b = self.count_of([a()]), self.count_of([b()])
        found = groups(self.meshed([a(), b()]))
        self.assertEqual(found[7][1], only_a)
        self.assertEqual(found[8][1], only_b)

    def test_group_with_no_rules(self):
        self.assertGreater(groups(self.meshed([self.sector_group((10, 20, 0, 30), [ID], self.IRON)]))[7][1], 0)

    def test_copies_that_overlap_are_refused(self):  # three copies on the same place: every edge has six elements
        r = self.run_job([self.sector_group((10, 20, 0, 30), [ID, ID, ID], self.IRON)])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("more than two elements", r.stderr)
        self.assertFalse(os.path.exists(self.mesh_file()))

    def test_report_names_poor_elements_per_part(self):
        r = self.run_job([self.sector_group((10, 20, 0, 30), self.TWELVE, self.TWO)], patch="meshgroups.POOR = 2.0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: Poor elements  North", r.stderr)  # the runner shows NOTE: lines to the user
        self.assertIn("NOTE: Poor elements  South", r.stderr)
        self.assertNotIn("Poor elements", r.stdout)
        self.assertIn("MAT_ID       7  North", r.stdout)

    def test_check_writes_nothing(self):
        r = self.run_job([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)], check=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CHECK OK", r.stdout)
        self.assertFalse(os.path.exists(self.mesh_file()))

    def slide_groups(self, stator_outer=60, rotor_outer=35):
        """Stator r 35..60 (12 copies, mirrored at 15°) and rotor r 10..rotor_outer (8 copies); the circle is r 35."""
        stator = self.sector_group((35, stator_outer, 0, 15), chain(15, 30, 12), [{"mat_id": 5, "name": "Stator"}])
        rotor = self.sector_group(
            (10, rotor_outer, 0, 22.5), chain(22.5, 45, 8), [{"mat_id": 6, "name": "Rotor"}], "Rotor", side="moving"
        )
        return stator, rotor

    SLIDE_2D = {
        "name": "Slide",
        "kind": "rotational",
        "radius": 35.0,
        "divisions": 144,
        "slide_mat_id": 7,
        "full": True,
    }

    def test_sliding_2d_two_sides(self):  # today's stator and rotor as two groups, 144 divisions
        r = self.run_job(list(self.slide_groups()), slide=self.SLIDE_2D)
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, rotor = self.mesh_file(), self.rotor_file()
        self.assertEqual(len(slide_nodes(fixed, 35)), 144)
        self.assertEqual(sorted(slide_nodes(fixed, 35)), sorted(slide_nodes(rotor, 35)))
        self.assertEqual([mesh_check(f, ())[1] for f in (fixed, rotor)], [0, 0])
        self.assertEqual(sorted(groups(fixed)), [5])
        self.assertEqual(sorted(groups(rotor)), [6])
        self.assertIn("SLIDE_NDIV 144", r.stdout)
        self.assertIn(f"Wrote {rotor}", r.stdout)

    def test_two_groups_on_a_side_only_one_reaches(self):  # a group that stays clear of the circle
        stator, rotor = self.slide_groups()
        far_parts = [{"mat_id": 9, "name": "Far"}]
        far = self.sector_group((70, 80, 0, 45), [rotation(45 * k) for k in range(8)], far_parts, "Far")
        r = self.run_job([stator, far, rotor], slide=self.SLIDE_2D)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(groups(self.mesh_file())), [5, 9])
        self.assertEqual(sorted(slide_nodes(self.mesh_file(), 35)), sorted(slide_nodes(self.rotor_file(), 35)))

    def test_side_that_does_not_reach_is_refused(self):
        r = self.run_job(list(self.slide_groups(rotor_outer=34.5)), slide=self.SLIDE_2D)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("must reach it", r.stderr)
        self.assertIn("moving side", r.stderr)

    def slide_groups_3d(self, cross=4, rotor_outer=20, top=5, mirror=True):
        """Cells over z 0..5 (sector 30°, radius 20 the circle) mirrored at z = 0 and rotated 12 times; z_range -5..5."""
        out = []
        for k, (name, side, sector, mat) in enumerate(
            (("Stator", "fixed", (20, 30, 0, 30, 0, top), 5), ("Rotor", "moving", (10, rotor_outer, 0, 30, 0, top), 6))
        ):
            rel = f"geometry/slide_{k}.brep"
            write_sector_solids(os.path.join(self.dir, rel), sector)
            job = {"volumes": [{"mat_id": 1, "name": "Cell", "file": rel, "size": 3.0}], "surfaces": [], "sizes": []}
            transforms = [
                compose(rotation(30 * c), m) for c in range(12) for m in ((ID, MIRROR_Z) if mirror else (ID,))
            ]
            out.append(
                {
                    "name": name,
                    "side": side,
                    "job": job,
                    "cells": [1],
                    "transforms": transforms,
                    "parts": [{"mat_id": mat, "name": name}],
                    "rows": [{"cell": 1, "file": None, "parts": [0] * len(transforms)}],
                }
            )
        slide = {"name": "Slide", "kind": "rotational", "radius": 20.0, "divisions": 144, "cross_divisions": cross}
        return out, dict(slide, slide_mat_id=7, full=True, z_range=[-5, 5])

    def test_sliding_3d_with_z_mirror(self):  # cells over z 0..5, Mirror z = 0, Rotate, z_range [-5, 5], cross 4
        groups_3d, slide = self.slide_groups_3d()
        r = self.run_job(groups_3d, slide=slide, dim=3)
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, rotor = self.mesh_file(), self.rotor_file()
        self.assertEqual(len(slide_nodes(fixed, 20)), 144 * 5)
        self.assertEqual(sorted(slide_nodes(fixed, 20)), sorted(slide_nodes(rotor, 20)))
        self.assertEqual(z_range(fixed), (-5, 5))
        self.assertEqual(sorted(groups(rotor)), [6])

    def write_arc_at(self, name, r, a0, a1, z):
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.occ.addCircle(0, 0, z, r, angle1=math.radians(a0), angle2=math.radians(a1))
            gmsh.model.occ.synchronize()
            gmsh.write(self.geo(name))
        finally:
            gmsh.finalize()

    def structured_layer(self, k, inner, outer, top=5, arcs=12, ups=2):
        """A group of one cell: the sector inner..outer, 0..30 degrees, z 0..top, structured and recombined (arcs, 1
        and ups divisions), mirrored at z = 0 and rotated 12 times; its job gets a transfinite body and a recombine."""
        write_sector_solids(self.geo(f"layer_{k}.brep"), (inner, outer, 0, 30, 0, top))
        files = {"Arc": [], "Radial": [], "Up": []}
        count = 0
        for r in (inner, outer):
            for z in (0, top):
                for a0, a1 in ((0, 30),):
                    self.write_arc_at(f"arc_{k}_{count}.brep", r, a0, a1, z)
                    files["Arc"].append(f"geometry/arc_{k}_{count}.brep")
                    count += 1
        pt = lambda r, a, z: (r * math.cos(math.radians(a)), r * math.sin(math.radians(a)), z)  # noqa: E731
        for a in (0, 30):
            for z in (0, top):
                write_line(self.geo(f"rad_{k}_{count}.brep"), pt(inner, a, z), pt(outer, a, z))
                files["Radial"].append(f"geometry/rad_{k}_{count}.brep")
                count += 1
            for r in (inner, outer):
                write_line(self.geo(f"up_{k}_{count}.brep"), pt(r, a, 0), pt(r, a, top))
                files["Up"].append(f"geometry/up_{k}_{count}.brep")
                count += 1
        nodes = {"Arc": arcs + 1, "Radial": 2, "Up": ups + 1}
        edges = [dict(name=n, nodes=nodes[n], distribution="Uniform", coef=1.0, files=f) for n, f in files.items()]
        job = {
            "volumes": [{"mat_id": 1, "name": "Layer", "file": f"geometry/layer_{k}.brep", "size": 2.0}],
            "surfaces": [],
            "sizes": [],
            "transfinite": {"bodies": [{"name": "Layer", "mat_id": 1, "corner_files": []}], "edges": edges},
            "recombine": [1],
        }
        transforms = [compose(rotation(30 * c), m) for c in range(12) for m in (ID, MIRROR_Z)]
        return {
            "name": f"Layer{k}",
            "side": "fixed" if k == 0 else "moving",
            "job": job,
            "cells": [1],
            "transforms": transforms,
            "parts": [{"mat_id": 5 + k, "name": f"Layer{k}"}],
            "rows": [{"cell": 1, "file": None, "parts": [0] * len(transforms)}],
        }

    def test_sliding_3d_quads_on_the_cylinder(self):  # a structured air layer on each side: hexahedra, quads on r = 20
        groups_3d = [self.structured_layer(0, 20, 21), self.structured_layer(1, 19, 20)]
        slide = {"name": "Slide", "kind": "rotational", "radius": 20.0, "divisions": 144, "cross_divisions": 4}
        slide.update(slide_mat_id=7, full=True, z_range=[-5, 5])
        r = self.run_job(groups_3d, slide=slide, dim=3)
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, rotor = self.mesh_file(), self.rotor_file()
        for path, inner in ((fixed, 20), (rotor, 19)):
            xyz, found = read_mesh(path)
            self.assertEqual(set(found), {5})  # hexahedra only
            on = np.abs(np.hypot(xyz[:, 0], xyz[:, 1]) - 20) < 1e-6
            # a hexahedron face is 4 nodes; a face on the cylinder is a quad of 4 nodes on it
            quads = {
                tuple(sorted(f))
                for h in found[5]
                for f in (
                    h[[0, 1, 2, 3]],
                    h[[4, 5, 6, 7]],
                    h[[0, 1, 5, 4]],
                    h[[1, 2, 6, 5]],
                    h[[2, 3, 7, 6]],
                    h[[3, 0, 4, 7]],
                )
                if on[f].all()
            }
            self.assertEqual(len(quads), 144 * 4)
            self.assertEqual(faces_in_three(path), 0)
        self.assertEqual(len(slide_nodes(fixed, 20)), 144 * 5)
        self.assertEqual(sorted(slide_nodes(fixed, 20)), sorted(slide_nodes(rotor, 20)))

    def test_cross_divisions_off_the_mirror_are_refused(self):  # cross 3 with the mirror at the middle
        groups_3d, slide = self.slide_groups_3d(cross=3)
        r = self.run_job(groups_3d, slide=slide, dim=3)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("off the grid", r.stderr)

    def test_cell_short_of_the_z_range_is_refused(self):  # cells over z 0..3, z_range -5..5, turns 12, no mirror
        groups_3d, slide = self.slide_groups_3d(top=3, mirror=False)
        r = self.run_job(groups_3d, slide=slide, dim=3)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("do not reach over the whole cylinder", r.stderr)

    def test_3d_side_that_does_not_reach_is_refused(self):
        groups_3d, slide = self.slide_groups_3d(rotor_outer=19)
        r = self.run_job(groups_3d, slide=slide, dim=3)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("must reach it", r.stderr)

    def geo(self, name):
        return os.path.join(self.dir, "geometry", name)

    def two_cells(self, name, key, first, second, transforms, sizes):
        """A group of two cells, each with its own part: 1 (MAT_ID 7) in BREP first, 2 (MAT_ID 8) in second, with the
        sizes (size of 1, size of 2). A size that differs keeps the meshes of the two from matching by chance."""
        job = {
            key: [
                {"mat_id": 1, "name": "Iron", "file": first, "size": sizes[0]},
                {"mat_id": 2, "name": "Coil", "file": second, "size": sizes[1]},
            ],
            "sizes": [],
        }
        if key == "volumes":
            job["surfaces"] = []
        rows = [{"cell": c, "file": None, "parts": [c - 1] * len(transforms)} for c in (1, 2)]
        parts = [{"mat_id": 7, "name": "Iron"}, {"mat_id": 8, "name": "Coil"}]
        group = {"name": name, "side": "fixed", "job": job, "cells": [1, 2], "transforms": transforms}
        return dict(group, parts=parts, rows=rows)

    def test_plate_shares_nodes_with_two_copies_of_the_bar(self):
        write_boxes(self.geo("bar.brep"), (0, 0, 0, 1, 1, 1), (1, 0, 1, 1, 1, 1))
        write_boxes(self.geo("plate.brep"), (0, 1, 0, 1, 1, 2))
        group = self.two_cells(
            "Stack",
            "volumes",
            "geometry/bar.brep",
            "geometry/plate.brep",
            [translation(k) for k in range(4)],
            (0.3, 0.5),
        )
        mesh = self.meshed([group], dim=3)
        self.assertAlmostEqual(shared_area(mesh, 7, 8), 2.0 * 4 - 1.0, delta=1e-6)
        self.assertEqual(list(groups(mesh)), [7, 8])  # the images are not in the mesh
        self.assertAlmostEqual(volume(mesh), 16, delta=1e-6)

    def test_seam_of_identical_wedges_needs_no_image(self):  # the sector of test_one_part_over_twelve_copies
        group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)
        contacts = contact_table_of(group, self.dir, 2)
        self.assertTrue(contacts)
        self.assertTrue(all(c.seam for c in contacts))
        self.assertAlmostEqual(sum(c.area * c.count for c in contacts), 12 * 10, delta=1e-6)

    def test_seam_that_does_not_match_is_refused(self):  # T-06: the 30° side of the sector is split at r 15
        group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)
        write_sector_split_seam(os.path.join(self.dir, group["job"]["bodies"][0]["file"]), 10, 20, 30, 15)
        r = self.run_job([group])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("do not match", r.stderr)
        self.assertFalse(os.path.exists(self.mesh_file()))

    def test_bricks_share_nodes_with_two_copies_2d(self):  # the plate test in 2D: B straddles two copies of A
        write_rects(self.geo("a.brep"), (0, 0, 2, 1))
        write_rects(self.geo("b.brep"), (1, 1, 2, 1))
        group = self.two_cells(
            "Wall", "bodies", "geometry/a.brep", "geometry/b.brep", [translation(2 * k) for k in range(3)], (0.15, 0.4)
        )
        mesh = self.meshed([group])
        self.assertAlmostEqual(shared_area(mesh, 7, 8), 5.0, delta=1e-6)  # 3 under its own copy, 2 under the next
        self.assertEqual(mesh_check(mesh, ())[1], 0)

    def test_bricks_around_a_closed_ring(self):  # curved contact, and both T and its inverse are in the table
        write_sectors(self.geo("a.brep"), (10, 20, 0, 30))
        write_sectors(self.geo("b.brep"), (20, 30, 15, 45))
        group = self.two_cells("Ring", "bodies", "geometry/a.brep", "geometry/b.brep", self.TWELVE, (0.8, 2.0))
        mesh = self.meshed([group])
        self.assertAlmostEqual(shared_area(mesh, 7, 8) / (2 * math.pi * 20), 1, delta=1e-2)
        self.assertEqual(mesh_check(mesh, ())[1], 0)

    def test_a_cell_that_touches_its_own_copy_partly(self):  # a staircase of 3: step k sits on half of step k - 1
        write_rects(self.geo("a.brep"), (0, 0, 2, 1))
        group = self.sector_group((10, 20, 0, 30), [translation(k, k) for k in range(3)], self.IRON, size=0.3)
        group["job"]["bodies"][0]["file"] = "geometry/a.brep"
        mesh = self.meshed([group])
        self.assertEqual(list(groups(mesh)), [7])
        self.assertEqual(mesh_check(mesh, ())[1], 0)
        # three bricks of 2 x 1 that share two half-edges: the free outline is 3 * 6 - 2 * 2 = 14
        self.assertAlmostEqual(free_length(mesh), 14, delta=1e-6)

    def test_contact_left_unpaired_is_refused_3d(self):  # nothing paired: the plate does not match its copy
        write_boxes(self.geo("bar.brep"), (0, 0, 0, 1, 1, 1), (1, 0, 1, 1, 1, 1))
        write_boxes(self.geo("plate.brep"), (0, 1, 0, 1, 1, 2))
        group = self.two_cells(
            "Stack",
            "volumes",
            "geometry/bar.brep",
            "geometry/plate.brep",
            [translation(k) for k in range(4)],
            (0.3, 0.5),
        )
        off = "lambda *a, **k: None"
        r = self.run_job([group], dim=3, patch=f"meshgroups.pair_images = {off}; meshgroups.meshsym._periodic = {off}")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("do not match near", r.stderr)

    def box_group(self, box, transforms, size=0.27, file="box.brep"):
        """A 3D group of one cell, the box (x, y, z, dx, dy, dz). 0.27 divides no side: opposite faces differ by chance."""
        write_boxes(self.geo(file), box)
        job = {"volumes": [{"mat_id": 1, "name": "Cell", "file": f"geometry/{file}", "size": size}]}
        job.update(surfaces=[], sizes=[])
        rows = [{"cell": 1, "file": None, "parts": [0] * len(transforms)}]
        return {
            "name": "Boxes",
            "side": "fixed",
            "job": job,
            "cells": [1],
            "transforms": transforms,
            "parts": self.IRON,
            "rows": rows,
        }

    def test_seams_of_copies_towards_minus_x(self):  # the direction the transforms run in must not matter
        mesh = self.meshed([self.box_group((0, 0, 0, 1, 1, 1), [translation(-k) for k in range(3)])], dim=3)
        self.assertAlmostEqual(free_area(mesh), 3 * 6 - 2 * 2, delta=1e-6)

    def test_seam_of_copies_that_only_two_of_them_have(self):  # offsets 0, 2, 3: the relative +1 is not in the list
        mesh = self.meshed([self.box_group((0, 0, 0, 1, 1, 1), [translation(k) for k in (0, 2, 3)])], dim=3)
        self.assertAlmostEqual(free_area(mesh), 3 * 6 - 2, delta=1e-6)

    def test_staircase_3d_either_way(self):  # the image's face on the source is a seam of the cell, in both directions
        for sign in (1, -1):
            with self.subTest(sign=sign):
                transforms = [translation(sign * k, sign * k) for k in range(3)]
                mesh = self.meshed([self.box_group((0, 0, 0, 2, 1, 1), transforms)], dim=3)
                self.assertAlmostEqual(free_area(mesh), 3 * 10 - 2 * 2, delta=1e-6)

    def test_seam_whose_transform_is_not_in_the_list(self):  # copies at 0, +2, -2: copies 1 and 2 touch at relative -4
        write_rects(self.geo("a.brep"), (0, 0, 1, 1))
        write_rects(self.geo("b.brep"), (3, 0, 1, 1))
        transforms = [translation(0), translation(2), translation(-2)]
        group = self.two_cells("Row", "bodies", "geometry/a.brep", "geometry/b.brep", transforms, (0.15, 0.4))
        self.assertAlmostEqual(shared_area(self.meshed([group]), 7, 8), 3.0, delta=1e-6)

    def test_structured_cell_that_an_image_splits_is_a_limit_of_the_tool(self):
        write_rects(self.geo("a.brep"), (0, 0, 2, 1))
        write_rects(self.geo("b.brep"), (1, 1, 2, 1))
        group = self.two_cells(
            "Wall", "bodies", "geometry/a.brep", "geometry/b.brep", [translation(2 * k) for k in range(3)], (0.15, 0.4)
        )
        group["job"]["transfinite"] = {"bodies": [{"name": "Iron", "mat_id": 1, "corner_files": []}], "edges": []}
        r = self.run_job([group])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("limit of the tool", r.stderr)
        self.assertIn("Iron", r.stderr)
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith("images_")], [])

    def test_contact_the_method_cannot_pair_is_a_limit_of_the_tool(self):  # no face of the image finds its partner
        write_rects(self.geo("a.brep"), (0, 0, 2, 1))
        write_rects(self.geo("b.brep"), (1, 1, 2, 1))
        group = self.two_cells(
            "Wall", "bodies", "geometry/a.brep", "geometry/b.brep", [translation(2 * k) for k in range(3)], (0.15, 0.4)
        )
        r = self.run_job([group], patch="meshgroups.meshsym._apply = lambda m, p: [9e9] * 3")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("limit of the tool", r.stderr)

    def test_round_faces_on_a_mirror_seam(self):  # a rod in the round hole of a ring, both ending on Mirror z = 0
        write_ring(self.geo("ring.brep"), 2, 5, 0, 3)
        write_cylinders(self.geo("rod.brep"), (0, 0, 0, 3, 2))
        group = self.two_cells("Rod", "volumes", "geometry/ring.brep", "geometry/rod.brep", [ID, MIRROR_Z], (0.9, 0.7))
        # occ.mirror makes BSplines of the moved copy, and OCC's area of those is a few per mille off
        mirrored = {(c.a, c.b): c for c in contact_table_of(group, self.dir, 3) if meshgroups._crosses(c)}
        self.assertEqual(sorted(mirrored), [(1, 1), (2, 2)])
        self.assertAlmostEqual(mirrored[1, 1].area, math.pi * (25 - 4), delta=1e-9)
        self.assertAlmostEqual(mirrored[2, 2].area, math.pi * 4, delta=1e-9)
        self.assertTrue(mirrored[1, 1].seam and mirrored[2, 2].seam)
        mesh = self.meshed([group], dim=3)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual(z_range(mesh), (-3, 3))

    def rod_group(self, transforms, size=0.5):
        """A 3D group of one cell, the rod of radius 2 over z 0..3."""
        write_cylinders(self.geo("rod.brep"), (0, 0, 0, 3, 2))
        group = self.box_group((0, 0, 0, 1, 1, 1), transforms, size=size)
        group["job"]["volumes"][0]["file"] = "geometry/rod.brep"
        return group

    LENS = {  # each puts the copy 2 off the rod's axis, its end on the rod's end: they share a lens with curved edges
        "translation x + 2, z + 3": [1, 0, 0, 2, 0, 1, 0, 0, 0, 0, 1, 3, 0, 0, 0, 1],
        "half turn about X, x + 2": [1, 0, 0, 2, 0, -1, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1],
        "glide: mirror z = 0, x + 2": [1, 0, 0, 2, 0, 1, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1],
    }

    def test_rod_touching_its_copy_over_a_lens(self):  # D1: the faces and the vertices of a lens contact
        lens = 8 * math.pi / 3 - math.sqrt(12)
        exact = 2 * (12 * math.pi + 8 * math.pi) - 2 * lens  # two rods, less the lens on each
        for name, m in self.LENS.items():
            with self.subTest(name):
                mesh = self.meshed([self.rod_group([ID, m])], dim=3)
                self.assertEqual(faces_in_three(mesh), 0)
                self.assertAlmostEqual(free_area(mesh) / exact, 1, delta=0.02)  # unshared, the lens would add 8 %

    def test_vertices_the_copies_cannot_settle_are_a_limit_of_the_tool(self):  # one build, and a vertex is missing
        group = self.rod_group([ID, self.LENS["half turn about X, x + 2"]])
        r = self.run_job([group], dim=3, patch="meshgroups.ROUNDS = 1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("need mesh nodes near", r.stderr)
        self.assertIn("limit of the tool", r.stderr)
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith("images_")], [])

    def test_gmsh_error_on_the_copied_faces_is_a_limit_of_the_tool(self):  # with the group, and gmsh's text kept
        group = self.rod_group([ID, self.LENS["translation x + 2, z + 3"]])
        boom = "lambda *a: (_ for _ in ()).throw(Exception('Different number of points (5 vs 4)'))"
        r = self.run_job([group], dim=3, patch=f"meshgroups.gmsh.model.mesh.setPeriodic = {boom}")
        self.assertEqual(r.returncode, 1, r.stdout)
        (error,) = [x for x in r.stderr.splitlines() if x.startswith("ERROR:")]
        self.assertIn("group Boxes", error)
        self.assertIn("limit of the tool", error)
        self.assertIn("(Different number of points (5 vs 4))", error)

    def test_other_meshing_errors_are_not_blamed_on_the_copies(self):  # gmsh's, and a fault of the code
        group = self.rod_group([ID, self.LENS["translation x + 2, z + 3"]])
        for error, wanted in (
            ("Exception('PLC Error: a segment and a facet intersect')", "group Boxes: PLC Error"),
            ("TypeError('a bug')", "a bug"),
        ):
            with self.subTest(error):
                boom = f"lambda *a: (_ for _ in ()).throw({error})"
                r = self.run_job([group], dim=3, patch=f"meshgroups.generate = {boom}")
                self.assertEqual(r.returncode, 1, r.stdout)
                (line,) = [x for x in r.stderr.splitlines() if x.startswith("ERROR:")]
                self.assertIn(wanted, line)
                self.assertNotIn("limit of the tool", line)

    def test_thin_tube_stacked_on_its_copy(self):  # D4: no grid point lies inside a ring of 5 % of its radius
        write_ring(self.geo("tube.brep"), 9.5, 10, 0, 3)
        group = self.box_group((0, 0, 0, 1, 1, 1), [ID, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 3, 0, 0, 0, 1]], size=0.37)
        group["job"]["volumes"][0]["file"] = "geometry/tube.brep"
        mesh = self.meshed([group], dim=3)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual(z_range(mesh), (0, 6))
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.occ.importShapes(self.geo("tube.brep"))
            gmsh.model.occ.synchronize()
            rings = sorted(
                (gmsh.model.occ.getCenterOfMass(2, f)[2], f)
                for _, f in gmsh.model.getEntities(2)
                if gmsh.model.getType(2, f) == "Plane"
            )
            (_, bottom), (_, top) = rings
            up = group["transforms"][1]
            self.assertTrue(meshgroups.meshsym._same(bottom, top, up, 1e-6, 2))  # the seam the copies share
            self.assertTrue(9.5 <= math.hypot(*meshgroups._point_on(2, top)[:2]) <= 10)  # not on its axis
        finally:
            gmsh.finalize()

    def test_one_image_per_source_and_transform(self):  # a copy of A lies on part of A and part of B
        write_boxes(self.geo("a.brep"), (0, 0, 0, 1, 1, 1))
        write_boxes(self.geo("b.brep"), (1, 0, 0, 1, 1, 1))
        up = [1, 0, 0, 0.5, 0, 1, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1]
        group = self.two_cells("Steps", "volumes", "geometry/a.brep", "geometry/b.brep", [ID, up], (0.3, 0.4))
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            contacts = meshgroups.contact_table(group, group["job"], self.dir, 3)
            images = meshgroups.prepare_images(group, contacts, self.dir, 3)["images"]
        finally:
            gmsh.finalize()
        self.assertEqual(sorted(i["source"] for i in images), [1, 2])
        mesh = self.meshed([group], dim=3)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertAlmostEqual(free_area(mesh), 2 * 10 - 2 * 1.5, delta=1e-6)

    def test_swept_cell_touched_in_part_by_a_copy_is_refused(self):  # validation leaves its own copies to the mesher
        write_boxes(self.geo("a.brep"), (0, 0, 0, 1, 1, 1))
        write_boxes(self.geo("b.brep"), (1, 0, 0, 1, 1, 1))
        up = [1, 0, 0, 0.5, 0, 1, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1]  # A's copy on half of A's top and half of B's
        group = self.two_cells("Steps", "volumes", "geometry/a.brep", "geometry/b.brep", [ID, up], (0.3, 0.4))
        group["job"]["swept"] = [{"name": "Iron", "mat_id": 1}]  # prepare_images reads only its MAT_ID
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            contacts = meshgroups.contact_table(group, group["job"], self.dir, 3)
            with self.assertRaises(meshcommon.JobError) as err:
                meshgroups.prepare_images(group, contacts, self.dir, 3)
        finally:
            gmsh.finalize()
        self.assertEqual(
            str(err.exception),
            "group Steps: the swept cell Iron would have to be split where a copy touches part of its face; meshing"
            " that is not handled yet, a limit of the tool, not of the drawing",
        )
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith("images_")], [])

    def test_curved_seam_is_not_refused(self):  # the mesh's chords are shorter than the arc they follow
        group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)
        write_sector_curved_seams(os.path.join(self.dir, group["job"]["bodies"][0]["file"]), 10, 20, 30)
        mesh = self.meshed([group])
        self.assertEqual(mesh_check(mesh, ())[1], 0)

    def refine_line(self, name, p, q, fine_distance=0.5):
        """A cell job "refine" entry picking the line p..q (written as geometry/<name>.brep): fine 0.25, coarse 2."""
        write_line(self.geo(f"{name}.brep"), (*p, 0), (*q, 0))
        entry = {"name": name, "files": [f"geometry/{name}.brep"], "whole": [], "limit_to": []}
        return dict(entry, fine=0.25, fine_distance=fine_distance, coarse=2.0, growth=3.0)

    def refine_ends(self, name, p, q, fine_distance=5.0):
        """refine_line's entry picking only the points p and q, reaching over the whole line between them."""
        entry = self.refine_line(name, p, q, fine_distance)
        entry["files"] = [f"geometry/{name}_{k}.brep" for k in range(2)]
        for file, point in zip(entry["files"], (p, q)):
            write_point(os.path.join(self.dir, file), (*point, 0))
        return entry

    @staticmethod
    def nodes_on_ray(path, degrees, r0, r1):
        """The nodes of the mesh on the ray at degrees from the origin with r0 <= r <= r1: in a ring of copies, the
        seam that the cell (copy 0) shares with its neighbour there."""
        xyz = read_mesh(path)[0]
        u = np.array([math.cos(math.radians(degrees)), math.sin(math.radians(degrees))])
        along = xyz[:, :2] @ u
        off = np.abs(xyz[:, :2] @ np.array([-u[1], u[0]]))
        return int(np.count_nonzero((off < 1e-6) & (along >= r0 - 1e-6) & (along <= r1 + 1e-6)))

    def test_refine_on_either_seam_refines_both(self):  # gmsh copies one seam's mesh from the other
        least = 10 / 0.25 * 0.8
        # A picked line ends up the lower curve tag after the build's fragment, so _periodic makes it the master
        # whichever seam it is on; the points at a seam's ends leave the curve tags alone and reach the copy too.
        for how, refine in (("line", self.refine_line), ("ends", self.refine_ends)):
            for degrees in (0, 30):
                with self.subTest(pick=how, seam=degrees):
                    entry = refine(f"{how}_{degrees}", _polar(10, degrees), _polar(20, degrees))
                    group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON, extra={"refine": [entry]})
                    mesh = self.meshed([group])
                    self.assertGreaterEqual(self.nodes_on_ray(mesh, 0, 10, 20), least)
                    self.assertGreaterEqual(self.nodes_on_ray(mesh, 30, 10, 20), least)
                    self.assertEqual(mesh_check(mesh, [10, 20])[1:], (0, 0))

    def test_refine_in_a_cell_stays_in_the_cell(self):  # cell items never reach the free air around the copies
        def air_elements(extra):  # a disc of air in the bore, 2 mm clear of the copies: within the pick's reach
            write_disc(self.geo("air.brep"), 8)
            group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON, extra=extra)
            return groups(self.meshed([group], free=[self.air_2d(size=2.0)]))[20][1]

        without = air_elements(None)
        seam = self.refine_line("seam", _polar(10, 0), _polar(20, 0))
        self.assertEqual(air_elements({"refine": [seam]}), without)

    AIR = {"mat_id": 20, "name": "Air", "file": "geometry/air.brep", "size": 6.0}

    def air_3d(self, *boxes, surfaces=(), size=6.0, side="fixed"):
        """A free job of one body, the solid boxes (x, y, z, dx, dy, dz), named Air (MAT_ID 20)."""
        write_boxes(self.geo("air.brep"), *boxes)
        return {"side": side, "job": {"volumes": [dict(self.AIR, size=size)], "surfaces": list(surfaces), "sizes": []}}

    def air_2d(self, size=6.0, side="fixed"):
        return {"side": side, "job": {"bodies": [dict(self.AIR, size=size)], "sizes": []}}

    BOX = (-30, -30, -5, 60, 60, 15)

    def test_box_of_air_around_rotated_copies(self):  # the free box is drawn right over the copied solids
        ring = lambda: self.ring_3d(self.TWELVE, ())  # noqa: E731
        frozen = frozen_facets(self.meshed([ring()], dim=3))
        mesh = self.meshed([ring()], free=[self.air_3d(self.BOX)], dim=3)
        kept, _ = boundary_of(mesh, 20)
        self.assertLessEqual(frozen, kept)
        self.assertEqual(mesh_check_3d(mesh, (), ())[1], 0)
        self.assertEqual(groups(mesh)[20][0], "Air")
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertAlmostEqual(volume(mesh) / (60 * 60 * 15), 1, delta=1e-6)
        self.assertIn("MAT_ID      20  Air", self.result.stdout)

    def air_entry(self, *boxes, size=6.0):
        """An "air" entry: the boxes (x, y, z, dx, dy, dz) as geometry/air_region.brep, MAT_ID 30, named Air."""
        write_boxes(self.geo("air_region.brep"), *boxes)
        return {"name": "Air", "mat_id": 30, "file": "geometry/air_region.brep", "size": size}

    PLATE = (-4, -4, 1, 8, 8, 3)  # in the bore of the ring (radius 10), clear of every copy

    def test_air_region_gives_way_to_the_copies_and_a_free_body(self):
        write_boxes(self.geo("plate.brep"), self.PLATE)
        plate = {"mat_id": 20, "name": "Plate", "file": "geometry/plate.brep", "size": 4.0}
        free = {
            "side": "fixed",
            "job": {"volumes": [plate], "surfaces": [], "sizes": [], "air": self.air_entry(self.BOX)},
        }
        mesh = self.meshed([self.ring_3d(self.TWELVE, ())], free=[free], dim=3)
        self.assertEqual(groups(mesh)[30][0], "Air")
        self.assertAlmostEqual(volume(mesh) / (60 * 60 * 15), 1, delta=1e-6)  # air + plate + copies fill the box
        self.assertAlmostEqual(shared_area(mesh, 20, 30), 2 * (8 * 8 + 8 * 3 + 3 * 8), delta=1e-6)  # the air wraps it
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual(mesh_check_3d(mesh, (), ())[1], 0)

    NO_RULES = "meshgroups._free_rules = lambda built, dim: []"  # the free volumes graded from their surfaces only
    SMALL_PLATE = (-2, -2, 1, 4, 4, 2)

    @staticmethod
    def free_refine(name, files=(), whole=(), limit_to=(), **sizes):
        entry = {"name": name, "files": list(files), "whole": list(whole), "limit_to": list(limit_to)}
        return dict(entry, fine=0.25, fine_distance=0.5, coarse=6.0, growth=20.0) | sizes

    def plate_in_air(self, *refine):
        """The ring of copies, the free plate SMALL_PLATE (MAT_ID 20, size 4) and the air BOX (MAT_ID 30, size 6)."""
        write_boxes(self.geo("plate.brep"), self.SMALL_PLATE)
        plate = {"mat_id": 20, "name": "Plate", "file": "geometry/plate.brep", "size": 4.0}
        job = {"volumes": [plate], "surfaces": [], "sizes": [], "air": self.air_entry(self.BOX), "refine": list(refine)}
        return [self.ring_3d(self.TWELVE, ())], [{"side": "fixed", "job": job}]

    @staticmethod
    def mean_edge(path, id_, distance, lo, hi):
        """The mean element edge of physical group id_ over its elements whose centroid lies lo..hi from something:
        distance(centroids) gives the distances."""
        xyz, elements, dim = _physical_mesh(path, (id_,))
        conn = elements[id_][4 if dim == 3 else 2]
        centroid = xyz[conn].mean(axis=1)
        d = distance(centroid)
        chosen = conn[(d >= lo) & (d <= hi)]
        pairs = [(a, b) for a in range(conn.shape[1]) for b in range(a + 1, conn.shape[1])]
        return float(np.mean([np.linalg.norm(xyz[chosen[:, a]] - xyz[chosen[:, b]], axis=1) for a, b in pairs]))

    def from_box(self, box):
        low, high = np.array(box[:3], dtype=float), np.array(box[:3], dtype=float) + box[3:]
        return lambda p: np.linalg.norm(np.maximum(np.maximum(low - p, p - high), 0), axis=1)

    def test_free_refinement_grades_the_air_3d(self):  # the air grows from the plate at the growth asked, not faster
        groups_, free = self.plate_in_air(self.free_refine("plate", whole=[20]))
        graded = self.mean_edge(self.meshed(groups_, free=free, dim=3), 30, self.from_box(self.SMALL_PLATE), 2, 4)
        self.assertEqual(faces_in_three(self.mesh_file()), 0)
        ungraded = self.mean_edge(
            self.meshed(groups_, free=free, dim=3, patch=self.NO_RULES), 30, self.from_box(self.SMALL_PLATE), 2, 4
        )
        self.assertLess(graded, 1.35)  # asked 0.97 at 3 mm; measured 1.15, and 1.60 without the rules
        self.assertGreater(ungraded, 1.35)

    def test_free_refinement_grades_the_air_2d(self):  # a pick on the air's own outer line, far from the copies
        write_rects(self.geo("air.brep"), (-30, -30, 60, 60))
        write_line(self.geo("bottom.brep"), (-30, -30, 0), (30, -30, 0))
        refine = self.free_refine("bottom", files=["geometry/bottom.brep"], fine=0.5, coarse=4.0, growth=20.0)
        free = self.air_2d(size=6.0)
        free["job"]["refine"] = [refine]
        group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON, size=6.0)
        below = lambda p: np.where(np.abs(p[:, 0]) < 5, p[:, 1] + 30, np.inf)  # noqa: E731
        graded = self.mean_edge(self.meshed([group], free=[free]), 20, below, 2, 4)
        self.assertEqual(edges_in_three(self.mesh_file()), 0)
        ungraded = self.mean_edge(self.meshed([group], free=[free], patch=self.NO_RULES), 20, below, 2, 4)
        self.assertLess(graded, 1.2)  # asked 0.94 at 3 mm; measured 0.90, and 1.68 without the rules
        self.assertGreater(ungraded, 1.2)

    def test_free_refinement_limited_to_the_plate_leaves_the_air(self):
        # The plate's faces are refined either way (the Restrict holds them), and the air grows from them; only the
        # rule inside the air's own region is left out. Measured: 13458 elements both ways, 39684 with no Limit to.
        def air_elements(limit_to, patch=""):
            groups_, free = self.plate_in_air(self.free_refine("plate", whole=[20], limit_to=limit_to))
            return groups(self.meshed(groups_, free=free, dim=3, patch=patch))[30][1]

        limited = air_elements([20])
        self.assertAlmostEqual(limited / air_elements([20], self.NO_RULES), 1, delta=0.05)
        self.assertGreater(air_elements([]), 1.5 * limited)  # the rule reaches the air when nothing limits it

    def test_free_pick_under_copies_meshes(self):  # the air's bottom face lies wholly on the copy: the carry empties it
        write_face(self.geo("bottom.brep"), corners=[(-5, -5, 0), (25, -5, 0), (25, 5, 0), (-5, 5, 0)])
        group = self.box_group((-5, -5, -5, 30, 10, 5), [ID], size=2.0)
        free = self.air_3d(self.STRAND_BOX, size=3.0)
        free["job"]["refine"] = [self.free_refine("bottom", files=["geometry/bottom.brep"], coarse=3.0)]
        r = self.run_job([group], free=[free], dim=3)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(faces_in_three(self.mesh_file()), 0)

    def test_free_pick_on_the_copies_refines_nothing_and_says_so(self):
        # The air (a disc in the bore) meets the copies at r 10 only. The copies are meshed apart, so neither a whole
        # pick on the air nor a pick on its line under the copies refines anything; the mesher says so.
        write_disc(self.geo("air.brep"), 10)
        write_arc(self.geo("inner.brep"), 10, 0, 30)

        def air_elements(*refine):
            free = self.air_2d(size=2.0)
            free["job"]["refine"] = list(refine)
            group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)
            return groups(self.meshed([group], free=[free]))[20][1]

        without = air_elements()
        sizes = {"fine": 0.5, "coarse": 5.0, "growth": 10.0}
        self.assertEqual(air_elements(self.free_refine("whole", whole=[20], **sizes)), without)
        self.assertIn(
            "NOTE: Refine Near whole: MAT_ID 20 has no face shared with another free object; the copies are meshed"
            " apart",
            self.result.stderr,
        )
        self.assertEqual(air_elements(self.free_refine("inner", files=["geometry/inner.brep"], **sizes)), without)
        self.assertIn(
            "NOTE: Refine Near inner: its picks lie under the copies of a Symmetric Group; it refines nothing there",
            self.result.stderr,
        )

    @staticmethod
    def skin(mat_id, depth=1.0):
        """A job "skin" entry on MAT_ID mat_id: depth mm, 2 elements per depth, graded over 3 depths, no quads."""
        return {"name": "Skin", "mat_ids": [mat_id], "depth": depth, "per_depth": 2, "layer": 3, "quads": False}

    @staticmethod
    def inside_box(box):  # the depth of points inside the box (x, y, dx, dy) or (x, y, z, dx, dy, dz) below its surface
        n = len(box) // 2
        low = np.array(box[:n], dtype=float)
        high = low + box[n:]
        return lambda p: np.min(np.minimum(p[:, :n] - low, high - p[:, :n]), axis=1)

    def test_skin_on_a_cell_conductor_copies_2d(self):
        # The cell: a conductor r 10..16 (skin on its real surface, the arc r 16) inside iron r 16..20, both size 1.
        depth, size = 0.5, 1.0
        write_sectors(self.geo("conductor.brep"), (10, 16, 0, 30))
        write_sectors(self.geo("iron.brep"), (16, 20, 0, 30))
        job = {
            "bodies": [
                {"mat_id": 1, "name": "Conductor", "file": "geometry/conductor.brep", "size": size},
                {"mat_id": 2, "name": "Iron", "file": "geometry/iron.brep", "size": size},
            ],
            "sizes": [],
            "skin": [self.skin(1, depth)],
        }
        group = {
            "name": "Stator",
            "side": "fixed",
            "job": job,
            "cells": [1, 2],
            "transforms": self.TWELVE,
            "parts": [{"mat_id": 4, "name": "Copper"}, {"mat_id": 7, "name": "Iron"}],
            "rows": [{"cell": k, "file": None, "parts": [k - 1] * 12} for k in (1, 2)],
        }
        mesh = self.meshed([group])
        self.assertEqual(mesh_check(mesh, [10, 20])[1:], (0, 0))

        def in_copy(k):  # the depth below the arc r 16 of the conductor of copy k, inf outside that copy
            def distance(p):
                angle = np.degrees(np.arctan2(p[:, 1], p[:, 0])) % 360
                return np.where((angle > 30 * k) & (angle < 30 * (k + 1)), 16 - np.hypot(p[:, 0], p[:, 1]), np.inf)

            return distance

        bands = [self.mean_edge(mesh, 4, in_copy(k), 0, depth) for k in range(12)]
        self.assertLess(bands[0], 0.6 * size)  # measured 0.24
        for k, band in enumerate(bands):
            self.assertAlmostEqual(band, bands[0], places=6, msg=f"copy {k}")
        # the seam at 0 degrees: the conductor's edges on it, farther than 3 depths from the arc r 16
        xyz, elements, _ = _physical_mesh(mesh, (4,))
        tri = elements[4][2]
        on_seam = (np.abs(xyz[:, 1]) < 1e-6) & (xyz[:, 0] > 0) & (xyz[:, 0] <= 16 - 3 * depth + 1e-6)
        edges = [tri[:, [a, b]] for a, b in ((0, 1), (1, 2), (0, 2))]
        seam = np.concatenate([e[on_seam[e].all(axis=1)] for e in edges])
        self.assertGreater(len(seam), 0)
        seam_edge = float(np.linalg.norm(xyz[seam[:, 0]] - xyz[seam[:, 1]], axis=1).mean())
        self.assertGreater(seam_edge, 0.8 * size)  # measured 0.88

    def test_quad_layers_on_a_cell_wire_copy(self):
        # The cell: iron r 10..30 over 30 degrees (size 2) holding a round wire r 3 at radius 20 (size 1.5), its skin
        # 0.5 deep with quad layers
        centre = (20 * math.cos(math.radians(15)), 20 * math.sin(math.radians(15)))
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            for name, cut in (("wire", False), ("iron", True)):
                occ = gmsh.model.occ
                disk = [(2, occ.addDisk(*centre, 0, 3, 3))]
                if cut:
                    sector = add_sector(10, 30, 0, 30)
                    occ.cut(sector, disk)
                occ.synchronize()
                gmsh.write(self.geo(f"{name}.brep"))
                gmsh.clear()
        finally:
            gmsh.finalize()
        skin = dict(self.skin(1, 0.5), quads=True)
        job = {
            "bodies": [
                {"mat_id": 1, "name": "Wire", "file": "geometry/wire.brep", "size": 1.5},
                {"mat_id": 2, "name": "Iron", "file": "geometry/iron.brep", "size": 2.0},
            ],
            "sizes": [],
            "skin": [skin],
        }
        group = {
            "name": "Stator",
            "side": "fixed",
            "job": job,
            "cells": [1, 2],
            "transforms": self.TWELVE,
            "parts": [{"mat_id": 4, "name": "Copper"}, {"mat_id": 7, "name": "Iron"}],
            "rows": [{"cell": k, "file": None, "parts": [k - 1] * 12} for k in (1, 2)],
        }
        mesh = self.meshed([group])
        self.assertEqual(mesh_check(mesh, [10, 30])[1:], (0, 0))
        xyz, found = read_mesh(mesh)
        centroids = xyz[found[3]].mean(axis=1)  # gmsh type 3: the 4-node quads
        copy = (np.degrees(np.arctan2(centroids[:, 1], centroids[:, 0])) % 360 // 30).astype(int)
        per_copy = np.bincount(copy, minlength=12)
        self.assertGreater(per_copy[0], 50)
        self.assertEqual(list(per_copy), [per_copy[0]] * 12)

    def two_cell_group(self, conductor, iron, transforms, skin, dim=2, size=1.0, iron_size=1.0):
        """A group of two cells, the conductor (MAT_ID 1, part Copper 4) and the iron (MAT_ID 2, part Iron 7), from
        the BREPs geometry/<conductor> and geometry/<iron>; skin: the job's "skin" list."""
        key = "bodies" if dim == 2 else "volumes"
        job = {
            key: [
                {"mat_id": 1, "name": "Conductor", "file": f"geometry/{conductor}", "size": size},
                {"mat_id": 2, "name": "Iron", "file": f"geometry/{iron}", "size": iron_size},
            ],
            "sizes": [],
            "skin": skin,
        }
        if dim == 3:
            job["surfaces"] = []
        return {
            "name": "Stator",
            "side": "fixed",
            "job": job,
            "cells": [1, 2],
            "transforms": transforms,
            "parts": [{"mat_id": 4, "name": "Copper"}, {"mat_id": 7, "name": "Iron"}],
            "rows": [{"cell": k, "file": None, "parts": [k - 1] * len(transforms)} for k in (1, 2)],
        }

    def test_skin_on_a_cell_conductor_facing_the_air_2d(self):
        # The cell: iron r 10..16 under a conductor r 16..20 (both size 1). The conductor's arc r 16 is its real
        # surface in the cell job; its arc r 20 faces the free side (the air around the copies), listed in "faces".
        depth, size = 0.5, 1.0
        write_sectors(self.geo("conductor.brep"), (16, 20, 0, 30))
        write_sectors(self.geo("iron.brep"), (10, 16, 0, 30))
        write_arc(self.geo("free.brep"), 20, 0, 30)
        skin = dict(self.skin(1, depth), faces=[{"mat_id": 1, "file": "geometry/free.brep"}])
        mesh = self.meshed([self.two_cell_group("conductor.brep", "iron.brep", self.TWELVE, [skin])])
        self.assertEqual(mesh_check(mesh, [10, 20])[1:], (0, 0))

        def in_copy(k):  # the depth below the arc r 20 of the conductor of copy k, inf outside that copy
            def distance(p):
                angle = np.degrees(np.arctan2(p[:, 1], p[:, 0])) % 360
                return np.where((angle > 30 * k) & (angle < 30 * (k + 1)), 20 - np.hypot(p[:, 0], p[:, 1]), np.inf)

            return distance

        bands = [self.mean_edge(mesh, 4, in_copy(k), 0, depth) for k in range(12)]
        self.assertLess(bands[0], 0.6 * size)  # measured 0.25; 0.90 before the free faces were picked
        for k, band in enumerate(bands):
            self.assertAlmostEqual(band, bands[0], places=6, msg=f"copy {k}")

    def test_refine_near_whole_cell_with_only_free_faces_has_no_note(self):
        # The cell is a conductor r 16..20 alone: in its cell job it shares no face with another region, and its whole
        # pick refines its arc r 20 toward the free side (a file, as jobwriter writes it), so the mesher says nothing.
        write_arc(self.geo("free.brep"), 20, 0, 30)
        refine = self.free_refine("bar", files=["geometry/free.brep"], whole=[1], limit_to=[1], coarse=2.0)
        group = self.sector_group((16, 20, 0, 30), self.TWELVE, self.IRON, extra={"refine": [refine]})
        self.meshed([group])
        self.assertNotIn("has no face shared", self.result.stderr)
        group["job"]["refine"] = [self.free_refine("bar", whole=[1], limit_to=[1], coarse=2.0)]
        self.meshed([group])
        self.assertIn("NOTE: Refine Near bar: MAT_ID 1 has no face shared with another region", self.result.stderr)

    def test_quad_layers_on_a_cell_conductor_facing_the_air_2d(self):
        # The cell: iron r 10..20 over 30 degrees (size 2) and a round wire r 3 centred on its arc r 20 (size 1.5):
        # half of the wire's circle lies against the iron, the other half faces the free side ("faces"). Together
        # they are one smooth circle, so the quad layers go all round, the free half too.
        centre = (20 * math.cos(math.radians(15)), 20 * math.sin(math.radians(15)))
        half = math.acos(-9 / 120)  # the wire's circle crosses r 20 this far either side of its outward direction
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            occ = gmsh.model.occ
            for name in ("wire", "iron", "free"):
                if name == "free":
                    a = math.radians(15)
                    occ.addCircle(*centre, 0, 3, angle1=a - half, angle2=a + half)
                else:
                    disk = [(2, occ.addDisk(*centre, 0, 3, 3))]
                    if name == "iron":
                        occ.cut(add_sector(10, 20, 0, 30), disk)
                occ.synchronize()
                gmsh.write(self.geo(f"{name}.brep"))
                gmsh.clear()
        finally:
            gmsh.finalize()
        skin = dict(self.skin(1, 0.5), quads=True, faces=[{"mat_id": 1, "file": "geometry/free.brep"}])
        group = self.two_cell_group("wire.brep", "iron.brep", self.TWELVE, [skin], size=1.5, iron_size=2.0)
        mesh = self.meshed([group])
        self.assertEqual(mesh_check(mesh, [10, 20])[1], 0)  # the free half of each wire is open: loose edges there
        self.assertEqual(edges_in_three(mesh), 0)
        xyz, found = read_mesh(mesh)
        centroids = xyz[found[3]].mean(axis=1)  # gmsh type 3: the 4-node quads
        outside = centroids[np.hypot(centroids[:, 0], centroids[:, 1]) > 20]  # along the free half
        copy = (np.degrees(np.arctan2(outside[:, 1], outside[:, 0])) % 360 // 30).astype(int)
        per_copy = np.bincount(copy, minlength=12)
        self.assertGreater(per_copy[0], 100)  # measured 160; 6 before the free faces were picked
        self.assertEqual(list(per_copy), [per_copy[0]] * 12)

    # ---- the size along the surface ("along" on a Skin Layer with quad layers) in a cell

    def along_wire_group(self, along=None, name="Stator", shift=0):
        """The group of test_quad_layers_on_a_cell_wire_copy: iron r 10..30 over 30 degrees (size 2) holding a round
        wire r 3 at radius 20 (size 1.5), its skin 0.5 deep (first layer height 0.25) with quad layers and "along"
        unless None; twelve copies. name: the group's; shift: added to the radii, and a quarter of it to the parts'
        MAT_IDs (Copper 4, Iron 7)."""
        centre = ((20 + shift) * math.cos(math.radians(15)), (20 + shift) * math.sin(math.radians(15)))
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            for part, cut in (("wire", False), ("iron", True)):
                occ = gmsh.model.occ
                disk = [(2, occ.addDisk(*centre, 0, 3, 3))]
                if cut:
                    occ.cut(add_sector(10 + shift, 30 + shift, 0, 30), disk)
                occ.synchronize()
                gmsh.write(self.geo(f"{part}_{name}.brep"))
                gmsh.clear()
        finally:
            gmsh.finalize()
        skin = dict(self.skin(1, 0.5), quads=True)
        if along is not None:
            skin["along"] = along
        files = (f"wire_{name}.brep", f"iron_{name}.brep")
        group = self.two_cell_group(*files, self.TWELVE, [skin], size=1.5, iron_size=2.0)
        group["name"] = name
        for p in group["parts"]:
            p["mat_id"] += shift // 4
        return group

    @staticmethod
    def copper(mesh):
        """(elements, quads per copy, lowest minSICN) of the wires of the copies (part Copper, MAT_ID 4)."""
        xyz, found = read_mesh(mesh)
        centroids = xyz[found[3]].mean(axis=1)  # gmsh type 3: the 4-node quads, only in the wires
        per_copy = np.bincount((np.degrees(np.arctan2(centroids[:, 1], centroids[:, 0])) % 360 // 30).astype(int))
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(mesh)
            tags = [
                t
                for e in gmsh.model.getEntitiesForPhysicalGroup(2, 4)
                for ts in gmsh.model.mesh.getElements(2, e)[1]
                for t in ts
            ]
            worst = min(gmsh.model.mesh.getElementQualities(tags, "minSICN"))
        finally:
            gmsh.finalize()
        return len(tags), list(per_copy), worst

    ALONG_NOTE = (
        "NOTE: Skin Layer Skin: MAT_ID 1 got no clean layers with the size along the surface; meshed again without it"
    )

    def test_along_in_a_cell_2d(self):
        today, _, _ = self.copper(self.meshed([self.along_wire_group(0)]))
        mesh = self.meshed([self.along_wire_group(1.0)])  # 4 x the first layer height
        self.assertEqual(mesh_check(mesh, [10, 30])[1:], (0, 0))  # the copies still fit
        self.assertNotIn("meshed again", self.result.stderr)
        elements, per_copy, worst = self.copper(mesh)
        self.assertLess(elements, today)
        self.assertGreater(per_copy[0], 0)
        self.assertEqual(per_copy, [per_copy[0]] * 12)
        self.assertGreater(worst, 0)

    def test_along_restart_reaches_the_cell_2d(self):
        # the check after meshing finds an inverted element in the cell once: the job is meshed again, without it
        once = "import meshcommon; exec(%r)" % (
            "real = meshcommon._worst\n"
            "def worst(dim, tags):\n"
            "    meshcommon._worst = real\n"
            "    return -0.1\n"
            "meshcommon._worst = worst\n"
        )
        today = self.copper(self.meshed([self.along_wire_group(0)]))
        long = self.copper(self.meshed([self.along_wire_group(1.0)]))[0]
        mesh = self.meshed([self.along_wire_group(1.0)], patch=once)
        self.assertEqual(self.result.stderr.count(self.ALONG_NOTE), 1, self.result.stderr)
        self.assertEqual(mesh_check(mesh, [10, 30])[1:], (0, 0))
        elements, per_copy, worst = self.copper(mesh)
        # about the counts of today's mesh: a second pass in the same process may differ a little (its quality 0.404
        # against 0.399, measured 2026-12-04), while a cell job given "along_off" from the start matches today exactly
        assert_like_today(elements, today[0], long)
        self.assertEqual(per_copy, [per_copy[0]] * 12)
        self.assertGreater(worst, 0)

    def test_along_on_a_free_object_is_today_2d(self):
        # a free round wire in the bore: the copies are meshed apart, so it keeps today's grading (no long size)
        write_disc(self.geo("wire.brep"), 5)
        write_rects(self.geo("air_region.brep"), (-30, -30, 60, 60))
        air = {"name": "Air", "mat_id": 30, "file": "geometry/air_region.brep", "size": 6.0}

        def wire_elements(along):
            wire = {"mat_id": 21, "name": "Wire", "file": "geometry/wire.brep", "size": 2.0}
            entry = dict(self.skin(21, 0.5), quads=True, along=along)
            free = {"side": "fixed", "job": {"bodies": [wire], "sizes": [], "air": air, "skin": [entry]}}
            return groups(self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)], free=[free]))[21]

        self.assertEqual(wire_elements(2.0), wire_elements(0))
        self.assertNotIn("meshed again", self.result.stderr)

    # the check after meshing fails in every cell of the group named here, even once its MAT_IDs are off
    CELL_ALWAYS = "import meshcommon; exec(%r)" % (
        "real = meshcommon.check_along\n"
        "def check_along(job, dim):\n"
        "    if job.get('swept_group') == 'Stator':\n"
        "        raise meshcommon.AlongFailed({1: 'Skin'})\n"
        "    real(job, dim)\n"
        "meshcommon.check_along = check_along\n"
    )

    def test_along_failing_again_in_a_cell_is_an_error(self):
        r = self.run_job([self.along_wire_group(1.0)], patch=self.CELL_ALWAYS)
        want = (
            "ERROR: Skin Layer Skin: MAT_ID 1 failed the size along the surface again after it was turned off; a limit"
            " of the tool, not of the drawing"
        )
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.strip().splitlines()[-1], want)
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)

    def test_along_off_is_kept_per_group(self):
        # two groups, both with a wire of MAT_ID 1 in their cell; only the Rotor's check fails (once): the Stator keeps
        # its long size, and the note is given once
        once = "import meshcommon; exec(%r)" % (
            "real = meshcommon.check_along\n"
            "def check_along(job, dim):\n"
            "    if job.get('swept_group') == 'Rotor' and job.get('along'):\n"
            "        raise meshcommon.AlongFailed(dict(job['along']))\n"
            "    real(job, dim)\n"
            "meshcommon.check_along = check_along\n"
        )

        def both(along):
            stator = self.along_wire_group(along)
            rotor = self.along_wire_group(along, name="Rotor", shift=40)
            mesh = self.meshed([stator, rotor], patch=once)
            return groups(mesh)

        today = both(0)
        counts = both(1.0)
        self.assertEqual(self.result.stderr.count(self.ALONG_NOTE), 1, self.result.stderr)
        self.assertLess(counts[4][1], today[4][1])  # the Stator's wires: the long size
        # the Rotor's wires: meshed again without it; the Stator's identical wires give the long count
        assert_like_today(counts[14][1], today[14][1], counts[4][1])

    def test_skin_on_a_cell_conductor_facing_the_air_3d(self):
        # The cell: an iron block z 0..5 under a conductor block z 5..8 (both size 1), copied once 30 mm along x. The
        # conductor's top face (z 8) faces the free side ("faces"); its bottom is its real surface in the cell job.
        depth, size = 0.5, 1.0
        write_boxes(self.geo("conductor.brep"), (0, 0, 5, 4, 4, 3))
        write_boxes(self.geo("iron.brep"), (0, 0, 0, 4, 4, 5))
        write_face(self.geo("free.brep"), corners=[(0, 0, 8), (4, 0, 8), (4, 4, 8), (0, 4, 8)])
        skin = dict(self.skin(1, depth), faces=[{"mat_id": 1, "file": "geometry/free.brep"}])
        group = self.two_cell_group("conductor.brep", "iron.brep", [ID, translation(30)], [skin], dim=3)
        mesh = self.meshed([group], dim=3)
        self.assertEqual(faces_in_three(mesh), 0)

        def in_copy(k):  # the depth below the top face of the conductor of copy k, inf outside that copy
            return lambda p: np.where(np.abs(p[:, 0] - 2 - 30 * k) < 2, 8 - p[:, 2], np.inf)

        bands = [self.mean_edge(mesh, 4, in_copy(k), 0, depth) for k in range(2)]
        self.assertLess(bands[0], 0.6 * size)  # measured 0.32; 1.02 before the free faces were picked
        self.assertAlmostEqual(bands[1], bands[0], places=6)

    SKIN_PLATE = (-6, -6, -4, 12, 12, 8)  # in the bore of the ring (radius 10), inside the air BOX

    def test_skin_on_a_free_conductor_grades_its_volume_3d(self):
        depth, size = 1.0, 2.0
        write_boxes(self.geo("plate.brep"), self.SKIN_PLATE)
        plate = {"mat_id": 20, "name": "Plate", "file": "geometry/plate.brep", "size": size}
        job = {"volumes": [plate], "surfaces": [], "sizes": [], "air": self.air_entry(self.BOX)}
        job["skin"] = [self.skin(20, depth)]
        mesh = self.meshed([self.ring_3d(self.TWELVE, ())], free=[{"side": "fixed", "job": job}], dim=3)
        self.assertEqual(faces_in_three(mesh), 0)
        inside = self.inside_box(self.SKIN_PLATE)
        self.assertLess(self.mean_edge(mesh, 20, inside, 0, depth), 0.75 * depth)  # measured 0.65
        # measured 2.03; 0.67 when the free region took its size from its fine skin (Mesh.MeshSizeExtendFromBoundary)
        self.assertGreater(self.mean_edge(mesh, 20, inside, 3 * depth, np.inf), 0.8 * size)

    def test_skin_on_a_free_conductor_2d(self):
        depth, size = 1.0, 2.0
        plate_rect = (-6, -6, 12, 12)
        write_rects(self.geo("plate.brep"), plate_rect)
        write_rects(self.geo("air_region.brep"), (-30, -30, 60, 60))
        plate = {"mat_id": 21, "name": "Plate", "file": "geometry/plate.brep", "size": size}
        air = {"name": "Air", "mat_id": 30, "file": "geometry/air_region.brep", "size": 6.0}
        free = {"side": "fixed", "job": {"bodies": [plate], "sizes": [], "air": air, "skin": [self.skin(21, depth)]}}
        mesh = self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)], free=[free])
        self.assertEqual(edges_in_three(mesh), 0)
        inside = self.inside_box(plate_rect)
        self.assertLess(self.mean_edge(mesh, 21, inside, 0, depth), 0.75 * depth)  # measured 0.50
        # measured 1.94; 0.50 when the free region took its size from its fine skin
        self.assertGreater(self.mean_edge(mesh, 21, inside, 3 * depth, np.inf), 0.8 * size)

    @staticmethod
    def air_grading(mat_id, far=12.0, growth=10.0):
        return {"name": "AirGrading", "mat_ids": [mat_id], "growth": growth, "far": far}

    AIR_BANDS = ((0, 2), (5, 10))  # mm from the copies: beside them, and past the air's size

    def ring_in_air_region(self, *grading, box=BOX, size=6.0):
        """The ring of copies (size 3) in the air BOX (MAT_ID 30, size size), no free body; grading: its Air Grading."""
        job = {"volumes": [], "surfaces": [], "sizes": [], "air": self.air_entry(box, size=size)}
        if grading:
            job["air_grading"] = list(grading)
        return [self.ring_3d(self.TWELVE, ())], [{"side": "fixed", "job": job}]

    @staticmethod
    def from_ring_3d(p):  # the distance from the solid ring of copies, r 10..20, z 0..5
        r = np.hypot(p[:, 0], p[:, 1])
        return np.hypot(np.maximum(np.maximum(10 - r, r - 20), 0), np.maximum(np.maximum(-p[:, 2], p[:, 2] - 5), 0))

    @staticmethod
    def from_ring_2d(p):  # the distance from the ring of copies, r 10..20
        r = np.hypot(p[:, 0], p[:, 1])
        return np.maximum(np.maximum(10 - r, r - 20), 0)

    def test_air_grading_grades_the_air_around_copies_3d(self):  # the air grows from the copies' faces to the far size
        def air(*grading):
            groups_, free = self.ring_in_air_region(*grading)
            mesh = self.meshed(groups_, free=free, dim=3)
            return groups(mesh)[30][1], [
                self.mean_edge(mesh, 30, self.from_ring_3d, lo, hi) for lo, hi in self.AIR_BANDS
            ]

        today, _ = air()
        graded, (near, out) = air(self.air_grading(30))
        self.assertEqual(faces_in_three(self.mesh_file()), 0)
        # measured 2374 against 3743; 3044 when only the box's faces get the far size (mesh_region not graded)
        self.assertLess(graded, 0.72 * today)
        self.assertLess(near, 0.6 * 12)  # within 2 mm: measured 4.22, today 3.71
        self.assertGreater(out, 7.5)  # 5 to 10 mm, past the air's size: measured 8.43, today 6.54 (capped at 6)

    def test_air_grading_grades_the_air_around_copies_2d(self):
        def air(*grading):
            write_rects(self.geo("air.brep"), (-30, -30, 60, 60))
            free = self.air_2d(size=6.0)
            free["job"]["air_grading"] = list(grading)
            mesh = self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)], free=[free])
            return groups(mesh)[20][1], [
                self.mean_edge(mesh, 20, self.from_ring_2d, lo, hi) for lo, hi in self.AIR_BANDS
            ]

        today, _ = air()
        graded, (near, out) = air(self.air_grading(20))
        self.assertEqual(edges_in_three(self.mesh_file()), 0)
        self.assertLess(graded, today)  # measured 412 against 794
        self.assertLess(near, 0.6 * 12)  # within 2 mm: measured 2.21, today 1.74
        self.assertGreater(out, 4.5)  # 5 to 10 mm: measured 5.49, today 3.39

    FROZEN_LINES_OFF = "meshgroups._grow_from_frozen = meshgroups._grow_from_ends = lambda gradings, lines: None"

    def test_air_face_beside_a_copy_grades_3d(self):  # the copies stand on the air's bottom face, z = 0
        # Triangles within 2 mm of the copies' edges (3 mm) are small either way: 2.91 graded, 3.59 without the frozen
        # lines in the Extend. The face grows from them only with the lines: 5 to 10 mm away it is the band to watch.
        def bottom_edge(patch=""):
            grading = self.air_grading(30, far=12.0, growth=20.0)
            groups_, free = self.ring_in_air_region(grading, box=(-30, -30, 0, 60, 60, 10), size=12.0)
            xyz, elements, _ = _physical_mesh(self.meshed(groups_, free=free, dim=3, patch=patch), (30,))
            tri = meshfrozen.boundary(xyz, [elements[30]], 3).tri
            tri = tri[np.abs(xyz[tri][:, :, 2]).max(axis=1) < 1e-6]  # the air's own triangles on z = 0
            r = np.hypot(*xyz[tri].mean(axis=1)[:, :2].T)
            d = np.minimum(np.abs(r - 10), np.abs(r - 20))  # from the copies' frozen edges, r 10 and 20
            near = tri[(d >= 5) & (d <= 10)]
            pairs = [(0, 1), (1, 2), (0, 2)]
            return float(np.mean([np.linalg.norm(xyz[near[:, a]] - xyz[near[:, b]], axis=1) for a, b in pairs]))

        self.assertLess(bottom_edge(), 0.6 * 12)  # asked 6.4 at 7.5 mm; measured 5.82
        self.assertGreater(bottom_edge(self.FROZEN_LINES_OFF), 0.6 * 12)  # measured 10.36

    def test_far_size_reaches_the_faces_of_a_rebuilt_air_3d(self):  # the copies stand on the bottom face, z = 0
        groups_, free = self.ring_in_air_region(self.air_grading(30), box=(-30, -30, 0, 60, 60, 30), size=6.0)
        xyz, elements, _ = _physical_mesh(self.meshed(groups_, free=free, dim=3), (30,))
        tri = meshfrozen.boundary(xyz, [elements[30]], 3).tri
        top = tri[np.abs(xyz[tri][:, :, 2] - 30).max(axis=1) < 1e-6]  # 25 mm above the copies, past the growth
        pairs = [(0, 1), (1, 2), (0, 2)]
        edge = float(np.mean([np.linalg.norm(xyz[top[:, a]] - xyz[top[:, b]], axis=1) for a, b in pairs]))
        self.assertGreater(edge, 6 * 1.3)  # far 12 against the air's 6: measured 11.17, 5.81 before the fix

    def test_far_size_reaches_a_free_body_used_as_air_3d(
        self,
    ):  # the plate has no air around it, the copies don't touch it
        write_boxes(self.geo("plate.brep"), (-6, -6, 0, 12, 12, 12))
        plate = {"mat_id": 20, "name": "Plate", "file": "geometry/plate.brep", "size": 2.0}
        job = {"volumes": [plate], "surfaces": [], "sizes": [], "air_grading": [self.air_grading(20, far=12.0)]}
        mesh = self.meshed([self.ring_3d(self.TWELVE, ())], free=[{"side": "fixed", "job": job}], dim=3)
        xyz, elements, _ = _physical_mesh(mesh, (20,))
        tri = meshfrozen.boundary(xyz, [elements[20]], 3).tri
        side = tri[np.abs(xyz[tri][:, :, 0] - 6).max(axis=1) < 1e-6]  # the outer face x = 6
        pairs = [(0, 1), (1, 2), (0, 2)]
        edge = float(np.mean([np.linalg.norm(xyz[side[:, a]] - xyz[side[:, b]], axis=1) for a, b in pairs]))
        self.assertGreater(edge, 2 * 1.5)  # far 12 against the plate's 2: capped at the plate's own size before the fix

    def test_air_line_beside_a_copy_grades_2d(self):  # the copies stand on the air's bottom line, y = 0, from below
        def first_edges(patch=""):  # the air's edges on y = 0 that start at a copy's corner
            group = self.rect_group((5, -6, 4, 6), [translation(20 * k) for k in range(3)])
            write_rects(self.geo("air.brep"), (0, 0, 60, 20))
            free = self.air_2d(size=12.0)
            free["job"]["air_grading"] = [self.air_grading(20)]
            xyz, elements, _ = _physical_mesh(self.meshed([group], free=[free], patch=patch), (20,))
            edge = meshfrozen.boundary(xyz, [elements[20]], 2).edge
            x = xyz[edge[np.abs(xyz[edge][:, :, 1]).max(axis=1) < 1e-6]][:, :, 0]
            beside = np.all(np.abs(x.mean(axis=1)[:, None] - np.array([7, 27, 47])) > 2, axis=1)  # not on x 5..9 ...
            corners = np.any(np.abs(x[:, :, None] - np.array([5, 9, 25, 29, 45, 49])) < 1e-6, axis=(1, 2))
            return float(np.abs(x[beside & corners, 1] - x[beside & corners, 0]).mean())

        self.assertLess(first_edges(), 0.6 * 12)  # measured 1.13 (the copies' edges are 1 mm)
        self.assertGreater(first_edges(self.FROZEN_LINES_OFF), 0.6 * 12)  # measured 8.0

    def test_no_air_grading_free_job_unchanged(self):  # the element counts of before the Air Grading
        write_rects(self.geo("air.brep"), (-30, -30, 60, 60))
        mesh = self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON)], free=[self.air_2d()])
        self.assertEqual(groups(mesh)[20][1], 794)
        groups_, free = self.plate_in_air()
        self.assertEqual(groups(self.meshed(groups_, free=free, dim=3))[30][1], 3745)

    def test_air_region_alone_in_the_free_job_2d(self):  # a free job of no body, only the air
        write_rects(self.geo("air_region.brep"), (-25, -25, 50, 50))
        air = {"name": "Air", "mat_id": 30, "file": "geometry/air_region.brep", "size": 4.0}
        free = {"side": "fixed", "job": {"bodies": [], "sizes": [], "air": air}}
        mesh = self.meshed([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON, size=1.0)], free=[free])
        self.assertEqual(groups(mesh)[30][0], "Air")
        self.assertAlmostEqual(area(mesh) / (50 * 50), 1, delta=1e-6)  # air + copies fill the square
        self.assertEqual(edges_in_three(mesh), 0)

    def test_air_region_wholly_under_a_free_body_2d(self):  # the free body wins: the air has nothing left
        write_rects(self.geo("air_region.brep"), (-25, -25, 50, 50))
        write_rects(self.geo("plate.brep"), (-25, -25, 50, 50))
        plate = {"mat_id": 20, "name": "Plate", "file": "geometry/plate.brep", "size": 4.0}
        air = {"name": "Air", "mat_id": 30, "file": "geometry/air_region.brep", "size": 4.0}
        free = {"side": "fixed", "job": {"bodies": [plate], "sizes": [], "air": air}}
        r = self.run_job([self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON, size=1.0)], free=[free])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("fully covered by bodies", r.stderr)

    def test_mirrored_copies_in_free_air(self):  # mirrored copies have their elements reversed
        transforms = [compose(rotation(30 * k), m) for k in range(12) for m in (ID, MIRROR_Z)]
        mesh = self.meshed([self.ring_3d(transforms, ())], free=[self.air_3d((-30, -30, -10, 60, 60, 20))], dim=3)
        self.assertEqual(mesh_check_3d(mesh, (), ())[1], 0)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertAlmostEqual(volume(mesh) / (60 * 60 * 20), 1, delta=1e-6)

    def hex_group(self, transforms):
        """A structured, recombined unit box, 3 divisions a side: every element a hexahedron."""
        write_boxes(self.geo("hex.brep"), (0, 0, 0, 1, 1, 1))
        pts = [(i, j, k) for i in (0, 1) for j in (0, 1) for k in (0, 1)]
        lines = [(p, q) for a, p in enumerate(pts) for q in pts[a + 1 :] if sum(abs(u - v) for u, v in zip(p, q)) == 1]
        files = []
        for k, (p, q) in enumerate(lines):
            write_line(self.geo(f"hedge_{k}.brep"), p, q)
            files.append(f"geometry/hedge_{k}.brep")
        edge = {"name": "E", "nodes": 4, "distribution": "Uniform", "coef": 1.0, "files": files}
        job = {
            "volumes": [{"mat_id": 1, "name": "Core", "file": "geometry/hex.brep", "size": 0.5}],
            "surfaces": [],
            "sizes": [],
            "transfinite": {"bodies": [{"name": "Core", "mat_id": 1, "corner_files": []}], "edges": [edge]},
            "recombine": [1],
        }
        return {
            "name": "Hex",
            "side": "fixed",
            "job": job,
            "cells": [1],
            "transforms": transforms,
            "parts": self.IRON,
            "rows": [{"cell": 1, "file": None, "parts": [0] * len(transforms)}],
        }

    def test_hex_copies_get_pyramids(self):  # gmsh sees only the triangles of the pyramids the tool built
        transforms = [translation(3 * k) for k in range(3)]
        frozen = frozen_facets(self.meshed([self.hex_group(transforms)], dim=3))
        mesh = self.meshed([self.hex_group(transforms)], free=[self.air_3d((-3, -3, -3, 13, 7, 7), size=1.5)], dim=3)
        kept, elements = boundary_of(mesh, 20)
        self.assertLessEqual({4, 7}, set(elements))  # tetrahedra and pyramids
        self.assertLessEqual(frozen, kept)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual(mesh_check_3d(mesh, (), ())[1], 0)

    def far_group(self):
        write_boxes(self.geo("far.brep"), (200, 200, 200, 4, 4, 4))
        job = {"volumes": [{"mat_id": 1, "name": "Far", "file": "geometry/far.brep", "size": 2.0}]}
        job.update(surfaces=[], sizes=[])
        parts = [{"mat_id": 9, "name": "Far"}]
        rows = [{"cell": 1, "file": None, "parts": [0]}]
        return {
            "name": "Far",
            "side": "fixed",
            "job": job,
            "cells": [1],
            "transforms": [ID],
            "parts": parts,
            "rows": rows,
        }

    def test_shell_outside_the_free_body_is_left_out(self):  # a second group far from the air
        without = groups(self.meshed([self.ring_3d(self.TWELVE, ())], free=[self.air_3d(self.BOX)], dim=3))[20][1]
        both = [self.ring_3d(self.TWELVE, ()), self.far_group()]
        found = groups(self.meshed(both, free=[self.air_3d(self.BOX)], dim=3))
        self.assertEqual(found[20][1], without)
        self.assertEqual(found[9][1], groups(self.meshed([self.far_group()], dim=3))[9][1])

    def test_free_object_and_excitation_on_its_face(self):
        write_face(self.geo("outer.brep"), corners=[(-30, -30, 10), (30, -30, 10), (30, 30, 10), (-30, 30, 10)])
        surface = {"smat_id": 50, "name": "Outer", "mat_id": 20, "files": ["geometry/outer.brep"]}
        mesh = self.meshed([self.ring_3d(self.TWELVE, ())], free=[self.air_3d(self.BOX, surfaces=[surface])], dim=3)
        name, count, face = surface_group(mesh, 50)
        self.assertEqual(name, "Outer")
        self.assertGreater(count, 0)
        self.assertAlmostEqual(face, 60 * 60, delta=1e-6)
        self.assertIn("SMAT_ID     50  Outer", self.result.stdout)

    def test_two_free_bodies_touching(self):  # two boxes side by side, a copy inside each
        write_boxes(self.geo("cubes.brep"), (-12, -2, -2, 4, 4, 4))
        job = {"volumes": [{"mat_id": 1, "name": "Cube", "file": "geometry/cubes.brep", "size": 1.5}]}
        job.update(surfaces=[], sizes=[])
        transforms = [ID, translation(20)]
        group = {
            "name": "Cubes",
            "side": "fixed",
            "job": job,
            "cells": [1],
            "transforms": transforms,
            "parts": self.IRON,
            "rows": [{"cell": 1, "file": None, "parts": [0, 0]}],
        }
        write_boxes(self.geo("a.brep"), (-20, -10, -10, 20, 20, 20))
        write_boxes(self.geo("b.brep"), (0, -10, -10, 20, 20, 20))
        bodies = [
            {"mat_id": 20, "name": "AirA", "file": "geometry/a.brep", "size": 6.0},
            {"mat_id": 21, "name": "AirB", "file": "geometry/b.brep", "size": 6.0},
        ]
        free = {"side": "fixed", "job": {"volumes": bodies, "surfaces": [], "sizes": []}}
        mesh = self.meshed([group], free=[free], dim=3)
        self.assertAlmostEqual(shared_area(mesh, 20, 21), 20 * 20, delta=1e-6)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual({k: v[0] for k, v in groups(mesh).items() if k >= 20}, {20: "AirA", 21: "AirB"})

    def cube(self):
        return self.box_group((-2, -2, -2, 4, 4, 4), [ID], size=2.0)

    SIZED = (-8, -8, -8, 16, 16, 16)

    def test_free_size_is_used(self):  # size 1 against size 4
        fine = groups(self.meshed([self.cube()], free=[self.air_3d(self.SIZED, size=1.0)], dim=3))[20][1]
        coarse = groups(self.meshed([self.cube()], free=[self.air_3d(self.SIZED, size=4.0)], dim=3))[20][1]
        self.assertGreater(fine, 2 * coarse)

    def test_mesh_size_on_a_free_face_is_used(self):  # build's size fields act on the free surface mesh
        plain = groups(self.meshed([self.cube()], free=[self.air_3d(self.SIZED, size=4.0)], dim=3))[20][1]
        free = self.air_3d(self.SIZED, size=4.0)
        write_face(self.geo("top.brep"), corners=[(-8, -8, 8), (8, -8, 8), (8, 8, 8), (-8, 8, 8)])
        free["job"]["sizes"] = [{"name": "Top", "size": 1.0, "files": ["geometry/top.brep"]}]
        self.assertGreater(groups(self.meshed([self.cube()], free=[free], dim=3))[20][1], plain)

    MIRROR_X = [-1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

    def assert_refused(self, result, text):
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(text, result.stderr)
        self.assertFalse(os.path.exists(self.mesh_file()))

    def test_two_groups_touching_inside_a_free_object_are_refused(self):  # the second is the mirror of the first
        a = self.box_group((-2, -2, -2, 2, 4, 4), [ID], size=1.0, file="a_box.brep")
        b = dict(self.box_group((-2, -2, -2, 2, 4, 4), [self.MIRROR_X], size=1.0, file="b_box.brep"), name="Other")
        self.assert_refused(self.run_job([a, b], free=[self.air_3d(self.SIZED, size=4.0)], dim=3), "in one group")

    def test_two_groups_touching_inside_a_free_object_are_refused_2d(self):
        write_rects(self.geo("a_rect.brep"), (-2, -2, 2, 4))
        a = self.sector_group((10, 20, 0, 30), [ID], self.IRON, size=1.0)
        a["job"]["bodies"][0]["file"] = "geometry/a_rect.brep"
        b = dict(self.sector_group((10, 20, 0, 30), [mirror_line(90)], self.IRON, size=1.0), name="Other")
        b["job"]["bodies"][0]["file"] = "geometry/a_rect.brep"
        write_rects(self.geo("air.brep"), (-8, -8, 16, 16))
        self.assert_refused(self.run_job([a, b], free=[self.air_2d(size=4.0)]), "in one group")

    def test_two_groups_touching_with_different_meshes_are_refused(self):  # no facet of one coincides with the other
        a = self.box_group((-2, -2, -2, 2, 4, 4), [ID], size=1.0, file="a_box.brep")
        b = dict(self.box_group((0, -2, -2, 2, 4, 4), [ID], size=0.7, file="b_box.brep"), name="Other")
        self.assert_refused(self.run_job([a, b], free=[self.air_3d(self.SIZED, size=4.0)], dim=3), "limit of the tool")

    def test_a_group_inside_the_solid_of_another_is_refused(self):  # its inside would be filled with air
        a = self.box_group((-5, -5, -5, 10, 10, 10), [ID], size=3.0, file="a_box.brep")
        b = dict(self.box_group((-1, -1, -1, 2, 2, 2), [ID], size=1.0, file="b_box.brep"), name="Other")
        self.assert_refused(self.run_job([a, b], free=[self.air_3d(self.SIZED, size=4.0)], dim=3), "limit of the tool")

    def test_free_object_inside_a_copy_is_refused(self):
        group = self.box_group((-10, -10, -10, 20, 20, 20), [ID], size=6.0)
        free = self.air_3d((-2, -2, -2, 4, 4, 4), size=2.0)
        self.assert_refused(self.run_job([group], free=[free], dim=3), "does not fit")

    def test_free_object_inside_a_copy_is_refused_2d(self):
        write_rects(self.geo("big.brep"), (-10, -10, 20, 20))
        group = self.sector_group((10, 20, 0, 30), [ID], self.IRON, size=6.0)
        group["job"]["bodies"][0]["file"] = "geometry/big.brep"
        write_rects(self.geo("air.brep"), (-2, -2, 4, 4))
        self.assert_refused(self.run_job([group], free=[self.air_2d(size=2.0)]), "does not fit")

    def test_free_object_in_the_bore_of_the_copies_is_meshed(self):  # inside the ring of copies, but not inside a copy
        mesh = self.meshed([self.ring_3d(self.TWELVE, ())], free=[self.air_3d((-5, -5, 1, 10, 10, 3), size=2.0)], dim=3)
        self.assertEqual(sorted(groups(mesh)), [7, 20])
        self.assertAlmostEqual(area_or_volume_of_air(mesh), 10 * 10 * 3, delta=1e-6)

    def test_copy_around_a_cavity_of_the_free_object_is_refused(self):  # its cavity has no air, the cavity is not free
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            whole = gmsh.model.occ.addBox(-30, -30, -30, 60, 60, 60)
            cavity = gmsh.model.occ.addBox(-2, -2, -2, 4, 4, 4)
            gmsh.model.occ.cut([(3, whole)], [(3, cavity)])
            gmsh.model.occ.synchronize()
            gmsh.write(self.geo("air.brep"))
        finally:
            gmsh.finalize()
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=8.0)], "surfaces": [], "sizes": []}}
        r = self.run_job([self.box_group((-5, -5, -5, 10, 10, 10), [ID], size=4.0)], free=[free], dim=3)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("limit of the tool", r.stderr)

    def test_structured_free_object_is_a_limit_of_the_tool(self):
        free = self.air_3d(self.BOX)
        free["job"]["transfinite"] = {"bodies": [{"name": "Air", "mat_id": 20, "corner_files": []}], "edges": []}
        r = self.run_job([self.ring_3d(self.TWELVE, ())], free=[free], dim=3)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("limit of the tool", r.stderr)
        self.assertIn("Air", r.stderr)

    def test_copy_through_the_free_surface_is_a_limit_of_the_tool(self):  # never a silent wrong mesh
        r = self.run_job([self.ring_3d(self.TWELVE, ())], free=[self.air_3d((-30, -30, 2, 60, 60, 15))], dim=3)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("limit of the tool", r.stderr)
        self.assertFalse(os.path.exists(self.mesh_file()))

    def strand_group(self, cylinder, transforms, size=0.8):
        """A 3D group of one cell, the cylinder (x, y, z, height, radius)."""
        write_cylinders(self.geo("strand.brep"), cylinder)
        job = {"volumes": [{"mat_id": 1, "name": "Strand", "file": "geometry/strand.brep", "size": size}]}
        job.update(surfaces=[], sizes=[])
        rows = [{"cell": 1, "file": None, "parts": [0] * len(transforms)}]
        group = {"name": "Strands", "side": "fixed", "job": job, "cells": [1], "transforms": transforms}
        return dict(group, parts=self.IRON, rows=rows)

    STRANDS = [translation(8 * k) for k in range(3)]
    STRAND = (0, 0, 0, 10, 1)  # z from 0 to 10
    STRAND_BOX = (-5, -5, 0, 30, 10, 10)

    def strands_in_air(self, **air):
        return [self.strand_group(self.STRAND, self.STRANDS)], [self.air_3d(self.STRAND_BOX, **air)]

    def test_strands_ending_on_the_air_end_planes(self):
        frozen = frozen_facets(self.meshed([self.strand_group(self.STRAND, self.STRANDS)], dim=3))
        strands, free = self.strands_in_air(size=3.0)
        mesh = self.meshed(strands, free=free, dim=3)
        kept, _ = boundary_of(mesh, 20)
        ends = {f for f in frozen if all(abs(p[2]) < 1e-6 for p in f) or all(abs(p[2] - 10) < 1e-6 for p in f)}
        self.assertTrue(ends)
        self.assertLessEqual(frozen - ends, kept)
        self.assertEqual(ends & kept, set())
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertAlmostEqual(volume(mesh) / (30 * 10 * 10), 1, delta=1e-6)

    def test_air_ring_flush_against_the_copies(self):  # the air's inner face is exactly the copies' outer face
        group = self.ring_3d(self.TWELVE, ())
        group["job"]["volumes"][0]["size"] = 2.0
        write_ring(self.geo("air.brep"), 20, 30, 0, 5)
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=4.0)], "surfaces": [], "sizes": []}}
        mesh = self.meshed([group], free=[free], dim=3)
        self.assertAlmostEqual(shared_area(mesh, 7, 20) / (2 * math.pi * 20 * 5), 1, delta=1e-3)
        self.assertEqual(faces_in_three(mesh), 0)

    def test_stator_running_the_full_height_splits_the_air(self):  # bore and outside, both in the Air group
        group = self.ring_3d(self.TWELVE, ())
        group["job"]["volumes"][0]["size"] = 2.0
        mesh = self.meshed([group], free=[self.air_3d((-30, -30, 0, 60, 60, 5), size=5.0)], dim=3)
        self.assertGreater(groups(mesh)[20][1], 0)
        self.assertEqual(regions_of(mesh, 20), 2)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertAlmostEqual(volume(mesh) / (60 * 60 * 5), 1, delta=1e-6)

    def test_copy_crossing_a_curved_face_is_refused(self):
        write_cylinders(self.geo("air.brep"), (0, 0, -5, 15, 15))  # the ring's outer part is outside the cylinder
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=4.0)], "surfaces": [], "sizes": []}}
        r = self.run_job([self.ring_3d(self.TWELVE, ())], free=[free], dim=3)
        self.assert_refused(r, "limit of the tool")
        self.assertIn("curved face", r.stderr)

    def test_copies_covering_part_of_a_curved_face_are_refused(self):  # flush, but on half of the turn
        write_ring(self.geo("air.brep"), 20, 30, 0, 5)
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=4.0)], "surfaces": [], "sizes": []}}
        r = self.run_job([self.ring_3d(self.TWELVE[:6], ())], free=[free], dim=3)
        self.assert_refused(r, "limit of the tool")
        self.assertIn("curved face", r.stderr)

    def test_copy_passing_through_a_planar_face_is_refused(self):  # it does not end on the plane
        r = self.run_job([self.ring_3d(self.TWELVE, ())], free=[self.air_3d((-30, -30, 1, 60, 60, 3))], dim=3)
        self.assert_refused(r, "limit of the tool")

    def test_strand_flush_against_the_air_from_outside(self):  # its end cap is the air's boundary
        below = (0, 0, -5, 5, 1)
        frozen = frozen_facets(self.meshed([self.strand_group(below, self.STRANDS)], dim=3))
        strands = [self.strand_group(below, self.STRANDS)]
        mesh = self.meshed(strands, free=[self.air_3d(self.STRAND_BOX, size=3.0)], dim=3)
        kept, _ = boundary_of(mesh, 20)
        caps = {f for f in frozen if all(abs(p[2]) < 1e-6 for p in f)}
        self.assertTrue(caps)
        self.assertLessEqual(caps, kept)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertAlmostEqual(area_or_volume_of_air(mesh) / (30 * 10 * 10), 1, delta=1e-6)

    def test_copy_ending_on_the_face_between_two_free_bodies(self):  # end cap of the body it is in, flush for the other
        group = self.box_group((-5, -2, -2, 5, 4, 4), [ID], size=1.0)
        write_boxes(self.geo("a.brep"), (-20, -10, -10, 20, 20, 20))
        write_boxes(self.geo("b.brep"), (0, -10, -10, 20, 20, 20))
        bodies = [
            {"mat_id": 20, "name": "AirA", "file": "geometry/a.brep", "size": 6.0},
            {"mat_id": 21, "name": "AirB", "file": "geometry/b.brep", "size": 6.0},
        ]
        free = {"side": "fixed", "job": {"volumes": bodies, "surfaces": [], "sizes": []}}
        mesh = self.meshed([group], free=[free], dim=3)
        self.assertAlmostEqual(shared_area(mesh, 20, 21), 20 * 20 - 4 * 4, delta=1e-6)
        self.assertAlmostEqual(shared_area(mesh, 7, 21), 4 * 4, delta=1e-6)
        self.assertEqual(faces_in_three(mesh), 0)

    def test_excitation_on_a_face_with_holes(self):  # the rebuilt face keeps its physical group
        write_face(self.geo("top.brep"), corners=[(-5, -5, 10), (25, -5, 10), (25, 5, 10), (-5, 5, 10)])
        surface = {"smat_id": 50, "name": "Top", "mat_id": 20, "files": ["geometry/top.brep"]}
        strands, free = self.strands_in_air(size=3.0, surfaces=[surface])
        mesh = self.meshed(strands, free=free, dim=3)
        name, count, face = surface_group(mesh, 50)
        self.assertEqual(name, "Top")
        self.assertGreater(count, 0)
        self.assertAlmostEqual(face / (30 * 10 - 3 * math.pi), 1, delta=1e-2)

    def test_mesh_size_on_a_face_with_holes_is_used(self):
        strands, free = self.strands_in_air(size=4.0)
        plain = groups(self.meshed(strands, free=free, dim=3))[20][1]
        strands, free = self.strands_in_air(size=4.0)
        write_face(self.geo("top.brep"), corners=[(-5, -5, 10), (25, -5, 10), (25, 5, 10), (-5, 5, 10)])
        free[0]["job"]["sizes"] = [{"name": "Top", "size": 1.0, "files": ["geometry/top.brep"]}]
        self.assertGreater(groups(self.meshed(strands, free=free, dim=3))[20][1], 1.5 * plain)

    def test_size_of_a_free_object_with_holes_is_used(self):
        strands, free = self.strands_in_air(size=1.5)
        fine = groups(self.meshed(strands, free=free, dim=3))[20][1]
        strands, free = self.strands_in_air(size=4.0)
        self.assertGreater(fine, 2 * groups(self.meshed(strands, free=free, dim=3))[20][1])

    def cap_is_kept_at_a_curved_rim(self, group, air, air_volume, size):
        """The mesh of group and a free cylinder air (x, y, z, height, radius) on its top end, whose lateral face the
        copies reach only along its rim: their end caps at z = 0 stay frozen, the air is a valid mesh of its volume."""
        frozen = frozen_facets(self.meshed([group()], dim=3))
        write_cylinders(self.geo("air.brep"), air)
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=size)], "surfaces": [], "sizes": []}}
        mesh = self.meshed([group()], free=[free], dim=3)
        kept, _ = boundary_of(mesh, 20)
        caps = {f for f in frozen if all(abs(p[2]) < 1e-6 for p in f)}
        self.assertTrue(caps)
        self.assertLessEqual(caps, kept)
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual(mesh_check_3d(mesh, (), ())[1], 0)
        self.assertAlmostEqual(area_or_volume_of_air(mesh) / air_volume, 1, delta=2e-2)
        return mesh

    def test_air_cylinder_on_a_copy(self):  # a whole end flush: the lateral face is reached only along its rim
        group = lambda: self.strand_group((0, 0, -5, 5, 1), [ID], size=0.2)  # noqa: E731 - rebuilt for each run
        self.cap_is_kept_at_a_curved_rim(group, (0, 0, 0, 5, 1), math.pi * 5, 0.3)

    def test_air_cylinder_on_a_turned_copy(self):  # no node of the copy at the rim's own vertex: that one moves to one
        group = lambda: self.strand_group((0, 0, -5, 5, 1), [rotation(17)], size=0.2)  # noqa: E731 - as above
        self.cap_is_kept_at_a_curved_rim(group, (0, 0, 0, 5, 1), math.pi * 5, 0.3)

    def sector_solid_group(self, sector, transforms, size=1.0):
        write_sector_solids(self.geo("wedge.brep"), sector)
        job = {"volumes": [{"mat_id": 1, "name": "Wedge", "file": "geometry/wedge.brep", "size": size}]}
        job.update(surfaces=[], sizes=[])
        rows = [{"cell": 1, "file": None, "parts": [0] * len(transforms)}]
        group = {"name": "Wedges", "side": "fixed", "job": job, "cells": [1], "transforms": transforms}
        return dict(group, parts=self.IRON, rows=rows)

    def test_copy_ending_on_a_planar_end_reaching_part_of_the_rim(self):  # the rest of the rim is still the air's
        group = lambda: self.sector_solid_group((3, 5, 0, 60, -3, 0), [ID, rotation(120)])  # noqa: E731 - as above
        self.cap_is_kept_at_a_curved_rim(group, (0, 0, 0, 10, 5), math.pi * 25 * 10, 1.5)

    def stator_and_band(self, top, stator_top=2):
        """Half a stator (r 2..5, z 0..stator_top) and a thin band on its bore (r 1.5..2, z 0..top), copied around and
        mirrored."""
        write_sector_solids(self.geo("stator.brep"), (2, 5, 0, 30, 0, stator_top))
        write_sector_solids(self.geo("band.brep"), (1.5, 2, 0, 30, 0, top))
        transforms = [compose(rotation(30 * k), m) for k in range(12) for m in (ID, MIRROR_Z)]
        files = "geometry/stator.brep", "geometry/band.brep"
        return self.two_cells("Stator", "volumes", *files, transforms, (0.5, 0.4))

    def test_air_ring_drawn_over_a_stator_and_its_band(self):  # its inner wall: under the band, or inside the copies
        frozen = frozen_facets(self.meshed([self.stator_and_band(4)], dim=3))
        write_ring(self.geo("air.brep"), 2, 8, -4, 4)
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=1.0)], "surfaces": [], "sizes": []}}
        mesh = self.meshed([self.stator_and_band(4)], free=[free], dim=3)
        solid = math.pi * (5**2 - 2**2) * 4
        self.assertAlmostEqual(area_or_volume_of_air(mesh) / (math.pi * (8**2 - 2**2) * 8 - solid), 1, delta=2e-2)
        self.assertEqual(faces_in_three(mesh), 0)
        kept, _ = boundary_of(mesh, 20)
        bounding = {
            f
            for f in frozen
            if all(math.hypot(p[0], p[1]) > 2 - 1e-6 for p in f) and not all(abs(abs(p[2]) - 4) < 1e-6 for p in f)
        }
        self.assertTrue(bounding)
        self.assertLessEqual(bounding, kept)

    def test_air_ring_whose_wall_is_wholly_a_contact(
        self,
    ):  # no frozen facet on the wall at all: it is inside the copies
        write_ring(self.geo("air.brep"), 2, 8, -4, 4)
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=1.0)], "surfaces": [], "sizes": []}}
        mesh = self.meshed([self.stator_and_band(4, stator_top=4)], free=[free], dim=3)
        self.assertAlmostEqual(area_or_volume_of_air(mesh) / (math.pi * (8**2 - 5**2) * 8), 1, delta=2e-2)
        self.assertEqual(faces_in_three(mesh), 0)

    def test_free_object_exactly_on_a_copy_is_refused(self):  # every face is taken and nothing of it is left to mesh
        group = self.box_group((-2, -2, -2, 4, 4, 4), [ID], size=1.0)
        self.assert_refused(
            self.run_job([group], free=[self.air_3d((-2, -2, -2, 4, 4, 4), size=2.0)], dim=3), "does not fit"
        )

    def test_air_ring_with_a_free_part_of_its_wall_is_refused(self):  # the band stops at z = 3, the wall goes on to 4
        write_ring(self.geo("air.brep"), 2, 8, -4, 4)
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=1.0)], "surfaces": [], "sizes": []}}
        r = self.run_job([self.stator_and_band(3)], free=[free], dim=3)
        self.assert_refused(r, "limit of the tool")
        self.assertIn("curved face", r.stderr)

    def block_and_band(self):
        """A block inside the air and a thin band outside it, on the air's wall x = 0, the block on the band."""
        write_boxes(self.geo("block.brep"), (0, 2, 3, 4, 6, 4))
        write_boxes(self.geo("band.brep"), (-0.5, 0, 0, 0.5, 10, 10))
        files = "geometry/block.brep", "geometry/band.brep"
        return self.two_cells("Block", "volumes", *files, [ID], (1.0, 0.8))

    def test_box_of_air_drawn_over_a_block_and_its_band(self):  # the planar wall: no hole where the block sits
        frozen = frozen_facets(self.meshed([self.block_and_band()], dim=3))
        mesh = self.meshed([self.block_and_band()], free=[self.air_3d((0, 0, 0, 10, 10, 10), size=2.5)], dim=3)
        self.assertAlmostEqual(area_or_volume_of_air(mesh), 10**3 - 4 * 6 * 4, delta=1e-6)
        self.assertEqual(faces_in_three(mesh), 0)
        kept, _ = boundary_of(mesh, 20)
        bounding = {f for f in frozen if all(p[0] > -1e-6 for p in f)}
        self.assertTrue(bounding)
        self.assertLessEqual(bounding, kept)

    def test_2d_air_drawn_over_a_block_and_its_band(self):  # the same on a line of the air
        write_rects(self.geo("block.brep"), (0, 3, 4, 4))
        write_rects(self.geo("band.brep"), (-0.5, 0, 0.5, 10))
        group = self.two_cells("Block", "bodies", "geometry/block.brep", "geometry/band.brep", [ID], (1.0, 0.8))
        write_rects(self.geo("air.brep"), (0, 0, 10, 10))
        mesh = self.meshed([group], free=[self.air_2d(size=2.5)])
        self.assertAlmostEqual(area(mesh, 20), 10**2 - 4 * 4, delta=1e-6)
        self.assertEqual(edges_in_three(mesh), 0)

    def test_2d_air_whose_edge_is_wholly_a_contact(self):  # no frozen edge on that line of the air
        write_rects(self.geo("block.brep"), (0, 0, 4, 10))
        write_rects(self.geo("band.brep"), (-0.5, 0, 0.5, 10))
        group = self.two_cells("Block", "bodies", "geometry/block.brep", "geometry/band.brep", [ID], (1.0, 0.8))
        write_rects(self.geo("air.brep"), (0, 0, 10, 10))
        mesh = self.meshed([group], free=[self.air_2d(size=2.5)])
        self.assertAlmostEqual(area(mesh, 20), 10**2 - 4 * 10, delta=1e-6)
        self.assertEqual(edges_in_three(mesh), 0)

    def teeth(self, count, pitch, width):
        """Teeth under the air's wall z = 0, slots between them: the wall is free only in the slots."""
        box = ((pitch - width) / 2, 0, -0.5, width, 10, 0.5)
        return self.box_group(box, [translation(pitch * k) for k in range(count)], size=0.6)

    def test_slots_of_a_regular_array_on_a_planar_wall(self):  # the pitch divides any regular grid over the wall
        mesh = self.meshed([self.teeth(12, 1.0, 0.7)], free=[self.air_3d((0, 0, 0, 12, 10, 10), size=2.0)], dim=3)
        self.assertAlmostEqual(area_or_volume_of_air(mesh), 1200, delta=1e-6)
        self.assertEqual(faces_in_three(mesh), 0)

    def test_slots_of_an_irregular_array_on_a_planar_wall(self):  # the control of the regular array
        mesh = self.meshed([self.teeth(7, 12 / 7, 1.0)], free=[self.air_3d((0, 0, 0, 12, 10, 10), size=2.0)], dim=3)
        self.assertAlmostEqual(area_or_volume_of_air(mesh), 1200, delta=1e-6)

    def two_bands(self, low, high):
        write_boxes(self.geo("b1.brep"), (-0.5, 0, 0, 0.5, 10, low))
        write_boxes(self.geo("b2.brep"), (-0.5, 0, high, 0.5, 10, 10 - high))
        return self.two_cells("B", "volumes", "geometry/b1.brep", "geometry/b2.brep", [ID], (1.0, 0.8))

    def test_narrow_free_slit_on_a_planar_wall(self):
        mesh = self.meshed([self.two_bands(4.95, 5.05)], free=[self.air_3d((0, 0, 0, 10, 10, 10), size=2.5)], dim=3)
        self.assertAlmostEqual(area_or_volume_of_air(mesh), 1000, delta=1e-6)
        self.assertEqual(faces_in_three(mesh), 0)

    def test_2d_narrow_free_gap_on_a_straight_edge(self):
        write_rects(self.geo("b1.brep"), (-0.5, 0, 0.5, 4.99))
        write_rects(self.geo("b2.brep"), (-0.5, 5.01, 0.5, 4.99))
        group = self.two_cells("B", "bodies", "geometry/b1.brep", "geometry/b2.brep", [ID], (1.0, 0.8))
        write_rects(self.geo("air.brep"), (0, 0, 10, 10))
        mesh = self.meshed([group], free=[self.air_2d(size=2.5)])
        self.assertAlmostEqual(area(mesh, 20), 100, delta=1e-6)
        self.assertEqual(edges_in_three(mesh), 0)

    def test_narrow_free_strip_on_a_curved_wall_is_refused(self):  # a grid over the wall misses it, the edge does not
        write_ring(self.geo("air.brep"), 2, 8, -4, 4)
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=1.0)], "surfaces": [], "sizes": []}}
        r = self.run_job([self.stator_and_band(3.95)], free=[free], dim=3)
        self.assert_refused(r, "limit of the tool")
        self.assertIn("curved face", r.stderr)

    def test_air_filling_the_bore_of_the_copies(self):  # its whole lateral face lies on theirs: dropped, nothing open
        group = self.ring_3d(self.TWELVE, ())
        write_cylinders(self.geo("air.brep"), (0, 0, 0, 5, 10))
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=2.0)], "surfaces": [], "sizes": []}}
        mesh = self.meshed([group], free=[free], dim=3)
        self.assertAlmostEqual(area_or_volume_of_air(mesh) / (math.pi * 10**2 * 5), 1, delta=2e-2)
        self.assertEqual(faces_in_three(mesh), 0)

    def test_stator_flush_against_the_cylinder_of_the_air(self):  # the air's outer face is the copies' outer face too
        group = self.ring_3d(self.TWELVE, ())
        group["job"]["volumes"][0]["size"] = 2.0
        write_cylinders(self.geo("air.brep"), (0, 0, 0, 5, 20))
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=4.0)], "surfaces": [], "sizes": []}}
        mesh = self.meshed([group], free=[free], dim=3)
        self.assertEqual(regions_of(mesh, 20), 1)
        self.assertAlmostEqual(area_or_volume_of_air(mesh) / (math.pi * 10**2 * 5), 1, delta=2e-2)
        self.assertEqual(faces_in_three(mesh), 0)

    def test_copy_in_the_corner_of_the_air(self):  # its faces cover part of three of the air's, each touching its rim
        group = self.box_group((0, 0, 0, 2, 2, 2), [ID], size=0.8)
        mesh = self.meshed([group], free=[self.air_3d((0, 0, 0, 10, 10, 10), size=2.5)], dim=3)
        self.assertAlmostEqual(area_or_volume_of_air(mesh), 10**3 - 2**3, delta=1e-6)
        self.assertAlmostEqual(shared_area(mesh, 7, 20), 3 * 2 * 2, delta=1e-6)
        self.assertEqual(faces_in_three(mesh), 0)

    def test_hex_copies_ending_on_a_planar_face(self):  # end caps that are quads are removed, lateral ones get pyramids
        group = self.hex_group([translation(3 * k) for k in range(3)])
        mesh = self.meshed([group], free=[self.air_3d((-3, -3, 0, 13, 7, 7), size=1.5)], dim=3)
        self.assertLessEqual({4, 7}, set(boundary_of(mesh, 20)[1]))
        self.assertEqual(faces_in_three(mesh), 0)
        self.assertEqual(mesh_check_3d(mesh, (), ())[1], 0)

    def test_hex_copies_flush_against_a_planar_face(self):  # the end caps, quads, carry pyramids into the air
        group = self.hex_group([translation(3 * k) for k in range(3)])
        mesh = self.meshed([group], free=[self.air_3d((-3, -3, 1, 13, 7, 7), size=1.5)], dim=3)
        self.assertIn(7, set(boundary_of(mesh, 20)[1]))
        self.assertAlmostEqual(shared_area(mesh, 7, 20), 3, delta=1e-6)  # the bases of the pyramids on the three caps
        self.assertEqual(faces_in_three(mesh), 0)

    def test_excitation_wholly_under_copies_is_refused(self):
        write_face(self.geo("bottom.brep"), corners=[(-5, -5, 0), (25, -5, 0), (25, 5, 0), (-5, 5, 0)])
        surface = {"smat_id": 50, "name": "Under", "mat_id": 20, "files": ["geometry/bottom.brep"]}
        group = self.box_group((-5, -5, -5, 30, 10, 5), [ID], size=2.0)
        free = self.air_3d(self.STRAND_BOX, size=3.0, surfaces=[surface])
        self.assert_refused(self.run_job([group], free=[free], dim=3), "does not fit")

    def rect_group(self, rect, transforms, size=1.0, file="cell_rect.brep"):
        write_rects(self.geo(file), rect)
        group = self.sector_group((10, 20, 0, 30), transforms, self.IRON, size=size)
        group["job"]["bodies"][0]["file"] = f"geometry/{file}"
        return group

    def test_2d_copies_reaching_a_straight_edge_of_the_air(self):
        group = self.rect_group((5, 0, 4, 6), [translation(10 * k) for k in range(3)])
        write_rects(self.geo("air.brep"), (0, 0, 40, 20))
        mesh = self.meshed([group], free=[self.air_2d(size=3.0)])
        self.assertAlmostEqual(area(mesh) / (40 * 20), 1, delta=1e-3)
        self.assertEqual(edges_in_three(mesh), 0)
        self.assertEqual(sorted(groups(mesh)), [7, 20])

    def test_2d_copies_flush_against_a_straight_edge_from_outside(self):
        group = self.rect_group((5, -6, 4, 6), [translation(10 * k) for k in range(3)])
        write_rects(self.geo("air.brep"), (0, 0, 40, 20))
        mesh = self.meshed([group], free=[self.air_2d(size=3.0)])
        self.assertAlmostEqual(area(mesh, 20) / (40 * 20), 1, delta=1e-6)
        self.assertAlmostEqual(shared_area(mesh, 7, 20), 3 * 4, delta=1e-6)
        self.assertEqual(edges_in_three(mesh), 0)

    def test_2d_copy_over_a_whole_edge_of_the_air(self):  # the edge is dropped, the copy's edge bounds the air
        group = self.rect_group((0, -6, 40, 6), [ID])
        write_rects(self.geo("air.brep"), (0, 0, 40, 20))
        mesh = self.meshed([group], free=[self.air_2d(size=3.0)])
        self.assertAlmostEqual(shared_area(mesh, 7, 20), 40, delta=1e-6)
        self.assertEqual(edges_in_three(mesh), 0)

    def test_2d_air_filling_the_bore_of_the_copies(self):  # every edge dropped: the air has no surface of its own
        group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON, size=1.0)
        write_disc(self.geo("air.brep"), 10)
        mesh = self.meshed([group], free=[self.air_2d(size=2.0)])
        self.assertAlmostEqual(area(mesh, 20) / (math.pi * 10**2), 1, delta=5e-3)
        self.assertEqual(edges_in_three(mesh), 0)

    def test_2d_copy_covering_part_of_a_curved_edge_is_refused(self):
        group = self.sector_group((50, 60, 0, 20), self.spaced(), self.IRON, size=2.0)
        write_disc(self.geo("air.brep"), self.DISC)
        r = self.run_job([group], free=[self.air_2d(size=4.0)])
        self.assert_refused(r, "limit of the tool")
        self.assertIn("curved face", r.stderr)

    DISC = 50

    def spaced(self):
        return [rotation(30 * k) for k in range(12)]

    def test_2d_disc_with_holes(self):  # 2D copies inside a drawn disc
        write_disc(self.geo("air.brep"), self.DISC)
        mesh = self.meshed([self.sector_group((20, 30, 0, 20), self.spaced(), self.IRON)], free=[self.air_2d(size=2.0)])
        self.assertAlmostEqual(area(mesh) / (math.pi * self.DISC**2), 1, delta=1e-3)
        self.assertEqual(mesh_check(mesh, [self.DISC])[1:], (0, 0))
        self.assertEqual(sorted(groups(mesh)), [7, 20])

    def test_2d_free_air_shares_the_nodes_of_the_copies(self):
        write_disc(self.geo("air.brep"), self.DISC)
        mesh = self.meshed([self.sector_group((20, 30, 0, 20), self.spaced(), self.IRON)], free=[self.air_2d()])
        outline = 12 * (2 * 10 + math.radians(20) * (20 + 30))
        self.assertAlmostEqual(shared_area(mesh, 7, 20) / outline, 1, delta=1e-2)

    def test_2d_ring_of_copies_gives_bore_and_outside(self):  # copies form an annulus: two regions, one Air group
        write_disc(self.geo("air.brep"), 30)
        group = self.sector_group((10, 20, 0, 30), self.TWELVE, self.IRON, size=1.0)
        mesh = self.meshed([group], free=[self.air_2d(size=1.0)])
        self.assertAlmostEqual(area(mesh, 20) / (math.pi * (30**2 - 20**2 + 10**2)), 1, delta=1e-3)
        self.assertEqual(mesh_check(mesh, [30])[1:], (0, 0))
        self.assertEqual(sorted(groups(mesh)), [7, 20])

    def test_zx_copies_in_free_air(self):  # 2D ZX job: Mirror z = 0, a drawn rectangle of air
        write_plane_rects(self.geo("zx.brep"), [(2, 1, 2, 2)], plane="ZX")
        write_plane_rects(self.geo("air.brep"), [(0, -6, 10, 12)], plane="ZX")
        group = self.sector_group((10, 20, 0, 30), [ID, MIRROR_Z], self.IRON, size=0.5)
        group["job"]["bodies"][0]["file"] = "geometry/zx.brep"
        mesh = self.meshed([group], free=[self.air_2d(size=1.5)])
        self.assertEqual(y_range(mesh), (0, 0))
        self.assertAlmostEqual(area(mesh) / 120, 1, delta=1e-3)
        self.assertEqual(sorted(groups(mesh)), [7, 20])
        xyz, found = read_mesh(mesh)
        t = xyz[found[2]]
        normals = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        self.assertEqual(len(np.unique(np.sign(normals[:, 1]))), 1)  # copies and air are turned the same way

    def test_cell_and_free_air_drawn_clockwise_are_meshed_counterclockwise(self):  # +Z in XY, +Y (+theta) in ZX
        for plane, normal in (("XY", (0, 0, 1)), ("ZX", (0, 1, 0))):
            with self.subTest(plane=plane):
                if plane == "XY":
                    write_sectors(self.geo("cell.brep"), (10, 20, -30, 0))
                    turn_over(self.geo("cell.brep"), centre=(0, 0, 0))  # the sector 0..30°, turned to -Z
                    write_plane_rects(self.geo("air.brep"), [(-30, -30, 60, 60)])
                    turn_over(self.geo("air.brep"))
                    transforms = [compose(rotation(60 * k), m) for k in range(6) for m in (ID, mirror_line(30))]
                else:  # write_plane_rects turns a ZX rectangle to -Y: the wrong side
                    write_plane_rects(self.geo("cell.brep"), [(2, 1, 2, 2)], plane="ZX")
                    write_plane_rects(self.geo("air.brep"), [(0, -6, 10, 12)], plane="ZX")
                    transforms = [ID, MIRROR_Z]
                group = self.sector_group((10, 20, 0, 30), transforms, self.IRON, size=1.0)
                group["job"]["bodies"][0]["file"] = "geometry/cell.brep"
                cells = self.meshed([group])
                self.assertEqual(clockwise(cells, normal), 0)
                self.assertEqual(clockwise(self.meshed([group], free=[self.air_2d(size=2.0)]), normal), 0)

    def test_free_air_on_the_moving_side(self):  # a free job takes the boundary of its own side only
        stator = self.sector_group((35, 45, 0, 20), self.spaced(), [{"mat_id": 5, "name": "S"}])
        rotor = self.sector_group((10, 15, 0, 20), self.spaced(), [{"mat_id": 6, "name": "R"}], "Rotor", side="moving")
        write_disc(self.geo("air.brep"), 30)  # holds the rotor's copies; the stator's are outside it
        mesh = self.meshed([stator, rotor], free=[self.air_2d(side="moving")])
        rotor_area = 12 * math.radians(20) / 2 * (15**2 - 10**2)
        self.assertAlmostEqual(area(mesh, 20) / (math.pi * 30**2 - rotor_area), 1, delta=1e-2)

    def test_sliding_with_free_air_outside_the_band(self):  # Task 3's motor, plus copies in a free ring outside it
        groups_3d, slide = self.slide_groups_3d()
        write_sector_solids(self.geo("coil.brep"), (35, 40, 0, 20, -3, 3))
        job = {"volumes": [{"mat_id": 1, "name": "Coil", "file": "geometry/coil.brep", "size": 3.0}]}
        job.update(surfaces=[], sizes=[])
        rows = [{"cell": 1, "file": None, "parts": [0] * 12}]
        parts = [{"mat_id": 8, "name": "Coil"}]
        coil = {"name": "Coil", "side": "fixed", "job": job, "cells": [1], "transforms": self.spaced()}
        groups_3d.append(dict(coil, parts=parts, rows=rows))
        write_ring(self.geo("air.brep"), 32, 44, -5, 5)
        free = {"side": "fixed", "job": {"volumes": [dict(self.AIR, size=4.0)], "surfaces": [], "sizes": []}}
        r = self.run_job(groups_3d, free=[free], slide=slide, dim=3)
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, rotor = self.mesh_file(), self.rotor_file()
        self.assertEqual(sorted(slide_nodes(fixed, 20)), sorted(slide_nodes(rotor, 20)))
        self.assertIn("Air", {v[0] for v in groups(fixed).values()})
        self.assertEqual(faces_in_three(fixed), 0)


class RefinementFieldsTest(unittest.TestCase):
    """The refinement fields survive the free model's face replacement (in-process gmsh)."""

    def setUp(self):
        gmsh.initialize()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.synchronize()
        meshcommon.apply_size_fields({})  # the background Min field the refinements join

    def tearDown(self):
        gmsh.finalize()

    @staticmethod
    def entry(**more):
        return dict(
            {"name": "R", "whole": [], "limit_to": [], "fine": 1.0, "coarse": 5.0, "fine_distance": 1.0, "growth": 2.0},
            **more,
        )

    def test_carry_retargets_refinement_fields(self):
        field = gmsh.model.mesh.field
        dist = field.add("Distance")
        field.setNumbers(dist, "SurfacesList", [1])
        restrict = field.add("Restrict")
        field.setNumbers(restrict, "VolumesList", [1])
        field.setNumbers(restrict, "SurfacesList", [1])
        meshgroups._carry_size_picks({1: [7, 8]}, 2)
        self.assertEqual([int(t) for t in field.getNumbers(dist, "SurfacesList")], [7, 8])
        faces = [int(t) for t in field.getNumbers(restrict, "SurfacesList")]
        self.assertIn(7, faces)
        self.assertIn(8, faces)
        self.assertNotIn(1, faces)

    def test_restrict_keeps_faces_when_volumes_go(self):
        field = gmsh.model.mesh.field
        meshcommon.apply_refinements([(self.entry(limit_to=[5]), {0: [1]})], {5: [1]}, 3)
        restrict = next(f for f in field.list() if field.getType(f) == "Restrict")
        faces = sorted(int(t) for t in field.getNumbers(restrict, "SurfacesList"))
        self.assertEqual(faces, [1, 2, 3, 4, 5, 6])
        meshgroups._carry_size_picks({1: []}, 3)
        self.assertEqual(list(field.getNumbers(restrict, "VolumesList")), [])
        self.assertEqual(sorted(int(t) for t in field.getNumbers(restrict, "SurfacesList")), faces)

    def test_restrict_keeps_the_face_between_two_limit_bodies(self):
        occ = gmsh.model.occ
        occ.addBox(10, 0, 0, 10, 10, 10)
        occ.fragment([(3, 1)], [(3, 2)])
        occ.synchronize()
        (shared,) = set(gmsh.model.getAdjacencies(3, 1)[1]) & set(gmsh.model.getAdjacencies(3, 2)[1])
        meshcommon.apply_refinements([(self.entry(limit_to=[5, 6]), {0: [1]})], {5: [1], 6: [2]}, 3)
        field = gmsh.model.mesh.field
        restrict = next(f for f in field.list() if field.getType(f) == "Restrict")
        faces = [int(t) for t in field.getNumbers(restrict, "SurfacesList")]
        self.assertIn(int(shared), faces)
        self.assertEqual(len(faces), len(set(faces)))
        self.assertEqual(len(faces), 11)

    def test_apply_refinements_returns_its_distance_fields(self):
        items = [(self.entry(name="A"), {2: [1]}), (self.entry(name="B"), {2: [2]})]
        made = meshcommon.apply_refinements(items, {}, 3)
        self.assertEqual([e["name"] for e, _ in made], ["A", "B"])
        self.assertTrue(all(gmsh.model.mesh.field.getType(f) == "Distance" for _, f in made))


# ---- the quad-layer ring of a cornered cell object (skin corner layers, stage 3): Studies of the plan's geometry table
# (test_symmetric_study._case: δ 1, 2 per δ, 3 δ deep, ratio 1.2, conductor size 4, iron 8), their jobs written by the
# job writer (ring_cell_job adds a ring only where a test forces one), meshed in this process (meshgroups.run)

RING_NOTE = "Skin Layer {}: MAT_ID {} got no clean quad layers at its corners; meshed again with graded triangles"
# the one note when the failure named no body (_ring_net, _free_net, gmsh's error): the rings of a group's cell
UNNAMED_NOTE = (
    "Skin Layer: the meshing failed without naming a body, so the quad layers at the corners of the body with them in"
    " the cell of group {} were turned off; meshed again with graded triangles"
)
FIT_NOTE = "Skin Layer {}: MAT_ID {}: the quad-layer ring did not fit the meshed geometry; graded triangles instead"


def _forced_ring(study, body, depth):
    """The ring skinring.build makes of body's outline, its layer edges as Validate reads them (validation.skin_ring
    without its refusals): (ring, to_3d)."""
    from emsolution import airshapes, geometry, skinring, validation

    shape = geometry.global_shape(body)
    to_2d, to_3d = validation._plane_maps(airshapes.study_plane(study))
    edges = validation.layer_edges(study, body, shape, _ring_bodies(study))
    loops = validation._ring_loops(shape.Faces[0], lambda e: any(real and e.isSame(x) for x, real in edges), to_2d)
    return skinring.build(loops, depth), to_3d


def ring_cell_job(study, bodies, forced=False):
    """Write study's job with the job writer, which gives each of bodies (cell objects with the ticked Skin Layer) that
    Validate accepts its quad-layer ring in its cell job, and a copy of the job without its rings beside it. forced: a
    body that skin_ring refuses gets the ring skinring.build makes of its outline all the same (_forced_ring), written
    by jobwriter._ring_entry into the whole-body skin entry of its cell MAT_ID. Returns (the job's path, the copy's
    path, {body Name: (group name, cell MAT_ID)})."""
    from emsolution import geometry, jobwriter, validation

    path = jobwriter.write_job(study)
    folder = os.path.dirname(path)
    with open(path, encoding="utf-8") as fh:
        job = json.load(fh)
    plain = json.loads(json.dumps(job))
    for group in plain["symmetric"]["groups"]:
        for entry in group["job"].get("skin", []):
            entry.pop("ring", None)
    today = os.path.join(folder, "job_today.json")
    with open(today, "w", encoding="utf-8") as fh:
        json.dump(plain, fh)
    (item,) = objects.skin_layers(study)
    depth, first = item.LayerDepth * item.SkinDepth.Value, item.SkinDepth.Value / item.ElementsPerDepth
    groups_ = objects.symmetric_groups(study)
    where = {}
    for body in bodies:
        k, group = next((k, g) for k, g in enumerate(groups_) if body in g.Cells)
        cell_job = job["symmetric"]["groups"][k]["job"]
        m = list(group.Cells).index(body) + 1
        entry = next(e for e in cell_job["skin"] if m in e["mat_ids"])
        where[body.Name] = (job["symmetric"]["groups"][k]["name"], m)
        if any(r["mat_id"] == m for r in entry.get("ring", [])):  # the job writer's
            continue
        ring, reason, _ = validation.skin_ring(
            study, body, geometry.global_shape(body), _ring_bodies(study), depth, first
        )
        assert forced and ring is None and reason, (body.Name, reason)
        ring, to_3d = _forced_ring(study, body, depth)
        name = f"g{k + 1}_skin_ring_test_{m}"
        entry.setdefault("ring", []).append(jobwriter._ring_entry(folder, ring, to_3d, m, name))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    return path, today, where


@pytest.fixture
def cell_ring_doc(tmp_path):
    doc = App.newDocument("CellRingMesh")
    yield doc, str(tmp_path / "ring.FCStd")
    for name in list(App.listDocuments()):
        App.closeDocument(name)


@pytest.fixture
def cell_spy(monkeypatch):
    """Records each pass's job["ring_off"] (one entry per mesh_cell: (group name, ring_off)), the build rounds per
    group (prepare_images) and, after each cell is meshed, per MAT_ID with a ring: its pieces' element types, their
    quads, their lowest minSICN and the nodes of its ends on the cell's boundary."""
    seen = {"passes": [], "rounds": {}, "cells": []}
    real_cell, real_generate, real_prepare = meshgroups.mesh_cell, meshgroups._generate_cell, meshgroups.prepare_images

    def mesh_cell(group, job, *args, **kw):
        seen["passes"].append((group["name"], json.loads(json.dumps(job.get("ring_off")))))
        return real_cell(group, job, *args, **kw)

    def prepare_images(group, *args, **kw):
        seen["rounds"][group["name"]] = seen["rounds"].get(group["name"], 0) + 1
        return real_prepare(group, *args, **kw)

    def generate_cell(group, job, dim, late=None):
        real_generate(group, job, dim, late)
        ringed = {}
        for m, ring in group["job"].get("ringed", {}).items():
            types = [list(gmsh.model.mesh.getElements(2, f)[0]) for f in ring["pieces"]]
            quads = sum(len(gmsh.model.mesh.getElementsByType(meshcommon.QUAD, f)[0]) for f in ring["pieces"])
            ends = []
            for c, _ in ring["ends"]:
                if len(gmsh.model.getAdjacencies(1, c)[0]) == 1:  # on the cell's boundary, not a mitre
                    ends += list(np.reshape(gmsh.model.mesh.getNodes(1, c, includeBoundary=True)[1], (-1, 3)))
            ringed[m] = {"types": types, "quads": quads, "worst": meshcommon._worst(2, ring["pieces"]), "ends": ends}
        seen["cells"].append({"group": group["name"], "ringed": ringed})

    monkeypatch.setattr(meshgroups, "mesh_cell", mesh_cell)
    monkeypatch.setattr(meshgroups, "prepare_images", prepare_images)
    monkeypatch.setattr(meshgroups, "_generate_cell", generate_cell)
    return seen


def mesh_in_process(path):
    """Mesh the job at path as the mesher does (meshgroups.run, mesher2d.build). Returns the mesh file's path."""
    import mesher2d

    return meshgroups.run(path, mesher2d.build)["mesh_file"]


def mesh_stats(path):
    """{"elements", "quads", "worst" minSICN} of the 2D elements of a mesh file."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        types, tags, _ = gmsh.model.mesh.getElements(2)
        every = [int(t) for ts in tags for t in ts]
        quads = sum(len(ts) for t, ts in zip(types, tags) if t == meshcommon.QUAD)
        return {"elements": len(every), "quads": quads, "worst": min(gmsh.model.mesh.getElementQualities(every))}
    finally:
        gmsh.finalize()


def _last_cells(seen):
    """{group name: the ringed MAT_IDs of the cell's last pass}."""
    return {c["group"]: c["ringed"] for c in seen["cells"]}


def _passes(seen, group):
    return [off for name, off in seen["passes"] if name == group]


def _ring_case(cell_ring_doc, name, along=0.0):
    doc, file = cell_ring_doc
    study, feats, item = _case(doc, name)
    item.SurfaceSize = along
    symcases.finish(study, file)
    bodies = [feats[n] for n in (("LowerCell", "UpperCell") if name == "D" else ("BarCell",))]
    return study, bodies, item


@pytest.mark.parametrize("name", ["A", "B", "C", "D", "F_air", "G"])
def test_ring_in_a_cell(cell_ring_doc, cell_spy, capsys, name):
    study, bodies, item = _ring_case(cell_ring_doc, name)
    path, today_path, where = ring_cell_job(study, bodies)
    today = mesh_stats(mesh_in_process(today_path))
    capsys.readouterr()
    cell_spy["cells"].clear()
    cell_spy["rounds"].clear()
    stats = mesh_stats(mesh_in_process(path))  # _check_contacts passes: the run does not raise
    notes = capsys.readouterr().err
    assert "graded triangles" not in notes, notes
    (group,) = {g for g, _ in where.values()}
    ringed = _last_cells(cell_spy)[group]
    assert sorted(ringed) == sorted(m for _, m in where.values())
    for m, r in ringed.items():
        assert all(t == [meshcommon.QUAD] for t in r["types"]), (m, r["types"])  # only quads in every piece
        assert r["worst"] > 0, (m, r["worst"])
    assert stats["worst"] > 0 and stats["quads"] > 0, stats
    # elements with the ring / without, measured 2026-12-04 as in the spike: A 906 / 946, B 4500 / 4512, C 5376 / 6000,
    # D 6612 / 6672, F_air 2836 / 3156, G 6872 / 7414; lowest minSICN in the pieces 0.13 (D) to 0.67 (C)
    assert stats["elements"] < today["elements"], (stats, today)
    assert cell_spy["rounds"] == {group: 1}  # the ring's points on the sides need no second build
    if name == "C":  # the ring's ends on the 0 degree side, turned by 30 degrees, are those on the 30 degree side
        (ends,) = [r["ends"] for r in ringed.values()]
        zero = [p for p in ends if abs(p[1]) < 1e-9]
        thirty = [p for p in ends if abs(math.degrees(math.atan2(p[1], p[0])) - 30) < 1e-7]
        turned = [_polar(math.hypot(p[0], p[1]), 30) for p in zero]
        assert len(zero) == len(thirty) > 0, (zero, thirty)
        for a, b in ((turned, thirty), (thirty, turned)):
            assert all(min(math.dist(p[:2], q[:2]) for q in b) < 1e-6 for p in a)


@pytest.mark.parametrize("name", ["A", "C"])
def test_ring_in_a_cell_with_size_along(cell_ring_doc, cell_spy, name):
    study, bodies, _ = _ring_case(cell_ring_doc, name, along=2.0)
    path, today_path, _ = ring_cell_job(study, bodies)
    today = mesh_stats(mesh_in_process(today_path))
    stats = mesh_stats(mesh_in_process(path))
    assert stats["worst"] > 0 and stats["quads"] > 0, stats
    assert stats["elements"] < 0.5 * today["elements"], (stats, today)  # measured: A 270 / 946, C 1800 / 6000


def test_ring_that_does_not_fit_a_cell_falls_back(cell_ring_doc, cell_spy, capsys):
    """Case G, one corner of one piece moved 1 mm: one restart, graded triangles, the fit note once."""
    study, bodies, item = _ring_case(cell_ring_doc, "G")
    path, today_path, where = ring_cell_job(study, bodies)
    with open(path, encoding="utf-8") as fh:
        job = json.load(fh)
    ((group, m),) = where.values()
    (entry,) = [e for e in job["symmetric"]["groups"][0]["job"]["skin"] if "ring" in e]
    entry["ring"][0]["pieces"][0]["corners"][0][0] += 1.0
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    today = mesh_stats(mesh_in_process(today_path))
    capsys.readouterr()
    cell_spy["passes"].clear()
    stats = mesh_stats(mesh_in_process(path))
    notes = capsys.readouterr().err
    assert notes.count(FIT_NOTE.format(item.Label, m)) == 1, notes
    assert RING_NOTE.format(item.Label, m) not in notes, notes
    assert _passes(cell_spy, group) == [None, {group: [m]}]
    assert stats["quads"] == 0
    assert_like_today(stats["elements"], today["elements"])


@pytest.mark.parametrize("name", ["C_asym", "E", "F"])
def test_ring_refused_by_validate_falls_back_in_the_cell(cell_ring_doc, cell_spy, capsys, name):
    """A ring that Validate refuses ("ends", "copy", "row"), written all the same: the net meshes the job again as
    graded triangles, after one restart, with the note."""
    study, bodies, item = _ring_case(cell_ring_doc, name)
    path, today_path, where = ring_cell_job(study, bodies, forced=True)
    ((group, m),) = where.values()
    today = mesh_stats(mesh_in_process(today_path))
    capsys.readouterr()
    cell_spy["passes"].clear()
    stats = mesh_stats(mesh_in_process(path))
    notes = capsys.readouterr().err
    assert notes.count(UNNAMED_NOTE.format(group)) == 1, notes
    assert "got no clean quad layers" not in notes, notes
    assert _passes(cell_spy, group) == [None, {group: [m]}]
    assert stats["quads"] == 0
    assert_like_today(stats["elements"], today["elements"])


def _two_groups(cell_ring_doc):
    """Case A twice, side by side (bars x -8..8 and 52..68 on the mirror y = 0), each its own Symmetric Group, one
    ticked Skin Layer on both bars. Returns (study, the two bars, the Skin Layer)."""
    from emsolution import symmetry

    doc, file = cell_ring_doc
    study = objects.make_study(doc, "2D")
    study.MeshSizesGroup.DefaultMeshSize = 8.0
    libs = symcases.libraries(study)
    bars = []
    for k, x in enumerate((0, 60), 1):
        bar = symcases.feature(doc, f"Bar{k}Cell", _poly((x - 8, 0), (x + 8, 0), (x + 8, 6), (x - 8, 6)))
        iron_face = _poly((x - 20, 0), (x + 20, 0), (x + 20, 16), (x - 20, 16)).cut(bar.Shape).Faces[0]
        iron = symcases.feature(doc, f"Iron{k}Cell", iron_face)
        count = len(symmetry.transforms([symcases.mirror_rule(0)]))
        rows = {c.Name: {"mode": "table", "table": [c.Name[:-4]] * count} for c in (iron, bar)}
        lib = {iron.Name: libs["Steel"], bar.Name: libs["Copper"]}
        symcases.group(study, f"G{k}", [iron, bar], [symcases.mirror_rule(0)], rows=rows, lib=lib)
        bars.append(bar)
    objects.make_mesh_size(study, 4.0, [(b, "") for b in bars])
    item = objects.make_skin_layer(study, [(b, "") for b in bars], 1.0)
    item.ElementsPerDepth, item.LayerDepth, item.QuadLayers = 2, 3.0, True
    symcases.finish(study, file)
    return study, bars, item


def test_ring_off_is_kept_per_group(cell_ring_doc, cell_spy, capsys):
    """Two groups whose cells both carry a ring of cell MAT_ID 2; the first one's does not fit: only the first group's
    MAT_ID goes into ring_off, the second keeps its quads."""
    study, bars, item = _two_groups(cell_ring_doc)
    path, _, where = ring_cell_job(study, bars)
    (first, m), (second, m2) = where[bars[0].Name], where[bars[1].Name]
    assert m == m2 and first != second
    with open(path, encoding="utf-8") as fh:
        job = json.load(fh)
    (entry,) = [e for e in job["symmetric"]["groups"][0]["job"]["skin"] if "ring" in e]
    entry["ring"][0]["pieces"][0]["corners"][0][0] += 1.0
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    mesh_in_process(path)
    notes = capsys.readouterr().err
    assert notes.count(FIT_NOTE.format(item.Label, m)) == 1, notes
    assert _passes(cell_spy, first) == [None, {first: [m]}]
    assert _passes(cell_spy, second) == [{first: [m]}]  # the first group fails before the second is meshed
    cells = _last_cells(cell_spy)
    assert cells[first] == {}
    assert all(t == [meshcommon.QUAD] for t in cells[second][m]["types"]), cells[second]


def test_cell_failing_again_without_its_ring_shows_its_own_error(cell_ring_doc, cell_spy, capsys, monkeypatch):
    """The check of the copies fails every time (patched): with the ring, the net meshes the job again without it,
    and the error is the check's own; without a ring it is shown at once, as today."""
    study, bodies, item = _ring_case(cell_ring_doc, "A")
    path, today_path, where = ring_cell_job(study, bodies)
    ((group, m),) = where.values()
    error = f"the copies of {group} do not match near (0, 0): patched"

    def check_contacts(*args):
        raise meshcommon.JobError(error)

    monkeypatch.setattr(meshgroups, "_check_contacts", check_contacts)
    with pytest.raises(meshcommon.JobError) as failed:
        mesh_in_process(path)
    assert str(failed.value) == error
    notes = capsys.readouterr().err
    assert notes.count(UNNAMED_NOTE.format(group)) == 1, notes  # the check's error names no body: not MAT_ID m's note
    assert "got no clean quad layers" not in notes, notes
    assert _passes(cell_spy, group) == [None, {group: [m]}]
    cell_spy["passes"].clear()
    with pytest.raises(meshcommon.JobError) as failed:
        mesh_in_process(today_path)
    assert str(failed.value) == error
    assert "quad layers at its corners" not in capsys.readouterr().err
    assert _passes(cell_spy, group) == [None]

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(meshgroups, "_check_contacts", interrupted)
    cell_spy["passes"].clear()
    with pytest.raises(KeyboardInterrupt):
        mesh_in_process(path)
    assert _passes(cell_spy, group) == [None]


def test_cell_error_before_its_ring_is_read_is_shown_at_once(cell_ring_doc, cell_spy, capsys, monkeypatch):
    """Case A, its images refused (patched, as a structured cell split by a copy is): that comes before the build reads
    the ring file, so the net passes it through on the first pass, with no note."""
    study, bodies, item = _ring_case(cell_ring_doc, "A")
    path, _, where = ring_cell_job(study, bodies)
    ((group, m),) = where.values()
    error = f"group {group}: the structured cell Bar would have to be split where a copy touches part of its face"

    def prepare_images(*args, **kw):
        raise meshcommon.JobError(error)

    monkeypatch.setattr(meshgroups, "prepare_images", prepare_images)
    capsys.readouterr()
    with pytest.raises(meshcommon.JobError) as failed:
        mesh_in_process(path)
    assert str(failed.value) == error
    assert "meshed again" not in capsys.readouterr().err
    assert _passes(cell_spy, group) == [None]


def test_ring_off_is_kept_for_the_second_group(cell_ring_doc, cell_spy, capsys):
    """Two groups whose cells both carry a ring of cell MAT_ID 2; the second one's does not fit: only its MAT_ID goes
    into ring_off, and the first group keeps its quads."""
    study, bars, item = _two_groups(cell_ring_doc)
    path, _, where = ring_cell_job(study, bars)
    (first, m), (second, m2) = where[bars[0].Name], where[bars[1].Name]
    assert m == m2 and first != second
    with open(path, encoding="utf-8") as fh:
        job = json.load(fh)
    (entry,) = [e for e in job["symmetric"]["groups"][1]["job"]["skin"] if "ring" in e]
    entry["ring"][0]["pieces"][0]["corners"][0][0] += 1.0
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    stats = mesh_stats(mesh_in_process(path))
    notes = capsys.readouterr().err
    assert notes.count(FIT_NOTE.format(item.Label, m)) == 1, notes
    assert _passes(cell_spy, first) == [None, {second: [m]}]
    assert _passes(cell_spy, second) == [None, {second: [m]}]
    cells = _last_cells(cell_spy)
    assert cells[second] == {}
    assert all(t == [meshcommon.QUAD] for t in cells[first][m]["types"]), cells[first]
    assert stats["quads"] == 2 * cells[first][m]["quads"] > 0  # the first group's two copies


def test_along_failing_in_a_ringed_cell_goes_to_along_off(cell_ring_doc, cell_spy, capsys, monkeypatch):
    """Case A with 2 mm along the surface, its check after meshing failing once (patched): the cell's MAT_ID goes into
    along_off, not ring_off, and the ring stays."""
    study, bodies, item = _ring_case(cell_ring_doc, "A", along=2.0)
    path, _, where = ring_cell_job(study, bodies)
    ((group, m),) = where.values()
    real, real_cell, failed, along_off = meshcommon.check_along, meshgroups.mesh_cell, [], []

    def check_along(job, dim):
        if job.get("along") and not failed:
            failed.append(dict(job["along"]))
            raise meshcommon.AlongFailed(dict(job["along"]))
        real(job, dim)

    def mesh_cell(group_, job, *args, **kw):
        along_off.append(json.loads(json.dumps(job.get("along_off"))))
        return real_cell(group_, job, *args, **kw)

    monkeypatch.setattr(meshcommon, "check_along", check_along)
    monkeypatch.setattr(meshgroups, "mesh_cell", mesh_cell)
    stats = mesh_stats(mesh_in_process(path))
    notes = capsys.readouterr().err
    assert "graded triangles" not in notes, notes
    assert [list(map(int, f)) for f in failed] == [[m]]
    assert along_off == [None, {group: [m]}]
    assert _passes(cell_spy, group) == [None, None]
    ringed = _last_cells(cell_spy)[group]
    assert list(ringed) == [m] and all(t == [meshcommon.QUAD] for t in ringed[m]["types"]), ringed
    assert stats["quads"] > 0


ALONG_NOTE = "Skin Layer {}: MAT_ID {} got no clean layers with the size along the surface; meshed again without it"


def _block_case(cell_ring_doc, along):
    """A half bar x -8..8, y 0..6 on a mirror (a cell object, layers 1.5 mm deep, along the surface), a free block
    x -2..2, y 6..8 on its top edge, an Air Region. Returns (the job's path, the job's path without rings, the bar's
    group name, its cell MAT_ID, the Skin Layer)."""
    doc, file = cell_ring_doc
    bar = _poly((-8, 0), (8, 0), (8, 6), (-8, 6))
    air = dict(Center=App.Vector(), Length=100, Width=100)
    free = [("Block", _poly((-2, 6), (2, 6), (2, 8), (-2, 8)))]
    cells = [("BarCell", bar, "Copper")]
    study, feats, item = _skinned_group(doc, cells, [symcases.mirror_rule(0)], ["BarCell"], air=air, free=free)
    item.LayerDepth, item.SurfaceSize = 1.5, along
    symcases.finish(study, file)
    path, today_path, where = ring_cell_job(study, [feats["BarCell"]])
    ((group, m),) = where.values()
    return path, today_path, group, m, item


def _spy_along_off(monkeypatch):
    """The job["along_off"] of each pass (one entry per mesh_cell)."""
    seen, real = [], meshgroups.mesh_cell

    def mesh_cell(group, job, *args, **kw):
        seen.append(json.loads(json.dumps(job.get("along_off"))))
        return real(group, job, *args, **kw)

    monkeypatch.setattr(meshgroups, "mesh_cell", mesh_cell)
    return seen


def test_free_object_failing_on_a_ring_with_size_along_keeps_the_ring(cell_ring_doc, cell_spy, capsys, monkeypatch):
    """The free block's corners on the bar's top edge, whose ring takes 3 mm along the surface: the free job fails
    (a copy crosses the block's surface), so the job is meshed again with the bar's MAT_ID in along_off: one restart,
    the ring kept (quads in its pieces), the note of the size along the surface."""
    path, _, group, m, item = _block_case(cell_ring_doc, 3.0)
    along_off = _spy_along_off(monkeypatch)
    capsys.readouterr()
    stats = mesh_stats(mesh_in_process(path))
    notes = capsys.readouterr().err
    assert notes.count(ALONG_NOTE.format(item.Label, m)) == 1, notes
    assert "graded triangles" not in notes, notes
    assert along_off == [None, {group: [m]}]
    assert _passes(cell_spy, group) == [None, None]
    ringed = _last_cells(cell_spy)[group]
    assert list(ringed) == [m] and all(t == [meshcommon.QUAD] for t in ringed[m]["types"]), ringed
    assert stats["quads"] == 2 * ringed[m]["quads"] > 0, stats  # measured 2026-12-04: 2530 elements, 224 quads


def test_free_object_failing_beside_rings_turns_them_off(cell_ring_doc, cell_spy, capsys, monkeypatch):
    """The free job fails on every pass (patched): first the ring's size along the surface goes off, then the ring,
    and the error shown is the free job's own."""
    path, _, group, m, item = _block_case(cell_ring_doc, 3.0)
    along_off = _spy_along_off(monkeypatch)
    error = "free object Block: patched"

    def mesh_free(*args):
        raise meshcommon.JobError(error)

    monkeypatch.setattr(meshgroups, "mesh_free", mesh_free)
    capsys.readouterr()
    with pytest.raises(meshcommon.JobError) as failed:
        mesh_in_process(path)
    assert str(failed.value) == error
    notes = capsys.readouterr().err
    assert notes.count(ALONG_NOTE.format(item.Label, m)) == 1, notes
    assert notes.count(UNNAMED_NOTE.format(group)) == 1, notes
    assert "got no clean quad layers" not in notes, notes
    assert along_off == [None, {group: [m]}, {group: [m]}]
    assert _passes(cell_spy, group) == [None, None, {group: [m]}]


def test_free_object_failing_without_rings_passes_through(cell_ring_doc, cell_spy, capsys, monkeypatch):
    """The same Study meshed without its rings, the free job failing (gmsh's own error, patched): shown at once, no
    note, one pass; KeyboardInterrupt is never caught."""
    path, today_path, group, m, item = _block_case(cell_ring_doc, 3.0)

    def mesh_free(*args):
        raise Exception("patched")

    monkeypatch.setattr(meshgroups, "mesh_free", mesh_free)
    capsys.readouterr()
    with pytest.raises(Exception, match="^patched$"):
        mesh_in_process(today_path)
    assert "meshed again" not in capsys.readouterr().err
    assert _passes(cell_spy, group) == [None]

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(meshgroups, "mesh_free", interrupted)
    cell_spy["passes"].clear()
    with pytest.raises(KeyboardInterrupt):
        mesh_in_process(path)
    assert _passes(cell_spy, group) == [None]


@pytest.mark.parametrize("kind", [meshcommon.JobError, Exception])
def test_free_build_failing_beside_rings_is_shown_at_once(cell_ring_doc, cell_spy, capsys, monkeypatch, kind):
    """The free job's build fails (patched: the mesher's error or gmsh's own), beside a ring with a size along the
    surface: the free objects' build reads no cell's ring, so its error is shown on the first pass, nothing turned
    off, no note."""
    import mesher2d

    path, _, group, m, item = _block_case(cell_ring_doc, 3.0)
    along_off = _spy_along_off(monkeypatch)
    real = mesher2d.build

    def build(job, folder):
        if job.get("copies_apart"):
            raise kind("bodies Block and Other overlap")
        return real(job, folder)

    monkeypatch.setattr(mesher2d, "build", build)
    capsys.readouterr()
    with pytest.raises(kind, match="^bodies Block and Other overlap$"):
        mesh_in_process(path)
    assert "meshed again" not in capsys.readouterr().err
    assert along_off == [None]
    assert _passes(cell_spy, group) == [None]


# ---- end to end: the Study validated, its job written by the job writer (no hand-made ring), meshed in this process


def _cell_mat_ids(study, names, feats):
    (group,) = objects.symmetric_groups(study)
    return sorted(list(group.Cells).index(feats[n]) + 1 for n in names)


def _zx_case(doc):
    """Case A in the plane y = 0, mirrored at z = 0 (an axisymmetric Study's mirror has its normal along z): iron
    z 0..16, x 0..32, the half bar z 0..6, x 4..20 on the mirror line."""
    bar = _poly((0, 4), (6, 4), (6, 20), (0, 20), plane="ZX")  # _poly's (u, v) is (z, x) here
    iron = _poly((0, 0), (16, 0), (16, 32), (0, 32), plane="ZX").cut(bar).Faces[0]
    mirror = {"kind": "mirror", "point": [0, 0, 0], "normal": [0, 0, 1]}
    return _skinned_group(doc, [("IronCell", iron, "Steel"), ("BarCell", bar, "Copper")], [mirror], ["BarCell"])


@pytest.mark.parametrize(
    "name, plane", [("A", "XY"), ("C", "XY"), ("D", "XY"), ("F_air", "XY"), ("G", "XY"), ("A", "ZX")]
)
def test_cornered_cell_objects_get_quad_layers(cell_ring_doc, cell_spy, capsys, name, plane):
    """No Skin Layer warning; the cell job carries the ring of every skinned cell object; one pass, no note; quads only
    in the ring's pieces and in each copy of them; no inverted element."""
    from emsolution import jobwriter

    doc, file = cell_ring_doc
    study, feats, item = _zx_case(doc) if plane == "ZX" else _case(doc, name)
    symcases.finish(study, file)
    assert _skin_texts(study, item) == []
    names = ("LowerCell", "UpperCell") if name == "D" else ("BarCell",)
    want = _cell_mat_ids(study, names, feats)
    path = jobwriter.write_job(study)
    with open(path, encoding="utf-8") as fh:
        (group,) = json.load(fh)["symmetric"]["groups"]
    assert sorted(r["mat_id"] for e in group["job"]["skin"] for r in e.get("ring", [])) == want
    capsys.readouterr()
    mesh = mesh_in_process(path)
    notes = capsys.readouterr().err
    assert "quad layers" not in notes and "graded triangles" not in notes, notes
    assert _passes(cell_spy, group["name"]) == [None]
    ringed = _last_cells(cell_spy)[group["name"]]
    assert sorted(ringed) == want
    for m, r in ringed.items():
        assert all(t == [meshcommon.QUAD] for t in r["types"]), (m, r["types"])
    stats = mesh_stats(mesh)
    assert stats["quads"] == len(group["transforms"]) * sum(r["quads"] for r in ringed.values()) > 0, stats
    if plane == "XY":
        assert mesh_check(mesh, ())[1] == 0  # no inverted element
    else:
        assert stats["worst"] > 0, stats
    # measured 2026-12-04 (elements, as the spike's): A 906, C 5376, D 6612, F_air 2836, G 6872, A in ZX 892


@pytest.mark.parametrize("name, reason, today", [("C_asym", "ends", 6120), ("E", "copy", 3912), ("F", "row", 3456)])
def test_refused_cell_objects_mesh_as_today(cell_ring_doc, cell_spy, capsys, name, reason, today):
    """Validate's warning with its reason; no ring in the job; one pass, no quads, only the mesher's note of today for a
    cornered body without a ring; the element count of the spike's run of the same job (measured 2026-12-04)."""
    from emsolution import jobwriter, validation

    doc, file = cell_ring_doc
    study, feats, item = _case(doc, name)
    symcases.finish(study, file)
    bar = feats["BarCell"]
    assert _skin_texts(study, item) == [
        f"Skin Layer {item.Label}: {objects.display_name(bar)} {validation.RING_REASONS[reason]}"
    ]
    path = jobwriter.write_job(study)
    with open(path, encoding="utf-8") as fh:
        (group,) = json.load(fh)["symmetric"]["groups"]
    assert not [e for e in group["job"]["skin"] if "ring" in e]
    assert not [f for f in os.listdir(os.path.join(os.path.dirname(path), "geometry")) if "skin_ring" in f]
    capsys.readouterr()
    stats = mesh_stats(mesh_in_process(path))
    (m,) = _cell_mat_ids(study, ["BarCell"], feats)
    sharp = f"NOTE: Skin Layer {item.Label}: MAT_ID {m} gets no quad layers here; graded triangles instead"
    assert capsys.readouterr().err.splitlines() == [sharp]
    assert _passes(cell_spy, group["name"]) == [None]
    assert stats["quads"] == 0
    assert_like_today(stats["elements"], today)


def test_cell_object_against_a_cell_object_on_a_cut_meshes_as_today(cell_ring_doc, cell_spy, capsys):
    """The semi-closed slot (its top edge against the tooth tips, the opening left to the Air Region): refused with
    "split" as the refused cases above, so one pass and no ring note (measured 2026-12-04: 1900 elements)."""
    test_refused_cell_objects_mesh_as_today(cell_ring_doc, cell_spy, capsys, "slot", "split", 1900)


if __name__ == "__main__":
    unittest.main()
