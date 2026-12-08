"""Parallel layers grown inward from a body's surface mesh, and the tetrahedral core inside them (meshlayers.py, a mesher
module). Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_meshlayers.py"""

import json
import math
import os
import sys

import gmsh
import numpy as np
import pytest

from .test_mesher import MESHER

sys.path.insert(0, os.path.dirname(MESHER))  # meshlayers imports its neighbours by bare name, as in the mesher process
import meshlayers  # noqa: E402 - needs the path above
import layerrules  # noqa: E402 - needs the path above

PRISM_FACES = ((0, 1, 2), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5))
TET_FACES = ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))


@pytest.fixture
def session():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("main")
    try:
        yield
    finally:
        gmsh.finalize()


def layer_input(make, size, cut=lambda face: False):
    """The body make() meshed at size, as meshlayers reads it: tags, X, tris, real, cuts, signs, vol."""
    vol = make()
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMin", size)
    gmsh.option.setNumber("Mesh.MeshSizeMax", size)
    gmsh.model.mesh.generate(2)
    signs = meshlayers._signs(vol)
    cuts = [f for f in signs if cut(f)]
    real = [f for f in signs if f not in cuts]
    return (*meshlayers._surface(real, signs), real, cuts, signs, vol)


def fillet_box(dx, dy, dz, r):
    def make():
        box = gmsh.model.occ.addBox(-dx / 2, -dy / 2, -dz / 2, dx, dy, dz)
        gmsh.model.occ.synchronize()
        curves = sorted({abs(c) for _, c in gmsh.model.getEntities(1)})
        return gmsh.model.occ.fillet([box], curves, [r])[0][1]

    return make


def all_nodes(X, layered):
    return np.vstack([X, layered.coords])


def signed_volumes(P, tets):
    a, b, c, d = (P[tets[:, i]] for i in range(4))
    return np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a) / 6


def test_heights():
    assert meshlayers.heights(1, 2, 2) == pytest.approx([0.5 * 2 / 1.82, 1.1 * 2 / 1.82, 2.0])
    h = meshlayers.heights(1, 4, 1)
    assert abs(h[0] - 0.25) <= 0.025
    assert h[-1] == pytest.approx(1.0)


def test_heights_with_a_ratio():
    assert meshlayers.heights(1.0, 2.0, 3.0, 1.0) == pytest.approx([0.5, 1, 1.5, 2, 2.5, 3])
    h = meshlayers.heights(1.0, 2.0, 3.0, 2.0)  # sums 0.5, 1.5, 3.5: 3.5 is nearer 3 than 1.5 is
    assert len(h) == 3 and h[-1] == pytest.approx(3.0)
    assert meshlayers.heights(1.0, 2.0, 3.0) == pytest.approx(meshlayers.heights(1.0, 2.0, 3.0, 1.2))


@pytest.mark.parametrize("per_depth", [0.5, 1.0, 2.0, 4.0])
@pytest.mark.parametrize("layer", [0.5, 1.0, 3.0, 5.0])
@pytest.mark.parametrize("ratio", [1.0, 1.2, 1.5, 2.0, 5.0])
def test_the_readout_is_what_the_prism_layers_are(per_depth, layer, ratio):
    from emsolution import objects  # GUI-free, as the other imports of the tests

    assert objects.skin_layer_heights(0.7, per_depth, layer, ratio, "3D") == pytest.approx(
        meshlayers.heights(0.7, per_depth, layer, ratio)
    )


def test_directions_on_a_sphere_are_the_normals(session):
    tags, X, tris, real, cuts, signs, _ = layer_input(lambda: gmsh.model.occ.addSphere(0, 0, 0, 5), 1.0)
    D, resid = meshlayers.directions(tags, X, real, cuts, signs, 1.0)
    assert np.allclose(D, X / 5, atol=1e-6) and resid.max() < 1e-9


