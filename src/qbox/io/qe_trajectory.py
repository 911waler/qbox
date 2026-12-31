"""Stream complete QE ATOMIC_POSITIONS frames into an Angstrom XYZ file.

Context belongs to one PWSCF run: concatenated restart logs must supply fresh
atom count, cell and lattice scale. Output is replaced only after every
encountered frame and cell block has been validated.
"""
import argparse
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import sys
import tempfile

from .qe_lattice import BOHR_ANGSTROM, build_cell
from .qe_values import NUMBER_PATTERN as _NUM, number as _number

_LABEL = r'[A-Za-z][A-Za-z0-9_.+\-]*'
_JOB = re.compile(r'\s*Program\s+PWSCF\b', re.I)
_STEP_HEADER = re.compile(r'\s*Entering Dynamics[:;]', re.I)
_DYNAMICS = re.compile(r'\s*Entering Dynamics:\s*iteration\s*=\s*(\d+)\s*$', re.I)
_VC_STEP = re.compile(r'\s*Entering Dynamics;\s*it\s*=\s*(\d+)\s+time\s*=', re.I)
_DAMPED = re.compile(r'Damped Dynamics Calculation$|(?:Parrinello-Rahman|Wentzcovitch|Beeman) '
                     r'Damped (?:Cell )?Dynamics Minimization:', re.I)
_DAMPED_END = re.compile(r'Damped Dynamics:\s*convergence achieved in\b|convergence achieved,\s*Efinal\s*=', re.I)
_ELAPSED = re.compile(r'time\s*=\s*('+_NUM+r')\s*(?:pico-?seconds?|ps)\b', re.I)
_ALAT = re.compile(r'lattice parameter\s*\(alat\)\s*=\s*('+_NUM+r')\s*a\.u\.', re.I)
_CELLDM = re.compile(r'celldm\(\s*1\s*\)\s*=\s*('+_NUM+r')(?=\s|$)', re.I)


def _summary_alat(line):
    # cell_base_init sets celldm(1) = alat. The subsequent celldm summary
    # gives six decimal places instead of four (PW/src/summary.f90).
    match = _ALAT.match(line) or _CELLDM.match(line)
    if match:
        scale = _number(match[1]) * BOHR_ANGSTROM
        if scale <= 0:
            raise ValueError('lattice parameter alat must be positive')
        return scale
    if re.match(r'lattice parameter\s*\(alat\)', line, re.I):
        raise ValueError('invalid lattice parameter alat metadata')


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
    system = {'a': alat} if unit == 'alat' else {}
    return build_cell({'system': system}, rows, unit)


def _axes(header, rows, alat):
    if not re.fullmatch(r'crystal axes:\s*\(cart\. coord\. in units of alat\)', header, re.I):
        raise ValueError('unsupported crystal axes units')
    vectors = []
    for index, row in enumerate(rows, 1):
        match = re.fullmatch(r'a\(\s*'+str(index)+r'\s*\)\s*=\s*\(\s*('+
                             _NUM+r')\s+('+_NUM+r')\s+('+_NUM+r')\s*\)', row, re.I)
        if not match:
            raise ValueError('invalid crystal axes vector')
        vectors.append(match.groups())
    return _cell(vectors, 'alat', alat)


def _atoms(rows, unit, alat, cell, *, keep_crystal=False):
    """Return ordered (label, Å position) pairs or preserve fractional coordinates."""
    if unit == 'crystal' and cell is None:
        raise ValueError('ATOMIC_POSITIONS crystal requires a complete cell in this run')
    if unit == 'alat' and alat is None:
        raise ValueError('ATOMIC_POSITIONS alat requires an explicit lattice parameter in this run')
    atoms = []
    for row in rows:
        fields = row.split()
        if (len(fields) not in (4, 7) or not re.fullmatch(_LABEL, fields[0])
                or (len(fields) == 7 and any(value not in ('0', '1') for value in fields[4:]))):
            raise ValueError('invalid or incomplete ATOMIC_POSITIONS row')
        point = [_number(value) for value in fields[1:4]]
        if unit == 'crystal':
            if not keep_crystal:
                point = [sum(point[i]*cell[i][j] for i in range(3)) for j in range(3)]
        else:
            scale = {'angstrom': 1., 'bohr': BOHR_ANGSTROM, 'alat': alat}[unit]
            point = [value*scale for value in point]
        if not all(math.isfinite(value) for value in point):
            raise ValueError('converted coordinates must be finite')
        atoms.append((fields[0], point))
    return atoms


def _flags(rows):
    """QE omits if_pos on fully mobile atoms in output_tau."""
    return tuple(tuple(row.split()[4:] or ('1', '1', '1')) for row in rows if row.strip())


@dataclass(frozen=True)
class Frame:
    job: int
    ibrav: int | None
    step: str
    time: str
    unit: str
    cell: tuple | None
    atoms: list
    dt_fs: str
    alat: float | None = None
    variable: bool = False
    flags: tuple = ()
    dynamics: bool = False


