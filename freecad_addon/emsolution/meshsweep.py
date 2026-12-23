"""Swept Body: mesh the cross-section of a swept solid in 2D and sweep it into hexahedra and prisms. Runs in the
mesher process; never import FreeCAD here."""

import math
import os
from collections import namedtuple

import gmsh
import numpy as np

from meshcommon import JobError, apply_size_fields, apply_refinements, skin_refinements, apply_quad_layers, _smooth
from meshcommon import _tightest
from meshcommon import along_sizes, cut_refinements, facet_notes, AlongFailed, _worst, QUAD, layer_faces
from meshcommon import _note, import_brep, mesh_with_fallback, real_boundary
from meshcommon import apply_recombine, apply_transfinite, transfinite_files
from meshcommon import _loop, _set_face, face_corners, on_faces
from meshcommon import LAYER_TOL
from meshcommon import apply_rings, ring_steps, ring_counts
from meshfrozen import FLIP, _options
import skinring

RATIO = 1.2  # the growth of a skin's steps away from the surface
SIZE_OPTIONS = ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature")
SECTION_OPTIONS = ("Mesh.Algorithm", "Mesh.Smoothing", "Mesh.RecombinationAlgorithm")  # the user's, for the section


def _back_to(main):
    """Make model main current again after a model of this module's own (a section, a profile) is removed. gmsh caps
    every mesh size at the size of the model it measured last, and measures in synchronize, not in setCurrent: left
    alone, the small model's size would cap main's sizes (a wire's section would give its diagonal to the whole air)."""
    gmsh.model.setCurrent(main)
    gmsh.model.geo.synchronize()  # main's own size back; it has no geo entities, so nothing else changes


JACOBIAN = {5: (1, 3, 4), 6: (1, 2, 3)}  # the nodes whose edges from node 0 make a positive triple product
MIN_TURN = 30.0  # degrees: the largest turn of one step of a turned piece

# xyz: the section's nodes in global coordinates (n x 3); tri (t x 3) and quad (q x 4): its elements as node indexes;
# edges: {curve key: ordered node indexes} per profile curve, the key being the curve's index in gmsh.model.getBoundary
# order of the profile face, the nodes in the curve's own direction (a closed curve repeats its first node at the end);
# section_mesh leaves it empty, as nothing reads it
Section = namedtuple("Section", "xyz tri quad edges")
# the section block of a solid without one: no items on its section face
NO_ITEMS = {
    "sizes": [],
    "refine": [],
    "transfinite": {"structured": False, "corner_files": [], "edges": []},
    "recombine": False,
}
SNAP = 1e-7  # mm: end points of the section's curves closer than this are one point of its outline (as validation's)
# why a cornered free section gets no quad-layer ring, by the reason of _ring_note (skinring.RingError's and _free's)
RING_REASONS = {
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


class RingAlongFailed(AlongFailed):
    """AlongFailed of a section that _free split for its quad-layer ring: section_mesh meshes it again from its profile,
    with the ring and without the size along the surface."""


class RingRefused(Exception):
    """The quad-layer ring of a free section failed after _free split the section for it (reason: a key of
    RING_REASONS), so the section must be meshed again from its profile, without the ring."""

    def __init__(self, reason):
        super().__init__(RING_REASONS[reason])
        self.reason = reason


def graded_positions(length, size, first=None, depth=0.0, ratio=RATIO, ends=(True, True)):
    """Node positions from 0 to length, increasing. Without first: equal steps of about size. With first, at each
    end in ends: steps first * ratio^k (each at most size) until they reach depth, the one that crosses it kept; the
    middle in equal steps of at most size. A middle under half the largest graded step beside it is left out: each
    graded end then fills its share of the length (half of it, or all with one graded end) with the first of its steps
    whose sum is nearest that share, scaled to fill it, so the first step stays near first and no sliver is left."""
    if first is None:
        return np.linspace(0.0, length, max(1, round(length / size)) + 1)
    graded = []
    for end in ends:
        layer = []
        while end and sum(layer) < depth * (1 - LAYER_TOL):  # a sum on the depth stops, as in the readout
            layer.append(min(first * ratio ** len(layer), size))
        graded.append(layer)
    middle = length - sum(graded[0]) - sum(graded[1])
    beside = max([layer[-1] for layer in graded if layer], default=0.0)
    if middle >= 0.5 * beside and middle > 1e-9 * length:
        n = max(1, math.ceil(middle / size - 1e-9))  # ceil, so no step exceeds size
        steps = [middle / n] * n
    else:  # the layers meet: no middle
        steps = []
        share = length / sum(1 for layer in graded if layer)
        for layer in graded:
            if layer:
                sums = np.cumsum(layer)
                k = int(np.argmin(np.abs(np.log(sums / share)))) + 1  # the prefix nearest the share
                layer[:] = [s * share / sums[k - 1] for s in layer[:k]]
    d = np.array(graded[0] + steps + graded[1][::-1])
    p = np.concatenate([[0.0], np.cumsum(d)])
    p[-1] = length
    return p


def turned_positions(length, angle, size, cuts=()):
    """The positions (arc lengths, 0 to length) along a turned piece of angle degrees: equal steps of about size, with
    a position at each of cuts (arc lengths inside the piece, where the body has a corner) and the parts between them
    spaced alike. At least ceil(angle / MIN_TURN) steps, so no cell is flat: a coarse ring still has 12, a 90 degree
    bend 3."""
    need = max(1, math.ceil(angle / MIN_TURN - 1e-9))
    tol = 1e-9 * length
    marks = [0.0]
    for c in sorted(float(c) for c in cuts):
        if tol < c < length - tol and c - marks[-1] > tol:
            marks.append(c)
    marks.append(length)
    step = min(size, length / need)
    for _ in range(200):  # each try with smaller steps
        out = [np.zeros(1)]
        for a, b in zip(marks, marks[1:]):
            out.append(a + graded_positions(b - a, step)[1:])
        out = np.concatenate(out)
        out[-1] = length
        if len(out) - 1 >= need:
            return out
        step *= 0.9
    raise JobError(f"a turn of {angle:g} degrees could not be split into {need} steps")


def _ends_of(curve):
    """The start and end points of a curve in its own direction."""
    lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, curve))
    return lo, hi, np.array(gmsh.model.getValue(1, curve, [lo])), np.array(gmsh.model.getValue(1, curve, [hi]))


def _straight(curve, face):
    """True for a line, or for a curve of another type (a B-spline edge of a pipe's face) whose points lie within TOL x
    the face's size of its chord."""
    if gmsh.model.getType(1, curve) == "Line":
        return True
    lo, hi, a, b = _ends_of(curve)
    box = np.reshape(gmsh.model.getBoundingBox(2, face), (2, 3))
    size = float(np.linalg.norm(box[1] - box[0]))
    chord = b - a
    if np.linalg.norm(chord) < TOL * size:
        return False
    p = np.reshape(gmsh.model.getValue(1, curve, list(np.linspace(lo, hi, 33))), (-1, 3)) - a
    off = p - np.outer(p @ chord / (chord @ chord), chord)
    return float(np.linalg.norm(off, axis=1).max()) <= TOL * size


def _arc(c, face):
    """(length, u(s), s(u)) of a curve of the profile face: its length, its parameter at the length s from its start,
    and the length from its start at the parameter u. A straight curve by its chord, as the grid always did (a straight
    B-spline's parameter is not the length along it); another (an arc) by a table of samples."""
    lo, hi, a, b = _ends_of(c)
    if _straight(c, face):
        chord = b - a
        length = float(np.linalg.norm(chord))

        def s_at(u):
            return float((np.asarray(gmsh.model.getValue(1, c, [u])) - a) @ chord) / length

        if gmsh.model.getType(1, c) == "Line":
            return length, lambda s: lo + (hi - lo) * s / length, s_at
        return length, lambda s: gmsh.model.getParametrization(1, c, list(a + chord * s / length))[0], s_at
    u = np.linspace(lo, hi, 257)
    p = np.reshape(gmsh.model.getValue(1, c, list(u)), (-1, 3))
    table = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])
    length = float(gmsh.model.occ.getMass(1, c))
    table *= length / table[-1]
    return length, lambda s: float(np.interp(s, table, u)), lambda v: float(np.interp(v, u, table))


def _sides(face, curves, ends, at, corners, fixed, label):
    """The sides of a structured face between its corners (from meshcommon.face_corners), once around it from a
    corner: per side [(curve, forward: the side runs along the curve's own direction)]. With 3 corners the first is
    the corner gmsh collapses, as _set_face takes it: the first (in sorted order) whose two sides are not both fixed
    (every curve in fixed: {curve: (nodes, item name)}) with different counts."""
    for start in sorted(corners):
        sides = []
        for c, p in _loop(face, curves, ends, at, start, label):
            if p in corners:
                sides.append([])
            _, _, a, b = _ends_of(c)
            here = np.asarray(gmsh.model.getValue(0, p, []))
            sides[-1].append((c, np.linalg.norm(here - a) <= np.linalg.norm(here - b)))
        if len(sides) == 4:
            return sides
        counts = [sum(fixed[c][0] - 1 for c, _ in s) if all(c in fixed for c, _ in s) else None for s in sides]
        if None in (counts[0], counts[2]) or counts[0] == counts[2]:
            return sides
    return sides  # _set_face says why


def _snapped(p, joints, tol):
    """The positions p (increasing, from 0 to a side's length) with a node at each joint (lengths along the side where
    one curve of it meets the next): the nearest free inner position moved there, else one added."""
    p, placed = sorted(map(float, p)), []
    for j in joints:
        free = [i for i in range(1, len(p) - 1) if all(abs(p[i] - q) >= tol for q in placed)]
        if free:
            p[min(free, key=lambda i: abs(p[i] - j))] = j
        else:
            p.append(j)
        p.sort()
        placed.append(j)
    return np.array(p)


