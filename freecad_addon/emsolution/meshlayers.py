"""Prism layers for a 3D skin: grow layers of prisms inward from a body's surface mesh, and fill the core inside them
with tetrahedra. Each surface node moves inward along its direction (directions: the mitre of its faces' CAD normals,
its sideways part spread along the curves and over the faces); on a planar cut face (a face on the model boundary or a
seam) the layer ends in the face's plane, and the face gets the prisms' side quads and a triangulated cap inside the
inner rim; where two cuts meet, the layers run along their edge, whose nodes both caps share. The caps and the core are
meshed in gmsh sub-models. Runs in the mesher process; never import FreeCAD here."""

import math
import os
import sys
from collections import namedtuple
from dataclasses import dataclass, field

import gmsh
import numpy as np

from meshfrozen import _options
from meshcommon import _note

try:
    import layerrules  # the mesher process finds its neighbours by bare name
except ImportError:  # imported as emsolution.meshlayers
    from . import layerrules

RATIO = 1.2  # the growth of the layers away from the surface

# A cut face's rim: plane_normal, the unit (3,) normal of its plane; edges, (k, 2) node indexes into X of the rim's
# segments (one or more closed loops, the outer one and the holes')
Rim = namedtuple("Rim", "plane_normal edges")

# An edge between two cut faces (a quarter rod's axis): faces, the two cut face tags; ends, its two ends, each an index
# into X (a node of the real surface, whose layers run along the edge) or (CAD point, (3,) xyz) (a corner where only
# cuts meet, whose node is kept)
Meet = namedtuple("Meet", "faces ends")

# The options every sub-model sets: gmsh options are global, so they are put back after it
CAP_OPTIONS = {
    "Mesh.MeshOnlyVisible": 0,
    "Mesh.MeshOnlyEmpty": 0,
    "Mesh.MeshSizeMin": 0,
    "Mesh.MeshSizeExtendFromBoundary": 1,
    "Mesh.MeshSizeFromPoints": 1,
    "Mesh.MeshSizeFromCurvature": 0,
    "Mesh.Algorithm": 6,
    "Mesh.RecombineAll": 0,
    "Mesh.ElementOrder": 1,
    "Mesh.SubdivisionAlgorithm": 0,
}
CORE_OPTIONS = {
    "Mesh.MeshOnlyVisible": 0,
    "Mesh.MeshOnlyEmpty": 0,
    "Mesh.MeshSizeMin": 0,
    "Mesh.MeshSizeExtendFromBoundary": 0,
    "Mesh.MeshSizeFromPoints": 0,
    "Mesh.MeshSizeFromCurvature": 0,
    "Mesh.Algorithm3D": 1,
    "Mesh.Recombine3DAll": 0,
    "Mesh.ElementOrder": 1,
    "Mesh.SubdivisionAlgorithm": 0,
}


class LayerFailed(Exception):
    """The layers could not be built: kind "fold" (a prism is inside out), "core" (gmsh could not fill the core;
    detail is its message), "directions" (an error in directions), "error" (any other error while they were built; its
    message) or a key of layerrules.REASONS (_check refused the body once its seams were known)."""

    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


@dataclass
class Layered:
    """The layers and the core of one body. coords (N, 3): the new nodes; where (N,): (3, 0) for a node in the volume,
    (2, face tag) for one on a cut face, (1, curve tag) for one on an edge between two cuts or (0, point tag) for a
    corner where only cuts meet (the model's node there, kept); prisms (p, 6) and tets (t, 4): node indexes counting X
    then coords; faces: {cut face tag: (quads (a, 4), triangles (b, 3))} and lines: {curve tag of an edge between two
    cuts: its segments (k, 2) end to end}, indexed the same way."""

    coords: np.ndarray
    where: list
    prisms: np.ndarray
    tets: np.ndarray
    faces: dict = field(default_factory=dict)
    lines: dict = field(default_factory=dict)


def heights(depth, per_depth, layer, ratio=RATIO):
    """The cumulative heights of the layers: steps depth / per_depth growing by ratio, as many (at least one) as make
    the sum nearest layer * depth, scaled so the last one is exactly layer * depth."""
    total, step, out = layer * depth, depth / per_depth, []
    while not out or out[-1] < total:
        out.append((out[-1] if out else 0.0) + step)
        step *= ratio
    if len(out) > 1 and total - out[-2] <= out[-1] - total:
        out.pop()
    return [h * total / out[-1] for h in out]


def _unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def folded(layers, tris):
    """The number of prisms between successive layers (lists of (n, 3) coordinates, the first the surface) that are
    inside out: a corner volume <= 0 at any of the three corners of the bottom or the top triangle."""
    bad = np.zeros((len(layers) - 1, len(tris)), dtype=bool)
    for k in range(len(layers) - 1):
        lo, hi = layers[k], layers[k + 1]
        for i, j, m in ((0, 2, 1), (2, 1, 0), (1, 0, 2)):  # the bottom (a, c, b) of an outward (a, b, c), as the prism
            a, b, c = tris[:, i], tris[:, j], tris[:, m]
            up = hi[a] - lo[a]
            bottom = np.einsum("ij,ij->i", np.cross(lo[b] - lo[a], lo[c] - lo[a]), up)
            top = np.einsum("ij,ij->i", np.cross(hi[b] - hi[a], hi[c] - hi[a]), up)
            bad[k] |= ~(bottom > 0) | ~(top > 0)  # a NaN volume counts too
    return int(bad.sum())


class _SubModel:
    """A gmsh model of its own for one step: the options set and the caller's model current again afterwards, the
    sub-model removed."""

    def __init__(self, name, options):
        self.name, self.options = name, options

    def __enter__(self):
        self.caller = gmsh.model.getCurrent()
        self.set = _options(self.options)
        self.set.__enter__()
        gmsh.model.add(self.name)
        return self

    def __exit__(self, *exc):
        try:
            if gmsh.model.getCurrent() == self.name:
                gmsh.model.remove()
            gmsh.model.setCurrent(self.caller)
        finally:
            self.set.__exit__(*exc)
        return False


def cap(loop, holes, size):
    """Triangulate the plane face inside the closed loop of points (k, 3) and outside the holes (each (h, 3)), with the
    loops' segments as its edges: a geo plane surface whose lines get 2 nodes each, in its own model. Each point's
    size is the mean length of its two segments, and size is the largest. Returns the interior nodes' coordinates
    (q, 3) and the triangles (t, 3), whose indexes count the loop first, then the holes in order, then the interior
    nodes."""
    rings = [np.asarray(loop, dtype=float)] + [np.asarray(h, dtype=float) for h in holes]
    with _SubModel("meshlayers_cap", {**CAP_OPTIONS, "Mesh.MeshSizeMax": size}):
        try:
            geo = gmsh.model.geo
            points, curve_loops = [], []
            for ring in rings:
                seg = np.linalg.norm(np.roll(ring, -1, axis=0) - ring, axis=1)
                lc = np.minimum((seg + np.roll(seg, 1)) / 2, size)
                tags = [geo.addPoint(*p.tolist(), meshSize=float(s)) for p, s in zip(ring, lc)]
                lines = [geo.addLine(tags[i], tags[(i + 1) % len(tags)]) for i in range(len(tags))]
                curve_loops.append(geo.addCurveLoop(lines))
                points += tags
            surface = geo.addPlaneSurface(curve_loops)
            geo.synchronize()
            for _, line in gmsh.model.getEntities(1):
                gmsh.model.mesh.setTransfiniteCurve(line, 2)
            gmsh.model.mesh.generate(2)
            index = {int(gmsh.model.mesh.getNodes(0, p)[0][0]): i for i, p in enumerate(points)}
            inner, xyz, _ = gmsh.model.mesh.getNodes(2, surface)
            index.update({int(t): len(points) + j for j, t in enumerate(inner)})
            _, nodes = gmsh.model.mesh.getElementsByType(2, surface)
            triangles = np.array([index[int(t)] for t in nodes], dtype=np.int64).reshape(-1, 3)
            coords = np.array(xyz, dtype=float).reshape(-1, 3)
        except Exception as exc:
            raise LayerFailed("core", f"the cap: {exc}") from exc
    # gmsh meshes a loop that crosses itself without an error: the triangles must cover the face once, all one way
    normal = np.cross(rings[0], np.roll(rings[0], -1, axis=0)).sum(axis=0)  # twice the loop's area along its normal
    if len(triangles) and normal.any():
        unit = _unit(normal)
        P = np.vstack(rings + [coords])
        signed = np.cross(P[triangles[:, 1]] - P[triangles[:, 0]], P[triangles[:, 2]] - P[triangles[:, 0]]) @ unit / 2
        signed = signed * (1 if signed.sum() >= 0 else -1)  # either way round, as long as all are
        area = np.linalg.norm(normal) / 2 - sum(_area(h, unit) for h in rings[1:])
        if (signed > 0).all() and area > 0 and abs(signed.sum() - area) <= 1e-6 * area:
            return coords, triangles
    raise LayerFailed("core", "the cap's rim crosses itself")


