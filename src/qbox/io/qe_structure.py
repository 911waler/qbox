"""QE geometry snapshots shared by input preparation, CIF and relax-to-NSCF."""
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from itertools import chain
import math
from pathlib import Path
import re
import sys

from .ldos_identity import save_locations
from .md_timing import time_value
from .phonon_inputs import _integer, _parse
from .qe_energy import failed_pw
from .qe_lattice import alat_angstrom, build_cell
from .qe_trajectory import (_DAMPED, _DAMPED_END, _LABEL, _NUM, _STEP_HEADER, _atoms,
                            _axes, _cell, _number, _summary_alat, _unit, iter_frames)
from .wannier_inputs import _masked, parse_namelists


@dataclass(frozen=True)
class Structure:
    cell: tuple  # Cartesian Å, one lattice vector per row
    unit: str    # angstrom or crystal
    atoms: list
    rows: tuple = ()   # Already validated positions, including optional if_pos.

    @property
    def labels(self):
        return [label for label, _ in self.atoms]


def _structure(cell, header, rows, alat, *, cartesian=False):
    unit, scale = _unit(header, 'ATOMIC_POSITIONS')
    atoms = _atoms(rows, unit, scale or alat, cell, keep_crystal=not cartesian)
    return Structure(cell, 'crystal' if unit == 'crystal' and not cartesian else 'angstrom',
                     atoms, tuple(rows))


def _with_constraints(text, selected, flags):
    nat = parse_namelists(text)['system']['nat']
    if type(nat) is not int or nat < 1 or not selected or min(selected) < 1 or max(selected) > nat:
        raise ValueError('原子编号超出 &SYSTEM 中的 nat 范围')
    if not re.fullmatch(r'[ \t]*[01][ \t]+[01][ \t]+[01][ \t]*', flags):
        raise ValueError('约束必须是三个 0 或 1')
    lines = text.splitlines(keepends=True)
    headers = [i for i, line in enumerate(_masked(text).splitlines())
               if re.match(r'\s*ATOMIC_POSITIONS\b', line, re.I)]
    if len(headers) != 1:
        raise ValueError('需要唯一的 ATOMIC_POSITIONS 卡')
    count = 0
    for i in range(headers[0]+1, len(lines)):
        body = re.split(r'[!#]', lines[i], maxsplit=1)[0]
        fields = list(re.finditer(r'\S+', body))
        if not fields:
            continue
        if count == nat:
            if re.match(r'\s*'+_LABEL+r'(?:\s+'+_NUM+r'){3}(?:\s|$)', body):
                raise ValueError('ATOMIC_POSITIONS 超出 nat 行')
            break
        # Validate the literal row without converting its coordinates or unit.
        _atoms([body], 'angstrom', None, None)
        count += 1
        if count in selected:
            end = fields[3].end()
            lines[i] = lines[i][:end]+'    '+' '.join(flags.split())+lines[i][fields[-1].end():]
    if count != nat:
        raise ValueError('ATOMIC_POSITIONS 原子数不足')
    return ''.join(lines)


def _input(text):
    model, cards = _parse(text)
    if 'control' not in model or model['system'].get('ibrav') != 0:
        raise ValueError('需要含 &CONTROL、ibrav=0 的 PW 输入')
    structure, alat = _explicit_geometry(model, cards)
    return model, structure, alat


def _explicit_geometry(model, cards, *, cartesian=False):
    system = model['system']
    unit, rows = cards['CELL_PARAMETERS']
    cell = build_cell(model, [row.split() for row in rows], unit)
    alat = alat_angstrom(system, cell)
    atom_unit, rows = cards['ATOMIC_POSITIONS']
    if not rows or len(rows) != system.get('nat'):
        raise ValueError('输入原子数与 nat 不符')
    structure = _structure(cell, 'ATOMIC_POSITIONS '+atom_unit, rows, alat, cartesian=cartesian)
    if 'ATOMIC_SPECIES' in cards:
        species = [row.split()[0] for row in cards['ATOMIC_SPECIES'][1]]
        if (len(species) != system.get('ntyp', len(species)) or len(set(species)) != len(species)
                or set(species) != set(structure.labels)):
            raise ValueError('ATOMIC_SPECIES 与原子标签不符')
    # Retain CELL_PARAMETERS alat on rewrite only for an explicit A/celldm.
    return structure, alat if unit == 'alat' else None


