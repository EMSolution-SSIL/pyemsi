"""Section items through a real Study (spec 4): a swept body in a Padding Box Air Region whose start face carries mesh
items, validated, meshed by the real mesher and read back. Run from the repo root:
pixi run -e addon pytest tests/freecad_addon/test_swept_sections.py -n auto"""

import collections
import itertools

import FreeCAD as App
import Part
import pytest

from emsolution import airshapes, geometry, jobwriter, objects, validation

from . import cases, symcases
from .sweep_catalogue import KINDS, PROFILES
from .test_mesher import inner_free_faces

V = App.Vector
COPPER = 5.8e7  # S/m


@pytest.fixture
def doc():
    document = App.newDocument("SweptSection")
    yield document
    App.closeDocument(document.Name)


def swept_study(doc, shape, size, pad, air_size, path_size=0.0):
    """(study, body, item, start): shape in a Padding Box Air Region (pad mm), the Study's size `size`, and a Swept Body;
    start is the name of the section face (the recogniser's choice of the start face)."""
    study, (body,) = cases.new_study(doc, "3D", [("Body", shape)])
    study.MeshSizesGroup.DefaultMeshSize = size
    air = cases.fit_air(study, [body], 0)
    for key, _ in airshapes.padding_sides("Box", "3D"):
        setattr(air, f"Pad{key}", pad)
    cases.finish(study, [body], air)
    objects.make_mesh_size(study, air_size, [(air, "")])
    item = cases.swept(study, [(body, "")], path_size=path_size)
    doc.recompute()
    (section,) = validation.swept_sections(study)[body.Name]
    return study, body, item, section.start


def skin_on(study, body, sub, f):
    """A copper Skin Layer at f Hz on sub of body."""
    item = objects.make_skin_layer(study, [(body, sub)])
    item.Frequency, item.Conductivity, item.RelativePermeability = f, COPPER, 1.0
    item.SkinDepth = objects.skin_depth(f, COPPER, 1.0)
    return item


def pick_whole(item, body, sub):
    """item (a Transfinite Body or Recombine of the whole body) picking sub of body instead."""
    item.References = [(body, sub)]
    return item


def edges_of(body, face):
    """[(name, length)] of the edges of a face of body."""
    shape = geometry.global_shape(body)
    pool = list(shape.Edges)
    return [
        (f"Edge{next(k for k, e in enumerate(pool, 1) if e.isSame(edge))}", edge.Length)
        for edge in shape.getElement(face).Edges
    ]


def mesh(study, path):
    """Validate (no errors), mesh, and read the body: (mesh_and_read's namespace, its element types, its nodes and
    free faces inside)."""
    study.Document.recompute()
    errors = validation.errors(validation.validate(study))
    assert not errors, [p.text for p in errors]
    symcases.finish(study, path)
    r = symcases.mesh_and_read(study, timeout=540)
    assert r.ok, r.refused
    return r, body_mesh(study)


def body_mesh(study, name="Body"):
    """A namespace of the physical group name of the mesh: types {name: count}, nodes (n, 3), free (the faces used once
    that are not on the box of the model)."""
    import types

    import gmsh
    import numpy as np

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(jobwriter.mesh_file(study))
        out = types.SimpleNamespace(types=collections.Counter(), nodes=np.zeros((0, 3)))
        for d, tag in gmsh.model.getPhysicalGroups(3):
            if gmsh.model.getPhysicalName(d, tag) != name:
                continue
            out.nodes = gmsh.model.mesh.getNodesForPhysicalGroup(d, tag)[1].reshape(-1, 3)
            for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag):
                for etype, elements, _ in zip(*gmsh.model.mesh.getElements(3, ent)):
                    out.types[gmsh.model.mesh.getElementProperties(etype)[0]] += len(elements)
        lo, hi = gmsh.model.getBoundingBox(-1, -1)[:3], gmsh.model.getBoundingBox(-1, -1)[3:]
        out.free = inner_free_faces((*lo, *(h - low for h, low in zip(hi, lo))))
    finally:
        gmsh.finalize()
    return out


def steps(values):
    """The differences between the sorted distinct values (rounded to 1e-6)."""
    v = sorted({round(float(x), 6) for x in values})
    return [b - a for a, b in itertools.pairwise(v)]


def bar(doc):
    return swept_study(doc, Part.makeBox(10, 4, 100, V(-5, -2, 0)), size=4, pad=30, air_size=8)


