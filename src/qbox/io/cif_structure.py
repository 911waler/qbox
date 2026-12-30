"""Strict ordered CIF loading with source-order symmetry expansion.

Only the first data block is selected, including its cell, symmetry and atoms.
No scientific dependency is imported for P1/basic parsing or module import.
Nontrivial symmetry uses pymatgen's mature operations/space-group tables; an
unavailable dependency is an explicit unsupported-input error, never P1 fallback.
"""
from dataclasses import dataclass, replace
from contextlib import contextmanager
import math
from pathlib import Path
import re
import shlex
import os
import tempfile
from itertools import product

QE_BACKEND_POSITION_TOLERANCE_ANGSTROM = 2e-6
# Symmetry operations amplify the last decimal of rounded special positions
# (e.g. 0.33333333, 0.66666667). Apply this fractional tolerance only within
# one source site's orbit, never to merge independent measured input sites.
CIF_ORBIT_POSITION_TOLERANCE = 1e-7

ELEMENTS = ('H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn '
            'Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce '
            'Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At '
            'Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn '
            'Nh Fl Mc Lv Ts Og').split()


@contextmanager
def atomic_output(path, suffix):
    """Publish a complete local staged result; failed writers leave old bytes."""
    path = Path(path)
    descriptor, name = tempfile.mkstemp(prefix='.'+path.name+'.', suffix=suffix, dir=path.parent)
    os.close(descriptor)
    staged = Path(name)
    try:
        yield staged
        if not staged.stat().st_size:
            raise ValueError('structure conversion produced an empty output')
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


@dataclass
class OrderedCif:
    lattice: list
    positions: list
    labels: list
    elements: list
    source_indices: list
    source_to_output: list
    data_block: str
    block_count: int
    symmetry_declared: bool

    def seekpath_cell(self):
        # A species label can distinguish magnetic sites of the same element.
        types = {label: index+1 for index, label in enumerate(dict.fromkeys(self.labels))}
        return self.lattice, self.positions, [types[label] for label in self.labels]


def number(value):
    result = float(re.sub(r'\([0-9]+\)$', '', value))
    if not math.isfinite(result):
        raise ValueError(f'CIF number must be finite: {value!r}')
    return result


def validate_geometry(lattice, positions):
    """Validate row-vector Å cells and fractional positions without changing them."""
    if len(lattice) != 3 or any(len(row) != 3 for row in lattice):
        raise ValueError('cell must have three complete vectors')
    if not all(math.isfinite(v) for row in lattice for v in row):
        raise ValueError('cell must be finite')
    a,b,c = lattice
    det = (a[0]*(b[1]*c[2]-b[2]*c[1])-a[1]*(b[0]*c[2]-b[2]*c[0])
           +a[2]*(b[0]*c[1]-b[1]*c[0]))
    lengths = [math.sqrt(sum(v*v for v in row)) for row in lattice]
    if any(v <= 0 for v in lengths) or abs(det) <= 1e-12*math.prod(lengths):
        raise ValueError('cell is singular or has zero volume')
    if len(positions) == 0 or any(len(row) != 3 or not all(math.isfinite(v) for v in row) for row in positions):
        raise ValueError('atom coordinates must be complete and finite')


