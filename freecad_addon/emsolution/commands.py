"""Toolbar and menu commands."""

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtWidgets

from . import airshapes, geometry, icon, objects, runner, studymaterials, taskpanels


def ask_study():
    dialog = QtWidgets.QDialog(Gui.getMainWindow())
    dialog.setWindowTitle("New EMSolution Study")
    layout = QtWidgets.QFormLayout(dialog)
    name = QtWidgets.QLineEdit("EMSolution Study")
    layout.addRow("Name", name)
    groups = {}
    for title, options in (("Dimension", ["3D", "2D"]), ("Movement", ["No movement", "Sliding motion"])):
        row = QtWidgets.QHBoxLayout()
        groups[title] = [QtWidgets.QRadioButton(option) for option in options]
        groups[title][0].setChecked(True)
        exclusive = QtWidgets.QButtonGroup(dialog)  # radios with one parent are otherwise a single group
        for button in groups[title]:
            exclusive.addButton(button)
            row.addWidget(button)
        layout.addRow(title, row)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)
    if dialog.exec() == QtWidgets.QDialog.Accepted:
        dimension, movement = (next(b.text() for b in groups[t] if b.isChecked()) for t in ("Dimension", "Movement"))
        return name.text().strip() or "EMSolution Study", dimension, movement
    return None


def ask_text(title, label, default):
    text, ok = QtWidgets.QInputDialog.getText(Gui.getMainWindow(), title, label, text=default)
    return text.strip() if ok and text.strip() else None


def warn(text):
    QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "EMSolution", text)


def active_study():
    return taskpanels.active_study()


def assignment_study():
    study = active_study()
    if study is None:
        warn("Select the Study you want to edit first.")
    return study


def _create(study, title, make):
    doc = study.Document
    doc.openTransaction(title)
    obj = make()
    taskpanels.attach_view_provider(obj)
    doc.commitTransaction()
    doc.recompute()
    return obj


def _create_and_edit(study, title, make):
    """Make the item and open its panel; the transaction stays open until OK or Cancel."""
    doc = study.Document
    doc.openTransaction(title)
    obj = make()
    taskpanels.attach_view_provider(obj)
    doc.recompute()
    Gui.Control.showDialog(taskpanels.ItemPanel(obj, new=True))


def gate(study, bodies, item_cls=None):
    """Warn and return False unless bodies can get assignments (of an item of class item_cls, which may refuse the
    air)."""
    problem = objects.assignment_problem(study, bodies) or objects.air_refusal(item_cls, bodies)
    if problem:
        warn(problem)
    return not problem


class _StudyCommand:
    def IsActive(self):
        return active_study() is not None and not Gui.Control.activeDialog()


class NewStudy:
    def GetResources(self):
        return {
            "Pixmap": icon("study"),
            "MenuText": "New Study",
            "ToolTip": "Create an EMSolution study in this document",
        }

    def IsActive(self):  # one Study per document
        doc = App.ActiveDocument
        return doc is not None and not objects.studies(doc) and not Gui.Control.activeDialog()

    def Activated(self):
        doc = App.ActiveDocument
        choice = ask_study()
        if choice is None:
            return
        label, dimension, movement = choice
        doc.openTransaction("New Study")
        study = objects.make_study(doc, dimension, label, movement)
        taskpanels.attach_view_provider(study)
        doc.commitTransaction()
        doc.recompute()
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(study)