def bend(doc):
    return swept_study(doc, KINDS["bend"](PROFILES["rect"](1.0)), size=0.75, pad=6, air_size=3)


def wire(doc):
    return swept_study(doc, Part.makeCylinder(3, 100), size=2, pad=20, air_size=8, path_size=5.0)


def test_a_displayed_body_is_still_a_sweep(doc):
    """The GUI gives every shape a display mesh, and OCC's BoundBox then follows the mesh, not the geometry: a round end
    face came out smaller than its moved copy, so the body was no sweep and its section picks were refused."""
    study, body, item, start = wire(doc)
    skin_on(study, body, start, 1000)
    body.Shape.tessellate(0.5)  # what the 3D view does; the mesh is kept on the shape's faces
    assert body.Shape.Faces[1].BoundBox.YMax < 3 - 1e-4  # the mesh's box, not the radius 3 circle's
    assert validation.errors(validation.validate(study)) == []
    assert validation.swept_sections(study)[body.Name][0].start == start


def skinned_wire(doc, path, rotation):
    """The types of the mesh of a round wire along z, turned by rotation (a placement, as PartDesign leaves it), with a
    quad skin on its section."""
    shape = Part.makeCylinder(10, 20)
    shape.Placement = App.Placement(V(), rotation)
    study, body, item, start = swept_study(doc, shape, size=4, pad=10, air_size=8, path_size=5.0)
    skin = skin_on(study, body, start, 1000)  # skin depth 2.1 mm: rows 6.3 mm deep in a 10 mm radius
    skin.QuadLayers = True
    return mesh(study, path)[1].types


TURNS = {
    "about_x": App.Rotation(V(1, 0, 0), 90),  # along -y: the rows broke up here
    "core_coil": App.Rotation(0, -90, 270),  # along x, as the PartDesign Core of core_coil.FCStd
    "odd": App.Rotation(30, 40, 50),
    # a hair off the XY plane, either way up: facing almost -z, the turn onto +z divided by zero and gmsh hung for hours
    "hair_up": App.Rotation(V(1, 0, 0), 1e-6),
    "hair_down": App.Rotation(V(1, 0, 0), 180 + 1e-6),
}


@pytest.mark.parametrize("turn", TURNS)
def test_a_skinned_section_off_the_xy_plane(doc, tmp_path, turn):
    """gmsh's BoundaryLayer field is 2D: on a section not in the XY plane its rows broke up (full in some sectors, one
    row or triangles in others). The section is meshed turned into the XY plane: the same quad rows as a wire along z
    (the triangles of the core may differ: gmsh's triangulation depends on the orientation)."""
    doc_z = App.newDocument("SweptSectionZ")
    try:
        along_z = skinned_wire(doc_z, str(tmp_path / "z.FCStd"), App.Rotation())
    finally:
        App.closeDocument(doc_z.Name)
    assert along_z["Hexahedron 8"] > 0  # the quad rows, swept
    assert skinned_wire(doc, str(tmp_path / "d.FCStd"), TURNS[turn])["Hexahedron 8"] == along_z["Hexahedron 8"]


def test_bar_with_a_section_skin(doc, tmp_path):
    study, body, item, start = bar(doc)
    skin_on(study, body, start, 1000)
    r, m = mesh(study, str(tmp_path / "a.FCStd"))
    # the section as a 2D face with that Skin Layer: graded triangles (its corners are sharp), no automatic grid
    assert set(m.types) == {"Prism 6"} and not m.free and r.inverted == 0
    z = steps(m.nodes[:, 2])
    assert max(z) - min(z) < 1e-6  # the section pick does not grade the path
    first = [p for p in m.nodes if abs(p[2] - min(m.nodes[:, 2])) < 1e-6]
    assert len(first) >= 30  # the skin grades the section (size 4 alone leaves about ten nodes)
    # with a Transfinite Body and a Recombine on the section too: the graded grid
    doc3 = App.newDocument("SweptSectionGrid")
    try:
        study, body, item, start = bar(doc3)
        skin_on(study, body, start, 1000)
        pick_whole(objects.make_transfinite_body(study, [body]), body, start)
        pick_whole(objects.make_recombine(study, [body]), body, start)
        r, m = mesh(study, str(tmp_path / "c.FCStd"))
        assert set(m.types) == {"Hexahedron 8"} and not m.free and r.inverted == 0
        x = steps(m.nodes[:, 0])
        assert min(x) < 0.8 * max(x)
    finally:
        App.closeDocument(doc3.Name)