def core(inner, tris, caps, size_in, size_out):
    """Fill the closed surface made of the inner surface (nodes inner (n, 3), triangles tris) and the caps with
    tetrahedra, in a sub-model. caps: (coords, triangles) per cap, coords its interior nodes and triangles indexing
    inner first, then each cap's interior nodes in order. The size is size_in at the inner surface, growing to size_out
    at 2 * size_out from it. Returns the new interior nodes' coordinates (q, 3) and the tets (t, 4), indexing inner,
    then the caps' interior nodes, then the new nodes. A gmsh error raises LayerFailed("core")."""
    with _SubModel("meshlayers_core", {**CORE_OPTIONS, "Mesh.MeshSizeMax": size_out}):
        known = len(inner) + sum(len(c) for c, _ in caps)
        try:
            surfaces = [gmsh.model.addDiscreteEntity(2)]
            gmsh.model.mesh.addNodes(2, surfaces[0], list(range(1, len(inner) + 1)), inner.ravel().tolist())
            gmsh.model.mesh.addElementsByType(surfaces[0], 2, [], (np.asarray(tris) + 1).ravel().tolist())
            first = len(inner) + 1
            for coords, triangles in caps:
                s = gmsh.model.addDiscreteEntity(2)
                gmsh.model.mesh.addNodes(2, s, list(range(first, first + len(coords))), coords.ravel().tolist())
                gmsh.model.mesh.addElementsByType(s, 2, [], (np.asarray(triangles) + 1).ravel().tolist())
                surfaces.append(s)
                first += len(coords)
            volume = gmsh.model.geo.addVolume([gmsh.model.geo.addSurfaceLoop(surfaces)])
            gmsh.model.geo.synchronize()
            fields = gmsh.model.mesh.field
            distance = fields.add("Distance")
            fields.setNumbers(distance, "SurfacesList", [surfaces[0]])
            threshold = fields.add("Threshold")
            for name, value in (
                ("InField", distance),
                ("SizeMin", size_in),
                ("SizeMax", size_out),
                ("DistMin", 0),
                ("DistMax", 2 * size_out),
            ):
                fields.setNumber(threshold, name, value)
            fields.setAsBackgroundMesh(threshold)
            gmsh.model.mesh.generate(3)
            # the Delaunay tetrahedra come out flat here and there by chance, mostly next to a narrow strip of the
            # inner surface; Netgen's optimizer removes them and leaves the boundary's triangles as they are
            gmsh.model.mesh.optimize("Netgen")
        except Exception as exc:
            raise LayerFailed("core", str(exc)) from exc
        tags, xyz, _ = gmsh.model.mesh.getNodes(3, volume)
        _, nodes = gmsh.model.mesh.getElementsByType(4, volume)
        index = np.full(int(max(known, tags.max() if len(tags) else 0)) + 1, -1, dtype=np.int64)
        index[1 : known + 1] = np.arange(known)
        index[tags.astype(np.int64)] = known + np.arange(len(tags))
        nodes = np.asarray(nodes, dtype=np.int64)
        if len(nodes) == 0 or nodes.max() >= len(index) or (index[nodes] < 0).any():
            raise LayerFailed("core", "the core's tetrahedra changed its boundary" if len(nodes) else "no tetrahedra")
        return np.array(xyz, dtype=float).reshape(-1, 3), index[nodes].reshape(-1, 4)


def _loops(edges):
    """The closed loops of node indexes that the segments edges (k, 2) make."""
    around = {}
    for a, b in np.asarray(edges).tolist():
        around.setdefault(a, []).append(b)
        around.setdefault(b, []).append(a)
    seen, loops = set(), []
    for start in around:
        if start in seen:
            continue
        loop, prev = [start], None
        seen.add(start)
        while True:
            nxt = next((m for m in around[loop[-1]] if m != prev and (m not in seen or m == start)), None)
            if nxt is None or nxt == start:
                break
            prev = loop[-1]
            loop.append(nxt)
            seen.add(nxt)
        loops.append(loop)
    return loops


def _area(points, normal):
    """The area of the closed polygon points (k, 3) seen along normal."""
    return abs(np.cross(points, np.roll(points, -1, axis=0)).sum(axis=0) @ normal) / 2


def _transform(matrix, points):
    M = np.asarray(matrix, dtype=float).reshape(4, 4)
    return points @ M[:3, :3].T + M[:3, 3]


def _edge_nodes(meets, X, inner, size):
    """The nodes of the edges between two cuts (meets: {curve: Meet}) past the layers, for build: each corner where
    only cuts meet once, where (0, point), and between an edge's two ends (the innermost layer node of a surface node
    (X, inner (n, 3)) or a corner) new nodes about size apart, where (1, curve). Returns (coords (e, 3), where (e,),
    {curve: its nodes end to end}), the nodes counting inner, then coords. LayerFailed("fold") when the layers of an
    edge's two ends meet or pass each other."""
    n, coords, where, corner, chains = len(X), [], [], {}, {}

    def end(e):
        if isinstance(e, (int, np.integer)):
            return int(e), X[e], inner[e]
        point, xyz = e
        if point not in corner:
            corner[point] = n + len(coords)
            coords.append(np.asarray(xyz, dtype=float))
            where.append((0, point))
        return corner[point], coords[corner[point] - n], coords[corner[point] - n]

    for curve, meet in meets.items():
        (a, xa, pa), (b, xb, pb) = (end(e) for e in meet.ends)
        if (pb - pa) @ (xb - xa) <= 0:
            raise LayerFailed("fold", f"the layers of the two ends of curve {curve} meet")
        k = max(1, round(float(np.linalg.norm(pb - pa)) / size))
        chains[curve] = [a] + list(range(n + len(coords), n + len(coords) + k - 1)) + [b]
        coords += [pa + (pb - pa) * j / k for j in range(1, k)]
        where += [(1, curve)] * (k - 1)
    return np.reshape(coords, (-1, 3)), where, chains