def _snapshot_context(text):
    """Serialize one Cartesian Å geometry for PW and MD, including legacy line numbers."""
    model, cards = _parse(text)
    system = model.get('system', {})
    nat, ntyp = _integer(system.get('nat'), 'nat'), _integer(system.get('ntyp'), 'ntyp')
    structure, _ = _explicit_geometry(model, cards, cartesian=True)
    counts = Counter(structure.labels)
    if len(counts) != ntyp:
        raise ValueError('原子类型数量与 ntyp 不一致')

    lines = _masked(text).splitlines()
    print(f'QE_STRUCT_NAT={nat}\nQE_STRUCT_NTYP={ntyp}')
    for name, key, size in [('CELL_PARAMETERS', 'CELL', 3), ('ATOMIC_POSITIONS', 'ATM', nat)]:
        header, = [i for i, line in enumerate(lines) if re.match(r'\s*'+name+r'\b', line, re.I)]
        indices = [i+1 for i in range(header+1, len(lines)) if lines[i].strip()][:size]
        print(f'QE_STRUCT_BEG{key}POS={indices[0]}\nQE_STRUCT_END{key}POS={indices[-1]}')

    def coordinates(name, i, point):
        unit, rows = cards[name]
        if unit == 'angstrom':
            start = int(name == 'ATOMIC_POSITIONS')
            return [v.replace('d', 'E').replace('D', 'E') for v in rows[i-1].split()[start:start+3]]
        return [format(v, '.17g') for v in point]

    for i, row in enumerate(structure.cell, 1):
        # Retain the historical 9-decimal truncation before choosing a k mesh.
        length = math.trunc(math.hypot(*row)*1e9)/1e9
        if length <= 0:
            raise ValueError('晶格向量长度必须大于零')
        print(f'QE_STRUCT_A_{i}={length:.9f}\nQE_STRUCT_K{i}={max(1, math.floor(30/length+.5))}')
        for axis, value in zip('XYZ', row):
            print(f'QE_STRUCT_CELL_{i}_{axis}={value:.9f}')
        print(f'QE_STRUCT_CELL_LINE_{i}='+' '.join(coordinates('CELL_PARAMETERS', i, row)))
    min_z = min(point[2] for _, point in structure.atoms)
    bottom_count = 0
    for i, (label, point) in enumerate(structure.atoms, 1):
        bottom = int(point[2]-min_z < 1e-5)
        bottom_count += bottom
        print(f'QE_STRUCT_ATOM_LINE_{i}={label}', *coordinates('ATOMIC_POSITIONS', i, point), bottom, sep='\t')
    print(f'QE_STRUCT_BOTTOM_COUNT={bottom_count}')
    for i, label in enumerate(sorted(counts), 1):
        print(f'QE_STRUCT_TYPE_{i}={label}\nQE_STRUCT_COUNT_{i}={counts[label]}')


def _rows(lines, start, count):
    rows = []
    while len(rows) < count:
        if start == len(lines):
            raise ValueError('结构表被截断')
        row = lines[start].strip()
        start += 1
        if row:
            rows.append(row)
    while start < len(lines) and not lines[start].strip():
        start += 1
    return rows, start


_FAILURE = re.compile(r'bfgs failed|'
                      r'maximum number of (?:steps|iterations)|maximum cpu time exceeded|'
                      r'molecular dynamics calculation|over-damped langevin dynamics calculation', re.I)