class AssignMaterial(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("material"),
            "MenuText": "Assign Material",
            "ToolTip": "Add a Material from the Material Library: for the selected body, or for each of several",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        bodies = taskpanels.selected_bodies()
        groups = {g.Name: g for g in objects.symmetric_groups(study)}
        if groups and self.open_part(study, groups, bodies):
            return
        if not gate(study, bodies):
            return
        air = objects.air_material(study, bodies[0]) if len(bodies) == 1 and taskpanels.is_air(bodies[0]) else None
        if air is not None:  # an Air Region keeps its Material: edit that one
            Gui.Control.showDialog(taskpanels.MaterialPanel(air))
        elif len(bodies) > 1:
            taskpanels.ask_bulk_assignment(study, bodies)
        else:
            taskpanels.open_material_panel(study, [(b, "") for b in bodies])

    def open_part(self, study, groups, bodies):
        """True when the selection was about a Symmetric Group's drawing, whether or not it opened a panel: a click
        on a face of a copy opens the Material of that copy's part."""
        pieces, cancelled = taskpanels.selected_group_pieces(study)
        if not pieces:
            if cancelled:
                return True  # a Cancel in the question about a face of two solids
            if any(b.Name in groups for b, _ in taskpanels.selected_subs(("Face",))):
                warn("No part of the drawing has the selected face: click a face of a copy.")
                return True
            whole = [b for b in bodies if b.Name in groups]
            if whole:
                warn(f"Materials go on the parts of {objects.display_name(whole[0])}: click a face of a copy first.")
                return True
            return False
        found = [objects.part_of_pick(study, g, sub) for g, sub in pieces]
        if None in found:
            warn("No part of the drawing has the selected face: click a face of a copy.")
        elif any(m is None for m, _ in found):
            warn("This part has no Material yet: accept the Symmetric Group's panel first.")
        elif len({m.Name for m, _ in found}) > 1:
            warn("The Material of one part is edited at a time: click faces of one part.")
        else:
            group, (m, row) = groups[pieces[0][0].Name], found[0]
            Gui.Control.showDialog(taskpanels.MaterialPanel(m, row=(group, row)))
        return True


class AddExcitation(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("excitation"),
            "MenuText": "Excitation",
            "ToolTip": "Make the selected faces an excitation surface",
        }

    def IsActive(self):  # 2D Studies get field sources later
        study = active_study()
        return study is not None and study.Dimension == "3D" and not Gui.Control.activeDialog()

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        faces = taskpanels.selected_faces()
        if not faces:
            if any(taskpanels.is_air(b) for b, _ in taskpanels.selected_subs(("Face",))):
                return warn("An Air Region cannot be an Excitation: pick the faces of a body.")
            return warn("Select one or more faces first.")
        if not gate(study, [b for b, _ in faces]):
            return
        name = ask_text("Excitation", "Excitation name:", "Excitation")
        if name:
            _create(study, "Add Excitation", lambda: objects.make_excitation(study, name, faces))


class AddMeshSize(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("meshsize"),
            "MenuText": "Mesh Size",
            "ToolTip": "Set the mesh size of the selected bodies, faces, edges or vertices",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        refs = objects.to_cells(study, taskpanels.selected_mesh_refs())
        if gate(study, [b for b, _ in refs]):
            size = study.MeshSizesGroup.DefaultMeshSize.Value
            _create_and_edit(study, "Add Mesh Size", lambda: objects.make_mesh_size(study, size, refs))


class AddRefineNear(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("refinenear"),
            "MenuText": "Refine Near",
            "ToolTip": "Fine elements at the selected faces, edges, vertices or bodies, growing to a coarse size",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        refs = objects.to_cells(study, taskpanels.selected_mesh_refs())
        if gate(study, [b for b, _ in refs]):
            _create_and_edit(study, "Add Refine Near", lambda: objects.make_refine_near(study, refs))


class AddSkinLayer(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("skinlayer"),
            "MenuText": "Skin Layer",
            "ToolTip": "Fine elements inside conductors along their surface, sized from the skin depth",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        # whole conductors, or a swept body's section face (3D), as the panel picks them
        refs = taskpanels.picked_bodies(study) if study.Dimension == "2D" else taskpanels.picked_sections(study)
        if gate(study, [b for b, _ in refs], objects.SkinLayer):
            _create_and_edit(study, "Add Skin Layer", lambda: objects.make_skin_layer(study, refs))


class AddAirGrading(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("airgrading"),
            "MenuText": "Air Grading",
            "ToolTip": "Grow the air's element size from the bodies' surface sizes to a far size",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        refs = objects.to_cells(study, taskpanels.selected_mesh_refs())
        if not refs:  # nothing picked: the Study's Air Region
            return _create_and_edit(study, "Add Air Grading", lambda: objects.make_air_grading(study))
        if gate(study, [b for b, _ in refs]):
            _create_and_edit(study, "Add Air Grading", lambda: objects.make_air_grading(study, refs))


class AddAirRegion(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("airregion"),
            "MenuText": "Air Region",
            "ToolTip": "Add the air around the model: a box that fits the bodies, a sector or a body of your own",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        if objects.air_regions(study):
            return warn("This Study already has an Air Region.")
        doc = study.Document
        try:
            bodies = objects.air_sizing_bodies(study)  # the Study's bodies, then its groups
        except Exception as exc:  # a body not recomputed yet has no shape: start with the manual defaults
            App.Console.PrintWarning(f"EMSolution: the Air Region starts Manual, the bodies are not ready ({exc}).\n")
            bodies = []
        doc.openTransaction("Add Air Region")  # stays open until OK or Cancel
        lib = studymaterials.default_air_material(study)
        air = objects.make_air_region(study, "Box")
        if bodies:  # padding of 20 % on every side the shape offers, following the bodies
            airshapes.seed_padding(air, "Custom", "Box", airshapes.study_plane(study))
            air.SizeMode = "Padding"
        objects.assign(study, [air], lib, 0, name=objects.display_name(air))  # Cancel undoes the material too
        doc.recompute()
        Gui.Control.showDialog(taskpanels.AirRegionPanel(air, new=True))


class AddSlidingInterface(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("slidinginterface"),
            "MenuText": "Sliding Interface",
            "ToolTip": "Add the surface between the fixed and the moving air (Study with sliding motion)",
        }

    def IsActive(self):
        study = active_study()
        return study is not None and study.Movement == "Sliding motion" and not Gui.Control.activeDialog()

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        if not objects.air_regions(study) and not objects.is_grouped(study):  # with groups its radius places it
            return warn("Add an Air Region first.")
        doc = study.Document
        doc.openTransaction("Add Sliding Interface")  # stays open until OK or Cancel
        iface = objects.make_sliding_interface(study)  # Rotational with groups; else Linear in a Box Air Region
        doc.recompute()
        Gui.Control.showDialog(taskpanels.SlidingInterfacePanel(iface, new=True))


class AddTransfiniteBody(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("transfinitebody"),
            "MenuText": "Transfinite Body",
            "ToolTip": "Mesh the selected bodies as a structured grid; selected vertices become face corners",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        picks = taskpanels.picked_sections(study)  # a swept body's section face stays a face
        bodies = [b for b, _ in picks]
        if gate(study, bodies, objects.TransfiniteBody):
            if study.Dimension == "2D":  # clicked faces stay faces
                refs, corners = objects.split_corners(taskpanels.selected_face_picks(study, True))

                def make():
                    obj = objects.make_transfinite_body(study, [], corners)
                    obj.References = refs
                    return obj

            else:
                corners = taskpanels.mesh_picks(study, ("Vertex",))

                def make():
                    obj = objects.make_transfinite_body(study, [], corners)
                    obj.References = picks
                    return obj

            _create_and_edit(study, "Add Transfinite Body", make)


class AddSweptBody(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("sweptbody"),
            "MenuText": "Swept Body",
            "ToolTip": "Mesh bodies that are a cross-section moved along a path: hexahedra and prisms, long along the"
            " path and fine across",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        bodies = [b for b, _ in taskpanels.picked_bodies(study)]
        if gate(study, bodies, objects.SweptBody):
            _create_and_edit(study, "Add Swept Body", lambda: objects.make_swept_body(study, [(b, "") for b in bodies]))


class AddTransfiniteEdges(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("transfiniteedges"),
            "MenuText": "Transfinite Edges",
            "ToolTip": "Give the selected edges a fixed number of elements",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        edges = taskpanels.mesh_picks(study, ("Edge",))
        if gate(study, [b for b, _ in edges], objects.TransfiniteEdges):
            _create_and_edit(study, "Add Transfinite Edges", lambda: objects.make_transfinite_edges(study, 10, edges))


class AddRecombine(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("recombine"),
            "MenuText": "Recombine",
            "ToolTip": "Mesh the selected bodies with quads (2D) or quad faces and hexahedra (3D)",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        picks = taskpanels.picked_sections(study)  # a swept body's section face stays a face
        bodies = [b for b, _ in picks]
        if gate(study, bodies, objects.Recombine):
            if study.Dimension == "2D":  # clicked faces stay faces

                def make():
                    obj = objects.make_recombine(study, [])
                    obj.References = taskpanels.selected_face_picks(study, False)
                    return obj

            else:

                def make():
                    obj = objects.make_recombine(study, [])
                    obj.References = picks
                    return obj

            _create_and_edit(study, "Add Recombine", make)


class AddSymmetricGroup(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("symmetricmesh"),
            "MenuText": "Symmetric Group",
            "ToolTip": "Mesh the selected cell objects once and copy them by mirror, rotation and translation rules",
        }

    def Activated(self):
        study = assignment_study()
        if study is None:
            return
        cells = [b for b in taskpanels.selected_bodies() if not objects.is_study_object(b)]
        doc = study.Document
        doc.openTransaction("Add Symmetric Group")  # stays open until OK or Cancel
        try:
            obj = objects.make_symmetric_group(study, cells)
            doc.recompute()
            panel = taskpanels.SymmetricGroupPanel(obj, new=True)
        except Exception:
            doc.abortTransaction()
            doc.recompute()
            raise
        Gui.Control.showDialog(panel)


class ValidateStudy(_StudyCommand):
    def GetResources(self):
        return {
            "Pixmap": icon("validate"),
            "MenuText": "Validate Study",
            "ToolTip": "List every problem of the Study, then run the mesher's geometry checks without meshing",
        }

    def IsActive(self):
        return active_study() is not None and not runner.busy() and not Gui.Control.activeDialog()

    def Activated(self):
        study = active_study()
        if study is None:
            return warn("Select the Study you want to validate first.")
        Gui.Control.showDialog(taskpanels.ValidationPanel(study))


class RunMesh(_StudyCommand):
    def GetResources(self):
        return {"Pixmap": icon("runmesh"), "MenuText": "Run Mesh", "ToolTip": "Write the .msh file with Gmsh"}

    def IsActive(self):
        study = active_study()
        return (
            study is not None
            and not geometry.export_unavailable(study)
            and not runner.busy()
            and not Gui.Control.activeDialog()
        )

    def Activated(self):
        study = active_study()
        if study is None:
            return warn("Select the Study you want to mesh first.")
        runner.start(study)


COMMANDS = {
    "EMS_NewStudy": NewStudy(),
    "EMS_Material": AssignMaterial(),
    "EMS_Excitation": AddExcitation(),
    "EMS_MeshSize": AddMeshSize(),
    "EMS_RefineNear": AddRefineNear(),
    "EMS_SkinLayer": AddSkinLayer(),
    "EMS_AirGrading": AddAirGrading(),
    "EMS_AddAirRegion": AddAirRegion(),
    "EMS_AddSlidingInterface": AddSlidingInterface(),
    "EMS_TransfiniteBody": AddTransfiniteBody(),
    "EMS_SweptBody": AddSweptBody(),
    "EMS_TransfiniteEdges": AddTransfiniteEdges(),
    "EMS_Recombine": AddRecombine(),
    "EMS_SymmetricGroup": AddSymmetricGroup(),
    "EMS_Validate": ValidateStudy(),
    "EMS_RunMesh": RunMesh(),
}
STRUCTURED = ("EMS_TransfiniteBody", "EMS_SweptBody", "EMS_TransfiniteEdges", "EMS_Recombine")
REFINEMENTS = ("EMS_RefineNear", "EMS_SkinLayer", "EMS_AirGrading")


class StructuredMesh:
    """Toolbar dropdown of the structured mesh controls; the button keeps the last one used."""

    def GetCommands(self):
        return STRUCTURED

    def GetDefaultCommand(self):
        return 0

    def GetResources(self):
        return {
            "MenuText": "Structured Mesh",
            "ToolTip": "Transfinite Body, Swept Body, Transfinite Edges or Recombine",
        }

    def IsActive(self):
        return active_study() is not None and not Gui.Control.activeDialog()


class Refinement(StructuredMesh):
    """Toolbar dropdown of the mesh refinements."""

    def GetCommands(self):
        return REFINEMENTS

    def GetResources(self):
        return {
            "Pixmap": icon("refinement"),
            "MenuText": "Refinement",
            "ToolTip": "Refine Near, Skin Layer or Air Grading",
        }


COMMANDS["EMS_StructuredMesh"] = StructuredMesh()
COMMANDS["EMS_Refinement"] = Refinement()
for _name, _cmd in COMMANDS.items():
    Gui.addCommand(_name, _cmd)
NAMES = list(COMMANDS)

TOOLBARS = (
    ("EMSolution Study", ["EMS_NewStudy", "EMS_Material", "EMS_Excitation"]),
    ("EMSolution Air", ["EMS_AddAirRegion", "EMS_AddSlidingInterface"]),
    ("EMSolution Mesh", ["EMS_MeshSize", "EMS_Refinement", "EMS_StructuredMesh", "EMS_SymmetricGroup"]),
    ("EMSolution Run", ["EMS_Validate", "EMS_RunMesh"]),
)
# The toolbars' order, with the dropdown's commands listed one by one
MENU = [
    *["EMS_NewStudy", "EMS_Material", "EMS_Excitation", "Separator"],
    *["EMS_AddAirRegion", "EMS_AddSlidingInterface", "Separator"],
    *["EMS_MeshSize", *REFINEMENTS, *STRUCTURED, "EMS_SymmetricGroup", "Separator"],
    *["EMS_Validate", "EMS_RunMesh"],
]


def context_names(study, kinds):
    """Commands for a right click, given the Study and the kinds of picks: "Body", "Face", "Edge", "Vertex", plus
    "Air" when an Air Region is picked (it takes only a Material, a Mesh Size, a Refine Near and an Air Grading) and
    "Cell" when a model body is picked as a whole (a Symmetric Group's cell object)."""
    if study is None or not kinds:
        return []
    if "Air" in kinds:
        return ["EMS_Material", "EMS_MeshSize", "EMS_RefineNear", "EMS_AirGrading"]
    two_d = study.Dimension == "2D"
    out = []
    if kinds & {"Body", "Face"}:
        out.append("EMS_Material")
    if "Face" in kinds and not two_d:
        out.append("EMS_Excitation")
    out += ["Separator", "EMS_MeshSize", "EMS_RefineNear"] if out else ["EMS_MeshSize", "EMS_RefineNear"]
    parts = {"Edge", "Vertex"} if two_d else {"Face", "Edge", "Vertex"}  # a click on a body in 2D is a Face
    if (kinds & {"Body", "Cell"} or (two_d and "Face" in kinds)) and not kinds & parts:  # whole bodies: conductors
        out.insert(out.index("EMS_RefineNear") + 1, "EMS_SkinLayer")
    if "Body" in kinds or (two_d and "Face" in kinds):
        out += (
            ["EMS_TransfiniteBody", "EMS_Recombine"]
            if two_d
            else ["EMS_TransfiniteBody", "EMS_SweptBody", "EMS_Recombine"]
        )
    if "Edge" in kinds:
        out.append("EMS_TransfiniteEdges")
    if "Cell" in kinds:
        out.append("EMS_SymmetricGroup")
    return out


def context_menu():
    """The right-click commands for the current selection; [] outside a Study, or while a panel is open."""
    if Gui.Control.activeDialog():
        return []
    kinds = set()
    for sel in Gui.Selection.getSelectionEx():
        body = objects.pick_body(sel.Object)
        if body is None:
            continue
        subs = sel.SubElementNames
        kinds |= {k for k in ("Face", "Edge", "Vertex") if any(s.startswith(k) for s in subs)} if subs else {"Body"}
        if objects.is_air(body):
            kinds.add("Air")
        elif not subs and not objects.is_study_object(body):
            kinds.add("Cell")
    return context_names(active_study(), kinds)
