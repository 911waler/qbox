"""io.convert pymatgen: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    mode, infile, outfile = _argv[1], _argv[2], _argv[3]
    from qbox.io.cif_structure import (atomic_output, load_ordered_cif, validate_geometry,
                                       check_conversion, poscar_requires_ordered_reader)
    if mode == 'cif2vasp':
        from qbox.io.convert_basic import main as convert
        return convert([mode, infile, outfile])
    if mode != 'vasp2cif':
        raise ValueError('unknown conversion mode')
    if poscar_requires_ordered_reader(infile):
        from qbox.io.convert_basic import main as convert
        return convert([mode, infile, outfile])
    from pymatgen.core import Structure
    structure = Structure.from_file(infile)
    if not structure.is_ordered:
        raise ValueError('conversion requires ordered sites')
    validate_geometry(structure.lattice.matrix, structure.frac_coords)
    with atomic_output(outfile, '.cif') as staged:
        structure.to(filename=str(staged), fmt='cif')
        result = load_ordered_cif(staged)
        check_conversion(structure.lattice.matrix,[str(site.specie) for site in structure],
                         structure.frac_coords,result)


if __name__ == "__main__":
    main()
