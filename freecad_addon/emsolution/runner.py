"""Run mesher.py or mesher2d.py in a background process, stream its output, load the result."""

import json
import os
import sys
import time
from contextlib import contextmanager

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import jobwriter
from . import progress

MESHER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mesher.py")
MESHER_2D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mesher2d.py")
_run = None  # the active MeshRun; the reference also keeps it alive


def busy():
    return _run is not None


def python_exe():
    # Stock FreeCAD keeps python.exe in <home>\bin; a conda env (pixi, installer) in its root.
    for exe in (os.path.join(App.getHomePath(), "bin", "python.exe"), os.path.join(sys.prefix, "python.exe")):
        if os.path.exists(exe):
            return exe
    return exe


def notify(text):
    """Tell the user something about a finished run; the GUI smoke test replaces it."""
    QtWidgets.QMessageBox.information(Gui.getMainWindow(), "EMSolution", text)


def notes_text(notes):
    """The message for the notes of a mesh run: what the mesher fixed by itself, and the poor elements per part."""
    return "The mesh is loaded. The mesher noted:\n\n" + "\n".join("• " + n for n in notes)


SHOW_AFTER = 0.3  # seconds of work before the progress dialog shows: a quick check does not flash it


@contextmanager
def shown_progress(title):
    """A window-modal dialog with the step the checks inside the with block are at, the steps done, the time taken and
    a Cancel button, which raises progress.Cancelled out of the block. FreeCAD redraws at each step and tick."""
    dialog = QtWidgets.QProgressDialog(title, "Cancel", 0, 0, Gui.getMainWindow())
    dialog.setWindowTitle("EMSolution")
    dialog.setWindowModality(QtCore.Qt.WindowModal)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    dialog.setMinimumWidth(420)
    dialog.hide()
    began, shown = time.monotonic(), {"text": title, "detail": ""}

    def listener(text, done, total, detail):
        if text is not None:
            shown["text"] = text
        if detail is not None:
            shown["detail"] = detail
        if total:
            dialog.setMaximum(total)
            dialog.setValue(done)
        took = time.monotonic() - began
        lines = [shown["text"], shown["detail"], f"{took:.0f} s"]
        dialog.setLabelText("\n".join(line for line in lines if line))
        if not dialog.isVisible() and took >= SHOW_AFTER:
            dialog.show()
        QtWidgets.QApplication.processEvents()
        if dialog.wasCanceled():
            raise progress.Cancelled()

    try:
        with progress.listening(listener):
            yield
    finally:
        dialog.close()
        dialog.deleteLater()


def start(study):
    global _run
    try:
        with shown_progress("Checking the Study before meshing…"):
            job = jobwriter.write_job(study)
    except progress.Cancelled:
        return None
    except Exception as exc:  # StudyError, or anything the geometry export trips on
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "EMSolution", str(exc))
        return None
    _run = MeshRun(study, job)
    return _run


def check(study, done):
    """The mesher's geometry checks in the background, without meshing. Calls done(error, notes) at the end:
    error "" when the checks pass, None when cancelled; notes are what the mesher fixed by itself."""
    global _run
    try:
        with shown_progress("Preparing the geometry check…"):
            job = jobwriter.write_job(study)
    except progress.Cancelled:
        done(None, [])
        return None
    except Exception as exc:  # StudyError, or anything the geometry export trips on
        done(str(exc), [])
        return None
    _run = CheckRun(study, job, done)
    return _run


class MeshRun:
    ARGS = []
    TEXT = "Meshing…"

    def __init__(self, study, job):
        self.study, self.job = study, job
        self.cancelled = False
        self.error = ""
        self.notes = []
        with open(job, encoding="utf-8") as fh:
            data = json.load(fh)
        self.mesh_file = data["mesh_file"]
        self.rotor_file = data.get("rotor_file")  # sliding motion: the moving side's file
        script = MESHER_2D if data.get("dimension") == "2D" else MESHER
        self.replaced = os.path.exists(self.mesh_file)  # before the mesher starts
        self.dialog = QtWidgets.QProgressDialog(self.TEXT, "Cancel", 0, 0, Gui.getMainWindow())
        self.dialog.setWindowTitle("EMSolution")
        self.dialog.setWindowModality(QtCore.Qt.WindowModal)
        self.dialog.canceled.connect(self.cancel)
        self.proc = QtCore.QProcess()
        self.proc.readyReadStandardOutput.connect(self._stdout)
        self.proc.readyReadStandardError.connect(self._stderr)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._failed_to_start)
        self.proc.start(python_exe(), [script, job] + self.ARGS)
        self.dialog.show()

    def _stdout(self):
        App.Console.PrintMessage(bytes(self.proc.readAllStandardOutput()).decode(errors="replace"))

    def _stderr(self):
        text = bytes(self.proc.readAllStandardError()).decode(errors="replace")
        App.Console.PrintWarning(text)
        for line in text.splitlines():
            if line.startswith("ERROR:"):
                self.error = line[len("ERROR:") :].strip()
            elif line.startswith("NOTE:"):
                self.notes.append(line[len("NOTE:") :].strip())

    def cancel(self):
        self.cancelled = True
        self.proc.kill()

    def _failed_to_start(self, err):
        if err == QtCore.QProcess.FailedToStart:
            self.error = f"Could not start {python_exe()}"
            self._finished(-1, None)

    def _close(self):
        global _run
        _run = None
        self.dialog.canceled.disconnect(self.cancel)  # closing the dialog emits canceled
        self.dialog.close()

    def _finished(self, code, _status):
        self._close()
        if self.cancelled:
            notify("Meshing cancelled.")
        elif code != 0:
            QtWidgets.QMessageBox.critical(
                Gui.getMainWindow(), "EMSolution", self.error or f"The mesher stopped with exit code {code}."
            )
        else:
            self.load_result()
            if self.notes:  # NOTE: lines, as runner.check passes them on (spec section 6: poor elements are warned)
                notify(notes_text(self.notes))

    def load_result(self):
        import Fem
        import FemGui  # noqa: F401  registers the view provider for FEM meshes

        doc = self.study.Document
        mesh_obj = self.study.MeshResult
        if mesh_obj is None:
            mesh_obj = doc.addObject("Fem::FemMeshObject", "MeshResult")
            self.study.addObject(mesh_obj)
            self.study.MeshResult = mesh_obj
        mesh_obj.FemMesh = Fem.read(os.path.join(os.path.dirname(self.job), "mesh.unv"))
        doc.recompute()
        folder, name = os.path.split(self.mesh_file)
        if self.rotor_file:
            name += " and " + os.path.basename(self.rotor_file)
        replaced = " (replaced existing file)" if self.replaced else ""
        App.Console.PrintMessage(
            f"{name} written to {folder} from Study {self.study.Label}{replaced}\n"
            'Input files read it with INPUT_MESH_FILE = "GMSH" (11).\n'
        )


class CheckRun(MeshRun):
    """runner.check(): the mesher with --check; the result goes to done(), nothing is loaded."""

    ARGS = ["--check"]
    TEXT = "Checking the geometry…"

    def __init__(self, study, job, done):
        self.done = done
        super().__init__(study, job)

    def _finished(self, code, _status):
        self._close()
        if self.cancelled:
            self.done(None, self.notes)
        elif code != 0:
            self.done(self.error or f"The mesher stopped with exit code {code}.", self.notes)
        else:
            self.done("", self.notes)
