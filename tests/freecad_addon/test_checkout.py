"""The add-on tests must exercise this checkout's add-on, not the copy FreeCAD has installed in its Mod folder."""

import os

import FreeCAD  # noqa: F401 - its start-up is what reorders sys.path

import emsolution
from emsolution import sweeps

ADDON = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "freecad_addon"))


def test_emsolution_is_this_checkout():
    for module in (emsolution, sweeps):
        assert os.path.normcase(os.path.realpath(module.__file__)).startswith(os.path.normcase(os.path.realpath(ADDON)))