def _structured(face, real, entry, label, fixed, chosen, sizes, recombine):
    """A structured section: a transfinite face with corners (chosen: the picked corner points; none needed with four
    vertices), of quads when recombine and else of triangles, as a structured 2D face. Each side between two corners is
    a chain of curves. A curve of fixed ({curve: (nodes, item name)}: the Transfinite Edges rows, already set) keeps its
    count; the others get nodes by length along their side, one at each joint of the chain. A side opposite a fixed
    side (every curve of it in fixed) takes the same fractions of its length as that side's nodes, the nearest moved to
    each joint (a JobError when it has fewer elements than curves). Two opposite automatic sides share one count, from
    their mean length, in steps of about the size there (sizes: {curve: size}, else the section size), graded toward
    the real neighbouring sides (real: the real curves, none without a skin). Meshes the curves (generate(1)) and puts
    the automatic nodes at their positions; meshcommon._set_face checks the counts (opposite sides must match) and sets
    the corners."""
    skin, size = entry["skin"], float(entry["section_size"])
    curves, ends, at, corners = face_corners(face, chosen, label)
    arcs = {c: _arc(c, face) for c in curves}
    sides = _sides(face, curves, ends, at, corners, fixed, label)
    for s in sides:  # a side is counted whole or not at all: _set_face would only say that its counts differ
        counted = [fixed[c][1] for c, _ in s if c in fixed]
        if counted and len(counted) < len(s):
            raise JobError(
                f"Swept Body {entry['name']}: Transfinite Edges {counted[0]} counts only part of a side of the"
                " structured section; count every curve of that side, or none of them"
            )
    n = len(sides)
    length = [sum(arcs[c][0] for c, _ in s) for s in sides]
    tol = 1e-6 * max(1.0, *length)
    joints = [np.cumsum([arcs[c][0] for c, _ in s])[:-1] for s in sides]
    full = [all(c in fixed for c, _ in s) for s in sides]
    positions = [None] * n
    if any(full):  # gmsh places the fixed sides' nodes: read them as lengths along their sides
        gmsh.model.mesh.generate(1)
        for k in (k for k in range(n) if full[k]):
            out, start = [0.0], 0.0
            for c, forward in sides[k]:
                s = sorted(arcs[c][2](u) for u in gmsh.model.mesh.getNodes(1, c)[2])
                s = s if forward else [arcs[c][0] - v for v in s[::-1]]
                out += [start + v for v in s] + [start + arcs[c][0]]
                start += arcs[c][0]
            positions[k] = np.array(out)
        gmsh.model.mesh.clear()

    def graded(k, mean, z):  # on side k: graded_positions on mean, toward the real sides beside it
        graded_ends = (sides[k - 1][-1][0] in real, sides[(k + 1) % n][0][0] in real)
        if skin and any(graded_ends):
            first, depth = skin["depth"] / skin["per_depth"], skin["layer"] * skin["depth"]
            return graded_positions(mean, z, first, depth, skin.get("ratio", RATIO), graded_ends)
        return graded_positions(mean, z)

    def size_of(*ks):
        return min(sizes.get(c, size) for k in ks for c, _ in sides[k])

    for i, j in [(0, 2), (1, 3)] if n == 4 else [(0, 2)]:  # 3 sides: the two at the collapsed corner
        if full[i] and full[j]:
            continue
        if full[i] or full[j]:  # the automatic side copies the fixed one (the sides run opposite ways)
            f, a = (i, j) if full[i] else (j, i)
            positions[a] = (1 - positions[f][::-1] / length[f]) * length[a]
            if len(positions[a]) - 1 < len(sides[a]):  # a node for each joint: one inner node per joint at least
                items = ", ".join(dict.fromkeys(fixed[c][1] for c, _ in sides[f]))
                raise JobError(
                    f"Swept Body {entry['name']}: the section's side opposite Transfinite Edges {items} is made of"
                    f" {len(sides[a])} curves and needs at least {len(sides[a])} elements; it has"
                    f" {len(positions[a]) - 1}"
                )
            continue
        mean = {k: (length[i] + length[j]) / 2 for k in (i, j)}
        p = {k: graded(k, mean[k], size_of(i, j)) for k in (i, j)}
        need = max(len(joints[i]), len(joints[j]))
        if min(len(q) for q in p.values()) - 2 < need:  # too few nodes for the joints
            p = {k: np.linspace(0, mean[k], need + 2) for k in (i, j)}
        for k in (i, j):
            positions[k] = p[k] * (length[k] / mean[k])
    if n == 3:
        positions[1] = graded(1, length[1], size_of(1))
    counts = {c: k for c, (k, _) in fixed.items()}
    own = {}  # the automatic curves' positions, in their own direction
    for k, s in enumerate(sides):
        if full[k]:
            continue
        p = _snapped(positions[k], joints[k], tol)
        start = 0.0
        for c, forward in s:
            q = p[(p >= start - tol) & (p <= start + arcs[c][0] + tol)] - start
            start += arcs[c][0]
            if c in fixed:
                continue
            q[0], q[-1] = 0.0, arcs[c][0]
            own[c] = q if forward else arcs[c][0] - q[::-1]
            counts[c] = len(q)
            gmsh.model.mesh.setTransfiniteCurve(c, len(q))
    _set_face(face, chosen, {c: (k,) for c, k in counts.items()}, label)
    if recombine:
        gmsh.model.mesh.setRecombine(2, face)
    gmsh.model.mesh.generate(1)
    for c, q in own.items():
        tags, _, params = gmsh.model.mesh.getNodes(1, c)
        for tag, t in zip(np.asarray(tags)[np.argsort(params)], q[1:-1]):
            u = arcs[c][1](t)
            gmsh.model.mesh.setNode(int(tag), gmsh.model.getValue(1, c, [u]), [u])


def _read(faces, curves):
    """The section model's mesh as a Section: the elements of faces, the edges of curves (none: edges {})."""
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    index = {int(t): i for i, t in enumerate(tags)}
    cells = {3: [], 4: []}
    for etype, _, conn in (e for face in faces for e in zip(*gmsh.model.mesh.getElements(2, face))):
        k = {2: 3, 3: 4}[int(etype)]
        cells[k].append(np.array([index[int(t)] for t in conn], int).reshape(-1, k))
    tri, quad = (np.vstack(cells[k]) if cells[k] else np.zeros((0, k), int) for k in (3, 4))
    edges = {}
    for key, c in enumerate(curves):
        lines = np.concatenate(gmsh.model.mesh.getElements(1, c)[2]).astype(int).reshape(-1, 2)  # in curve order
        edges[key] = [index[int(t)] for t in lines[:, 0]] + [index[int(lines[-1, 1])]]
    return Section(np.asarray(xyz, float).reshape(-1, 3), tri, quad, edges)


def scaled(entry, options):
    """The entry with its path and section sizes, and the Mesh Sizes of its solids' section blocks, as the user's
    global mesh settings (options: job["options"]) make them: times Mesh.MeshSizeFactor, clamped to Mesh.MeshSizeMin
    and Mesh.MeshSizeMax when those are set (> 0). The skin's steps and Refine Near's sizes are physical and stay."""
    factor = float(options.get("Mesh.MeshSizeFactor", 1.0))
    lo, hi = float(options.get("Mesh.MeshSizeMin", 0.0)), float(options.get("Mesh.MeshSizeMax", 0.0))

    def size(s):
        s = float(s) * factor
        if hi > 0:
            s = min(s, hi)
        return max(s, lo) if lo > 0 else s

    def block(solid):
        rows = [{**z, "size": size(z["size"])} for z in solid["section"]["sizes"]]
        return {**solid, "section": {**solid["section"], "sizes": rows}}

    solids = [block(s) if "section" in s else s for s in entry["solids"]]
    return {
        **entry,
        "path_size": size(entry["path_size"]),
        "section_size": size(entry["section_size"]),
        "solids": solids,
    }


def _real_again(faces, copies):
    """The real curves after the fragment: the boundary curves of faces whose midpoints lie on one of copies (curves
    copied from the real curves before it)."""
    if not copies:
        return []
    boundary = [abs(t) for _, t in gmsh.model.getBoundary([(2, f) for f in faces], oriented=False)]
    mids = []
    for c in boundary:
        lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, c))
        mids.append(gmsh.model.getValue(1, c, [(lo + hi) / 2]))
    boxes = np.reshape([gmsh.model.getBoundingBox(2, f) for f in faces], (-1, 2, 3))
    tol = TOL * float(np.linalg.norm(boxes[:, 1].max(axis=0) - boxes[:, 0].min(axis=0)))
    near = _nearest(1, copies, mids, tol)[1] < tol
    return [c for c, on in zip(boundary, near) if on]


def _turn(dimtags, turn, centre):
    """Move dimtags (current model) by x -> turn @ (x - centre)."""
    shift = -turn @ centre
    gmsh.model.occ.affineTransform(dimtags, [float(v) for row, s in zip(turn, shift) for v in (*row, s)])


def _to_xy(face):
    """(turn, centre): the rotation (3 x 3) and point that move the profile face (current model) onto the XY plane,
    x -> turn @ (x - centre), applied to it here; a face already in a plane z = constant stays as it is (identity).
    gmsh's BoundaryLayer field is 2D: on a face in another plane its quad rows break up where the outline runs along
    some directions (one row, or triangles, in whole sectors)."""
    (u0, v0), (u1, v1) = (np.asarray(b) for b in zip(*gmsh.model.getParametrizationBounds(2, face)))
    n = np.asarray(gmsh.model.getNormal(face, [(u0 + u1) / 2, (v0 + v1) / 2]), float)
    n /= np.linalg.norm(n)
    if n[2] < 0:  # onto +z or -z alike; onto +z from near -z the turn below divides by 1 + n_z = 0
        n = -n
    axis = np.cross(n, [0.0, 0.0, 1.0])
    if np.linalg.norm(axis) < 1e-12:  # facing up or down: gmsh's layers are right there, and its mesh stays the same
        return np.eye(3), np.zeros(3)
    centre = np.asarray(gmsh.model.occ.getCenterOfMass(2, face), float)
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    turn = np.eye(3) + k + k @ k / (1 + float(n[2]))  # Rodrigues, n onto z
    _turn([(2, face)], turn, centre)
    gmsh.model.occ.synchronize()
    return turn, centre


