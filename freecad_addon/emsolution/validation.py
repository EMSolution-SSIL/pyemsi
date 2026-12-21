"""Study validation: every problem at once, for the Validate command, the Study panel and Run Mesh.
Errors stop the mesh; warnings do not. No GUI code here."""

import math
from collections import namedtuple
from dataclasses import dataclass, field

import FreeCAD as App
import Part

from . import airshapes, geometry, layerrules, objects, sides, skinring, symmetry, sweeps
from . import progress

ERROR, WARNING = "error", "warning"


@dataclass
class Problem:
    severity: str
    text: str
    item: object = None  # the Study item or body to select, if any
    refs: list = field(default_factory=list)  # [(body, sub)] to highlight; sub "" = the whole body


def errors(problems):
    return [p for p in problems if p.severity == ERROR]


def loose_pieces(shape):
    """True when two vertices of shape coincide: its solids or faces touch but are not joined (a plain
    compound), so every shared edge appears twice. A Slice or Boolean Fragments result shares them once."""
    points = [v.Point for v in shape.Vertexes]
    return any(p.distanceToPoint(q) < 1e-6 for i, p in enumerate(points) for q in points[i + 1 :])


def _has(body, sub):
    try:
        geometry.body_shape(body).getElement(sub)
        return True
    except Exception:
        return False


def meshed(study, bodies):
    """Names of what the mesh holds, for the items that refer to it: the bodies and the Air Region, which takes Mesh
    Sizes like a body. The job writer uses the same set."""
    return {b.Name for b in bodies} | {a.Name for a in objects.air_regions(study)}


def body_sizes(study, bodies):
    """[(body, size, item)]: the smallest whole-body Mesh Size on each body, else the default size. item is that Mesh
    Size, or the Mesh Sizes folder for the default. The job writer uses the same sizes."""
    found = {}
    for s in objects.mesh_sizes(study):
        for b, subs in objects.subs_by_body(s):
            if "" in subs and (b.Name not in found or s.Size.Value < found[b.Name][0]):
                found[b.Name] = (s.Size.Value, s)
    settings = study.MeshSizesGroup
    return [(b, *found.get(b.Name, (settings.DefaultMeshSize.Value, settings))) for b in bodies]


class _Report:
    def __init__(self):
        self.problems = []

    def error(self, text, item=None, refs=()):
        self.problems.append(Problem(ERROR, text, item, list(refs)))

    def warning(self, text, item=None, refs=()):
        self.problems.append(Problem(WARNING, text, item, list(refs)))


NO_BODY = "No body to mesh: the document has none of the Study's dimension, or the Study panel excludes them all."


def validate(study):
    """Every problem of the Study, errors and warnings, in a stable order. Each swept body is recognised once: unless
    the caller keeps sweeps.memo (the job writer does), it is kept here while the checks run."""
    kept = sweeps.memo
    if kept is None:
        sweeps.memo = {}
    try:
        return _validate(study)
    finally:
        if kept is None:
            sweeps.memo = None


def _validate(study):
    """validate, with sweeps.memo kept."""
    r = _Report()
    unavailable = geometry.export_unavailable(study)
    if unavailable:
        r.error(unavailable)
        return r.problems
    found = objects.studies(study.Document)
    if len(found) > 1:  # one Study per document: the whole document is its geometry
        labels = [s.Label for s in found]
        listed = f"{', '.join(labels[:-1])} and {labels[-1]}"
        if len(labels) == 2:
            r.error(f"This document has two Studies, {listed}: delete one.")
        else:
            r.error(f"This document has {len(labels)} Studies, {listed}: delete all but one.")
        return r.problems
    total = 13
    progress.step("Updating the air regions", 0, total)
    refresh_padding(study)
    progress.step("Collecting the bodies", 1, total)
    bodies, geometry_errors = geometry.study_geometry(study)  # with groups, the free objects
    for text in geometry_errors:
        r.error(text)
    grouped = objects.is_grouped(study)
    if not bodies and not grouped and not geometry_errors:
        r.error(NO_BODY)
    included = {b.Name for b in bodies}
    with_air = meshed(study, bodies)
    if grouped:  # mesh settings may sit on the cell objects, which are not free bodies; excitations on a drawing
        with_air |= {b.Name for b in objects.cell_bodies(study)}
        with_air |= {g.Name for g in objects.symmetric_groups(study)}
        included |= {g.Name for g in objects.symmetric_groups(study)}
    _old_items(study, r)
    progress.step("Checking that bodies do not overlap", 2, total)
    _body_overlaps(bodies, study.Dimension, r)
    known = {"bodies": bodies}  # what geometry.not_meshed needs, worked out once
    progress.step("Recognising the Swept Bodies", 3, total)
    meshed_names = {b.Name for b in bodies + objects.cell_bodies(study)}
    # recognised once, for every item
    sections = swept_sections(study, meshed=meshed_names) if study.Dimension == "3D" else {}
    progress.step("Checking the items' references", 4, total)
    _links(study, with_air, r, known, sections)
    _section_subs(study, with_air, sections, r)
    _idle_in_structured(study, with_air, sections, r)
    progress.step("Checking the mesh settings and Swept Bodies", 5, total)
    _settings(study, with_air, r, bodies + objects.cell_bodies(study), sections)
    if grouped:
        progress.step("Checking the Symmetric Groups", 6, total)
        _groups(study, bodies, r)
    else:
        progress.step("Checking the air region", 6, total)
        _air(study, bodies, r)
        progress.step("Checking the sliding interfaces", 7, total)
        _slides(study, bodies, r)
    meshed_bodies = bodies + objects.cell_bodies(study)  # with groups, the cells come besides the free objects
    progress.step("Checking mesh sizes against body thickness", 8, total)
    _coarse(study, meshed_bodies, r)
    progress.step("Checking the transfinite items", 9, total)
    _transfinite(study, meshed_bodies, r, sections)
    progress.step("Checking names", 10, total)
    _names(study, bodies, included, r)
    progress.step("Checking the materials", 11, total)
    _materials(study, r, known)
    progress.step("Checking the remaining references", 12, total)
    _links_not_bodies(study, bodies + objects.cell_bodies(study), r)
    progress.step("Done", total, total)
    return r.problems


def old_item_text(item):
    """What to do with a Symmetric Mesh item of an older version, which is not meshed."""
    top = getattr(item, "Top", None)
    return (
        f"Symmetric Mesh {item.Label} is from an older version. Add a Symmetric Group; Read from drawing fills it"
        f" from {top.Label if top is not None else 'its Mirror / Polar Array chain'}."
    )


def _old_items(study, r):
    for item in objects.old_items(study):
        r.error(old_item_text(item), item)


def _body_overlaps(bodies, dimension, r):
    """Bodies may only touch: where two overlap the mesher cannot give the region to either. Fixed and moving bodies
    alike; the Air Region is not a body, the bodies win where they overlap it."""
    unit = "mm³" if dimension == "3D" else "mm²"

    def size(shape):
        return shape.Volume if dimension == "3D" else shape.Area

    shapes = [(b, geometry.global_shape(b)) for b in bodies]
    for i, (a, sa) in enumerate(shapes):
        for b, sb in shapes[i + 1 :]:
            if not sa.BoundBox.intersect(sb.BoundBox):
                continue
            try:
                common = sa.common(sb)
            except Exception:  # OCC refuses some pairs; the mesher still reports an overlap
                continue
            amount = size(common)
            if amount <= 1e-6 * min(size(sa), size(sb)):
                continue
            pieces = common.Solids if dimension == "3D" else common.Faces
            c = max(pieces, key=size).CenterOfMass
            r.error(
                f"Bodies {objects.display_name(a)} and {objects.display_name(b)} overlap by {amount:.3g} {unit}"
                f" near ({c.x:.6g}, {c.y:.6g}, {c.z:.6g}). Bodies may only touch: make them with Part Slice or"
                " Boolean Fragments, or cut one out of the other.",
                b,
                [(a, ""), (b, "")],
            )


def _kind(item):
    return {
        objects.Excitation: "Excitation",
        objects.MeshSize: "Mesh Size",
        objects.RefineNear: "Refine Near",
        objects.AirGrading: "Air Grading",
        objects.SkinLayer: "Skin Layer",
        objects.SweptBody: "Swept Body",
        objects.TransfiniteBody: "Transfinite Body",
        objects.TransfiniteEdges: "Transfinite Edges",
        objects.Recombine: "Recombine",
    }[type(item.Proxy)]


def _links(study, included, r, known=None, sections=None):
    """Items left empty by a deleted body, bodies the Study does not mesh, sub-elements a body no longer has."""
    items = objects.excitations(study) if study.Dimension == "3D" else []  # 2D: no excitations yet
    items += [
        i
        for i in study.MeshSizesGroup.Group
        if not isinstance(i.Proxy, (objects.SymmetricMesh, objects.SymmetricGroup))
    ]
    for item in items:
        kind, by_body = _kind(item), objects.subs_by_body(item)
        if not by_body:
            r.error(f"{kind} {item.Label} refers to nothing (were its bodies deleted?). Pick again or delete it.", item)
            continue
        refused = objects.air_refusal(type(item.Proxy), [b for b, _ in by_body])
        if refused:
            airs = [(b, "") for b, _ in by_body if objects.is_air(b)]
            r.error(f"{kind} {item.Label}: {refused} Remove it from the item.", item, airs)
        for b, subs in by_body:  # kept on purpose, e.g. to mesh only part of a model; they just do not reach this mesh
            why = geometry.not_meshed(study, b, known) if b.Name not in included else None
            text = geometry.not_meshed_text(2, b, *why, k=kind, i=item.Label) if why is not None else None
            if text:
                r.warning(text, item, [(b, s) for s in subs])
        if study.Dimension == "3D" and isinstance(item.Proxy, (objects.TransfiniteBody, objects.Recombine)):
            # a pick on a swept body's section is a section pick; one on its end is _section_subs' error. A body the
            # Study does not mesh is not judged: its picks are unused (the warning above)
            faces = [
                (b, s)
                for b, subs in by_body
                if b.Name in included
                for s in subs
                if s.startswith("Face") and not section_pick(sections or {}, b, s)
            ]
            if faces:
                picked = ", ".join(f"{b.Label}.{s}" for b, s in faces)
                r.error(f"{kind} {item.Label}: pick whole solids in a 3D Study ({picked}).", item, faces)
        for b, subs in by_body:
            if b.Name not in included or (refused and objects.is_air(b)):
                continue
            for sub in subs:
                if sub and not _has(b, sub):
                    r.error(f"{kind} {item.Label}: body {b.Label} has no {sub}. Reselect it.", item, [(b, "")])
        if isinstance(item.Proxy, objects.TransfiniteBody):
            refs = {b.Name for b, _ in by_body}
            for b, subs in item.Corners:
                if b.Name not in refs:
                    r.error(
                        f"Transfinite Body {item.Label}: corner {b.Label}.{subs[0]} is not on one of its bodies.", item
                    )
                elif b.Name in included:
                    for sub in subs:
                        if not _has(b, sub):
                            r.error(
                                f"Transfinite Body {item.Label}: body {b.Label} has no {sub}. Reselect it.",
                                item,
                                [(b, "")],
                            )
        if isinstance(item.Proxy, objects.SweptBody):
            refs = {b.Name for b, _ in by_body}
            for b, subs in item.StartFace:
                if b.Name not in refs:
                    r.error(
                        f"Swept Body {item.Label}: the section face {b.Label}.{subs[0]} is not on one of its bodies.",
                        item,
                    )
                elif b.Name in included:
                    for sub in subs:
                        if sub and not _has(b, sub):
                            r.error(
                                f"Swept Body {item.Label}: {b.Label} has no {sub}. Reselect the section face.",
                                item,
                                [(b, "")],
                            )
    for m in objects.materials(study):
        # the assignment of a part has no body
        if m.Body is None and not getattr(m, "PartKey", ""):
            r.warning(f"Material assignment {m.Label} has no body (was it deleted?). Delete the assignment.", m)


def _settings(study, included, r, bodies=(), sections=None):
    """bodies: what the mesh holds besides the Air Region, for the Skin Layer's layer edges."""
    settings = study.MeshSizesGroup
    if settings.DefaultMeshSize.Value <= 0:
        r.error("The default mesh size must be greater than 0.", settings)
    if 0 < settings.MaxSize.Value < settings.MinSize.Value:
        r.error("The minimum mesh size is larger than the maximum.", settings)
    for s in objects.mesh_sizes(study):
        if s.Size.Value <= 0 and any(b.Name in included for b, _ in s.References):
            r.error(f"Mesh size {s.Label} must be greater than 0.", s)
    for e in objects.transfinite_edges(study):
        if e.Distribution == "Bump" and e.BumpCoefficient <= 0:
            r.error(f"Transfinite Edges {e.Label}: the Bump coefficient must be greater than 0.", e)
    parts = {}  # body Name -> _mesh_part, worked out once and only with Symmetric Groups
    for n in objects.refine_items(study):
        if any(b.Name in included for b, _ in n.References):
            if n.FineSize.Value <= 0:
                r.error(f"Refine Near {n.Label}: the fine size must be greater than 0.", n)
            elif n.CoarseSize.Value < n.FineSize.Value:
                r.error(f"Refine Near {n.Label}: the coarse size must not be smaller than the fine size.", n)
            if n.GrowthDistance.Value <= 0:
                r.error(f"Refine Near {n.Label}: the growth distance must be greater than 0.", n)
        unmeshed = [b for b in n.LimitTo if b.Name not in included]
        if unmeshed and len(unmeshed) == len(n.LimitTo):  # jobwriter.refine_entries leaves the item out
            r.warning(
                f"Refine Near {n.Label}: no body in Limit to is meshed by the Study; the refinement is skipped.", n
            )
            continue
        for b in unmeshed:
            r.warning(
                f"Refine Near {n.Label}: {objects.display_name(b)} in Limit to is not meshed by the Study; it has"
                " no effect there.",
                n,
            )
        if not objects.is_grouped(study):
            continue
        meshed_limit = [b for b in n.LimitTo if b.Name in included]
        picked = [b for b, _ in n.References if b.Name in included]
        for b in meshed_limit + picked:
            parts.setdefault(b.Name, _mesh_part(study, b))
        pick_parts = set().union(*(parts[b.Name] for b in picked))
        lost = set()  # the picked bodies whose job leaves the item out: apart from every body in Limit to
        if meshed_limit and pick_parts:
            apart = [b for b in meshed_limit if not parts[b.Name] & pick_parts]
            if len(apart) == len(meshed_limit):  # jobwriter.refine_entries leaves the item out of every job
                r.warning(
                    f"Refine Near {n.Label}: no body in Limit to is meshed with its picks; the refinement is skipped.",
                    n,
                )
                continue
            for b in apart:
                r.warning(
                    f"Refine Near {n.Label}: {objects.display_name(b)} in Limit to is meshed apart from its picks (a"
                    " Symmetric Group's cell objects are meshed on their own); it has no effect there.",
                    n,
                )
            limit_parts = set().union(*(parts[b.Name] for b in meshed_limit))
            for b in dict.fromkeys(picked):
                if parts[b.Name] and not parts[b.Name] & limit_parts:
                    lost.add(b.Name)
                    r.warning(
                        f"Refine Near {n.Label}: {objects.display_name(b)} is meshed apart from every body in Limit"
                        " to; it has no effect there.",
                        n,
                    )
        free = [
            (b, subs)
            for b, subs in objects.subs_by_body(n)
            if b.Name in included and b.Name not in lost and any(p.startswith("free") for p in parts[b.Name])
        ]
        _free_picks_on_copies(study, n, free, r)
    _skin_layers(study, included, bodies, r, sections or {})
    _swept_bodies(study, included, bodies, r, sections or {})
    _air_gradings(study, included, r)


def _selected_sections(items, body, sections):
    """The names ("<body>.<FaceN>", joined by ", ") of the selected section faces of body, a whole body of one of the
    Swept Body items; "" when the body has no solid with end faces, or a solid with end faces whose section face is not
    selected (_swept_bodies says so)."""
    starts = [s for w in items for b, subs in w.StartFace if b.Name == body.Name for s in subs if _has(body, s)]
    open_solids = [x for x in sections.get(body.Name, []) if x.start is not None]
    if not open_solids or not starts:
        return ""
    held = _held_solids(geometry.global_shape(body), starts)
    if any(x.solid not in held for x in open_solids):
        return ""
    return ", ".join(f"{body.Label}.{x.start}" for x in open_solids)


def _along_above_size(r, s, b, along, size):
    if along > size:
        r.warning(
            f"Skin Layer {s.Label}: the size along the surface ({along:g} mm) is larger than the mesh size of"
            f" {objects.display_name(b)} ({size:g} mm); that size is used",
            s,
            [(b, "")],
        )