def test_directions_on_a_box(session):
    tags, X, tris, real, cuts, signs, _ = layer_input(lambda: gmsh.model.occ.addBox(0, 0, 0, 20, 10, 6), 1.0)
    D, resid = meshlayers.directions(tags, X, real, cuts, signs, 1.0)
    corner = np.flatnonzero(np.all(np.isclose(X, 0), axis=1))[0]
    assert D[corner] == pytest.approx([-1, -1, -1]) and resid.max() < 1e-9
    centre = np.argmin(np.linalg.norm(X - [10, 5, 6], axis=1))  # the middle of the top face
    assert D[centre, 2] == pytest.approx(1) and np.linalg.norm(D[centre, :2]) < 0.2
    for f in real:  # depth 1 under every face: the normal part of D is 1 at each of the face's nodes
        t = gmsh.model.mesh.getNodes(2, f, includeBoundary=True)[0].astype(np.int64)
        i = np.searchsorted(tags, t)
        assert np.einsum("ij,ij->i", D[i], meshlayers._normals_at(f, signs[f], X[i])) == pytest.approx(1)


def test_coplanar_split_face_is_smooth(session):
    # the box's top face split in two at x = 3, off its middle: the split curve is no edge, so its nodes get the
    # directions the whole top face gives there (fixed on the curve, they kept the mitre's 0 sideways part)
    tags, X, tris, real, cuts, signs, _ = layer_input(box, 1.0)
    D = meshlayers.directions(tags, X, real, cuts, signs, 1.0)[0]
    top = tris[np.isclose(X[tris][:, :, 2], 6).all(axis=1)]
    gmsh.clear()

    def make():
        occ = gmsh.model.occ
        out = occ.fragment([(3, box())], [(2, occ.addRectangle(3, 0, 6, 17, 10))])[0]  # fuse would merge the two
        return [t for d, t in out if d == 3][0]

    tags, Xs, _, real, cuts, signs, _ = layer_input(make, 1.0)
    Ds = meshlayers.directions(tags, Xs, real, cuts, signs, 1.0)[0]
    split = np.flatnonzero(np.isclose(Xs[:, 0], 3) & np.isclose(Xs[:, 2], 6) & (Xs[:, 1] > 0) & (Xs[:, 1] < 10))
    assert len(split) >= 5
    for k in split:  # the whole top's D at the point, from the triangle of its mesh around it
        a, b, c = X[top][:, :, :2].transpose(1, 0, 2)
        p = Xs[k, :2]
        det = (b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0]
        u = ((p - a)[:, 0] * (c - a)[:, 1] - (p - a)[:, 1] * (c - a)[:, 0]) / det
        v = ((b - a)[:, 0] * (p - a)[:, 1] - (b - a)[:, 1] * (p - a)[:, 0]) / det
        t = np.flatnonzero((u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9))[0]
        expected = (1 - u[t] - v[t]) * D[top[t, 0]] + u[t] * D[top[t, 1]] + v[t] * D[top[t, 2]]
        assert Ds[k] == pytest.approx(expected, abs=0.05), Xs[k]


def test_spreading_is_cheap_on_a_fine_face(session):
    import time

    tags, X, tris, real, cuts, signs, _ = layer_input(lambda: gmsh.model.occ.addBox(0, 0, 0, 100, 100, 5), 0.7)
    assert len(X) > 40000
    start = time.perf_counter()
    meshlayers.directions(tags, X, real, cuts, signs, 1.0)
    # 52 000 nodes: 2.6 s alone, 5.0 s in the parallel full suite (5.2 s alone with np.add.at and a lstsq per node)
    assert time.perf_counter() - start < 10


def layer_directions(make, size, depth, cut=lambda face: False):
    """layer_input(make, size, cut) less real and signs, with the directions D for layers depth deep in all and the
    rims of the cuts: tags, X, tris, D, rims (the {cut face: Rim} of build)."""
    tags, X, tris, real, cuts, signs, _ = layer_input(make, size, cut)
    return tags, X, tris, meshlayers.directions(tags, X, real, cuts, signs, depth)[0], meshlayers._rims(cuts, tags)


def test_sphere_layers(session):
    _, X, tris, D, _ = layer_directions(lambda: gmsh.model.occ.addSphere(0, 0, 0, 5), 1.0, 2.0)
    layered = meshlayers.build(X, tris, D, {}, meshlayers.heights(1, 2, 2), 1.0, 3.0)
    assert len(layered.prisms) == 3 * len(tris)
    P = all_nodes(X, layered)
    assert len(layered.tets) > 0
    assert (signed_volumes(P, layered.tets) > 0).all()
    inside = np.array([w == (3, 0) for w in layered.where])
    assert inside.any()
    assert (5 - np.linalg.norm(layered.coords[inside], axis=1) >= 0.5 - 1e-9).all()