def check_conversion(lattice, labels, positions, result, *, cartesian_tolerance=None):
    """Check metric, species and periodic atom correspondence after writing.

    CIF writers can rotate the Cartesian convention or group atoms by species;
    fractional coordinates and the row-vector Gram matrix are invariant.
    Converter roundtrips retain the strict default 1e-7 fractional threshold.
    Only external-backend checks request an explicit Cartesian Å tolerance.
    """
    validate_geometry(lattice,positions)
    if len(labels)!=len(result.labels):
        raise ValueError('structure conversion changed atom count')
    for i in range(3):
        for j in range(3):
            before = sum(x*y for x,y in zip(lattice[i],lattice[j]))
            after = sum(x*y for x,y in zip(result.lattice[i],result.lattice[j]))
            if not math.isclose(before,after,rel_tol=1e-8,abs_tol=1e-8):
                raise ValueError('structure conversion changed the lattice metric')
    def cross(a,b):
        return (a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])
    if cartesian_tolerance is not None:
        if not math.isfinite(cartesian_tolerance) or cartesian_tolerance<=0:
            raise ValueError('Cartesian coordinate tolerance must be finite and positive')
        a,b,c = result.lattice
        volume = sum(x*y for x,y in zip(a,cross(b,c)))
        dual_norms = [math.sqrt(sum(v*v for v in row))/abs(volume)
                      for row in (cross(b,c),cross(c,a),cross(a,b))]

    def matching_position(position,other):
        delta = [x-y for x,y in zip(position,other)]
        if cartesian_tolerance is None:
            return all(abs(value-round(value))<1e-7 for value in delta)
        def close(translation):
            residual = [value-shift for value,shift in zip(delta,translation)]
            cart = [sum(residual[j]*result.lattice[j][i] for j in range(3)) for i in range(3)]
            return math.sqrt(sum(value*value for value in cart))<=cartesian_tolerance
        if close([round(value) for value in delta]):
            return True
        # Component rounding alone need not find the nearest image in a skew
        # cell. A Cartesian residual <=tol implies |delta_frac_i| <=tol*|b_i|,
        # where b_i is the dual lattice vector without 2pi. These bounds give
        # an exhaustive finite set of possible periodic translations.
        ranges = [range(math.ceil(value-cartesian_tolerance*dual-1e-15),
                        math.floor(value+cartesian_tolerance*dual+1e-15)+1)
                  for value,dual in zip(delta,dual_norms)]
        if math.prod(len(values) for values in ranges)>100000:
            raise ValueError('cell is too small or ill-conditioned for unambiguous backend validation')
        return any(close(translation) for translation in product(*ranges))

    unused = set(range(len(result.labels)))
    for label,position in zip(labels,positions):
        found = next((j for j in unused if result.labels[j]==label and
                      matching_position(position,result.positions[j])),None)
        if found is None:
            raise ValueError('structure conversion changed species or periodic coordinates')
        unused.remove(found)


def poscar_has_species_labels(path):
    """Whether a POSCAR uses explicit species beyond bare element names.

    ASE and pymatgen normalize these into chemical elements when reading;
    use the label-preserving ordered converter for this supported case.
    """
    rows = [line.strip() for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]
    return len(rows)>5 and any(value not in ELEMENTS for value in rows[5].split())


class _Token(str):
    def __new__(cls, value, quoted=False):
        token = super().__new__(cls,value)
        token.quoted = quoted
        return token


def _tokens(text):
    # CIF semicolon text fields may contain arbitrary tag-looking text.
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if line.startswith(';'):
            content = [line[1:]]
            while index < len(lines) and not lines[index].startswith(';'):
                content.append(lines[index])
                index += 1
            if index == len(lines):
                raise ValueError('unterminated CIF semicolon text field')
            index += 1
            yield _Token('\n'.join(content),quoted=True)
        else:
            lexer = shlex.shlex(line,posix=False)
            lexer.whitespace_split = True
            lexer.commenters = '#'
            for value in lexer:
                quoted = value[0] in ('"', "'")
                yield _Token(value[1:-1] if quoted else value,quoted=quoted)


def _first_block(path):
    tokens = list(_tokens(Path(path).read_text(encoding='utf-8')))
    blocks = [index for index,value in enumerate(tokens) if not value.quoted and value.lower().startswith('data_')]
    if not blocks:
        raise ValueError('CIF has no data block')
    start = blocks[0]
    end = blocks[1] if len(blocks)>1 else len(tokens)
    data, loops = {}, []
    index = start+1
    def control(value):
        return not value.quoted and (value.startswith('_') or value.lower() in ('loop_', 'stop_', 'global_') or value.lower().startswith('save_'))
    while index < end:
        token = tokens[index]
        index += 1
        if not token.quoted and token.lower() == 'loop_':
            headers = []
            while index < end and not tokens[index].quoted and tokens[index].startswith('_'):
                headers.append(tokens[index].lower())
                index += 1
            if not headers or len(set(headers)) != len(headers):
                raise ValueError('invalid CIF loop headers')
            values = []
            while index < end and not control(tokens[index]):
                values.append(tokens[index])
                index += 1
            if len(values)%len(headers):
                raise ValueError('incomplete CIF loop row')
            for offset,key in enumerate(headers):
                if key in data:
                    raise ValueError(f'duplicate CIF field {key}')
                data[key] = values[offset::len(headers)]
            loops.append(headers)
        elif not token.quoted and token.startswith('_'):
            if index >= end or control(tokens[index]):
                raise ValueError(f'missing CIF scalar value for {token}')
            if token.lower() in data:
                raise ValueError(f'duplicate CIF field {token}')
            data[token.lower()] = tokens[index]
            index += 1
        elif token.lower() != 'stop_':
            raise ValueError(f'unexpected CIF token {token!r}')
    return data, loops, tokens[start][5:], len(blocks)