def build(X, tris, D, rims, heights, size_in, size_out, seams=(), meets=None):
    """Grow prism layers inward from the surface X (n, 3), tris (m, 3) oriented outward (every node of X a node of
    tris), and fill the core with tetrahedra. D (n, 3): each node's direction (from directions()), layer k is
    X - heights[k] * D. rims: {cut face tag: Rim}; heights: the cumulative layer heights (from heights()). size_in
    None: the median edge of the inner surface. seams: (slave face, master face, 4x4 row-major matrix) triples; the
    slave's cap is the master's cap moved by the matrix, its nodes matched to the slave's rim by nearest point. meets:
    {curve: Meet}, the edges between two cuts: the layers of an end on the surface run along the edge, and the rest of
    it gets nodes size_out apart that the caps of both cuts take (_edge_nodes). Raises LayerFailed("fold") when a prism
    is inside out, LayerFailed("core") when the core cannot be filled. Returns a Layered."""
    X, tris, n, L = np.asarray(X, dtype=float), np.asarray(tris, dtype=np.int64), len(X), len(heights)
    D, face_of, meets = np.asarray(D, dtype=float), {}, meets or {}
    for face, rim in rims.items():
        for node in np.unique(rim.edges).tolist():
            face_of.setdefault(node, face)
    layers = [X] + [X - h * D for h in heights]
    bad = folded(layers, tris)
    if bad:
        raise LayerFailed("fold", f"{bad} prisms are inside out")
    # node k * n + i is node i of layer k; layer 0 is X itself
    prisms = np.vstack(
        [np.column_stack([k * n + tris[:, [0, 2, 1]], (k + 1) * n + tris[:, [0, 2, 1]]]) for k in range(L)]
    )
    coords = list(layers[1:])
    where = [(3, 0) if face_of.get(i) is None else (2, face_of[i]) for i in range(n)]
    for curve, meet in meets.items():  # the layers of a surface node at an edge's end lie on the edge
        for e in meet.ends:
            if isinstance(e, (int, np.integer)):
                where[e] = (1, curve)
    where = where * L
    inner = layers[L]
    if size_in is None:
        size_in = float(np.median(np.linalg.norm(inner[tris[:, [1, 2, 0]]] - inner[tris], axis=2)))
    size = np.ptp(X, axis=0).max()
    # the edges' nodes follow the inner surface in the core's numbering (and the layers in ours: node L * n + i)
    e_coords, e_where, chains = _edge_nodes(meets, X, inner, size_out)
    coords.append(e_coords)
    where += e_where
    inner = np.vstack([inner, e_coords])
    # the caps in the core's numbering: inner first, then each cap's interior nodes; a seam's master before its slave
    moved = {slave: (master, matrix) for slave, master, matrix in seams}
    caps, starts, first = {}, {}, len(inner)
    for face in [f for f in rims if f not in moved] + [f for f in rims if f in moved]:
        rim = rims[face]
        plane = _unit(np.asarray(rim.plane_normal, dtype=float))
        rim_nodes = np.unique(rim.edges)
        if face in moved:
            master, matrix = moved[face]
            m_coords, m_tris = caps[master]
            m_rim = np.unique(m_tris[m_tris < n])
            gap = np.linalg.norm(_transform(matrix, inner[m_rim])[:, None, :] - inner[None, rim_nodes, :], axis=2)
            nearest = gap.argmin(axis=1)
            if (
                len(m_rim) != len(rim_nodes)
                or len(set(nearest.tolist())) != len(nearest)
                or (gap[np.arange(len(m_rim)), nearest] > 1e-6 * size).any()
            ):
                raise LayerFailed("core", f"the rim of face {face} does not match the cap of face {master} moved")
            c_tris = m_tris.copy()
            on = c_tris < n
            c_tris[on] = rim_nodes[nearest[np.searchsorted(m_rim, c_tris[on])]]
            c_tris[~on] += first - starts[master]
            c_coords = _transform(matrix, m_coords)
        else:  # the loop: the rim's inner nodes and the edges between this cut and another, on both caps the same
            mine = [chains[c] for c, meet in meets.items() if face in meet.faces]
            edges = np.vstack([rim.edges] + [np.column_stack([ch[:-1], ch[1:]]) for ch in mine])
            loops = sorted(_loops(edges), key=lambda lp: -_area(inner[lp], plane))
            ring = np.concatenate(loops)
            c_coords, local = cap(inner[loops[0]], [inner[lp] for lp in loops[1:]], size_out)
            c_tris = np.where(local < len(ring), ring[np.minimum(local, len(ring) - 1)], local - len(ring) + first)
        # outward, away from the body: the side the triangles at the rim lie on is inside
        P = np.vstack([inner, *(c for c, _ in caps.values()), c_coords])
        normal = np.cross(P[c_tris[:, 1]] - P[c_tris[:, 0]], P[c_tris[:, 2]] - P[c_tris[:, 0]])
        near, inside = tris[np.isin(tris, rim_nodes).any(axis=1)], 1.0
        if len(near):  # none when the cut's whole rim is edges between cuts
            inside = np.sign(((X[near].mean(axis=1) - X[rim_nodes].mean(axis=0)) @ plane).sum()) or 1.0
        flip = (normal @ plane) * inside > 0
        c_tris[flip] = c_tris[flip][:, ::-1]
        caps[face], starts[face] = (c_coords, c_tris), first
        first += len(c_coords)
    c_new, tets = core(inner, tris, list(caps.values()), size_in, size_out)
    # the core's numbering is ours less the first L layers: inner node i is L * n + i, the edge, cap and core nodes
    # follow
    faces = {}
    for face, (c_coords, c_tris) in caps.items():
        e = np.asarray(rims[face].edges, dtype=np.int64)
        quads = np.vstack([np.column_stack([k * n + e, (k + 1) * n + e[:, ::-1]]) for k in range(L)])
        faces[face] = (quads, c_tris + L * n)
        coords.append(c_coords)
        where += [(2, face)] * len(c_coords)
    coords.append(c_new)
    where += [(3, 0)] * len(c_new)

    def column(i):  # an edge's end from the surface to the inner layer, or a corner's one node
        return [i + k * n for k in range(L + 1)] if i < n else [L * n + i]

    lines = {}
    for curve, ch in chains.items():
        run = column(ch[0]) + [L * n + i for i in ch[1:-1]] + column(ch[-1])[::-1]
        lines[curve] = np.column_stack([run[:-1], run[1:]])
    return Layered(np.vstack(coords), where, prisms, tets + L * n, faces, lines)


SAMPLES = 7  # the points along a curve where the normals are compared


def _signs(vol):
    """{face: +1 or -1}: the faces of vol and the sign that turns their CAD normal outward, found by stepping off a
    point inside the face along its normal (the sign of getBoundary's oriented faces is not that on OCC planes)."""
    box = np.reshape(gmsh.model.getBoundingBox(3, vol), (2, 3))
    eps = 1e-4 * float(np.linalg.norm(box[1] - box[0]))
    out = {}
    for _, t in gmsh.model.getBoundary([(3, vol)], combined=False, oriented=False):
        f, out[abs(t)] = abs(t), 1
        lo, hi = gmsh.model.getParametrizationBounds(2, f)
        grid = [
            (u, v)
            for k in (7, 15)
            for u in np.linspace(lo[0], hi[0], k)[1:-1]
            for v in np.linspace(lo[1], hi[1], k)[1:-1]
        ]
        for uv in grid:
            if gmsh.model.isInside(2, f, list(uv), parametric=True):
                p = np.array(gmsh.model.getValue(2, f, list(uv)))
                n = _unit(np.array(gmsh.model.getNormal(f, list(uv))))
                ahead, behind = (gmsh.model.isInside(3, vol, (p + s * eps * n).tolist()) for s in (1, -1))
                if ahead and not behind:
                    out[f] = -1
                break
    return out


def _curves(face):
    return list(dict.fromkeys(abs(t) for _, t in gmsh.model.getBoundary([(2, face)], combined=False, oriented=False)))


def _normals_at(face, sign, xyz):
    """The outward unit normals (k, 3) of face (sign from _signs) at the points xyz (k, 3) on it; nan where it has none
    (a cone's apex)."""
    uv = gmsh.model.getParametrization(2, face, np.asarray(xyz, dtype=float).ravel().tolist())
    with np.errstate(invalid="ignore", divide="ignore"):  # gmsh gives a zero normal at an apex
        return sign * _unit(np.reshape(gmsh.model.getNormal(face, uv), (-1, 3)))


def _along(curve):
    """SAMPLES points (k, 3) along curve, its ends included."""
    lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, curve))
    return np.reshape(gmsh.model.getValue(1, curve, np.linspace(lo, hi, SAMPLES).tolist()), (-1, 3))


def _planar(face):
    """True when face is a plane: its normal the same over a grid of its parameters."""
    lo, hi = gmsh.model.getParametrizationBounds(2, face)
    uv = [x for u in np.linspace(lo[0], hi[0], 5) for v in np.linspace(lo[1], hi[1], 5) for x in (u, v)]
    n = _unit(np.reshape(gmsh.model.getNormal(face, uv), (-1, 3)))
    return bool((n @ n[0] >= 1 - 1e-9).all())