def test_folded_counts_inside_out_prisms():
    X = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
    tris = np.array([[0, 1, 2]])  # outward +z
    assert meshlayers.folded([X, X - [0, 0, 0.1]], tris) == 0
    assert meshlayers.folded([X, X + [0, 0, 0.1]], tris) == 1
    assert meshlayers.folded([X, X * np.nan], tris) == 1


def test_rounded_busbar_layers(session):
    _, X, tris, D, _ = layer_directions(fillet_box(20, 10, 8, 3), 1.0, 2.0)
    layered = meshlayers.build(X, tris, D, {}, meshlayers.heights(1, 2, 2), 1.0, 3.0)
    assert len(layered.prisms) == 3 * len(tris)
    assert len(layered.tets) > 0


def test_thin_strip_folds(session):
    _, X, tris, D, _ = layer_directions(fillet_box(20, 8, 5, 2.4), 1.0, 3.0)
    with pytest.raises(meshlayers.LayerFailed) as failed:  # 3 deep in a strip 5 thick (at 2 it is valid: r 2.4 > 2)
        meshlayers.build(X, tris, D, {}, meshlayers.heights(1, 2, 3), 1.0, 3.0)
    assert failed.value.kind in ("fold", "core")


def assert_closed(layered, tris):
    """The faces of the prisms and tets used once are the surface triangles tris, the cut faces' side quads and their
    caps' triangles: the layers and the core close up."""
    count = {}
    for elements, shapes in ((layered.prisms, PRISM_FACES), (layered.tets, TET_FACES)):
        for e in elements:
            for f in shapes:
                key = frozenset(e[list(f)].tolist())
                count[key] = count.get(key, 0) + 1
    once = {key for key, n in count.items() if n == 1}
    expected = {frozenset(t.tolist()) for t in tris}
    for quads, triangles in layered.faces.values():
        expected |= {frozenset(q.tolist()) for q in quads} | {frozenset(t.tolist()) for t in triangles}
    assert once == expected


def test_wire_with_cut_ends(session):
    def make():
        return gmsh.model.occ.addCylinder(-5, 0, 0, 10, 0, 0, 1.0)

    def is_cut(face):
        com = gmsh.model.occ.getCenterOfMass(2, face)
        return abs(abs(com[0]) - 5) < 1e-9

    _, X, tris, D, rims = layer_directions(make, 0.2, 0.4, is_cut)
    assert len(rims) == 2
    layered = meshlayers.build(X, tris, D, rims, meshlayers.heights(0.2, 2, 2), 0.2, 0.5)
    assert len(layered.prisms) == 3 * len(tris)
    for face, rim in rims.items():
        quads, triangles = layered.faces[face]
        assert len(quads) == len(rim.edges) * 3
        assert len(triangles) > 0
    assert_closed(layered, tris)
    P = all_nodes(X, layered)
    assert (signed_volumes(P, layered.tets) > 0).all()
    for face in rims:
        on = [i + len(X) for i, w in enumerate(layered.where) if w == (2, face)]
        assert on and np.allclose(abs(P[on, 0]), 5)


