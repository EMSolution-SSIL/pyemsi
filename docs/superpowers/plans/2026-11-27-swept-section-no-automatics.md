# Swept Body Without Automatics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Swept Body is three steps of the user's: select the section face, mesh it with the items on it, sweep. No rule chooses the section mesh from the shape of the section.

**Architecture:** The section mesher keeps one path (the Stage 2 "section block" path; a solid without items is meshed as with an empty block) and loses its automatic branch. Validate requires a section face (`StartFace`) on every swept solid with end faces and refuses a whole-body Skin Layer on such a body. The path stepping loses its grading toward end faces, which only the whole-body Skin Layer drove.

**Tech Stack:** Python 3.11, FreeCAD 1.1 (pixi `addon` environment), gmsh 4.15, numpy, pytest, Ruff.

**Spec:** `docs/superpowers/specs/2026-11-27-swept-section-no-automatics-design.md` (approved 2026-11-27). It amends `docs/superpowers/specs/2026-11-25-swept-section-mesh-design.md`; where they differ the newer note wins.

## Global Constraints

- Branch `freecad/swept-section`, in this worktree. No merge, no push, no PR. Nothing under `%APPDATA%` is touched and `install-addon` is never run.
- Everything runs through pixi: `pixi run -e addon pytest tests/freecad_addon/<file> -k <name> -p no:xdist`, the whole suite with `pixi run -e addon test-addon` (about 5 minutes: run it in the background), `pixi run lint`.
- Format only the files you changed: `pixi run ruff format <paths>`. `pixi run format` reformats the whole tree, including files that are not ours; do not run it.
- Ruff, 120 columns, double quotes; never reorder imports; no trailing comma on a construct that fits one line.
- The mesher modules (`meshsweep.py`, `meshcommon.py`, ...) never import FreeCAD and import each other by plain module name. GUI code only in `commands.py`, `taskpanels.py`, `runner.py`, `labels.py`, `highlight.py`, `materialstandins.py`.
- Anti-goal of the spec: no branch left in the section mesher that tests the shape of the section (four sides, straight sides) to choose between a grid, quad rows and triangles. The one shape test that stays is `_smooth`, used only when quad rows were asked for.
- Every item on a swept body acts or gets a Validate message; nothing silently does nothing.
- Exact user-facing strings are given in the tasks; use them verbatim.
- A test is never weakened to pass. A test of removed behaviour is deleted or rewritten for the new rule of the spec's table (4.2), and the commit message says which.
- Commits end with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.
- The GUI smoke test (Tasks 2 and 3) is run by the controller, from PowerShell, with the throwaway profile: `$env:FREECAD_USER_HOME = "$env:TEMP\ems_fc_home_swept"` (its `Mod\EMSolution` junction points at this worktree's `freecad_addon`), then `pixi run -e addon freecad tests\freecad_addon\gui_smoke.py`, a 15 minute limit, and the last line of `%TEMP%\ems_gui_smoke.txt` is `PASS`. Only FreeCAD processes whose command line holds `gui_smoke.py` may be stopped.

## Review Focus

1. A body of several solids with a section face on only some of them: the error counts the missing ones and names no solid that has one (Task 2).
2. A Skin Layer that picks both the whole body and the section face of the same swept body: still the whole-body error (Task 3).
3. A body with one closed and one open solid and a whole-body Skin Layer: the error (it has a section face), and the job entry carries no whole-body skin (Task 3).
4. A job written without Validate for a Study made before this (no section face, whole-body Skin Layer on a bar): the job writer does not crash, sweeps from the recogniser's end, and writes no skin (Tasks 1, 3).
5. A closed ring whose section has sharp corners, whole-body Skin Layer with Prism layers ticked: graded triangles and the note, no grid (Task 4).

---

### Task 1: A test helper that selects the section faces

Behaviour-neutral: the suite passes before and after with the same meshes. It makes Task 2's requirement a one-line change for the tests.

**Files:**
- Modify: `tests/freecad_addon/cases.py`
- Modify: every `objects.make_swept_body(` call in `tests/freecad_addon/*.py` (about 40, most in `test_study.py`) and `experiments/refinement_catalogue/rows.py` (about 17)
- Test: `tests/freecad_addon/test_study.py`

**Interfaces:**
- Produces: `cases.swept(study, refs, path_size=0.0) -> the Swept Body item`. It calls `objects.make_swept_body(study, refs, path_size)`, then for each `(body, "")` of refs that is not the air sets, per solid with end faces, the start face `sweeps.recognise_body(geometry.global_shape(body))` chooses (`sweeps.section_names` gives the names): `item.StartFace = [(body, (face,)), ...]`. A body that is no sweep (a string result) and a closed solid get none. Recomputes the document.

- [ ] **Step 1: Write the failing test** in `test_study.py`, beside the Swept Body tests

```python
    def test_cases_swept_selects_the_section_faces(self):
        bar, ring = self.box("A"), self.shape_body("Ring", self.tube())
        ball = self.shape_body("Ball", Part.makeSphere(5))
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(bar, ""), (ring, ""), (ball, "")])
        (section,) = validation.swept_sections(self.study)[bar.Name]
        self.assertEqual(item.StartFace, [(bar, (section.start,))])  # the ring and the ball get none
```

(Place the bodies apart as the neighbouring tests do, so that they do not touch.)

- [ ] **Step 2: Run it**: `pixi run -e addon pytest tests/freecad_addon/test_study.py -k cases_swept -p no:xdist`. Expected: FAIL, `cases` has no `swept`.
- [ ] **Step 3: Implement `cases.swept`.**
- [ ] **Step 4: Replace the calls.** `objects.make_swept_body(` becomes `cases.swept(` everywhere in the tests (the sweep catalogue's Studies included) and in `rows.py`, except where the test is about the item's own references or start face (it sets `StartFace` itself, references a face or the air, or checks a body that is refused before recognition). `gui_smoke.py` is not touched.
- [ ] **Step 5: Run the suite and lint.** Expected: the same counts as before this task plus one test (1507 passed, 2 xfailed).
- [ ] **Step 6: Commit** `FreeCAD add-on tests: Swept Bodies are made with their section faces selected`.

---

### Task 2: The section face is required, and is called that

**Files:**
- Modify: `freecad_addon/emsolution/validation.py` (the Swept Body loop near line 700, messages at lines 261, 268, 645, 740)
- Modify: `freecad_addon/emsolution/sweeps.py` (`NOT_AN_END`, `VOLUME`: the user-facing reasons only, not docstrings)
- Modify: `freecad_addon/emsolution/taskpanels.py` (the list label at line 1323, `SWEPT_HINT`), `freecad_addon/emsolution/objects.py` (the `StartFace` property text)
- Test: `tests/freecad_addon/test_study.py`, `tests/freecad_addon/gui_smoke.py`

**Interfaces:**
- Consumes: `cases.swept` (Task 1).
- Produces: the property stays `StartFace`. New Validate error on the Swept Body item, after the body is recognised as a sweep, when a solid with end faces holds none of the item's start faces; the body is then left out of the later contact checks (`continue`).

Exact strings:
- One solid: `Swept Body <w>: select the section face of <name> (a flat end face of it).`
- Several solids, n of them without: `Swept Body <w>: select the section face of each solid of <name> (a flat end face); <n> of <total> have none.`
- Line 261: `Swept Body <w>: the section face <body>.<sub> is not on one of its bodies.`
- Line 268: `Swept Body <w>: <body> has no <sub>. Reselect the section face.`
- Line 645: `... Pick that, or set <end> as the Section face of Swept Body <w>.` (the rest of the sentence as today)
- Line 740: `Swept Body <w>: <name> is a closed ring; it has no section face to select. Remove the section face.`
- `sweeps.NOT_AN_END = "the section face {face} is not a flat end face of it"`, `sweeps.VOLUME = "its volume is not the section face swept to the end face"`
- Panel row label: `Section face`. `SWEPT_HINT = "Select the bodies to sweep (whole bodies) in the 3D view or the tree. Then pick the section face of each (a flat end face) and add it under Section face."`
- `StartFace` property text: `The section face of each solid: the flat end face the sweep starts from`

- [ ] **Step 1: Write the failing tests** in `test_study.py`

```python
    def test_swept_body_needs_its_section_face(self):
        a = self.box("A")
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(a, "")])
        text = f"Swept Body {item.Label}: select the section face of A (a flat end face of it)."
        self.assertIn(text, self.problems("error"))
        (section,) = validation.swept_sections(self.study)[a.Name]
        item.StartFace = [(a, (section.start,))]
        self.assertFalse(self.swept_texts(item, "error"))

    def test_swept_ring_needs_no_section_face(self):
        ring = self.shape_body("Ring", self.tube())
        objects.make_air_region(self.study)
        item = objects.make_swept_body(self.study, [(ring, "")])
        self.assertFalse(self.swept_texts(item))

    def test_swept_body_of_two_solids_with_one_section_face(self):
        shape = Part.makeCompound([Part.makeBox(2, 2, 20), Part.makeBox(2, 2, 20, App.Vector(10, 0, 0))])
        both = self.shape_body("Both", shape)
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(both, "")])
        faces = [s for _, subs in item.StartFace for s in subs]  # FreeCAD may list both under one entry
        self.assertEqual(len(faces), 2)
        item.StartFace = [(both, (faces[0],))]
        text = (
            f"Swept Body {item.Label}: select the section face of each solid of Both (a flat end face); 1 of 2 have"
            " none."
        )
        self.assertIn(text, self.problems("error"))
```

and update the tests that assert the reworded messages (search the tests for `start face` and `Start face`).

- [ ] **Step 2: Run them.** Expected: the three new tests FAIL (no such error).
- [ ] **Step 3: Implement** the error, the strings, the panel label and hint.
- [ ] **Step 4: Smoke test.** In `gui_smoke.py`'s Swept Body step: before the face is added, Validate holds `Swept Body <label>: select the section face of B (a flat end face of it).`; after it, no Swept Body error; the panel's row label reads `Section face`. Hand the run to the controller (Global Constraints).
- [ ] **Step 5: Run the suite and lint.** Any other test that now fails made a Swept Body without `cases.swept`: fix the call, not the rule.
- [ ] **Step 6: Commit** `FreeCAD add-on: a Swept Body needs the section face of each solid with end faces`.

---

### Task 3: The Skin Layer acts through the section face only

**Files:**
- Modify: `freecad_addon/emsolution/validation.py` (`_skin_layers`, its `whole` branch)
- Modify: `freecad_addon/emsolution/jobwriter.py` (`swept_entries`: the `skin` of an entry)
- Modify: `freecad_addon/emsolution/taskpanels.py` (`SKIN_HINT_3D`, the checkbox tooltip in `add_skin_rows`)
- Test: `tests/freecad_addon/test_study.py`, `tests/freecad_addon/test_swept_sections.py`, `tests/freecad_addon/gui_smoke.py`

**Interfaces:**
- Produces: `job["swept"][i]["skin"]` is `None` unless every solid of the body is closed; then `{"depth", "per_depth", "layer", "quads"}` from the first whole-body Skin Layer, `quads = bool(item.QuadLayers)`.
- Produces: Validate error on a Skin Layer whose references hold the whole body of a swept body that has a section face (3D only), also when the same item picks the section face too: `Skin Layer <s>: <name> is swept; pick its section face <faces> instead of the whole body.` `<faces>`: `<body>.<FaceN>` of each solid with end faces, joined by `, `. The other whole-body checks are skipped for that body.

Exact strings:
- `SKIN_HINT_3D = "Select the conductors (whole bodies) in the 3D view or the tree; for a swept body, its section face."`
- Tooltip: `"On a whole body: prism layers along its smooth surfaces. On the section face of a swept body, or on a swept closed ring: quad rows along the smooth outline of the section (without it, graded triangles)."`

- [ ] **Step 1: Write the failing tests** in `test_study.py`

```python
    def test_whole_body_skin_on_a_swept_body_is_refused(self):
        bar, start = self.swept_bar()  # as the section tests near line 1365 make it
        skin = objects.make_skin_layer(self.study, [(bar, "")])
        text = (
            f"Skin Layer {skin.Label}: Bar is swept; pick its section face {bar.Label}.{start} instead of the whole"
            " body."
        )
        self.assertIn(text, self.problems("error"))
        skin.References = [(bar, ""), (bar, start)]
        self.assertIn(text, self.problems("error"))
        skin.References = [(bar, start)]
        self.assertNotIn(text, self.problems("error"))

    def test_whole_body_skin_on_a_swept_ring_follows_its_checkbox(self):
        ring = self.shape_body("Ring", self.tube())
        objects.make_air_region(self.study)
        cases.swept(self.study, [(ring, "")])
        skin = objects.make_skin_layer(self.study, [(ring, "")])
        self.assertFalse([t for t in self.problems("error") if t.startswith("Skin Layer")])
        self.assertIs(self.swept_entry(ring)["skin"]["quads"], False)
        skin.QuadLayers = True
        self.assertIs(self.swept_entry(ring)["skin"]["quads"], True)

    def test_swept_bar_entry_has_no_whole_body_skin(self):
        # a Study made before this, its job written without Validate: no section face, a whole-body Skin Layer
        a = self.box("A")
        objects.make_air_region(self.study)
        objects.make_swept_body(self.study, [(a, "")])
        objects.make_skin_layer(self.study, [(a, "")])
        self.assertIsNone(self.swept_entry(a)["skin"])  # swept from the recogniser's end, no skin, no crash

    def test_whole_body_skin_on_a_ring_and_a_rod_in_one_body(self):
        # one closed and one open solid: the body has a section face, so the whole-body Skin Layer is refused
        shape = Part.makeCompound([Part.makeTorus(20, 3), Part.makeCylinder(3, 20, App.Vector(50, 0, 0))])
        body = self.shape_body("Both", shape)
        objects.make_air_region(self.study)
        item = cases.swept(self.study, [(body, "")])
        (face,) = [s for _, subs in item.StartFace for s in subs]
        skin = objects.make_skin_layer(self.study, [(body, "")])
        text = f"Skin Layer {skin.Label}: Both is swept; pick its section face {body.Label}.{face} instead of the whole body."
        self.assertIn(text, self.problems("error"))
        self.assertIsNone(self.swept_entry(body)["skin"])
```

(`swept_bar` and `swept_entry` stand for what the neighbouring tests already do to make the bar with its section and to read the body's entry of `job["swept"]`; use the existing helpers, or add these two small ones.)

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** the error, the entry's skin, the hint and tooltip.
- [ ] **Step 4: Move the tests that put a whole-body Skin Layer on an open swept body.** The skin goes on the section face (`QuadLayers = True` where the test expects quad rows). `test_swept_sections.test_bar_with_a_section_skin`: its last part (a whole-body Skin Layer grades the steps along z) is deleted. `test_study.test_whole_body_skin_and_section_skin_together` is rewritten as the error above or deleted if it then repeats it.
- [ ] **Step 5: Smoke test.** The Skin Layer step of `gui_smoke.py` already picks the section face; add that the panel's hint is the new `SKIN_HINT_3D`. Hand the run to the controller.
- [ ] **Step 6: Run the suite and lint. Commit** `FreeCAD add-on: a Skin Layer acts on a swept body through its section face only`.

---

### Task 4: The section mesher has one path

**Files:**
- Modify: `freecad_addon/emsolution/meshsweep.py` (`section_mesh`, `_free`, `_structured`, `_section_grid`, `apply_swept`'s note; delete `_graded`)
- Test: `tests/freecad_addon/test_meshsweep.py`, `tests/freecad_addon/test_mesher.py`, `tests/freecad_addon/test_swept_sections.py`

**Interfaces:**
- `section_mesh(entry, solid_index, real_curves, folder, options=None, points=())`: unchanged signature. A solid without a `"section"` key is meshed as with `{"sizes": [], "refine": [], "transfinite": {"structured": False, "corner_files": [], "edges": []}, "recombine": False}`. The branch `if four:` / `elif entry["skin"] and real:` and the variable `four` are gone.
- `_free(entry, block, fragmented, options)`: no `four`. The skin's rows: `asked = skin.get("quads", False)` (no key means not asked). The note, when rows were asked for and the outline is not smooth and there is no Recombine: `Swept Body <name>: the cross-section of MAT_ID <m> has sharp corners; graded triangles, so prisms`.
- `_structured(face, real, entry, label, fixed, chosen, sizes, recombine)`: `listed` and its two code paths are gone (always `_set_face`), `recombine` has no default.
- `apply_swept`: the note "a side ... is a cut in one piece and real in another; it gets the skin everywhere" is printed when the solid has a skin of either kind (its block's or the entry's), not only the entry's.
- Unchanged: `_fragment`, `_section_grid`'s rules, `scaled`, `_read` (`Section.edges` is read nowhere in the add-on).

- [ ] **Step 1: Before deleting anything, pin the grids the tests compare with.** Several tests compare a structured section with `section("bar.brep", ...)` without a block (`test_block_with_only_a_skin_is_free`, `test_structured_bar_is_todays_grid`, `test_structured_section_follows_recombine`). Print that grid's `xs`, `ys` once and rewrite those comparisons with `assert_nodes(s, xs, ys, 3)` and the quad count, so they no longer need the automatic grid. Run them: PASS (nothing changed yet).
- [ ] **Step 2: Write the failing tests** in `test_meshsweep.py`

```python
def test_section_without_items_is_free_triangles(tmp_path):
    """Nothing chooses a grid or quad rows from the shape: without a block a bar and a wire are triangles at the
    section size, exactly as with an empty block."""
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    write_disc(tmp_path / "wire.brep", 3)
    for profile, real in (("bar.brep", [0, 1, 2, 3]), ("wire.brep", [0])):
        s = section(profile, real, tmp_path, skin=None)
        assert len(s.quad) == 0 and len(s.tri) > 0
        same = section(profile, real, tmp_path, e=with_section(entry(profile, skin=None)))
        assert np.array_equal(s.tri, same.tri) and np.allclose(s.xyz, same.xyz, rtol=0, atol=1e-9)


def test_whole_body_recombine_without_items(tmp_path):
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, skin=None, recombine=True)
    assert len(s.quad) > 0


def test_entry_skin_follows_its_checkbox(tmp_path, capsys):
    """The whole-body skin of a closed ring (entry["skin"]): quad rows only with "quads", as a section Skin Layer."""
    write_disc(tmp_path / "wire.brep", 3)
    plain = section("wire.brep", [0], tmp_path, skin=None)
    rows = section("wire.brep", [0], tmp_path, skin={**SKIN, "quads": True})
    assert len(rows.quad) > 0 and len(rows.tri) > 0
    for skin in (SKIN, {**SKIN, "quads": False}):
        s = section("wire.brep", [0], tmp_path, skin=skin)
        assert len(s.quad) == 0 and len(s.tri) > len(plain.tri)
    assert "so prisms" not in capsys.readouterr().err


def test_entry_skin_on_sharp_corners(tmp_path, capsys):
    """A bar is no grid because it has four sides: graded triangles, and the note only when rows were asked for."""
    meshcommon._noted.clear()
    write_rect(str(tmp_path / "bar.brep"), -5, -2, 3, 10, 4)
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, skin=SKIN)
    assert len(s.quad) == 0 and "so prisms" not in capsys.readouterr().err
    s = section("bar.brep", [0, 1, 2, 3], tmp_path, skin={**SKIN, "quads": True})
    note = "NOTE: Swept Body Bar: the cross-section of MAT_ID 7 has sharp corners; graded triangles, so prisms"
    assert len(s.quad) == 0 and note in capsys.readouterr().err
```

- [ ] **Step 3: Run them.** Expected: FAIL (the bar is a grid, the wire has rows).
- [ ] **Step 4: Implement** the one path; delete `_graded`, `listed`, `four`.
- [ ] **Step 5: Replace the tests of the automatic section.** In `test_meshsweep.py`: `test_section_of_a_bar_is_a_graded_grid`, `test_section_with_straight_spline_sides_is_a_graded_grid`, `test_section_of_a_wire_has_quad_layers`, `test_section_skips_cut_sides`, `test_section_of_an_l_has_triangles`, `test_section_recombine_with_skin`, `test_section_recombine_with_sharp_corners`, `test_section_without_skin_is_sized`, `test_section_of_a_bar_without_skin_is_a_grid`, `test_no_block_is_pinned`, `test_no_block_grid_of_a_profile_listed_out_of_order`. Each is deleted when Step 2 or a Stage 2 block test covers its rule, or rewritten with the items that ask for what it checked (a grid: `transfinite={"structured": True}`, `recombine=True`; rows: skin `"quads": True`). What a rewritten test still has to prove: a cut side gets no skin (`test_section_skips_cut_sides`), spline-straight sides can be structured, a Pad's profile listed out of loop order is structured with true opposite sides.
- [ ] **Step 6: `test_mesher.py` and `test_swept_sections.py`.** The `swept(...)` job helper gains `section=None`; a test that relied on the automatic grid (equal steps across a bar, hexahedra only, a conformal side seam) passes a block with `"structured": True` and `"recombine": True`, as `side_seam_bar(section=...)` already can. A test that is about the sweep and not the section asserts prisms instead. No test keeps passing only because its assertion was loosened.
- [ ] **Step 7: Check the anti-goal.** `grep -n "four\|_straight\|listed" freecad_addon/emsolution/meshsweep.py`: what is left is used by `_structured`'s corners or by nothing; delete helpers nothing calls.
- [ ] **Step 8: Run the suite and lint. Commit** `FreeCAD add-on: a swept section is meshed from its items only, no automatic grid or skin rows`.

---

### Task 5: The path is stepped by the Path size only

**Files:**
- Modify: `freecad_addon/emsolution/meshsweep.py` (`turned_positions`, `_path`, `_transforms`, `apply_swept`; delete `_graded_end`)
- Modify: `freecad_addon/emsolution/jobwriter.py` (`swept_entries`: no `"skinned_faces"`), `freecad_addon/emsolution/validation.py` (delete `skinned_faces`)
- Test: `tests/freecad_addon/test_meshsweep.py`, `tests/freecad_addon/test_mesher.py`, `tests/freecad_addon/test_study.py`

**Interfaces:**
- `turned_positions(length, angle, size, cuts=())`; `_path(chain, size, cuts=None)`; `_transforms(entry, section, chain, closed, vol, tol)` (it keeps what `_cuts` needs). `graded_positions` is unchanged (the structured section uses it).
- `apply_swept` no longer computes `skins`, `skinned` or `ends`. `"free_faces"` stays.
- Kept: at least `ceil(angle / MIN_TURN)` steps on a turned piece, a station at each corner of the body on it, `_merged` on a helix.

- [ ] **Step 1: Write the failing test** in `test_mesher.py`, beside the swept tests

```python
    def test_swept_path_is_not_graded_by_a_skin(self):
        # a bar in the air, both ends real surface, a skin in its entry: equal steps along z
        p = self.swept_bar_nodes(skin={"depth": 0.2, "per_depth": 2.0, "layer": 2.0, "quads": False})
        z = sorted({round(float(v), 6) for v in p[:, 2]})
        steps = [b - a for a, b in zip(z, z[1:])]
        self.assertAlmostEqual(max(steps), min(steps), delta=1e-6)
```

(`swept_bar_nodes` stands for the job the neighbouring graded-end test builds: reuse it.)

- [ ] **Step 2: Run it.** Expected: FAIL (the steps are graded toward both ends).
- [ ] **Step 3: Implement**; delete `_graded_end`, `validation.skinned_faces` and the job key.
- [ ] **Step 4: Remove the tests of the grading**: the graded-end tests in `test_mesher.py` (near line 2045), `turned_positions` tests with `ends`, `test_study.test_swept_cell_job_has_skinned_faces`. The tests of the 30 degree minimum and of the corner stations stay untouched and pass.
- [ ] **Step 5: Run the suite and lint. Commit** `FreeCAD add-on: the steps along a swept path come from the Path size only`.

---

### Task 6: Picture catalogue and documents

**Files:**
- Modify: `experiments/refinement_catalogue/rows.py`, and `build_catalogue.py` only if a today copy needs it
- Modify: `docs/superpowers/specs/2026-11-25-swept-section-mesh-design.md` (a note at the top and at each rule this work withdraws, pointing to the 2026-11-27 note)

- [ ] **Step 1: Read `build_catalogue.py`'s docstring**: each row is meshed "new" and "today" (an SW row's today copy deletes its Swept Body items). A Skin Layer that now picks the section face of a swept body would pick a face of an ordinary body in the today copy, which Validate refuses: the today copy of an SW row turns such a pick back into the whole body.
- [ ] **Step 2: Bring every SW and SS row to the new rules**, row by row, keeping what the row is there to show:
  - a row whose point is hexahedra in a bar: Transfinite Body and Recombine on the section face; its title says so;
  - a row with a whole-body Skin Layer on an open swept body: the Skin Layer on the section face, Prism layers ticked where the row shows quad rows;
  - a row about the sweep itself (a path kind, a refusal): no section items, and its expectation becomes prisms where it was the automatic grid;
  - a row that showed the grading of the path toward an end face: removed, with its entry in `AFTER`.
- [ ] **Step 3: Add rows**: `SS-12` SS-01's busbar with no section items: free triangles, prisms. `SS-13` a closed ring of round wire with a whole-body Skin Layer, Prism layers off: graded triangles. `SS-14` SS-13 with Prism layers on: quad rows.
- [ ] **Step 4: Rebuild** all SW and SS rows with `--only`, in batches that stay under 10 minutes, in the background. Expected: every row matches. Look at the pictures of the rows changed in Steps 2 and 3 (`C:\Users\hamed\Desktop\delme\refinement_studies\<id>\new\new.png`, `new_across.png`) and list in the report, per row, what the section looks like.
- [ ] **Step 5: Documents.** In the 2026-11-25 spec: a line under the title that the 2026-11-27 note amends it, and "(withdrawn 2026-11-27)" at the non-goal and anti-goal about the automatic section, at the whole-body Skin Layer row of 4.2 and at the design calls about the automatic grid.
- [ ] **Step 6: Lint, commit** `FreeCAD add-on picture rows and spec: Swept Body sections without automatics`.