def _fragment(entry, block, face, real, folder, moved=None):
    """The profile face (current model) fragmented with the pick files of its block, as mesher2d.build does. real: the
    real curves. moved: (turn, centre) of _to_xy, applied to the picks as to the face. Returns (the faces the fragment
    leaves, the real curves found again, the picks as [(kind, item, path, dims)], per pick its final dimtags on the
    section); the pieces of picks off the section are removed."""
    occ = gmsh.model.occ
    name = entry["name"]
    copies = occ.copy([(1, c) for c in real])  # the fragment renumbers the real curves, and a pick may split one
    tf_job = {"transfinite": {"edges": block["transfinite"]["edges"], "bodies": []}}
    picks = [("mesh size", z, os.path.join(folder, f), (0, 1, 2)) for z in block["sizes"] for f in z["files"]]
    picks += [("refine near", e, os.path.join(folder, f), (0, 1, 2)) for e in block["refine"] for f in e["files"]]
    picks += [("Transfinite Edges", e, path, (1,)) for _, e, path in transfinite_files(tf_job, folder)]
    corners = {"name": "corners"}  # the Transfinite Body's
    picks += [
        ("structured section", corners, os.path.join(folder, f), (0,)) for f in block["transfinite"]["corner_files"]
    ]
    inputs, spans = [(2, face)], []
    for _, _, path, dims in picks:
        start = len(inputs)
        inputs += import_brep(path, *dims)
        spans.append((start, len(inputs)))
    if moved is not None and len(inputs) > 1 and not np.array_equal(moved[0], np.eye(3)):
        _turn(inputs[1:], *moved)
    if len(inputs) == 1:  # Gmsh skips a fragment with no tools and returns no map
        out_map = [inputs]
    else:
        _, out_map = occ.fragment(inputs[:1], inputs[1:])
    occ.synchronize()
    faces = sorted({t for d, t in out_map[0] if d == 2})
    found, stray = [], []  # per pick file: its final dimtags on the section; the pieces off it
    for (kind, item, path, _), (start, end) in zip(picks, spans):
        pieces = [dt for dimtags in out_map[start:end] for dt in dimtags]
        here = [dt for dt in pieces if on_faces(*dt, faces)]
        if not here:
            base = os.path.basename(path)
            raise JobError(f"Swept Body {name}: {kind} {item['name']}: {base} did not merge with the section")
        found.append(here)
        stray += [dt for dt in pieces if dt not in here]
    real = _real_again(faces, [t for _, t in copies])
    occ.remove(copies + list(dict.fromkeys(stray)), recursive=True)  # not meshed; the section's own entities stay
    occ.synchronize()
    return faces, real, picks, found


def _section_grid(entry, block, fragmented):
    """The structured section of a block: the profile face fragmented with the pick files (fragmented:
    _fragment's result); a Mesh Size on the face replaces the section size, one on a curve is its size there; the
    Transfinite Edges rows' counts and the picked corners; _structured, of triangles unless the section or the body has
    a Recombine. Meshes it and returns its Section, without edges."""
    name, m = entry["name"], entry["mat_id"]
    faces, real, picks, found = fragmented
    if len(faces) != 1:
        raise JobError(f"Swept Body {name}: its section picks split the structured section into {len(faces)} faces")
    face = faces[0]
    by_dim = {}  # the Mesh Sizes on the section: dim -> {tag: size}
    for (kind, item, _, _), here in zip(picks, found):
        for d, t in here if kind == "mesh size" else ():
            by_dim.setdefault(d, {})[t] = min(float(item["size"]), by_dim.get(d, {}).get(t, math.inf))
    dims = {}  # per Mesh Size row: the dimensions of its picks on the section
    for (kind, item, _, _), here in zip(picks, found):
        if kind == "mesh size":
            dims.setdefault(id(item), (item, set()))[1].update(d for d, _ in here)
    idle = [("Refine Near", e) for e in block["refine"]] + [("Mesh Size", z) for z, d in dims.values() if d == {0}]
    for kind, item in idle:
        _note(f"Swept Body {name}: the section is structured; {kind} {item['name']} does nothing in it.")
    size = min(by_dim[2].values()) if 2 in by_dim else float(entry["section_size"])
    sizes = {c: min(z, size) for c, z in by_dim.get(1, {}).items()}
    apply_size_fields({size: {2: [face]}})
    tf_job = {"transfinite": {"edges": block["transfinite"]["edges"], "bodies": []}}
    mapped = [
        ("edge", item, os.path.basename(path), here)
        for (kind, item, path, _), here in zip(picks, found)
        if kind == "Transfinite Edges"
    ]
    fixed = apply_transfinite(tf_job, mapped, {m: [face]}, 2)[0]
    chosen = {
        t for (kind, _, _, _), here in zip(picks, found) if kind == "structured section" for d, t in here if d == 0
    }
    label = f"Swept Body {name}: structured section"
    skinned = set(real) if entry["skin"] else set()
    grid = {**entry, "section_size": size}
    _structured(face, skinned, grid, label, fixed, chosen, sizes, entry["recombine"])
    mesh_with_fallback(2)
    return _read([face], ())


def _ring_note(entry, reason):
    """Note that the cross-section of entry gets no quad-layer ring, for reason (a key of RING_REASONS)."""
    _note(
        f"Swept Body {entry['name']}: the cross-section of MAT_ID {entry['mat_id']} {RING_REASONS[reason]}; graded"
        " triangles, so prisms"
    )


def _circle(p, q, r):
    """(centre, radius) of the circle through the points p, q, r (x, y), or None when they lie on a line."""
    (bx, by), (cx, cy) = q - p, r - p
    d = 2 * (bx * cy - by * cx)
    if d == 0:
        return None
    b2, c2 = bx * bx + by * by, cx * cx + cy * cy
    centre = p + np.array([cy * b2 - by * c2, bx * c2 - cx * b2]) / d
    return centre, float(np.linalg.norm(p - centre))


def _ring_seg(c, layer, snap):
    """The section's curve c (current model, in a plane z = constant) as a skinring.Seg in x, y in the curve's own
    direction, its ends snap(x, y). By its geometry, as gmsh calls the straight sides of an imported profile
    TrimmedCurves: a line when its length is its chord, a circular arc when five of its points lie on the circle through
    its start, middle and end (a closed curve: its start and its points at a third and two thirds), else RingError
    "curve"."""
    lo, hi, a, b = _ends_of(c)
    start, end = snap(a[:2]), snap(b[:2])
    length = float(gmsh.model.occ.getMass(1, c))
    if abs(length - math.dist(a[:2], b[:2])) <= 1e-9 * length:
        return skinring.Seg("line", start, end, layer=layer)
    at = np.reshape(gmsh.model.getValue(1, c, list(np.linspace(lo, hi, 7))), (-1, 3))[:, :2]
    three = (at[0], at[3], at[6]) if start != end else (at[0], at[2], at[4])
    circle = _circle(*three)
    if circle is not None:
        centre, r = circle
        if (np.abs(np.linalg.norm(at[1:6] - centre, axis=1) - r) <= 1e-7 * r).all():
            (bx, by), (cx, cy) = three[1] - three[0], three[2] - three[0]
            return skinring.Seg("arc", start, end, (float(centre[0]), float(centre[1])), bx * cy - by * cx > 0, layer)
    raise skinring.RingError("curve", "a curve of the outline is neither a line nor a circular arc")


def _reversed(seg):
    """The skinring.Seg seg run the other way."""
    ccw = not seg.ccw if seg.kind == "arc" else seg.ccw
    return skinring.Seg(seg.kind, seg.end, seg.start, seg.centre, ccw, seg.layer)


def _loop_area(loop):
    """The signed area a loop of skinring.Seg encloses, positive when counter-clockwise (validation._loop_area)."""
    area = 0.0
    for s in loop:
        area += 0.5 * (s.start[0] * s.end[1] - s.end[0] * s.start[1])
        if s.kind == "arc":
            r, sweep = math.dist(s.start, s.centre), skinring.arc_sweep(s)
            area += (1 if s.ccw else -1) * 0.5 * r * r * (sweep - math.sin(sweep))
    return area


def _outline(face, real):
    """The outline of the section face (current model, in a plane z = constant) as skinring.build takes it: one loop of
    skinring.Seg (_ring_seg) per wire, the outer wire counter-clockwise and the holes clockwise, a Seg's layer True on
    the curves of real. End points closer than SNAP are one point, and a line whose ends are one point is left out.
    RingError "curve" for a curve that is neither a line nor a circular arc, "fit" for a wire that is not one loop.
    The mesher's twin of validation._ring_loops."""
    points = []

    def snap(p):
        for q in points:
            if math.dist(p, q) <= SNAP:
                return q
        points.append((float(p[0]), float(p[1])))
        return points[-1]

    loops = []
    for wire in gmsh.model.occ.getCurveLoops(face)[1]:
        segs = [_ring_seg(c, c in real, snap) for c in (abs(int(t)) for t in wire)]
        left = [s for s in segs if s.kind == "arc" or s.start != s.end]
        if not left:
            raise skinring.RingError("fit", "a wire of the outline has no length")
        loop, at = [], left[0].start
        while left:
            found = [k for k, s in enumerate(left) if at in (s.start, s.end)] if loop else [0]
            if len(found) != 1:
                raise skinring.RingError("fit", f"the outline is not one loop at {at}")
            s = left.pop(found[0])
            loop.append(s if s.start == at else _reversed(s))
            at = loop[-1].end
        if at != loop[0].start:
            raise skinring.RingError("fit", "a wire of the outline does not close")
        loops.append(loop)
    outer = max(range(len(loops)), key=lambda k: abs(_loop_area(loops[k])))
    return [
        loop if (_loop_area(loop) > 0) == (k == outer) else [_reversed(s) for s in reversed(loop)]
        for k, loop in enumerate(loops)
    ]


def _ringed(entry, face, real, found, ring, along):
    """The section face (current model, in a plane z = constant) split by its quad-layer ring (ring: skinring.build's):
    the ring's inset curves (lines, and arcs by start, centre and end) and end lines fragmented into it, the real
    curves found again (as _fragment does) and the picks' dimtags on the section (found: _fragment's) moved to what the
    fragment made of them; then meshcommon.apply_rings makes the pieces structured, with the real curves as the
    surface and along ({MAT_ID: the size along the surface}, along_sizes) along them. Returns (the faces, the real
    curves, found, apply_rings' {MAT_ID: ring}); RingRefused "fit" when a piece is not found."""
    occ = gmsh.model.occ
    box = gmsh.model.getBoundingBox(2, face)
    m, z = entry["mat_id"], (box[2] + box[5]) / 2  # the box is padded: its middle is the face's plane
    points, centres, tools = {}, [], []

    def point(p):
        if p not in points:
            points[p] = occ.addPoint(p[0], p[1], z)
        return points[p]

    for seg in ring.inner:
        if seg.kind == "arc":
            centres.append((0, occ.addPoint(*seg.centre, z)))
            tools.append((1, occ.addCircleArc(point(seg.start), centres[-1][1], point(seg.end))))
        else:
            tools.append((1, occ.addLine(point(seg.start), point(seg.end))))
    tools += [(1, occ.addLine(point(a), point(b))) for a, b in ring.ends]
    occ.remove(centres)  # the arcs keep their geometry; a point left over would be meshed
    copies = occ.copy([(1, c) for c in real])  # the fragment renumbers the real curves it splits
    picked = list(dict.fromkeys(dt for here in found for dt in here if dt[0] < 2))  # the picks' points and curves
    _, out_map = occ.fragment([(2, face), *picked], tools)
    occ.synchronize()
    faces = sorted({t for d, t in out_map[0] if d == 2})
    moved = {(2, face): [(2, f) for f in faces], **{dt: out_map[k + 1] for k, dt in enumerate(picked)}}
    found = [list(dict.fromkeys(x for dt in here for x in moved[dt])) for here in found]
    real = _real_again(faces, [t for _, t in copies])
    occ.remove(copies, recursive=True)
    occ.synchronize()
    pieces = [{"corners": [[x, y, z] for x, y in p.corners]} for p in ring.pieces]
    skins = [{"name": entry["name"], "mat_ids": [m], **entry["skin"]}]
    # the real curves: the surface; a misfit is noted once, by section_mesh
    ringed, misfit = apply_rings(skins, {m: faces}, {(0, m): pieces}, along=along, free={m: real}, note=False)
    if misfit:
        raise RingRefused("fit")
    return faces, real, found, ringed