def _layer_faces(vol, cut_against, images, extra, bare=False):
    """(real faces, cut faces, signs from _signs) of vol. A face is real when it is in extra (a cell's faces toward the
    free side) or a volume that is no image lies beyond it, unless all such volumes are in cut_against (conductors with
    a skin of their own: terminals); every other face is a cut (on the model boundary, a seam with a copy, against a
    terminal). bare: the model has no air (job["bare"]), and a face on the model boundary is real too."""
    signs = _signs(vol)
    real = []
    for f in signs:
        around = [v for v in gmsh.model.getAdjacencies(2, f)[0] if v != vol]
        beyond = [v for v in around if v not in images]
        if f in extra or (beyond and not all(v in cut_against for v in beyond)) or (bare and not around):
            real.append(f)
    return real, [f for f in signs if f not in real], signs


def _into(face, sign, curve, xyz):
    """Unit vectors (k, 3) in face's plane at the points xyz (k, 3) of its curve, square to the curve and pointing into
    the face (sign from _signs); None when a step either way from the curve's middle point is not on the face."""
    lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, curve))
    along = _unit(np.reshape(gmsh.model.getDerivative(1, curve, np.linspace(lo, hi, len(xyz)).tolist()), (-1, 3)))
    into = _unit(np.cross(along, _normals_at(face, sign, xyz)))
    # the side the face is on, from the middle point: the cross product turns the same way all along the curve
    k = len(xyz) // 2
    size = np.linalg.norm(np.ptp(np.reshape(gmsh.model.getBoundingBox(2, face), (2, 3)), axis=0))
    for s in (1, -1):
        p = xyz[k] + s * 1e-4 * size * into[k]
        if gmsh.model.isInside(2, face, list(gmsh.model.getParametrization(2, face, p.tolist())), parametric=True):
            return s * into
    return None


def _tip(face, sign):
    """The full angle in degrees at the apex of the conical face, None when it has none (an apex: a point of the face
    where it has no normal). Measured from two of its generatrices: tan(half angle) = |g1 - g2| / |n1 - n2|, g the
    unit vectors from the apex, n the normals."""
    if gmsh.model.getType(2, face) != "Cone":
        return None
    points = gmsh.model.getBoundary([(2, face)], combined=False, oriented=False, recursive=True)
    xyz = np.reshape([gmsh.model.getValue(0, p, []) for _, p in points], (-1, 3))
    apex = [x for x, n in zip(xyz, _normals_at(face, sign, xyz)) if not np.isfinite(n).all()]
    if not apex:
        return None
    lo, hi = gmsh.model.getParametrizationBounds(2, face)
    uv = [(u, v) for u in np.linspace(lo[0], hi[0], 9)[1:-1] for v in np.linspace(lo[1], hi[1], 5)[1:-1]]
    uv = [x for x in uv if gmsh.model.isInside(2, face, list(x), parametric=True)]
    P = np.reshape(gmsh.model.getValue(2, face, np.ravel(uv).tolist()), (-1, 3))
    g = _unit(P - apex[0])
    n = sign * _unit(np.reshape(gmsh.model.getNormal(face, np.ravel(uv).tolist()), (-1, 3)))
    a, b = np.unravel_index(np.argmax(np.linalg.norm(n[:, None] - n[None], axis=2)), (len(n), len(n)))
    return 2 * math.degrees(math.atan2(np.linalg.norm(g[a] - g[b]), np.linalg.norm(n[a] - n[b])))


