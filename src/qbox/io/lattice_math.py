"""Three-dimensional row-vector lattice operations, without optional packages."""
import math


def cross(a, b):
    return (a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0])


def dot(a, b):
    return a[0]*b[0] + a[1]*b[1] + a[2]*b[2]


def determinant(cell):
    """Signed cell volume. The sign matters for handedness and inversion."""
    a, b, c = cell
    return dot(a, cross(b, c))


def dual_basis(cell, *, scale=1.0, minimum=0.0):
    """Rows of scale * A^(-T). Set scale=2π for reciprocal lattice vectors."""
    a, b, c = cell
    bc = cross(b, c)
    volume = dot(a, bc)
    if not math.isfinite(volume) or volume == 0 or abs(volume) < minimum:
        raise ValueError("晶格矩阵不可逆或体积过小")
    return tuple(tuple(x / volume * scale for x in row)
                 for row in (bc, cross(c, a), cross(a, b)))


def fractional(position, cell):
    return tuple(dot(position, axis) for axis in dual_basis(cell))


def crystal_kpoint(point, cell, alat):
    """Convert a QE Cartesian k vector in 2π/alat to fractional reciprocal axes.

    A has direct vectors as rows. The 2π in G = 2π A^(-T) cancels exactly.
    Supply alat and the direct cell in the same length unit.
    """
    return tuple(dot(point, row) / alat for row in cell)


def mesh_index(point, mesh, *, tolerance=2e-6):
    """Periodic indices for a fractional k point on QE's shifted MP grid."""
    indices = []
    for x, n, shift in zip(point, mesh[:3], mesh[3:], strict=True):
        scaled = n * x - shift / 2
        nearest = round(scaled)
        if abs(scaled - nearest) > tolerance:
            return None
        indices.append(nearest % n)
    return tuple(indices)