def _skin_layers(study, included, bodies, r, sections=None):
    """Skin Layer items: whole conductors, or the section of a swept body, positive settings, and warnings where the
    layer does not do what it says. The air is refused in _links."""
    sections = sections or {}
    structured = {  # a Transfinite Body on a section structures the section only, not the body
        b.Name
        for t in objects.transfinite_bodies(study)
        for b, subs in objects.subs_by_body(t)
        if not subs or any(not section_pick(sections, b, sub) for sub in subs)
    }
    recombined = {b.Name for t in objects.recombine_items(study) for b, _ in objects.subs_by_body(t)}
    gridded = {  # a section structured by a Transfinite Body: a grid, where no quad rows are asked for
        b.Name
        for t in objects.transfinite_bodies(study)
        for b, subs in objects.subs_by_body(t)
        if any(section_pick(sections, b, sub) for sub in subs)
    }
    three = study.Dimension == "3D"
    swept_items = objects.swept_bodies(study)
    swept = {b.Name for w in swept_items for b, _ in objects.subs_by_body(w)}
    owners = {}  # body Name -> the first Skin Layer that has it
    ticked = {}  # body Name -> the first Skin Layer with Quad layers that has it whole: its ring's (jobwriter's)
    for s in objects.skin_layers(study):
        for b, sub in objects.item_refs(s) if s.QuadLayers else ():
            if sub == "":
                ticked.setdefault(b.Name, s)
    ringed = set()  # the bodies with a quad-layer ring whose finer picks _finer_picks has looked at
    known = None  # ring_context, made for the first body that asks for a ring
    swept_known = {}  # section_ring's, for every swept section
    for s in objects.skin_layers(study):
        if not any(b.Name in included for b, _ in s.References):
            continue
        picked = [(b, subs) for b, subs in objects.subs_by_body(s) if b.Name in included and not objects.is_air(b)]
        depth = s.SkinDepth.Value
        bad = False
        for ok, what in (
            (depth > 0, "the skin depth"),
            (s.ElementsPerDepth > 0, "elements per depth"),
            (s.LayerDepth > 0, "the layer depth"),
        ):
            if not ok:
                bad = True
                r.error(f"Skin Layer {s.Label}: {what} must be greater than 0.", s)
        if s.GrowthRatio < 1:  # FreeCAD does not save the limits; below 1 the meshers' loops never end
            bad = True
            r.error(f"Skin Layer {s.Label}: the growth ratio must be at least 1.", s)
        layer = s.LayerDepth * depth
        along = s.SurfaceSize.Value if s.QuadLayers and not bad else 0.0  # ignored with the tick off
        first = depth / s.ElementsPerDepth if not bad else 0.0
        above = along > first * (1 + 1e-9)  # not above the first layer height: that height is used
        if 0 < along < first * (1 - 1e-9):
            r.warning(
                f"Skin Layer {s.Label}: the size along the surface ({along:g} mm) is smaller than the first layer"
                f" height ({first:g} mm); the first layer height is used",
                s,
            )
        for b, subs in picked:
            name = objects.display_name(b)
            parts = [sub for sub in subs if sub]
            picks = {sub: section_pick(sections, b, sub) for sub in parts}
            start = next((x.start for x in sections.get(b.Name, []) if x.start), None)
            hint = f", or its section ({b.Label}.{start})" if start else ""
            refused = False
            for sub in parts:  # the section face is a section pick; a pick on the end is _section_subs' error
                if picks[sub] is None or (picks[sub][0] == "section" and not sub.startswith("Face")):
                    refused = True
                    r.error(f"Skin Layer {s.Label}: pick whole conductors{hint}, not {b.Label}.{sub}.", s, [(b, sub)])
            if refused:
                continue
            whole = not parts or "" in subs
            on_section = {  # solid -> its section face
                picks[sub][1]: sub
                for sub in parts
                if picks[sub] and picks[sub][0] == "section" and sub.startswith("Face")
            }
            for k in sorted(on_section):
                if above:
                    x = next(x for x in sections[b.Name] if x.solid == k)
                    _along_above_size(r, s, b, along, x.item.SectionSize.Value or objects.whole_body_size(study, b))
                if owners.setdefault((b.Name, k), s) is not s:  # two Skin Layers on one section
                    r.warning(
                        f"Skin Layer {s.Label}: {name} already has Skin Layer {owners[(b.Name, k)].Label}; the smallest"
                        " size wins, and only the first makes quad layers.",
                        s,
                        [(b, "")],
                    )
                if not (bad or whole):  # a whole-body pick of the body says it below
                    shape = geometry.global_shape(b)
                    _deeper_than_half(r, s, b, name, shape, three, layer, "its section face")
                    if s.QuadLayers and b.Name not in recombined and b.Name not in gridded:
                        face = shape.getElement(on_section[k])
                        height = depth / s.ElementsPerDepth
                        why = section_ring(study, b, shape, bodies, face, layer, height, swept_known)
                        if why == "":  # a smooth outline: quad rows, if they fit its curves
                            _rows_too_deep(r, s, b, name, face, layer)
                        elif why and owners[(b.Name, k)] is s:  # only the first Skin Layer on it makes quad layers
                            _section_warning(r, s, b, name, why)
            if not whole:
                continue
            if three and b.Name in swept and (faces := _selected_sections(swept_items, b, sections)):
                r.error(
                    f"Skin Layer {s.Label}: {name} is swept; pick its section face {faces} instead of the whole body.",
                    s,
                    [(b, "")],
                )
                continue
            first = owners.setdefault(b.Name, s)
            if first is not s:
                r.warning(
                    f"Skin Layer {s.Label}: {name} already has Skin Layer {first.Label}; the smallest size wins, and"
                    " only the first makes quad layers.",
                    s,
                    [(b, "")],
                )
            if b.Name in structured:
                r.warning(
                    f"Skin Layer {s.Label}: {name} is structured, and that wins; the Skin Layer does nothing there.",
                    s,
                    [(b, "")],
                )
                continue
            # a swept closed ring's skin is quad rows in its section (Parallel layers ticked), never prism layers
            quads = s.QuadLayers and not (three and b.Name in swept)
            kind, fill = ("parallel", "tetrahedra") if three else ("quad", "triangles")
            if quads and b.Name in recombined:
                r.warning(
                    f"Skin Layer {s.Label}: {name} is recombined; it gets the graded layer but no {kind} layers.",
                    s,
                    [(b, "")],
                )
            if bad:
                continue
            ring = b.Name in swept and sections.get(b.Name)  # a closed ring: quad rows in its section
            if above and ring:
                size = sections[b.Name][0].item.SectionSize.Value or objects.whole_body_size(study, b)
                _along_above_size(r, s, b, along, size)
            shape = geometry.global_shape(b)
            _deeper_than_half(r, s, b, name, shape, three, layer)
            if ring and s.QuadLayers and b.Name not in recombined and owners[b.Name] is s:  # its rows: the first's
                result = sweeps.recognise_body(shape)  # once per shape while Validate runs
                profiles = [] if isinstance(result, str) else [x.face for x in result]  # a str: no sweep, nothing said
                height = depth / s.ElementsPerDepth
                found = [section_ring(study, b, shape, bodies, f, layer, height, swept_known) for f in profiles]
                for why in dict.fromkeys(x for x in found if x):
                    _section_warning(r, s, b, name, why)
            if not quads or b.Name in recombined:
                continue
            free = objects.is_grouped(study) and _is_free(study, b)  # no layers there
            if above and not ring and not free:  # only where the layers are made can the size be used
                _along_above_size(r, s, b, along, objects.whole_body_size(study, b))
            if free:
                r.warning(
                    f"Skin Layer {s.Label}: {kind} layers are not made on free objects of a Study with Symmetric Groups;"
                    f" {name} gets graded {fill}.",
                    s,
                    [(b, "")],
                )
            elif three:
                why = _sharp_3d(study, b, shape, bodies, layer)
                if why:
                    where = "there yet" if why == "shared" else "on it"
                    what = layerrules.REASONS[why]
                    text = f"{name} {what}; parallel layers are not made {where}, so it gets graded tetrahedra."
                elif _cut_on_period(study, b, shape, bodies):
                    text = (
                        f"{name} is cut by a periodic boundary; parallel layers are not made there yet, so it gets"
                        " graded tetrahedra."
                    )
                elif _cut_on_copy(study, b, shape, bodies):
                    text = (
                        f"{name} meets a copy of another cell object on a cut; parallel layers need its cuts to be seams"
                        " with its own copies, so it gets graded tetrahedra."
                    )
                elif not isinstance(sweeps.recognise_body(shape), str):
                    text = (
                        f"{name} is a sweep; a Swept Body on it gives fewer and better elements than parallel layers."
                    )
                else:
                    continue
                r.warning(f"Skin Layer {s.Label}: {text}", s, [(b, "")])
            elif ticked.get(b.Name) is s:  # only the first ticked Skin Layer decides the ring
                known = known or ring_context(study, bodies)
                ring, reason, _ = skin_ring(study, b, shape, bodies, layer, depth / s.ElementsPerDepth, known)
                if reason:
                    r.warning(f"Skin Layer {s.Label}: {name} {RING_REASONS[reason]}", s, [(b, "")])
                elif ring and b.Name not in ringed:
                    ringed.add(b.Name)
                    height = depth / s.ElementsPerDepth  # the mesher's step along (meshcommon.along_sizes)
                    long = min(along, objects.whole_body_size(study, b))
                    alone = sum(b.Name in {x.Name for x, _ in t.References} for t in objects.skin_layers(study)) == 1
                    step = long if alone and long > height * (1 + 1e-9) else height
                    _finer_picks(study, included, b, name, shape, bodies, step, r)


def _finer_picks(study, included, body, name, shape, bodies, step, r):
    """Warn for each Mesh Size or Refine Near with a pick on a layer edge or corner of a 2D body that gets the quad-layer
    ring (body, its global shape and name), whose size is below the ring's step along the surface (step): the ring's
    structured pieces keep their steps there. The pick may be on the body or on a neighbour's edge or vertex lying on
    the layer edge."""
    finer = [(i, i.Size.Value) for i in objects.mesh_sizes(study)]
    finer += [(i, i.FineSize.Value) for i in objects.refine_items(study)]
    finer = [(i, size) for i, size in finer if 0 < size < step * (1 - 1e-9)]
    if not finer:
        return
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    layer = [e for e, real in layer_edges(study, body, shape, bodies) if real]
    for item, size in finer:
        for b, sub in [(b, s) for b, subs in objects.subs_by_body(item) if b.Name in included for s in subs]:
            if not sub.startswith(("Edge", "Vertex")) or not _has(b, sub):
                continue
            picked = geometry.global_shape(b).getElement(sub)
            if sub.startswith("Edge"):
                u0, u1 = picked.FirstParameter, picked.LastParameter
                points = [picked.valueAt(u0 + k * (u1 - u0) / 4) for k in (1, 2, 3)]
            else:
                points = [picked.Point]
            if any(_on(points, e, tol) for e in layer):
                r.warning(
                    f"{_kind(item)} {item.Label}: {name} has quad layers on its surface; their steps along it"
                    f" ({step:g} mm) are used there, not {size:g} mm.",
                    item,
                    [(b, sub)],
                )
                break


def _deeper_than_half(r, s, b, name, shape, three, layer, on="it"):
    """Warn when the Skin Layer's layer is deeper than half of the body: the whole body is skin. on: where a Mesh Size
    does the same, the section face of a swept body (on the whole of one it does nothing)."""
    t = thickness(shape) if three else thickness_2d(shape)
    if 0 < t < 2 * layer:
        depth = s.SkinDepth.Value
        r.warning(
            f"Skin Layer {s.Label}: the layer ({layer:g} mm) is deeper than half of {name} (about {t:.2g} mm"
            f" thick); the whole body is skin, so a Mesh Size of {depth / s.ElementsPerDepth:g} mm on {on} does"
            " the same.",
            s,
            [(b, "")],
        )


def _rows_too_deep(r, s, b, name, face, layer):
    """Warn when the quad rows of a Skin Layer on face, the section face of a swept body, do not fit: its outline
    curves tighter than the layer is deep, where the mesher gives graded triangles (meshsweep._free)."""
    tight = 0.0
    for e in face.Edges:
        u0, u1 = e.FirstParameter, e.LastParameter
        tight = max(tight, *(e.curvatureAt(u0 + k * (u1 - u0) / 8) for k in range(9)))
    if tight * layer > 1 + 1e-9:
        r.warning(
            f"Skin Layer {s.Label}: the quad rows ({layer:g} mm deep) do not fit the section of {name}, whose outline"
            f" curves with a radius of about {1 / tight:.3g} mm; it gets graded triangles. A layer shallower than that"
            " radius gets the quad rows.",
            s,
            [(b, "")],
        )


# why the section of a swept body with corners gets no quad-layer ring (section_ring), the text after "the section of
# <body> ": the mesher's meshsweep.RING_REASONS, which a test keeps equal
SECTION_REASONS = {
    "curve": "has a spline or an ellipse in its outline",
    "sharp": "has corners that meet in one point",
    "radius": "has a rounded corner smaller than the layer depth",
    "deep": "is too thin for the layer depth",
    "cut": "is cut at less than 30° to its surface",
    "steps": "has a first layer higher than the layer depth",
    "faces": "is split into several faces by its picks",
    "fit": "got no clean quad layers at its corners",
    "cell": "is a cell object's, where quad layers at corners are not made yet",
}


def _section_warning(r, s, b, name, reason):
    r.warning(
        f"Skin Layer {s.Label}: the section of {name} {SECTION_REASONS[reason]}; it gets graded triangles.",
        s,
        [(b, "")],
    )


def _swept_real(study, body, shape, bodies, solid, known):
    """The faces of solid (one of shape's, the global shape of a swept body) that are real surface as
    meshsweep.apply_swept reads them: in a Study with no Air Region and no Symmetric Groups (the mesher's bare model)
    every face; else those _surface_3d finds real, a face on another body with a Skin Layer of its own counted too, as
    the mesher's real_boundary counts every face shared with another body. known: section_ring's, which keeps
    _surface_3d's result per body."""
    if not objects.air_regions(study) and not objects.is_grouped(study):
        return list(solid.Faces)
    surface = known.setdefault("surface", {})
    if body.Name not in surface:
        surface[body.Name] = _surface_3d(study, body, shape, bodies, terminal_cuts=False)
    return next(real for s, real, _ in surface[body.Name] if s.isSame(solid))


def _straight_as_lines(face):
    """face, or the same face with each straight edge that is no Part.Line (a B-spline of an imported profile) made a
    line segment: meshsweep._ring_seg judges a line by its geometry, _ring_loops by its curve type."""

    def line(e):
        a, b = e.valueAt(e.FirstParameter), e.valueAt(e.LastParameter)
        straight = not _ring_curve(e) and abs(e.Length - a.distanceToPoint(b)) <= 1e-9 * e.Length
        return Part.LineSegment(a, b).toShape() if straight else e

    if all(line(e) is e for e in face.Edges):
        return face
    wires = [face.OuterWire] + [w for w in face.Wires if not w.isSame(face.OuterWire)]
    return Part.Face([Part.Wire([line(e) for e in w.OrderedEdges]) for w in wires])


def section_ring(study, body, shape, bodies, face, depth, first, known=None):
    """What the section of a swept body gets at its corners, as meshsweep._free decides it, when its skin asks for quad
    rows (the caller's: Parallel layers ticked, not recombined, not structured):
    - "" when its outline has no corner: no turn over 15° between its layer curves, or no layer curve. The quad rows
      of gmsh, which _rows_too_deep checks;
    - None when it has corners and gets the quad-layer ring;
    - else why it gets graded triangles: a key of SECTION_REASONS. In the mesher's order: "cell" for a cell object of
      a Symmetric Group, "steps", then skinring.build's RingError. Not foreseen here: "faces" (picks that split the
      section) and "fit", which only the mesher finds; a wire that is not one loop is "fit", as in the mesher, and so is
      a face whose straight edges made lines give no face.
    face: the section, the start face in shape (the body's global shape) or a closed ring's profile; depth: the layer
    depth, LayerDepth * SkinDepth; first: the first layer height. An edge of face is a layer curve when the side face
    of the solid on it is real surface (_swept_real). known: a dict the caller keeps for every section of one Validate
    run, holding what is the same for all of them."""
    if not _sharp(study, body, shape, bodies, 0.0, [(e, True) for e in face.Edges]):
        return ""  # no corner even with every edge a layer curve, so none with fewer: nothing more to work out
    known = {} if known is None else known
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    inside = Part.Vertex(_face_points(face)[0])
    solid = next((s for s in shape.Solids if any(f.isSame(face) for f in s.Faces)), None)
    solid = solid or next(s for s in shape.Solids if s.distToShape(inside)[0] < tol)  # a closed ring's profile
    real = _swept_real(study, body, shape, bodies, solid, known)

    def is_layer(e):
        middle = Part.Vertex(e.valueAt((e.FirstParameter + e.LastParameter) / 2))
        sides = [f for f in solid.Faces if not f.isSame(face) and f.distToShape(middle)[0] < tol]
        return any(f.isSame(g) for f in sides for g in real)

    edges = [(e, is_layer(e)) for e in face.Edges]
    if not _sharp(study, body, shape, bodies, 0.0, edges):  # also with no layer curve
        return ""
    if "cells" not in known:
        known["cells"] = {c.Name for c in objects.cell_bodies(study)}
    if body.Name in known["cells"]:
        return "cell"
    if next(skinring.layer_heights(first, depth, 1.0), None) is None:  # no step fits (the ratio does not matter)
        return "steps"
    normal = _normal(face, inside.Point)
    u = normal.cross(App.Vector(1, 0, 0) if abs(normal.x) < 0.9 else App.Vector(0, 1, 0)).normalize()
    v = normal.cross(u)
    try:
        flat = _straight_as_lines(face)
    except (Part.OCCError, ValueError, RuntimeError):  # its straight edges made lines give no face: no loop to build on
        return "fit"
    try:
        skinring.build(_ring_loops(flat, is_layer, lambda p: (p.dot(u), p.dot(v))), depth)
    except skinring.RingError as error:
        return "fit" if error.reason == "faces" else error.reason
    return None


SectionOf = namedtuple("SectionOf", "item solid start end")


def _held_solids(shape, faces):
    """The indices of the solids of shape that hold one of faces (names of shape's faces)."""
    given = [shape.getElement(s) for s in faces]
    return {k for k, solid in enumerate(shape.Solids) if any(f.isSame(g) for f in solid.Faces for g in given)}


def _faces_on(solid, shape, faces):
    """How many of faces (names of shape's faces) are faces of solid, one of shape's solids."""
    return sum(1 for s in faces if any(f.isSame(shape.getElement(s)) for f in solid.Faces))


def swept_sections(study, found=None, meshed=None):
    """{body Name: [SectionOf per solid]} for the whole bodies a Swept Body recognises, each from the first item that
    has it: the item, the solid's index, and the names of its start and end face (None for a closed ring), in the
    shape the References name (geometry.global_shape). found: {body Name: [Sweep]} when the caller has recognised the
    bodies already (the others are left out); else they are recognised here, as _swept_bodies does, those the Study
    meshes (meshed: their Names, the free bodies and the cell objects; worked out here when not given). The shape of a
    body that is left out is never taken: it may have none."""
    if found is None and meshed is None:
        meshed = {b.Name for b in geometry.study_geometry(study)[0] + objects.cell_bodies(study)}
    out, seen = {}, set()
    for item in objects.swept_bodies(study):
        for body, sub in objects.item_refs(item):
            if sub != "" or body.Name in seen or objects.is_air(body):
                continue
            if body.Name not in (meshed if found is None else found):
                continue
            seen.add(body.Name)
            shape = geometry.global_shape(body)
            if found is None:
                progress.step(f"Recognising {objects.display_name(body)} as a sweep (Swept Body {item.Label})")
                starts = [s for b, subs in item.StartFace if b.Name == body.Name for s in subs if _has(body, s)]
                result = sweeps.recognise_body(shape, starts)
            else:
                result = found[body.Name]
            if result is None or isinstance(result, str):
                continue
            out[body.Name] = [SectionOf(item, k, *names) for k, names in enumerate(sweeps.section_names(shape, result))]
    return out


def section_pick(sections, body, sub):
    """("section", k) when sub of body is solid k's start face, or an edge or vertex of it; ("end", k) when it is on
    the end face and not on the start face; else None, also for a name the body no longer has."""
    if sub == "" or body.Name not in sections or not _has(body, sub):
        return None
    shape = geometry.global_shape(body)
    for s in sections[body.Name]:
        if s.start is not None and sweeps.on_face(shape, s.start, sub):
            return ("section", s.solid)
        if s.end is not None and sweeps.on_face(shape, s.end, sub):
            return ("end", s.solid)
    return None


