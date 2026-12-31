"""Read Wannier k meshes and tie printed bands to the ordered QE k list."""
import math
import re

from .kmesh import format_qe, generate_mesh
from .lattice_math import crystal_kpoint, mesh_index
from .qe_lattice import BOHR_ANGSTROM
from .qe_values import NUMBER_PATTERN as _NUM, number as _float

_FLAGS = re.I | re.M


def _alat(text):
    # The celldm line carries two more decimal places than the PW summary.
    scale = (re.search(r'celldm\(1\)\s*=\s*(' + _NUM + ')', text, re.I) or
             re.search(r'lattice parameter \(alat\)\s*=\s*(' + _NUM + r')\s*a\.u\.', text, re.I))
    if not scale or (alat := _float(scale[1])) <= 0:
        raise ValueError('输出缺少可靠的晶格尺度。')
    return alat * BOHR_ANGSTROM


def _periodic_point(point):
    values = [value % 1 for value in point]
    return tuple(0.0 if min(value, 1 - value) < 1e-8 else round(value, 8) for value in values)


def automatic_points(grid):
    """QE 7.5 kpoint_grid.f90 folds x−NINT(x), including +1/2 to −1/2."""
    return [[x if x < .5 else x - 1 for x in point] for point in generate_mesh(grid)]


def tetrahedra(qe):
    return str(qe.get('system', 'occupations', '')).lower().startswith('tetrahedra')


def nscf_mesh(qe, grid, hybrid):
    """Choose the NSCF card, corresponding unwrapped .win rows and PW symmetry flags."""
    if hybrid:
        # wfcinit.f90 reads the parent's ACEs by index before recalculating
        # them. Preserve the original mesh, order, weights and symmetry flags.
        mesh = _mesh(qe)
        automatic = 'K_POINTS' in qe.cards and qe.cards['K_POINTS'][2] == 'automatic'
        if (not mesh or tuple(mesh[0]) != tuple(grid) or
                any(mesh_index(point, (*grid, 0, 0, 0)) is None for point in mesh[1]) or
                (math.prod(grid) > 1 and (not qe.get('system', 'nosym') or
                                         automatic and not qe.get('system', 'noinv')))):
            raise ValueError('混合泛函 NSCF 必须沿用 SCF 的完整 k 点顺序和 ACE 势。请提供匹配的已有 NSCF，'
                             '或先在所选无偏移网格上以 nosym=.true.、noinv=.true. 运行 SCF。')
        if tetrahedra(qe) and not automatic:
            raise ValueError('四面体占据需要 K_POINTS automatic。请先核对混合泛函 SCF 的网格。')
        return None, automatic_points(grid) if automatic else mesh[1], {}
    symmetry = dict(nosym=True, noinv=True)
    if tetrahedra(qe):
        # setup.f90 rejects tetrahedra on explicit lists. Do not quietly
        # change a metal to fixed occupations or choose a smearing width.
        return 'K_POINTS automatic\n' + ' '.join(map(str, grid)) + ' 0 0 0\n', automatic_points(grid), symmetry
    return format_qe(grid), None, symmetry


def _mesh(qe):
    """Read an actual full tensor-product input mesh, never a path or Gamma hint."""
    if 'K_POINTS' not in qe.cards:
        return None
    start, end, unit = qe.cards['K_POINTS']
    lines = [line.split('!', 1)[0].split() for line in qe.text[start:end].splitlines()]
    lines = [line for line in lines if line]
    if unit == 'automatic':
        if len(lines) != 2 or len(lines[1]) != 6:
            return None
        values = [int(value) for value in lines[1]]
        grid, shift = values[:3], values[3:]
        if min(grid) < 1 or any(value not in (0, 1) for value in shift):
            return None
        points = [tuple(x + offset / (2 * size) for x, offset, size in zip(point, shift, grid))
                  for point in generate_mesh(grid)]
    elif unit == 'crystal':
        count = int(lines[1][0])
        if count < 1 or len(lines) != count + 2 or any(len(line) != 4 for line in lines[2:]):
            return None
        rows = [list(map(_float, line)) for line in lines[2:]]
        if any(row[3] <= 0 or not math.isclose(row[3], rows[0][3], rel_tol=1e-8) for row in rows):
            return None
        points = [row[:3] for row in rows]
    else:
        return None
    normalized = [_periodic_point(point) for point in points]
    axes = [sorted({point[index] for point in normalized}) for index in range(3)]
    grid = [len(axis) for axis in axes]
    if len(set(normalized)) != len(points) or math.prod(grid) != len(points):
        return None
    for axis in axes:
        gaps = [axis[index + 1] - axis[index] for index in range(len(axis) - 1)]
        gaps.append(axis[0] + 1 - axis[-1])
        if any(abs(gap - 1 / len(axis)) > 2e-8 for gap in gaps):
            return None
    return grid, points