def _check(real, cuts, signs, seam_faces=()):
    """(why, rim_face): why None when the layers can be made (spec 6), else the first reason found, in this order:
    "cut" (a cut face not flat, or meeting a real face more than CUT_DEG off square, or two cuts meeting on a curve that
    is no straight edge between two planes), "shared" (two cuts meeting on an edge that a face of another body also
    has, or one of them a seam: seam_faces, the faces of job["layer_seams"]), "sharp" (two real faces with less than
    SHARP_DEG of material at an edge), "tip" (a cone's apex under TIP_DEG), "corner" (a vertex whose mitre has a
    residual above RESIDUAL); the limits are layerrules'. rim_face: {curve of a cut face: the real face beside it}."""
    rim_face, faces_of = {}, {}
    for f in real + cuts:
        for c in _curves(f):
            faces_of.setdefault(c, []).append(f)
    for cut in cuts:
        if not _planar(cut):
            return "cut", rim_face
        for c in _curves(cut):
            beside = [f for f in faces_of[c] if f in real]
            if not beside:  # an edge between two cuts (_meets)
                pair = set(faces_of[c])
                if len(pair) != 2 or gmsh.model.getType(1, c) != "Line":
                    return "cut", rim_face
                mid = _along(c)[[SAMPLES // 2]]
                a, b = (_normals_at(f, 1, mid)[0] for f in pair)
                if abs(a @ b) > 1 - 1e-6:  # one plane split in two: the layers would not run along the curve
                    return "cut", rim_face
                if {int(f) for f in gmsh.model.getAdjacencies(1, c)[0]} != pair or pair & set(seam_faces):
                    return "shared", rim_face
                continue
            xyz = _along(c)
            cos = np.abs(np.einsum("ij,ij->i", _normals_at(beside[0], signs[beside[0]], xyz), _normals_at(cut, 1, xyz)))
            # within CUT_DEG of square: a cut 45 degrees off square folded its layers (test_layered_slanted_cut)
            if (np.degrees(np.arccos(np.clip(cos, 0, 1))) < 90 - layerrules.CUT_DEG).any():
                return "cut", rim_face
            rim_face[c] = beside[0]
    for c, faces in faces_of.items():
        mine = [f for f in dict.fromkeys(faces) if f in real]
        if len(mine) == 2:  # an edge between two real faces
            xyz = _along(c)
            a, b = (_normals_at(f, signs[f], xyz) for f in mine)
            into = _into(mine[0], signs[mine[0]], c, xyz)
            if into is None:  # the side face a lies on is unknown: a wrong one reads 360 - the angle, so refuse
                return "sharp", rim_face
            if any(layerrules.material_angle(*row) < layerrules.SHARP_DEG for row in zip(a, b, into)):
                return "sharp", rim_face
    for f in real:
        angle = _tip(f, signs[f])
        if angle is not None and angle < layerrules.TIP_DEG:
            return "tip", rim_face
    at = {}
    for f in real + cuts:
        for _, p in gmsh.model.getBoundary([(2, f)], combined=False, oriented=False, recursive=True):
            at.setdefault(p, []).append(f)
    for p, faces in at.items():
        if not any(f in real for f in faces):
            continue
        xyz = np.reshape(gmsh.model.getValue(0, p, []), (1, 3))
        rows = [(_normals_at(f, signs[f], xyz)[0], 1.0 if f in real else 0.0) for f in dict.fromkeys(faces)]
        rows = [(n, b) for n, b in rows if np.isfinite(n).all()]
        if rows and layerrules.mitre([n for n, _ in rows], [b for _, b in rows])[1] > layerrules.RESIDUAL:
            return "corner", rim_face
    return None, rim_face


def _surface(real, signs):
    """The mesh gmsh made on the real faces: node tags (n,) sorted, X (n, 3) and the triangles (m, 3) indexing them,
    oriented outward with the faces' CAD normals."""
    blocks, xyz = [], {}
    for f in real:
        types, _, nodes = gmsh.model.mesh.getElements(2, f)
        if [int(t) for t in types] != [2]:
            raise LayerFailed("core", f"the mesh of face {f} is not all triangles")
        T = np.asarray(nodes[0], dtype=np.int64).reshape(-1, 3)
        tags, coords, _ = gmsh.model.mesh.getNodes(2, f, includeBoundary=True)
        xyz.update(zip(tags.astype(np.int64).tolist(), np.reshape(coords, (-1, 3))))
        P = np.array([[xyz[int(t)] for t in row] for row in T])
        n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
        flip = np.einsum("ij,ij->i", n, _normals_at(f, signs[f], P.mean(axis=1))) < 0
        T[flip] = T[flip][:, ::-1]
        blocks.append(T)
    T = np.vstack(blocks)
    tags = np.unique(T)
    return tags, np.array([xyz[int(t)] for t in tags]), np.searchsorted(tags, T)


def _face_nodes(faces, signs, tags, X):
    """{face: (i, normals, inside)}: i the face's nodes on the surface (tags, X from _surface) as sorted indexes into
    tags, its curves' and points' included; normals (k, 3) the face's outward unit normals there (nan where it has
    none, as at a cone's apex); inside (k,) True for a node inside the face, on none of its curves or points."""
    out = {}
    for f in faces:
        t = np.unique(gmsh.model.mesh.getNodes(2, f, includeBoundary=True)[0].astype(np.int64))
        i = np.minimum(np.searchsorted(tags, t), len(tags) - 1)
        i = i[tags[i] == t]
        own = gmsh.model.mesh.getNodes(2, f)[0].astype(np.int64)
        normals = _normals_at(f, signs[f], X[i]) if len(i) else np.zeros((0, 3))
        out[f] = (i, normals, np.isin(tags[i], own))
    return out


def _vertices(tags):
    """{CAD point: index into tags of its node}, for the points with a node on the surface."""
    out = {}
    for _, p in gmsh.model.getEntities(0):
        t = gmsh.model.mesh.getNodes(0, p)[0]
        if len(t):
            j = int(np.searchsorted(tags, int(t[0])))
            if j < len(tags) and tags[j] == int(t[0]):
                out[p] = j
    return out


def _rows(n, nodes, real):
    """[(normals (k, 3), rhs (k,))] per surface node: a row per face at the node (nodes from _face_nodes), rhs 1.0 for
    a real face and 0.0 for a cut."""
    idx = np.concatenate([i for i, _, _ in nodes.values()])
    A = np.vstack([normals for _, normals, _ in nodes.values()])
    b = np.concatenate([np.full(len(i), 1.0 if f in real else 0.0) for f, (i, _, _) in nodes.items()])
    order = np.argsort(idx, kind="stable")
    split = np.cumsum(np.bincount(idx, minlength=n))[:-1]
    return list(zip(np.split(A[order], split), np.split(b[order], split)))


def _apex_rows(rows, tris, points):
    """rows with those of each apex replaced: a CAD point's node (points: indexes) where a real face has no normal
    (nan, a cone's apex) takes the real rows of the nodes two rings of triangles around it and keeps its own finite
    cut rows."""
    apex = [k for k in points if not np.isfinite(rows[k][0][rows[k][1] == 1.0]).all()]
    for k in apex:
        ring = np.unique(tris[(tris == k).any(axis=1)])
        ring = np.setdiff1d(np.unique(tris[np.isin(tris, ring).any(axis=1)]), apex)
        A = [rows[v][0][rows[v][1] == 1.0] for v in ring] + [rows[k][0][rows[k][1] == 0.0]]
        b = [np.ones(len(a)) for a in A[:-1]] + [np.zeros(len(A[-1]))]
        A, b = np.vstack(A), np.concatenate(b)
        finite = np.isfinite(A).all(axis=1)
        rows[k] = (A[finite], b[finite])
    return rows


SMOOTH = 1e-4  # 1 - cos of the angle (about 0.8 degrees) under which two real faces meet smoothly along a curve


def _smooth_curves(real, cuts, signs):
    """The curves of the real faces that are no edge: a seam (a cylinder's, a cone's: one face on both sides) or a
    curve between two real faces of one kind of surface whose normals agree at its SAMPLES points (a face split in
    two). Between two kinds (a fillet's rim, a half sphere on a rod) the curve stays an edge: spread over the union, the
    sideways part of the rod's far edge would reach all over the rod and its smooth end."""
    faces_of = {}
    for f in real + cuts:
        for c in _curves(f):
            faces_of.setdefault(c, []).append(f)
    out = set()
    for c, faces in faces_of.items():
        if not all(f in real for f in faces) or len(faces) > 2:
            continue
        if len(faces) == 2:
            if gmsh.model.getType(2, faces[0]) != gmsh.model.getType(2, faces[1]):
                continue
            xyz = _along(c)
            a, b = (_normals_at(f, signs[f], xyz) for f in faces)
            ok = np.isfinite(a).all(axis=1) & np.isfinite(b).all(axis=1)  # not at an apex
            if not ok.any() or (np.einsum("ij,ij->i", a[ok], b[ok]) < 1 - SMOOTH).any():
                continue
        out.add(c)
    return out


def _unions(real, smooth):
    """The real faces grouped into the unions that meet along smooth curves (_smooth_curves), each a list of faces."""
    group = {f: {f} for f in real}
    for c in smooth:
        faces = [f for f in real if c in _curves(f)]
        merged = set().union(*(group[f] for f in faces))
        for f in merged:
            group[f] = merged
    return list({id(g): sorted(g) for g in group.values()}.values())


def _curve_run(c, vertex, X, tags):
    """(the nodes of curve c from one end point to the other (vertex: _vertices), the curve's unit tangents there along
    the run (k, 3)); None when an end point has no node."""
    t, _, par = gmsh.model.mesh.getNodes(1, c)
    ends = [p for _, p in gmsh.model.getBoundary([(1, c)], combined=False, oriented=False)]
    ends = ends * 2 if len(ends) == 1 else ends  # a closed curve
    if len(ends) != 2 or any(p not in vertex for p in ends):
        return None
    lo, hi = (bound[0] for bound in gmsh.model.getParametrizationBounds(1, c))
    first, last = vertex[ends[0]], vertex[ends[1]]
    start = np.array(gmsh.model.getValue(1, c, [lo]))
    if np.linalg.norm(X[first] - start) > np.linalg.norm(X[last] - start):
        first, last = last, first
    order = np.argsort(par)
    i = np.searchsorted(tags, t.astype(np.int64))[order]
    params = np.concatenate([[lo], np.asarray(par)[order], [hi]])
    return [first, *i.tolist(), last], _unit(np.reshape(gmsh.model.getDerivative(1, c, params.tolist()), (-1, 3)))


def _spread_along_curves(D, tags, X, curves, vertex):
    """Add to D, at the inner nodes of each run of the curves (the edges of the real faces, not _smooth_curves), the
    along-curve part of D at the run's two end points (vertex: _vertices), spread linearly by arc length. A run is a
    curve, or curves that continue each other at a point where no other of them ends (an edge split by a smooth curve
    of a face split in two)."""
    at = {}
    for c in curves:
        for p in {p for _, p in gmsh.model.getBoundary([(1, c)], combined=False, oriented=False)}:
            at.setdefault(vertex.get(p), []).append(c)
    runs = {c: r for c in sorted(curves) if (r := _curve_run(c, vertex, X, tags))}
    while runs:
        c, (nodes, tan) = runs.popitem()
        for side in (-1, 0):  # grow the run at its end, then at its start, through each point two curves continue
            while len(at.get(nodes[side], ())) == 2 and nodes[0] != nodes[-1]:
                other = next((o for o in at[nodes[side]] if o in runs and runs[o][0][0] != runs[o][0][-1]), None)
                if other is None:
                    break
                o_nodes, o_tan = runs[other]
                if o_nodes[side] == nodes[side]:  # turn the other curve to run on from this end
                    o_nodes, o_tan = o_nodes[::-1], -o_tan[::-1]
                if o_tan[0 if side == -1 else -1] @ tan[side] < 1 - SMOOTH:
                    break  # a corner between the two curves: the run ends here
                del runs[other]
                if side == -1:
                    nodes, tan = nodes + o_nodes[1:], np.vstack([tan, o_tan[1:]])
                else:
                    nodes, tan = o_nodes[:-1] + nodes, np.vstack([o_tan[:-1], tan])
        P = X[nodes]
        arc = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))])
        if arc[-1] <= 0:
            continue
        i, w = np.array(nodes[1:-1], dtype=np.int64), arc[1:-1] / arc[-1]
        D[i] += ((1 - w) * (D[nodes[0]] @ tan[0]) + w * (D[nodes[-1]] @ tan[-1]))[:, None] * tan[1:-1]


