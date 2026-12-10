"""Temporary highlight of bodies, faces, edges and vertices in the 3D view.

Drawn on top of the model, without touching the selection or the document."""

from collections import OrderedDict

import FreeCADGui as Gui
import MeshPart
from pivy import coin

from . import changes
from .geometry import global_shape

COLOR = (1.0, 0.5, 0.0)  # orange: neither selection green nor preselection yellow
_shown = None  # (view, node)
KEEP = 64  # tessellated (body, sub) kept, the least recently drawn dropped first
_kept = OrderedDict()  # (document name, body name, sub) -> _drawn's result
_kept_at = None  # changes.count() when _kept was filled


def _part(coords, shape_node, transparency=0.0):
    sep = coin.SoSeparator()
    mat = coin.SoMaterial()
    mat.diffuseColor = COLOR
    mat.transparency = transparency
    pts = coin.SoCoordinate3()
    pts.point.setValues(0, len(coords), coords)
    for n in (mat, pts, shape_node):
        sep.addChild(n)
    return sep


def _drawn(body, sub):
    """("faces", coords, triangles) | ("edge", points) | ("vertex", point) | None for (body, sub); sub "" = the body's
    faces. Tessellating a large body takes long, so the result is kept until a document changes."""
    global _kept_at
    if _kept_at != changes.count():
        _kept.clear()
        _kept_at = changes.count()
    key = (body.Document.Name, body.Name, sub)
    if key in _kept:
        _kept.move_to_end(key)
        return _kept[key]
    shape = global_shape(body)
    try:
        el = shape.getElement(sub) if sub else shape
    except Exception:  # a sub-element the body no longer has
        el = None
    if el is None:
        out = None
    elif sub.startswith("Edge"):
        out = ("edge", [tuple(p) for p in el.discretize(Deflection=max(el.Length / 200, 1e-3))])
    elif sub.startswith("Vertex"):
        out = ("vertex", tuple(el.Point))
    else:
        # One mesh of all the faces, as coarse as FreeCAD's own display: tessellating face by face took minutes on a
        # swept body of hundreds of faces.
        mesh = MeshPart.meshFromShape(
            Shape=el,
            LinearDeflection=max(el.BoundBox.DiagonalLength / 200, 1e-3),
            AngularDeflection=0.5,
            Relative=False,
        )
        pts, tris = mesh.Topology
        out = ("faces", [tuple(p) for p in pts], tris)
    _kept[key] = out
    while len(_kept) > KEEP:
        _kept.popitem(last=False)
    return out


def node(refs):
    """Coin node drawing refs = [(body, sub)]; sub "" draws the body's faces."""
    coords, index, lines, points = [], [], [], []
    for body, sub in refs:
        drawn = _drawn(body, sub)
        if drawn is None:
            continue
        if drawn[0] == "edge":
            lines.append(drawn[1])
        elif drawn[0] == "vertex":
            points.append(drawn[1])
        else:
            base = len(coords)
            coords += drawn[1]
            for a, b, c in drawn[2]:
                index += [base + a, base + b, base + c, -1]
    root = coin.SoAnnotation()  # drawn after, and over, the model
    light = coin.SoLightModel()
    light.model = coin.SoLightModel.BASE_COLOR
    style = coin.SoDrawStyle()
    style.lineWidth = 4
    style.pointSize = 10
    root.addChild(light)
    root.addChild(style)
    if index:
        mesh = coin.SoIndexedFaceSet()
        mesh.coordIndex.setValues(0, len(index), index)
        root.addChild(_part(coords, mesh, 0.5))
    if lines:
        line_set = coin.SoLineSet()
        line_set.numVertices.setValues(0, len(lines), [len(ln) for ln in lines])
        root.addChild(_part([p for ln in lines for p in ln], line_set))
    if points:
        root.addChild(_part(points, coin.SoPointSet()))
    return root


def show(refs):
    """Highlight refs in their document's active 3D view, replacing any earlier highlight."""
    global _shown
    clear()
    if not refs:
        return
    view = Gui.getDocument(refs[0][0].Document.Name).activeView()
    if not hasattr(view, "getSceneGraph"):  # not a 3D view
        return
    n = node(refs)
    view.getSceneGraph().addChild(n)
    _shown = (view, n)


def clear():
    global _shown
    if _shown is not None:
        view, n = _shown
        _shown = None
        try:
            view.getSceneGraph().removeChild(n)
        except Exception:  # the view was closed
            pass


def shown():
    """The highlight node in the 3D view, or None."""
    return _shown[1] if _shown else None
