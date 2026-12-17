"""What mesher.py (3D) and mesher2d.py (2D) share. Runs in their process. Never import FreeCAD here."""

import json
import math
import os
import sys

import gmsh

try:
    import skinring  # the mesher process finds its neighbours by bare name
except ImportError:  # imported as emsolution.meshcommon, as the tests do
    from . import skinring


class JobError(Exception):
    pass


FIELD_LISTS = {0: "PointsList", 1: "CurvesList", 2: "SurfacesList", 3: "VolumesList"}
# a skin's steps whose sum lands on its layer depth make the last layer: gmsh gets a Thickness this much (relative)
# above the depth, and the swept steps stop this much below it, so the float rounding of the sum cannot add or drop a
# layer. skinring.layer_heights counts with the same tolerance (measured on gmsh 4.15, 2026-12-04)
LAYER_TOL = skinring.LAYER_TOL


def apply_size_fields(by_size):
    """by_size: {size: {dim: [entity tags]}}. One Constant field per size; the smallest size wins."""
    fields = []
    for size, by_dim in by_size.items():
        f = gmsh.model.mesh.field.add("Constant")
        gmsh.model.mesh.field.setNumber(f, "VIn", size)
        for d, tags in by_dim.items():
            gmsh.model.mesh.field.setNumbers(f, FIELD_LISTS[d], tags)
        gmsh.model.mesh.field.setNumber(f, "IncludeBoundary", 1)
        fields.append(f)
    fmin = gmsh.model.mesh.field.add("Min")
    gmsh.model.mesh.field.setNumbers(fmin, "FieldsList", fields)
    gmsh.model.mesh.field.setAsBackgroundMesh(fmin)
    for opt in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
        gmsh.option.setNumber(opt, 0)


def add_to_background(fields):
    """Join fields to the background Min field that apply_size_fields made."""
    field = gmsh.model.mesh.field
    fmin = next(f for f in field.list() if field.getType(f) == "Min")
    field.setNumbers(fmin, "FieldsList", [int(f) for f in field.getNumbers(fmin, "FieldsList")] + list(fields))


def real_boundary(dim, tags, bare=False):
    """The surface of the bodies tags: their (dim-1) boundary entities that touch a dim-entity outside them (faces
    shared with the air or other bodies) and, in a model without an air (bare: job["bare"], set by run), those on the
    edge of the model too. In an air a face on the edge of the model is a cut of the domain (a symmetry plane) and is
    left out. Faces between pieces of the same body are never surface."""
    inside = set(tags)
    faces = dict.fromkeys(abs(t) for _, t in gmsh.model.getBoundary([(dim, t) for t in tags], oriented=False))
    if bare:
        return list(faces)
    return [b for b in faces if any(t not in inside for t in gmsh.model.getAdjacencies(dim - 1, b)[0])]


def _sampling(picked, fine):
    """Points along each picked curve (per side of a surface grid): about two per fine size over the picks' extent."""
    boxes = [gmsh.model.getBoundingBox(d, t) for d, tags in picked.items() for t in tags]
    lo = [min(b[i] for b in boxes) for i in range(3)]
    hi = [max(b[i + 3] for b in boxes) for i in range(3)]
    n = math.ceil(math.dist(lo, hi) / (fine / 2))
    low, high = (10, 100) if picked.get(2) else (20, 500)
    return min(max(n, low), high)


def apply_refinements(items, body_tags, dim, same_body=(), copies_apart=False, bare=False):
    """items: one (refine entry, {entity dim: [final tags]}) per job["refine"] entry. Each adds a size that grows from
    fine at its picks to coarse at fine_distance + growth, and stops there; limit_to keeps it inside those bodies.
    same_body: collections of MAT_IDs that a whole-body pick treats as one body (the two sides of a sliding air), so
    the surface between them is not a pick. copies_apart: the model is a free job of a symmetric Study, whose copies
    are meshed apart (only the notes say so). bare: the model has no air (see real_boundary). Returns [(entry, its
    Distance field)], one per field made."""
    joined = {m: list(group) for group in same_body for m in group}
    fields = []
    made = []
    for entry, picked in items:
        item = f"{entry.get('label', 'Refine Near')} {entry['name']}"  # a Skin Layer's entries say so
        picked = {d: list(tags) for d, tags in picked.items()}
        for body in dict.fromkeys(tuple(joined.get(m, [m])) for m in entry["whole"]):
            tags = [t for m in body for t in body_tags.get(m, [])]
            faces = real_boundary(dim, tags, bare)
            own = {abs(t) for _, t in gmsh.model.getBoundary([(dim, t) for t in tags], combined=False, oriented=False)}
            if not faces and not own & set(picked.get(dim - 1, [])):  # its picked faces (a cell's toward the free side)
                other = "free object; the copies are meshed apart" if copies_apart else "region"
                _note(
                    f"{item}: MAT_ID {'/'.join(map(str, body))} has no face shared with another {other}; it refines"
                    " nothing there"
                )
            picked.setdefault(dim - 1, []).extend(faces)
        picked = {d: list(dict.fromkeys(tags)) for d, tags in picked.items() if tags}
        if not picked:
            continue
        limit = [t for m in entry["limit_to"] for t in body_tags.get(m, [])]
        if entry["limit_to"] and not limit:
            _note(f"{item}: its Limit to bodies are not in this mesh; it refines nothing")
            continue
        field = gmsh.model.mesh.field
        dist = field.add("Distance")
        for d, tags in picked.items():
            field.setNumbers(dist, FIELD_LISTS[d], tags)
        field.setNumber(dist, "Sampling", _sampling(picked, entry["fine"]))
        f = field.add("Threshold")
        field.setNumber(f, "InField", dist)
        field.setNumber(f, "SizeMin", entry["fine"])
        field.setNumber(f, "SizeMax", entry["coarse"])
        field.setNumber(f, "DistMin", entry["fine_distance"])
        field.setNumber(f, "DistMax", entry["fine_distance"] + entry["growth"])
        field.setNumber(f, "StopAtDistMax", 1)  # beyond its reach it sizes nothing, else coarse would cap the model
        if limit:
            restrict = field.add("Restrict")
            field.setNumber(restrict, "InField", f)
            field.setNumbers(restrict, FIELD_LISTS[dim], limit)
            # the faces by name as well: the free model drops its volumes before it meshes their surfaces. Not combined:
            # a face between two limit bodies (or two pieces of one) is theirs too
            whole = gmsh.model.getBoundary([(dim, t) for t in limit], combined=False, oriented=False)
            edge = dict.fromkeys(abs(t) for _, t in whole)
            field.setNumbers(restrict, FIELD_LISTS[dim - 1], list(edge))
            field.setNumber(restrict, "IncludeBoundary", 1)  # their faces and curves too: they are meshed first
            f = restrict
        fields.append(f)
        made.append((entry, dist))
    if fields:
        add_to_background(fields)
    return made


def skin_refinements(entries, sizes, faces=None, along=None, ringed=None):
    """(Refine Near entry, picks) pairs for apply_refinements, one per Skin Layer entry (job["skin"]) and MAT_ID: the
    size is depth / per_depth within min(1, layer) skin depths of the body's real surface and grows to the body's own
    size (sizes: {mat_id: size}) at layer skin depths, inside the body only. faces: {(index of the skin entry, MAT_ID):
    {dim: [final tags]}}, the body's faces toward the free side in a cell job (the entry's "faces"): its picks, so the
    surface is the real one and those. along: {MAT_ID: long size} (along_sizes): such a MAT_ID gets the long size
    through the whole layer depth instead, growing to the body's size over 2 skin depths beyond it. ringed: apply_rings'
    result: the entry that made a MAT_ID's ring sizes only its core instead, from the ring's step at the inset curves
    to the body's size over 2 skin depths."""
    out, keys = [], []
    for k, e in enumerate(entries):
        depth = e["depth"]
        fine_distance = min(1, e["layer"]) * depth
        for m in e["mat_ids"]:
            ring = (ringed or {}).get(m)
            if ring and ring["entry"] == k:
                keys.append(None)
                out.append(
                    {
                        "name": e["name"],
                        "label": "Skin Layer",
                        "files": [],
                        "whole": [],
                        "fine": ring["step"],
                        "fine_distance": 0.0,
                        "coarse": sizes[m],
                        "growth": 2 * depth,
                        "limit_to": [m],
                    }
                )
                continue
            keys.append((k, m))
            out.append(
                {
                    "name": e["name"],
                    "label": "Skin Layer",
                    "skin": True,
                    "files": [],
                    "whole": [m],
                    "fine": depth / e["per_depth"],
                    "fine_distance": fine_distance,
                    "coarse": sizes[m],
                    "growth": e["layer"] * depth - fine_distance,
                    "limit_to": [m],
                }
            )
            if m in (along or {}):
                out[-1].update(fine=along[m], fine_distance=e["layer"] * depth, growth=2 * depth)
    picks = [
        {1: ringed[e["limit_to"][0]]["inner"]} if key is None else (faces or {}).get(key, {})
        for e, key in zip(out, keys)
    ]
    return [(e, {d: list(tags) for d, tags in p.items()}) for e, p in zip(out, picks)]


def along_sizes(entries, sizes, layered, off=()):
    """{MAT_ID: its size along the surface} of the MAT_IDs whose quad layers take their Skin Layer's "along": in
    layered (the MAT_IDs that get a BoundaryLayer, quad_layer_curves), not in off (job["along_off"]), on exactly one
    Skin Layer entry, which has "quads" and an "along" above its first layer height (depth / per_depth). The size is
    clamped to the body's size (sizes: {mat_id: size}); a MAT_ID whose clamped size is no longer above the first layer
    height is left out."""
    out = {}
    for m in layered:
        mine = [e for e in entries if m in e["mat_ids"]]
        if m in off or len(mine) != 1 or not mine[0].get("quads"):
            continue
        e = mine[0]
        first = (e["depth"] / e["per_depth"]) * (1 + 1e-9)
        if e.get("along", 0) > first and min(e["along"], sizes[m]) > first:
            out[m] = min(e["along"], sizes[m])
    return out


def cut_refinements(entries, along, sizes, body_tags, curves):
    """2D: (Refine Near entry, picks) pairs for apply_refinements, one per MAT_ID of along (along_sizes) whose faces
    have boundary curves that are not its layer curves (curves: {MAT_ID: layer curves}, quad_layer_curves) and meet
    them: the model's edge or a symmetry line, a cell's sides that are not free. Measured from the points where those
    cut curves meet the layer curves: the first layer height within the layer depth of them, growing to the body's
    size (sizes: {mat_id: size}) over 2 skin depths beyond it, inside the body only. So the cut keeps the first layer
    height only where the layers reach it: without it the layers' rows find no nodes on the cut and gmsh makes a
    near-flat element. Cut curves that meet no layer curve get no field."""
    out = []
    for m in along:
        e = next(e for e in entries if m in e["mat_ids"])
        layer_curves = set(curves[m])
        edge = gmsh.model.getBoundary([(2, t) for t in body_tags[m]], combined=True, oriented=False)
        cut = [c for c in dict.fromkeys(abs(t) for _, t in edge) if c not in layer_curves]
        meet = set(_ends(list(layer_curves)))
        points = [p for p in _ends(cut) if p in meet]
        if not points:
            continue
        depth = e["depth"]
        entry = {
            "name": e["name"],
            "label": "Skin Layer",
            "files": [],
            "whole": [],
            "fine": depth / e["per_depth"],
            "fine_distance": e["layer"] * depth,
            "coarse": sizes[m],
            "growth": 2 * depth,
            "limit_to": [m],
        }
        out.append((entry, {0: points}))
    return out