def _sums(rows, values, k):
    """(k, 3): the sum of the rows of values (j, 3) at each index of rows (j,), as np.add.at but faster."""
    return np.column_stack([np.bincount(rows, weights=values[:, c], minlength=k) for c in range(3)])


def _harmonic(edges, free, t):
    """The values (j, 3) at the free rows of t (k, 3) that make each free row the mean of its neighbours (edges (e, 2)
    of row indexes, each both ways round), the other rows fixed: matrix-free conjugate gradients to a relative 1e-6,
    at most as many steps as free rows."""
    a, b = edges[free[edges[:, 0]]].T
    deg = np.bincount(a, minlength=len(t)).astype(float)[:, None]
    rhs = _sums(a[~free[b]], t[b[~free[b]]], len(t))
    ai, bi = a[free[b]], b[free[b]]
    x, r = np.zeros_like(t), rhs
    p, rs = r.copy(), (r * r).sum(axis=0)
    stop = 1e-12 * rs  # the residual's norm down by 1e-6
    for _ in range(int(free.sum())):
        if (rs <= stop).all():
            break
        Ap = deg * p - _sums(ai, p[bi], len(t))
        pAp = (p * Ap).sum(axis=0)
        alpha = np.divide(rs, pAp, out=np.zeros(3), where=pAp > 0)
        x, r = x + alpha * p, r - alpha * Ap
        new = (r * r).sum(axis=0)
        p, rs = r + np.divide(new, rs, out=np.zeros(3), where=rs > 0) * p, new
    return x[free]


def _union_nodes(faces, nodes, apex, tags):
    """(i, normals, apex, T) of a union of real faces (_unions): its nodes as sorted indexes into tags, the normal at
    each (nodes from _face_nodes, an apex's replaced; on a smooth curve the first face's), True at an apex (apex:
    {face: from directions}), and its triangles (k, 3) indexing tags."""
    i = np.concatenate([nodes[f][0] for f in faces])
    normals = np.vstack([nodes[f][1] for f in faces])
    tips = np.concatenate([nodes[f][0][apex[f]] for f in faces])
    i, first = np.unique(i, return_index=True)
    T = np.concatenate([gmsh.model.mesh.getElementsByType(2, f)[1] for f in faces]).astype(np.int64)
    return i, normals[first], np.isin(i, tips), np.searchsorted(tags, T).reshape(-1, 3)


def _spread_over(D, i, normals, free, T, n):
    """Spread the sideways part t = D - normal of the fixed nodes of a union of real faces over its free nodes (i,
    normals, T from _union_nodes, of n surface nodes): t harmonic with uniform weights on the union's mesh, then less
    its part along the node's normal, so the normal part of D stays 1."""
    if not free.any() or free.all():
        return
    loc = np.full(n, -1, dtype=np.int64)
    loc[i] = np.arange(len(i))
    T = loc[T]
    edges = np.unique(np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1), axis=0)
    t = np.where(free[:, None], 0.0, D[i] - normals)
    s = _harmonic(np.vstack([edges, edges[:, ::-1]]), free, t)
    m = normals[free]
    D[i[free]] = m + s - np.einsum("ij,ij->i", s, m)[:, None] * m


REENTRANT = 190  # degrees: a vertex whose face's triangles add up to more than this is a reentrant corner of it
BLEND = 2.0  # the radius of a vertex's blend: this x the layers' depth x the sideways part of its direction
NEAREST = 6  # the nodes of a face next to a vertex that its sideways part is measured against


def _corner_angle(T, X, v):
    """The degrees that the triangles T (k, 3) (a face's, indexing X) make at their node v."""
    total = 0.0
    for t in T[(T == v).any(axis=1)]:
        a, b = (X[k] - X[v] for k in t if k != v)
        total += math.degrees(math.acos(np.clip(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)), -1, 1)))
    return total


def _blend_radius(D, curves, i, normals, tags, X, v, point, depth):
    """The radius of the blend around v (a node of a union of real faces, at the CAD point point): BLEND x depth x the
    largest sideways part of D[v] against the union's normals at its NEAREST nodes, at most half the distance to the
    nearest node of a curve of the union's edges (curves) that does not pass through the point."""
    others = np.flatnonzero((i != v) & np.isfinite(normals).all(axis=1))
    near = others[np.argsort(np.linalg.norm(X[i[others]] - X[v], axis=1))[:NEAREST]]
    n = normals[near]
    rho = BLEND * depth * float(np.linalg.norm(D[v] - (n @ D[v])[:, None] * n, axis=1).max(initial=0.0))
    through = {int(c) for c in gmsh.model.getAdjacencies(0, point)[0]}
    far = [c for c in curves if c not in through]
    if far:
        t = np.concatenate([gmsh.model.mesh.getNodes(1, c, includeBoundary=True)[0] for c in far]).astype(np.int64)
        j = np.searchsorted(tags, t)
        rho = min(rho, 0.5 * float(np.linalg.norm(X[j] - X[v], axis=1).min(initial=np.inf)))
    return rho


def _blend_face(D, curves, i, normals, apex, movable, T, tags, X, vertex, depth):
    """Blend the directions of the nodes of a union of real faces near its apexes and reentrant corners (spec 5.2, step
    3): each movable node (i, normals, apex, T from _union_nodes; movable (k,) the nodes that may move; curves: the
    union's edges) within rho of such a vertex (_blend_radius) takes w * D[vertex] + (1 - w) * D[node], w = 1 -
    distance / rho (the largest w where two vertices reach it), then its normal part is set to 1 again."""
    w_best, d_best = np.zeros(len(i)), np.zeros((len(i), 3))
    for pos in np.flatnonzero(np.isin(i, list(vertex))):
        v = i[pos]
        if not apex[pos]:
            if np.linalg.norm(D[v] - normals[pos]) <= 1e-3:  # a smooth point: no corner
                continue
            if _corner_angle(T, X, v) <= REENTRANT:
                continue
        rho = _blend_radius(D, curves, i, normals, tags, X, v, vertex[v], depth)
        if rho <= 0:
            continue
        w = np.clip(1 - np.linalg.norm(X[i] - X[v], axis=1) / rho, 0, 1) * movable
        better = w > w_best
        w_best[better], d_best[better] = w[better], D[v]
    k = w_best > 0
    if k.any():
        n = normals[k]
        d = w_best[k, None] * d_best[k] + (1 - w_best[k, None]) * D[i[k]]
        D[i[k]] = d + (1 - np.einsum("ij,ij->i", n, d))[:, None] * n


