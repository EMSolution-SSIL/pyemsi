"""The rules of the 3D skin layers on cornered bodies (layerrules.py, a mesher module without gmsh). Run from the repo
root: pixi run -e addon pytest tests/freecad_addon/test_layerrules.py"""

import os
import sys

import numpy as np
import pytest

from .test_mesher import MESHER

sys.path.insert(0, os.path.dirname(MESHER))  # the mesher modules import their neighbours by bare name
import layerrules  # noqa: E402 - needs the path above


def test_mitre_one_face_is_its_normal():
    d, r = layerrules.mitre(np.array([[0.0, 0, 1]]), np.array([1.0]))
    assert d == pytest.approx([0, 0, 1]) and r == pytest.approx(0)


def test_mitre_box_corner():
    d, r = layerrules.mitre(np.eye(3), np.ones(3))
    assert d == pytest.approx([1, 1, 1]) and r == pytest.approx(0)


def test_mitre_face_and_cut_stays_in_the_cut():
    d, r = layerrules.mitre(np.array([[0.0, 0, 1], [1.0, 0, 0]]), np.array([1.0, 0.0]))
    assert d == pytest.approx([0, 0, 1]) and r == pytest.approx(0)


def test_mitre_patch_inside_a_face_has_residual_half():
    d, r = layerrules.mitre(np.array([[0.0, 0, 1], [0.0, 0, 1]]), np.array([1.0, 0.0]))
    assert r == pytest.approx(0.5)


def test_layerrules_imports_no_gmsh_and_no_freecad():
    src = open(layerrules.__file__).read()
    assert "import gmsh" not in src and "FreeCAD" not in src
