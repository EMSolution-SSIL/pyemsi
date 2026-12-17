"""Mesher tests. Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_mesher.py"""

import hashlib
import json
import math
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import gmsh
import numpy as np

MESHER = os.path.join(os.path.dirname(__file__), "..", "..", "freecad_addon", "emsolution", "mesher.py")


def write_box(path, x, y, z, dx, dy, dz):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(x, y, z, dx, dy, dz)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_rect(path, x, y, z, dx, dy):
    """Rectangle in the plane z = const."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addRectangle(x, y, z, dx, dy)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_rect_x(path, x, y, z, dy, dz):
    """Rectangle in the plane x = const."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        face = gmsh.model.occ.addRectangle(0, 0, 0, dz, dy)  # (a, b, 0) turns to (0, b, a)
        gmsh.model.occ.rotate([(2, face)], 0, 0, 0, 0, 1, 0, -math.pi / 2)
        gmsh.model.occ.translate([(2, face)], x, y, z)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_line(path, p, q):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addLine(gmsh.model.occ.addPoint(*p), gmsh.model.occ.addPoint(*q))
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_point(path, p):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addPoint(*p)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_rings(path, *rings):
    """One BREP holding a solid ring sector about Z per (inner, outer, z0, height[, a0, a1]): a cylinder when inner
    is 0, from angle a0 to a1 (degrees, default the full turn)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        for inner, outer, z0, h, *angles in rings:
            a0, a1 = angles or (0.0, 360.0)
            sweep = math.radians(a1 - a0)
            vol = [(3, occ.addCylinder(0, 0, z0, 0, 0, h, outer, angle=sweep))]
            if inner:
                vol = occ.cut(vol, [(3, occ.addCylinder(0, 0, z0 - 1, 0, 0, h + 2, inner, angle=sweep))])[0]
            occ.rotate(vol, 0, 0, 0, 0, 0, 1, math.radians(a0))
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_revolved(path, p, q, a0, a1):
    """The face swept by the line p-q turning about Z from angle a0 to a1 (degrees): a cylinder piece for a vertical
    line, a disc or ring piece for a radial one. Built like FreeCAD's half faces, so a disc piece has a corner on Z."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        line = occ.addLine(occ.addPoint(*p), occ.addPoint(*q))
        out = occ.revolve([(1, line)], 0, 0, 0, 0, 0, 1, math.radians(a1 - a0))
        occ.rotate([dt for dt in out if dt[0] == 2], 0, 0, 0, 0, 0, 1, math.radians(a0))
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_sphere_shell(path, outer, inner):
    """The octant of a spherical shell. Both spherical faces have the pole of their sphere, a zero-length edge, on a
    corner."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        big = occ.addSphere(0, 0, 0, outer, angle1=0, angle2=math.pi / 2, angle3=math.pi / 2)
        small = occ.addSphere(0, 0, 0, inner, angle1=0, angle2=math.pi / 2, angle3=math.pi / 2)
        occ.cut([(3, big)], [(3, small)])
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_arc(path, p, q, centre):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        occ.addCircleArc(occ.addPoint(*p), occ.addPoint(*centre), occ.addPoint(*q))
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def read_nodes(path):
    """[(x, y, z)] of the nodes of a mesh file, rounded to 1e-9."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        c = gmsh.model.mesh.getNodes()[1]
    finally:
        gmsh.finalize()
    return [tuple(round(x, 9) + 0.0 for x in c[i : i + 3]) for i in range(0, len(c), 3)]


def box_lines(x=0.0):
    """The 12 edges of the unit box at x as point pairs."""
    pts = [(x + i, j, k) for i in (0, 1) for j in (0, 1) for k in (0, 1)]
    return [(p, q) for a, p in enumerate(pts) for q in pts[a + 1 :] if sum(abs(u - v) for u, v in zip(p, q)) == 1]


def air_grading(name="Grow", mat_ids=(2,), growth=60.0, far=20.0):
    """An entry of job["air_grading"]."""
    return {"name": name, "mat_ids": list(mat_ids), "growth": growth, "far": far}


def simplices(path, dim, group=None):
    """[(corner points)] of the dim-dimensional triangles (2D) or tetrahedra (3D) of a mesh file, of one physical
    group if given."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        tags, coords = gmsh.model.mesh.getNodes()[:2]
        at = {int(t): tuple(float(x) for x in coords[3 * k : 3 * k + 3]) for k, t in enumerate(tags)}
        if group is None:
            ents = [t for _, t in gmsh.model.getEntities(dim)]
        else:
            ents = gmsh.model.getEntitiesForPhysicalGroup(dim, group)
        out = []
        for e in ents:
            for nodes in gmsh.model.mesh.getElements(dim, e)[2]:
                n = dim + 1
                out += [tuple(at[int(t)] for t in nodes[k : k + n]) for k in range(0, len(nodes), n)]
    finally:
        gmsh.finalize()
    return out


def facets(elements, keep):
    """The faces (of tetrahedra) or edges (of triangles) that only one of the elements has, with every corner passing
    keep(point): the boundary of the elements, or a part of it."""
    count = {}
    for e in elements:
        for k in range(len(e)):
            f = tuple(sorted(e[:k] + e[k + 1 :]))
            count[f] = count.get(f, 0) + 1
    return [f for f, n in count.items() if n == 1 and all(keep(p) for p in f)]


def band_edge(elements, half, lo, hi):
    """Mean length of the first edge of the elements whose centre lies lo..hi from the box |x_i| <= half_i (the spikes'
    measure of the local size)."""
    lengths = []
    for e in elements:
        c = [sum(p[i] for p in e) / len(e) for i in range(3)]
        if lo <= math.hypot(*(max(abs(x) - h, 0) for x, h in zip(c, half))) < hi:
            lengths.append(math.dist(e[0], e[1]))
    return sum(lengths) / len(lengths)


def skin(name="Skin", mat_ids=(1,), depth=1.0, per_depth=2.0, layer=3.0):
    """An entry of job["skin"]."""
    return {
        "name": name,
        "mat_ids": list(mat_ids),
        "depth": depth,
        "per_depth": per_depth,
        "layer": layer,
        "quads": False,
    }


def depth_edge(elements, depth, lo, hi=math.inf):
    """Mean length of the first edge of the elements whose centre c lies lo..hi below the surface, depth(c) deep."""
    lengths = []
    for e in elements:
        if lo <= depth([sum(p[i] for p in e) / len(e) for i in range(3)]) < hi:
            lengths.append(math.dist(e[0], e[1]))
    return sum(lengths) / len(lengths)


def write_cylinder_and_end(path, end_path, r, z0, length):
    """A cylinder about Z from z0, and its end face at z0 (the profile of a Swept Body), the same OCC face."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        cyl = occ.addCylinder(0, 0, z0, 0, 0, length, r)
        occ.synchronize()
        gmsh.write(path)
        faces = [abs(f) for _, f in gmsh.model.getBoundary([(3, cyl)])]
        face = next(f for f in faces if abs(gmsh.model.getBoundingBox(2, f)[5] - z0) < 1e-6)
        occ.copy([(2, face)])
        occ.remove([(3, cyl)], recursive=True)
        occ.synchronize()
        gmsh.write(end_path)
    finally:
        gmsh.finalize()


# the "section" block of a solid whose section face has a Transfinite Body and a Recombine: a grid of quads
GRID = {
    "sizes": [],
    "refine": [],
    "transfinite": {"structured": True, "corner_files": [], "edges": []},
    "recombine": True,
}


def swept(
    profile,
    mat_id=1,
    name="Bar",
    path_size=4.0,
    section_size=2.0,
    recombine=True,
    skin=None,
    advance=40.0,
    section=None,
):
    """An entry of job["swept"]: one straight solid along +Z from its profile; section: its solid's "section" block."""
    piece = {"origin": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "angle": 0.0, "advance": advance}
    solid = {"profile": "geometry/" + profile, "pieces": [piece]}
    if section:
        solid["section"] = section
    return {
        "name": name,
        "mat_id": mat_id,
        "path_size": path_size,
        "section_size": section_size,
        "recombine": recombine,
        "skin": skin,
        "solids": [solid],
    }


def write_revolved_rect(path, profile_path, x0, x1, z0, z1, angle):
    """A rectangle x0..x1, z0..z1 in the plane y = 0 (the profile) and the solid it sweeps turning about Z by angle
    (degrees; 360: a closed ring, its seams on the profile)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        face = occ.addRectangle(x0, z0, 0, x1 - x0, z1 - z0)
        occ.rotate([(2, face)], 0, 0, 0, 1, 0, 0, math.pi / 2)  # (x, y, 0) turns to (x, 0, y)
        occ.synchronize()
        gmsh.write(profile_path)
        out = occ.revolve([(2, face)], 0, 0, 0, 0, 0, 1, math.radians(angle))
        occ.remove([(2, face)] + [dt for dt in out if dt[0] == 2], recursive=False)
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_round_ring(path, big, small, angle):
    """The disc of radius small about (big, 0, 0) in the plane y = 0 swept turning about Z by angle (degrees)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        disc = occ.addDisk(big, 0, 0, small, small, zAxis=[0, 1, 0])
        out = occ.revolve([(2, disc)], 0, 0, 0, 0, 0, 1, math.radians(angle))
        occ.remove([(2, disc)] + [dt for dt in out if dt[0] == 2], recursive=False)
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_two_half_rings(path, profile_path, x0, x1, z0, z1, seam):
    """The closed ring of write_revolved_rect made of two half rings fused, from angles 0 and seam (degrees) about Z:
    its corners on two meridians, the profile's (angle 0) and seam."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        face = occ.addRectangle(x0, z0, 0, x1 - x0, z1 - z0)
        occ.rotate([(2, face)], 0, 0, 0, 1, 0, 0, math.pi / 2)  # (x, y, 0) turns to (x, 0, y)
        occ.synchronize()
        gmsh.write(profile_path)
        other = occ.copy([(2, face)])
        occ.rotate(other, 0, 0, 0, 0, 0, 1, math.radians(seam))
        a = [dt for dt in occ.revolve([(2, face)], 0, 0, 0, 0, 0, 1, math.radians(seam)) if dt[0] == 3]
        b = [dt for dt in occ.revolve(other, 0, 0, 0, 0, 0, 1, math.radians(360 - seam)) if dt[0] == 3]
        gmsh.option.setNumber("Geometry.OCCUnionUnify", 0)  # keep the faces split at the seams
        occ.fuse(a, b)
        occ.remove(occ.getEntities(2), recursive=False)
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_torus(path, profile_path, big, small, start=(1, 0, 0)):
    """A torus about Z (gmsh's addTorus) and its profile, the disc in the plane y = 0 whose circle starts in the
    direction start from its centre: by default where the torus's two seam circles meet, (big + small, 0, 0)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        occ.addDisk(big, 0, 0, small, small, zAxis=[0, 1, 0], xAxis=list(start))
        occ.synchronize()
        gmsh.write(profile_path)
        occ.remove(occ.getEntities(2), recursive=True)
        occ.addTorus(0, 0, 0, big, small)
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def swept_turn(profile, angle, name="Ring", path_size=4.0, section_size=2.0, recombine=False, skin=None, section=None):
    """An entry of job["swept"]: one solid turning about Z from its profile by angle (degrees; 360: a closed ring)."""
    piece = {"origin": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "angle": float(angle), "advance": 0.0}
    entry = swept(profile, name=name, path_size=path_size, section_size=section_size, recombine=recombine, skin=skin)
    entry["solids"] = [{"profile": "geometry/" + profile, "closed": angle == 360, "pieces": [piece]}]
    if section:
        entry["solids"][0]["section"] = section
    return entry


def write_helix_pipe(path, profile_path, radius, pitch, turns, section, end_path=None, left=False):
    """A Frenet pipe along a helix about Z from (radius, 0, 0) rising pitch per turn (a spline through 288 points per
    turn: its far end within 1e-5 of the screw's), and the face it is piped from (the profile of a Swept Body).
    section: ("disc", r), or ("rect", w, h) with w toward the axis and h along the binormal. end_path: also a copy of
    the pipe's end face. left: a left-handed helix, turning negatively about Z while it rises."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        c = pitch / (2 * math.pi)
        s = -1 if left else 1
        n = math.ceil(288 * turns)
        a = [2 * math.pi * turns * k / n for k in range(n + 1)]
        spline = occ.addSpline([occ.addPoint(radius * math.cos(t), s * radius * math.sin(t), c * t) for t in a])
        p0 = (radius, 0.0, 0.0)
        tangent = [0.0, s * radius / math.hypot(radius, c), c / math.hypot(radius, c)]
        normal = [-1.0, 0.0, 0.0]
        binormal = [0.0, -tangent[2], tangent[1]]  # tangent x normal
        if section[0] == "disc":
            loop = occ.addCurveLoop([occ.addCircle(*p0, section[1], zAxis=tangent, xAxis=normal)])
        else:
            w, h = section[1] / 2, section[2] / 2
            corners = [
                occ.addPoint(*(p0[i] + u * normal[i] + v * binormal[i] for i in range(3)))
                for u, v in ((-w, -h), (w, -h), (w, h), (-w, h))
            ]
            loop = occ.addCurveLoop([occ.addLine(corners[k], corners[(k + 1) % 4]) for k in range(4)])
        face = occ.addPlaneSurface([loop])
        occ.synchronize()
        gmsh.write(profile_path)
        occ.addPipe([(2, face)], occ.addWire([spline]), "Frenet")
        occ.remove([(2, face), (1, spline)], recursive=True)
        occ.synchronize()
        gmsh.write(path)
        if end_path:
            vol = gmsh.model.getEntities(3)
            ends = [
                abs(f)
                for _, f in gmsh.model.getBoundary(vol, oriented=False)
                if gmsh.model.getType(2, abs(f)) == "Plane"
            ]
            end = max(ends, key=lambda f: math.dist(occ.getCenterOfMass(2, f), p0))
            occ.copy([(2, end)])
            occ.remove(vol, recursive=True)
            occ.synchronize()
            gmsh.write(end_path)
    finally:
        gmsh.finalize()


def write_bent_busbar(path, profile_path, x0, x1, z0, z1, leg):
    """A busbar along +Y from y = -leg to 0, a 90 degree bend about Z, then along -X for leg: the rectangle x0..x1,
    z0..z1 in the plane y = -leg (the profile) extruded, revolved and extruded, fused into one solid (its top and bottom
    faces each one plane across the three pieces)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        face = occ.addRectangle(x0, z0, 0, x1 - x0, z1 - z0)
        occ.rotate([(2, face)], 0, 0, 0, 1, 0, 0, math.pi / 2)  # (x, y, 0) turns to (x, 0, y)
        occ.translate([(2, face)], 0, -leg, 0)
        occ.synchronize()
        gmsh.write(profile_path)
        first = occ.extrude([(2, face)], 0, leg, 0)
        bend = occ.revolve([first[0]], 0, 0, 0, 0, 0, 1, math.pi / 2)
        last = occ.extrude([bend[0]], -leg, 0, 0)
        occ.fuse([first[1]], [bend[1], last[1]])
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def swept_chain(profile, pieces, name="Bend", path_size=4.0, section_size=2.0, skin=None, closed=False, section=None):
    """An entry of job["swept"]: one solid along pieces (closed: back round to its profile)."""
    entry = swept(profile, name=name, path_size=path_size, section_size=section_size, recombine=False, skin=skin)
    entry["solids"] = [{"profile": "geometry/" + profile, "closed": closed, "pieces": pieces}]
    if section:
        entry["solids"][0]["section"] = section
    return entry


def write_racetrack(path, profile_path, leg=30.0, r=10.0):
    """A closed racetrack: the rectangle y -r - 2..-r + 2, z -1..1 in the plane x = 0 (the profile) extruded leg along
    +x, turned half round about the line x = leg, y = 0, extruded leg along -x and turned half round about Z, fused
    into one solid (the joints' edges stay)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        corners = [occ.addPoint(0, -r + y, z) for y, z in ((-2, -1), (2, -1), (2, 1), (-2, 1))]
        loop = occ.addCurveLoop([occ.addLine(corners[k], corners[(k + 1) % 4]) for k in range(4)])
        face = occ.addPlaneSurface([loop])
        occ.synchronize()
        gmsh.write(profile_path)
        first = occ.extrude([(2, face)], leg, 0, 0)
        bend = occ.revolve([first[0]], leg, 0, 0, 0, 0, 1, math.pi)
        back = occ.extrude([bend[0]], -leg, 0, 0)
        turn = occ.revolve([back[0]], 0, 0, 0, 0, 0, 1, math.pi)
        occ.fuse([first[1]], [bend[1], back[1], turn[1]])
        occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def turn_z(deg):
    """The rotation about Z by deg degrees, a 4 x 4 row-major transform."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [c, -s, 0, 0, s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


def mirror_z_line(deg):
    """The mirror in the plane through Z at angle deg, a 4 x 4 row-major transform."""
    c, s = math.cos(math.radians(2 * deg)), math.sin(math.radians(2 * deg))
    return [c, s, 0, 0, s, -c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


def compose_z(a, b):
    """The transform b, then a (4 x 4 row-major)."""
    return [sum(a[4 * i + k] * b[4 * k + j] for k in range(4)) for i in range(4) for j in range(4)]


def face_centre(path):
    """The centre of mass of the one face in path."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        ((_, face),) = gmsh.model.occ.importShapes(path)
        gmsh.model.occ.synchronize()
        return gmsh.model.occ.getCenterOfMass(2, face)
    finally:
        gmsh.finalize()


def write_faces(path, folder, prefix, keep=lambda centre: True):
    """Each face of the solid in path whose centre of mass keep accepts, alone in folder/<prefix>_<n>.brep (n from 1).
    Returns the file names."""
    names = []
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        occ.importShapes(path)
        occ.synchronize()
        faces = [t for _, t in gmsh.model.getEntities(2) if keep(occ.getCenterOfMass(2, t))]
        for f in faces:
            gmsh.clear()
            occ.importShapes(path)
            occ.synchronize()
            copy = occ.copy([(2, f)])
            occ.remove(occ.getEntities(3), recursive=True)
            occ.remove([dt for dt in occ.getEntities(2) if dt not in copy], recursive=True)
            occ.synchronize()
            names.append(f"{prefix}_{len(names) + 1}.brep")
            gmsh.write(os.path.join(folder, names[-1]))
    finally:
        gmsh.finalize()
    return names


def write_turned(path, target, deg):
    """The shapes of path turned about Z by deg degrees, written to target."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        occ.rotate(occ.importShapes(path), 0, 0, 0, 0, 0, 1, math.radians(deg))
        occ.synchronize()
        gmsh.write(target)
    finally:
        gmsh.finalize()


FACES_3D = {  # gmsh element type: (nodes, its faces)
    4: (4, ((0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3))),
    5: (8, ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))),
    6: (6, ((0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5))),
    7: (5, ((0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4))),
}


def inner_free_faces(box):
    """The faces of the open model's 3D elements used once that do not lie on a face of box (x, y, z, dx, dy, dz):
    none in a conformal mesh."""
    tags, coords = gmsh.model.mesh.getNodes()[:2]
    at = {int(t): coords[3 * k : 3 * k + 3] for k, t in enumerate(tags)}
    count = {}
    for _, e in gmsh.model.getEntities(3):
        for typ, nodes in zip(*gmsh.model.mesh.getElements(3, e)[::2]):
            n, faces = FACES_3D[int(typ)]
            for k in range(0, len(nodes), n):
                cell = nodes[k : k + n]
                for f in faces:
                    key = tuple(sorted(int(cell[i]) for i in f))
                    count[key] = count.get(key, 0) + 1
    lo, hi = box[:3], [box[i] + box[i + 3] for i in range(3)]

    def on_box(f):
        return any(all(abs(at[n][i] - b[i]) < 1e-9 for n in f) for i in range(3) for b in (lo, hi))

    return [f for f, c in count.items() if c == 1 and not on_box(f)]


def unused_nodes():
    """The tags of the open model's nodes that no element uses: none in a clean mesh."""
    used = {int(t) for nodes in gmsh.model.mesh.getElements()[2] for t in nodes}
    return sorted({int(t) for t in gmsh.model.mesh.getNodes()[0]} - used)