def _section_refs(study):
    """[(item, kind)] of the items that can pick a swept body's section, in the order of the job."""
    return (
        [(m, "Mesh Size") for m in objects.mesh_sizes(study)]
        + [(n, "Refine Near") for n in objects.refine_items(study)]
        + [(e, "Transfinite Edges") for e in objects.transfinite_edges(study)]
        + [(t, "Transfinite Body") for t in objects.transfinite_bodies(study)]
        + [(c, "Recombine") for c in objects.recombine_items(study)]
        + [(s, "Skin Layer") for s in objects.skin_layers(study)]
    )


def _used_on_section(kind, sub):
    """True when an item of kind does something with sub, a face, edge or vertex of a swept body's section: a
    Transfinite Body, Recombine or Skin Layer takes the section face, Transfinite Edges its edges, the others any."""
    if kind in ("Transfinite Body", "Recombine", "Skin Layer"):
        return sub.startswith("Face")
    if kind == "Transfinite Edges":
        return sub.startswith("Edge")
    return True


def section_items(study, sections=None):
    """[(item, body, solid index, [sub])]: every item with picks on the section of a swept body (its start face, or an
    edge or vertex of it) that the item can use (_used_on_section; Validate refuses the others), the subs of one solid
    together. Also a Refine Near whose Limit to leaves the body out; the job writer drops that one. sections:
    swept_sections(study), when the caller has it."""
    sections = swept_sections(study) if sections is None else sections
    out = []
    for item, kind in _section_refs(study):
        for body, subs in objects.subs_by_body(item):
            by_solid = {}
            for sub in subs:
                pick = section_pick(sections, body, sub)
                if pick and pick[0] == "section" and _used_on_section(kind, sub):
                    by_solid.setdefault(pick[1], []).append(sub)
            out += [(item, body, k, by_solid[k]) for k in sorted(by_solid)]
    return out


def section_selection(study, selection, corners=False):
    """What a 3D Transfinite Body, Recombine or Skin Layer panel stores for selection [(body, sub)] (sub "" for a body
    selected whole). A face clicked on a Symmetric Group's drawing is first moved to the cell (objects.to_cells), and
    the drawing's other picks then give nothing (a vertex there is a corner the panel moves to the cell itself), as in
    picked_bodies. The section face of a swept body is (body, FaceN); with corners (the Transfinite Body panel, which
    takes the clicked vertices as corners), a body of which only vertices on its section are selected gives nothing;
    any other pick gives the whole body."""
    tops = {g.Name for g in objects.symmetric_groups(study)}
    clicked = {b.Name for b, sub in selection if b.Name in tops and sub.startswith("Face")}
    picks = []
    for b, sub in selection:
        if b.Name in clicked and sub.startswith("Face"):
            picks += objects.to_cells(study, [(b, sub)])  # one no copy explains stays: the drawing, as a whole
        elif b.Name not in clicked:
            picks.append((b, sub))
    by_body = {}
    for b, sub in picks:
        by_body.setdefault(b.Name, (b, []))[1].append(sub)
    swept = any(sub for _, sub in picks) and objects.swept_bodies(study)
    sections = swept_sections(study) if swept else {}
    whole, faces = [], []
    for b, subs in by_body.values():
        kinds = {sub: section_pick(sections, b, sub) for sub in subs}
        on = [sub for sub in subs if kinds[sub] and kinds[sub][0] == "section"]
        if any(sub.startswith("Face") for sub in on):
            faces += [(b, sub) for sub in on if sub.startswith("Face")]
        elif not (corners and len(on) == len(subs) and all(sub.startswith("Vertex") for sub in on)):
            whole.append((b, ""))
    return list(dict.fromkeys(whole + faces))


def _section_subs(study, included, sections, r):
    """Picks on the section of a sweep that the item cannot use (_used_on_section) are refused; a Skin Layer's are
    _skin_layers' error. A pick on the end face of a sweep, or on an edge or vertex of it, is no section pick: a Mesh
    Size, Refine Near or Transfinite Edges there does nothing (a warning), a Transfinite Body, Recombine or Skin Layer
    is refused. The messages say which face is the section."""
    for item, kind in _section_refs(study):
        for b, subs in objects.subs_by_body(item):
            if b.Name not in included:
                continue
            for sub in subs:
                pick = section_pick(sections, b, sub)
                if not pick:
                    continue
                x = next(x for x in sections[b.Name] if x.solid == pick[1])
                if pick[0] == "section":
                    if kind in ("Transfinite Body", "Recombine") and not _used_on_section(kind, sub):
                        r.error(
                            f"{kind} {item.Label}: pick the section face {b.Label}.{x.start}, not {b.Label}.{sub}.",
                            item,
                            [(b, sub)],
                        )
                    elif kind == "Transfinite Edges" and not _used_on_section(kind, sub):
                        r.error(
                            f"Transfinite Edges {item.Label}: pick edges of the section of {b.Label}, not"
                            f" {b.Label}.{sub}.",
                            item,
                            [(b, sub)],
                        )
                    continue
                is_on = "is" if sub == x.end else "is on"
                where = (
                    f"its section is {b.Label}.{x.start}. Pick that, or set {x.end} as the Section face of Swept Body"
                    f" {x.item.Label}."
                )
                if kind in ("Mesh Size", "Refine Near", "Transfinite Edges"):
                    text = f"{kind} {item.Label}: {b.Label}.{sub} {is_on} the end of the sweep, so the {kind} does"
                    r.warning(f"{text} nothing there; {where}", item, [(b, sub)])
                else:
                    r.error(
                        f"{kind} {item.Label}: {b.Label}.{sub} {is_on} the end of the sweep; {where}", item, [(b, sub)]
                    )


def _idle_in_structured(study, included, sections, r):
    """A Refine Near on a structured section (a Transfinite Body on the section face), or a Mesh Size on vertices of
    it only, does nothing there; the mesher notes it too."""
    kinds = {o.Name: kind for o, kind in _section_refs(study)}
    rows = [row for row in section_items(study, sections) if row[1].Name in included]
    structured = {}  # (body Name, solid index) -> the first Transfinite Body on that section
    for item, b, k, _ in rows:
        if kinds[item.Name] == "Transfinite Body":
            structured.setdefault((b.Name, k), item)
    for item, b, k, subs in rows:
        kind, t = kinds[item.Name], structured.get((b.Name, k))
        if t is None or not (
            kind == "Refine Near" or (kind == "Mesh Size" and all(s.startswith("Vertex") for s in subs))
        ):
            continue
        r.warning(
            f"{kind} {item.Label}: the section of {objects.display_name(b)} is structured (Transfinite Body {t.Label}),"
            f" so the {kind} does nothing in it.",
            item,
            [(b, s) for s in subs],
        )


def _swept_bodies(study, included, bodies, r, sections=None):
    """Swept Body items: whole bodies that are sweeps, in a 3D Study (cell objects only, with Symmetric Groups), each in
    one item, not structured, and touching only the air and unstructured bodies by whole faces; a cell's faces toward
    the copies of its own group are seams, which meshgroups checks. The air is refused in _links."""
    items = [w for w in objects.swept_bodies(study) if any(b.Name in included for b, _ in w.References)]
    if not items:
        return
    sections = sections or {}
    three, grouped = study.Dimension == "3D", objects.is_grouped(study)
    structured = {}  # body Name -> the first Transfinite Body that has it
    for t in objects.transfinite_bodies(study):
        for b, subs in objects.subs_by_body(t):
            if not subs or any(not section_pick(sections, b, sub) for sub in subs):  # not only its section
                structured.setdefault(b.Name, t)
    recombined = {b.Name for t in objects.recombine_items(study) for b, _ in objects.subs_by_body(t)}
    owners = {}  # body Name -> the first Swept Body that has it
    found = []  # (item, body, shape): the sweeps, for the checks of their contacts
    for w in items:
        if not three:
            r.error(f"Swept Body {w.Label}: a 2D Study is already a cross-section; Swept Body is for 3D Studies.", w)
        picked = [(b, subs) for b, subs in objects.subs_by_body(w) if b.Name in included and not objects.is_air(b)]
        for b, subs in picked:
            parts = [sub for sub in subs if sub]
            for sub in parts:
                r.error(f"Swept Body {w.Label}: pick whole bodies, not {b.Label}.{sub}.", w, [(b, sub)])
            if parts or not three:
                continue
            name = objects.display_name(b)
            if grouped and _is_free(study, b):
                r.error(
                    f"Swept Body {w.Label}: {name} is a free object; in a Study with Symmetric Groups only cell objects"
                    " are swept.",
                    w,
                    [(b, "")],
                )
                continue
            first = owners.setdefault(b.Name, w)
            if first is not w:
                r.error(f"Swept Body {w.Label}: {name} is already in Swept Body {first.Label}.", w, [(b, "")])
                continue
            if b.Name in structured:
                r.error(
                    f"Swept Body {w.Label}: {name} also has Transfinite Body {structured[b.Name].Label}; a body is"
                    " swept or structured, not both.",
                    w,
                    [(b, "")],
                )
                continue
            progress.step(f"Recognising {name} as a sweep (Swept Body {w.Label})")
            shape = geometry.global_shape(b)
            # a stale start face is reported in _links; recognise_body only gets faces the body has
            starts = [s for sb, sub_list in w.StartFace if sb.Name == b.Name for s in sub_list if _has(b, s)]
            result = sweeps.recognise_body(shape, starts)
            if isinstance(result, str) and starts:
                # a start face a closed ring cannot have? Recognising again takes long: only a body that may be a ring
                solids = shape.Solids
                held = {k for k in _held_solids(shape, starts) if sweeps.holed(solids[k])}
                alone = sweeps.recognise_body(shape) if held else result
                if not isinstance(alone, str) and any(alone[k].closed for k in held):
                    r.error(
                        f"Swept Body {w.Label}: {name} is a closed ring; it has no section face to select. Remove the"
                        " section face.",
                        w,
                        [(b, "")],
                    )
                    continue
            if any(_faces_on(solid, shape, starts) > 1 for solid in shape.Solids):  # recognise_body takes the first
                r.error(
                    f"Swept Body {w.Label}: {name} has more than one section face on one solid. Keep one.", w, [(b, "")]
                )
                continue
            pipe = _refined_pipe(b)
            if isinstance(result, str):
                tell = pipe is not None and sweeps.PATH in result
                hint = f" {pipe.Label} has Refine on; try it with Refine off." if tell else ""
                r.error(f"Swept Body {w.Label}: {name} is not a sweep: {result}.{hint}", w, [(b, "")])
                continue
            if pipe is not None and any(s.spanning for s in result):
                r.warning(
                    f"Swept Body {w.Label}: {name} has faces that run across several pieces of its path, merged by"
                    f" Refine. With Refine off on {pipe.Label} its path is found faster and more reliably.",
                    w,
                    [(b, "")],
                )
            held = _held_solids(shape, starts)
            ends = [k for k, s in enumerate(result) if not s.closed]  # a closed ring has no section face to select
            missing = sum(1 for k in ends if k not in held)
            if missing:
                if len(ends) == 1:
                    text = f"select the section face of {name} (a flat end face of it)."
                else:
                    text = (
                        f"select the section face of each solid of {name} (a flat end face); {missing} of"
                        f" {len(ends)} have none."
                    )
                r.error(f"Swept Body {w.Label}: {text}", w, [(b, "")])
                continue
            # a seam that twists is meshed on the solid rebuilt in Frenet mode, which must be this one
            if any(s.rebuild and sweeps.rebuilt(solid, s) is None for solid, s in zip(shape.Solids, result)):
                r.error(f"Swept Body {w.Label}: {name} is not a sweep: {sweeps.TWISTS}.", w, [(b, "")])
                continue
            found.append((w, b, shape))
    swept = {b.Name for _, b, _ in found}
    _swept_win(study, included, swept, r, sections)
    others = [(o, geometry.global_shape(o)) for o in bodies if o.Name in included and not objects.is_air(o)]
    order = {b.Name: i for i, (_, b, _) in enumerate(found)}
    for i, (w, b, shape) in enumerate(found):
        name = objects.display_name(b)
        progress.step(f"Checking what Swept Body {w.Label}: {name} touches")
        tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
        box = shape.BoundBox
        box.enlarge(tol)
        solids = shape.Solids
        for k, solid in enumerate(solids):  # the solids of one reference touching each other
            if any(a > tol * tol for other in solids[k + 1 :] for a in _shared_areas(solid.Faces, other)):
                r.error(_touch_text(w, name, name, "swept"), w, [(b, "")])
                break
        said = set()  # a neighbour met in several frames (copies) is reported once
        neighbours = _swept_neighbours(study, b, box, others) if grouped else [(o, s, False) for o, s in others]
        for o, o_shape, copy in neighbours:
            if o.Name == b.Name or not box.intersect(o_shape.BoundBox):
                continue
            if o.Name in swept and order[o.Name] < i:
                continue  # the earlier of two swept bodies reports the contact
            areas = _shared_areas(shape.Faces, o_shape)
            what = "swept" if o.Name in swept else "structured" if o.Name in structured else None
            what = what or ("recombined" if o.Name in recombined else None)
            touching = any(a > 1e-6 * f.Area for a, f in zip(areas, shape.Faces))
            if not what and touching and not copy and _gets_prisms(study, o, bodies):
                what = "layered"  # the mesher grows its layers on the swept body's quads
            found_here = []
            if what and touching:
                found_here.append((_touch_text(w, name, objects.display_name(o), what), [(b, ""), (o, "")]))
            if copy and o.Name not in swept and o.Name not in structured:
                # a seam with another cell's copy: gmsh meshes that face itself, so the hand-made section cannot match
                for n, (f, a) in enumerate(zip(shape.Faces, areas), 1):
                    if a > 1e-6 * f.Area:
                        other = objects.display_name(o)
                        text = (
                            f"Swept Body {w.Label}: {name} meets a copy of {other} on {b.Label}.Face{n}; a swept cell"
                            f" can share faces only with its own copies. Put the cell's boundary through the middle of"
                            f" {name} or of {other} instead."
                        )
                        found_here.append((text, [(b, f"Face{n}")]))
            for n, (f, a) in enumerate(zip(shape.Faces, areas), 1):
                if 1e-6 * f.Area < a < (1 - 1e-6) * f.Area:
                    text = (
                        f"Swept Body {w.Label}: {objects.display_name(o)} touches only part of {b.Label}.Face{n} of"
                        f" {name}; a swept body's faces must be touched whole or not at all."
                    )
                    found_here.append((text, [(b, f"Face{n}"), (o, "")]))
            for text, refs in found_here:
                if text not in said:
                    said.add(text)
                    r.error(text, w, refs)
    _swept_clear_of_sliding(study, found, r)


def _refined_pipe(body):
    """The first Pipe feature of body (a PartDesign Body, or a link to one) that has Refine on, or None. Refine merges
    the faces of a pipe's pieces that lie on one surface: the flat top and bottom of a strip along a flat path."""
    body = geometry.link_target(body) or body
    features = getattr(body, "Group", None) or [body]
    return next((f for f in features if f.TypeId.endswith("Pipe") and getattr(f, "Refine", False) is True), None)


def _swept_neighbours(study, body, box, others):
    """[(body, shape, copy)] near box that a swept body of a Study with Symmetric Groups may touch, from others (the
    free objects and cell objects, [(body, shape)]), seen from body where it is drawn. For a cell object of a group they
    are moved into its frame from each of its copies: the free objects, and every copy of the other cell objects of its
    group and of the cell objects of the other groups. copy: True for a moved copy of another cell object of body's
    group (a seam the cell job meshes, not a contact where both are drawn). The faces toward its own copies are seams,
    which the cell job meshes, so those copies are left out. A body that is no cell object keeps others."""
    groups = objects.symmetric_groups(study)
    mine = next((g for g in groups if body in g.Cells), None)
    if mine is None:
        return [(o, s, False) for o, s in others]
    cells = {c.Name: g for g in groups for c in g.Cells}
    frames = [App.Matrix(*t).inverse() for t in objects.group_transforms(mine)]  # a copy of body back onto body
    moves = {g.Name: [App.Matrix(*t) for t in objects.group_transforms(g)] for g in groups}
    out = []
    for o, o_shape in others:
        if o.Name == body.Name:
            continue  # its own copies: seams
        group = cells.get(o.Name)
        seen = set()
        for frame in frames:
            for move in moves[group.Name] if group else [App.Matrix()]:
                m = frame * move
                key = tuple(round(v, 9) for v in m.A)
                if key in seen:
                    continue
                seen.add(key)
                if box.intersect(o_shape.BoundBox.transformed(m)):
                    moved = max(abs(a - b) for a, b in zip(m.A, App.Matrix().A)) > symmetry.TOL
                    out.append((o, o_shape.transformed(m), moved and group is not None and group.Name == mine.Name))
    return out


def _touch_text(w, name, other, what):
    if what == "layered":
        return (
            f"Swept Body {w.Label}: {name} touches {other}, which has parallel layers; a swept body may touch only the"
            " air and unstructured bodies without parallel layers."
        )
    return (
        f"Swept Body {w.Label}: {name} touches {other}, which is {what}; a swept body may touch only the air and"
        " unstructured bodies."
    )


def _shared_area(face, shape):
    """The area face shares with shape, 0 where OCC cannot tell."""
    try:
        return face.common(shape).Area
    except Part.OCCError:
        return 0.0


def _shared_areas(faces, shape):
    """_shared_area of each of faces with shape. Most neighbours whose boxes meet share nothing, and one boolean of all
    the faces tells that; only where they share a face is each asked."""
    try:
        if not Part.Compound(faces).common(shape).Faces:
            return [0.0] * len(faces)
    except Part.OCCError:  # then face by face, as OCC may manage the others
        pass
    return [_shared_area(f, shape) for f in faces]