def _klist(text, unit, count):
    heading = re.search(r'^\s*' + unit + r'\s*$', text, _FLAGS)
    if heading is None:
        return None
    rows = []
    expression = (r'^\s*k\(\s*(\d+)\s*\)\s*=\s*\(\s*(' + _NUM + r')\s+(' + _NUM +
                  r')\s+(' + _NUM + r')\s*\)\s*,\s*wk\s*=\s*(' + _NUM + r')\s*$')
    for line in text[heading.end():].splitlines():
        if not line.strip() and not rows:
            continue
        match = re.fullmatch(expression, line, re.I)
        if match is None:
            break
        rows.append((int(match[1]), tuple(_float(value) for value in match.groups()[1:4]), _float(match[5])))
    if len(rows) != count or [row[0] for row in rows] != list(range(1, count + 1)):
        return None
    if any(row[2] <= 0 or abs(row[2] - rows[0][2]) > 1e-7 for row in rows):
        return None
    return [row[1] for row in rows]


def _points_match(first, second, tolerance, periodic=False):
    """Match an unordered full mesh in linear time, without reusing a point."""
    if len(first) != len(second) or not first:
        return False
    grid = [len({_periodic_point(p)[i] for p in first}) for i in range(3)]
    if math.prod(grid) != len(first) or max(grid) * tolerance >= .5:
        return False
    # Subtract an actual grid site so arbitrary uniform shifts are allowed.
    origin = first[0]
    mesh = (*grid, 0, 0, 0)

    def key(point):
        return mesh_index([x - start for x, start in zip(point, origin)], mesh,
                          tolerance=max(grid) * tolerance)

    expected = {key(point): point for point in first}
    if None in expected or len(expected) != len(first):
        return False
    for point in second:
        other = expected.pop(key(point), None)
        if other is None or _distance(point, other, periodic) > tolerance:
            return False
    return True


def _distance(first, second, periodic):
    if periodic:
        return math.hypot(*(math.remainder(x-y, 1) for x, y in zip(first, second)))
    return math.dist(first, second)


def _same_kpoint_order(first, second, *, periodic=True):
    return len(first) == len(second) and all(
        _distance(point, other, periodic) <= 2e-6 for point, other in zip(first, second))


def _matches_bands(blocks, points):
    """Compare in print_ks_only order, retaining the actual reciprocal image."""
    return (len(blocks) == len(points) and len({point for point, _ in blocks}) == len(blocks)
            and all(point is not None and math.dist(point, listed) <= .0002
                    for (point, _), listed in zip(blocks, points)))


def _ordered_kpoints(text, qe, count):
    """Read actual QE crystal order, accounting for collinear duplication."""
    marker = re.search(r'number of k points\s*=\s*(\d+)', text, re.I)
    if marker is None:
        return None
    listed_count = int(marker[1])
    spin_count = 2 if qe.spin_mode == 'collinear' else 1
    # QE may print either the unique grid or both identical spin blocks.
    if listed_count not in (count, count * spin_count):
        return None
    listed = text[marker.end():]
    points = _klist(listed, r'cryst\. coord\.', listed_count)
    cartesian = _klist(listed, r'cart\. coord\. in units 2\s*pi/alat', listed_count)
    if cartesian is not None:
        try:
            alat = _alat(text)
            converted = [crystal_kpoint(point, qe.cell, alat) for point in cartesian]
        except (ValueError, ZeroDivisionError):
            return None
        if points is not None and not _same_kpoint_order(points, converted, periodic=False):
            return None
        points = points or converted
    if points is None:
        return None
    if listed_count == 2 * count:
        if not _same_kpoint_order(points[:count], points[count:], periodic=False):
            return None
        points = points[:count]
    return [list(point) for point in points]


def _nscf_input_matches_output(text, qe):
    """A renamed NSCF needs independent band-count and complete mesh evidence."""
    try:
        count = re.search(r'number of Kohn-Sham states\s*=\s*(\d+)', text, re.I)
        if type(qe.nbnd) is not int or qe.nbnd < 1 or not count or qe.nbnd != int(count[1]):
            return False
        mesh = _mesh(qe)
        if mesh is None:
            return False
        _, expected = mesh
        actual = _ordered_kpoints(text, qe, len(expected))
        if actual is None:
            return False
        if qe.cards['K_POINTS'][2] == 'crystal':
            return _same_kpoint_order(expected, actual, periodic=False)
        return _points_match(expected, actual, 2e-6, True)
    except (ValueError, IndexError, TypeError, OverflowError):
        return False