def facet_notes(entries, along, curves, label="Skin Layer"):
    """2D: the text of a note for each MAT_ID of along (along_sizes) whose size along the surface is more than half
    the tightest radius of its layer curves (curves: quad_layer_curves): fewer than about 12 elements around a full
    circle. label: what the entry's name is the name of (a swept body's section: "Swept Body"). Not noted here: only
    once the mesh keeps the long size (check_along, meshsweep._free), so a mesh made again without it has no such
    note."""
    out = []
    for m, size in along.items():
        tight = _tightest(curves[m])
        if size > 0.5 * tight:
            name = next(e["name"] for e in entries if m in e["mat_ids"])
            out.append(
                f"{label} {name}: MAT_ID {m}: the size along the surface ({round(size, 6):g} mm) is more than half"
                f" the tightest radius of its surface ({round(tight, 6):g} mm); the surface will look faceted"
            )
    return out


def layer_faces(faces, curves):
    """The faces whose boundary holds one of curves (a body's faces that its layer curves reach)."""
    wanted = set(curves)
    return [
        f for f in faces if wanted.intersection(abs(t) for _, t in gmsh.model.getBoundary([(2, f)], oriented=False))
    ]


def _tightest(curves):
    """The smallest radius of curvature along curves, of 20 samples on each; inf when they are all straight."""
    tight = 0.0
    for c in curves:
        lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, c))
        tight = max(tight, *gmsh.model.getCurvature(1, c, [lo + (hi - lo) * k / 19 for k in range(20)]))
    return 1 / tight if tight > 0 else math.inf


def _smooth(curves, radius):
    """True when the layer curves turn by at most 15 degrees where two of them meet (never where three do) and none
    has a radius of curvature below radius: at a corner a gmsh BoundaryLayer fails ("Edge not recovered") or hangs.
    This check is the only guard against the hang: the generate retry catches only the exception, and a hung gmsh is
    stopped only by Cancel in the progress dialog."""
    ends = []  # (where, unit tangent leading away from there along the curve) at both ends of every curve
    for c in curves:
        lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, c))
        for u, sign in ((lo, 1), (hi, -1)):
            d = gmsh.model.getDerivative(1, c, [u])
            size = math.hypot(*d)
            ends.append((gmsh.model.getValue(1, c, [u]), [sign * x / size for x in d]))
        if radius > (1 + 1e-9) * _tightest([c]):
            return False
    tol = 1e-6 * max(1.0, *(abs(x) for where, _ in ends for x in where))
    for where, _ in ends:
        meeting = [a for w, a in ends if math.dist(w, where) < tol]
        if len(meeting) > 2:
            return False
        if len(meeting) == 2:  # coming in along one, going on along the other: -away of one against away of the other
            turn = -sum(a * b for a, b in zip(*meeting))
            if turn < math.cos(math.radians(15)) - 1e-9:
                return False
    return True


def _layer_plan(entries, body_tags, recombined, faces, bare, rings=None):
    """Yield (skin entry, MAT_ID, its layer curves or None, why not or None) for each MAT_ID of a skin with "quads",
    in job order: the curves when apply_quad_layers gives it a BoundaryLayer, else the reason for its note (None when
    apply_refinements or apply_rings already said so). The arguments are apply_quad_layers'."""
    layered = {}  # {MAT_ID: the name of the skin that makes its quad layers}
    for k, e in enumerate(entries):
        if not e["quads"]:
            continue
        for m in e["mat_ids"]:
            tags = body_tags.get(m, [])
            free = (faces or {}).get((k, m), {}).get(1, [])
            curves = list(dict.fromkeys(real_boundary(2, tags, bare) + free))
            if not curves:  # apply_refinements said so
                yield e, m, None, None
            elif m in layered:
                yield e, m, None, f"already has quad layers from Skin Layer {layered[m]}; graded only"
            elif m in (rings or {}):  # its ring's quads, or graded triangles where apply_rings dropped it
                if rings[m]:
                    layered[m] = e["name"]
                yield e, m, None, None
            elif m in recombined:
                yield e, m, None, "is structured or recombined; no quad layers"
            elif not _smooth(curves, e["layer"] * e["depth"]):
                yield e, m, None, "gets no quad layers here; graded triangles instead"
            else:
                layered[m] = e["name"]
                yield e, m, curves, None


def quad_layer_curves(entries, body_tags, recombined=(), faces=None, bare=False, rings=None):
    """2D: {MAT_ID: its layer curves} of the MAT_IDs that apply_quad_layers (same arguments) gives a BoundaryLayer.
    No notes."""
    return {m: curves for _, m, curves, _ in _layer_plan(entries, body_tags, recombined, faces, bare, rings) if curves}


def apply_quad_layers(entries, body_tags, recombined=(), faces=None, bare=False, rings=None):
    """2D: quad layers in the skins with "quads" (job["skin"] entries), after apply_refinements made their graded
    fields: one BoundaryLayer field per smooth body, growing from its real surface into the body only. A body with a
    sharp corner on that surface, or structured or recombined (recombined: those MAT_IDs), keeps the graded triangles.
    One BoundaryLayer per MAT_ID, the first skin's in job order: two on the same curves leave the body's core unmeshed.
    faces: the faces toward the free side that skin_refinements takes; their curves are part of the surface. bare: the
    model has no air (see real_boundary). rings: {MAT_ID: apply_rings' entry, or None where it dropped the ring} of
    the MAT_IDs with a ring in the job: never a BoundaryLayer, and no note (their quads are the ring's, or apply_rings
    said why not). Returns the BoundaryLayer fields."""
    field = gmsh.model.mesh.field
    surfaces = [t for _, t in gmsh.model.getEntities(2)]
    made = []
    for e, m, curves, why in _layer_plan(entries, body_tags, recombined, faces, bare, rings):
        if why:
            _note(f"Skin Layer {e['name']}: MAT_ID {m} {why}")
        if not curves:
            continue
        depth = e["depth"]
        inside = set(body_tags.get(m, []))
        others = [s for s in surfaces if s not in inside]
        f = _field(
            "BoundaryLayer",
            CurvesList=curves,
            ExcludedSurfacesList=others,
            Size=depth / e["per_depth"],
            Ratio=e.get("ratio", 1.2),
            Thickness=e["layer"] * depth * (1 + LAYER_TOL),
            Quads=1,
        )
        field.setAsBoundaryLayer(f)
        made.append(f)
    return made


def ring_steps(depth, per_depth, layer, ratio):
    """The cumulative heights of a ring's quad layers as fractions of the layer depth (layer * depth), the last 1.0:
    as many steps depth / per_depth * ratio**k as skinring.layer_heights counts, scaled to end on the inset. [] when
    the first step is already higher than the layer depth: that body gets no ring."""
    out = list(skinring.layer_heights(depth / per_depth, layer * depth, ratio))
    return [h / out[-1] for h in out]


def fit_note(name, m):
    """The note of a ring that is not built, so its body gets graded triangles (ring_entries, apply_rings)."""
    return (
        f"Skin Layer {name}: MAT_ID {m}: the quad-layer ring did not fit the meshed geometry; graded triangles instead"
    )


def steps_note(name, m):
    """The note of a ring whose first layer is higher than its layer depth (ring_entries)."""
    return f"Skin Layer {name}: MAT_ID {m}: the first layer is higher than the layer depth; graded triangles instead"


def ring_entries(entries, off=()):
    """The (index of the skin entry, its "ring" entry) pairs whose ring files build imports: not a MAT_ID of off
    (job["ring_off"]: its ring failed on an earlier pass, so it meshes as a job without it), nor one whose first layer
    is higher than its layer depth (ring_steps is []: noted, graded triangles)."""
    out = []
    for k, e in enumerate(entries):
        for r in e.get("ring", []):
            if r["mat_id"] in off:
                continue
            if not ring_steps(e["depth"], e["per_depth"], e["layer"], e.get("ratio", 1.2)):
                _note(steps_note(e["name"], r["mat_id"]))
                continue
            out.append((k, r))
    return out


def _ring_piece(corners, faces, tol):
    """The face of faces whose four boundary curves join the four corners [outer.start, outer.end, inner.end,
    inner.start] (within tol), as (face, corner point tags, {"outer": curve, "inner": curve, "ends": [(curve, True when
    it runs from the outer side)]}); None when there is none."""
    for f in faces:
        curves = _boundary(2, f)
        if len(curves) != 4:
            continue
        points = {p: gmsh.model.getValue(0, p, []) for c in curves for p in _boundary(1, c)}
        tags = [next((p for p, xyz in points.items() if math.dist(xyz, c) <= tol), None) for c in corners]
        if None in tags or len(set(tags)) != 4 or len(points) != 4:
            continue
        sides = {"ends": []}
        for c in curves:
            a, b = (tags.index(p) for p in _boundary(1, c))
            pair = {a, b}
            if pair == {0, 1}:
                sides["outer"] = c
            elif pair == {2, 3}:
                sides["inner"] = c
            elif pair in ({1, 2}, {0, 3}):
                sides["ends"].append((c, a in (0, 1)))
        if "outer" in sides and "inner" in sides and len(sides["ends"]) == 2:
            return f, tags, sides
    return None


def apply_rings(entries, body_tags, rings, bare=False, along=None, free=None, note=True):
    """2D: the quad-layer rings of the bodies with corners, after the fragment that split their faces with the rings'
    curves. rings: {(index of the skin entry, MAT_ID): the job's pieces ({"corners": four [x, y, z]})}. Each piece's
    face is found among body_tags[m] by its corners, and the pieces' outer sides must be the body's real surface
    (real_boundary; bare: as there) with the curves of free ({MAT_ID: [curve tags]}: in a cell job, those of the
    skin's "faces" files, the cell's edges toward the free side, which the cell's model holds nothing beyond). Each
    piece becomes a structured grid of quads: across it the layers of ring_steps
    (a Progression law, which makes exactly those steps), along it the size along the surface (along: {MAT_ID: long
    size}, along_sizes; else the first layer height), counted on its outer side; a layer curve that two rings share
    (two touching conductors) takes the smaller of their two sizes, on both pieces. A ring that does not fit (or whose
    first layer is higher than its layer depth, which ring_entries leaves out already) is noted and not built: its
    MAT_ID goes into misfit, and generate meshes the job again without it (RingFailed). Returns ({MAT_ID: {"name": the
    skin's, "entry": its index, "pieces": [faces], "core": [the body's other faces], "inner": [inset curves], "outer":
    [layer curves], "sides": [(each piece's layer curve, its inset curve)], "ends": [(each piece's end curve, True when
    it runs from the outer side)], "nodes": the nodes across a piece, "ratio": the skin's, "step": the size along}},
    misfit: {MAT_ID: the skin's name}). note=False: a misfit is not noted here (meshsweep notes a swept section's)."""
    out, misfit = {}, {}
    if not rings:
        return out, misfit
    box = gmsh.model.getBoundingBox(-1, -1)
    tol = 1e-6 * math.dist(box[:3], box[3:])
    fitted = {}  # MAT_ID -> (index of the skin entry, its steps, its pieces found, its size along, its layer curves)
    for (k, m), pieces in rings.items():
        e = entries[k]
        steps = ring_steps(e["depth"], e["per_depth"], e["layer"], e.get("ratio", 1.2))
        tags = body_tags.get(m, [])
        found = [_ring_piece(p["corners"], tags, tol) for p in pieces] if steps else [None]
        outer = sorted(sides["outer"] for _, _, sides in filter(None, found))
        surface = sorted(set(real_boundary(2, tags, bare)) | set((free or {}).get(m, [])))
        if None in found or m in fitted or m in misfit or outer != surface:
            if note:
                _note(fit_note(e["name"], m))
            fitted.pop(m, None)
            misfit[m] = e["name"]
            continue
        fitted[m] = (k, steps, found, (along or {}).get(m, e["depth"] / e["per_depth"]), outer)
    finest = {}  # layer curve -> the smallest size along of the rings on it
    for _, _, found, step, _ in fitted.values():
        for _, _, sides in found:
            finest[sides["outer"]] = min(step, finest.get(sides["outer"], math.inf))
    mesh = gmsh.model.mesh
    for m, (k, steps, found, step, outer) in fitted.items():
        e = entries[k]
        ratio = e.get("ratio", 1.2)
        for face, corners, sides in found:
            length = gmsh.model.occ.getMass(1, sides["outer"])
            n = max(1, math.ceil(length / finest[sides["outer"]] * (1 - 1e-9))) + 1
            mesh.setTransfiniteCurve(sides["outer"], n)
            mesh.setTransfiniteCurve(sides["inner"], n)
            for c, outward in sides["ends"]:
                mesh.setTransfiniteCurve(c, len(steps) + 1, "Progression", ratio if outward else 1 / ratio)
            mesh.setTransfiniteSurface(face, "Left", corners)
            mesh.setSmoothing(2, face, 0)  # Mesh.Smoothing (the user's Smoothing Steps) would flatten the layers
            mesh.setRecombine(2, face)
        faces = [face for face, _, _ in found]
        out[m] = {
            "name": e["name"],
            "entry": k,
            "pieces": faces,
            "core": [f for f in body_tags.get(m, []) if f not in faces],
            "inner": [sides["inner"] for _, _, sides in found],
            "outer": outer,
            "sides": [(sides["outer"], sides["inner"]) for _, _, sides in found],
            "ends": [c for _, _, sides in found for c in sides["ends"]],
            "nodes": len(steps) + 1,
            "ratio": ratio,
            "step": step,
        }
    return out, misfit


