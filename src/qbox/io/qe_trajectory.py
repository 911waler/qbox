"""Stream complete QE ATOMIC_POSITIONS frames into an Angstrom XYZ file.

Context belongs to one PWSCF run: concatenated restart logs must supply fresh
atom count, cell and lattice scale. Output is replaced only after every
encountered frame and cell block has been validated.
"""
import argparse
import math
import os
from pathlib import Path
import re
import sys
import tempfile

from .qe_lattice import BOHR_ANGSTROM, build_cell

_NUM = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?'
_LABEL = r'[A-Za-z][A-Za-z0-9_.+\-]*'


def _number(value):
    result = float(value.replace('D', 'e').replace('d', 'e'))
    if not math.isfinite(result):
        raise ValueError('coordinates and scales must be finite')
    return result


def _unit(header, card):
    value = header.strip()[len(card):].strip().lower()
    if value.startswith(('(', '{')):
        closing = ')' if value[0] == '(' else '}'
        if not value.endswith(closing):
            raise ValueError(f'{card} has an invalid unit header')
        value = value[1:-1].strip()
    match = re.fullmatch(r'alat\s*=\s*('+_NUM+')', value)
    if match:
        scale = _number(match[1]) * BOHR_ANGSTROM
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError(f'{card} alat must be finite and positive')
        return 'alat', scale
    allowed = ('angstrom', 'bohr', 'alat') + (('crystal',) if card == 'ATOMIC_POSITIONS' else ())
    if value not in allowed:
        raise ValueError(f'{card} requires explicit supported units; got {value or "unknown"!r}')
    return value, None


def _read_rows(lines, count, description):
    rows = []
    while len(rows) < count:
        try:
            line = next(lines).strip()
        except StopIteration as exc:
            raise ValueError(f'truncated {description}: expected {count} rows') from exc
        if line:
            rows.append(line)
    return rows


def _cell(rows, unit, alat):
    if unit == 'alat' and alat is None:
        raise ValueError('CELL_PARAMETERS alat requires an explicit lattice parameter')
    system = {'celldm(1)': alat / BOHR_ANGSTROM} if unit == 'alat' else {}
    cell = build_cell({'system': system}, rows, unit)
    # Reject overflow as well as the singular cells checked by the shared helper.
    x, y, z = cell
    volume = (x[0]*(y[1]*z[2]-y[2]*z[1]) - x[1]*(y[0]*z[2]-y[2]*z[0])
              + x[2]*(y[0]*z[1]-y[1]*z[0]))
    if not math.isfinite(volume):
        raise ValueError('CELL_PARAMETERS must define a finite cell volume')
    return cell