def iter_frames(source, *, require_cell=False):
    """Stream frames with their own job, time, cell and coordinates in Å."""
    job, ibrav, dt_fs = 0, None, ''
    variable, labels = False, None
    nat, alat, cell = None, None, None
    step, time = '', ''
    after_atoms = dynamics = damped = False
    lines = iter(source)
    for raw in lines:
        line = raw.strip()
        if _JOB.match(line):
            job, ibrav, dt_fs = job + 1, None, ''
            variable, labels = False, None
            nat, alat, cell = None, None, None
            step, time = '', ''
            after_atoms = dynamics = damped = False
            continue
        if _DAMPED.match(line) or _DAMPED_END.match(line):
            damped = True
            dynamics = False
            step, time = '', ''
            continue
        match = re.match(r'bravais-lattice\s+index\s*=\s*([+-]?\d+)\s*$', line, re.I)
        if match:
            ibrav = int(match[1])
        match = re.search(r'Time step.*?('+_NUM+r')\s*(?:femto-?seconds?|fs)\b', line, re.I)
        if match:
            dt = _number(match[1])
            dt_fs = str(dt) if dt > 0 else ''
        elif re.match(r'Time step\b', line, re.I):
            dt_fs = ''
        match = re.search(r'number of atoms/cell\s*=\s*(\d+)\s*$', line, re.I)
        if match:
            nat = int(match[1])
            if nat <= 0:
                raise ValueError('number of atoms/cell must be positive')
            after_atoms = False
            continue
        if re.match(r'number of atoms/cell\b', line, re.I):
            raise ValueError('invalid number of atoms/cell metadata')
        if (scale := _summary_alat(line)) is not None:
            alat = scale
            after_atoms = False
            continue
        if _STEP_HEADER.match(line):
            # QE 7.5 dynamics_module.f90 prints I5/F8.4. Overflow gives
            # stars, but it still starts a new step and invalidates its cell.
            dynamics = not damped
            # vcsmd.f90 prints (istep-1)*dt, then advances the cell and atoms.
            # Only the iteration identifies that output geometry unambiguously.
            match = _DYNAMICS.match(line) or _VC_STEP.match(line)
            step, time = match[1] if match else '', ''
            if ';' in line:
                variable = True
            if variable:
                cell = None
            after_atoms = False
            continue
        if dynamics and re.match(r'time\s*=', line, re.I):
            match = _ELAPSED.match(line)
            time = match[1] if match and _number(match[1]) >= 0 else ''
            continue
        if re.match(r'CELL_PARAMETERS\b', line, re.I):
            unit, explicit_alat = _unit(line, 'CELL_PARAMETERS')
            if explicit_alat is not None:
                alat = explicit_alat
            rows = [row.split() for row in _read_rows(lines, 3, 'CELL_PARAMETERS')]
            cell = _cell(rows, unit, alat)
            variable = dynamics
            after_atoms = False
            continue
        if re.match(r'crystal axes:', line, re.I):
            cell = _axes(line, _read_rows(lines, 3, 'crystal axes'), alat)
            after_atoms = False
            continue
        if re.match(r'ATOMIC_POSITIONS\b', line, re.I):
            if nat is None:
                raise ValueError('ATOMIC_POSITIONS requires number of atoms/cell in this run')
            unit, explicit_alat = _unit(line, 'ATOMIC_POSITIONS')
            if explicit_alat is not None:
                alat = explicit_alat
            rows = _read_rows(lines, nat, 'ATOMIC_POSITIONS')
            atoms = _atoms(rows, unit, alat, cell)
            flags = _flags(rows)
            if require_cell or variable:
                if cell is None:
                    raise ValueError('缺少本次 MD 作业或变胞步的晶胞')
                current = [label for label, _ in atoms]
                if labels is not None and labels != current:
                    raise ValueError('同一 MD 作业中原子标签或顺序发生变化')
                labels = current
            yield Frame(job or 1, ibrav, step, time, unit, cell, atoms, dt_fs, alat, variable, flags, dynamics)
            # A second coordinates block cannot inherit the preceding ID.
            step, time = '', ''
            after_atoms = True
            continue
        if after_atoms and line:
            fields = line.split()
            if (len(fields) >= 4 and re.fullmatch(_LABEL, fields[0])
                    and all(re.fullmatch(_NUM, value) for value in fields[1:4])):
                raise ValueError('ATOMIC_POSITIONS has more rows than number of atoms/cell')
            after_atoms = False


def _write_frames(source, target):
    count = 0
    for frame in iter_frames(source):
        target.write(f'{len(frame.atoms)}\nStep {count}, ')
        if frame.dynamics:
            elapsed = frame.time + ' ps' if frame.time else 'unavailable'
            target.write(f'QE iteration = {frame.step or "unavailable"}, time = {elapsed}, ')
        target.write(f'ATOMIC_POSITIONS unit = {frame.unit}, XYZ unit = angstrom\n')
        for label, point in frame.atoms:
            target.write(label+' '+ ' '.join(f'{value:.12f}' for value in point)+'\n')
        count += 1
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