def ring_counts(ringed, tf_curves, held=None):
    """2D, after apply_transfinite: a ring piece (ringed: apply_rings' result) whose layer curve has a count of its own
    (tf_curves: apply_transfinite's {curve: (nodes, item name)}; a Transfinite Edges item on that curve, or the edges
    of a structured neighbour) takes that count on its inset curve too, in place of the size along the surface. A
    piece's end curve on a cut that a Transfinite Edges item gave a count takes the layers' steps again (noted once):
    the item's count stays on the rest of the cut. held: a list that gets the MAT_IDs of those rings in place of the
    note (meshsweep notes a swept section's once its rows are clean)."""
    mesh = gmsh.model.mesh
    for m, ring in ringed.items():
        for outer, inner in ring["sides"]:
            if outer in tf_curves:
                mesh.setTransfiniteCurve(inner, tf_curves[outer][0])
        overridden = False
        for c, outward in ring["ends"]:
            if c in tf_curves:
                ratio = ring["ratio"]
                mesh.setTransfiniteCurve(c, ring["nodes"], "Progression", ratio if outward else 1 / ratio)
                overridden = True
        if overridden and held is not None:
            held.append(m)
        elif overridden:
            _note(
                f"Skin Layer {ring['name']}: MAT_ID {m}: the layers' steps are used on the cut where a Transfinite"
                " Edges item is set"
            )


def graded_air(by_size, entries, body_tags, sizes, dim, same_body=()):
    """Air Grading, before apply_size_fields. entries: job["air_grading"]. The caller leaves each graded air's own size
    out of by_size (see graded_ids): apply_air_grading sizes the air, and a Mesh Size item on it stays. The air's inner
    boundary, the (dim-1) entities it shares with bodies, goes into by_size at the air's size (sizes[mat_id]), so a
    shared face stays at the smaller of the body's size and the air's, as without the grading. sizes: {mat_id: size} of
    every body and air side. same_body: as in apply_refinements (the two sides of a sliding air).
    Returns {entry name: (the air's tags, inner boundary, outer boundary: the air's other (dim-1) entities)}."""
    joined = {m: list(group) for group in same_body for m in group}
    graded = {}
    for entry in entries:
        tags = [t for m in entry["mat_ids"] for t in body_tags.get(m, [])]
        mats = dict.fromkeys(j for m in entry["mat_ids"] for j in joined.get(m, [m]))
        inner = real_boundary(dim, [t for m in mats for t in body_tags.get(m, [])])
        whole = gmsh.model.getBoundary([(dim, t) for t in tags], combined=False, oriented=False)
        shared = set(inner)
        outer = [b for b in dict.fromkeys(abs(t) for _, t in whole) if b not in shared]
        if inner:
            size = min(float(sizes[m]) for m in entry["mat_ids"])
            by_size.setdefault(size, {}).setdefault(dim - 1, []).extend(inner)
        graded[entry["name"]] = (tags, inner, outer)
    return graded


def graded_ids(job):
    """The MAT_IDs of the airs and free objects used as air that have an Air Grading: their own size does not go into
    by_size."""
    return {m for entry in job.get("air_grading", []) for m in entry["mat_ids"]}


def _curves(dim, tags):
    """The curves of (dim-1) entities tags: their curves in 3D, the tags themselves in 2D."""
    if dim == 2:
        return list(tags)
    faces = [(2, f) for f in tags]
    return list(dict.fromkeys(abs(t) for _, t in gmsh.model.getBoundary(faces, combined=False, oriented=False)))


def _ends(curves):
    """The end points of curves."""
    lines = [(1, c) for c in curves]
    return list(dict.fromkeys(abs(t) for _, t in gmsh.model.getBoundary(lines, combined=False, oriented=False)))


def _start_size(point, air_size, sizes, dim):
    """The smallest size of the bodies whose boundary holds point (found by their physical groups, the MAT_IDs), and
    air_size. Needs the bodies' physical groups (both builds add them before sizing)."""
    above = {point}
    for d in range(dim):  # up to the dim-entities that hold the point
        above = {u for t in above for u in gmsh.model.getAdjacencies(d, t)[0]}
    mats = {m for t in above for m in gmsh.model.getPhysicalGroupsForEntity(dim, t)}
    return min([air_size] + [float(sizes[m]) for m in mats if m in sizes])


def _field(kind, **values):
    """A new field of kind with values (a list goes in with setNumbers)."""
    field = gmsh.model.mesh.field
    f = field.add(kind)
    for key, value in values.items():
        if isinstance(value, list):
            field.setNumbers(f, key, value)
        else:
            field.setNumber(f, key, value)
    return f


def apply_air_grading(entries, graded, sizes, dim, copies_apart=False):
    """The Air Grading fields, after apply_refinements. graded: what graded_air returned; sizes: the map it took.
    Per entry: the far size on the air and on its outer boundary; an Extend that grows from the inner boundary's sizes
    to the far size over the growth distance, inside the air and on its outer boundary; and along the outer curves a
    Threshold from each point where they meet the inner boundary (a curve is meshed before any mesh exists to extend
    from). copies_apart: a free job of a symmetric Study, whose copies bound the air too: an air that touches no body
    still gets its Extend, for meshgroups adds the copies' frozen lines to it. Returns [(entry, its Extend field)]."""
    fields, made = [], []
    for entry in entries:
        tags, inner, outer = graded[entry["name"]]
        if not tags:
            continue
        far, growth = float(entry["far"]), float(entry["growth"])
        fields.append(_field("Constant", VIn=far, IncludeBoundary=0, **{FIELD_LISTS[dim]: tags}))
        if outer:
            fields.append(_field("Constant", VIn=far, IncludeBoundary=1, **{FIELD_LISTS[dim - 1]: outer}))
        if not inner and not copies_apart:
            _note(f"Air Grading {entry['name']}: the air touches no body; it is meshed at the far size")
            continue
        inner_curves = _curves(dim, inner)
        lists = {FIELD_LISTS[dim - 1]: inner}
        if dim == 3:  # surfaces are meshed before any surface mesh exists to extend from
            lists["CurvesList"] = inner_curves
        extend = _field("Extend", DistMax=growth, SizeMax=far, Power=1, **lists)
        within = {FIELD_LISTS[dim]: tags, FIELD_LISTS[dim - 1]: outer}
        fields.append(_field("Restrict", InField=extend, IncludeBoundary=1, **within))
        made.append((entry, extend))
        on_inner = set(inner_curves)
        free = [c for c in _curves(dim, outer) if c not in on_inner]  # the outer curves off the inner boundary
        meets = set(_ends(inner_curves))
        air_size = min(float(sizes[m]) for m in entry["mat_ids"])
        starts = {}  # start size -> the points where the free curves meet the inner boundary
        for p in _ends(free):
            if p in meets:
                starts.setdefault(_start_size(p, air_size, sizes, dim), []).append(p)
        for size, points in starts.items():
            dist = _field("Distance", PointsList=points)
            grow = _field(
                "Threshold", InField=dist, SizeMin=size, SizeMax=far, DistMin=0, DistMax=growth, StopAtDistMax=1
            )
            fields.append(_field("Restrict", InField=grow, CurvesList=free))
    if fields:
        add_to_background(fields)
    return made


def claim_air(air_tags, owner):
    """The air's final top-dimension tags that no body owns, sorted. air_tags: all the air's final tags.
    owner: {final tag: body name}. A body wins where it overlaps the air."""
    tags = sorted(t for t in set(air_tags) if t not in owner)
    if not tags:
        raise JobError("the air region is fully covered by bodies")
    return tags


def air_items(job):
    """The air's {"mat_id", "name"} entries: the air of a static job, or its fixed and moving side (sliding)."""
    air = job.get("air")
    if not air:
        return []
    return [air["sides"]["fixed"], air["sides"]["moving"]] if "sides" in air else [air]


def split_air(air_tags, moving_cell_tags):
    """The air's tags (from claim_air) on the fixed and on the moving side: a piece inside a moving cell is moving."""
    moving = set(moving_cell_tags)
    return [t for t in air_tags if t not in moving], [t for t in air_tags if t in moving]


def import_brep(path, *dims):
    """All entities of a BREP file; every one must have a dimension in dims."""
    tags = gmsh.model.occ.importShapes(path, highestDimOnly=True)
    if not tags or any(d not in dims for d, _ in tags):
        raise JobError(f"{os.path.basename(path)}: expected {'/'.join(map(str, dims))}D entities, got {tags}")
    return tags


def plane_normal(normal):
    """The side a 2D mesh is seen from, for a face in the XY or the ZX plane with this normal: +Z in XY, +Y in ZX. Seen
    from it, every element is counterclockwise. These are EMSolution's positive directions, z and theta (+Y on the
    half plane x > 0): a face element is positive when its node order turns, by the right-hand rule, to z (theta)
    (EMSolutionDocs/files/handbook/additional_input/1_2D_to_3D.rst)."""
    return (0.0, 1.0, 0.0) if abs(normal[1]) > abs(normal[2]) else (0.0, 0.0, 1.0)


def face_normal(tag):
    """The normal of the plane face tag as it is turned (a face drawn clockwise is turned to -Z)."""
    lo, hi = gmsh.model.getParametrizationBounds(2, tag)
    return gmsh.model.getNormal(tag, [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2])


