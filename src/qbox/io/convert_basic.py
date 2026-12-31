"""io.convert basic: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    import math
    import re
    import sys
    from pathlib import Path

    mode, infile, outfile = _argv[1], Path(_argv[2]), Path(_argv[3])


    from .lattice_math import determinant, dot, dual_basis

    def norm(a):
        return math.hypot(*a)

    def read_cif(path):
        from qbox.io.cif_structure import load_ordered_cif
        structure = load_ordered_cif(path)
        return structure.lattice, list(zip(structure.labels, structure.positions))


    def write_poscar(path, lattice, atoms):
        species = []
        for symbol, _ in atoms:
            if symbol not in species:
                species.append(symbol)
        grouped = [(symbol, frac) for symbol in species for atom_symbol, frac in atoms if atom_symbol == symbol]
        counts = [sum(1 for symbol, _ in atoms if symbol == item) for item in species]
        lines = ["Converted by qbox", "1.0"]
        lines.extend("  " + "  ".join(f"{value:18.12f}" for value in vector) for vector in lattice)
        lines.append("  " + "  ".join(species))
        lines.append("  " + "  ".join(str(value) for value in counts))
        lines.append("Direct")
        lines.extend("  " + "  ".join(f"{value:18.12f}" for value in frac) for _, frac in grouped)
        path.write_text("\n".join(lines) + "\n")


    def read_poscar(path):
        lines = [line.strip() for line in path.read_text().splitlines()]
        if len(lines) < 8:
            raise ValueError("POSCAR/VASP 文件过短")

        def values(line, *, scale=False):
            fields = line.partition("!")[0].partition("#")[0].split()
            row = [float(token.lower().replace("d", "e")) for token in (fields if scale else fields[:3])]
            if len(row) not in ((1, 3) if scale else (3,)) or not all(map(math.isfinite, row)):
                raise ValueError(f"POSCAR 数值或列数不正确：{line}")
            return row

        factors = values(lines[1], scale=True)
        raw = [values(line) for line in lines[2:5]]
        if len(factors) == 1:
            factor = factors[0]
            if factor < 0:
                # A negative scalar gives the desired volume in Å³.
                volume = abs(determinant(raw))
                if not volume or not math.isfinite(volume):
                    raise ValueError("无效的 POSCAR 晶胞体积")
                factor = (-factor / volume)**(1/3)
            factors = [factor]*3
        if any(x <= 0 or not math.isfinite(x) for x in factors):
            raise ValueError("POSCAR 三轴缩放必须为正，单一缩放因子不能为零")

        def scaled(row):
            # POSCAR scales Cartesian components (columns), never lattice rows.
            return [v*s for v, s in zip(row, factors)]

        lattice = [scaled(row) for row in raw]
        symbols = lines[5].split()
        if all(re.fullmatch(r"\d+", value) for value in symbols):
            raise ValueError("旧式 POSCAR 不含元素符号，无法可靠写出 CIF")
        counts = [int(value) for value in lines[6].split()]
        if not counts or any(count <= 0 for count in counts):
            raise ValueError("POSCAR counts must be positive")
        if len(symbols) != len(counts):
            raise ValueError("POSCAR 元素与计数不匹配")
        index = 7
        if lines[index].lower().startswith("s"):
            index += 1
        if index + sum(counts) >= len(lines):
            raise ValueError("POSCAR 坐标行不足")
        direct = lines[index].lower().startswith("d")
        cartesian = lines[index].lower().startswith(("c", "k"))
        if not direct and not cartesian:
            raise ValueError("POSCAR 缺少 Direct/Cartesian 坐标类型")
        index += 1
        dual = dual_basis(lattice, minimum=1e-14) if cartesian else None
        atoms = []
        for symbol, count in zip(symbols, counts):
            for _ in range(count):
                coords = values(lines[index])
                index += 1
                if cartesian:
                    cart = scaled(coords)
                    coords = [dot(cart, axis) for axis in dual]
                atoms.append((symbol, coords))
        return lattice, atoms


    def write_cif(path, lattice, atoms):
        lengths = [norm(vector) for vector in lattice]
        angles = [
            math.degrees(math.acos(max(-1.0, min(1.0, dot(lattice[1], lattice[2]) / (lengths[1] * lengths[2]))))),
            math.degrees(math.acos(max(-1.0, min(1.0, dot(lattice[0], lattice[2]) / (lengths[0] * lengths[2]))))),
            math.degrees(math.acos(max(-1.0, min(1.0, dot(lattice[0], lattice[1]) / (lengths[0] * lengths[1]))))),
        ]
        lines = [
            "data_qbox", "_symmetry_space_group_name_H-M 'P 1'", "_symmetry_Int_Tables_number 1",
            f"_cell_length_a {lengths[0]:.10f}", f"_cell_length_b {lengths[1]:.10f}", f"_cell_length_c {lengths[2]:.10f}",
            f"_cell_angle_alpha {angles[0]:.10f}", f"_cell_angle_beta {angles[1]:.10f}", f"_cell_angle_gamma {angles[2]:.10f}",
            "loop_", "_atom_site_label", "_atom_site_type_symbol", "_atom_site_fract_x", "_atom_site_fract_y", "_atom_site_fract_z",
        ]
        counters = {}
        for symbol, frac in atoms:
            counters[symbol] = counters.get(symbol, 0) + 1
            lines.append(f"{symbol}{counters[symbol]} {symbol} " + " ".join(f"{value % 1.0:.12f}" for value in frac))
        path.write_text("\n".join(lines) + "\n")


    from qbox.io.cif_structure import atomic_output, validate_geometry
    if mode == "cif2vasp":
        lattice, atoms = read_cif(infile)
    elif mode == "vasp2cif":
        lattice, atoms = read_poscar(infile)
    else:
        raise ValueError("unknown conversion mode")
    validate_geometry(lattice, [position for _, position in atoms])
    with atomic_output(outfile, '.vasp' if mode == 'cif2vasp' else '.cif') as staged:
        if mode == 'cif2vasp':
            write_poscar(staged, lattice, atoms)
            written_lattice, written_atoms = read_poscar(staged)
            from qbox.io.cif_structure import OrderedCif, check_conversion
            written = OrderedCif(written_lattice,[p for _,p in written_atoms],
                                 [s for s,_ in written_atoms],[],[],[],'',1,False)
            check_conversion(lattice,[s for s,_ in atoms],[p for _,p in atoms],written)
        else:
            write_cif(staged, lattice, atoms)
            from qbox.io.cif_structure import load_ordered_cif, check_conversion
            check_conversion(lattice,[s for s,_ in atoms],[p for _,p in atoms],load_ordered_cif(staged))


if __name__ == "__main__":
    main()