def _free(entry, block, fragmented, options, along=True, ring=True):
    """The section with the items of its block on a free mesh, in the order of mesher2d.build: the profile face
    (current model) fragmented with the pick files (fragmented: _fragment's result, with the real curves found
    again); the section size on its faces, where a Mesh Size on a face replaces it, and the picks' sizes; Refine Near
    and the skin on the real curves (quad rows only when the skin asks for them, its "quads", and the real outline is
    smooth); Transfinite Edges; Recombine. entry: with the section's skin and Recombine. Meshes it and returns the
    Section of every face the fragment leaves, without edges. With quad rows and along, the skin's size along the
    surface ("along", clamped to the section size) as in 2D (meshcommon.along_sizes): AlongFailed when the section then
    gets no clean quad rows (_clean_rows) or gmsh cannot make them, else its faceting note; along=False: today's
    fields. Quad rows asked for on a real outline with corners, not recombined: with ring, the quad-layer ring of 2D
    (_outline, skinring.build, _ringed), the skin's graded field then sizing only the core from the ring's inset
    curves, along them the size along the surface (along) and the Transfinite Edges counts (ring_counts); when the
    ring, already in the section's geometry, gets no clean quads: RingAlongFailed with the size along the surface,
    else RingRefused, as when the ring does not fit or anything fails from the split to the mesh. A ring refused before
    that (a cell object's section, picks that split it, the first layer higher than the layer depth, a
    skinring.RingError, any other error: "fit") is noted (_ring_note), and so graded triangles."""
    name, m, skin, size = entry["name"], entry["mat_id"], entry["skin"], float(entry["section_size"])
    faces, real, picks, found = fragmented
    # quad rows only when asked for ("quads": the Skin Layer's Parallel layers checkbox, of the section face's Skin
    # Layer or of a closed ring's whole-body one, as in 2D); no key: not asked
    asked = bool(skin and real) and skin.get("quads", False)
    quads = asked and _smooth(real, skin["layer"] * skin["depth"])
    cornered = asked and not quads and not entry["recombine"] and not _smooth(real, 0)
    ringed, long = {}, {}  # apply_rings' {m: ring} when the section gets the ring; {m: the size along the surface}
    built = None  # skinring.build's ring, when the section gets it
    if cornered and ring:
        reason = None
        if "free_faces" in entry:  # its layers on a seam would have to meet the copy's
            reason = "cell"
        elif len(faces) != 1:
            reason = "faces"
        elif not ring_steps(skin["depth"], skin["per_depth"], skin["layer"], skin.get("ratio", RATIO)):
            reason = "steps"
        else:
            try:
                built = skinring.build(_outline(faces[0], real), skin["layer"] * skin["depth"])
                if along:  # the skin has "quads", which along_sizes asks for
                    long = along_sizes([{"name": name, "mat_ids": [m], **skin}], {m: size}, {m})
            except skinring.RingError as exc:
                reason = exc.reason if exc.reason in RING_REASONS else "fit"  # a reason without a note text: "fit"
            except Exception:  # nothing of the ring is in the section yet: graded triangles on the spot
                reason = "fit"
        if reason:
            built, long = None, {}
            _ring_note(entry, reason)
    try:  # once the ring split the section, any error until it is meshed refuses the ring: rebuilt without it
        if built is not None:
            faces, real, found, ringed = _ringed(entry, faces[0], real, found, built, long)
        tf_job = {"transfinite": {"edges": block["transfinite"]["edges"], "bodies": []}}
        picked = {}  # Mesh Size -> {dim: [final tags]}
        refine = [(e, {}) for e in block["refine"]]
        rows = {id(e): p for e, p in refine}
        for (kind, item, _, _), here in zip(picks, found):
            for d, t in here:
                if kind == "mesh size":
                    picked.setdefault(float(item["size"]), {}).setdefault(d, []).append(t)
                elif kind == "refine near":
                    rows[id(item)].setdefault(d, []).append(t)
        sized = {t for by_dim in picked.values() for t in by_dim.get(2, [])}
        rest = [f for f in faces if f not in sized]
        by_size = {size: {2: rest}} if rest else {}
        for z, by_dim in picked.items():
            for d, tags in by_dim.items():
                by_size.setdefault(z, {}).setdefault(d, []).extend(tags)
        apply_size_fields(by_size)
        skins, facets = [], []
        if skin and real:
            skins = [{"name": name, "mat_ids": [m], **skin, "quads": quads}]
            if quads and along:
                long = along_sizes(skins, {m: size}, {m})
            refine += skin_refinements(skins, {m: size}, {(0, m): {1: real}}, long, ringed)  # a ring's: the core only
            # the first layer height on cuts; a ring's pieces end on the cuts themselves
            refine += cut_refinements(skins, {} if ringed else long, {m: size}, {m: faces}, {m: real})
            facets = facet_notes(skins, long, {m: real}, "Swept Body")  # noted once the rows are clean
        apply_refinements(refine, {m: faces}, 2)
        if quads:
            apply_quad_layers(skins, {m: faces}, (), {(0, m): {1: real}})
        elif asked and not entry["recombine"] and not cornered:  # _smooth's other reason: the rows would fold
            deep, tight = skin["layer"] * skin["depth"], _tightest(real)
            _note(
                f"Swept Body {name}: the quad rows of MAT_ID {m} would be {deep:g} mm deep, and the outline of its"
                f" cross-section curves with a radius of about {tight:.3g} mm; graded triangles, so prisms. A layer"
                " shallower than that radius gets the quad rows"
            )
        mapped = [
            ("edge", item, os.path.basename(path), here)
            for (kind, item, path, _), here in zip(picks, found)
            if kind == "Transfinite Edges"
        ]
        tf = apply_transfinite(tf_job, mapped, {m: faces}, 2)
        held = []
        ring_counts(ringed, tf[0], held)  # a count on a ring's layer curve: on its inset curve too
        if held:  # noted with the faceting notes, once the rows are clean: a refused ring has no steps on the cut
            facets.append(
                f"Swept Body {name}: MAT_ID {m}: the layers' steps are used on the cut where a Transfinite Edges item"
                " is set"
            )
        recombined = [m] if entry["recombine"] else []
        job = {"bodies": [{"mat_id": m, "name": name}], "recombine": recombined, "options": options or {}}
        apply_recombine(job, {m: faces}, 2, tf, mapped)
        mesh_with_fallback(2, {m: name} if long else None)
    except RingRefused:
        raise
    except Exception as exc:
        if built is None:  # a section without the ring fails as before
            raise
        raise RingRefused("fit") from exc
    # the faces the real curves reach hold the rows (a ring's: its pieces); the others (a core split off by a pick,
    # a ring's core) need none, but no inverted element either
    rows = ringed[m]["pieces"] if ringed else layer_faces(faces, real)
    if (long or ringed) and not (_clean_rows(rows) and _worst(2, faces) > 0):
        if ringed and not long:
            raise RingRefused("fit")
        raise (RingAlongFailed if ringed else AlongFailed)({m: name})
    for text in facets:
        _note(text)
    return _read(faces, ())


def _clean_rows(faces):
    """After meshing a section with the size along the surface: every face holds quads and no element is inverted
    (minSICN at or below 0), as meshcommon.check_along asks of a 2D body."""
    return all(QUAD in gmsh.model.mesh.getElements(2, f)[0] for f in faces) and _worst(2, faces) > 0