def orient_faces():
    """2D: mesh every face counterclockwise seen from plane_normal, whichever way it was drawn. Gmsh meshes a face the
    way it is turned, and that is not something the user controls or sees."""
    for _, tag in gmsh.model.getEntities(2):
        n = face_normal(tag)
        if sum(a * b for a, b in zip(n, plane_normal(n))) < 0:
            gmsh.model.mesh.setReverse(2, tag)


_noted = set()  # the notes printed for this job: a retry builds again, and one MAT_ID may have several solids


def _note(text):
    """Something the mesher fixed by itself; the runner shows stderr in FreeCAD's Report view. Each text once per job
    (run, check and meshgroups's run and check clear _noted)."""
    if text in _noted:
        return
    _noted.add(text)
    print(f"NOTE: {text}", file=sys.stderr)


FILE_DIMS = {"edge": 1, "corner": 0, "face": 2, "rface": 2}  # what each kind of transfinite_files file holds


def transfinite_files(job, folder):
    """[(kind, item, path)]: every edge file ("edge"), then every corner file ("corner", the body entry), then every
    picked face of a body entry ("face", (entry, face row)), then every job["recombine_faces"] row ("rface")."""
    tf = job.get("transfinite") or {}
    out = [("edge", e, os.path.join(folder, f)) for e in tf.get("edges", []) for f in e["files"]]
    out += [("corner", b, os.path.join(folder, f)) for b in tf.get("bodies", []) for f in b["corner_files"]]
    out += [("face", (b, f), os.path.join(folder, f["file"])) for b in tf.get("bodies", []) for f in b.get("faces", [])]
    out += [("rface", f, os.path.join(folder, f["file"])) for f in job.get("recombine_faces", [])]
    return out


def on_faces(dim, tag, faces):
    """True when the entity is one of faces, or lies on one: an edge of a face, a point of such an edge."""
    if dim == 2:
        return tag in faces
    above = gmsh.model.getAdjacencies(dim, tag)[0]
    if dim == 1:
        return any(t in faces for t in above)
    return any(on_faces(1, t, faces) for t in above)


def _picked(label, name, dimtags, body):
    """The final faces of a picked face file; each must be one of body (the body's final 2D tags)."""
    tags = [t for d, t in dimtags if d == 2]
    if not tags or any(t not in body for t in tags):
        raise JobError(f"{label}: {name} did not merge with the body")
    return tags


def _boundary(dim, tag):
    return list(dict.fromkeys(abs(t) for _, t in gmsh.model.getBoundary([(dim, tag)], combined=False, oriented=False)))


def _at(dim, tag):
    """Where an entity is, for messages: Gmsh tags mean nothing to the user."""
    return "({:g}, {:g}, {:g})".format(*(round(x, 6) + 0.0 for x in gmsh.model.occ.getCenterOfMass(dim, tag)))


def _share(n, lengths):
    """n >= len(lengths) elements over the pieces of a split edge, by length: each at least 1, the total stays n."""
    raw = [n * x / sum(lengths) for x in lengths]
    counts = [max(1, round(r)) for r in raw]
    while sum(counts) < n:
        counts[max(range(len(raw)), key=lambda i: raw[i] - counts[i])] += 1
    while sum(counts) > n:
        counts[max((i for i in range(len(raw)) if counts[i] > 1), key=lambda i: counts[i] - raw[i])] -= 1
    return counts


def _direction(curve, point):
    """Unit tangent of curve at its end point."""
    lo, hi = gmsh.model.getParametrizationBounds(1, curve)
    xyz = gmsh.model.getValue(0, point, [])
    u = min((lo[0], hi[0]), key=lambda v: math.dist(gmsh.model.getValue(1, curve, [v]), xyz))
    d = gmsh.model.getDerivative(1, curve, [u])
    size = math.hypot(*d)
    return [x / size for x in d]


def _turns(point, c1, c2):
    """True when the boundary changes direction at point, where curves c1 and c2 meet."""
    return abs(abs(sum(a * b for a, b in zip(_direction(c1, point), _direction(c2, point)))) - 1) > 1e-6


def _loop(face, curves, ends, at, start, label):
    """[(curve, its first point)] once around the face boundary from point start. at: point -> its curves.
    label: who owns the face, for the message."""
    loop, p, c = [], start, at[start][0]
    for _ in curves:  # bounded: a bad boundary cannot loop forever
        loop.append((c, p))
        p = ends[c][1] if ends[c][0] == p else ends[c][0]
        if p == start:
            break
        c = next((x for x in at[p] if x != c), c)
    if p != start or len(loop) != len(curves):
        raise JobError(f"{label}: face at {_at(2, face)} boundary is not one loop (a hole?); it cannot be structured")
    return loop


def _face_curves(face):
    return [c for c in _boundary(2, face) if gmsh.model.occ.getMass(1, c) > 1e-9]  # not the pole of a sphere


def face_corners(face, chosen, label):
    """The corners of one face of a structured body (R4): (its curves, curve -> its two points, point -> its curves,
    the corners). chosen: the picked corner points. label: as _set_face's. Raises _set_face's errors for a closed
    edge, a hole and a wrong number of corners."""
    curves = _face_curves(face)
    ends = {c: _boundary(1, c) for c in curves}
    if any(len(e) != 2 for e in ends.values()):
        raise JobError(f"{label}: face at {_at(2, face)} has a closed edge (circle?); it cannot be structured")
    at = {}  # point -> the curves meeting there
    for c in curves:
        for p in ends[c]:
            at.setdefault(p, []).append(c)
    points = set(at)
    # a hole is the true error, whatever the corners
    _loop(face, curves, ends, at, min(points), label)
    corners = points if len(points) <= 4 else {p for p in chosen if p in points}
    if not corners:  # more than 4 points and none chosen: the points where the boundary turns
        corners = {p for p in points if len(at[p]) == 2 and _turns(p, *at[p])}
        if len(corners) in (3, 4):
            _note(
                f"{label}: face at {_at(2, face)} has {len(points)} boundary points;"
                f" using the {len(corners)} where the boundary turns as corners"
            )
    if len(corners) not in (3, 4):
        raise JobError(
            f"{label}: face at {_at(2, face)} has {len(points)} boundary points and {len(corners)} corners"
            " on it; it needs 3 or 4 (choose Corners in the Transfinite Body)"
        )
    return curves, ends, at, corners


def _set_face(face, chosen, curve_set, label):
    """Check one face of a structured body (R4, R6) and make it transfinite. curve_set: curve -> (nodes, ...).
    label: who owns the face, for the messages: "structured body Core", or "structured body Core Face2"."""
    if any(c not in curve_set for c in _face_curves(face)):
        raise JobError(f"{label}: face at {_at(2, face)} has edges without Transfinite Edges")
    curves, ends, at, corners = face_corners(face, chosen, label)
    for start in sorted(corners):  # 3 corners: Gmsh collapses the first one; its two sides must match
        loop = _loop(face, curves, ends, at, start, label)
        sides = []
        for c, p in loop:
            if p in corners:
                sides.append(0)
            sides[-1] += curve_set[c][0] - 1
        if len(sides) == 4 or sides[0] == sides[2]:
            break
    else:
        raise JobError(
            f"{label}: face at {_at(2, face)} has 3 corners and its sides have {'/'.join(map(str, sorted(sides)))}"
            " elements; two of them must match"
        )
    if len(sides) == 4 and (sides[0] != sides[2] or sides[1] != sides[3]):
        raise JobError(
            f"{label}: face at {_at(2, face)} opposite sides have {sides[0]}/{sides[2]} and"
            f" {sides[1]}/{sides[3]} elements; they must match"
        )
    gmsh.model.mesh.setTransfiniteSurface(face, cornerTags=[p for _, p in loop if p in corners])


def apply_transfinite(job, mapped, body_tags, dim):
    """Transfinite curves, faces and (3D) volumes from job["transfinite"]. Returns ({curve: (nodes, item name)},
    the set of final 2D tags made transfinite).

    mapped: [(kind, item, file name, final dimtags)] in transfinite_files order, from the fragment map.
    body_tags: {mat_id: the body's final entity tags of dimension dim}.
    A body entry with "faces" structures only those faces (2D); without it, all the body's faces.
    """
    curve_set, corners, edges = {}, {}, []  # final curve -> (nodes, distribution, coef, item name); entry -> points
    picked = {}  # id(face row) -> its final faces

    def put(t, setting, owner):
        old = curve_set.setdefault(t, (*setting, owner))
        if old[:3] != setting:
            raise JobError(f"Transfinite Edges {old[3]} and {owner} give one edge different settings")

    for kind, item, name, dimtags in mapped:
        if kind == "rface":  # apply_recombine's
            continue
        if kind == "face":
            entry, row = item
            label = f"structured body {entry['name']} {row['face']}"
            picked[id(row)] = _picked(label, name, dimtags, body_tags[entry["mat_id"]])
            continue
        want = FILE_DIMS[kind]
        label = f"Transfinite Edges {item['name']}" if kind == "edge" else f"structured body {item['name']}"
        tags = [t for d, t in dimtags if d == want]
        if not tags or any(len(gmsh.model.getAdjacencies(want, t)[0]) == 0 for t in tags):
            raise JobError(f"{label}: {name} did not merge with the bodies")
        if kind == "corner":  # by entry, not name: one body's faces may be in two items, each with its corners
            corners.setdefault(id(item), set()).update(tags)
            continue
        if len(tags) == 1:  # whole edges first: the user set exactly these
            put(tags[0], (item["nodes"], item["distribution"], item["coef"]), item["name"])
        else:
            edges.append((label, item, name, tags))
    whole = dict(curve_set)
    for label, item, name, tags in edges:  # a touching body's vertex lies on the edge: share what is left
        split = f"{label}: {name} was split into {len(tags)} pieces by a touching body"
        if item["distribution"] == "Bump":
            raise JobError(f"{split}; a Bump edge cannot be shared out (use Uniform, or make the bodies match)")
        n, free = item["nodes"] - 1, [t for t in tags if t not in whole]
        fixed = {t: whole[t][0] - 1 for t in tags if t in whole}
        owners = ", ".join(dict.fromkeys(whole[t][3] for t in fixed))
        left = n - sum(fixed.values())
        if not free and left:
            raise JobError(
                f"{split}; it has {n} elements but all its pieces are set by other Transfinite Edges"
                f" ({sum(fixed.values())} elements: {owners})"
            )
        if len(free) > left:
            set_by = f", {n - left} of them set by {owners}" if fixed else ""
            raise JobError(f"{split}; it has {n} elements{set_by}: {left} left for {len(free)} pieces")
        counts = dict(zip(free, _share(left, [gmsh.model.occ.getMass(1, t) for t in free]))) if free else {}
        for t, c in counts.items():
            put(t, (c + 1, item["distribution"], item["coef"]), item["name"])
        parts = [f"{fixed[t]} (set by {whole[t][3]})" if t in fixed else str(counts[t]) for t in tags]
        _note(f"{split}; elements " + " + ".join(parts))
    for t, (nodes, distribution, coef, _) in curve_set.items():
        bump = distribution == "Bump"
        gmsh.model.mesh.setTransfiniteCurve(t, nodes, "Bump" if bump else "Progression", coef if bump else 1.0)
    done = set()  # final faces made transfinite
    for b in (job.get("transfinite") or {}).get("bodies", []):
        chosen = corners.get(id(b), set())
        if "faces" in b:  # picked faces of a 2D body
            for row in b["faces"]:
                for f in dict.fromkeys(picked[id(row)]):
                    _set_face(f, chosen, curve_set, f"structured body {b['name']} {row['face']}")
                    done.add(f)
            continue
        tags = body_tags[b["mat_id"]]
        faces = list(tags) if dim == 2 else []
        for v in tags if dim == 3 else []:
            vfaces = _boundary(3, v)
            if len(vfaces) not in (5, 6):
                where = "volume"
                if len(tags) > 1:  # name the piece of a sliced body by where it is
                    where = f"piece at {_at(3, v)}"
                raise JobError(
                    f"structured body {b['name']}: {where} has {len(vfaces)} faces, needs 5 or 6"
                    " (split by a touching body, or slice it further)"
                )
            faces += vfaces
        for f in dict.fromkeys(faces):
            _set_face(f, chosen, curve_set, f"structured body {b['name']}")
            done.add(f)
        for v in tags if dim == 3 else []:
            gmsh.model.mesh.setTransfiniteVolume(v)
    return {t: (nodes, item) for t, (nodes, _, _, item) in curve_set.items()}, done