def test_bar_with_counts(doc, tmp_path):
    study, body, item, start = bar(doc)
    study.MeshSizesGroup.DefaultMeshSize = 2
    pick_whole(objects.make_transfinite_body(study, [body]), body, start)
    long_edge = next(name for name, length in edges_of(body, start) if abs(length - 10) < 1e-6)
    objects.make_transfinite_edges(study, 9, [(body, long_edge)])
    # a Transfinite Body alone: structured triangles, as on a 2D face, so prisms
    r, m = mesh(study, str(tmp_path / "a.FCStd"))
    assert set(m.types) == {"Prism 6"} and not m.free
    rows, stations = len(steps(m.nodes[:, 1])), len(steps(m.nodes[:, 2]))
    assert len(steps(m.nodes[:, 0])) == 9
    assert m.types["Prism 6"] == 2 * 9 * rows * stations
    # with a Recombine on the section too: the same grid of hexahedra
    pick_whole(objects.make_recombine(study, [body]), body, start)
    r, m = mesh(study, str(tmp_path / "b.FCStd"))
    assert set(m.types) == {"Hexahedron 8"} and not m.free
    assert (len(steps(m.nodes[:, 0])), len(steps(m.nodes[:, 1])), len(steps(m.nodes[:, 2]))) == (9, rows, stations)
    assert m.types["Hexahedron 8"] == 9 * rows * stations


def test_bend_with_a_structured_skinned_section(doc, tmp_path):
    study, body, item, start = bend(doc)
    pick_whole(objects.make_transfinite_body(study, [body]), body, start)
    pick_whole(objects.make_recombine(study, [body]), body, start)
    skin_on(study, body, start, 100000)
    r, m = mesh(study, str(tmp_path / "a.FCStd"))
    assert set(m.types) == {"Hexahedron 8"} and r.inverted == 0 and not m.free
    leg = m.nodes[m.nodes[:, 2] < 19]  # the first leg of the path runs along z: its nodes show the section
    for axis in (0, 1):
        d = steps(leg[:, axis])
        assert min(d) < 0.8 * max(d), axis  # the skin grades the section across


def test_wire_recombined_on_the_face(doc, tmp_path):
    study, body, item, start = wire(doc)
    pick_whole(objects.make_recombine(study, [body]), body, start)
    r, m = mesh(study, str(tmp_path / "a.FCStd"))
    assert set(m.types) == {"Hexahedron 8"} and r.inverted == 0 and not m.free


def test_wire_with_a_mesh_size_on_its_edge(doc, tmp_path):
    study, body, item, start = wire(doc)
    r, plain = mesh(study, str(tmp_path / "a.FCStd"))
    circle = edges_of(body, start)[0][0]
    objects.make_mesh_size(study, 0.3, [(body, circle)])
    r, fine = mesh(study, str(tmp_path / "b.FCStd"))
    assert set(fine.types) <= {"Prism 6", "Hexahedron 8"} and not fine.free and r.inverted == 0

    def section_nodes(m):
        z0 = m.nodes[:, 2].min()
        return len({(round(float(x), 6), round(float(y), 6)) for x, y, z in m.nodes if abs(z - z0) < 1e-6})

    assert section_nodes(fine) > section_nodes(plain)


def along_wire(doc, path, along):
    """(mesh_and_read's namespace, the body's mesh) of the round wire of skinned_wire (radius 10, size 4, quad rows
    on its section, δ 2.1 mm) with the Skin Layer's size along the surface."""
    study, body, item, start = swept_study(doc, Part.makeCylinder(10, 20), size=4, pad=10, air_size=8, path_size=5.0)
    skin = skin_on(study, body, start, 1000)
    skin.QuadLayers = True
    skin.SurfaceSize = along
    return mesh(study, path)


def test_swept_body_with_along_end_to_end(doc, tmp_path):
    """A swept wire whose section's Skin Layer has a size along the surface (3 mm, against a first layer of about 1
    mm): its quad rows swept into hexahedra, fewer elements than without it, and no section meshed again."""
    doc0 = App.newDocument("SweptSectionToday")
    try:
        _, today = along_wire(doc0, str(tmp_path / "today.FCStd"), 0)
    finally:
        App.closeDocument(doc0.Name)
    r, m = along_wire(doc, str(tmp_path / "along.FCStd"), 3)
    assert m.types["Hexahedron 8"] > 0 and not m.free and r.inverted == 0
    assert sum(m.types.values()) < sum(today.types.values())
    assert not [n for n in r.notes if "meshed again" in n]