def _operations(data):
    symkeys = ('_space_group_symop_operation_xyz', '_space_group_symop_operation_xyz_',
               '_symmetry_equiv_pos_as_xyz', '_symmetry_equiv_pos_as_xyz_')
    keys = [key for key in symkeys if key in data]
    names = [data[key] for key in ('_space_group_name_h-m_alt','_symmetry_space_group_name_h-m') if key in data]
    ids = [data[key] for key in ('_space_group_it_number','_symmetry_int_tables_number') if key in data]
    declared = bool(keys or names or ids)
    identity = lambda position: list(position)
    if keys:
        values = data[keys[0]]
        values = values if isinstance(values,list) else [values]
        if not values:
            raise ValueError('CIF symmetry operation loop is empty')
        # P1 needs no optional package. Never interpret an invalid symop as P1.
        if all(re.sub(r'\s+', '', value).lower() == 'x,y,z' for value in values):
            return [identity], declared
        try:
            from pymatgen.core.operations import SymmOp
            import numpy as np
        except ImportError as exc:
            raise ValueError('non-P1 CIF symmetry requires optional pymatgen') from exc
        operations = []
        for value in values:
            if len(value.split(',')) != 3 or not re.fullmatch(r'[xyzXYZ0-9+\-*/.,\s]+',value):
                raise ValueError(f'invalid CIF symmetry operation {value!r}')
            operation = SymmOp.from_xyz_str(value)
            determinant = float(np.linalg.det(operation.rotation_matrix))
            if not math.isfinite(determinant) or abs(abs(determinant)-1)>1e-10:
                raise ValueError(f'invalid CIF symmetry rotation {value!r}')
            operations.append(operation.operate)
        return operations, declared
    if not declared or (all(str(value).replace(' ','').upper() in ('P1','1') for value in names)
                        and all(number(value)==1 for value in ids)):
        return [identity], declared
    try:
        from pymatgen.symmetry.groups import SpaceGroup
    except ImportError as exc:
        raise ValueError('CIF space-group expansion requires optional pymatgen') from exc
    try:
        group = SpaceGroup(names[0]) if names else SpaceGroup.from_int_number(int(number(ids[0])))
    except Exception as exc:
        raise ValueError('invalid or unsupported CIF space group') from exc
    return [op.operate for op in group.symmetry_ops], declared


def load_ordered_cif(path, *, require_symmetry=False):
    """Load first block; retain species and source order and expand each orbit.

    ``source_indices[j]`` is the zero-based source atom-loop row for output j;
    ``source_to_output[i]`` gives all output indices associated with source i.
    Repeated symmetry images/special positions are emitted once, allowing
    1e-7 fractional rounding error within each source site's orbit. Coordinates
    from the source identity image are retained exactly, never idealized.
    """
    data, loops, block, count = _first_block(path)
    keys = ('_cell_length_a','_cell_length_b','_cell_length_c',
            '_cell_angle_alpha','_cell_angle_beta','_cell_angle_gamma')
    if any(key not in data or isinstance(data[key],list) for key in keys):
        raise ValueError('CIF missing complete cell parameters')
    a,b,c,alpha,beta,gamma = [number(data[key]) for key in keys]
    if min(a,b,c)<=0 or not all(0<angle<180 for angle in (alpha,beta,gamma)):
        raise ValueError('CIF cell lengths must be positive and angles strictly between 0 and 180')
    ca,cb,cg = [math.cos(math.radians(value)) for value in (alpha,beta,gamma)]
    gram = 1+2*ca*cb*cg-ca*ca-cb*cb-cg*cg
    if gram<=1e-12:
        raise ValueError('CIF angular Gram matrix is not positive definite')
    sg = math.sin(math.radians(gamma))
    lattice = [[a,0.,0.],[b*cg,b*sg,0.],[c*cb,c*(ca-cb*cg)/sg,c*math.sqrt(gram)/sg]]
    xyz = ('_atom_site_fract_x','_atom_site_fract_y','_atom_site_fract_z')
    atom_loops = [loop for loop in loops if any(key in loop for key in xyz)]
    if len(atom_loops)!=1 or any(key not in atom_loops[0] for key in xyz):
        raise ValueError('CIF missing complete fractional atomic coordinate loop')
    loop = atom_loops[0]
    symbol_key = '_atom_site_type_symbol' if '_atom_site_type_symbol' in loop else '_atom_site_label'
    if symbol_key not in loop:
        raise ValueError('CIF atom loop needs element symbols or labels')
    positions = [[number(value) for value in row] for row in zip(*(data[key] for key in xyz))]
    validate_geometry(lattice, positions)
    labels = data[symbol_key]
    elements = []
    for label in labels:
        match = re.fullmatch(r'([A-Z][a-z]?)(?:[0-9_+\-].*)?', label)
        if not match or match[1] not in ELEMENTS:
            raise ValueError(f'invalid CIF element or species label {label!r}')
        elements.append(match[1])
    if symbol_key == '_atom_site_label':
        labels = elements[:]
    occupancy = data.get('_atom_site_occupancy', ['1']*len(positions))
    if not isinstance(occupancy,list) or len(occupancy)!=len(positions) or any(number(value)!=1 for value in occupancy):
        raise ValueError('CIF requires full finite ordered site occupancy of 1')
    operations, declared = _operations(data)
    if require_symmetry and not declared:
        raise ValueError('CIF symmetry is missing; declare P1 explicitly')
    output, outlabels, outelements, sources, mapping = [],[],[],[],[]
    for source, position in enumerate(positions):
        indices = []
        # Identity first makes source ordering stable even if a group table
        # lists inversion before identity. Other images are wrapped only.
        images = [position] + [[float(v)%1 for v in operation(position)] for operation in operations]
        for image in images:
            found = next((j for j,other in enumerate(output)
                          if all(abs((x-y)-round(x-y)) <
                                 (CIF_ORBIT_POSITION_TOLERANCE if sources[j]==source else 1e-8)
                                 for x,y in zip(image,other))), None)
            if found is not None:
                if outelements[found]!=elements[source] or outlabels[found]!=labels[source]:
                    raise ValueError('CIF coincident sites have mixed elements or species labels')
            else:
                found = len(output)
                output.append(image)
                outlabels.append(labels[source])
                outelements.append(elements[source])
                sources.append(source)
            if found not in indices:
                indices.append(found)
        mapping.append(indices)
    return OrderedCif(lattice,output,outlabels,outelements,sources,mapping,block,count,declared)