def directions(tags, X, real, cuts, signs, depth):
    """(D, residual): per node of the real surface (tags, X from _surface) the direction D (n, 3), not a unit vector,
    that moves it to depth 1 under each real face at it and keeps it in each cut face at it: the mitre of the faces'
    outward CAD normals (layerrules.mitre, residual (n,) its residual), an apex's from the nodes around it; then the
    sideways part spread, along each edge of the real faces from its end points and over each union of real faces
    that meet smoothly (_unions) from its edges, cut rims and apexes, and blended near an apex or a reentrant corner
    over a radius that grows with depth, the layers' total depth (spec 5.1, 5.2)."""
    n = len(tags)
    nodes = _face_nodes(real + cuts, signs, tags, X)
    vertex = _vertices(tags)
    tris = np.searchsorted(tags, np.concatenate([gmsh.model.mesh.getElementsByType(2, f)[1] for f in real]))
    rows = _apex_rows(_rows(n, nodes, real), tris.astype(np.int64).reshape(-1, 3), vertex.values())
    D, residual = np.zeros((n, 3)), np.zeros(n)
    for k, (A, b) in enumerate(rows):
        if len(A) == 1 and np.isfinite(A).all():  # one face: the least squares' answer is its normal, exactly met
            D[k] = b[0] * A[0] / (A[0] @ A[0])
        else:
            D[k], residual[k] = layerrules.mitre(A, b)
    apex, fixed = {}, np.zeros(n, dtype=bool)
    for f in real:  # an apex's normal for the spreading: its direction's
        i, normals, _ = nodes[f]
        apex[f] = ~np.isfinite(normals).all(axis=1)
        normals[apex[f]] = _unit(D[i[apex[f]]])
        fixed[i[apex[f]]] = True
    # the nodes on an edge (a curve that is no smooth curve, a cut's rim among them) and an apex keep their direction;
    # a smooth curve's, and a CAD point's with only smooth curves, are spread over as a face's inside
    smooth = _smooth_curves(real, cuts, signs)
    edges = sorted({c for f in real for c in _curves(f)} - smooth)
    for c in edges:
        t = gmsh.model.mesh.getNodes(1, c, includeBoundary=True)[0].astype(np.int64)
        j = np.minimum(np.searchsorted(tags, t), n - 1)
        fixed[j[tags[j] == t]] = True
    _spread_along_curves(D, tags, X, edges, vertex)
    unions = [(faces, *_union_nodes(faces, nodes, apex, tags)) for faces in _unions(real, smooth)]
    for _, i, normals, _, T in unions:
        _spread_over(D, i, normals, ~fixed[i], T, n)
    point_of = {j: p for p, j in vertex.items() if fixed[j]}
    for faces, i, normals, tips, T in unions:
        curves = sorted({c for f in faces for c in _curves(f)} - smooth)
        _blend_face(D, curves, i, normals, tips, ~fixed[i], T, tags, X, point_of, depth)
    return D, residual


def _between(cuts):
    """{curve: the two cut faces it lies between}, for the curves that two of cuts share."""
    out = {}
    for cut in cuts:
        for c in _curves(cut):
            out.setdefault(c, []).append(cut)
    return {c: tuple(faces) for c, faces in out.items() if len(faces) == 2}


def _rims(cuts, tags):
    """{cut face: Rim} from the mesh of its curves on the real surface (not those between two cuts, _meets), as indexes
    into the surface's node tags (from _surface)."""
    rims, between = {}, _between(cuts)
    for cut in cuts:
        lo, hi = gmsh.model.getParametrizationBounds(2, cut)
        plane = _unit(np.array(gmsh.model.getNormal(cut, [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2])))
        edges = [np.zeros((0, 2), dtype=np.int64)]
        for c in _curves(cut):
            if c in between:
                continue
            _, nodes = gmsh.model.mesh.getElementsByType(1, c)
            e = np.asarray(nodes, dtype=np.int64).reshape(-1, 2)
            i = np.minimum(np.searchsorted(tags, e), len(tags) - 1)
            if (tags[i] != e).any():
                raise LayerFailed("core", f"the rim of face {cut} is not on the real surface")
            edges.append(i)
        rims[cut] = Rim(plane, np.vstack(edges))
    return rims


def _meets(cuts, tags):
    """{curve: Meet} of the edges between two of cuts: each end the index into the surface's node tags (from _surface)
    of its point's node, or (the point, its xyz) for a corner where only cuts meet."""
    out = {}
    for c, faces in _between(cuts).items():
        ends = []
        for _, p in gmsh.model.getBoundary([(1, c)], combined=False, oriented=False):
            t = gmsh.model.mesh.getNodes(0, p)[0]
            j = int(np.searchsorted(tags, int(t[0]))) if len(t) else len(tags)
            on = j < len(tags) and tags[j] == int(t[0])
            ends.append(j if on else (p, np.array(gmsh.model.getValue(0, p, []), dtype=float)))
        out[c] = Meet(faces, ends)
    return out


def _oriented(face, conn, P):
    """The rows conn (node indexes into P) turned as face is, the way gmsh meshes a face (as meshsweep._join)."""
    conn = np.array(conn, dtype=np.int64)
    if not len(conn):
        return conn
    p = P[conn]
    uv = gmsh.model.getParametrization(2, face, p.mean(axis=1).ravel().tolist())
    n = np.reshape(gmsh.model.getNormal(face, uv), (-1, 3))
    turned = np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), n) < 0
    conn[turned] = conn[turned][:, ::-1]
    return conn


def _write(vol, tags, X, layered):
    """Put layered (built on the surface nodes tags, X) into the model: tags from the largest ones on (Mesh.Renumber
    is off: gmsh numbers on from the max), the nodes on the cut faces and on the edges between two cuts with their
    parameters. gmsh's own mesh of such an edge is cleared first (only the two hidden, empty cuts have it, _check's
    "shared"), and a corner where only cuts meet keeps the node gmsh made there."""
    start = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    node = np.concatenate([tags, start + np.arange(len(layered.coords))])
    if layered.lines:  # clear([]) would clear the whole mesh
        gmsh.model.mesh.clear([(1, c) for c in layered.lines])
    groups = {}
    for i, w in enumerate(layered.where):
        groups.setdefault(w, []).append(i)
    for (d, t), idx in groups.items():
        xyz = layered.coords[idx].ravel().tolist()
        kept = gmsh.model.mesh.getNodes(0, t)[0] if d == 0 else []
        if len(kept):
            node[len(X) + idx[0]] = int(kept[0])
            continue
        par = list(gmsh.model.getParametrization(d, t, xyz)) if d in (1, 2) else []
        gmsh.model.mesh.addNodes(d, vol if d == 3 else t, node[len(X) + np.asarray(idx)].tolist(), xyz, par)
    element = int(gmsh.model.mesh.getMaxElementTag()) + 1
    P = np.vstack([X, layered.coords])
    blocks = [(c, 1, segments) for c, segments in layered.lines.items()]
    blocks += [(f, 3, _oriented(f, q, P)) for f, (q, _) in layered.faces.items()]
    blocks += [(f, 2, _oriented(f, t, P)) for f, (_, t) in layered.faces.items()]
    for t, etype, conn in blocks + [(vol, 6, layered.prisms), (vol, 4, layered.tets)]:
        if len(conn):
            n = len(conn)
            gmsh.model.mesh.addElementsByType(t, etype, list(range(element, element + n)), node[conn].ravel().tolist())
            element += n


INWARD_SAMPLES = 25  # the inner-layer nodes _inward tests


def _inward(vol, layered, n, L):
    """Raise LayerFailed("fold") unless the layers grew into vol: most of a sample of the inner layer's nodes off the
    cut faces (layered from build on n surface nodes, L layers) lie inside it. A wrong sign from _signs (no grid
    point of a face found inside it) turns the surface inside out: the layers grow outward, unfolded, into the air."""
    inner = (L - 1) * n + np.flatnonzero([w == (3, 0) for w in layered.where[(L - 1) * n : L * n]])
    if not len(inner):
        return
    pick = inner[np.linspace(0, len(inner) - 1, min(INWARD_SAMPLES, len(inner))).astype(int)]
    inside = gmsh.model.isInside(3, vol, layered.coords[pick].ravel().tolist())
    if 2 * inside <= len(pick):
        raise LayerFailed("fold", f"{len(pick) - inside} of {len(pick)} inner nodes are outside the body")