def _check_full_quad(job, faces, tf_curves):
    """RC4: full-quad halves the 1D mesh on the edges of recombined faces that are not transfinite faces.
    faces: [(body name, face)] of those faces. tf_curves: {curve: (nodes, item name)}."""
    if job.get("options", {}).get("Mesh.RecombinationAlgorithm") not in (2, 3):
        return
    for body, face in faces:
        for c in _boundary(2, face):
            nodes, item = tf_curves.get(c, (1, None))
            if (nodes - 1) % 2:
                raise JobError(
                    f"recombine: full-quad needs an even number of elements on Transfinite Edges {item}"
                    f" next to recombined body {body}; use an even number or the Blossom or Simple algorithm"
                )


def apply_recombine(job, body_tags, dim, tf, mapped):
    """Recombine the bodies listed in job["recombine"] (MAT_IDs) into quads (2D) or hexes (3D), and (2D) the faces
    of job["recombine_faces"].

    body_tags: {mat_id: the body's final entity tags of dimension dim}.
    tf: what apply_transfinite returned. mapped: what it was given (the "rface" rows are read here).
    """
    tf_curves, structured = tf
    if dim == 3:
        _recombine_3d(job, body_tags, tf_curves)
        return
    names = {b["mat_id"]: b["name"] for b in job["bodies"]}
    faces = [(names[m], f) for m in job.get("recombine", []) for f in dict.fromkeys(body_tags[m])]
    for kind, row, name, dimtags in mapped:
        if kind == "rface":
            label = f"{row['name']} {row['face']}"
            faces += [(label, f) for f in _picked(f"recombine {label}", name, dimtags, body_tags[row["mat_id"]])]
    _check_full_quad(job, [(b, f) for b, f in faces if f not in structured], tf_curves)
    for _, f in faces:
        gmsh.model.mesh.setRecombine(2, f)


def _recombine_3d(job, body_tags, tf_curves):
    """Quad faces on the boundary of the chosen bodies, except where Gmsh could not build the pyramids. A swept body
    (job["swept"]) is left out: its Recombine is for its section (meshsweep)."""
    swept = {e["mat_id"] for e in job.get("swept", [])}
    recombined = [m for m in job.get("recombine", []) if m not in swept]
    chosen = set(recombined)
    structured = {b["mat_id"] for b in (job.get("transfinite") or {}).get("bodies", [])}
    names = {v["mat_id"]: v["name"] for v in job["volumes"] + air_items(job)}
    mat_of = {t: m for m, tags in body_tags.items() for t in tags}

    def kind(vol):
        m = mat_of[vol]
        return "hex" if m in chosen & structured else "stet" if m in structured else "tet"

    candidates = {}
    for m in recombined:
        for v in body_tags[m]:
            candidates.update(dict.fromkeys(_boundary(3, v)))
    kept, pairs, tet_side, plain = [], set(), None, []  # plain: (body, face) of kept faces with no hex side
    for face in candidates:
        sides = list(gmsh.model.getAdjacencies(2, face)[0])
        kinds = [kind(v) for v in sides]
        if "stet" not in kinds and kinds.count("tet") <= 1:
            kept.append(face)
            if "hex" not in kinds:
                plain.append((next(names[mat_of[v]] for v in sides if mat_of[v] in chosen), face))
            if "tet" in kinds and not tet_side:
                tet = names[mat_of[sides[kinds.index("tet")]]]
                tet_side = (next((names[mat_of[v]] for v in sides if kind(v) != "tet"), tet), tet)
        elif "hex" in kinds:
            stet = names[mat_of[sides[kinds.index("stet")]]]
            hexb = names[mat_of[sides[kinds.index("hex")]]]
            raise JobError(
                f"recombine: {stet} is structured and touches recombined structured body {hexb};"
                f" add {stet} to a Recombine item too"
            )
        else:
            pairs.add(tuple(sorted(names[mat_of[v]] for v in sides)))
    for a, b in sorted(pairs):
        if a == b:  # an internal face of one body
            continue
        _note(
            f"recombine: faces between {a} and {b} stay triangles (a quad face there would need pyramids on both sides)"
        )
    kept_set = set(kept)
    for m in recombined:
        if not kept_set & {f for v in body_tags[m] for f in _boundary(3, v)}:
            _note(f"recombine: {names[m]} has no face that can be recombined; it stays all triangles")
    if tet_side and job.get("options", {}).get("Mesh.Algorithm3D", 1) != 1:
        quad, tet = tet_side
        raise JobError(
            f"recombine: quad faces of {quad} next to tetrahedra of {tet} need the Delaunay volume algorithm"
        )
    _check_full_quad(job, plain, tf_curves)
    for face in kept:
        gmsh.model.mesh.setRecombine(2, face)


def apply_slides(slides, mapped, dim):
    """The same uniform division on both sides of every slide surface. Returns {slide_mat_id: the marker's final tags}.

    mapped: per slide, ([(file name, final dimtags)] of its pieces, (marker file name, final dimtags)).
    A full turn is built in two halves of divisions / 2 each; a sector or a line gets divisions. A piece that a
    touching body split further gets the divisions between its ends; every cut must lie on a division (see
    _along_grid). In 3D the pieces are faces (see _slide_faces) and the marker is the slide edge, a generatrix of the
    surface.
    """
    markers = {}
    for slide, (pieces, (marker, marker_tags)) in zip(slides, mapped):
        name = f"sliding interface {slide['name']}"
        n = slide["divisions"] // 2 if slide["full"] else slide["divisions"]
        found = [t for d, t in marker_tags if d == dim - 2]  # the slide point (2D) or the slide edge's lines (3D)
        if not found or any(len(gmsh.model.getAdjacencies(dim - 2, t)[0]) == 0 for t in found):
            raise JobError(f"{name}: {marker} did not merge with the model")
        markers[slide["slide_mat_id"]] = found
        done = {}  # 3D: curve -> elements, so a curve between two faces gets one count
        for file, dimtags in pieces:
            tags = [t for d, t in dimtags if d == dim - 1]
            if not tags or any(len(gmsh.model.getAdjacencies(dim - 1, t)[0]) == 0 for t in tags):
                raise JobError(f"{name}: {file} did not merge with the model")
            if dim == 3:
                _slide_faces(slide, f"{name}: {file}", tags, n, found[0], done)
                continue
            ends = {t: _boundary(1, t) for t in tags}
            xyz = {p: gmsh.model.getValue(0, p, []) for e in ends.values() for p in e}
            rotational = slide["kind"] != "linear"
            if rotational:
                mid = _mid_angle(1, tags)
                u = {p: math.remainder(math.atan2(q[1], q[0]) - mid, math.tau) for p, q in xyz.items()}
            else:
                a, b = (xyz[p] for p in ends[tags[0]])
                motion = _unit([y - x for x, y in zip(a, b)])
                u = {p: sum(x * m for x, m in zip(q, motion)) for p, q in xyz.items()}
            grid = _along_grid(f"{name}: {file}", u, xyz, n, rotational)
            counts = [abs(grid[a] - grid[b]) for a, b in (ends[t] for t in tags)]
            if len(tags) > 1:
                parts = " + ".join(map(str, counts))
                _note(f"{name}: {file} was split into {len(tags)} pieces by a touching body; elements {parts}")
            for t, c in zip(tags, counts):
                gmsh.model.mesh.setTransfiniteCurve(t, c + 1)
    return markers


def slide_split(job, bodies, tags, markers, dim):
    """{"fixed": groups, "moving": groups} for run (see write_split): every body and air side that has elements on
    its side, and the slide markers (from apply_slides) on the moving side only, as physical groups of their own.

    bodies: the job's bodies (2D) or volumes (3D). tags: {mat_id: final tags of dimension dim} of bodies and air."""
    moving = set(job["moving"])
    split = {"fixed": [], "moving": []}
    sides = ["moving" if b["mat_id"] in moving else "fixed" for b in bodies] + ["fixed", "moving"]
    for b, side in zip(bodies + air_items(job), sides):
        if tags[b["mat_id"]]:
            split[side].append((dim, tags[b["mat_id"]], b["mat_id"], b["name"]))
    for s in job["slides"]:  # the slide point (2D) or slide edge (3D) goes to the moving side only
        gmsh.model.addPhysicalGroup(dim - 2, markers[s["slide_mat_id"]], s["slide_mat_id"], name=s["name"])
        split["moving"].append((dim - 2, markers[s["slide_mat_id"]], s["slide_mat_id"], s["name"]))
    return split


def _mid_angle(dim, tags):
    """Angle about Z of the centre of mass of the entities together: the middle of an arc, or of a cylinder piece."""
    weighted = [(gmsh.model.occ.getMass(dim, t), gmsh.model.occ.getCenterOfMass(dim, t)) for t in tags]
    return math.atan2(sum(m * c[1] for m, c in weighted), sum(m * c[0] for m, c in weighted))


def _levels(exact, gap=1e-6):
    """{key: grid index} from {key: position on the grid}: positions closer than gap are one level and get the index
    of its first one, so float noise cannot round two points of one level apart."""
    out, index, last = {}, 0, None
    for key, x in sorted(exact.items(), key=lambda item: item[1]):
        if last is None or x - last > gap:
            index = math.floor(x + 0.5)
        out[key], last = index, x
    return out


def _along_grid(label, u, xyz, n, rotational):
    """{point: division index} along the motion: u {point: angle (rad) or position (mm)}, n divisions over its range.
    Every point must lie on a division (the same uniform division on both sides); a point between two is an error."""
    lo, hi = min(u.values()), max(u.values())
    exact = {p: n * (x - lo) / (hi - lo) for p, x in u.items()}
    grid = _levels(exact)
    for p, x in sorted(exact.items(), key=lambda item: item[1]):
        if abs(x - grid[p]) > 1e-6:
            q = xyz[p]
            where = "({:g}, {:g}, {:g})".format(*(round(c, 6) + 0.0 for c in q))
            if rotational:
                where += f", at {round(math.degrees(math.atan2(q[1], q[0])), 6) % 360 + 0.0:g}°"
                every, other = f"{round(math.degrees(hi - lo) / n, 6):g}°", "the start angle"
            else:
                every, other = f"{round((hi - lo) / n, 6):g} mm", "the Air Region length"
            raise JobError(
                f"{label}: the point at {where} lies between two divisions along the motion; it may be a body edge"
                f" or the seam of a round body face. Put it on a multiple of the division step from the slide start"
                f" (every {every}), or change Divisions or {other}"
            )
    return grid


def _unit(v):
    """v scaled to length 1 and turned so that its largest component is positive: one direction for a line,
    whichever way it runs."""
    size = math.hypot(*v)
    sign = 1 if max(v, key=abs) > 0 else -1
    return [sign * x / size for x in v]


