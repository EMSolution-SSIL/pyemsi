"""changes.count() and the geometry the Study panel works out once.
Run from the repo root: pixi run -e addon pytest tests/freecad_addon/test_changes.py"""

import unittest

import FreeCAD as App

from emsolution import changes, geometry, objects


class ChangesTest(unittest.TestCase):
    def setUp(self):
        self.doc = App.newDocument("Changes")

    def tearDown(self):
        App.closeDocument(self.doc.Name)

    def test_count_moves_on_changes_only(self):
        start = changes.count()
        self.assertEqual(changes.count(), start, "reading the count is not a change")
        box = self.doc.addObject("Part::Box", "Box")
        created = changes.count()
        self.assertGreater(created, start)
        box.Length = 20
        self.assertGreater(changes.count(), created)
        moved = changes.count()
        self.doc.recompute()
        self.assertGreater(changes.count(), moved)

    def test_study_geometry_takes_the_tree(self):
        study = objects.make_study(self.doc)
        self.doc.addObject("Part::Box", "A")
        self.doc.addObject("Part::Cylinder", "B")
        self.doc.recompute()
        nodes = geometry.tree(self.doc, study.Dimension)
        given = geometry.study_geometry(study, nodes)
        own = geometry.study_geometry(study)
        self.assertEqual([b.Name for b in given[0]], [b.Name for b in own[0]])
        self.assertEqual(given[1], own[1])
        self.assertEqual(sorted(b.Name for b in own[0]), ["A", "B"])


if __name__ == "__main__":
    unittest.main()