def _swept_win(study, included, swept, r, sections=None):
    """A Mesh Size, Refine Near or Transfinite Edges that picks a swept body, but not its section, does nothing inside
    it: the sweep sets its own sizes. A Refine Near on the section that leaves the body out of Limit to does nothing
    there either."""
    sections = sections or {}
    for item, kind in _section_refs(study):
        if kind not in ("Mesh Size", "Refine Near", "Transfinite Edges"):
            continue
        for b, subs in objects.subs_by_body(item):
            if b.Name not in swept or b.Name not in included:
                continue
            name = objects.display_name(b)
            picks = {sub: section_pick(sections, b, sub) for sub in subs}
            if kind == "Refine Near" and item.LimitTo and b.Name not in {x.Name for x in item.LimitTo}:
                if any(p and p[0] == "section" for p in picks.values()):
                    r.warning(
                        f"Refine Near {item.Label}: {name} is not in its Limit to list; it does nothing in the section"
                        f" of {name}.",
                        item,
                        [(b, "")],
                    )
            lost = [sub for sub in subs if not picks[sub]]  # the end picks are errors of their own
            # a whole-body Mesh Size is the size a sweep falls back to, so only its sub-element picks are lost
            if not lost or (kind == "Mesh Size" and not any(lost)):
                continue
            start = next((x.start for x in sections.get(b.Name, []) if x.start), None)
            hint = f" Pick its section ({name}.{start}) instead." if start else ""
            r.warning(
                f"{kind} {item.Label}: {name} is swept, and that wins; the {kind} does nothing inside it.{hint}",
                item,
                [(b, "")],
            )


def _swept_clear_of_sliding(study, found, r):
    """A swept body may not touch a Sliding Interface's surface."""
    interfaces, airs = objects.sliding_interfaces(study), objects.air_regions(study)
    if not found or study.Movement != "Sliding motion" or not interfaces or not airs:
        return
    plane = airshapes.study_plane(study)
    try:
        air_shape = airshapes.air_shape(airs[0], plane)
    except ValueError:
        return  # _air reports it
    surfaces = _surfaces(interfaces, airs[0], air_shape, plane, _Report())
    for iface, surface in zip(interfaces, surfaces or []):
        for w, b, shape in found:
            if surface.distToShape(shape)[0] < 1e-6:
                r.error(
                    f"Swept Body {w.Label}: {objects.display_name(b)} touches the sliding interface {iface.Label};"
                    " swept bodies must keep clear of it.",
                    w,
                    [(b, "")],
                )


RING_REASONS = {  # why a 2D body with corners gets no quad-layer ring (skin_ring), the text after "<body> "
    "curve": "has a spline or an ellipse in its outline; quad layers at corners need lines and circular arcs, so it"
    " gets graded triangles.",
    "sharp": "has corners that meet in one point; quad layers are not made there, so it gets graded triangles.",
    "radius": "has a rounded corner smaller than the layer depth; quad layers are not made there, so it gets graded"
    " triangles.",
    "deep": "is too thin for the layer depth: the layers from two sides would meet, so it gets graded triangles.",
    "cut": "is cut at less than 30° to its surface; quad layers are not made there, so it gets graded triangles.",
    "faces": "is drawn as several faces; quad layers at corners need one face, so it gets graded triangles.",
    "period": "is cut by the periodic boundary; quad layers at corners are not made there, so it gets graded"
    " triangles.",
    "copy": "is cut where the copy of another cell object lies; quad layers at corners are not made there, so it gets"
    " graded triangles.",
    "ends": "has layers that would not meet those of its copy across the cell's side; quad layers at corners are not"
    " made there, so it gets graded triangles.",
    "row": "has a face that is surface in one copy and a seam in the others; quad layers at corners are not made there,"
    " so it gets graded triangles.",
    "split": "has another body's corner on its surface; quad layers at corners are not made there yet, so it gets"
    " graded triangles.",
    "steps": "has a first layer higher than the layer depth; no quad layers fit, so it gets graded triangles.",
}
SNAP = 1e-7  # mm: end points of a body's edges closer than this are one point of its outline (skin_ring)


def ring_context(study, bodies):
    """What skin_ring reads of the Study that is the same for every body: its plane (airshapes.study_plane) and the
    global shape of each of bodies; the Air Region's shape and the bodies' vertices are added when first asked for. A
    caller with many bodies makes it once and passes it as known."""
    return {"plane": airshapes.study_plane(study), "shapes": {o.Name: geometry.global_shape(o) for o in bodies}}


def _known_shape(known, obj):
    if obj.Name not in known["shapes"]:
        known["shapes"][obj.Name] = geometry.global_shape(obj)
    return known["shapes"][obj.Name]


def _known_points(known, obj):
    """The vertices of obj's global shape, as App.Vector."""
    points = known.setdefault("points", {})
    if obj.Name not in points:
        points[obj.Name] = [v.Point for v in _known_shape(known, obj).Vertexes]
    return points[obj.Name]


def _known_air(study, known):
    """The Air Region's shape in the Study's plane, or None when there is none or it cannot be made (_air reports
    it)."""
    if "air" not in known:
        known["air"] = None
        airs = objects.air_regions(study)
        if airs:
            try:
                known["air"] = airshapes.air_shape(airs[0], known["plane"])
            except ValueError:
                pass
    return known["air"]


def layer_edges(study, body, shape, bodies, known=None):
    """[(edge, is a layer edge)] for every edge of a 2D body's boundary longer than the tolerance, as the mesher reads
    the surface (meshcommon.real_boundary). A layer edge is shared with another meshed body, or lies inside the Air
    Region's face (not on its outline); in a Study with no Air Region every edge of a body outside the Symmetric
    Groups is a layer edge (the mesher's bare model). For a cell object the edges it shares with the other cell
    objects of its groups (each stretch against one of them) and its edges toward the free side (free_faces), as its
    cell job sees them: an edge on a seam or against a copy is a cut. known: ring_context's."""
    known = known or ring_context(study, bodies)
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    outline = None
    airs = objects.air_regions(study)
    mine = [g for g in objects.symmetric_groups(study) if body in g.Cells]
    cells = {c.Name for g in mine for c in g.Cells}
    free = [shape.getElement(n) for g in mine for n in free_faces(study, g, body)]
    bare = not cells and not airs
    if cells:
        bodies = [o for o in bodies if o.Name in cells]
    elif airs and _known_air(study, known) is not None:
        outline = Part.Compound(known["air"].Edges)
    box = shape.BoundBox
    box.enlarge(tol)
    others = [_known_shape(known, o) for o in bodies if o.Name != body.Name]
    others = [o for o in others if box.intersect(o.BoundBox)]
    face_edges = [e for f in shape.Faces for e in f.Edges]
    edges = [e for e in shape.Edges if e.Length > tol and sum(e.isSame(f) for f in face_edges) == 1]  # the boundary
    found = []
    for e in edges:
        if bare:
            found.append((e, True))
            continue
        samples = [e.valueAt(e.FirstParameter + k * (e.LastParameter - e.FirstParameter) / 4) for k in (1, 2, 3)]
        if cells:  # an edge can lie against several cell objects, one stretch each: each sample on one of them
            shared = all(any(_on([p], o, tol) for o in others) for p in samples)
        else:
            shared = any(_on(samples, o, tol) for o in others)
        shared = shared or any(e.isSame(f) for f in free)
        found.append((e, shared or (outline is not None and not _on(samples, outline, tol))))
    return found


def _sharp(study, body, shape, bodies, layer, edges=None):
    """True when a 2D body's layer edges (layer_edges; edges: their list when the caller has it) are not smooth: two
    meet with the direction turning by more than 15°, or one is curved tighter than the layer's depth."""
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    if edges is None:
        edges = layer_edges(study, body, shape, bodies)
    ends = []  # (point, direction leaving the point along the edge)
    for e, real in edges:
        if not real:
            continue
        u0, u1 = e.FirstParameter, e.LastParameter
        if any(e.curvatureAt(u0 + k * (u1 - u0) / 8) * layer > 1 for k in range(9)):
            return True
        ends.append((e.valueAt(u0), e.tangentAt(u0).normalize()))
        ends.append((e.valueAt(u1), -e.tangentAt(u1).normalize()))
    limit = math.cos(math.radians(15))
    for i, (p, a) in enumerate(ends):
        for q, b in ends[i + 1 :]:
            if p.distanceToPoint(q) < tol and -a.dot(b) < limit:  # the turn from arriving along -a to leaving along b
                return True
    return False


def skin_ring(study, body, shape, bodies, depth, first=0.0, known=None):
    """The quad-layer ring of a 2D body with corners (design rules 2 to 9), as (ring, reason, to_3d): (ring, None, _)
    when the body gets it; (None, reason, _) when it has corners but no ring, reason a key of RING_REASONS; (None,
    None, _) when its layer edges are smooth (_sharp false) or it has none. depth: the layer depth, LayerDepth *
    SkinDepth; first: the first layer height, SkinDepth / ElementsPerDepth ("steps" when it is higher than depth). The
    "curve" refusal counts every edge of the outline, cuts too. "split": a corner of another meshed body or of the Air
    Region's outline lies inside a layer edge (the fragment would split that piece; for a cell object see
    _corner_inside). A cell object of a Symmetric Group is read as its cell job sees it (layer_edges) and drawn where
    the cell lies; after the rules above it is refused with "row", "copy" or "ends" (_cell_ring). A 2D Study lies in
    the plane z = 0 or y = 0 (airshapes.study_plane): the ring is in that plane's coordinates, (x, y) or (z, x), and
    to_3d((u, v)) gives the App.Vector of a point of it. The quad-layer conditions of rule 1 (the first Skin Layer with
    the tick, not structured, recombined or a free object) are the caller's. known: ring_context's, from a caller
    that asks for many bodies."""
    known = known or ring_context(study, bodies)
    to_2d, to_3d = _plane_maps(known["plane"])
    edges = layer_edges(study, body, shape, bodies, known)
    if not _sharp(study, body, shape, bodies, depth, edges):
        return None, None, to_3d
    if next(skinring.layer_heights(first, depth, 1.0), None) is None:  # no step fits (the ratio does not matter)
        return None, "steps", to_3d
    if not all(_ring_curve(e) for e, _ in edges):
        return None, "curve", to_3d
    if len(shape.Faces) != 1:
        return None, "faces", to_3d
    try:
        loops = _ring_loops(shape.Faces[0], lambda e: any(real and e.isSame(x) for x, real in edges), to_2d)
        ring = skinring.build(loops, depth)
    except skinring.RingError as error:
        return None, error.reason, to_3d
    groups = [g for g in objects.symmetric_groups(study) if body in g.Cells]
    if groups:
        copies = _cell_copies(groups, shape)
        why = _cell_ring(body, shape, edges, ring, to_3d, copies)
        if why:
            return None, why, to_3d
        if _corner_inside(study, body, shape, bodies, edges, known, (groups, copies)):
            return None, "split", to_3d
        return ring, None, to_3d
    if _ends_on_period(study, shape, edges):
        return None, "period", to_3d
    if _corner_inside(study, body, shape, bodies, edges, known):
        return None, "split", to_3d
    return ring, None, to_3d


def _cell_copies(groups, shape):
    """[(cell, its shape moved, App.Matrix)] for every cell object of groups and every relative transform m of their
    copies, the identity left out, that brings it next to shape (the cell object where it is drawn). The transforms
    are symmetry.relative_transforms and their inverses: copy j lies as copy i would if the cell were moved by m."""
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    mine = _box(shape)
    mine = (*(v - tol for v in mine[:3]), *(v + tol for v in mine[3:]))
    out = []
    for g in groups:
        cells = [(c, geometry.global_shape(c)) for c in g.Cells]
        cells = [(c, s, _box(s)) for c, s in cells if not s.isNull()]
        if not cells:
            continue
        boxes = [b for _, _, b in cells]
        box = (*(min(b[k] for b in boxes) for k in range(3)), *(max(b[k] for b in boxes) for k in range(3, 6)))
        moves, seen = [], set()
        for m in symmetry.relative_transforms(objects.rules_of(g), box):
            for t in (m, symmetry.inverse(m)):
                key = tuple(round(float(v), 9) + 0.0 for v in t)
                if key not in seen and max(abs(a - b) for a, b in zip(t, symmetry.ID)) > symmetry.TOL:
                    seen.add(key)
                    moves.append([float(v) for v in t])
        for t in moves:
            for c, s, b in cells:
                if symmetry.boxes_meet(symmetry.moved_box(t, b), mine):
                    out.append((c, s.transformed(App.Matrix(*t)), App.Matrix(*t)))
    return out


def _same_edge(a, b, tol):
    """True when the edges a and b lie on each other: the same end points and a's middle on b."""
    ends, others = [v.Point for v in a.Vertexes], [v.Point for v in b.Vertexes]
    if len(ends) != len(others) or not all(min(p.distanceToPoint(q) for q in others) < tol for p in ends):
        return False
    return b.distToShape(Part.Vertex(a.valueAt((a.FirstParameter + a.LastParameter) / 2)))[0] < tol


def _shared_edges(edge, shape, tol):
    """The stretches of edge that lie on shape (a face), longer than tol."""
    try:
        return [e for e in edge.common(shape).Edges if e.Length > tol]
    except Part.OCCError:
        return []


def _cell_ring(body, shape, edges, ring, to_3d, copies):
    """Why the ring of a cell object (body, its shape and layer_edges' edges) cannot be meshed in its cell job, or None.
    copies: _cell_copies'. "row": a layer edge lies where a copy of the body has one of its edges, so it is a seam for
    the other copies; "copy": a cut shares length with a copy of another cell object; "ends": a copy of the body moves
    a cut onto a cut (its partner across the cell's side, or itself) and the ring's corners on the first do not land on
    those on the second."""
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    own = [m for c, _, m in copies if c.Name == body.Name]
    every = [e for e, _ in edges]
    for e, real in edges:
        if real and any(_same_edge(moved, f, tol) for moved in (e.transformed(m) for m in own) for f in every):
            return "row"
    cuts = [e for e, real in edges if not real]
    for e in cuts:
        if any(c.Name != body.Name and _shared_edges(e, s, tol) for c, s, _ in copies):
            return "copy"
    corners = [to_3d(p) for piece in ring.pieces for p in piece.corners]

    def ends(e):
        return [p for p in corners if e.distToShape(Part.Vertex(p))[0] < tol]

    def meet(ps, qs):
        return all(min((p - q).Length for q in qs) < tol for p in ps) if qs else not ps

    for e in cuts:
        for m in own:
            moved = e.transformed(m)
            for f in cuts:
                if _same_edge(moved, f, tol):
                    there, here = ends(f), [m.multVec(p) for p in ends(e)]
                    if not (meet(here, there) and meet(there, here)):
                        return "ends"
    return None


def _corner_inside(study, body, shape, bodies, edges, known, cell=None):
    """True when a vertex of another meshed body (bodies) or of the Air Region's outline lies on a layer edge of the 2D
    body (edges: layer_edges'; known: ring_context's), not at one of its ends. cell: (groups, copies) for a cell object (copies:
    _cell_copies'), whose cell job holds neither the Air Region nor the free objects: there the vertices of the other
    cell objects of its groups where they are drawn count, and the ends of each stretch of a layer edge that a copy of
    a cell object lies against; and a cut (not a layer edge) with a stretch against another cell object where it is
    drawn is split too: the fragment makes that stretch surface (an edge partly against a cell object, the rest of it
    left to the Air Region or a free object)."""
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    box = shape.BoundBox
    box.enlarge(tol)
    if cell:
        groups, copies = cell
        others = {c.Name: c for g in groups for c in g.Cells if c.Name != body.Name}
        shapes = [_known_shape(known, o) for o in others.values()]
        if any(_shared_edges(e, s, tol) for e, real in edges if not real for s in shapes):
            return True
        points = [p for o in others.values() for p in _known_points(known, o)]
        for e, real in edges:
            if real:
                points += [v.Point for _, s, _ in copies for x in _shared_edges(e, s, tol) for v in x.Vertexes]
    else:
        points = [p for o in bodies if o.Name != body.Name for p in _known_points(known, o)]
        if _known_air(study, known) is not None:
            points += [v.Point for v in known["air"].Vertexes]
    points = [p for p in points if box.isInside(p)]
    for e, real in edges:
        if not real:
            continue
        ends = (e.valueAt(e.FirstParameter), e.valueAt(e.LastParameter))
        for p in points:
            if min(p.distanceToPoint(q) for q in ends) > tol and e.distToShape(Part.Vertex(p))[0] <= tol:
                return True
    return False


def _plane_maps(plane):
    """(to_2d, to_3d) between a point of a 2D Study's plane (App.Vector) and its coordinates there: (x, y) in "XY",
    (z, x) in "ZX", so that the plane's normal is +Z or +Y and counter-clockwise turns about it."""
    if plane == "ZX":
        return (lambda v: (v.z, v.x)), (lambda p: App.Vector(p[1], 0, p[0]))
    return (lambda v: (v.x, v.y)), (lambda p: App.Vector(p[0], p[1], 0))


def _ring_curve(edge):
    """True for an edge skinring takes: a straight line or a circular arc."""
    return isinstance(edge.Curve, (Part.Line, Part.LineSegment, Part.Circle))


def _ring_loops(face, is_layer, to_2d):
    """The outline of face as skinring.build takes it: one loop per wire, the outer wire counter-clockwise and the
    holes clockwise in to_2d's coordinates, each a list of skinring.Seg whose layer is is_layer(edge). End points
    closer than SNAP are one point, and a line whose ends are one point is left out. RingError "curve" for an edge that
    is neither a line nor a circular arc, "faces" for a wire that is not one simple loop (three curves in a point)."""
    points = []

    def snap(v):
        p = to_2d(v)
        for q in points:
            if math.dist(p, q) <= SNAP:
                return q
        points.append((float(p[0]), float(p[1])))
        return points[-1]

    outer = face.OuterWire
    loops = []
    for wire in face.Wires:
        left = []  # (start, end, edge) not yet in the loop
        for e in wire.Edges:
            if not _ring_curve(e):
                raise skinring.RingError("curve", "an edge is neither a line nor a circular arc")
            a, b = snap(e.valueAt(e.FirstParameter)), snap(e.valueAt(e.LastParameter))
            if a == b and not isinstance(e.Curve, Part.Circle):  # shorter than SNAP: its neighbours meet in a point
                continue
            left.append((a, b, e))
        if not left:
            raise skinring.RingError("faces", "a wire of the outline has no length")
        loop, at = [], left[0][0]
        while left:
            found = [k for k, (a, b, _) in enumerate(left) if at in (a, b)] if loop else [0]
            if len(found) != 1:
                raise skinring.RingError("faces", f"the outline is not one loop at {at}")
            a, b, e = left.pop(found[0])
            forward = a == at
            start, end = (a, b) if forward else (b, a)
            if isinstance(e.Curve, Part.Circle):
                c, t = to_2d(e.Curve.Center), to_2d(e.tangentAt(e.FirstParameter))
                ccw = (a[0] - c[0]) * t[1] - (a[1] - c[1]) * t[0] > 0  # the arc turns left from its first point
                seg = skinring.Seg("arc", start, end, (float(c[0]), float(c[1])), ccw == forward, is_layer(e))
            else:
                seg = skinring.Seg("line", start, end, layer=is_layer(e))
            loop.append(seg)
            at = seg.end
        if at != loop[0].start:
            raise skinring.RingError("faces", "a wire of the outline does not close")
        if (_loop_area(loop) > 0) != wire.isSame(outer):
            loop = [
                skinring.Seg(s.kind, s.end, s.start, s.centre, not s.ccw if s.kind == "arc" else s.ccw, s.layer)
                for s in reversed(loop)
            ]
        loops.append(loop)
    return loops