def _slide_faces(slide, label, faces, n, edge, done):
    """3D: make the faces of one slide surface file transfinite with "Left" triangles and their corners in the same
    order on every face, so that the mesh of the surface is the same after a shift of one division.

    A body that lies on the surface splits it into faces: bands across the motion where its edges run along the
    motion, pieces along the motion where they run across it. Every curve gets its elements from a grid over the
    file: n divisions along the motion (arcs about Z at one radius and height; lines at one position across a linear
    plane) and cross_divisions along the slide edge, so the pieces fit together. Along the motion every cut must lie
    on a division (the same uniform division on both sides); across it a cut between two divisions only makes the
    elements there uneven (a NOTE). A body on only part of it (a notch or a hole in a face) is an error: such a face
    has no 4 corners. The corners of a face are where a side along the motion meets one across, plus a point on the
    Z axis: a half disc that reaches the axis has 3 corners, and Gmsh collapses the first one, the axis point.
    edge: a line of the slide edge, which runs across the motion. done: {curve: elements} so far for this interface.
    """
    box = gmsh.model.getBoundingBox(-1, -1)
    tol = 1e-6 * math.dist(box[:3], box[3:])
    rotational = slide["kind"] != "linear"
    if not rotational:
        across = _unit([y - x for x, y in zip(*(gmsh.model.getValue(0, p, []) for p in _boundary(1, edge)))])

    def level(p):
        """What stays the same along the motion: radius and height, or the position across a linear motion."""
        return (math.hypot(p[0], p[1]), p[2]) if rotational else (sum(x * g for x, g in zip(p, across)),)

    loops, along, xyz = {}, {}, {}  # face -> (curves, ends, at); curve -> runs along the motion; point -> (x, y, z)
    for face in faces:
        curves = _boundary(2, face)
        ends = {c: _boundary(1, c) for c in curves}
        if any(len(e) != 2 for e in ends.values()):
            raise JobError(f"{label}: the face at {_at(2, face)} has a closed edge; it cannot be structured")
        at = {}  # point -> the curves meeting there
        for c in curves:
            for p in ends[c]:
                at.setdefault(p, []).append(c)
                xyz.setdefault(p, gmsh.model.getValue(0, p, []))
            if c not in along:
                lo, hi = (b[0] for b in gmsh.model.getParametrizationBounds(1, c))
                pts = [level(gmsh.model.getValue(1, c, [lo + (hi - lo) * k / 4])) for k in range(5)]
                along[c] = all(abs(x - y) < tol for p in pts for x, y in zip(p, pts[0]))
        loops[face] = curves, ends, at
    axis = {p for p, q in xyz.items() if rotational and math.hypot(*q[:2]) < tol}
    # u: a point's coordinate along the motion; v: along the slide edge
    if rotational:
        mid = _mid_angle(2, faces)
        u = {p: math.remainder(math.atan2(q[1], q[0]) - mid, math.tau) for p, q in xyz.items() if p not in axis}
        v = {p: q[2] if slide["kind"] == "rotational" else math.hypot(*q[:2]) for p, q in xyz.items()}
    else:
        a, b = (xyz[p] for p in _boundary(1, next(c for c in along if along[c])))
        motion = _unit([y - x for x, y in zip(a, b)])
        u = {p: sum(x * m for x, m in zip(q, motion)) for p, q in xyz.items()}
        v = {p: level(q)[0] for p, q in xyz.items()}
    lo, hi, count = min(v.values()), max(v.values()), slide["cross_divisions"]
    exact = {p: count * (x - lo) / (hi - lo) for p, x in v.items()}
    grids = [_along_grid(label, u, xyz, n, rotational), _levels(exact)]  # {point: division index} along, across
    if any(abs(x - grids[1][p]) > 1e-6 for p, x in exact.items()):
        _note(f"{label}: a body lying on it has an edge between two divisions across the motion; uneven elements there")
    for face, (curves, ends, at) in loops.items():
        corners = [p for p in at if p in axis or len({along[c] for c in at[p]}) == 2]
        apex = [p for p in corners if p in axis]
        if (len(corners), len(apex)) not in ((4, 0), (3, 1)) and len(faces) > 1:  # a notch or a hole in a face
            raise JobError(
                f"{label}: a body lies on only part of it, at the face at {_at(2, face)}; a body on the slide surface"
                " must reach from edge to edge (all the way along the motion, or all the way across it)"
            )
        if (len(corners), len(apex)) not in ((4, 0), (3, 1)):
            raise JobError(
                f"{label}: the face at {_at(2, face)} has {len(corners)} corners; it needs 4 (or 3, one on the Z axis)"
            )
        if apex:
            order = apex + sorted((p for p in corners if p not in axis), key=u.get)
        else:
            mu, mv = sum(u[p] for p in corners) / 4, sum(v[p] for p in corners) / 4
            quarter = {(u[p] > mu, v[p] > mv): p for p in corners}
            order = [quarter.get(k) for k in ((False, False), (True, False), (True, True), (False, True))]
            if None in order:
                raise JobError(f"{label}: the corners of the face at {_at(2, face)} do not make a quadrangle")
        sides = []
        for c, p in _loop(face, curves, ends, at, order[0], label):
            if p in corners:
                sides.append([])
            sides[-1].append(c)
        kinds = [{along[c] for c in side} for side in sides]
        fits = kinds == [{False}, {True}, {False}] if apex else kinds in ([{True}, {False}] * 2, [{False}, {True}] * 2)
        if not fits:
            raise JobError(f"{label}: the face at {_at(2, face)} does not have sides along the motion and across it")
        for c in curves:
            grid = grids[0 if along[c] else 1]
            k = abs(grid[ends[c][0]] - grid[ends[c][1]])
            if not k:  # across the motion only: along it every point is on its own division
                raise JobError(
                    f"{label}: two edges across the motion lie within one division of each other, at {_at(1, c)}"
                    " (edges of a body lying on it); move the body or change the cross divisions"
                )
            if done.setdefault(c, k) != k:
                raise JobError(f"{label}: an edge between two slide faces gets {done[c]} and {k} elements")
            gmsh.model.mesh.setTransfiniteCurve(c, k + 1)
        gmsh.model.mesh.setTransfiniteSurface(face, "Left", order)