def section_mesh(entry, solid_index, real_curves, folder, options=None, points=(), ring=True):
    """Mesh the profile of entry["solids"][solid_index] in a model of its own, removed afterwards; the current
    (main) model stays current. real_curves: the indexes (in getBoundary order of the profile face, split at points)
    of the profile curves whose side faces are real surface; the others are cuts and get no skin. options: the user's
    mesh settings (job["options"]), of which the 2D ones (SECTION_OPTIONS) hold while the section is meshed. points:
    where the profile's curves are split (from _profile), so the section has a node there. The solid's "section" block
    (the items on its section face) is meshed as a 2D face is: structured (_section_grid) only when a Transfinite Body
    picks the section, else free (_free); nothing is chosen from the section's shape. A solid without a block is
    meshed as with an empty one (NO_ITEMS): free triangles at the section size. A free section whose quad rows fail
    with the skin's size along the surface (AlongFailed) is meshed again on the spot without it, once, with a note;
    one split for its quad-layer ring (RingAlongFailed) is built again from its profile first. A ring that fails
    (RingRefused) is noted (_ring_note) and the section meshed again from its profile with ring=False: without it."""
    main = gmsh.model.getCurrent()
    name = entry["name"]
    block = entry["solids"][solid_index].get("section") or NO_ITEMS
    path = os.path.join(folder, entry["solids"][solid_index]["profile"])
    # the section's own skin and Recombine, else the body's
    skin, recombine = block.get("skin") or entry["skin"], block["recombine"] or entry["recombine"]
    entry = {**entry, "skin": skin, "recombine": recombine}

    def build():
        """The profile face in a new model (current), split at points, turned (_to_xy) and fragmented with the picks:
        (_fragment's result, turn, centre)."""
        gmsh.model.add(f"swept section {name} {solid_index}")
        faces = import_brep(path, 2)
        gmsh.model.occ.synchronize()
        if len(faces) != 1:
            raise JobError(f"Swept Body {name}: {os.path.basename(path)} holds {len(faces)} faces, not one")
        face = _split(faces[0][1], points)
        curves = [abs(t) for _, t in gmsh.model.getBoundary([(2, face)], oriented=False)]
        real = [curves[k] for k in real_curves]
        turn, centre = np.eye(3), np.zeros(3)
        if real and skin and skin.get("quads") and not block["transfinite"]["structured"]:
            # quad rows (gmsh's BoundaryLayer, or the quad-layer ring at corners; _free): in the XY plane; the picks
            # are turned too, in _fragment. Other sections stay where they are, so their meshes do not change
            turn, centre = _to_xy(face)
        return _fragment(entry, block, face, real, folder, (turn, centre)), turn, centre

    def without_along(fragmented):
        """The free section meshed once more without the skin's size along the surface, with a note."""
        section = _free(entry, block, fragmented, options, along=False, ring=ring)
        _note(
            f"Swept Body {name}: the section of MAT_ID {entry['mat_id']} got no clean quad rows with the size along"
            " the surface; meshed again without it"
        )
        return section

    # apply_size_fields sets options, which hold for every model: the main model gets its own back
    user = {o: v for o, v in (options or {}).items() if o in SECTION_OPTIONS}
    try:
        with _options({**{o: gmsh.option.getNumber(o) for o in SIZE_OPTIONS}, **user}):
            fragmented, turn, centre = build()
            if block["transfinite"]["structured"]:  # only a Transfinite Body makes the section a grid
                section = _section_grid(entry, block, fragmented)
            else:
                try:
                    section = _free(entry, block, fragmented, options, ring=ring)
                except RingAlongFailed:  # the section is split by the ring: from its profile again
                    gmsh.model.remove()
                    fragmented, turn, centre = build()
                    section = without_along(fragmented)
                except AlongFailed:  # no clean quad rows with the size along the surface
                    field = gmsh.model.mesh.field
                    for f in field.list():
                        field.remove(f)
                    gmsh.model.mesh.clear()
                    section = without_along(fragmented)
            return section._replace(xyz=section.xyz @ turn + centre)  # turned back where the section is
    except RingRefused as exc:
        refused = exc.reason
    finally:
        gmsh.model.remove()
        _back_to(main)
    _ring_note(entry, refused)
    return section_mesh(entry, solid_index, real_curves, folder, options, points, ring=False)


def stations(piece, positions, rc=None):
    """One 4 x 4 transform per position along the piece. A straight piece: a translation by position * axis. A turned
    one: positions are path lengths of the profile's centre, at rc from the axis, each the rotation about (origin, axis)
    by angle * position / length (positive by the right-hand rule), then a helical piece's (with advance) move by
    advance * position / length along axis; length is hypot(rc * angle, advance), the angle in radians. A revolved
    piece's (advance 0) rotation is position / rc."""
    angle, advance = float(piece.get("angle", 0.0)), float(piece["advance"])
    out = []
    if not angle:
        axis = np.asarray(piece["axis"], float)
        for p in positions:
            t = np.eye(4)
            t[:3, 3] = float(p) * axis
            out.append(t)
        return out
    axis = np.asarray(piece["axis"], float)
    axis = axis / np.linalg.norm(axis)
    origin = np.asarray(piece["origin"], float)
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    theta = math.radians(angle)
    length = math.hypot(rc * theta, advance)
    for p in positions:
        a = theta * float(p) / length if advance else float(p) / rc
        r = np.eye(3) + math.sin(a) * k + (1 - math.cos(a)) * (k @ k)  # Rodrigues
        t = np.eye(4)
        t[:3, :3], t[:3, 3] = r, origin - r @ origin
        if advance:
            t[:3, 3] += advance * float(p) / length * axis
        out.append(t)
    return out


def _chain(pieces, centre):
    """Per piece: (piece, rc, length, start). rc: for a turned piece the distance from its axis to the profile's
    centre of mass (centre) where the piece starts, else None; length: the path length of the centre along the piece,
    hypot(rc * angle, advance); start: the 4 x 4 transform taking the profile to where the piece starts (each piece
    starts where the last ended)."""
    out, start = [], np.eye(4)
    for piece in pieces:
        rc, length = None, float(piece["advance"])
        if float(piece.get("angle", 0.0)):
            axis = np.asarray(piece["axis"], float)
            axis = axis / np.linalg.norm(axis)
            d = start[:3, :3] @ centre + start[:3, 3] - np.asarray(piece["origin"], float)
            rc = float(np.linalg.norm(d - axis * axis.dot(d)))
            length = math.hypot(rc * math.radians(float(piece["angle"])), float(piece["advance"]))
        out.append((piece, rc, length, start))
        start = stations(piece, [length], rc)[0] @ start
    return out


def _moved(points, t):
    """The points (n x 3) moved by the 4 x 4 transform t."""
    return np.asarray(points, float) @ t[:3, :3].T + t[:3, 3]


def _volume(V, cells, etype):
    """The triple product of the edges at the first node of each cell (positive: gmsh's orientation)."""
    a, b, c = (V[cells[:, k]] - V[cells[:, 0]] for k in JACOBIAN[etype])
    return np.einsum("ij,ij->i", np.cross(a, b), c)


def sweep(section, transforms, closed=False):
    """Copy the section to each station (transforms: 4 x 4) and join station j to j + 1: quads become hexahedra,
    triangles prisms, in gmsh node order. closed: a ring, the last station joined to the first. Returns the nodes
    (n x 3, station by station) and {5: hexahedra, 6: prisms}, both positively oriented."""
    xyz = np.asarray(section.xyz, float)
    n = len(xyz)
    V = np.vstack([xyz @ np.asarray(t)[:3, :3].T + np.asarray(t)[:3, 3] for t in transforms])
    layers = len(transforms) if closed else len(transforms) - 1
    cells = {}
    for etype, base in (
        (5, np.asarray(section.quad, int).reshape(-1, 4)),
        (6, np.asarray(section.tri, int).reshape(-1, 3)),
    ):
        joined = [np.hstack([base + j * n, base + (j + 1) % len(transforms) * n]) for j in range(layers)]
        if joined and len(base):
            # per section element, as its first cell turns (gmsh's quad layers and the rest may face either way);
            # a later layer turned inside out stays so, for _flat to find
            turned = _volume(V, joined[0], etype) < 0
            c = np.vstack([np.where(turned[:, None], j[:, FLIP[etype]], j) for j in joined])
        else:
            c = np.zeros((0, 2 * base.shape[1]), int)
        cells[etype] = c
    return V, cells


TOL = 2.5e-5  # how far a node may lie from its point, curve or face, times the body's size (spike 7.1)
# the faces gmsh projects a point onto at once; onto any other (a B-spline face) it takes about a millisecond a point
QUICK = ("Plane", "Cylinder", "Cone", "Sphere", "Torus")
HEX_QUADS = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))
PRISM_TRIS = ((0, 2, 1), (3, 4, 5))
PRISM_QUADS = ((0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5))


def _profile(path, name, points=(), tol=0.0):
    """The profile face's bounding box (2 x 3), the midpoint of each of its curves, in the getBoundary order
    section_mesh uses, its centre of mass, its unit normal and, of points, those on its boundary within tol but not on
    a corner of it, read in a model of its own. The curves are split at those points (as section_mesh splits them)."""
    main = gmsh.model.getCurrent()
    gmsh.model.add(f"swept profile {name}")
    try:
        faces = import_brep(path, 2)
        gmsh.model.occ.synchronize()
        if len(faces) != 1:
            raise JobError(f"Swept Body {name}: {os.path.basename(path)} holds {len(faces)} faces, not one")
        face = faces[0][1]
        kept = []
        if len(points):
            curves = [abs(t) for _, t in gmsh.model.getBoundary([(2, face)], oriented=False)]
            corners = [
                gmsh.model.getValue(0, t, []) for _, t in gmsh.model.getBoundary([(2, face)], False, False, True)
            ]
            for q in np.asarray(points, float).reshape(-1, 3):
                near = _nearest(1, curves, [q], tol)[1][0] < tol
                if near and all(np.linalg.norm(q - np.asarray(x)) >= tol for x in corners + kept):
                    kept.append(q)
            face = _split(face, kept)
        mids = []
        for _, c in gmsh.model.getBoundary([(2, face)], oriented=False):
            lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, abs(c)))
            mids.append(gmsh.model.getValue(1, abs(c), [(lo + hi) / 2]))
        box = np.reshape(gmsh.model.getBoundingBox(2, face), (2, 3))
        centre = np.array(gmsh.model.occ.getCenterOfMass(2, face), float)
        normal = np.array(gmsh.model.getNormal(face, gmsh.model.getParametrization(2, face, centre.tolist())), float)
    finally:
        gmsh.model.remove()
        _back_to(main)
    return box, np.array(mids, float).reshape(-1, 3), centre, normal / np.linalg.norm(normal), kept


def _split(face, points):
    """The profile face (current model) with its boundary curves split at points (on them, not on a corner), or the
    face itself without points."""
    if not len(points):
        return face
    occ = gmsh.model.occ
    out, _ = occ.fragment([(2, face)], [(0, occ.addPoint(*map(float, q))) for q in points])
    occ.synchronize()
    faces = [t for d, t in out if d == 2]
    if len(faces) != 1:
        raise JobError(f"splitting the swept profile at the body's edges gave {len(faces)} faces, not one")
    return faces[0]


def _crossings(vol, centre, normal, tol):
    """The points where the curves of vol that do not lie in the profile's plane (through centre, normal) meet it:
    where the section must have a node (a seam circle crossing a ring's profile), wherever its own corners are."""
    faces = [(2, abs(t)) for _, t in gmsh.model.getBoundary([(3, vol)], oriented=False)]
    curves = list(dict.fromkeys(abs(t) for _, t in gmsh.model.getBoundary(faces, False, False)))
    out = []
    for c in curves:
        lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, c))

        def at(v):
            return np.reshape(gmsh.model.getValue(1, c, list(np.atleast_1d(v))), (-1, 3))

        u = np.linspace(lo, hi, 129)
        d = (at(u) - centre) @ normal
        if (np.abs(d) < tol).all():  # in the plane: a curve of the profile itself
            continue
        far = np.where(np.abs(d) >= tol)[0]  # the samples off the plane; a crossing lies between two of opposite sides
        crossed = [(i, j) for i, j in zip(far, far[1:]) if d[i] * d[j] < 0]
        inside = np.zeros(len(u), bool)
        for i, j in crossed:
            inside[i + 1 : j] = True
        out += list(at(u[(np.abs(d) < tol) & ~inside]))  # in the plane without crossing it: an end, or a touch
        for i, j in crossed:
            a, b = u[i], u[j]
            for _ in range(60):  # bisection on the distance to the plane
                m = 0.5 * (a + b)
                if ((at(m)[0] - centre) @ normal) * d[i] <= 0:
                    b = m
                else:
                    a = m
            out.append(at(0.5 * (a + b))[0])
    return np.array(out, float).reshape(-1, 3)