def test_seam_cap_moved(session):
    def make():
        torus = gmsh.model.occ.addTorus(0, 0, 0, 4, 1.0)
        box = gmsh.model.occ.addBox(0, 0, -3, 8, 8, 6)
        return gmsh.model.occ.intersect([(3, torus)], [(3, box)])[0][0][1]

    def is_cut(face):
        com = gmsh.model.occ.getCenterOfMass(2, face)
        return abs(com[0]) < 1e-9 or abs(com[1]) < 1e-9

    _, X, tris, D, rims = layer_directions(make, 0.3, 0.4, is_cut)
    assert len(rims) == 2
    by_plane = {"x0" if abs(X[rim.edges[0, 0], 0]) < 1e-9 else "y0": face for face, rim in rims.items()}
    master, slave = by_plane["y0"], by_plane["x0"]  # the y = 0 face turned by 90 degrees about z is the x = 0 face
    rotation = [0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    layered = meshlayers.build(X, tris, D, rims, meshlayers.heights(0.2, 2, 2), 0.3, 0.6, [(slave, master, rotation)])
    P = all_nodes(X, layered)
    M = np.array(rotation, dtype=float).reshape(4, 4)
    moved = P[np.unique(layered.faces[master][1])] @ M[:3, :3].T + M[:3, 3]
    target = P[np.unique(layered.faces[slave][1])]
    assert len(moved) == len(target)
    size = np.ptp(X, axis=0).max()
    gap = np.linalg.norm(moved[:, None, :] - target[None, :, :], axis=2).min(axis=1)
    assert gap.max() <= 1e-9 * size
    assert (signed_volumes(P, layered.tets) > 0).all()


def test_core_restores_options(session):
    values = {
        "Mesh.MeshOnlyVisible": 1,
        "Mesh.MeshSizeMax": 7,
        "Mesh.MeshSizeExtendFromBoundary": 0,
        "Mesh.Algorithm3D": 10,
    }
    for name, value in values.items():
        gmsh.option.setNumber(name, value)
    gmsh.model.add("caller")
    square = np.array([[0.0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]])
    inner, cap_tris = meshlayers.cap(square, [], 0.5)
    assert len(cap_tris) >= 2
    assert gmsh.model.getCurrent() == "caller"
    # a tetrahedron's surface, outward
    X = np.array([[0.0, 0, 0], [2, 0, 0], [0, 2, 0], [0, 0, 2]])
    tris = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
    coords, tets = meshlayers.core(X, tris, [], 0.5, 1.0)
    assert len(tets) > 0
    assert (signed_volumes(np.vstack([X, coords]), tets) > 0).all()
    assert gmsh.model.getCurrent() == "caller"
    for name, value in values.items():
        assert gmsh.option.getNumber(name) == value, name


def test_heights_nearest_count():
    assert len(meshlayers.heights(1, 1, 2)) == 2  # sums 1 and 2.2: 2.2 is nearer 2
    assert len(meshlayers.heights(1, 1, 3)) == 3  # sums 2.2 and 3.64: 3.64 is nearer 3
    assert meshlayers.heights(1, 1, 3)[-1] == pytest.approx(3.0)
    assert len(meshlayers.heights(1, 2, 2.6)) == 4


OPTIONS = {
    "Mesh.MeshOnlyVisible": 1,
    "Mesh.MeshSizeMax": 7,
    "Mesh.MeshSizeExtendFromBoundary": 0,
    "Mesh.Algorithm3D": 10,
}


def assert_restored():
    assert gmsh.model.getCurrent() == "caller"
    for name, value in OPTIONS.items():
        assert gmsh.option.getNumber(name) == value, name


def test_cap_self_crossing_loop_fails(session):
    for name, value in OPTIONS.items():
        gmsh.option.setNumber(name, value)
    gmsh.model.add("caller")
    bowtie = np.array([[0.0, 0, 0], [1, 1, 0], [1, 0, 0], [0, 1, 0]])
    with pytest.raises(meshlayers.LayerFailed) as failed:
        meshlayers.cap(bowtie, [], 0.2)
    assert failed.value.kind == "core"
    assert_restored()


def test_core_failure_restores_options(session):
    for name, value in OPTIONS.items():
        gmsh.option.setNumber(name, value)
    gmsh.model.add("caller")
    X = np.array([[0.0, 0, 0], [2, 0, 0], [0, 2, 0], [0, 0, 2]])
    tris = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2]])  # a tetrahedron's surface less one face: open
    with pytest.raises(meshlayers.LayerFailed) as failed:
        meshlayers.core(X, tris, [], 0.5, 1.0)
    assert failed.value.kind == "core"
    assert_restored()


def test_note_printed_once_per_job(capsys):
    import meshcommon

    meshcommon._noted.clear()
    text = "Skin Layer Skin: MAT_ID 1 has a sharp edge on its surface; graded tetrahedra instead of parallel layers"
    for _ in range(3):  # a retried job builds again, and one MAT_ID may have several solids
        meshcommon._note(text)
    meshcommon._note(
        "Skin Layer Skin: MAT_ID 2 has a sharp edge on its surface; graded tetrahedra instead of parallel layers"
    )
    err = capsys.readouterr().err
    assert err.count(f"NOTE: {text}") == 1
    assert err.count("NOTE: ") == 2
    meshcommon._noted.clear()  # what run and check do for the next job
    meshcommon._note(text)
    assert capsys.readouterr().err.count("NOTE: ") == 1