def _transform(periodic):
    """The affine matrix of one period (4 x 4, by rows) and a function that moves a point by it."""
    if periodic["kind"] == "rotation":
        a = math.radians(periodic["angle"])
        c, s = math.cos(a), math.sin(a)
        matrix = [c, -s, 0, 0, s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    else:
        vx, vy, vz = periodic["vector"]
        matrix = [1, 0, 0, vx, 0, 1, 0, vy, 0, 0, 1, vz, 0, 0, 0, 1]
    return matrix, lambda p: [sum(m * x for m, x in zip(matrix[4 * i : 4 * i + 4], (*p, 1))) for i in range(3)]


def _on_plane(periodic, side, tol):
    """f(point) -> True on the first (side 0) or second (side 1) periodic boundary: the half-plane from the Z axis at
    the angle start (+ angle), or the plane where the motion-axis coordinate is start (+ the period length)."""
    if periodic["kind"] == "rotation":
        a = math.radians(periodic["start"] + side * periodic["angle"])
        c, s = math.cos(a), math.sin(a)
        return lambda p: abs(p[0] * s - p[1] * c) < tol and p[0] * c + p[1] * s > -tol
    length = math.hypot(*periodic["vector"])
    n = [x / length for x in periodic["vector"]]
    at = periodic["start"] + side * length
    return lambda p: abs(sum(a * b for a, b in zip(n, p)) - at) < tol


def _samples(dim, tag):
    """Points of an entity to test it against a plane: its centre of mass, its corners and points inside it."""
    pts = [gmsh.model.occ.getCenterOfMass(dim, tag)]
    corners = gmsh.model.getBoundary([(dim, tag)], combined=False, oriented=False, recursive=True)
    pts += [gmsh.model.getValue(0, t, []) for _, t in corners]
    lo, hi = gmsh.model.getParametrizationBounds(dim, tag)
    steps = [k / 4 for k in range(1, 4)]
    for g in [[u] for u in steps] if dim == 1 else [[u, v] for u in steps for v in steps]:
        pts.append(gmsh.model.getValue(dim, tag, [a + (b - a) * x for a, b, x in zip(lo, hi, g)]))
    return pts


def apply_periodic(periodic, dim):
    """Matching meshes on the two periodic boundaries: each boundary piece of dimension dim - 1 on the first one is
    linked to the piece one period on, which must have the same centre (after the move) and size."""
    box = gmsh.model.getBoundingBox(-1, -1)
    tol = 1e-6 * math.dist(box[:3], box[3:])
    matrix, move = _transform(periodic)
    whole = gmsh.model.getBoundary(gmsh.model.getEntities(dim), combined=True, oriented=False)
    boundary = list(dict.fromkeys(abs(t) for _, t in whole))
    sides = []
    for side in (0, 1):
        on = _on_plane(periodic, side, tol)
        sides.append([t for t in boundary if all(on(p) for p in _samples(dim - 1, t))])
    if not sides[0]:
        raise JobError("periodic boundaries do not match: no piece of the model boundary lies on the first one")
    occ = gmsh.model.occ
    targets = {t: (occ.getCenterOfMass(dim - 1, t), occ.getMass(dim - 1, t)) for t in sides[1]}
    for s in sides[0]:
        centre, size = move(occ.getCenterOfMass(dim - 1, s)), occ.getMass(dim - 1, s)
        partner = next(
            (t for t, (c, m) in targets.items() if math.dist(centre, c) < tol and abs(size - m) <= 1e-6 * max(size, m)),
            None,
        )
        if partner is None:
            raise JobError(
                f"periodic boundaries do not match: the piece at {_at(dim - 1, s)} has no partner on the other side"
            )
        del targets[partner]
        gmsh.model.mesh.setPeriodic(dim - 1, [partner], [s], matrix)
    if targets:  # left over on the second boundary
        at = _at(dim - 1, next(iter(targets)))
        raise JobError(f"periodic boundaries do not match: the piece at {at} has no partner on the other side")


MSH_VERSION = 4.1  # the only format EMSolution reads


def write_split(groups, path):
    """Write the elements of groups [(dim, entity tags, id, name)] of the meshed model to path as a model of its own:
    one discrete entity and physical group per group, nodes and elements numbered from 1."""
    all_tags, all_coords = gmsh.model.mesh.getNodes()[:2]
    where = {int(t): k for k, t in enumerate(all_tags)}
    blocks = []  # (dim, id, name, {element type: node tags})
    for dim, tags, id_, name in sorted(groups, key=lambda g: g[0]):  # points first: they own their node
        conn = {}
        for t in tags:
            for typ, nodes in zip(*gmsh.model.mesh.getElements(dim, t)[::2]):
                conn.setdefault(int(typ), []).extend(int(n) for n in nodes)
        blocks.append((dim, id_, name, conn))
    used = sorted({n for *_, conn in blocks for nodes in conn.values() for n in nodes})
    new = {old: k for k, old in enumerate(used, 1)}
    model = gmsh.model.getCurrent()
    gmsh.model.add(model + "_part")
    try:
        owned, element = set(), 1
        for dim, id_, name, conn in blocks:
            gmsh.model.addDiscreteEntity(dim, id_)
            mine = sorted({n for nodes in conn.values() for n in nodes} - owned)
            owned.update(mine)
            xyz = [x for n in mine for x in all_coords[3 * where[n] : 3 * where[n] + 3]]
            gmsh.model.mesh.addNodes(dim, id_, [new[n] for n in mine], xyz)
            for typ, nodes in conn.items():
                count = len(nodes) // gmsh.model.mesh.getElementProperties(typ)[3]
                gmsh.model.mesh.addElementsByType(id_, typ, range(element, element + count), [new[n] for n in nodes])
                element += count
            gmsh.model.addPhysicalGroup(dim, [id_], id_, name=name)
        gmsh.option.setNumber("Mesh.MshFileVersion", MSH_VERSION)
        gmsh.write(path)
    finally:
        gmsh.model.remove()
        gmsh.model.setCurrent(model)


def slide_report(job):
    """The solver input values for the slides, to paste by hand: the add-on does not write the input file yet."""
    period = job.get("periodic")
    lines = []
    for s in job["slides"]:
        lines += [f"Sliding interface {s['name']}", f"SLIDE_NDIV {s['divisions']}", f"SLIDE_MAT_ID {s['slide_mat_id']}"]
    if period and period["kind"] == "translation":
        dxyz = [x / 1000 + 0.0 for x in period["vector"]]  # mm -> m
        lines.append("DXYZ " + " ".join(f"{x:g}" for x in dxyz))
        condition = {"CYCLIC": 1, "SYMMETRY": 1, "DXYZ": dxyz}
    else:  # a full turn is periodic over 360°
        angle = period["angle"] if period else 360.0
        lines.append(f"ANGLE {angle:g}")
        condition = {"CYCLIC": 2, "SYMMETRY": 1 if period else 0, "ANGLE": angle}
        if abs(angle - 180) < 1e-9:  # the solver needs the angle between the two periodic boundaries
            separate = (period["start"] + 90) % 360
            lines.append(f"SEPARATE_ANGLE {separate:g}: ANGLE is 180, one periodic boundary lies on each side of it")
            condition["SEPARATE_ANGLE"] = separate
    condition["SLIDE_CONDITION"] = [
        {"SLIDE_NDIV": s["divisions"], "SLIDE_MAT_ID": s["slide_mat_id"], "FITNESS": 0.01} for s in job["slides"]
    ]
    block = json.dumps({"14_Periodic_Boundary_Conditions": {"PERIODIC_CONDITION": [condition]}}, indent=4)
    lines.append("set SYMMETRY to 0 for a periodic, 1 for an anti-periodic model")
    lines += [line[4:] for line in block.splitlines()[1:-1]]  # the key and its value, without the outer braces
    lines.append("Meshes are in mm: use UNIT = 1 in 10_1_Input_Files.")
    return lines


def mesh_with_fallback(dim, along=None, ringed=None):
    """Mesh the current model to dimension dim. When gmsh cannot make apply_quad_layers' BoundaryLayer quads, mesh
    again with graded triangles instead; a transfinite face or volume that would fall back to unstructured is an error
    (gmsh only warns). along: {MAT_ID: skin name} given the size along the surface (job["along"]): then the fallback
    would leave them with that size and no layers, so AlongFailed is raised for all of them instead (gmsh does not say
    which body failed); so too when one of them has a quad-layer ring. ringed: {MAT_ID: skin name} of the bodies with
    a ring (job["ringed"]): one not in along makes RingFailed for all of them. A face that gmsh cannot make transfinite
    makes RingFailed for all of ringed too, when there are any (a ring's piece may be that face): the pass without them
    gives the error if it was not theirs. Returns gmsh's log of the meshing."""
    along, ringed = along or {}, ringed or {}
    gmsh.logger.start()
    try:
        try:
            gmsh.model.mesh.generate(dim)
        except Exception as exc:
            field = gmsh.model.mesh.field
            layers = [f for f in field.list() if field.getType(f) == "BoundaryLayer"]  # apply_quad_layers'
            if along and (layers or set(along) & set(ringed)):
                raise AlongFailed(along) from exc
            rest = {m: name for m, name in ringed.items() if m not in along}
            if rest:
                raise RingFailed(rest, unnamed=True) from exc
            if not layers:
                raise
            for f in layers:
                field.remove(f)
            gmsh.model.mesh.clear()
            _note("Skin Layer: gmsh could not make the quad layers; graded triangles instead")
            gmsh.model.mesh.generate(dim)
        log = gmsh.logger.get()
    finally:
        gmsh.logger.stop()
    failed = [m for m in log if "cannot be meshed using the transfinite" in m]
    if failed and ringed:
        raise RingFailed(ringed, unnamed=True)
    if failed:
        raise JobError(failed[0].split(":", 1)[-1].strip() + "; it would not be structured")
    return log


def generate(job, dim):
    """Apply the user's mesh settings and mesh the current model to dimension dim (mesh_with_fallback). With swept
    bodies (job["swept_tags"], meshsweep.apply_swept) or prism layers (job["layer_tags"], meshlayers.apply_layers)
    their hand-made mesh goes in first, see _mesh_swept. The bodies given the size along the surface are checked last
    (check_along). A quad-layer ring that did not fit (job["ring_misfit"], apply_rings') is not meshed: RingFailed,
    already noted."""
    if job.get("ring_misfit"):
        raise RingFailed(job["ring_misfit"], noted=True)
    for name, value in job.get("options", {}).items():  # the user's mesh settings
        gmsh.option.setNumber(name, value)
    gmsh.option.setNumber("Mesh.ElementOrder", 1)  # set last: the settings may not change it
    gmsh.option.setNumber("Mesh.Optimize", 1)
    if job.get("swept_tags") or job.get("layer_tags"):
        _mesh_swept(job, dim)
    else:
        mesh_with_fallback(dim, job.get("along"), {m: r["name"] for m, r in job.get("ringed", {}).items()})
    check_along(job, dim)


class AlongFailed(Exception):
    """MAT_IDs given the size along the surface (job["along"]) got no clean layers: run (and meshgroups._mesh_retried)
    mesh the job again from the start with them in job["along_off"]. failed: {MAT_ID: skin name}; group: the
    Symmetric Group whose cell job it is (its MAT_IDs are the cell's own), set by meshgroups._generate_cell."""

    def __init__(self, failed, group=None):
        super().__init__(", ".join(f"MAT_ID {m}" for m in failed))
        self.failed = dict(failed)
        self.group = group


def along_note(name, m):
    """The note of a MAT_ID meshed again without the size along the surface (AlongFailed)."""
    return f"Skin Layer {name}: MAT_ID {m} got no clean layers with the size along the surface; meshed again without it"


class RingFailed(Exception):
    """MAT_IDs with a quad-layer ring (job["ringed"]) got no clean quad layers, or their ring did not fit (noted: its
    note is given already): run meshes the job again from the start with them in job["ring_off"], so they get graded
    triangles. failed: {MAT_ID: skin name}; unnamed: the failure named no body, so failed is every ring there was (one
    note for all, ring_unnamed_note, not one per MAT_ID); group: the Symmetric Group whose cell job it is (its MAT_IDs
    are the cell's own; meshgroups._mesh_retried keeps them in job["ring_off"] per group), None in an ordinary job."""

    def __init__(self, failed, noted=False, group=None, unnamed=False):
        super().__init__(", ".join(f"MAT_ID {m}" for m in failed))
        self.failed = dict(failed)
        self.noted = noted
        self.group = group
        self.unnamed = unnamed


def ring_note(name, m):
    """The note of a MAT_ID meshed again without its quad-layer ring (RingFailed)."""
    return f"Skin Layer {name}: MAT_ID {m} got no clean quad layers at its corners; meshed again with graded triangles"


def ring_unnamed_note(n, group=None):
    """The one note of n MAT_IDs meshed again without their quad-layer rings after a failure that named no body
    (RingFailed's unnamed); group: the Symmetric Group whose cell they are in, None in an ordinary job."""
    bodies = "the body" if n == 1 else f"all {n} bodies"
    where = f" in the cell of group {group}" if group else ""
    return (
        f"Skin Layer: the meshing failed without naming a body, so the quad layers at the corners of {bodies} with"
        f" them{where} were turned off; meshed again with graded triangles"
    )


def ring_notes(failed, new):
    """Give the notes of a RingFailed whose MAT_IDs new ({MAT_ID: skin name}) are turned off now: none when noted
    already, one for all of them when the failure named no body, else one per MAT_ID."""
    if failed.noted:
        return
    if failed.unnamed:
        _note(ring_unnamed_note(len(new), failed.group))
        return
    for m, name in new.items():
        _note(ring_note(name, m))


def ring_again(name, m):
    """The error of a MAT_ID that fails again once its quad-layer ring is off (RingFailed)."""
    return (
        f"Skin Layer {name}: MAT_ID {m} failed again after its quad layers were turned off; a limit of the tool, not of"
        " the drawing"
    )


QUAD = 3  # gmsh's element type of the 4-node quadrangle


def _worst(dim, tags):
    """The lowest minSICN of the elements of the entities tags of dimension dim; inf when they have none."""
    worst = math.inf
    for t in tags:
        for etags in gmsh.model.mesh.getElements(dim, t)[1]:
            if len(etags):
                worst = min(worst, min(gmsh.model.mesh.getElementQualities(list(etags), "minSICN")))
    return worst


def check_along(job, dim):
    """After meshing: every MAT_ID of job["along"] ({MAT_ID: skin name}, the build's, with its entities in
    job["along_tags"]) has its layers and no inverted element (minSICN at or below 0) in any of its entities; else
    AlongFailed with every MAT_ID that fails. 2D: each of its faces that its layer curves reach (job["along_quads"],
    layer_faces) holds quads. 3D: each of its volumes (meshlayers.layer_candidates') got prism layers
    (job["layer_done"], filled by meshlayers' add: not a volume that fell back to graded tetrahedra, or that
    apply_layers or meshgroups._layer_seams left out). Then every MAT_ID with a quad-layer ring (job["ringed"],
    apply_rings') that is not in job["along"]: each of its pieces holds only quads and none of its faces an inverted
    element; else RingFailed with every one that fails. When all pass, the build's faceting notes (job["along_notes"],
    facet_notes) are given."""
    failed = {}
    done = set(job.get("layer_done", []))
    along = job.get("along", {})
    for m, name in along.items():
        tags = job.get("along_tags", {}).get(m, [])
        if dim == 2:
            layers = all(QUAD in gmsh.model.mesh.getElements(2, t)[0] for t in job.get("along_quads", {}).get(m, tags))
        else:
            layers = done.issuperset(tags)
        if not layers or _worst(dim, tags) <= 0:
            failed[m] = name
    if failed:
        raise AlongFailed(failed)
    for m, ring in job.get("ringed", {}).items():
        if m in along:
            continue
        quads = all(list(gmsh.model.mesh.getElements(2, t)[0]) == [QUAD] for t in ring["pieces"])
        if not quads or _worst(2, ring["pieces"] + ring["core"]) <= 0:
            failed[m] = ring["name"]
    if failed:
        raise RingFailed(failed)
    for text in job.get("along_notes", []):
        _note(text)


def along_again(name, m):
    """The error of a MAT_ID whose size along the surface fails again once it is off (AlongFailed)."""
    return (
        f"Skin Layer {name}: MAT_ID {m} failed the size along the surface again after it was turned off; a limit of"
        " the tool, not of the drawing"
    )


def _mesh_swept(job, dim):
    """Mesh around the swept bodies (spike 7.1): gmsh meshes only the empty, visible entities, so the swept volumes
    and their faces, curves and points are hidden and get their mesh one dimension at a time (generate(n) meshes the
    lower dimensions again, wiping what was added there). Each swept volume is marked transfinite, which makes
    Delaunay leave it empty; Delaunay (Algorithm3D 1) is the algorithm that puts pyramids on the quad faces. A layered
    volume (job["layer_hidden"]: it and its cut faces) is hidden without its curves and real faces, which gmsh meshes;
    its add(3) fills it, or shows it again for gmsh to mesh."""
    if job.get("options", {}).get("Mesh.Algorithm3D", 1) != 1:
        if job.get("swept_tags"):
            _note("Swept Body: the 3D algorithm is set to Delaunay so the air can meet the swept bodies' quad faces")
        else:
            _note("Skin Layer: the 3D algorithm is set to Delaunay so the mesh can meet the parallel layers")
    for name, value in (
        ("Mesh.Algorithm3D", 1),
        # the apex pushed out: the best transition quality in the spike; 0 when run meshes again (PyramidsFailed)
        ("Mesh.OptimizePyramids", job.get("optimize_pyramids", -0.6)),
        ("Mesh.MeshOnlyEmpty", 1),
        ("Mesh.MeshOnlyVisible", 1),
        ("Mesh.Renumber", 0),  # the added nodes keep their tags; renumbered at the end
    ):
        gmsh.option.setNumber(name, value)
    swept = [(3, t) for t in job.get("swept_tags", [])]
    hidden = job.get("layer_hidden", [])
    for _, t in swept:
        gmsh.model.mesh.setTransfiniteVolume(t)
    gmsh.model.setVisibility(swept, 0, recursive=True)
    gmsh.model.setVisibility(hidden, 0)
    try:
        log = _swept_stages(job, dim)
        if dim == 3:
            _check_filled(swept, log, job.get("swept_group"), layers_only(job))
    finally:
        gmsh.model.setVisibility(swept, 1, recursive=True)
        gmsh.model.setVisibility(hidden, 1)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 0)
        gmsh.option.setNumber("Mesh.MeshOnlyEmpty", 0)
    gmsh.model.mesh.renumberNodes()
    gmsh.model.mesh.renumberElements()