def _loop_area(loop):
    """The signed area a loop of skinring.Seg encloses, positive when counter-clockwise: the polygon of its end
    points and, for each arc, the circular segment between the arc and its chord."""
    area = 0.0
    for s in loop:
        area += 0.5 * (s.start[0] * s.end[1] - s.end[0] * s.start[1])
        if s.kind == "arc":
            r = math.dist(s.start, s.centre)
            sweep = skinring.arc_sweep(s)  # 2 pi for a whole circle
            piece = 0.5 * r * r * (sweep - math.sin(sweep))
            area += piece if s.ccw else -piece
    return area


def _ends_on_period(study, shape, edges):
    """True when a cut edge of a 2D body (edges: layer_edges) lies on one of the periodic boundaries of an ordinary
    Study with sliding motion and a layer edge ends on it: the 2D counterpart of _cut_on_period."""
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    lines = _period_planes(study, tol)
    if not lines:
        return False
    layer_ends = [v for e, real in edges if real for v in e.Vertexes]
    for e, real in edges:
        if real or not any(v.isSame(w) for v in e.Vertexes for w in layer_ends):
            continue
        u0, u1 = e.FirstParameter, e.LastParameter
        points = [e.valueAt(u0 + k * (u1 - u0) / 4) for k in (1, 2, 3)] + [v.Point for v in e.Vertexes]
        if any(all(on(p) for p in points) for on in lines):
            return True
    return False


def _surface_3d(study, body, shape, bodies, terminal_cuts=True):
    """[(solid, real faces, cut faces)] for each solid of a 3D body with prism layers, as meshlayers sees them. A face
    is real when it lies on another meshed body (another solid of body too), or inside the Air Region (not on its
    outside); one on a conductor with a Skin Layer of its own and no prism layers (a terminal) is a cut, as no skin is
    there (terminal_cuts=False: real too, as the mesher's real_boundary has it). With no Air Region and no Symmetric
    Groups (the mesher's bare model) a face on no other body is real too. For a cell object, its faces toward the other
    cell objects of its groups and its faces toward the free side (free_faces), as its cell job sees them: a face on a
    seam or against a copy is a cut. Every other face is a cut."""
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    outline = None
    airs = objects.air_regions(study)
    mine = [g for g in objects.symmetric_groups(study) if body in g.Cells]
    cells = {c.Name for g in mine for c in g.Cells}
    free = [shape.getElement(n) for g in mine for n in free_faces(study, g, body)]
    bare = not cells and not airs
    if cells:
        bodies = [o for o in bodies if o.Name in cells]
    elif airs:
        try:
            outline = Part.Compound(airshapes.air_shape(airs[0], "3D").Faces)
        except ValueError:  # _air reports it
            pass
    terminals = _terminals(study) if terminal_cuts else set()
    box = shape.BoundBox
    box.enlarge(tol)
    others = [(o.Name in terminals, geometry.global_shape(o)) for o in bodies if o.Name != body.Name]
    others = [(t, o) for t, o in others if box.intersect(o.BoundBox)]
    out = []
    for k, solid in enumerate(shape.Solids):
        near = others + [(False, s) for j, s in enumerate(shape.Solids) if j != k]
        real, cuts = [], []
        for f in solid.Faces:
            points = _face_points(f)
            beside = [t for t, o in near if _on(points, o, tol)]
            inside = bare or (outline is not None and not _on(points, outline, tol))
            mesh_face = any(f.isSame(g) for g in free) or (not all(beside) if beside else inside)
            (real if mesh_face else cuts).append(f)
        out.append((solid, real, cuts))
    return out


def _terminals(study):
    """The names of the bodies with a Skin Layer of their own and no parallel layers, swept bodies left out: the
    terminals, against which a face of a body with parallel layers is a cut."""
    swept = {b.Name for w in objects.swept_bodies(study) for b, _ in objects.subs_by_body(w)}
    skins = [(s.QuadLayers, b.Name) for s in objects.skin_layers(study) for b, _ in objects.subs_by_body(s)]
    return {n for _, n in skins} - {n for quads, n in skins if quads} - swept


def _partly_on_terminal(study, body, solid, bodies):
    """True when a face of solid (one of body's) lies partly on a terminal (_terminals): more than none and less than
    all of its area, so the mesher's cut there is a patch inside the face. Not for a cell object, whose job sees no
    terminal."""
    if any(body in g.Cells for g in objects.symmetric_groups(study)):
        return False
    names = _terminals(study) - {body.Name}
    box = solid.BoundBox
    box.enlarge(1e-6 * max(1.0, box.DiagonalLength))
    near = [s for s in (geometry.global_shape(o) for o in bodies if o.Name in names) if box.intersect(s.BoundBox)]
    for f in solid.Faces if near else ():
        for o in near:
            area = _shared_area(f, o)
            if 1e-9 * f.Area < area < (1 - 1e-6) * f.Area:
                return True
    return False


def _face_points(face):
    """A few points inside face, away from its edges."""
    u0, u1, v0, v1 = face.ParameterRange
    grid = [(u0 + i * (u1 - u0) / 4, v0 + j * (v1 - v0) / 4) for i in (1, 2, 3) for j in (1, 2, 3)]
    return [face.valueAt(u, v) for u, v in grid if face.isPartOfDomain(u, v)] or [face.CenterOfMass]


def _normal(face, point):
    return face.normalAt(*face.Surface.parameter(point)).normalize()


def _sharp_3d(study, body, shape, bodies, layer):
    """Why a 3D body gets no prism layers (spec 6), a key of layerrules.REASONS, as meshlayers._check decides it, rule
    for rule and in its order, with layerrules' limits: "cut" when a face lies partly on a terminal
    (_partly_on_terminal), a cut face is not flat, meets a real face more than CUT_DEG off square at one of 7 points
    along their edge (ends included), or meets another cut on an edge that is no straight line, or between two parallel
    planes; "shared" when two cuts meet on an edge that lies on another meshed
    body (no air: its shape is not cut around the bodies) or another solid of body, or one of them is a seam with a
    copy of the cell object itself (_seam_cuts); "sharp" when two real faces have less than SHARP_DEG of material
    between them at one of 7 points along their edge, ends included (layerrules.material_angle; a point where a normal
    is missing, as at an apex, says nothing, as the mesher's nan does), or the side one of them lies on cannot be
    told; "tip" when a real face is a cone with its apex on the body and a full angle under TIP_DEG; "corner" when the
    mitre (layerrules.mitre) of the faces at a vertex of a real face has a residual above RESIDUAL. None when none of
    these holds or the body has no real surface. A gap too narrow or a layer too deep for the body's curves shows only
    in the mesh (the mesher's fold note), so layer is not used here."""
    for solid, real, cuts in _surface_3d(study, body, shape, bodies):
        if not real:
            continue  # no real surface: no layers, and nothing to say here
        if _partly_on_terminal(study, body, solid, bodies):
            return "cut"
        size = max(1.0, solid.BoundBox.DiagonalLength)
        tol = 1e-6 * size
        faces = solid.Faces
        signs = [_outward(solid, f, 1e-4 * size, tol) for f in faces]

        def index(f):
            return next(k for k, g in enumerate(faces) if f.isSame(g))

        def normal(k, p):  # the outward unit normal of face k at the point p, None where it has none (an apex)
            n = _normal_or_none(faces[k], p)
            return None if n is None else n * signs[k]

        def faces_at(element):
            return list(dict.fromkeys(index(f) for f in solid.ancestorsOfType(element, Part.Face)))

        mine = {index(f) for f in real}
        edges = [(e, faces_at(e)) for e in solid.Edges if e.Length > tol]
        seams = None
        for k in (index(f) for f in cuts):
            ns = [normal(k, p) for p in _face_points(faces[k])]
            if any(n is None or n.dot(ns[0]) < 1 - 1e-9 for n in ns):
                return "cut"
            for e, at in edges:
                if k not in at:
                    continue
                beside = [j for j in at if j in mine]
                if not beside:  # an edge between two cuts
                    if len(at) != 2 or not isinstance(e.Curve, Part.Line):
                        return "cut"
                    a, b = (normal(j, e.valueAt((e.FirstParameter + e.LastParameter) / 2)) for j in at)
                    if a is not None and b is not None and abs(a.dot(b)) > 1 - 1e-6:  # one plane split in two
                        return "cut"
                    if seams is None:
                        seams = {index(f) for f in _seam_cuts(study, body, shape, cuts, tol)}
                    if seams.intersection(at) or _edge_shared(e, body, shape, solid, bodies, tol):
                        return "shared"
                    continue
                for u in _params(e, 7):  # meshlayers.SAMPLES, the ends included
                    a, b = normal(beside[0], e.valueAt(u)), normal(k, e.valueAt(u))
                    if a is not None and b is not None:
                        off = math.degrees(math.acos(min(1.0, abs(a.dot(b)))))
                        if off < 90 - layerrules.CUT_DEG:
                            return "cut"
        for e, at in edges:
            pair = [j for j in at if j in mine]
            if len(pair) != 2:
                continue
            into = _into(faces[pair[0]], e, normal(pair[0], e.valueAt(_params(e, 3)[1])), 1e-4 * size)
            if into is None:  # the side face a lies on is unknown: a wrong one reads 360 - the angle, so refuse
                return "sharp"
            for u in _params(e, 7):  # meshlayers.SAMPLES, the ends included; no normal (an apex): no verdict there
                a, b = normal(pair[0], e.valueAt(u)), normal(pair[1], e.valueAt(u))
                if a is not None and b is not None:
                    side = e.tangentAt(u).cross(a).normalize() * into
                    if layerrules.material_angle(tuple(a), tuple(b), tuple(side)) < layerrules.SHARP_DEG:
                        return "sharp"
        for k in sorted(mine):
            cone = faces[k].Surface
            if isinstance(cone, Part.Cone) and any(v.Point.distanceToPoint(cone.Apex) < tol for v in faces[k].Vertexes):
                if 2 * math.degrees(abs(cone.SemiAngle)) < layerrules.TIP_DEG:
                    return "tip"
        for v in solid.Vertexes:
            at = faces_at(v)
            if not mine.intersection(at):
                continue
            rows = [(normal(j, v.Point), 1.0 if j in mine else 0.0) for j in at]
            rows = [(tuple(n), r) for n, r in rows if n is not None]
            if rows and layerrules.mitre([n for n, _ in rows], [r for _, r in rows])[1] > layerrules.RESIDUAL:
                return "corner"
    return None


def _params(edge, n):
    """n parameters along edge: 3 its quarter points, more spread end to end."""
    u0, u1 = edge.FirstParameter, edge.LastParameter
    return [u0 + k * (u1 - u0) / 4 for k in (1, 2, 3)] if n == 3 else [u0 + k * (u1 - u0) / (n - 1) for k in range(n)]


def _normal_or_none(face, point):
    """face's unit normal (as its normalAt gives it) at point, None where it has none (a cone's apex)."""
    try:
        n = face.normalAt(*face.Surface.parameter(point))
    except Part.OCCError:
        return None
    return n.normalize() if n.Length > 1e-12 else None


def _outward(solid, face, step, tol):
    """+1 when face's normal (normalAt) points out of solid, -1 when it points in, as meshlayers._signs finds it: by
    stepping off points inside the face along it. +1 when no point tells."""
    for p in _face_points(face):
        n = _normal_or_none(face, p)
        if n is None:
            continue
        ahead, behind = (solid.isInside(p + n * (s * step), tol, False) for s in (1, -1))
        if ahead != behind:
            return 1 if behind else -1
    return 1


def _into(face, edge, n, step):
    """+1 or -1: the side of edge that face lies on, as meshlayers._into finds it: the sign that turns the edge's
    tangent crossed with face's outward normal n (at edge's middle quarter point) into face; None when a step either
    way from that point is not on face."""
    if n is None:
        return None
    u = _params(edge, 3)[1]
    p, into = edge.valueAt(u), edge.tangentAt(u).cross(n).normalize()
    for s in (1, -1):
        if face.distToShape(Part.Vertex(p + into * (s * step)))[0] < 0.1 * step:  # beside face, not across its edge
            return s
    return None


def _edge_shared(edge, body, shape, solid, bodies, tol):
    """True when the edge (of solid, a solid of body's global shape) lies on another meshed body that is no air, or on
    another solid of shape: in the mesh a face of it meets the edge too (meshlayers._check's "shared"). The air is
    left out as its shape is not cut around the bodies."""
    box = edge.BoundBox
    box.enlarge(tol)
    others = [geometry.global_shape(o) for o in bodies if o.Name != body.Name and not objects.is_air(o)]
    others += [s for s in shape.Solids if not s.isSame(solid)]
    on = [edge.valueAt(u) for u in _params(edge, 3)]
    return any(box.intersect(o.BoundBox) and _on(on, o, tol) for o in others)


def _seam_cuts(study, body, shape, cuts, tol):
    """The cuts of a solid of a cell object that are seams, as meshgroups._layer_seams pairs them: a transform between
    the cell object's own copies moves another of its cuts onto it. A cut moved onto itself (on a mirror) is none. []
    for a body that is no cell object."""
    groups = [g for g in objects.symmetric_groups(study) if body in g.Cells]
    if not groups:
        return []
    own = [m for c, _, m in _cell_copies(groups, shape) if c.Name == body.Name]
    out = []
    for f in cuts:
        for d in cuts:
            if d.isSame(f) or abs(d.Area - f.Area) > 1e-6 * f.Area:
                continue
            if any(d.transformed(m).CenterOfMass.distanceToPoint(f.CenterOfMass) < tol for m in own):
                out.append(f)
                break
    return out


def _cut_on_copy(study, body, shape, bodies):
    """True when a cut face of a cell object lies on a copy of another cell object of its group: the cell job meshes
    that face itself, so prism layers cannot end there. The face test is that of a swept cell (_swept_bodies)."""
    if not any(body in g.Cells for g in objects.symmetric_groups(study)):
        return False
    cuts = [f for _, _, c in _surface_3d(study, body, shape, bodies) for f in c]
    if not cuts:
        return False
    box = shape.BoundBox
    box.enlarge(1e-6 * max(1.0, box.DiagonalLength))
    others = [(o, geometry.global_shape(o)) for o in bodies if not objects.is_air(o)]
    for o, o_shape, copy in _swept_neighbours(study, body, box, others):
        if copy and box.intersect(o_shape.BoundBox) and any(_shared_area(f, o_shape) > 1e-6 * f.Area for f in cuts):
            return True
    return False


def _cut_on_period(study, body, shape, bodies):
    """True when a cut face of a body of an ordinary Study with sliding motion lies on one of the two periodic
    boundaries (airshapes.period, which the job gets): the mesher makes no prism layers there yet."""
    planes = _period_planes(study, 1e-6 * max(1.0, shape.BoundBox.DiagonalLength))
    if not planes:
        return False
    for _, _, cuts in _surface_3d(study, body, shape, bodies):
        for f in cuts:
            points = _face_points(f) + [v.Point for v in f.Vertexes]
            if any(all(on(p) for p in points) for on in planes):
                return True
    return False


def _period_planes(study, tol):
    """[test(point) -> True on it] for the two periodic boundaries of an ordinary Study with sliding motion
    (airshapes.period, which the job gets), planes in 3D and lines in 2D; [] when it has none."""
    if objects.is_grouped(study) or study.Movement != "Sliding motion":
        return []
    period = airshapes.period(study)
    if not period:
        return []
    if period["kind"] == "rotation":
        planes = []
        for side in (0, 1):
            a = math.radians(period["start"] + side * period["angle"])
            c, s = math.cos(a), math.sin(a)
            planes.append(lambda p, c=c, s=s: abs(p.x * s - p.y * c) < tol and p.x * c + p.y * s > -tol)
    else:
        length = math.hypot(*period["vector"])
        n = App.Vector(*period["vector"]) / length
        planes = [lambda p, at=period["start"] + side * length: abs(p.dot(n) - at) < tol for side in (0, 1)]
    return planes


def _gets_prisms(study, body, bodies):
    """True when body gets prism layers in a 3D Study, as _skin_layers tells: a whole-body pick of a Skin Layer with
    QuadLayers, not swept, structured or recombined, not a free object of a Study with Symmetric Groups, refused by
    none of the mesher's rules (_sharp_3d), no cut on a periodic boundary or a copy of another cell object."""
    if study.Dimension != "3D" or not any(
        s.QuadLayers and any(b.Name == body.Name and not any(subs) for b, subs in objects.subs_by_body(s))
        for s in objects.skin_layers(study)
    ):
        return False
    for items in (objects.swept_bodies(study), objects.transfinite_bodies(study), objects.recombine_items(study)):
        if any(b.Name == body.Name for t in items for b, _ in objects.subs_by_body(t)):
            return False
    if objects.is_grouped(study) and _is_free(study, body):
        return False
    shape = geometry.global_shape(body)
    return not (
        _sharp_3d(study, body, shape, bodies, 0.0)
        or _cut_on_period(study, body, shape, bodies)
        or _cut_on_copy(study, body, shape, bodies)
    )


def _on(points, shape, tol):
    """True if every point lies on shape."""
    return all(shape.distToShape(Part.Vertex(p))[0] < tol for p in points)


def _beyond(element, body, step, tol):
    """A few points just outside body (a face in 2D, a solid in 3D) beyond an edge (a face in 3D) of its boundary, step
    from it along its normal, away from its ends and sides; [] where that cannot be told."""
    if element.ShapeType == "Edge":
        plane = body.Faces[0].normalAt(0, 0)
        u0, u1 = element.FirstParameter, element.LastParameter
        at = [
            (element.valueAt(u), element.tangentAt(u).cross(plane)) for u in (u0 + k * (u1 - u0) / 4 for k in (1, 2, 3))
        ]
    else:
        u0, u1, v0, v1 = element.ParameterRange
        grid = [(u0 + i * (u1 - u0) / 4, v0 + j * (v1 - v0) / 4) for i in (1, 2, 3) for j in (1, 2, 3)]
        at = [(element.valueAt(u, v), element.normalAt(u, v)) for u, v in grid if element.isPartOfDomain(u, v)]
    out = []
    for p, n in at:
        if n.Length < 1e-12:
            return []
        n.normalize()
        sides = [q for q in (p + n * step, p - n * step) if not _inside(q, [body], tol)]
        if len(sides) != 1:
            return []
        out += sides
    return out