def _relax(text, fallback=None, prefix=None):
    """Commit cell and atoms together. A new variable cell is single-use."""
    jobs = list(re.finditer(r'^[ \t]*Program\s+PWSCF\b', text, re.I | re.M))
    if jobs:
        text = text[jobs[-1].start():]
    lines = text.splitlines()
    if prefix and any(name != prefix for name, _ in save_locations(lines, Path.cwd())):
        raise ValueError('输出中 .save 的前缀与输入不符')
    ibrav = nat = alat = fixed = pending = last = None
    variable = opened = final = done = in_dynamics = False
    frame, step = 0, None
    metadata = {'job': len(jobs) or 1}
    for index, raw in enumerate(lines):
        line = raw.strip()
        if match := re.match(r'bravais-lattice\s+index\s*=\s*([+-]?\d+)\s*$', line, re.I):
            ibrav = int(match[1])
        elif match := re.match(r'number of atoms/cell\s*=\s*(\d+)\s*$', line, re.I):
            if nat is not None and nat != int(match[1]):
                raise ValueError('同一 PWSCF 作业中原子数发生变化')
            nat = int(match[1])
        elif match := re.match(r'number of electrons\s*=\s*('+_NUM+r')\b', line, re.I):
            metadata['nelec'] = _number(match[1])
        elif (scale := _summary_alat(line)) is not None:
            alat = scale
        elif re.match(r'crystal axes:', line, re.I):
            rows, _ = _rows(lines, index+1, 3)
            fixed = _axes(line, rows, alat)
        elif match := re.search(r'number of bfgs steps\s*=\s*(\d+)|and\s+(\d+)\s+bfgs steps', line, re.I):
            step = int(match[1] or match[2])
        elif _STEP_HEADER.match(line) or _DAMPED.match(line):
            # Projected Verlet and damped variable-cell relaxation also print
            # 'Entering Dynamics'. Only an ionic convergence record clears it.
            in_dynamics = True
            opened = final = done = False
        elif _DAMPED_END.match(line):
            in_dynamics = opened = final = done = False
        elif line.lower() == 'end final coordinates':
            opened = False
        elif line.lower() == 'begin final coordinates':
            opened, final, done = True, False, False
            pending = None
        elif re.match(r'CELL_PARAMETERS\b', line, re.I):
            variable, final, done = True, False, False
            pending = None
            unit, explicit = _unit(line, 'CELL_PARAMETERS')
            alat = explicit or alat
            try:
                rows, end = _rows(lines, index+1, 3)
                if end >= len(lines) or not re.match(r'\s*ATOMIC_POSITIONS\b', lines[end], re.I):
                    continue
                pending = _cell([row.split() for row in rows], unit, alat)
            except ValueError:
                if last is None:
                    raise
        elif re.match(r'ATOMIC_POSITIONS\b', line, re.I):
            frame += 1
            final, done = False, False
            cell = pending if variable else fixed or fallback
            pending = None
            try:
                if ibrav != 0 or not nat or not cell:
                    raise ValueError('缺少同一作业的 ibrav=0、原子数或配套晶胞')
                rows, end = _rows(lines, index+1, nat)
                if end < len(lines) and re.match(r'\s*'+_LABEL+r'(?:\s+'+_NUM+r'){3}(?:\s|$)', lines[end]):
                    raise ValueError('ATOMIC_POSITIONS 超出 nat 行')
                current = _structure(cell, line, rows, alat)
            except ValueError:
                if last is None:
                    raise
                opened = False
                continue
            if last and last.labels != current.labels:
                raise ValueError('同一 PWSCF 作业中原子标签或顺序发生变化')
            last = current
            final = opened and end < len(lines) and lines[end].strip().lower() == 'end final coordinates'
            opened = False
            metadata.update(frame=frame, cell_source='parameters' if variable else 'axes' if fixed else 'input',
                            position_unit=_unit(line, 'ATOMIC_POSITIONS')[0])
            if step is not None:
                metadata['step'] = step
        elif re.fullmatch(r'JOB DONE\.?', line, re.I):
            done = True
    if last is None:
        raise ValueError('最后一次 PWSCF 作业中没有完整的弛豫结构')
    converged = final and done and not in_dynamics and not failed_pw(text) and not _FAILURE.search(text)
    metadata.update(normal_exit='YES' if done else 'NO', converged='YES' if converged else 'NO')
    step_text = f"BFGS 第 {metadata['step']} 步，" if 'step' in metadata else ''
    print(f"PWSCF 作业 {metadata['job']}，{step_text}结构帧 {metadata['frame']}，"
          + ('已收敛末态' if converged else '警告：仅为最近完整帧，无法确认弛豫收敛'), file=sys.stderr)
    return last, metadata


