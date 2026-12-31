"""io.convert ase: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    infile, outfile = _argv[1], _argv[2]
    from pathlib import Path
    from qbox.io.cif_structure import (atomic_output, load_ordered_cif, validate_geometry,
                                       check_conversion, poscar_requires_ordered_reader)
    if Path(infile).suffix.lower() == '.cif':
        # A validated ordered CIF must have identical semantics in every
        # backend, including optional-package fallback and species labels.
        from qbox.io.convert_basic import main as convert
        return convert(['cif2vasp', infile, outfile])
    if poscar_requires_ordered_reader(infile):
        from qbox.io.convert_basic import main as convert
        return convert(['vasp2cif', infile, outfile])
    from ase.io import read, write
    atoms = read(infile, format='vasp')
    validate_geometry(atoms.cell.tolist(), atoms.get_scaled_positions().tolist())
    with atomic_output(outfile, '.cif') as staged:
        write(staged, atoms, format='cif')
        result = load_ordered_cif(staged)
        check_conversion(atoms.cell.tolist(),atoms.get_chemical_symbols(),
                         atoms.get_scaled_positions().tolist(),result)


if __name__ == "__main__":
    main()