def _inside(q, shapes, tol):
    """True if the point q lies in one of shapes: on a face in 2D, inside a solid in 3D."""
    for s in shapes:
        if s.Solids:
            if any(solid.isInside(q, tol, True) for solid in s.Solids):
                return True
        elif s.distToShape(Part.Vertex(q))[0] < tol:
            return True
    return False


def free_faces(study, group, body):
    """The faces (edges in 2D) of the boundary of a cell object of group that face the free side: the Air Region
    around the copies, free objects and the copies of other groups. Names of geometry.global_shape(body), in order.
    The cell job holds nothing beyond them, so the real surface of the body there is these faces. A face counts when
    the points just beyond it lie inside the Air Region, a free object or a copy of another group, and not in another
    cell object of group or a copy of one of its cell objects (the body's own place excluded): those are seams and
    contacts, which the cell job meshes. Beyond a cut of the domain (a side of the Air Region, a symmetry line of a
    half model) lies nothing. In a Study without an Air Region nothing lies beyond the surface either, and there a
    face with nothing beyond it counts."""
    shape = geometry.global_shape(body)
    size = max(1.0, shape.BoundBox.DiagonalLength)
    tol, step = 1e-6 * size, 1e-4 * size
    box = shape.BoundBox
    box.enlarge(2 * step)

    def near(shapes):
        return [s for s in shapes if box.intersect(s.BoundBox)]

    mine = (box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax)
    own = []  # the cells of group in every copy, the body where it is drawn left out
    for cell in group.Cells:
        cell_shape = geometry.global_shape(cell)
        if cell_shape.isNull():  # _groups reports it
            continue
        cell_box = _box(cell_shape)
        for t in objects.group_transforms(group):
            here = max(abs(a - c) for a, c in zip(t, symmetry.ID)) < symmetry.TOL
            if not (here and cell.Name == body.Name) and symmetry.boxes_meet(symmetry.moved_box(t, cell_box), mine):
                own.append(cell_shape if here else cell_shape.transformed(App.Matrix(*t)))
    cells = {c.Name for c in objects.cell_bodies(study)}
    free = [b for b in geometry.study_geometry(study)[0] if b.Name not in cells and not objects.is_air(b)]
    beside = near(geometry.global_shape(b) for b in free)
    others = [g for g in objects.symmetric_groups(study) if g.Name != group.Name and not g.Shape.isNull()]
    beside += near(p for g in others for p, _ in _elements(g)[0])
    bare = not objects.air_regions(study)
    for air in objects.air_regions(study)[:1]:  # validation allows one
        try:
            beside += near([airshapes.air_shape(air, airshapes.study_plane(study))])
        except ValueError:  # _air reports it
            pass
    three = study.Dimension == "3D"
    if three:
        walls, elements = [f for s in shape.Solids for f in s.Faces], shape.Faces
    else:
        walls, elements = [e for f in shape.Faces for e in f.Edges], shape.Edges
    found = []
    for n, element in enumerate(elements, 1):
        if sum(element.isSame(w) for w in walls) != 1:  # inside the body, between two of its pieces
            continue
        points = _beyond(element, shape, step, tol)
        if points and all(not _inside(q, own, tol) and (bare or _inside(q, beside, tol)) for q in points):
            found.append(f"{'Face' if three else 'Edge'}{n}")
    return found


def _air_gradings(study, included, r):
    """Air Grading items: each reference is an air (the Air Region, or a free object in a Study with Symmetric
    Groups), picked whole, and an air has one item, the first in the tree."""
    owners = {}  # air Name -> the first Air Grading that references it
    for g in objects.air_gradings(study):
        meshed = [(b, next((s for s in subs if s), "")) for b, subs in objects.subs_by_body(g) if b.Name in included]
        if not meshed:
            continue
        if g.GrowthDistance.Value <= 0:
            r.error(f"Air Grading {g.Label}: the growth distance must be greater than 0.", g)
        for b, sub in meshed:
            name = objects.display_name(b)
            if not objects.is_air(b) and not (objects.is_grouped(study) and _is_free(study, b)):
                r.error(
                    f"Air Grading {g.Label}: {name} is not an air. Pick the Air Region (or, in a Study with Symmetric"
                    " Groups, a free object that is air).",
                    g,
                    [(b, "")],
                )
            elif sub:
                r.error(f"Air Grading {g.Label}: pick the whole air, not {b.Label}.{sub}.", g, [(b, sub)])
            elif owners.setdefault(b.Name, g) is not g:
                r.error(
                    f"Air Grading {g.Label}: {name} already has Air Grading {owners[b.Name].Label}; one per air.",
                    g,
                    [(b, "")],
                )


def _is_free(study, body):
    """True for a body that no Symmetric Group holds as a cell object and that is not a group's drawing."""
    return any(p.startswith("free") for p in _mesh_part(study, body))


def _free_picks_on_copies(study, n, free, r):
    """Refine Near n in a Study with Symmetric Groups: the free model meshes without the copies, so the picks of free
    bodies and of the Air Region (free: [(body, subs)]) do not refine where they meet the copies. A whole body is
    refined only where it meets other free objects; a picked face or edge that lies on the copies is dropped from the
    free model there."""
    copies = None
    for body, subs in free:
        name = objects.display_name(body)
        if "" in subs:
            r.warning(
                f"Refine Near {n.Label}: in a Study with Symmetric Groups, {name} is refined only where it meets other"
                " free objects, not where it meets the copies of a Symmetric Group.",
                n,
            )
            continue
        shape = None
        for sub in subs:
            if not sub.startswith(("Face", "Edge")):
                continue
            if copies is None:  # worked out once, and only when a face or an edge is picked
                copies = [p for g in objects.symmetric_groups(study) if not g.Shape.isNull() for p in _elements(g)[0]]
            if shape is None:
                plane = airshapes.study_plane(study)
                try:
                    shape = airshapes.air_shape(body, plane) if objects.is_air(body) else geometry.global_shape(body)
                except ValueError:
                    continue  # _air reports it
            try:
                element = shape.getElement(sub)
            except Exception:  # a stale name: _links reports it
                continue
            if _lies_on(element, copies):
                r.warning(
                    f"Refine Near {n.Label}: {sub} of {name} lies on the copies of a Symmetric Group, which are meshed"
                    " apart; it is not refined there.",
                    n,
                    [(body, sub)],
                )


def _lies_on(element, copies):
    """True if a face or an edge shares an area (a length, for an edge) with the solids or faces copies, as
    _elements gives them. A pair OCC cannot compute counts as not lying on."""
    box = element.BoundBox
    tol = 1e-6 * max(1.0, box.DiagonalLength)
    box.enlarge(tol)
    for piece, piece_box in copies:
        if not box.intersect(piece_box):
            continue
        try:
            if element.distToShape(piece)[0] > tol:
                continue
            common = element.common(piece)
        except Part.OCCError:
            continue
        size = sum(f.Area for f in common.Faces) if element.ShapeType == "Face" else sum(e.Length for e in common.Edges)
        if size > tol:
            return True
    return False


def _mesh_part(study, body):
    """The meshes body is in with Symmetric Groups, as a set: its group for a cell object (one per group that holds
    it), "free fixed" or "free moving" for a free body by its side (the Air Region is on the fixed side), nothing for
    a group's drawing, which no job meshes."""
    if objects.is_air(body):
        return {"free fixed"}
    found = {f"group {g.Name}" for g in objects.symmetric_groups(study) if body in g.Cells}
    if found:
        return found
    if body in objects.symmetric_groups(study):
        return set()
    return {"free moving" if body.Name in sides.moving(study) else "free fixed"}


def thickness(shape):
    """About how thick a solid is, 4 V / A: the diameter of a long round wire."""
    return 4 * shape.Volume / shape.Area if shape.Area > 0 else 0.0


def thickness_2d(face):
    """About how thick a face is, 4 A / perimeter: the diameter of a round wire."""
    perimeter = sum(e.Length for e in face.Edges)
    return 4 * face.Area / perimeter if perimeter > 0 else 0.0


def _coarse(study, bodies, r):
    """A 3D body thinner than its mesh size gets a few broken triangles on a curved face, and the 3D mesh often fails
    with overlapping facets. Flat faces and 2D Studies mesh at any size. Only whole-body sizes count; smaller sizes on
    faces or edges may still save it."""
    if study.Dimension != "3D":
        return
    settings = study.MeshSizesGroup
    for body, size, item in body_sizes(study, bodies):
        shape = geometry.global_shape(body)
        if all(f.Surface.TypeId == "Part::GeomPlane" for f in shape.Faces):
            continue
        size *= settings.SizeFactor
        if settings.MaxSize.Value > 0:
            size = min(size, settings.MaxSize.Value)
        if settings.MinSize.Value > 0:
            size = max(size, settings.MinSize.Value)
        t = thickness(shape)
        if size > 0 and 0 < t < size:
            r.warning(
                f"Mesh size {size:g} mm is larger than {objects.display_name(body)} is thick (about {t:.2g} mm):"
                " the mesher may fail with overlapping facets. Add a smaller Mesh Size for it.",
                item,
                [(body, "")],
            )


def refresh_padding(study):
    """Padding mode Air Regions follow the Study's bodies as they are now: a body drawn later, edited since the last
    recompute or moved with a container counts. Recomputes the air and what it depends on, no more.
    Sliding Interfaces and the drawings of Symmetric Groups that no link keeps up to date are recomputed too.
    Validate and Run Mesh call it. The drawings go first: a Padding mode air fits round them."""
    for item in objects.symmetric_groups(study):  # a moved container of a cell is not linked
        if objects.stale_drawing(item):
            item.touch()
            study.Document.recompute([item])
    objects.refresh_sized_by(study)
    plane = None
    for air in objects.air_regions(study):
        if air.SizeMode != "Padding":
            continue
        plane = plane or airshapes.study_plane(study)
        if _off_size(air, plane):  # e.g. a container moved that no link reports
            air.touch()
        group = [air, *air.OutListRecursive]  # an object recomputed alone does not recompute what it depends on
        if any("Touched" in o.State for o in group):
            study.Document.recompute(group)
    for iface in objects.sliding_interfaces(study):  # the tops are not linked: a new height or a moved top
        if objects.stale_sliding_cylinder(iface):
            iface.touch()
            study.Document.recompute([iface])


def _off_size(air, plane):
    """True if the size properties of a Padding mode air are not what its bodies give now."""
    try:
        size = airshapes.padded_size(air, list(air.SizedBy), plane)
    except ValueError:  # _padding reports it
        return False
    return any(objects._differs(getattr(air, name), value) for name, value in size.items())


def _padding_sides(air, plane):
    """[(side name, property key)] of the padding the Air Region's shape and plane use: "+X", "-Z", "outer"."""
    return [
        (key.lower() if key in ("Outer", "Inner") else ("+" if key.endswith("Plus") else "-") + key[0], key)
        for key, _ in airshapes.padding_sides(air.AirShape, plane)
    ]


def _padding(air, bodies, plane, r):
    """Padding mode: no negative padding and a size the bodies give. True if the air can be built."""
    prefix = f"Air Region {objects.display_name(air)}: "
    negative = [
        side
        for side, prop in _padding_sides(air, plane)
        if getattr(air, f"Pad{prop}Percent") < 0 or getattr(air, f"Pad{prop}").Value < 0
    ]
    for side in negative:
        r.error(prefix + f"padding must not be negative ({side}).", air)
    if negative:
        return False
    loops = objects.dependents_of(air)
    dependent = [b for b in bodies if b.Name in loops]
    for body in dependent:
        r.error(prefix + f"body {objects.display_name(body)} depends on the Air Region; it cannot size it.", air)
    if dependent:
        return False
    try:
        airshapes.padded_size(air, bodies, plane)
    except ValueError as e:
        text = str(e)
        r.error(text if text.startswith(prefix) else prefix + text, air)
        return False
    return True


def _air(study, bodies, r, cells=(), filled=False):
    """One Air Region, a shape the Study's plane allows, and every body inside it. cells: names of cell objects,
    which a Custom shape may not be (a Custom shape is never one of the bodies: geometry.air_sources)."""
    airs = objects.air_regions(study)
    if not airs:
        return
    if len(airs) > 1:
        r.error("Only one Air Region per Study: " + ", ".join(a.Label for a in airs) + ". Delete the others.", airs[1])
    air, plane = airs[0], airshapes.study_plane(study)
    prefix = f"Air Region {objects.display_name(air)}: "
    off_axis = air.AirShape == "Box" and air.Center.x - air.Length.Value / 2 < -airshapes.TOL
    if plane == "ZX" and (air.AirShape == "Custom" or off_axis):
        r.error(prefix + "in a ZX (axisymmetric) Study use a half disc or a rectangle starting on the Z axis.", air)
        return
    if air.SizeMode == "Padding" and not _padding(air, bodies, plane, r):
        return
    try:
        shape = airshapes.air_shape(air, plane)
    except ValueError as e:
        text = str(e)
        r.error(text if text.startswith(prefix) else prefix + text, air)
        return
    if air.AirShape == "Custom":
        source = air.Source
        if source.Name in set(cells):  # the mesher would find it overlapping the copies
            r.error(
                f"{source.Label} is the Custom shape of Air Region {objects.display_name(air)};"
                " take it out of the Symmetric Group.",
                air,
                [(source, "")],
            )
            return
        if not _custom_fits(shape, plane):
            need = "a solid" if plane == "3D" else f"a face in the Study's {plane} plane"
            r.error(prefix + f"the Custom body {source.Label} must be {need}.", air, [(source, "")])
            return
    holder = airshapes.filled_air(air, plane) if filled else shape  # with groups: the outer boundary, holes filled
    hint = ""
    if filled and air.AirShape == "Custom":
        hint = " A Custom air must enclose the copies; a hole through it is not filled."
    for body in bodies:
        body_shape = geometry.global_shape(body)
        measure = body_shape.Volume if plane == "3D" else body_shape.Area
        if airshapes.outside(body_shape, holder, plane) > 1e-6 * measure:
            r.error(
                f"{body.Label} is not fully inside Air Region {objects.display_name(air)}.{hint}", air, [(body, "")]
            )


def _custom_fits(shape, plane):
    """True if a Custom air shape suits the Study: solids in 3D; in 2D faces in the Study's plane and no solid."""
    if plane == "3D":
        return bool(shape.Solids)
    return bool(shape.Faces) and not shape.Solids and all(geometry.plane_of(f) == plane for f in shape.Faces)


def _slides(study, bodies, r):
    """Sliding: an Air Region and Sliding Interfaces that cut it, interfaces that agree on the side of each piece of
    the air, no body across a sliding surface and a body on the moving side (as sides.moving finds it, from the same
    pieces of air)."""
    interfaces = objects.sliding_interfaces(study)
    if study.Movement != "Sliding motion":
        for i in interfaces:
            r.warning(f"Sliding Interface {i.Label} is not used: the Study has no movement.", i)
        return
    airs = objects.air_regions(study)
    if not airs or not interfaces:
        r.error("Sliding motion needs an Air Region and at least one Sliding Interface.")
        return
    plane = airshapes.study_plane(study)
    if plane == "ZX":
        r.error("Sliding motion is not supported in a ZX (axisymmetric) Study.")
        return
    try:
        air_shape = airshapes.air_shape(airs[0], plane)
    except ValueError:
        return  # _air reports it
    surfaces = _surfaces(interfaces, airs[0], air_shape, plane, r)
    if surfaces is None:
        return
    cells = airshapes.cells(air_shape, surfaces)  # once: the bodies are sorted into them below
    piece_side, disagreements = sides.piece_sides(cells, interfaces, surfaces, plane)
    for text, iface in disagreements:
        r.error(text, iface)
    unplaced, moving = False, False  # a body not in one cell; a body in a moving cell
    hint = ""
    if any(i.Kind != "Linear" for i in interfaces):
        hint = " Rotation is about the global Z axis; put the machine axis on Z."
    for body in bodies:
        shape = geometry.global_shape(body)
        measure = shape.Volume if plane == "3D" else shape.Area
        if airshapes.outside(shape, air_shape, plane) > 1e-6 * measure:
            unplaced = True
            continue  # _air reports a body outside the air
        k = airshapes.cell_of(shape, cells)
        if k is None:
            unplaced = True
            r.error(f"{body.Label} crosses a Sliding Interface." + hint, body, [(body, "")])
        elif piece_side[k] == "moving":
            moving = True
    if unplaced or disagreements:
        return  # the sides cannot be judged until those are fixed
    if not moving:
        r.error("No body is on the moving side of the Sliding Interfaces.")


def _surfaces(interfaces, air, air_shape, plane, r):
    """The slide surface of every interface, or None after reporting an interface that cannot be used."""
    surfaces, ok = [], True
    if len({"rotation" if i.Kind != "Linear" else "translation " + i.MotionAxis for i in interfaces}) > 1:
        r.error(
            "Sliding Interfaces "
            + ", ".join(i.Label for i in interfaces)
            + " move in different ways: a Study has one motion, a rotation about Z (Rotational, Axial gap)"
            " or a translation along one axis (Linear).",
            interfaces[-1],
        )
        ok = False
    for i in interfaces:
        name = f"Sliding Interface {i.Label}"
        if i.Kind == "Linear" and air.AirShape != "Box":
            r.error(f"{name}: a Linear interface needs a Box Air Region.", i)
            ok = False
            continue
        try:
            surface = airshapes.slide_surface(i, air_shape, plane)
        except ValueError as e:
            r.error(str(e), i)
            ok = False
            continue
        if not surface.Edges:
            r.error(f"{name} does not cut the Air Region.", i)
            ok = False
            continue
        full = airshapes.full_turn(i, air_shape, plane)
        if full and i.Divisions % 2:
            r.error(f"{name}: Divisions must be even for a full 360° interface (it is meshed in two halves).", i)
            ok = False
        pieces = len(surface.Faces if plane == "3D" else surface.Edges)
        if pieces != (2 if full else 1) or not _marked(i, surface, plane):
            r.error(f"{name} does not span the Air Region: its surface is cut into pieces by the air boundary.", i)
            ok = False
            continue
        surfaces.append(surface)
    return surfaces if ok else None


def _marked(iface, surface, plane):
    """True if the slide point (2D) or slide edge (3D) exists and lies on the slide surface."""
    try:
        marker = airshapes.slide_marker(iface, surface, plane)
    except ValueError:
        return False
    return plane == "3D" or surface.distToShape(marker)[0] < airshapes.TOL