def _local(t, points, within=None, grid=64, steps=10):
    """points projected onto face t without gmsh's own projection, which takes about a millisecond a point on a face
    outside QUICK: from the nearest of grid x grid points of the face, Gauss-Newton steps on the face's parameters,
    kept within its bounds. Returns the points reached on the face, their parameters, and which of them the steps
    settled on. A point on the face can be missed (a start on the wrong side of a seam): _nearest asks gmsh for
    those. With within, only the points that can be that near the face are tried (the others come back as they are,
    not settled): those in the box of the grid's points, widened by within and by the grid's largest steps (the face
    lies between its grid points; gmsh's own box of such a face can be tighter than the face)."""
    every = np.asarray(points, float).reshape(-1, 3)
    out = every.copy(), np.zeros((len(every), 2)), np.zeros(len(every), bool)
    if not len(every):
        return out
    lo, hi = (np.asarray(b, float) for b in gmsh.model.getParametrizationBounds(2, t))

    def at(u):
        return np.reshape(gmsh.model.getValue(2, t, u.ravel().tolist()), (-1, 3))

    g = np.linspace(0.0, 1.0, grid)
    uv = lo + np.stack(np.meshgrid(g, g, indexing="ij"), axis=-1).reshape(-1, 2) * (hi - lo)
    S = at(uv)
    tried = np.arange(len(every))
    if within is not None:
        G = S.reshape(grid, grid, 3)
        pad = within + sum(float(np.linalg.norm(np.diff(G, axis=k), axis=2).max()) for k in (0, 1))
        tried = np.where(np.all((every >= S.min(axis=0) - pad) & (every <= S.max(axis=0) + pad), axis=1))[0]
        if not len(tried):
            return out
    pts = every[tried]
    far = (S**2).sum(axis=1)  # |S - p|^2 without |p|^2, in slices of 1000 points
    u = np.vstack([uv[(far - 2 * pts[a : a + 1000] @ S.T).argmin(axis=1)] for a in range(0, len(pts), 1000)])
    still = 1e-9 * float(np.linalg.norm(S.max(axis=0) - S.min(axis=0)))  # a step this short has settled
    settled = np.zeros(len(pts), bool)
    for _ in range(steps):
        rows = np.where(~settled)[0]
        if not len(rows):
            break
        D = np.reshape(gmsh.model.getDerivative(2, t, u[rows].ravel().tolist()), (-1, 2, 3))
        A, b = np.einsum("nij,nkj->nik", D, D), np.einsum("nij,nj->ni", D, pts[rows] - at(u[rows]))
        det = A[:, 0, 0] * A[:, 1, 1] - A[:, 0, 1] ** 2
        ok = det > 0
        step = np.zeros((len(rows), 2))
        step[ok, 0] = (A[ok, 1, 1] * b[ok, 0] - A[ok, 0, 1] * b[ok, 1]) / det[ok]
        step[ok, 1] = (A[ok, 0, 0] * b[ok, 1] - A[ok, 0, 1] * b[ok, 0]) / det[ok]
        new = np.clip(u[rows] + step, lo, hi)
        moved = np.linalg.norm((new - u[rows])[:, :, None] * D, axis=(1, 2))  # about the distance along the face
        u[rows] = new
        settled[rows[moved < still]] = True
    out[0][tried], out[1][tried], out[2][tried] = at(u), u, settled
    return out


def _around(c, points, within, samples=64):
    """Which of points can be within `within` of curve c: those in the box of samples points of the curve, widened by
    within and by the largest step between them (the curve lies between its samples; gmsh's own box is not relied
    on)."""
    lo, hi = gmsh.model.getParametrizationBounds(1, c)
    S = np.reshape(gmsh.model.getValue(1, c, np.linspace(lo[0], hi[0], samples).tolist()), (-1, 3))
    pad = within + float(np.linalg.norm(np.diff(S, axis=0), axis=1).max())
    return np.all((points >= S.min(axis=0) - pad) & (points <= S.max(axis=0) + pad), axis=1)


def _nearest(dim, tags, points, tol, on_only=False):
    """For each point: the nearest of the dim-entities tags, the distance, the point on it and, for the points that lie
    on it within tol, its parameters (0 for the others). An entity whose bounding box holds the point comes first (of
    coplanar faces or collinear curves, about as near, the one the point is on), then the nearest; gmsh's box of an
    OCC B-spline or torus face can be tighter than the face, so a point outside every box gets the nearest entity, and
    an entity the point is on (within tol) is never given up for one it is not on, whatever their boxes. A face
    outside QUICK is asked through _local, for the points near it that no entity holds on it yet; gmsh's own
    projection onto such a face is only for the points left on no entity after that. on_only: the caller wants only
    the points that lie on an entity (within tol); the others then come back with any distance of tol or more (inf
    for none), as a curve is asked only for the points near it (_around). The points on an entity get what they get
    without on_only."""
    pts = np.asarray(points, float).reshape(-1, 3)
    best, rank, out = np.full(len(pts), np.inf), np.full(len(pts), np.inf), np.ones(len(pts), bool)
    tag, xyz, par = np.zeros(len(pts), int), pts.copy(), np.zeros((len(pts), 2))
    known = np.zeros(len(pts), bool)  # par is the point's, from _local
    slow = [t for t in tags if dim == 2 and gmsh.model.getType(2, t) not in QUICK]

    def offer(t, rows, x, u=None):
        d = np.linalg.norm(x - pts[rows], axis=1)
        box = np.reshape(gmsh.model.getBoundingBox(dim, t), (2, 3))
        inside = np.all((pts[rows] >= box[0] - tol) & (pts[rows] <= box[1] + tol), axis=1)
        r = np.maximum(d, tol)
        old = (inside & out[rows]) | ((inside != out[rows]) & (r < rank[rows]))  # inside before outside, then nearer
        # an entity the point is on is kept against one it is not on: gmsh's box of a torus face can miss a point of
        # the face that the box of another face (the next turn of a coil) holds
        on, held = d < tol, best[rows] < tol
        better = (on & ~held) | ((on == held) & old)
        k = rows[better]
        rank[k], best[k], tag[k], xyz[k], out[k], known[k] = r[better], d[better], t, x[better], ~inside[better], False
        if u is not None:
            par[k], known[k] = u[better], True

    def loose():  # the points no entity holds: on it, inside its box (nothing after takes such a point)
        return np.where(out | (best >= tol))[0]

    everything = np.arange(len(pts))
    for t in tags:
        if t in slow:
            rows = loose()
            x, u, settled = _local(t, pts[rows], tol)
            hit = settled & (np.linalg.norm(x - pts[rows], axis=1) < tol)
            offer(t, rows[hit], x[hit], u[hit])
        elif dim == 0:
            offer(t, everything, np.tile(gmsh.model.getValue(0, t, []), (len(pts), 1)))
        elif dim == 1 and on_only:
            rows = np.where(_around(t, pts, tol))[0]
            if len(rows):
                offer(t, rows, np.reshape(gmsh.model.getClosestPoint(1, t, pts[rows].ravel().tolist())[0], (-1, 3)))
        else:
            offer(t, everything, np.reshape(gmsh.model.getClosestPoint(dim, t, pts.ravel().tolist())[0], (-1, 3)))
    rows = loose() if slow else everything[:0]
    for t in slow if len(rows) else ():
        offer(t, rows, np.reshape(gmsh.model.getClosestPoint(2, t, pts[rows].ravel().tolist())[0], (-1, 3)))
    for t in np.unique(tag[(best < tol) & ~known]) if dim else ():
        # getClosestPoint's parameters are garbage on OCC curves (gmsh 4.15): ask for them at the point found;
        # only on the entity, as a point far off a face makes gmsh's inverse mapping fail slowly
        on = (tag == t) & (best < tol) & ~known
        par[on, :dim] = np.reshape(gmsh.model.getParametrization(dim, int(t), xyz[on].ravel().tolist()), (-1, dim))
    return tag, best, xyz, par


def _once(faces):
    """The faces (rows of node indexes) that only one cell has."""
    _, inverse, count = np.unique(np.sort(faces, axis=1), axis=0, return_inverse=True, return_counts=True)
    return faces[count[inverse.ravel()] == 1]


_KEPT = {}  # what the first pass of a job found, for the next (_kept)


def _kept(key, entities, make):
    """make()'s result, made once for key and entities ((dim, tag) pairs). meshcommon.run meshes a job again from the
    start in a fresh gmsh (after PyramidsFailed, AirFailed), which builds the same model: what took long to find on
    its entities is kept for that pass. The entities' kinds and boxes are part of the key, so another model, or the
    same tags on other shapes, makes it anew."""
    shapes = tuple((d, t, gmsh.model.getType(d, t), *np.round(gmsh.model.getBoundingBox(d, t), 9)) for d, t in entities)
    key = (key, shapes)
    if key not in _KEPT:
        _KEPT[key] = make()
    return _KEPT[key]


def _section(entry, solid_index, real_curves, folder, options, points):
    """section_mesh's section, kept for the next pass of the job (_kept): gmsh does not mesh a section with a skin
    the same way twice, and _join keeps its work only for the same swept mesh. Made anew when anything the section
    is made from differs: the entry, the options, the split points, or a .brep file of the job's folder."""
    breps = sorted(f for f in os.listdir(folder) if f.endswith(".brep"))
    files = tuple((f, s.st_size, s.st_mtime_ns) for f in breps for s in [os.stat(os.path.join(folder, f))])
    sizes = tuple(gmsh.option.getNumber(o) for o in SIZE_OPTIONS)  # section_mesh meshes with the current ones
    made = (repr(entry), solid_index, tuple(real_curves), os.path.abspath(folder), files, repr(options), sizes)
    return _kept(
        ("section", made, np.asarray(points, float).tobytes()),
        [],
        lambda: section_mesh(entry, solid_index, real_curves, folder, options, points),
    )


