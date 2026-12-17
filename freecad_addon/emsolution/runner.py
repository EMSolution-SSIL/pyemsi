"""Run mesher.py or mesher2d.py in a background process, stream its output, load the result."""

import json
import os
import sys
import time
from contextlib import contextmanager

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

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


LARGE_MESH = 200_000  # elements: a larger finished mesh is shown in FreeCAD only on request (drawing it takes seconds)


def vtk_cells(path):
    """The element count of the legacy VTK file path, from its CELLS header line (the data after it is not read);
    None when it has none."""
    with open(path, "rb") as fh:
        for _ in range(64):  # the header lines come first; points, binary, follow the POINTS line
            line = fh.readline()
            if not line:
                return None
            if line.startswith(b"POINTS"):
                count = int(line.split()[1])
                fh.seek(count * 3 * 8, os.SEEK_CUR)  # gmsh writes double coordinates
                fh.readline()  # the end of the binary block
                continue
            if line.startswith(b"CELLS"):
                return int(line.split()[1])
    return None


def large_mesh_text(count, mesh_file):
    """The message for a finished mesh too large to show at once."""
    return (
        f"The mesh is written to {mesh_file}: {count:,} elements.\n\n"
        "It is not shown in FreeCAD, as FreeCAD takes a while to draw a mesh this large. Show it anyway?"
    )


def offer_mesh(text):
    """Ask whether to show a large finished mesh; True for Show mesh. The GUI smoke test replaces it."""
    box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Information, "EMSolution", text, parent=Gui.getMainWindow())
    show = box.addButton("Show mesh", QtWidgets.QMessageBox.AcceptRole)
    box.addButton("Close", QtWidgets.QMessageBox.RejectRole)
    box.exec()
    return box.clickedButton() is show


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


class LogDialog(QtWidgets.QDialog):
    """A mesh run's window: what it does, the time taken, the mesher's and gmsh's output as it comes, and Cancel.
    Emits canceled when Cancel is pressed or the window is closed by the user."""

    canceled = QtCore.Signal()
    KEEP = 5000  # lines of output kept in the window; the Report view has them all

    def __init__(self, text):
        super().__init__(Gui.getMainWindow())
        self.setWindowTitle("EMSolution")
        self.setWindowModality(QtCore.Qt.WindowModal)
        self.resize(720, 420)
        layout = QtWidgets.QVBoxLayout(self)
        self.text = text
        self.label = QtWidgets.QLabel(text)
        layout.addWidget(self.label)
        bar = QtWidgets.QProgressBar()
        bar.setRange(0, 0)  # busy: the mesher does not say how far it is
        layout.addWidget(bar)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(self.KEEP)
        self.log.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        self.log.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        layout.addWidget(self.log)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Cancel)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.began = time.monotonic()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)
        self.partial = ""  # the last line, until its end arrives

    def _tick(self):
        self.label.setText(f"{self.text}  {time.monotonic() - self.began:.0f} s")

    def append(self, text):
        lines = (self.partial + text.replace("\r\n", "\n").replace("\r", "\n")).split("\n")
        self.partial = lines.pop()
        if lines:
            bottom = self.log.verticalScrollBar()
            follow = bottom.value() >= bottom.maximum() - 2  # keep following the end unless the user scrolled up
            self.log.appendPlainText("\n".join(lines))
            if follow:
                bottom.setValue(bottom.maximum())

    def loading(self, text):
        """The run is over and FreeCAD loads its result: say so (and nothing to cancel) before FreeCAD gets busy."""
        self.timer.stop()
        self.text = text
        self.label.setText(text)
        self.buttons.setEnabled(False)
        self.repaint()
        QtWidgets.QApplication.processEvents()

    def reject(self):
        if self.buttons.isEnabled():
            self.canceled.emit()

    def close(self):
        """Close for good (the run ended). QDialog.close would call reject, which only asks to cancel."""
        self.timer.stop()
        self.hide()
        self.deleteLater()
        return True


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
        self.dialog = LogDialog(self.TEXT)
        self.dialog.canceled.connect(self.cancel)
        self.proc = QtCore.QProcess()
        env = QtCore.QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")  # the mesher's lines reach the log as they are printed
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._stdout)
        self.proc.readyReadStandardError.connect(self._stderr)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._failed_to_start)
        self.proc.start(python_exe(), [script, job] + self.ARGS)
        self.dialog.show()

    def _stdout(self):
        text = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        App.Console.PrintMessage(text)
        self.dialog.append(text)

    def _stderr(self):
        text = bytes(self.proc.readAllStandardError()).decode(errors="replace")
        App.Console.PrintWarning(text)
        self.dialog.append(text)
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
        if not self.cancelled and code == 0:
            # FreeCAD is busy while it loads and draws a large mesh: the window says so until it is done
            self.dialog.loading("Loading the mesh into FreeCAD…")
            try:
                skipped = self.load_result()
            finally:
                self._close()
            if skipped:  # too large to show at once: the user decides
                text = large_mesh_text(skipped, self.mesh_file)
                if self.notes:
                    text += "\n\n" + notes_text(self.notes).replace("The mesh is loaded. ", "")
                if offer_mesh(text):
                    self.show_mesh()
            elif self.notes:  # NOTE: lines, as runner.check passes them on (spec section 6: poor elements are warned)
                notify(notes_text(self.notes))
            return
        self._close()
        if self.cancelled:
            notify("Meshing cancelled.")
        else:
            QtWidgets.QMessageBox.critical(
                Gui.getMainWindow(), "EMSolution", self.error or f"The mesher stopped with exit code {code}."
            )

    def show_mesh(self):
        """Load the finished mesh however large it is, the window saying so while FreeCAD is busy."""
        dialog = LogDialog("")
        dialog.show()
        dialog.loading("Loading the mesh into FreeCAD…")
        try:
            self.load_result(force=True)
        finally:
            dialog.close()

    def load_result(self, force=False):
        """Show the finished mesh in the Study's MeshResult. A mesh of more than LARGE_MESH elements is not loaded
        unless force: FreeCAD draws it for many seconds. Returns its element count then (an earlier MeshResult is
        emptied, not left showing an older mesh as if current), else None."""
        import Fem
        import FemGui  # noqa: F401  registers the view provider for FEM meshes

        doc = self.study.Document
        path = os.path.join(os.path.dirname(self.job), "mesh.vtk")
        count = vtk_cells(path)
        mesh_obj = self.study.MeshResult
        skipped = count is not None and count > LARGE_MESH and not force
        if skipped:
            if mesh_obj is not None:
                mesh_obj.FemMesh = Fem.FemMesh()
                doc.recompute()
        else:
            if mesh_obj is None:
                mesh_obj = doc.addObject("Fem::FemMeshObject", "MeshResult")
                self.study.addObject(mesh_obj)
                self.study.MeshResult = mesh_obj
            mesh_obj.FemMesh = Fem.read(path)
            doc.recompute()
        if force:
            return None
        folder, name = os.path.split(self.mesh_file)
        if self.rotor_file:
            name += " and " + os.path.basename(self.rotor_file)
        replaced = " (replaced existing file)" if self.replaced else ""
        App.Console.PrintMessage(
            f"{name} written to {folder} from Study {self.study.Label}{replaced}\n"
            'Input files read it with INPUT_MESH_FILE = "GMSH" (11).\n'
        )
        return count if skipped else None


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
