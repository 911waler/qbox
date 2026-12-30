"""Generate a QE K_POINTS crystal_b path from a CIF file."""

import argparse
import math
import re
import sys
import warnings



def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="从 CIF 文件生成 Quantum ESPRESSO K_POINTS {crystal_b} 高对称路径。"
    )
    parser.add_argument("cif", nargs="?", help="输入 CIF 文件路径")
    parser.add_argument("--qe-structure", help="实际 QE 输入/结构快照；使用其中的晶胞、原子和物种标签")
    parser.add_argument(
        "-n",
        "--points",
        default=20,
        type=int,
        help="每段高对称路径的插值点数，默认：20",
    )
    parser.add_argument(
        "--mode",
        choices=("fixed", "spacing"),
        default="fixed",
        help="K 路径采样方式：fixed 为每段固定插值点数；spacing 为按倒空间间距自动决定每段点数。",
    )
    parser.add_argument(
        "--spacing",
        default=0.02,
        type=float,
        help="--mode spacing 时使用的目标 K 点间距，单位 1/Angstrom，默认：0.02",
    )
    return parser.parse_args(argv)


def load_crystal_structure(cif_path):
    from qbox.io.cif_structure import load_ordered_cif
    return load_ordered_cif(cif_path).seekpath_cell()


# Compatibility entry points share strict semantics instead of swallowing a
# semantic error and trying a more permissive reader.
load_with_basic_cif = load_crystal_structure
load_with_pymatgen = load_crystal_structure
load_with_ase = load_crystal_structure


def _read_qe_snapshot(path):
    """Read full QE input or sparse Multiwfn snapshot without SCF-only rules."""
    from pathlib import Path
    from qbox.io.phonon_inputs import _parse, _number, _integer, _fractional
    from qbox.io.qe_lattice import build_cell, BOHR_ANGSTROM
    from qbox.io.cif_structure import validate_geometry
    namelists, cards = _parse(Path(path).read_text(encoding='utf-8'))
    system = namelists.get('system', {})
    nat = _integer(system.get('nat'), 'nat')
    cell_card = cards.get('CELL_PARAMETERS')
    rows = None
    if cell_card:
        if len(cell_card[1]) != 3 or any(len(row.split()) != 3 for row in cell_card[1]):
            raise ValueError('CELL_PARAMETERS must have three complete vectors')
        rows = [[_number(value,'cell coordinate') for value in row.split()] for row in cell_card[1]]
    cell = tuple(tuple(row) for row in build_cell(namelists,rows,cell_card[0] if cell_card else None))
    if 'ATOMIC_POSITIONS' not in cards or len(cards['ATOMIC_POSITIONS'][1]) != nat:
        raise ValueError('ATOMIC_POSITIONS must match nat')
    unit, atom_rows = cards['ATOMIC_POSITIONS']
    if unit not in ('crystal','angstrom','bohr','alat',''):
        raise ValueError('unsupported ATOMIC_POSITIONS unit '+unit)
    scale = 1.
    if unit == 'bohr':
        scale = BOHR_ANGSTROM
    elif unit in ('alat',''):
        if 'celldm(1)' in system:
            scale = _number(system['celldm(1)'],'celldm(1)')*BOHR_ANGSTROM
        elif 'a' in system:
            scale = _number(system['a'],'A')
        else:
            raise ValueError('ATOMIC_POSITIONS alat requires celldm(1) or A')
    labels, positions = [], []
    for row in atom_rows:
        fields = row.split()
        if len(fields) not in (4,7) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*',fields[0]):
            raise ValueError('invalid ATOMIC_POSITIONS row')
        if len(fields)==7 and any(value not in ('0','1') for value in fields[4:]):
            raise ValueError('invalid ATOMIC_POSITIONS flags')
        position = tuple(_number(value,'atomic coordinate') for value in fields[1:4])
        if unit != 'crystal':
            position = _fractional(tuple(value*scale for value in position),cell)
        labels.append(fields[0])
        positions.append(position)
    validate_geometry(cell,positions)
    magnetic = (system.get('nspin',1) != 1 or system.get('noncolin',False) or system.get('lspinorb',False))
    return (cell,positions,labels), magnetic


def load_qe_snapshot(path):
    """Return (row-vector Å cell, fractional positions, raw QE species labels)."""
    return _read_qe_snapshot(path)[0]