def _write_frames(source, target):
    nat, alat, cell = None, None, None
    step, time = '', ''
    count = 0
    after_atoms = False
    lines = iter(source)
    for raw in lines:
        line = raw.strip()
        if re.match(r'Program\s+PWSCF\b', line, re.I):
            nat, alat, cell = None, None, None
            step, time = '', ''
            after_atoms = False
            continue
        match = re.search(r'number of atoms/cell\s*=\s*(\d+)\s*$', line, re.I)
        if match:
            nat = int(match[1])
            if nat <= 0:
                raise ValueError('number of atoms/cell must be positive')
            after_atoms = False
            continue
        if re.match(r'number of atoms/cell\b', line, re.I):
            raise ValueError('invalid number of atoms/cell metadata')
        match = re.search(r'lattice parameter\s*\(alat\)\s*=\s*('+_NUM+r')\s*a\.u\.', line, re.I)
        if match:
            alat = _number(match[1]) * BOHR_ANGSTROM
            if not math.isfinite(alat) or alat <= 0:
                raise ValueError('lattice parameter alat must be finite and positive')
            after_atoms = False
            continue
        # Do not silently retain an earlier scale after malformed scale metadata.
        if re.match(r'lattice parameter\s*\(alat\)', line, re.I):
            raise ValueError('invalid lattice parameter alat metadata')
        match = re.search(r'Entering Dynamics:\s*iteration\s*=\s*(\d+)', line, re.I)
        if match:
            step, time = match[1], ''
        match = re.match(r'time\s*=\s*('+_NUM+r')\s*ps\b', line, re.I)
        if match:
            time = match[1]
        if re.match(r'CELL_PARAMETERS\b', line, re.I):
            unit, explicit_alat = _unit(line, 'CELL_PARAMETERS')
            if explicit_alat is not None:
                alat = explicit_alat
            rows = [row.split() for row in _read_rows(lines, 3, 'CELL_PARAMETERS')]
            cell = _cell(rows, unit, alat)
            after_atoms = False
            continue
        if re.match(r'crystal axes:', line, re.I):
            if not re.fullmatch(r'crystal axes:\s*\(cart\. coord\. in units of alat\)', line, re.I):
                raise ValueError('unsupported crystal axes units')
            vectors = []
            for index, row in enumerate(_read_rows(lines, 3, 'crystal axes'), 1):
                match = re.fullmatch(r'a\(\s*'+str(index)+r'\s*\)\s*=\s*\(\s*('+
                                     _NUM+r')\s+('+_NUM+r')\s+('+_NUM+r')\s*\)', row, re.I)
                if not match:
                    raise ValueError('invalid crystal axes vector')
                vectors.append(match.groups())
            cell = _cell(vectors, 'alat', alat)
            after_atoms = False
            continue
        if re.match(r'ATOMIC_POSITIONS\b', line, re.I):
            if nat is None:
                raise ValueError('ATOMIC_POSITIONS requires number of atoms/cell in this run')
            unit, explicit_alat = _unit(line, 'ATOMIC_POSITIONS')
            if explicit_alat is not None:
                alat = explicit_alat
            if unit == 'crystal' and cell is None:
                raise ValueError('ATOMIC_POSITIONS crystal requires a complete cell in this run')
            if unit == 'alat' and alat is None:
                raise ValueError('ATOMIC_POSITIONS alat requires an explicit lattice parameter in this run')
            atoms = []
            for row in _read_rows(lines, nat, 'ATOMIC_POSITIONS'):
                fields = row.split()
                if (len(fields) not in (4, 7) or not re.fullmatch(_LABEL, fields[0])
                        or any(not re.fullmatch(_NUM, value) for value in fields[1:4])
                        or (len(fields) == 7 and any(value not in ('0', '1') for value in fields[4:]))):
                    raise ValueError('invalid or incomplete ATOMIC_POSITIONS row')
                point = [_number(value) for value in fields[1:4]]
                if unit == 'crystal':
                    point = [sum(point[i]*cell[i][j] for i in range(3)) for j in range(3)]
                else:
                    scale = {'angstrom': 1., 'bohr': BOHR_ANGSTROM, 'alat': alat}[unit]
                    point = [value*scale for value in point]
                if not all(math.isfinite(value) for value in point):
                    raise ValueError('converted coordinates must be finite')
                atoms.append((fields[0], point))
            target.write(f'{nat}\nStep {count}, ')
            if step:
                target.write(f'QE iteration = {step}, time = {time} ps, ')
            target.write(f'ATOMIC_POSITIONS unit = {unit}, XYZ unit = angstrom\n')
            for label, point in atoms:
                target.write(label+' '+ ' '.join(f'{value:.12f}' for value in point)+'\n')
            count += 1
            after_atoms = True
            continue
        if after_atoms and line:
            fields = line.split()
            if (len(fields) >= 4 and re.fullmatch(_LABEL, fields[0])
                    and all(re.fullmatch(_NUM, value) for value in fields[1:4])):
                raise ValueError('ATOMIC_POSITIONS has more rows than number of atoms/cell')
            after_atoms = False
    if count == 0:
        raise ValueError('no complete ATOMIC_POSITIONS frames found')
    return count


def convert_trajectory(input_path, output_path):
    """Validate a stream and atomically publish its complete XYZ; return frame count."""
    output_path = Path(output_path)
    staged = None
    try:
        with open(input_path, encoding='utf-8') as source:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                             prefix='.'+output_path.name+'.', suffix='.tmp',
                                             dir=output_path.parent, delete=False) as target:
                staged = target.name
                count = _write_frames(source, target)
            os.replace(staged, output_path)
            staged = None
        return count
    finally:
        if staged is not None:
            os.unlink(staged)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Convert complete QE trajectory frames to XYZ in Angstrom')
    parser.add_argument('input')
    parser.add_argument('output')
    args = parser.parse_args(argv)
    try:
        count = convert_trajectory(args.input, args.output)
    except (OSError, ValueError) as exc:
        print(f'QE trajectory: {exc}', file=sys.stderr)
        return 1
    print(f'{count} frame(s), XYZ unit = angstrom')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
