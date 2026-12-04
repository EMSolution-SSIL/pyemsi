r"""The refinement catalogue (spec 9): each row of rows.CASES is built as a Study, its set-up saved, meshed with
its Refine Near, Air Grading, Skin Layer and Swept Body items ("new") and again with them deleted ("today"), and its pictures drawn.
An SW row's today copy deletes its Swept Body items and the grid items on their section faces, and puts a Skin Layer
on a section face back on the whole body with Prism layers off, so it keeps the graded Skin Layer the sweep replaces.
An SS row's today copy deletes the items that pick on the section (for a closed ring, its whole-body Skin Layer) and
keeps the Swept Body.
A PL row's today copy keeps its Skin Layers with Prism layers off.
An SA row's today copy keeps every item and sets each Skin Layer's size along the surface (SurfaceSize) to 0.
An SC row's today copy keeps every item and unticks Quad layers on each Skin Layer: the graded triangles a body with
corners got before the quad layers at corners.

Run: pixi run -e addon python experiments/refinement_catalogue/build_catalogue.py [--only ID ...]
Output: experiments/refinement_catalogue/<id>/<id>.FCStd, the set-up Study (git-ignored; rebuild it with this script),
and C:\Users\hamed\Desktop\delme\refinement_studies\<id>\new\ and ...\today\ (the Study and its mesh files, new.png and
today.png), results.json and catalogue.html (make_page.py). With --only the other rows of results.json are kept.
Exit code 1 when a row does not match its expectation."""

import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import rows  # noqa: E402 - sets up FreeCAD and the add-on paths
from rows import App  # noqa: E402

from emsolution import jobwriter, objects, validation  # noqa: E402
from tests.freecad_addon import symcases  # noqa: E402

import make_page  # noqa: E402
import render  # noqa: E402

OUT = r"C:\Users\hamed\Desktop\delme\refinement_studies"
RESULTS = os.path.join(OUT, "results.json")


def part_counts(msh_files):
    """{part: elements} of the highest dimension's physical groups of the mesh files, summed."""
    import gmsh

    out = {}
    for msh in msh_files:
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(msh)
            dim = max(d for d, _ in gmsh.model.getPhysicalGroups())
            for d, tag in gmsh.model.getPhysicalGroups(dim):
                name = gmsh.model.getPhysicalName(d, tag) or str(tag)
                n = sum(
                    len(t)
                    for ent in gmsh.model.getEntitiesForPhysicalGroup(d, tag)
                    for t in gmsh.model.mesh.getElements(d, ent)[1]
                )
                out[name] = out.get(name, 0) + n
        finally:
            gmsh.finalize()
    return out


def mesh_into(study, folder, name, picture):
    """Save the Study in folder, validate and mesh it, draw its picture. Returns (verdict, record)."""
    path = os.path.join(folder, name + ".FCStd")
    os.makedirs(folder, exist_ok=True)
    study.Document.saveAs(path)
    start = time.time()
    errors = validation.errors(validation.validate(study))
    if errors:
        return " | ".join(p.text for p in errors), {"seconds": round(time.time() - start, 1), "study": path}
    r = symcases.mesh_and_read(study)
    if not r.ok:
        return r.refused, {"seconds": round(r.seconds, 1), "study": path}
    msh = [jobwriter.mesh_file(study)]
    if study.Movement == "Sliding motion":
        msh.append(jobwriter.rotor_file(study))
    png = os.path.join(folder, os.path.basename(folder) + ".png")
    dim = 2 if study.Dimension == "2D" else 3
    hints = {k: picture[k] for k in ("clip", "at", "zoom") if k in picture}
    if os.path.exists(png):
        os.remove(png)
    render.picture(msh, png, dim, **hints)
    record = {"elements": part_counts(msh), "seconds": round(r.seconds, 1), "study": path, "msh": msh, "png": png}
    if "across" in picture:  # a second cut of the same mesh, e.g. across a swept conductor
        across = os.path.join(folder, os.path.basename(folder) + "_across.png")
        if os.path.exists(across):
            os.remove(across)
        render.picture(msh, across, dim, **picture["across"])
        record["png_across"] = across
    record["inverted"] = r.inverted
    return "meshes", record