class AirFailed(JobError):
    """gmsh failed to mesh the air around the swept bodies. Its result differs from run to run, so run meshes the job
    once more from the start before it gives up."""


class PyramidsFailed(Exception):
    """gmsh failed to make the 3D mesh around the swept bodies with the pyramids' apex pushed out: run meshes the job
    again from the start without that (meshing again in the same model leaves the volumes empty)."""


def layers_only(job):
    """True for a built job whose hand-made mesh is prism layers alone, no swept body: its texts say so."""
    return bool(job.get("layer_tags")) and not job.get("swept_tags")


def _swept_stages(job, dim):
    """Add the swept mesh one dimension at a time and mesh the rest after each. Returns gmsh's log of the 3D mesh.
    job["swept_periodic"], when given, is called once the swept points and curves are in, before gmsh meshes the
    curves: gmsh finds no periodic counterpart for nodes added after a setPeriodic (meshgroups.mesh_cell).
    job["swept_group"]: the group whose cell model this is (no air in it, so the advice is the sizes)."""
    log = []
    group = job.get("swept_group")
    for d in range(dim + 1):
        for add in job["swept_add"]:
            add(d)
        if d == 1 and job.get("swept_periodic"):
            job["swept_periodic"]()
        if d == 3:
            try:
                log = mesh_with_fallback(3)
            except JobError:
                raise
            except Exception as exc:
                if gmsh.option.getNumber("Mesh.OptimizePyramids"):
                    raise PyramidsFailed(str(exc)) from exc
                cell, around, advice = _around(layers_only(job))
                if group is not None:
                    raise AirFailed(f"group {group}: gmsh could not mesh around the {cell} ({exc}); {advice}")
                raise AirFailed(
                    f"gmsh could not mesh around the {around} ({exc}); give the air more room or use a finer size there"
                ) from exc
        elif d:  # points and curves go in together
            mesh_with_fallback(d)
    return log


CELL_ADVICE = "make the cell objects' Mesh Size or the Swept Body's Path Size and Section Size smaller"


def _around(layers):
    """(the cell, the bodies, the advice in a cell model) of a failure around the hand-made mesh: in the prism layers'
    words when layers (layers_only), else the swept bodies'."""
    if layers:
        return "layered cell", "parallel layers", "make the cell objects' Mesh Size smaller"
    return "swept cell", "swept bodies", CELL_ADVICE


def _check_filled(swept, log, cell_group=None, layers=False):
    """gmsh may log an error and leave a volume empty without raising (too little room beside a swept body): a volume
    of a 3D physical group without elements is an error. cell_group: the group whose cell model this is, or None;
    layers: the hand-made mesh is prism layers alone (layers_only)."""
    for _, group in gmsh.model.getPhysicalGroups(3):
        for t in gmsh.model.getEntitiesForPhysicalGroup(3, group):
            if (3, t) not in swept and not sum(len(e) for e in gmsh.model.mesh.getElements(3, t)[1]):
                errors = [m.split(":", 1)[-1].strip() for m in log if m.startswith("Error")]
                why = f" ({errors[-1]})" if errors else ""
                name = gmsh.model.getPhysicalName(3, group)
                cell, around, advice = _around(layers)
                if cell_group is not None:
                    raise AirFailed(
                        f"group {cell_group}: gmsh could not mesh {name} (MAT_ID {group}) around the {cell}{why};"
                        f" {advice}"
                    )
                raise AirFailed(
                    f"gmsh could not mesh {name} (MAT_ID {group}) around the {around}{why}; give the air more room"
                    " or use a finer size there"
                )


def publish(outputs):
    """Move each finished (path, target) over its target: only a finished mesh replaces the solver's file."""
    for path, target in outputs:
        try:
            os.replace(path, target)
        except PermissionError:
            raise JobError(f"Could not replace {target}: it is read-only or open in another program.") from None


def retry_note(kind, layers):
    """The note of a retry after PyramidsFailed (kind "pyramids") or AirFailed ("air"): in the prism layers' words when
    layers (the hand-made mesh is prism layers alone), else the swept bodies'."""
    who, what = ("Skin Layer", "parallel layers") if layers else ("Swept Body", "swept bodies")
    if kind == "pyramids":
        return f"{who}: gmsh could not optimise the pyramids on the {what}' quad faces; meshed without"
    return f"{who}: gmsh could not mesh the air around the {what}; meshing once more from the start"


def write_view_mesh(folder):
    """mesh.vtk in folder: the mesh FreeCAD loads to show it, as binary VTK (a tenth of the time of UNV to write, and
    to read in FreeCAD). The .msh files stay ASCII."""
    gmsh.option.setNumber("Mesh.Binary", 1)
    try:
        gmsh.write(os.path.join(folder, "mesh.vtk"))
    finally:
        gmsh.option.setNumber("Mesh.Binary", 0)


def run(job_path, build, dim):
    """Read the job, call build(job, folder) on a fresh model, mesh to dimension dim, write mesh.vtk and
    replace job["mesh_file"] with the finished .msh. Returns the job.

    build may return split = {"fixed": groups, "moving": groups} (see write_split): the fixed side then goes to
    job["mesh_file"] and the moving side to job["rotor_file"]."""
    folder = os.path.dirname(os.path.abspath(job_path))
    with open(job_path, encoding="utf-8") as fh:
        job = json.load(fh)
    msh = os.path.join(folder, "mesh.msh")
    outputs = [(msh, job["mesh_file"])]
    _noted.clear()
    # no Air Region: nothing surrounds the bodies, so their faces on the edge of the model are their surface
    job["bare"] = not job.get("air")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 1)
        gmsh.model.add(job["model_name"])
        split = build(job, folder)
        retried = False
        # every later pass keeps "along_off": the MAT_IDs whose size along the surface failed, and "ring_off": those
        # whose quad-layer ring failed
        kept = {}
        # at most once more without the pyramids pushed out and once more after a failed air mesh; and once more for
        # each failure of the size along the surface or of a ring, not counted: a MAT_ID in along_off (ring_off)
        # cannot fail that way again (if one does, the job fails)
        while True:
            try:
                generate(job, dim)
                break
            except PyramidsFailed:  # it fails the same way around gmsh's own Transfinite Body, depending on OCC's faces
                _note(retry_note("pyramids", layers_only(job)))
                extra = {"optimize_pyramids": 0}
            except AirFailed:  # only around swept bodies; its advice is for the final failure
                if retried:
                    raise
                retried = True
                _note(retry_note("air", layers_only(job)))
                extra = {k: job[k] for k in ("optimize_pyramids",) if k in job}
            except AlongFailed as failed:
                off = kept.setdefault("along_off", [])
                new = {int(m): name for m, name in failed.failed.items() if int(m) not in off}
                if not new:  # nothing more to turn off: meshing again would fail the same way
                    m, name = next(iter(failed.failed.items()))
                    raise JobError(along_again(name, m)) from failed
                for m, name in new.items():
                    _note(along_note(name, m))
                off += list(new)
                extra = {k: job[k] for k in ("optimize_pyramids",) if k in job}
            except RingFailed as failed:
                off = kept.setdefault("ring_off", [])
                new = {int(m): name for m, name in failed.failed.items() if int(m) not in off}
                if not new:  # its ring is off already: meshing again would fail the same way
                    m, name = next(iter(failed.failed.items()))
                    raise JobError(ring_again(name, m)) from failed
                ring_notes(failed, new)
                off += list(new)
                extra = {k: job[k] for k in ("optimize_pyramids",) if k in job}
            gmsh.finalize()  # a fresh gmsh: meshing again after the failure leaves the volumes empty
            gmsh.initialize()
            gmsh.option.setNumber("General.Terminal", 1)
            with open(job_path, encoding="utf-8") as fh:
                job = json.load(fh) | kept | extra
            job["bare"] = not job.get("air")  # as on the first pass
            gmsh.model.add(job["model_name"])
            split = build(job, folder)
        gmsh.option.setNumber("Mesh.MshFileVersion", MSH_VERSION)
        gmsh.option.setNumber("Mesh.Binary", 0)
        if split:
            outputs.append((os.path.join(folder, "rotor.msh"), job["rotor_file"]))
            for side, (path, _) in zip(("fixed", "moving"), outputs):
                write_split(split[side], path)
        else:
            gmsh.write(msh)
        write_view_mesh(folder)
    finally:
        gmsh.finalize()
    publish(outputs)
    return job


def check(job_path, build):
    """The geometry checks of a run without meshing: build(job, folder) on a fresh model, nothing written."""
    folder = os.path.dirname(os.path.abspath(job_path))
    with open(job_path, encoding="utf-8") as fh:
        job = json.load(fh)
    _noted.clear()
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(job["model_name"])
        build(job, folder)
    finally:
        gmsh.finalize()
    print("CHECK OK")


def main(argv, script, run_job, build=None, check_job=None):
    """argv: [script, job.json] meshes; [script, job.json, "--check"] only checks (needs build), with
    check_job(job_path, build) when given, else check."""
    for stream in (sys.stdout, sys.stderr):  # the runner reads UTF-8, whatever the console code page
        stream.reconfigure(encoding="utf-8", errors="replace")
    checking = len(argv) == 3 and argv[2] == "--check" and build is not None
    if len(argv) != 2 and not checking:
        print(f"ERROR: usage: {script} <job.json> [--check]", file=sys.stderr)
        return 1
    try:
        if checking:
            (check_job or check)(argv[1], build)
        else:
            run_job(argv[1])
    except Exception as exc:  # anything -> one clean ERROR line for the runner
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0
