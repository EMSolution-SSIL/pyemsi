"""Study, ID table and job writer tests.
Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_study.py"""

import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import FreeCAD as App
import Part
import gmsh
from BOPTools import SplitAPI

from emsolution import geometry, jobwriter, layerrules, objects, sweeps, validation

from . import cases
from .materialdata import STEEL, record
from .test_sweeps import helix_pipe, racetrack, strip_pipe_body
from .test_mesher import inner_free_faces

MESHER = os.path.join(os.path.dirname(__file__), "..", "..", "freecad_addon", "emsolution", "mesher.py")
MESHER2D = os.path.join(os.path.dirname(__file__), "..", "..", "freecad_addon", "emsolution", "mesher2d.py")
sys.path.insert(0, os.path.dirname(MESHER))  # meshsweep imports its neighbours by bare name, as in the mesher process
import meshsweep  # noqa: E402 - needs the path above

# sections in z = 0 of test_meshsweep's cornered sections: WIDE 10 x 40, THIN 10 x 4, WEDGE a 20° corner at the origin
WIDE = ((-5, -20), (5, -20), (5, 20), (-5, 20))
THIN = ((-5, -2), (5, -2), (5, 2), (-5, 2))
WEDGE = ((0, 0), (40, 0), (40, 40 * math.tan(math.radians(20))))


def polygon_face(points):
    """The plane face in z = 0 inside the polygon through points (x, y)."""
    corners = [App.Vector(x, y, 0) for x, y in points]
    return Part.Face(Part.makePolygon(corners + corners[:1]))


def outline_face(edges):
    """The plane face in z = 0 bounded by edges: (x, y) pairs joined by lines, or (start, centre, end) circular arcs of
    at most 180° (test_meshsweep's write_outline)."""
    out = []
    for e in edges:
        a, b = App.Vector(*e[0], 0), App.Vector(*e[-1], 0)
        if len(e) == 2:
            out.append(Part.LineSegment(a, b).toShape())
            continue
        c = App.Vector(*e[1], 0)
        mid = (a - c).normalize() + (b - c).normalize()
        out.append(Part.Arc(a, c + mid.normalize() * (a - c).Length, b).toShape())
    return Part.Face(Part.Wire(out))


# 20 x 12, one corner rounded by a radius of 2 (below the 3 mm of layers), the others sharp
ROUNDED_2 = [
    ((0, 0), (20, 0)),
    ((20, 0), (20, 10)),
    ((20, 10), (18, 10), (18, 12)),
    ((18, 12), (0, 12)),
    ((0, 12), (0, 0)),
]
# an L 20 x 20 with arms 10 wide, its inward corner rounded by a radius of 1: a hollow arc, the ring takes it
HOLLOW_1 = [
    ((0, 0), (20, 0)),
    ((20, 0), (20, 10)),
    ((20, 10), (11, 10)),
    ((11, 10), (11, 11), (10, 11)),
    ((10, 11), (10, 20)),
    ((10, 20), (0, 20)),
    ((0, 20), (0, 0)),
]


def spline_face(straight=False):
    """WIDE with its top side a B-spline: curved (a parabola, test_meshsweep's SPLINE), or straight."""
    corners = [App.Vector(x, y, 0) for x, y in WIDE]
    top = Part.BSplineCurve()
    top.buildFromPoles([corners[2], App.Vector(0, 20 if straight else 22, 0), corners[3]], False, 2)
    edges = [Part.LineSegment(corners[k], corners[k + 1]).toShape() for k in (0, 1)]
    edges += [top.toShape(), Part.LineSegment(corners[3], corners[0]).toShape()]
    return Part.Face(Part.Wire(edges))


def msh_element_types(path, dim):
    """Gmsh element type numbers of the dim-D entity blocks in an ASCII msh 4.1 file."""
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().split("$Elements\n", 1)[1].split("$EndElements", 1)[0].splitlines()
    types, k = set(), 1  # line 0: numEntityBlocks numElements minTag maxTag
    while k < len(lines):
        d, _, t, n = map(int, lines[k].split())  # block header: entityDim entityTag elementType numElements
        if d == dim:
            types.add(t)
        k += n + 1
    return types


