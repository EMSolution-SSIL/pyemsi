"""The rules of the 3D skin layers (meshlayers): the limits that decide where they are made, the material angle at an
edge, the mitre direction of a surface node, and the mesher's notes for a body that gets none. Plain numpy, for the
mesher process and the tests alike; no gmsh and no CAD module here."""

import math

import numpy as np

SHARP_DEG = 30  # two real faces with less material than this between them make a sharp edge
TIP_DEG = 80  # a cone's apex with a full angle under this is a tip
CUT_DEG = 30  # a cut face meeting a real face more than this off square
RESIDUAL = 0.2  # a vertex whose mitre (mitre's residual) is above this is a corner the layers cannot keep the depth of

# what the mesher notes for a body without layers, after "MAT_ID m" (meshlayers.apply_layers)
REASONS = {
    "sharp": f"has an edge sharper than {SHARP_DEG}°",
    "tip": f"has a cone tip sharper than {TIP_DEG}°",
    "corner": "has a corner where the layers cannot keep their depth",
    "cut": f"is cut by a curved face or at less than {CUT_DEG}° to its surface",
    "shared": "has two cuts meeting on an edge it shares with another body",
    "periodic": "is cut by a periodic boundary",
}


def material_angle(n_a, n_b, into_a):
    """The degrees of material (0 to 360) between faces a and b at a point of their shared edge: n_a, n_b their outward
    unit normals there, into_a a unit vector in face a's plane pointing from the edge into face a. 90 at a box edge, 270
    at the inner edge of an L-block, 180 where the two faces meet smoothly."""
    u, v = np.asarray(into_a, dtype=float), -np.asarray(n_a, dtype=float)  # face a, and the material's side of it
    n_b = np.asarray(n_b, dtype=float)
    # face b lies at the angle t from u toward v, its outward normal at t + 90 degrees: n_b = -sin(t) u + cos(t) v
    return math.degrees(math.atan2(-float(n_b @ u), float(n_b @ v))) % 360


def mitre(normals, rhs):
    """The direction d (3,) that moves a surface node to depth 1 under each of its real faces and keeps it in each of
    its cut faces: normals (k, 3) the faces' outward unit normals at the node, rhs (k,) 1.0 for a real face and 0.0
    for a cut; the minimum-norm least-squares solution of normals @ d = rhs. Returns (d, residual), residual the
    largest |normals @ d - rhs|."""
    A, b = np.asarray(normals, dtype=float), np.asarray(rhs, dtype=float)
    d = np.linalg.lstsq(A, b, rcond=1e-6)[0]
    return d, float(np.abs(A @ d - b).max())