def _join(vol, V, cells, name):
    """Classify the swept mesh (V, cells from sweep) on vol and its faces, curves and points: each boundary node on
    the entity it lies on (projected onto it), each boundary face on a face, each boundary edge on a curve.
    Returns add(dim), which puts the nodes and elements of dimension dim into the model. Kept for the next pass of
    the job (_kept): add works on the same entities of a rebuilt model."""
    faces = [abs(t) for _, t in gmsh.model.getBoundary([(3, vol)], oriented=False)]
    curves = list(dict.fromkeys(abs(t) for _, t in gmsh.model.getBoundary([(2, f) for f in faces], False, False)))
    points = list(dict.fromkeys(abs(t) for _, t in gmsh.model.getBoundary([(1, c) for c in curves], False, False)))
    entities = [(3, vol)] + [(d, t) for d, ents in ((2, faces), (1, curves), (0, points)) for t in ents]
    mesh = (V.tobytes(), tuple((k, np.asarray(c).tobytes()) for k, c in sorted(cells.items())))
    return _kept(("join", name, mesh), entities, lambda: _classified(vol, faces, curves, points, V, cells, name))


def _classified(vol, faces, curves, points, V, cells, name):
    """_join's work: add(dim) for the swept mesh on vol, whose faces, curves and points are given."""
    tol = TOL * float(np.linalg.norm(V.max(axis=0) - V.min(axis=0)))
    hexes, prisms = cells[5], cells[6]
    quads = _once(np.vstack([hexes[:, f] for f in HEX_QUADS] + [prisms[:, f] for f in PRISM_QUADS]))
    tris = _once(np.vstack([prisms[:, f] for f in PRISM_TRIS]))
    dim, tag = np.full(len(V), 3), np.full(len(V), vol)
    X, U = V.copy(), np.zeros((len(V), 2))
    rest = np.unique(np.concatenate([quads.ravel(), tris.ravel()]))
    for d, ents in ((0, points), (1, curves), (2, faces)):
        t, dist, x, u = _nearest(d, ents, V[rest], tol, on_only=d == 1)  # only the nodes on a curve are used
        on = dist < tol
        if d == 2 and not on.all():
            off = float(dist.max())
            raise JobError(f"Swept Body {name}: its swept mesh does not fit the body ({off:.3g} mm off its surface)")
        idx = rest[on]
        dim[idx], tag[idx], X[idx], U[idx] = d, t[on], x[on], u[on]
        rest = rest[~on]
    missing = set(points) - set(tag[dim == 0].tolist())
    if missing:
        at = _at(0, min(missing))
        raise JobError(f"Swept Body {name}: its swept mesh has no node on the corner at {at}")

    def surface_of(f):  # the face of its nodes on a face, else the face nearest its centre
        on = dim[f] == 2
        out = tag[f[np.arange(len(f)), np.argmax(on, axis=1)]]
        none = ~on.any(axis=1)
        if none.any():
            out[none] = _nearest(2, faces, X[f[none]].mean(axis=1), tol)[0]
        return out

    def along_normal(f, where):  # turned as the faces they lie on, as gmsh meshes a face
        f = f.copy()
        for t in np.unique(where):
            rows = np.where(where == t)[0]
            p = X[f[rows]]
            # the normal at a node of the face that lies on t (its parameters are known): projecting the face's
            # centre, which is off a curved t, is slow on a B-spline face
            own = (dim[f[rows]] == 2) & (tag[f[rows]] == t)
            uv = U[f[rows, np.argmax(own, axis=1)]]
            bare = ~own.any(axis=1)  # every node on t's curves: at the centre after all
            if bare.any():
                centres = p[bare].mean(axis=1).ravel().tolist()
                uv[bare] = np.reshape(gmsh.model.getParametrization(2, int(t), centres), (-1, 2))
            n = np.reshape(gmsh.model.getNormal(int(t), uv.ravel().tolist()), (-1, 3))
            turned = np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), n) < 0
            f[rows[turned]] = f[rows[turned]][:, ::-1]
        return f

    on_face = {k: (along_normal(f, w), w) for k, f in ((4, quads), (3, tris)) for w in [surface_of(f)]}
    sides = [np.stack([f[:, k], f[:, (k + 1) % f.shape[1]]], axis=1) for f in (quads, tris) for k in range(f.shape[1])]
    edges = np.unique(np.sort(np.vstack(sides), axis=1), axis=0)
    edges = edges[(dim[edges] <= 1).all(axis=1)]
    line = np.zeros(len(edges), int)  # the curve each edge lies on, 0 for none
    for c in curves:
        ends = (dim[edges] == 0) | ((dim[edges] == 1) & (tag[edges] == c))
        cand = np.where((line == 0) & ends.all(axis=1))[0]
        if not len(cand):
            continue
        e = edges[cand]
        a, b = X[e[:, 0]], X[e[:, 1]]
        good = _nearest(1, [c], (a + b) / 2, tol)[1] < tol + 0.15 * np.linalg.norm(b - a, axis=1)  # an arc's chord
        for k in (0, 1):  # a node on a point: the point must be on the curve
            p = dim[e[:, k]] == 0
            if p.any():
                good[p] &= _nearest(1, [c], X[e[p, k]], tol)[1] < tol
        line[cand[good]] = c
    chain = {c: _along(c, edges[line == c], dim, U, X, tol) for c in curves}
    used = np.concatenate([where for _, where in on_face.values()])
    for d, ents, on in ((1, curves, line), (2, faces, used)):
        bare = [t for t in ents if t not in set(on.tolist())]
        if bare:
            kind = "edge" if d == 1 else "face"
            raise JobError(f"Swept Body {name}: its swept mesh misses the {kind} at {_at(d, bare[0])}")
    node = np.zeros(len(V), np.int64)

    def add(d):
        start = int(gmsh.model.mesh.getMaxNodeTag()) + 1  # Mesh.Renumber is off: gmsh numbers on from the max
        element = [int(gmsh.model.mesh.getMaxElementTag()) + 1]
        for t in {0: points, 1: curves, 2: faces, 3: [vol]}[d]:
            idx = np.where((dim == d) & (tag == t))[0]
            if d == 1:  # in the curve's direction, as gmsh's own 1D mesh
                idx = idx[np.argsort(U[idx, 0])]
            node[idx] = np.arange(start, start + len(idx))
            start += len(idx)
            par = U[idx, :d].ravel().tolist() if d in (1, 2) else []
            gmsh.model.mesh.addNodes(d, t, node[idx].tolist(), X[idx].ravel().tolist(), par)

        def put(t, etype, conn):
            if len(conn):
                n = len(conn)
                tags = list(range(element[0], element[0] + n))
                gmsh.model.mesh.addElementsByType(t, etype, tags, node[conn].ravel().tolist())
                element[0] += n

        if d == 0:
            for p in points:
                put(p, 15, np.where((dim == 0) & (tag == p))[0][:1].reshape(-1, 1))
        elif d == 1:
            for c in curves:
                put(c, 1, chain[c])
        elif d == 2:
            for f in faces:
                for conn, where in on_face.values():
                    put(f, 3 if conn.shape[1] == 4 else 2, conn[where == f])
        else:
            put(vol, 5, hexes)
            put(vol, 6, prisms)

    return add


def _along(c, lines, dim, U, X, tol):
    """The lines on curve c in its direction, each from its lower to its higher parameter: gmsh meshes a face from
    its curves' lines in that order. A node on a point takes the parameter of the curve's end there (the nearer one
    to the line's other node on a closed curve)."""
    lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, c))
    ends = [(u, np.array(gmsh.model.getValue(1, c, [u]))) for u in (lo, hi)]
    u = np.where(dim[lines] == 1, U[lines, 0], np.nan)
    for i, k in zip(*np.where(dim[lines] == 0)):
        near = [v for v, at in ends if np.linalg.norm(at - X[lines[i, k]]) < tol] or [lo, hi]
        other = u[i, 1 - k] if not np.isnan(u[i, 1 - k]) else (lo, hi)[k]
        u[i, k] = min(near, key=lambda v: abs(v - other))
    lines = np.where((u[:, 0] > u[:, 1])[:, None], lines[:, ::-1], lines)
    return lines[np.argsort(np.minimum(u[:, 0], u[:, 1]))]


def _at(dim, tag):
    """The lowest corner of an entity's bounding box, for messages."""
    return "(" + ", ".join(f"{c:g}" for c in gmsh.model.getBoundingBox(dim, tag)[:3]) + ")"