class StudyTest(unittest.TestCase):
    def setUp(self):
        self.doc = App.newDocument("T")
        self.tmp = tempfile.TemporaryDirectory()
        self.study = objects.make_study(self.doc)
        self.doc.saveAs(os.path.join(self.tmp.name, "T.FCStd"))  # the temporary folder is the simulation folder

    def tearDown(self):
        App.closeDocument(self.doc.Name)
        self.tmp.cleanup()

    def box(self, name, x=0.0, size=10.0):
        b = self.doc.addObject("Part::Box", name)
        b.Length = b.Width = b.Height = size
        b.Placement.Base = App.Vector(x, 0, 0)
        self.doc.recompute()
        return b

    def exclude(self, *bodies):
        """Leave bodies (or containers) out of the Study."""
        objects.set_excluded(self.study, [*self.study.Excluded, *bodies])

    def replace_study(self, dimension="2D", label="Section"):
        """A new Study in place of self.study: one Study per document."""
        objects.delete_contents(self.study)
        self.doc.removeObject(self.study.Name)
        self.study = objects.make_study(self.doc, dimension, label)
        return self.study

    def steel(self):
        """The Study's Steel library material, made on first use."""
        found = [o for o in objects.library_materials(self.study) if o.MaterialId == "user:steel"]
        return found[0] if found else self.lib()

    def assign(self, bodies, potential=0, lib=None):
        """Assignments on bodies; lib defaults to Steel."""
        return objects.assign(self.study, bodies, lib or self.steel(), potential)

    def ids(self):
        return dict(self.study.MatIds), dict(self.study.SmatIds)

    def scratch(self, *parts):
        return os.path.join(jobwriter.scratch_folder(self.study), *parts)

    def assertStudyError(self, text):
        with self.assertRaises(jobwriter.StudyError) as ctx:
            jobwriter.check(self.study)
        self.assertIn(text, str(ctx.exception))

    # --- IDs ---------------------------------------------------------------

    def test_refine_near_defaults_and_row(self):
        a = self.box("A")
        self.study.MeshSizesGroup.DefaultMeshSize = 4.0
        item = objects.make_refine_near(self.study, [(a, "Edge1")])
        self.assertEqual((item.FineSize.Value, item.CoarseSize.Value, item.GrowthDistance.Value), (2.0, 4.0, 10.0))
        self.assertEqual(item.FineDistance.Value, 0.0)
        self.assertEqual(objects.refine_items(self.study), [item])
        self.assertTrue(objects.is_item(item))
        self.assertEqual(objects.item_refs(item), [(a, "Edge1")])
        self.assertEqual(
            objects.mesh_size_rows(self.study),
            [(item, [(a, "Edge1")], ["RefineNear", "2 → 4 mm over 10 mm", "A.Edge1"])],
        )

    def test_refine_near_row_names_its_limit(self):
        a = self.box("A")
        objects.make_refine_near(self.study, [(a, "Face2")], 0.4, 4, 10, limit_to=[a])
        self.assertEqual(objects.mesh_size_rows(self.study)[0][2][1], "0.4 → 4 mm over 10 mm in A")

    def test_ids_follow_tree_order_and_stay_after_adding_a_body(self):
        for name, x in (("A", 0), ("B", 10), ("C", 20)):
            self.box(name, x)
        objects.update_ids(self.study)
        self.assertEqual(self.ids()[0], {"A": "1", "B": "2", "C": "3"})
        self.box("D", 30)
        objects.update_ids(self.study)
        self.assertEqual(self.ids()[0], {"A": "1", "B": "2", "C": "3", "D": "4"})

    def test_surface_ids_one_per_excitation_and_body(self):
        a, b = self.box("A"), self.box("B", 10)
        objects.make_excitation(self.study, "Terminal", [(a, "Face1"), (a, "Face2"), (b, "Face1")])
        objects.update_ids(self.study)
        self.assertEqual(self.ids()[1], {"Excitation|A": "1001", "Excitation|B": "1002"})

    def test_rename_keeps_id_and_changes_name(self):
        a = self.box("A")
        objects.update_ids(self.study)
        a.Label = "Coil"
        objects.update_ids(self.study)
        self.assertEqual(objects.id_rows(self.study), [("MatIds", "A", "Coil", 1)])

    def test_deleted_body_id_is_not_reused(self):
        self.box("A"), self.box("B", 10)
        objects.update_ids(self.study)
        self.doc.removeObject("B")
        self.box("C", 20)
        objects.update_ids(self.study)
        self.assertEqual(self.ids()[0], {"A": "1", "C": "3"})

    def test_set_id_refuses_duplicates_and_raises_counter(self):
        a, _ = self.box("A"), self.box("B", 10)
        objects.make_excitation(self.study, "T", [(a, "Face1")])
        objects.update_ids(self.study)
        with self.assertRaises(ValueError):
            objects.set_id(self.study, "MatIds", "A", 2)
        with self.assertRaises(ValueError):
            objects.set_id(self.study, "MatIds", "A", 1001)
        objects.set_id(self.study, "MatIds", "A", 50)
        self.assertEqual(self.study.NextMatId, 51)
        self.box("C", 20)
        objects.update_ids(self.study)
        self.assertEqual(self.study.MatIds["C"], "51")

    def test_study_is_made_with_the_chosen_movement(self):
        self.assertEqual(self.study.Movement, "No movement")
        sliding = objects.make_study(self.doc, "2D", "Slider", "Sliding motion")
        self.assertEqual((sliding.Dimension, sliding.Movement), ("2D", "Sliding motion"))
        with self.assertRaises(ValueError):
            objects.make_study(self.doc, "2D", "Bad", "Spinning")

    def test_study_has_mat_and_smat_tables_only(self):
        for prop in ("MatIds", "SmatIds", "NextMatId", "NextSmatId"):
            self.assertIn(prop, self.study.PropertiesList)
        for prop in ("VolumeIds", "SurfaceIds", "NextVolumeId", "NextSurfaceId"):
            self.assertNotIn(prop, self.study.PropertiesList)
        self.assertEqual((self.study.NextMatId, self.study.NextSmatId), (1, 1001))

    def test_new_volume_ids_skip_numbers_used_by_surfaces(self):
        a, b = self.box("A"), self.box("B", 10)
        self.exclude(b)
        objects.make_excitation(self.study, "T", [(a, "Face1")])
        objects.update_ids(self.study)
        objects.set_id(self.study, "SmatIds", "Excitation|A", 2)
        objects.set_excluded(self.study, [])
        objects.update_ids(self.study)
        self.assertEqual(self.study.MatIds["B"], "3")

    def test_volume_names_are_body_labels_and_survive_reload(self):
        self.box("Air"), self.box("A", 10), self.box("B", 20)
        objects.update_ids(self.study)
        names = ["Air", "A", "B"]
        self.assertEqual([r[2] for r in objects.id_rows(self.study)], names)
        path = os.path.join(self.tmp.name, "t.FCStd")
        self.doc.saveAs(path)
        App.closeDocument(self.doc.Name)
        self.doc = App.openDocument(path)
        study = objects.find_study(self.doc)
        self.assertEqual([r[2] for r in objects.id_rows(study)], names)

    # --- tree objects ------------------------------------------------------

    def test_pad_face_resolves_to_body(self):
        body = self.doc.addObject("PartDesign::Body", "Body")
        cube = body.newObject("PartDesign::AdditiveBox", "Cube")
        self.doc.recompute()
        self.assertEqual(objects.owning_body(cube).Name, "Body")
        self.assertEqual(objects.owning_body(body).Name, "Body")

    def test_only_solid_bodies_can_be_picked(self):
        body = self.doc.addObject("PartDesign::Body", "Body")
        cube = body.newObject("PartDesign::AdditiveBox", "Cube")
        box = self.box("A")
        (mat,) = self.assign([box])
        part = self.doc.addObject("App::Part", "Part")
        self.assertEqual(objects.pick_body(cube).Name, "Body")
        self.assertEqual(objects.pick_body(box).Name, "A")
        # a material linking to its own folder would be a loop in the document
        for obj in (self.study, self.study.MaterialsGroup, mat, part):
            self.assertIsNone(objects.pick_body(obj), obj.Name)

    def test_items_may_link_to_bodies_inside_a_part(self):
        # plain links may not reach into an App::Part; FreeCAD warns on every recompute
        (mat,) = self.assign([self.box("A")])
        self.assertEqual(mat.getTypeIdOfProperty("Body"), "App::PropertyLinkGlobal")
        for item in (objects.make_excitation(self.study, "In", []), objects.make_mesh_size(self.study, 1.0, [])):
            self.assertTrue(item.getTypeIdOfProperty("References").endswith("Global"), item.Name)

    def test_study_survives_save_and_reload(self):
        a = self.box("A")
        self.assign([a])
        objects.update_ids(self.study)
        path = os.path.join(self.tmp.name, "t.FCStd")
        self.doc.saveAs(path)
        App.closeDocument(self.doc.Name)
        self.doc = App.openDocument(path)
        study = objects.find_study(self.doc)
        self.assertIsNotNone(study)
        self.assertIsInstance(objects.materials(study)[0].Proxy, objects.Material)
        self.assertEqual(objects.materials(study)[0].Body.Name, "A")
        self.assertEqual(study.MatIds, {"A": "1"})

    def test_an_old_study_drops_its_geometry_lists_and_gets_excluded(self):
        a, _ = self.box("A"), self.box("B", 20)
        self.study.removeProperty("Excluded")
        self.study.addProperty("App::PropertyEnumeration", "MainMode", "Geometry")
        self.study.MainMode = ["Unassigned", "Container", "Manual"]
        self.study.addProperty("App::PropertyLinkListGlobal", "MainObjects", "Geometry")
        self.study.MainObjects = [a]  # saved before the whole document was the geometry: not converted
        path = os.path.join(self.tmp.name, "old.FCStd")
        self.doc.saveAs(path)
        App.closeDocument(self.doc.Name)
        self.doc = App.openDocument(path)
        self.study = objects.find_study(self.doc)
        self.assertNotIn("MainMode", self.study.PropertiesList)
        self.assertNotIn("MainObjects", self.study.PropertiesList)
        self.assertEqual((self.study.Excluded, self.study.getEditorMode("Excluded")), ([], ["Hidden"]))
        self.assertEqual([o.Name for o in objects.study_bodies(self.study)], ["A", "B"])

    def test_folders_keep_their_names(self):
        folder = self.study.MaterialsGroup
        folder.Label = "Stuff"
        self.assertEqual(folder.Label, "Materials")
        self.assertEqual(
            [f.Label for f in self.study.Group],
            ["Material Library", "Materials", "Excitations", "Mesh Sizes", "Air Regions"],
        )

    def lib(self, material_id="user:steel", name="Steel", family="electrical_steel"):
        return objects.make_library_material(self.study, json.dumps(record(material_id, name, family, STEEL)))

    def test_library_material_mirrors_its_record(self):
        lib = self.lib()
        self.assertEqual((lib.Label, lib.MaterialId, lib.Family), ("Steel", "user:steel", "electrical_steel"))
        self.assertEqual(lib.getEditorMode("Record"), ["Hidden"])
        self.assertEqual(lib.getEditorMode("MaterialId"), ["ReadOnly"])
        self.assertEqual(objects.library_materials(self.study), [lib])
        self.assertFalse(objects.is_item(lib))
        self.assertIsNone(objects.pick_body(lib))

    def test_deleting_a_study_takes_everything_it_owns(self):
        a = self.box("A")
        self.assign([a])
        objects.make_excitation(self.study, "In", [(a, "Face1")])
        objects.make_mesh_size(self.study, 1.0, [(a, "")])
        result = self.doc.addObject("App::FeaturePython", "MeshResult")  # stands in for the Fem mesh
        self.study.addObject(result)
        self.study.MeshResult = result
        second = objects.make_study(self.doc)
        objects.make_library_material(second, json.dumps(record("user:air", "Air")))
        keep = {"A", second.Name} | {o.Name for o in objects.study_contents(second)}
        owned = objects.study_contents(self.study)
        self.assertEqual(len(owned), 5 + 5)  # five folders; assignment, library material, excitation, size, result
        objects.delete_contents(self.study)
        self.doc.removeObject(self.study.Name)
        self.assertEqual({o.Name for o in self.doc.Objects}, keep)

    def test_library_material_left_without_a_study_has_no_users(self):
        lib = self.lib()
        self.doc.removeObject(self.study.Name)  # its folders and items stay behind
        self.assertEqual(objects.material_users(lib), [])
        self.assertEqual(objects.user_labels(lib), [])

    def test_renaming_a_library_material_renames_its_record(self):
        lib = self.lib()
        lib.Label = "Silicon steel"
        data = json.loads(lib.Record)
        self.assertEqual(data["identity"]["name"], "Silicon steel")
        self.assertEqual((data["material_id"], lib.MaterialId), ("user:steel", "user:steel"))
        record_before = lib.Record
        lib.Label = "Silicon steel"
        self.assertEqual(lib.Record, record_before)

    def test_assign_makes_one_assignment_per_body(self):
        a, b = self.box("A"), self.box("B", 10)
        steel, air = self.lib(), self.lib("user:air", "Air", "generic")
        first = self.assign([a, b], 2, steel)
        self.assertEqual([(m.Body, m.LibraryMaterial, m.Potential) for m in first], [(a, steel, 2), (b, steel, 2)])
        self.assertEqual([m.Label for m in first], ["A: Steel", "B: Steel"])
        self.assertEqual(first[0].GroupName, "A")
        self.assertFalse(hasattr(first[0], "References"))
        again = objects.assign(self.study, [b, b], air, 0)
        self.assertEqual(again, [first[1], first[1]])
        self.assertEqual(objects.materials(self.study), first)
        self.assertEqual((first[1].LibraryMaterial, first[1].Potential, first[1].Label), (air, 0, "B: Air"))
        self.assertEqual(objects.material_users(steel), [first[0]])
        self.assertEqual(objects.user_labels(steel), ["A"])
        self.assertEqual(objects.assignment_of(self.study), {"A": first[0], "B": first[1]})
        objects.unassign(self.study, [a, self.box("C", 20)])
        self.assertEqual(objects.materials(self.study), [first[1]])
        self.assertEqual(objects.library_rows(self.study)[1], (air, [(b, "")], ["Air", "generic", "user:air", "B"]))

    def test_assignment_label_follows_material_not_body(self):
        a = self.box("A")
        (m,) = self.assign([a])
        a.Label = "Core"
        m.LibraryMaterial.Label = "M330"
        objects.sync_labels(self.study)
        self.assertEqual((m.Label, m.GroupName), ("A: M330", "A"))

    def test_suggest_name(self):
        a, b = self.box("A"), self.box("B", 10)
        b.Label = "Coil"
        lib = self.steel()
        self.assertEqual(objects.suggest_name(self.study, [(b, "")], lib), "Coil")
        (m,) = objects.assign(self.study, [a], lib, 0, name="Coil")
        self.assertEqual(objects.suggest_name(self.study, [(b, "")], lib), "Coil_2")
        self.assertEqual(objects.suggest_name(self.study, [(b, "")], lib, own=m), "Coil")
        self.assertEqual(objects.suggest_name(self.study, [], lib), "")

    def job_volume_names(self):
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            return [v["name"] for v in json.load(fh)["volumes"]]

    def test_mesh_name_is_the_material_name(self):
        a = self.box("A")
        objects.assign(self.study, [a], self.steel(), 0, name="Core")
        self.assertEqual(self.job_volume_names(), ["Core"])
        self.assertEqual(objects.key_name(self.study, "A"), "Core")

    def test_mesh_name_without_material_is_the_body_label(self):
        self.box("A")
        self.assertEqual(self.job_volume_names(), ["A"])

    def test_renaming_the_body_keeps_the_mesh_name(self):
        a = self.box("A")
        (m,) = objects.assign(self.study, [a], self.steel(), 0, name="Core")
        a.Label = "Other"
        objects.sync_labels(self.study)
        self.assertEqual((objects.key_name(self.study, "A"), m.Label), ("Core", "Core: Steel"))

    def test_material_names_equal_after_clean_are_refused(self):
        a, b = self.box("A"), self.box("B", 10)
        objects.assign(self.study, [a], self.steel(), 0, name="Coil 1")
        objects.assign(self.study, [b], self.steel(), 0, name="Coil_1")
        self.assertTrue(any("group names are the same" in t for t in self.problems("error")))

    def test_air_grading_defaults_and_row(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        self.study.MeshSizesGroup.DefaultMeshSize = 4.0
        item = objects.make_air_grading(self.study)
        self.assertEqual(objects.item_refs(item), [(air, "")])
        self.assertEqual((item.GrowthDistance.Value, item.FarSize.Value), (40.0, 0.0))
        self.assertEqual(objects.air_gradings(self.study), [item])
        self.assertTrue(objects.is_item(item))
        self.assertEqual(objects.mesh_size_rows(self.study)[-1][2][1], "grows over 40 mm to 4 mm")

    def test_air_grading_far_size_reads_the_air_size(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        objects.make_mesh_size(self.study, 12.0, [(air, "")])
        item = objects.make_air_grading(self.study, growth=50.0)
        self.assertEqual(objects.far_size(item), 12.0)
        item.FarSize = 30.0
        self.assertEqual(objects._size_text(item), "grows over 50 mm to 30 mm")

    def test_skin_depth_formula(self):
        self.assertAlmostEqual(objects.skin_depth(50, 5.8e7, 1), 9.35, places=2)
        self.assertAlmostEqual(objects.skin_depth(1000, 3.5e7, 1), 2.69, places=2)

    def test_skin_layer_defaults_and_row(self):
        a = self.box("A")
        item = objects.make_skin_layer(self.study, [(a, "")], 2.69)
        self.assertEqual(item.SkinDepth.Value, 2.69)
        self.assertEqual((item.ElementsPerDepth, item.LayerDepth, item.QuadLayers), (2.0, 3.0, False))
        self.assertEqual((item.Frequency, item.Conductivity, item.RelativePermeability), (50.0, 5.8e7, 1.0))
        self.assertEqual(objects.skin_layers(self.study), [item])
        self.assertTrue(objects.is_item(item))
        self.assertEqual(objects.mesh_size_rows(self.study)[-1][2][1], "δ 2.69 mm, 2/δ, 3δ")
        item.QuadLayers = True
        self.assertEqual(objects.mesh_size_rows(self.study)[-1][2][1], "δ 2.69 mm, 2/δ, 3δ, quads")

    def test_skin_layer_refuses_the_air(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        self.assertEqual(
            objects.air_refusal(objects.SkinLayer, [air]),
            f"Air Region {objects.display_name(air)} cannot have a Skin Layer.",
        )

    def test_swept_body_defaults_and_row(self):
        a = self.box("A")
        item = objects.make_swept_body(self.study, [(a, "")])
        self.assertEqual((item.PathSize.Value, item.SectionSize.Value), (0.0, 0.0))
        self.assertEqual(list(item.StartFace), [])
        self.assertEqual(objects.swept_bodies(self.study), [item])
        self.assertTrue(objects.is_item(item))
        self.assertEqual(objects.mesh_size_rows(self.study)[-1][2][1], "along body size")
        item.PathSize = 2.0
        item.SectionSize = 0.5
        self.assertEqual(objects._size_text(item), "along 2 mm, section 0.5 mm")
        objects.make_skin_layer(self.study, [(a, "")], 2.69)
        self.assertEqual(objects._size_text(item), "along 2 mm, section 0.5 mm, skin")

    def test_swept_body_refuses_the_air(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        self.assertEqual(
            objects.air_refusal(objects.SweptBody, [air]),
            f"Air Region {objects.display_name(air)} cannot be a Swept Body.",
        )

    def test_skin_layer_mu_r_from_the_material(self):
        a, b = self.box("A"), self.box("B", 10)
        props = {"electromagnetic": {"relative_permeability": {"type": "scalar", "value": 1000, "unit": "1"}}}
        lib = objects.make_library_material(self.study, json.dumps(record("user:iron", "Iron", "generic", props)))
        objects.assign(self.study, [a], lib, 0)
        self.assertEqual(objects.body_mu_r(self.study, a), 1000)
        self.assertIsNone(objects.body_mu_r(self.study, b))
        self.assertEqual(objects.make_skin_layer(self.study, [(a, "")]).RelativePermeability, 1000)
        self.assertEqual(objects.make_skin_layer(self.study, [(b, "")]).RelativePermeability, 1)

    def test_air_keeps_its_own_mesh_name(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        objects.assign(self.study, [air], self.steel(), 0, name="X")
        self.assertEqual(objects.key_name(self.study, air.Name), "Air")

    def test_material_owners_and_emptied(self):
        a, b = self.box("A"), self.box("B", 10)
        (copper,) = objects.assign(self.study, [a], self.steel(), 0, name="Copper")
        (steel,) = objects.assign(self.study, [b], self.steel(), 0, name="Steel")
        refs = [(a, ""), (b, "")]
        self.assertEqual(objects.material_owners(self.study, refs), [((a, ""), copper), ((b, ""), steel)])
        self.assertEqual(objects.material_owners(self.study, refs, own=copper), [((b, ""), steel)])
        self.assertEqual(objects.emptied_by(self.study, refs), [copper, steel])

    def test_apply_material_moves_a_body(self):
        a = self.box("A")
        lib = self.steel()
        (copper,) = objects.assign(self.study, [a], lib, 0, name="Copper")
        m = objects.make_material(self.study)
        self.assertEqual((m.Body, objects.item_refs(m)), (None, []))
        objects.apply_material(self.study, m, "Iron", lib, 2, [(a, "")])
        self.assertEqual((m.Body, m.Label, m.Potential), (a, "Iron: Steel", 2))
        self.assertEqual(objects.materials(self.study), [m])
        self.assertIs(objects.assignment_of(self.study)["A"], m)

    def test_bulk_assign_replaces_but_keeps_air_name(self):
        a = self.box("A")
        air = objects.make_air_region(self.study)
        objects.assign(self.study, [a], self.steel(), 0, name="Core")
        objects.assign(self.study, [air], self.steel(), 0, name="Air")
        lib2 = self.lib("user:air", "Vacuum", "generic")
        objects.assign(self.study, [a, air], lib2, 1)
        have = objects.assignment_of(self.study)
        self.assertEqual((have["A"].GroupName, have["A"].LibraryMaterial), ("A", lib2))
        self.assertEqual((have[air.Name].GroupName, have[air.Name].LibraryMaterial), ("Air", lib2))
        self.assertEqual((have[air.Name].Potential, len(objects.materials(self.study))), (1, 2))
        self.assertIs(objects.air_material(self.study, air), have[air.Name])

    def test_renaming_air_renames_its_material(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        (m,) = objects.assign(self.study, [air], self.steel(), 0, name="Air")
        objects.rename_air_region(self.study, air, "Gap")
        self.assertEqual((air.GroupName, m.GroupName, m.Label), ("Gap", "Gap", "Gap: Steel"))
        self.assertEqual(objects.key_name(self.study, air.Name), "Gap")

    def test_suggest_name_ignores_a_material_about_to_be_removed(self):
        a = self.box("A")
        lib = self.steel()
        (m,) = objects.assign(self.study, [a], lib, 0)  # named "A"
        self.assertEqual(objects.suggest_name(self.study, [(a, "")], lib, ignore=[m]), "A")
        self.assertFalse(objects.name_taken(self.study, "A", ignore=[m]))

    def test_names_equal_after_clean_are_taken(self):
        a, b = self.box("A"), self.box("B", 10)
        b.Label = "Coil 1"
        lib = self.steel()
        objects.assign(self.study, [a], lib, 0, name="Coil_1")  # the same mesh group name as "Coil 1"
        self.assertTrue(objects.name_taken(self.study, "Coil 1"))
        self.assertEqual(objects.suggest_name(self.study, [(b, "")], lib), "Coil 1_2")

    def test_apply_material_refuses_bodies_mixed_with_faces(self):
        a = self.box("A")
        m = objects.make_material(self.study)
        with self.assertRaises(ValueError):
            objects.apply_material(self.study, m, "M", self.steel(), 0, [(a, ""), (a, "Face1")])

    def test_assign_takes_a_name(self):
        (m,) = objects.assign(self.study, [self.box("A")], self.steel(), 0, name="Core")
        self.assertEqual((m.GroupName, m.Label), ("Core", "Core: Steel"))

    def test_old_material_gets_group_name_on_restore(self):
        a = self.box("A")
        (m,) = self.assign([a])
        m.removeProperty("GroupName")
        m.Label = "A: Steel"
        m.Proxy.onDocumentRestored(m)
        self.assertEqual((m.GroupName, m.Label), ("A", "A: Steel"))
        m.removeProperty("GroupName")
        self.doc.removeObject("A")  # an orphan: its body is gone
        m.Proxy.onDocumentRestored(m)
        self.assertEqual(m.GroupName, "A: Steel")

    def test_assignment_of_a_deleted_body_is_ignored(self):
        a, b = self.box("A"), self.box("B", 10)
        lib = self.steel()
        self.assign([a, b], lib=lib)
        self.doc.removeObject("B")
        self.assertEqual(list(objects.assignment_of(self.study)), ["A"])
        self.assertEqual([r[2][0] for r in objects.material_rows(self.study)], ["A"])
        self.assertEqual(objects.bodies_without_material(self.study), [])
        self.assertEqual(objects.user_labels(lib), ["A", "B: Steel"])
        objects.sync_labels(self.study)  # must not fail on the orphan

    def test_body_outside_the_study_keeps_its_row(self):
        a, outside = self.box("A"), self.box("Outside", 20)
        self.exclude(outside)
        objects.assign(self.study, [outside], self.steel(), 1)
        objects.update_ids(self.study)
        self.assertEqual(
            objects.material_rows(self.study),
            [
                (a, [(a, "")], ["A", "— none —", "1", ""]),
                (outside, [(outside, "")], ["Outside (not meshed by the Study)", "Steel", "–", "1"]),
            ],
        )
        self.assertEqual(objects.bodies_without_material(self.study), [a])

    def test_assignments_need_bodies_the_study_meshes(self):
        a, b = self.box("A"), self.box("B", 10)
        self.assertEqual(objects.assignment_problem(self.study, [a, b]), "")
        self.exclude(b)
        self.assertEqual(objects.assignment_problem(self.study, [a, a]), "")
        self.assertEqual(
            objects.assignment_problem(self.study, [a, b, b]),
            "B is excluded from the Study: tick it in the Study panel.",
        )

    def test_library_material_survives_save_and_reload(self):
        lib = objects.make_library_material(
            self.study, json.dumps(record("user:copper", "銅 مس Copper", "conductor"), ensure_ascii=False)
        )
        self.assign([self.box("A")], 3, lib)
        path = os.path.join(self.tmp.name, "lib.FCStd")
        self.doc.saveAs(path)
        App.closeDocument(self.doc.Name)
        self.doc = App.openDocument(path)
        study = objects.find_study(self.doc)
        (lib,) = objects.library_materials(study)
        (mat,) = objects.materials(study)
        self.assertEqual(json.loads(lib.Record)["identity"]["name"], "銅 مس Copper")
        self.assertEqual(lib.Label, "銅 مس Copper")
        self.assertEqual((lib.MaterialId, mat.LibraryMaterial, mat.Potential), ("user:copper", lib, 3))

    def test_folder_overview_rows(self):
        a, b, c = self.box("A"), self.box("B", 10), self.box("C", 20)
        ma, _mb = self.assign([a, b])
        exc = objects.make_excitation(self.study, "In", [(a, "Face1"), (a, "Face2")])
        size = objects.make_mesh_size(self.study, 1.5, [(a, ""), (c, "Edge1")])
        objects.update_ids(self.study)
        self.assertEqual(
            objects.material_rows(self.study),
            [
                (a, [(a, "")], ["A", "Steel", "1", "0"]),
                (b, [(b, "")], ["B", "Steel", "2", "0"]),
                (c, [(c, "")], ["C", "— none —", "3", ""]),
            ],
        )
        self.assertEqual(
            objects.excitation_rows(self.study),
            [(exc, [(a, "Face1"), (a, "Face2")], ["In", "A", "Face1, Face2", "1001"])],
        )
        self.assertEqual(
            objects.mesh_size_rows(self.study), [(size, [(a, ""), (c, "Edge1")], ["MeshSize", "1.5 mm", "A, C.Edge1"])]
        )
        self.assertEqual(objects.item_refs(ma), [(a, "")])
        self.assertTrue(objects.is_item(size) and not objects.is_item(self.study.MeshSizesGroup))
        self.assertEqual([x.Name for x in objects.bodies_without_material(self.study)], ["C"])
        d = self.box("D", 30)
        self.exclude(d)
        objects.assign(self.study, [d], ma.LibraryMaterial, 4)
        self.assertEqual(
            objects.material_rows(self.study)[3],
            (d, [(d, "")], ["D (not meshed by the Study)", "Steel", "–", "4"]),
        )

    def test_transfinite_items_are_listed_with_mesh_sizes(self):
        a = self.box("A")
        size = objects.make_mesh_size(self.study, 1.5, [(a, "")])
        body = objects.make_transfinite_body(self.study, [a], [(a, "Vertex1")])
        edges = objects.make_transfinite_edges(self.study, 4, [(a, "Edge1"), (a, "Edge2")], "Bump", 0.2)
        self.assertEqual(objects.mesh_sizes(self.study), [size])
        self.assertEqual(objects.transfinite_bodies(self.study), [body])
        self.assertEqual(objects.transfinite_edges(self.study), [edges])
        self.assertTrue(objects.is_item(body) and objects.is_item(edges))
        self.assertEqual(objects.item_refs(body), [(a, ""), (a, "Vertex1")])
        self.assertEqual(
            objects.mesh_size_rows(self.study),
            [
                (size, [(a, "")], ["MeshSize", "1.5 mm", "A"]),
                (body, [(a, ""), (a, "Vertex1")], ["TransfiniteBody", "structured", "A, A.Vertex1"]),
                (edges, [(a, "Edge1"), (a, "Edge2")], ["TransfiniteEdges", "4 el, Bump 0.2", "A.Edge1, A.Edge2"]),
            ],
        )
        self.assertEqual(self.study.MeshSizesGroup.RecombinationAlgorithm, "Blossom")
        self.assertFalse(hasattr(self.study.MeshSizesGroup, "Recombine"))

    def test_recombine_item_is_listed_with_mesh_sizes(self):
        a, b = self.box("A"), self.box("B", 10)
        item = objects.make_recombine(self.study, [a, b])
        self.assertEqual(objects.recombine_items(self.study), [item])
        self.assertEqual(objects.mesh_sizes(self.study), [])
        self.assertTrue(objects.is_item(item))
        self.assertEqual(objects.item_refs(item), [(a, ""), (b, "")])
        self.assertEqual(
            objects.mesh_size_rows(self.study), [(item, [(a, ""), (b, "")], ["Recombine", "recombine", "A, B"])]
        )

    def test_recombination_algorithms_are_the_gmsh_values(self):
        self.assertEqual(
            self.study.MeshSizesGroup.getEnumerationsOfProperty("RecombinationAlgorithm"),
            ["Blossom", "Simple", "Blossom full-quad", "Simple full-quad"],
        )
        self.assertEqual(
            objects.RECOMBINATION_ALGORITHMS, {"Blossom": 1, "Simple": 0, "Blossom full-quad": 3, "Simple full-quad": 2}
        )

    def test_transfinite_items_survive_save_and_reload(self):
        a = self.box("A")
        objects.make_transfinite_body(self.study, [a])
        objects.make_transfinite_edges(self.study, 7, [(a, "Edge1")], "Bump", 0.3)
        objects.make_recombine(self.study, [a])
        path = os.path.join(self.tmp.name, "t.FCStd")
        self.doc.saveAs(path)
        App.closeDocument(self.doc.Name)
        self.doc = App.openDocument(path)
        study = objects.find_study(self.doc)
        (body,) = objects.transfinite_bodies(study)
        (edges,) = objects.transfinite_edges(study)
        self.assertIsInstance(body.Proxy, objects.TransfiniteBody)
        self.assertEqual((edges.Elements, edges.Distribution, edges.BumpCoefficient), (7, "Bump", 0.3))
        (rec,) = objects.recombine_items(study)
        self.assertIsInstance(rec.Proxy, objects.Recombine)

    def test_folder_saved_with_the_old_recombine_switch_loads_without_it(self):
        folder = self.study.MeshSizesGroup
        folder.removeProperty("RecombinationAlgorithm")
        folder.addProperty("App::PropertyBool", "Recombine", "Mesh", "")  # as saved by the global switch
        folder.Recombine = True
        path = os.path.join(self.tmp.name, "t.FCStd")
        self.doc.saveAs(path)
        App.closeDocument(self.doc.Name)
        self.doc = App.openDocument(path)
        folder = objects.find_study(self.doc).MeshSizesGroup
        self.assertFalse(hasattr(folder, "Recombine"))
        self.assertEqual(folder.RecombinationAlgorithm, "Blossom")
        self.study = objects.find_study(self.doc)
        self.box("A")
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            options = json.load(fh)["options"]
        self.assertNotIn("Mesh.RecombineAll", options)
        self.assertEqual(options["Mesh.RecombinationAlgorithm"], 1)

    def test_mesh_settings_go_to_the_job(self):
        self.box("A")
        settings = self.study.MeshSizesGroup
        settings.SurfaceAlgorithm = "Delaunay"
        settings.VolumeAlgorithm = "HXT"
        settings.SizeFactor = 0.5
        settings.MinSize = 0.1
        settings.MaxSize = 2.0
        settings.SmoothingSteps = 3
        settings.OptimizeNetgen = True
        settings.RecombinationAlgorithm = "Simple full-quad"
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertEqual(
                json.load(fh)["options"],
                {
                    "Mesh.RecombinationAlgorithm": 2,
                    "Mesh.Algorithm": 5,
                    "Mesh.Algorithm3D": 10,
                    "Mesh.MeshSizeFactor": 0.5,
                    "Mesh.Smoothing": 3,
                    "Mesh.OptimizeNetgen": 1,
                    "Mesh.MeshSizeMin": 0.1,
                    "Mesh.MeshSizeMax": 2.0,
                },
            )

    # --- checks ------------------------------------------------------------

    def test_check_min_size_above_max_size(self):
        self.box("A")
        self.study.MeshSizesGroup.MinSize = 3.0
        self.study.MeshSizesGroup.MaxSize = 2.0
        self.assertStudyError("larger than the maximum")

    def test_check_no_solid(self):
        self.face("Sheet")  # a 3D Study ignores a face: nothing is left to mesh
        self.assertStudyError("No body to mesh")

    def test_check_zero_size(self):
        a = self.box("A")
        objects.make_mesh_size(self.study, 0.0, [(a, "")])
        self.assertStudyError("greater than 0")

    def test_check_missing_face(self):
        a = self.box("A")
        objects.make_excitation(self.study, "T", [(a, "Face60")])  # a box has 6 faces
        self.assertStudyError("has no Face60")

    def test_smallest_mesh_size_wins(self):
        a = self.box("A")
        objects.make_mesh_size(self.study, 3.0, [(a, "")])
        objects.make_mesh_size(self.study, 2.0, [(a, "")])
        volumes = jobwriter.check(self.study)[0]
        self.assertEqual(volumes[0][1], 2.0)

    def test_names_equal_after_cleanup_are_refused(self):
        a = self.box("A")
        b = self.box("B", 10)
        b.Label = "A!"  # cleans to "A_"
        a.Label = "A?"  # cleans to "A_" too
        self.assertStudyError("A_")

    # --- simulation folder ----------------------------------------------------

    def test_mesh_file_is_the_emsolution_name_in_the_document_folder(self):
        folder = jobwriter.simulation_folder(self.study)
        self.assertTrue(os.path.samefile(folder, self.tmp.name))
        self.assertEqual(jobwriter.mesh_file(self.study), os.path.join(folder, "pre_geom.msh"))
        cross = objects.make_study(self.doc, "2D", "Cross-section")
        self.assertEqual(jobwriter.mesh_file(cross), os.path.join(folder, "pre_geom2D.msh"))

    def test_scratch_folder_is_per_document_and_study_and_survives_rename(self):
        second = objects.make_study(self.doc)
        folder = jobwriter.scratch_folder(self.study)
        rel = os.path.relpath(folder, jobwriter.simulation_folder(self.study))
        self.assertEqual(rel, os.path.join(".pyemsi", "freecad", "T", self.study.Name))
        self.study.Label = "Renamed"
        self.assertEqual(jobwriter.scratch_folder(self.study), folder)
        self.assertNotEqual(jobwriter.scratch_folder(second), folder)

    def test_save_as_moves_the_mesh_and_scratch_folders(self):
        other = os.path.join(self.tmp.name, "other")
        os.mkdir(other)
        self.doc.saveAs(os.path.join(other, "Moved.FCStd"))
        self.assertTrue(os.path.samefile(jobwriter.simulation_folder(self.study), other))
        self.assertEqual(os.path.dirname(jobwriter.mesh_file(self.study)), jobwriter.simulation_folder(self.study))
        self.assertIn(
            os.path.join(".pyemsi", "freecad", "Moved", self.study.Name), jobwriter.scratch_folder(self.study)
        )

    def test_unsaved_document_is_refused_before_ids_or_files_change(self):
        doc = App.newDocument("Unsaved")
        self.addCleanup(App.closeDocument, doc.Name)
        study = objects.make_study(doc)
        doc.addObject("Part::Box", "A")
        doc.recompute()
        with self.assertRaisesRegex(jobwriter.StudyError, "Save the document in the simulation folder first"):
            jobwriter.write_job(study)
        self.assertEqual(study.MatIds, {})

    def test_simulation_folder_with_spaces_and_persian_letters(self):
        self.box("A")
        folder = os.path.join(self.tmp.name, "my model مدل")
        os.mkdir(folder)
        self.doc.saveAs(os.path.join(folder, "موتور.FCStd"))
        path = jobwriter.write_job(self.study)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(folder, "pre_geom.msh")))
        self.assertTrue(os.path.isfile(self.scratch("mesh.vtk")))

    def test_body_in_app_part_is_exported_in_global_coordinates(self):
        part = self.doc.addObject("App::Part", "Part")
        part.Placement.Base = App.Vector(100, 0, 0)
        a = self.box("A")
        a.Placement.Base = App.Vector(0, 50, 0)
        part.addObject(a)
        self.doc.recompute()
        objects.make_excitation(self.study, "T", [(a, "Face6")])  # top face, z = 10
        jobwriter.write_job(self.study)
        vol = Part.Shape()
        vol.read(self.scratch("geometry", "vol_1.brep"))
        self.assertEqual((vol.BoundBox.XMin, vol.BoundBox.YMin), (100, 50))
        face = Part.Shape()
        face.read(self.scratch("geometry", "surf_1001_1.brep"))
        self.assertAlmostEqual(face.BoundBox.XMin, 100)
        self.assertAlmostEqual(face.BoundBox.ZMin, 10)

    def test_job_json_contents(self):
        a, _ = self.box("A"), self.box("B", 10)
        objects.make_excitation(self.study, "Terminal In", [(a, "Face1"), (a, "Face2")])
        objects.make_mesh_size(self.study, 2.0, [(a, "")])
        self.study.Label = "My Study"
        path = jobwriter.write_job(self.study)
        with open(path, encoding="utf-8") as fh:
            job = json.load(fh)
        mesh_file = job.pop("mesh_file")
        self.assertEqual(os.path.basename(mesh_file), "pre_geom.msh")
        self.assertTrue(os.path.samefile(os.path.dirname(mesh_file), self.tmp.name))
        self.assertEqual(
            job,
            {
                "model_name": "My_Study",
                "options": {
                    "Mesh.RecombinationAlgorithm": 1,
                    "Mesh.Algorithm": 6,
                    "Mesh.Algorithm3D": 1,
                    "Mesh.MeshSizeFactor": 1.0,
                    "Mesh.Smoothing": 1,
                    "Mesh.OptimizeNetgen": 0,
                },
                "volumes": [
                    {"mat_id": 1, "name": "A", "file": "geometry/vol_1.brep", "size": 2.0},
                    {"mat_id": 2, "name": "B", "file": "geometry/vol_2.brep", "size": 5.0},
                ],
                "surfaces": [
                    {
                        "smat_id": 1001,
                        "name": "Terminal_In_A",
                        "mat_id": 1,
                        "files": ["geometry/surf_1001_1.brep", "geometry/surf_1001_2.brep"],
                    }
                ],
                "sizes": [],
            },
        )
        for rel in ("vol_1.brep", "vol_2.brep", "surf_1001_1.brep", "surf_1001_2.brep"):
            self.assertTrue(os.path.exists(self.scratch("geometry", rel)))

    def test_face_edge_and_vertex_sizes_go_to_the_job(self):
        a, b = self.box("A"), self.box("B", 10)
        objects.make_mesh_size(self.study, 1.0, [(a, "Face6"), (a, "Edge1"), (b, "Vertex1")])
        objects.make_mesh_size(self.study, 2.0, [(a, "")])
        path = jobwriter.write_job(self.study)
        with open(path, encoding="utf-8") as fh:
            job = json.load(fh)
        # only the whole-body item sets a body size
        self.assertEqual([v["size"] for v in job["volumes"]], [2.0, 5.0])
        self.assertEqual(
            job["sizes"],
            [
                {"name": "MeshSize", "size": 1.0, "files": ["geometry/size_1_1.brep", "geometry/size_1_2.brep"]},
                {"name": "MeshSize", "size": 1.0, "files": ["geometry/size_2_1.brep"]},
            ],
        )
        vertex = Part.Shape()
        vertex.read(self.scratch("geometry", "size_2_1.brep"))
        self.assertEqual(vertex.ShapeType, "Vertex")
        self.assertEqual(vertex.Vertexes[0].Point, b.Shape.Vertex1.Point)

    def test_check_missing_edge(self):
        a = self.box("A")
        objects.make_mesh_size(self.study, 1.0, [(a, "Edge99")])  # a box has 12 edges
        self.assertStudyError("has no Edge99")

    def all_edges(self, body):
        return [(body, f"Edge{i}") for i in range(1, len(body.Shape.Edges) + 1)]

    def test_transfinite_items_go_to_the_job(self):
        a = self.box("A")
        objects.make_transfinite_body(self.study, [a], [(a, "Vertex1")])
        objects.make_transfinite_edges(self.study, 3, self.all_edges(a), "Bump", 0.4)
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            job = json.load(fh)
        tf = job["transfinite"]
        self.assertEqual(tf["bodies"], [{"name": "A", "mat_id": 1, "corner_files": ["geometry/corner_1_1.brep"]}])
        (edges,) = tf["edges"]
        self.assertEqual(
            (edges["name"], edges["nodes"], edges["distribution"], edges["coef"]), ("TransfiniteEdges", 4, "Bump", 0.4)
        )
        self.assertEqual(len(edges["files"]), 12)
        edge = Part.Shape()
        edge.read(self.scratch("geometry", "tedge_1_1.brep"))
        self.assertEqual(edge.ShapeType, "Edge")
        self.assertNotIn("Mesh.RecombineAll", job["options"])

    def test_job_without_transfinite_items_has_no_transfinite_key(self):
        self.box("A")
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertNotIn("transfinite", json.load(fh))

    def test_structured_body_edge_without_item_is_refused(self):
        a = self.box("A")
        objects.make_transfinite_body(self.study, [a])
        objects.make_transfinite_edges(self.study, 3, self.all_edges(a)[:11])
        self.assertStudyError("edges without Transfinite Edges: Edge12")

    def test_edge_in_two_transfinite_edges_is_refused(self):
        a = self.box("A")
        objects.make_transfinite_edges(self.study, 3, [(a, "Edge1")])
        objects.make_transfinite_edges(self.study, 4, [(a, "Edge1")])
        self.assertStudyError("A.Edge1 is in Transfinite Edges")

    def test_body_in_two_transfinite_bodies_is_refused(self):
        a = self.box("A")
        objects.make_transfinite_edges(self.study, 3, self.all_edges(a))
        objects.make_transfinite_body(self.study, [a])
        objects.make_transfinite_body(self.study, [a])
        self.assertStudyError("Body A is in Transfinite Body")

    def test_corner_on_another_body_is_refused(self):
        a, b = self.box("A"), self.box("B", 10)
        objects.make_transfinite_edges(self.study, 3, self.all_edges(a))
        objects.make_transfinite_body(self.study, [a], [(b, "Vertex1")])
        self.assertStudyError("is not on one of its bodies")

    def assertStudyErrorIn(self, study, text):
        with self.assertRaises(jobwriter.StudyError) as ctx:
            jobwriter.check(study)
        self.assertIn(text, str(ctx.exception))

    def two_blocks(self, name):
        """Two 10 x 10 faces side by side that share the edge x = 10."""
        obj = self.doc.addObject("Part::Feature", name)
        obj.Shape = Part.makePlane(10, 10).generalFuse([Part.makePlane(10, 10, App.Vector(10, 0, 0))])[0]
        return obj

    def face_edges(self, body, face):
        edges = body.Shape.getElement(face).Edges
        return [(body, f"Edge{i}") for i, e in enumerate(body.Shape.Edges, 1) if any(e.isSame(f) for f in edges)]

    def scratch_of(self, study, *parts):
        return os.path.join(jobwriter.scratch_folder(study), *parts)

    def test_picked_faces_go_to_the_job(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        right = self.face_at(b, 15, 5)
        objects.make_transfinite_edges(study, 4, self.face_edges(b, right))
        t = objects.make_transfinite_body(study, [])
        t.References = [(b, right), (b, right)]  # twice: one entry
        objects.make_recombine(study, []).References = [(b, right)]
        with open(jobwriter.write_job(study), encoding="utf-8") as fh:
            job = json.load(fh)
        (entry,) = job["transfinite"]["bodies"]
        self.assertEqual(entry["faces"], [{"face": right, "file": "geometry/tface_1_1.brep"}])
        self.assertEqual(
            job["recombine_faces"],
            [{"name": "B", "mat_id": entry["mat_id"], "face": right, "file": "geometry/rface_1_1.brep"}],
        )
        self.assertNotIn("recombine", job)
        shape = Part.Shape()
        shape.read(self.scratch_of(study, "geometry", "tface_1_1.brep"))
        self.assertEqual(shape.ShapeType, "Face")
        self.assertAlmostEqual(shape.Faces[0].CenterOfMass.x, 15)

    def test_whole_body_and_its_face_in_one_item_write_the_whole_body(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        objects.make_transfinite_edges(study, 4, self.all_edges(b))
        objects.make_transfinite_body(study, []).References = [(b, "Face1"), (b, "")]
        objects.make_recombine(study, [b])
        objects.make_recombine(study, []).References = [(b, "Face1")]
        with open(jobwriter.write_job(study), encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertNotIn("faces", job["transfinite"]["bodies"][0])
        self.assertNotIn("recombine_faces", job)

    def test_corners_stay_with_their_item(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        objects.make_transfinite_edges(study, 4, self.all_edges(b))
        left, right = self.face_at(b, 5, 5), self.face_at(b, 15, 5)
        shared = next(f"Vertex{i}" for i, v in enumerate(b.Shape.Vertexes, 1) if abs(v.Point.x - 10) < 1e-6)
        objects.make_transfinite_body(study, [], [(b, shared)]).References = [(b, left)]
        objects.make_transfinite_body(study, []).References = [(b, right)]
        with open(jobwriter.write_job(study), encoding="utf-8") as fh:
            first, second = json.load(fh)["transfinite"]["bodies"]
        self.assertEqual(first["corner_files"], ["geometry/corner_1_1.brep"])
        self.assertEqual(second["corner_files"], [])

    def test_transfinite_picks_split_into_references_and_corners(self):
        b = self.two_blocks("B")
        picks = [(b, "Face2"), (b, "Vertex3"), (b, ""), (b, "Vertex1")]
        self.assertEqual(objects.split_corners(picks), ([(b, "Face2"), (b, "")], [(b, "Vertex3"), (b, "Vertex1")]))

    def test_face_picks_whole_body_wins_over_its_faces(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        t = objects.make_transfinite_body(study, [b])
        t.References = [(b, "Face2"), (b, ""), (b, "Face2")]
        self.assertEqual(objects.face_picks(t), [(b, [])])
        t.References = [(b, "Face2"), (b, "Face1"), (b, "Face2")]
        self.assertEqual(objects.face_picks(t), [(b, ["Face1", "Face2"])])

    def test_picked_face_needs_only_its_own_edges(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        right = self.face_at(b, 15, 5)
        t = objects.make_transfinite_body(study, [])
        t.References = [(b, right)]
        objects.make_transfinite_edges(study, 4, self.face_edges(b, right)[:3])
        self.assertStudyErrorIn(study, f"B {right} has edges without Transfinite Edges: ")
        objects.make_transfinite_edges(study, 4, self.face_edges(b, right)[3:])
        jobwriter.check(study)  # the left face's other edges are not required

    def test_face_in_two_transfinite_bodies_is_refused(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        objects.make_transfinite_edges(study, 4, self.all_edges(b))
        right = self.face_at(b, 15, 5)
        t1 = objects.make_transfinite_body(study, [b])
        t2 = objects.make_transfinite_body(study, [])
        t2.References = [(b, right)]
        self.assertStudyErrorIn(study, f"B.{right} is in Transfinite Body {t1.Label} and {t2.Label}.")

    def test_faces_of_one_body_in_two_transfinite_bodies_are_fine(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        objects.make_transfinite_edges(study, 4, self.all_edges(b))
        for x in (5, 15):
            objects.make_transfinite_body(study, []).References = [(b, self.face_at(b, x, 5))]
        jobwriter.check(study)

    def test_missing_face_on_transfinite_body_and_recombine_is_refused(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        objects.make_transfinite_body(study, []).References = [(b, "Face7")]
        self.assertStudyErrorIn(study, "Transfinite Body TransfiniteBody: body B has no Face7. Reselect it.")
        objects.make_recombine(study, []).References = [(b, "Face9")]
        self.assertStudyErrorIn(study, "Recombine Recombine: body B has no Face9. Reselect it.")

    def test_whole_body_in_two_recombine_items_is_still_fine(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        objects.make_recombine(study, [b])
        objects.make_recombine(study, []).References = [(b, "Face1")]
        jobwriter.check(study)

    def test_corner_on_no_structured_face_of_its_item_is_refused(self):
        b = self.two_blocks("B")
        study = self.make_2d_study(b)
        right = self.face_at(b, 15, 5)
        objects.make_transfinite_edges(study, 4, self.face_edges(b, right))
        far = next(f"Vertex{i}" for i, v in enumerate(b.Shape.Vertexes, 1) if v.Point.x < 1e-6)  # on the left face only
        t = objects.make_transfinite_body(study, [], [(b, far)])
        t.References = [(b, right)]
        self.assertStudyErrorIn(
            study, f"Transfinite Body {t.Label}: corner B.{far} is on none of its structured faces."
        )
        problem = next(p for p in validation.validate(study) if "is on none of its structured faces" in p.text)
        self.assertEqual(problem.refs, [(b, far)])

    def test_two_shared_faces_are_named_in_one_message(self):
        core = self.three_blocks()
        study = self.make_2d_study(core)
        faces = [self.nearest_face(core, 15, 5), self.nearest_face(core, 5, 5)]
        t1 = objects.make_transfinite_body(study, [])
        t1.References = [(core, f) for f in faces]
        t2 = objects.make_transfinite_body(study, [])
        t2.References = [(core, f) for f in faces]
        a, b = sorted(faces, key=lambda f: int(f[4:]))
        text = f"Core.{a}, Core.{b} are in Transfinite Body {t1.Label} and {t2.Label}."
        problems = [p for p in validation.validate(study) if " are in Transfinite Body " in p.text]
        self.assertEqual([p.text for p in problems], [text])
        self.assertEqual(sorted(s for _, s in problems[0].refs), [a, b])

    def test_face_picks_in_a_3d_study_are_refused(self):
        a = self.box("A")
        objects.make_transfinite_edges(self.study, 3, self.all_edges(a))
        objects.make_transfinite_body(self.study, []).References = [(a, "Face1")]
        objects.make_recombine(self.study, []).References = [(a, "Face2")]
        self.assertStudyError("Transfinite Body TransfiniteBody: pick whole solids in a 3D Study (A.Face1).")
        self.assertStudyError("Recombine Recombine: pick whole solids in a 3D Study (A.Face2).")

    def test_structured_box_job_meshes_to_hexahedra(self):
        a = self.box("A")
        objects.make_transfinite_body(self.study, [a])
        objects.make_transfinite_edges(self.study, 3, self.all_edges(a))
        objects.make_recombine(self.study, [a])
        path = jobwriter.write_job(self.study)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Structured      A", r.stdout)
        self.assertEqual(msh_element_types(os.path.join(self.tmp.name, "pre_geom.msh"), 3), {5}, "only hexahedra")

    def test_2d_structured_face_job_meshes_to_quads(self):
        a = self.face("A")
        study = self.make_2d_study(a)
        objects.make_transfinite_body(study, [a])
        objects.make_transfinite_edges(study, 4, self.all_edges(a))
        objects.make_recombine(study, [a])
        path = jobwriter.write_job(study)
        r = subprocess.run([sys.executable, MESHER2D, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(msh_element_types(os.path.join(self.tmp.name, "pre_geom2D.msh"), 2), {3}, "only quadrangles")

    def test_recombine_items_go_to_the_job(self):
        a, _, c, d = self.box("A"), self.box("B", 10), self.box("C", 20), self.box("D", 40)
        self.exclude(d)  # D is not meshed: skipped
        objects.make_recombine(self.study, [c, a, d])
        objects.make_recombine(self.study, [a])  # twice: listed once
        self.study.MeshSizesGroup.VolumeAlgorithm = "HXT"  # no longer refused here
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            job = json.load(fh)
        ids = {v["name"]: v["mat_id"] for v in job["volumes"]}
        self.assertEqual(job["recombine"], [ids["A"], ids["C"]])
        self.assertEqual(job["options"]["Mesh.RecombinationAlgorithm"], 1)
        self.assertNotIn("Mesh.RecombineAll", job["options"])

    def test_job_without_recombine_items_has_no_recombine_key(self):
        self.box("A")
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertNotIn("recombine", json.load(fh))

    def test_job_without_skin_has_no_skin_key(self):
        self.box("A")
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertNotIn("skin", json.load(fh))

    def test_skin_goes_to_the_job(self):
        a = self.box("A")
        objects.make_skin_layer(self.study, [(a, "")], 2.69)
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            job = json.load(fh)
        mat_id = job["volumes"][0]["mat_id"]
        self.assertEqual(
            job["skin"],
            [
                {
                    "name": "SkinLayer",
                    "mat_ids": [mat_id],
                    "depth": 2.69,
                    "per_depth": 2.0,
                    "ratio": 1.2,
                    "along": 0.0,
                    "layer": 3.0,
                    "quads": False,
                }
            ],
        )

    def test_skin_lists_a_body_once(self):
        a = self.box("A")
        item = objects.make_skin_layer(self.study, [(a, "")], 2.69)
        item.References = [(a, ""), (a, "")]
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertEqual(job["skin"][0]["mat_ids"], [job["volumes"][0]["mat_id"]])

    def test_skin_quads_in_2d_and_3d(self):  # 3D: prism layers (Stage 5)
        a = self.box("A")
        item = objects.make_skin_layer(self.study, [(a, "")], 2.69)
        item.QuadLayers = True
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertIs(json.load(fh)["skin"][0]["quads"], True)
        f = self.face("F")
        study = self.make_2d_study(f)
        item = objects.make_skin_layer(study, [(f, "")], 2.69)
        item.QuadLayers = True
        with open(jobwriter.write_job(study), encoding="utf-8") as fh:
            self.assertIs(json.load(fh)["skin"][0]["quads"], True)

    def test_skin_layer_growth_ratio_default(self):
        skin = objects.make_skin_layer(self.study, [(self.box("A"), "")])
        self.assertEqual(skin.GrowthRatio, 1.2)
        skin.GrowthRatio = 9.0
        self.assertEqual(skin.GrowthRatio, 5.0)  # the constraint clamps
        skin.GrowthRatio = 0.5
        self.assertEqual(skin.GrowthRatio, 1.0)

    def test_skin_layer_saved_before_the_ratio_gets_it(self):
        skin = objects.make_skin_layer(self.study, [(self.box("A"), "")])
        skin.removeProperty("GrowthRatio")
        skin.Proxy.onDocumentRestored(skin)
        self.assertEqual(skin.GrowthRatio, 1.2)

    def test_skin_layer_restored_gets_the_ratio_limits_again(self):
        """FreeCAD does not save a FloatConstraint's limits: as reopened, the property takes any value."""
        skin = objects.make_skin_layer(self.study, [(self.box("A"), "")])
        skin.removeProperty("GrowthRatio")
        skin.addProperty("App::PropertyFloatConstraint", "GrowthRatio", "EMSolution", "")
        skin.GrowthRatio = 0.5
        self.assertEqual(skin.GrowthRatio, 0.5)  # set in the Data tab of a reopened document
        skin.Proxy.onDocumentRestored(skin)
        self.assertEqual(skin.GrowthRatio, 1.0)
        skin.GrowthRatio = 9.0
        self.assertEqual(skin.GrowthRatio, 5.0)
        skin.GrowthRatio = 1.5
        skin.Proxy.onDocumentRestored(skin)
        self.assertEqual(skin.GrowthRatio, 1.5)  # a value in the range is kept

    def test_skin_layer_surface_size_default(self):
        skin = objects.make_skin_layer(self.study, [(self.box("A"), "")])
        self.assertEqual(skin.SurfaceSize.Value, 0)
        self.assertIn("SurfaceSize", skin.PropertiesList)

    def test_skin_layer_saved_before_the_surface_size_gets_it(self):
        skin = objects.make_skin_layer(self.study, [(self.box("A"), "")])
        skin.removeProperty("SurfaceSize")
        skin.Proxy.onDocumentRestored(skin)
        self.assertEqual(skin.SurfaceSize.Value, 0)

    def test_skin_summary_shows_the_surface_size(self):
        skin = objects.make_skin_layer(self.study, [(self.box("A"), "")], 2.69)
        self.assertNotIn("along", objects._size_text(skin))
        skin.SurfaceSize = 2.0
        self.assertNotIn("along", objects._size_text(skin))  # ignored with the quad layers off
        skin.QuadLayers = True
        self.assertTrue(objects._size_text(skin).endswith(", along 2 mm, quads"))

    def test_skin_along_text(self):
        self.assertEqual(objects.skin_along_text(0.5, 2.0), "; 2 mm along the surface (4 : 1)")
        self.assertEqual(objects.skin_along_text(0.5, 0.0), "")
        self.assertEqual(objects.skin_along_text(0.5, 0.5), "")  # not above the first layer height
        self.assertEqual(objects.skin_along_text(0.5, 0.75), "; 0.75 mm along the surface (1.5 : 1)")

    def test_skin_layer_heights_2d(self):
        h = objects.skin_layer_heights(1.0, 2.0, 3.0, 1.2, "2D")
        self.assertEqual(len(h), 4)  # gmsh stops short of 3
        for got, want in zip(h, [0.5, 1.1, 1.82, 2.684]):
            self.assertAlmostEqual(got, want)
        for args, want in [
            ((1.0, 1.0, 3.0, 1.0), [1.0, 2.0, 3.0]),
            ((1.0, 1.0, 3.0, 2.0), [1.0, 3.0]),
            ((1.1, 2.0, 3.0, 1.0), [0.55, 1.1, 1.65, 2.2, 2.75, 3.3]),  # a sum on the depth counts, rounding aside
            ((1.0, 0.2, 1.0, 1.2), []),  # the first step is higher than the layer depth: gmsh makes no layer
            ((2.0, 0.5, 1.0, 1.2), []),
        ]:
            got = objects.skin_layer_heights(*args, "2D")
            self.assertEqual(len(got), len(want))
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w)

    def test_skin_layer_heights_3d(self):
        h = objects.skin_layer_heights(1.0, 2.0, 3.0, 1.2, "3D")
        self.assertEqual(len(h), 4)
        self.assertAlmostEqual(h[-1], 3.0)
        flat = objects.skin_layer_heights(1.0, 2.0, 3.0, 1.0, "3D")
        self.assertEqual(len(flat), 6)
        for g, w in zip(flat, [0.5, 1, 1.5, 2, 2.5, 3]):
            self.assertAlmostEqual(g, w)

    def test_skin_readout_dimension(self):
        """The 2D rule (gmsh's quad rows) for a 2D Study, a sub-element pick (a swept body's section face) and a
        whole-body pick of a swept body (a closed ring, quad rows in its section); the 3D rule (parallel layers) else."""
        box = self.box("A")
        ring = self.shape_body("Ring", Part.makeBox(10, 4, 40))
        cases.swept(self.study, [(ring, "")])
        dimension = objects.skin_readout_dimension
        self.assertEqual(dimension(self.study, [(box, "")]), "3D")
        self.assertEqual(dimension(self.study, []), "3D")
        self.assertEqual(dimension(self.study, [(ring, "")]), "2D")
        self.assertEqual(dimension(self.study, [(ring, "Face1")]), "2D")
        self.assertEqual(dimension(self.study, [(box, "Face1")]), "2D")
        self.assertEqual(dimension(self.study, [(ring, ""), (box, "")]), "3D")
        f = self.face("F")
        study = self.make_2d_study(f)
        self.assertEqual(dimension(study, [(f, "")]), "2D")
        self.assertEqual(dimension(study, []), "2D")

    def test_skin_summary_shows_a_ratio_that_is_not_the_default(self):
        skin = objects.make_skin_layer(self.study, [(self.box("A"), "")], 2.69)
        self.assertNotIn("ratio", objects._size_text(skin))
        skin.GrowthRatio = 1.5
        self.assertTrue(objects._size_text(skin).endswith(", ratio 1.5"))
        skin.QuadLayers = True
        self.assertTrue(objects._size_text(skin).endswith(", ratio 1.5, quads"))

    def test_growth_ratio_goes_to_the_whole_body_skin_entry(self):
        a = self.box("A")
        skin = objects.make_skin_layer(self.study, [(a, "")], 2.69)
        skin.GrowthRatio = 1.5
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["skin"][0]["ratio"], 1.5)

    def test_surface_size_goes_to_the_whole_body_skin_entry(self):
        a = self.box("A")
        skin = objects.make_skin_layer(self.study, [(a, "")], 2.69)
        self.assertEqual(self.read_job()["skin"][0]["along"], 0.0)
        skin.SurfaceSize = 2.0
        self.assertEqual(self.read_job()["skin"][0]["along"], 2.0)

    def test_job_without_swept_has_no_swept_key(self):
        self.box("A")
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertNotIn("swept", json.load(fh))

    def swept_job(self, shape=None, path_size=0):
        bar = self.shape_body("Bar", shape or Part.makeBox(10, 4, 40))
        self.study.MeshSizesGroup.DefaultMeshSize = 2
        item = cases.swept(self.study, [(bar, "")])
        item.PathSize = path_size
        return bar, item

    def read_job(self):
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            return json.load(fh)

    def test_swept_goes_to_the_job(self):
        self.swept_job(path_size=4)
        job = self.read_job()
        (entry,) = job["swept"]
        self.assertEqual(entry["mat_id"], job["volumes"][0]["mat_id"])
        self.assertEqual((entry["path_size"], entry["section_size"], entry["skin"]), (4, 2, None))
        self.assertIs(entry["recombine"], False)
        (solid,) = entry["solids"]
        (piece,) = solid["pieces"]
        self.assertAlmostEqual(piece["advance"], 40)
        self.assertEqual(piece["angle"], 0)
        self.assertAlmostEqual(abs(piece["axis"][2]), 1)
        self.assertEqual(len(piece["origin"]), 3)
        face = Part.read(os.path.join(jobwriter.scratch_folder(self.study), solid["profile"]))
        self.assertEqual(len(face.Faces), 1)
        self.assertTrue(isinstance(face.Faces[0].Surface, Part.Plane))
        self.assertAlmostEqual(face.Area, 40)

    def test_section_pick_classifies(self):
        bar, item = self.swept_job()
        shape = geometry.global_shape(bar)
        start = next(f"Face{k}" for k, f in enumerate(shape.Faces, 1) if abs(f.CenterOfMass.z) < 1e-9)
        item.StartFace = [(bar, (start,))]
        self.doc.recompute()
        sections = validation.swept_sections(self.study)
        (s,) = sections[bar.Name]
        self.assertEqual((s.item.Name, s.solid, s.start), (item.Name, 0, start))
        self.assertEqual(validation.section_pick(sections, bar, s.start), ("section", 0))
        self.assertEqual(validation.section_pick(sections, bar, s.end), ("end", 0))
        self.assertIsNone(validation.section_pick(sections, bar, ""))
        side = next(f"Face{k}" for k in range(1, 7) if f"Face{k}" not in (s.start, s.end))
        self.assertIsNone(validation.section_pick(sections, bar, side))

    def test_a_body_that_is_not_swept_has_no_section(self):
        self.box("A")
        self.assertEqual(validation.swept_sections(self.study), {})

    def section_job(self):
        """(bar, swept item, S, E, side): a swept bar whose start face S is at z = 0, its end face E, and a side face."""
        bar, item = self.swept_job()
        shape = geometry.global_shape(bar)
        start = next(f"Face{k}" for k, f in enumerate(shape.Faces, 1) if abs(f.CenterOfMass.z) < 1e-9)
        item.StartFace = [(bar, (start,))]
        self.doc.recompute()
        (s,) = validation.swept_sections(self.study)[bar.Name]
        side = next(f"Face{k}" for k in range(1, 7) if f"Face{k}" not in (s.start, s.end))
        return bar, item, s.start, s.end, side

    def on_face(self, bar, face, kind):
        """The name of the first Edge or Vertex of the face of bar."""
        shape = geometry.global_shape(bar)
        pool = shape.Edges if kind == "Edge" else shape.Vertexes
        part = shape.getElement(face).Edges[0] if kind == "Edge" else shape.getElement(face).Vertexes[0]
        return f"{kind}{next(k for k, p in enumerate(pool, 1) if p.isSame(part))}"

    def make_pick(self, kind, bar, sub):
        """An item of the named kind with the one pick (bar, sub)."""
        if kind == "Mesh Size":
            return objects.make_mesh_size(self.study, 2.0, [(bar, sub)])
        if kind == "Refine Near":
            return objects.make_refine_near(self.study, [(bar, sub)])
        if kind == "Transfinite Edges":
            return objects.make_transfinite_edges(self.study, 4, [(bar, sub)])
        if kind == "Skin Layer":
            item = objects.make_skin_layer(self.study, [(bar, "")])
        elif kind == "Recombine":
            item = objects.make_recombine(self.study, [bar])
        else:
            item = objects.make_transfinite_body(self.study, [bar])
        item.References = [(bar, sub)]
        return item

    SIX = ("Mesh Size", "Refine Near", "Transfinite Edges", "Transfinite Body", "Recombine", "Skin Layer")

    def test_section_face_is_no_whole_solid_error(self):
        bar, _, start, _, _ = self.section_job()
        for kind in ("Transfinite Body", "Recombine", "Skin Layer"):
            self.make_pick(kind, bar, start)
        self.assertEqual([t for t in self.problems("error") if "pick whole" in t], [])

    def test_end_face_pick_warns_or_is_refused(self):
        """A size or count on the end face does nothing (a warning); a structure, Recombine or skin there is refused."""
        bar, w, start, end, _ = self.section_job()
        for kind in self.SIX:
            item = self.make_pick(kind, bar, end)
            problems = validation.validate(self.study)
            if kind in ("Mesh Size", "Refine Near", "Transfinite Edges"):
                text = (
                    f"{kind} {item.Label}: Bar.{end} is the end of the sweep, so the {kind} does nothing there; its"
                    f" section is Bar.{start}. Pick that, or set {end} as the Section face of Swept Body {w.Label}."
                )
                severity = "warning"
            else:
                text = (
                    f"{kind} {item.Label}: Bar.{end} is the end of the sweep; its section is Bar.{start}. Pick that,"
                    f" or set {end} as the Section face of Swept Body {w.Label}."
                )
                severity = "error"
            mine = [p for p in problems if p.text.startswith(f"{kind} {item.Label}:")]
            self.assertEqual([(p.severity, p.text) for p in mine], [(severity, text)], kind)  # one message per pick
            self.doc.removeObject(item.Name)

    def test_end_edge_and_vertex_pick_warns(self):
        bar, w, start, end, _ = self.section_job()
        for sub in (self.on_face(bar, end, "Edge"), self.on_face(bar, end, "Vertex")):
            item = self.make_pick("Mesh Size", bar, sub)
            text = (
                f"Mesh Size {item.Label}: Bar.{sub} is on the end of the sweep, so the Mesh Size does nothing there;"
                f" its section is Bar.{start}. Pick that, or set {end} as the Section face of Swept Body {w.Label}."
            )
            self.assertIn(text, self.problems("warning"))
            self.assertEqual([t for t in self.problems("error") if "end of the sweep" in t], [])

    def test_start_face_changed_after_a_pick(self):
        bar, w, start, end, _ = self.section_job()
        item = self.make_pick("Mesh Size", bar, start)
        self.assertEqual([t for t in self.problems() if "end of the sweep" in t], [])
        w.StartFace = [(bar, (end,))]
        self.doc.recompute()
        text = (
            f"Mesh Size {item.Label}: Bar.{start} is the end of the sweep, so the Mesh Size does nothing there; its"
            f" section is Bar.{end}. Pick that, or set {start} as the Section face of Swept Body {w.Label}."
        )
        self.assertIn(text, self.problems("warning"))

    def test_section_pick_of_a_stale_name_is_a_missing_element(self):
        bar, _, _, _, _ = self.section_job()
        item = self.make_pick("Mesh Size", bar, "Face99")
        sections = validation.swept_sections(self.study)
        self.assertIsNone(validation.section_pick(sections, bar, "Face99"))
        errors = self.problems("error")
        self.assertIn(f"Mesh Size {item.Label}: body Bar has no Face99. Reselect it.", errors)
        self.assertEqual([t for t in errors if "end of the sweep" in t], [])

    def test_sizes_on_the_section_are_not_swept_wins(self):
        bar, _, start, _, _ = self.section_job()
        for kind in ("Mesh Size", "Refine Near", "Transfinite Edges"):
            for sub in (start, self.on_face(bar, start, "Edge")):
                self.make_pick(kind, bar, sub)
        self.assertEqual([t for t in self.problems("warning") if "swept, and that wins" in t], [])
        on_face = objects.transfinite_edges(self.study)[0]  # the Transfinite Edges on the face picks no edge
        self.assertEqual(
            [t for t in self.problems("error") if t.startswith("Transfinite Edges")],
            [f"Transfinite Edges {on_face.Label}: pick edges of the section of Bar, not Bar.{start}."],
        )

    def test_sizes_elsewhere_get_the_hint(self):
        bar, _, start, _, side = self.section_job()
        for kind in ("Mesh Size", "Refine Near", "Transfinite Edges"):
            item = self.make_pick(kind, bar, side if kind != "Transfinite Edges" else self.on_face(bar, side, "Edge"))
            text = f"{kind} {item.Label}: Bar is swept, and that wins; the {kind} does nothing inside it."
            self.assertIn(f"{text} Pick its section (Bar.{start}) instead.", self.problems("warning"))

    def test_closed_sweep_gets_no_hint(self):
        bar, _ = self.swept_job(self.tube())
        item = objects.make_mesh_size(self.study, 2.0, [(bar, "Face1")])
        self.assertIn(
            f"Mesh Size {item.Label}: Bar is swept, and that wins; the Mesh Size does nothing inside it.",
            self.problems("warning"),
        )

    def test_structured_pick_on_another_face_is_refused_as_today(self):
        bar, _, _, _, side = self.section_job()
        for kind in ("Transfinite Body", "Recombine"):
            item = self.make_pick(kind, bar, side)
            self.assertIn(f"{kind} {item.Label}: pick whole solids in a 3D Study (Bar.{side}).", self.problems("error"))

    def test_skin_layer_on_another_sub_element_names_the_section(self):
        bar, _, start, end, side = self.section_job()
        for sub in (side, self.on_face(bar, start, "Edge"), self.on_face(bar, start, "Vertex")):
            item = self.make_pick("Skin Layer", bar, sub)
            text = f"Skin Layer {item.Label}: pick whole conductors, or its section (Bar.{start}), not Bar.{sub}."
            self.assertIn(text, self.problems("error"))

    def test_skin_layer_on_a_body_that_is_not_swept_keeps_its_text(self):
        a = self.box("A")
        item = objects.make_skin_layer(self.study, [(a, "Face1")])
        self.assertIn(f"Skin Layer {item.Label}: pick whole conductors, not A.Face1.", self.problems("error"))

    def test_structured_section_is_not_a_structured_swept_body(self):
        bar, w, start, _, _ = self.section_job()
        self.make_pick("Transfinite Body", bar, start)
        self.assertEqual([t for t in self.problems("error") if "swept or structured" in t], [])
        whole = objects.make_transfinite_body(self.study, [bar])
        text = f"Swept Body {w.Label}: Bar also has Transfinite Body {whole.Label}; a body is swept or structured, not both."
        self.assertIn(text, self.problems("error"))

    def test_two_structured_sections_clash(self):
        bar, _, start, _, _ = self.section_job()
        a = self.make_pick("Transfinite Body", bar, start)
        b = self.make_pick("Transfinite Body", bar, start)
        self.assertIn(f"Bar.{start} is in Transfinite Body {a.Label} and {b.Label}.", self.problems("error"))

    def test_one_section_edge_in_two_transfinite_edges(self):
        bar, _, start, _, _ = self.section_job()
        edge = self.on_face(bar, start, "Edge")
        a = self.make_pick("Transfinite Edges", bar, edge)
        b = self.make_pick("Transfinite Edges", bar, edge)
        self.assertIn(f"Bar.{edge} is in Transfinite Edges {a.Label} and {b.Label}.", self.problems("error"))

    def test_corner_off_the_section_is_refused(self):
        bar, _, start, end, _ = self.section_job()
        item = self.make_pick("Transfinite Body", bar, start)
        corner = self.on_face(bar, end, "Vertex")
        item.Corners = [(bar, corner)]
        self.assertIn(
            f"Transfinite Body {item.Label}: corner Bar.{corner} is on none of its structured faces.",
            self.problems("error"),
        )

    def test_structured_section_needs_no_transfinite_edges(self):
        bar, _, start, _, _ = self.section_job()
        self.make_pick("Transfinite Body", bar, start)
        self.assertEqual([t for t in self.problems("error") if "without Transfinite Edges" in t], [])

    def test_refine_near_on_the_section_outside_its_limit(self):
        bar, _, start, _, _ = self.section_job()
        other = self.box("Other", x=100)
        near = objects.make_refine_near(self.study, [(bar, self.on_face(bar, start, "Edge"))], limit_to=[other])
        self.assertIn(
            f"Refine Near {near.Label}: Bar is not in its Limit to list; it does nothing in the section of Bar.",
            self.problems("warning"),
        )
        near.LimitTo = [bar]
        self.assertEqual([t for t in self.problems("warning") if "Limit to list" in t], [])

    def test_second_skin_layer_on_the_section_warns(self):
        bar, _, start, _, _ = self.section_job()
        a = self.make_pick("Skin Layer", bar, start)
        b = self.make_pick("Skin Layer", bar, start)
        texts = self.problems("warning")
        self.assertTrue(
            any(t.startswith(f"Skin Layer {b.Label}: Bar already has Skin Layer {a.Label};") for t in texts)
        )
        self.assertFalse(any(t.startswith(f"Skin Layer {a.Label}: Bar already") for t in texts))

    def test_skin_layer_combines_with_a_structured_or_recombined_section(self):
        bar, _, start, _, _ = self.section_job()
        self.make_pick("Skin Layer", bar, start)
        self.make_pick("Transfinite Body", bar, start)
        self.make_pick("Recombine", bar, start)
        texts = self.problems("warning")
        self.assertEqual([t for t in texts if "is structured, and that wins" in t or "is recombined" in t], [])

    def test_skin_layer_on_the_section_deeper_than_half(self):
        bar, _, start, _, _ = self.section_job()
        item = objects.make_skin_layer(self.study, [(bar, start)], 10)
        (text,) = [t for t in self.problems("warning") if t.startswith(f"Skin Layer {item.Label}: the layer (")]
        # a Mesh Size on the whole of a swept body does nothing: the advice names the section face
        self.assertTrue(
            text.endswith("the whole body is skin, so a Mesh Size of 5 mm on its section face does the same."), text
        )

    def test_skin_layer_rows_deeper_than_the_section_outline_curves(self):
        """Quad rows asked for in a round wire's section with a layer deeper than its radius: Validate says that they
        are not made and why. A shallower layer, or no rows asked for, says nothing."""
        wire, item = self.swept_job(Part.makeCylinder(3, 40))
        shape = geometry.global_shape(wire)
        start = next(f"Face{k}" for k, f in enumerate(shape.Faces, 1) if abs(f.CenterOfMass.z) < 1e-9)
        item.StartFace = [(wire, (start,))]
        skin = objects.make_skin_layer(self.study, [(wire, start)], 1)
        skin.LayerDepth, skin.QuadLayers = 4, True  # 4 mm of rows in a wire of radius 3 mm
        self.doc.recompute()
        text = (
            f"Skin Layer {skin.Label}: the quad rows (4 mm deep) do not fit the section of"
            f" {objects.display_name(wire)}, whose outline curves with a radius of about 3 mm; it gets graded"
            " triangles. A layer shallower than that radius gets the quad rows."
        )
        self.assertIn(text, self.problems("warning"))
        skin.LayerDepth = 2
        self.assertEqual([t for t in self.problems("warning") if "quad rows" in t], [])
        skin.LayerDepth, skin.QuadLayers = 4, False
        self.assertEqual([t for t in self.problems("warning") if "quad rows" in t], [])

    # ---- the quad-layer ring at the corners of a swept section (meshsweep._free): Validate says when it is not made

    def section_skin(self, face):
        """(bar, Skin Layer): the plane face (in z = 0) swept 40 mm along z, no Air Region, its section face with a
        Skin Layer of skin depth 1 mm and Parallel layers ticked: 3 mm of layers."""
        bar, item = self.swept_job(face.extrude(App.Vector(0, 0, 40)))
        shape = geometry.global_shape(bar)
        start = next(f"Face{k}" for k, f in enumerate(shape.Faces, 1) if abs(f.CenterOfMass.z) < 1e-9)
        item.StartFace = [(bar, (start,))]
        skin = objects.make_skin_layer(self.study, [(bar, start)], 1)
        skin.QuadLayers = True
        self.doc.recompute()
        return bar, skin

    def section_texts(self, skin):
        """Validate's warnings that the section of a swept body gets no quad layers at its corners."""
        return [t for t in self.problems("warning") if t.startswith(f"Skin Layer {skin.Label}: the section of")]

    def section_text(self, skin, body, reason):
        text = validation.SECTION_REASONS[reason]
        return f"Skin Layer {skin.Label}: the section of {objects.display_name(body)} {text}; it gets graded triangles."

    def test_section_reasons_are_the_meshers(self):
        self.assertEqual(validation.SECTION_REASONS, meshsweep.RING_REASONS)

    def assert_section_says(self, face, reason):
        """The section face swept (section_skin) gets Validate's warning for reason, or none (reason None)."""
        bar, skin = self.section_skin(face)
        self.assertEqual(self.section_texts(skin), [self.section_text(skin, bar, reason)] if reason else [])

    def test_cornered_section_too_thin(self):
        self.assert_section_says(polygon_face(THIN), "deep")

    def test_sharp_cornered_section_gets_no_warning(self):
        self.assert_section_says(polygon_face(WEDGE), None)  # a corner of 20°: mitred, the layers kept

    def test_cornered_section_with_a_spline(self):
        self.assert_section_says(spline_face(), "curve")

    def test_cornered_section_that_gets_the_ring(self):
        self.assert_section_says(polygon_face(WIDE), None)

    def test_cornered_section_with_a_tight_rounded_corner(self):
        # the one warning of the ring's refusal, not also _rows_too_deep's, which is for smooth outlines
        bar, skin = self.section_skin(outline_face(ROUNDED_2))
        texts = [t for t in self.problems("warning") if "graded triangles" in t]
        self.assertEqual(texts, [self.section_text(skin, bar, "radius")])

    def test_cornered_section_with_a_tight_hollow_arc(self):
        # a hollow arc tighter than the layers is no refusal of the ring: nothing about graded triangles
        _, skin = self.section_skin(outline_face(HOLLOW_1))
        self.assertEqual([t for t in self.problems("warning") if "graded triangles" in t], [])

    def test_cornered_section_with_a_straight_spline_side(self):
        # the mesher takes a straight B-spline as a line (meshsweep._ring_seg): WIDE's ring
        self.assert_section_says(spline_face(straight=True), None)

    def test_cornered_section_first_layer_too_high(self):
        bar, skin = self.section_skin(polygon_face(WIDE))
        skin.SkinDepth, skin.ElementsPerDepth, skin.LayerDepth = 4, 1, 0.5  # a first layer of 4 mm in 2 mm of layers
        self.assertEqual(self.section_texts(skin), [self.section_text(skin, bar, "steps")])

    def test_cornered_section_of_a_cell(self):
        cell, _ = self.swept_sector()  # a 2 x 4 section
        (air,) = objects.air_regions(self.study)
        for side in objects.SIDES:  # air above and below too: all four sides of the section toward the free side
            setattr(air, f"Pad{side}", 3)
        (s,) = validation.swept_sections(self.study)[cell.Name]
        skin = objects.make_skin_layer(self.study, [(cell, s.start)], 0.5)
        skin.QuadLayers = True
        self.doc.recompute()
        self.assertEqual(self.section_texts(skin), [self.section_text(skin, cell, "cell")])

    def test_cornered_section_without_quad_rows_says_nothing(self):
        """THIN with the tick off, recombined, or structured by a Transfinite Body on its section: no ring is asked."""
        bar, skin = self.section_skin(polygon_face(THIN))
        start = skin.References[0][1][0]
        skin.QuadLayers = False
        self.assertEqual(self.section_texts(skin), [])
        skin.QuadLayers = True
        for kind in ("Recombine", "Transfinite Body"):
            item = self.make_pick(kind, bar, start)
            self.doc.recompute()
            self.assertEqual(self.section_texts(skin), [], kind)
            self.doc.removeObject(item.Name)

    def closed_ring_says(self, tube):
        """Validate's section warnings for a closed ring of the shape tube in an Air Region, swept, with a whole-body
        Skin Layer asking for quad rows; and the Skin Layer and the ring."""
        ring = self.shape_body("Ring", tube)
        objects.make_air_region(self.study)
        cases.swept(self.study, [(ring, "")])
        skin = objects.make_skin_layer(self.study, [(ring, "")])
        skin.QuadLayers = True
        self.doc.recompute()
        return self.section_texts(skin), skin, ring

    def test_cornered_closed_ring_too_thin(self):
        texts, skin, ring = self.closed_ring_says(self.tube())  # a 5 x 8 section: no room for 3 mm of layers
        self.assertEqual(texts, [self.section_text(skin, ring, "deep")])

    def test_cornered_closed_ring_with_room(self):
        self.assertEqual(self.closed_ring_says(self.tube(32, 20, 12))[0], [])  # a 12 x 12 section

    def test_cornered_closed_ring_not_recognised_says_nothing(self):
        # recognise_body refuses the ring (a str) where _skin_layers asks for its profiles: no section warning, no error
        texts, skin, ring = self.closed_ring_says(self.tube())
        self.assertEqual(texts, [self.section_text(skin, ring, "deep")])  # the branch is reached
        real = sweeps.recognise_body

        def refused(*args, **kwargs):
            if sys._getframe(1).f_code.co_name == "_skin_layers":
                return "not a sweep"
            return real(*args, **kwargs)

        with mock.patch.object(sweeps, "recognise_body", refused):
            self.assertEqual(self.section_texts(skin), [])

    def test_cornered_section_whose_lines_give_no_face(self):
        # the section's straight edges made lines give no face (Part.OCCError): "fit", and Validate goes on
        bar, skin = self.section_skin(polygon_face(WIDE))
        with mock.patch.object(
            validation, "_straight_as_lines", side_effect=Part.OCCError("BRep_API: command not done")
        ):
            self.assertEqual(self.section_texts(skin), [self.section_text(skin, bar, "fit")])

    def meshed_agree(self, skin):
        """Validate's section warning for skin and the mesher's note on the section agree: the same reason, or
        neither. Returns the reason or None."""
        texts = self.section_texts(skin)
        r = subprocess.run(
            [sys.executable, MESHER, jobwriter.write_job(self.study)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        notes = [line for line in r.stderr.splitlines() if line.endswith("graded triangles, so prisms")]
        said = [k for k, text in meshsweep.RING_REASONS.items() if any(f" {text};" in line for line in notes)]
        warned = [k for k, text in validation.SECTION_REASONS.items() if any(f" {text};" in t for t in texts)]
        self.assertEqual(warned, said, (texts, notes))
        return said[0] if said else None

    def test_thin_section_validate_and_mesher_agree(self):
        # in a Study with no Air Region every side of the section is surface, in Validate and in the mesher
        self.assertEqual(self.meshed_agree(self.section_skin(polygon_face(THIN))[1]), "deep")

    def test_sharp_section_validate_and_mesher_agree(self):
        self.assertIsNone(self.meshed_agree(self.section_skin(polygon_face(WEDGE))[1]))  # neither refuses 20°

    def test_spline_section_validate_and_mesher_agree(self):
        self.assertEqual(self.meshed_agree(self.section_skin(spline_face())[1]), "curve")

    def test_rounded_section_validate_and_mesher_agree(self):
        self.assertEqual(self.meshed_agree(self.section_skin(outline_face(ROUNDED_2))[1]), "radius")

    def test_hollow_arc_section_validate_and_mesher_agree(self):
        self.assertIsNone(self.meshed_agree(self.section_skin(outline_face(HOLLOW_1))[1]))

    def test_wide_section_validate_and_mesher_agree(self):
        self.assertIsNone(self.meshed_agree(self.section_skin(polygon_face(WIDE))[1]))

    def test_cornered_section_on_the_air_outside_agrees(self):
        """WIDE with its short side y = -20 on the outside of the Air Region (a symmetry plane): a cut, so the ring has
        three pieces and nothing is said, by Validate or by the mesher."""
        bar, skin = self.section_skin(polygon_face(WIDE))
        air = objects.make_air_region(self.study, "Box", SizeMode="Padding")
        for side in objects.SIDES:
            setattr(air, f"Pad{side}Percent", 0)
            setattr(air, f"Pad{side}", 0 if side == "YMinus" else 10)
        objects.make_mesh_size(self.study, 10.0, [(air, "")])
        self.doc.recompute()
        shape = geometry.global_shape(bar)
        real = validation._swept_real(self.study, bar, shape, [bar], shape.Solids[0], {})
        self.assertEqual(sorted(round(f.CenterOfMass.y, 6) + 0.0 for f in real), [0, 0, 0, 0, 20])  # not y = -20
        self.assertIsNone(self.meshed_agree(skin))
        gmsh.initialize()
        self.addCleanup(gmsh.finalize)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(jobwriter.mesh_file(self.study))
        kinds = {gmsh.model.mesh.getElementProperties(t)[0] for t in gmsh.model.mesh.getElements(3)[0]}
        self.assertIn("Hexahedron 8", kinds)  # the ring's layers, swept

    def test_section_items_lists_every_section_pick(self):
        bar, _, start, end, side = self.section_job()
        edge = self.on_face(bar, start, "Edge")
        other = self.box("Other", x=100)
        size = self.make_pick("Mesh Size", bar, start)
        near = objects.make_refine_near(self.study, [(bar, edge)], limit_to=[other])
        self.make_pick("Mesh Size", bar, side)  # not a section pick
        self.make_pick("Recombine", bar, end)  # the end is an error, not a section pick
        whole = self.make_pick("Skin Layer", bar, "")
        self.assertEqual(
            [(i.Name, b.Name, k, subs) for i, b, k, subs in validation.section_items(self.study)],
            [(size.Name, bar.Name, 0, [start]), (near.Name, bar.Name, 0, [edge])],
        )
        self.assertNotIn(whole.Name, [i.Name for i, *_ in validation.section_items(self.study)])

    def test_section_picks_of_an_excluded_swept_body_are_no_errors(self):
        """Unticking a swept body leaves its section picks unused (a warning), never an error."""
        bar, _, start, _, _ = self.section_job()
        self.box("Other", x=100)  # the Study still has a body
        for kind in ("Transfinite Body", "Recombine", "Skin Layer"):
            self.make_pick(kind, bar, start)
        self.assertEqual(self.problems("error"), [])
        self.exclude(bar)
        self.assertEqual(self.problems("error"), [])

    def test_swept_body_naming_an_object_without_geometry(self):
        bar, w = self.swept_job()
        empty = self.doc.addObject("Part::Feature", "Empty")  # a null shape
        holder = self.doc.addObject("App::Part", "Holder")
        self.doc.recompute()
        w.References = [(bar, ""), (empty, ""), (holder, "")]
        warnings = self.problems("warning")
        for name in ("Empty", "Holder"):
            self.assertIn(f"Swept Body {w.Label} is not used for {name}, which is not a body of the Study.", warnings)
        self.assertEqual(list(validation.swept_sections(self.study)), [bar.Name])
        self.read_job()  # no exception from the objects without geometry

    def test_validate_recognises_each_swept_body_once(self):
        self.swept_job()
        other = self.shape_body("Other", Part.makeBox(10, 4, 40, App.Vector(50, 0, 0)))
        cases.swept(self.study, [(other, "")])
        sweeps._recent.clear()  # adding the items may have recognised the bodies already
        calls = []
        original = sweeps._recognise_body

        def counted(shape, start_faces, tol):
            calls.append(shape)
            return original(shape, start_faces, tol)

        sweeps._recognise_body = counted
        try:
            validation.validate(self.study)
        finally:
            sweeps._recognise_body = original
        self.assertEqual(len(calls), 2)
        self.assertIsNone(sweeps.memo)

    def test_structured_pick_of_a_section_edge_or_vertex_is_refused(self):
        bar, _, start, _, _ = self.section_job()
        for kind in ("Transfinite Body", "Recombine"):
            for sub in (self.on_face(bar, start, "Edge"), self.on_face(bar, start, "Vertex")):
                item = self.make_pick(kind, bar, sub)
                text = f"{kind} {item.Label}: pick the section face Bar.{start}, not Bar.{sub}."
                self.assertIn(text, self.problems("error"))
                self.assertNotIn(item.Name, [i.Name for i, *_ in validation.section_items(self.study)])
                self.doc.removeObject(item.Name)

    def test_transfinite_edges_on_the_section_face_or_a_vertex_is_refused(self):
        bar, _, start, _, _ = self.section_job()
        for sub in (start, self.on_face(bar, start, "Vertex")):
            item = self.make_pick("Transfinite Edges", bar, sub)
            self.assertIn(
                f"Transfinite Edges {item.Label}: pick edges of the section of Bar, not Bar.{sub}.",
                self.problems("error"),
            )
            self.assertNotIn(item.Name, [i.Name for i, *_ in validation.section_items(self.study)])
            self.doc.removeObject(item.Name)
        edge = self.on_face(bar, start, "Edge")
        item = self.make_pick("Transfinite Edges", bar, edge)
        self.assertEqual([t for t in self.problems("error") if "pick edges of the section" in t], [])
        self.assertIn(item.Name, [i.Name for i, *_ in validation.section_items(self.study)])

    def test_idle_items_in_a_structured_section_warn(self):
        bar, _, start, _, _ = self.section_job()
        vertex, edge = self.on_face(bar, start, "Vertex"), self.on_face(bar, start, "Edge")
        near = objects.make_refine_near(self.study, [(bar, vertex)])
        at_corner = objects.make_mesh_size(self.study, 0.5, [(bar, vertex)])
        on_edge = objects.make_mesh_size(self.study, 0.5, [(bar, edge)])
        self.assertEqual([t for t in self.problems("warning") if "is structured (Transfinite Body" in t], [])
        tb = self.make_pick("Transfinite Body", bar, start)
        texts = self.problems("warning")
        for kind, item in (("Refine Near", near), ("Mesh Size", at_corner)):
            text = f"{kind} {item.Label}: the section of Bar is structured (Transfinite Body {tb.Label}), so the {kind}"
            self.assertIn(f"{text} does nothing in it.", texts)
        self.assertFalse([t for t in texts if t.startswith(f"Mesh Size {on_edge.Label}:")])

    def test_swept_takes_the_skin(self):
        # a closed ring has no section face to pick: its whole-body Skin Layer is the entry's skin
        ring, _ = self.swept_job(self.tube())
        skin = objects.make_skin_layer(self.study, [(ring, "")], 1)
        job = self.read_job()
        self.assertEqual(
            job["swept"][0]["skin"],
            {"depth": 1.0, "per_depth": 2.0, "ratio": 1.2, "along": 0.0, "layer": 3.0, "quads": False},
        )
        self.assertNotIn("skin", job)
        skin.GrowthRatio = 1.5
        self.assertEqual(self.read_job()["swept"][0]["skin"]["ratio"], 1.5)

    def test_swept_skin_carries_the_surface_size(self):
        ring, _ = self.swept_job(self.tube())
        skin = objects.make_skin_layer(self.study, [(ring, "")], 1)
        self.assertEqual(self.read_job()["swept"][0]["skin"]["along"], 0.0)
        skin.SurfaceSize = 2.0
        self.assertEqual(self.read_job()["swept"][0]["skin"]["along"], 2.0)

    def swept_entry(self, body):
        """The entry of body in the job's "swept" list, as the job writer makes it: without Validate, which refuses
        some of the Studies these tests make."""
        folder = os.path.join(jobwriter.scratch_folder(self.study), "geometry")
        os.makedirs(folder, exist_ok=True)
        found = jobwriter.recognised_sweeps(self.study, {body.Name})
        (entry,) = jobwriter.swept_entries(self.study, os.path.dirname(folder), {body.Name: 1}, found)
        return entry

    def test_whole_body_skin_on_a_swept_body_is_refused(self):
        bar, _, start, _, _ = self.section_job()
        skin = objects.make_skin_layer(self.study, [(bar, "")])
        text = (
            f"Skin Layer {skin.Label}: Bar is swept; pick its section face {bar.Label}.{start} instead of the whole"
            " body."
        )
        self.assertIn(text, self.problems("error"))
        skin.References = [(bar, ""), (bar, start)]
        self.assertIn(text, self.problems("error"))
        skin.References = [(bar, start)]
        self.assertNotIn(text, self.problems("error"))

    def test_whole_body_skin_waits_for_the_section_face(self):
        # no section face selected: the Swept Body's own error stands, and no face of the user's choosing to name
        bar = self.shape_body("Bar", Part.makeBox(10, 4, 40))
        objects.make_swept_body(self.study, [(bar, "")])
        skin = objects.make_skin_layer(self.study, [(bar, "")])
        errors = self.problems("error")
        self.assertTrue(any(t.startswith("Swept Body") and "select the section face of Bar" in t for t in errors))
        self.assertFalse([t for t in errors if t.startswith(f"Skin Layer {skin.Label}: Bar is swept;")])

    def test_whole_body_skin_on_a_swept_ring_follows_its_checkbox(self):
        ring = self.shape_body("Ring", self.tube())
        objects.make_air_region(self.study)
        cases.swept(self.study, [(ring, "")])
        skin = objects.make_skin_layer(self.study, [(ring, "")])
        self.assertFalse([t for t in self.problems("error") if t.startswith("Skin Layer")])
        self.assertIs(self.swept_entry(ring)["skin"]["quads"], False)
        skin.QuadLayers = True
        self.assertIs(self.swept_entry(ring)["skin"]["quads"], True)

    def test_swept_bar_entry_has_no_whole_body_skin(self):
        # a Study made before this, its job written without Validate: no section face, a whole-body Skin Layer
        a = self.box("A")
        objects.make_air_region(self.study)
        objects.make_swept_body(self.study, [(a, "")])
        objects.make_skin_layer(self.study, [(a, "")])
        self.assertIsNone(self.swept_entry(a)["skin"])  # swept from the recogniser's end, no skin, no crash

    def test_whole_body_skin_on_a_ring_and_a_rod_in_one_body(self):
        # one closed and one open solid: the body has a section face, so the whole-body Skin Layer is refused
        shape = Part.makeCompound([Part.makeTorus(20, 3), Part.makeCylinder(3, 20, App.Vector(50, 0, 0))])
        body = self.shape_body("Both", shape)
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(body, "")])
        (face,) = [s for _, subs in item.StartFace for s in subs]
        skin = objects.make_skin_layer(self.study, [(body, "")])
        text = (
            f"Skin Layer {skin.Label}: Both is swept; pick its section face {body.Label}.{face} instead of the whole"
            " body."
        )
        self.assertIn(text, self.problems("error"))
        self.assertIsNone(self.swept_entry(body)["skin"])

    def tube(self, outer=15, inner=10, height=8):
        return Part.makeCylinder(outer, height).cut(Part.makeCylinder(inner, height))

    def test_swept_ring_goes_to_the_job(self):
        self.swept_job(self.tube())
        (entry,) = self.read_job()["swept"]
        (solid,) = entry["solids"]
        self.assertIs(solid["closed"], True)
        (piece,) = solid["pieces"]
        self.assertEqual((piece["angle"], piece["advance"]), (360, 0))
        face = Part.read(os.path.join(jobwriter.scratch_folder(self.study), solid["profile"]))
        self.assertEqual(len(face.Faces), 1)
        plane = face.Faces[0].Surface
        self.assertTrue(isinstance(plane, Part.Plane))
        self.assertAlmostEqual(App.Vector(plane.Axis).dot(App.Vector(*piece["axis"])), 0)
        self.assertAlmostEqual(face.Area, 5 * 8)

    def test_swept_bend_goes_to_the_job(self):
        pts = [App.Vector(x, 0, z) for x, z in [(10, 0), (14, 0), (14, 4), (10, 4), (10, 0)]]
        bend = Part.Face(Part.makePolygon(pts)).revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 90)
        self.swept_job(bend)
        (entry,) = self.read_job()["swept"]
        (solid,) = entry["solids"]
        self.assertIs(solid["closed"], False)
        (piece,) = solid["pieces"]
        self.assertAlmostEqual(piece["angle"], 90)
        self.assertEqual(piece["advance"], 0)

    def test_swept_placed_bend_is_global(self):
        pts = [App.Vector(x, 0, z) for x, z in [(10, 0), (14, 0), (14, 4), (10, 4), (10, 0)]]
        bend = Part.Face(Part.makePolygon(pts)).revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 90)
        body, _ = self.swept_job(bend)
        body.Placement = App.Placement(App.Vector(100, 50, 0), App.Rotation(App.Vector(1, 0, 0), 30))
        self.doc.recompute()
        (solid,) = self.read_job()["swept"][0]["solids"]
        (piece,) = solid["pieces"]
        placement = body.Placement
        axis = placement.Rotation.multVec(App.Vector(0, 0, 1))
        self.assertLess((App.Vector(*piece["origin"]) - placement.multVec(App.Vector(0, 0, 2))).Length, 1e-6)
        self.assertAlmostEqual(abs(App.Vector(*piece["axis"]).dot(axis)), 1)
        face = Part.read(os.path.join(jobwriter.scratch_folder(self.study), solid["profile"]))
        ends = [f.CenterOfMass for f in body.Shape.Faces if isinstance(f.Surface, Part.Plane)]
        self.assertTrue(any((face.Faces[0].CenterOfMass - c).Length < 1e-6 for c in ends))

    def test_swept_straight_is_not_closed(self):
        self.swept_job()
        self.assertIs(self.read_job()["swept"][0]["solids"][0]["closed"], False)

    def test_swept_tube_start_face_makes_it_straight(self):
        tube, item = self.swept_job(self.tube(10, 8, 20))
        face = next(k for k, f in enumerate(tube.Shape.Faces, 1) if isinstance(f.Surface, Part.Plane))
        item.StartFace = [(tube, (f"Face{face}",))]
        (piece,) = self.read_job()["swept"][0]["solids"][0]["pieces"]
        self.assertAlmostEqual(piece["advance"], 20)
        self.assertEqual(piece["angle"], 0)

    def test_swept_job_without_section_items_has_no_section(self):
        self.swept_job(path_size=4)
        ((solid,),) = [e["solids"] for e in self.read_job()["swept"]]
        self.assertNotIn("section", solid)

    def test_section_block_of_each_item(self):
        bar, item, start, end, side = self.section_job()
        edge, vertex = self.on_face(bar, start, "Edge"), self.on_face(bar, start, "Vertex")
        objects.make_mesh_size(self.study, 0.5, [(bar, edge)])
        objects.make_refine_near(self.study, [(bar, vertex)], fine=0.2, coarse=2.0, growth=3.0)
        objects.make_transfinite_edges(self.study, 9, [(bar, edge)])
        tb = objects.make_transfinite_body(self.study, [])
        tb.References = [(bar, start)]
        rc = objects.make_recombine(self.study, [])
        rc.References = [(bar, start)]
        objects.make_skin_layer(self.study, [(bar, start)], depth=0.5)
        job = self.read_job()
        section = job["swept"][0]["solids"][0]["section"]
        self.assertEqual([z["size"] for z in section["sizes"]], [0.5])
        self.assertEqual(
            [(r["fine"], r["coarse"], r["whole"], r["limit_to"]) for r in section["refine"]], [(0.2, 2.0, [], [])]
        )
        self.assertEqual([(e["nodes"], e["distribution"]) for e in section["transfinite"]["edges"]], [(10, "Uniform")])
        self.assertTrue(section["transfinite"]["structured"])
        self.assertTrue(section["recombine"])
        self.assertEqual(section["skin"]["depth"], 0.5)
        for row in section["sizes"] + section["refine"] + section["transfinite"]["edges"]:
            self.assertTrue(row["files"])
            for f in row["files"]:
                Part.read(os.path.join(jobwriter.scratch_folder(self.study), f))
        # the rest of the job
        self.assertEqual(len(job["sizes"]), 1)
        self.assertEqual(len(job["refine"]), 1)
        self.assertFalse((job.get("transfinite") or {}).get("edges"))
        self.assertFalse((job.get("transfinite") or {}).get("bodies"))
        self.assertFalse(job.get("recombine_faces"))
        self.assertFalse(job.get("skin"))
        self.assertIsNone(job["swept"][0]["skin"])
        self.assertFalse(job["swept"][0]["recombine"])

    def test_whole_body_skin_and_section_skin_together(self):
        # the whole-body one is refused; the section's skin is the one that acts
        bar, item, start, end, side = self.section_job()
        whole = objects.make_skin_layer(self.study, [(bar, "")], depth=1.0)
        objects.make_skin_layer(self.study, [(bar, start)], depth=0.5)
        self.assertTrue(any(t.startswith(f"Skin Layer {whole.Label}: Bar is swept;") for t in self.problems("error")))
        entry = self.swept_entry(bar)
        self.assertIsNone(entry["skin"])
        self.assertEqual(entry["solids"][0]["section"]["skin"]["depth"], 0.5)

    def test_section_skin_carries_its_layers_checkbox(self):
        # as a 2D Skin Layer's Quad layers: the section's quad rows are the item's choice, not the shape's
        bar, item, start, end, side = self.section_job()
        skin = objects.make_skin_layer(self.study, [(bar, start)], depth=0.5)
        self.assertIs(self.read_job()["swept"][0]["solids"][0]["section"]["skin"]["quads"], False)
        skin.QuadLayers = True
        self.assertIs(self.read_job()["swept"][0]["solids"][0]["section"]["skin"]["quads"], True)

    def test_section_skin_carries_its_growth_ratio(self):
        bar, item, start, end, side = self.section_job()
        skin = objects.make_skin_layer(self.study, [(bar, start)], depth=0.5)
        self.assertEqual(self.read_job()["swept"][0]["solids"][0]["section"]["skin"]["ratio"], 1.2)
        skin.GrowthRatio = 1.5
        self.assertEqual(self.read_job()["swept"][0]["solids"][0]["section"]["skin"]["ratio"], 1.5)

    def test_section_skin_carries_its_surface_size(self):
        bar, item, start, end, side = self.section_job()
        skin = objects.make_skin_layer(self.study, [(bar, start)], depth=0.5)
        self.assertEqual(self.read_job()["swept"][0]["solids"][0]["section"]["skin"]["along"], 0.0)
        skin.SurfaceSize = 2.0
        self.assertEqual(self.read_job()["swept"][0]["solids"][0]["section"]["skin"]["along"], 2.0)

    def test_section_block_goes_to_the_picked_solid(self):
        shape = Part.makeCompound([Part.makeBox(10, 4, 40), Part.makeBox(10, 4, 40, App.Vector(30, 0, 0))])
        bar, item = self.swept_job(shape)
        s = validation.swept_sections(self.study)[bar.Name][1]
        objects.make_mesh_size(self.study, 0.5, [(bar, self.on_face(bar, s.start, "Edge"))])
        (entry,) = self.read_job()["swept"]
        self.assertEqual([("section" in solid) for solid in entry["solids"]], [False, True])

    def test_section_picks_of_a_rebuilt_sweep(self):
        bar, item = self.swept_job(helix_pipe(10, 12, 1.2, ("circle", 0.45), frenet=False))
        (s,) = validation.swept_sections(self.study)[bar.Name]
        objects.make_mesh_size(self.study, 0.5, [(bar, self.on_face(bar, s.start, "Edge"))])
        (solid,) = self.read_job()["swept"][0]["solids"]
        folder = jobwriter.scratch_folder(self.study)
        profile = Part.read(os.path.join(folder, solid["profile"]))
        (rel,) = solid["section"]["sizes"][0]["files"]
        edge = Part.read(os.path.join(folder, rel)).Edges[0]
        mid = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
        self.assertLess(profile.Faces[0].OuterWire.distToShape(Part.Vertex(mid))[0], 1e-6)

    def test_refine_outside_limit_to_is_not_in_the_section(self):
        bar, item, start, end, side = self.section_job()
        other = self.shape_body("Other", Part.makeBox(5, 5, 5, App.Vector(100, 0, 0)))
        objects.make_refine_near(self.study, [(bar, self.on_face(bar, start, "Edge"))], limit_to=[other])
        (solid,) = self.read_job()["swept"][0]["solids"]
        self.assertEqual(solid.get("section", {}).get("refine", []), [])
        self.assertNotIn("section", solid)  # a pick that records nothing leaves the solid without a section block

    def test_refine_with_the_body_in_limit_to_is_in_the_section(self):
        bar, item, start, end, side = self.section_job()
        near = objects.make_refine_near(self.study, [(bar, self.on_face(bar, start, "Edge"))], limit_to=[bar])
        (solid,) = self.read_job()["swept"][0]["solids"]
        self.assertEqual([r["name"] for r in solid["section"]["refine"]], [near.Label])

    def test_picks_that_record_nothing_leave_no_section_block(self):
        """A Recombine on a section edge and a Transfinite Edges on a section vertex record nothing in the section:
        Validate refuses them and they are no section picks, so no section block comes from them."""
        bar, item, start, end, side = self.section_job()
        rc = objects.make_recombine(self.study, [])
        rc.References = [(bar, self.on_face(bar, start, "Edge"))]
        te = objects.make_transfinite_edges(self.study, 4, [(bar, self.on_face(bar, start, "Vertex"))])
        self.assertEqual(validation.section_items(self.study), [])
        refused = [
            t
            for t in self.problems("error")
            if t.startswith((f"Recombine {rc.Label}:", f"Transfinite Edges {te.Label}:"))
        ]
        self.assertEqual(len(refused), 2, refused)
        with self.assertRaises(jobwriter.StudyError):
            self.read_job()

    def test_swept_two_solids(self):
        shape = Part.makeCompound([Part.makeBox(10, 4, 40), Part.makeBox(10, 4, 40, App.Vector(30, 0, 0))])
        self.swept_job(shape)
        (entry,) = self.read_job()["swept"]
        self.assertEqual(len(entry["solids"]), 2)
        self.assertEqual(len({s["profile"] for s in entry["solids"]}), 2)

    def test_swept_helix_goes_to_the_job(self):
        self.swept_job(helix_pipe(10, 15, 1.2, ("circle", 0.45)))
        (piece,) = self.read_job()["swept"][0]["solids"][0]["pieces"]
        self.assertAlmostEqual(piece["angle"], 540, places=4)
        self.assertAlmostEqual(piece["advance"], 15, places=5)
        self.assertAlmostEqual(abs(piece["axis"][2]), 1, places=6)

    def test_swept_chain_goes_to_the_job(self):
        path = Part.Wire(
            [
                Part.makeLine(App.Vector(0, 0, 0), App.Vector(30, 0, 0)),
                Part.Edge(
                    Part.ArcOfCircle(Part.Circle(App.Vector(30, 20, 0), App.Vector(0, 0, 1), 20), -math.pi / 2, 0)
                ),
                Part.makeLine(App.Vector(50, 20, 0), App.Vector(50, 50, 0)),
            ]
        )
        profile = Part.makePolygon([App.Vector(0, y, z) for y, z in ((-5, -2), (5, -2), (5, 2), (-5, 2), (-5, -2))])
        bar, item = self.swept_job(path.makePipeShell([profile], True, True))
        start = next(k for k, f in enumerate(bar.Shape.Faces, 1) if abs(f.CenterOfMass.x) < 1e-9)
        item.StartFace = [(bar, (f"Face{start}",))]
        first, arc, last = self.read_job()["swept"][0]["solids"][0]["pieces"]
        self.assertEqual((first["angle"], arc["advance"], last["angle"]), (0, 0, 0))
        self.assertAlmostEqual(arc["angle"], 90, places=6)
        # the profile's centre, moved by each piece: piece 2 turns it from where piece 1 ended, piece 3 starts there
        c = App.Vector(*first["origin"]) + App.Vector(*first["axis"]) * first["advance"]
        o, d = App.Vector(*arc["origin"]), App.Vector(*arc["axis"])
        self.assertLess(abs(d.dot(c - o)), 1e-6)
        self.assertAlmostEqual((c - o).Length, 20, places=6)
        c = o + App.Rotation(d, arc["angle"]).multVec(c - o)
        self.assertLess((App.Vector(*last["origin"]) - c).Length, 1e-6)
        c += App.Vector(*last["axis"]) * last["advance"]
        self.assertLess((c - App.Vector(50, 50, 0)).Length, 1e-6)

    def test_swept_racetrack_goes_to_the_job(self):
        _, item = self.swept_job(racetrack())
        objects.make_air_region(self.study)
        self.assertFalse(self.swept_texts(item))
        (solid,) = self.read_job()["swept"][0]["solids"]
        self.assertIs(solid["closed"], True)
        self.assertEqual([round(p["angle"], 6) for p in solid["pieces"]], [0, 180, 0, 180])
        face = Part.read(os.path.join(jobwriter.scratch_folder(self.study), solid["profile"]))
        self.assertAlmostEqual(face.Area, 8)

    def test_swept_rebuilt_strand_exports_the_rebuilt_solid(self):
        strand = helix_pipe(10, 15, 1.2, ("circle", 0.45), frenet=False)
        self.assertTrue(sweeps.recognise(strand).rebuild)
        self.swept_job(strand)
        job = self.read_job()
        vol = Part.read(os.path.join(jobwriter.scratch_folder(self.study), job["volumes"][0]["file"]))
        (solid,) = vol.Solids
        sweep = sweeps.recognise(solid)
        self.assertIsInstance(sweep, sweeps.Sweep)
        self.assertFalse(sweep.rebuild)  # its seam follows the screw
        self.assertAlmostEqual(sweep.pieces[0].angle, 540, places=3)
        self.assertLess(abs(solid.Volume - strand.Volume), 1e-6 * strand.Volume)

    def test_swept_job_recognises_and_rebuilds_once(self):
        # validation's check and the job it then writes share one recognition and one rebuild of the body
        sweeps._recent.clear()  # another test may have recognised the same strand
        self.swept_job(helix_pipe(10, 15, 1.2, ("circle", 0.45), frenet=False))
        with (
            mock.patch.object(sweeps, "_recognise", wraps=sweeps._recognise) as recognise,
            mock.patch.object(sweeps, "_rebuilt", wraps=sweeps._rebuilt) as rebuilt,
        ):
            self.read_job()
        self.assertEqual((recognise.call_count, rebuilt.call_count), (1, 1))
        self.assertIsNone(sweeps.memo)  # kept only while write_job writes the job
        with mock.patch.object(sweeps, "_recognise", wraps=sweeps._recognise) as recognise:
            self.read_job()
        self.assertEqual(recognise.call_count, 0)  # a new job of the unchanged body reuses its recognition
        sweeps._recent.clear()
        with mock.patch.object(sweeps, "_recognise", wraps=sweeps._recognise) as recognise:
            self.read_job()
        self.assertEqual(recognise.call_count, 1)  # without it, recognised anew

    def rebuilt_strand_with_excitation(self):
        """A Standard-mode strand (its seam twists: rebuilt) with an excitation on the original body's far end face.
        Returns the body and that face."""
        bar, item = self.swept_job(helix_pipe(10, 15, 1.2, ("circle", 0.45), frenet=False))
        k, end = max(
            ((k, f) for k, f in enumerate(bar.Shape.Faces, 1) if f.Surface.TypeId == "Part::GeomPlane"),
            key=lambda kf: kf[1].CenterOfMass.z,
        )
        objects.make_excitation(self.study, "In", [(bar, f"Face{k}")])
        return bar, item, end

    def test_swept_rebuilt_strand_exports_faces_of_the_rebuild(self):
        _, _, end = self.rebuilt_strand_with_excitation()
        job = self.read_job()
        folder = jobwriter.scratch_folder(self.study)
        (solid,) = Part.read(os.path.join(folder, job["volumes"][0]["file"])).Solids
        (face,) = Part.read(os.path.join(folder, job["surfaces"][0]["files"][0])).Faces
        rebuilt = min(solid.Faces, key=lambda f: f.CenterOfMass.distanceToPoint(end.CenterOfMass))
        # the seam vertex: the rebuild's follows the screw, the original's is 0.55 mm away (its seam twists)
        (vertex,) = face.Vertexes
        self.assertLess(vertex.Point.distanceToPoint(rebuilt.Vertexes[0].Point), 1e-9)
        self.assertGreater(vertex.Point.distanceToPoint(end.Vertexes[0].Point), 0.1)

    def test_swept_rebuilt_strand_excitation(self):
        bar, item, end = self.rebuilt_strand_with_excitation()
        self.study.MeshSizesGroup.DefaultMeshSize = 0.6
        item.PathSize, item.SectionSize = 0.4, 0.2  # as the mesher's strand test, which gmsh meets every time
        air = objects.make_air_region(self.study)
        air.SizeMode = "Manual"
        air.Center, air.Length, air.Width, air.Height = App.Vector(0, 0, 7.5), 6, 6, 25
        self.doc.recompute()
        path = jobwriter.write_job(self.study)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        smat_id = self.read_job()["surfaces"][0]["smat_id"]
        gmsh.initialize()
        self.addCleanup(gmsh.finalize)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(jobwriter.mesh_file(self.study))
        tags, xyz = gmsh.model.mesh.getNodesForPhysicalGroup(2, smat_id)
        self.assertGreater(len(tags), 10)
        normal = end.normalAt(*end.Surface.parameter(end.CenterOfMass))
        for k in range(0, len(xyz), 3):  # on the strand's end face: its plane, within its circle
            p = App.Vector(*xyz[k : k + 3])
            self.assertLess(abs((p - end.CenterOfMass).dot(normal)), 1e-4)
            self.assertLess((p - end.CenterOfMass).Length, 0.45 + 1e-4)

    def test_standard_coil_with_leads_rebuilt(self):
        # a Standard-mode round coil of 2 turns (its seam twists) with a straight lead 5 long piped on at each end
        coil = helix_pipe(10, 20, 1.2, ("circle", 0.45), frenet=False)
        start, end = sorted(
            (f for f in coil.Faces if isinstance(f.Surface, Part.Plane)), key=lambda f: f.CenterOfMass.z
        )
        tangent = App.Vector(0, 1.2, 10 / (2 * math.pi)).normalize()
        (shape,) = coil.fuse([start.extrude(tangent * -5), end.extrude(tangent * 5)]).Solids
        sweep = sweeps.recognise(shape)
        self.assertTrue(sweep.rebuild)
        self.assertEqual([round(p.angle, 3) for p in sweep.pieces], [0, 720, 0])
        bar, item = self.swept_job(shape)
        k, lead = max(
            ((k, f) for k, f in enumerate(bar.Shape.Faces, 1) if isinstance(f.Surface, Part.Plane)),
            key=lambda kf: kf[1].CenterOfMass.z,
        )
        objects.make_excitation(self.study, "In", [(bar, f"Face{k}")])
        self.study.MeshSizesGroup.DefaultMeshSize = 0.6
        item.PathSize, item.SectionSize = 0.4, 0.2  # as the rebuilt strand
        air = objects.make_air_region(self.study)
        air.SizeMode = "Manual"
        air.Center, air.Length, air.Width, air.Height = App.Vector(0, 0, 10), 8, 12, 40
        self.doc.recompute()
        self.assertEqual(len(self.read_job()["swept"][0]["solids"][0]["pieces"]), 3)
        path = jobwriter.write_job(self.study)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        smat_id = self.read_job()["surfaces"][0]["smat_id"]
        gmsh.initialize()
        self.addCleanup(gmsh.finalize)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(jobwriter.mesh_file(self.study))
        tags, xyz = gmsh.model.mesh.getNodesForPhysicalGroup(2, smat_id)
        self.assertGreater(len(tags), 10)
        for k in range(0, len(xyz), 3):  # on the lead's end face: its plane, within its circle
            p = App.Vector(*xyz[k : k + 3])
            self.assertLess(abs((p - lead.CenterOfMass).dot(tangent)), 1e-4)
            self.assertLess((p - lead.CenterOfMass).Length, 0.45 + 1e-4)

    def test_2d_job_gets_recombine_and_meshes_quads_only_there(self):
        a, b = self.face("A"), self.face("B")
        b.Placement.Base = App.Vector(10, 0, 0)
        study = self.make_2d_study(a, b)
        study.MeshSizesGroup.RecombinationAlgorithm = "Blossom full-quad"
        objects.make_recombine(study, [a])
        path = jobwriter.write_job(study)
        r = subprocess.run([sys.executable, MESHER2D, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Recombined      A", r.stdout)
        self.assertEqual(
            msh_element_types(os.path.join(self.tmp.name, "pre_geom2D.msh"), 2), {2, 3}, "triangles and quads"
        )

    def three_blocks(self):
        """Two squares and a pentagon in a row, fused so they share the edges x = 10 and x = 20."""
        pts = [(20, 0), (30, 0), (30, 10), (25, 13), (20, 10)]
        pentagon = Part.Face(Part.makePolygon([App.Vector(x, y, 0) for x, y in pts + pts[:1]]))
        parts = [Part.makePlane(10, 10, App.Vector(10, 0, 0)), pentagon]
        obj = self.doc.addObject("Part::Feature", "Core")
        obj.Shape = Part.makePlane(10, 10).generalFuse(parts)[0]
        return obj

    def vertex_at(self, body, x, y):
        for i, v in enumerate(body.Shape.Vertexes, 1):
            if abs(v.Point.x - x) < 1e-6 and abs(v.Point.y - y) < 1e-6:
                return f"Vertex{i}"
        raise AssertionError(f"no vertex at {(x, y)}")

    def nearest_face(self, body, x, y):
        faces = body.Shape.Faces
        best = min(range(len(faces)), key=lambda i: faces[i].CenterOfMass.distanceToPoint(App.Vector(x, y, 0)))
        return f"Face{best + 1}"

    def run_mesher2d(self, study):
        r = subprocess.run(
            [sys.executable, MESHER2D, jobwriter.write_job(study)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r, os.path.join(self.tmp.name, "pre_geom2D.msh")

    def faces_of_msh(self, msh):
        """{centre x (5, 15 or 25) of a face entity: [(element type, signed area of its corner nodes), ...]}"""
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(msh)
            xy = {}
            for tag in gmsh.model.mesh.getNodes()[0]:
                xy[int(tag)] = gmsh.model.mesh.getNode(int(tag))[0][:2]
            out = {}
            for _, ent in gmsh.model.getEntities(2):
                types, _, nodes = gmsh.model.mesh.getElements(2, ent)
                elements, xs = [], []
                for t, ns in zip(types, nodes):
                    k = 3 if t == 2 else 4
                    for j in range(0, len(ns), k):
                        pts = [xy[int(n)] for n in ns[j : j + k]]
                        area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1])) / 2
                        elements.append((int(t), area))
                        xs += [p[0] for p in pts]
                out[round((sum(xs) / len(xs) - 5) / 10) * 10 + 5] = elements  # the block: 5, 15 or 25
            return out
        finally:
            gmsh.finalize()

    def assert_no_inverted(self, msh):
        for x, elements in self.faces_of_msh(msh).items():
            areas = [a for _, a in elements]
            self.assertTrue(all(abs(a) > 1e-9 for a in areas), f"degenerate element near x = {x}")
            self.assertTrue(all(a > 0 for a in areas) or all(a < 0 for a in areas), f"inverted element near x = {x}")

    def test_all_blocks_structured_with_corners_on_the_pentagon(self):  # A1
        core = self.three_blocks()
        study = self.make_2d_study(core)
        corners = [self.vertex_at(core, x, y) for x, y in ((20, 0), (30, 0), (30, 10), (20, 10))]
        objects.make_transfinite_body(study, [core], [(core, v) for v in corners])
        edges = self.all_edges(core)
        roof = [e for e in edges if core.Shape.getElement(e[1]).BoundBox.YMax > 10.5]
        self.assertEqual(len(roof), 2)
        objects.make_transfinite_edges(study, 2, roof)
        objects.make_transfinite_edges(study, 4, [e for e in edges if e not in roof])
        objects.make_recombine(study, [core])
        r, msh = self.run_mesher2d(study)
        self.assertIn("Structured      Core", r.stdout)
        self.assertEqual(msh_element_types(msh, 2), {3}, "only quadrangles")
        self.assertEqual(sorted(self.faces_of_msh(msh)), [5, 15, 25])
        self.assert_no_inverted(msh)

    def test_only_the_middle_block_structured(self):  # A2
        core = self.three_blocks()
        study = self.make_2d_study(core)
        middle = self.nearest_face(core, 15, 5)
        objects.make_transfinite_body(study, []).References = [(core, middle)]
        objects.make_transfinite_edges(study, 4, self.face_edges(core, middle))
        objects.make_recombine(study, []).References = [(core, middle)]
        r, msh = self.run_mesher2d(study)
        self.assertIn(f"Structured      Core {middle}", r.stdout)
        faces = self.faces_of_msh(msh)
        self.assertEqual(sorted(faces), [5, 15, 25])
        self.assertEqual({t for t, _ in faces[15]}, {3}, "middle block: quadrangles only")
        self.assertEqual({t for t, _ in faces[5]}, {2}, "left block: triangles only")
        self.assertEqual({t for t, _ in faces[25]}, {2}, "pentagon: triangles only")
        self.assert_no_inverted(msh)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(msh)
            tags, coords, _ = gmsh.model.mesh.getNodes()
            for x in (10, 20):
                on_line = [int(t) for t, c in zip(tags, zip(coords[0::3], coords[1::3])) if abs(c[0] - x) < 1e-6]
                self.assertEqual(len(on_line), 5, f"x = {x}")
        finally:
            gmsh.finalize()

    def test_recombine_on_one_face_only(self):  # A3
        core = self.three_blocks()
        study = self.make_2d_study(core)
        objects.make_recombine(study, []).References = [(core, self.nearest_face(core, 15, 5))]
        r, msh = self.run_mesher2d(study)
        faces = self.faces_of_msh(msh)
        self.assertIn(3, {t for t, _ in faces[15]}, "middle block has quadrangles")
        self.assertEqual({t for t, _ in faces[5]}, {2})
        self.assertEqual({t for t, _ in faces[25]}, {2})

    def test_uniform_items_on_a_shared_edge_ignore_their_bump_coefficient(self):
        a, b = self.face("A"), self.face("B")
        b.Placement.Base = App.Vector(10, 0, 0)  # touches A along x = 10
        study = self.make_2d_study(a, b)
        objects.make_transfinite_body(study, [a, b])
        objects.make_transfinite_edges(study, 4, self.all_edges(a), "Uniform", 0.5)
        objects.make_transfinite_edges(study, 4, self.all_edges(b), "Uniform", 0.3)  # e.g. Bump tried, then undone
        path = jobwriter.write_job(study)
        with open(path, encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertEqual([e["coef"] for e in job["transfinite"]["edges"]], [1.0, 1.0])
        r = subprocess.run([sys.executable, MESHER2D, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_written_job_meshes(self):
        a, b = self.box("A"), self.box("B", 10)
        objects.make_excitation(self.study, "T", [(a, "Face1")])  # x = 0 face
        objects.make_mesh_size(self.study, 1.0, [(a, "Face1"), (a, "Edge1"), (b, "Vertex8")])
        settings = self.study.MeshSizesGroup
        settings.DefaultMeshSize = 4.0
        settings.VolumeAlgorithm = "HXT"
        settings.SizeFactor = 0.8
        path = jobwriter.write_job(self.study)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "pre_geom.msh")))
        self.assertTrue(os.path.isfile(self.scratch("mesh.vtk")))
        self.assertTrue(os.path.isfile(self.scratch("job.json")))

    # --- Study setup --------------------------------------------------------

    def face(self, name, z=0.0):
        obj = self.doc.addObject("Part::Feature", name)
        obj.Shape = Part.makePlane(10, 10)
        obj.Placement.Base = App.Vector(0, 0, z)
        return obj

    def test_nested_sources_use_body_tip_and_final_boolean_result(self):
        root = self.doc.addObject("App::DocumentObjectGroup", "Geometry")
        part = self.doc.addObject("App::Part", "Part")
        root.addObject(part)
        body = self.doc.addObject("PartDesign::Body", "Body")
        body.newObject("PartDesign::AdditiveBox", "Feature")
        part.addObject(body)
        a, tool = self.box("A", 20), self.box("Tool", 25)
        cut = self.doc.addObject("Part::Cut", "Cut")
        cut.Base, cut.Tool = a, tool
        for obj in (a, tool, cut):
            root.addObject(obj)
        self.doc.recompute()
        body.Visibility = False  # hidden final geometry must still be included
        found, errors = geometry.collect([root, part, body], "3D")
        self.assertEqual([obj.Name for obj in found], [body.Name, cut.Name], "a Cut's tool is not meshed")
        self.assertEqual(errors, [])

    def test_planar_sources_are_checked_in_global_coordinates(self):
        a, b = self.face("A"), self.face("B", 5)  # b is lifted to z = 5
        part = self.doc.addObject("App::Part", "Part")
        part.addObject(a)
        part.Placement.Base = App.Vector(0, 0, 5)  # and so is a, by its Part
        self.doc.recompute()
        for lifted in (a, b):
            found, errors = geometry.collect([lifted], "2D")
            self.assertEqual(found, [])
            self.assertIn("XY plane", errors[0])
            self.assertIn(lifted.Label, errors[0])
        part.Placement = App.Placement()
        self.doc.recompute()
        self.assertEqual(geometry.collect([a], "2D"), ([a], []))
        self.assertIn("at least one solid", geometry.collect([b], "3D")[1][0])
        self.assertIn("without solids", geometry.collect([self.box("Solid")], "2D")[1][0])

    def sketched_face_aligned_to(self, other):
        """A Part::Face of a sketch that uses other's Edge1 as external geometry: a reference, not an input."""
        sketch = self.doc.addObject("Sketcher::SketchObject", "Sketch")
        sketch.addExternal(other.Name, "Edge1")
        sketch.addGeometry(
            [
                Part.LineSegment(App.Vector(0, 0, 0), App.Vector(10, 0, 0)),
                Part.LineSegment(App.Vector(10, 0, 0), App.Vector(10, -10, 0)),
                Part.LineSegment(App.Vector(10, -10, 0), App.Vector(0, -10, 0)),
                Part.LineSegment(App.Vector(0, -10, 0), App.Vector(0, 0, 0)),
            ]
        )
        face = self.doc.addObject("Part::Face", "Aligned")
        face.Sources = [sketch]
        self.doc.recompute()
        self.assertIn(other, face.OutListRecursive)  # the reference FreeCAD records
        return face

    def test_body_a_sketch_only_references_stays_a_body(self):
        coil = self.face("Coil")
        aligned = self.sketched_face_aligned_to(coil)
        self.assertEqual(geometry.collect([aligned, coil], "2D"), ([aligned, coil], []))

    def air_cut_by(self, tool):
        """An air box around the coil at x = 10 with tool cut out of it."""
        box = self.box("AirBox", 0, 30)
        cut = self.doc.addObject("Part::Cut", "Air")
        cut.Base, cut.Tool = box, tool
        self.doc.recompute()
        return box, cut

    def test_the_tool_of_a_cut_is_not_meshed(self):
        coil = self.box("Coil", 10)
        box, air = self.air_cut_by(coil)
        self.assertEqual(geometry.collect([air, coil], "3D"), ([air], []))
        self.assertEqual(geometry.collect([air, box], "3D"), ([air], []), "the base is inside the result")
        self.assertEqual(geometry.tree(self.doc, "3D"), [(air, None)])

    def test_a_link_to_the_tool_of_a_cut_keeps_the_tool_a_body(self):
        coil = self.box("Coil", 10)
        link = self.doc.addObject("App::Link", "CoilLink")
        link.LinkedObject = coil
        _, air = self.air_cut_by(link)
        self.assertEqual(geometry.collect([air, coil], "3D"), ([air, coil], []))

    def coil_link(self):
        coil = self.box("Coil", 10)
        self.air_cut_by(coil)
        link = self.doc.addObject("App::Link", "CoilLink")
        link.LinkedObject = coil
        link.LinkTransform = True  # the link composes with Coil's own placement, so it stays where Coil is
        self.doc.recompute()
        return link

    def test_a_link_takes_a_material_and_a_face_size(self):
        link = self.coil_link()
        self.assign([link])
        objects.make_mesh_size(self.study, 1.0, [(link, "Face1")])
        volumes, _, elements = jobwriter.check(self.study)
        self.assertIn(link, [b for b, _ in volumes])
        self.assertEqual([(b, subs) for _, b, subs in elements], [(link, ["Face1"])])
        self.assertIs(objects.pick_body(link), link)

    def test_a_missing_face_on_a_link_is_reported(self):
        link = self.coil_link()
        self.assign([link])
        objects.make_mesh_size(self.study, 1.0, [(link, "Face99")])
        self.assertStudyError("body CoilLink has no Face99. Reselect it.")

    def test_a_link_is_written_where_it_is_displayed(self):
        link = self.coil_link()
        self.assign([link])
        jobwriter.write_job(self.study)
        found = []
        for name in os.listdir(self.scratch("geometry")):
            shape = Part.Shape()
            shape.read(self.scratch("geometry", name))
            found.append(shape.BoundBox.XMin)
        self.assertIn(10, [round(x, 6) for x in found])
        self.assertAlmostEqual(geometry.global_shape(link).BoundBox.XMin, geometry.body_shape(link).BoundBox.XMin)

    def test_the_global_shape_of_a_link_in_a_part_is_its_body_shape_moved_by_the_part(self):
        link = self.coil_link()
        part = self.doc.addObject("App::Part", "Part")
        part.Placement.Base = App.Vector(100, 0, 0)
        part.addObject(link)
        self.doc.recompute()
        self.assertAlmostEqual(geometry.global_shape(link).BoundBox.XMin, geometry.body_shape(link).BoundBox.XMin + 100)

    def test_a_body_only_an_edge_or_an_expression_refers_to_stays_a_body(self):
        coil = self.box("Coil", 10)
        ruled = self.doc.addObject("Part::RuledSurface", "Ruled")
        ruled.Curve1, ruled.Curve2 = (coil, ["Edge1"]), (coil, ["Edge3"])
        sized = self.box("Sized", 50)
        sized.setExpression("Length", "Coil.Length * 2")
        self.doc.recompute()
        self.assertNotIn(coil.Name, geometry.inputs(ruled))
        self.assertNotIn(coil.Name, geometry.inputs(sized))
        self.assertEqual(geometry.collect([sized, coil], "3D"), ([sized, coil], []))

    def test_the_source_of_a_mirror_stays_a_body(self):
        coil = self.box("Coil", 10)
        mirror = self.doc.addObject("Part::Mirroring", "Mirror")
        mirror.Source, mirror.Normal = coil, App.Vector(1, 0, 0)
        self.doc.recompute()
        self.assertEqual(geometry.collect([coil, mirror], "3D"), ([coil, mirror], []))

    def test_2d_faces_may_be_in_the_zx_plane_but_not_in_both(self):
        xy, zx = self.face("XY"), self.face("ZX")
        zx.Placement = App.Placement(
            App.Vector(0, 0, 0), App.Rotation(App.Vector(1, 0, 0), 90)
        )  # (x, y, 0) -> (x, 0, y)
        self.doc.recompute()
        self.assertEqual(geometry.collect([zx], "2D"), ([zx], []))
        found, errors = geometry.collect([xy, zx], "2D")
        self.assertEqual(found, [xy])
        self.assertIn("share one plane", errors[0])

    def test_an_excluded_group_follows_rename_addition_and_deletion(self):
        source = self.doc.addObject("App::DocumentObjectGroup", "Geometry")
        a = self.box("A")
        source.addObject(a)
        self.exclude(source)
        source.Label = "Renamed"
        b = self.box("B", 10)
        source.addObject(b)
        self.doc.recompute()
        self.assertEqual(geometry.study_geometry(self.study), ([], []))
        self.doc.removeObject(source.Name)  # its bodies stay, and are meshed again
        self.assertEqual(geometry.study_geometry(self.study), ([a, b], []))
        self.assertEqual(self.study.Excluded, [])

    def test_geometry_tree_shows_containers_and_meshable_bodies(self):
        part = self.doc.addObject("App::Part", "Stator")
        a, b, c = self.box("A"), self.box("B", 20), self.box("C", 40)
        cut = self.doc.addObject("Part::Cut", "Cut")
        cut.Base, cut.Tool = b, c
        part.addObject(a)
        self.doc.addObject("App::DocumentObjectGroup", "Empty")
        flat = self.face("Flat")
        self.doc.recompute()
        self.assertEqual(geometry.tree(self.doc, "3D"), [(part, [(a, None)]), (cut, None)])
        self.assertEqual(geometry.tree(self.doc, "2D"), [(flat, None)])

    # --- the whole document is the Study's geometry ---------------------------

    def test_every_body_is_meshed_and_one_drawn_later_too(self):
        a, b = self.box("A"), self.box("B", 20)
        self.assertEqual(objects.study_bodies(self.study), [a, b])
        c = self.box("C", 40)
        self.assertEqual(objects.study_bodies(self.study), [a, b, c])

    def test_a_hidden_body_is_meshed(self):
        a = self.box("A")
        a.Visibility = False
        self.assertEqual(objects.study_bodies(self.study), [a])

    def test_an_excluded_part_keeps_out_a_body_added_later(self):
        part = self.doc.addObject("App::Part", "Helpers")
        part.addObject(self.box("H1"))
        keep = self.box("Keep", 40)
        self.exclude(part)
        part.addObject(self.box("H2", 20))
        self.assertEqual(objects.study_bodies(self.study), [keep])

    def test_an_excluded_body_stays_listed_once(self):
        a, b = self.box("A"), self.box("B", 20)
        self.exclude(b, b)
        self.assertEqual((self.study.Excluded, objects.study_bodies(self.study)), ([b], [a]))
        self.assertTrue(geometry.is_excluded(self.study, b) and not geometry.is_excluded(self.study, a))

    def test_objects_that_are_not_bodies_are_ignored(self):
        self.assign([self.box("A")])
        self.doc.addObject("Spreadsheet::Sheet", "Sheet")
        self.doc.addObject("Sketcher::SketchObject", "Sketch")
        self.doc.addObject("Fem::FemMeshObject", "Mesh")
        import Draft

        Draft.make_linear_dimension(App.Vector(0, 0, 0), App.Vector(10, 0, 0), App.Vector(5, -5, 0))
        self.doc.recompute()
        self.assertEqual(validation.errors(validation.validate(self.study)), [])
        self.assertEqual([b.Name for b in objects.study_bodies(self.study)], ["A"])

    def test_a_2d_study_ignores_solids(self):
        doc = App.newDocument("Flat")
        self.addCleanup(App.closeDocument, doc.Name)
        flat = objects.make_study(doc, "2D")
        doc.addObject("Part::Box", "Solid")
        face = doc.addObject("Part::Feature", "Face")
        face.Shape = Part.makePlane(10, 10)  # in z = 0
        doc.recompute()
        self.assertEqual(objects.study_bodies(flat), [face])
        a = self.box("A")
        self.face("Sheet", 20)
        self.doc.recompute()
        self.assertEqual(objects.study_bodies(self.study), [a], "a 3D Study ignores a face")

    def test_a_second_study_is_refused(self):
        objects.make_study(self.doc, "2D", "Other")
        texts = [p.text for p in validation.errors(validation.validate(self.study))]
        self.assertIn(f"This document has two Studies, {self.study.Label} and Other: delete one.", texts)

    def test_three_studies_are_refused(self):
        objects.make_study(self.doc, "2D", "Other")
        objects.make_study(self.doc, "3D", "Third")
        texts = [p.text for p in validation.errors(validation.validate(self.study))]
        self.assertIn(f"This document has 3 Studies, {self.study.Label}, Other and Third: delete all but one.", texts)

    def test_generate_mesh_is_refused_with_two_studies(self):
        self.box("A")
        objects.make_study(self.doc, "2D", "Other")
        with self.assertRaisesRegex(jobwriter.StudyError, "This document has two Studies"):
            jobwriter.check(self.study)

    def test_a_container_with_study_objects_is_not_a_geometry_source(self):
        group = self.doc.addObject("App::DocumentObjectGroup", "Everything")
        group.addObject(self.study)
        self.assertTrue(geometry.is_container(group))
        self.assertFalse(geometry.is_source(group))
        self.assertFalse(geometry.is_source(self.study.MaterialsGroup))

    def test_sliding_without_interfaces_cannot_change_ids_or_write_files(self):
        self.box("A")
        self.study.Movement = "Sliding motion"
        self.assertEqual(geometry.export_unavailable(self.study), "")
        with self.assertRaisesRegex(jobwriter.StudyError, "Sliding motion needs an Air Region"):
            jobwriter.write_job(self.study)
        self.assertEqual(self.study.MatIds, {})
        self.assertFalse(os.path.exists(self.scratch("job.json")))

    def test_sliding_motion_is_no_longer_refused_as_a_later_phase(self):
        study = self.replace_study()
        self.assertEqual(geometry.export_unavailable(study), "")
        study.Movement = "Sliding motion"
        self.assertEqual(geometry.export_unavailable(study), "")
        texts = [p.text for p in validation.validate(study)]
        self.assertNotIn("later phase", " ".join(texts))
        self.assertIn("Sliding motion needs an Air Region and at least one Sliding Interface.", texts)

    def test_study_requires_a_body_even_when_materials_exist(self):
        a = self.box("A")
        objects.assign(self.study, [a], self.steel(), 0)
        self.exclude(a)
        with self.assertRaisesRegex(jobwriter.StudyError, "No body to mesh"):
            jobwriter.check(self.study)

    def test_selected_geometry_controls_export_and_filters_other_assignments(self):
        a, b, outside = self.box("A"), self.box("B", 10), self.box("Outside", 20)
        source = self.doc.addObject("App::Part", "Stator")
        source.addObject(b)
        source.addObject(a)
        self.exclude(outside)
        # Invalid assignments on a body the Study does not mesh must not affect its mesh.
        objects.make_excitation(self.study, "Terminal", [(outside, "Face60"), (b, "Face1")])
        objects.make_mesh_size(self.study, 0.5, [(outside, "Face60"), (a, "Face1")])
        objects.make_mesh_size(self.study, 0.0, [(outside, "")])
        path = jobwriter.write_job(self.study)
        with open(path, encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertEqual([v["name"] for v in job["volumes"]], ["B", "A"])
        self.assertEqual([s["name"] for s in job["surfaces"]], ["Terminal_B"])
        self.assertEqual(len(job["sizes"]), 1)
        self.assertEqual(self.study.MatIds, {"B": "1", "A": "2"})
        self.assertEqual(self.study.SmatIds, {"Excitation|B": "1001"})
        result = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(os.path.isfile(self.scratch("mesh.vtk")))
        with open(os.path.join(self.tmp.name, "pre_geom.msh"), encoding="utf-8") as fh:
            physical_names = fh.read().split("$PhysicalNames\n", 1)[1].split("$EndPhysicalNames", 1)[0]
        self.assertIn('3 1 "B"', physical_names)
        self.assertIn('3 2 "A"', physical_names)
        self.assertNotIn("Copper", physical_names)

    def make_2d_study(self, *faces):
        """A 2D Study in place of the 3D one; faces: the document's faces, all meshed."""
        study = self.replace_study()
        study.MeshSizesGroup.DefaultMeshSize = 5
        return study

    def test_2d_study_writes_a_2d_job_and_meshes_it(self):
        a, b = self.face("A"), self.face("B")
        b.Placement.Base = App.Vector(10, 0, 0)  # touches A along x = 10
        study = self.make_2d_study(a, b)
        objects.make_mesh_size(study, 1.0, [(a, "Edge1")])
        path = jobwriter.write_job(study)
        with open(path, encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertEqual(job["dimension"], "2D")
        self.assertEqual([(v["mat_id"], v["name"]) for v in job["bodies"]], [(1, "A"), (2, "B")])
        self.assertNotIn("volumes", job)
        self.assertNotIn("surfaces", job)
        self.assertEqual(len(job["sizes"]), 1)
        self.assertNotIn("Mesh.Algorithm3D", job["options"])
        self.assertEqual(job["mesh_file"], os.path.join(self.tmp.name, "pre_geom2D.msh"))
        result = subprocess.run(
            [sys.executable, MESHER2D, path], capture_output=True, encoding="utf-8", errors="replace"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with open(job["mesh_file"], encoding="utf-8") as fh:
            names = fh.read().split("$PhysicalNames\n", 1)[1].split("$EndPhysicalNames", 1)[0]
        self.assertIn('2 1 "A"', names)
        self.assertIn('2 2 "B"', names)

    def test_3d_job_keeps_its_old_shape(self):
        self.box("A")
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertNotIn("dimension", job)
        self.assertEqual([v["name"] for v in job["volumes"]], ["A"])
        self.assertIn("Mesh.Algorithm3D", job["options"])

    def test_2d_study_ignores_excitation_items(self):
        a = self.face("A")
        study = self.make_2d_study(a)
        objects.make_excitation(study, "Terminal", [(a, "Face1")])
        with open(jobwriter.write_job(study), encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertNotIn("surfaces", job)
        self.assertEqual(study.SmatIds, {})

    def test_2d_body_outside_the_planes_is_a_study_error(self):
        study = self.make_2d_study(self.face("Lifted", 5))
        with self.assertRaisesRegex(jobwriter.StudyError, "XY plane"):
            jobwriter.check(study)

    def test_bodies_without_materials_are_meshed_and_listed(self):
        a, b = self.box("A"), self.box("B", 10)
        self.assertEqual(geometry.export_unavailable(self.study), "")
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertEqual([(v["mat_id"], v["name"]) for v in job["volumes"]], [(1, "A"), (2, "B")])
        self.assertEqual(objects.bodies_without_material(self.study), [a, b])
        self.assign([a])
        self.assertEqual(objects.bodies_without_material(self.study), [b])

    def test_ids_follow_live_membership_of_the_study_geometry(self):
        _, b, c = self.box("A"), self.box("B", 10), self.box("C", 20)
        source = self.doc.addObject("App::DocumentObjectGroup", "Helpers")
        source.addObject(c)
        self.exclude(source)
        objects.update_ids(self.study)
        self.assertEqual(self.study.MatIds, {"A": "1", "B": "2"})
        self.assertEqual([r[2] for r in objects.id_rows(self.study)], ["A", "B"])
        source.removeObject(c)
        source.addObject(b)
        objects.update_ids(self.study)
        self.assertEqual(self.study.MatIds, {"A": "1", "C": "3"})

    def sliced_coil(self, name="Coil", two_d=False):
        """An L of three 10 mm cubes (or squares at z = 0), one body: sliced like Part Slice, so the pieces
        share their faces (edges)."""
        if two_d:
            ell = Part.makePlane(20, 10).fuse(Part.makePlane(10, 20)).removeSplitter()
        else:
            ell = Part.makeBox(20, 10, 10).fuse(Part.makeBox(10, 20, 10)).removeSplitter()
        cuts = [
            [(10, -5, -5), (10, 25, -5), (10, 25, 15), (10, -5, 15)],
            [(-5, 10, -5), (25, 10, -5), (25, 10, 15), (-5, 10, 15)],
        ]
        tools = [Part.Face(Part.makePolygon([App.Vector(*p) for p in c + c[:1]])) for c in cuts]
        obj = self.doc.addObject("Part::Feature", name)
        obj.Shape = SplitAPI.slice(ell, tools, "Split")
        self.doc.recompute()
        return obj

    def face_at(self, body, x, y, z=0):
        """Name of the face of body whose center is at (x, y, z)."""
        for i, f in enumerate(body.Shape.Faces, 1):
            if f.CenterOfMass.distanceToPoint(App.Vector(x, y, z)) < 1e-6:
                return f"Face{i}"
        raise AssertionError(f"no face at {(x, y, z)}")

    def run_mesher(self):
        path = jobwriter.write_job(self.study)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), r

    def test_body_of_three_solids_is_one_mat_id(self):
        coil = self.sliced_coil()
        self.assertEqual(len(coil.Shape.Solids), 3)
        self.box("Iron", 40)
        job, r = self.run_mesher()
        self.assertEqual(self.study.MatIds, {"Coil": "1", "Iron": "2"})
        self.assertEqual([v["name"] for v in job["volumes"]], ["Coil", "Iron"])
        self.assertIn("MAT_ID       1  Coil", r.stdout)
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(os.path.join(self.tmp.name, "pre_geom.msh"))
            self.assertEqual(sorted(t for d, t in gmsh.model.getPhysicalGroups() if d == 3), [1, 2])
            self.assertEqual(len(gmsh.model.getEntitiesForPhysicalGroup(3, 1)), 3, "every piece")
        finally:
            gmsh.finalize()

    def test_transfinite_body_of_three_solids_meshes_to_hexahedra(self):
        coil = self.sliced_coil()
        objects.make_transfinite_body(self.study, [coil])
        objects.make_transfinite_edges(self.study, 3, self.all_edges(coil))
        objects.make_recombine(self.study, [coil])
        self.run_mesher()
        msh = os.path.join(self.tmp.name, "pre_geom.msh")
        self.assertEqual(msh_element_types(msh, 3), {5}, "only hexahedra, also on the faces between the pieces")
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(msh)
            hexes = sum(
                len(gmsh.model.mesh.getElements(3, v)[1][0]) for v in gmsh.model.getEntitiesForPhysicalGroup(3, 1)
            )
            self.assertEqual(hexes, 3 * 27)
        finally:
            gmsh.finalize()

    def test_unsliced_piece_of_a_transfinite_body_is_named(self):
        ell = Part.makeBox(20, 10, 10).fuse(Part.makeBox(10, 20, 10)).removeSplitter()
        body = self.doc.addObject("Part::Feature", "Coil")
        body.Shape = ell.generalFuse([Part.makeBox(10, 10, 10, App.Vector(20, 0, 0))])[0]  # 8 faces + 6 faces
        self.doc.recompute()
        objects.make_transfinite_body(self.study, [body])
        objects.make_transfinite_edges(self.study, 3, self.all_edges(body))
        path = jobwriter.write_job(self.study)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("structured body Coil: piece at (", r.stderr)
        self.assertIn("has 8 faces, needs 5 or 6", r.stderr)

    def test_excitation_faces_on_two_pieces_are_one_smat_id(self):
        coil = self.sliced_coil()
        ends = [(coil, self.face_at(coil, 20, 5, 5)), (coil, self.face_at(coil, 5, 20, 5))]
        objects.make_excitation(self.study, "T", ends)
        job, r = self.run_mesher()
        (surface,) = job["surfaces"]
        self.assertEqual((surface["name"], len(surface["files"])), ("T_Coil", 2))
        self.assertEqual(len(self.study.SmatIds), 1)
        self.assertIn("SMAT_ID", r.stdout)

    def test_transfinite_compound_of_touching_solids_is_refused(self):
        coil = self.doc.addObject("Part::Feature", "Coil")
        coil.Shape = Part.makeCompound([Part.makeBox(10, 10, 10), Part.makeBox(10, 10, 10, App.Vector(10, 0, 0))])
        objects.make_transfinite_body(self.study, [coil])
        objects.make_transfinite_edges(self.study, 3, self.all_edges(coil))
        self.assertStudyError("touch without sharing faces. Make it with Part Slice or Boolean Fragments")

    def test_2d_body_of_three_faces_is_one_mat_id_and_meshes_to_quads(self):
        coil = self.sliced_coil(two_d=True)
        self.assertEqual((len(coil.Shape.Faces), len(coil.Shape.Solids)), (3, 0))
        study = self.make_2d_study(coil)
        objects.make_transfinite_body(study, [coil])
        objects.make_transfinite_edges(study, 3, self.all_edges(coil))
        objects.make_recombine(study, [coil])
        path = jobwriter.write_job(study)
        r = subprocess.run([sys.executable, MESHER2D, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(study.MatIds, {"Coil": "1"})
        msh = os.path.join(self.tmp.name, "pre_geom2D.msh")
        self.assertEqual(msh_element_types(msh, 2), {3}, "only quadrangles, also along the edges between the pieces")
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(msh)
            faces = gmsh.model.getEntitiesForPhysicalGroup(2, 1)
            self.assertEqual(len(faces), 3, "every piece")
            self.assertEqual(sum(len(gmsh.model.mesh.getElements(2, f)[1][0]) for f in faces), 3 * 9)
        finally:
            gmsh.finalize()

    def test_2d_unsliced_piece_of_a_transfinite_body_is_named(self):
        ell = Part.makePlane(20, 10).fuse(Part.makePlane(10, 20)).removeSplitter()
        body = self.doc.addObject("Part::Feature", "Coil")
        body.Shape = ell.generalFuse([Part.makePlane(10, 10, App.Vector(20, 0, 0))])[0]  # 6 corners + 4 corners
        self.doc.recompute()
        study = self.make_2d_study(body)
        objects.make_transfinite_body(study, [body])
        objects.make_transfinite_edges(study, 3, self.all_edges(body))
        path = jobwriter.write_job(study)
        r = subprocess.run([sys.executable, MESHER2D, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("structured body Coil: face at (", r.stderr)
        self.assertIn("it needs 3 or 4", r.stderr)

    def test_2d_transfinite_compound_of_touching_faces_is_refused(self):
        coil = self.doc.addObject("Part::Feature", "Coil")
        coil.Shape = Part.makeCompound([Part.makePlane(10, 10), Part.makePlane(10, 10, App.Vector(10, 0, 0))])
        study = self.make_2d_study(coil)
        objects.make_transfinite_body(study, [coil])
        objects.make_transfinite_edges(study, 3, self.all_edges(coil))
        with self.assertRaises(jobwriter.StudyError) as ctx:
            jobwriter.check(study)
        self.assertIn("the faces of Coil touch without sharing edges. Make it with Part Slice", str(ctx.exception))

    # --- Validation -----------------------------------------------------------

    def problems(self, severity=None):
        return [p.text for p in validation.validate(self.study) if severity is None or p.severity == severity]

    def test_refine_near_settings_are_checked(self):
        a = self.box("A")
        item = objects.make_refine_near(self.study, [(a, "Edge1")], 0.0, 1.0, 0.0)
        texts = self.problems()
        for end in ("the fine size must be greater than 0.", "the growth distance must be greater than 0."):
            self.assertIn(f"Refine Near {item.Label}: {end}", texts)
        item.FineSize, item.CoarseSize, item.GrowthDistance, item.FineDistance = 2.0, 1.0, 5.0, 0.0
        self.assertIn(
            f"Refine Near {item.Label}: the coarse size must not be smaller than the fine size.", self.problems()
        )

    def test_air_grading_settings_are_checked(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        item = objects.make_air_grading(self.study, [(air, "")], 0.0)
        self.assertIn(f"Air Grading {item.Label}: the growth distance must be greater than 0.", self.problems())
        item.GrowthDistance = 5.0
        self.assertFalse([t for t in self.problems() if t.startswith(f"Air Grading {item.Label}")])

    def test_air_grading_on_a_body_is_refused(self):
        a = self.box("A")
        item = objects.make_air_grading(self.study, [(a, "")], 5.0)
        self.assertIn(
            f"Air Grading {item.Label}: A is not an air. Pick the Air Region (or, in a Study with Symmetric Groups,"
            " a free object that is air).",
            self.problems("error"),
        )

    def test_air_grading_on_an_air_face_is_refused(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        item = objects.make_air_grading(self.study, [(air, "Face1")], 5.0)
        self.assertIn(f"Air Grading {item.Label}: pick the whole air, not {air.Label}.Face1.", self.problems("error"))

    def test_two_air_gradings_on_one_air(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        first = objects.make_air_grading(self.study, [(air, "")], 5.0)
        second = objects.make_air_grading(self.study, [(air, "")], 6.0)
        texts = self.problems("error")
        self.assertIn(
            f"Air Grading {second.Label}: {objects.display_name(air)} already has Air Grading {first.Label}; one per"
            " air.",
            texts,
        )
        self.assertFalse([t for t in texts if t.startswith(f"Air Grading {first.Label}:")])

    def skin_texts(self, item, severity=None):
        return [t for t in self.problems(severity) if t.startswith(f"Skin Layer {item.Label}")]

    def shape_body(self, name, shape):
        body = self.doc.addObject("Part::Feature", name)
        body.Shape = shape
        self.doc.recompute()
        return body

    def disk(self, name, radius):
        return self.shape_body(name, Part.Face(Part.Wire(Part.makeCircle(radius))))

    def test_skin_layer_settings_are_checked(self):
        """The FloatConstraints stop ElementsPerDepth and LayerDepth at 0.01, so only the skin depth can reach 0."""
        a = self.box("A")
        item = objects.make_skin_layer(self.study, [(a, "")], 0.0)
        self.assertIn(f"Skin Layer {item.Label}: the skin depth must be greater than 0.", self.problems("error"))
        item.ElementsPerDepth = 0.0
        self.assertEqual(item.ElementsPerDepth, 0.01)
        item.SkinDepth = 1.0
        self.assertFalse(self.skin_texts(item, "error"))

    def test_skin_layer_growth_ratio_below_1_is_refused(self):
        """FreeCAD does not save a FloatConstraint's limits: a reopened document takes 0.5 until it is restored."""
        item = objects.make_skin_layer(self.study, [(self.box("A"), "")], 1.0)
        item.removeProperty("GrowthRatio")
        item.addProperty("App::PropertyFloatConstraint", "GrowthRatio", "EMSolution", "")
        item.GrowthRatio = 0.5
        self.assertEqual(
            self.skin_texts(item, "error"), [f"Skin Layer {item.Label}: the growth ratio must be at least 1."]
        )
        item.GrowthRatio = 1.0
        self.assertFalse(self.skin_texts(item, "error"))

    def test_skin_layer_on_a_face_is_refused(self):
        a = self.box("A")
        item = objects.make_skin_layer(self.study, [(a, "Face1")])
        self.assertIn(f"Skin Layer {item.Label}: pick whole conductors, not A.Face1.", self.problems("error"))

    def test_skin_layer_on_the_air_is_refused(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        item = objects.make_skin_layer(self.study, [(air, "")])
        self.assertIn(
            f"Skin Layer {item.Label}: Air Region {objects.display_name(air)} cannot have a Skin Layer. Remove it from"
            " the item.",
            self.problems("error"),
        )

    def surface_size_skin(self, size, body_size=4.0, quads=True):
        """A Skin Layer (δ 1, 2/δ, so the first layer is 0.5 mm) on a box of mesh size body_size."""
        a = self.box("A")
        self.study.MeshSizesGroup.DefaultMeshSize = body_size
        item = objects.make_skin_layer(self.study, [(a, "")], 1.0)
        item.ElementsPerDepth = 2.0
        item.QuadLayers = quads
        item.SurfaceSize = size
        return item

    def test_validate_warns_surface_size_below_first_height(self):
        item = self.surface_size_skin(0.2)
        want = (
            f"Skin Layer {item.Label}: the size along the surface (0.2 mm) is smaller than the first layer height"
            " (0.5 mm); the first layer height is used"
        )
        self.assertEqual([t for t in self.skin_texts(item, "warning") if "along the surface" in t], [want])

    def test_validate_warns_surface_size_above_body_size(self):
        item = self.surface_size_skin(6.0)
        want = (
            f"Skin Layer {item.Label}: the size along the surface (6 mm) is larger than the mesh size of A (4 mm);"
            " that size is used"
        )
        self.assertEqual([t for t in self.skin_texts(item, "warning") if "along the surface" in t], [want])

    def test_validate_surface_size_silent(self):
        for size, quads in ((0.0, True), (2.0, True), (6.0, False), (0.5, True)):
            item = self.surface_size_skin(size, quads=quads)
            self.assertFalse([t for t in self.skin_texts(item) if "along the surface" in t], (size, quads))
            self.doc.removeObject(item.Name)

    def test_validate_surface_size_above_body_size_silent_when_recombined(self):
        # a recombined body gets no layers, so the size along the surface is not used there
        item = self.surface_size_skin(6.0)
        (a,) = [b for b, _ in item.References]
        objects.make_recombine(self.study, [a])
        self.assertFalse([t for t in self.skin_texts(item, "warning") if "along the surface" in t])

    def along_skin(self, picks, along=5.0):
        """A Skin Layer (δ 1, 2/δ, quad layers) on picks with a size along the surface along."""
        item = objects.make_skin_layer(self.study, picks, 1.0)
        item.ElementsPerDepth = 2.0
        item.QuadLayers = True
        item.SurfaceSize = along
        return item

    def test_validate_surface_size_above_the_section_size(self):
        bar, swept, start, _, _ = self.section_job()
        swept.SectionSize = 3.0
        item = self.along_skin([(bar, start)])
        want = (
            f"Skin Layer {item.Label}: the size along the surface (5 mm) is larger than the mesh size of"
            f" {objects.display_name(bar)} (3 mm); that size is used"
        )
        self.assertEqual([t for t in self.skin_texts(item, "warning") if "along the surface" in t], [want])

    def test_validate_surface_size_above_a_closed_ring_section_size(self):
        ring, swept = self.swept_job(self.tube())
        swept.SectionSize = 3.0
        item = self.along_skin([(ring, "")])
        want = (
            f"Skin Layer {item.Label}: the size along the surface (5 mm) is larger than the mesh size of"
            f" {objects.display_name(ring)} (3 mm); that size is used"
        )
        self.assertEqual([t for t in self.skin_texts(item, "warning") if "along the surface" in t], [want])

    def test_skin_layer_quads_in_3d_warns(self):
        a = self.box("A")
        item = objects.make_skin_layer(self.study, [(a, "")])
        self.assertFalse(self.skin_texts(item))
        item.QuadLayers = True  # 3D: parallel layers; without an Air Region every face of the box is real (bare)
        self.assertFalse([t for t in self.skin_texts(item) if "2D Studies only" in t])

    def test_skin_layer_filling_the_body_warns(self):
        self.make_2d_study()
        wire = self.disk("Wire", 2)
        item = objects.make_skin_layer(self.study, [(wire, "")])
        self.assertEqual(
            self.skin_texts(item),
            [
                f"Skin Layer {item.Label}: the layer (3 mm) is deeper than half of Wire (about 4 mm thick); the whole"
                " body is skin, so a Mesh Size of 0.5 mm on it does the same."
            ],
        )
        item.LayerDepth = 1.0
        self.assertFalse(self.skin_texts(item))

    def test_skin_layer_quads_on_a_bar_and_on_a_wire(self):
        """The bar gets the quad-layer ring; the wire gets gmsh's layers until its radius is below the layer depth."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(20, 10))
        wire = self.disk("Wire", 5)
        wire.Placement.Base = App.Vector(40, 5, 0)
        objects.make_air_region(self.study, Center=App.Vector(20, 5, 0), Length=100, Width=60)
        self.doc.recompute()
        on_bar = objects.make_skin_layer(self.study, [(bar, "")])
        on_wire = objects.make_skin_layer(self.study, [(wire, "")])
        on_bar.QuadLayers = on_wire.QuadLayers = True
        self.assertFalse(self.skin_texts(on_bar))
        self.assertFalse(self.skin_texts(on_wire))
        on_wire.LayerDepth = 6.0  # the wire's radius 5 is below the layer's 6 mm (and the layer fills the wire)
        self.assertIn(f"Skin Layer {on_wire.Label}: Wire {validation.RING_REASONS['radius']}", self.skin_texts(on_wire))

    def test_skin_layer_quads_on_a_half_wire_not(self):
        self.make_2d_study()
        half = Part.Face(
            Part.Wire(
                [Part.makeCircle(5, App.Vector(), App.Vector(0, 0, 1), 0, 180), Part.makeLine((-5, 0, 0), (5, 0, 0))]
            )
        )
        wire = self.shape_body("Half", half)
        objects.make_air_region(self.study, Center=App.Vector(0, 25, 0), Length=100, Width=50)
        self.doc.recompute()
        item = objects.make_skin_layer(self.study, [(wire, "")])
        item.QuadLayers = True
        self.assertFalse(self.skin_texts(item))

    def test_skin_layer_quads_on_a_bar_beside_another_body(self):
        """Without an Air Region every edge of the bar is surface, as the mesher reads it (bare); with one around both
        bodies too. Either way the bar gets the ring."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(20, 10))
        self.shape_body("Other", Part.makePlane(20, 10, App.Vector(20, 0, 0)))
        item = objects.make_skin_layer(self.study, [(bar, "")])
        item.QuadLayers = True
        self.assertFalse(self.skin_texts(item))
        self.assertTrue(all(real for _, real in self.layer_edges_of(bar)))
        objects.make_air_region(self.study, Center=App.Vector(20, 5, 0), Length=100, Width=60)
        self.doc.recompute()
        self.assertFalse(self.skin_texts(item))
        self.assertTrue(all(real for _, real in self.layer_edges_of(bar)))

    # --- 2D quad-layer ring at corners -------------------------------------------

    def meshed_bodies(self):
        return geometry.study_geometry(self.study)[0] + objects.cell_bodies(self.study)

    def layer_edges_of(self, body):
        return validation.layer_edges(self.study, body, geometry.global_shape(body), self.meshed_bodies())

    def ring_of(self, body, depth=3.0):
        return validation.skin_ring(self.study, body, geometry.global_shape(body), self.meshed_bodies(), depth)

    def quad_skin(self, body):
        """A Skin Layer (δ 1, 3 δ deep, quad layers) on body."""
        item = objects.make_skin_layer(self.study, [(body, "")], 1.0)
        item.QuadLayers = True
        return item

    def polygon(self, name, *points):
        vs = [App.Vector(x, y, 0) for x, y in points]
        return self.shape_body(name, Part.Face(Part.makePolygon(vs + vs[:1])))

    def air_around(self, length=200, width=200):
        objects.make_air_region(self.study, Center=App.Vector(0, 0, 0), Length=length, Width=width)
        self.doc.recompute()

    def test_validate_cornered_bar_gets_no_warning(self):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10))
        self.air_around()
        item = self.quad_skin(bar)
        self.assertFalse(self.skin_texts(item))
        ring, reason, to_3d = self.ring_of(bar)
        self.assertIsNone(reason)
        self.assertEqual(len(ring.pieces), 4)
        self.assertEqual(len(ring.ends), 4)
        inner = sorted({p for seg in ring.inner for p in (seg.start, seg.end)})
        self.assertEqual(len(inner), 4)
        for want, got in zip([(3, 3), (3, 7), (37, 3), (37, 7)], inner):
            self.assertAlmostEqual(math.dist(want, got), 0, places=9)
        self.assertEqual(to_3d((3, 7)), App.Vector(3, 7, 0))

    def test_validate_finer_pick_on_ring_body_warns(self):
        """A Mesh Size or Refine Near finer than the ring's steps along the surface (0.5 mm: the first layer height)
        on the bar's edge or corner: a warning; coarser, or on a body without a ring, none."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10))
        wire = self.disk("Wire", 5)
        wire.Placement.Base = App.Vector(60, 5, 0)
        self.air_around()
        self.quad_skin(bar)
        objects.make_skin_layer(self.study, [(wire, "")], 1.0).QuadLayers = True
        fine = objects.make_mesh_size(self.study, 0.2, [(bar, "Edge1")])
        near = objects.make_refine_near(self.study, [(bar, "Vertex2")], 0.25, 2.0, 5.0)
        objects.make_mesh_size(self.study, 1.0, [(bar, "Edge2")])  # coarser: silent
        objects.make_mesh_size(self.study, 0.2, [(wire, "Edge1")])  # no ring on the wire: silent
        self.doc.recompute()
        texts = [t for t in self.problems("warning") if "quad layers on its surface" in t]
        self.assertEqual(
            texts,
            [
                f"Mesh Size {fine.Label}: Bar has quad layers on its surface; their steps along it (0.5 mm) are used"
                " there, not 0.2 mm.",
                f"Refine Near {near.Label}: Bar has quad layers on its surface; their steps along it (0.5 mm) are used"
                " there, not 0.25 mm.",
            ],
        )

    def body_quads(self, msh, mat_id):
        """(the quads of MAT_ID mat_id in the mesh file msh, the lowest minSICN of its elements, the points of its
        quads)."""
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(msh)
            quads, every, points = 0, [], set()
            for e in gmsh.model.getEntitiesForPhysicalGroup(2, mat_id):
                for t, tags, nodes in zip(*gmsh.model.mesh.getElements(2, e)):
                    every += [int(x) for x in tags]
                    if gmsh.model.mesh.getElementProperties(t)[0].startswith("Quadrilateral"):
                        quads += len(tags)
                        points |= {tuple(round(c, 9) for c in gmsh.model.mesh.getNode(int(n))[0]) for n in nodes}
            return quads, min(gmsh.model.mesh.getElementQualities(every, "minSICN")), points
        finally:
            gmsh.finalize()

    def test_cornered_bar_end_to_end(self):
        """A bar 40 x 10 with the tick on: Validate is silent, the job has its ring, and the mesher makes 4 layers of
        quads 0.5 mm along on all four sides, with no note; with the Air Region and without it (every side surface),
        and in the plane y = 0."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10, App.Vector(-20, -5, 0)))
        air = objects.make_air_region(self.study, Center=App.Vector(0, 0, 0), Length=200, Width=200)
        self.doc.recompute()
        item = self.quad_skin(bar)
        for case in ("air", "no air", "ZX"):
            with self.subTest(case):
                if case == "no air":
                    self.doc.removeObject(air.Name)
                    self.doc.recompute()
                if case == "ZX":
                    zx = self.shape_body("BarZX", Part.makePlane(40, 10, App.Vector(), App.Vector(0, -1, 0)))
                    item.References = [(zx, "")]
                    self.exclude(bar)
                    self.doc.recompute()
                self.assertFalse(self.skin_texts(item))
                self.assertFalse(validation.errors(validation.validate(self.study)))
                (ring,) = self.read_job()["skin"][0]["ring"]
                r, msh = self.run_mesher2d(self.study)
                self.assertNotIn("NOTE", r.stderr)
                quads, worst, points = self.body_quads(msh, ring["mat_id"])
                self.assertEqual(quads, 4 * (80 + 80 + 20 + 20))
                self.assertGreater(worst, 0.15)
                if case != "ZX":  # the layers across the bottom side at x = 0: its surface and 4 steps to the inset
                    across = sorted(p[1] for p in points if p[0] == 0 and p[1] <= -2)
                    self.assertEqual(len(across), 5, across)
                    self.assertEqual((across[0], across[-1]), (-5, -2))

    def test_skin_ring_in_the_zx_plane(self):
        """A 2D Study in the plane y = 0: the ring is in (z, x), and to_3d goes back."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10, App.Vector(), App.Vector(0, -1, 0)))
        self.assertEqual(geometry.plane_of(bar.Shape.Faces[0]), "ZX")
        ring, reason, to_3d = self.ring_of(bar)
        self.assertIsNone(reason)
        self.assertEqual(len(ring.pieces), 4)
        for piece in ring.pieces:
            for corner in piece.corners:
                self.assertLess(bar.Shape.distToShape(Part.Vertex(to_3d(corner)))[0], 1e-9)

    def test_validate_ring_refusals(self):
        self.make_2d_study()
        rounded = [
            Part.makeLine((2, 0, 0), (38, 0, 0)),
            Part.makeCircle(2, App.Vector(38, 2, 0), App.Vector(0, 0, 1), 270, 360),
            Part.makeLine((40, 2, 0), (40, 8, 0)),
            Part.makeCircle(2, App.Vector(38, 8, 0), App.Vector(0, 0, 1), 0, 90),
            Part.makeLine((38, 10, 0), (2, 10, 0)),
            Part.makeCircle(2, App.Vector(2, 8, 0), App.Vector(0, 0, 1), 90, 180),
            Part.makeLine((0, 8, 0), (0, 2, 0)),
            Part.makeCircle(2, App.Vector(2, 2, 0), App.Vector(0, 0, 1), 180, 270),
        ]
        spline = Part.BSplineCurve()
        spline.interpolate([App.Vector(20, 10, 0), App.Vector(10, 13, 0), App.Vector(0, 10, 0)])
        curved = [
            Part.makeLine((0, 0, 0), (20, 0, 0)),
            Part.makeLine((20, 0, 0), (20, 10, 0)),
            spline.toShape(),
            Part.makeLine((0, 10, 0), (0, 0, 0)),
        ]
        slant = math.radians(20)
        cases = {
            "deep": lambda: self.shape_body("Body", Part.makePlane(40, 4)),
            "radius": lambda: self.shape_body("Body", Part.Face(Part.Wire(rounded))),
            "curve": lambda: self.shape_body("Body", Part.Face(Part.Wire(curved))),
            "faces": lambda: self.shape_body(
                "Body", Part.makePlane(20, 10).fuse(Part.makePlane(20, 10, App.Vector(20, 0, 0)))
            ),
            # its right side lies on the Air Region's outline x = 50, and its top meets it at 20 degrees
            "cut": lambda: self.polygon(
                "Body", (0, 0), (50, 0), (50, 10), (50 - 20 * math.sin(slant), 10 + 20 * math.cos(slant))
            ),
        }
        self.air_around(100, 100)
        for reason, make in cases.items():
            with self.subTest(reason):
                body = make()
                item = self.quad_skin(body)
                self.assertEqual(self.ring_of(body)[:2], (None, reason))
                self.assertIn(f"Skin Layer {item.Label}: Body {validation.RING_REASONS[reason]}", self.skin_texts(item))
                self.doc.removeObject(item.Name)
                self.doc.removeObject(body.Name)
                self.doc.recompute()

    def test_validate_sharp_corner_keeps_the_ring(self):
        """A wedge with a corner of 13°: no warning, the ring is in the job, and the mesher makes its quads with none
        turned over and no note."""
        self.make_2d_study()
        body = self.polygon("Body", (0, 0), (40, 0), (40, 40 * math.tan(math.radians(13))))
        self.air_around(100, 100)
        item = self.quad_skin(body)
        self.assertFalse(self.skin_texts(item))
        ring, reason, _ = self.ring_of(body)
        self.assertIsNone(reason)
        self.assertEqual(len(ring.pieces), 3)
        (entry,) = self.read_job()["skin"][0]["ring"]
        r, msh = self.run_mesher2d(self.study)
        self.assertNotIn("NOTE", r.stderr)
        quads, worst, _ = self.body_quads(msh, entry["mat_id"])
        self.assertGreater(quads, 0)
        self.assertGreater(worst, 0)

    def test_validate_ring_refused_on_a_periodic_boundary(self):
        """A bar from the left end of a Box Air Region with a Linear interface to its middle: its left end lies on a
        periodic boundary, and its right end has two corners."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(50, 10, App.Vector(-50, 0, 0)))
        self.air_around(100, 60)
        objects.make_sliding_interface(self.study)
        self.doc.recompute()
        item = self.quad_skin(bar)
        self.assertFalse(self.skin_texts(item))  # no sliding motion: no periodic boundaries
        self.study.Movement = "Sliding motion"
        self.assertEqual(self.ring_of(bar)[:2], (None, "period"))
        self.assertIn(f"Skin Layer {item.Label}: Bar {validation.RING_REASONS['period']}", self.skin_texts(item))

    def ring_mat_ids(self):
        """{body name: MAT_ID} of the bodies whose ring is in the job."""
        job = self.read_job()
        names = {b["mat_id"]: b["name"] for b in job["bodies"]}
        return {names[r["mat_id"]]: r["mat_id"] for s in job["skin"] for r in s.get("ring", [])}

    def test_validate_ring_split_by_another_bodys_corner(self):
        """A block 10 x 8 against the middle of the bar's right side: its corners split that side, so the bar gets no
        ring; the block's own side is whole, so it gets its ring."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10, App.Vector(-20, -5, 0)))
        block = self.shape_body("Block", Part.makePlane(10, 8, App.Vector(20, -4, 0)))
        self.air_around()
        item = objects.make_skin_layer(self.study, [(bar, ""), (block, "")], 1.0)
        item.QuadLayers = True
        self.assertEqual(self.ring_of(bar)[:2], (None, "split"))
        ring, reason, _ = self.ring_of(block)
        self.assertIsNone(reason)
        self.assertEqual(len(ring.pieces), 4)
        self.assertEqual(self.skin_texts(item), [f"Skin Layer {item.Label}: Bar {validation.RING_REASONS['split']}"])
        self.assertEqual(list(self.ring_mat_ids()), ["Block"])

    def test_validate_rings_of_bodies_touching_corner_to_corner(self):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10, App.Vector(-20, -5, 0)))
        block = self.shape_body("Block", Part.makePlane(10, 10, App.Vector(20, 5, 0)))
        self.air_around()
        item = objects.make_skin_layer(self.study, [(bar, ""), (block, "")], 1.0)
        item.QuadLayers = True
        self.assertFalse(self.skin_texts(item))
        self.assertEqual(sorted(self.ring_mat_ids()), ["Bar", "Block"])

    def test_validate_ring_with_a_tiny_edge(self):
        """An edge far below the tolerance in the bar's outline is no curve of its ring (and no crash)."""
        self.make_2d_study()
        vs = [App.Vector(x, y, 0) for x, y in ((-20, -5), (20, -5), (20, 5), (20, 5 + 5e-8), (-20, 5))]
        edges = [Part.LineSegment(vs[k], vs[(k + 1) % 5]).toShape() for k in range(5)]
        bar = self.shape_body("Bar", Part.Face(Part.Wire(edges)))
        self.assertEqual(len(bar.Shape.Edges), 5)
        self.air_around()
        item = self.quad_skin(bar)
        ring, reason, _ = self.ring_of(bar)
        self.assertIsNone(reason)
        self.assertEqual(len(ring.pieces), 4)
        self.assertFalse(self.skin_texts(item))

    def test_validate_ring_only_for_the_first_ticked_layer(self):
        """Of two ticked Skin Layers on a bar 10 thick, one 6 mm deep (too deep for a ring): only the first ticked one
        decides the ring and warns, in either order, as the job writer does."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10, App.Vector(-20, -5, 0)))
        self.air_around()
        refused = f"Bar {validation.RING_REASONS['deep']}"
        for deep_first in (False, True):
            with self.subTest(deep_first=deep_first):
                items = []
                for deep in (deep_first, not deep_first):
                    items.append(self.quad_skin(bar))
                    items[-1].LayerDepth = 6.0 if deep else 3.0
                texts, rings = self.problems(), self.ring_mat_ids()
                deep = (items[0] if deep_first else items[1]).Label
                for x in items:
                    self.doc.removeObject(x.Name)
                self.doc.recompute()
                said = [t for t in texts if t.startswith("Skin Layer ") and t.endswith("graded triangles.")]
                self.assertEqual(said, [f"Skin Layer {deep}: {refused}"] if deep_first else [], texts)
                self.assertEqual(list(rings), [] if deep_first else ["Bar"])

    def test_validate_ring_whose_first_layer_is_higher_than_its_depth(self):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10, App.Vector(-20, -5, 0)))
        self.air_around()
        item = self.quad_skin(bar)
        item.ElementsPerDepth = 0.2  # a first layer of 5 mm in a 3 mm layer
        self.assertEqual(
            validation.skin_ring(self.study, bar, geometry.global_shape(bar), self.meshed_bodies(), 3.0, 5.0)[:2],
            (None, "steps"),
        )
        self.assertIn(f"Skin Layer {item.Label}: Bar {validation.RING_REASONS['steps']}", self.skin_texts(item))
        self.assertEqual(self.ring_mat_ids(), {})

    def test_validate_smooth_body_unchanged(self):
        self.make_2d_study()
        wire = self.disk("Wire", 5)
        self.air_around()
        item = self.quad_skin(wire)
        self.assertEqual(self.ring_of(wire)[:2], (None, None))
        self.assertFalse(self.skin_texts(item))

    def ring_file(self, entry):
        return Part.read(os.path.join(jobwriter.scratch_folder(self.study), entry["file"]))

    def test_skin_job_has_ring_for_a_bar(self):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10, App.Vector(-20, -5, 0)))
        self.air_around()
        self.quad_skin(bar)
        job = self.read_job()
        (skin,) = job["skin"]
        (ring,) = skin["ring"]
        (body,) = job["bodies"]
        self.assertEqual(ring["mat_id"], body["mat_id"])
        self.assertEqual(ring["file"], "geometry/skin_ring_1_1.brep")
        self.assertEqual(len(ring["pieces"]), 4)
        bottom = [[-20, -5, 0], [20, -5, 0], [17, -2, 0], [-17, -2, 0]]
        for got, want in zip(ring["pieces"][0]["corners"], bottom):
            self.assertAlmostEqual(math.dist(got, want), 0, places=9)
        for piece in ring["pieces"]:
            self.assertEqual(len(piece["corners"]), 4)
            self.assertTrue(all(len(c) == 3 and c[2] == 0 for c in piece["corners"]))
        shape = self.ring_file(ring)
        self.assertEqual(len(shape.Edges), 8)  # 4 inset lines and 4 mitres
        self.assertTrue(all(isinstance(e.Curve, (Part.Line, Part.LineSegment)) for e in shape.Edges))
        points = {tuple(round(c, 9) + 0.0 for c in v.Point) for v in shape.Vertexes}
        corners = {(x, y, 0.0) for x in (-20.0, 20.0) for y in (-5.0, 5.0)}
        inset = {(x, y, 0.0) for x in (-17.0, 17.0) for y in (-2.0, 2.0)}
        self.assertEqual(points, corners | inset)

    def test_skin_job_ring_with_arcs(self):
        """A D shape (a half disc r 10 on its flat side): the inset of its arc is two real arcs r 7 (the 180° arc is
        split), not a polyline."""
        self.make_2d_study()
        half = Part.Face(
            Part.Wire(
                [Part.makeCircle(10, App.Vector(), App.Vector(0, 0, 1), 0, 180), Part.makeLine((-10, 0, 0), (10, 0, 0))]
            )
        )
        body = self.shape_body("Half", half)
        self.air_around()
        self.quad_skin(body)
        (ring,) = self.read_job()["skin"][0]["ring"]
        shape = self.ring_file(ring)
        arcs = [e for e in shape.Edges if isinstance(e.Curve, Part.Circle)]
        self.assertEqual(len(arcs), 2)
        for arc in arcs:
            self.assertAlmostEqual(arc.Curve.Radius, 7, places=9)
            self.assertLess(arc.Curve.Center.Length, 1e-9)
        # the inset arc runs between its meetings with the inset line y = 3
        self.assertAlmostEqual(sum(a.Length for a in arcs), 7 * (math.pi - 2 * math.asin(3 / 7)), places=9)
        self.assertEqual(len(ring["pieces"]), 3)

    def test_skin_job_ring_in_the_zx_plane(self):
        """A bar in the plane y = 0: the ring's file and corners are in 3D, on the bar."""
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10, App.Vector(), App.Vector(0, -1, 0)))
        self.quad_skin(bar)
        (ring,) = self.read_job()["skin"][0]["ring"]
        self.assertEqual(len(ring["pieces"]), 4)
        for piece in ring["pieces"]:
            for corner in piece["corners"]:
                self.assertEqual(corner[1], 0)
                self.assertLess(bar.Shape.distToShape(Part.Vertex(App.Vector(*corner)))[0], 1e-9)
        shape = self.ring_file(ring)
        self.assertEqual(len(shape.Edges), 8)
        for v in shape.Vertexes:
            self.assertLess(bar.Shape.distToShape(v)[0], 1e-9)
        outline = bar.Shape.Faces[0].OuterWire
        points = {tuple(round(c, 9) + 0.0 for c in v.Point) for v in shape.Vertexes}
        depths = sorted(round(outline.distToShape(Part.Vertex(*p))[0], 9) for p in points)
        self.assertEqual(depths, [0] * 4 + [3] * 4)  # the bar's corners and the inset's, 3 mm inside

    def test_skin_job_ring_only_in_the_first_ticked_layer(self):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10))
        self.air_around()
        first = objects.make_skin_layer(self.study, [(bar, "")], 1.0)
        for _ in range(2):  # the second and the third, ticked
            self.quad_skin(bar)
        skins = self.read_job()["skin"]
        self.assertEqual(["ring" in s for s in skins], [False, True, False])
        self.assertEqual(skins[1]["ring"][0]["file"], "geometry/skin_ring_2_1.brep")
        first.QuadLayers = True
        self.assertEqual(["ring" in s for s in self.read_job()["skin"]], [True, False, False])

    def assert_no_ring(self, quads=True):
        """The job's one skin entry is today's (no "ring" key) and no ring file is written."""
        job = self.read_job()
        mat_id = (job.get("bodies") or job.get("volumes"))[0]["mat_id"]
        want = {
            "name": "SkinLayer",
            "mat_ids": [mat_id],
            "depth": 1.0,
            "per_depth": 2.0,
            "ratio": 1.2,
            "along": 0.0,
            "layer": 3.0,
            "quads": quads,
        }
        self.assertEqual(job["skin"], [want])
        self.assertFalse([f for f in os.listdir(self.scratch("geometry")) if f.startswith("skin_ring")])

    def no_ring_bar(self, width=10):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, width, App.Vector(-20, -5, 0)))
        self.air_around()
        return bar, self.quad_skin(bar)

    def test_skin_job_has_no_ring_for_a_round_wire(self):
        self.make_2d_study()
        wire = self.disk("Wire", 5)
        self.air_around()
        self.quad_skin(wire)
        self.assert_no_ring()

    def test_skin_job_has_no_ring_with_the_tick_off(self):
        _, item = self.no_ring_bar()
        item.QuadLayers = False
        self.assert_no_ring(quads=False)

    def test_skin_job_has_no_ring_for_a_refused_bar(self):
        self.no_ring_bar(4)  # 40 x 4 with a 3 mm layer: too deep
        self.assert_no_ring()

    def test_skin_job_has_no_ring_for_a_recombined_bar(self):
        bar, _ = self.no_ring_bar()
        objects.make_recombine(self.study, [bar])
        self.doc.recompute()
        self.assert_no_ring()

    def test_skin_job_has_no_ring_for_a_structured_bar(self):
        bar, _ = self.no_ring_bar()
        objects.make_transfinite_body(self.study, [bar])
        objects.make_transfinite_edges(self.study, 6, [(bar, f"Edge{k}") for k in range(1, 5)])
        self.doc.recompute()
        self.assert_no_ring()

    def test_skin_job_has_no_ring_in_3d(self):
        self.quad_skin(self.box("A"))
        self.assert_no_ring()

    def test_layer_edges_without_air(self):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(40, 10))
        self.assertEqual([real for _, real in self.layer_edges_of(bar)], [True] * 4)
        # an Air Region whose outline runs along the bar's bottom: that edge is a cut
        objects.make_air_region(self.study, Center=App.Vector(20, 50, 0), Length=100, Width=100)
        self.doc.recompute()
        found = self.layer_edges_of(bar)
        self.assertEqual(len(found), 4)
        cuts = [e for e, real in found if not real]
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0].BoundBox.YMax, 0.0)

    def test_skin_ring_of_a_cell_object_is_refused(self):
        self.make_2d_study()
        cell = self.shape_body("Cell", Part.makePlane(10, 4, App.Vector(20, -2, 0)))
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 45, "count": 8}
        objects.make_symmetric_group(self.study, [cell], rules=[rotate], name="Ring")
        objects.make_air_region(self.study, "Box", SizeMode="Padding")
        self.doc.recompute()
        item = self.quad_skin(cell)
        self.assertEqual(self.ring_of(cell)[:2], (None, "deep"))  # 4 thick: the 3 mm layers from two sides meet
        want = f"Skin Layer {item.Label}: {objects.display_name(cell)} {validation.RING_REASONS['deep']}"
        self.assertIn(want, self.skin_texts(item))

    def test_skin_layer_on_a_structured_body_warns(self):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(20, 10))
        objects.make_transfinite_body(self.study, [bar])
        item = objects.make_skin_layer(self.study, [(bar, "")])
        self.assertEqual(
            self.skin_texts(item),
            [f"Skin Layer {item.Label}: Bar is structured, and that wins; the Skin Layer does nothing there."],
        )

    # --- 3D prism layers ---------------------------------------------------------

    def prism_skin(self, body):
        item = objects.make_skin_layer(self.study, [(body, "")])
        item.LayerDepth = 1.0
        item.QuadLayers = True
        return item

    def test_prism_layers_no_ignored_warning(self):
        ball = self.shape_body("Ball", Part.makeSphere(10))
        objects.make_air_region(self.study)
        self.doc.recompute()
        item = self.prism_skin(ball)
        self.assertFalse([t for t in self.skin_texts(item) if "2D Studies only" in t])

    def layer_text(self, item, name, why):
        """Validate's warning that the 3D body name gets no parallel layers, for the mesher's reason why."""
        where = "there yet" if why == "shared" else "on it"
        return (
            f"Skin Layer {item.Label}: {name} {layerrules.REASONS[why]}; parallel layers are not made {where}, so it gets"
            " graded tetrahedra."
        )

    def test_layers_on_a_box_no_warning(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        self.doc.recompute()
        item = self.prism_skin(a)
        self.assertFalse([t for t in self.skin_texts(item) if "graded tetrahedra" in t])

    def wedge(self, angle):
        """A body: a wedge with angle degrees of material at its edge on the z axis, sides 10, 6 high."""
        a = math.radians(angle)
        points = [App.Vector(0, 0, 0), App.Vector(10, 0, 0), App.Vector(10 * math.cos(a), 10 * math.sin(a), 0)]
        return self.shape_body("Wedge", Part.Face(Part.makePolygon(points + points[:1])).extrude(App.Vector(0, 0, 6)))

    def test_layers_wedge_too_sharp(self):
        body = self.wedge(layerrules.SHARP_DEG - 5)
        objects.make_air_region(self.study)
        self.doc.recompute()
        item = self.prism_skin(body)
        self.assertEqual(self.skin_texts(item), [self.layer_text(item, "Wedge", "sharp")])
        (problem,) = [p for p in validation.validate(self.study) if p.text.startswith(f"Skin Layer {item.Label}")]
        self.assertEqual(problem.refs, [(body, "")])

    def test_layers_without_air(self):
        # no Air Region (the mesher's bare model): a face on no other body is real, so the wedge's sharp edge is told
        body = self.wedge(layerrules.SHARP_DEG - 5)
        item = self.prism_skin(body)
        self.assertEqual(self.skin_texts(item), [self.layer_text(item, "Wedge", "sharp")])

    def test_layers_on_a_box_without_air_no_warning(self):
        item = self.prism_skin(self.box("A"))
        self.assertFalse([t for t in self.skin_texts(item) if "graded tetrahedra" in t])

    def box_with_terminal(self, terminal):
        """A body Bar, a box 20 x 10 x 6, with the box terminal (a body with a Skin Layer of its own) on its top, in an
        Air Region; returns the Skin Layer with parallel layers on Bar."""
        bar = self.shape_body("Bar", Part.makeBox(20, 10, 6))
        objects.make_skin_layer(self.study, [(self.shape_body("Terminal", terminal), "")], 1.0)
        objects.make_air_region(self.study)
        self.doc.recompute()
        return self.prism_skin(bar)

    def test_layers_terminal_on_part_of_a_face(self):
        # a 4 x 4 terminal on part of the top face: the mesher's cut there is a patch inside a real face
        item = self.box_with_terminal(Part.makeBox(4, 4, 3, App.Vector(8, 3, 6)))
        self.assertIn(self.layer_text(item, "Bar", "cut"), self.skin_texts(item))

    def test_layers_terminal_on_a_whole_face_no_warning(self):
        item = self.box_with_terminal(Part.makeBox(20, 10, 3, App.Vector(0, 0, 6)))
        self.assertFalse([t for t in self.skin_texts(item) if "graded tetrahedra" in t])

    def cone_rod(self, angle):
        """A body: a rod R 3 from z = -8 to 4 with a cone tip of full angle degrees on its top."""
        tip = Part.makeCone(3, 0, 3 / math.tan(math.radians(angle / 2)), App.Vector(0, 0, 4))
        return self.shape_body("Rod", Part.makeCylinder(3, 12, App.Vector(0, 0, -8)).fuse(tip).removeSplitter())

    def test_layers_cone_tip_too_sharp(self):
        body = self.cone_rod(layerrules.TIP_DEG - 10)
        objects.make_air_region(self.study)
        self.doc.recompute()
        item = self.prism_skin(body)
        self.assertIn(self.layer_text(item, "Rod", "tip"), self.skin_texts(item))

    def test_layers_cone_tip_blunt_no_warning(self):
        body = self.cone_rod(120)
        objects.make_air_region(self.study)
        self.doc.recompute()
        item = self.prism_skin(body)
        self.assertFalse([t for t in self.skin_texts(item) if "graded tetrahedra" in t])

    def layer_cases(self):
        """[(label, shape, air box (x, y, z, length, width, height), terminal, expect)]: test_mesher's LayerTest bodies
        the mesher layers (expect None) or refuses (the reason), terminal a box beside the body with a Skin Layer of
        its own (or None)."""
        air = (-20, -20, -20, 40, 40, 40)
        lblock = Part.makeBox(20, 20, 6, App.Vector(-10, -10, -3)).cut(Part.makeBox(20, 20, 8, App.Vector(-2, -2, -4)))
        rod = Part.makeCylinder(3, 12, App.Vector(0, 0, -6)).common(Part.makeBox(10, 10, 20, App.Vector(0, 0, -10)))

        def cone(angle):
            tip = Part.makeCone(3, 0, 3 / math.tan(math.radians(angle / 2)), App.Vector(0, 0, 4))
            return Part.makeCylinder(3, 12, App.Vector(0, 0, -8)).fuse(tip).removeSplitter()

        a = math.radians(layerrules.SHARP_DEG - 5)
        corners = [App.Vector(0, 0, 0), App.Vector(10, 0, 0), App.Vector(10 * math.cos(a), 10 * math.sin(a), 0)]
        wedge = Part.Face(Part.makePolygon(corners + corners[:1])).extrude(App.Vector(0, 0, 6))
        bar = Part.makeBox(20, 10, 6, App.Vector(-10, -5, -3))
        return [
            ("box", bar, air, None, None),
            ("L-block", lblock.removeSplitter(), air, None, None),
            ("120° cone rod", cone(120), air, None, None),
            ("quarter rod on two boundaries", rod, (0, 0, -10, 10, 10, 20), None, None),
            ("1/8 box", Part.makeBox(10, 5, 3), (0, 0, 0, 20, 15, 13), None, None),
            ("wedge", wedge, air, None, "sharp"),
            ("cone tip", cone(layerrules.TIP_DEG - 10), air, None, "tip"),
            (
                "half bar with a terminal",
                Part.makeBox(20, 5, 6, App.Vector(-10, 0, -3)),
                (-20, 0, -20, 40, 20, 40),
                Part.makeBox(4, 7, 8, App.Vector(10, 0, -4)),
                "shared",
            ),
            ("box with a terminal on part of its top", bar, air, Part.makeBox(4, 4, 3, App.Vector(-2, -2, 3)), "cut"),
        ]

    def test_validate_and_mesher_agree_3d(self):
        """Validate's reason for a body without parallel layers is the mesher's: the same in its note, or neither says
        one and the body's MAT_ID has prisms (layers 1 deep: δ 0.5, LayerDepth 2, as LayerTest's)."""
        for n, (label, shape, air, terminal, expect) in enumerate(self.layer_cases()):
            with self.subTest(label):
                if n:  # a new document for each body
                    self.tearDown()
                    self.setUp()
                body = self.shape_body("Copper", shape)
                x, y, z, length, width, height = air
                center = App.Vector(x + length / 2, y + width / 2, z + height / 2)
                region = objects.make_air_region(self.study, Center=center, Length=length, Width=width, Height=height)
                objects.make_mesh_size(self.study, 1.0, [(body, "")])
                objects.make_mesh_size(self.study, 4.0, [(region, "")])
                if terminal is not None:
                    block = self.shape_body("Terminal", terminal)
                    objects.make_mesh_size(self.study, 1.0, [(block, "")])
                    objects.make_skin_layer(self.study, [(block, "")], 1.0)
                item = self.prism_skin(body)
                item.SkinDepth, item.LayerDepth = 0.5, 2.0
                self.doc.recompute()
                texts = [t for t in self.skin_texts(item) if "graded tetrahedra" in t]  # any wording
                self.assertEqual(texts, [self.layer_text(item, "Copper", expect)] if expect else [])
                r = subprocess.run(
                    [sys.executable, MESHER, jobwriter.write_job(self.study)],
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                )
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])
                notes = [line for line in r.stderr.splitlines() if "graded tetrahedra instead" in line]
                said = [k for k, text in layerrules.REASONS.items() if any(f" {text};" in line for line in notes)]
                self.assertEqual(said, [expect] if expect else [], notes)
                if expect is None:
                    self.assertEqual(notes, [])
                    self.assertIn("Prism 6", self.mat_id_kinds(int(self.study.MatIds["Copper"])))

    def mat_id_kinds(self, mat_id):
        """The element kinds of a MAT_ID's volumes in the Study's mesh."""
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(jobwriter.mesh_file(self.study))
            kinds = set()
            for e in gmsh.model.getEntitiesForPhysicalGroup(3, mat_id):
                kinds |= {gmsh.model.mesh.getElementProperties(t)[0] for t in gmsh.model.mesh.getElements(3, e)[0]}
            return kinds
        finally:
            gmsh.finalize()

    def test_prism_layers_slanted_cut(self):
        """A wire at 45° through the air, ending on its top and bottom: its cuts are 45° off square."""
        objects.make_air_region(self.study, Length=100, Width=300, Height=100)
        wire = Part.makeCylinder(5, 400, App.Vector(0, 0, -200))
        wire.rotate(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 45)
        body = self.shape_body("Wire", wire.common(Part.makeBox(100, 300, 100, App.Vector(-50, -150, -50))))
        item = self.prism_skin(body)
        self.assertEqual(self.skin_texts(item), [self.layer_text(item, "Wire", "cut")])

    def test_prism_layers_sweep_hint(self):
        """A straight wire from the bottom of the air to its top: smooth, its cuts square, and a sweep."""
        body = self.shape_body("Wire", Part.makeCylinder(5, 100, App.Vector(0, 0, -50)))
        objects.make_air_region(self.study)
        self.doc.recompute()
        item = self.prism_skin(body)
        self.assertEqual(
            self.skin_texts(item),
            [
                f"Skin Layer {item.Label}: Wire is a sweep; a Swept Body on it gives fewer and better elements than"
                " parallel layers."
            ],
        )
        swept = cases.swept(self.study, [(body, "")])
        self.assertFalse(self.skin_texts(item, "warning"))  # the hint goes; the whole-body pick is an error now
        ((_, (face,)),) = swept.StartFace
        self.assertEqual(
            self.skin_texts(item, "error"),
            [f"Skin Layer {item.Label}: Wire is swept; pick its section face Wire.{face} instead of the whole body."],
        )

    def test_prism_layers_cut_by_a_periodic_boundary(self):
        """A wire along X from one end of a Box Air Region with a Linear interface to the other: its ends lie on the
        two periodic boundaries, where the mesher makes no parallel layers yet."""
        body = self.shape_body("Wire", Part.makeCylinder(5, 100, App.Vector(-50, 0, 0), App.Vector(1, 0, 0)))
        objects.make_air_region(self.study, Center=App.Vector(0, 0, 0), Length=100, Width=60, Height=60)
        objects.make_sliding_interface(self.study)
        self.doc.recompute()
        item = self.prism_skin(body)
        self.assertNotIn("periodic", " ".join(self.skin_texts(item)))  # no sliding motion: no periodic boundaries
        self.study.Movement = "Sliding motion"
        self.assertEqual(
            self.skin_texts(item),
            [
                f"Skin Layer {item.Label}: Wire is cut by a periodic boundary; parallel layers are not made there yet, so"
                " it gets graded tetrahedra."
            ],
        )

    def test_prism_layers_free_object(self):
        cell = self.ring_piece("Sector", 19, 21, -2, 2)
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 45, "count": 8}
        objects.make_symmetric_group(self.study, [cell], rules=[rotate], name="Ring")
        ball = self.shape_body("Ball", Part.makeSphere(3, App.Vector(0, 0, 20)))
        objects.make_air_region(self.study, "Box", SizeMode="Padding")
        self.doc.recompute()
        item = self.prism_skin(ball)
        self.assertEqual(
            self.skin_texts(item),
            [
                f"Skin Layer {item.Label}: parallel layers are not made on free objects of a Study with Symmetric Groups;"
                " Ball gets graded tetrahedra."
            ],
        )

    def test_prism_layers_cell_on_a_copy(self):
        """A round wire piece (0°..22.5°) and an iron sector at 67.5°..90°, cells of one group of 8 rotations by 45°:
        the wire's two flat ends meet copies of the iron."""
        disk = Part.Face(Part.Wire(Part.makeCircle(1, App.Vector(20, 0, 0), App.Vector(0, 1, 0))))
        cell = self.shape_body("Strand", disk.revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 22.5))
        iron = self.ring_piece("Iron", 19, 21, -2, 2, start=67.5, angle=22.5)
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 45, "count": 8}
        objects.make_symmetric_group(self.study, [cell, iron], rules=[rotate], name="Ring")
        objects.make_air_region(self.study, "Box", SizeMode="Padding")
        self.doc.recompute()
        item = self.prism_skin(cell)
        item.SkinDepth = 0.2  # the strand is 2 mm thick
        self.assertEqual(
            self.skin_texts(item),
            [
                f"Skin Layer {item.Label}: Strand meets a copy of another cell object on a cut; parallel layers need its"
                " cuts to be seams with its own copies, so it gets graded tetrahedra."
            ],
        )

    def test_prism_layers_cell_seams_with_own_copies(self):
        """The round wire piece alone, 16 rotations by 22.5°: its ends are seams with its own copies, so it is smooth
        with square cuts, and only the sweep hint is left."""
        disk = Part.Face(Part.Wire(Part.makeCircle(1, App.Vector(20, 0, 0), App.Vector(0, 1, 0))))
        cell = self.shape_body("Strand", disk.revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 22.5))
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 22.5, "count": 16}
        objects.make_symmetric_group(self.study, [cell], rules=[rotate], name="Ring")
        objects.make_air_region(self.study, "Box", SizeMode="Padding")
        self.doc.recompute()
        item = self.prism_skin(cell)
        item.SkinDepth = 0.2
        self.assertEqual(
            self.skin_texts(item),
            [
                f"Skin Layer {item.Label}: Strand is a sweep; a Swept Body on it gives fewer and better elements than"
                " parallel layers."
            ],
        )

    def test_layers_cell_seam_meets_a_cut(self):
        """test_mesher's test_layered_cell_with_a_seam_and_a_cut_is_refused: a round ring (R 20, r 3) of 90°, cut to z
        >= 0 on the Air Region's face z = 0, 4 rotations by 90°: its seams at 0° and 90° each meet that cut on an
        edge."""
        disk = Part.Face(Part.Wire(Part.makeCircle(3, App.Vector(20, 0, 0), App.Vector(0, 1, 0))))
        ring = disk.revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 90)
        cell = self.shape_body("Ring", ring.common(Part.makeBox(60, 60, 10, App.Vector(-30, -30, 0))))
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 90, "count": 4}
        objects.make_symmetric_group(self.study, [cell], rules=[rotate], name="Ring")
        objects.make_air_region(self.study, Center=App.Vector(0, 0, 4.5), Length=58, Width=58, Height=9)
        self.doc.recompute()
        item = self.prism_skin(cell)
        item.SkinDepth = 0.5
        self.assertEqual(self.skin_texts(item), [self.layer_text(item, "Ring", "shared")])

    # --- Swept Body validation ---------------------------------------------------

    def swept_texts(self, item, severity=None):
        return [t for t in self.problems(severity) if t.startswith(f"Swept Body {item.Label}:")]

    def block(self, name, size, base=(0, 0, 0)):
        return self.shape_body(name, Part.makeBox(*size, App.Vector(*base)))

    def test_swept_body_needs_its_section_face(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(a, "")])
        text = f"Swept Body {item.Label}: select the section face of A (a flat end face of it)."
        self.assertIn(text, self.problems("error"))
        (section,) = validation.swept_sections(self.study)[a.Name]
        item.StartFace = [(a, (section.start,))]
        self.assertFalse(self.swept_texts(item, "error"))

    def test_swept_ring_needs_no_section_face(self):
        ring = self.shape_body("Ring", self.tube())
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(ring, "")])
        self.assertFalse(self.swept_texts(item))

    def test_swept_body_of_two_solids_with_one_section_face(self):
        shape = Part.makeCompound([Part.makeBox(2, 2, 20), Part.makeBox(2, 2, 20, App.Vector(10, 0, 0))])
        both = self.shape_body("Both", shape)
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(both, "")])
        faces = [s for _, subs in item.StartFace for s in subs]  # FreeCAD may list both under one entry
        self.assertEqual(len(faces), 2)
        item.StartFace = [(both, (faces[0],))]
        text = (
            f"Swept Body {item.Label}: select the section face of each solid of Both (a flat end face); 1 of 2 have"
            " none."
        )
        self.assertIn(text, self.problems("error"))

    def test_swept_body_of_two_solids_with_both_section_faces(self):
        shape = Part.makeCompound([Part.makeBox(2, 2, 20), Part.makeBox(2, 2, 20, App.Vector(10, 0, 0))])
        both = self.shape_body("Both", shape)
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(both, "")])
        self.assertEqual(len([s for _, subs in item.StartFace for s in subs]), 2)
        self.assertFalse(self.swept_texts(item, "error"))

    def ring_and_rod(self):
        """A body of a closed ring (a torus) and an open rod (a cylinder) beside it, in an Air Region."""
        shape = Part.makeCompound([Part.makeTorus(20, 3), Part.makeCylinder(3, 20, App.Vector(50, 0, 0))])
        body = self.shape_body("Both", shape)
        objects.make_air_region(self.study)
        return body

    def test_swept_ring_and_rod_needs_the_rods_section_face_only(self):
        """The ring has no end face and is not counted: the rod is the one solid that needs its section face."""
        both = self.ring_and_rod()
        item = objects.make_swept_body(self.study, [(both, "")])
        self.assertEqual(
            self.swept_texts(item, "error"),
            [f"Swept Body {item.Label}: select the section face of Both (a flat end face of it)."],
        )
        (rod,) = [x for x in validation.swept_sections(self.study)[both.Name] if x.start is not None]
        item.StartFace = [(both, (rod.start,))]
        self.assertFalse(self.swept_texts(item, "error"))

    def test_swept_body_with_two_section_faces_on_one_solid(self):
        """Both end faces of a bar listed: one is its section face."""
        a = self.box("A")
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(a, "")])
        (section,) = validation.swept_sections(self.study)[a.Name]
        item.StartFace = [(a, (section.start, section.end))]
        self.assertEqual(
            self.swept_texts(item, "error"),
            [f"Swept Body {item.Label}: A has more than one section face on one solid. Keep one."],
        )
        item.StartFace = [(a, (section.start,))]
        self.assertFalse(self.swept_texts(item, "error"))

    def test_swept_body_on_a_face_is_refused(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(a, "Face1")])
        self.assertIn(f"Swept Body {item.Label}: pick whole bodies, not A.Face1.", self.problems("error"))

    def test_swept_body_on_the_air_is_refused(self):
        self.box("A")
        air = objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(air, "")])
        self.assertIn(
            f"Swept Body {item.Label}: Air Region {objects.display_name(air)} cannot be a Swept Body. Remove it from"
            " the item.",
            self.problems("error"),
        )

    def test_swept_body_in_2d_is_refused(self):
        self.make_2d_study()
        bar = self.shape_body("Bar", Part.makePlane(20, 10))
        item = objects.make_swept_body(self.study, [(bar, "")])
        self.assertIn(
            f"Swept Body {item.Label}: a 2D Study is already a cross-section; Swept Body is for 3D Studies.",
            self.problems("error"),
        )

    def test_swept_body_not_a_sweep(self):
        sphere = self.shape_body("Ball", Part.makeSphere(5))
        item = cases.swept(self.study, [(sphere, "")])
        self.assertIn(f"Swept Body {item.Label}: Ball is not a sweep: {sweeps.NO_END}.", self.problems("error"))

    def test_swept_refined_pipe_gets_a_warning(self):
        """A Pipe with Refine on is swept through its merged top and bottom, with a warning that names the Pipe; the
        same Pipe with Refine off gets none."""
        merged = strip_pipe_body(self.doc, 2, True, "Merged")
        apart = strip_pipe_body(self.doc, 2, False, "Apart")
        apart.Placement.Base = App.Vector(0, 0, 5)
        self.doc.recompute()
        first, second = cases.swept(self.study, [(merged, "")]), cases.swept(self.study, [(apart, "")])
        self.assertFalse(self.swept_texts(first, "error") + self.swept_texts(second))
        self.assertEqual(
            self.swept_texts(first, "warning"),
            [
                f"Swept Body {first.Label}: Merged has faces that run across several pieces of its path, merged by"
                " Refine. With Refine off on MergedPipe its path is found faster and more reliably."
            ],
        )

    def test_swept_refined_pipe_without_a_path_gets_a_hint(self):
        merged = strip_pipe_body(self.doc, 2, True, "Merged")
        item = cases.swept(self.study, [(merged, "")])
        with mock.patch.object(sweeps, "recognise_body", return_value=sweeps.PATH):
            self.assertIn(
                f"Swept Body {item.Label}: Merged is not a sweep: {sweeps.PATH}. MergedPipe has Refine on; try it with"
                " Refine off.",
                self.problems("error"),
            )

    def test_swept_body_rebuilt_unlike_the_original_is_refused(self):
        strand = self.shape_body("Strand", helix_pipe(10, 15, 1.2, ("circle", 0.45), frenet=False))
        item = cases.swept(self.study, [(strand, "")])
        self.assertFalse(self.swept_texts(item, "error"))  # the rebuild matches the strand
        with mock.patch.object(sweeps, "rebuilt", return_value=None):
            self.assertIn(f"Swept Body {item.Label}: Strand is not a sweep: {sweeps.TWISTS}.", self.problems("error"))

    def test_swept_body_twice_is_refused(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        first = cases.swept(self.study, [(a, "")])
        second = cases.swept(self.study, [(a, "")])
        self.assertIn(f"Swept Body {second.Label}: A is already in Swept Body {first.Label}.", self.problems("error"))
        self.assertFalse(self.swept_texts(first, "error"))

    def test_swept_body_with_transfinite_is_refused(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        t = objects.make_transfinite_body(self.study, [a])
        item = cases.swept(self.study, [(a, "")])
        self.assertIn(
            f"Swept Body {item.Label}: A also has Transfinite Body {t.Label}; a body is swept or structured, not both.",
            self.problems("error"),
        )

    def test_swept_bodies_touching_are_refused(self):
        a, b = self.box("A"), self.box("B", x=10)
        objects.make_air_region(self.study)
        first = cases.swept(self.study, [(a, "")])
        second = cases.swept(self.study, [(b, "")])
        texts = self.problems("error")
        self.assertEqual(
            [t for t in texts if "touches" in t],
            [
                f"Swept Body {first.Label}: A touches B, which is swept; a swept body may touch only the air and"
                " unstructured bodies."
            ],
        )
        self.assertFalse(self.swept_texts(second, "error"))

    def test_swept_body_touching_a_structured_or_recombined_body_is_refused(self):
        a, b = self.box("A"), self.box("B", x=10)
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(a, "")])
        t = objects.make_transfinite_body(self.study, [b])
        text = (
            f"Swept Body {item.Label}: A touches B, which is structured; a swept body may touch only the air and"
            " unstructured bodies."
        )
        self.assertIn(text, self.problems("error"))
        self.doc.removeObject(t.Name)
        objects.make_recombine(self.study, [b])
        self.assertIn(text.replace("structured", "recombined", 1), self.problems("error"))

    def test_swept_body_touching_a_body_with_prism_layers_is_refused(self):
        """A swept rod inside a tube with parallel layers, both from the bottom of the air to its top: the tube's inner
        face lies on the rod, and its layers would grow on the rod's quads. Without QuadLayers the tube is fine."""
        rod = self.shape_body("Rod", Part.makeCylinder(3, 100, App.Vector(0, 0, -50)))
        outer = Part.makeCylinder(5, 100, App.Vector(0, 0, -50))
        tube = self.shape_body("Tube", outer.cut(Part.makeCylinder(3, 100, App.Vector(0, 0, -50))))
        objects.make_air_region(self.study, Center=App.Vector(0, 0, 0), Length=60, Width=60, Height=100)
        self.doc.recompute()
        item = cases.swept(self.study, [(rod, "")])
        skin = self.prism_skin(tube)
        text = (
            f"Swept Body {item.Label}: Rod touches Tube, which has parallel layers; a swept body may touch only the air"
            " and unstructured bodies without parallel layers."
        )
        self.assertEqual([t for t in self.swept_texts(item, "error") if "touches" in t], [text])
        skin.QuadLayers = False
        self.assertFalse([t for t in self.swept_texts(item, "error") if "touches" in t])

    def test_swept_body_solids_touching_each_other_are_refused(self):
        shape = Part.makeCompound([Part.makeBox(10, 10, 10), Part.makeBox(10, 10, 10, App.Vector(10, 0, 0))])
        both = self.shape_body("Pair", shape)
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(both, "")])
        self.assertIn(
            f"Swept Body {item.Label}: Pair touches Pair, which is swept; a swept body may touch only the air and"
            " unstructured bodies.",
            self.problems("error"),
        )

    def test_swept_body_on_a_tet_block_is_fine(self):
        self.block("Block", (30, 30, 10), (-10, -10, 0))
        bar = self.block("Bar", (10, 4, 40), (0, 0, 10))
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(bar, "")])
        self.assertFalse(self.swept_texts(item))

    def test_swept_body_partial_contact_is_refused(self):
        bar = self.block("Bar", (10, 4, 40))
        self.block("Block", (10, 4, 20), (10, 0, 0))  # touches half of the bar's face x = 10
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(bar, "")])
        self.assertEqual(
            [t for t in self.swept_texts(item, "error") if "touches only part" in t],
            [
                f"Swept Body {item.Label}: Block touches only part of Bar.Face2 of Bar; a swept body's faces must be"
                " touched whole or not at all."
            ],
        )

    def test_swept_body_alone_in_the_air_is_fine(self):
        bar = self.block("Bar", (10, 4, 40))
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(bar, "")])
        self.assertFalse(self.swept_texts(item))

    def test_swept_body_on_a_sliding_interface_is_refused(self):
        a = self.box("A", x=-5)
        objects.make_air_region(self.study, Center=App.Vector(0, 0, 5), Length=100, Width=100, Height=60)
        iface = objects.make_sliding_interface(self.study)
        self.study.Movement = "Sliding motion"
        item = cases.swept(self.study, [(a, "")])
        text = (
            f"Swept Body {item.Label}: A touches the sliding interface {iface.Label}; swept bodies must keep clear of"
            " it."
        )
        self.assertEqual([t for t in self.problems("error") if "sliding interface" in t], [text])

    def side_of(self, body):
        """(the start face of the sweep of body, a face that is neither its start nor its end, an edge of that face)."""
        (s,) = validation.swept_sections(self.study)[body.Name]
        side = next(f"Face{k}" for k in range(1, 7) if f"Face{k}" not in (s.start, s.end))
        return s.start, side, self.on_face(body, side, "Edge")

    def test_swept_body_wins_over_mesh_size(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        cases.swept(self.study, [(a, "")])
        start, side, _ = self.side_of(a)  # the cube's Face1 may be its start face, which is a section pick
        size = objects.make_mesh_size(self.study, 2.0, [(a, side)])
        near = objects.make_refine_near(self.study, [(a, side)])
        texts = self.problems("warning")
        hint = f" Pick its section (A.{start}) instead."
        self.assertIn(
            f"Mesh Size {size.Label}: A is swept, and that wins; the Mesh Size does nothing inside it.{hint}", texts
        )
        self.assertIn(
            f"Refine Near {near.Label}: A is swept, and that wins; the Refine Near does nothing inside it.{hint}", texts
        )

    def test_swept_body_wins_over_transfinite_edges(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        cases.swept(self.study, [(a, "")])
        start, _, edge = self.side_of(a)
        edges = objects.make_transfinite_edges(self.study, 4, [(a, edge)])
        self.assertIn(
            f"Transfinite Edges {edges.Label}: A is swept, and that wins; the Transfinite Edges does nothing inside it."
            f" Pick its section (A.{start}) instead.",
            self.problems("warning"),
        )

    def test_swept_start_face_on_another_body_is_refused(self):
        a, b = self.box("A"), self.box("B", x=30)
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(a, "")])
        item.StartFace = [(b, ("Face1",))]
        self.assertIn(
            f"Swept Body {item.Label}: the section face B.Face1 is not on one of its bodies.", self.problems("error")
        )

    def test_swept_stale_start_face_is_refused(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(a, "")])
        item.StartFace = [(a, ("Face99",))]
        texts = self.problems("error")  # no IndexError from recognise_body
        self.assertIn(f"Swept Body {item.Label}: A has no Face99. Reselect the section face.", texts)
        self.assertFalse([t for t in texts if "is not a sweep" in t])

    def test_swept_ring_start_face_is_refused(self):
        ring = self.shape_body("Ring", Part.makeTorus(20, 3))
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(ring, "")])
        item.StartFace = [(ring, ("Face1",))]
        self.assertIn(
            f"Swept Body {item.Label}: Ring is a closed ring; it has no section face to select. Remove the section"
            " face.",
            self.problems("error"),
        )

    def test_swept_start_face_beside_a_ring_is_not_called_a_ring(self):
        # a torus and a cylinder in one body, the start face on the cylinder's side: only that solid is wrong
        shape = Part.makeCompound([Part.makeTorus(20, 3), Part.makeCylinder(3, 20, App.Vector(50, 0, 0))])
        body = self.shape_body("Ring", shape)
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(body, "")])
        item.StartFace = [(body, ("Face2",))]
        texts = self.problems("error")
        self.assertFalse([t for t in texts if "closed ring" in t])
        self.assertTrue([t for t in texts if t.startswith(f"Swept Body {item.Label}: Ring is not a sweep: solid 2:")])

    def test_cases_swept_selects_the_section_faces(self):
        bar = self.box("A")
        ring = self.shape_body("Ring", self.tube().translated(App.Vector(40, 0, 0)))
        ball = self.shape_body("Ball", Part.makeSphere(5, App.Vector(100, 0, 0)))
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(bar, ""), (ring, ""), (ball, "")])
        (section,) = validation.swept_sections(self.study)[bar.Name]
        self.assertEqual(item.StartFace, [(bar, (section.start,))])  # the ring and the ball get none

    def test_swept_body_with_a_wrong_start_face_is_recognised_once(self):
        """A body with no hole through it is no closed ring, so it is not recognised again without its start face."""
        a = self.box("A")
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(a, "")])
        a.Shape = Part.makeCone(5, 3, 10)  # no sweep from any face
        item.StartFace = [(a, ("Face1",))]
        with mock.patch.object(sweeps, "recognise_body", wraps=sweeps.recognise_body) as spy:
            texts = self.problems("error")
        self.assertTrue([t for t in texts if t.startswith(f"Swept Body {item.Label}: A is not a sweep")], texts)
        self.assertTrue(spy.call_args_list)
        self.assertTrue(all(c.args[1:] == (["Face1"],) for c in spy.call_args_list), spy.call_args_list)

    def test_shared_areas_of_faces_clear_of_a_shape_take_one_boolean(self):
        box = Part.makeBox(10, 10, 10)
        apart, above = Part.makeBox(1, 1, 1, App.Vector(20, 0, 0)), Part.makeBox(4, 5, 3, App.Vector(2, 2, 10))
        with mock.patch.object(validation, "_shared_area", side_effect=AssertionError("asked face by face")):
            self.assertEqual(validation._shared_areas(box.Faces, apart), [0.0] * 6)
        areas = validation._shared_areas(box.Faces, above)
        self.assertEqual([round(a, 6) for a in areas], [0, 0, 0, 0, 0, 20])

    def test_swept_ring_is_valid(self):
        ring = self.shape_body("Ring", self.tube())
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(ring, "")])
        self.assertFalse(self.swept_texts(item))

    def test_swept_body_whole_mesh_size_is_fine(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        cases.swept(self.study, [(a, "")])
        objects.make_mesh_size(self.study, 2.0, [(a, "")])
        self.assertFalse([t for t in self.problems("warning") if "is swept" in t])

    def test_swept_body_with_skin_quads_has_no_3d_warning(self):
        a, b = self.box("A"), self.box("B", x=30)
        objects.make_air_region(self.study)
        cases.swept(self.study, [(a, "")])
        (section,) = validation.swept_sections(self.study)[a.Name]
        on_swept = objects.make_skin_layer(self.study, [(a, section.start)])
        on_plain = objects.make_skin_layer(self.study, [(b, "")])
        on_swept.QuadLayers = on_plain.QuadLayers = True
        self.assertFalse([t for t in self.skin_texts(on_swept) if f"Skin Layer {on_swept.Label}:" in t])
        self.assertFalse([t for t in self.skin_texts(on_plain) if "2D Studies only" in t])

    def test_swept_body_recombine_is_fine(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(a, "")])
        objects.make_recombine(self.study, [a])
        self.assertFalse(self.swept_texts(item))
        self.assertFalse([t for t in self.problems() if t.startswith("Recombine")])

    def ring_piece(self, name, r0, r1, z0, z1, start=0, angle=45):
        """A body: the rectangle r0..r1 × z0..z1 (radial × axial) revolved by angle about z from the angle start."""
        pts = [App.Vector(r0, 0, z0), App.Vector(r1, 0, z0), App.Vector(r1, 0, z1), App.Vector(r0, 0, z1)]
        face = Part.Face(Part.makePolygon(pts + pts[:1]))
        face.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), start)
        return self.shape_body(name, face.revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), angle))

    def swept_beside_iron(self):
        """A swept 22.5° sector (0°..22.5°) and an iron sector of the same ring drawn at 67.5°..90°, cells of one group
        of 8 rotations by 45°: the two touch only in other frames, the iron's copies filling the sector's gaps."""
        cell = self.ring_piece("Sector", 19, 21, -2, 2, angle=22.5)
        iron = self.ring_piece("Iron", 19, 21, -2, 2, start=67.5, angle=22.5)
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 45, "count": 8}
        objects.make_symmetric_group(self.study, [cell, iron], rules=[rotate], name="Ring")
        objects.make_air_region(self.study, "Box", SizeMode="Padding")
        item = cases.swept(self.study, [(cell, "")])
        self.doc.recompute()
        return cell, iron, item

    def test_swept_cell_beside_a_copy_of_another_cell_is_refused(self):
        """The iron's copies fill the sector's gaps: the sector's two cuts (0° and 22.5°) meet copies of the iron,
        whose own mesh the swept cell's hand-made section cannot share (the mesher refuses it after meshing)."""
        cell, _, item = self.swept_beside_iron()
        shape = geometry.global_shape(cell)
        cuts = [
            n
            for n, f in enumerate(shape.Faces, 1)
            if isinstance(f.Surface, Part.Plane) and abs(f.normalAt(0, 0).z) < 1e-6
        ]
        self.assertEqual(len(cuts), 2)
        texts = self.swept_texts(item, "error")
        for n in cuts:
            self.assertIn(
                f"Swept Body {item.Label}: Sector meets a copy of Iron on Sector.Face{n}; a swept cell can share faces"
                " only with its own copies. Put the cell's boundary through the middle of Sector or of Iron instead.",
                texts,
            )
        self.assertEqual(len(texts), 2)
        (problem,) = [p for p in validation.validate(self.study) if f"Sector.Face{cuts[0]};" in p.text]
        self.assertIn((cell, f"Face{cuts[0]}"), [(b, s) for b, s in problem.refs])

    def test_swept_cell_beside_another_cell_where_drawn_is_fine(self):
        """A second cell object touching the swept cell where both are drawn is a contact inside the cell model."""
        cell = self.ring_piece("Sector", 19, 21, -2, 2, angle=22.5)
        iron = self.ring_piece("Iron", 19, 21, -2, 2, start=22.5, angle=22.5)
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 90, "count": 4}
        objects.make_symmetric_group(self.study, [cell, iron], rules=[rotate], name="Ring")
        objects.make_air_region(self.study, "Box", SizeMode="Padding")
        item = cases.swept(self.study, [(cell, "")])
        self.doc.recompute()
        self.assertFalse(self.swept_texts(item))

    def test_swept_cell_beside_a_copy_of_a_structured_cell_is_refused(self):
        _, iron, item = self.swept_beside_iron()
        objects.make_transfinite_body(self.study, [iron])
        self.doc.recompute()
        self.assertIn(
            f"Swept Body {item.Label}: Sector touches Iron, which is structured; a swept body may touch only the air"
            " and unstructured bodies.",
            self.swept_texts(item, "error"),
        )

    def test_swept_cell_touched_in_part_by_a_free_object(self):
        cell, item = self.swept_sector()
        self.block("Lid", (2, 1, 2), (-3, 19.5, 2))  # on the top of the copy rotated by 90°, over part of it
        shape = geometry.global_shape(cell)
        (n,) = [n for n, f in enumerate(shape.Faces, 1) if abs(f.CenterOfMass.z - 2) < 1e-6]
        self.assertIn(
            f"Swept Body {item.Label}: Lid touches only part of Sector.Face{n} of Sector; a swept body's faces must be"
            " touched whole or not at all.",
            self.swept_texts(item, "error"),
        )

    def swept_sector(self):
        """The cell of a group of 8 rotations by 45°: a 2 × 4 sector at rc 20, in a Padding Box air, swept."""
        cell = self.ring_piece("Sector", 19, 21, -2, 2)
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 45, "count": 8}
        objects.make_symmetric_group(self.study, [cell], rules=[rotate], name="Ring")
        objects.make_air_region(self.study, "Box", SizeMode="Padding")
        item = cases.swept(self.study, [(cell, "")])
        self.doc.recompute()
        return cell, item

    def test_swept_cell_validates(self):
        _, item = self.swept_sector()
        self.assertFalse(self.swept_texts(item))

    def test_swept_cell_section_block(self):
        """A Skin Layer on the swept cell's section face, and a Mesh Size on an edge of it: the cell job's swept solid
        gets the section block, its files named for the cell job."""
        cell, _ = self.swept_sector()
        (ring,) = objects.symmetric_groups(self.study)
        objects.set_row_material(self.study, ring, 0, self.steel())
        objects.sync_parts(self.study)
        (s,) = validation.swept_sections(self.study)[cell.Name]
        objects.make_skin_layer(self.study, [(cell, s.start)], 0.5)
        objects.make_mesh_size(self.study, 0.5, [(cell, self.on_face(cell, s.start, "Edge"))])
        self.doc.recompute()
        (group,) = self.read_job()["symmetric"]["groups"]
        ((solid,),) = [entry["solids"] for entry in group["job"]["swept"]]
        self.assertEqual(solid["section"]["skin"]["depth"], 0.5)
        files = [f for row in solid["section"]["sizes"] for f in row["files"]]
        self.assertTrue(files)
        self.assertTrue(all(f.startswith("geometry/g1_") for f in files), files)

    def test_section_selection_of_a_drawing_face(self):
        """A click on the drawing of a Symmetric Group is moved to the cell: its section face is kept, any other face
        gives the whole cell."""
        cell, _ = self.swept_sector()
        (ring,) = objects.symmetric_groups(self.study)
        (s,) = validation.swept_sections(self.study)[cell.Name]
        start = geometry.global_shape(cell).getElement(s.start)
        drawing = geometry.global_shape(ring).Faces
        face = next(f"Face{k}" for k, f in enumerate(drawing, 1) if (f.CenterOfMass - start.CenterOfMass).Length < 1e-6)
        self.assertEqual(validation.section_selection(self.study, [(ring, face)]), [(cell, s.start)])
        side = next(f"Face{k}" for k, f in enumerate(drawing, 1) if isinstance(f.Surface, Part.Cylinder))
        self.assertEqual(validation.section_selection(self.study, [(ring, side)]), [(cell, "")])

    def test_section_selection_of_a_drawing_face_and_a_shared_vertex(self):
        """With corners, a vertex clicked on the drawing is a corner (mesh_picks carries it), never a whole cell: a face
        of one cell and a vertex it shares with the next cell give that one cell, as before the section picks."""
        a = self.ring_piece("A", 19, 21, -2, 2, angle=22.5)
        b = self.ring_piece("B", 19, 21, -2, 2, start=22.5, angle=22.5)
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 45, "count": 8}
        ring = objects.make_symmetric_group(self.study, [a, b], rules=[rotate], name="Ring")
        objects.make_air_region(self.study, "Box", SizeMode="Padding")
        self.doc.recompute()
        drawing = geometry.global_shape(ring)
        outer = next(
            f for f in geometry.global_shape(a).Faces if isinstance(f.Surface, Part.Cylinder) and f.Surface.Radius > 20
        )
        face = next(
            f"Face{k}" for k, f in enumerate(drawing.Faces, 1) if (f.CenterOfMass - outer.CenterOfMass).Length < 1e-6
        )
        corner = App.Vector(21 * math.cos(math.radians(22.5)), 21 * math.sin(math.radians(22.5)), 2)
        vertex = next(f"Vertex{k}" for k, v in enumerate(drawing.Vertexes, 1) if (v.Point - corner).Length < 1e-6)
        self.assertEqual(len(objects.to_cells(self.study, [(ring, vertex)])), 2)  # the vertex is on both cells
        picks = validation.section_selection(self.study, [(ring, face), (ring, vertex)], corners=True)
        self.assertEqual([(p.Name, s) for p, s in picks], [(a.Name, "")])

    def test_section_selection_of_corner_vertices(self):
        """Corners picked on a section in a second step are no whole-body pick."""
        bar, _, start, _, side = self.section_job()
        shape = geometry.global_shape(bar)
        pool = list(shape.Vertexes)
        corners = [
            f"Vertex{1 + next(k for k, p in enumerate(pool) if p.isSame(v))}" for v in shape.getElement(start).Vertexes
        ]
        picked = [(bar, v) for v in corners[:2]]
        self.assertEqual(validation.section_selection(self.study, picked, corners=True), [])
        self.assertEqual(validation.section_selection(self.study, picked), [(bar, "")])
        self.assertEqual(
            validation.section_selection(self.study, [(bar, start)] + picked, corners=True), [(bar, start)]
        )
        self.assertEqual(validation.section_selection(self.study, [(bar, side)], corners=True), [(bar, "")])
        plain = self.box("Plain", x=50)
        self.assertEqual(validation.section_selection(self.study, [(plain, "Vertex1")], corners=True), [(plain, "")])

    def test_swept_cell_job_has_free_faces(self):
        """The sector's faces toward the free side are its inner, outer, top and bottom faces, not its two cuts."""
        self.swept_sector()
        (air,) = objects.air_regions(self.study)
        for side in objects.SIDES:  # 6 mm of air all round: the top and bottom are no cuts of the domain
            setattr(air, f"Pad{side}", 6)
        (ring,) = objects.symmetric_groups(self.study)
        objects.set_row_material(self.study, ring, 0, self.steel())
        objects.sync_parts(self.study)
        self.doc.recompute()
        (group,) = self.read_job()["symmetric"]["groups"]
        (entry,) = group["job"]["swept"]
        self.assertEqual(entry["free_faces"], [f"geometry/g1_swept_free_1_{n}.brep" for n in range(1, 5)])
        folder = jobwriter.scratch_folder(self.study)
        kinds = []
        for rel in entry["free_faces"]:
            (face,) = Part.read(os.path.join(folder, rel)).Faces
            if isinstance(face.Surface, Part.Plane):
                kinds.append(f"z {round(face.CenterOfMass.z)}")
            else:
                kinds.append(f"r {round(face.Surface.Radius)}")
        self.assertEqual(sorted(kinds), ["r 19", "r 21", "z -2", "z 2"])

    def test_swept_rebuilt_strand_cell_meshes(self):
        """A Standard-mode strand (rebuilt: its seam twists) as the cell of 6 rotations by 60°: its faces toward the
        free side come from the rebuild, and its copies mesh with the skin on them, conformal in the air."""
        strand = self.shape_body("Strand", helix_pipe(10, 15, 1.2, ("circle", 0.45), frenet=False))
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 60, "count": 6}
        ring = objects.make_symmetric_group(self.study, [strand], rules=[rotate], name="Litz")
        air = objects.make_air_region(self.study, "Box", SizeMode="Padding")
        for side in objects.SIDES:  # 3 mm of air all round: the strand's ends are no cuts of the domain
            setattr(air, f"Pad{side}", 3)
        self.study.MeshSizesGroup.DefaultMeshSize = 0.6
        item = cases.swept(self.study, [(strand, "")])
        item.PathSize, item.SectionSize = 0.4, 0.2
        (section,) = validation.swept_sections(self.study)[strand.Name]
        layer = objects.make_skin_layer(self.study, [(strand, section.start)], 0.2)
        layer.LayerDepth, layer.QuadLayers = 2.0, True
        objects.set_row_material(self.study, ring, 0, self.steel())
        objects.sync_parts(self.study)
        self.doc.recompute()
        path = jobwriter.write_job(self.study)
        with open(path, encoding="utf-8") as fh:
            (group,) = json.load(fh)["symmetric"]["groups"]
        folder = jobwriter.scratch_folder(self.study)
        (solid,) = Part.read(os.path.join(folder, group["job"]["volumes"][0]["file"])).Solids
        (entry,) = group["job"]["swept"]
        self.assertEqual(len(entry["free_faces"]), 3)  # its side and both ends
        for rel in entry["free_faces"]:
            (face,) = Part.read(os.path.join(folder, rel)).Faces
            twin = min(solid.Faces, key=lambda f: f.CenterOfMass.distanceToPoint(face.CenterOfMass))
            self.assertLess(twin.CenterOfMass.distanceToPoint(face.CenterOfMass), 1e-6)
            self.assertAlmostEqual(twin.Area, face.Area, delta=1e-6 * face.Area)
            for v in face.Vertexes:  # the rebuild's seam vertices, not the original's
                self.assertLess(min(v.Point.distanceToPoint(w.Point) for w in solid.Vertexes), 1e-6)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        gmsh.initialize()
        self.addCleanup(gmsh.finalize)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(jobwriter.mesh_file(self.study))
        part = group["parts"][0]["mat_id"]
        kinds = set()
        for e in gmsh.model.getEntitiesForPhysicalGroup(3, part):
            kinds |= {gmsh.model.mesh.getElementProperties(t)[0] for t in gmsh.model.mesh.getElements(3, e)[0]}
        self.assertEqual(kinds, {"Hexahedron 8", "Prism 6"})  # the hexahedra: the skin on the free faces
        xyz = gmsh.model.mesh.getNodes()[1].reshape(-1, 3)
        lo, hi = xyz.min(axis=0), xyz.max(axis=0)
        self.assertEqual(inner_free_faces([*lo, *(hi - lo)]), [])

    def test_swept_rebuilt_strand_cell_excitation_on_every_copy(self):
        """An Excitation on the far end faces of all 6 copies of a rebuilt (Standard-mode) strand cell, picked on the
        group's drawing: it lands on the copied swept mesh's end quads of each copy."""
        strand = self.shape_body("Strand", helix_pipe(10, 15, 1.2, ("circle", 0.45), frenet=False))
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 60, "count": 6}
        ring = objects.make_symmetric_group(self.study, [strand], rules=[rotate], name="Litz")
        air = objects.make_air_region(self.study, "Box", SizeMode="Padding")
        for side in objects.SIDES:
            setattr(air, f"Pad{side}", 3)
        self.study.MeshSizesGroup.DefaultMeshSize = 0.6
        item = cases.swept(self.study, [(strand, "")])
        item.PathSize, item.SectionSize = 0.4, 0.2
        (section,) = validation.swept_sections(self.study)[strand.Name]
        layer = objects.make_skin_layer(self.study, [(strand, section.start)], 0.2)
        layer.LayerDepth, layer.QuadLayers = 2.0, True
        objects.set_row_material(self.study, ring, 0, self.steel())
        objects.sync_parts(self.study)
        self.doc.recompute()
        top = max(f.CenterOfMass.z for f in ring.Shape.Faces)
        ends = [
            (i, f)
            for i, f in enumerate(ring.Shape.Faces, 1)
            if isinstance(f.Surface, Part.Plane) and abs(f.CenterOfMass.z - top) < 1e-6
        ]
        self.assertEqual(len(ends), 6)
        exc = objects.make_excitation(self.study, "End", [(ring, f"Face{i}") for i, _ in ends])
        self.doc.recompute()
        self.assertFalse(validation.errors(validation.validate(self.study)))
        path = jobwriter.write_job(self.study)
        r = subprocess.run([sys.executable, MESHER, path], capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        smat_id = int(self.study.SmatIds[f"{exc.Name}|{ring.Name}"])
        gmsh.initialize()
        self.addCleanup(gmsh.finalize)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(jobwriter.mesh_file(self.study))
        kinds = {}
        for e in gmsh.model.getEntitiesForPhysicalGroup(2, smat_id):
            for t, tags in zip(*gmsh.model.mesh.getElements(2, e)[:2]):
                name = gmsh.model.mesh.getElementProperties(t)[0]
                kinds[name] = kinds.get(name, 0) + len(tags)
        self.assertIn("Quadrilateral 4", kinds)  # the swept section's quads (the skin's), not new triangles
        self.assertEqual(sum(kinds.values()) % 6, 0)
        centres = [f.CenterOfMass for _, f in ends]
        hits = set()
        xyz = gmsh.model.mesh.getNodesForPhysicalGroup(2, smat_id)[1].reshape(-1, 3)
        for p in xyz:
            k = min(range(6), key=lambda c: (App.Vector(*p) - centres[c]).Length)
            self.assertLess((App.Vector(*p) - centres[k]).Length, 0.45 + 1e-4)  # on the end disc of copy k
            hits.add(k)
        self.assertEqual(hits, set(range(6)))

    def test_swept_entry_unchanged_outside_groups(self):
        self.swept_job()
        (entry,) = self.read_job()["swept"]
        self.assertNotIn("free_faces", entry)

    def test_skin_kept_for_unswept_body(self):
        """A body of a Swept Body item that is no sweep gets no swept entry, so it keeps its Skin Layer entry."""
        ball = self.shape_body("Ball", Part.makeSphere(5))
        bar = self.shape_body("Bar", Part.makeBox(10, 4, 40))
        cases.swept(self.study, [(ball, ""), (bar, "")])
        objects.make_skin_layer(self.study, [(ball, ""), (bar, "")], 1)
        (skin,) = jobwriter.skin_entries(self.study, {"Ball": [1], "Bar": [2]})
        self.assertEqual(skin["mat_ids"], [1])

    def test_swept_free_object_refused(self):
        cell, item = self.swept_sector()
        bar = self.block("Bar", (4, 4, 4), (40, 0, -2))
        item.References = [(cell, ""), (bar, "")]
        self.doc.recompute()
        self.assertEqual(
            self.swept_texts(item),
            [
                f"Swept Body {item.Label}: Bar is a free object; in a Study with Symmetric Groups only cell objects"
                " are swept."
            ],
        )

    def test_swept_cell_touching_part_of_a_copy(self):
        cell, item = self.swept_sector()
        # drawn at 45°..90°, so only its copy rotated by -45° touches the sector, over the half z < 0 of r = 21
        tooth = self.ring_piece("Tooth", 21, 25, -2, 0, start=45)
        rotate = {"kind": "rotate", "point": [0, 0, 0], "axis": [0, 0, 1], "step": 45, "count": 8}
        objects.make_symmetric_group(self.study, [tooth], rules=[rotate], name="Teeth")
        self.doc.recompute()
        shape = geometry.global_shape(cell)
        (n,) = [n for n, f in enumerate(shape.Faces, 1) if abs(getattr(f.Surface, "Radius", 0) - 21) < 1e-6]
        self.assertIn(
            f"Swept Body {item.Label}: Tooth touches only part of Sector.Face{n} of Sector; a swept body's faces must"
            " be touched whole or not at all.",
            self.swept_texts(item, "error"),
        )

    def test_skin_layer_quads_on_a_recombined_body_warns(self):
        """A recombined body gets the graded layer as quads, so only quad layers are lost; the depth is checked too."""
        self.make_2d_study()
        wire = self.disk("Wire", 2)
        objects.make_recombine(self.study, [wire])
        item = objects.make_skin_layer(self.study, [(wire, "")])
        item.LayerDepth = 1.0
        self.assertFalse(self.skin_texts(item))
        item.QuadLayers = True
        self.assertEqual(
            self.skin_texts(item),
            [f"Skin Layer {item.Label}: Wire is recombined; it gets the graded layer but no quad layers."],
        )
        item.LayerDepth = 3.0
        self.assertIn(
            f"Skin Layer {item.Label}: the layer (3 mm) is deeper than half of Wire (about 4 mm thick); the whole body"
            " is skin, so a Mesh Size of 0.5 mm on it does the same.",
            self.skin_texts(item),
        )

    def test_skin_layer_on_a_body_of_another_skin_layer_warns(self):
        self.make_2d_study()
        wire = self.disk("Wire", 5)
        first = objects.make_skin_layer(self.study, [(wire, "")])
        second = objects.make_skin_layer(self.study, [(wire, "")])
        self.assertFalse([t for t in self.problems() if t.startswith(f"Skin Layer {first.Label}:")])
        self.assertEqual(
            self.skin_texts(second),
            [
                f"Skin Layer {second.Label}: Wire already has Skin Layer {first.Label}; the smallest size wins, and"
                " only the first makes quad layers."
            ],
        )

    def test_refine_near_on_a_deleted_body_refers_to_nothing(self):
        self.box("A")
        b = self.box("B", 20)
        item = objects.make_refine_near(self.study, [(b, "Edge1")])
        self.doc.removeObject("B")
        self.doc.recompute()
        self.assertIn(
            f"Refine Near {item.Label} refers to nothing (were its bodies deleted?). Pick again or delete it.",
            self.problems(),
        )

    def test_refine_near_limit_to_an_unmeshed_body_warns(self):
        a, b, c = self.box("A"), self.box("B", 20), self.box("C", 40)
        self.assign([a])
        self.exclude(b)
        self.exclude(c)
        item = objects.make_refine_near(self.study, [(a, "Edge1")], limit_to=[b, c])
        warnings = self.problems(validation.WARNING)
        skipped = f"Refine Near {item.Label}: no body in Limit to is meshed by the Study; the refinement is skipped."
        self.assertEqual([w for w in warnings if w.startswith(f"Refine Near {item.Label}")], [skipped])
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertNotIn("refine", json.load(fh), "a Limit to with no meshed body would refine everywhere")
        item.LimitTo = [a, b]
        self.assertIn(
            f"Refine Near {item.Label}: B in Limit to is not meshed by the Study; it has no effect there.",
            self.problems(validation.WARNING),
        )

    def test_job_without_refine_near_has_no_refine_key(self):
        a = self.box("A")
        self.assign([a])
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertNotIn("refine", json.load(fh))

    def test_refine_near_goes_to_the_job(self):
        a, b = self.box("A"), self.box("B", 10)
        self.assign([a, b])
        objects.make_refine_near(self.study, [(a, "Edge1"), (a, "Vertex1"), (b, "")], 0.4, 4, 10, 0.5, limit_to=[a])
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            job = json.load(fh)
        ids = self.study.MatIds
        (entry,) = job["refine"]
        self.assertEqual(entry["name"], "RefineNear")
        self.assertEqual(len(entry["files"]), 2)
        self.assertTrue(all(os.path.exists(self.scratch(f)) for f in entry["files"]))
        self.assertEqual(entry["whole"], [int(ids[b.Name])])
        self.assertEqual(entry["limit_to"], [int(ids[a.Name])])
        self.assertEqual(
            (entry["fine"], entry["fine_distance"], entry["coarse"], entry["growth"]), (0.4, 0.5, 4.0, 10.0)
        )

    def test_job_without_air_grading_has_no_air_grading_key(self):
        a = self.box("A")
        self.assign([a])
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            self.assertNotIn("air_grading", json.load(fh))

    def test_air_grading_goes_to_the_job(self):
        a = self.box("A")
        self.assign([a])
        air = objects.make_air_region(self.study, "Box", Center=App.Vector(5, 5, 5), Length=30, Width=30, Height=30)
        self.doc.recompute()
        objects.make_mesh_size(self.study, 12.0, [(air, "")])
        objects.make_air_grading(self.study, growth=50.0)
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertEqual(
            job["air_grading"],
            [{"name": "AirGrading", "mat_ids": [int(self.study.MatIds[air.Name])], "growth": 50.0, "far": 12.0}],
        )

    def test_refine_near_leaves_out_limit_bodies_the_study_does_not_mesh(self):
        a, b = self.box("A"), self.box("B", 20)
        self.assign([a])
        self.exclude(b)
        objects.make_refine_near(self.study, [(a, "Edge1")], limit_to=[a, b])
        with open(jobwriter.write_job(self.study), encoding="utf-8") as fh:
            (entry,) = json.load(fh)["refine"]
        self.assertEqual(entry["limit_to"], [int(self.study.MatIds[a.Name])])

    def test_deleting_a_body_leaves_empty_items_that_refuse_the_mesh(self):
        a, b = self.box("A"), self.box("B", 10)
        self.assign([a, b])
        objects.make_excitation(self.study, "OnlyA", [(a, "Face1")])
        objects.make_excitation(self.study, "Both", [(a, "Face1"), (b, "Face2")])
        objects.make_mesh_size(self.study, 1.0, [(a, "")])
        objects.make_transfinite_body(self.study, [a], [(a, "Vertex1")])
        objects.make_transfinite_edges(self.study, 3, self.all_edges(a))
        objects.make_recombine(self.study, [a])
        self.doc.removeObject("A")
        self.doc.recompute()
        errors = self.problems(validation.ERROR)
        for kind in ("Excitation OnlyA", "Mesh Size MeshSize", "Transfinite Body", "Transfinite Edges", "Recombine"):
            self.assertTrue(any(e.startswith(kind) and "refers to nothing" in e for e in errors), (kind, errors))
        self.assertFalse(any("Both" in e for e in errors), "an item that keeps a body is fine")
        self.assertIn("Material assignment A: Steel has no body", self.problems(validation.WARNING)[0])
        with self.assertRaises(jobwriter.StudyError) as ctx:
            jobwriter.check(self.study)
        self.assertEqual(str(ctx.exception).count("refers to nothing"), 5, "every problem, not only the first")

    def test_items_on_bodies_the_study_does_not_mesh_are_a_warning(self):
        a, outside = self.box("A"), self.box("Outside", 20)
        self.exclude(outside)
        objects.make_recombine(self.study, [a, outside])
        self.assertEqual(self.problems(validation.ERROR), [])
        self.assertIn(
            "Recombine Recombine is not used for Outside, which is excluded from the Study.", self.problems("warning")
        )
        jobwriter.check(self.study)

    # --- Why a body is not meshed ---------------------------------------------

    def warnings_with(self, text):
        return [t for t in self.problems("warning") if text in t]

    def mat(self):
        return objects.display_name(objects.materials(self.study)[0])

    def cut_tool_case(self):
        coil = self.box("Coil", 10)
        _, air = self.air_cut_by(coil)
        return coil, air

    def made_from_case(self):
        box = self.box("Box", 0, 30)
        tool = self.box("Tool", 10)
        cut = self.doc.addObject("Part::Cut", "Cut")
        cut.Base, cut.Tool = box, tool
        self.doc.recompute()
        self.exclude(tool)
        return box, cut

    def air_shape_case(self):
        a = self.box("A")
        shape = self.box("Shape", 20, 30)
        air = objects.make_air_region(self.study, "Custom", Source=shape)
        return a, shape, air

    def drawing_case(self):
        cell = self.box("Cell")
        drawing = self.doc.addObject("Part::Mirroring", "Drawing")
        drawing.Source, drawing.Normal = cell, App.Vector(1, 0, 0)
        self.doc.recompute()
        group = objects.make_symmetric_group(self.study, [cell], name="Rotor")
        self.doc.recompute()
        return drawing, group

    def test_the_gate_says_a_body_is_excluded(self):
        a = self.box("A")
        self.exclude(a)
        self.assertEqual(
            objects.assignment_problem(self.study, [a]), "A is excluded from the Study: tick it in the Study panel."
        )
        self.assertEqual(geometry.not_meshed(self.study, a), ("excluded", None))

    def test_the_gate_says_a_body_is_a_cut_tool(self):
        coil, air = self.cut_tool_case()
        self.assertEqual(
            objects.assignment_problem(self.study, [coil]),
            "Coil is the tool of Air and is not meshed. To mesh it, make a Link to it.",
        )
        self.assertEqual(geometry.not_meshed(self.study, coil), ("cut tool", air))

    def test_the_gate_says_a_body_is_made_into_another(self):
        box, cut = self.made_from_case()
        self.assertEqual(
            objects.assignment_problem(self.study, [box]), "Box is not meshed on its own: Cut is made from it."
        )
        self.assertEqual(geometry.not_meshed(self.study, box), ("made from", cut))

    def test_the_gate_says_a_body_is_a_custom_air_shape(self):
        _, shape, air = self.air_shape_case()
        self.assertEqual(
            objects.assignment_problem(self.study, [shape]), f"Shape is the Custom shape of Air Region {air.Label}."
        )
        self.assertEqual(geometry.not_meshed(self.study, shape), ("air shape", air))

    def test_the_gate_says_a_body_is_the_drawing_of_a_group(self):
        drawing, group = self.drawing_case()
        self.assertEqual(
            objects.assignment_problem(self.study, [drawing]),
            f"Drawing is the drawing of Symmetric Group {group.Label}: pick its copies on the group.",
        )
        self.assertEqual(geometry.not_meshed(self.study, drawing), ("drawing", group))

    def test_the_gate_joins_the_texts_and_lets_meshed_bodies_through(self):
        a, b, c = self.box("A"), self.box("B", 10), self.box("C", 20)
        self.exclude(b, c)
        why = "is excluded from the Study: tick it in the Study panel."
        self.assertEqual(objects.assignment_problem(self.study, [a, b, c, b]), f"B {why} C {why}")
        self.assertIsNone(geometry.not_meshed(self.study, a))

    def test_a_material_on_an_excluded_body_is_warned_about(self):
        a = self.box("A")
        self.exclude(a)
        self.assign([a])
        self.assertIn(f"Material {self.mat()} is on A, which is excluded from the Study.", self.problems("warning"))

    def test_a_material_on_a_cut_tool_is_warned_about(self):
        coil, _ = self.cut_tool_case()
        self.assign([coil])
        self.assertIn(
            f"Material {self.mat()} is on Coil, the tool of Air, which is not meshed. To mesh it, make a Link to it.",
            self.problems("warning"),
        )

    def test_a_cut_tool_without_assignments_is_silent(self):
        self.cut_tool_case()
        self.assertFalse([p for p in validation.validate(self.study) if "Coil" in p.text])

    def test_a_material_on_a_consumed_body_is_warned_about(self):
        box, _ = self.made_from_case()
        self.assign([box])
        self.assertIn(
            f"Material {self.mat()} is on Box, which Cut is now made from: assign it to Cut.", self.problems("warning")
        )

    def test_a_material_on_a_custom_air_shape_is_not_warned_about(self):
        _, shape, _ = self.air_shape_case()
        self.assign([shape])
        self.assertFalse(self.warnings_with(f"Material {self.mat()} is on Shape"))

    def test_a_material_on_a_group_drawing_is_warned_about(self):
        drawing, group = self.drawing_case()
        self.assign([drawing])
        self.assertIn(
            f"Material {self.mat()} is on Drawing, the drawing of Symmetric Group {group.Label}:"
            " the group's parts take the Materials.",
            self.problems("warning"),
        )

    def test_an_item_on_an_excluded_body_is_warned_about(self):
        a, b = self.box("A"), self.box("B", 10)
        self.exclude(b)
        objects.make_recombine(self.study, [a, b])
        self.assertIn(
            "Recombine Recombine is not used for B, which is excluded from the Study.", self.problems("warning")
        )

    def test_an_item_on_a_cut_tool_is_warned_about(self):
        coil, _ = self.cut_tool_case()
        objects.make_recombine(self.study, [coil])
        self.assertIn(
            "Recombine Recombine is not used for Coil, the tool of Air, which is not meshed."
            " To mesh it, make a Link to it.",
            self.problems("warning"),
        )

    def test_an_item_on_a_consumed_body_is_warned_about(self):
        box, _ = self.made_from_case()
        objects.make_recombine(self.study, [box])
        self.assertIn(
            "Recombine Recombine is not used for Box, which Cut is now made from: put it on Cut.",
            self.problems("warning"),
        )

    def test_an_item_on_a_custom_air_shape_is_warned_about(self):
        _, shape, air = self.air_shape_case()
        objects.make_recombine(self.study, [shape])
        self.assertIn(
            f"Recombine Recombine is not used for Shape, the Custom shape of Air Region {air.Label}:"
            " put it on the Air Region.",
            self.problems("warning"),
        )

    def test_an_item_on_a_group_drawing_is_warned_about(self):
        drawing, group = self.drawing_case()
        objects.make_recombine(self.study, [drawing])
        self.assertIn(
            f"Recombine Recombine is not used for Drawing, the drawing of Symmetric Group {group.Label}:"
            " put it on the cell objects.",
            self.problems("warning"),
        )

    def test_a_link_that_is_not_one_body_is_warned_about_once(self):
        a = self.box("A")
        array = self.doc.addObject("App::Link", "Array")
        array.LinkedObject = a
        array.ElementCount = 2
        self.doc.recompute()
        text = "Array is not meshed: a Link is meshed only when it links one body."
        self.assertEqual(self.problems("warning").count(text), 1)
        (problem,) = [p for p in validation.validate(self.study) if p.text == text]
        self.assertEqual((problem.item, problem.refs), (array, [(array, "")]))

    def test_a_link_that_is_a_cut_tool_is_not_warned_about(self):
        array = self.link_array()
        cut = self.doc.addObject("Part::Cut", "Cut")
        cut.Base, cut.Tool = self.box("Base", 0, 30), array
        self.doc.recompute()
        self.assertIn(cut, objects.study_bodies(self.study))
        self.assertFalse(self.warnings_with("Array is not meshed: a Link"))

    def test_a_link_to_one_body_is_not_warned_about(self):
        self.coil_link()
        self.assertFalse(self.warnings_with("is not meshed: a Link"))

    def link_array(self):
        a = self.box("A")
        array = self.doc.addObject("App::Link", "Array")
        array.LinkedObject = a
        array.ElementCount = 2
        self.doc.recompute()
        return array

    def test_a_material_on_a_non_body_is_warned_about(self):
        array = self.link_array()
        self.assign([array])
        self.assertIn(f"Material {self.mat()} is on Array, which is not a body of the Study.", self.problems("warning"))

    def test_an_item_on_a_non_body_is_warned_about(self):
        array = self.link_array()
        objects.make_recombine(self.study, [array])
        self.assertIn(
            "Recombine Recombine is not used for Array, which is not a body of the Study.", self.problems("warning")
        )

    def test_an_excluded_cut_tool_gets_the_cut_tool_text(self):
        coil, air = self.cut_tool_case()  # the tree hides a cut tool: ticking it in the Study panel cannot help
        self.exclude(coil)
        self.assertEqual(geometry.not_meshed(self.study, coil), ("cut tool", air))
        self.assertEqual(
            objects.assignment_problem(self.study, [coil]),
            "Coil is the tool of Air and is not meshed. To mesh it, make a Link to it.",
        )

    def test_a_link_a_meshed_body_is_made_from_gets_no_link_warning(self):
        array = self.link_array()
        cut = self.doc.addObject("Part::Cut", "Cut")
        cut.Base, cut.Tool = array, self.box("Tool", 50)
        self.doc.recompute()
        self.assertIsNone(geometry.link_target(array))
        self.assertIn(cut, objects.study_bodies(self.study))
        self.assertIn(array.Name, geometry.inputs(cut))
        self.assertFalse(self.warnings_with("Array is not meshed: a Link"))

    def test_validation_lists_every_error(self):
        a = self.box("A")
        self.study.MeshSizesGroup.DefaultMeshSize = 0
        objects.make_mesh_size(self.study, 0.0, [(a, "Face1")])
        objects.make_excitation(self.study, "Gone", [])
        errors = self.problems(validation.ERROR)
        self.assertEqual(len(errors), 3, errors)

    def test_overlapping_bodies_are_an_error(self):
        for name, x in (("A", 0), ("B", 5), ("C", 10)):  # A and B overlap; A and C only touch
            self.box(name, x)
        errors = [e for e in self.problems(validation.ERROR) if "overlap" in e]
        self.assertEqual(len(errors), 2, errors)
        self.assertTrue(errors[0].startswith("Bodies A and B overlap by 500 mm³ near (7.5, 5, 5)."), errors[0])
        self.assertTrue(errors[1].startswith("Bodies B and C overlap"), errors[1])
        self.assertStudyError("Bodies A and B overlap")

    def test_overlapping_faces_are_an_error_in_2d(self):
        _, b, c = self.face("A"), self.face("B"), self.face("C")
        b.Placement.Base, c.Placement.Base = App.Vector(5, 5, 0), App.Vector(-10, 0, 0)  # C touches A
        study = self.replace_study()
        errors = [p.text for p in validation.validate(study) if "overlap" in p.text]
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(errors[0].startswith("Bodies A and B overlap by 25 mm² near (7.5, 7.5, 0)."), errors[0])

    def test_mesh_size_larger_than_a_thin_body_is_a_warning(self):
        wire = self.doc.addObject("Part::Cylinder", "Wire")
        wire.Radius, wire.Height = 0.45, 20
        self.doc.recompute()
        plate = self.box("Plate", 30)  # flat faces mesh at any size
        plate.Height = 0.5
        self.doc.recompute()
        (warning,) = [w for w in self.problems(validation.WARNING) if "thick" in w]
        self.assertTrue(warning.startswith("Mesh size 5 mm is larger than Wire is thick (about 0.88 mm)"), warning)
        objects.make_mesh_size(self.study, 0.5, [(wire, "")])
        self.assertEqual([w for w in self.problems(validation.WARNING) if "thick" in w], [])

    def test_body_a_sketch_only_references_is_meshed_with_the_face_aligned_to_it(self):
        coil = self.doc.addObject("Part::Feature", "Coil")
        coil.Shape = Part.makePlane(10, 10)
        aligned = self.sketched_face_aligned_to(coil)
        study = self.replace_study()
        self.assertEqual(objects.study_bodies(study), [coil, aligned])
        self.assertEqual(validation.errors(validation.validate(study)), [])

    def test_bodies_without_material_are_a_warning(self):
        self.box("A")
        self.assertEqual(
            self.problems(validation.WARNING), ["No material (the input file needs one for every body): A"]
        )

    def test_ids_come_back_after_undo_but_not_to_a_new_object_with_the_same_name(self):
        self.doc.UndoMode = 1
        a, _ = self.box("A"), self.box("B", 10)
        objects.make_excitation(self.study, "T", [(a, "Face1")])
        objects.update_ids(self.study)
        before = self.ids()
        self.doc.openTransaction("Delete A")
        self.doc.removeObject("A")
        self.doc.commitTransaction()
        objects.update_ids(self.study)  # e.g. a mesh run in between
        self.assertEqual(self.ids(), ({"B": "2"}, {}))
        self.doc.undo()
        objects.update_ids(self.study)
        self.assertEqual(self.ids(), before)
        self.doc.openTransaction("Delete A")
        self.doc.removeObject("A")
        self.doc.commitTransaction()
        objects.update_ids(self.study)
        new = self.box("A", 20)  # FreeCAD gives the free name A again
        self.assertEqual(new.Name, "A")
        objects.update_ids(self.study)
        self.assertEqual(self.ids()[0], {"B": "2", "A": "3"})

    def test_id_comes_back_when_a_body_returns_to_the_study(self):
        a, _ = self.box("A"), self.box("B", 10)
        objects.update_ids(self.study)
        self.exclude(a)
        objects.update_ids(self.study)
        self.assertEqual(self.ids()[0], {"B": "2"})
        self.box("C", 20)
        objects.set_excluded(self.study, [])
        objects.update_ids(self.study)
        self.assertEqual(self.ids()[0], {"B": "2", "C": "3", "A": "1"})

    def test_mesher_check_only_writes_nothing(self):
        self.sliced_coil()
        path = jobwriter.write_job(self.study)
        r = subprocess.run(
            [sys.executable, MESHER, path, "--check"], capture_output=True, encoding="utf-8", errors="replace"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CHECK OK", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "pre_geom.msh")))
        self.assertFalse(os.path.exists(self.scratch("mesh.vtk")))

    def test_mesher_check_only_finds_a_piece_that_cannot_be_structured(self):
        for two_d, script, shape in (
            (False, MESHER, lambda: Part.makeBox(20, 10, 10).fuse(Part.makeBox(10, 20, 10)).removeSplitter()),
            (True, MESHER2D, lambda: Part.makePlane(20, 10).fuse(Part.makePlane(10, 20)).removeSplitter()),
        ):
            with self.subTest(two_d=two_d):
                body = self.doc.addObject("Part::Feature", "L2" if two_d else "L")
                body.Shape = shape()
                self.doc.recompute()
                study = self.make_2d_study(body) if two_d else self.study
                objects.make_transfinite_body(study, [body])
                objects.make_transfinite_edges(study, 3, self.all_edges(body))
                path = jobwriter.write_job(study)
                r = subprocess.run(
                    [sys.executable, script, path, "--check"], capture_output=True, encoding="utf-8", errors="replace"
                )
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("ERROR: structured body", r.stderr)


if __name__ == "__main__":
    unittest.main()