def _context(structure, source, **metadata):
    values = dict(source_kind=source, ibrav=0, normal_exit='NO', nat=len(structure.atoms),
                  cell_unit='angstrom', atom_unit=structure.unit)
    values.update(metadata)
    for key, value in values.items():
        print(key, value, sep='\t')
    for i, vector in enumerate(structure.cell, 1):
        print('cell_row', i, *vector, sep='\t')
    for i, (label, point) in enumerate(structure.atoms, 1):
        print('atom', i, label, *point, sep='\t')


def _read_context(text, *, cartesian=False):
    values, cells, atoms = {}, [], []
    for line in text.splitlines():
        key, *fields = line.split('\t')
        if key in ('cell_row', 'atom'):
            block = cells if key == 'cell_row' else atoms
            if fields[0] != str(len(block)+1) or len(fields) != (4 if key == 'cell_row' else 5):
                raise ValueError('结构行编号或列数错误')
            block.append(fields[1:])
        elif len(fields) == 1 and key not in values:
            values[key] = fields[0]
        else:
            raise ValueError('无效或重复的结构记录')
    if len(atoms) != int(values['nat']) or not atoms:
        raise ValueError('结构记录原子数与 nat 不符')
    unit, alat = _unit('CELL_PARAMETERS '+values['cell_unit'], 'CELL_PARAMETERS')
    cell = _cell(cells, unit, alat)
    structure = _structure(cell, 'ATOMIC_POSITIONS '+values['atom_unit'],
                           [' '.join(row) for row in atoms], alat, cartesian=cartesian)
    return structure, values


def _gjf(cell, atoms, target):
    if not cell:
        raise ValueError('缺少当前结构的晶胞')
    print('%mem=10gb\n%nproc=10\n#P B3LYP/6-31G*\n\nGenerated by qbox\n\n0 1', file=target)
    for label, point in chain(atoms, (('TV', row) for row in cell)):
        print(label, *(f'{x:.9f}' for x in point), sep='\t', file=target)
    print('\n', file=target)


def _render_nscf(text, context):
    from .band_count import recommended_bands
    from .nscf import edit, partial_occupation
    from .electron_count import count_electrons
    model, original, alat = _input(text)
    structure, status = _read_context(context)
    kind = str(model['control'].get('calculation', '')).lower()
    if kind not in ('relax', 'vc-relax') or status['source_kind'] != 'relax_output':
        raise ValueError('请提供对应的 relax 或 vc-relax 输入与输出')
    if status.get('converged') != 'YES' or status.get('normal_exit') != 'YES':
        raise ValueError('NSCF 需要完整的最终坐标、正常退出且无弛豫失败信息')
    if structure.labels != original.labels:
        raise ValueError('原子数、标签或顺序与输入不符')
    if kind == 'relax':
        # QE prints the initial crystal axes and alat at reduced precision.
        if any(not math.isclose(x, y, rel_tol=2e-5, abs_tol=1e-4)
               for a, b in zip(original.cell, structure.cell) for x, y in zip(a, b)):
            raise ValueError('输出的固定晶胞与输入不符')
        cell = original.cell
    else:
        if status['cell_source'] != 'parameters':
            raise ValueError('vc-relax 缺少末态的 CELL_PARAMETERS')
        cell = structure.cell
    # With A or celldm(1), QE requires CELL_PARAMETERS in units of that alat.
    cell_unit = 'alat' if alat else 'angstrom'
    vectors = [[x/(alat or 1.) for x in row] for row in cell]

    def vector(point):
        return '    '.join(f'{x:.12f}' for x in point)

    new_cell = [f' CELL_PARAMETERS {cell_unit}'] + ['   '+vector(row) for row in vectors]
    new_atoms = [f' ATOMIC_POSITIONS {structure.unit}'] + [
        '   '+label+'      '+vector(point) for label, point in structure.atoms]
    lines = text.splitlines(keepends=True)
    masked = _masked(text).splitlines()
    edits = []
    for name, card in [('CELL_PARAMETERS', new_cell), ('ATOMIC_POSITIONS', new_atoms)]:
        start, = [i for i, line in enumerate(masked) if re.match(r'\s*'+name+r'\b', line, re.I)]
        _, end = _rows(masked, start+1, len(card)-1)
        while not masked[end-1].strip():
            end -= 1
        edits.append((start, end, '\n'.join(card)+'\n'))
    for start, end, replacement in sorted(edits, reverse=True):
        lines[start:end] = [replacement]
    changes = {}
    nelec = float(status.get('nelec', 0))
    if not math.isfinite(nelec) or nelec < 0:
        raise ValueError('电子数无效')
    system = model['system']
    # summary.f90 uses F12.2. Prefer the full valence and net charge when
    # electron number is fixed, and reject an unrelated relax output.
    if not (model['control'].get('lfcp') or system.get('lgcscf')):
        try:
            precise = count_electrons(text)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            print(f'无法从 UPF 核实电子数（{exc}）。输出只保留两位小数，请复核电荷和占据。', file=sys.stderr)
        else:
            if nelec and abs(precise - nelec) > 0.0050001:
                raise ValueError('弛豫输出电子数与输入赝势及 tot_charge 不符')
            nelec = precise
    if nelec:
        changes['nbnd'] = recommended_bands(system, nelec)
        print(f"已根据电子数 {nelec:.12g} 为 NSCF 设置 nbnd = {changes['nbnd']}。", file=sys.stderr)
        changes.update(partial_occupation(system, nelec))
    return edit(''.join(lines), {'control': {'calculation': 'nscf', 'nstep': None},
                                 'system': changes})