def check_qe_structure(cif_path, qe_path):
    """Verify a backend's actual QE snapshot against the selected source CIF.

    No atom list or coordinate is replaced/reordered. A periodic atom bijection
    permits backend ordering and equivalent Cartesian conventions, but expanded
    count, metric, explicit species labels and positions must all survive,
    except that CIF oxidation annotations may be omitted by the QE backend.
    External Multiwfn positions are rounded to six decimal Å components. Their
    rounding bound is sqrt(3)*0.5e-6 Å; a 2e-6 Å periodic Cartesian tolerance
    also accommodates cell-output rounding without relaxing converter checks.
    Both paths remain usable for P1 structures with standard-library Python.
    """
    from qbox.io.kpath import load_qe_snapshot
    source = load_ordered_cif(cif_path)
    cell,positions,labels = load_qe_snapshot(qe_path)
    # Multiwfn exports bare elements for CIF oxidation annotations (Si4+, C4-).
    # Permit only that omission, not arbitrary species-label loss (Fe1, Fe_up)
    # or changes of element. Keep the returned source and the generic
    # converter's label-preserving contract untouched.
    comparison_labels = [
        element if re.fullmatch(re.escape(element)+r'(?:[0-9]+(?:\.[0-9]+)?)?[+\-]', label)
        else label for label,element in zip(source.labels,source.elements)
    ]
    check_conversion(cell,labels,positions,replace(source,labels=comparison_labels),
                     cartesian_tolerance=QE_BACKEND_POSITION_TOLERANCE_ANGSTROM)
    return source


def main(argv=None):
    import argparse
    import json
    import sys
    parser = argparse.ArgumentParser(description='Validate and expand an ordered CIF first data block')
    parser.add_argument('command',choices=('validate','json','atoms','check-qe'))
    parser.add_argument('cif')
    parser.add_argument('qe_structure',nargs='?',help='actual QE snapshot for check-qe')
    args = parser.parse_args(argv)
    if (args.command=='check-qe') != bool(args.qe_structure):
        parser.error('check-qe requires CIF and QE snapshot; other commands require only CIF')
    try:
        structure = (check_qe_structure(args.cif,args.qe_structure) if args.command=='check-qe'
                     else load_ordered_cif(args.cif))
        if structure.block_count>1:
            print(f'CIF: selected first data block {structure.data_block!r} of {structure.block_count}',file=sys.stderr)
        if args.command=='json':
            from dataclasses import asdict
            print(json.dumps(asdict(structure)))
        elif args.command=='atoms':
            for label,element,position in zip(structure.labels,structure.elements,structure.positions):
                print(label,element,*[format(value,'.16g') for value in position])
    except (OSError,ValueError,TypeError,KeyError) as exc:
        print(f'Error: CIF validation failed: {exc}',file=sys.stderr)
        raise SystemExit(1)


if __name__=='__main__':
    main()
