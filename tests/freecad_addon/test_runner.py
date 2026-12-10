"""runner: the finished mesh's element count from its VTK header, and a large mesh offered instead of loaded."""

import os

import gmsh

from emsolution import runner


def write_box_vtk(path, size):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", size)
        gmsh.model.mesh.generate(3)
        count = sum(len(tags) for tags in gmsh.model.mesh.getElements()[1])
        gmsh.option.setNumber("Mesh.Binary", 1)
        gmsh.write(path)
        return count
    finally:
        gmsh.finalize()


def test_vtk_cells_reads_the_count_from_the_header(tmp_path):
    path = os.path.join(str(tmp_path), "mesh.vtk")
    count = write_box_vtk(path, 0.2)
    assert count > 100 and runner.vtk_cells(path) == count


def test_vtk_cells_of_a_file_without_cells(tmp_path):
    path = os.path.join(str(tmp_path), "empty.vtk")
    with open(path, "w") as fh:
        fh.write("# vtk DataFile Version 2.0\nempty\nASCII\nDATASET UNSTRUCTURED_GRID\n")
    assert runner.vtk_cells(path) is None


class Run:
    cancelled, error, mesh_file = False, "", "C:/sim/pre_geom.msh"
    dialog = type("Dialog", (), {"loading": lambda self, text: None})()

    def __init__(self, skipped, notes=()):
        self.skipped, self.notes, self.shown = skipped, list(notes), 0

    def _close(self):
        pass

    def load_result(self):
        return self.skipped

    def show_mesh(self):
        self.shown += 1


def test_a_large_mesh_is_offered_with_the_notes(monkeypatch):
    offered, notified = [], []
    monkeypatch.setattr(runner, "notify", notified.append)
    monkeypatch.setattr(runner, "offer_mesh", lambda text: offered.append(text) or True)
    run = Run(655015, ["Poor elements  Core  3 of 120 have a minimum SICN below 0.1"])
    runner.MeshRun._finished(run, 0, None)
    assert run.shown == 1 and not notified
    assert "655,015 elements" in offered[0] and "Poor elements  Core" in offered[0], offered


def test_a_large_mesh_left_unshown_when_closed(monkeypatch):
    monkeypatch.setattr(runner, "notify", lambda text: None)
    monkeypatch.setattr(runner, "offer_mesh", lambda text: False)
    run = Run(300000)
    runner.MeshRun._finished(run, 0, None)
    assert run.shown == 0


def test_a_small_mesh_is_not_offered(monkeypatch):
    offered = []
    monkeypatch.setattr(runner, "notify", lambda text: None)
    monkeypatch.setattr(runner, "offer_mesh", offered.append)
    runner.MeshRun._finished(Run(None), 0, None)
    assert not offered
