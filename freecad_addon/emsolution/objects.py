"""Study tree objects and the ID table. No GUI code here, apart from attaching view providers."""

import json
import math
import re

from . import skinring, symmetry

# Gmsh algorithm numbers; the first entry is the default
ALGORITHMS_2D = {"Frontal-Delaunay": 6, "Delaunay": 5, "MeshAdapt": 1, "Automatic": 2}
ALGORITHMS_3D = {"Delaunay": 1, "Frontal": 4, "HXT": 10}
RECOMBINATION_ALGORITHMS = {"Blossom": 1, "Simple": 0, "Blossom full-quad": 3, "Simple full-quad": 2}


def clean(text):
    return re.sub(r"[^A-Za-z0-9_-]", "_", text)


def display_name(item):
    return getattr(item, "GroupName", "") or item.Label


def volume_name(body):
    """MAT_NAME and the volume's mesh group name: a body's Label, an Air Region's typed name."""
    return clean(display_name(body))


def item_name(item, body):
    """An excitation's surface group name on one body."""
    return f"{clean(display_name(item))}_{clean(body.Label)}"


def ref_label(body, sub):
    return f"{display_name(body)}.{sub}" if sub else display_name(body)


NO_MATERIAL = "— none —"


class _Proxy:
    def dumps(self):
        return None

    def loads(self, state):
        return None


class Folder(_Proxy):
    """A study folder with a fixed Label."""

    LABEL = ""

    def __init__(self, obj):
        obj.Proxy = self

    def onBeforeChangeLabel(self, obj, new_label):
        return self.LABEL  # FreeCAD uses the returned text instead of the typed one


class MaterialLibraryFolder(Folder):
    LABEL = "Material Library"


class MaterialsFolder(Folder):
    LABEL = "Materials"


class ExcitationsFolder(Folder):
    LABEL = "Excitations"


class MeshSizesFolder(Folder):
    """Also holds the mesh settings that apply to the whole study."""

    LABEL = "Mesh Sizes"

    def __init__(self, obj):
        super().__init__(obj)
        add = obj.addProperty
        add("App::PropertyLength", "DefaultMeshSize", "Mesh", "Mesh size for bodies without a Mesh Size item")
        obj.DefaultMeshSize = 5.0
        add("App::PropertyEnumeration", "SurfaceAlgorithm", "Mesh", "Gmsh algorithm for the faces")
        obj.SurfaceAlgorithm = list(ALGORITHMS_2D)
        add("App::PropertyEnumeration", "VolumeAlgorithm", "Mesh", "Gmsh algorithm for the volumes")
        obj.VolumeAlgorithm = list(ALGORITHMS_3D)
        add("App::PropertyFloatConstraint", "SizeFactor", "Mesh", "Multiplies every mesh size")
        obj.SizeFactor = (1.0, 0.01, 100.0, 0.1)
        add("App::PropertyLength", "MinSize", "Mesh", "Smallest element size, 0 = no limit")
        add("App::PropertyLength", "MaxSize", "Mesh", "Largest element size, 0 = no limit")
        add("App::PropertyIntegerConstraint", "SmoothingSteps", "Mesh", "Smoothing passes over the face meshes")
        obj.SmoothingSteps = (1, 0, 100, 1)
        add("App::PropertyBool", "OptimizeNetgen", "Mesh", "Improve element quality with Netgen (slower)")
        add_recombination_algorithm(obj)

    def onDocumentRestored(self, obj):
        add_recombination_algorithm(obj)  # documents saved before the Recombine item existed


def add_recombination_algorithm(folder):
    """Adds the algorithm setting if missing; drops the old global Recombine switch."""
    if not hasattr(folder, "RecombinationAlgorithm"):
        folder.addProperty(
            "App::PropertyEnumeration",
            "RecombinationAlgorithm",
            "Mesh",
            "Gmsh recombination algorithm for bodies in Recombine items",
        )
        folder.RecombinationAlgorithm = list(RECOMBINATION_ALGORITHMS)
    if hasattr(folder, "Recombine"):
        folder.removeProperty("Recombine")


class AirRegionsFolder(Folder):
    LABEL = "Air Regions"


FOLDERS = (
    ("MaterialLibraryGroup", MaterialLibraryFolder),
    ("MaterialsGroup", MaterialsFolder),
    ("ExcitationsGroup", ExcitationsFolder),
    ("MeshSizesGroup", MeshSizesFolder),
    ("AirRegionsGroup", AirRegionsFolder),
)


SIZING_PROPERTIES = ("Excluded",)  # what decides study_bodies: a change refreshes the Air Regions' SizedBy
OLD_GEOMETRY_PROPERTIES = ("MainMode", "MainSource", "MainObjects", "MovingMode", "MovingSource", "MovingObjects")


def add_excluded(study):
    """The bodies and containers the user leaves out of the Study; added on first use and to older Studies."""
    if not hasattr(study, "Excluded"):
        study.addProperty("App::PropertyLinkListGlobal", "Excluded", "Geometry", "Bodies and containers not meshed")
        study.setEditorMode("Excluded", 2)  # edited in the Study panel


def set_excluded(study, objs):
    """Store objs as the Study's excluded bodies and containers, once each, in order."""
    study.Excluded = list({o.Name: o for o in objs}.values())


