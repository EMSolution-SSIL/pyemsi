# Swept section mesh, Stage 1: sweep catalogue and two fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A permanent test that builds every kind of swept body the add-on accepts today, recognises it, meshes it and checks the mesh; and the two bugs it exposed fixed: bodies with a spline-shaped profile are refused, and an open pipe along line + arc + line never finishes meshing.

**Architecture:** A test-only module builds the bodies with FreeCAD's Part API (the same OCC calls the Part and PartDesign features make) from a table of kinds x profiles with the expected result of each. One test runs `sweeps.recognise_body` on every case; a second writes a mesher job for every swept case (body in an air box), runs `mesher.py` and checks the mesh. The two fixes are small and local: a volume tolerance in `sweeps.py`, and one condition in `meshsweep._nearest`.

**Tech Stack:** Python 3.11, FreeCAD 1.1 (Part), gmsh 4.15.2, numpy, pytest, pixi.

**Spec:** `docs/superpowers/specs/2026-11-25-swept-section-mesh-design.md`: goals G4 and G5, section 7 items 1 and 2, section 8 (Catalogue), section 10 Stage 1. Stages 2 to 4 get their own plans.

## Global Constraints

- **Branch:** `freecad/swept-section` off `main`. Commit the spec and this plan first if they are not committed yet.
- **Environment:** pixi only. Tests: `pixi run -e addon pytest tests/freecad_addon/<file> -q -p no:cacheprovider`; the whole add-on suite: `pixi run -e addon test-addon`.
- **Mesher modules** (`meshsweep.py`) never import FreeCAD and import their siblings by plain module name. `sweeps.py` stays GUI-free.
- **Formatting:** Ruff, line length 120. `pixi run format`, then revert its change to `freecad_addon/emsolution/highlight.py` if it made one. Never sort or reorder imports. `pixi run lint` must pass.
- **Unchanged mesh (spec anti-goal):** every existing test in `tests/freecad_addon` passes without being edited. A swept body that meshes today gets the same nodes after this stage.
- **No expectation is edited to make a test pass.** The expected results below marked *verified* were measured on `main` (31bf6b3) on 2026-11-25. Those marked *unverified* were not run: if one comes out differently, stop and report the case and its actual result; do not change the table on your own.
- **Refusal texts** are the constants of `sweeps.py` (`NO_END`, `PATH`, `TWISTS`, `SIDE_FACE`, `VOLUME`, `NO_AXIS`); tests compare against the constants, not copies of the strings.

## Review Focus

Each line is pinned by a test in the task named.