def sphere_job(folder):
    """A job of the sphere r 5 (MAT_ID 1) with parallel layers in an air box, for meshcommon.run in-process."""
    from .test_mesher import layer_skin, write_box, write_occ

    os.makedirs(os.path.join(folder, "geometry"))
    write_occ(os.path.join(folder, "geometry", "vol_1.brep"), lambda occ: occ.addSphere(0, 0, 0, 5))
    write_box(os.path.join(folder, "geometry", "air.brep"), -20, -20, -20, 40, 40, 40)
    job = {
        "model_name": "Model",
        "mesh_file": os.path.join(folder, "pre_geom.msh"),
        "volumes": [{"mat_id": 1, "name": "Sphere", "file": "geometry/vol_1.brep", "size": 2.0}],
        "surfaces": [],
        "sizes": [],
        "air": {"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 4.0},
        "skin": [layer_skin()],
    }
    path = os.path.join(folder, "job.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    return path


def element_types(path, group):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(path)
        return {
            gmsh.model.mesh.getElementProperties(int(t))[0]
            for e in gmsh.model.getEntitiesForPhysicalGroup(3, group)
            for t in gmsh.model.mesh.getElements(3, e)[0]
        }
    finally:
        gmsh.finalize()


def test_wrong_sign_grows_no_layers_outward(tmp_path, monkeypatch, capsys):
    # every face's sign turned: the surface is inside out and the layers would grow outward, into the air, unfolded
    import mesher
    import meshcommon

    real = meshlayers._signs
    monkeypatch.setattr(meshlayers, "_signs", lambda vol: {f: -s for f, s in real(vol).items()})
    path = sphere_job(str(tmp_path))
    meshcommon.run(path, mesher.build, 3)
    err = capsys.readouterr().err
    assert (
        "NOTE: Skin Layer Skin: MAT_ID 1: the parallel layers would fold (the layer is too deep for its shape); graded"
        " tetrahedra instead" in err
    )
    assert element_types(str(tmp_path / "pre_geom.msh"), 1) == {"Tetrahedron 4"}


def test_seams_that_do_not_match_say_so(tmp_path, monkeypatch, capsys):
    # the ring cell of test_mesher's test_layered_ring_cells with its seams' corners taken to differ (meshsym._same
    # False while _layer_seams runs): note N8, not N5, and graded tetrahedra
    import math

    import mesher
    import meshgroups
    import meshsym
    from .test_mesher import layer_skin, turn_z, write_box, write_faces, write_round_ring

    folder = str(tmp_path)
    geometry = os.path.join(folder, "geometry")
    os.makedirs(geometry)
    write_round_ring(os.path.join(geometry, "cell_1.brep"), 20, 3, 90)
    files = write_faces(
        os.path.join(geometry, "cell_1.brep"), geometry, "skin_free_1", lambda c: math.hypot(c[0], c[1]) < 19.9
    )
    entry = layer_skin("Skin", (1,), 0.66, 2.0, 2.0, True)
    entry["faces"] = [{"mat_id": 1, "file": "geometry/" + f} for f in files]
    write_box(os.path.join(geometry, "air.brep"), -29, -29, -9, 58, 58, 18)
    volume = {"mat_id": 1, "name": "Ring", "file": "geometry/cell_1.brep", "size": 1.0}
    group = {
        "name": "Ring",
        "side": "fixed",
        "job": {"volumes": [volume], "surfaces": [], "sizes": [], "skin": [entry]},
        "cells": [1],
        "transforms": [turn_z(90 * k) for k in range(4)],
        "parts": [{"mat_id": 5 + c, "name": f"Copy{c}"} for c in range(4)],
        "rows": [{"cell": 1, "file": None, "parts": [0, 1, 2, 3]}],
    }
    air = {"name": "Air", "mat_id": 30, "file": "geometry/air.brep", "size": 4.0}
    free = [{"side": "fixed", "job": {"volumes": [], "surfaces": [], "sizes": [], "air": air}}]
    job = {
        "model_name": "Model",
        "mesh_file": os.path.join(folder, "pre_geom.msh"),
        "options": {},
        "symmetric": {"groups": [group], "free": free},
    }
    path = os.path.join(folder, "job.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    real = meshgroups._layer_seams

    def layer_seams(*args):
        with monkeypatch.context() as patch:
            patch.setattr(meshsym, "_same", lambda *a: False)
            real(*args)

    monkeypatch.setattr(meshgroups, "_layer_seams", layer_seams)
    meshgroups.run(path, mesher.build, 3)
    err = capsys.readouterr().err
    assert (
        "NOTE: Skin Layer Skin: MAT_ID 1: its seams with its own copies do not match; graded tetrahedra instead of"
        " parallel layers" in err
    )
    assert "meets a copy of another cell" not in err
    for c in range(4):
        assert element_types(str(tmp_path / "pre_geom.msh"), 5 + c) == {"Tetrahedron 4"}


# ---- cornered bodies (the parallel-layers spikes' bodies): at the real mesher's ratio, the layer two surface triangles
# deep (heights(0.5, 2, 2): 1.0 deep in all, on triangles of 0.5)

SIZE = 0.5
HEIGHTS = meshlayers.heights(0.5, 2, 2)
R, LEN = 3.0, 12.0  # the rods along z, their tips above z = LEN


def box():
    return gmsh.model.occ.addBox(0, 0, 0, 20, 10, 6)


def lblock():
    occ = gmsh.model.occ
    return occ.cut([(3, occ.addBox(0, 0, 0, 20, 20, 6))], [(3, occ.addBox(8, 8, -1, 20, 20, 8))])[0][0][1]


def plate_hole():
    occ = gmsh.model.occ
    return occ.cut([(3, occ.addBox(0, 0, 0, 30, 20, 5))], [(3, occ.addCylinder(12, 10, -1, 0, 0, 7, 4))])[0][0][1]


def extruded(points, height):
    """The prism of the plane polygon points ((x, y) each) extruded along z by height."""
    occ = gmsh.model.occ
    p = [occ.addPoint(x, y, 0) for x, y in points]
    lines = [occ.addLine(p[k], p[(k + 1) % len(p)]) for k in range(len(p))]
    out = occ.extrude([(2, occ.addPlaneSurface([occ.addCurveLoop(lines)]))], 0, 0, height)
    return [t for d, t in out if d == 3][0]


def hex_prism():
    return extruded([(8 * math.cos(math.pi * k / 3), 8 * math.sin(math.pi * k / 3)) for k in range(6)], 8)


def wedge(angle):
    """A wedge with angle degrees of material at its sharp edge, sides 20, 8 high."""

    def make():
        a = math.radians(angle)
        return extruded([(0, 0), (20, 0), (20 * math.cos(a), 20 * math.sin(a))], 8)

    make.__name__ = f"wedge({angle})"
    return make


def rod():
    return gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, LEN, R)


def fused(a, b):
    return gmsh.model.occ.fuse([(3, a)], [(3, b)])[0][0][1]


def flat_rod():
    return rod()


def chamfered_rod():
    return fused(rod(), gmsh.model.occ.addCone(0, 0, LEN, 0, 0, 1.5, R, R - 1.5))


def sphere_rod():
    return fused(rod(), gmsh.model.occ.addSphere(0, 0, LEN, R))


def cone_rod(full_angle):
    """The rod with a cone tip of full_angle degrees."""

    def make():
        height = R / math.tan(math.radians(full_angle / 2))
        return fused(rod(), gmsh.model.occ.addCone(0, 0, LEN, 0, 0, height, R, 0))

    make.__name__ = f"cone_rod({full_angle})"
    return make


def pyramid_rod(tip, apex=(0.0, 0.0), sides=4, turn=math.pi / 4):
    """A rod with a regular section of sides corners (at radius R, the first at the angle turn) with a pyramid tip tip
    high, its apex at apex (x, y); by default a square rod."""

    def make():
        occ = gmsh.model.occ
        ang = [turn + 2 * math.pi * k / sides for k in range(sides)]
        corners = [(R * math.cos(a), R * math.sin(a)) for a in ang]
        pts = [(x, y, 0.0) for x, y in corners] + [(x, y, LEN) for x, y in corners] + [(*apex, LEN + tip)]
        p = [occ.addPoint(*xyz) for xyz in pts]
        lines = {}

        def line(a, b):
            key = (min(a, b), max(a, b))
            if key not in lines:
                lines[key] = occ.addLine(p[key[0]], p[key[1]])
            return lines[key]

        n = sides
        faces = [list(range(n))] + [[k, (k + 1) % n, n + (k + 1) % n, n + k] for k in range(n)]
        faces += [[n + k, n + (k + 1) % n, 2 * n] for k in range(n)]
        loops = [occ.addCurveLoop([line(f[k], f[(k + 1) % len(f)]) for k in range(len(f))]) for f in faces]
        return occ.addVolume([occ.addSurfaceLoop([occ.addPlaneSurface([lp]) for lp in loops])])

    make.__name__ = f"pyramid_rod({tip})" if sides == 4 else f"pyramid_rod({tip}, {sides} sides)"
    return make


square_pyramid_rod = pyramid_rod(3.0)
sharp_pyramid_rod = pyramid_rod(8.0)
hex_pyramid_rod = pyramid_rod(3.0, sides=6, turn=0.0)


def box_patch():
    """A box whose top face carries a 4 x 4 patch (a terminal's contact): the patch is a cut inside a real face."""
    occ = gmsh.model.occ
    out, _ = occ.fragment([(3, occ.addBox(0, 0, 0, 20, 10, 6))], [(2, occ.addRectangle(8, 3, 6, 4, 4))])
    return [t for d, t in out if d == 3][0]


def plate_foot():
    """A plate 30 x 30 x 6 whose top face carries a 10 x 10 foot (a bar's, standing on it) 2 inside two of its edges:
    the foot is a real face in the plane of the top, so the curves around it are no edges."""
    occ = gmsh.model.occ
    out, _ = occ.fragment([(3, occ.addBox(0, 0, 0, 30, 30, 6))], [(2, occ.addRectangle(2, 2, 6, 10, 10))])
    return [t for d, t in out if d == 3][0]


def is_patch(face):
    return abs(gmsh.model.occ.getMass(2, face) - 16.0) < 1e-6


def on_plane(axis, value):
    """A test of a face: True when it lies in the plane where coordinate axis is value."""

    def test(face):
        box = gmsh.model.getBoundingBox(2, face)
        return abs(box[axis] - value) < 1e-6 and abs(box[axis + 3] - value) < 1e-6

    return test


def cut_to(make, planes):
    """make's body cut to the half spaces where coordinate axis >= value, for each (axis, value) of planes."""

    def make_cut():
        lo = [-50.0] * 3
        for axis, value in planes:
            lo[axis] = value
        box = gmsh.model.occ.addBox(*lo, *(50 - x for x in lo))
        return gmsh.model.occ.intersect([(3, make())], [(3, box)])[0][0][1]

    return make_cut


def build_on(make, size, cut=lambda face: False, planes=()):
    """make's body as apply_layers sees it, at surface size size: _check, then, unless it refuses, the layers of
    HEIGHTS and the core. planes: ((axis, value), ...), the body cut to the half spaces where coordinate axis >= value,
    its faces in those planes the cuts. Returns (why, layered or None, X, tris, vol)."""
    if planes:
        make, cut = cut_to(make, planes), lambda face: any(on_plane(*plane)(face) for plane in planes)
    tags, X, tris, real, cuts, signs, vol = layer_input(make, size, cut)
    why = meshlayers._check(real, cuts, signs)[0]
    if why:
        return why, None, X, tris, vol
    D, _ = meshlayers.directions(tags, X, real, cuts, signs, HEIGHTS[-1])
    rims, meets = meshlayers._rims(cuts, tags), meshlayers._meets(cuts, tags)
    return None, meshlayers.build(X, tris, D, rims, HEIGHTS, None, 2.0, meets=meets), X, tris, vol


def prism_volumes(P, prisms):
    """The volume of each prism (bottom 0 1 2, top 3 4 5) as three tetrahedra."""
    return sum(np.abs(signed_volumes(P, prisms[:, list(t)])) for t in ((0, 1, 2, 5), (0, 1, 5, 4), (0, 4, 5, 3)))


CORNERED = [
    box,
    lblock,
    plate_hole,
    hex_prism,
    flat_rod,
    chamfered_rod,
    sphere_rod,
    cone_rod(120),
    square_pyramid_rod,
    sharp_pyramid_rod,
    plate_foot,
]


@pytest.mark.parametrize("make", CORNERED, ids=lambda m: m.__name__)
def test_cornered_bodies_get_layers(session, make):
    why, layered, X, tris, vol = build_on(make, SIZE)
    assert why is None
    assert len(layered.prisms) == len(HEIGHTS) * len(tris)
    P = all_nodes(X, layered)
    assert (signed_volumes(P, layered.tets) > 0).all()
    total = prism_volumes(P, layered.prisms).sum() + signed_volumes(P, layered.tets).sum()
    assert total == pytest.approx(gmsh.model.occ.getMass(3, vol), rel=0.015)


@pytest.mark.parametrize(
    "make, planes",
    [
        (flat_rod, ((1, 0),)),
        (flat_rod, ((0, 0), (1, 0))),
        (flat_rod, ((0, 0), (1, 0), (2, 0))),
        (sphere_rod, ((0, 0), (1, 0))),
        (cone_rod(120), ((0, 0), (1, 0))),
        (hex_pyramid_rod, ((0, 0), (1, 0))),
        (box, ((0, 0), (1, 0), (2, 0))),
    ],
    ids=lambda v: v.__name__ if callable(v) else "".join("xyz"[a] for a, _ in v),
)
def test_bodies_on_meeting_cuts_get_layers(session, make, planes):
    # the body cut to x, y, z >= 0 as the planes say: two cuts meet on an edge (a quarter rod's axis), three at a
    # corner where only cuts meet (an eighth of a box)
    why, layered, X, tris, vol = build_on(make, SIZE, planes=planes)
    assert why is None
    P = all_nodes(X, layered)
    assert (signed_volumes(P, layered.tets) > 0).all()
    total = prism_volumes(P, layered.prisms).sum() + signed_volumes(P, layered.tets).sum()
    assert total == pytest.approx(gmsh.model.occ.getMass(3, vol), rel=0.015)
    assert_closed(layered, tris)
    on_edge = [w for w in layered.where if w[0] == 1]
    assert (len(planes) >= 2) == bool(on_edge)


def test_cut_ringed_by_cuts(session):
    # a slab on the model's floor filling it sideways: only its top is real, and its bottom's whole rim is edges
    # between cuts, with no surface triangle at it (no mean of an empty rim)
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        why, layered, X, tris, vol = build_on(box, SIZE, lambda face: not on_plane(2, 6)(face))
    assert why is None
    assert_closed(layered, tris)
    P = all_nodes(X, layered)
    assert (signed_volumes(P, layered.tets) > 0).all()


@pytest.mark.parametrize(
    "make, cut, why", [(wedge(25), None, "sharp"), (cone_rod(60), None, "tip"), (box_patch, is_patch, "cut")]
)
def test_refused_bodies(session, make, cut, why):
    assert build_on(make, SIZE, cut or (lambda face: False))[0] == why


def test_corner_with_a_lower_residual(session, monkeypatch):
    # the square rod with its pyramid apex off the axis: four faces at the apex whose mitre misses them a little
    monkeypatch.setattr(layerrules, "RESIDUAL", 0.01)
    assert build_on(pyramid_rod(3.0, (1.0, 0.5)), SIZE)[0] == "corner"
    monkeypatch.setattr(layerrules, "RESIDUAL", 0.2)
    assert build_on(pyramid_rod(3.0, (1.0, 0.5)), SIZE)[0] is None


@pytest.mark.parametrize("make", [lambda: gmsh.model.occ.addSphere(0, 0, 0, 5), box])
def test_the_blend_leaves_smooth_and_convex_bodies_alone(session, make):
    tags, X, tris, real, cuts, signs, _ = layer_input(make, SIZE)
    deep = meshlayers.directions(tags, X, real, cuts, signs, 1.0)[0]
    assert np.array_equal(deep, meshlayers.directions(tags, X, real, cuts, signs, 1e-9)[0])


def test_the_blend_keeps_the_depth_on_a_cone_tip(session):
    tags, X, tris, real, cuts, signs, _ = layer_input(cone_rod(120), SIZE)
    D = meshlayers.directions(tags, X, real, cuts, signs, 1.0)[0]
    assert not np.array_equal(D, meshlayers.directions(tags, X, real, cuts, signs, 1e-9)[0])  # the blend did act
    (cone,) = [f for f in real if gmsh.model.getType(2, f) == "Cone"]
    i, normals, _ = meshlayers._face_nodes([cone], signs, tags, X)[cone]
    finite = np.isfinite(normals).all(axis=1)
    assert (~finite).sum() == 1  # the apex: no CAD normal, so its rows are those of the nodes around it
    assert np.einsum("ij,ij->i", normals[finite], D[i[finite]]) == pytest.approx(1)