def _md_key(mode, raw, *, interval=False):
    if mode == '1':
        return _integer(raw, 'MD 步数')
    if mode == '2':
        return Fraction(time_value(raw, 'MD 时间 (ps)', allow_zero=not interval))
    raise ValueError('无效 MD 提取方式')


def _md_selection(source, mode, start, interval='1', end=None):
    """Index timestamps once, validate the whole request, then stream only the chosen geometries."""
    start = _md_key(mode, start)
    end = start if end is None else _md_key(mode, end)
    interval = _md_key(mode, interval, interval=True)
    if end < start:
        raise ValueError('MD 结束值不能小于开始值')
    records = {}
    unavailable = 0
    variable_time = False
    label = '步数' if mode == '1' else '时间 (ps)'
    for i, frame in enumerate(iter_frames(source, require_cell=True)):
        if not frame.dynamics:
            continue
        raw = frame.step if mode == '1' else frame.time
        if not raw:
            unavailable += 1
            variable_time |= frame.variable and mode == '2'
            continue
        key = _md_key(mode, raw)
        records[key] = None if key in records else (i, frame.step, frame.time, frame.job, frame.dt_fs)
    if unavailable:
        print(f' 警告：{unavailable} 帧的 MD {label}缺失或打印溢出。只能按可读记录精确匹配。', file=sys.stderr)
        if variable_time:
            print(' QE 7.5 变胞 MD 的时间写在移动前，坐标写在移动后。请按步号提取。', file=sys.stderr)
    if not records:
        raise ValueError(f'没有可核对{label}的完整 MD 帧，请检查步号或时间是否溢出')
    keys = sorted(records)
    if start < keys[0] or end > keys[-1]:
        raise ValueError(f'请求超出 MD {label}范围 [{float(keys[0]):.15g}, {float(keys[-1]):.15g}]')
    count = (end-start)//interval + 1
    if count > len(keys):
        raise ValueError('请求数量超过可区分的 MD 帧数，请增大间隔以免重复命中')
    selected = {}
    for n in range(count):
        target = start + n*interval
        key = target
        if key not in records:
            if mode == '1':
                raise ValueError(f'没有 MD 第 {target} 步')
            if unavailable:
                raise ValueError('存在无法核对时间的帧，不能推断最近时间，请改用准确步号或时间')
            pos = bisect_left(keys, target)
            left, right = keys[pos-1], keys[pos]
            if target-left == right-target:
                raise ValueError(f'{float(target):.15g} ps 与相邻帧等距，请改用明确的步号')
            key = left if target-left < right-target else right
        record = records[key]
        if not record:
            raise ValueError('多个 MD 帧对应同一步数或时间，请指定唯一的步号或分开作业')
        index, step, time, job, dt_fs = record
        if key != target and (not dt_fs or abs(key-target)*1000 > Fraction(dt_fs)/2):
            raise ValueError(f'{float(target):.15g} ps 与最近帧相差超过半步，或日志缺少可核对的步长')
        if index in selected:
            raise ValueError(f'多个请求命中第 {step} 步（{time} ps），请增大间隔')
        selected[index] = (step, time, job, dt_fs)

    source.seek(0)
    for i, frame in enumerate(iter_frames(source, require_cell=True)):
        if i not in selected:
            continue
        if selected.pop(i) != (frame.step, frame.time, frame.job, frame.dt_fs):
            raise ValueError('提取期间 MD 日志发生变化')
        # CIF uses the actual direct vectors, independent of input ibrav.
        if frame.cell is None:
            raise ValueError('没有匹配的完整 MD 晶胞')
        yield frame
        if not selected:
            return
    raise ValueError('提取期间 MD 日志被截断')