def _qe_snapshot(path):
    (cell,positions,labels),magnetic = _read_qe_snapshot(path)
    types = {label: index+1 for index,label in enumerate(dict.fromkeys(labels))}
    return (cell,positions,[types[label] for label in labels]),magnetic


def load_qe_structure(path):
    return _qe_snapshot(path)[0]


def count_qe_path_lines(path_segments):
    line_count = 0
    for index, (_, end_label) in enumerate(path_segments):
        line_count += 1
        if index < len(path_segments) - 1:
            next_start_label = path_segments[index + 1][0]
            if end_label != next_start_label:
                line_count += 1
        else:
            line_count += 1
    return line_count


def cross(u, v):
    return (
        u[1] * v[2] - u[2] * v[1],
        u[2] * v[0] - u[0] * v[2],
        u[0] * v[1] - u[1] * v[0],
    )


def dot(u, v):
    return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]


def reciprocal_lattice_vectors(lattice):
    a1, a2, a3 = lattice
    volume = dot(a1, cross(a2, a3))
    if abs(volume) < 1.0e-12:
        raise ValueError("晶胞体积过小，无法计算倒格矢。")
    factor = 2.0 * math.pi / volume
    b1 = tuple(factor * x for x in cross(a2, a3))
    b2 = tuple(factor * x for x in cross(a3, a1))
    b3 = tuple(factor * x for x in cross(a1, a2))
    return b1, b2, b3


def segment_length_inverse_angstrom(start_coords, end_coords, reciprocal_vectors):
    delta = [end_coords[i] - start_coords[i] for i in range(3)]
    cart = [
        delta[0] * reciprocal_vectors[0][i]
        + delta[1] * reciprocal_vectors[1][i]
        + delta[2] * reciprocal_vectors[2][i]
        for i in range(3)
    ]
    return math.sqrt(sum(value * value for value in cart))


def segment_points(start_coords, end_coords, reciprocal_vectors, args):
    if args.mode == "fixed":
        return max(1, int(args.points))
    if not math.isfinite(args.spacing) or args.spacing <= 0:
        raise ValueError("K 点间距必须大于 0。")
    length = segment_length_inverse_angstrom(start_coords, end_coords, reciprocal_vectors)
    return max(1, int(math.ceil(length / args.spacing)))


def print_qe_kpoints(crystal_structure, args):
    import seekpath
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        path_data = seekpath.get_path_orig_cell(crystal_structure, with_time_reversal=getattr(args, "with_time_reversal", True))
    point_coords = path_data["point_coords"]
    path_segments = path_data["path"]
    reciprocal_vectors = reciprocal_lattice_vectors(crystal_structure[0])

    print()
    print("K_POINTS {crystal_b}")
    print(count_qe_path_lines(path_segments))

    for index, (start_label, end_label) in enumerate(path_segments):
        start_coords = point_coords[start_label]
        end_coords = point_coords[end_label]
        points_to_next = segment_points(start_coords, end_coords, reciprocal_vectors, args)

        print(
            f"{start_coords[0]:.6f} {start_coords[1]:.6f} {start_coords[2]:.6f}"
            f"  {points_to_next:2d}    ! {start_label}"
        )

        if index < len(path_segments) - 1:
            next_start_label = path_segments[index + 1][0]
            if end_label != next_start_label:
                print(
                    f"{end_coords[0]:.6f} {end_coords[1]:.6f} {end_coords[2]:.6f}"
                    f"  1    ! {end_label}"
                )
        else:
            print(
                f"{end_coords[0]:.6f} {end_coords[1]:.6f} {end_coords[2]:.6f}"
                f"  1    ! {end_label}"
            )


def main(argv=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        warnings.showwarning = lambda *args, **kwargs: None
        args = parse_args(argv)
        try:
            if bool(args.cif) == bool(args.qe_structure):
                raise ValueError("provide either a CIF or --qe-structure, exactly one")
            if args.qe_structure:
                crystal_structure, magnetic = _qe_snapshot(args.qe_structure)
                args.with_time_reversal = not magnetic
            else:
                crystal_structure = load_crystal_structure(args.cif)
            print_qe_kpoints(crystal_structure, args)
        except FileNotFoundError:
            print(f"错误：文件 {args.qe_structure or args.cif} 不存在，请检查路径是否正确。", file=sys.stderr)
            sys.exit(1)
        except Exception as exc:
            print(f"处理失败：{exc}", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