def _transfinite(study, bodies, r, sections=None):
    """R1 to R3: a face (a whole body in 3D, or the section of a swept body) in one Transfinite Body, an edge in one
    Transfinite Edges, every edge of a structured face counted (not on a section: the add-on counts the rest), no loose
    compound pieces, corners on a structured face."""
    sections = sections or {}
    included = {b.Name for b in bodies}
    owner = {}  # (body name, face) -> Transfinite Body
    entries = []  # (t, b, whole body, the faces of b that t owns)
    for t in objects.transfinite_bodies(study):
        if study.Dimension == "2D":
            picks = objects.face_picks(t)
        else:  # a pick of a section face is that face; any other pick is the whole body; the end is _section_subs'
            picks = []
            for b, subs in objects.subs_by_body(t):
                kinds = [section_pick(sections, b, sub) for sub in subs]
                faces = sorted(
                    {sub for sub, k in zip(subs, kinds) if k and k[0] == "section" and sub.startswith("Face")}
                )
                if not subs or None in kinds:
                    picks.append((b, []))
                if faces:
                    picks.append((b, faces))
        for b, faces in picks:
            if b.Name not in included:
                continue
            owned = []
            clashes = {}  # first Transfinite Body -> the faces of b it shares with t
            for face in objects.structured_faces(b, faces):
                if not _has(b, face):  # _links reports it
                    continue
                first = owner.setdefault((b.Name, face), t)
                if first is t:
                    owned.append(face)
                else:
                    clashes.setdefault(first, []).append(face)
            for first, shared in clashes.items():
                first_whole = any(e[0] is first and e[1].Name == b.Name and e[2] for e in entries)
                if not faces and first_whole:
                    r.error(f"Body {b.Label} is in Transfinite Body {first.Label} and {t.Label}.", t, [(b, "")])
                else:
                    names = ", ".join(f"{b.Label}.{f}" for f in shared)
                    verb = "is" if len(shared) == 1 else "are"
                    r.error(
                        f"{names} {verb} in Transfinite Body {first.Label} and {t.Label}.", t, [(b, f) for f in shared]
                    )
            if owned:
                entries.append((t, b, not faces, owned))
    seen = {}
    for e in objects.transfinite_edges(study):
        for b, subs in objects.subs_by_body(e):
            if b.Name not in included:
                continue
            for s in subs:
                if (b.Name, s) in seen and seen[(b.Name, s)] is not e:
                    r.error(
                        f"{b.Label}.{s} is in Transfinite Edges {seen[(b.Name, s)].Label} and {e.Label}.", e, [(b, s)]
                    )
                seen.setdefault((b.Name, s), e)
    pieces, shared = ("faces", "edges") if study.Dimension == "2D" else ("solids", "faces")
    for b in bodies:
        mine = [e for e in entries if e[1].Name == b.Name and (e[2] or study.Dimension == "2D")]
        if not mine:
            continue
        if loose_pieces(geometry.body_shape(b)):
            t = mine[0][0]
            r.error(
                f"Transfinite Body {t.Label}: the {pieces} of {b.Label} touch without sharing {shared}."
                " Make it with Part Slice or Boolean Fragments instead of a compound.",
                t,
                [(b, "")],
            )
            continue
        for t, _, whole, faces in mine:
            if whole:
                groups = [("", _edge_numbers(b))]
            else:
                groups = [(f" {f}", _edge_numbers(b, f)) for f in faces]
            for where, numbers in groups:
                missing = [f"Edge{i}" for i in numbers if (b.Name, f"Edge{i}") not in seen]
                if missing:
                    r.error(
                        f"Transfinite Body {t.Label}: {b.Label}{where} has edges without Transfinite Edges: "
                        + ", ".join(missing),
                        t,
                        [(b, s) for s in missing],
                    )
    for t, b, whole, faces in entries:
        if whole:
            continue
        for cb, subs in t.Corners:
            if cb.Name != b.Name:
                continue
            for sub in subs:
                if _has(b, sub) and not any(_on_face(b, f, sub) for f in faces):
                    text = f"Transfinite Body {t.Label}: corner {b.Label}.{sub} is on none of its structured faces."
                    r.error(text, t, [(b, sub)])


def _edge_numbers(body, face=None):
    """Numbers N of the EdgeN of body that bound the given face (all of body without one). A zero-length edge, the
    pole of a sphere, is left out: it cannot be picked, and the mesher does not need it."""
    edges = None if face is None else geometry.body_shape(body).getElement(face).Edges
    return [
        i
        for i, e in enumerate(geometry.body_shape(body).Edges, 1)
        if e.Length > 1e-9 and (edges is None or any(e.isSame(f) for f in edges))
    ]


def _on_face(body, face, vertex):
    v = geometry.body_shape(body).getElement(vertex)
    return any(v.isSame(f) for f in geometry.body_shape(body).getElement(face).Vertexes)


def _names(study, bodies, included, r):
    grouped = objects.is_grouped(study)
    if grouped:  # the parts are the volumes, then the free objects
        names = [objects.volume_name(m) for m in objects.part_assignments(study)]
        names += [objects.region_name(study, b) for b in bodies]
    else:
        names = [objects.region_name(study, b) for b in bodies]
        names += [objects.key_name(study, k) for k in objects.air_keys(study)]  # Air, or Air_fixed and Air_moving
    if study.Movement == "Sliding motion":
        names += [objects.key_name(study, i.Name) for i in objects.sliding_interfaces(study)]
    if study.Dimension == "3D":
        names += [
            objects.item_name(e, b)
            for e in objects.excitations(study)
            for b, _ in objects.subs_by_body(e)
            if b.Name in included
        ]
    dups = sorted({n for n in names if names.count(n) > 1})
    if dups:
        r.error(
            "These group names are the same"
            + (" in the mesh" if grouped else "")
            + " after removing special characters: "
            + ", ".join(dups)
            + ". Rename the items or bodies."
        )


def _materials(study, r, known=None):
    """The mesh does not need materials, but the input file needs one for every body."""
    bodies = objects.bodies_without_material(study)
    if bodies:
        r.warning(
            "No material (the input file needs one for every body): "
            + ", ".join(objects.display_name(b) for b in bodies),
            None,
            [(b, "") for b in bodies],
        )
    for m in objects.materials(study):  # an assignment left on a body the Study does not mesh
        b = m.Body
        why = geometry.not_meshed(study, b, known) if b is not None and not getattr(m, "PartKey", "") else None
        text = geometry.not_meshed_text(1, b, *why, m=objects.display_name(m)) if why is not None else None
        if text:
            r.warning(text, m, [(b, "")])


def _links_not_bodies(study, meshed, r):
    """A Link the Study cannot mesh (an array, a link to a Part or Group, to a sketch) and no body is made from."""
    used = {name for b in meshed for name in geometry.inputs(b)} | geometry.link_tools(study.Document)
    for link in study.Document.Objects:
        if link.TypeId == "App::Link" and link.Name not in used and not geometry.is_excluded(study, link):
            if geometry.link_target(link) is None:
                r.warning(
                    f"{link.Label} is not meshed: a Link is meshed only when it links one body.", link, [(link, "")]
                )


def _listed(names, limit=8):
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def _overlaps(item, cells, rules, r, three=False):
    """The copies of the cell objects of group item may only touch (split-cell PRD R3). A cell object past a mirror's
    plane, or a rotation with too many copies, makes them overlap, and the mesher would fail with only a point.
    Copies i and j overlap the way the cell overlaps its copy by T_i^-1 T_j, so the cell is tested against each such
    relative transform once (symmetry.relative_transforms; for rules that close, those are the copies' own
    transforms), only those that move a point of the cells' box into it, and in its own place two cell objects may only
    touch too. Reports the first overlap found. The boxes are exact (_box): a tessellated shape's BoundBox can be
    smaller than the shape."""
    shapes = [(cell, geometry.global_shape(cell)) for cell in cells]
    shapes = [(cell, shape, _box(shape)) for cell, shape in shapes]
    if not shapes:
        return
    boxes = [b for _, _, b in shapes]
    box = (*(min(b[k] for b in boxes) for k in range(3)), *(max(b[k] for b in boxes) for k in range(3, 6)))
    for m in symmetry.relative_transforms(rules, box):
        same = all(abs(a - b) < symmetry.TOL for a, b in zip(m, symmetry.ID))
        for k, (other, shape, other_box) in enumerate(shapes):
            moved, copy = (other_box if same else symmetry.moved_box(m, other_box)), None
            for cell, mine, mine_box in shapes[:k] if same else shapes:
                if not symmetry.boxes_meet(mine_box, moved):
                    continue
                if copy is None:
                    copy = shape if same else shape.transformed(App.Matrix(*m))
                common = mine.common(copy)
                if three:
                    if common.Volume <= 1e-6 * min(mine.Volume, copy.Volume):
                        continue  # they only touch
                elif common.Area <= 1e-6 * min(mine.Area, copy.Area):
                    continue  # they only touch
                if three:
                    c, size = max(common.Solids, key=lambda s: s.Volume).CenterOfMass, f"{common.Volume:.3g} mm³"
                else:
                    c, size = max(common.Faces, key=lambda f: f.Area).CenterOfMass, f"{common.Area:.3g} mm²"
                ts = symmetry.transforms(rules)
                i, j = (0, 0) if same else symmetry.first_pair(ts, m)
                at = symmetry.apply(ts[i], (c.x, c.y, c.z)) if i else (c.x, c.y, c.z)  # where the copies lie
                x, y, z = (round(v, 9) + 0.0 for v in at)
                where = f"({x:.6g}, {y:.6g}, {z:.6g})" if three else f"({x:.6g}, {y:.6g})"
                who = f"cell body {objects.display_name(cell)}"
                if same:
                    what = objects.display_name(other)
                    advice = (
                        "Cell objects may only touch: make them with Part Slice or Boolean Fragments, or cut one out"
                        " of the other."
                    )
                else:
                    if i:  # two copies overlap, though neither is the drawn cell
                        who = f"copy {i + 1} of {who}"
                        what = f"copy {j + 1} of {objects.display_name(other)} (the drawn cell is copy 1)"
                    else:
                        how = "a mirrored copy" if symmetry.det(m) < 0 else _moved_by(m)
                        what = f"{how} of {objects.display_name(other)}"
                    advice = (
                        "The copies of a cell object may only touch: keep every cell object clear of its own copies,"
                        " and check the rules (a mirror's plane, a rotation's step and count, a translation's vector)."
                    )
                r.error(
                    f"Symmetric Group {item.Label}: {who} overlaps {what} near {where}, by {size}. {advice}",
                    item,
                    list({b.Name: (b, "") for b in (cell, other)}.values()),
                )
                return


def _box(shape):
    """(xmin, ymin, zmin, xmax, ymax, zmax) of shape from its geometry, not from its triangles."""
    b = shape.optimalBoundingBox(False, False)
    return (b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax)


def _interfaces(study, sliding, r):
    """Sliding Interfaces of a Study with Symmetric Groups: one, Rotational; _group_sliding checks the rest."""
    interfaces = objects.sliding_interfaces(study)
    if not sliding:
        for i in interfaces:
            r.warning(f"Sliding Interface {i.Label} is not used: the Study has no movement.", i)
        return
    if not interfaces:
        r.error("Sliding motion needs at least one Sliding Interface.")
    for i in interfaces[1:]:
        r.error(
            "A Study with a Symmetric Group has only one Sliding Interface: more than one is not handled yet, a limit"
            f" of the tool, not of the drawing. Delete {i.Label}.",
            i,
        )
    for i in interfaces:
        if i.Kind != "Rotational":
            r.error(
                f"Sliding Interface {i.Label}: a Study with a Symmetric Group slides Rotational only. {i.Kind} sliding"
                " with Symmetric Groups is not handled yet, a limit of the tool, not of the drawing.",
                i,
            )


# ---- Symmetric Groups (spec section 6)


def _moved_by(m):
    """How a copy that is no mirror lies: moved by a vector, or turned by an angle."""
    if all(abs(m[i] - symmetry.ID[i]) < symmetry.TOL for i in (0, 1, 2, 4, 5, 6, 8, 9, 10)):
        return f"a copy moved by ({m[3]:.6g}, {m[7]:.6g}, {m[11]:.6g})"
    angle = math.degrees(math.acos(max(-1.0, min(1.0, (m[0] + m[5] + m[10] - 1) / 2))))
    return f"a copy turned by {angle:.4g}°"


def _group_plane(study, cells, free, r):
    """ "" in 3D; in 2D the plane ("XY" or "ZX") of the cell objects and the free objects, which must share one."""
    if study.Dimension == "3D":
        return ""
    planes = {}  # plane -> the first body in it
    for body in [*cells, *free]:
        for face in geometry.global_shape(body).Faces:
            found = geometry.plane_of(face)
            if found is None:
                text = "2D faces must lie in the XY plane (z = 0) or the ZX plane (y = 0)."
                r.error(f"{objects.display_name(body)}: {text}", body, [(body, "")])
                break
            planes.setdefault(found, body)
    if len(planes) > 1:
        names = " and ".join(f"{objects.display_name(b)} ({p})" for p, b in planes.items())
        r.error(f"2D geometry must share one plane: {names} are in different planes.")
    return airshapes.plane_of_bodies([*cells, *free])


def _group_rules(item, plane, r):
    """The rules of a group, or None after saying what is wrong with them."""
    prefix = f"Symmetric Group {item.Label}: "
    try:
        rules = objects.rules_of(item)
        found = symmetry.rule_problems(rules, plane)
    except (KeyError, TypeError, ValueError, ZeroDivisionError, AttributeError):
        r.error(prefix + "the rules cannot be read. Open the group and set its rules again.", item)
        return None
    for text in found:
        r.error(prefix + text, item)
    if found:
        return None
    for text in symmetry.rule_warnings(rules):
        r.warning(prefix + text, item)
    return rules


def _whole_and_blocks(rows):
    """True when the rows of one cell object hold a row for the whole object and another row: they would draw and
    mesh its solids twice."""
    return len(rows) > 1 and any(objects.is_whole(row) for row in rows)


def _group_rows(study, item, rules, r):
    """Every cell object of a group has a solid (face in 2D) and its rows, and no table is of the wrong length or has an
    empty name. True when the cell objects can be drawn."""
    three = study.Dimension == "3D"
    kind = "solid" if three else "face"
    prefix = f"Symmetric Group {item.Label}: "
    ok = True
    rows = objects.rows_of(item)
    gone = list(dict.fromkeys(row["cell"] for row in rows if item.Document.getObject(row["cell"]) is None))
    for name in gone:
        r.error(prefix + f"cell object {name} was deleted. Open the group and pick its cell objects again.", item)
        ok = False
    for cell in item.Cells:
        shape = geometry.global_shape(cell)
        label = objects.display_name(cell)
        if not (shape.Solids if three else shape.Faces):
            cut = "a cutting face or solid" if three else "the cutting sketch"
            r.error(
                prefix + f"cell object {label} has no {kind}; a cell object must be a {kind}. To cut a cell into"
                f" blocks, put its {kind} and {cut} in a Boolean Fragments and use that in the group.",
                item,
                [(cell, "")],
            )
            ok = False
        elif not any(row["cell"] == cell.Name for row in rows):
            r.error(prefix + f"cell object {label} has no part rows. Open the group.", item)
            ok = False
        elif _whole_and_blocks([row for row in rows if row["cell"] == cell.Name]):
            r.error(
                prefix + f"cell object {label} has a row for the whole object beside other rows for it. Open the"
                " group and join its blocks.",
                item,
            )
            ok = False
        elif any(
            row["cell"] == cell.Name and not objects.is_whole(row) and row["solid"] >= len(objects._pieces(shape))
            for row in rows
        ):
            r.error(prefix + f"cell object {label} has fewer {kind}s than the group has rows for.", item)
            ok = False
    if rules is not None:
        n = symmetry.copy_count(rules)
        for row in rows:
            if row.get("mode") != "table":
                continue
            label, table = objects.row_label(item, row), row["table"]
            if len(table) != n:
                r.error(prefix + f"the table of {label} has {len(table)} names, the group makes {n} copies.", item)
            elif not all(str(name).strip() for name in table):
                first = next(i for i, name in enumerate(table, 1) if not str(name).strip())
                r.error(
                    prefix + f"the table of {label} has an empty name (copy {first}). An empty name would leave that"
                    " copy out, and removing a copy is not handled yet, a limit of the tool, not of the drawing: give"
                    " every copy a name.",
                    item,
                )
    return ok


def group_problems(item):
    """What Validate says about one group's rules and rows, for its panel: [Problem], errors first."""
    study = objects.owner_study(item)
    r = _Report()
    plane = "" if study.Dimension == "3D" else airshapes.plane_of_bodies(item.Cells)
    _group_rows(study, item, _group_rules(item, plane, r), r)
    return sorted(r.problems, key=lambda p: p.severity != ERROR)


def _free_cells(groups, r):
    """A cell object is in one group only."""
    owners = {}
    for item in groups:
        for cell in item.Cells:
            owners.setdefault(cell.Name, (cell, []))[1].append(item)
    for cell, items in owners.values():
        if len(items) > 1:
            r.error(
                f"Cell object {objects.display_name(cell)} is in two groups: {', '.join(i.Label for i in items)}."
                " A body can be in one group only.",
                items[1],
                [(cell, "")],
            )


def _elements(group):
    """[(solid or face, its bounding box a little enlarged)] of a group's drawing, and that tolerance."""
    shape = group.Shape
    tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
    out = []
    for piece in shape.Solids or shape.Faces:
        box = piece.BoundBox
        box.enlarge(tol)
        out.append((piece, box))
    return out, tol


