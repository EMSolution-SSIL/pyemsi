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


def test_material_angle():
    z, x = np.array([0.0, 0, 1]), np.array([1.0, 0, 0])
    assert layerrules.material_angle(z, x, np.array([-1.0, 0, 0])) == pytest.approx(90)  # a box edge
    assert layerrules.material_angle(z, x, np.array([1.0, 0, 0])) == pytest.approx(270)  # an inner edge
    assert layerrules.material_angle(z, -x, np.array([1.0, 0, 0])) == pytest.approx(90)  # the box edge mirrored
    assert layerrules.material_angle(z, z, np.array([1.0, 0, 0])) == pytest.approx(180)
    a = np.radians(25)  # the sharp edge of an extruded wedge of 25 degrees: its faces y = 0 and the slanted one
    slanted = np.array([-np.sin(a), np.cos(a), 0])
    assert layerrules.material_angle(np.array([0.0, -1, 0]), slanted, x) == pytest.approx(25)


def test_reasons_take_the_limits():
    assert set(layerrules.REASONS) == {"sharp", "tip", "corner", "cut", "shared", "periodic"}
    assert f"{layerrules.SHARP_DEG}°" in layerrules.REASONS["sharp"]
    assert f"{layerrules.TIP_DEG}°" in layerrules.REASONS["tip"]
    assert f"{layerrules.CUT_DEG}°" in layerrules.REASONS["cut"]
    assert (layerrules.SHARP_DEG, layerrules.TIP_DEG, layerrules.CUT_DEG) == (30, 80, 30)