def group_cells(path, group):
    """The 3D elements of a physical group of a mesh file as sorted tuples of their node coordinates."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        tags, coords = gmsh.model.mesh.getNodes()[:2]
        at = {int(t): tuple(round(float(x), 6) + 0.0 for x in coords[3 * k : 3 * k + 3]) for k, t in enumerate(tags)}
        out = []
        for e in gmsh.model.getEntitiesForPhysicalGroup(3, group):
            for typ, nodes in zip(*gmsh.model.mesh.getElements(3, e)[::2]):
                n = gmsh.model.mesh.getElementProperties(typ)[3]
                out += [tuple(sorted(at[int(t)] for t in nodes[k : k + n])) for k in range(0, len(nodes), n)]
    finally:
        gmsh.finalize()
    return sorted(out)


class MesherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.mkdir(os.path.join(self.dir, "geometry"))

    def tearDown(self):
        self.tmp.cleanup()

    def geo(self, name):
        return os.path.join(self.dir, "geometry", name)

    def run_job(
        self,
        volumes,
        surfaces=(),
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
            "model_name": "Model",
            "mesh_file": mesh_file or os.path.join(self.dir, "pre_geom.msh"),
            "volumes": list(volumes),
            "surfaces": list(surfaces),
            "sizes": list(sizes),
        }
        if options is not None:
            job["options"] = options
        if transfinite is not None:
            job["transfinite"] = transfinite
        if recombine is not None:
            job["recombine"] = recombine
        if air is not None:
            job["air"] = air
        job.update(extra or {})  # e.g. the slide keys
        path = os.path.join(self.dir, "job.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(job, fh)
        cmd = [sys.executable, MESHER, path]
        if patch:  # code run in the mesher process before it meshes, e.g. to replace a check
            folder = os.path.dirname(os.path.abspath(MESHER))
            code = (
                f"import runpy, sys; sys.path.insert(0, {folder!r}); import meshcommon; {patch}; "
                f"sys.argv = {cmd[1:]!r}; runpy.run_path({MESHER!r}, run_name='__main__')"
            )
            cmd = [sys.executable, "-c", code]
        return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")

    def edge_item(self, name, lines, n):
        files = []
        for k, (p, q) in enumerate(lines, 1):
            write_line(self.geo(f"{name}_{k}.brep"), p, q)
            files.append(f"geometry/{name}_{k}.brep")
        return {"name": name, "nodes": n + 1, "distribution": "Uniform", "coef": 1.0, "files": files}

    def element_counts(self, group, dim=3):
        out = {}
        for e in gmsh.model.getEntitiesForPhysicalGroup(dim, group):
            types, tags = gmsh.model.mesh.getElements(dim, e)[:2]
            for t, ts in zip(types, tags):
                name = gmsh.model.mesh.getElementProperties(t)[0]
                out[name] = out.get(name, 0) + len(ts)
        return out

    def structured_box(self, n=3):
        return {
            "bodies": [{"name": "Core", "mat_id": 1, "corner_files": []}],
            "edges": [self.edge_item("tedge_1", box_lines(), n)],
        }

    def structured_boxes(self, *names_ids_x):
        return {
            "bodies": [{"name": n, "mat_id": m, "corner_files": []} for n, m, _ in names_ids_x],
            "edges": [self.edge_item(f"tedge_{i}", box_lines(x), 3) for i, (_, _, x) in enumerate(names_ids_x, 1)],
        }

    def open_msh(self):
        gmsh.initialize()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(os.path.join(self.dir, "pre_geom.msh"))
        self.addCleanup(gmsh.finalize)

    def vol(self, id_, name, file, size=0.5):
        return {"mat_id": id_, "name": name, "file": "geometry/" + file, "size": size}

    def test_two_touching_boxes_get_ids_names_and_shared_nodes(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep"), self.vol(2, "Air_Box001", "vol_2.brep")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "mesh.vtk")))
        self.open_msh()
        groups = {t: gmsh.model.getPhysicalName(3, t) for _, t in gmsh.model.getPhysicalGroups(3)}
        self.assertEqual(groups, {1: "Copper_Box", 2: "Air_Box001"})
        nodes1 = set(gmsh.model.mesh.getNodesForPhysicalGroup(3, 1)[0])
        nodes2 = set(gmsh.model.mesh.getNodesForPhysicalGroup(3, 2)[0])
        self.assertTrue(nodes1 & nodes2, "no shared nodes on the common face")

    def test_excitation_face_becomes_surface_group(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_rect(self.geo("surf_1001_1.brep"), 0, 0, 1, 1, 1)  # top face
        r = self.run_job(
            [self.vol(1, "Copper_Box", "vol_1.brep")],
            [{"smat_id": 1001, "name": "Terminal_In_Box", "mat_id": 1, "files": ["geometry/surf_1001_1.brep"]}],
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(gmsh.model.getPhysicalName(2, 1001), "Terminal_In_Box")
        _, coords = gmsh.model.mesh.getNodesForPhysicalGroup(2, 1001)
        self.assertTrue(len(coords) > 0)
        for z in coords[2::3]:
            self.assertAlmostEqual(z, 1.0, places=6)

    def test_smaller_size_gives_denser_mesh(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0, 0, 1, 1, 1)
        r = self.run_job(
            [self.vol(1, "Fine_Box", "vol_1.brep", size=0.1), self.vol(2, "Coarse_Box", "vol_2.brep", size=0.5)]
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()

        def tets(group):
            ents = gmsh.model.getEntitiesForPhysicalGroup(3, group)
            return sum(len(gmsh.model.mesh.getElements(3, e)[1][0]) for e in ents)

        self.assertGreater(tets(1), 5 * tets(2))

    def mesh_box_with_size(self, file=None, size=0.05):
        """Mesh a unit box at size 0.5, plus one size item from geometry/<file> if given.
        Returns the node coordinates as (x, y, z) tuples."""
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        sizes = [{"name": "Fine", "size": size, "files": ["geometry/" + file]}] if file else []
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")], sizes=sizes)
        self.assertEqual(r.returncode, 0, r.stderr)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.dir, "pre_geom.msh"))
            c = gmsh.model.mesh.getNodes()[1]
        finally:
            gmsh.finalize()
        return [tuple(c[i : i + 3]) for i in range(0, len(c), 3)]

    def test_face_size_refines_only_that_face(self):
        write_rect(self.geo("size_1_1.brep"), 0, 0, 1, 1, 1)  # top face
        nodes = self.mesh_box_with_size("size_1_1.brep")
        top = sum(abs(z - 1) < 1e-9 for x, y, z in nodes)
        bottom = sum(abs(z) < 1e-9 for x, y, z in nodes)
        self.assertGreater(top, 20 * bottom)

    def test_edge_size_refines_that_edge(self):
        write_line(self.geo("size_1_1.brep"), (0, 0, 0), (1, 0, 0))  # box edge along x
        nodes = self.mesh_box_with_size("size_1_1.brep")
        on_edge = sum(abs(y) < 1e-9 and abs(z) < 1e-9 for x, y, z in nodes)
        opposite = sum(abs(y - 1) < 1e-9 and abs(z - 1) < 1e-9 for x, y, z in nodes)
        self.assertGreaterEqual(on_edge, 20)
        self.assertLess(opposite, 5)

    def test_vertex_size_refines_around_that_corner(self):
        def near_corner(nodes):
            return sum(0 < x * x + y * y + z * z < 0.3**2 for x, y, z in nodes)

        before = near_corner(self.mesh_box_with_size())
        write_point(self.geo("size_1_1.brep"), (0, 0, 0))
        self.assertGreater(near_corner(self.mesh_box_with_size("size_1_1.brep")), before)

    def test_size_face_off_the_bodies_fails(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_rect(self.geo("size_1_1.brep"), 0, 0, 1.5, 1, 1)  # floats above the box
        r = self.run_job(
            [self.vol(1, "Copper_Box", "vol_1.brep")],
            sizes=[{"name": "Fine", "size": 0.1, "files": ["geometry/size_1_1.brep"]}],
        )
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertIn("ERROR:", last)
        self.assertIn("Fine", last)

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

    def two_boxes_refined(self, entry, face=False):
        """Boxes 1 (x 0..1) and 2 (x 1..2) meshed at size 0.5 with one refine entry (face: the shared face x = 1 is
        its refine_1_1_1.brep). Returns the node coordinates."""
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0, 0, 1, 1, 1)
        if face:
            write_rect_x(self.geo("refine_1_1_1.brep"), 1, 0, 0, 1, 1)
        vols = [self.vol(1, "Box1", "vol_1.brep"), self.vol(2, "Box2", "vol_2.brep")]
        r = self.run_job(vols, extra={"refine": [entry]})
        self.assertEqual(r.returncode, 0, r.stderr)
        return read_nodes(os.path.join(self.dir, "pre_geom.msh"))

    def test_refine_near_an_edge_grades_away_from_it(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_line(self.geo("refine_1_1_1.brep"), (0, 0, 0), (1, 0, 0))
        r = self.run_job([self.vol(1, "Box", "vol_1.brep")], extra={"refine": [self.refine(["refine_1_1_1.brep"])]})
        self.assertEqual(r.returncode, 0, r.stderr)
        nodes = read_nodes(os.path.join(self.dir, "pre_geom.msh"))
        near = sum(math.hypot(y, z) < 0.1 for x, y, z in nodes)
        far = sum(math.hypot(y - 1, z - 1) < 0.1 for x, y, z in nodes)
        self.assertGreater(near, 10 * max(far, 1))

    def test_refine_near_does_not_cap_sizes_beyond_its_reach(self):
        def near_far_face(extra):  # size 0.2: at 0.5 only about 12 nodes are there, too few to compare
            r = self.run_job([self.vol(1, "Box", "vol_1.brep", size=0.2)], extra=extra)
            self.assertEqual(r.returncode, 0, r.stderr)
            return sum(x > 0.75 for x, y, z in read_nodes(os.path.join(self.dir, "pre_geom.msh")))

        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_line(self.geo("refine_1_1_1.brep"), (0, 0, 0), (0, 1, 0))  # on x = 0, reach 0.3
        plain = near_far_face(None)
        refined = near_far_face({"refine": [self.refine(["refine_1_1_1.brep"], coarse=0.1)]})
        self.assertLess(abs(refined - plain), 0.2 * plain, (plain, refined))

    def limited_to_box_1(self):
        # a fine layer of 0.1: with none, box 1 has only about 67 nodes in 0.9 < x < 1 against 15 (box 2's side faces
        # by the fine edges), the size grows that fast
        return self.refine(["refine_1_1_1.brep"], fine_distance=0.1, limit_to=[1])

    def test_limit_to_keeps_the_refinement_in_that_body(self):
        nodes = self.two_boxes_refined(self.limited_to_box_1(), face=True)
        inside = sum(0.9 < x < 1 for x, y, z in nodes)
        outside = sum(1 < x < 1.1 for x, y, z in nodes)
        self.assertGreater(inside, 5 * outside, (inside, outside))

    def test_limit_to_keeps_the_body_boundary_sized(self):
        nodes = self.two_boxes_refined(self.limited_to_box_1(), face=True)
        on_edge = sum(x == 0 and z == 0 for x, y, z in nodes)  # the edge (0,0,0)-(0,1,0) of box 1
        self.assertGreaterEqual(on_edge, 1 / 0.5 + 1)

    def test_limit_to_a_body_not_in_the_mesh_notes_and_refines_nothing(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_line(self.geo("refine_1_1_1.brep"), (0, 0, 0), (1, 0, 0))
        entry = self.refine(["refine_1_1_1.brep"], limit_to=[7])  # MAT_ID 7 has no volumes
        r = self.run_job([self.vol(1, "Box", "vol_1.brep")], extra={"refine": [entry]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Refine Near Near: its Limit to bodies are not in this mesh; it refines nothing", r.stderr)
        nodes = read_nodes(os.path.join(self.dir, "pre_geom.msh"))
        self.assertLess(sum(math.hypot(y, z) < 0.1 for x, y, z in nodes), 10, "no refinement anywhere")

    @staticmethod
    def mid_face(nodes, x):
        """The nodes in the middle of the face at x of a box 0..1: 0.5 from its edges, beyond the reach of the others."""
        return sum(abs(a - x) < 1e-6 and 0.3 < y < 0.7 and 0.3 < z < 0.7 for a, y, z in nodes)

    def test_whole_body_pick_without_air_refines_the_whole_surface(self):
        # no Air Region: the faces on the edge of the model are the body's surface, as the face shared with box 2 is
        nodes = self.two_boxes_refined(self.refine(whole=[1]))
        shared, outer = self.mid_face(nodes, 1), self.mid_face(nodes, 0)
        self.assertGreater(shared, 20)
        self.assertGreater(outer, 0.5 * shared, (shared, outer))

    def test_whole_body_pick_leaves_out_a_cut_of_the_air(self):
        # the air ends at x = 0, flush with box 1: that face is a cut of the domain (a symmetry plane), not surface
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("air.brep"), 0, -1, -1, 3, 3, 3)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.5}
        r = self.run_job([self.vol(1, "Box", "vol_1.brep")], air=air, extra={"refine": [self.refine(whole=[1])]})
        self.assertEqual(r.returncode, 0, r.stderr)
        nodes = read_nodes(os.path.join(self.dir, "pre_geom.msh"))
        shared, cut = self.mid_face(nodes, 1), self.mid_face(nodes, 0)
        self.assertGreater(shared, 5 * max(cut, 1), (shared, cut))

    def test_whole_body_pick_of_a_body_alone_refines_its_surface(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Box", "vol_1.brep")], extra={"refine": [self.refine(whole=[1])]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("has no face shared", r.stderr)
        nodes = read_nodes(os.path.join(self.dir, "pre_geom.msh"))
        self.assertGreater(self.mid_face(nodes, 0), 20)

    def test_refine_file_off_the_bodies_fails(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_line(self.geo("refine_1_1_1.brep"), (0, 0, 1.5), (1, 0, 1.5))  # floats above the box
        r = self.run_job([self.vol(1, "Box", "vol_1.brep")], extra={"refine": [self.refine(["refine_1_1_1.brep"])]})
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertIn("ERROR:", last)
        self.assertIn("refine near Near", last)

    def box_tets(self, options=None):
        """Mesh a unit box at size 0.5. Returns {element type: count} of the 3D elements."""
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")], options=options)
        self.assertEqual(r.returncode, 0, r.stderr)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.dir, "pre_geom.msh"))
            types, tags, _ = gmsh.model.mesh.getElements(3)
        finally:
            gmsh.finalize()
        return {int(t): len(x) for t, x in zip(types, tags)}

    def test_options_are_applied(self):
        plain = self.box_tets()
        finer = self.box_tets({"Mesh.Algorithm3D": 10, "Mesh.MeshSizeFactor": 0.5, "Mesh.OptimizeNetgen": 1})
        self.assertEqual(list(finer), [4], "only first-order tetrahedra")
        self.assertGreater(finer[4], 3 * plain[4])  # 100 -> about 400 tetrahedra

    def test_max_size_option_caps_the_body_size(self):
        plain = self.box_tets()
        capped = self.box_tets({"Mesh.MeshSizeMax": 0.2})
        self.assertGreater(capped[4], 4 * plain[4])

    def test_unknown_option_fails_cleanly(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")], options={"Mesh.NoSuchOption": 1})
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertIn("ERROR:", last)
        self.assertIn("NoSuchOption", last)

    def test_mesh_goes_to_mesh_file_and_vtk_beside_the_job(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        target = os.path.join(self.dir, "run dir", "pre_geom.msh")
        os.mkdir(os.path.dirname(target))
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")], mesh_file=target)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(target))
        self.assertTrue(os.path.isfile(os.path.join(self.dir, "mesh.vtk")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "pre_geom.msh")))
        self.assertIn(f"Wrote {target}", r.stdout)

    def write_old_mesh(self):
        path = os.path.join(self.dir, "pre_geom.msh")
        with open(path, "w", encoding="ascii") as fh:
            fh.write("old")
        return path

    def read_text(self, path):
        with open(path, encoding="ascii") as fh:
            return fh.read()

    def test_existing_mesh_is_replaced(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        target = self.write_old_mesh()
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.read_text(target).startswith("$MeshFormat"))

    def test_failed_run_keeps_the_existing_mesh(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 0.5, 0, 0, 1, 1, 1)  # overlaps vol_1
        target = self.write_old_mesh()
        r = self.run_job([self.vol(1, "A_Box", "vol_1.brep"), self.vol(2, "B_Box001", "vol_2.brep")])
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.read_text(target), "old")

    def test_read_only_mesh_fails_cleanly_and_stays(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        target = self.write_old_mesh()
        os.chmod(target, stat.S_IREAD)
        try:
            r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")])
        finally:
            os.chmod(target, stat.S_IREAD | stat.S_IWRITE)  # let the temporary folder be deleted
        self.assertCannotReplace(r, target)

    def test_mesh_open_in_another_program_fails_cleanly_and_stays(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        target = self.write_old_mesh()
        with open(target, encoding="ascii"):  # a viewer holding pre_geom.msh open
            r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")])
        self.assertCannotReplace(r, target)

    def assertCannotReplace(self, r, target):
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertEqual(last, f"ERROR: Could not replace {target}: it is read-only or open in another program.")
        self.assertEqual(self.read_text(target), "old")

    def test_overlapping_boxes_fail(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 0.5, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "A_Box", "vol_1.brep"), self.vol(2, "B_Box001", "vol_2.brep")])
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertIn("ERROR:", last)
        self.assertIn("overlap", last)

    def test_offset_face_fails_merge_check(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_rect(self.geo("surf_1001_1.brep"), 0, 0, 1.5, 1, 1)  # floats above the box
        r = self.run_job(
            [self.vol(1, "Copper_Box", "vol_1.brep")],
            [{"smat_id": 1001, "name": "Terminal_In_Box", "mat_id": 1, "files": ["geometry/surf_1001_1.brep"]}],
        )
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertIn("ERROR:", last)
        self.assertIn("Terminal_In_Box", last)

    def test_missing_geometry_file_fails_cleanly(self):
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")])
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr.strip().splitlines()[-1].startswith("ERROR:"))

    def test_single_box_without_faces(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(gmsh.model.getPhysicalName(3, 1), "Copper_Box")

    def test_excitation_on_face_shared_by_two_bodies(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0, 0, 1, 1, 1)
        gmsh.initialize()  # the x = 1 interface, as a face of box 1
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
            gmsh.model.occ.synchronize()
            face = next(
                t
                for _, t in gmsh.model.getBoundary([(3, 1)], oriented=False)
                if abs(gmsh.model.occ.getCenterOfMass(2, t)[0] - 1) < 1e-9
            )
            gmsh.model.occ.remove([(3, 1)])
            gmsh.model.occ.synchronize()
            gmsh.model.occ.remove([(2, t) for _, t in gmsh.model.getEntities(2) if t != face], recursive=True)
            gmsh.model.occ.synchronize()
            gmsh.write(self.geo("surf_1001_1.brep"))
        finally:
            gmsh.finalize()
        r = self.run_job(
            [self.vol(1, "Coil_A", "vol_1.brep"), self.vol(2, "Lead_B", "vol_2.brep")],
            [{"smat_id": 1001, "name": "Terminal_A", "mat_id": 1, "files": ["geometry/surf_1001_1.brep"]}],
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        _, coords = gmsh.model.mesh.getNodesForPhysicalGroup(2, 1001)
        self.assertTrue(len(coords) > 0)
        for x in coords[0::3]:
            self.assertAlmostEqual(x, 1.0, places=6)

    def test_structured_box_with_recombine_has_only_hexahedra(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Core", "vol_1.brep")], transfinite=self.structured_box(), recombine=[1])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Hexahedron 8": 27})

    def test_structured_box_without_recombine_has_six_tetrahedra_per_cell(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Core", "vol_1.brep")], transfinite=self.structured_box())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Tetrahedron 4": 162})

    def test_structured_box_next_to_unstructured_box_gets_pyramids(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0, 0, 1, 1, 1)
        r = self.run_job(
            [self.vol(1, "Core", "vol_1.brep"), self.vol(2, "Air", "vol_2.brep", size=0.3)],
            options={"Mesh.Algorithm3D": 1},
            transfinite=self.structured_box(),
            recombine=[1],
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Hexahedron 8": 27})
        self.assertIn("Pyramid 5", self.element_counts(2))

    def three_boxes(self):
        for i, x in enumerate((0, 1, 2), 1):
            write_box(self.geo(f"vol_{i}.brep"), x, 0, 0, 1, 1, 1)
        return [self.vol(1, "Core", "vol_1.brep"), self.vol(2, "Air", "vol_2.brep"), self.vol(3, "Coil", "vol_3.brep")]

    def test_faces_between_two_tet_bodies_stay_triangles_with_a_note(self):
        r = self.run_job(
            self.three_boxes(),
            options={"Mesh.Algorithm3D": 1},
            transfinite=self.structured_box(),
            recombine=[1, 2, 3],
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: recombine: faces between Air and Coil stay triangles", r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Hexahedron 8": 27})
        self.assertIn("Pyramid 5", self.element_counts(2))
        self.assertIn("Pyramid 5", self.element_counts(3))  # Coil's outside faces are quads

    def test_only_the_structured_body_chosen_next_to_two_tet_bodies(self):
        r = self.run_job(self.three_boxes(), transfinite=self.structured_box(), recombine=[1])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("NOTE: recombine", r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Hexahedron 8": 27})
        self.assertEqual(set(self.element_counts(3)), {"Tetrahedron 4"})

    def test_unstructured_box_alone_gets_pyramids(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Air", "vol_1.brep", 0.3)], recombine=[1])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertIn("Pyramid 5", self.element_counts(1))

    def test_body_inside_a_tet_body_stays_tetrahedra_with_a_note(self):
        # Coil is the middle cube of a 3x3x3 block; six Air slabs touch each of its faces (bodies cannot overlap)
        slabs = [(0, 0, 0, 3, 3, 1), (0, 0, 2, 3, 3, 1), (0, 0, 1, 1, 3, 1), (2, 0, 1, 1, 3, 1)]
        slabs += [(1, 0, 1, 1, 1, 1), (1, 2, 1, 1, 1, 1)]
        vols = []
        for i, box in enumerate(slabs, 1):
            write_box(self.geo(f"vol_{i}.brep"), *box)
            vols.append(self.vol(i, f"Air{i}", f"vol_{i}.brep"))
        write_box(self.geo("vol_7.brep"), 1, 1, 1, 1, 1, 1)
        vols.append(self.vol(7, "Coil", "vol_7.brep", 0.3))
        r = self.run_job(vols, recombine=[7])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: recombine: Coil has no face that can be recombined", r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(7)), {"Tetrahedron 4"})

    def test_structured_body_not_chosen_next_to_a_chosen_structured_body_is_an_error(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0, 0, 1, 1, 1)
        tf = self.structured_boxes(("Core", 1, 0), ("Yoke", 2, 1))
        vols = [self.vol(1, "Core", "vol_1.brep"), self.vol(2, "Yoke", "vol_2.brep")]
        r = self.run_job(vols, transfinite=tf, recombine=[1])
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertTrue(last.startswith("ERROR: recombine: Yoke is structured"), last)
        self.assertIn("Core", last)

    def test_quads_next_to_tets_need_delaunay(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0, 0, 1, 1, 1)
        r = self.run_job(
            [self.vol(1, "Core", "vol_1.brep"), self.vol(2, "Air", "vol_2.brep")],
            options={"Mesh.Algorithm3D": 10},
            transfinite=self.structured_box(),
            recombine=[1],
        )
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertIn("Delaunay", last)
        self.assertIn("Core", last)
        self.assertIn("Air", last)

    def full_quad_core_and_air(self, n):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0, 0, 1, 1, 1)
        return self.run_job(
            [self.vol(1, "Core", "vol_1.brep"), self.vol(2, "Air", "vol_2.brep", size=0.3)],
            options={"Mesh.RecombinationAlgorithm": 3},
            transfinite=self.structured_box(n),
            recombine=[1, 2],
        )

    def test_full_quad_with_an_odd_transfinite_count_next_to_a_recombined_body_is_an_error(self):
        r = self.full_quad_core_and_air(3)
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertTrue(last.startswith("ERROR: recombine: full-quad"), last)
        self.assertIn("Air", last)
        self.assertIn("tedge_1", last)

    def test_full_quad_with_an_even_transfinite_count_meshes(self):
        r = self.full_quad_core_and_air(4)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Hexahedron 8": 64})

    def test_structured_and_two_unstructured_bodies_all_chosen(self):
        r = self.run_job(
            self.three_boxes(),
            options={"Mesh.Algorithm3D": 1},
            transfinite=self.structured_box(),
            recombine=[1, 2],
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE: recombine: faces between Air and Coil stay triangles", r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Hexahedron 8": 27})
        self.assertEqual(set(self.element_counts(3)), {"Tetrahedron 4"})

    def test_structured_box_alone_meshes_with_hxt(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job(
            [self.vol(1, "Core", "vol_1.brep")],
            options={"Mesh.Algorithm3D": 10},
            transfinite=self.structured_box(),
            recombine=[1],
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.element_counts(1), {"Hexahedron 8": 27})

    def test_structured_box_edge_without_item_is_an_error(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        tf = self.structured_box()
        tf["edges"] = [self.edge_item("tedge_1", box_lines()[:11], 3)]
        r = self.run_job([self.vol(1, "Core", "vol_1.brep")], transfinite=tf)
        self.assertEqual(r.returncode, 1)
        self.assertIn("without Transfinite Edges", r.stderr.strip().splitlines()[-1])

    def test_structured_volume_with_seven_faces_is_an_error(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("vol_2.brep"), 1, 0.25, 0.25, 1, 0.5, 0.5)  # touches the middle of Core's x = 1 face
        r = self.run_job(
            [self.vol(1, "Core", "vol_1.brep"), self.vol(2, "Air", "vol_2.brep")], transfinite=self.structured_box()
        )
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertTrue(last.startswith("ERROR:"), last)
        self.assertIn("7 faces, needs 5 or 6", last)

    def test_structured_sphere_pole_needs_no_transfinite_edge(self):
        outer, inner = 1.5, 0.75  # a spherical face has its pole on a corner: a zero-length edge Gmsh does not need
        write_sphere_shell(self.geo("vol_1.brep"), outer, inner)
        axes = [(1, 0, 0), (0, 1, 0), (0, 0, 1)]
        rays = [(tuple(inner * c for c in d), tuple(outer * c for c in d)) for d in axes]
        n = 0
        for radius in (inner, outer):
            for k in range(3):
                n += 1
                p, q = (tuple(radius * c for c in axes[(k + i) % 3]) for i in range(2))
                write_arc(self.geo(f"tedge_2_{n}.brep"), p, q, (0, 0, 0))
        tf = {
            "bodies": [{"name": "Core", "mat_id": 1, "corner_files": []}],
            "edges": [
                self.edge_item("tedge_1", rays, 3),
                {
                    "name": "tedge_2",
                    "nodes": 4,
                    "distribution": "Uniform",
                    "coef": 1.0,
                    "files": [f"geometry/tedge_2_{k}.brep" for k in range(1, n + 1)],
                },
            ],
        }
        r = self.run_job([self.vol(1, "Core", "vol_1.brep")], transfinite=tf, recombine=[1])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_folder_with_spaces_and_persian_letters(self):
        self.dir = os.path.join(self.tmp.name, "my model \u0645\u062f\u0644")
        os.makedirs(os.path.join(self.dir, "geometry"))
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        r = self.run_job([self.vol(1, "Copper_Box", "vol_1.brep")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "pre_geom.msh")))

    def test_air_fills_around_box(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("air.brep"), -1, -1, -1, 3, 3, 3)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.8}
        r = self.run_job([self.vol(1, "Body", "vol_1.brep", size=0.8)], air=air)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MAT_ID       2  Air", r.stdout)
        self.open_msh()
        groups = {t: gmsh.model.getPhysicalName(3, t) for _, t in gmsh.model.getPhysicalGroups(3)}
        self.assertEqual(groups, {1: "Body", 2: "Air"})
        volume = 0.0
        for e in gmsh.model.getEntitiesForPhysicalGroup(3, 2):
            volume += sum(gmsh.model.mesh.getElementQualities(gmsh.model.mesh.getElements(3, e)[1][0], "volume"))
        self.assertAlmostEqual(volume, 27 - 1, delta=1e-6)

    def test_air_covered_by_bodies_fails_cleanly(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("air.brep"), 0, 0, 0, 1, 1, 1)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.8}
        r = self.run_job([self.vol(1, "Body", "vol_1.brep")], air=air)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.strip().splitlines()[-1], "ERROR: the air region is fully covered by bodies")

    def test_recombined_body_inside_air_meshes(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("air.brep"), -1, -1, -1, 3, 3, 3)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.8}
        r = self.run_job([self.vol(1, "Body", "vol_1.brep", size=0.8)], recombine=[1], air=air)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("faces between Air and Body stay triangles", r.stderr)

    def test_face_size_on_the_air_merges(self):
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 1, 1, 1)
        write_box(self.geo("air.brep"), -1, -1, -1, 3, 3, 3)
        write_rect(self.geo("size_1.brep"), -1, -1, -1, 3, 3)  # the air's bottom face
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.8}
        sizes = [{"name": "Fine", "size": 0.4, "files": ["geometry/size_1.brep"]}]
        r = self.run_job([self.vol(1, "Body", "vol_1.brep", size=0.8)], sizes=sizes, air=air)
        self.assertEqual(r.returncode, 0, r.stderr)

    # ---- Air Grading. The numbers are the spike's (mean edge in bands 0-3 / 3-10 / 10-25 / 25-50 / 50-80 mm from the
    # block), block size 2, air size 20, growth 60

    def graded_block(
        self, grading=None, size=2.0, block=(-10, -10, -5, 20, 20, 10), box=(-100, -100, -100, 200, 200, 200)
    ):
        """The block (MAT_ID 1, mesh size `size`) in an air box (MAT_ID 2, size 20), with one Air Grading entry if
        given. Returns the tetrahedra."""
        write_box(self.geo("vol_1.brep"), *block)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 20.0}
        extra = {"air_grading": [grading]} if grading else None
        r = self.run_job([self.vol(1, "Block", "vol_1.brep", size=size)], air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return simplices(os.path.join(self.dir, "pre_geom.msh"), 3)

    def test_air_grading_grows_from_the_block(self):
        # today 2.48 / 9.20 / 18.6 / 27.4 / 28.2, graded 2.61 / 4.86 / 8.95 / 16.7 / 25.8
        half = (10, 10, 5)
        today = band_edge(self.graded_block(), half, 3, 10)
        graded = self.graded_block(air_grading())
        self.assertLess(band_edge(graded, half, 3, 10), 0.7 * today, today)
        self.assertGreater(band_edge(graded, half, 50, 80), 0.6 * 20)

    def test_far_size_larger_than_the_air_size(self):
        # far 40: 2.69 / 6.24 / 14.6 / 30.1 / 48.8, 7.8k elements against today's 9.2k
        today = len(self.graded_block())
        graded = self.graded_block(air_grading(far=40.0))
        self.assertLess(len(graded), today)
        self.assertGreater(band_edge(graded, (10, 10, 5), 50, 80), 30)

    def test_far_size_does_not_coarsen_the_body_surface(self):
        # block size 30 in air size 20: the block's faces keep the smaller size, 20, as today; far 40 must not make
        # them 30. An 80 mm block: on the spike's 20 mm one an edge cannot get much longer than 20 either way. Mean
        # edge of its faces 18.65 today and graded, 24.2 when its faces lose the air's size
        self.graded_block(
            air_grading(far=40.0), size=30.0, block=(-40, -40, -40, 80, 80, 80), box=(-150,) * 3 + (300,) * 3
        )
        block = simplices(os.path.join(self.dir, "pre_geom.msh"), 3, group=1)
        edges = [math.dist(f[a], f[b]) for f in facets(block, lambda p: True) for a, b in ((0, 1), (1, 2), (0, 2))]
        self.assertLessEqual(sum(edges) / len(edges), 22)

    def test_air_face_on_the_domain_boundary_grades_3d(self):
        # a half model, the block on the plane z = 0; the air's triangles on that plane: today 2.30 / 6.17 / 18.0 /
        # 19.7, graded 2.19 / 3.54 / 6.73 / 12.2 / 19.0 (without the outer faces in the Restrict and the inner faces'
        # curves in the Extend the plane's mesh jumps to the far size). Taken here from the tetrahedra's faces (the
        # first edge of each differs): band 3-10 today 9.04, graded 3.41
        def plane(grading):
            tets = self.graded_block(grading, block=(-10, -10, 0, 20, 20, 5), box=(-100, -100, 0, 200, 200, 100))
            return facets(tets, lambda p: abs(p[2]) < 1e-9)

        half = (10, 10, 0)
        today = band_edge(plane(None), half, 3, 10)
        self.assertLess(band_edge(plane(air_grading()), half, 3, 10), 0.7 * today, today)

    # ---- Skin Layer: an aluminium block 40 x 40 x 20 (MAT_ID 1), skin depth 2.69, in an air box of 200 at size 20

    def skin_block(self, entry=None, size=8.0):
        """The block at mesh size `size` in the air box, with one Skin Layer entry if given. Returns its tetrahedra."""
        write_box(self.geo("vol_1.brep"), -20, -20, -10, 40, 40, 20)
        write_box(self.geo("air.brep"), -100, -100, -100, 200, 200, 200)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 20.0}
        extra = {"skin": [entry]} if entry else None
        r = self.run_job([self.vol(1, "Block", "vol_1.brep", size=size)], air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return simplices(os.path.join(self.dir, "pre_geom.msh"), 3, group=1)

    def test_skin_grades_the_block_3d(self):
        # mean edge 0-δ / δ-2δ / 2δ-3δ / beyond: 1.72 / 2.56 / 4.97 / 6.58, 35.9k tetrahedra; a uniform 1.35 block 1.71 to
        # 1.87 and 60.9k (the first edge of a tetrahedron is longer than its size)
        d = 2.69
        block = self.skin_block(skin(depth=d))

        def depth(c):
            return min(20 - abs(c[0]), 20 - abs(c[1]), 10 - abs(c[2]))

        self.assertLess(depth_edge(block, depth, 0, d), 0.75 * d)
        self.assertGreater(depth_edge(block, depth, 3 * d), 0.6 * 8)
        self.assertLess(len(block), len(self.skin_block(size=d / 2)))

    def test_empty_swept_key_is_unchanged(self):
        self.skin_block(skin(depth=2.69))
        before = read_nodes(os.path.join(self.dir, "pre_geom.msh"))
        write_box(self.geo("air.brep"), -100, -100, -100, 200, 200, 200)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 20.0}
        extra = {"skin": [skin(depth=2.69)], "swept": []}
        r = self.run_job([self.vol(1, "Block", "vol_1.brep", size=8.0)], air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read_nodes(os.path.join(self.dir, "pre_geom.msh")), before)

    # ---- Swept Body: a bar 10 x 4 x 40 (MAT_ID 1) along Z, its profile the end face at z = -20, in an air box
    # 60 x 60 x 100 at size 6 (MAT_ID 2)

    AIR_BOX = (-30, -30, -50, 60, 60, 100)

    def swept_bar(
        self, entry=None, box=AIR_BOX, volumes=(), surfaces=(), sizes=(), recombine=(1,), options=None, skins=()
    ):
        write_box(self.geo("vol_1.brep"), -5, -2, -20, 10, 4, 40)
        write_rect(self.geo("sweep_1_1.brep"), -5, -2, -20, 10, 4)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        extra = {"swept": [entry or swept("sweep_1_1.brep")]}
        if skins:
            extra["skin"] = list(skins)
        vols = [self.vol(1, "Bar", "vol_1.brep", size=2.0), *volumes]
        r = self.run_job(vols, surfaces, sizes, options, recombine=list(recombine), air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def msh(self):
        return os.path.join(self.dir, "pre_geom.msh")

    def bar_nodes(self):
        return gmsh.model.mesh.getNodesForPhysicalGroup(3, 1)[1].reshape(-1, 3)

    def steps(self, axis):
        """The steps between the bar's node coordinates along axis (0, 1, 2)."""
        values = sorted({round(float(x), 6) for x in self.bar_nodes()[:, axis]})
        return [b - a for a, b in zip(values, values[1:])]

    def test_swept_bar_meshes(self):
        r = self.swept_bar(swept("sweep_1_1.brep", recombine=False), recombine=())  # no section items: triangles
        self.open_msh()
        self.assertIn("Swept           Bar", r.stdout)
        self.assertEqual(set(self.element_counts(1)), {"Prism 6"})
        self.assertEqual(len(self.steps(2)), 10)
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])

    def test_swept_section_skin_without_air(self):
        # no Air Region: the bar's sides are the edge of the model, and its surface all the same. The section has 21
        # nodes without the skin and over four times as many with it (δ 1, 4 per depth), as the same bar in the air has
        def section_nodes(skin_, air=None):
            section = {"sizes": [], "refine": [], "transfinite": {"structured": False, "corner_files": [], "edges": []}}
            section.update(recombine=False, **({"skin": skin_} if skin_ else {}))
            write_box(self.geo("vol_1.brep"), -5, -2, -20, 10, 4, 40)
            write_rect(self.geo("sweep_1_1.brep"), -5, -2, -20, 10, 4)
            bar = swept("sweep_1_1.brep", recombine=False, section=section)
            r = self.run_job([self.vol(1, "Bar", "vol_1.brep", size=2.0)], air=air, extra={"swept": [bar]})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("NOTE", r.stderr)
            nodes = read_nodes(os.path.join(self.dir, "pre_geom.msh"))
            return sum(abs(z + 20) < 1e-6 and abs(x) < 5 + 1e-6 and abs(y) < 2 + 1e-6 for x, y, z in nodes)

        skin_ = {"depth": 1.0, "per_depth": 4.0, "layer": 1.0, "quads": False}
        plain, skinned = section_nodes(None), section_nodes(skin_)
        self.assertGreater(skinned, 4 * plain, (plain, skinned))
        write_box(self.geo("air.brep"), *self.AIR_BOX)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        self.assertEqual(section_nodes(skin_, air), skinned)

    def test_swept_size_factor_halves_the_steps(self):
        self.swept_bar(swept("sweep_1_1.brep", recombine=False), recombine=(), options={"Mesh.MeshSizeFactor": 0.5})
        self.open_msh()
        self.assertEqual(len(self.steps(2)), 20)
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])

    def test_swept_bar_sets_delaunay(self):
        r = self.swept_bar(options={"Mesh.Algorithm3D": 10})  # HXT refuses quads on the air's boundary
        self.assertIn("the 3D algorithm is set to Delaunay so the air can meet the swept bodies' quad faces", r.stderr)
        self.open_msh()
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])

    def test_swept_bar_with_skin(self):
        self.swept_bar(swept("sweep_1_1.brep", skin={"depth": 1.0, "per_depth": 2.0, "layer": 3.0}))
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8"})
        for axis in (0, 1):  # across each side
            steps = self.steps(axis)
            self.assertAlmostEqual(steps[0], 0.5, delta=0.125)
            self.assertAlmostEqual(steps[-1], 0.5, delta=0.125)
        z = self.steps(2)  # both ends are real surface in the air: the steps are the path size, a skin grades none
        self.assertEqual([round(x, 6) for x in z], [4.0] * 10)
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])

    CORNER_SKIN = {"depth": 1.0, "per_depth": 2.0, "layer": 3.0, "quads": True}  # layers 3 mm deep

    def swept_wide_bar(self, x0, box):
        """A bar 10 x 40 x 40 (x x0..x0 + 10, y -20..20, z -20..20; MAT_ID 1), its section face with CORNER_SKIN, free
        (no Recombine), in the air box (MAT_ID 2, size 6). Returns the mesher's result; the mesh is open."""
        write_box(self.geo("vol_1.brep"), x0, -20, -20, 10, 40, 40)
        write_rect(self.geo("sweep_1_1.brep"), x0, -20, -20, 10, 40)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        section = {"sizes": [], "refine": [], "transfinite": {"structured": False, "corner_files": [], "edges": []}}
        section.update(recombine=False, skin=self.CORNER_SKIN)
        bar = swept("sweep_1_1.brep", recombine=False, section=section)
        r = self.run_job([self.vol(1, "Bar", "vol_1.brep", size=2.0)], air=air, extra={"swept": [bar]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("so prisms", r.stderr)
        self.open_msh()
        return r

    def test_swept_bar_with_corner_layers(self):
        # the quad-layer ring at the section's corners: hexahedra in the layers, prisms inside, no tetrahedra
        self.swept_wide_bar(-5, self.AIR_BOX)
        counts = self.element_counts(1)
        self.assertEqual(set(counts), {"Hexahedron 8", "Prism 6"}, counts)
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])

    def test_swept_bar_with_corner_layers_on_a_symmetry_plane(self):
        # the bar's long side x = 0 on the air box's boundary is a cut: the ring's pieces end on it, so the hexahedra
        # touch it only within the 3 mm layer depth of its ends y = -20 and y = 20, no layers along it
        box = (0, -30, -50, 30, 60, 100)
        self.swept_wide_bar(0, box)
        counts = self.element_counts(1)
        self.assertGreater(counts.get("Hexahedron 8", 0), 0, counts)
        self.assertNotIn("Tetrahedron 4", counts)
        tags, coords = gmsh.model.mesh.getNodes()[:2]
        at = {int(t): coords[3 * k : 3 * k + 3] for k, t in enumerate(tags)}
        on_cut = []  # the y of the middle of each hexahedron's face on x = 0
        for e in gmsh.model.getEntitiesForPhysicalGroup(3, 1):
            for typ, nodes in zip(*gmsh.model.mesh.getElements(3, e)[::2]):
                if typ != 5:
                    continue
                for k in range(0, len(nodes), 8):
                    for f in FACES_3D[5][1]:
                        q = [at[int(nodes[k + i])] for i in f]
                        if all(abs(p[0]) < 1e-9 for p in q):
                            on_cut.append(sum(p[1] for p in q) / 4)
        self.assertTrue(on_cut)
        self.assertGreaterEqual(min(abs(y) for y in on_cut), 20 - 3 - 1e-6)
        self.assertEqual(inner_free_faces(box), [])

    def test_swept_path_is_not_graded_by_a_skin(self):
        # a bar in the air, both ends real surface, a skin in its entry: equal steps along z
        self.swept_bar(swept("sweep_1_1.brep", skin={"depth": 0.2, "per_depth": 2.0, "layer": 2.0, "quads": False}))
        self.open_msh()
        z = self.steps(2)
        self.assertAlmostEqual(max(z), min(z), delta=1e-6)
        self.assertEqual(len(z), 10)

    def test_swept_round_wire_is_conformal(self):
        write_cylinder_and_end(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 0.45, -10, 20)
        write_box(self.geo("air.brep"), -3, -3, -15, 6, 6, 30)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.6}
        wire = swept("sweep_1_1.brep", name="Wire", path_size=0.6, section_size=0.15, recombine=False, advance=20.0)
        # quad rows asked for; 3 skin depths are more than the radius
        wire["skin"] = {"depth": 0.2, "per_depth": 2.0, "layer": 2.0, "quads": True}
        extra = {"swept": [wire]}
        r = self.run_job([self.vol(1, "Wire", "vol_1.brep", size=0.15)], air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8", "Prism 6"})
        self.assertEqual(inner_free_faces((-3, -3, -15, 6, 6, 30)), [])

    def bar_on_block(self, skins=()):
        """The bar with a skin, its profile's end on a 30 x 30 x 10 block (MAT_ID 3, size 3). Returns the steps along
        the bar."""
        write_box(self.geo("vol_3.brep"), -15, -15, -30, 30, 30, 10)
        skin_ = {"depth": 1.0, "per_depth": 2.0, "layer": 3.0}
        block = self.vol(3, "Block", "vol_3.brep", 3.0)
        self.swept_bar(swept("sweep_1_1.brep", skin=skin_), volumes=[block], skins=skins)
        self.open_msh()
        return self.steps(2)

    def test_swept_bar_end_on_a_terminal(self):
        z = self.bar_on_block([skin(mat_ids=(3,), depth=1.0)])  # a terminal: a conductor with its own skin
        self.assertEqual([round(x, 6) for x in z], [4.0] * 10)  # the steps are the path size at both ends
        self.assertEqual(set(self.element_counts(3)), {"Tetrahedron 4", "Pyramid 5"})  # pyramids on the quads
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])

    def test_swept_end_against_terminal_with_excitation(self):
        # the bar's whole end face at z = -20 shared with the terminal, an excitation on it
        write_box(self.geo("vol_3.brep"), -15, -15, -30, 30, 30, 10)
        write_rect(self.geo("surf_10_1.brep"), -5, -2, -20, 10, 4)
        surface = {"smat_id": 10, "name": "In", "mat_id": 1, "files": ["geometry/surf_10_1.brep"]}
        block = self.vol(3, "Block", "vol_3.brep", 3.0)
        bar = swept("sweep_1_1.brep", skin={"depth": 1.0, "per_depth": 2.0, "layer": 3.0})
        r = self.swept_bar(bar, volumes=[block], surfaces=[surface], skins=[skin(mat_ids=(3,), depth=1.0)])
        self.assertNotIn("could not optimise the pyramids", r.stderr)
        self.open_msh()
        nodes = gmsh.model.mesh.getNodesForPhysicalGroup(2, 10)[1].reshape(-1, 3)
        self.assertTrue(len(nodes))
        for x, y, z in nodes:  # on the shared face
            self.assertAlmostEqual(z, -20, delta=1e-9)
            self.assertLessEqual(abs(x), 5 + 1e-9)
            self.assertLessEqual(abs(y), 2 + 1e-9)
        self.assertEqual(set(self.element_counts(3)), {"Tetrahedron 4", "Pyramid 5"})
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])

    def test_swept_bar_end_on_iron_is_conformal(self):
        z = self.bar_on_block()  # a block without a skin (iron)
        self.assertEqual([round(x, 6) for x in z], [4.0] * 10)
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])

    def test_swept_tight_air_is_meshed_again(self):
        # 1 mm of air around the bar at size 6: the pushed-out pyramids cut the air's faces ("PLC Error"); meshing
        # again in the same model left the air with no elements and exit code 0. Now gmsh starts afresh without that
        write_box(self.geo("vol_1.brep"), -5, -2, -20, 10, 4, 40)
        write_rect(self.geo("sweep_1_1.brep"), -5, -2, -20, 10, 4)
        box = (-6, -3, -21, 12, 6, 42)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        bar = swept("sweep_1_1.brep", recombine=False, skin={"depth": 1.0, "per_depth": 2.0, "layer": 3.0})
        r = self.run_job([self.vol(1, "Bar", "vol_1.brep", size=2.0)], air=air, extra={"swept": [bar]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("gmsh could not optimise the pyramids", r.stderr)
        self.open_msh()
        self.assertIn("Tetrahedron 4", self.element_counts(2))
        self.assertEqual(inner_free_faces(box), [])

    def test_swept_bar_cut_end_is_conformal(self):
        box = (-30, -30, -20, 60, 60, 70)  # the bar's end at z = -20 on the air box's outer face
        self.swept_bar(swept("sweep_1_1.brep", skin={"depth": 1.0, "per_depth": 2.0, "layer": 3.0}), box=box)
        self.open_msh()
        self.assertEqual([round(x, 6) for x in self.steps(2)], [4.0] * 10)
        self.assertEqual(inner_free_faces(box), [])

    def test_swept_ignores_size_fields(self):
        self.swept_bar()
        plain = group_cells(self.msh(), 1)
        write_rect_x(self.geo("size_1.brep"), 5, -2, -20, 4, 40)  # the bar's side x = 5
        size = {"name": "Fine", "size": 0.5, "files": ["geometry/size_1.brep"]}
        self.swept_bar(sizes=[size])
        self.assertEqual(group_cells(self.msh(), 1), plain)

    def test_swept_excitation_surface(self):
        write_rect(self.geo("surf_10_1.brep"), -5, -2, 20, 10, 4)  # the far end face
        surface = {"smat_id": 10, "name": "In", "mat_id": 1, "files": ["geometry/surf_10_1.brep"]}
        self.swept_bar(surfaces=[surface])
        self.open_msh()
        hexes = self.element_counts(1)["Hexahedron 8"]
        self.assertEqual(self.element_counts(10, dim=2), {"Quadrilateral 4": hexes // len(self.steps(2))})
        self.assertEqual(inner_free_faces(self.AIR_BOX), [])  # the air is meshed

    def air_min_sicn(self):
        tags = [t for e in gmsh.model.getEntitiesForPhysicalGroup(3, 2) for t in gmsh.model.mesh.getElements(3, e)[1]]
        return min(float(gmsh.model.mesh.getElementQualities(t, "minSICN").min()) for t in tags if len(t))

    def test_swept_whole_face_split_by_the_fragment_names_the_body(self):
        # a block on half of the bar's far end face splits it in the fragment; the excitation file is that whole face
        write_box(self.geo("vol_1.brep"), -5, -2, -20, 10, 4, 40)
        write_rect(self.geo("sweep_1_1.brep"), -5, -2, -20, 10, 4)
        write_box(self.geo("vol_3.brep"), 0, -2, 20, 10, 4, 5)
        write_rect(self.geo("surf_10_1.brep"), -5, -2, 20, 10, 4)
        write_box(self.geo("air.brep"), *self.AIR_BOX)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 6.0}
        surface = {"smat_id": 10, "name": "In", "mat_id": 1, "files": ["geometry/surf_10_1.brep"]}
        vols = [self.vol(1, "Bar", "vol_1.brep", size=2.0), self.vol(3, "Block", "vol_3.brep", size=2.0)]
        r = self.run_job(vols, [surface], recombine=[1], air=air, extra={"swept": [swept("sweep_1_1.brep")]})
        self.assertEqual(r.returncode, 1)
        self.assertIn(
            "Swept Body Bar: surf_10_1.brep is a whole face of it, but the fragment split that face; check what"
            " touches it",
            r.stderr,
        )

    def test_swept_end_face_excitation_keeps_the_pyramids(self):
        # fragmented in, a whole end face turned gmsh's normals of the bar's other faces inward: the pushed-out
        # pyramids then always failed ("PLC Error") and the fallback left slivers in the air. It now goes on the bar's
        # own end face, not into the fragment
        self.swept_bar()
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(self.msh())
            plain = self.air_min_sicn()
        finally:
            gmsh.finalize()
        write_rect(self.geo("surf_10_1.brep"), -5, -2, 20, 10, 4)  # the far end face
        surface = {"smat_id": 10, "name": "In", "mat_id": 1, "files": ["geometry/surf_10_1.brep"]}
        r = self.swept_bar(surfaces=[surface])
        self.assertNotIn("could not optimise the pyramids", r.stderr)
        self.open_msh()
        nodes = gmsh.model.mesh.getNodesForPhysicalGroup(2, 10)[1].reshape(-1, 3)
        self.assertTrue(len(nodes))
        self.assertTrue(all(abs(z - 20) < 1e-9 for z in nodes[:, 2]))
        self.assertGreaterEqual(self.air_min_sicn(), 0.5 * plain)

    def test_straight_sweep_unchanged_by_stage2(self):
        # the bar of test_swept_bar_with_skin, its section a grid (a Transfinite Body and a Recombine on it): its node
        # coordinates as at Stage 1 (7b39a49), but equal steps along z (no grading toward the ends)
        self.swept_bar(swept("sweep_1_1.brep", skin={"depth": 1.0, "per_depth": 2.0, "layer": 3.0}, section=GRID))
        self.open_msh()
        self.assertEqual([round(x, 6) for x in self.steps(2)], [4.0] * 10)  # the path is not graded by the skin
        rows = sorted(tuple(round(float(x), 6) + 0.0 for x in p) for p in self.bar_nodes())
        self.assertEqual(
            hashlib.sha256(repr(rows).encode()).hexdigest(),
            "c3bb58c38fa67adef2fc873d765506fec5834379b6c05b9c5295295139a19688",
        )

    def test_ordinary_swept_unchanged_by_stage4(self):
        # SW-01's busbar 10 x 4 x 100 (size 4, Skin Layer 1 kHz in copper, path size 4, its section a grid as a
        # Transfinite Body and a Recombine on the section face make it) in its 30 mm Padding Box: its
        # node coordinates as at b09834a, before Stage 4's mesher, but equal steps along z (no grading toward the ends)
        write_box(self.geo("vol_1.brep"), -5, -2, 0, 10, 4, 100)
        write_rect(self.geo("sweep_1_1.brep"), -5, -2, 0, 10, 4)
        box = (-35, -32, -30, 70, 64, 160)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 4.0}
        depth = 1000 * math.sqrt(2 / (2 * math.pi * 1000 * 4e-7 * math.pi * 5.8e7))
        bar = swept("sweep_1_1.brep", name="Busbar", section_size=4.0, recombine=False, advance=100.0, section=GRID)
        bar["skin"] = {"depth": depth, "per_depth": 2.0, "layer": 3.0}
        r = self.run_job([self.vol(1, "Busbar", "vol_1.brep", size=4.0)], air=air, extra={"swept": [bar]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8"})
        self.assertEqual([round(x, 6) for x in self.steps(2)], [4.0] * 25)  # the path is not graded by the skin
        rows = sorted(tuple(round(float(x), 6) + 0.0 for x in p) for p in self.bar_nodes())
        self.assertEqual(
            hashlib.sha256(repr(rows).encode()).hexdigest(),
            "f3d206e13bcc5518902ced3833df5b323f7fdccda7940fd58ec48dc207aa615a",
        )

    # ---- revolved Swept Bodies about Z in an air box 120 x 120 x 60 at size 8 (MAT_ID 2)

    TURN_BOX = (-60, -60, -30, 120, 120, 60)

    def swept_turn_job(self, entry):
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 8.0}
        write_box(self.geo("air.brep"), *self.TURN_BOX)
        r = self.run_job([self.vol(1, entry["name"], "vol_1.brep", size=2.0)], air=air, extra={"swept": [entry]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        return r

    def angles(self):
        """The bar's distinct node angles about Z, in degrees from 0 to 360, sorted."""
        p = self.bar_nodes()
        return sorted({round(math.degrees(math.atan2(y, x)), 6) % 360 for x, y in p[:, :2]})

    def test_swept_closed_ring_is_conformal(self):
        write_revolved_rect(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 20, 30, -2, 2, 360)
        skin_ = {"depth": 1.0, "per_depth": 2.0, "layer": 3.0}
        self.swept_turn_job(swept_turn("sweep_1_1.brep", 360, skin=skin_, section=GRID))
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8"})
        self.assertEqual(inner_free_faces(self.TURN_BOX), [])
        angles = self.angles()
        stations = len(angles)
        tags, coords = gmsh.model.mesh.getNodes()[:2]
        at = {int(t): coords[3 * k : 3 * k + 3] for k, t in enumerate(tags)}
        seam = set()  # the section's quads: the hexahedra's faces in the half-plane y = 0, x > 0
        for e in gmsh.model.getEntitiesForPhysicalGroup(3, 1):
            for nodes in gmsh.model.mesh.getElements(3, e)[2]:
                for k in range(0, len(nodes), 8):
                    for f in FACES_3D[5][1]:
                        q = [int(nodes[k + i]) for i in f]
                        if all(abs(at[n][1]) < 1e-9 and at[n][0] > 0 for n in q):
                            seam.add(tuple(sorted(q)))
        self.assertEqual(self.element_counts(1)["Hexahedron 8"], len(seam) * stations)
        steps = [math.radians(b - a) * 25 for a, b in zip(angles, angles[1:] + [angles[0] + 360])]
        for s in steps:  # rc 25
            self.assertAlmostEqual(s, 4.0, delta=1.0)

    def test_swept_closed_ring_with_corner_layers(self):
        # the closed ring of test_swept_closed_ring_is_conformal with a section 12 x 10 (room for 3 mm layers), free,
        # with the whole-body skin asking for quad rows: the ring at its corners, hexahedra in its layers
        write_revolved_rect(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 20, 32, -5, 5, 360)
        r = self.swept_turn_job(swept_turn("sweep_1_1.brep", 360, skin=self.CORNER_SKIN))
        self.assertNotIn("so prisms", r.stderr)
        counts = self.element_counts(1)
        self.assertEqual(set(counts), {"Hexahedron 8", "Prism 6"}, counts)
        # the layers go all round: hexahedra within 3 mm of each side of the section, away from its corners
        tags, xyz = gmsh.model.mesh.getNodes()[:2]
        at = dict(zip(tags.tolist(), xyz.reshape(-1, 3)))
        _, nodes = gmsh.model.mesh.getElementsByType(5)
        centres = np.array([np.mean([at[t] for t in hexa], axis=0) for hexa in nodes.reshape(-1, 8).tolist()])
        rho, z = np.hypot(centres[:, 0], centres[:, 1]), centres[:, 2]
        middle_z, middle_rho = abs(z) < 2, abs(rho - 26) < 3
        for side, beside in (("inner", rho < 23), ("outer", rho > 29), ("bottom", z < -2), ("top", z > 2)):
            self.assertTrue((beside & (middle_rho if side in ("bottom", "top") else middle_z)).any(), side)
        self.assertFalse((middle_z & middle_rho).any())  # the core inside the layers: prisms
        self.assertEqual(inner_free_faces(self.TURN_BOX), [])

    def test_swept_ring_with_two_seams(self):
        # corners at 0 and 180 degrees: 39 equal steps from the cut (rc 25, path size 4) would miss the ones at 180
        write_two_half_rings(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 20, 30, -2, 2, 180)
        self.swept_turn_job(swept_turn("sweep_1_1.brep", 360))
        self.assertEqual(inner_free_faces(self.TURN_BOX), [])
        self.assertIn(180.0, self.angles())

    def test_swept_torus(self):
        write_torus(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 20, 3)
        rows = {"depth": 0.5, "per_depth": 2.0, "layer": 3.0, "quads": True}  # quad rows asked for
        self.swept_turn_job(swept_turn("sweep_1_1.brep", 360, section_size=1.0, skin=rows))
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8", "Prism 6"})
        self.assertEqual(inner_free_faces(self.TURN_BOX), [])

    def test_swept_torus_profile_vertex_elsewhere(self):
        # the profile circle starts at (22.4, 0, 1.8), 37 degrees from where the torus's seam circles cross the profile
        write_torus(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 20, 3, start=(0.8, 0, 0.6))
        rows = {"depth": 0.5, "per_depth": 2.0, "layer": 3.0, "quads": True}  # quad rows asked for
        self.swept_turn_job(swept_turn("sweep_1_1.brep", 360, section_size=1.0, skin=rows))
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8", "Prism 6"})
        self.assertEqual(inner_free_faces(self.TURN_BOX), [])
        self.assertIn((23.0, 0.0, 0.0), {tuple(round(float(x), 6) + 0.0 for x in p) for p in self.bar_nodes()})

    def test_swept_bend_is_conformal(self):
        write_revolved_rect(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 20, 30, -2, 2, 90)
        self.swept_turn_job(swept_turn("sweep_1_1.brep", 90, skin={"depth": 1.0, "per_depth": 2.0, "layer": 3.0}))
        self.assertEqual(set(self.element_counts(1)), {"Prism 6"})  # no section items: triangles
        self.assertEqual(inner_free_faces(self.TURN_BOX), [])
        angles = self.angles()
        self.assertAlmostEqual(angles[0], 0, places=6)
        self.assertAlmostEqual(angles[-1], 90, places=6)
        steps = [math.radians(b - a) * 25 for a, b in zip(angles, angles[1:])]  # at rc 25
        self.assertEqual(len(steps), 10)  # 25 * pi / 2 = 39.27 along the path at size 4: 10 equal steps
        for step in steps:
            self.assertAlmostEqual(step, 25 * math.pi / 2 / 10, delta=1e-4)

    # ---- helical and chained Swept Bodies

    STRAND_BOX = (-3, -3, -5, 6, 6, 25)
    HELIX = {"origin": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0]}

    def strand_job(self, surfaces=(), piece=None):
        """litz1's strand: r 0.45 along 1.5 turns of a helix r 1.2, pitch 10, in an air box 6 x 6 x 25 at 0.6. Path size
        0.4, section 0.2: the spike's 0.6 and 0.15 (quads 4 : 1) left gmsh's air mesh "overlapping facets" in about half
        the runs (gmsh's 3D mesh differs from run to run); these met it in 11 of 11."""
        write_box(self.geo("air.brep"), *self.STRAND_BOX)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.6}
        piece = piece or {**self.HELIX, "angle": 540.0, "advance": 15.0}
        wire = swept_chain("sweep_1_1.brep", [piece], name="Wire", path_size=0.4, section_size=0.2)
        wire["skin"] = {"depth": 0.2, "per_depth": 2.0, "layer": 2.0, "quads": True}  # quad rows asked for
        r = self.run_job([self.vol(1, "Wire", "vol_1.brep", size=0.15)], surfaces, air=air, extra={"swept": [wire]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8", "Prism 6"})
        self.assertEqual(inner_free_faces(self.STRAND_BOX), [])
        return r

    def strand_steps(self):
        """(The path length, the steps along the strand's seam): the seam is the one body curve that runs along the
        helix, a node at each station."""
        seam = []
        for _, c in gmsh.model.getEntities(1):
            xyz = gmsh.model.mesh.getNodes(1, c, includeBoundary=True)[1]
            nodes = [xyz[k : k + 3] for k in range(0, len(xyz), 3)]
            z, x = [p[2] for p in nodes], [abs(p[0]) for p in nodes]
            if nodes and max(z) - min(z) > 10 and max(x) < 2:  # not the air box's edges
                seam.append(nodes)
        self.assertEqual(len(seam), 1)
        z_phi = sorted((z, math.atan2(y, x)) for x, y, z in seam[0])  # in z order, unwrapped below
        phi = [p for _, p in z_phi]
        turns = [phi[0]]
        for p in phi[1:]:
            turns.append(turns[-1] + (p - turns[-1] + math.pi) % (2 * math.pi) - math.pi)
        length = math.hypot(1.2 * 3 * math.pi, 15.0)
        return length, [abs(b - a) * length / (3 * math.pi) for a, b in zip(turns, turns[1:])]

    def test_swept_helix_strand_is_conformal(self):
        write_helix_pipe(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 1.2, 10.0, 1.5, ("disc", 0.45))
        self.strand_job()
        length, steps = self.strand_steps()
        self.assertAlmostEqual(sum(steps), length, delta=1e-3)
        middle = steps[len(steps) // 4 : -len(steps) // 4]  # past the graded ends
        for s in middle:
            self.assertAlmostEqual(s, 0.4, delta=0.1)

    def test_swept_left_handed_helix(self):
        # the strand turning the other way, as sweeps.recognise gives it: a positive turn about -Z, the rise along -axis
        write_helix_pipe(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 1.2, 10.0, 1.5, ("disc", 0.45), left=True)
        piece = {"origin": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0], "angle": 540.0, "advance": -15.0}
        self.strand_job(piece=piece)
        length, steps = self.strand_steps()
        self.assertAlmostEqual(sum(steps), length, delta=1e-3)

    def test_swept_strand_excitation(self):
        # an excitation face on the far end of a helical strand: the vol file's own end face. One from other geometry
        # (the exact screw image of the profile) does not merge in gmsh's fragment, so the jobwriter exports a rebuilt
        # strand's faces from the rebuild (test_study's test_swept_rebuilt_strand_excitation)
        write_helix_pipe(
            self.geo("vol_1.brep"),
            self.geo("sweep_1_1.brep"),
            1.2,
            10.0,
            1.5,
            ("disc", 0.45),
            end_path=self.geo("surf_10_1.brep"),
        )
        surface = {"smat_id": 10, "name": "In", "mat_id": 1, "files": ["geometry/surf_10_1.brep"]}
        self.strand_job([surface])
        faces = self.element_counts(10, dim=2)
        self.assertTrue(faces)
        self.assertLessEqual(set(faces), {"Quadrilateral 4", "Triangle 3"})

    def test_swept_coil_turn(self):
        write_helix_pipe(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 20.0, 6.0, 1.0, ("rect", 2.0, 4.0))
        box = (-26, -26, -6, 52, 52, 18)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 4.0}
        coil = swept_chain("sweep_1_1.brep", [{**self.HELIX, "angle": 360.0, "advance": 6.0}], "Coil", 4.0, 1.0)
        r = self.run_job([self.vol(1, "Coil", "vol_1.brep", size=1.0)], air=air, extra={"swept": [coil]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Prism 6"})  # no section items: triangles
        self.assertEqual(inner_free_faces(box), [])

    BEND_PIECES = [
        {"origin": [20.0, -30.0, 0.0], "axis": [0.0, 1.0, 0.0], "angle": 0.0, "advance": 30.0},
        {"origin": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "angle": 90.0, "advance": 0.0},
        {"origin": [0.0, 20.0, 0.0], "axis": [-1.0, 0.0, 0.0], "angle": 0.0, "advance": 30.0},
    ]

    def bent_busbar(self, box, section_skin=False):
        """The bent busbar 10 x 4 along line 30 + arc r 20 90 degrees + line 30, with a skin, its section a grid, in the
        air box at 8. section_skin: the skin in the solid's "section" block (a Skin Layer on the section face), not in
        the entry."""
        write_bent_busbar(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"), 15, 25, -2, 2, 30)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 8.0}
        skin_ = {"depth": 1.0, "per_depth": 2.0, "layer": 3.0}
        if section_skin:
            bar = swept_chain("sweep_1_1.brep", self.BEND_PIECES, section={**GRID, "skin": skin_})
        else:
            bar = swept_chain("sweep_1_1.brep", self.BEND_PIECES, skin=skin_, section=GRID)
        r = self.run_job([self.vol(1, "Bend", "vol_1.brep", size=2.0)], air=air, extra={"swept": [bar]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8"})
        self.assertEqual(inner_free_faces(box), [])
        return r

    def test_swept_bent_busbar_is_conformal(self):
        r = self.bent_busbar((-40, -40, -12, 75, 75, 24))
        self.assertNotIn("is a cut in one piece", r.stderr)
        p = self.bar_nodes()
        section = sum(1 for x in p if abs(x[1] + 30) < 1e-9)  # the nodes of the start face
        for joint in (abs(p[:, 1]) < 1e-9) & (p[:, 0] > 0), (abs(p[:, 0]) < 1e-9) & (p[:, 1] > 0):
            self.assertEqual(int(joint.sum()), section)

    def test_swept_chain_mixed_real_sides(self):
        # the outer side of the first leg (x = 25) on the air box's outer face, as on a symmetry plane: a cut there,
        # real surface along the bend and the other leg
        r = self.bent_busbar((-40, -40, -12, 65, 75, 24))
        self.assertIn("Swept Body Bend: a side of MAT_ID 1 is a cut in one piece and real in another", r.stderr)
        x = sorted({round(float(p[0]), 6) for p in self.bar_nodes() if p[1] < -1e-6})  # leg 1
        self.assertAlmostEqual(x[-1] - x[-2], 0.5, delta=0.125)  # the outer curve is skinned though cut in leg 1

    def test_swept_chain_mixed_real_sides_with_a_section_skin(self):
        """As above, the skin on the section face: the same note."""
        r = self.bent_busbar((-40, -40, -12, 65, 75, 24), section_skin=True)
        self.assertIn("Swept Body Bend: a side of MAT_ID 1 is a cut in one piece and real in another", r.stderr)

    RACETRACK_PIECES = [  # as sweeps.recognise gives them for the racetrack (test_sweeps)
        {"origin": [0.0, -10.0, 0.0], "axis": [1.0, 0.0, 0.0], "angle": 0.0, "advance": 30.0},
        {"origin": [30.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "angle": 180.0, "advance": 0.0},
        {"origin": [30.0, 10.0, 0.0], "axis": [-1.0, 0.0, 0.0], "angle": 0.0, "advance": 30.0},
        {"origin": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "angle": 180.0, "advance": 0.0},
    ]

    def test_swept_racetrack_is_conformal(self):
        # a closed chain: line 30 + half circle r 10 + line 30 + half circle, 4 x 2, with a skin; no ends to grade
        write_racetrack(self.geo("vol_1.brep"), self.geo("sweep_1_1.brep"))
        box = (-25, -25, -10, 80, 50, 20)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 8.0}
        skin = {"depth": 0.5, "per_depth": 2.0, "layer": 2.0}
        track = swept_chain("sweep_1_1.brep", self.RACETRACK_PIECES, "Track", 4.0, 1.0, skin, closed=True, section=GRID)
        r = self.run_job([self.vol(1, "Track", "vol_1.brep", size=1.0)], air=air, extra={"swept": [track]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Hexahedron 8"})
        self.assertEqual(inner_free_faces(box), [])
        p = self.bar_nodes()
        section = int(((abs(p[:, 0]) < 1e-9) & (p[:, 1] < 0)).sum())  # the profile's nodes
        self.assertGreater(section, 4)
        for x, below in ((30, True), (30, False), (0, False)):  # a station at each other joint
            self.assertEqual(int(((abs(p[:, 0] - x) < 1e-9) & ((p[:, 1] < 0) == below)).sum()), section)
        x = sorted({round(float(q[0]), 6) for q in p if q[1] < -7 and -1e-9 <= q[0] <= 30 + 1e-9})  # the first leg
        for a, b in zip(x, x[1:]):  # path size 4: 8 steps of 3.75, none graded at the profile
            self.assertAlmostEqual(b - a, 3.75, delta=1e-6)

    # ---- Swept Body on the cell of a Symmetric Group: the cell job holds the cell, its copies are meshed in the free
    # job's air (MAT_ID 30); each copy c takes the part MAT_ID 5 + c when parts are per copy

    def group_job(
        self,
        cell,
        transforms,
        free_box=None,
        air_size=4.0,
        per_copy=False,
        excitations=None,
        cells=(),
        free=None,
        skins=None,
        env=None,
    ):
        """Run mesher.py on a job of one group "Ring" of the swept cell job entry cell (a volumes entry with its
        "swept", or without it a plain cell), with more cell objects cells (volumes entries), the cell job's Skin
        Layers skins, and free air in free_box; free: more keys of the free job (its "volumes", "skin"); env: more
        environment variables of the mesher."""
        n = len(transforms)
        parts = [{"mat_id": 5 + c, "name": f"Copy{c}"} for c in range(n if per_copy else 1)]
        volumes = [cell["volume"], *cells]
        cell_job = {"volumes": volumes, "surfaces": [], "sizes": []}
        if "swept" in cell:
            cell_job["swept"] = [cell["swept"]]
        if skins:
            cell_job["skin"] = skins
        group = {
            "name": "Ring",
            "side": "fixed",
            "job": cell_job,
            "cells": [v["mat_id"] for v in volumes],
            "transforms": transforms,
            "parts": parts,
            "rows": [
                {"cell": v["mat_id"], "file": None, "parts": list(range(n)) if per_copy else [0] * n} for v in volumes
            ],
        }
        if excitations:
            group["excitations"] = excitations
        job = {"model_name": "Model", "mesh_file": self.msh(), "options": {}, "symmetric": {"groups": [group]}}
        if free_box:
            write_box(self.geo("air.brep"), *free_box)
            air = {"name": "Air", "mat_id": 30, "file": "geometry/air.brep", "size": air_size}
            job["symmetric"]["free"] = [
                {"side": "fixed", "job": {"volumes": [], "surfaces": [], "sizes": [], "air": air, **(free or {})}}
            ]
        path = os.path.join(self.dir, "job.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(job, fh)
        environ = {**os.environ, **(env or {})}
        return subprocess.run(
            [sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace", env=environ
        )

    def min_sicn(self, *groups_):
        """The lowest min SICN of the 3D elements of the physical groups (all of them when none is given)."""
        groups_ = groups_ or [t for _, t in gmsh.model.getPhysicalGroups(3)]
        tags = [
            t
            for g in groups_
            for e in gmsh.model.getEntitiesForPhysicalGroup(3, g)
            for t in gmsh.model.mesh.getElements(3, e)[1]
        ]
        return min(float(gmsh.model.mesh.getElementQualities(t, "minSICN").min()) for t in tags if len(t))

    SECTOR_BOX = (-27, -27, -8, 54, 54, 16)  # 6 mm of air round the ring r 19..21, z -2..2

    def sector_cell(self):
        """The 2 x 4 sector r 19..21, z -2..2, 0..45° (MAT_ID 1, size 1) swept about Z, its skin 0.66 deep (10 kHz in
        copper, 2 per depth, 3 deep), its section a grid (GRID); its faces toward the free side: all but the two cuts in
        the planes 0° and 45°."""
        write_revolved_rect(self.geo("cell_1.brep"), self.geo("sweep_1_1.brep"), 19, 21, -2, 2, 45)

        def free(c):
            return abs(c[1]) > 1e-6 and abs(c[0] - c[1]) > 1e-6

        files = write_faces(self.geo("cell_1.brep"), os.path.join(self.dir, "geometry"), "swept_free_1", free)
        entry = swept_turn("sweep_1_1.brep", 45, name="Sector", path_size=1.0, section_size=1.0, section=GRID)
        entry["skin"] = {"depth": 0.66, "per_depth": 2.0, "layer": 3.0}
        entry["free_faces"] = ["geometry/" + f for f in files]
        return {"volume": self.vol(1, "Sector", "cell_1.brep", size=1.0), "swept": entry}

    def test_swept_sector_cell_is_conformal(self):
        r = self.group_job(self.sector_cell(), [turn_z(45 * k) for k in range(8)], self.SECTOR_BOX)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(5)), {"Hexahedron 8"})
        self.assertEqual(inner_free_faces(self.SECTOR_BOX), [])
        self.assertGreater(self.min_sicn(), 0)
        print(f"sector: the air's min SICN {self.min_sicn(30):.4f}")
        p = gmsh.model.mesh.getNodesForPhysicalGroup(3, 5)[1].reshape(-1, 3)
        angles = sorted({round(math.degrees(math.atan2(y, x)), 6) % 360 for x, y in p[:, :2]})
        steps = [b - a for a, b in zip(angles, angles[1:] + [angles[0] + 360])]
        self.assertEqual(len(steps), 8 * 16)  # path size 1 at rc 20: 16 steps per copy
        for s in steps:  # the cuts are not graded: every step along the path is the plain one
            self.assertAlmostEqual(s, 45 / 16, delta=1e-6)
        radii = sorted({round(float(math.hypot(x, y)), 6) for x, y in p[:, :2]})
        self.assertAlmostEqual(radii[-1] - radii[-2], 0.33, delta=0.08)  # the outer face: the skin's first layer
        self.assertAlmostEqual(radii[1] - radii[0], 0.33, delta=0.08)
        z = sorted({round(float(v), 6) for v in p[:, 2]})
        self.assertAlmostEqual(z[-1] - z[-2], 0.33, delta=0.08)

    def test_swept_mirrored_cell(self):
        # the sector copied by [identity, mirror at 45°] × 4 rotations by 90°: both its cuts lie on mirror planes
        transforms = [compose_z(turn_z(90 * k), m) for k in range(4) for m in (turn_z(0), mirror_z_line(45))]
        r = self.group_job(self.sector_cell(), transforms, self.SECTOR_BOX)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(5)), {"Hexahedron 8"})
        self.assertEqual(inner_free_faces(self.SECTOR_BOX), [])
        self.assertGreater(self.min_sicn(5), 0)
        self.assertGreater(self.min_sicn(30), 0)

    def strand_cell(self):
        """litz1's strand as a cell (MAT_ID 1): r 0.45 along 1.5 turns of a helix r 1.2, pitch 10, path size 0.4,
        section 0.2, skin 0.2 deep with quad rows, all its faces toward the free side. Also writes its far end face,
        end.brep."""
        write_helix_pipe(
            self.geo("cell_1.brep"), self.geo("sweep_1_1.brep"), 1.2, 10.0, 1.5, ("disc", 0.45), self.geo("end.brep")
        )
        files = write_faces(self.geo("cell_1.brep"), os.path.join(self.dir, "geometry"), "swept_free_1")
        piece = {**self.HELIX, "angle": 540.0, "advance": 15.0}
        entry = swept_chain("sweep_1_1.brep", [piece], name="Strand", path_size=0.4, section_size=0.2)
        entry["skin"] = {"depth": 0.2, "per_depth": 2.0, "layer": 2.0, "quads": True}  # quad rows asked for
        entry["free_faces"] = ["geometry/" + f for f in files]
        return {"volume": self.vol(1, "Strand", "cell_1.brep", size=0.15), "swept": entry}

    SIX = [turn_z(60 * k) for k in range(6)]

    def test_swept_strand_cell_copies(self):
        r = self.group_job(self.strand_cell(), self.SIX, self.STRAND_BOX, air_size=0.6, per_copy=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        counts = [self.element_counts(5 + c) for c in range(6)]
        self.assertEqual(set(counts[0]), {"Hexahedron 8", "Prism 6"})
        self.assertEqual(counts, [counts[0]] * 6)
        self.assertEqual(inner_free_faces(self.STRAND_BOX), [])
        self.assertGreater(self.min_sicn(), 0)
        print(f"strand: the air's min SICN {self.min_sicn(30):.4f}")

    def test_swept_cell_excitation_on_every_copy(self):
        cell = self.strand_cell()
        files = []
        for c in range(6):
            write_turned(self.geo("end.brep"), self.geo(f"exc_{c}.brep"), 60 * c)
            files.append(f"geometry/exc_{c}.brep")
        excitations = [{"smat_id": 101, "name": "End", "files": files}]
        r = self.group_job(cell, self.SIX, self.STRAND_BOX, air_size=0.6, excitations=excitations)
        self.assertEqual(r.returncode, 0, r.stderr)
        centres = [face_centre(self.geo(f"exc_{c}.brep")) for c in range(6)]
        self.open_msh()
        faces = self.element_counts(101, dim=2)
        self.assertIn("Quadrilateral 4", faces)
        self.assertLessEqual(set(faces), {"Quadrilateral 4", "Triangle 3"})
        self.assertEqual(sum(faces.values()) % 6, 0)
        hits = set()
        for p in gmsh.model.mesh.getNodesForPhysicalGroup(2, 101)[1].reshape(-1, 3):
            k = min(range(6), key=lambda c: math.dist(p, centres[c]))
            self.assertLess(math.dist(p, centres[k]), 0.45 + 1e-4)  # on the end disc of copy k
            hits.add(k)
        self.assertEqual(hits, set(range(6)))

    SIDE_BOX = (0, -3, -3, 3, 7, 10)  # the row of 3 bars, its ends x = 0 and x = 3 on the box: cuts of the domain

    def side_seam_bar(self, skin=None, section=None, types=("Hexahedron 8",)):
        """The bar x 0..1, y 0..1 swept along z 0..4 (MAT_ID 1), copied by x + 1 and x + 2: its side x = 1 meets the
        copy's side x = 0. Its faces toward the free side: y = 0, y = 1 and both ends. section: the "section" block of
        its solid; types: the bar's element types."""
        write_box(self.geo("cell_1.brep"), 0, 0, 0, 1, 1, 4)
        write_rect(self.geo("sweep_1_1.brep"), 0, 0, 0, 1, 1)

        def free(c):
            return abs(c[0] - 0.5) < 1e-6

        files = write_faces(self.geo("cell_1.brep"), os.path.join(self.dir, "geometry"), "swept_free_1", free)
        bar = swept("sweep_1_1.brep", name="Bar", path_size=1.0, section_size=0.25, recombine=False, advance=4.0)
        bar["skin"] = skin
        if section:
            bar["solids"][0]["section"] = section
        bar["free_faces"] = ["geometry/" + f for f in files]
        cell = {"volume": self.vol(1, "Bar", "cell_1.brep", size=0.25), "swept": bar}
        shifts = [[1, 0, 0, k, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] for k in range(3)]
        r = self.group_job(cell, shifts, self.SIDE_BOX, air_size=1.0)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(5)), set(types))
        self.assertEqual(inner_free_faces(self.SIDE_BOX), [])
        self.assertGreater(self.min_sicn(), 0)
        return gmsh.model.mesh.getNodesForPhysicalGroup(3, 5)[1].reshape(-1, 3)

    def test_swept_side_seam_is_conformal(self):
        p = self.side_seam_bar(section=GRID)
        x = sorted({round(float(v), 6) for v in p[:, 0]})
        for a, b in zip(x, x[1:]):  # section size 0.25 across the row: 12 equal steps
            self.assertAlmostEqual(b - a, 0.25, delta=1e-6)

    def test_swept_side_seam_without_section_items_is_conformal(self):
        """The default cell: no items on its section face, so free triangles swept to prisms; the opposite seam sides,
        meshed freely, still meet the copies' node for node."""
        self.side_seam_bar(types=("Prism 6",))

    def test_swept_side_seam_with_skin_skins_only_the_free_sides(self):
        p = self.side_seam_bar({"depth": 0.2, "per_depth": 2.0, "layer": 2.0}, section=GRID)
        y = sorted({round(float(v), 6) for v in p[:, 1]})
        self.assertAlmostEqual(y[1] - y[0], 0.1, delta=0.025)  # the free sides y = 0 and y = 1: the skin
        self.assertAlmostEqual(y[-1] - y[-2], 0.1, delta=0.025)
        x = sorted({round(float(v), 6) for v in p[:, 0]})
        steps = [b - a for a, b in zip(x, x[1:])]
        self.assertGreater(min(steps), 0.2)  # the cut sides x = 0, 1, 2, 3: no skin

    def test_swept_cell_with_a_section_skin(self):
        section = {
            "sizes": [],
            "refine": [],
            "transfinite": {"structured": True, "corner_files": [], "edges": []},
            "recombine": True,
            "skin": {"depth": 0.2, "per_depth": 2.0, "layer": 2.0},
        }
        # the structured, recombined section's skin, the body has none; asserts conformal, hexahedra
        p = self.side_seam_bar(section=section)
        y = sorted({round(float(v), 6) for v in p[:, 1]})
        self.assertAlmostEqual(y[1] - y[0], 0.1, delta=0.025)  # the free sides y = 0 and y = 1: the skin
        self.assertAlmostEqual(y[-1] - y[-2], 0.1, delta=0.025)
        x = sorted({round(float(v), 6) for v in p[:, 0]})
        steps = [b - a for a, b in zip(x, x[1:])]
        self.assertGreater(min(steps), 0.2)  # the cut curves x = 0, 1, 2, 3 of the section: no skin rows

    def test_swept_free_face_split_in_the_cell_model_keeps_its_skin(self):
        # the bar x 0..1, y 0..1, z 0..4 and a block x 0..0.5, y 1..2, z 0..4 as a second cell object, one copy: the
        # fragment splits the bar's free face y = 1 at x = 0.5, and its piece x 0.5..1 matches no free-face file whole
        write_box(self.geo("cell_1.brep"), 0, 0, 0, 1, 1, 4)
        write_rect(self.geo("sweep_1_1.brep"), 0, 0, 0, 1, 1)
        write_box(self.geo("cell_2.brep"), 0, 1, 0, 0.5, 1, 4)
        files = write_faces(self.geo("cell_1.brep"), os.path.join(self.dir, "geometry"), "swept_free_1")
        bar = swept("sweep_1_1.brep", name="Bar", path_size=1.0, section_size=0.25, recombine=False, advance=4.0)
        bar["skin"] = {"depth": 0.2, "per_depth": 2.0, "layer": 2.0}
        bar["free_faces"] = ["geometry/" + f for f in files]
        cell = {"volume": self.vol(1, "Bar", "cell_1.brep", size=0.25), "swept": bar}
        box = (-3, -3, -3, 7, 8, 10)
        block = self.vol(2, "Block", "cell_2.brep", size=0.5)
        r = self.group_job(cell, [turn_z(0)], box, air_size=1.0, cells=[block])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(inner_free_faces(box), [])
        p = gmsh.model.mesh.getNodesForPhysicalGroup(3, 5)[1].reshape(-1, 3)
        below = [1 - y for x, y, z in p if 0.75 < x < 0.95 and 1 < z < 3 and y < 1 - 1e-9]  # under the free piece
        self.assertLess(min(below), 0.15)  # the skin (first layer 0.1; section size 0.25 without)

    def test_swept_cell_seam_with_a_meshed_copy_is_refused(self):
        # the sector beside a tetrahedral cell 45..90°, 4 rotations by 90°: the sector's cut at 0° meets the copy of
        # the other cell's face at 90°, which gmsh meshes on its own, not as the sector's hand-made section
        cell = self.sector_cell()
        write_revolved_rect(self.geo("cell_2.brep"), self.geo("profile_2.brep"), 19, 21, -2, 2, 45)
        write_turned(self.geo("cell_2.brep"), self.geo("cell_2.brep"), 45)
        other = self.vol(2, "Tooth", "cell_2.brep", size=1.0)
        r = self.group_job(cell, [turn_z(90 * k) for k in range(4)], cells=[other])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(
            "group Ring: the swept cell Sector meets a copy on a face whose mesh the copy cannot share; meshing that"
            " is not handled yet, a limit of the tool, not of the drawing near (",
            r.stderr,
        )
        where = r.stderr.split("of the drawing near (", 1)[1].split(")", 1)[0]
        x, y, z = (float(v) for v in where.split(", "))
        self.assertAlmostEqual(abs(z), 0, delta=1e-6)  # on one of the sector's cuts, at 0° or 45°, half way out
        self.assertAlmostEqual(math.hypot(x, y), 20, delta=1.5)

    def test_swept_cell_needing_a_vertex_is_refused(self):
        # the bar x 0..1, y 0..1 along z 0..4 and its copy moved by x + 1; the block x 0..0.5, y 1..2, z 0..2 beside
        # it ends its edge on the bar's edge x = 0, y = 1 at z = 2, which the copy's face x = 1 does not have
        write_box(self.geo("cell_1.brep"), 0, 0, 0, 1, 1, 4)
        write_rect(self.geo("sweep_1_1.brep"), 0, 0, 0, 1, 1)
        write_box(self.geo("cell_2.brep"), 0, 1, 0, 0.5, 1, 2)
        bar = swept("sweep_1_1.brep", name="Bar", path_size=1.0, section_size=0.5, recombine=False, advance=4.0)
        cell = {"volume": self.vol(1, "Bar", "cell_1.brep", size=0.5), "swept": bar}
        shift = [1, 0, 0, 1, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        r = self.group_job(cell, [turn_z(0), shift], cells=[self.vol(2, "Block", "cell_2.brep", size=0.5)])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(
            "group Ring: the swept cell Bar would need a mesh node on its edge where an edge of a copy ends on it;"
            " meshing that is not handled yet, a limit of the tool, not of the drawing",
            r.stderr,
        )

    # ---- prism layers (a Skin Layer with QuadLayers) on the cells of a Symmetric Group (meshlayers, meshgroups)

    def cell_skin(self, prefix, keep, quads, depth=0.66, per_depth=2.0, layer=2.0, name="Skin", along=None):
        """A Skin Layer entry of the cell job on MAT_ID 1 with its faces toward the free side: the faces of cell_1.brep
        whose centres keep accepts, written as geometry/<prefix>_<n>.brep."""
        files = write_faces(self.geo("cell_1.brep"), os.path.join(self.dir, "geometry"), prefix, keep)
        entry = layer_skin(name, (1,), depth, per_depth, layer, quads, along)
        entry["faces"] = [{"mat_id": 1, "file": "geometry/" + f} for f in files]
        return entry

    def copies_hash(self):
        """The sha256 of the sorted node coordinates of the copies (MAT_ID 5) in the mesh written."""
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(self.msh())
            p = gmsh.model.mesh.getNodesForPhysicalGroup(3, 5)[1].reshape(-1, 3)
        finally:
            gmsh.finalize()
        rows = sorted(tuple(round(float(x), 6) + 0.0 for x in q) for q in p)
        return hashlib.sha256(repr(rows).encode()).hexdigest()

    def test_ordinary_cells_unchanged_by_stage5(self):
        # SW-S2's swept sector ring, and the same sector as a tetrahedral cell with a graded Skin Layer (QuadLayers
        # off): the copies' node coordinates as at f4a8ccb, before prism layers on cells
        r = self.group_job(self.sector_cell(), [turn_z(45 * k) for k in range(8)], self.SECTOR_BOX)
        self.assertEqual(r.returncode, 0, r.stderr)
        swept_hash = self.copies_hash()

        def free(c):
            return abs(c[1]) > 1e-6 and abs(c[0] - c[1]) > 1e-6

        entry = self.cell_skin("skin_free_1", free, quads=False)
        cell = {"volume": self.vol(1, "Sector", "cell_1.brep", size=1.0)}
        r = self.group_job(cell, [turn_z(45 * k) for k in range(8)], self.SECTOR_BOX, skins=[entry])
        self.assertEqual(r.returncode, 0, r.stderr)
        graded_hash = self.copies_hash()
        self.assertEqual(swept_hash, "9974e46b28685fb4dc3eea4f96cb9d435014cf0484f87095335f366acbcae9f3")
        self.assertEqual(graded_hash, "8a2406daefda1f7560b30e2265d562e85de9084881b26e4b23e9527a44027234")

    RING_BOX = (-29, -29, -9, 58, 58, 18)  # 6 mm of air round the round ring R 20, r 3

    def ring_cell(self, angle=90, **skin_):
        """The round ring R 20, r 3 about Z from 0 to angle degrees (MAT_ID 1, size 1) and its Skin Layer at 10 kHz
        in copper with parallel layers (skin_: other values), its face toward the free side the round one, not the cuts."""
        write_round_ring(self.geo("cell_1.brep"), 20, 3, angle)
        entry = self.cell_skin("skin_free_1", lambda c: math.hypot(c[0], c[1]) < 19.9, quads=True, **skin_)
        return {"volume": self.vol(1, "Ring", "cell_1.brep", size=1.0)}, entry

    def run_ring(self, cell, entry, transforms, cells=()):
        r = self.group_job(
            cell,
            transforms,
            self.RING_BOX,
            per_copy=True,
            cells=cells,
            skins=[entry],
            env={"EMS_LAYER_DEBUG": "1"},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(inner_free_faces(self.RING_BOX), [])
        return r

    def test_layered_ring_cells(self):
        cell, entry = self.ring_cell()
        r = self.run_ring(cell, entry, [turn_z(90 * k) for k in range(4)])
        self.assertNotIn("instead of parallel layers", r.stderr)
        self.assertNotIn("graded tetrahedra instead", r.stderr)
        counts = [self.element_counts(5 + c) for c in range(4)]
        self.assertEqual(set(counts[0]), {"Prism 6", "Tetrahedron 4"})
        self.assertEqual(counts, [counts[0]] * 4)  # the prisms (and the core) the same count in each copy
        built = [line.split() for line in r.stderr.splitlines() if line.startswith("LAYERS")]
        self.assertEqual([int(b[3]) for b in built], [counts[0]["Prism 6"]])  # the cell's, copied
        for k in range(4):  # the seam plane at 90 k degrees, between copy k and copy k - 1
            c, s = math.cos(math.radians(90 * k)), math.sin(math.radians(90 * k))
            on = []
            for copy in (k, (k - 1) % 4):
                tags, xyz = gmsh.model.mesh.getNodesForPhysicalGroup(3, 5 + copy)
                p = xyz.reshape(-1, 3)
                at = (np.abs(p[:, 1] * c - p[:, 0] * s) < 1e-6) & (p[:, 0] * c + p[:, 1] * s > 0)
                on.append(set(tags[at].astype(int).tolist()))
            self.assertGreater(len(on[0]), 0, k)
            self.assertEqual(on[0], on[1], k)  # every node on the seam is shared by both copies

    def test_layered_cell_with_a_seam_and_a_cut_is_refused(self):
        # the ring cell cut to z >= 0 on the air box's face z = 0: its seams at 0 and 90 degrees each meet that cut on
        # an edge, which this stage refuses ("shared", known once the seams are)
        write_round_ring(self.geo("cell_1.brep"), 20, 3, 90)

        def upper(occ):
            occ.intersect(occ.importShapes(self.geo("cell_1.brep")), [(3, occ.addBox(-30, -30, 0, 60, 60, 10))])

        write_occ(self.geo("cell_1.brep"), upper)
        entry = self.cell_skin("skin_free_1", lambda c: math.hypot(c[0], c[1]) < 19.9 and c[2] > 1e-6, quads=True)
        box = (-29, -29, 0, 58, 58, 9)
        cell = {"volume": self.vol(1, "Ring", "cell_1.brep", size=1.0)}
        r = self.group_job(cell, [turn_z(90 * k) for k in range(4)], box, per_copy=True, skins=[entry])
        self.assertEqual(r.returncode, 0, r.stderr)
        what = mesher_module("layerrules").REASONS["shared"]
        self.assertIn(f"Skin Layer Skin: MAT_ID 1 {what}; graded tetrahedra instead of parallel layers", r.stderr)
        self.open_msh()
        self.assertEqual(inner_free_faces(box), [])
        for c in range(4):
            self.assertEqual(set(self.element_counts(5 + c)), {"Tetrahedron 4"})

    def test_layered_ring_cell_fold_falls_back(self):
        # a layer 6 δ deep, deeper than the ring's radius 3: no folded prisms, the cuts meshed by gmsh as copies
        cell, entry = self.ring_cell(layer=6.0)
        r = self.run_ring(cell, entry, [turn_z(90 * k) for k in range(4)])
        self.assertIn("Skin Layer Skin: MAT_ID 1: the parallel layers would fold", r.stderr)
        for c in range(4):
            self.assertEqual(set(self.element_counts(5 + c)), {"Tetrahedron 4"})

    def test_layered_cell_against_other_cell_falls_back(self):
        # the ring 0..60° (the layered cell) and a tetrahedral tooth of the same section 180..240°, 3 rotations by
        # 120°: the ring's cuts at 0° and 60° lie against copies of the tooth, never against the tooth itself
        cell, entry = self.ring_cell(angle=60)
        write_round_ring(self.geo("cell_2.brep"), 20, 3, 60)
        write_turned(self.geo("cell_2.brep"), self.geo("cell_2.brep"), 180)
        tooth = self.vol(2, "Tooth", "cell_2.brep", size=1.0)
        r = self.run_ring(cell, entry, [turn_z(120 * k) for k in range(3)], cells=[tooth])
        self.assertIn(
            "NOTE: Skin Layer Skin: MAT_ID 1 meets a copy of another cell on a cut; graded tetrahedra instead of parallel"
            " layers",
            r.stderr,
        )
        self.assertEqual(r.stderr.count("meets a copy of another cell"), 1)
        for c in range(3):
            self.assertEqual(set(self.element_counts(5 + c)), {"Tetrahedron 4"})

    ALONG_NOTE = (
        "NOTE: Skin Layer Skin: MAT_ID 1 got no clean layers with the size along the surface; meshed again without it"
    )

    def ring_measured(self, along, angle=90, tooth=False):
        """run_ring's job of ring_cell(angle) with the size along the surface along, and with test_layered_cell_against_
        other_cell_falls_back's tooth when tooth; the copies fit (no inner free faces). Returns (the run, the element
        counts of each copy, their lowest minSICN); the mesh is closed again."""
        cell, entry = self.ring_cell(angle=angle, along=along)
        cells = []
        if tooth:
            write_round_ring(self.geo("cell_2.brep"), 20, 3, 60)
            write_turned(self.geo("cell_2.brep"), self.geo("cell_2.brep"), 180)
            cells = [self.vol(2, "Tooth", "cell_2.brep", size=1.0)]
        step = 2 * angle if tooth else angle
        n = 360 // step
        transforms = [turn_z(step * k) for k in range(n)]
        r = self.group_job(cell, transforms, self.RING_BOX, per_copy=True, cells=cells, skins=[entry])
        self.assertEqual(r.returncode, 0, r.stderr)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(self.msh())
            self.assertEqual(inner_free_faces(self.RING_BOX), [])
            return r, [self.element_counts(5 + c) for c in range(n)], min(min_sicn(5 + c) for c in range(n))
        finally:
            gmsh.finalize()

    def test_layered_ring_cells_take_along(self):
        # the size along the surface 1 (the cell's size; 3 x the first layer height 0.33): fewer elements, prism layers
        # in every copy, the copies still fit
        _, today, _ = self.ring_measured(0)
        r, counts, worst = self.ring_measured(1.0)
        self.assertNotIn("meshed again", r.stderr)
        self.assertNotIn("graded tetrahedra instead", r.stderr)
        self.assertEqual(set(counts[0]), {"Prism 6", "Tetrahedron 4"})
        self.assertEqual(counts, [counts[0]] * 4)
        self.assertLess(sum(counts[0].values()), sum(today[0].values()))
        self.assertGreater(worst, 0)

    def test_layered_cell_against_other_cell_restarts_with_along(self):
        # test_layered_cell_against_other_cell_falls_back with the size along the surface: the cell's volume passes
        # the checks before meshing, but _layer_seams drops it (note N5), so the job is meshed again without it
        _, today, _ = self.ring_measured(0, 60, tooth=True)
        r, counts, worst = self.ring_measured(1.0, 60, tooth=True)
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
        self.assertEqual(r.stderr.count("meets a copy of another cell"), 1)
        for copy, copy_today in zip(counts, today, strict=True):  # no long count: the cell always falls back
            assert_like_today(copy, copy_today)
        self.assertGreater(worst, 0)

    # ---- sliding motion: the fixed side goes to pre_geom.msh, the moving side to rotor_mesh.msh

    def files(self):
        return os.path.join(self.dir, "pre_geom.msh"), os.path.join(self.dir, "rotor_mesh.msh")

    def slide(self, kind, files, n, cross, full=False, id_=20):
        """A slide entry named Slide; its marker is geometry/marker_<id_>.brep."""
        return {
            "name": "Slide",
            "kind": kind,
            "files": ["geometry/" + f for f in files],
            "marker": f"geometry/marker_{id_}.brep",
            "divisions": n,
            "cross_divisions": cross,
            "slide_mat_id": id_,
            "full": full,
        }

    def slide_job(self, volumes, moving, slides, periodic=None, surfaces=()):
        """Run a slide job: air from geometry/air.brep (fixed ID 10, moving 11), moving cell geometry/cell_1.brep."""
        sides = {"fixed": {"mat_id": 10, "name": "Air_fixed"}, "moving": {"mat_id": 11, "name": "Air_moving"}}
        air = {"sides": sides, "file": "geometry/air.brep", "size": 15.0}
        extra = {
            "rotor_file": self.files()[1],
            "moving": moving,
            "moving_cells": ["geometry/cell_1.brep"],
            "slides": slides,
        }
        if periodic:
            extra["periodic"] = periodic
        return self.run_job(volumes, surfaces, air=air, extra=extra)

    def motor_job(self, tooth=None, surfaces=(), rotor=40, start=0):
        """Case 17: stator ring 45..80 fixed, rotor (radius rotor) moving, both z 0..50, air cylinder r 100 from z -25
        to 75, slide cylinder r 42.5 in two halves from angle start, 72 divisions round and 10 up, slide edge at start.
        tooth: (z0, height, a0, a1) of a stator tooth 42.5..45 that touches the slide cylinder."""
        write_rings(self.geo("vol_1.brep"), (45, 80, 0, 50), *([(42.5, 45, *tooth)] if tooth else []))
        write_rings(self.geo("vol_2.brep"), (0, rotor, 0, 50))
        write_rings(self.geo("air.brep"), (0, 100, -25, 100))
        write_rings(self.geo("cell_1.brep"), (0, 42.5, -25, 100))
        for k, a in enumerate((start, start + 180), 1):
            write_revolved(self.geo(f"slide_20_{k}.brep"), (42.5, 0, -25), (42.5, 0, 75), a, a + 180)
        x, y = 42.5 * math.cos(math.radians(start)), 42.5 * math.sin(math.radians(start))
        write_line(self.geo("marker_20.brep"), (x, y, -25), (x, y, 75))
        vols = [self.vol(1, "Stator", "vol_1.brep", 10), self.vol(2, "Rotor", "vol_2.brep", 10)]
        slide = self.slide("rotational", ["slide_20_1.brep", "slide_20_2.brep"], 72, 10, True)
        return self.slide_job(vols, [2], [slide], surfaces=surfaces)

    def test_radial_slide_cylinder_matches(self):
        r = self.motor_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = (
            sorted(p for p in read_nodes(f) if abs(math.hypot(p[0], p[1]) - 42.5) < 1e-6) for f in self.files()
        )
        self.assertEqual(len(fixed), 72 * 11)
        self.assertEqual(fixed, moving)
        self.assertEqual(sorted({p[2] for p in fixed}), list(range(-25, 76, 10)))
        angles = sorted({round(math.degrees(math.atan2(p[1], p[0])), 6) % 360 for p in fixed})
        self.assertEqual(len(angles), 72)
        for got, want in zip(angles, range(0, 360, 5)):
            self.assertAlmostEqual(got, want, places=6)
        self.assertIn("MAT_ID      10  Air_fixed", r.stdout)
        self.assertIn("MAT_ID      11  Air_moving", r.stdout)
        self.assertIn("SLIDE_NDIV 72", r.stdout)
        self.assertIn(f"Wrote {self.files()[1]}", r.stdout)
        for path in self.files():  # each file numbers its nodes from 1
            tags = self.node_tags(path)
            self.assertEqual(tags, list(range(1, len(tags) + 1)), path)

    def node_tags(self, path):
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(path)
            return sorted(int(t) for t in gmsh.model.mesh.getNodes()[0])
        finally:
            gmsh.finalize()

    def cylinder_nodes(self, r=42.5):
        """The nodes on the slide cylinder in each file."""
        return [sorted(p for p in read_nodes(f) if abs(math.hypot(p[0], p[1]) - r) < 1e-6) for f in self.files()]

    def test_rotor_on_the_slide_cylinder_matches(self):
        """The rotor's outer face is part of the slide cylinder: its end circles cut each half into three bands."""
        r = self.motor_job(rotor=42.5)
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = self.cylinder_nodes()
        self.assertEqual(len(fixed), 72 * 11)
        self.assertEqual(fixed, moving)
        self.assertEqual(len({p[2] for p in fixed}), 11)
        self.assertEqual(len({round(math.degrees(math.atan2(p[1], p[0])), 6) % 360 for p in fixed}), 72)

    def test_excitation_surface_goes_to_the_file_of_its_body(self):
        write_revolved(self.geo("surf_1001_1.brep"), (45, 0, 50), (80, 0, 50), 0, 360)  # the stator's top face
        surface = {"smat_id": 1001, "name": "Terminal", "mat_id": 1, "files": ["geometry/surf_1001_1.brep"]}
        r = self.motor_job(surfaces=[surface])
        self.assertEqual(r.returncode, 0, r.stderr)
        found = []
        for path in self.files():
            gmsh.initialize()
            try:
                gmsh.option.setNumber("General.Terminal", 0)
                gmsh.open(path)
                found.append(gmsh.model.getPhysicalGroups(2))
                if found[-1]:
                    z = gmsh.model.mesh.getNodesForPhysicalGroup(2, 1001)[1][2::3]
                    self.assertTrue(len(z) and all(abs(v - 50) < 1e-9 for v in z))
            finally:
                gmsh.finalize()
        self.assertEqual(found, [[(2, 1001)], []])

    def test_tooth_on_the_slide_cylinder_keeps_the_grid(self):
        """A tooth face from 10° to 20° over the whole height splits a half along the motion, on the 5° grid."""
        r = self.motor_job(tooth=(-25, 100, 10, 20))
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = self.cylinder_nodes()
        self.assertEqual(len(fixed), 72 * 11)
        self.assertEqual(fixed, moving)
        angles = sorted({round(math.degrees(math.atan2(p[1], p[0])), 6) % 360 for p in fixed})
        for got, want in zip(angles, range(0, 360, 5)):
            self.assertAlmostEqual(got, want, places=6)

    def test_tooth_on_part_of_the_slide_cylinder_fails_cleanly(self):
        """A tooth face from 10° to 20° and z 0..50 is a hole in the half cylinder face: it cannot be structured."""
        r = self.motor_job(tooth=(0, 50, 10, 20))
        self.assertEqual(r.returncode, 1)
        last = r.stderr.strip().splitlines()[-1]
        self.assertTrue(
            last.startswith("ERROR: sliding interface Slide: slide_20_1.brep: a body lies on only part"), last
        )
        self.assertIn("must reach from edge to edge", last)

    def test_tooth_between_two_divisions_fails_cleanly(self):
        last = self.last_error(self.motor_job(tooth=(-25, 100, 12, 20)))
        self.assertIn("sliding interface Slide: slide_20_1.brep: the point at (41.571", last)
        self.assertIn("at 12° lies between two divisions along the motion", last)
        self.assertIn("(every 5°)", last)

    def test_rotor_seam_between_two_divisions_fails_cleanly(self):
        """The slide starts at 3°: the seam of the rotor's cylinder face at 0° cuts the slide cylinder off the grid."""
        last = self.last_error(self.motor_job(rotor=42.5, start=3))
        self.assertIn("at 0° lies between two divisions along the motion", last)
        self.assertIn("it may be a body edge or the seam of a round body face", last)
        self.assertIn("(every 5°), or change Divisions or the start angle", last)

    def test_rotor_on_the_slide_cylinder_with_its_seam_on_the_grid_matches(self):
        r = self.motor_job(rotor=42.5, start=-30)  # the seam at 0° lies on the 5° grid from -30°
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = self.cylinder_nodes()
        self.assertEqual(len(fixed), 72 * 11)
        self.assertEqual(fixed, moving)

    def last_error(self, r):
        self.assertEqual(r.returncode, 1, r.stderr)
        last = r.stderr.strip().splitlines()[-1]
        self.assertTrue(last.startswith("ERROR:"), last)
        return last

    def line_group(self, path, group):
        """(element count, node coordinates) of the dim-1 physical group in a mesh file; None if it has none."""
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(path)
            if (1, group) not in gmsh.model.getPhysicalGroups(1):
                return None
            count = 0
            for e in gmsh.model.getEntitiesForPhysicalGroup(1, group):
                count += sum(len(t) for t in gmsh.model.mesh.getElements(1, e)[1])
            c = gmsh.model.mesh.getNodesForPhysicalGroup(1, group)[1]
            return count, [tuple(round(x, 9) + 0.0 for x in c[i : i + 3]) for i in range(0, len(c), 3)]
        finally:
            gmsh.finalize()

    def test_rotor_file_has_slide_edge_at_start_angle(self):
        r = self.motor_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, rotor = self.files()
        count, nodes = self.line_group(rotor, 20)
        self.assertEqual(count, 10)
        self.assertEqual(sorted(nodes), [(42.5, 0, z) for z in range(-25, 76, 10)])
        self.assertIsNone(self.line_group(fixed, 20))

    def slide_triangles(self, path, r):
        """The faces of the tetrahedra in path that lie on the cylinder of radius r, each as a frozenset of
        (5° step, z) of its nodes."""
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(path)
            tags, coords = gmsh.model.mesh.getNodes()[:2]
            where = {int(t): coords[3 * k : 3 * k + 3] for k, t in enumerate(tags)}
            _, nodes = gmsh.model.mesh.getElementsByType(4)
        finally:
            gmsh.finalize()
        on = {t: (round(math.degrees(math.atan2(y, x)) / 5) % 72, round(z, 6)) for t, (x, y, z) in where.items()}
        on = {t: key for t, key in on.items() if abs(math.hypot(*where[t][:2]) - r) < 1e-6}
        found = set()
        for k in range(0, len(nodes), 4):
            tet = [int(n) for n in nodes[k : k + 4]]
            for skip in range(4):
                tri = [n for i, n in enumerate(tet) if i != skip]
                if all(n in on for n in tri):
                    found.add(frozenset(on[n] for n in tri))
        return found

    def test_slide_triangles_same_after_one_division(self):
        r = self.motor_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        tris = self.slide_triangles(self.files()[1], 42.5)
        self.assertEqual(len(tris), 72 * 10 * 2)
        turned = {frozenset(((k + 1) % 72, z) for k, z in tri) for tri in tris}
        self.assertEqual(turned, tris)

    def axial_job(self, rotor_z=0):
        """Case 19: rotor disc r 50 from z rotor_z, 10 high, moving; stator disc z 12..22 fixed; slide disc z 11 over
        the whole air r 80, 36 divisions round and 8 out."""
        write_rings(self.geo("vol_1.brep"), (0, 50, 12, 10))
        write_rings(self.geo("vol_2.brep"), (0, 50, rotor_z, 10))
        write_rings(self.geo("air.brep"), (0, 80, -10, 42))
        write_rings(self.geo("cell_1.brep"), (0, 80, -10, 21))
        for k, a in enumerate((0, 180), 1):
            write_revolved(self.geo(f"slide_20_{k}.brep"), (0, 0, 11), (80, 0, 11), a, a + 180)
        write_line(self.geo("marker_20.brep"), (0, 0, 11), (80, 0, 11))
        vols = [self.vol(1, "Stator", "vol_1.brep", 10), self.vol(2, "Rotor", "vol_2.brep", 10)]
        slide = self.slide("axial", ["slide_20_1.brep", "slide_20_2.brep"], 36, 8, True)
        return self.slide_job(vols, [2], [slide])

    def test_axial_gap_disc_reaching_axis(self):
        r = self.axial_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = (sorted(p for p in read_nodes(f) if abs(p[2] - 11) < 1e-9) for f in self.files())
        self.assertEqual(len(fixed), 36 * 8 + 1)
        self.assertEqual(fixed, moving)
        count, nodes = self.line_group(self.files()[1], 20)
        self.assertEqual(count, 8)
        self.assertEqual(sorted(nodes), [(x, 0, 11) for x in range(0, 81, 10)])

    def test_rotor_disc_on_the_axial_gap_plane_matches(self):
        """The rotor's top face lies on the slide disc: each half is a half disc r < 50 and a half ring around it."""
        r = self.axial_job(rotor_z=1)
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = (sorted(p for p in read_nodes(f) if abs(p[2] - 11) < 1e-9) for f in self.files())
        self.assertEqual(len(fixed), 36 * 8 + 1)
        self.assertEqual(fixed, moving)

    def linear_job(self, mover=(0, 0, 24, 80, 40, 16)):
        """Case 20: stator box below z 20 fixed, mover box (x, y, z, dx, dy, dz) moving, slide plane z 22 moving along
        x with 32 divisions and 8 across, the period is the 80 mm air box length."""
        write_box(self.geo("vol_1.brep"), 0, 0, 0, 80, 40, 20)
        write_box(self.geo("vol_2.brep"), *mover)
        write_box(self.geo("air.brep"), 0, 0, -5, 80, 40, 50)
        write_box(self.geo("cell_1.brep"), 0, 0, 22, 80, 40, 23)
        write_rect(self.geo("slide_20_1.brep"), 0, 0, 22, 80, 40)
        write_line(self.geo("marker_20.brep"), (0, 0, 22), (0, 40, 22))
        vols = [self.vol(1, "Stator", "vol_1.brep", 10), self.vol(2, "Mover", "vol_2.brep", 10)]
        period = {"kind": "translation", "vector": [80.0, 0.0, 0.0], "start": 0.0}
        return self.slide_job(vols, [2], [self.slide("linear", ["slide_20_1.brep"], 32, 8)], period)

    def test_mover_on_the_linear_plane_matches(self):
        """The mover's bottom face (y 10..30) lies on the slide plane: it cuts it into three bands across the motion."""
        r = self.linear_job(mover=(0, 10, 22, 80, 20, 18))
        self.assertEqual(r.returncode, 0, r.stderr)
        fixed, moving = (sorted(p for p in read_nodes(f) if abs(p[2] - 22) < 1e-9) for f in self.files())
        self.assertEqual(len(fixed), 33 * 9)
        self.assertEqual(fixed, moving)
        self.assertEqual(sorted({p[1] for p in fixed}), list(range(0, 41, 5)))

    def test_linear_3d_plane_and_period(self):
        r = self.linear_job()
        self.assertEqual(r.returncode, 0, r.stderr)
        planes = []
        for path in self.files():
            pts = read_nodes(path)
            planes.append(sorted(p for p in pts if abs(p[2] - 22) < 1e-9))
            self.assertEqual(len(planes[-1]), 33 * 9, path)
            left = sorted(p[1:] for p in pts if abs(p[0]) < 1e-9)
            right = sorted(p[1:] for p in pts if abs(p[0] - 80) < 1e-9)
            self.assertGreater(len(left), 9)
            self.assertEqual(left, right, path)
        self.assertEqual(planes[0], planes[1])
        self.assertEqual(self.line_group(self.files()[1], 20)[0], 8)
        self.assertIn("DXYZ 0.08 0 0", r.stdout)


def write_occ(path, make):
    """Write the OCC solids that make(occ) adds to path."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        make(gmsh.model.occ)
        gmsh.model.occ.synchronize()
        gmsh.write(path)
    finally:
        gmsh.finalize()


def write_fillet_box(path, dx, dy, dz, r):
    """A box dx x dy x dz about the origin with every edge filleted r."""

    def make(occ):
        box = occ.addBox(-dx / 2, -dy / 2, -dz / 2, dx, dy, dz)
        occ.synchronize()
        occ.fillet([box], sorted({abs(c) for _, c in gmsh.model.getEntities(1)}), [r])

    write_occ(path, make)


def write_slanted(path, make, c):
    """The solid make(occ) (its dimtags) less the half space x + z >= c: cut by a plane at 45 degrees to X."""

    def cut(occ):
        body = make(occ)
        big = occ.addBox(0, -100, -200, 200, 200, 400)  # x >= 0, turned to x + z >= 0 and moved to x + z >= c
        occ.rotate([(3, big)], 0, 0, 0, 0, 1, 0, -math.pi / 4)
        occ.translate([(3, big)], c, 0, 0)
        occ.cut(body, [(3, big)])

    write_occ(path, cut)


def layer_skin(name="Skin", mat_ids=(1,), depth=1.0, per_depth=2.0, layer=2.0, quads=True, along=None):
    """An entry of job["skin"] with parallel layers (quads), and its size along the surface unless along is None."""
    entry = dict(skin(name, mat_ids, depth, per_depth, layer), quads=quads)
    if along is not None:
        entry["along"] = along
    return entry


def mesher_module(name):
    """The mesher module name, imported as in the mesher process (its neighbours by bare name)."""
    with mock.patch.object(sys, "path", [os.path.dirname(MESHER)] + sys.path):
        return __import__(name)


def meshlayers_heights(*args):
    return mesher_module("meshlayers").heights(*args)


def add_wedge(occ, angle, side=10.0, height=6.0):
    """An extruded wedge with angle degrees of material at its sharp edge (the z axis), sides side, height high."""
    a = math.radians(angle)
    p = [occ.addPoint(0, 0, 0), occ.addPoint(side, 0, 0), occ.addPoint(side * math.cos(a), side * math.sin(a), 0)]
    s = occ.addPlaneSurface([occ.addCurveLoop([occ.addLine(p[k], p[(k + 1) % 3]) for k in range(3)])])
    return [t for d, t in occ.extrude([(2, s)], 0, 0, height) if d == 3][0]


def faces_of(group, keep):
    """The boundary faces of the 3D elements of a physical group of the open model with every node passing
    keep(point): (quads, triangles), as sorted node tags."""
    tags, coords = gmsh.model.mesh.getNodes()[:2]
    at = {int(t): coords[3 * k : 3 * k + 3] for k, t in enumerate(tags)}
    count = {}
    for e in gmsh.model.getEntitiesForPhysicalGroup(3, group):
        for typ, nodes in zip(*gmsh.model.mesh.getElements(3, e)[::2]):
            n, faces = FACES_3D[int(typ)]
            for k in range(0, len(nodes), n):
                for f in faces:
                    key = tuple(sorted(int(nodes[k + i]) for i in f))
                    count[key] = count.get(key, 0) + 1
    once = [f for f, c in count.items() if c == 1 and all(keep(at[t]) for t in f)]
    return [f for f in once if len(f) == 4], [f for f in once if len(f) == 3]


def assert_like_today(count, today, long=None):
    """count, the elements after a restart (or a section's re-mesh) without the size along the surface, against today
    (a separate run with along 0): within 2 %, as gmsh's second pass in one process may differ a little (1504 against
    1498, once, on a loaded machine); and, given long (the count with the long size), nearer today than long. Counts
    per element type (dicts) are compared type by type, then in total."""
    if isinstance(today, dict):
        assert set(count) == set(today), (count, today)
        for k in today:
            assert_like_today(count[k], today[k])
        count, today, long = sum(count.values()), sum(today.values()), long and sum(long.values())
    assert abs(count - today) <= 0.02 * today, (count, today)
    if long is not None:
        assert count > (today + long) / 2, (count, today, long)


def min_sicn(group):
    """The lowest minSICN of the 3D elements of a physical group of the open model."""
    tags = [t for e in gmsh.model.getEntitiesForPhysicalGroup(3, group) for t in gmsh.model.mesh.getElements(3, e)[1]]
    return min(float(gmsh.model.mesh.getElementQualities(t, "minSICN").min()) for t in tags if len(t))


class LayerTest(unittest.TestCase):
    """3D parallel layers in ordinary Studies: a Skin Layer with "quads" in 3D (meshlayers.apply_layers). The helpers are
    MesherTest's."""

    setUp, tearDown, geo, run_job, open_msh, vol = (
        MesherTest.setUp,
        MesherTest.tearDown,
        MesherTest.geo,
        MesherTest.run_job,
        MesherTest.open_msh,
        MesherTest.vol,
    )
    element_counts, bar_nodes, air_min_sicn = MesherTest.element_counts, MesherTest.bar_nodes, MesherTest.air_min_sicn

    BOX = (-20, -20, -20, 40, 40, 40)

    def node_hash(self):
        rows = sorted(tuple(round(float(x), 6) + 0.0 for x in p) for p in self.bar_nodes())
        return hashlib.sha256(repr(rows).encode()).hexdigest()

    def test_graded_skin_unchanged_by_stage5(self):
        # SW-01's busbar 10 x 4 x 100 at size 4 as an ordinary body, Skin Layer 1 kHz in copper (LayerDepth 3, no
        # quads), in its 30 mm Padding Box: its node coordinates as at 517d7f7, before Stage 5's mesher
        write_box(self.geo("vol_1.brep"), -5, -2, 0, 10, 4, 100)
        write_box(self.geo("air.brep"), -35, -32, -30, 70, 64, 160)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 4.0}
        depth = 1000 * math.sqrt(2 / (2 * math.pi * 1000 * 4e-7 * math.pi * 5.8e7))
        extra = {"skin": [skin(depth=depth, layer=3.0)]}
        r = self.run_job([self.vol(1, "Busbar", "vol_1.brep", size=4.0)], air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.open_msh()
        self.assertEqual(self.node_hash(), "62ae2a383b9e0c1cd5e6733a0f15b228fa3a68d0ea8937e9037e1e8f64842988")

    def layered(
        self, make, name="Copper", size=2.0, box=BOX, air_size=4.0, skins=None, volumes=(), open_=True, patch=None
    ):
        """The body make(occ) (MAT_ID 1) in the air box at air_size (MAT_ID 2), with skins (default: one Skin Layer
        with prism layers on it, δ 1, 2 per depth, LayerDepth 2); patch: as run_job's. Returns the run, the mesh open
        if open_; meshlayers prints what it built (EMS_LAYER_DEBUG)."""
        write_occ(self.geo("vol_1.brep"), make)
        write_box(self.geo("air.brep"), *box)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": air_size}
        extra = {"skin": list(skins or [layer_skin()])}
        with mock.patch.dict(os.environ, {"EMS_LAYER_DEBUG": "1"}):
            vols = [self.vol(1, name, "vol_1.brep", size=size), *volumes]
            r = self.run_job(vols, air=air, extra=extra, patch=patch)
        self.assertEqual(r.returncode, 0, r.stderr)
        if open_:
            self.open_msh()
        return r

    def built(self, r):
        """[(prisms, tets)] that meshlayers built, per volume, from its debug lines "LAYERS <volume> prisms <p> tets
        <t>"."""
        return [
            tuple(int(x) for x in line.split()[3::2]) for line in r.stderr.splitlines() if line.startswith("LAYERS")
        ]

    def shared_triangles(self):
        """The triangles that the prisms of MAT_ID 1 share with the tetrahedra of the air (MAT_ID 2)."""

        def triangles(group, typ, faces):
            n = FACES_3D[typ][0]
            out = set()
            for e in gmsh.model.getEntitiesForPhysicalGroup(3, group):
                _, nodes = gmsh.model.mesh.getElementsByType(typ, e)
                for k in range(0, len(nodes), n):
                    out |= {tuple(sorted(int(nodes[k + i]) for i in f)) for f in faces}
            return out

        return triangles(1, 6, FACES_3D[6][1][:2]) & triangles(2, 4, FACES_3D[4][1])

    def test_layered_sphere_in_air(self):
        def sphere(occ):
            occ.addSphere(0, 0, 0, 5)

        self.layered(sphere, name="Sphere", skins=[layer_skin(quads=False)], open_=False)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.dir, "pre_geom.msh"))
            graded = self.air_min_sicn()  # 0.053: a sliver on the sphere, with or without layers
        finally:
            gmsh.finalize()
        r = self.layered(sphere, name="Sphere")
        counts = self.element_counts(1)
        self.assertEqual(set(counts), {"Prism 6", "Tetrahedron 4"})
        self.assertEqual(counts["Prism 6"], 3 * len(self.shared_triangles()))
        self.assertEqual(self.built(r), [(counts["Prism 6"], counts["Tetrahedron 4"])])
        self.assertEqual(inner_free_faces(self.BOX), [])
        self.assertGreater(self.air_min_sicn(), 0.9 * graded)
        self.assertIn("Parallel layers Sphere", r.stdout)

    def test_layered_sphere_grows_by_the_skin_ratio(self):
        # δ 1, 2 per depth, LayerDepth 2: equal steps (ratio 1) make 4 rows of prisms, 1.2 makes 3 (sums 0.5, 1.1,
        # 1.82 | 2.68: 1.82 is nearer 2)
        with mock.patch.object(sys, "path", [os.path.dirname(MESHER)] + sys.path):
            import meshlayers  # a mesher module: it imports its neighbours by bare name

        rows = len(meshlayers.heights(1.0, 2.0, 2.0, 1.0))
        self.assertEqual((rows, len(meshlayers.heights(1.0, 2.0, 2.0, 1.2))), (4, 3))
        r = self.layered(lambda occ: occ.addSphere(0, 0, 0, 5), name="Sphere", skins=[dict(layer_skin(), ratio=1.0)])
        counts = self.element_counts(1)
        self.assertEqual(counts["Prism 6"], rows * len(self.shared_triangles()))
        self.assertEqual(self.built(r), [(counts["Prism 6"], counts["Tetrahedron 4"])])

    def test_layered_sphere_without_air(self):
        # no Air Region: the sphere's face is the edge of the model, and its surface all the same
        write_occ(self.geo("vol_1.brep"), lambda occ: occ.addSphere(0, 0, 0, 5))
        r = self.run_job([self.vol(1, "Sphere", "vol_1.brep", size=2.0)], extra={"skin": [layer_skin()]})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("has no face shared", r.stderr)
        self.assertIn("Parallel layers Sphere", r.stdout)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Prism 6", "Tetrahedron 4"})

    def test_layered_sets_delaunay(self):
        write_occ(self.geo("vol_1.brep"), lambda occ: occ.addSphere(0, 0, 0, 3))
        write_box(self.geo("air.brep"), *self.BOX)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 4.0}
        extra = {"skin": [layer_skin()]}
        options = {"Mesh.Algorithm3D": 10}
        r = self.run_job([self.vol(1, "Ball", "vol_1.brep", size=2.0)], options=options, air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(
            "NOTE: Skin Layer: the 3D algorithm is set to Delaunay so the mesh can meet the parallel layers", r.stderr
        )
        self.assertIn("Parallel layers Ball", r.stdout)

    def test_layered_disc_gets_layers(self):
        def disc(occ):
            occ.addCylinder(0, 0, -1.5, 0, 0, 3, 6)

        # 3 thick: layers 1.0 deep (δ 0.5), as the cornered bodies below (2.0 would be deeper than half of it)
        self.assert_layered(self.layered(disc, name="Disc", skins=[layer_skin(**self.CORNERED_SKIN)]))

    def test_layered_fold_falls_back(self):
        # Task 1's thin strip, 5 thick: a 3 δ layer is deeper than half of it and folds (2 δ is valid: r 2.4 > 2)
        write_fillet_box(self.geo("strip.brep"), 20, 8, 5, 2.4)
        r = self.layered(
            lambda occ: occ.importShapes(self.geo("strip.brep")), name="Strip", skins=[layer_skin(layer=3.0)]
        )
        fold = "Skin Layer Skin: MAT_ID 1: the parallel layers would fold (the layer is too deep for its shape); graded"
        core = "Skin Layer Skin: MAT_ID 1: gmsh could not fill the core inside the parallel layers ("
        self.assertTrue(fold in r.stderr or core in r.stderr, r.stderr)
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})
        self.assertNotIn("Parallel layers", r.stdout)

    # meshlayers' directions raises an error that is no LayerFailed once (a gmsh error, a failed solve)
    DIRECTIONS_FAIL_ONCE = "import meshlayers; exec(%r)" % (
        "real = meshlayers.directions\n"
        "def directions(*args):\n"
        "    meshlayers.directions = real\n"
        "    raise RuntimeError('test')\n"
        "meshlayers.directions = directions\n"
    )

    def test_layered_directions_error_falls_back(self):
        r = self.layered(lambda occ: occ.addSphere(0, 0, 0, 5), name="Sphere", patch=self.DIRECTIONS_FAIL_ONCE)
        self.assertIn(
            "NOTE: Skin Layer Skin: MAT_ID 1: the directions of the parallel layers could not be worked out (test);"
            " graded tetrahedra instead",
            r.stderr,
        )
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})

    # meshlayers' _check raises an error that is no LayerFailed, each time it runs
    CHECK_FAILS = "import meshlayers; exec(%r)" % (
        "def _check(*args):\n    raise RuntimeError('test')\nmeshlayers._check = _check\n"
    )

    def test_layered_check_error_falls_back(self):
        r = self.layered(lambda occ: occ.addSphere(0, 0, 0, 5), name="Sphere", patch=self.CHECK_FAILS)
        self.assertEqual(r.stderr.count("NOTE: Skin Layer Skin: MAT_ID 1"), 1, r.stderr)
        self.assertIn(
            "NOTE: Skin Layer Skin: MAT_ID 1: its surface could not be checked (test); graded tetrahedra instead of"
            " parallel layers",
            r.stderr,
        )
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})
        self.assertEqual(inner_free_faces(self.BOX), [])

    # meshlayers' build raises an error that is no LayerFailed once
    BUILD_FAILS_ONCE = "import meshlayers; exec(%r)" % (
        "real = meshlayers.build\n"
        "def build(*args, **kw):\n"
        "    meshlayers.build = real\n"
        "    raise IndexError('test')\n"
        "meshlayers.build = build\n"
    )

    def test_layered_build_error_falls_back(self):
        r = self.layered(lambda occ: occ.addSphere(0, 0, 0, 5), name="Sphere", patch=self.BUILD_FAILS_ONCE)
        self.assertIn(
            "NOTE: Skin Layer Skin: MAT_ID 1: the parallel layers could not be built (test); graded tetrahedra instead",
            r.stderr,
        )
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})
        self.assertEqual(inner_free_faces(self.BOX), [])

    WIRE_BOX = (-5, -5, -5, 10, 10, 10)
    WIRE_SKIN = {"depth": 0.3, "per_depth": 2.0, "layer": 2.0}

    def test_layered_wire_through_box(self):
        skins = [layer_skin(**self.WIRE_SKIN)]
        self.layered(lambda occ: occ.addCylinder(-5, 0, 0, 10, 0, 0, 1), "Wire", 0.5, self.WIRE_BOX, 1.5, skins)
        self.assertGreater(self.element_counts(1)["Prism 6"], 0)
        self.assertEqual(inner_free_faces(self.WIRE_BOX), [])
        for x in (-5, 5):
            quads, tris = faces_of(1, lambda p: abs(p[0] - x) < 1e-9)
            self.assertGreater(len(quads), 0, x)
            self.assertGreater(len(tris), 0, x)

    def test_layered_wire_across_period_falls_back(self):
        # the wire's ends on the two periodic boundaries x = -5 and x = 5: gmsh copies one end's mesh to the other,
        # which two caps made on their own would not match, so no layers there (note N7)
        write_occ(self.geo("vol_1.brep"), lambda occ: occ.addCylinder(-5, 0, 0, 10, 0, 0, 1))
        write_box(self.geo("air.brep"), *self.WIRE_BOX)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 1.5}
        extra = {
            "skin": [layer_skin(**self.WIRE_SKIN)],
            "periodic": {"kind": "translation", "vector": [10.0, 0.0, 0.0], "start": -5.0},
        }
        r = self.run_job([self.vol(1, "Wire", "vol_1.brep", size=0.5)], air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(
            "NOTE: Skin Layer Skin: MAT_ID 1 is cut by a periodic boundary; graded tetrahedra instead of parallel layers",
            r.stderr,
        )
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})
        self.assertNotIn("Parallel layers", r.stdout)

    def test_layered_wire_across_period_restarts_with_along(self):
        # test_layered_wire_across_period_falls_back with a size along the surface: the volume passes the checks before
        # the periodic setup, then gets no layers, so the job is meshed again without the long size
        write_occ(self.geo("vol_1.brep"), lambda occ: occ.addCylinder(-5, 0, 0, 10, 0, 0, 1))
        write_box(self.geo("air.brep"), *self.WIRE_BOX)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 1.5}

        def counts(along):
            extra = {
                "skin": [layer_skin(**self.WIRE_SKIN, along=along)],
                "periodic": {"kind": "translation", "vector": [10.0, 0.0, 0.0], "start": -5.0},
            }
            r = self.run_job([self.vol(1, "Wire", "vol_1.brep", size=0.5)], air=air, extra=extra)
            self.assertEqual(r.returncode, 0, r.stderr)
            cells = group_cells(os.path.join(self.dir, "pre_geom.msh"), 1)
            out = {}  # elements per node count: the counts per type
            for c in cells:
                out[len(c)] = out.get(len(c), 0) + 1
            return r, out

        _, today = counts(0)
        r, found = counts(0.45)  # 3 x the first layer height 0.15
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
        self.assertIn("is cut by a periodic boundary", r.stderr)
        assert_like_today(found, today)  # no long count: the wire always falls back

    def test_along_ignored_with_two_skins_on_one_body_3d(self):
        def sphere(occ):
            occ.addSphere(0, 0, 0, 5)

        second = layer_skin(name="Skin2")
        self.layered(sphere, name="Sphere", skins=[layer_skin(), second], open_=False)
        today = group_cells(os.path.join(self.dir, "pre_geom.msh"), 1)
        r = self.layered(sphere, name="Sphere", skins=[layer_skin(along=2.0), second], open_=False)
        self.assertNotIn("meshed again", r.stderr)
        self.assertEqual(group_cells(os.path.join(self.dir, "pre_geom.msh"), 1), today)

    def test_layered_thin_wire_falls_back(self):
        # a 2 δ layer deeper than the wire's radius: no folded prisms, the cut ends shown again and meshed by gmsh
        skins = [layer_skin(depth=0.6, per_depth=2.0, layer=2.0)]
        r = self.layered(lambda occ: occ.addCylinder(-5, 0, 0, 10, 0, 0, 1), "Wire", 0.5, self.WIRE_BOX, 1.5, skins)
        self.assertIn("Skin Layer Skin: MAT_ID 1: the parallel layers would fold", r.stderr)
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})
        self.assertEqual(inner_free_faces(self.WIRE_BOX), [])
        self.assertNotIn("Parallel layers", r.stdout)

    def test_layered_wire_end_against_terminal(self):
        # the wire's end at x = 3 against a copper block (a conductor with a graded skin of its own): a cut
        box = (-5, -10, -10, 20, 20, 20)
        write_box(self.geo("vol_3.brep"), 3, -2, -2, 4, 4, 4)
        block = self.vol(3, "Terminal", "vol_3.brep", size=1.0)
        skins = [layer_skin(**self.WIRE_SKIN), skin("Terminal", (3,), 1.0, 2.0, 2.0)]
        self.layered(lambda occ: occ.addCylinder(-5, 0, 0, 8, 0, 0, 1), "Wire", 0.5, box, 2.0, skins, [block])
        self.assertGreater(self.element_counts(1)["Prism 6"], 0)
        self.assertEqual(set(self.element_counts(3)), {"Tetrahedron 4", "Pyramid 5"})
        self.assertEqual(inner_free_faces(box), [])

    def test_layered_two_solids_one_mat_id(self):
        def spheres(occ):
            occ.addSphere(-5, 0, 0, 3)
            occ.addSphere(5, 0, 0, 3)

        r = self.layered(spheres, name="Pair")
        counts = self.element_counts(1)
        self.assertEqual(set(counts), {"Prism 6", "Tetrahedron 4"})
        self.assertEqual(counts["Prism 6"], 3 * len(self.shared_triangles()))
        self.assertEqual(len(self.built(r)), 2)
        self.assertEqual(r.stdout.count("Parallel layers"), 1)

    def test_layered_slanted_cut(self):
        # the wire's end on the air box's face cut at 45 degrees: the lateral face meets it 45 degrees off square, and
        # the layers fold there, so the cut must be within CUT_DEG of square (spec 6)
        box = (-5, -5, -5, 20, 10, 10)
        write_slanted(self.geo("air.brep"), lambda occ: [(3, occ.addBox(*box))], 5)
        write_slanted(self.geo("vol_1.brep"), lambda occ: [(3, occ.addCylinder(-5, 0, 0, 20, 0, 0, 1))], 5)
        air = {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 1.5}
        extra = {"skin": [layer_skin(**self.WIRE_SKIN)]}
        r = self.run_job([self.vol(1, "Wire", "vol_1.brep", size=0.5)], air=air, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        what = mesher_module("layerrules").REASONS["cut"]
        self.assertIn(f"Skin Layer Skin: MAT_ID 1 {what}; graded tetrahedra instead of parallel layers", r.stderr)
        self.open_msh()
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})

    # ---- cornered bodies (parallel layers): the layer 1.0 deep in all (δ 0.5, 2 per depth, LayerDepth 2), so the
    # mesher's surface triangles are about four to its depth

    CORNERED_SKIN = {"depth": 0.5}
    FOLD_OR_CORE = (
        "Skin Layer Skin: MAT_ID 1: the parallel layers would fold",
        "Skin Layer Skin: MAT_ID 1: gmsh could not fill the core inside the parallel layers (",
    )

    def assert_layered(self, r, box=BOX):
        """MAT_ID 1 has prisms (a row per layer on each triangle it shares with the air) and tetrahedra, as built."""
        counts = self.element_counts(1)
        self.assertEqual(set(counts), {"Prism 6", "Tetrahedron 4"})
        rows = len(meshlayers_heights(0.5, 2.0, 2.0))
        self.assertEqual(counts["Prism 6"], rows * len(self.shared_triangles()))
        self.assertEqual(inner_free_faces(box), [])
        self.assertEqual(self.built(r), [(counts["Prism 6"], counts["Tetrahedron 4"])])

    def test_layered_box_in_air(self):
        r = self.layered(
            lambda occ: occ.addBox(-10, -5, -3, 20, 10, 6), name="Bar", size=1.0, skins=[layer_skin(depth=0.5)]
        )
        self.assert_layered(r)

    def test_layered_core_has_no_flat_tetrahedra(self):
        # a 19 x 10 x 6 bar at size 2.5 with 2 mm of layers: its core's Delaunay tetrahedra had one of minSICN 0.035
        # against the inner image of a side face, by chance (a 20 long bar had none). With Netgen's optimizer on the
        # core the worst element of the bar is a prism (0.141), and the worst tetrahedron 0.219.
        box = (-30, -30, -30, 80, 70, 66)
        r = self.layered(lambda occ: occ.addBox(0, 0, 0, 19, 10, 6), name="Bar", size=2.5, box=box, air_size=8.0)
        counts = self.element_counts(1)
        self.assertEqual(self.built(r), [(counts["Prism 6"], counts["Tetrahedron 4"])])
        self.assertEqual(inner_free_faces(box), [])
        self.assertGreater(min_sicn(1), 0.1)

    def test_layered_lblock_in_air(self):
        def lblock(occ):
            occ.cut([(3, occ.addBox(-10, -10, -3, 20, 20, 6))], [(3, occ.addBox(-2, -2, -4, 20, 20, 8))])

        r = self.layered(lblock, name="Block", size=1.0, skins=[layer_skin(depth=0.5)])
        self.assert_layered(r)

    def test_layered_cone_rod_in_air(self):
        # a rod R 3 with a cone tip of 120 degrees: the apex's layers are blended (meshlayers._blend_face)
        def rod(occ):
            tip = 3 / math.tan(math.radians(60))
            occ.fuse([(3, occ.addCylinder(0, 0, -8, 0, 0, 12, 3))], [(3, occ.addCone(0, 0, 4, 0, 0, tip, 3, 0))])

        r = self.layered(rod, name="Rod", size=1.0, skins=[layer_skin(depth=0.5)])
        self.assert_layered(r)

    def test_layered_two_boxes_touching(self):
        # Bar (MAT_ID 1) and a second box (MAT_ID 3) sharing the face y = 5, both with layers: it is real for both
        write_box(self.geo("vol_3.brep"), -10, 5, -3, 20, 10, 6)
        second = self.vol(3, "Bar2", "vol_3.brep", size=1.0)
        skins = [layer_skin(mat_ids=(1, 3), depth=0.5)]
        r = self.layered(lambda occ: occ.addBox(-10, -5, -3, 20, 10, 6), "Bar", 1.0, skins=skins, volumes=[second])
        for m in (1, 3):
            self.assertEqual(set(self.element_counts(m)), {"Prism 6", "Tetrahedron 4"}, m)
        self.assertEqual(inner_free_faces(self.BOX), [])
        self.assertEqual(len(self.built(r)), 2)

    def test_layered_bar_standing_on_a_plate(self):
        # a bar (MAT_ID 3) standing on a plate (MAT_ID 1), its foot 2 inside two edges of the plate's top, both with
        # layers: the foot is real for both, and in the plane of the plate's top the curves around it are no edges
        write_box(self.geo("vol_3.brep"), -13, -13, 0, 10, 10, 8)
        bar = self.vol(3, "Bar", "vol_3.brep", size=1.0)
        skins = [layer_skin(mat_ids=(1, 3), depth=0.5)]
        r = self.layered(lambda occ: occ.addBox(-15, -15, -6, 30, 30, 6), "Plate", 1.0, skins=skins, volumes=[bar])
        self.assertNotIn("graded tetrahedra instead", r.stderr)
        for m in (1, 3):
            self.assertEqual(set(self.element_counts(m)), {"Prism 6", "Tetrahedron 4"}, m)
        self.assertEqual(inner_free_faces(self.BOX), [])
        self.assertEqual(len(self.built(r)), 2)

    def test_layered_box_on_the_boundary(self):
        # test_layered_box_in_air's box with its face x = -10 on the air box's face: that face is a cut
        box = (-10, -20, -20, 30, 40, 40)
        r = self.layered(lambda occ: occ.addBox(-10, -5, -3, 20, 10, 6), "Bar", 1.0, box, skins=[layer_skin(depth=0.5)])
        self.assertEqual(set(self.element_counts(1)), {"Prism 6", "Tetrahedron 4"})
        self.assertEqual(inner_free_faces(box), [])
        self.assertEqual(len(self.built(r)), 1)
        quads, tris = faces_of(1, lambda p: abs(p[0] + 10) < 1e-9)
        self.assertGreater(len(quads), 0)
        self.assertGreater(len(tris), 0)

    def assert_layered_on_cuts(self, r, box, planes):
        """MAT_ID 1 has prisms and tetrahedra, as built; the mesh is conformal with no node left unused (gmsh's nodes on
        the edges between two cuts replaced by the layers'); each cut (axis, value) of planes has quads and triangles."""
        self.assertEqual(set(self.element_counts(1)), {"Prism 6", "Tetrahedron 4"})
        self.assertEqual(len(self.built(r)), 1)
        self.assertEqual(inner_free_faces(box), [])
        self.assertEqual(unused_nodes(), [])
        for axis, value in planes:
            quads, tris = faces_of(1, lambda p: abs(p[axis] - value) < 1e-9)
            self.assertGreater(len(quads), 0, axis)
            self.assertGreater(len(tris), 0, axis)

    def test_layered_quarter_rod_on_two_boundaries(self):
        # a rod R 3 cut to x, y >= 0 on the air box's faces x = 0 and y = 0: its two cuts meet on the axis
        def quarter(occ):
            rod = occ.addCylinder(0, 0, -6, 0, 0, 12, 3)
            occ.intersect([(3, rod)], [(3, occ.addBox(0, 0, -10, 10, 10, 20))])

        box = (0, 0, -10, 10, 10, 20)
        r = self.layered(quarter, "Rod", 1.0, box, skins=[layer_skin(depth=0.5)])
        self.assertNotIn("graded tetrahedra instead", r.stderr)
        self.assert_layered_on_cuts(r, box, ((0, 0), (1, 0)))

    def test_layered_quarter_rod_fold_falls_back(self):
        # test_layered_quarter_rod_on_two_boundaries with layers 3 deep (δ 1.5) in the rod R 3: they fold, or the core
        # cannot be filled, and the body with two meeting cuts gets graded tetrahedra, conformal and with no node unused
        def quarter(occ):
            rod = occ.addCylinder(0, 0, -6, 0, 0, 12, 3)
            occ.intersect([(3, rod)], [(3, occ.addBox(0, 0, -10, 10, 10, 20))])

        box = (0, 0, -10, 10, 10, 20)
        r = self.layered(quarter, "Rod", 1.0, box, skins=[layer_skin(depth=1.5)])
        self.assertTrue(any(text in r.stderr for text in self.FOLD_OR_CORE), r.stderr)
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})
        self.assertEqual(inner_free_faces(box), [])
        self.assertEqual(unused_nodes(), [])

    def test_layered_eighth_box(self):
        # a box in the corner of the air box: its three cuts x, y, z = 0 meet at the origin, where no real face is
        box = (0, 0, 0, 20, 15, 13)
        r = self.layered(lambda occ: occ.addBox(0, 0, 0, 10, 5, 3), "Bar", 1.0, box, skins=[layer_skin(depth=0.5)])
        self.assertNotIn("graded tetrahedra instead", r.stderr)
        self.assert_layered_on_cuts(r, box, ((0, 0), (1, 0), (2, 0)))

    def test_layered_half_bar_with_terminal_is_refused(self):
        # a half bar on the air box's face y = 0 with a terminal block at its end x = 10, also on y = 0: the edge where
        # its two cuts meet is the terminal's too
        box = (-20, 0, -20, 40, 20, 40)
        write_box(self.geo("vol_3.brep"), 10, 0, -4, 4, 7, 8)
        block = self.vol(3, "Terminal", "vol_3.brep", size=1.0)
        skins = [layer_skin(depth=0.5), skin("Terminal", (3,), 1.0, 2.0, 2.0)]
        r = self.layered(lambda occ: occ.addBox(-10, 0, -3, 20, 5, 6), "Bar", 1.0, box, skins=skins, volumes=[block])
        what = mesher_module("layerrules").REASONS["shared"]
        self.assertIn(f"Skin Layer Skin: MAT_ID 1 {what}; graded tetrahedra instead of parallel layers", r.stderr)
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})
        self.assertEqual(inner_free_faces(box), [])

    def test_layered_thin_plate_falls_back(self):
        # a plate 2 thick under layers 3 deep (δ 1.5, LayerDepth 2): they fold, or the core cannot be filled
        r = self.layered(
            lambda occ: occ.addBox(-10, -5, -1, 20, 10, 2), name="Plate", size=1.0, skins=[layer_skin(depth=1.5)]
        )
        self.assertTrue(any(text in r.stderr for text in self.FOLD_OR_CORE), r.stderr)
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})

    def test_layered_wedge_falls_back(self):
        r = self.layered(lambda occ: add_wedge(occ, 25), name="Wedge", size=1.0, skins=[layer_skin(depth=0.5)])
        self.assertIn("Skin Layer Skin: MAT_ID 1 " + mesher_module("layerrules").REASONS["sharp"], r.stderr)
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})

    def test_layered_slot_falls_back(self):
        # a slot 2 wide and 3 deep across the block's top: its corners fold at this depth (no rule refuses it)
        def slotted(occ):
            occ.cut([(3, occ.addBox(-10, -5, -3, 20, 10, 6))], [(3, occ.addBox(-1, -6, 0, 2, 12, 4))])

        r = self.layered(slotted, name="Block", size=1.0, skins=[layer_skin(depth=0.5)])
        self.assertTrue(any(text in r.stderr for text in self.FOLD_OR_CORE), r.stderr)
        self.assertEqual(set(self.element_counts(1)), {"Tetrahedron 4"})

    # ---- the size along the surface ("along" on a Skin Layer with parallel layers): long, flat prisms (3D)

    ALONG_NOTE = (
        "NOTE: Skin Layer Skin: MAT_ID 1 got no clean layers with the size along the surface; meshed again without it"
    )
    # meshlayers' build fails once, as on a fold: _layer_add shows the volume again for gmsh's graded tetrahedra
    FOLD_ONCE = "import meshlayers; exec(%r)" % (
        "real = meshlayers.build\n"
        "def build(*args):\n"
        "    meshlayers.build = real\n"
        "    raise meshlayers.LayerFailed('fold', 'test')\n"
        "meshlayers.build = build\n"
    )

    def along_layered(self, make, along, skin_=None, patch=None, **kw):
        """layered(make, **kw) with one Skin Layer with parallel layers (layer_skin(**skin_)) given along, the mesh closed
        again. Returns (the run, MAT_ID 1's element counts, their lowest minSICN, the prism rows: its prisms per
        triangle shared with the air, 0 without prisms)."""
        r = self.layered(make, skins=[layer_skin(along=along, **(skin_ or {}))], open_=False, patch=patch, **kw)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.dir, "pre_geom.msh"))
            counts = self.element_counts(1)
            shared = len(self.shared_triangles())
            return r, counts, min_sicn(1), counts.get("Prism 6", 0) / shared if shared else 0
        finally:
            gmsh.finalize()

    def test_along_sphere_fewer_elements_same_layers(self):
        # the spike's sphere R 10 (size 4), δ 1, 2/δ, 3 δ deep: 80 821 elements today, 4 743 at 2 mm along the surface
        def sphere(occ):
            occ.addSphere(0, 0, 0, 10)

        _, today, today_worst, rows = self.along_layered(sphere, 0, {"layer": 3.0}, name="Sphere", size=4.0)
        r, counts, worst, along_rows = self.along_layered(sphere, 2.0, {"layer": 3.0}, name="Sphere", size=4.0)
        numbers = (today, today_worst, counts, worst)
        self.assertNotIn("meshed again", r.stderr)
        self.assertIn("Parallel layers Sphere", r.stdout)
        self.assertGreater(rows, 0)
        self.assertEqual(along_rows, rows, numbers)  # the same number of layers
        self.assertLess(counts["Prism 6"], today["Prism 6"], numbers)  # fewer prisms in each
        self.assertLess(sum(counts.values()), 0.2 * sum(today.values()), numbers)
        self.assertGreater(worst, 0, numbers)

    def test_along_box_fewer_elements_same_layers(self):
        # test_layered_box_in_air's box at 3 x the first layer height along the surface (δ 0.5, 2 per depth: 0.25)
        def box(occ):
            occ.addBox(-10, -5, -3, 20, 10, 6)

        skin_ = {"depth": 0.5}
        _, today, _, rows = self.along_layered(box, 0, skin_, name="Bar", size=1.0)
        r, counts, worst, along_rows = self.along_layered(box, 0.75, skin_, name="Bar", size=1.0)
        numbers = (today, counts, worst, r.stderr.count(self.ALONG_NOTE))
        self.assertGreater(rows, 0)
        self.assertGreater(counts.get("Prism 6", 0), 0, numbers)
        if self.ALONG_NOTE in r.stderr:  # restarted without the size along the surface: today's layers
            self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
            assert_like_today(counts, today)
        else:
            self.assertEqual(along_rows, rows, numbers)  # the same number of layers
            self.assertLess(sum(counts.values()), sum(today.values()), numbers)
            self.assertGreater(worst, 0, numbers)

    def test_along_missing_is_today_3d(self):
        # no "along", and one not above the first layer height 0.5: the cells of today's mesh
        def sphere(occ):
            occ.addSphere(0, 0, 0, 5)

        self.layered(sphere, name="Sphere", open_=False)
        today = group_cells(os.path.join(self.dir, "pre_geom.msh"), 1)
        r = self.layered(sphere, name="Sphere", skins=[layer_skin(along=0.5)], open_=False)
        self.assertEqual(group_cells(os.path.join(self.dir, "pre_geom.msh"), 1), today)
        self.assertNotIn("meshed again", r.stderr)

    def test_along_ignored_on_sharp_wedge(self):
        # a wedge of 25 degrees has an edge too sharp for the layers: none, and its graded tetrahedra keep today's sizes
        def block(occ):
            add_wedge(occ, 25)

        self.along_layered(block, 0, name="Block")
        today = group_cells(os.path.join(self.dir, "pre_geom.msh"), 1)
        r, counts, _, _ = self.along_layered(block, 2.0, name="Block")
        self.assertIn("Skin Layer Skin: MAT_ID 1 " + mesher_module("layerrules").REASONS["sharp"], r.stderr)
        self.assertNotIn("meshed again", r.stderr)
        self.assertEqual(set(counts), {"Tetrahedron 4"})
        self.assertEqual(group_cells(os.path.join(self.dir, "pre_geom.msh"), 1), today)

    def test_along_wire_cut_by_the_model_boundary(self):
        # a wire R 5 along x through the air box, cut flat by its faces x = -10 and 10: prism layers, rows on the cuts
        box = (-10, -10, -10, 20, 20, 20)
        skins = [layer_skin(layer=3.0, along=2.0)]
        r = self.layered(lambda occ: occ.addCylinder(-10, 0, 0, 20, 0, 0, 5), "Wire", 2.0, box, 3.0, skins)
        self.assertNotIn("meshed again", r.stderr)
        self.assertNotIn("graded tetrahedra instead", r.stderr)
        self.assertGreater(self.element_counts(1)["Prism 6"], 0)
        self.assertGreater(min_sicn(1), 0)
        self.assertEqual(inner_free_faces(box), [])
        for x in (-10, 10):
            quads, _ = faces_of(1, lambda p: abs(p[0] - x) < 1e-9)
            self.assertGreater(len(quads), 0, x)

    def test_along_restart_when_the_prisms_fold(self):
        # the prisms fold on the first pass: graded tetrahedra with the long size is no clean layer, so the job is
        # meshed again without it, and gets today's prism layers
        def sphere(occ):
            occ.addSphere(0, 0, 0, 5)

        _, today, _, _ = self.along_layered(sphere, 0, name="Sphere")
        _, long, _, _ = self.along_layered(sphere, 2.0, name="Sphere")
        r, counts, worst, _ = self.along_layered(sphere, 2.0, name="Sphere", patch=self.FOLD_ONCE)
        self.assertIn("Skin Layer Skin: MAT_ID 1: the parallel layers would fold", r.stderr)
        self.assertEqual(r.stderr.count(self.ALONG_NOTE), 1, r.stderr)
        self.assertGreater(counts.get("Prism 6", 0), 0)
        assert_like_today(counts, today, long)
        self.assertGreater(worst, 0)

    def test_along_two_volumes_all_or_nothing(self):
        # one MAT_ID of a sphere and a sharp wedge: the wedge fails the checks, so the sphere gets no long size either
        def pair(occ):
            occ.addSphere(-5, 0, 0, 3)
            occ.translate([(3, add_wedge(occ, 25, 8.0, 4.0))], 3, -2, -2)

        self.along_layered(pair, 0, name="Pair")
        today = group_cells(os.path.join(self.dir, "pre_geom.msh"), 1)
        r, counts, _, _ = self.along_layered(pair, 2.0, name="Pair")
        self.assertNotIn("meshed again", r.stderr)
        self.assertEqual(set(counts), {"Prism 6", "Tetrahedron 4"})  # the sphere still gets its layers
        self.assertEqual(group_cells(os.path.join(self.dir, "pre_geom.msh"), 1), today)


if __name__ == "__main__":
    unittest.main()
