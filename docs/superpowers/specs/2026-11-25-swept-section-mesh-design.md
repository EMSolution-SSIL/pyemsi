# Swept Body: a section mesh the user defines, swept along any body (design)

Amended 2026-11-27 by [2026-11-27-swept-section-no-automatics-design.md](2026-11-27-swept-section-no-automatics-design.md):
the section face is required and its items alone mesh the section, with no automatic section; where the two differ,
that note wins. The rules it withdraws are marked "(withdrawn 2026-11-27)" below.

Status: approved by the user, 2026-11-25 (after the builder check). Follows Swept Body
([2026-11-17-swept-body-prism-layers-design.md](2026-11-17-swept-body-prism-layers-design.md), Stages 1 to 5 in
`main` since PR #35).

Amended 2026-11-26, approved by the user the same day: a Skin Layer can pick the section (4.1 to 4.4, 4.6, Stage 2).
The first approved text kept the Skin Layer a whole-body pick; the user found that on SW-08 and called it against the
plan. 3D only: the user set a 2D sweep (an edge as the section) aside on 2026-11-26.

## 1. Intent

A Swept Body meshes a body's cross-section (the section) once and copies it along the body. Today the add-on chooses
the section mesh itself: a grid on a section with four straight sides, free triangles on anything else, and with a
Skin Layer a graded grid, quad rows or graded triangles. Mesh items that pick inside a swept body are ignored with a
warning, and a Transfinite Body on it is refused. The user cannot say what the section looks like.

The user (2026-11-25) wants to **define the cross-section mesh with their own preferences first** (unstructured,
structured, skin depth or a combination, Recombine on or off) **and then have that section mesh swept along the 3D
model**. They also want the sweep to work for the different ways a body can be made in FreeCAD or imported ("some of
them have rotation, some has curves, and so many other types"), supported and tested, and allow a rewrite of the
sweep code if that is what it takes. Asked for a critique, they turned down every addition that is not the sweep
mesh itself (section 2, non-goals).

Measurements behind this design (scratch scripts, not in the repo; numbers in section 9):
- Today's section mesh on seven sections with and without a skin: fine on rectangles, triangles on everything else
  with a skin, slivers where the skin rows of a thin wall meet, poor quads from Recombine on free shapes.
- 45 kinds of FreeCAD swept bodies through today's recogniser and mesher: extrusions, revolutions, Frenet helices and
  racetracks work; spline paths, flat spirals and conical helices are refused; a body with a spline-shaped profile is
  refused by a bug; an open pipe along line + arc + line hangs in the mesher.

## 2. Goals, non-goals, anti-goals

Goals
- **G1. The user's mesh items shape the section.** Items that pick the section of a swept body (its start face, or
  that face's edges and vertices) act on the section mesh exactly as they act on a face of a 2D Study: Mesh Size,
  Refine Near, Transfinite Edges, Transfinite Body with Corners, Recombine, Skin Layer. A Skin Layer on the whole
  body combines with them as well.
- **G2. A closed body has a section to pick on.** A closed ring or closed chain has no end face. The add-on makes its
  section (the cut it already computes) visible as a Section face under the Swept Body item, and the items pick that
  face, its edges and its vertices.
- **G3. Any constant section along any smooth path.** A body is swept when it is one flat section moved rigidly along
  a smooth path: straight, arc, helix (as today), and also spline paths in 2D and 3D, flat spirals, conical helices
  and twisted profiles. It does not matter how the body was made: FreeCAD features or an imported STEP, IGES or BREP
  solid.
- **G4. A catalogue test.** Every supported kind of body, with every kind of profile, is built, recognised, meshed
  and checked in the test suite; every unsupported kind is checked for its refusal.
- **G5. The two bugs found** (section 7, items 1 and 2) are fixed: spline-shaped profiles, and the hang on an open pipe bend.

Non-goals (the user's decision, 2026-11-25, unless marked)
- A better automatic section. A swept body with no section items gets today's section, unchanged. (withdrawn
  2026-11-27: a section with no items is free triangles; see the 2026-11-27 note)
- Grading the air next to a swept body, a section preview, a setting for the turn per step.
- STL and other triangle-mesh bodies: they have no smooth faces to follow. They are refused like any body that is
  not a sweep and keep the free mesh. (Design call, told to the user.)
- A section that changes along the path (taper, loft, multi-section pipes) and paths with sharp corners. Refused
  with a reason. (Design call.)
- Control along the path beyond today's Length along the path. A Transfinite Edges on an edge that runs along the
  body stays ignored with today's warning. (Design call.)
- The user docs (`docs/docs/freecad-addon/...` on `freecad/addon-docs`): updated after the code, not part of this
  work.

Anti-goals (a failure even if it runs)
- Changing the mesh of a swept body that has no section items, or of a Study without swept bodies (same element
  counts and node coordinates as before). (withdrawn 2026-11-27 for a swept body with no section items; see the
  2026-11-27 note)
- A section item that silently does nothing. Every item on a swept body either acts on the section or gets a
  Validate message that says why not.
- A swept mesh that does not fit the body or does not conform with its neighbours.
- Changing the direction in which a body that is swept today is swept, unless the user sets a Start face (section 7,
  item 4).

## 3. Approaches

### 3.1 How the user defines the section

- **A. The existing mesh items act on the start face (chosen by the user, 2026-11-25).** Nothing new to learn, every
  combination a 2D Study allows also works on a section, and the section looks like that face would in a 2D Study.
  Cost: a closed ring has no start face (solved by G2), and the choices are spread over several items.
- B. A Section part in the Swept Body panel (mesh type, Recombine, skin on or off, corners, counts). One place, but
  it repeats what the items do, with its own rules.
- C. A separate 2D Study of the section whose mesh the Swept Body sweeps. Full control and a preview, but a second
  object to keep in step with the body.

### 3.2 How the add-on follows the body (design call; the user allowed a rewrite)

- **P2. Keep the exact pieces, add a followed piece (chosen).** Straight, arc and helix pieces stay as they are:
  exact, and tested through five stages. A body they do not explain is followed by its own geometry (section 7). The
  mesher gets one new kind of piece. Smallest change that covers the refused kinds.
- P1. Add named path kinds one by one (spline, spiral, conical helix, twist). Each needs its own recognition and its
  own station maths, and the next kind a user draws is refused again.
- P3. Replace everything by following the body. One method, but it throws away exact transforms and working code for
  the commonest bodies, and every existing swept test would have to be re-proved.

## 4. Section items (G1)

### 4.1 What counts as a section pick

For each solid of a swept body the **section** is:
- its start face, when it has end faces; or
- its Section face (section 5), when it is closed.

A **section pick** is a reference of an item to the section face itself, or to an edge or vertex of it. Everything
else on a swept body is as today.

Picks never choose the sweep (design call, after the builder check). The start face is the one the recogniser gives
for the Swept Body's Start face, or its own choice when Start face is empty, exactly as today. (withdrawn 2026-11-27
for "its own choice": every swept solid with end faces needs its section face selected; see the 2026-11-27 note
4.1.) A body with several readings (a box, a plate) is therefore not turned by a Mesh Size on one of its side faces.
- An item that picks the end face of the sweep (the face opposite the start), or its edges or vertices, gets a
  Validate message that names the section (changed in Stage 2, 2026-11-26, after the whole-branch review):
  - Transfinite Body, Recombine, Skin Layer: an error, `<Item> <label>: <body>.<FaceB> is the end of the sweep; its
    section is <body>.<FaceA>. Pick that, or set <FaceB> as the Start face of Swept Body <w>.` (They were errors on
    any face before.)
  - Mesh Size, Refine Near, Transfinite Edges: a warning, `<Item> <label>: <body>.<FaceB> is the end of the sweep, so
    the <Item> does nothing there; its section is <body>.<FaceA>. Pick that, or set <FaceB> as the Start face of
    Swept Body <w>.` (They were warnings before, and a Study that validated must keep validating. Measured: such an
    item changes nothing in the mesh, before and after this work.)
- A section pick the item cannot use is a Validate error (Stage 2, 2026-11-26): a Transfinite Body or Recombine on an
  edge or vertex of the section (`<Item> <label>: pick the section face <body>.<FaceA>, not <body>.<sub>.`), a
  Transfinite Edges on the section face or a vertex of it (`Transfinite Edges <label>: pick edges of the section of
  <body>, not <body>.<sub>.`).
- A Refine Near, or a Mesh Size on vertices only, in a section that a Transfinite Body structures does nothing: a
  Validate warning and a mesher note say so (Stage 2, 2026-11-26).
- Any other face, edge or vertex of the swept body: today's warning (4.2).

How a section pick is made in the panels (GUI, Stage 2). The Mesh Size, Refine Near and Transfinite Edges panels
store sub-element picks in a 3D Study already. The Transfinite Body, Recombine and Skin Layer panels store whole
bodies for any click in a 3D Study (`taskpanels.ITEM_PICKS` -> `picked_bodies`). New: in a 3D Study, in those three
panels, a click on the section face of a swept body stores `(body, FaceN)`; every other click stores the whole body as
today (the whole body of a swept body is picked on any other face of it, or in the tree). The Corners list of the
Transfinite Body panel accepts vertices of a picked section face. The Skin Layer panel's hint becomes "Select the
conductors (whole bodies), or the section face of a swept body, in the 3D view or the tree."

### 4.2 What each item does

| Item | Pick | On the section |
|---|---|---|
| Mesh Size | the whole body | as today: the size the Section size falls back to |
| Mesh Size | section face, its edges, its vertices | the size there, as in a 2D Study. On the section face it replaces the Section size |
| Refine Near | edges or vertices of the section | refines around them inside the section, as in a 2D Study. LimitTo is honoured: the item acts when it is empty or holds the body |
| Transfinite Edges | edges of the section | that count and distribution on the section curve |
| Transfinite Body | the section face, with Corners on its vertices | a structured section (4.3): a grid of triangles, of quads with a Recombine |
| Recombine | the whole body (today) or the section face | quads in the section, so hexahedra |
| Skin Layer | the whole body (today) | (withdrawn 2026-11-27: a Validate error on a swept body with a section face, see the 2026-11-27 note 4.3) as today: the skin on the section curves whose side faces are real surface, combined as in 4.3, and the steps along the path graded toward each real end face |
| Skin Layer | the section face (amended 2026-11-26) | the same skin on the section curves, with this item's depth, elements per depth and layer depth. The section only: the steps along the path are not graded by it |

A Skin Layer in the section (amended 2026-11-26; design calls the user saw and approved with the amendment):
- The section face is the only sub-element a Skin Layer accepts. Its edges and vertices are not Skin Layer picks: the
  skin goes on every section curve whose side face is real surface, as it does for a whole-body pick.
- A body with both a section pick and a whole-body pick: the section pick sets the skin in the section, the
  whole-body pick still grades the path at the real ends (withdrawn 2026-11-27: the whole-body pick is a Validate
  error and nothing grades the path; see the 2026-11-27 note 4.3). Two section picks of one section: the first Skin
  Layer is used and Validate warns on the second, as for two Skin Layers on one swept body today.
- (The user's ruling, 2026-11-26) A Skin Layer that picks the section face makes quad rows in the section only when
  its Prism layers checkbox is ticked (the Quad layers of a 2D Skin Layer), and then where the real curves are
  smooth, as in 2D; unticked, or on sharp corners, graded triangles. The whole-body Skin Layer of a swept body is
  unchanged: quad rows wherever the real curves are smooth, its checkbox not used. (withdrawn 2026-11-27, see the
  2026-11-27 note 4.3)

Unchanged refusals and warnings:
- Transfinite Body on the whole swept body: refused as today (`a body is swept or structured, not both`).
- Mesh Size, Refine Near or Transfinite Edges picking a face, edge or vertex of a swept body that is not part of its
  section: today's warning (`... is swept, and that wins ...`), extended with `Pick its section (<body>.<FaceN>)
  instead.`
- Swept Body picks stay whole bodies.

### 4.3 How the items combine in the section

The section is meshed in a gmsh model of its own, as today, in this order of precedence:

1. **Structured** (a Transfinite Body picks the section face). The face is a transfinite surface with the picked
   corners (four, or three; none needed when the face has four vertices): a grid of triangles, and of quads only
   when a Recombine picks the section face or the whole body, as a structured face of a 2D Study. Each side between
   two corners is a chain of one or more curves.
   - A curve with a Transfinite Edges item gets that count and distribution.
   - A curve without one gets its count from the size there (Section size or a Mesh Size), and with a Skin Layer its
     nodes are graded toward each end that meets a real side, exactly as today's four-sided grid does
     (`graded_positions`, RATIO 1.2). This relaxes the 2D rule that every edge of a structured face needs a
     Transfinite Edges item: on a section the add-on fills in the rest. (Design call: this is the "structured plus
     skin depth" combination, and it is what the automatic grid on a rectangle already does.)
   - Opposite sides must end up with the same count. A side is fixed when every curve of it has a Transfinite Edges
     item. An automatic side opposite a fixed side copies that side's nodes (the same fractions of its length), with
     or without a skin: the user has taken that direction over. Two automatic opposite sides share one distribution,
     as today (`_structured`'s mean length). Two fixed opposite sides that differ, or a wrong number of corners, are
     the mesher's `JobError` from `meshcommon._set_face`, as in a 2D job; Validate does not repeat those rules.
   - "With a Skin Layer" here and in 2 means the section's skin: the Skin Layer that picks the section face, else
     the one that picks the whole body (4.2).
2. **Free with a skin** (Skin Layer, no Transfinite Body on the section): quad rows where the real curves are smooth
   (for a Skin Layer on the section face only when its checkbox asks for them, 4.2), graded triangles otherwise,
   plus the user's sizes, Refine Near and Transfinite Edges counts.
3. **Free**: the user's sizes, Refine Near and Transfinite Edges counts on a free mesh.

Recombine (whole body or section face) recombines whatever 2 and 3 produce.

**No section items at all** (withdrawn 2026-11-27: free triangles at the Section size, see the 2026-11-27 note
4.2)**:** today's automatic choice, unchanged, including the automatic grid on a section with four
straight sides. That grid is never kept once an item picks the section: 1 to 3 above hold for every shape. This is the anti-goal's guarantee, and the mesher takes this path whenever the swept entry has no
section block (4.4).

The Study's Surface algorithm, Smoothing and Recombination algorithm hold for the section, as today
(`SECTION_OPTIONS`). Size factor, Min size and Max size apply to the section's sizes as they do to Section size
today; the skin's steps are physical sizes and stay.

### 4.4 Job

Each solid of a swept entry (`job["swept"][i]["solids"][k]`) gets an optional `"section"` block when at least one
section item picks it. It uses the 2D job's keys, so the section goes through the code a 2D Study's face goes
through:

```
"section": {
  "sizes":       [{"name", "size", "files": [...]}],
  "refine":      [{...as job["refine"], "files": [...]}],
  "transfinite": {"structured": true | false,
                  "corner_files": [...],
                  "edges": [{"name", "nodes", "distribution", "coef", "files": [...]}]},
  "recombine":   true | false,
  "skin":        {"depth", "per_depth", "layer", "quads"}
}
```

- `"section"."skin"` (amended 2026-11-26) is there when a Skin Layer picks the section face, with the keys of
  `entry["skin"]`. The section mesh uses it in place of `entry["skin"]`; the stations along the path
  (`meshsweep._path`) and the job's `"skinned_faces"` keep reading `entry["skin"]` alone, so a section pick does not
  grade the path. (withdrawn 2026-11-27: no station along the path reads `entry["skin"]` any more and
  `"skinned_faces"` is gone; nothing grades the path, see the 2026-11-27 note 4.3.) A section-face Skin Layer
  is not written to `job["skin"]`.

- The files are the picked sub-elements, written by `jobwriter.export_subs` from the body (so a rebuilt sweep's picks
  are mapped by `_on_rebuild`, as today) or from the Section face.
- `entry["recombine"]` and `entry["skin"]` stay as they are; `"section"."recombine"` is the face pick.
- No `"section"` key means today's path.
- What section picks do in the 3D job itself:
  - Mesh Size and Refine Near picks stay in `job["sizes"]` and `job["refine"]` as today, so the air beside the start
    face is sized as it is now; they are written to the section block as well.
  - Transfinite Body, Transfinite Edges and Recombine section picks go to the section block only. Today
    `jobwriter` would write them to `job["transfinite"]` / `job["recombine_faces"]`, where `_set_face` raises or
    `_recombine_3d` ignores them; they must be left out of those.

### 4.5 Mesher (`meshsweep.section_mesh`)

- With a `"section"` block: import the profile and the pick files into the section model, fragment them (as
  `mesher2d.build` does, together with the split points of `_split`), and apply the 2D machinery of `meshcommon`:
  `apply_size_fields`, `apply_refinements`, `skin_refinements` / `apply_quad_layers` on the real curves,
  `apply_transfinite`, `apply_recombine`; then `mesh_with_fallback(2)` and `_read`. The builder decides whether to
  call a shared function extracted from `mesher2d.build` or to call the `meshcommon` functions directly; either way
  no 2D rule is written twice.
- The real curves are passed as indexes in `getBoundary` order today. After a fragment with pick files the curves
  are renumbered and may be split, so they must be found again by geometry (the midpoints `_profile` already
  returns). `_read` must read every face the fragment leaves (a pick can split the profile face).
- Automatic counts and grading on the sides of a structured section: today's `_structured`, generalised from four
  straight curves to sides that are chains of curves (positions by arc length along the chain).
- A pick file that does not merge with the profile is a `JobError` naming the item, as in a 2D job.
- `Section.edges` is not used by the add-on outside `meshsweep`; `_join` classifies the swept mesh against the 3D
  body alone. So nothing downstream of the section depends on how it is meshed. The tests in `test_meshsweep.py` read
  `Section.edges` by `getBoundary` index, so on the no-items path its keys stay as they are.

### 4.6 Validation

- `_swept_win`: skip section picks; extend the text for the others (4.2).
- `_transfinite` (3D): a Transfinite Body pick of the section face of a swept body is a structured section, not a
  whole-body pick. The checks Validate runs on a 2D face today (one Transfinite Body per face, one Transfinite Edges
  per edge, corners on the structured face) run on the section; "every edge counted" does not (4.3).
- Recombine: a pick of the section face of a swept body is a section pick.
- Skin Layer (`_skin_layers`, amended 2026-11-26): a pick of the section face of a swept body is a section pick, not
  today's `pick whole conductors` error. Any other sub-element keeps that error, extended for a swept body with `or
  its section (<body>.<FaceN>)`. The item's other checks (positive settings, the layer deeper than half the body,
  the body structured or recombined) run for a section pick as for a whole-body pick.
- Any other face pick of a Transfinite Body or Recombine in a 3D Study: the panels never store one, and a scripted
  one is handled inconsistently today (`validation._transfinite` reads it as the whole body, `jobwriter` writes only
  the faces). Not changed by this work.
- The end-face messages, the unusable-pick errors and the idle-item warning of 4.1.
- Symmetric Groups: a swept cell whose section has a cut edge keeps today's behaviour. If the items give two cut
  edges that are images of each other (copies turned about the path) different nodes, the existing seam check of
  `meshgroups` reports it at mesh time; Validate does not predict it. (Design call: rare, and the check exists.)

## 5. The Section face of a closed body (G2)

- New proxy `SweptSection` in `objects.py`: a `Part::FeaturePython` whose Shape is the section of one closed solid of
  one swept body (the `Sweep.face` the recogniser returns: a ring's cut, a closed chain's joint). Properties: `Body`
  (link), `Solid` (index). It is a child of its Swept Body item in the tree.
- The Swept Body item keeps one Section per closed solid of its bodies: created when a closed body is added,
  removed when the body leaves the item or stops being closed, recomputed when the body changes. Bodies with end
  faces get none.
- The Section is not a body of the Study: it gets no material, no MAT_ID, and is never meshed on its own. It is a
  handle for picks.
- Items may reference `(Section, "")`, `(Section, "EdgeN")`, `(Section, "VertexN")`. For every rule in section 4 a
  pick on a Section stands for a pick on the section of its body. `(Section, "")` is the section face.
- GUI: the selection gates of the Mesh Size, Refine Near, Transfinite Edges, Transfinite Body and Recombine panels
  accept a Section; its view provider shows the face in the conductor's colour, selectable through the body (the
  builder picks the display so that it can be clicked inside a ring: for example on top, or the body made
  transparent while a panel is open). GUI code stays in the GUI modules; the smoke test covers creating a ring's
  Section and picking an edge of it.
- When the body changes so that the cut moves, the Section's edge numbers may change. A pick that no longer exists is
  reported by the existing `_links` check (`<Section> has no Edge7. Reselect ...`).

## 6. Followed pieces (G3)

### 6.1 What is supported

A solid is swept when a flat face of it (the section), moved by a rigid motion that varies smoothly along the body,
stays on the solid's side faces from the start face to the end face (or back to itself). Then:

| Body | Result |
|---|---|
| straight, revolved, helical pieces and chains of them, closed rings and racetracks | exact pieces, as today |
| pipe along a spline in a plane or in 3D, Frenet or not | followed |
| flat spiral (pancake coil), conical helix | followed |
| twisted profile along any of these | followed (a twist about a straight line is already a helix piece today) |
| chains mixing exact and followed pieces | each piece by its kind |
| section that changes (taper, loft), sharp corner in the path, body that is not a sweep, STL facets | refused with a reason |

### 6.2 Recognition (`sweeps.py`, GUI-free)

Order: today's recognition first, and when it succeeds its reading holds: following is not tried, so no body that
is swept today changes and recognition is no slower for it. Only when today's recognition refuses with a reason that
a followed piece could cure (no matching end face moved, path not straight/arc/helix, side face not straight, twist)
is following tried, with the same Start face.

Following one piece from a section face:
1. **Rails.** From each vertex of the section, the chain of edges that leaves the section and runs along the body to
   the next section (a joint or the end face). From points on each curved section edge, the iso-curve of the side
   face that leaves the section there (a "virtual rail"), since a round or spline profile has too few vertices.
   At least three rails that are not in one line.
2. **Stations.** At matching fractions along all rails, the rigid motion (rotation and translation, least squares)
   that takes the rail points at the start to the rail points there.
3. **Checks**, each a refusal with its own reason:
   - the fit's residual is within tolerance at every station (else the section changes: taper, loft);
   - every side face rides: points of the section's boundary, moved by each station's motion, lie on the side faces
     (today's `_rides` / `_covered` idea);
   - the end face is the section moved by the last motion;
   - the motion is smooth (no jump in direction between stations: a sharp corner).
4. **Result.** A piece of kind "followed": a table of path length (of the section's centre) against 4 x 4 motion,
   dense enough that interpolating between rows stays within the mesher's tolerance (`meshsweep.TOL`).

`Piece` gains the table (or a second namedtuple; the builder's choice). The volume check stays for exact pieces; for
solids with B-spline faces its tolerance must allow for OCC's volume error (section 7, item 1), or the ride check replaces it.

The spike (9.3) proves steps 1 to 3 on single pieces. It did not carry a virtual rail from one side face to the next
(a round profile through a bend); in the design that case is an exact chain anyway, and a followed piece ends at each
joint.

### 6.3 Job and mesher

- A followed piece in the job: `{"kind": "followed", "length": L, "stations": [[s, 16 numbers], ...]}` beside today's
  origin/axis/angle/advance pieces (which keep their keys; no `"kind"` means exact).
- `meshsweep.stations` and `_chain`: for a followed piece the transform at a position is interpolated between the
  two rows around it (rotation by the relative rotation's axis and angle, translation linearly in that frame).
  `_join` projects boundary nodes onto the body's faces as today, so the table needs to be accurate only to `TOL`.
- Steps along a followed piece: every Path Size, and no step may turn the section by more than `MIN_TURN` (the
  rotation between consecutive stations), which is today's rule for turned pieces applied to any motion.
- A station at each corner of the body on the piece (`_cuts`): a followed piece has none inside it by construction
  (it ends at joints), so only its ends are stations.
- Grading toward real end faces with a Skin Layer: as today.
- `_swept_box` and `_volume_of`: sample the table.

## 7. Bugs and traps to fix on the way (G5)

1. **Spline-shaped profile refused.** `sweeps._volume_ok` compares OCC's `Volume` with area x path at 1e-6, and
   `sweeps._ring` has its own inline check at the same tolerance; for a solid with a B-spline side face OCC's volume
   is about 0.3 % off (extruded closed spline: 387.44 against 388.66). Extruded and revolved spline profiles, open
   and closed, must be recognised.
2. **Open pipe along line + arc + line hangs.** A rectangle piped (`makePipeShell`, Frenet) along a 20 mm line, a
   90 degree arc of radius 10 and a 20 mm line is recognised (three pieces), then the mesher never returns:
   `_join` -> `_nearest` -> `gmsh.model.getParametrization` prints "Inverse surface mapping could not converge" for
   one point after another. The closed racetrack made the same way meshes. Root cause to be found before fixing;
   if it lies in `getParametrization` on pipe surfaces it also bears on every followed piece, so it is settled in
   Stage 1, before Stage 4 is planned.
3. **Rectangular helix without Frenet mode.** Refused today with "make the pipe with Frenet mode". A followed piece
   covers it; the refusal goes.
4. **A sweep across the conductor.** A rectangle piped along a flat elliptic arc is recognised today as a straight
   extrusion of the curved band through its 3 mm thickness, because that is also a valid sweep and the only one the
   exact pieces see. That default stays (6.2: a body swept today keeps its reading). To sweep it along the
   conductor the user sets the Start face to the conductor's end face; today's recognition then refuses and the
   body is followed. The catalogue tests both readings.

## 8. Tests (G4)

- **Catalogue** (`tests/freecad_addon/test_sweep_catalogue.py`, new): parametrised over kinds of body x profiles.
  - Kinds: extrude, oblique extrude, revolve (90, 180, 360), pipe along line + arc + line (open, Frenet and not),
    closed racetrack, planar spline, 3D spline, helix (Frenet and not), conical helix, flat spiral, twisted straight,
    ellipse arc; and the refusals: taper, loft between different profiles, sharp corner (each transition mode), a
    faceted (STL-like) bar.
  - Profiles: rectangle, disc, ellipse, rounded rectangle, L, tube, half disc, closed spline.
  - For a supported case: recognised with the expected kinds of pieces; meshed in an air box with exit code 0; the
    body's elements are only hexahedra and prisms; no flat or inverted cell; every boundary node within `TOL` of the
    body; the mesh volume within 1 % of the body's; no free faces inside the air (`inner_free_faces`).
  - For a refused case: the expected reason.
  - The slowest cases may be marked so that `pixi run -e addon test-addon` stays usable; all of them run in CI or on
    request (the builder proposes the split).
- **Section items** (in `test_meshsweep.py`, `test_study.py`, `test_rules.py`): each row of 4.2 on a bar, an L and a
  round wire; structured section with picked corners on a rounded rectangle, with and without a Skin Layer; counts on
  one side taken over by the opposite side; a Skin Layer on the section face gives the section of the same Skin Layer
  on the whole body, with uniform steps along the path; the end-face error; the section of a swept bar with items has the same
  elements as the same face with the same items in a 2D job; a swept body without section items gives the same nodes
  as before this work (anti-goal).
- **Closed bodies**: a ring's Section is created, picked, survives a recompute, and its picks reach the job.
- **GUI smoke test**: the start face of a swept bar picked in a Transfinite Body panel (stored as a face pick), with
  a corner (Stage 2); the Section of a ring picked in a Transfinite Edges panel (Stage 3).

## 9. Measurements (2026-11-25)

Scratch scripts and pictures are outside the repo (the session's scratchpad); a summary is in the shared session
notes (`sweep-section-findings.md`).

### 9.1 Today's section mesh

Skin = copper at 20 kHz (0.467 mm, 2 per depth, 3 depths), Section size 0.5, path 0.5. Worst longest / shortest edge.

| Section | Today | 2D / swept |
|---|---|---|
| bar 10 x 4 | graded grid, 288 quads | 2.07 / 2.14 |
| round, r 3 | quad rows + 205 triangles | 2.99 / 3.85 |
| rounded bar 10 x 4, r 1 | 1054 triangles (fillet radius below the skin's depth) | 1.67 / 3.2 |
| L | 1488 triangles | 1.78 / 3.23 |
| tube 4 / 2.5 | skin rows from both sides collide: triangle angles down to 9 degrees | 2.74 / 5.45 |
| any free shape + Recombine | quad angles up to 135 to 176 degrees | up to 8.98 swept |

Gmsh's quasi-structured quads (Surface algorithm 11) give clean but isotropic quads: over 3000 per section with a
skin, swept cells 7 to 19 times longer than wide.

### 9.2 Kinds of body through today's code

Works: extrude of rectangle, disc, ellipse, L, tube, half disc, oblique; revolve 90 / 180 / 360 of rectangle, disc,
L, tube; helix of rectangle and disc in Frenet mode, round helix without (rebuilt); closed racetrack; twisted
straight bar (found as a helix about its own axis).

Fails: see section 7 (items 1 to 4); every spline path, flat spiral and conical helix (refused); taper and loft
(refused, stays so). Not run: bends with L, tube and spline profiles, sharp-corner pipes, rounded-rectangle bodies.

### 9.3 Spike: following the body

Rigid fit to the rails, residual as a fraction of the body's size: twisted bar 9e-8, 3D spline 3e-7, conical helix
1e-8, flat spiral 1e-16 (rectangle) and 7e-9 (disc), round helix 2e-8, line + arc + line 1e-16. A flat S-shaped
spline in Frenet mode 1e-4 (OCC's frame turns over at the inflection): above `TOL` (2.5e-5), so that body is either
refused or exported rebuilt, like today's twisted seams; the builder decides after looking at it. Taper: no rigid fit
(refused, as intended).

## 10. Stages (design call)

| Stage | Content | Done when |
|---|---|---|
| 1 | Catalogue test of what works today; fix 7.1 and 7.2 | catalogue green for today's kinds |
| 2 | Section items on the start face: objects/validation/jobwriter/mesher of section 4, the face pick in the Transfinite Body, Recombine and Skin Layer panels | section-item tests and smoke test green; no-items meshes unchanged |
| 3 | Section face for closed bodies (section 5), GUI gates, smoke test | ring with a structured section meshes |
| 4 | Followed pieces (section 6), 7.3 and 7.4; catalogue extended to all kinds | whole catalogue green |

Each stage is reviewed and merged on a `freecad/<feature>` branch off `main`.

## 11. Decisions and open points

The user's decisions (2026-11-25)
1. The section is defined by the existing mesh items on the start face, then swept (approach A).
2. A closed ring is swept with a user-defined section only through a section that exists first; the Section face of
   section 5 is how it exists.
3. Bodies are supported by their geometry, however they were made; the split into solids with real faces, STL, and
   non-sweeps was accepted ("that covers it").
4. No additions beyond the sweep mesh itself (better automatic section, air grading, preview, turn setting).
5. (2026-11-26) A Skin Layer must accept the cross-section surface, not only the body: it is one of the items that
   define the section. What such a pick does along the path, and how it combines with a whole-body pick, are the
   design calls of 4.2.

Design calls (the user has not ruled on these; say so if any is wrong)
- Keep exact pieces and add followed pieces (3.2), in four stages (10).
- On a structured section, curves without Transfinite Edges get automatic counts and skin grading (4.3).
- An automatic side opposite a side the user fixed copies that side's nodes (4.3).
- (Stage 2, 2026-11-26, the user's ruling) A section with any section item is meshed as a 2D face with those items
  is, whatever its shape: free triangles, quads with a Recombine, a grid only with a Transfinite Body on the section
  (4.3). The automatic grid on four straight sides belongs to a section without items only (withdrawn 2026-11-27:
  there is no automatic grid, see the 2026-11-27 note). (The first build kept
  that grid under a Skin Layer, Recombine, Transfinite Edges or a Mesh Size on the face; the user called it geometry
  detection that overrides their items, and it was removed.)
- (Stage 2, 2026-11-26, the user's ruling) A structured section follows Recombine as a structured 2D face does:
  triangles (so prisms) with a Transfinite Body alone, quads (so hexahedra) with a Recombine on the section face or
  on the whole body. (The first build always recombined it.)
- (withdrawn 2026-11-27 with the automatic grid, see the 2026-11-27 note) (Stage 2, 2026-11-26) The automatic grid
  of a section without items pairs its sides as the code before this work
  did (each curve with the one two after it in the face's boundary order), so its mesh is unchanged. On a face whose
  curves are listed out of loop order (a PartDesign Pad's start face) that is not the true opposite side; a
  structured section (Transfinite Body) pairs the true opposite sides, so its grid can differ slightly there.
- (Stage 2, 2026-11-26) On a structured section, a Transfinite Edges on part of a side made of several curves is a
  mesher error that says to count every curve of that side or none. A structured rounded section with a skin has
  uneven first rows (the nodes are graded along the curved side): the free section with skin rows is the better
  choice there.
- Picks never choose the sweep; only the Start face does. A pick on the end face gets a message that says so (4.1).
- A body that is swept today keeps its direction; following is tried only where today's recognition refuses (6.2).
  So a flat curved band still sweeps through its thickness until the user sets a Start face (section 7, item 4).
- Mesh Size and Refine Near section picks also keep sizing the air beside the start face, as today (4.4).
- A closed ring with no section items is still swept, with today's automatic section (withdrawn 2026-11-27: free
  triangles, and a whole-body Skin Layer follows its Prism layers checkbox, see the 2026-11-27 note 4.3); its Section face is there for
  the items (5).
- Transfinite Edges along the path, tapers, lofts, sharp corners and STL stay out.
- Cut edges of a swept cell in a Symmetric Group are left to the existing seam check (4.6).
- The S-spline in Frenet mode (9.3) and the display of a Section inside a ring (5) are left to the builder.