def _copies(group, count):
    """[(transform, n)] of the count solids of a group's drawing: each is solid n of a copy, moved by the copy's
    transform (SymmetricGroup.execute's order). None when the drawing does not hold the copies its rules make."""
    moves = objects.group_transforms(group)
    if not moves or count % len(moves):
        return None
    return [(m, n) for m in moves for n in range(count // len(moves))]


def _touch_groups(a, b, three, r):
    """Copies of two groups on one side may neither overlap nor touch over an area (a length, in 2D). A pair OCC cannot
    compute is reported as a warning, not taken as clear."""
    if a.Shape.isNull() or b.Shape.isNull() or not a.Shape.BoundBox.intersect(b.Shape.BoundBox):
        return

    mine, tol = _elements(a)
    others, _ = _elements(b)
    unit = "mm³" if three else "mm²"
    failed = None  # where the first pair OCC failed on lies
    # Copies i and j lie to each other as copy 1 does to the other group's by T_i^-1 T_j, so of the pairs that lie alike
    # only the first is measured: a distance or a boolean of two solids with many faces takes a tenth of a second.
    copies_a, copies_b = _copies(a, len(mine)), _copies(b, len(others))
    backs = [symmetry.inverse(t) for t, _ in copies_a] if copies_a and copies_b else None
    seen = set()
    for i, (sa, box_a) in enumerate(mine):
        for j, (sb, box_b) in enumerate(others):
            if not box_a.intersect(box_b):
                continue
            if backs:
                move = symmetry.compose(backs[i], copies_b[j][0])
                key = (copies_a[i][1], copies_b[j][1], tuple(round(v, 9) + 0.0 for v in move))
                if key in seen:
                    continue
                seen.add(key)
            try:
                hit = _overlap(sa, sb, three, tol)
                if hit is None:
                    continue
                amount, c = hit
                if amount:
                    text = f"overlap by {amount:.3g} {unit} near ({c.x:.6g}, {c.y:.6g}, {c.z:.6g})"
                elif _contact(sa, sb, three, tol):
                    text = "touch"
                else:
                    continue
            except Part.OCCError:
                failed = failed or sa.CenterOfMass
                continue
            advice = "Put them in one group, or draw a normally meshed body between them."
            if text == "touch":
                advice = (
                    "Two groups that touch directly are not handled yet, a limit of the tool, not of the drawing: put"
                    " them in one group, or draw a normally meshed body between them."
                )
            r.error(
                f"Copies of Symmetric Group {a.Label} and Symmetric Group {b.Label} {text}, and both are on the same"
                f" side. {advice}",
                b,
                [(a, ""), (b, "")],
            )
            return
    if failed is not None:
        r.warning(
            f"Could not check contact between Symmetric Group {a.Label} and Symmetric Group {b.Label} near"
            f" ({failed.x:.6g}, {failed.y:.6g}, {failed.z:.6g}); check the drawing. Copies of two groups on one side"
            " may not touch.",
            b,
            [(a, ""), (b, "")],
        )


def _overlap(sa, sb, three, tol):
    """None when two solids (faces, in 2D) are further apart than tol; else (the volume, area in 2D, they share, the
    centre of mass of its largest piece), with (0, None) when they share no more than 1e-6 of the smaller one.
    May raise Part.OCCError."""

    def measure(shape):
        return shape.Volume if three else shape.Area

    if sa.distToShape(sb)[0] > tol:  # apart: neither overlap nor contact, the costly booleans need not run
        return None
    common = sa.common(sb)
    if measure(common) <= 1e-6 * min(measure(sa), measure(sb)):
        return 0, None
    return measure(common), max(common.Solids if three else common.Faces, key=measure).CenterOfMass


def _free_on_copies(groups, free, three, r):
    """A free object may touch the copies of any group, on either side, but not overlap them. A pair OCC cannot compute
    is reported as a warning, not taken as clear."""
    if not free:
        return
    unit = "mm³" if three else "mm²"
    drawn = [(g, _elements(g)[0]) for g in groups if not g.Shape.isNull()]
    for body in free:
        shape = geometry.global_shape(body)
        if shape.isNull():
            continue
        tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
        box = shape.BoundBox
        box.enlarge(tol)
        name = objects.display_name(body)
        for group, copies in drawn:
            if not box.intersect(group.Shape.BoundBox):
                continue
            failed = None  # where the first pair OCC failed on lies
            for piece, piece_box in copies:
                if not box.intersect(piece_box):
                    continue
                try:
                    hit = _overlap(shape, piece, three, tol)
                except Part.OCCError:
                    failed = failed or piece.CenterOfMass
                    continue
                if hit is None or not hit[0]:
                    continue
                amount, c = hit
                r.error(
                    f"Free object {name} overlaps the copies of Symmetric Group {group.Label} by {amount:.3g} {unit}"
                    f" near ({c.x:.6g}, {c.y:.6g}, {c.z:.6g}). Free objects may only touch the copies: make it the"
                    " Custom shape of the Air Region, or cut the copies out of it.",
                    body,
                    [(body, ""), (group, "")],
                )
                failed = None
                break
            if failed is not None:
                r.warning(
                    f"Could not check overlap between free object {name} and the copies of Symmetric Group"
                    f" {group.Label} near ({failed.x:.6g}, {failed.y:.6g}, {failed.z:.6g}); check the drawing. Free"
                    " objects may only touch the copies.",
                    body,
                    [(body, ""), (group, "")],
                )


def _contact(sa, sb, three, tol):
    """True if two shapes that do not overlap share a face (an edge, in 2D) of positive size. May raise Part.OCCError."""
    first, second = (sa.Faces, sb.Faces) if three else (sa.Edges, sb.Edges)
    for ea in first:
        box = ea.BoundBox
        box.enlarge(tol)
        for eb in second:
            if not box.intersect(eb.BoundBox):
                continue
            common = ea.common(eb)
            if (sum(f.Area for f in common.Faces) if three else sum(e.Length for e in common.Edges)) > tol:
                return True
    return False


def _radial_range(box):
    """The least and the greatest distance from the Z axis that a bounding box reaches."""
    dx = 0 if box.XMin <= 0 <= box.XMax else min(abs(box.XMin), abs(box.XMax))
    dy = 0 if box.YMin <= 0 <= box.YMax else min(abs(box.YMin), abs(box.YMax))
    far = math.hypot(max(abs(box.XMin), abs(box.XMax)), max(abs(box.YMin), abs(box.YMax)))
    return math.hypot(dx, dy), far


def _tools(radius, box, three):
    """(the cylinder face or circle, the solid or disc inside it) of the interface, as long as the box in z."""
    if three:
        base = App.Vector(0, 0, box.ZMin - 1)
        return Part.makeCylinder(radius, box.ZLength + 2, base).Faces[0], Part.makeCylinder(
            radius, box.ZLength + 2, base
        )
    return Part.makeCircle(radius), Part.Face(Part.Wire(Part.makeCircle(radius)))


def _meets(piece, tools, radius, three):
    """How a solid (face in 2D) lies to the interface: None when clear of it, "touches" when it has a face (an edge) on
    it or ends on it, "crosses" when it has material on both sides."""
    near, far = _radial_range(piece.BoundBox)
    tol = 1e-6 * max(1.0, radius)
    if far < radius - tol or near > radius + tol:
        return None
    surface, inner = tools
    try:
        if piece.distToShape(surface)[0] >= tol:
            return None
        size = piece.Volume if three else piece.Area
        inside, outside = piece.common(inner), piece.cut(inner)
    except Part.OCCError:
        return "touches"  # near it, and the rules are checked
    if all((s.Volume if three else s.Area) > 1e-6 * size for s in (inside, outside)):
        return "crosses"
    return "touches"


def _on_interface(shape, radius, three):
    """True if a body crosses the cylinder (circle) of this radius about Z, or has a face on it."""
    return _meets(shape, _tools(radius, shape.BoundBox, three), radius, three) is not None


def _reach(group, radius, three):
    """How the drawing of a group lies to the interface: None, "touches" or "crosses" (any one solid that does)."""
    return _shape_reach(group.Shape, radius, three)


def _shape_reach(shape, radius, three):
    """How a shape lies to the interface: None, "touches" or "crosses" (any one solid, face in 2D, that does)."""
    if shape.isNull() or not (shape.Solids or shape.Faces):
        return None
    tools = _tools(radius, shape.BoundBox, three)
    found = None
    for piece in shape.Solids if three else shape.Faces:
        how = _meets(piece, tools, radius, three)
        if how == "crosses":
            return how
        found = found or how
    return found


def _drawn_cross(cell, radius, three):
    """True if a cell object, where it is drawn, crosses the interface."""
    return _shape_reach(geometry.global_shape(cell), radius, three) == "crosses"


def _about_z(rule):
    """True for a rule that keeps a sliding surface about Z whole (symmetry.z_motion)."""
    return symmetry.z_motion(symmetry.rule_matrix(rule)) is not None


def _group_sliding(study, groups, ruled, free, plane, side, r):
    """Sliding with groups (spec 7.5): a group that reaches the interface may only turn about Z through the origin or
    mirror in a plane that contains Z or in z = const; its turns divide the Divisions; no free object touches it.
    side: group Name -> sides.group_side."""
    three = study.Dimension == "3D"
    sliding = study.Movement == "Sliding motion"
    _interfaces(study, sliding, r)
    if not sliding:
        return
    if plane == "ZX":
        r.error("Sliding motion is not supported in a ZX (axisymmetric) Study.")
        return
    crossed = set()  # the groups refused below as crossing an interface
    on_interface = set()  # the free objects refused below as crossing or touching an interface
    for iface in objects.sliding_interfaces(study):
        if iface.Kind != "Rotational":
            continue  # _interfaces says so
        radius = iface.Radius.Value
        reached = set()  # the sides a group reaches the interface on
        for item in groups:
            how = _reach(item, radius, three)
            if how is None:
                continue
            reached.add(side[item.Name])  # None for a group across it, reported below
            rules = ruled.get(item.Name)
            off_z = [(n, rule) for n, rule in enumerate(rules or [], 1) if not _about_z(rule)]
            if how == "crosses" and off_z and not any(_drawn_cross(c, radius, three) for c in item.Cells):
                how = "touches"  # only copies made by a rule refused below cross it: splitting the cells would not help
            if how == "crosses":
                crossed.add(item.Name)
                r.error(
                    f"Sliding Interface {iface.Label}: Symmetric Group {item.Label} crosses it. A group may only end"
                    " on the sliding surface: split the cell objects at it.",
                    iface,
                    [(item, "")],
                )
            if rules is None:
                continue
            for n, rule in off_z:
                r.error(
                    f"Sliding Interface {iface.Label}: Symmetric Group {item.Label} reaches it, but Rule {n}"
                    f" ({rule['kind']}) is not a rotation about Z through the origin, a mirror in a plane"
                    " containing Z or a mirror of z = const. Only these keep the sliding surface whole; this is"
                    " a limit of the tool.",
                    iface,
                )
            turns = symmetry.turns_about_z(rules)
            if turns > 1 and iface.Divisions % turns:
                r.error(
                    f"Sliding Interface {iface.Label}: the divisions ({iface.Divisions}) must be a multiple of the"
                    f" {turns} turns of {item.Label}'s cell objects.",
                    iface,
                )
        for name in ("fixed", "moving") if None not in reached else ():  # a group across it has no side
            if name not in reached:
                r.error(
                    f"Sliding Interface {iface.Label}: no Symmetric Group on the {name} side reaches it. Cell objects"
                    " of groups must cover the sliding surface on both sides (a limit of the tool: free objects may"
                    " not touch it).",
                    iface,
                )
        for body in free:
            if _on_interface(geometry.global_shape(body), radius, three):
                on_interface.add(body.Name)
                r.error(
                    f"Free object {objects.display_name(body)} crosses or touches Sliding Interface {iface.Label}."
                    " The sliding surface must be covered by cell objects of groups on both sides: draw the air next"
                    " to it as a cell object, and keep free objects clear of it.",
                    iface,
                    [(body, "")],
                )
        for air in objects.air_regions(study):
            try:
                shape = airshapes.air_shape(air, "3D" if three else plane)
            except ValueError:
                continue  # _air reports it
            if _on_interface(shape, radius, three):
                r.error(
                    f"Air Region {objects.display_name(air)} crosses or touches Sliding Interface {iface.Label}. With"
                    " Symmetric Groups the air must keep clear of the sliding surface, a limit of the tool: use a"
                    " Sector whose inner radius is past the copied air band, or a Custom shape.",
                    iface,
                    [(air, "")],
                )
    interfaces = objects.sliding_interfaces(study)
    for item in groups:  # the side group_side gives: none for copies on both sides, touching it or not
        if interfaces and side[item.Name] is None and item.Name not in crossed and item.Shape.Faces:
            r.error(
                f"Symmetric Group {objects.display_name(item)} has copies on both sides of Sliding Interface"
                f" {interfaces[0].Label}: a group is all on one side. Move the interface or split the group.",
                item,
                [(item, "")],
            )
    for body in free if interfaces else ():  # sides.moving would take one on both sides for fixed
        if body.Name in on_interface:
            continue
        if sides.side_of(geometry.global_shape(body), interfaces[0], "3D" if three else plane) is None:
            r.error(
                f"Free object {objects.display_name(body)} has pieces on both sides of Sliding Interface"
                f" {interfaces[0].Label}: a free object is all on one side. Move the interface or split the object.",
                body,
                [(body, "")],
            )
    _air_off_moving(groups, objects.air_regions(study), "3D" if three else plane, side, r)


def _air_off_moving(groups, airs, plane, side, r):
    """The Air Region is meshed with the fixed side (spec decision 3): it may neither touch nor overlap the copies of a
    group on the moving side, the two meshes would share no nodes there. side: group Name -> sides.group_side."""
    moving = [g for g in groups if side[g.Name] == "moving" and not g.Shape.isNull()]
    for air in airs:
        try:
            shape = airshapes.air_shape(air, plane)
        except ValueError:
            continue  # _air reports it
        for group in moving:
            copies, tol = _elements(group)
            near = shape.BoundBox  # a new box on each read
            near.enlarge(tol)
            if not near.intersect(group.Shape.BoundBox):
                continue
            if any(near.intersect(b) and shape.distToShape(piece)[0] <= tol for piece, b in copies):
                r.error(
                    f"Air Region {objects.display_name(air)} touches the copies of Symmetric Group {group.Label},"
                    " which is on the moving side. With Symmetric Groups the Air Region is all on the fixed side, a"
                    " limit of the tool: draw the air next to the moving copies as a cell object of a moving group.",
                    air,
                    [(air, ""), (group, "")],
                )


def _part_materials(study, readable, side, r):
    """Every part has a Material; a part name is on one side of a Sliding Interface only. readable: the groups whose
    rules and rows could be read; side: group Name -> sides.group_side (a group with none is skipped here,
    _group_sliding reports it)."""
    parts = objects.study_parts(study, readable)
    have = {m.PartKey: m for m in objects.part_assignments(study)}
    sliding = study.Movement == "Sliding motion"
    on = {key: {side[item.Name] for item, _, _ in copies} - {None} for key, copies in parts.items()}

    def named(key):
        return key + (" (moving)" if sliding and "moving" in on.get(key, ()) else "")

    spelled = {}  # the name as the mesh has it -> {part name: the first group that has it}
    for name, copies in parts.items():
        spelled.setdefault(objects.clean(name), {}).setdefault(name, copies[0][0])
    for clashing in spelled.values():
        if len(clashing) > 1:
            r.error(
                "These part names are the same in the mesh, after removing special characters:"
                f" {', '.join(sorted(clashing))}. Rename them in the group's table.",
                next(iter(clashing.values())),
            )
    missing = [key for key in parts if key not in have or have[key].LibraryMaterial is None]
    if missing:
        r.error(
            f"Parts with no Material: {_listed([named(k) for k in missing])}. Open the group and choose their Material.",
            parts[missing[0]][0][0],
        )
    if len(readable) == len(objects.symmetric_groups(study)):
        for key, m in have.items():
            if key not in parts:
                r.warning(f"Material {m.Label} is for part {named(key)}, which no group makes any more. Delete it.", m)
    if sliding:
        both = sorted(k for k in parts if on[k] == {"fixed", "moving"})
        if both:
            interfaces = objects.sliding_interfaces(study)
            r.error(
                f"Part names on both sides of the Sliding Interface: {_listed(both)}. The moving side needs IDs of"
                " its own: give its parts other names.",
                interfaces[0] if interfaces else None,
            )


def _free_transfinite(study, free, r):
    """A free object cannot be structured (spec 4.4): the mesher cannot yet put a structured mesh around copies."""
    names = {b.Name for b in free}
    for t in objects.transfinite_bodies(study):
        on = [b for b, _ in objects.subs_by_body(t) if b.Name in names]
        if on:
            r.error(
                f"Transfinite Body {t.Label} refers to free object {_listed([objects.display_name(b) for b in on])}:"
                " a free object cannot be structured yet (a limit of the tool, not a fault in the model). Make it a"
                " cell object of a group, or take it out of the item.",
                t,
                [(b, "") for b in on],
            )


def _groups(study, free, r):
    """A Study with Symmetric Groups (spec section 6). free: the Study's bodies, which are in no group, checked as
    ordinary bodies by validate."""
    groups = objects.symmetric_groups(study)
    three = study.Dimension == "3D"
    cell_bodies = objects.cell_bodies(study)
    _air(study, free + groups, r, {b.Name for b in cell_bodies}, filled=True)
    plane = _group_plane(study, cell_bodies, free, r)
    _free_cells(groups, r)
    ruled, drawn = {}, []  # group Name -> its rules; the groups whose rules and rows can be read
    for item in groups:
        rules = _group_rules(item, plane, r)
        if rules is not None:
            ruled[item.Name] = rules
        if _group_rows(study, item, rules, r) and rules is not None:
            drawn.append(item)
            _overlaps(item, item.Cells, rules, r, three)
    side = {g.Name: sides.group_side(study, g) for g in groups}
    for i, a in enumerate(drawn):
        for b in drawn[i + 1 :]:
            if side[a.Name] is not None and side[a.Name] == side[b.Name]:
                _touch_groups(a, b, three, r)
    _free_on_copies(drawn, free, three, r)
    names = {g.Name for g in groups}
    settings = objects.mesh_sizes(study) + objects.transfinite_bodies(study) + objects.transfinite_edges(study)
    for item in settings + objects.recombine_items(study):
        on = [b for b, _ in objects.subs_by_body(item) if b.Name in names]
        if on:
            r.error(
                f"{_kind(item)} {item.Label} refers to {_listed([objects.display_name(b) for b in on])}: copies are not"
                " meshed. Put it on the cell objects instead.",
                item,
                [(b, "") for b in on],
            )
    cells = {b.Name for b in objects.cell_bodies(study)}
    for e in objects.excitations(study):
        for b in [b for b, _ in objects.subs_by_body(e) if b.Name in cells]:
            r.error(
                f"Excitation {e.Label} refers to {objects.display_name(b)}: copies are not where it is drawn."
                " Pick the faces on the drawing.",
                e,
                [(b, "")],
            )
    for m in objects.materials(study):
        if m.Body is not None and m.Body.Name in names:
            r.error(
                f"Material {m.Label}: Symmetric Group {objects.display_name(m.Body)} gets its Materials through its"
                " parts, not as a whole body. Delete this assignment.",
                m,
                [(m.Body, "")],
            )
        elif m.Body is not None and m.Body.Name in cells:
            r.warning(
                f"Material {m.Label} is not used: the Materials of a Symmetric Group come from its parts, not from its"
                " cell objects.",
                m,
                [(m.Body, "")],
            )
    _group_sliding(study, groups, ruled, free, plane, side, r)
    _free_transfinite(study, free, r)
    _part_materials(study, drawn, side, r)
