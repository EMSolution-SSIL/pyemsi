# Swept section mesh, Stage 2: section items on the start face Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In a 3D Study the mesh items (Mesh Size, Refine Near, Transfinite Edges, Transfinite Body with Corners, Recombine, Skin Layer) can pick the start face of a swept body, or its edges and vertices, and then shape the section mesh that is swept.

**Architecture:** A GUI-free helper names each swept solid's start and end face and classifies a pick as section, end or other. Validate, the job writer and the panels all use it. The job writer puts section picks into an optional `"section"` block of each swept solid, using the 2D job's keys. `meshsweep.section_mesh` meshes a section that has such a block by fragmenting the profile with the pick files and calling the `meshcommon` functions a 2D job calls; a section without one takes today's code path untouched.

**Tech Stack:** Python 3.11, FreeCAD 1.1 (Part), gmsh 4.15.2, numpy, pytest, pixi.

**Spec:** `docs/superpowers/specs/2026-11-25-swept-section-mesh-design.md` (amended 2026-11-26): goal G1, section 4 (all of it), section 8 (Section items), section 10 Stage 2. Closed bodies (section 5) are Stage 3: in this stage a closed sweep has no section to pick.

## Global Constraints

- **Branch:** continue on `freecad/swept-section` (Stage 1 is on it, not merged). If Stage 1 has been merged into `main` by the time this starts, work on `freecad/swept-section-items` off `main` instead.
- **Environment:** pixi only. Tests: `pixi run -e addon pytest tests/freecad_addon/<file> -q -p no:cacheprovider`; the whole add-on suite: `pixi run -e addon test-addon`.
- **Module rules (AGENTS.md):** `meshsweep.py`, `meshcommon.py`, `mesher2d.py` never import FreeCAD and import their siblings by plain module name. `sweeps.py`, `validation.py`, `jobwriter.py`, `objects.py` stay GUI-free. GUI code only in `taskpanels.py`.
- **Formatting:** Ruff, line length 120. `pixi run format`, then revert its change to `freecad_addon/emsolution/highlight.py` if it made one. Never sort or reorder imports. `pixi run lint` must pass.
- **Unchanged mesh (spec anti-goal):** a swept solid without a `"section"` block goes through exactly today's code in `section_mesh`; every existing test in `tests/freecad_addon` passes without being edited, except the tests that pin a behaviour this plan changes on purpose, which each task names.
- **No silent no-op (spec anti-goal):** every item that picks on a swept body acts on the section or gets a Validate message.
- **Picks never choose the sweep (spec 4.1):** the section is the start face the recogniser gives for the Swept Body's Start face (or its own choice when that is empty). Nothing in this stage changes which face that is.
- **Message texts** below are exact. `<Item>` is the item kind as Validate names it today (`Mesh Size`, `Refine Near`, `Transfinite Edges`, `Transfinite Body`, `Recombine`, `Skin Layer`), `<body>` is `objects.display_name(body)` where today's message of that check uses it, else `body.Label`.
- **GUI:** Task 6 changes panels, so it runs the smoke test: from PowerShell (not Git Bash), `pixi run -e addon freecad tests\freecad_addon\gui_smoke.py` with a timeout, then the last line of `%TEMP%\ems_gui_smoke.txt` must be `PASS`.

## Rulings on what the spec leaves open

These are the plan's calls; each is flagged to the user in the hand-over.

1. **Four straight sides keep their grid.** The spec says a section with no items keeps today's automatic choice, and that with items the precedence is structured, free with a skin, free. It does not say what a four-straight-sided section does when its only items are a Skin Layer, a Recombine or Transfinite Edges. Ruling: it stays the automatic grid (those items are honoured by the grid: the skin grades it, Transfinite Edges set its counts). Only a Mesh Size or Refine Near section pick makes it a free mesh, as on a 2D face; the mesher then prints `NOTE: Swept Body <name>: the section has a Mesh Size or Refine Near inside it; a free mesh, not a grid. Add a Transfinite Body on the section for a grid.`
2. **Today's 3D face-pick error stays for other faces.** `validation._links` refuses a Face pick of a Transfinite Body or Recombine in a 3D Study (`pick whole solids in a 3D Study`). A section pick is exempt; any other face keeps that error.
3. **Section picks of a body with several solids** belong to the solid whose start face they are on.

