# Swept Body: the section is selected and meshed by the user, nothing automatic

Date: 2026-11-27. Branch: `freecad/swept-section`. Amends
`docs/superpowers/specs/2026-11-25-swept-section-mesh-design.md` (called "the spec" below); where the two differ, this
note wins. Status: approach chosen by the user (2026-11-26), this note awaits their approval.

## 1. Intent

After trying Stage 2 the user found rules that decide the section mesh from the shape of the section and asked for
all of them. Their answers (2026-11-26):

- On the whole-body Skin Layer of a swept body, which makes quad rows wherever the outline is smooth: "i guess we
  don't need to have skin layer on sweep mesh".
- On the automatic section (four straight sides give a grid, a skin on a smooth outline gives quad rows): "the better
  design is to have the user to select the cross section and that cross section should have a dedicated mesh too.
  like a pipeline. automatic stuff in sweep mesh seems a little bit unprofessional".

So a Swept Body becomes a pipeline of three steps, each the user's:

1. **Select the section**: the flat end face the sweep starts from.
2. **Mesh the section**: only the mesh items the user puts on that face define its mesh.
3. **Sweep**: that section mesh is copied along the body, in steps of the Path size.

Why: the user wants to know what mesh they get from what they set, with no rule that looks at the shape and decides
for them.

## 2. Goals, non-goals, anti-goals

Goals
- G1. No rule chooses the section mesh from the shape of the section. A section with no items is meshed as a face of
  a 2D Study with no items is: free triangles at the Section size.
- G2. The user selects the section face of every swept solid that has end faces. The add-on no longer picks an end.
- G3. A Skin Layer acts on a swept body only through its section face.
- G4. The picture catalogue and the tests show the new rules; every Swept Body row is rebuilt.

Non-goals
- A Section object in the tree, or section settings inside the Swept Body panel (approaches B and C below).
- Control along the path beyond the Path size (counts or grading along the path). Unchanged from the spec.
- Closed rings getting a face to pick on: that stays Stage 3 of the spec.
- 2D sweeps (set aside by the user, 2026-11-26).

Anti-goals (a failure even if it runs)
- Any remaining branch in the section mesher that tests the shape of the section (four sides, straight sides) to
  choose between a grid, quad rows and triangles. The one shape test that stays is "quad rows were asked for, the
  outline has sharp corners", which a 2D Skin Layer has too; it gives graded triangles and a note. (2026-11-28: the
  same test refuses rows that are deeper than the outline's radius of curvature, as on a round wire with a deep
  layer. The note then gives the two lengths instead of "sharp corners", and Validate warns of it before meshing.)