class Study(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyMap", "MatIds", "IDs", "Body Name -> MAT_ID")
        obj.addProperty("App::PropertyMap", "SmatIds", "IDs", "'Excitation Name|Body Name' -> SMAT_ID")
        obj.addProperty("App::PropertyInteger", "NextMatId", "IDs", "Next MAT_ID")
        obj.NextMatId = 1
        obj.addProperty("App::PropertyInteger", "NextSmatId", "IDs", "Next SMAT_ID")
        obj.NextSmatId = 1001
        for prop, _ in FOLDERS:
            add_folder_property(obj, prop)
        obj.addProperty("App::PropertyLink", "MeshResult", "EMSolution", "")
        add_id_memory(obj)
        for prop in ("MatIds", "SmatIds", "NextMatId", "NextSmatId"):
            obj.setEditorMode(prop, 1)  # read-only: edit through the ID table
        obj.setEditorMode("MeshResult", 2)  # hidden
        obj.addProperty("App::PropertyEnumeration", "Dimension", "Setup")
        obj.Dimension = ["3D", "2D"]
        obj.setEditorMode("Dimension", 1)  # choose at creation; assignments depend on it
        obj.addProperty("App::PropertyEnumeration", "Movement", "Setup")
        obj.Movement = ["No movement", "Sliding motion"]
        add_excluded(obj)

    def onChanged(self, obj, prop):
        if (
            prop in SIZING_PROPERTIES
            and not obj.Document.Restoring
            and getattr(obj, "AirRegionsGroup", None) is not None
        ):
            safe_refresh_sized_by(obj)

    def onDocumentRestored(self, obj):
        ensure_folders(obj)  # Studies saved before a folder existed
        if hasattr(obj, "MshVersion"):
            obj.removeProperty("MshVersion")  # EMSolution reads only Gmsh 4.1
        for prop in OLD_GEOMETRY_PROPERTIES:  # the whole document is the geometry now; no conversion
            if hasattr(obj, prop):
                obj.removeProperty(prop)
        add_excluded(obj)


def add_folder_property(study, prop):
    study.addProperty("App::PropertyLink", prop, "EMSolution", "")
    study.setEditorMode(prop, 2)  # hidden


def ensure_folders(study):
    """Adds the folders the Study lacks, also to Studies saved before they existed."""
    for prop, cls in FOLDERS:
        if not hasattr(study, prop):
            add_folder_property(study, prop)
        if getattr(study, prop) is None:
            _make_folder(study, prop, cls)


def add_id_memory(study):
    """Added on first use, also to Studies saved before IDs were remembered."""
    if not hasattr(study, "IdOwners"):
        study.addProperty("App::PropertyMap", "IdOwners", "IDs", "'table:key' -> 'object IDs:ID', also after removal")
        study.setEditorMode("IdOwners", 2)  # hidden


class _Named(_Proxy):
    """GroupName holds the typed name: FreeCAD renames a Label that is already taken."""

    def add_group_name(self, obj):
        obj.addProperty("App::PropertyString", "GroupName", "EMSolution", "Name used in the mesh group names")

    def onChanged(self, obj, prop):
        if prop == "Label" and hasattr(obj, "GroupName") and not obj.Document.Restoring:
            obj.GroupName = obj.Label


class Material(_Proxy):
    """An assignment: one body (assign()) or a part of a Symmetric Group (sync_parts()), its Material Library entry and
    its potential region. Pieces and PieceCentres, on Materials saved by the older Symmetric Mesh, are ignored."""

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLinkGlobal", "Body", "EMSolution", "Body made of this material")
        self.add_group_name(obj)
        self.add_part(obj)
        obj.addProperty("App::PropertyLink", "LibraryMaterial", "EMSolution", "Material from the Material Library")
        obj.addProperty("App::PropertyIntegerConstraint", "Potential", "EMSolution", "POTENTIAL: 0 total, 1+ reduced")
        obj.Potential = (0, 0, 1000000, 1)

    @staticmethod
    def add_group_name(obj):
        """The typed name, used in the mesh group names; the Label is "<name>: <material>" (see assignment_label)."""
        obj.addProperty("App::PropertyString", "GroupName", "EMSolution", "Name used in the mesh group names")

    @staticmethod
    def add_part(obj):
        if not hasattr(obj, "PartKey"):
            obj.addProperty("App::PropertyString", "PartKey", "EMSolution", "Part of a Symmetric Group: its name")

    def onDocumentRestored(self, obj):
        self.add_part(obj)
        if not hasattr(obj, "GroupName"):  # saved before Materials were named: keep the mesh name they had
            name = display_name(obj.Body) if obj.Body is not None else obj.Label
            self.add_group_name(obj)
            obj.GroupName = name
            obj.Label = assignment_label(obj)
        obj.purgeTouched()


class SymmetricMesh(_Proxy):
    """The Symmetric Mesh item of an older version, which read its copies from the Mirror / Polar Array chain below its
    Top. It is kept so that those documents open: Validate asks for a Symmetric Group in its place."""


class SymmetricGroup(_Proxy):
    """Cell objects meshed once, with an ordered list of rules that copy them. Rules and Rows are JSON text (see
    rules_of, rows_of); Shape is the drawing of every copy, a compound that no boolean touches."""

    def __init__(self, obj):
        obj.Proxy = self
        obj.setEditorMode("Placement", 2)  # hidden: the drawing is in global coordinates
        add = obj.addProperty
        add("App::PropertyLinkListGlobal", "Cells", "EMSolution", "Cell objects: the only ones meshed")
        add("App::PropertyString", "Rules", "EMSolution", "Copy rules, JSON")
        add("App::PropertyString", "Rows", "EMSolution", "One row per cell object, or per block of a split one, JSON")
        obj.Rules = obj.Rows = "[]"
        for prop in ("Rules", "Rows"):
            obj.setEditorMode(prop, 2)  # hidden: edit in the panel

    def onDocumentRestored(self, obj):
        if hasattr(obj, "Side"):
            obj.removeProperty("Side")  # the side comes from the Sliding Interface now; no conversion

    def execute(self, obj):
        import FreeCAD as App
        import Part

        _unplaced(obj)
        shapes = []
        rules = rules_of(obj)
        try:
            if symmetry.copy_count(rules) <= symmetry.MAX_DRAWN:
                moves = symmetry.transforms(rules)
                rows = [row_pieces(obj, row) for row in rows_of(obj)]  # all the solids of a whole cell object
                if all(s is not None for s in rows):  # a cell that is gone leaves the drawing empty
                    shapes = [s.transformed(App.Matrix(*m)) for m in moves for pieces in rows for s in pieces]
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            shapes = []  # rules that cannot be read: validation says so
        obj.Shape = Part.makeCompound(shapes)


class LibraryMaterial(_Proxy):
    """A Study copy of a material: canonical ems_material JSON, edited in the Study."""

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyString", "Record", "EMSolution", "Canonical material JSON")
        obj.addProperty("App::PropertyString", "MaterialId", "EMSolution", "material_id in the record")
        obj.addProperty("App::PropertyString", "Family", "EMSolution", "Material family in the record")
        obj.setEditorMode("Record", 2)  # hidden: edit through the Material Library
        for prop in ("MaterialId", "Family"):
            obj.setEditorMode(prop, 1)

    def onChanged(self, obj, prop):
        if prop == "Record" and obj.Record and not obj.Document.Restoring:
            data = json.loads(obj.Record)
            obj.MaterialId = data["material_id"]
            obj.Family = data["identity"]["family"]
        elif prop == "Label" and getattr(obj, "Record", "") and not obj.Document.Restoring:
            data = json.loads(obj.Record)  # the record's name is the source; a tree rename writes it
            if data["identity"]["name"] != obj.Label:
                data["identity"]["name"] = obj.Label
                obj.Record = json.dumps(data, ensure_ascii=False, indent=2) + "\n"


class Excitation(_Named):
    def __init__(self, obj):
        obj.Proxy = self
        self.add_group_name(obj)
        obj.addProperty("App::PropertyLinkSubListGlobal", "References", "EMSolution", "Body faces of this excitation")


class MeshSize(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLength", "Size", "EMSolution", "Element size")
        obj.addProperty(
            "App::PropertyLinkSubListGlobal",
            "References",
            "EMSolution",
            "Bodies (empty sub-element), faces, edges and vertices meshed with this size",
        )


class RefineNear(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty(
            "App::PropertyLinkSubListGlobal", "References", "EMSolution", "Faces, edges and vertices to refine around"
        )
        obj.addProperty("App::PropertyLength", "FineSize", "EMSolution", "Element size next to the references")
        obj.addProperty("App::PropertyLength", "FineDistance", "EMSolution", "Distance over which the fine size holds")
        obj.addProperty("App::PropertyLength", "CoarseSize", "EMSolution", "Element size far from the references")
        obj.addProperty("App::PropertyLength", "GrowthDistance", "EMSolution", "Distance over which the size grows")
        obj.addProperty("App::PropertyLinkListGlobal", "LimitTo", "EMSolution", "Bodies the refinement is limited to")


class AirGrading(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty(
            "App::PropertyLinkSubListGlobal", "References", "EMSolution", "The air whose element size grows"
        )
        obj.addProperty(
            "App::PropertyLength",
            "GrowthDistance",
            "EMSolution",
            "Distance over which the air's size grows to the far size",
        )
        obj.addProperty(
            "App::PropertyLength", "FarSize", "EMSolution", "Element size far from the bodies; 0 = the air's own size"
        )


class SkinLayer(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty(
            "App::PropertyLinkSubListGlobal", "References", "EMSolution", "Conductors with a skin layer (whole bodies)"
        )
        obj.addProperty("App::PropertyLength", "SkinDepth", "EMSolution", "Skin depth δ")
        obj.addProperty(
            "App::PropertyFloatConstraint",
            "ElementsPerDepth",
            "EMSolution",
            "Elements per skin depth; fine size = δ / this",
        )
        obj.ElementsPerDepth = (2.0, 0.01, 1000.0, 0.5)
        obj.addProperty(
            "App::PropertyFloatConstraint", "LayerDepth", "EMSolution", "How deep the layer reaches, in skin depths"
        )
        obj.LayerDepth = (3.0, 0.01, 1000.0, 0.5)
        self.add_growth_ratio(obj)
        self.add_surface_size(obj)
        obj.addProperty(
            "App::PropertyBool",
            "QuadLayers",
            "EMSolution",
            "Quad layers (2D) along the surface, also around its corners where the outline is lines and circular arcs,"
            " or parallel layers (3D) along its surface; on the section face of a swept body, or on a swept closed"
            " ring, quad rows along the smooth outline of the section",
        )
        obj.addProperty("App::PropertyFloat", "Frequency", "EMSolution", "Calculator: frequency in Hz")
        obj.Frequency = 50.0
        obj.addProperty("App::PropertyFloat", "Conductivity", "EMSolution", "Calculator: conductivity in S/m")
        obj.Conductivity = 5.8e7
        obj.addProperty("App::PropertyFloat", "RelativePermeability", "EMSolution", "Calculator: relative permeability")
        obj.RelativePermeability = 1.0

    @staticmethod
    def add_growth_ratio(obj):
        if not hasattr(obj, "GrowthRatio"):
            obj.addProperty(
                "App::PropertyFloatConstraint",
                "GrowthRatio",
                "EMSolution",
                "Each layer is this many times as high as the one before it (quad, parallel and swept layers; not the"
                " graded triangles)",
            )
            obj.GrowthRatio = (1.2, 1.0, 5.0, 0.05)

    @staticmethod
    def add_surface_size(obj):
        if not hasattr(obj, "SurfaceSize"):
            obj.addProperty(
                "App::PropertyLength",
                "SurfaceSize",
                "EMSolution",
                "Element length along the surface where quad or parallel layers are built; 0 = the first layer height",
            )
            obj.SurfaceSize = 0

    def onDocumentRestored(self, obj):
        self.add_growth_ratio(obj)
        self.add_surface_size(obj)
        # FreeCAD does not save a FloatConstraint's limits; a ratio below 1 would never let the meshers' loops end
        obj.GrowthRatio = (min(max(obj.GrowthRatio, 1.0), 5.0), 1.0, 5.0, 0.05)
        obj.purgeTouched()


class SweptBody(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty(
            "App::PropertyLinkSubListGlobal",
            "References",
            "EMSolution",
            "Bodies meshed by sweeping their cross-section",
        )
        obj.addProperty(
            "App::PropertyLinkSubListGlobal",
            "StartFace",
            "EMSolution",
            "The section face of each solid: the flat end face the sweep starts from",
        )
        obj.addProperty(
            "App::PropertyLength", "PathSize", "EMSolution", "Element length along the path; 0 = the body's size"
        )
        obj.addProperty(
            "App::PropertyLength",
            "SectionSize",
            "EMSolution",
            "Element size in the cross-section away from the skin; 0 = the body's size",
        )


class TransfiniteBody(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty(
            "App::PropertyLinkSubListGlobal", "References", "EMSolution", "Bodies meshed as a structured grid"
        )
        obj.addProperty(
            "App::PropertyLinkSubListGlobal",
            "Corners",
            "EMSolution",
            "Vertices used as corners of faces with more than 4 boundary points",
        )


class TransfiniteEdges(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty(
            "App::PropertyLinkSubListGlobal", "References", "EMSolution", "Edges with a fixed element count"
        )
        obj.addProperty("App::PropertyIntegerConstraint", "Elements", "EMSolution", "Elements on each edge")
        obj.Elements = (10, 1, 100000, 1)
        obj.addProperty("App::PropertyEnumeration", "Distribution", "EMSolution", "Node spacing along the edge")
        obj.Distribution = ["Uniform", "Bump"]
        obj.addProperty(
            "App::PropertyFloat", "BumpCoefficient", "EMSolution", "Gmsh Bump coefficient; below 1 refines both ends"
        )
        obj.BumpCoefficient = 0.5


class Recombine(_Proxy):
    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty(
            "App::PropertyLinkSubListGlobal",
            "References",
            "EMSolution",
            "Bodies meshed with quads (2D) or quad faces and hexahedra (3D)",
        )


def _unplaced(obj):
    """Reset the Placement of an object its properties place: a moved Placement would detach its Shape from the
    mesh, which is built from the properties."""
    import FreeCAD as App

    if obj.Placement != App.Placement():
        obj.Placement = App.Placement()


SIDES = ("XPlus", "XMinus", "YPlus", "YMinus", "ZPlus", "ZMinus")
PADDING_PROPERTIES = (
    ["SizeMode"]
    + [f"Pad{s}Percent" for s in SIDES]
    + [f"Pad{s}" for s in SIDES]
    + ["PadOuterPercent", "PadInnerPercent", "PadOuter", "PadInner", "InnerFromBodies", "SizedBy", "SizedByContainers"]
)
SIZE_PROPERTIES = ("Center", "Length", "Width", "Height", "InnerRadius", "OuterRadius", "ZMin")


def add_padding(air):
    """Adds the padding properties the Air Region lacks (Manual size, zero padding), also to documents saved before."""
    add = air.addProperty
    if not hasattr(air, "SizeMode"):
        add("App::PropertyEnumeration", "SizeMode", "Padding", "Manual: the size properties; Padding: from the bodies")
        air.SizeMode = ["Manual", "Padding"]
    for side in SIDES:
        axis, sign = side[0], "+" if side.endswith("Plus") else "-"
        if not hasattr(air, f"Pad{side}Percent"):
            add(
                "App::PropertyFloat", f"Pad{side}Percent", "Padding", f"Padding on the {sign}{axis} side, % of the size"
            )
        if not hasattr(air, f"Pad{side}"):
            add("App::PropertyLength", f"Pad{side}", "Padding", f"Padding on the {sign}{axis} side, added to the %")
    for name, text in (("Outer", "outer radius"), ("Inner", "inner radius")):
        if not hasattr(air, f"Pad{name}Percent"):
            add("App::PropertyFloat", f"Pad{name}Percent", "Padding", f"Padding of the {text}, % of the outer radius")
        if not hasattr(air, f"Pad{name}"):
            add("App::PropertyLength", f"Pad{name}", "Padding", f"Padding of the {text}, added to the %")
    if not hasattr(air, "InnerFromBodies"):
        add(
            "App::PropertyBool", "InnerFromBodies", "Padding", "Sector: ring from the bodies' inner radius, else a disc"
        )
    if not hasattr(air, "SizedBy"):
        add("App::PropertyLinkListGlobal", "SizedBy", "Padding", "Bodies that size the air in Padding mode")
        air.setEditorMode("SizedBy", 2)  # hidden
    if not hasattr(air, "SizedByContainers"):
        add("App::PropertyLinkListGlobal", "SizedByContainers", "Padding", "Parts that place the bodies in SizedBy")
        air.setEditorMode("SizedByContainers", 2)  # hidden
    set_size_modes(air)


def set_size_modes(air):
    """The size properties are read-only in Padding mode: the recompute writes them."""
    mode = 1 if air.SizeMode == "Padding" else 0
    for name in SIZE_PROPERTIES:
        air.setEditorMode(name, mode)


def dependents_of(air):
    """Names of the objects outside the Study that depend on the Air Region (an expression, a Boolean)."""
    try:
        air.OutListRecursive  # raises on a cycle through the links, e.g. a reader moved into a linked container
        found = air.InListRecursive
    except IndexError:  # a cycle through the links already: look again without them
        air.SizedBy, air.SizedByContainers = [], []
        found = air.InListRecursive
    return {o.Name for o in found if not is_study_object(o)}


def containers_of(bodies):
    """The containers that place the bodies (App::Part, PartDesign Body: GeoFeatureGroups), innermost first. Moving
    one moves its bodies without changing them."""
    found = {}
    for body in bodies:
        parent = body.getParentGeoFeatureGroup()
        while parent is not None:
            found.setdefault(parent.Name, parent)
            parent = parent.getParentGeoFeatureGroup()
    return list(found.values())


def refresh_sized_by(study):
    """SizedBy of each Air Region: air_sizing_bodies in Padding mode, none in Manual mode; SizedByContainers: the
    containers that place them, so that moving one recomputes the air. A body that depends on the air would close a
    cycle (and links make study_bodies see the bodies as made from each other): then no body; a container that
    depends on the air is left out. Only a change is written."""
    airs = air_regions(study)
    padding = [a for a in airs if a.SizeMode == "Padding"]
    loops = {a.Name: dependents_of(a) for a in padding}
    try:
        bodies = air_sizing_bodies(study) if padding else []
    except IndexError:  # a cycle through the links: the bodies are the Study's own, look again without them
        for air in padding:
            air.SizedBy, air.SizedByContainers = [], []
        bodies = air_sizing_bodies(study)
    tangled = [a for a in padding if loops[a.Name] & {b.Name for b in bodies} and (a.SizedBy or a.SizedByContainers)]
    if tangled:  # study_bodies must not follow the links: look again without them
        for air in tangled:
            air.SizedBy, air.SizedByContainers = [], []
        bodies = air_sizing_bodies(study)
    names = {b.Name for b in bodies}
    for air in airs:
        want = bodies if air in padding and not names & loops[air.Name] else []
        if [o.Name for o in air.SizedBy] != [o.Name for o in want]:
            air.SizedBy = want
        places = [c for c in containers_of(want) if c.Name not in loops.get(air.Name, ())]
        if [o.Name for o in air.SizedByContainers] != [o.Name for o in places]:
            air.SizedByContainers = places


def safe_refresh_sized_by(study):
    """refresh_sized_by for a change event: a body not recomputed yet has no shape, and raising there would leave the
    change half made. The failure is a console warning; Validate and Run Mesh refresh again. True if it worked."""
    try:
        refresh_sized_by(study)
    except Exception as exc:
        import FreeCAD as App

        App.Console.PrintWarning(f"EMSolution: Air Region not linked to the bodies yet ({exc}); Validate retries.\n")
        return False
    return True


def dependent_body(air, study):
    """The first of the Study's bodies that depends on the Air Region (so it cannot size it), or None."""
    loops = dependents_of(air)
    return next((b for b in air_sizing_bodies(study) if b.Name in loops), None)


def drop_size_formulas(air):
    """Padding writes some of the size properties: a formula on one of them would fight the recompute. Removes those
    formulas, with a console message; a formula on a size Padding leaves manual (Sector angles) stays."""
    import FreeCAD as App
    from . import airshapes

    study = owner_study(air)
    plane = airshapes.study_plane(study) if study is not None else "3D"
    written = airshapes.padded_properties(air.AirShape, plane)
    dropped = [path for path, _ in air.ExpressionEngine if path.lstrip(".").split(".")[0] in written]
    for path in dropped:
        air.setExpression(path, None)
    if dropped:
        names = ", ".join(dict.fromkeys(path.lstrip(".") for path in dropped))
        App.Console.PrintMessage(
            f"EMSolution: Air Region {display_name(air)}: Padding computes {names}; their formulas were removed.\n"
        )


def _differs(current, value):
    """True if the property value current is not the new size value (a float in mm, or a Vector for Center)."""
    if hasattr(value, "x"):
        return (current - value).Length > 1e-9
    return abs(getattr(current, "Value", current) - value) > 1e-9


class AirRegion(_Named):
    """The outer shape of the air around the model; the mesher fills it. Shape is built from the properties."""

    def __init__(self, obj):
        obj.Proxy = self
        self.add_group_name(obj)
        obj.setEditorMode("Placement", 2)  # hidden: the properties place the air
        add = obj.addProperty
        add("App::PropertyEnumeration", "AirShape", "Air", "Outer shape of the air")
        obj.AirShape = ["Box", "Sector", "Custom"]
        add("App::PropertyVector", "Center", "Air", "Centre of a Box")
        add("App::PropertyLength", "Length", "Air", "Box size along x")
        add("App::PropertyLength", "Width", "Air", "Box size along y (z in a ZX plane study)")
        add("App::PropertyLength", "Height", "Air", "Box size along z; height of a 3D Sector")
        for prop in ("Length", "Width", "Height"):
            setattr(obj, prop, 100.0)
        add("App::PropertyLength", "InnerRadius", "Air", "Inner radius of a Sector")
        add("App::PropertyLength", "OuterRadius", "Air", "Outer radius of a Sector")
        obj.OuterRadius = 100.0
        add("App::PropertyAngle", "StartAngle", "Air", "Sector start angle about the Z axis")
        add("App::PropertyAngle", "EndAngle", "Air", "Sector end angle about the Z axis")
        obj.EndAngle = 360.0
        add("App::PropertyDistance", "ZMin", "Air", "Bottom of a 3D Sector")
        obj.ZMin = -50.0
        add("App::PropertyLinkGlobal", "Source", "Air", "Body that gives a Custom shape")
        add_padding(obj)

    def execute(self, obj):
        from . import airshapes

        study = owner_study(obj)
        plane = airshapes.study_plane(study) if study else "3D"
        _unplaced(obj)
        if obj.SizeMode == "Padding":
            if not obj.SizedBy and study is not None:  # say why rather than "needs bodies"
                body = dependent_body(obj, study)
                if body is not None:
                    raise ValueError(
                        f"Air Region {display_name(obj)}: body {display_name(body)} depends on the Air Region;"
                        " it cannot size it."
                    )
            for name, value in airshapes.padded_size(obj, list(obj.SizedBy), plane).items():
                if _differs(getattr(obj, name), value):
                    setattr(obj, name, value)
        obj.Shape = airshapes.air_shape(obj, plane)

    def onChanged(self, obj, prop):
        super().onChanged(obj, prop)
        if obj.Document.Restoring or not hasattr(obj, "SizeMode"):
            return
        if prop in ("SizeMode", "AirShape") and obj.SizeMode == "Padding":
            drop_size_formulas(obj)
        if prop == "SizeMode":
            set_size_modes(obj)
            study = owner_study(obj)
            if study is not None:
                safe_refresh_sized_by(study)

    def onDocumentRestored(self, obj):
        obj.setEditorMode("Placement", 2)
        touched = "Touched" in obj.State
        add_padding(obj)  # documents saved before the padding existed
        if not touched:
            obj.purgeTouched()  # properties an old document lacked are no edit


AXES = ["X", "Y", "Z"]
MOVING_SIDES = {
    "Rotational": ["Inside", "Outside"],
    "Axial gap": ["Above", "Below"],
    "Linear": ["Positive", "Negative"],
}


class SlidingInterface(_Named):
    """The surface between the fixed and the moving air; it spans its Air Region. Shape is the slide surface."""

    def __init__(self, obj):
        obj.Proxy = self
        self.add_group_name(obj)
        obj.setEditorMode("Placement", 2)  # hidden: the properties place the surface
        add = obj.addProperty
        add("App::PropertyEnumeration", "Kind", "Sliding", "Rotational about the Z axis, Axial gap (3D) or Linear")
        obj.Kind = ["Rotational", "Axial gap", "Linear"]
        self._add_moving_side(obj)
        add("App::PropertyLink", "AirRegion", "Sliding", "Air Region the surface spans")
        add("App::PropertyLength", "Radius", "Sliding", "Radius of a Rotational interface")
        obj.Radius = 50.0
        add("App::PropertyDistance", "Position", "Sliding", "Normal-axis coordinate of an Axial gap or Linear plane")
        add("App::PropertyEnumeration", "NormalAxis", "Sliding", "Normal of a Linear interface")
        obj.NormalAxis = AXES
        obj.NormalAxis = "Y"
        add("App::PropertyEnumeration", "MotionAxis", "Sliding", "Motion direction of a Linear interface")
        obj.MotionAxis = AXES
        obj.MotionAxis = "X"
        add("App::PropertyIntegerConstraint", "Divisions", "Sliding", "SLIDE_NDIV: divisions along the motion")
        obj.Divisions = (90, 2, 100000, 2)
        add("App::PropertyIntegerConstraint", "CrossDivisions", "Sliding", "Divisions across the motion (3D)")
        obj.CrossDivisions = (10, 1, 100000, 1)

    @staticmethod
    def _add_moving_side(obj):
        obj.addProperty("App::PropertyEnumeration", "MovingSide", "Sliding", "Which side of the surface moves")
        obj.MovingSide = MOVING_SIDES[obj.Kind]

    def onChanged(self, obj, prop):
        super().onChanged(obj, prop)
        if prop == "Kind" and not obj.Document.Restoring and hasattr(obj, "MovingSide"):
            index = max(obj.getEnumerationsOfProperty("MovingSide").index(obj.MovingSide), 0)
            obj.MovingSide = MOVING_SIDES[obj.Kind]
            obj.MovingSide = MOVING_SIDES[obj.Kind][index]

    def execute(self, obj):
        from . import airshapes

        study = owner_study(obj)
        if study is not None and is_grouped(study):  # the radius alone places it, an Air Region or not
            if obj.Kind != "Rotational":
                raise ValueError(
                    f"Sliding Interface {display_name(obj)}: a symmetric Study slides Rotational only. {obj.Kind}"
                    " sliding with Symmetric Groups is not handled yet, a limit of the tool, not of the drawing."
                )
            import FreeCAD as App
            import Part

            _unplaced(obj)
            if study.Dimension == "3D":  # the cylinder over the z range of the drawings
                z0, z1 = _drawings_z(study)
                if z1 - z0 < 1e-6:  # flat drawings (cells that are faces): no cylinder, validation says why
                    obj.Shape = Part.Shape()
                else:
                    obj.Shape = Part.makeCylinder(obj.Radius.Value, z1 - z0, App.Vector(0, 0, z0)).Faces[0]
            else:
                obj.Shape = Part.makeCompound([Part.makeCircle(obj.Radius.Value)])  # the full circle, no Air Region
            return
        air = air_of(obj)
        if air is None:
            raise ValueError(f"Sliding Interface {display_name(obj)}: it needs an Air Region")
        plane = airshapes.study_plane(study) if study else "3D"
        _unplaced(obj)
        obj.Shape = airshapes.slide_surface(obj, airshapes.air_shape(air, plane), plane)

    def onDocumentRestored(self, obj):
        obj.setEditorMode("Placement", 2)
        if not hasattr(obj, "MovingSide"):  # saved before the moving side existed
            touched = "Touched" in obj.State  # a FeaturePython has no isTouched()
            self._add_moving_side(obj)
            if not touched:
                obj.purgeTouched()


def _make_folder(study, prop, cls):
    folder = study.Document.addObject("App::DocumentObjectGroupPython", prop.replace("Group", ""))
    cls(folder)
    folder.Label = cls.LABEL
    study.addObject(folder)
    setattr(study, prop, folder)
    if getattr(folder, "ViewObject", None) is not None:  # GUI running
        from . import taskpanels

        taskpanels.attach_view_provider(folder)
    return folder


def _drawings_z(study):
    """(zmin, zmax) of the drawings of the Study's Symmetric Groups; (0, 0) when no drawing has a shape."""
    boxes = [g.Shape.BoundBox for g in symmetric_groups(study) if not g.Shape.isNull() and g.Shape.Faces]
    if not boxes:
        return 0.0, 0.0
    return min(b.ZMin for b in boxes), max(b.ZMax for b in boxes)


def stale_sliding_cylinder(iface):
    """True if iface, a 3D grouped Study's Rotational Sliding Interface, no longer spans the z range of the drawings."""
    study = owner_study(iface)
    if study is None or study.Dimension != "3D" or not is_grouped(study):
        return False
    z0, z1 = _drawings_z(study)
    if iface.Shape.isNull():  # not built, or the drawings were flat: stale once they have a height
        return z1 - z0 >= 1e-6
    box = iface.Shape.BoundBox
    return abs(box.ZMin - z0) > 1e-6 or abs(box.ZMax - z1) > 1e-6


def make_study(doc, dimension="3D", label=None, movement="No movement"):
    if dimension not in ("2D", "3D"):
        raise ValueError("Study dimension must be 2D or 3D")
    if movement not in ("No movement", "Sliding motion"):
        raise ValueError("Study movement must be No movement or Sliding motion")
    study = doc.addObject("App::DocumentObjectGroupPython", "Study")
    Study(study)
    study.Dimension = dimension
    study.Movement = movement
    if label:
        study.Label = label
    for prop, cls in FOLDERS:
        _make_folder(study, prop, cls)
    return study


def studies(doc):
    return [o for o in doc.Objects if isinstance(getattr(o, "Proxy", None), Study)]


def find_study(doc):
    """Convenience for a document with exactly one Study; never guess between several."""
    found = studies(doc)
    return found[0] if len(found) == 1 else None


def owner_study(obj):
    """Follow group membership, not the links in material/geometry references."""
    while obj is not None:
        if isinstance(getattr(obj, "Proxy", None), Study):
            return obj
        obj = obj.getParentGroup()
    return None


def study_contents(study):
    """Everything the Study owns: folders after their items, Materials before the Material Library."""
    out = []
    for obj in reversed(study.Group):
        out += list(getattr(obj, "Group", []))
        out.append(obj)
    return out


def delete_contents(study):
    """Remove everything the Study owns, but not the Study itself. No transaction."""
    for obj in study_contents(study):
        study.Document.removeObject(obj.Name)


def _add(study, group_prop, proxy_cls, label):
    obj = study.Document.addObject("App::FeaturePython", proxy_cls.__name__)
    proxy_cls(obj)
    obj.Label = label
    if hasattr(obj, "GroupName"):
        obj.GroupName = label
    getattr(study, group_prop).addObject(obj)
    return obj


def make_air_region(study, shape="Box", **props):
    """Adds an Air Region: its outer shape and the properties that size it (see AirRegion)."""
    obj = study.Document.addObject("Part::FeaturePython", "AirRegion")
    AirRegion(obj)
    obj.Label = "Air"
    obj.GroupName = "Air"
    obj.AirShape = shape
    for name, value in props.items():
        setattr(obj, name, value)
    study.AirRegionsGroup.addObject(obj)
    for iface in sliding_interfaces(study):  # left without one when the old Air Region was deleted
        if iface.AirRegion is None and not is_grouped(study):  # with groups the radius alone places it
            iface.AirRegion = obj
    safe_refresh_sized_by(study)
    if getattr(obj, "ViewObject", None) is not None:  # GUI running
        from . import taskpanels

        taskpanels.attach_view_provider(obj)
    return obj


def make_sliding_interface(study, kind=None, **props):
    """Adds a Sliding Interface of kind on the Study's Air Region (see SlidingInterface). The default kind is
    Linear for a Box Air Region (a Linear interface needs one), else Rotational. In a Study with Symmetric Groups
    the radius places the interface: it is Rotational and its AirRegion stays empty."""
    airs = air_regions(study) if not is_grouped(study) else []
    if kind is None:
        kind = "Linear" if airs and airs[0].AirShape == "Box" else "Rotational"
    obj = study.Document.addObject("Part::FeaturePython", "SlidingInterface")
    SlidingInterface(obj)
    obj.Label = "Sliding Interface"
    obj.GroupName = "Sliding Interface"
    obj.Kind = kind
    obj.AirRegion = airs[0] if airs else None
    for name, value in props.items():
        setattr(obj, name, value)
    study.AirRegionsGroup.addObject(obj)
    if getattr(obj, "ViewObject", None) is not None:  # GUI running
        from . import taskpanels

        taskpanels.attach_view_provider(obj)
    return obj


def make_library_material(study, record_json):
    """record_json: canonical ems_material JSON. The Label is the material's name."""
    name = json.loads(record_json)["identity"]["name"]
    obj = _add(study, "MaterialLibraryGroup", LibraryMaterial, name)
    obj.Record = record_json
    if getattr(obj, "ViewObject", None) is not None:  # GUI running
        from . import taskpanels

        taskpanels.attach_view_provider(obj)
    return obj


def assignment_of(study):
    """{body Name: assignment} for the Study's assignments whose body still exists."""
    return {m.Body.Name: m for m in materials(study) if m.Body is not None}


def assignment_label(m):
    """The tree label "<name>: <material>"; FreeCAD keeps labels unique, so it cannot be the body's label."""
    lib = m.LibraryMaterial.Label if m.LibraryMaterial else NO_MATERIAL
    return f"{display_name(m)}: {lib}"


def set_material_name(m, name):
    m.GroupName = name
    m.Label = assignment_label(m)


def name_taken(study, name, own=None, ignore=()):
    """Whether another Material of the Study already has this name, compared as mesh group names ("Coil 1" is
    "Coil_1"); ignore: Materials about to be removed."""
    return any(clean(m.GroupName) == clean(name) for m in materials(study) if m != own and m not in ignore)


def suggest_name(study, refs, lib, own=None, ignore=()):
    """A free name for a Material on refs [(body, sub)]: a whole body's name, else the library material's (faces
    have no name of their own), else the drawing's; "_2", "_3"... when taken. "" for no refs."""
    if not refs:
        return ""
    body, sub = refs[0]
    base = display_name(body) if not sub or lib is None else lib.Label
    name, n = base, 1
    while name_taken(study, name, own, ignore):
        n += 1
        name = f"{base}_{n}"
    return name


def assign(study, bodies, lib, potential, name=None):
    """Give each body a Material with lib and potential, named name (default: suggested). A body's old Material is
    replaced (reused under the new name); an Air Region's keeps its name, which follows the Air Region's.
    Returns them in body order."""
    have = assignment_of(study)
    out = []
    for body in bodies:
        m = have.get(body.Name)
        if m is None:
            m = _add(study, "MaterialsGroup", Material, name or suggest_name(study, [(body, "")], lib))
            m.Body = body
            if getattr(m, "ViewObject", None) is not None:  # GUI running
                from . import taskpanels

                taskpanels.attach_view_provider(m)
            have[body.Name] = m
        elif not isinstance(getattr(body, "Proxy", None), AirRegion):
            m.GroupName = name or suggest_name(study, [(body, "")], lib, own=m)
        m.LibraryMaterial, m.Potential = lib, potential
        m.Label = assignment_label(m)
        out.append(m)
    return out


def unassign(study, bodies):
    """Remove the assignments of bodies; bodies without one are skipped."""
    have = assignment_of(study)
    for body in bodies:
        m = have.pop(body.Name, None)
        if m is not None:
            study.Document.removeObject(m.Name)


def sync_labels(study):
    """Rewrite assignment labels after a library material was renamed."""
    for m in materials(study):
        label = assignment_label(m)
        if m.Label != label:
            m.Label = label


def make_excitation(study, label, faces):
    """faces: list of (body, "FaceN")."""
    obj = _add(study, "ExcitationsGroup", Excitation, label)
    obj.References = faces
    return obj


def make_mesh_size(study, size, refs):
    """refs: list of (body, sub), sub = "" for the whole body or "FaceN", "EdgeN", "VertexN"."""
    obj = _add(study, "MeshSizesGroup", MeshSize, "MeshSize")
    obj.Size = size
    obj.References = refs
    return obj


def make_refine_near(study, refs, fine=None, coarse=None, growth=None, fine_distance=0.0, limit_to=()):
    """refs: list of (body, sub), sub = "FaceN", "EdgeN" or "VertexN". None takes the default: half and the whole of the
    Study's DefaultMeshSize for the fine and coarse sizes, five fine sizes for the growth distance; 0.0 is a value."""
    default = study.MeshSizesGroup.DefaultMeshSize.Value
    fine = default / 2 if fine is None else fine
    obj = _add(study, "MeshSizesGroup", RefineNear, "RefineNear")
    obj.FineSize = fine
    obj.CoarseSize = default if coarse is None else coarse
    obj.GrowthDistance = 5 * fine if growth is None else growth
    obj.FineDistance = fine_distance
    obj.References = refs
    obj.LimitTo = list(limit_to)
    return obj


def make_air_grading(study, refs=None, growth=None, far=0.0):
    """refs: list of (air, ""); None takes the Study's Air Region. None growth takes ten default sizes; far 0 = the
    air's own size."""
    if refs is None:
        refs = [(a, "") for a in air_regions(study)[:1]]
    obj = _add(study, "MeshSizesGroup", AirGrading, "AirGrading")
    obj.GrowthDistance = 10 * study.MeshSizesGroup.DefaultMeshSize.Value if growth is None else growth
    obj.FarSize = far
    obj.References = refs
    return obj


def make_skin_layer(study, refs, depth=1.0):
    """refs: list of (body, ""), the conductors; depth: the skin depth in mm. The calculator's permeability starts at
    the first body's material."""
    obj = _add(study, "MeshSizesGroup", SkinLayer, "SkinLayer")
    obj.SkinDepth = depth
    obj.References = refs
    mu_r = body_mu_r(study, refs[0][0]) if refs else None
    obj.RelativePermeability = 1.0 if mu_r is None else mu_r
    return obj


def make_swept_body(study, refs, path_size=0.0):
    """refs: list of (body, ""), the bodies meshed by sweeping; path_size: the element length along the path in mm,
    0 = the body's size."""
    obj = _add(study, "MeshSizesGroup", SweptBody, "SweptBody")
    obj.PathSize = path_size
    obj.References = refs
    return obj


def make_symmetric_group(study, cells, rules=(), name="Symmetric Group"):
    """Adds a Symmetric Group of the cell objects, copied by rules (see symmetry.transforms), with a row for each cell
    object, all its solids (faces in 2D); split_row splits a row into blocks."""
    obj = study.Document.addObject("Part::FeaturePython", "SymmetricGroup")
    SymmetricGroup(obj)
    obj.Label = name
    obj.Cells = list(cells)
    set_rules(obj, rules)
    sync_rows(obj)
    study.MeshSizesGroup.addObject(obj)
    obj.recompute()
    if getattr(obj, "ViewObject", None) is not None:  # GUI running
        from . import taskpanels

        taskpanels.attach_view_provider(obj)
    return obj


def refine_items(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(getattr(o, "Proxy", None), RefineNear)]


def air_gradings(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(getattr(o, "Proxy", None), AirGrading)]


def skin_layers(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(getattr(o, "Proxy", None), SkinLayer)]


def swept_bodies(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(getattr(o, "Proxy", None), SweptBody)]


def skin_depth(frequency, conductivity, mu_r):
    """The skin depth in mm of a conductor: 1000 * sqrt(2 / (2 pi f mu0 mu_r sigma))."""
    return 1000 * math.sqrt(2 / (2 * math.pi * frequency * 4e-7 * math.pi * mu_r * conductivity))


def skin_layer_heights(depth, per_depth, layer, ratio, dimension):
    """The cumulative heights in mm of the quad or prism layers of a Skin Layer, as the mesher makes them. "3D" mirrors
    meshlayers.heights (copied: this module must not import the mesher, which imports gmsh): at least one, the last
    exactly layer * depth. "2D": skinring.layer_heights, which the mesher uses too (meshcommon.ring_steps): steps
    depth / per_depth * ratio**k while the sum stays within layer * depth; none when the first step is already higher."""
    total, step, out = layer * depth, depth / per_depth, []
    if dimension == "3D":
        while not out or out[-1] < total:
            out.append((out[-1] if out else 0.0) + step)
            step *= ratio
        if len(out) > 1 and total - out[-2] <= out[-1] - total:
            out.pop()
        return [h * total / out[-1] for h in out]
    return list(skinring.layer_heights(step, total, ratio))


def skin_along_text(first, along):
    """The readout's note on the size along the surface, when it is above the first layer height; else ""."""
    # in 3D first is the scaled first prism height, while Validate and the mesher compare with depth / per_depth: a
    # size between the two is used but not shown
    if along > first * (1 + 1e-9):
        return f"; {along:g} mm along the surface ({along / first:.3g} : 1)"
    return ""


def skin_readout_dimension(study, picks):
    """Which rule of skin_layer_heights the Skin Layer panel's readout uses for the picks [(body, sub-element)]: "2D"
    (gmsh's quad rows) in a 2D Study, or when there are picks and each is a sub-element (a swept body's section face)
    or a whole swept body (a closed ring: quad rows in its section); "3D" (prism layers) otherwise."""
    if study.Dimension == "2D":
        return "2D"
    swept = {b.Name for w in swept_bodies(study) for b, _ in subs_by_body(w)}
    flat = bool(picks) and all(sub or body.Name in swept for body, sub in picks)
    return "2D" if flat else "3D"


def body_mu_r(study, body):
    """The scalar relative permeability in the library material of body's Material, else None."""
    m = assignment_of(study).get(body.Name)
    if m is None or m.LibraryMaterial is None:
        return None
    mu = json.loads(m.LibraryMaterial.Record)["properties"].get("electromagnetic", {}).get("relative_permeability", {})
    return mu["value"] if mu.get("type") == "scalar" and isinstance(mu.get("value"), (int, float)) else None


def whole_body_size(study, body):
    """The smallest whole-body Mesh Size on body, else the Study's DefaultMeshSize."""
    sizes = [
        s.Size.Value for s in mesh_sizes(study) for b, subs in subs_by_body(s) if b.Name == body.Name and "" in subs
    ]
    return min(sizes, default=study.MeshSizesGroup.DefaultMeshSize.Value)


def far_size(item, far=None, refs=None):
    """An Air Grading's far size: its FarSize, or 0 = the size of its first referenced body (the air's own size), else
    of the Study's Air Region, else the default size. far, refs: a panel's unsaved FarSize and picks, else the
    item's."""
    far = item.FarSize.Value if far is None else far
    if far > 0:
        return far
    study = owner_study(item)
    refs = item_refs(item) if refs is None else refs
    air = refs[0][0] if refs else next(iter(air_regions(study)), None)
    return whole_body_size(study, air) if air else study.MeshSizesGroup.DefaultMeshSize.Value


def symmetric_groups(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(getattr(o, "Proxy", None), SymmetricGroup)]


def is_grouped(study):
    return bool(symmetric_groups(study))


def old_items(study):
    """The Symmetric Mesh items of an older version that the Study still holds."""
    return [o for o in study.MeshSizesGroup.Group if isinstance(getattr(o, "Proxy", None), SymmetricMesh)]


def rules_of(item):
    return json.loads(item.Rules or "[]")


def rows_of(item):
    """The rows of a group. A cell's only row, saved as its block 0 (every one-solid cell of a document from before
    cell objects had one row), reads as a row for the whole object: it is drawn, named and meshed the same, and stays
    one row when the cell gains solids."""
    rows = json.loads(item.Rows or "[]")
    count = {}
    for row in rows:
        count[row["cell"]] = count.get(row["cell"], 0) + 1
    for row in rows:
        if count[row["cell"]] == 1 and row.get("solid") == 0:
            row["solid"] = WHOLE
    return rows


def set_rules(item, rules):
    item.Rules = json.dumps(list(rules))


def set_rows(item, rows):
    item.Rows = json.dumps(list(rows))


def _pieces(shape):
    """The solids of shape, or its faces when it has none (2D)."""
    return shape.Solids if shape.Solids else shape.Faces


WHOLE = None  # the "solid" of a row that stands for its whole cell object, all its solids (faces in 2D)


def _new_row(cell, solid=WHOLE):
    return {"cell": cell, "solid": solid, "mode": "one", "across": [], "table": [], "material": ""}


def is_whole(row):
    return row.get("solid") is WHOLE


def sync_rows(item):
    """Gives each cell its rows, in the order of the cells, keeping the rows that exist: one row for the whole cell
    object, or, for a cell split into blocks (split_row; a document saved before that had a row per block), a row per
    solid (face in 2D). A split row's solid is the 0-based index into the cell's Solids (Faces in 2D). A cell with a
    whole row and block rows besides (a hand edit; Validate refuses it) keeps its whole row only."""
    from . import geometry

    old = rows_of(item)
    rows = []
    for cell in item.Cells:
        mine = [r for r in old if r["cell"] == cell.Name]
        whole = next((r for r in mine if is_whole(r)), None)
        blocks = {r["solid"]: r for r in mine if not is_whole(r)}
        if blocks and whole is None:
            count = len(_pieces(geometry.global_shape(cell)))
            rows += [blocks.get(i) or _new_row(cell.Name, i) for i in range(count)]
        else:
            rows.append(whole or _new_row(cell.Name))
    set_rows(item, rows)


def _cell_pieces(item, name):
    """The solids (faces in 2D) of the cell named name, where the user sees it; None when it is gone."""
    from . import geometry

    cell = item.Document.getObject(name)
    if cell is None or not hasattr(cell, "Shape") or cell.Shape.isNull():
        return None
    return _pieces(geometry.global_shape(cell))


def can_split(item, r):
    """True when row r is a whole cell object of several solids (faces in 2D)."""
    rows = rows_of(item)
    if not (0 <= r < len(rows) and is_whole(rows[r])):
        return False
    pieces = _cell_pieces(item, rows[r]["cell"])
    return bool(pieces) and len(pieces) > 1


def can_join(item, r):
    """True when row r is a block of a cell object that has other rows."""
    rows = rows_of(item)
    return 0 <= r < len(rows) and not is_whole(rows[r]) and sum(row["cell"] == rows[r]["cell"] for row in rows) > 1


def split_row(item, r):
    """Split row r, a whole cell object of several solids (faces in 2D), into a row per block, each with r's settings.
    False, and nothing changed, when r cannot be split (can_split)."""
    if not can_split(item, r):
        return False
    rows = rows_of(item)
    rows[r : r + 1] = [{**rows[r], "solid": i} for i in range(len(_cell_pieces(item, rows[r]["cell"])))]
    set_rows(item, rows)
    return True


def join_rows(item, r):
    """Join the block rows of row r's cell into one row for the whole cell object, with r's settings, where the first
    block was. False, and nothing changed, when r cannot be joined (can_join)."""
    if not can_join(item, r):
        return False
    rows = rows_of(item)
    cell = rows[r]["cell"]
    first = next(k for k, row in enumerate(rows) if row["cell"] == cell)
    joined = {**rows[r], "solid": WHOLE}
    set_rows(item, [joined if k == first else row for k, row in enumerate(rows) if k == first or row["cell"] != cell])
    return True


def group_transforms(item):
    """The transform of every copy, in the order of symmetry.copies."""
    return symmetry.transforms(rules_of(item))


def row_pieces(item, row):
    """The solids (faces in 2D) a row stands for, where the user sees them: all of its cell's for a whole row, the one
    block of a split row. None when its cell or block is gone."""
    pieces = _cell_pieces(item, row["cell"])
    if pieces is None or is_whole(row):
        return None if pieces is None else list(pieces)
    return [pieces[row["solid"]]] if row["solid"] < len(pieces) else None


def row_shape(item, row):
    """The shape a row stands for, where the user sees it: its one solid (face in 2D), or a compound of the solids of
    a whole cell object that has several; None when its cell or block is gone."""
    import Part

    pieces = row_pieces(item, row)
    if not pieces:
        return None
    return pieces[0] if len(pieces) == 1 else Part.makeCompound(pieces)


def _row_layout(item):
    """([solids (faces in 2D) of each row in a copy of the drawing], [first index of each row in a copy], solids of
    a copy). A row whose cell or block is gone counts 0."""
    sizes = [len(row_pieces(item, row) or []) for row in rows_of(item)]
    starts = [sum(sizes[:r]) for r in range(len(sizes))]
    return sizes, starts, sum(sizes)


def stale_drawing(item):
    """True if the drawing's first copy is not where the cells are now: an App::Part holding a cell was moved, which
    Cells (links to the cells only) does not report. A drawing that is empty or a cell that is gone is not stale."""
    rows = rows_of(item)
    pieces = _pieces(item.Shape) if not item.Shape.isNull() else []
    first = []
    for row in rows:
        mine = row_pieces(item, row)
        if mine is None:
            return False
        first += mine
    if not first or len(pieces) < len(first):
        return False
    for piece, shape in zip(pieces, first):
        tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
        if any(abs(p - q) > tol for p, q in zip(_bounds(piece), _bounds(shape))):
            return True
    return False


def row_label(item, row):
    """The name of a row: its cell's, with the block's number for a block of a cell split into several rows."""
    cell = item.Document.getObject(row["cell"])
    label = clean(display_name(cell)) if cell is not None else row["cell"]
    if not is_whole(row) and sum(r["cell"] == row["cell"] for r in rows_of(item)) > 1:
        label += f"_{row['solid'] + 1}"
    return label


def row_parts(item, row):
    """The part name of every copy of a row."""
    return symmetry.part_names(row, rules_of(item), row_label(item, row))


def element_owner(item, sub):
    """(row, copy), both 0-based, that a "SolidN" or "FaceN" of the drawing belongs to; None when none does. Each copy
    in the drawing is the solids (faces in 2D) of every row in turn, all of its cell's for a whole row."""
    shape = item.Shape
    sizes, starts, per = _row_layout(item)
    if not per or shape.isNull() or not shape.Faces:
        return None
    if sub.startswith("Face") and shape.Solids:
        owners = face_solids(shape, sub)
        sub = owners[0] if owners else ""
    index = int(re.sub(r"\D", "", sub) or 0) - 1
    return _copy_of((sizes, starts, per), index) if 0 <= index < len(_pieces(shape)) else None


def _copy_of(layout, index):
    """(row, copy) of the 0-based solid (face in 2D) index of a drawing laid out as _row_layout gives it."""
    sizes, starts, per = layout
    copy, k = divmod(index, per)
    return next((r, copy) for r, (start, n) in enumerate(zip(starts, sizes)) if start <= k < start + n)


def by_copy(refs):
    """refs [(group, "SolidN")] (FaceN in 2D) of the copies of a part, grouped into one list per copy, in order: a copy
    of a whole cell object of several solids is several refs. A ref that is not a solid of a group's drawing is a list
    of its own."""
    out, index, layouts = [], {}, {}
    for body, sub in refs:
        key = None
        n = int(re.sub(r"\D", "", sub) or 0) - 1
        group = isinstance(getattr(body, "Proxy", None), SymmetricGroup) and not body.Shape.isNull()
        if group and n >= 0 and sub.startswith("Solid" if body.Shape.Solids else "Face"):
            if body.Name not in layouts:
                layouts[body.Name] = _row_layout(body)
            if layouts[body.Name][2]:
                key = (body.Name, *_copy_of(layouts[body.Name], n))
        if key is None:
            out.append([(body, sub)])
            continue
        if key not in index:
            index[key] = len(out)
            out.append([])
        out[index[key]].append((body, sub))
    return out


def part_name_of(item, sub):
    """The part name of the copy a "SolidN" or "FaceN" of group item's drawing belongs to; None when none does."""
    owner = element_owner(item, sub)
    if owner is None:
        return None
    row, copy = owner
    return row_parts(item, rows_of(item)[row])[copy]


def study_parts(study, items=None):
    """{name: [(item, row index, copy), ...]} of every part of the Study's groups (or of items), in drawing order. A
    part's name is its key (a Material's PartKey)."""
    parts = {}
    for item in symmetric_groups(study) if items is None else items:
        for r, row in enumerate(rows_of(item)):
            for copy, name in enumerate(row_parts(item, row)):
                parts.setdefault(name, []).append((item, r, copy))
    return parts


def part_assignments(study):
    return [m for m in materials(study) if getattr(m, "PartKey", "")]


def part_refs(m):
    """[(group, "SolidN")] (FaceN in 2D) of the copies of a part assignment: each solid of each copy of a whole cell
    object."""
    refs, layouts = [], {}
    for item, r, copy in study_parts(owner_study(m)).get(m.PartKey, []):
        if item.Name not in layouts:
            layouts[item.Name] = _row_layout(item)
        sizes, starts, per = layouts[item.Name]
        kind = "Solid" if item.Shape.Solids else "Face"
        refs += [(item, f"{kind}{copy * per + starts[r] + j + 1}") for j in range(sizes[r])]
    return refs


def _row_library(study, row):
    """The Material Library entry a row names (by object name), or None."""
    return study.Document.getObject(row["material"]) if row.get("material") else None


def sync_parts(study):
    """One assignment per part: new parts get one (named after the part, with their row's library material), parts
    that are gone lose theirs. Returns the names of the removed assignments."""
    parts = study_parts(study)
    have = {m.PartKey: m for m in part_assignments(study)}
    removed = []
    for key, m in have.items():
        if key not in parts:
            removed.append(display_name(m))
            study.Document.removeObject(m.Name)
    for key, ((item, r, _), *_) in parts.items():
        if key in have:
            continue
        base = name = key
        n = 1
        while name_taken(study, name):
            n += 1
            name = f"{base}_{n}"
        m = _add(study, "MaterialsGroup", Material, name)
        m.PartKey = key
        m.LibraryMaterial = _row_library(study, rows_of(item)[r])
        m.Label = assignment_label(m)
        if getattr(m, "ViewObject", None) is not None:  # GUI running
            from . import taskpanels

            taskpanels.attach_view_provider(m)
    return removed


def set_row_material(study, item, row, lib):
    """Give a row's library material (None for none) to the row and to every part of it."""
    rows = rows_of(item)
    rows[row]["material"] = lib.Name if lib is not None else ""
    set_rows(item, rows)
    have = {m.PartKey: m for m in part_assignments(study)}
    for name in row_parts(item, rows[row]):
        m = have.get(name)
        if m is not None:
            m.LibraryMaterial = lib
            m.Label = assignment_label(m)


def part_of_pick(study, item, sub):
    """(assignment, row) for a "SolidN" / "FaceN" of group item's drawing: the Material of the part that copy belongs
    to (None when it has none yet) and the 0-based row of item it is a copy of. None when no copy has that element."""
    owner = element_owner(item, sub)
    if owner is None:
        return None
    row, copy = owner
    key = row_parts(item, rows_of(item)[row])[copy]
    return next((m for m in part_assignments(study) if m.PartKey == key), None), row


def part_row(m):
    """(group, row) that the first copy of part assignment m comes from; None when the part has no copy."""
    copies = study_parts(owner_study(m)).get(m.PartKey)
    return (copies[0][0], copies[0][1]) if copies else None


def apply_part_material(m, name, lib, potential):
    """Name, library material and POTENTIAL of a part assignment; its PartKey stays. No transaction."""
    m.LibraryMaterial, m.Potential = lib, potential
    set_material_name(m, name)


def winding_table(item, row, rule, slots, pole_pairs, span=1, per_coil=False, layer="top"):
    """The part name of every copy of a row from a three-phase winding (see winding.py): the slot of a copy is the
    angle of its centre (of all its solids, for a whole cell object) about the rotation rule's axis. layer: "top" or
    "bottom" of a two-layer winding, or "whole" for an object that is a whole coil."""
    from . import winding

    pieces = row_pieces(item, rows_of(item)[row])
    mass = sum(p.Mass for p in pieces)
    c = [sum(getattr(p.CenterOfMass, a) * p.Mass for p in pieces) / mass for a in "xyz"]
    centres = [symmetry.apply(t, c) for t in group_transforms(item)]
    if layer == "whole":
        by_slot = winding.whole_coils(slots, pole_pairs, per_coil)
    else:
        by_slot = winding.two_layer(slots, pole_pairs, span, per_coil)[0 if layer == "top" else 1]
    return winding.by_copy(by_slot, winding.slot_of(centres, rule["point"], rule["axis"], slots))


def make_material(study):
    """An empty Material for the Material panel to fill; the panel holds the transaction that removes it on Cancel."""
    m = _add(study, "MaterialsGroup", Material, "")
    m.Label = assignment_label(m)
    if getattr(m, "ViewObject", None) is not None:  # GUI running
        from . import taskpanels

        taskpanels.attach_view_provider(m)
    return m


def air_material(study, air):
    return assignment_of(study).get(air.Name)


def rename_air_region(study, air, name):
    """Rename an Air Region and its Material, which is named after it."""
    air.Label = name
    air.GroupName = name  # FreeCAD may have suffixed the Label
    m = air_material(study, air)
    if m is not None:
        set_material_name(m, name)


def _key(ref):
    return (ref[0].Name, ref[1])


def material_owners(study, refs, own=None):
    """[(ref, the other Material holding it)] for refs [(body, sub)], in ref order; refs nobody holds are left out."""
    held = {_key(r): m for m in materials(study) if m != own for r in item_refs(m)}
    return [(r, held[_key(r)]) for r in refs if _key(r) in held]


def emptied_by(study, refs, own=None):
    """The other Materials that would have nothing left once refs leave them."""
    taking = {_key(r) for r in refs}
    owners = dict.fromkeys(m for _, m in material_owners(study, refs, own))
    return [m for m in owners if all(_key(r) in taking for r in item_refs(m))]


def apply_material(study, m, name, lib, potential, refs):
    """Make m cover refs, one whole body [(body, "")], taking it from the Material that had it, which is removed. No
    transaction: the caller holds it."""
    if len(refs) != 1 or refs[0][1] != "":
        raise ValueError("a Material covers one whole body")
    for other in emptied_by(study, refs, own=m):
        study.Document.removeObject(other.Name)
    m.Body = refs[0][0]
    m.LibraryMaterial, m.Potential = lib, potential
    set_material_name(m, name)


def make_transfinite_body(study, bodies, corners=()):
    """bodies: list of bodies; corners: list of (body, "VertexN")."""
    obj = _add(study, "MeshSizesGroup", TransfiniteBody, "TransfiniteBody")
    obj.References = [(b, "") for b in bodies]
    obj.Corners = list(corners)
    return obj


def split_corners(picks):
    """(References, Corners) of a Transfinite Body from picks [(body, sub)]: the VertexN picks are its corners."""
    corners = [(b, s) for b, s in picks if s.startswith("Vertex")]
    return [(b, s) for b, s in picks if not s.startswith("Vertex")], corners


def make_transfinite_edges(study, elements, edges, distribution="Uniform", coef=0.5):
    """edges: list of (body, "EdgeN")."""
    obj = _add(study, "MeshSizesGroup", TransfiniteEdges, "TransfiniteEdges")
    obj.Elements, obj.Distribution, obj.BumpCoefficient = elements, distribution, coef
    obj.References = list(edges)
    return obj


def make_recombine(study, bodies):
    obj = _add(study, "MeshSizesGroup", Recombine, "Recombine")
    obj.References = [(b, "") for b in bodies]
    return obj


def materials(study):
    return list(study.MaterialsGroup.Group)


def excitations(study):
    return list(study.ExcitationsGroup.Group)


def mesh_sizes(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(o.Proxy, MeshSize)]


def _bounds(shape):
    """The exact box of shape. Not BoundBox: once the 3D view has meshed a shape, OCC builds BoundBox from that mesh
    (a round face's box comes out smaller than its circle), too rough for comparisons within a tolerance."""
    box = shape.optimalBoundingBox(False, False)
    return (box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax)


def coincident_faces(a, b, tol):
    """True if faces a and b lie on each other: the same box, area and centre within tol, and touching. A Boolean
    Fragments often leaves an internal wall as two such faces, one per solid, instead of one shared face."""
    if any(abs(p - q) > tol for p, q in zip(_bounds(a), _bounds(b))):
        return False
    if abs(a.Area - b.Area) > tol * max(1.0, a.Area) or a.CenterOfMass.distanceToPoint(b.CenterOfMass) > tol:
        return False
    if _coplanar(a, b, tol):  # same box, area and centre in one plane: they overlap (no case seen where not)
        return True
    return a.distToShape(b)[0] <= tol  # seconds for faces of hundreds of edges


def _coplanar(a, b, tol):
    """True if faces a and b, of the same box and centre within tol, are planar and in one plane within tol."""
    if type(a.Surface).__name__ != "Plane" or type(b.Surface).__name__ != "Plane":
        return False
    na, nb = a.Surface.Axis, b.Surface.Axis
    if na.Length == 0 or nb.Length == 0:
        return False
    tilt = na.cross(nb).Length / (na.Length * nb.Length)  # sin of the angle between the planes
    return tilt * max(a.BoundBox.DiagonalLength, 1.0) <= tol


def face_solids(shape, face):
    """[SolidN] of the solids of shape that have face (a name like Face3) or a face coincident with it: one, or two
    for an internal wall, whether the solids share the face or each has its own copy of it."""
    face_shape = shape.getElement(face)
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    return [
        f"Solid{k}"
        for k, solid in enumerate(shape.Solids, 1)
        if any(face_shape.isSame(f) or coincident_faces(face_shape, f, tol) for f in solid.Faces)
    ]


def piece_solid(shape, face, picked, view_dir):
    """The SolidN of shape that has face (a name like Face3). A face of two solids (shared, or coincident with a face
    of the other) gives the one behind it, as seen along view_dir from the picked point on it (the point a little
    further along must be inside); None when that cannot be told: picked or view_dir is None, or neither solid holds
    the point. The 3D view picks on the tessellation, off a curved face by a fraction of a millimetre: the point is
    first moved onto the face."""
    import Part

    owners = face_solids(shape, face)
    if len(owners) == 1:
        return owners[0]
    if len(owners) != 2 or picked is None or view_dir is None or view_dir.Length == 0:
        return None
    on_face = shape.getElement(face).distToShape(Part.Vertex(picked))[1][0][0]
    step = type(view_dir)(view_dir).normalize() * (1e-4 * shape.BoundBox.DiagonalLength)
    for name in owners:
        if shape.Solids[int(name[5:]) - 1].isInside(on_face + step, 0, True):
            return name
    return None


def cell_bodies(study):
    """The cell objects of every Symmetric Group, once each."""
    found = {}
    for item in symmetric_groups(study):
        for body in item.Cells:
            found.setdefault(body.Name, body)
    return list(found.values())


def to_cells(study, refs, whole=False):
    """Mesh setting picks [(body, sub)] with those on the drawing of a Symmetric Group moved to the cell: a face, edge
    or vertex of any copy becomes the cell objects' own ones that the copy came from (whole: the cell objects).
    An edge two cell objects share is the edge of both, so it gives one pick on each: a structured body counts it.
    Picks on other bodies, a whole drawing, or a sub-element no copy comes from stay as they are; validation explains
    those."""
    from . import geometry

    chains = {}
    for item in symmetric_groups(study):  # its drawing, copied from its cells
        chains[item.Name] = ([(c, geometry.global_shape(c)) for c in item.Cells], group_transforms(item))
    out = []
    for body, sub in refs:
        found = _cell_of(chains[body.Name], geometry.global_shape(body), sub) if sub and body.Name in chains else []
        out += [(c, "") if whole else (c, s) for c, s in found] or [(body, sub)]
    return list(dict.fromkeys(out))


def _cell_of(chain, shape, sub):
    """[(cell body, sub-element name)] that a copy puts onto sub of shape, the drawing: every cell body that has that
    element, for the first copy that has one; [] if none does."""
    import FreeCAD as App

    cells, transforms = chain
    kind = sub.rstrip("0123456789")
    picked = shape.getElement(sub)
    tol = 1e-6 * shape.BoundBox.DiagonalLength
    for m in transforms:  # the identity first: a pick in the cell's own place
        back = picked.transformed(App.Matrix(*m).inverse())
        found = [
            (cell, f"{kind}{k + 1}")
            for cell, cell_shape in cells
            for k, item in enumerate(getattr(cell_shape, {"Face": "Faces", "Edge": "Edges"}.get(kind, "Vertexes")))
            if _coincide(item, back, tol)
        ]
        if found:
            return found
    return []


def _coincide(a, b, tol):
    if hasattr(a, "Point") and hasattr(b, "Point"):  # vertices
        return (a.Point - b.Point).Length < tol
    return (a.CenterOfMass - b.CenterOfMass).Length < tol and abs(a.Mass - b.Mass) < tol * max(1.0, a.Mass)


def transfinite_bodies(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(o.Proxy, TransfiniteBody)]


def transfinite_edges(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(o.Proxy, TransfiniteEdges)]


def recombine_items(study):
    return [o for o in study.MeshSizesGroup.Group if isinstance(o.Proxy, Recombine)]


def air_regions(study):
    return [o for o in study.AirRegionsGroup.Group if isinstance(getattr(o, "Proxy", None), AirRegion)]


def sliding_interfaces(study):
    return [o for o in study.AirRegionsGroup.Group if isinstance(getattr(o, "Proxy", None), SlidingInterface)]


def air_of(iface):
    """The Air Region a Sliding Interface spans: its Study's (one per Study), not the link, which a deleted Air
    Region leaves empty."""
    study = owner_study(iface)
    airs = air_regions(study) if study is not None else []
    return airs[0] if airs else iface.AirRegion


def is_air(obj):
    return isinstance(getattr(obj, "Proxy", None), AirRegion)


def air_refusal(item_cls, bodies):
    """Why an item of class item_cls cannot take bodies, because some are Air Regions; "" when it can. The air
    takes Materials, Mesh Sizes and Refine Nears: it is not recombined or structured, and an excitation goes on a
    body."""
    airs = list(dict.fromkeys(display_name(b) for b in bodies if is_air(b)))
    if not airs or item_cls not in (Excitation, TransfiniteBody, TransfiniteEdges, Recombine, SkinLayer, SweptBody):
        return ""
    if item_cls is SkinLayer:
        return f"Air Region {', '.join(airs)} cannot have a Skin Layer."
    if item_cls is SweptBody:
        return f"Air Region {', '.join(airs)} cannot be a Swept Body."
    what = "an Excitation" if item_cls is Excitation else "recombined or structured"
    return f"Air Region {', '.join(airs)} cannot be {what}."


def library_materials(study):
    return list(study.MaterialLibraryGroup.Group)


def material_users(lib):
    """Assignments of lib's Study that link to it; none once its Study is gone."""
    study = owner_study(lib)
    return [m for m in materials(study) if m.LibraryMaterial == lib] if study else []


def user_labels(lib):
    """For messages: the body label of each assignment using lib, or the assignment label if the body is gone."""
    return [display_name(m.Body) if m.Body else m.Label for m in material_users(lib)]


def is_study_object(obj):
    """The Study, a folder or an item made by this addon."""
    return isinstance(getattr(obj, "Proxy", None), _Proxy)


def owning_body(obj):
    """A face picked in the 3D view resolves to a PartDesign feature; use its Body."""
    parent = obj.getParentGeoFeatureGroup()
    if parent is not None and parent.isDerivedFrom("PartDesign::Body"):
        return parent
    return obj


def pick_body(obj):
    """The solid body behind a picked object; None for tree folders, study items and containers."""
    from . import geometry

    body = owning_body(obj)
    return body if body.isDerivedFrom("Part::Feature") or geometry.link_target(body) is not None else None


def subs_by_body(item):
    """[(body, [sub-element names])] in reference order, one entry per body."""
    out = {}
    for body, subs in item.References:
        out.setdefault(body.Name, (body, []))[1].extend(subs)
    return list(out.values())


def face_picks(item):
    """[(body, [FaceN])] in reference order, one entry per body. An empty list means the whole body: a whole-body
    reference wins over face references to the same body. Other sub-elements are ignored."""
    out = []
    for body, subs in subs_by_body(item):
        if "" in subs:
            out.append((body, []))
            continue
        faces = sorted({s for s in subs if s.startswith("Face")}, key=lambda s: int(s[4:]))
        if faces:
            out.append((body, faces))
    return out


def structured_faces(body, faces):
    """The faces of a face pick: the picked ones, or every face of the body for a whole-body pick."""
    from . import geometry

    return list(faces) or [f"Face{i}" for i in range(1, len(geometry.body_shape(body).Faces) + 1)]


def is_item(obj):
    proxies = (
        Material,
        Excitation,
        MeshSize,
        RefineNear,
        AirGrading,
        SkinLayer,
        SweptBody,
        TransfiniteBody,
        TransfiniteEdges,
        Recombine,
        SymmetricGroup,
    )
    return isinstance(getattr(obj, "Proxy", None), proxies)


def item_refs(item):
    """[(body, sub)] of a Material, Excitation, Mesh Size, Refine Near, Recombine or transfinite item; sub "" = the
    whole body. A Refine Near's Limit to is not among them."""
    if isinstance(item.Proxy, Material):
        if getattr(item, "PartKey", ""):
            return part_refs(item)
        return [(item.Body, "")] if item.Body is not None else []
    if isinstance(item.Proxy, SymmetricGroup):
        return [(b, "") for b in item.Cells]
    if isinstance(item.Proxy, SymmetricMesh):
        return []  # an older version's item: Validate says so
    refs = [(b, s) for b, subs in item.References for s in subs]
    if isinstance(item.Proxy, TransfiniteBody):
        refs += [(b, s) for b, subs in item.Corners for s in subs]
    return refs


def material_rows(study):
    """Rows for the Materials panel: (body, refs, [body, material, MAT_ID, POTENTIAL]).

    Every body of the Study and Air Region, then bodies it does not mesh that still have an assignment, then
    the part assignments of the Symmetric Groups: (assignment, its copies, [name, ...]).
    """
    have = assignment_of(study)
    main = [b for b in assignable(study) if not isinstance(getattr(b, "Proxy", None), SymmetricGroup)]
    inside = {b.Name for b in main}
    rows = []
    for b in main + [m.Body for m in have.values() if m.Body.Name not in inside]:
        m = have.get(b.Name)
        lib = m.LibraryMaterial.Label if m and m.LibraryMaterial else NO_MATERIAL
        name = display_name(b) if b.Name in inside else f"{display_name(b)} (not meshed by the Study)"
        rows.append((b, [(b, "")], [name, lib, _id_text(study, b), str(m.Potential) if m else ""]))
    for m in part_assignments(study):  # the parts of the Symmetric Groups
        lib = m.LibraryMaterial.Label if m.LibraryMaterial else NO_MATERIAL
        rows.append((m, item_refs(m), [display_name(m), lib, study.MatIds.get(m.Name, "–"), str(m.Potential)]))
    return rows


def _id_text(study, body):
    """The MAT_ID of a body or Air Region for the Materials panel: "fixed / moving" for a sliding air, "–" if none."""
    keys = [k for k in air_keys(study) if k.partition("#")[0] == body.Name] or [body.Name]
    ids = [study.MatIds.get(k) for k in keys]
    return " / ".join(ids) if all(ids) else "–"


def library_rows(study):
    """Rows for the Material Library panel: (material, refs of its users, [name, family, ID, used by])."""
    rows = []
    for lib in library_materials(study):
        users = material_users(lib)
        refs = [(m.Body, "") for m in users if m.Body]
        rows.append((lib, refs, [lib.Label, lib.Family, lib.MaterialId, ", ".join(user_labels(lib))]))
    return rows


def excitation_rows(study):
    """Rows for the Excitations panel: (excitation, refs, [name, body, faces, SMAT_ID])."""
    rows = []
    for e in excitations(study):
        rows += [
            (
                e,
                [(b, f) for f in faces],
                [display_name(e), b.Label, ", ".join(faces), study.SmatIds.get(f"{e.Name}|{b.Name}", "–")],
            )
            for b, faces in subs_by_body(e)
        ] or [(e, [], [display_name(e), "", "", ""])]
    return rows


def air_region_rows(study):
    """Rows for the Air Regions panel: (air region, refs, [name, shape, MAT_ID])."""
    return [(a, [(a, "")], [display_name(a), a.AirShape, _id_text(study, a)]) for a in air_regions(study)]


def _size_text(item, values=None):
    """The text of an item's sizes; values: what a panel has typed in but not saved ({property: value}), for a Swept
    Body."""
    if isinstance(item.Proxy, MeshSize):
        return f"{item.Size.Value:g} mm"
    if isinstance(item.Proxy, RefineNear):
        text = f"{item.FineSize.Value:g} → {item.CoarseSize.Value:g} mm over {item.GrowthDistance.Value:g} mm"
        if item.LimitTo:
            text += f" in {', '.join(display_name(b) for b in item.LimitTo)}"
        return text
    if isinstance(item.Proxy, AirGrading):
        return f"grows over {item.GrowthDistance.Value:g} mm to {far_size(item):g} mm"
    if isinstance(item.Proxy, SkinLayer):
        text = f"δ {item.SkinDepth.Value:g} mm, {item.ElementsPerDepth:g}/δ, {item.LayerDepth:g}δ"
        if abs(item.GrowthRatio - 1.2) > 1e-9:
            text += f", ratio {item.GrowthRatio:g}"
        if item.SurfaceSize.Value > 0 and item.QuadLayers:  # ignored with the layers off
            text += f", along {item.SurfaceSize.Value:g} mm"
        return text + ", quads" if item.QuadLayers else text
    if isinstance(item.Proxy, SweptBody):
        values = values or {}
        p, s = values.get("PathSize", item.PathSize.Value), values.get("SectionSize", item.SectionSize.Value)
        text = f"along {p:g} mm" if p else "along body size"
        if s > 0:
            text += f", section {s:g} mm"
        study = owner_study(item)
        skinned = {b.Name for sk in skin_layers(study) for b, _ in sk.References} if study else set()
        if any(b.Name in skinned for b, _ in item.References):
            text += ", skin"
        return text
    if isinstance(item.Proxy, TransfiniteBody):
        return "structured"
    if isinstance(item.Proxy, Recombine):
        return "recombine"
    if isinstance(item.Proxy, SymmetricMesh):
        return "older version"
    if isinstance(item.Proxy, SymmetricGroup):
        return "symmetric group"
    bump = f" {item.BumpCoefficient:g}" if item.Distribution == "Bump" else ""
    return f"{item.Elements} el, {item.Distribution}{bump}"


def mesh_size_rows(study):
    """Rows for the Mesh Sizes panel: (item, refs, [name, size, applies to])."""
    return [
        (s, item_refs(s), [display_name(s), _size_text(s), ", ".join(ref_label(b, sub) for b, sub in item_refs(s))])
        for s in study.MeshSizesGroup.Group
    ]


def bodies_without_material(study):
    """The Study's bodies and Air Regions without an assignment; not the Symmetric Groups, whose Materials are on
    their parts."""
    have = assignment_of(study)
    groups = {g.Name for g in symmetric_groups(study)}
    return [b for b in assignable(study) if b.Name not in have and b.Name not in groups]


def study_bodies(study):
    """The Study's meshed free bodies, in tree order: every body of the document but the excluded ones, the Custom air
    shapes and the cell objects of Symmetric Groups and their drawings (geometry.study_geometry)."""
    from . import geometry

    return geometry.study_geometry(study)[0]


def air_sizing_bodies(study):
    """What a Padding mode Air Region fits round: the Study's bodies; with Symmetric Groups the free bodies, then the
    groups, whose drawings hold every copy (a cell object alone would leave the copies out)."""
    return study_bodies(study) + symmetric_groups(study)


def assignable(study):
    """What can get a Material: the Study's bodies, then the Air Regions and Symmetric Groups."""
    return study_bodies(study) + air_regions(study) + symmetric_groups(study)


def assignment_problem(study, bodies):
    """Why bodies cannot get Materials, Excitations or Mesh Sizes, or "" when they can."""
    from . import geometry

    texts, known = [], {}  # what geometry.not_meshed needs, worked out once for all the bodies
    for b in bodies:
        why = geometry.not_meshed(study, b, known)
        if why is not None:
            texts.append(geometry.not_meshed_text(0, b, *why))
    return " ".join(dict.fromkeys(texts))


def air_keys(study):
    """ID table keys of the Air Regions: one each, or a fixed and a moving half when the Study slides."""
    if study.Movement == "Sliding motion":
        return [f"{a.Name}#{half}" for a in air_regions(study) for half in ("fixed", "moving")]
    return [a.Name for a in air_regions(study)]


def volume_keys(study):
    """MAT_ID keys: bodies, Air Regions (or their halves), then the Sliding Interfaces' SLIDE_MAT_IDs when sliding.
    A Study with Symmetric Groups has the part assignments, then the free bodies, then its Air Region, whole."""
    if is_grouped(study):
        keys = [m.Name for m in part_assignments(study)] + [b.Name for b in study_bodies(study)]
        keys += [a.Name for a in air_regions(study)]
    else:
        keys = [b.Name for b in study_bodies(study)] + air_keys(study)
    if study.Movement == "Sliding motion":
        keys += [i.Name for i in sliding_interfaces(study)]
    return keys


def key_name(study, key):
    """The volume name of a volume key: a body's, Air Region's or Sliding Interface's name, with _fixed or _moving
    for an air half."""
    name, _, half = key.partition("#")
    return region_name(study, study.Document.getObject(name)) + (f"_{half}" if half else "")


def region_name(study, body):
    """MAT_NAME and the mesh group name of a body: its Material's name, or its own when it has none. An Air Region
    (or a Sliding Interface) keeps its own name; its Material is named after it."""
    m = assignment_of(study).get(body.Name) if not isinstance(getattr(body, "Proxy", None), AirRegion) else None
    return volume_name(m if m is not None else body)


def surface_keys(study):
    if study.Dimension == "2D":
        return []  # 2D Studies have no excitations yet
    included = set(volume_keys(study))
    if is_grouped(study):  # excitations sit on the groups and on the free bodies
        included |= {g.Name for g in symmetric_groups(study)}
    return list(
        dict.fromkeys(
            f"{e.Name}|{b.Name}" for e in excitations(study) for b, _ in subs_by_body(e) if b.Name in included
        )
    )


def update_ids(study):
    """Give every body and (excitation, body) pair an ID; drop entries that are gone.

    Counters only grow, so a dropped ID is never handed out again. It comes back with its own object:
    a body that returns to the Study, or is restored by undo, gets its old ID if it is still free.
    """
    add_id_memory(study)
    vkeys, skeys = volume_keys(study), surface_keys(study)
    vol = {k: v for k, v in study.MatIds.items() if k in vkeys}
    surf = {k: v for k, v in study.SmatIds.items() if k in skeys}
    used = {int(v) for v in list(vol.values()) + list(surf.values())}
    memory = study.IdOwners

    def give(name, table, keys, counter):
        for key in keys:
            if key in table:
                continue
            owner, _, old = memory.get(f"{name}:{key}", "").rpartition(":")
            if owner and owner == _owner(study, key) and int(old) not in used:
                table[key] = old
                used.add(int(old))
                continue
            while counter in used:
                counter += 1
            table[key] = str(counter)
            used.add(counter)
            counter += 1
        return counter

    study.NextMatId = give("MatIds", vol, vkeys, study.NextMatId)
    study.NextSmatId = give("SmatIds", surf, skeys, study.NextSmatId)
    study.MatIds, study.SmatIds = vol, surf
    _remember(study)


def _owner(study, key):
    """The FreeCAD object IDs behind an ID table key. A new object that reuses a deleted one's Name has
    another object ID, so it never inherits the old MAT_ID; undo and reload keep the object ID."""
    found = [study.Document.getObject(n) for n in key.split("#")[0].split("|")]
    return ",".join(str(o.ID) for o in found) if all(found) else ""


def _remember(study):
    """Record who owns each current ID; entries of removed keys stay, so the ID can come back."""
    memory = dict(study.IdOwners)
    for name in ("MatIds", "SmatIds"):
        for key, value in getattr(study, name).items():
            memory[f"{name}:{key}"] = f"{_owner(study, key)}:{value}"
    if memory != study.IdOwners:
        study.IdOwners = memory


def set_id(study, table, key, new_id):
    """table: "MatIds" or "SmatIds". Raises ValueError for a bad or duplicate ID."""
    ids = dict(getattr(study, table))
    if key not in ids:
        raise ValueError(f"unknown entry {key}")
    if new_id < 1:
        raise ValueError("IDs must be 1 or more")
    taken = {int(v) for t in ("MatIds", "SmatIds") for k, v in getattr(study, t).items() if (t, k) != (table, key)}
    if new_id in taken:
        raise ValueError(f"ID {new_id} is already used")
    ids[key] = str(new_id)
    setattr(study, table, ids)
    counter = "NextMatId" if table == "MatIds" else "NextSmatId"
    top = max(int(v) for v in ids.values())
    setattr(study, counter, max(getattr(study, counter), top + 1))
    add_id_memory(study)
    _remember(study)


def id_rows(study):
    """Rows for the ID table dialog: (table, key, name, id), volumes first."""
    rows = []
    for name in volume_keys(study):
        if name in study.MatIds:
            rows.append(("MatIds", name, key_name(study, name), int(study.MatIds[name])))
    for e in excitations(study):
        for b, _ in subs_by_body(e):
            key = f"{e.Name}|{b.Name}"
            if key in study.SmatIds:
                rows.append(("SmatIds", key, item_name(e, b), int(study.SmatIds[key])))
    return rows