def run(row):
    name, title, build, expected, picture = row
    out = {"id": name, "title": title, "expected": expected, "verdict": "", "match": False, "new": {}, "today": {}}
    study = None
    try:
        study = build()
        symcases.finish(study, os.path.join(OUT, name, "new", name + ".FCStd"))
        setup = os.path.join(HERE, name, name + ".FCStd")
        os.makedirs(os.path.dirname(setup), exist_ok=True)
        study.Document.saveCopy(setup)
        verdict, out["new"] = mesh_into(study, os.path.join(OUT, name, "new"), name, picture)
        out["verdict"] = verdict
        if verdict == "meshes":
            items = objects.refine_items(study) + objects.air_gradings(study) + objects.skin_layers(study)
            if name[:3] in ("SW-", "SS-"):
                section = list({i.Name: i for i, *_ in validation.section_items(study)}.values())
            if name.startswith("SW-"):  # today for a swept body: the graded Skin Layer (or the plain mesh) it replaces
                skins = {s.Name for s in objects.skin_layers(study)}
                items = [i for i in section if i.Name not in skins]  # a grid asked on the section goes with it
                for s in objects.skin_layers(study):  # one on the section face is back on the whole body, graded
                    s.References = list({b.Name: (b, "") for b, _ in objects.item_refs(s)}.values())
                    s.QuadLayers = False
            swept = objects.swept_bodies(study)
            if name.startswith("SS-"):  # today for section items: the Swept Body alone, its section without items
                rings = {n for n, xs in validation.swept_sections(study).items() if any(x.start is None for x in xs)}
                ring_skins = [
                    s for s in objects.skin_layers(study) if any(b.Name in rings for b, _ in objects.item_refs(s))
                ]
                items = section + ring_skins  # a closed ring's whole-body Skin Layer is its section's
                swept = []
            if name[:3] in ("PL-", "SC-"):  # today for prism layers and quad layers at corners: the same items, graded
                items = []
                for skin in objects.skin_layers(study):
                    skin.QuadLayers = False
            if name.startswith("SA-"):  # today for the size along the surface: the same items, the size 0
                items, swept = [], []
                for skin in objects.skin_layers(study):
                    skin.SurfaceSize = 0
            for item in items + swept:
                study.Document.removeObject(item.Name)
            study.Document.recompute()
            today, out["today"] = mesh_into(study, os.path.join(OUT, name, "today"), name, picture)
            if today != "meshes":
                out["verdict"] = f"meshes, but today's copy did not: {today}"
        out["match"] = out["verdict"] == "meshes" if expected == "meshes" else expected in out["verdict"]
        out["files"] = {"setup": setup, "new": out["new"].get("study"), "today": out["today"].get("study")}
        after = rows.AFTER.get(name)
        if after is not None and out["verdict"] == "meshes":
            passed, text = after(os.path.join(OUT, name))
            out["check"] = {"passed": passed, "text": text}
            out["match"] = out["match"] and passed
    except Exception as err:  # a row that cannot be built is a row, not the end of the catalogue
        traceback.print_exc()
        out["verdict"] = f"{type(err).__name__}: {err}"
        out["match"] = expected != "meshes" and expected in out["verdict"]
    finally:
        if study is not None:
            App.closeDocument(study.Document.Name)
    return out


def main(argv):
    only = argv[argv.index("--only") + 1 :] if "--only" in argv else []
    unknown = [n for n in only if n not in {r[0] for r in rows.CASES}]
    if unknown:
        print(f"No such row: {', '.join(unknown)}")
        return 1
    old = {}
    if only and os.path.exists(RESULTS):
        with open(RESULTS, encoding="utf-8") as fh:
            old = {r["id"]: r for r in json.load(fh)}
    results = []
    for row in rows.CASES:
        if only and row[0] not in only:
            if row[0] in old:
                results.append(old[row[0]])
            continue
        r = run(row)
        results.append(r)
        count = lambda side: sum(r[side].get("elements", {}).values())  # noqa: E731 - a one-line helper
        print(
            f"{r['id']:7s} {'matches' if r['match'] else 'DOES NOT MATCH':14s} {r['verdict'][:90]} | today "
            f"{count('today')} new {count('new')} | {r['new'].get('seconds', 0)} s",
            flush=True,
        )
    os.makedirs(OUT, exist_ok=True)
    with open(RESULTS, "w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=1, ensure_ascii=False)
    print("page:", make_page.write(RESULTS))
    bad = [r["id"] for r in results if not r["match"]]
    print(f"\n{len(results) - len(bad)} of {len(results)} match" + (f"; not matching: {', '.join(bad)}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