def _md_frame(source, mode, target):
    return next(_md_selection(source, mode, target))


def main(action, filename, *args):
    path = Path(filename)
    if action == 'snapshot':
        _snapshot_context(path.read_text())
    elif action == 'constraints':
        with path.open(newline='') as source:
            sys.stdout.write(_with_constraints(source.read(), {int(s) for s in sys.stdin}, args[0]))
    elif action == 'md':
        mode, target, gjf = args
        with path.open() as source:
            frame = _md_frame(source, mode, target)
        with open(gjf, 'w') as output:
            _gjf(frame.cell, frame.atoms, output)
        print(frame.step or '-', frame.time or '-', frame.job, frame.dt_fs)
    elif action == 'md-select':
        mode, directory, *requested = args
        with path.open() as source:
            for i, frame in enumerate(_md_selection(source, mode, *requested)):
                with (Path(directory)/f'{i}.gjf').open('x') as output:
                    _gjf(frame.cell, frame.atoms, output)
                print(i, frame.step or '-', frame.time or '-', frame.job, frame.dt_fs)
    elif action == 'md-slice':
        # Compatibility bridge for callers that already selected a row range.
        nat, header, cell_start, cell_end, start, end, alat = args
        nat, cell_start, cell_end, start, end = map(int, (nat, cell_start, cell_end, start, end))
        if (nat <= 0 or end-start+1 != nat or cell_start < 2 or cell_end != cell_start+2
                or cell_end >= start-1 or (header and int(header) != cell_start-1)):
            raise ValueError('无效 MD 帧行范围')
        # Replay through the target, including all job/alat changes. Fail if
        # the supplied intervals no longer describe that exact frame.
        def selected_lines(source):
            yield f'number of atoms/cell = {nat}'
            if alat:
                yield f'lattice parameter (alat) = {alat} a.u.'
            last_cell = last_atom = None
            for i, line in enumerate(source, 1):
                if re.match(r'\s*(?:CELL_PARAMETERS\b|crystal axes:)', line, re.I):
                    last_cell = i
                if re.match(r'\s*ATOMIC_POSITIONS\b', line, re.I):
                    last_atom = i
                yield line
                if i == end:
                    if last_atom != start-1 or last_cell != cell_start-1:
                        raise ValueError('MD 结构表位置不符')
                    return
            raise ValueError('MD 帧被截断')
        with path.open() as source:
            frame = None
            for frame in iter_frames(selected_lines(source), require_cell=True):
                pass
        if frame is None or len(frame.atoms) != nat:
            raise ValueError('无效 MD 帧')
        _gjf(frame.cell, frame.atoms, sys.stdout)
    elif action == 'input':
        _context(_input(path.read_text())[1], 'pw_input')
    elif action == 'relax':
        fallback = prefix = None
        if args:
            model, template, _ = _input(Path(args[0]).read_text())
            prefix = model['control'].get('prefix', 'pwscf')
            if str(model['control'].get('calculation')).lower() == 'relax':
                fallback = template.cell
        geometry, metadata = _relax(path.read_text(), fallback, prefix)
        _context(geometry, 'relax_output', **metadata)
    elif action == 'gjf':
        structure, _ = _read_context(path.read_text(), cartesian=True)
        _gjf(structure.cell, structure.atoms, sys.stdout)
    elif action == 'nscf':
        sys.stdout.write(_render_nscf(path.read_text(), Path(args[0]).read_text()))
    else:
        raise ValueError(action)


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except (IndexError, KeyError, OSError, TypeError, ValueError, OverflowError) as exc:
        sys.exit(f'结构处理失败：{exc}')