def _layer_add(job, entry, m, vol, faces, hidden, size_out):
    """add(d) for meshcommon._swept_stages: at d == 3, the prism layers and the core of vol on the mesh gmsh made on
    its real faces (faces: _layer_faces), a seam's cap (job["layer_seams"], a cell's) moved from its master's, a seam
    that meets another cut on an edge refused ("shared"). On LayerFailed nothing is written, hidden is shown again so
    gmsh meshes the body, each seam's slave as a copy of its master (their rims are copies already,
    meshgroups._pair_rims), and a note says why."""
    real, cuts, signs = faces

    def add(d):
        if d != 3 or gmsh.model.getVisibility(3, vol):  # shown: generate did not hide it, so gmsh meshes it
            return
        seams = [s for s in job["layer_seams"] if s[0] in cuts]
        try:
            try:
                if seams:  # known only now (meshgroups._layer_seams): a seam may not meet another cut on an edge
                    refused = _check(real, cuts, signs, [f for s in seams for f in s[:2]])[0]
                    if refused:
                        raise LayerFailed(refused)
                tags, X, tris = _surface(real, signs)
                hs = heights(entry["depth"], entry["per_depth"], entry["layer"], entry.get("ratio", RATIO))
                try:
                    D, _ = directions(tags, X, real, cuts, signs, hs[-1])
                except Exception as exc:  # a gmsh error or a failed solve: graded tetrahedra
                    raise LayerFailed("directions", str(exc)) from exc
                layered = build(X, tris, D, _rims(cuts, tags), hs, None, size_out, seams, _meets(cuts, tags))
                _inward(vol, layered, len(X), len(hs))
            except LayerFailed:
                raise
            except Exception as exc:  # never fail the job: graded tetrahedra
                raise LayerFailed("error", str(exc)) from exc
        except LayerFailed as failed:
            for slave, master, matrix in seams:
                gmsh.model.mesh.setPeriodic(2, [slave], [master], matrix)
            gmsh.model.setVisibility(hidden, 1)
            if failed.kind in layerrules.REASONS:  # refused as apply_layers refuses
                what = layerrules.REASONS[failed.kind]
                _note(f"Skin Layer {entry['name']}: MAT_ID {m} {what}; graded tetrahedra instead of parallel layers")
                return
            if failed.kind == "fold":
                why = "the parallel layers would fold (the layer is too deep for its shape)"
            elif failed.kind == "directions":
                why = f"the directions of the parallel layers could not be worked out ({failed.detail})"
            elif failed.kind == "error":
                why = f"the parallel layers could not be built ({failed.detail})"
            else:
                why = f"gmsh could not fill the core inside the parallel layers ({failed.detail})"
            _note(f"Skin Layer {entry['name']}: MAT_ID {m}: {why}; graded tetrahedra instead")
            return
        _write(vol, tags, X, layered)
        gmsh.model.mesh.setTransfiniteVolume(vol)  # Delaunay leaves it alone, as a swept volume (_mesh_swept)
        if os.environ.get("EMS_LAYER_DEBUG"):  # the tests compare what was built with what was written
            print(f"LAYERS {vol} prisms {len(layered.prisms)} tets {len(layered.tets)}", file=sys.stderr)
        if m not in job["layered"]:
            job["layered"].append(m)
        job["layer_done"].append(vol)  # for meshcommon.check_along

    return add


def _periodic_faces():
    """The faces that gmsh copies the mesh of (setPeriodic, meshcommon.apply_periodic) or copies it to."""
    out = set()
    for _, f in gmsh.model.getEntities(2):
        master = int(gmsh.model.mesh.getPeriodic(2, [f])[0])
        if master != f:
            out |= {f, master}
    return out


def _layer_mats(job, body_vols, skin_faces):
    """The MAT_IDs that a skin with "quads" makes prism layers for, the first such skin in job order, swept bodies
    left out: (the entry, MAT_ID, vols) each, vols None for a structured or recombined MAT_ID, else (vol, faces, why,
    rim_face) for each volume of it with a real surface (faces: _layer_faces; why, rim_face: _check); why "error"
    when the checks raised, faces None and the error's message in place of rim_face. A generator: the checks of a
    MAT_ID run when it is reached. No notes."""
    entries = job.get("skin", [])
    swept = {e["mat_id"] for e in job.get("swept", [])}
    tf = {b["mat_id"] for b in (job.get("transfinite") or {}).get("bodies", [])}
    recombined = set(job.get("recombine", [])) | tf
    layering = {m for e in entries if e.get("quads") for m in e["mat_ids"]}
    skins = {m for e in entries for m in e["mat_ids"]} | {e["mat_id"] for e in job.get("swept", []) if e.get("skin")}
    # a face against another conductor with a skin of its own (a terminal) is a cut, as no skin is there; one against
    # a body that may get layers too is real (both sides meet its triangles); one against a swept body is real too,
    # and Validate refuses a swept body touching a body that gets prism layers (validation._swept_bodies)
    cut_against = {t for m in skins - layering - swept for t in body_vols.get(m, [])}
    images = {t for v in job.get("volumes", []) if v.get("image") for t in body_vols.get(v["mat_id"], [])}
    done = set()
    for k, e in enumerate(entries):
        if not e.get("quads"):
            continue
        for m in e["mat_ids"]:
            if m in done or m in swept:
                continue
            done.add(m)
            if m in recombined:
                yield e, m, None
                continue
            extra = set((skin_faces or {}).get((k, m), {}).get(2, []))
            vols = []
            for vol in body_vols.get(m, []):
                try:
                    faces = _layer_faces(vol, cut_against, images, extra, job.get("bare", False))
                    if faces[0]:  # else no real surface: apply_refinements said so
                        vols.append((vol, faces, *_check(*faces)))
                except Exception as exc:  # a gmsh or numpy error in the checks: refused, never a failed job
                    vols.append((vol, None, "error", str(exc)))
            yield e, m, vols


def layer_candidates(job, body_vols, skin_faces=None):
    """{MAT_ID: its volumes with a real surface} of the MAT_IDs that apply_layers would give prism layers in every
    such volume, as far as is known before the periodic setup (_layer_mats: not swept, structured or recombined;
    passing _check). For mesher.build's size along the surface; no notes, nothing written to job."""
    out = {}
    for _, m, vols in _layer_mats(job, body_vols, skin_faces):
        if vols and all(why is None for _, _, why, _ in vols):
            out[m] = [vol for vol, _, _, _ in vols]
    return out


def apply_layers(job, body_vols, sizes, skin_faces=None):
    """3D prism layers in the skins with "quads" (job["skin"] entries), at the end of mesher.build: the first such skin
    in job order makes them per MAT_ID (not swept, structured or recombined), each volume of it on its own. A volume
    that _check refuses (spec 6), whose checks raise or that a periodic boundary cuts keeps the graded tetrahedra,
    with a note (layerrules.REASONS).
    body_vols: {MAT_ID: final tags}; sizes: {MAT_ID: size}; skin_faces: {(index of the skin entry, MAT_ID): {dim:
    [final tags]}}, a cell's faces toward the free side. job gets "layer_tags" (the volumes), "layer_hidden" (each
    volume and its cut faces, which meshcommon.generate hides), "layer_seams" (seam pairs of cells, filled by
    meshgroups), "layered" (the MAT_IDs that got layers) and "layer_done" (the volumes that got them), both filled
    while meshing, and one add(d) per volume in "swept_add". Returns the volumes."""
    job["layer_tags"], job["layer_hidden"], job["layer_seams"], job["layered"] = [], [], [], []
    job["layer_done"] = []
    adds = []
    entries = job.get("skin", [])
    periodic = _periodic_faces() if any(e.get("quads") for e in entries) else set()
    for e, m, vols in _layer_mats(job, body_vols, skin_faces):
        if vols is None:
            _note(f"Skin Layer {e['name']}: MAT_ID {m} is structured or recombined; no parallel layers")
            continue
        noted = set()
        for vol, faces, why, detail in vols:
            if not why and periodic.intersection(faces[1]):  # each cut capped on its own: no periodic copy
                why = "periodic"
            if why:
                if why not in noted:
                    noted.add(why)
                    if why == "error":  # the checks raised (_layer_mats)
                        what = f": its surface could not be checked ({detail})"
                    else:
                        what = f" {layerrules.REASONS[why]}"
                    _note(f"Skin Layer {e['name']}: MAT_ID {m}{what}; graded tetrahedra instead of parallel layers")
                continue
            hidden = [(3, vol)] + [(2, c) for c in faces[1]]
            job["layer_tags"].append(vol)
            job["layer_hidden"] += hidden
            adds.append(_layer_add(job, e, m, vol, faces, hidden, sizes[m]))
    job["swept_add"] = list(job.get("swept_add", [])) + adds
    return job["layer_tags"]