def _swept_box(box, chain):
    """The bounding box (2 x 3) of the profile swept along the pieces (chain, from _chain): of its box's corners (box:
    the profile's bounding box) at each end of a straight piece and every 10 degrees of a revolved one, plus its
    end."""
    corners = np.array([[box[i, 0], box[j, 1], box[k, 2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
    swept = [corners]
    for piece, rc, length, start in chain:
        n = max(1, math.ceil(float(piece.get("angle", 0.0)) / 10 - 1e-9))
        swept += [_moved(corners, t @ start) for t in stations(piece, np.linspace(0, length, n + 1)[1:], rc)]
    swept = np.vstack(swept)
    return np.array([swept.min(axis=0), swept.max(axis=0)])


def _volume_of(tags, swept, name):
    """Of the volumes tags, the one whose bounding box is nearest swept (the profile's, from _swept_box)."""
    if not tags:
        raise JobError(f"Swept Body {name}: it has more solids than volumes in the model")
    off = [np.abs(np.reshape(gmsh.model.getBoundingBox(3, t), (2, 3)) - swept).max() for t in tags]
    return tags[int(np.argmin(off))]


def _face_shape(tag):
    """(centre of mass + bounding box, area) of an OCC face: how _same_face tells faces apart."""
    occ = gmsh.model.occ
    return list(occ.getCenterOfMass(2, tag)) + list(occ.getBoundingBox(2, tag)), occ.getMass(2, tag)


def _same_face(a, b, size):
    """True when two _face_shape results are one face, within TOL x size (the body's size)."""
    tol = TOL * size
    return max(abs(x - y) for x, y in zip(a[0], b[0])) <= tol and abs(a[1] - b[1]) <= tol * size


def _real_faces(entry, folder, faces, neighbours, size):
    """The real faces of a swept cell (an entry with "free_faces", the files of its faces toward the free side), of
    faces, its volume's: those that are one of the files (_same_face, size: the volume's size) or lie on one (the cell
    model split it), and those it shares with another cell object (neighbours: their volumes; not the images of
    copies), as an ordinary Study's real_boundary counts a face against another body. Its seams with its copies and the
    cuts of the domain are not real."""
    real = {f for f in faces if set(gmsh.model.getAdjacencies(2, f)[0]) & set(neighbours)}
    return real | _on_files(entry, folder, "free_faces", [f for f in faces if f not in real], size)


def _on_files(entry, folder, key, faces, size):
    """Of faces, those that are one of the face files of entry[key] (_same_face, size: the volume's size) or lie on
    one (the cell model split it)."""
    if not entry.get(key) or not faces:
        return set()
    tol = TOL * size
    shapes = {f: _face_shape(f) for f in faces}
    points = {f: gmsh.model.getClosestPoint(2, f, shapes[f][0][:3])[0] for f in faces}
    found = set()
    main = gmsh.model.getCurrent()
    gmsh.model.add(f"swept {key} {entry['name']}")
    try:
        files = [t for rel in entry.get(key, []) for _, t in import_brep(os.path.join(folder, rel), 2)]
        gmsh.model.occ.synchronize()
        for t in files:
            shape = _face_shape(t)
            box = np.reshape(shape[0][3:], (2, 3))
            for f in faces:
                if f in found:
                    continue
                p = np.asarray(points[f], float)
                on = ((p >= box[0] - tol) & (p <= box[1] + tol)).all() and (
                    np.linalg.norm(np.asarray(gmsh.model.getClosestPoint(2, t, list(p))[0]) - p) < tol
                )
                if _same_face(shapes[f], shape, size) or (on and shapes[f][1] <= shape[1] + tol * size):
                    found.add(f)
    finally:
        gmsh.model.remove()
        _back_to(main)
    return found


def _cuts(piece, rc, length, start, section, points, tol):
    """The path lengths (at rc) along the turned piece where it must have a station: of points (the volume's corners),
    those on the piece, each at its angle about the piece's axis from where the piece starts (or that angle plus whole
    turns, on a helix of more than one). A point is on the piece when, moved back by the piece to its start, it lies in
    the box of the section where the piece starts. A helical piece's corners: _helical_cuts."""
    if float(piece["advance"]):
        return _helical_cuts(piece, rc, length, start, section, points, tol)
    axis = np.asarray(piece["axis"], float)
    axis = axis / np.linalg.norm(axis)
    origin = np.asarray(piece["origin"], float)
    xyz = np.asarray(section.xyz, float)
    lo, hi = xyz.min(axis=0) - tol, xyz.max(axis=0) + tol
    r0 = _moved([xyz.mean(axis=0)], start)[0] - origin
    r0 -= axis * axis.dot(r0)
    per_radian = length / math.radians(float(piece["angle"]))  # rc on a revolved piece
    turns = math.ceil(float(piece["angle"]) / 360 - 1e-9)
    out = []
    for q in np.asarray(points, float).reshape(-1, 3):
        d = q - origin
        d -= axis * axis.dot(d)
        if np.linalg.norm(d) < tol:
            continue
        phi = math.atan2(axis.dot(np.cross(r0, d)), r0.dot(d)) % (2 * math.pi)
        for turn in range(turns):
            arc = (phi + 2 * math.pi * turn) * per_radian
            if not tol < arc < length - tol:
                continue
            back = _moved([q], np.linalg.inv(stations(piece, [arc], rc)[0] @ start))[0]
            if ((back >= lo) & (back <= hi)).all():
                out.append(arc)
    return out


def _helical_cuts(piece, rc, length, start, section, points, tol):
    """_cuts on a helical piece, whose station planes are tilted to its axis (so a corner's angle about the axis is not
    its station's): of points, those on the piece, each at the path length where the station plane passes through it,
    found by bisection between samples (72 per turn) of its distance to the plane. A point is on the piece when, moved
    back by the piece to its start, it lies in the box of the section where the piece starts."""
    xyz = np.asarray(section.xyz, float)
    lo, hi = xyz.min(axis=0) - tol, xyz.max(axis=0) + tol
    centre = xyz.mean(axis=0)
    normal = np.linalg.svd(xyz - centre)[2][-1]  # the section's plane

    def back(q, at):  # q moved back to the start section by the piece's stations at the path lengths at
        return [_moved([q], np.linalg.inv(t @ start))[0] for t in stations(piece, at, rc)]

    samples = np.linspace(0.0, length, 72 * math.ceil(float(piece["angle"]) / 360 - 1e-9) + 1)
    out = []
    for q in np.asarray(points, float).reshape(-1, 3):
        f = np.array([(p - centre) @ normal for p in back(q, samples)])
        for i in np.flatnonzero(f[:-1] * f[1:] <= 0):
            a, b = samples[i], samples[i + 1]
            for _ in range(60):
                m = 0.5 * (a + b)
                if ((back(q, [m])[0] - centre) @ normal) * f[i] > 0:
                    a = m
                else:
                    b = m
            s = 0.5 * (a + b)
            p = back(q, [s])[0]
            if tol < s < length - tol and ((p >= lo) & (p <= hi)).all():
                out.append(s)
    return out


def _merged(cuts, length, step):
    """The cuts at least half a step from either end and from each other (a nearer one is merged into the station
    beside it, so no sliver station is left)."""
    kept = []
    for c in sorted(cuts):
        if step / 2 <= c <= length - step / 2 and all(abs(c - k) >= step / 2 for k in kept):
            kept.append(c)
    return kept


def _flat(V, cells):
    """The number of cells (from sweep) that are flat or turned inside out: a triple product at their first node not
    above 1e-9 times the product of its edges' lengths."""
    n = 0
    for etype, c in cells.items():
        if len(c):
            a, b, e = (V[c[:, k]] - V[c[:, 0]] for k in JACOBIAN[etype])
            scale = np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1) * np.linalg.norm(e, axis=1)
            n += int((_volume(V, c, etype) <= 1e-9 * scale).sum())
    return n


def _transforms(entry, section, chain, closed, vol, tol):
    """The stations along the solid's pieces (chain, from _chain), as _path makes them: a station each path size, and
    on each turned piece at each of the volume's corners on it. A closed ring has no ends and no last station (it is
    the first)."""
    corners = [gmsh.model.getValue(0, t, []) for _, t in gmsh.model.getBoundary([(3, vol)], False, False, True)]
    cuts = [_cuts(p, rc, n, start, section, corners, tol) if rc else [] for p, rc, n, start in chain]
    out = _path(chain, float(entry["path_size"]), cuts)
    return out[:-1] if closed else out


def _path(chain, size, cuts=None):
    """The stations along the pieces (chain, from _chain), made per piece: every path size; on a turned piece at least
    one per MIN_TURN and one at each of its cuts (path lengths along it). Each joint is a station, once."""
    out = []
    for i, (piece, rc, length, start) in enumerate(chain):
        angle = float(piece.get("angle", 0.0))
        here = cuts[i] if cuts else []
        if angle and float(piece["advance"]):  # a helix: no sliver beside an end or a cut (revolved pieces as before)
            here = _merged(here, length, min(size, length / max(1, math.ceil(angle / MIN_TURN - 1e-9))))
        if angle:  # a station at each corner of the body on the piece, at least one per MIN_TURN
            positions = turned_positions(length, angle, size, here)
        else:
            positions = graded_positions(length, size)
        steps = [t @ start for t in stations(piece, positions, rc)]
        out += steps if i == 0 else steps[1:]  # pieces join at shared stations
    return out


def apply_swept(job, folder, body_vols):
    """The swept mesh of every solid of job["swept"], at the end of build: each solid's volume (body_vols: {MAT_ID:
    final tags}), its section meshed with the skin on the profile curves whose side faces are real surface, swept along
    its pieces and classified on the volume's entities. job["swept_tags"] gets the volumes and job["swept_add"] one
    add(dim) per volume, for meshcommon.generate. Returns the volumes. The real surface of a cell of a Symmetric Group
    (an entry with "free_faces") is that of _real_faces; the volumes marked "image" are moved copies of cells."""
    cell_vols = {t for v in job.get("volumes", []) if not v.get("image") for t in body_vols.get(v["mat_id"], [])}
    tags, adds = [], []
    options = job.get("options", {})  # applied only in generate, after this: the sizes and the section get them here
    for entry in job.get("swept", []):
        entry = scaled(entry, options)
        left = list(body_vols[entry["mat_id"]])
        for k, solid in enumerate(entry["solids"]):
            path = os.path.join(folder, solid["profile"])
            box, mids, centre, normal, _ = _profile(path, entry["name"])
            chain, closed = _chain(solid["pieces"], centre), bool(solid.get("closed", False))
            swept = _swept_box(box, chain)
            vol = _volume_of(left, swept, entry["name"])
            left.remove(vol)
            faces = [abs(t) for _, t in gmsh.model.getBoundary([(3, vol)], oriented=False)]
            tol = TOL * float(np.linalg.norm(swept[1] - swept[0]))
            free = "free_faces" in entry
            if free:
                size = float(np.linalg.norm(np.diff(np.reshape(gmsh.model.occ.getBoundingBox(3, vol), (2, 3)), axis=0)))
                real = _real_faces(entry, folder, faces, cell_vols - {vol}, size)
            else:
                real = set(real_boundary(3, [vol], job.get("bare", False)))
            points = _crossings(vol, centre, normal, tol)
            if len(points):  # split the profile where the body's edges cross it: the mids of the split curves
                _, mids, _, _, points = _profile(path, entry["name"], points, tol)
            # a profile curve is real when its side face (half way along a piece) is real in any piece
            halfway = [_moved(mids, stations(p, [0.5 * n], rc)[0] @ s) for p, rc, n, s in chain]
            beside = _kept(  # the side face of each profile curve in each piece
                ("sides", np.asarray(halfway).tobytes(), tol),
                [(2, f) for f in faces],
                # in one question: each _nearest takes samples of every spline face (pieces x faces of them)
                lambda: _nearest(2, faces, np.concatenate(halfway), tol)[0].reshape(len(halfway), -1),
            )
            sides = np.array([[f in real for f in found] for found in beside])
            is_real = sides.any(axis=0)
            if ((solid.get("section") or NO_ITEMS).get("skin") or entry["skin"]) and (sides != is_real).any():
                _note(
                    f"Swept Body {entry['name']}: a side of MAT_ID {entry['mat_id']} is a cut in one piece and real in"
                    " another; it gets the skin everywhere"
                )
            section = _section(entry, k, [int(i) for i in np.flatnonzero(is_real)], folder, options, points)
            transforms = _transforms(entry, section, chain, closed, vol, tol)
            V, cells = sweep(section, transforms, closed)
            flat = _flat(V, cells)
            if flat:
                raise JobError(
                    f"Swept Body {entry['name']}: {flat} of its swept cells are flat or inside out; make its Path Size"
                    " smaller"
                )
            adds.append(_join(vol, V, cells, entry["name"]))
            tags.append(vol)
    job["swept_tags"], job["swept_add"] = tags, adds
    return tags