Changed during execution (2026-11-26; the spec's sections 4.1 and 11 hold the final wording): ruling 1 does not
apply to a Mesh Size on the section face itself, which keeps the grid at that size; end-face picks of Mesh Size,
Refine Near and Transfinite Edges are warnings, not errors; section picks an item cannot use are Validate errors.

Changed by the user after trying it (2026-11-26): ruling 1 is withdrawn. A section with any section item is meshed as
a 2D face is (free unless a Transfinite Body picks it), also on four straight sides; `meshsweep._grid` and its note
are gone, and the tests named `..._is_the_same_grid`, `test_the_seam_between_grid_and_free` and
`..._keeps_the_grid` in the tables below are now `test_block_with_only_a_skin_is_free`,
`test_a_four_sided_section_with_items_is_free` and `test_mesh_size_on_the_face_of_a_four_sided_section`.

## Review Focus

Each line is pinned by a test in the task named.

1. A body of two solids (a compound of two bars) with a pick on the second bar's start face: the block is written on the second solid only. Task 1 and Task 3.
2. A sweep that is exported rebuilt (a helix pipe made without Frenet mode, `Sweep.rebuild`): its section picks reach the job mapped onto the rebuilt solid. Task 3.
3. The user changes the Start face after picking: the old picks are now on the end face and get the end-face error, not silence. Task 2.
4. A pick file that splits a profile curve (a Mesh Size on half of an edge): the skin still lands on both halves, and only on real curves. Task 4.
5. A Refine Near whose LimitTo does not hold the swept body: it is not written to the section block and Validate says why. Task 2 and Task 3.

---

### Task 1: Name the section and classify picks

**Files:**
- Modify: `freecad_addon/emsolution/sweeps.py`
- Modify: `freecad_addon/emsolution/validation.py`
- Test: `tests/freecad_addon/test_sweeps.py`, `tests/freecad_addon/test_study.py`

**Interfaces:**
- Produces in `sweeps.py`:
  - `section_names(shape, found) -> list[tuple[str | None, str | None]]`: for each `Sweep` of `found` (the list `recognise_body(shape, ...)` returned, one per `shape.Solids`), the names in `shape` (`"FaceN"`) of that solid's start and end face; `(None, None)` for a closed sweep. `Sweep.profile` and `Sweep.end` index the solid's own faces, so the names are found with `isSame` against `shape.Faces`.
  - `on_face(shape, face_name, sub) -> bool`: True when `sub` (a `FaceN`, `EdgeN` or `VertexN` of `shape`) is that face, or an edge or vertex of it.
- Produces in `validation.py`:
  - `SectionOf = namedtuple("SectionOf", "item solid start end")`: `item` the Swept Body, `solid` the index in the body's solids, `start` and `end` face names or None.
  - `swept_sections(study, found=None) -> dict[str, list[SectionOf]]`: by body Name, for every body a Swept Body recognises (whole-body pick, first item that has it, as `jobwriter.recognised_sweeps`). `found`: `{body Name: [Sweep]}` when the caller has recognised already (the job writer), else recognition runs as in `_swept_bodies`. Names are those of the shape References use (`jobwriter.meshed_shape(body)`).
  - `section_pick(sections, body, sub) -> tuple[str, int] | None`: `("section", k)` when `sub` is solid k's start face or an edge or vertex of it; `("end", k)` when it is on the end face and not on the start face; else None. `sub == ""` is None.

- [ ] **Step 1: Write the failing tests**

In `test_sweeps.py` (a 10 x 4 x 100 box along z; find the names by geometry, not by number):

```python
def test_section_names_of_a_bar(self):
    bar = Part.makeBox(10, 4, 100)
    found = sweeps.recognise_body(bar, [face_at(bar, z=0)])
    ((start, end),) = sweeps.section_names(bar, found)
    self.assertEqual((start, end), (face_at(bar, z=0), face_at(bar, z=100)))

def test_section_names_of_two_bars(self):
    two = Part.makeCompound([Part.makeBox(10, 4, 100), Part.makeBox(10, 4, 100, App.Vector(20, 0, 0))])
    names = sweeps.section_names(two, sweeps.recognise_body(two))
    self.assertEqual(len(names), 2)
    self.assertGreater(two.getElement(names[1][0]).CenterOfMass.x, 15)  # the second solid's own face

def test_section_names_of_a_ring_are_none(self):
    ring = Part.makeTorus(20, 3)
    self.assertEqual(sweeps.section_names(ring, sweeps.recognise_body(ring)), [(None, None)])

def test_on_face(self):
    bar = Part.makeBox(10, 4, 100)
    start = face_at(bar, z=0)
    self.assertTrue(sweeps.on_face(bar, start, start))
    self.assertTrue(sweeps.on_face(bar, start, edge_at(bar, z=0, y=0)))
    self.assertTrue(sweeps.on_face(bar, start, vertex_at(bar, 0, 0, 0)))
    self.assertFalse(sweeps.on_face(bar, start, edge_at(bar, z=100, y=0)))
    self.assertFalse(sweeps.on_face(bar, start, face_at(bar, y=0)))
```

`face_at`, `edge_at`, `vertex_at` are small test helpers returning the sub-element name at those coordinates.

In `test_study.py` (`StudyTest`, a swept bar from `self.swept_job()` with its Start face set to the face at z = 0):

```python
def test_section_pick_classifies(self):
    bar, item = self.swept_job()
    sections = validation.swept_sections(self.study)
    (s,) = sections[bar.Name]
    self.assertEqual((s.item.Name, s.solid), (item.Name, 0))
    self.assertEqual(validation.section_pick(sections, bar, s.start), ("section", 0))
    self.assertEqual(validation.section_pick(sections, bar, s.end), ("end", 0))
    self.assertIsNone(validation.section_pick(sections, bar, ""))
    side = next(f"Face{k}" for k in range(1, 7) if f"Face{k}" not in (s.start, s.end))
    self.assertIsNone(validation.section_pick(sections, bar, side))

def test_a_body_that_is_not_swept_has_no_section(self):
    a = self.box("A")
    self.assertEqual(validation.swept_sections(self.study), {})
```

- [ ] **Step 2: Run to see them fail** (`AttributeError: module ... has no attribute 'section_names'`).
- [ ] **Step 3: Implement the five names above.** An edge shared by the start face and a side face is a section pick. An edge or vertex on both the start and the end face cannot exist on a valid sweep; do not special-case it.
- [ ] **Step 4: Run** `pixi run -e addon pytest tests/freecad_addon/test_sweeps.py tests/freecad_addon/test_study.py -q -p no:cacheprovider`. Expected: all pass.
- [ ] **Step 5: Lint and commit** (`FreeCAD add-on: name a swept body's section and classify picks on it`).

---

### Task 2: Validate knows section picks

**Files:**
- Modify: `freecad_addon/emsolution/validation.py` (`_links`, `_swept_win`, `_swept_bodies`, `_skin_layers`, `_transfinite`)
- Test: `tests/freecad_addon/test_study.py`

**Interfaces:**
- Consumes: `swept_sections`, `section_pick` (Task 1).
- Produces: `validation.section_items(study, sections=None) -> list[tuple[item, body, int, list[str]]]`: every item with section picks, as (item, body, solid index, the subs on that solid's section). Task 3 and Task 7 use it.

Rules to implement, each with a test named after it (texts exact; `B` is the bar's label, `S` and `E` its start and end face names, `W` the Swept Body's label, `L` the item's label):

| Pick on a swept body | Result |
|---|---|
| Transfinite Body, Recombine or Skin Layer on `S` | no error. Before: `pick whole solids in a 3D Study` / `pick whole conductors` |
| Any of the six items on `E`, or an edge or vertex of it | error `<Item> L: B.E is the end of the sweep; its section is B.S. Pick that, or set E as the Start face of Swept Body W.` (for an edge or vertex pick the first part names that sub-element: `B.Edge7 is on the end of the sweep; ...`) |
| Mesh Size, Refine Near, Transfinite Edges on a section sub-element | no `is swept, and that wins` warning |
| Mesh Size, Refine Near, Transfinite Edges on anything else of the body | today's warning plus ` Pick its section (B.S) instead.` (no addition for a closed sweep) |
| Transfinite Body or Recombine on another face | today's error `pick whole solids in a 3D Study (...)` unchanged |
| Skin Layer on another face, an edge or a vertex | `Skin Layer L: pick whole conductors, or its section (B.S), not B.<sub>.` For a body that is not swept the text stays `pick whole conductors, not B.<sub>.` |
| Transfinite Body on `S` | not `a body is swept or structured, not both` (that stays for a whole-body pick) |
| Two Transfinite Bodies on `S`; one edge of `S` in two Transfinite Edges; a Corner that is not a vertex of `S` | the errors Validate gives for a 2D face today, with the 3D names |
| Transfinite Body on `S` with edges that have no Transfinite Edges | no error (spec 4.3: the add-on fills them in) |
| Refine Near on a section sub-element whose LimitTo is set and does not hold the body | warning `Refine Near L: B is not in its Limit to list; it does nothing in the section of B.` |
| Skin Layer on `S` and another Skin Layer on `S` | warning on the second, as for two Skin Layers on one body today |
| Skin Layer on `S` together with a Transfinite Body on `S`, or a Recombine | no `is structured, and that wins` / `is recombined` warning: in a section they combine (spec 4.3) |
| Skin Layer on `S`, layer deeper than half the body | today's `deeper than half` warning |

- [ ] **Step 1: Write the failing tests**, one per row, in `StudyTest`. Each builds `bar, item = self.swept_job()`, adds one item with `References = [(bar, <sub>)]` and asserts with `self.problems("error")` / `self.problems("warning")`. Two extra tests:
  - `test_start_face_changed_after_a_pick` (Review Focus 3): a Mesh Size on `S`; then `item.StartFace = [(bar, (E,))]` and recompute; `self.problems("error")` holds the end-face error naming the new end (`S`).
  - `test_existing_swept_wins_warning_gets_the_hint`: the existing test at `test_study.py` (search `is swept, and that wins`) changes its expected text by the added sentence. This is the one existing assertion this task edits.
- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement.** Compute `swept_sections` once per `validate` call and pass it down; do not recognise once per item.
- [ ] **Step 4: Run** `pixi run -e addon pytest tests/freecad_addon/test_study.py tests/freecad_addon/test_rules.py -q -p no:cacheprovider`. Expected: all pass.
- [ ] **Step 5: Lint and commit** (`FreeCAD add-on: Validate treats picks on a swept body's start face as section picks`).

---

### Task 3: The job carries the section

**Files:**
- Modify: `freecad_addon/emsolution/jobwriter.py` (`swept_entries`, `_body_job`, `refine_entries`, `skin_entries`)
- Test: `tests/freecad_addon/test_study.py`

**Interfaces:**
- Consumes: `validation.section_items`, `validation.swept_sections(study, found)`.
- Produces: `job["swept"][i]["solids"][k]["section"]`, present only when at least one item picks that solid's section:

```
"section": {
  "sizes":       [{"name", "size", "files": [...]}],
  "refine":      [{"name", "files", "whole": [], "fine", "fine_distance", "coarse", "growth", "limit_to": []}],
  "transfinite": {"structured": bool, "corner_files": [...],
                  "edges": [{"name", "nodes", "distribution", "coef", "files": [...]}]},
  "recombine":   bool,
  "skin":        {"depth", "per_depth", "layer"}        # only with a Skin Layer on the section face
}
```

  Keys with nothing in them are still written (`[]`, `false`, `{"structured": false, "corner_files": [], "edges": []}`); `"skin"` is left out when there is none. Files are relative paths written by `export_subs(folder, body, subs, prefix)` with prefixes `<prefix>ssize_<MAT_ID>_<k>`, `srefine_...`, `sedge_...`, `scorner_...`.

Where each section pick goes in the rest of the job (spec 4.4):

| Item | Section block | Rest of the 3D job |
|---|---|---|
| Mesh Size | `sizes` | stays in `job["sizes"]` as today |
| Refine Near | `refine` (not when LimitTo excludes the body) | stays in `job["refine"]` as today |
| Transfinite Edges | `transfinite.edges` | left out of `job["transfinite"]["edges"]` |
| Transfinite Body | `transfinite.structured`, `corner_files` | not in `job["transfinite"]["bodies"]` |
| Recombine | `recombine` | not in `job["recombine_faces"]`; `entry["recombine"]` stays the whole-body pick |
| Skin Layer | `skin` | not in `job["skin"]`; `entry["skin"]` stays the whole-body pick |

- [ ] **Step 1: Write the failing tests** in `StudyTest`:

```python
def test_swept_job_without_section_items_has_no_section(self):
    self.swept_job(path_size=4)
    ((solid,),) = [e["solids"] for e in self.read_job()["swept"]]
    self.assertNotIn("section", solid)

def test_section_block_of_each_item(self):
    bar, item = self.swept_job()
    s = validation.swept_sections(self.study)[bar.Name][0]
    edge, vertex = section_edge(bar, s.start), section_vertex(bar, s.start)
    objects.make_mesh_size(self.study, 0.5, [(bar, edge)])
    objects.make_refine_near(self.study, [(bar, vertex)], fine=0.2, coarse=2.0, growth=3.0)
    objects.make_transfinite_edges(self.study, 9, [(bar, edge)])
    tb = objects.make_transfinite_body(self.study, [])
    tb.References = [(bar, s.start)]
    rc = objects.make_recombine(self.study, [])
    rc.References = [(bar, s.start)]
    skin = objects.make_skin_layer(self.study, [(bar, s.start)], depth=0.5)
    job = self.read_job()
    section = job["swept"][0]["solids"][0]["section"]
    self.assertEqual([z["size"] for z in section["sizes"]], [0.5])
    self.assertEqual([(r["fine"], r["coarse"], r["whole"], r["limit_to"]) for r in section["refine"]], [(0.2, 2.0, [], [])])
    self.assertEqual([(e["nodes"], e["distribution"]) for e in section["transfinite"]["edges"]], [(10, "Uniform")])
    self.assertTrue(section["transfinite"]["structured"])
    self.assertTrue(section["recombine"])
    self.assertEqual(section["skin"]["depth"], 0.5)
    for row in section["sizes"] + section["refine"] + section["transfinite"]["edges"]:
        for f in row["files"]:
            Part.read(os.path.join(jobwriter.scratch_folder(self.study), f))
    # the rest of the job
    self.assertEqual(len(job["sizes"]), 1)
    self.assertEqual(len(job["refine"]), 1)
    self.assertFalse((job.get("transfinite") or {}).get("edges"))
    self.assertFalse((job.get("transfinite") or {}).get("bodies"))
    self.assertFalse(job.get("recombine_faces"))
    self.assertFalse(job.get("skin"))
    self.assertIsNone(job["swept"][0]["skin"])
    self.assertFalse(job["swept"][0]["recombine"])
```

  (`nodes` is Elements + 1 as today's edges are written; check the existing writer and keep its convention.) Further tests:
  - `test_whole_body_skin_and_section_skin_together`: a Skin Layer (depth 1) on the whole bar and one (depth 0.5) on `S`: `entry["skin"]["depth"] == 1.0` and `section["skin"]["depth"] == 0.5`.
  - `test_section_block_goes_to_the_picked_solid` (Review Focus 1): a body of two bars, a Mesh Size on an edge of the second bar's start face: `"section"` is on `solids[1]` only.
  - `test_section_picks_of_a_rebuilt_sweep` (Review Focus 2): `test_sweeps.helix_pipe(10, 12, 1.2, ("circle", 0.45), frenet=False)` as the body, a Mesh Size on its start face's edge: the size file's centre lies on the profile file's boundary (`distToShape` below 1e-6 of the body's size).
  - `test_refine_outside_limit_to_is_not_in_the_section` (Review Focus 5).
- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement.** A Symmetric Group's cell job goes through the same code (`group` argument); keep it working, with the cell's prefix on the files.
- [ ] **Step 4: Run** `pixi run -e addon pytest tests/freecad_addon/test_study.py -q -p no:cacheprovider`. Expected: all pass.
- [ ] **Step 5: Lint and commit** (`FreeCAD add-on: section picks are written to the swept solid's section block`).

---

### Task 4: Mesh a free section with items

**Files:**
- Modify: `freecad_addon/emsolution/meshsweep.py` (`section_mesh`, `_read`, `scaled`, new helpers)
- Test: `tests/freecad_addon/test_meshsweep.py`

**Interfaces:**
- Consumes: the `"section"` block (Task 3). Signature unchanged: `section_mesh(entry, solid_index, real_curves, folder, options=None, points=())`; it reads `entry["solids"][solid_index].get("section")`.
- Produces: with a block, the `Section` holds every face the fragment leaves; `Section.edges` is `{}` on that path (nothing reads it; the tests that read it are on the no-block path).
- `scaled(entry, options)` also scales each `section["sizes"][*]["size"]`, as it scales `section_size`.

What the block path does, in this order (the order `mesher2d.build` uses):
1. Import the profile, `_split` it at `points`, and note the real curves (`curves[k] for k in real_curves`) before anything else is added.
2. Import the pick files (`import_brep(path, 0, 1, 2)` for sizes and refine, dimension 1 for edges, 0 for corners) and fragment the profile with them. A file none of whose pieces lies on the section: `JobError(f"Swept Body {name}: {kind} {item}: {file} did not merge with the section")`, `kind` one of `mesh size`, `refine near`, `Transfinite Edges`, `structured section`.
3. Find the real curves again. They cannot be found by index after a fragment. Approach: copy the real curves before the fragment (`occ.copy`), after it call a boundary curve real when its midpoint lies on a copy (`getClosestPoint`), then remove the copies before meshing so they are not meshed.
4. Sizes: `apply_size_fields` with the section size on the faces, replaced by a Mesh Size that picks the face itself, plus the picked edges' and vertices' sizes.
5. Refinements: the block's `refine` rows and, with a skin (the block's, else `entry["skin"]`), `skin_refinements` on the real curves; one `apply_refinements` call.
6. Quad rows: `apply_quad_layers` on the real curves when they are smooth (`_smooth`), as `_graded` does today.
7. Transfinite Edges on a free section: `apply_transfinite` with a job that has the block's edges and no bodies.
8. Recombine when `section["recombine"] or entry["recombine"]`.
9. `mesh_with_fallback(2)`, then read every face.

All of it runs inside the `_options` context `section_mesh` opens today, so the Study's Surface algorithm, Smoothing
and Recombination algorithm hold for the section and the main model gets its size options back.

The four-straight-sides grid and the structured section are Task 5. In this task a block on a four-straight-sided profile with only `skin` and/or `recombine` set calls today's `_structured` with the block's skin; with sizes or refine rows it takes the free path above and prints the NOTE of ruling 1.

- [ ] **Step 1: Write the failing tests.** Helpers: `with_section(e, **block)` returns the entry with a full block on solid 0 (missing keys filled with the empty values of Task 3); pick files written with `write_line` / `write_point` of `test_mesher.py`. Profiles: the bar `write_rect(path, -5, -2, 3, 10, 4)` (z = 3), the L and the disc r 3 the existing tests use. `SKIN = {"depth": 1.0, "per_depth": 2.0, "layer": 3.0}`.

| Test | Set-up | Assert |
|---|---|---|
| `test_block_with_only_a_skin_is_the_same_grid` | bar, `entry(skin=None)`, block `skin=SKIN` | `xyz`, `quad` equal (1e-9) to `section("bar.brep", [0, 1, 2, 3], ...)` with `entry(skin=SKIN)` and no block |
| `test_block_skin_wins_in_the_section` | bar, `entry(skin=SKIN)`, block skin depth 0.5 | the first step from the side x = -5 is 0.25 (depth / per_depth) |
| `test_no_block_is_pinned` | written and run first, on the unchanged code: the bar and the disc r 3 with `entry(skin=SKIN)`, no block | the numbers of nodes, quads and triangles, and `xyz.sum(axis=0)` to 1e-6, as measured before any change (paste the measured values into the test) |
| `test_mesh_size_on_the_section_face` | L, no skin, `section_size` 2.0, size 0.5 on the face itself | at least 10 times the triangles of the same entry without a block (the face's Mesh Size replaces the Section size) |
| `test_mesh_size_on_a_section_edge` | bar, no skin, size 0.5 on the edge y = -2 | triangles present; at least 20 nodes on y = -2; at most 8 on y = 2; the NOTE of ruling 1 printed |
| `test_refine_near_a_section_vertex` | bar, no skin, refine at (-5, -2): fine 0.25, coarse 2, fine_distance 0, growth 3 | shortest element edge at that corner below 0.4; at most 4 nodes on x = 5 |
| `test_transfinite_edges_on_a_free_section` | L, no skin, 7 nodes on its longest edge | exactly 7 nodes on that edge |
| `test_recombine_on_the_section_face` | L, no skin, `entry(recombine=False)`, block `recombine=True` | `len(tri) == 0` |
| `test_wire_with_a_section_skin` | disc r 3, `entry(skin=None)`, block `skin=SKIN` | same numbers of quads and triangles as `entry(skin=SKIN)` without a block |
| `test_a_pick_that_splits_a_real_curve` (Review Focus 4) | bar with `real = [0, 2]` as in `test_section_skips_cut_sides`, size 2.0 on the half edge from (-5, -2) to (0, -2), block `skin=SKIN` | the first step from each real side is 0.5 along its whole length; no fine step from the cut sides |
| `test_a_pick_off_the_section` | bar, a size file 50 mm away | `JobError` with `mesh size Fine: ` and `did not merge with the section` |
| `test_section_is_the_2d_mesh` | L, size 0.5 on one edge, no skin | the same numbers of triangles and nodes as a 2D job of that face with that Mesh Size, run with `Mesher2DTest`'s `run_job` helper (or `mesher2d.py` in a subprocess) under the default options |
| `test_scaled_scales_the_section_sizes` | `scaled(with_section(entry(...), sizes=[{"name": "F", "size": 1.0, "files": []}]), {"Mesh.MeshSizeFactor": 0.5})` | the row's size is 0.5; the input entry is not changed |

- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement** the block path beside today's code. `section_mesh` without a block must not change by one line of behaviour: branch at the top.
- [ ] **Step 4: Run** `pixi run -e addon pytest tests/freecad_addon/test_meshsweep.py tests/freecad_addon/test_mesher2d.py -q -p no:cacheprovider`. Expected: all pass, the existing section tests unedited.
- [ ] **Step 5: Lint and commit** (`FreeCAD add-on: a swept section is meshed with its section items`).

---

### Task 5: Structured sections

**Files:**
- Modify: `freecad_addon/emsolution/meshsweep.py` (`_structured` and the block path)
- Test: `tests/freecad_addon/test_meshsweep.py`

**Interfaces:**
- Consumes: `section["transfinite"]` (`structured`, `corner_files`, `edges`), `meshcommon._set_face` for the corner and matching rules (its `JobError` texts are reused, not rewritten).
- Produces: `_structured` generalised from four straight curves to four (or three) sides that are chains of curves between corners.

Rules (spec 4.3, point 1):
- The section is structured when `transfinite.structured` is true, or when it has four straight sides and no Mesh Size or Refine Near rows (ruling 1).
- Corners: the picked ones (four, or three); none needed when the face has four vertices.
- A curve with a Transfinite Edges row gets that count and distribution.
- A curve without one gets its count from the size there, and with a skin its nodes are graded toward each end that meets a real side (`graded_positions`, `RATIO`), as today. Along a side made of several curves the positions run by arc length along the chain, and every joint between two curves of the chain keeps a node.
- A side is fixed when every curve of it has a Transfinite Edges row. An automatic side opposite a fixed side copies that side's nodes (the same fractions of its length), skin or not. Two automatic opposite sides share one distribution, as today. Two fixed opposite sides that differ, or a wrong number of corners, raise `_set_face`'s `JobError`.
- Recombined into quads, as today's grid.

- [ ] **Step 1: Write the failing tests.**

| Test | Set-up | Assert |
|---|---|---|
| `test_structured_bar_is_todays_grid` | bar, `entry(skin=SKIN)`, block `transfinite.structured=True` | `xyz` and `quad` equal (1e-9) to the same entry without a block |
| `test_fixed_side_is_copied_by_the_opposite_side` | bar, no skin, 9 nodes Uniform on y = -2 | 9 nodes on y = -2 and on y = 2, at the same x (1e-9); `len(tri) == 0` |
| `test_fixed_side_with_a_skin` | as above with `skin=SKIN` | y = -2 and y = 2 still have 9 equally spaced nodes; the sides x = -5 and x = 5 are graded (first step 0.5) |
| `test_bump_on_a_section_edge` | bar, 9 nodes `Bump` coef 0.25 on y = -2 | the steps on y = -2 are smallest at both ends; y = 2 has the same x |
| `test_two_fixed_sides_that_differ` | bar, 9 nodes on y = -2, 7 on y = 2 | `JobError` containing `they must match` |
| `test_rounded_rectangle_with_corners` | rounded rectangle 10 x 4, r 1, corners on the four vertices where each bottom or top line starts, `structured=True`, no skin | `len(tri) == 0`, `len(quad) > 0`, every arc joint is a node |
| `test_rounded_rectangle_with_corners_and_a_skin` | the same with `skin=SKIN` | `len(tri) == 0`; the first row of cells from the outline is 0.5 thick at the middle of each straight side |
| `test_structured_l_without_corners` | L, `structured=True`, no corner files | `JobError` containing `it needs 3 or 4` |
| `test_four_sided_block_with_a_mesh_size_is_free` | bar, a Mesh Size row, `structured=False` | triangles present (ruling 1); with `structured=True` instead: `len(tri) == 0` |

- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement.** The no-block call of `_structured` (four straight curves) must give the same nodes as before: the first test and the existing `test_section_of_a_bar_is_a_graded_grid` pin it.
- [ ] **Step 4: Run** `pixi run -e addon pytest tests/freecad_addon/test_meshsweep.py -q -p no:cacheprovider`. Expected: all pass.
- [ ] **Step 5: Lint and commit** (`FreeCAD add-on: a swept section can be structured, with corners and counts`).

---

### Task 6: The panels pick the section face

**Files:**
- Modify: `freecad_addon/emsolution/taskpanels.py` (`ITEM_PICKS`, `ITEM_PICKS_2D`, a new pick function, the Skin Layer hint)
- Test: `tests/freecad_addon/gui_smoke.py`

**Interfaces:**
- Consumes: `validation.swept_sections`, `validation.section_pick`.
- Produces in `taskpanels.py`: `picked_sections(study) -> list[tuple[body, str]]`: as `picked_bodies`, but a selected face that is the start face of a swept body gives `(body, "FaceN")`. Recognition is cached for the life of the panel (install a dict as `sweeps.memo` for the call when it is None), so a click does not recognise the body again.

Changes:
- `ITEM_PICKS[TransfiniteBody]`: `picked_sections(study) + mesh_picks(study, ("Vertex",))`.
- `ITEM_PICKS[Recombine]`: `picked_sections`.
- `ITEM_PICKS[SkinLayer]`: `picked_sections`, gate kinds `("Face",)`, 3D hint `Select the conductors (whole bodies), or the section face of a swept body, in the 3D view or the tree.`
- `ITEM_PICKS_2D[SkinLayer] = (picked_bodies, "Conductors", ("Body",), SKIN_HINT)`: a 2D Study keeps today's Skin Layer picks exactly (the user set 2D aside on 2026-11-26).
- `accept` needs no change: it stores `self.current`, and `objects.split_corners` already moves vertices to Corners.

- [ ] **Step 1: Add the failing smoke steps** after the existing `swept body ok` step, which leaves a swept bar `B` with `StartFace == [(doc.B, ("Face1",))]`. Take a side face name and the end face name from `validation.swept_sections`.
  - Skin Layer: select `B`'s `Face1`, run `EMS_SkinLayer`: `panel.current == [(doc.B, "Face1")]`; accept; `skin.References == [(doc.B, ("Face1",))]`. Then with a side face selected: `panel.current == [(doc.B, "")]`.
  - Recombine: the same two assertions with `EMS_Recombine`.
  - Transfinite Body: select `Face1` and two of its vertices: after accept `References == [(doc.B, ("Face1",))]` and `Corners` holds the two vertices.
  - `validation.validate(study)` has no error for the three items.
  - Log `section picks ok`.
  - The existing `skin layer ok` step runs before the Swept Body exists, so its `(doc.B, "")` assertion stays as it is.
- [ ] **Step 2: Run the smoke test to see it fail** (from PowerShell, with a timeout; last line `FAIL`, the traceback at the Skin Layer assertion).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the smoke test:** last line `PASS`. Run `pixi run -e addon test-addon`: all pass.
- [ ] **Step 5: Lint and commit** (`FreeCAD add-on: Transfinite Body, Recombine and Skin Layer panels pick a swept body's section face`).

---

### Task 7: Through the whole add-on, and the picture catalogue

**Files:**
- Modify: `tests/freecad_addon/test_sweep_catalogue.py` (or a new `tests/freecad_addon/test_swept_sections.py` if it grows past about 150 lines)
- Modify: `experiments/refinement_catalogue/rows.py`, `experiments/refinement_catalogue/build_catalogue.py`, `experiments/refinement_catalogue/make_page.py`

**Interfaces:**
- Consumes: everything above; `symcases.mesh_and_read(study)`; `rows.bar_study`, `rows.catalogue_study`, `rows.swept_shape`.

- [ ] **Step 1: Write the end-to-end tests.** Each builds a real Study (a body in a Padding Box Air Region, a Swept Body with its Start face set), adds section items, runs Validate (no errors) and the mesher, and reads the mesh. Bodies: the bar 10 x 4 x 100, the bent pipe `sweep_catalogue` `("bend", "rect")`, the round wire r 3 x 100.

| Test | Items on the start face | Assert |
|---|---|---|
| `test_bar_with_a_section_skin` | Skin Layer (copper, 1 kHz) on the face | hexahedra only; the steps along z are all equal (the section pick does not grade the path); a whole-body Skin Layer instead grades them |
| `test_bar_with_counts` | Transfinite Body on the face, Transfinite Edges 9 elements on one long edge | hexahedra only; the body has 9 x (rows) x (stations) elements |
| `test_bend_with_a_structured_skinned_section` | Transfinite Body and Skin Layer on the face | hexahedra only, no inverted elements, no free faces inside |
| `test_wire_recombined_on_the_face` | Recombine on the face | hexahedra only |
| `test_wire_with_a_mesh_size_on_its_edge` | Mesh Size 0.3 on the circle | more section elements than without it; prisms and/or hexahedra only |
| `test_swept_cell_with_a_section_skin` | a swept cell of a Symmetric Group (the fixture of the existing swept-cell mesh test), Skin Layer on its start face | it meshes; the copies conform (the existing seam check passes); a cut curve of the section has no skin rows |

- [ ] **Step 2: Run** `pixi run -e addon test-addon`. Expected: all pass. Report the time the new tests add.
- [ ] **Step 3: Picture rows.** The user reviews each stage in the picture catalogue. Add rows `SS-01` to `SS-06` to `rows.py`: `SS-01` to `SS-05` are the first five tests above, `SS-06` is the bend with a Mesh Size on a section edge and a Refine Near on a section vertex. In `build_catalogue.py`, an `SS-` row's today copy removes the items with section picks (`validation.section_items`) and keeps the Swept Body, so today's picture is the automatic section. In `make_page.py` the captions for `SS-` rows are `today (automatic section)` and `new (section items)`. Give each row both cuts (`clip` along the body and `across` it), as the `SW-` rows have.
- [ ] **Step 4: Build the rows** with `pixi run -e addon python experiments/refinement_catalogue/build_catalogue.py --only SS-01 SS-02 SS-03 SS-04 SS-05 SS-06` (a batch must stay under 10 minutes). Expected: every row `matches`. Look at each `new_across.png`: the section shows what the items ask for.
- [ ] **Step 5: Unchanged rows.** Rebuild `SW-01 SW-04 SW-08 SW-11 SW-18` and compare each body's element count in `results.json` with its value before the rebuild: equal (spec anti-goal).
- [ ] **Step 6: Lint and commit** (`FreeCAD add-on: section items tested through the Study; picture rows SS-01 to SS-06`).