- An item that silently does nothing on a swept body (the spec's anti-goal, kept).
- A swept mesh that does not fit the body or does not conform with its neighbours (the spec's anti-goal, kept).

Withdrawn from the spec, by the user's direction: the non-goal "a swept body with no section items gets today's
section, unchanged" and the anti-goal "changing the mesh of a swept body that has no section items".

## 3. Approaches

- **A. Items on the section face, no automatics (chosen by the user, 2026-11-26).** The Swept Body asks for the
  section face; the items on that face are the section's mesh; the shape rules are removed. Smallest change, keeps
  everything built in Stage 2.
- B. A Section object under each Swept Body in the tree, picked by the items. Shows the pipeline in the tree and is
  what Stage 3 plans for closed rings, but needs a new object, changes in every panel and a move of the picks made so
  far. Not chosen; Stage 3 still brings it for rings.
- C. Section settings inside the Swept Body panel. Repeats what the items do; turned down on 2026-11-25.

## 4. Design

### 4.1 Step 1: the section face is required

- The Swept Body's `StartFace` property stays (no migration). The panel's "Start face" list is labelled
  **"Section face"**, and the Validate messages and hints that say "Start face" say "Section face". (My call: it is
  the user's word for it.)
- Every swept solid with end faces needs its section face. A solid without one is a Validate error on the Swept Body
  item: `Swept Body <w>: select the section face of <body> (a flat end face of it).` A body of several solids needs
  one per solid, as the property already allows; the message then says how many are missing.
- A closed ring has no end face and needs none (a section face set on it is today's error, kept). Its section is the
  cut the recogniser computes, as today.
- The recogniser still checks that the body is a sweep from the selected face and still refuses a body that is not.
  Its own choice of an end face (`sweeps.recognise` without a start face) is no longer used for a body with end
  faces in a Study; whether the function keeps that mode for the tests and the closed case is left to the builder.

### 4.2 Step 2: the section mesh comes from its items only

One path through `meshsweep.section_mesh`: the section is meshed as a 2D face with its items, with or without a
`"section"` block (a solid without one is meshed as with an empty block).

| On the section face | Section mesh | Swept cells |
|---|---|---|
| nothing | free triangles at the Section size | prisms |
| Mesh Size, Refine Near, Transfinite Edges (face, edges, vertices) | free triangles with those sizes and counts | prisms |
| Recombine | quads by recombination | hexahedra (prisms where a triangle is left) |
| Transfinite Body (+ Corners, + Transfinite Edges) | grid of triangles | prisms |
| Transfinite Body + Recombine | grid of quads | hexahedra |
| Skin Layer, Prism layers not ticked | triangles graded toward the real outline | prisms |
| Skin Layer, Prism layers ticked | quad rows along the smooth real outline, triangles inside | hexahedra + prisms |

All of this is what Stage 2 and commit 335d0f8 already do for a section with items. Removed: the automatic section
of a solid without items (four straight sides give a grid; a skin on a smooth outline gives quad rows), with
`_structured`'s `listed` mode and `_graded` if nothing else uses them.

Whole-body items on a swept body (my calls):
- **Mesh Size** on the whole body stays the body's size: what the Section size and the Path size fall back to at 0.
- **Recombine** on the whole body stays: quads in the section, as a Recombine on the section face. It is the user's
  item, not a shape rule.
- **Transfinite Body** on the whole body stays an error (a body is swept or structured, not both).

Filling-in that stays in a structured section, because the user asked for the grid and the add-on only completes it
(the spec's design call, kept; say so if it should go too): sides without Transfinite Edges get counts from the size
there, a side opposite a counted side copies its nodes, and a Skin Layer on the section grades the uncounted sides.

### 4.3 The Skin Layer acts through the section face only

- A Skin Layer that picks the whole body of a swept body with a section face is a Validate **error**:
  `Skin Layer <s>: <body> is swept; pick its section face <body>.<FaceN> instead of the whole body.` (My call: an
  error and not a warning, because a Skin Layer that does nothing gives a mesh that cannot resolve the skin, and the
  fix is one click.)
- The job's swept entry carries no whole-body `"skin"` for such a body. The steps along the path are no longer made
  finer toward a real end face (that grading came only from the whole-body Skin Layer): `_graded_end`, the `graded`
  argument of `_path` and `turned_positions`, and `"skinned_faces"` go if nothing else uses them.
- **Closed rings until Stage 3 (my call).** A ring has no section face to pick yet, so a whole-body Skin Layer on a
  ring stays the way to put a skin on its section, and now follows its Prism layers checkbox like a section Skin
  Layer: quad rows only when ticked and the outline is smooth, graded triangles otherwise. When Stage 3 gives the
  ring a Section to pick, the whole-body Skin Layer is refused there too.

### 4.4 Step 3: the sweep

Unchanged: steps of the Path size; on a turned piece at least one step per 30 degrees and a station at each corner of
the body. These two keep the swept mesh on the body and conformal with its neighbours; they are not section rules.

### 4.5 What changes for a Study made before this

- A swept bar with no items was a grid of hexahedra; it becomes prisms. For hexahedra: a Transfinite Body and a
  Recombine on the section face.
- A swept wire with a whole-body Skin Layer had quad rows; the Skin Layer must be moved to the section face, with
  Prism layers ticked for the rows.
- A Swept Body with no section face selected fails Validate until one is picked.
- No grading of the path toward real end faces.
- A closed ring or racetrack of rectangular section was a graded grid of hexahedra and becomes prisms. Until Stage 3
  gives a ring a Section to pick on, nothing asks for a grid there: a whole-body Recombine gives unstructured quads, a
  whole-body Skin Layer graded triangles. (added 2026-11-27 after the build)
- A closed ring with a whole-body Skin Layer had quad rows and now has graded triangles unless Prism layers is ticked.
  (added 2026-11-27 after the build)

## 5. Tests and pictures

- Unit tests: the tests of the automatic section (`test_no_block_is_pinned`, the graded-grid and quad-layer tests of
  a solid without a block) are replaced by tests of the table in 4.2; tests for the two new Validate errors and the
  renamed label; the ring's whole-body skin with and without the checkbox.
- Sweep catalogue test (Stage 1): every open kind passes its section face.
- Picture catalogue (`experiments/refinement_catalogue/rows.py`): every Swept Body row sets its section face; rows
  that should stay hexahedra get Transfinite Body + Recombine on it; rows with a whole-body Skin Layer move it to the
  section face. All SW and SS rows are rebuilt and looked at.
- GUI smoke test: the panel's Section face list and the error when it is empty.

## 6. Left to the builder

- The order of work and the split into tasks (a plan follows this note).
- Which helpers become dead and are deleted, and the exact wording of notes and docstrings.
- How the Swept Body panel lays out the list (it exists today as "Start face").