1. A body that is not at the origin or along Z (every catalogue body is built at the origin): a moved and turned bend is recognised with the same pieces and meshes. Task 1 and Task 4.
2. A very large or very small body (the tolerances are relative to the body's size): the bend scaled by 50 and by 0.02 is recognised and meshes. Task 1 and Task 4.
3. A swept body with a Skin Layer (the catalogue's default job has none): the bend with a skin meshes, hexahedra only. Task 4.
4. A body of two solids (a compound of two bars): both are recognised and meshed. Task 1 and Task 3.
5. A Start face given by the user (the catalogue lets the recogniser choose): the bend recognised from its far end face has the same pieces in reverse. Task 1.

---

### Task 1: The catalogue and its recognition test

**Files:**
- Create: `tests/freecad_addon/sweep_catalogue.py`
- Create: `tests/freecad_addon/test_sweep_catalogue.py`

**Interfaces:**
- Produces, in `sweep_catalogue.py`:
  - `PROFILES: dict[str, Callable[[float], list[Part.Wire]]]` (the argument is a scale factor; first wire the outline, further wires holes), in the XY plane about the origin.
  - `KINDS: dict[str, Callable[[list[Part.Wire]], Part.Shape]]`.
  - `Case = namedtuple("Case", "kind profile scale expect later")`. `expect` is a pieces text (below) or a refusal constant of `sweeps`. `later` is True for a case Stage 4 will change.
  - `CASES: list[Case]`, `case_id(case) -> str` (`"bend-rect"`), `build(case) -> Part.Shape`.
  - `pieces_text(sweep: sweeps.Sweep) -> str`: the piece kinds joined by `+` (`straight` for angle 0, `turn` for advance 0, else `helix`), then ` closed` when `sweep.closed`, then ` rebuild` when `sweep.rebuild`. Example: `"straight+turn+straight+turn closed"`.
  - `placed(shape, point, tangent, x=None) -> Part.Shape` and `pipe(wires, path, frenet=True, transition=0, x=None) -> Part.Shape`.

- [ ] **Step 1: Write `sweep_catalogue.py`**

Profiles at scale 1 (every length times the scale):

| Name | Shape |
|---|---|
| `rect` | 6 x 3 rectangle |
| `disc` | circle, radius 1.5 |
| `ellipse` | radii 3 and 1.5 |
| `rounded` | 6 x 3 rectangle with corner radius 0.8, built from four lines and four `Part.Arc` (not `makeFillet`, which fails on a face) |
| `L` | polygon (-3,-3) (3,-3) (3,-1) (-1,-1) (-1,3) (-3,3) |
| `tube` | circles of radius 2 and 1.2 |
| `dee` | `Part.Arc((0,-2), (2,0), (0,2))` closed by a line |
| `spline` | periodic `Part.BSplineCurve.interpolate` through 12 points at angles t = 2πk/12: (3 cos t · f, 2 sin t · f), f = 1 + 0.25 cos 3t |

Kinds. A path starts at the origin heading +Z unless said; the profile is put square to the path's start by `placed`.

| Name | Body |
|---|---|
| `extrude` | face extruded by (0, 0, 20) |
| `oblique` | face extruded by (4, 0, 20) |
| `revolve90`, `revolve180`, `revolve270`, `ring` | face turned into the XZ plane (rotate 90° about X), moved to x = 10, revolved about Z by 90, 180, 270, 360 |
| `bend`, `bend_nofrenet` | `pipe` along: line (0,0,0)-(0,0,20); `Part.Arc` (0,0,20), (10 - 10 cos 45°, 0, 20 + 10 sin 45°), (10,0,30); line (10,0,30)-(30,0,30) |
| `racetrack` | `pipe` (Frenet, x = (0,1,0)) along the closed wire: line (0,0,0)-(0,0,20); arc (0,0,20), (8,0,28), (16,0,20); line (16,0,20)-(16,0,0); arc (16,0,0), (8,0,-8), (0,0,0) |
| `helix`, `helix_nofrenet` | `pipe` (x = (1,0,0)) along `Part.makeHelix(6, 12, 10)` |
| `twisted` | `MakePipeShell` on the line (0,0,0)-(0,0,20), Frenet off, `setAuxiliarySpine(Part.Wire(Part.makeHelix(80, 20, 5)), True, 0)` |
| `spline2d`, `spline2d_nofrenet` | `pipe` along `BSplineCurve.interpolate([(0,0,0), (2,0,10), (8,0,20), (10,0,30)], InitialTangent=(0,0,1), FinalTangent=(0,0,1))` |
| `spline3d`, `spline3d_nofrenet` | `pipe` along `interpolate([(0,0,0), (3,2,10), (8,8,18), (6,14,28), (0,16,40)], InitialTangent=(0,0,1))` |
| `conical_helix` | `pipe` (x = (1,0,0)) along `Part.makeHelix(6, 12, 10, 15)` |
| `spiral` | `pipe` (x = (0,0,1)) along `interpolate` of 49 points, k = 0..48: radius 6 + 5k/24, angle 2πk/24, z = 0 |
| `ellipse_arc` | `pipe` along `Part.Ellipse((15,0,0), 15, 8).toShape(π, 1.5π)` |
| `taper` | `Part.makeLoft([wire, wire scaled 0.6 and moved to z = 20], True, True)`, holes cut out |
| `loft` | `Part.makeLoft([rect outline, disc outline at z = 20], True, False)`; the profile argument is ignored |
| `moved_bend` | `bend`, then `rotate((1,2,3), (1,1,0), 37)` and `translate((50,-30,20))` |
| `two_bars` | `Part.makeCompound` of `extrude` and a copy of it translated by (20, 0, 0) |

The two helpers, since their details are not obvious:

```python
def placed(shape, point, tangent, x=None):
    """shape (made in XY about the origin) with its normal Z along tangent at point, its X along x if given."""
    t = App.Vector(tangent).normalize()
    if x is None:
        rot = App.Rotation(App.Vector(0, 0, 1), t)
    else:
        xx = App.Vector(x) - t * t.dot(App.Vector(x))
        xx.normalize()
        rot = App.Rotation(xx, t.cross(xx), t, "ZXY")
    out = shape.copy()
    out.Placement = App.Placement(App.Vector(point), rot)
    return out


def pipe(wires, path, frenet=True, transition=0, x=None):
    """The solid of each wire piped along path (Part.BRepOffsetAPI.MakePipeShell), the holes cut from the first."""
    edge = path.Edges[0]
    point, tangent = edge.valueAt(edge.FirstParameter), edge.tangentAt(edge.FirstParameter)
    solids = []
    for w in wires:
        shell = Part.BRepOffsetAPI.MakePipeShell(path)
        shell.setFrenetMode(frenet)
        shell.setTransitionMode(transition)
        shell.add(placed(w, point, tangent, x))
        shell.build()
        shell.makeSolid()
        solids.append(shell.shape())
    out = solids[0]
    for hole in solids[1:]:
        out = out.cut(hole)
    return out.Solids[0]
```

`CASES` (kind, profile, scale, expect, later). *v* = verified, *u* = unverified (see Global Constraints).

| Kind | Profiles | Scale | Expect | |
|---|---|---|---|---|
| `extrude` | rect, disc, ellipse, L, tube, dee | 1 | `straight` | v |
| `extrude` | rounded | 1 | `straight` | u |
| `oblique` | rect | 1 | `straight` | v |
| `revolve90` | rect | 1 | `turn` | v |
| `revolve180` | L | 1 | `turn` | v |
| `ring` | rect, disc, tube | 1 | `turn closed` | v |
| `twisted` | rect, L | 1 | `helix` | v |
| `bend` | rect | 1 | `straight+turn+straight` | v |
| `bend` | disc, L, tube, rounded | 1 | `straight+turn+straight` | u |
| `bend_nofrenet` | rect, disc | 1 | `straight+turn+straight` | u |
| `moved_bend` | rect | 1 | `straight+turn+straight` | u |
| `bend` | rect | 50 and 0.02 | `straight+turn+straight` | u |
| `racetrack` | rect (scale 0.5), disc (scale 0.6) | | `straight+turn+straight+turn closed` | v |
| `helix` | rect (0.25), disc (0.5) | | `helix` | v |
| `helix_nofrenet` | disc (0.5) | | `helix rebuild` | v |
| `helix_nofrenet` | rect (0.25) | | `sweeps.TWISTS`, later | v |
| `two_bars` | rect | 1 | `straight` for each of its two solids | u |
| `spline2d` | rect | 1 | `sweeps.SIDE_FACE`, later | v |
| `spline2d` | disc | 1 | `sweeps.NO_END`, later | v |
| `spline2d_nofrenet` | rect | 1 | `sweeps.SIDE_FACE`, later | v |
| `spline3d`, `spline3d_nofrenet` | rect | 1 | `sweeps.NO_END`, later | v |
| `spline3d_nofrenet` | disc | 1 | `sweeps.PATH`, later | v |
| `conical_helix` | rect (0.25) | | `sweeps.NO_END`, later | v |
| `spiral` | rect (0.25) | | `sweeps.NO_END`, later | v |
| `spiral` | disc (0.5) | | `sweeps.PATH`, later | v |
| `ellipse_arc` | rect | 1 | `straight`, later (it is swept through its 3 mm thickness: spec section 7 item 4) | v |
| `taper` | rect, disc | 1 | `sweeps.NO_END` | v |
| `loft` | rect | 1 | `sweeps.NO_END` | v |

The verified runs of the scaled cases used profiles of slightly different sizes (rectangle 1.5 x 1 on the helices and
spiral, 3 x 2 on the racetrack; discs of radius 0.8 and 1): the same kinds of body, so the same result is expected.

The spline-profile cases are added in Task 2.

- [ ] **Step 2: Write the recognition tests in `test_sweep_catalogue.py`**

```python
@pytest.mark.parametrize("case", CASES, ids=case_id)
def test_recognised(case):
    result = sweeps.recognise_body(build(case))
    if isinstance(case.expect, str) and case.expect in REFUSALS:  # REFUSALS: the sweeps constants
        assert isinstance(result, str) and result.endswith(case.expect)
    else:
        assert not isinstance(result, str), result
        assert [pieces_text(s) for s in result] == [case.expect] * len(result)


def test_two_bars_are_two_sweeps():
    assert len(sweeps.recognise_body(build(Case("two_bars", "rect", 1.0, "straight", False)))) == 2


def test_bend_from_its_far_end():  # Review Focus 5
    solid = build(Case("bend", "rect", 1.0, "straight+turn+straight", False))
    forward = sweeps.recognise_body(solid)[0]
    back = sweeps.recognise_body(solid, [forward.end])[0]
    assert back.profile == forward.end and back.end == forward.profile
    assert pieces_text(back) == "straight+turn+straight"
    assert [round(p.advance, 6) for p in back.pieces] == [round(p.advance, 6) for p in forward.pieces][::-1]
```

- [ ] **Step 3: Run**

Run: `pixi run -e addon pytest tests/freecad_addon/test_sweep_catalogue.py -q -p no:cacheprovider`
Expected: every verified case passes. An unverified case that fails: stop and report it (Global Constraints).

- [ ] **Step 4: Lint and commit**

```bash
pixi run format
pixi run lint
git add tests/freecad_addon/sweep_catalogue.py tests/freecad_addon/test_sweep_catalogue.py
git commit -m "FreeCAD add-on: catalogue of swept bodies, recognition test"
```

---

### Task 2: Bodies with a spline-shaped profile are recognised

OCC's `Shape.Volume` of a solid with a free-form side face is 0.3 to 0.9 % off (measured: the `spline` profile extruded 20 mm gives 387.44 against area x length 388.66; revolved 360° at radius 10 gives 1213.1 against 1222.9; the value is the same every time the solid is made). `sweeps._volume_ok` and the inline check in `sweeps._ring` compare at `tol` = 1e-6, so these bodies are refused with `VOLUME`.

**Files:**
- Modify: `freecad_addon/emsolution/sweeps.py` (`_volume_ok` near line 538, `_ring` near line 478, the constants near line 45)
- Modify: `tests/freecad_addon/sweep_catalogue.py`, `tests/freecad_addon/test_sweeps.py`

**Interfaces:**
- Produces: `sweeps.FREE_FORM_VOLUME = 2e-2`; `sweeps._volume_ok(solid, volume, pieces, tol)` keeps its signature.

- [ ] **Step 1: Add the failing cases to `CASES`**

| Kind | Profile | Expect | |
|---|---|---|---|
| `extrude` | spline | `straight` | fails today with `VOLUME` |
| `revolve270` | spline | `turn` | fails today with `VOLUME` |
| `ring` | spline | `turn closed` | unverified today; expected to fail in `_ring` |
| `bend` | spline | `straight+turn+straight` | unverified |

And in `test_sweeps.py`, so that the tolerance cannot leak to ordinary bodies:

```python
def test_volume_tolerance_stays_tight_without_free_form_faces(self):
    box = Part.makeBox(10, 4, 40)
    notched = box.cut(Part.makeBox(1, 1, 1, App.Vector(0, 0, 20)))  # 1 mm3 of 1600: 6e-4, far above 1e-6
    self.assertFalse(sweeps._volume_ok(notched, box.Volume, [sweeps.Piece((5, 2, 0), (0, 0, 1), 0, 40.0)], 1e-6))
```

- [ ] **Step 2: Run to see them fail**

Run: `pixi run -e addon pytest tests/freecad_addon/test_sweep_catalogue.py -q -p no:cacheprovider -k spline`
Expected: `extrude-spline` and `revolve270-spline` fail with "its volume is not the start face swept to the end face".

- [ ] **Step 3: Loosen the volume check for free-form solids only**

In `_volume_ok`: when any face of `solid` has a surface that is not a `Part.Plane`, `Part.Cylinder`, `Part.Cone`, `Part.Sphere` or `Part.Toroid`, use `max(tol, FREE_FORM_VOLUME)`. Replace the inline comparison in `_ring` by `_volume_ok(solid, _swept_volume(face, piece), [piece], tol)`. Add `FREE_FORM_VOLUME` beside `HELIX_VOLUME` with a comment giving the measured error above.

- [ ] **Step 4: Run**

Run: `pixi run -e addon pytest tests/freecad_addon/test_sweep_catalogue.py tests/freecad_addon/test_sweeps.py -q -p no:cacheprovider`
Expected: all pass (the unverified `ring-spline` and `bend-spline` too; if one fails for another reason, stop and report).

- [ ] **Step 5: Lint and commit**

```bash
pixi run format
pixi run lint
git add freecad_addon/emsolution/sweeps.py tests/freecad_addon/sweep_catalogue.py tests/freecad_addon/test_sweeps.py
git commit -m "FreeCAD add-on: recognise swept bodies with a spline-shaped profile"
```

---

### Task 3: Mesh every swept case that meshes today

**Files:**
- Modify: `tests/freecad_addon/sweep_catalogue.py` (the job writer and the mesh reader)
- Modify: `tests/freecad_addon/test_sweep_catalogue.py`

**Interfaces:**
- Consumes: `CASES`, `build`, `case_id` (Task 1); `MESHER`, `inner_free_faces` from `tests/freecad_addon/test_mesher.py`; `meshsweep.TOL`, with `meshsweep` imported the way `tests/freecad_addon/test_meshsweep.py` imports it (the mesher's folder on `sys.path`).
- Produces, in `sweep_catalogue.py`:
  - `mesh_case(shape, folder, skin=None, timeout=180) -> MeshResult`, where `MeshResult = namedtuple("MeshResult", "returncode output seconds types min_sj volume off free")`:
    - `output`: the mesher's stdout and stderr together;
    - `types`: the set of gmsh element names in the body's physical groups (`"Hexahedron 8"`, `"Prism 6"`, ...);
    - `min_sj`: the smallest `gmsh.model.mesh.getElementQualities(tags, "minSJ")` of the body's elements;
    - `volume`: the sum of `getElementQualities(tags, "volume")` of the body's elements;
    - `off`: the largest distance from the body's shell (`shape.Shells`, `distToShape`) of up to 200 evenly picked nodes of the body's boundary faces, divided by the shape's bounding-box diagonal;
    - `free`: `len(inner_free_faces(air box))`.
  - A timeout gives `returncode = None` and the other mesh fields `None`.

- [ ] **Step 1: Write `mesh_case`**

The job, in `folder` (with a `geometry` sub-folder), as `jobwriter` writes it for one swept body in air:
- `sweeps.recognise_body(shape)`, then `sweeps.rebuilt_shape(shape, result)` exported to `geometry/vol_1.brep` (a compound of two solids is one volume entry, MAT_ID 1, size `0.35 * d`, where `d` is the smaller side of the first solid's profile face bounding box).
- One swept entry: `name "Body"`, `mat_id 1`, `path_size 4 * section_size`, `section_size 0.25 * d`, `recombine False`, `skin` as given, and per solid `{"profile": "geometry/sweep_1_<k>.brep", "closed": sweep.closed, "pieces": [...]}` with each piece's `origin`, `axis`, `angle`, `advance` as lists and floats.
- Air: a box around the shape's bounding box padded by half its diagonal on every side, written to `geometry/air.brep`, `{"name": "Air", "mat_id": 2, "file": "geometry/air.brep", "size": 0.25 * diagonal}`.
- `model_name "Model"`, `mesh_file <folder>/pre_geom.msh`, `volumes`, `surfaces []`, `sizes []`, `air`, `swept`.

Run `[sys.executable, MESHER, job_path]` with `subprocess.run(..., capture_output=True, timeout=timeout)`; read `pre_geom.msh` with gmsh for the fields above (finalize gmsh afterwards).

- [ ] **Step 2: Write the mesh test**

```python
MESHED = [c for c in CASES if c.expect not in REFUSALS and not c.later]


@pytest.mark.parametrize("case", MESHED, ids=case_id)
def test_meshed(case, tmp_path):
    shape = build(case)
    r = mesh_case(shape, str(tmp_path))
    assert r.returncode == 0, r.output[-2000:]
    assert r.types <= {"Hexahedron 8", "Prism 6"} and r.types
    assert r.min_sj > 0
    assert r.off <= meshsweep.TOL
    assert abs(r.volume - shape.Volume) <= 0.06 * shape.Volume
    assert r.free == 0
```

The spec asks for 1 % on the volume. At these coarse sizes the straight edges across a round section alone lose about 4 %, and OCC's own volume is up to 0.9 % off on spline bodies (Task 2), so the test uses 6 % and catches a missing piece or a wrong path, not chord error. (A deviation from the spec's number; tell the user in the stage report.)

For this task, leave out of `MESHED` the kinds `bend`, `bend_nofrenet` and `moved_bend` (Task 4) and every case with the `spline` or `rounded` profile (Task 5).

- [ ] **Step 3: Run**

Run: `pixi run -e addon pytest tests/freecad_addon/test_sweep_catalogue.py -q -p no:cacheprovider -n auto -k meshed`
Expected: all pass. On 2026-11-25 these kinds meshed as a body alone (no air): extrude, oblique, revolve, ring, twisted, racetrack, helix. With the air box they were not run: a failure here is a finding. Debug it with superpowers:systematic-debugging; fix it in this task only if the cause is in the test's job; a cause in the add-on is reported, not patched here.

- [ ] **Step 4: Lint and commit**

```bash
pixi run format
pixi run lint
git add tests/freecad_addon/sweep_catalogue.py tests/freecad_addon/test_sweep_catalogue.py
git commit -m "FreeCAD add-on: catalogue of swept bodies, mesh test"
```

---

### Task 4: An open pipe bend meshes

`meshsweep._nearest` asks gmsh for the surface parameters (`getParametrization`) of every point on every face. For a point that lies on a face's surface but far outside the face itself, gmsh's inverse mapping does not converge: about 30 ms and 25 log lines per point ("Inverse surface mapping could not converge"). The piped bend has coplanar flat faces in its three pieces (plane, flat ring sector, plane), so thousands of nodes of one piece are asked on the faces of the others and the mesher does not finish in ten minutes. Measured with the condition below in place: the `bend-rect` body alone meshes in 3.4 s.

The parameters are only used for nodes that lie on the face (`_join` reads `u[on]` with `on = dist < tol`; the other callers, `_profile`, `_transforms`, `apply_swept` and `surface_of`, read the tag, distance or point). Check that this still holds before changing it.

**Files:**
- Modify: `freecad_addon/emsolution/meshsweep.py` (`_nearest`, near line 421)
- Modify: `tests/freecad_addon/test_meshsweep.py`, `tests/freecad_addon/test_sweep_catalogue.py`

**Interfaces:**
- `_nearest(dim, tags, points, tol)` keeps its signature and its first three results. Its fourth result (the parameters) is now filled only for the points that lie on their nearest entity within `tol`; the others stay 0.

- [ ] **Step 1: Write the failing tests**

In `test_meshsweep.py`:

```python
def test_nearest_asks_parameters_only_on_the_face(monkeypatch):
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        near = gmsh.model.occ.addRectangle(0, 0, 0, 1, 1)
        far = gmsh.model.occ.addRectangle(10, 0, 0, 1, 1)  # coplanar with near
        gmsh.model.occ.synchronize()
        asked = []
        real = gmsh.model.getParametrization
        monkeypatch.setattr(gmsh.model, "getParametrization", lambda d, t, x: asked.append((t, len(x) // 3)) or real(d, t, x))
        points = [[10.25, 0.5, 0], [10.75, 0.5, 0]]
        tag, dist, xyz, par = meshsweep._nearest(2, [near, far], points, 1e-6)
        assert tag.tolist() == [far, far] and (dist < 1e-9).all()
        assert asked == [(far, 2)]
        assert np.allclose(par, np.reshape(real(2, far, np.ravel(points).tolist()), (-1, 2)))
    finally:
        gmsh.finalize()
```

In `test_sweep_catalogue.py`, put the `bend`, `bend_nofrenet` and `moved_bend` cases (not the `spline` and `rounded` profiles) back into `MESHED`, and add:

```python
def test_bend_meshes_without_failed_lookups(tmp_path):
    r = mesh_case(build(Case("bend", "rect", 1.0, "straight+turn+straight", False)), str(tmp_path), timeout=120)
    assert r.returncode == 0, (r.output or "timeout")[-2000:]
    assert "could not converge" not in r.output
    assert r.seconds < 60


def test_bend_with_a_skin_is_hexahedra(tmp_path):  # Review Focus 3
    skin = {"depth": 0.4, "per_depth": 2.0, "layer": 3.0}
    r = mesh_case(build(Case("bend", "rect", 1.0, "straight+turn+straight", False)), str(tmp_path), skin=skin)
    assert r.returncode == 0, r.output[-2000:]
    assert r.types == {"Hexahedron 8"} and r.min_sj > 0 and r.free == 0
```

- [ ] **Step 2: Run to see them fail**

Run: `pixi run -e addon pytest tests/freecad_addon/test_meshsweep.py -q -p no:cacheprovider -k nearest_asks` and `pixi run -e addon pytest tests/freecad_addon/test_sweep_catalogue.py -q -p no:cacheprovider -k bend_meshes`
Expected: the first fails on `asked` (both faces are asked, with both points); the second fails with a timeout after 120 s.

- [ ] **Step 3: Ask for parameters only where they are used**

In `_nearest`, inside the loop over `tags`, call `gmsh.model.getParametrization` only for the points with `better & inside & (d < tol)` (the face wins the point, the point is in the face's bounding box, and it lies on the face), and write only those rows of `par`. The closest points, the ranking and the other three results stay exactly as they are. Update the docstring: the parameters are those of the points on their entity; the rest are 0.

- [ ] **Step 4: Run**

Run: `pixi run -e addon pytest tests/freecad_addon/test_meshsweep.py tests/freecad_addon/test_sweep_catalogue.py -q -p no:cacheprovider -n auto`
Expected: all pass, the scaled bends (50 and 0.02) and `moved_bend` included (Review Focus 1 and 2). If "could not converge" is still in the bend's output, find which call makes it (wrap `gmsh.model.getParametrization` and print the caller and the point) before changing anything else.

- [ ] **Step 5: The whole add-on suite, then lint and commit**

Run: `pixi run -e addon test-addon`
Expected: all pass, no existing test edited.

```bash
pixi run format
pixi run lint
git add freecad_addon/emsolution/meshsweep.py tests/freecad_addon/test_meshsweep.py tests/freecad_addon/test_sweep_catalogue.py
git commit -m "FreeCAD add-on: swept mesh asks surface parameters only for nodes on the face"
```

---

### Task 5: The profiles not run yet: spline and rounded

Bodies with the `spline` profile were refused before Task 2, and the `rounded` profile was never run, so the mesher has not seen either. This task is the gate that they mesh.

**Files:**
- Modify: `tests/freecad_addon/test_sweep_catalogue.py`
- Modify, only if a cause is found there: `freecad_addon/emsolution/meshsweep.py`

- [ ] **Step 1: Put the `spline` and `rounded` cases back into `MESHED`**

`MESHED` is then every case whose `expect` is not a refusal and that is not `later`.

- [ ] **Step 2: Run**

Run: `pixi run -e addon pytest tests/freecad_addon/test_sweep_catalogue.py -q -p no:cacheprovider -n auto -k "spline or rounded"`
Expected: unknown. Each case that passes is done.

- [ ] **Step 3: For each case that fails**

Use superpowers:systematic-debugging to find the cause. Then:
- a cause that is one local defect in `meshsweep.py` (as Task 4's was): write a failing unit test for it in `test_meshsweep.py`, fix it, and re-run the whole add-on suite;
- anything larger (a redesign of `_join`, a change in what `sweeps.py` exports): stop and report the case, the mesher's output and the cause. Mark the case `pytest.mark.xfail(strict=True, reason=<the cause>)` so the suite is green and the gap is visible.

- [ ] **Step 4: The whole add-on suite, then lint and commit**

Run: `pixi run -e addon test-addon`
Expected: all pass.

```bash
pixi run format
pixi run lint
git add -A tests/freecad_addon freecad_addon/emsolution
git commit -m "FreeCAD add-on: catalogue covers spline and rounded profiles"
```

- [ ] **Step 5: Stage report**

Write for the user: the cases in the catalogue and how each ends (swept, refused, xfail), the time `test_sweep_catalogue.py` adds to `test-addon`, the 6 % volume limit against the spec's 1 % (Task 3), and anything that stopped a step. If the catalogue adds more than about two minutes to `test-addon`, propose which cases to mark slow; do not mark them without the user's word.
