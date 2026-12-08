"""The rules of the 3D skin layers (meshlayers): the limits that decide where they are made, and the mitre direction
of a surface node. Plain numpy, for the mesher process and the tests alike; no gmsh and no CAD module here."""

import numpy as np

SHARP_DEG = 45  # two real faces with less material than this between them make a sharp edge
TIP_DEG = 60  # a cone's apex with a full angle under this is a tip
CUT_DEG = 30  # a cut face meeting a real face at less than this
RESIDUAL = 0.2  # a vertex whose mitre (mitre's residual) is above this is a corner the layers cannot keep the depth of


def mitre(normals, rhs):
    """The direction d (3,) that moves a surface node to depth 1 under each of its real faces and keeps it in each of
    its cut faces: normals (k, 3) the faces' outward unit normals at the node, rhs (k,) 1.0 for a real face and 0.0
    for a cut; the minimum-norm least-squares solution of normals @ d = rhs. Returns (d, residual), residual the
    largest |normals @ d - rhs|."""
    A, b = np.asarray(normals, dtype=float), np.asarray(rhs, dtype=float)
    d = np.linalg.lstsq(A, b, rcond=1e-6)[0]
    return d, float(np.abs(A @ d - b).max())
