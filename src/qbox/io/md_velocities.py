"""Create and validate QE pw.x Verlet velocities in bohr per Rydberg time."""
import hashlib
import json
import math
from pathlib import Path
import re
import sys

from .qe_units import AMU_RY, RY_TO_EV
from .qe_values import mask, number
from .species_validation import validate_labels
from .wannier_inputs import parse_qe

# QE 7.5 Modules/constants.f90 and PW/src/dynamics_module.f90 (md_init,
# compute_ekin): vel/alat is squared and multiplied by alat**2 again.
UNIT = 'bohr/(hbar/Ry)'
KINETIC_EV = .5 * AMU_RY * RY_TO_EV
HEADER = 'ATOMIC_VELOCITIES a.u.'
MARKER = 'qbox-md-v1 '
ZERO = (0., 0., 0.)


def _positive(value):
    value = number(value)
    if value <= 0:
        raise ValueError('质量和动能必须是有限正数')
    return value


def _direction(fields):
    vector = tuple(number(x) for x in fields)
    norm = math.hypot(*vector)
    if len(vector) != 3 or not 0 < norm < math.inf:
        raise ValueError('速度方向必须是三个有限数且非零')
    return tuple(x / norm for x in vector)


def _translation(target, direction, mass):
    speed = math.sqrt(target / KINETIC_EV / mass)
    if not 0 < speed < math.inf:
        raise ValueError('目标速度超出数值范围')
    return tuple(speed * x for x in direction)


def _energy(masses, velocities):
    result = KINETIC_EV * math.fsum(
        mass * math.hypot(*v)**2 for mass, v in zip(masses, velocities, strict=True))
    if not math.isfinite(result):
        raise ValueError('动能超出数值范围')
    return result


def _first_step_energy(masses, velocities, flags, energy):
    # QE Verlet subtracts both centre-of-mass displacements only when
    # every coordinate is free (PW/src/dynamics_module.f90:314-335).
    if any('0' in row for row in flags):
        return energy
    total = math.fsum(masses)
    centre = tuple(math.fsum(m*v[j] for m, v in zip(masses, velocities))/total for j in range(3))
    relative = (tuple(x-y for x, y in zip(v, centre)) for v in velocities)
    return _energy(masses, relative)


def _format(value):
    decimal = f'{value:.9f}'
    return decimal if float(decimal) == value else f'{value:.17g}'


def _rows(labels, velocities):
    return ''.join(label+'    '+'    '.join(map(_format, v))+'\n'
                   for label, v in zip(labels, velocities))


def _create(symbols_file, masses_file, energy, direction):
    labels = Path(symbols_file).read_text().split()
    masses = [_positive(x) for x in Path(masses_file).read_text().split()]
    if not labels or len(labels) != len(masses):
        raise ValueError('缺少配对的原子符号和质量')
    validate_labels(dict.fromkeys(labels), velocities=True)
    target, vector = _positive(energy), _direction(direction.split())
    mass = math.fsum(masses)
    velocities = [_translation(target, vector, mass)] * len(labels)
    if not math.isclose(_energy(masses, velocities), target, rel_tol=1e-12):
        raise ValueError('生成速度的反算动能与目标不符')
    body = _rows(labels, velocities)
    meta = dict(unit=UNIT, target_eV=target, direction=vector, masses_amu=dict(zip(labels, masses)),
                rows_sha256=hashlib.sha256(body.encode()).hexdigest())
    # One file and one atomic publication. No detached metadata to go stale.
    print(HEADER+' ! '+MARKER+json.dumps(meta, separators=(',', ':'), allow_nan=False))
    print(body, end='')
    print(f'团簇/分子总质量 {mass:.12g} amu，速度单位 {UNIT}', file=sys.stderr)


def _read_velocity_file(path):
    labels, values, meta, header = [], [], None, False
    for raw in Path(path).read_text().splitlines():
        line, _, comment = raw.partition('!')
        fields = line.split('#', 1)[0].split()
        if not fields:
            continue
        if fields[0].upper() == 'ATOMIC_VELOCITIES':
            if header or labels or fields[1:] not in ([], ['a.u.']):
                raise ValueError(f'需要唯一的 {HEADER} 表头')
            header = True
            if comment.strip().startswith('qbox-md'):
                if not comment.strip().startswith(MARKER):
                    raise ValueError('无法识别速度文件的 qbox 单位记录')
                meta = json.loads(comment.strip()[len(MARKER):])
                if not isinstance(meta, dict) or meta.get('unit') != UNIT:
                    raise ValueError('速度单位记录损坏')
            continue
        if len(fields) != 4 or not re.fullmatch(r'[A-Z][a-z]?([0-9_][A-Za-z0-9_]*)?', fields[0]):
            raise ValueError('速度行必须是一个原子标签和三个有限数值')
        labels.append(fields[0])
        values.append(tuple(number(x) for x in fields[1:]))
    if not labels:
        raise ValueError('速度表为空')
    if meta is not None:
        if hashlib.sha256(_rows(labels, values).encode()).hexdigest() != meta['rows_sha256']:
            raise ValueError('速度表与生成记录不符，请用 qbox --task cluster-velocities 重新生成')
        old = [_positive(meta['masses_amu'][label]) for label in labels]
        target, direction = _positive(meta['target_eV']), _direction(meta['direction'])
        expected = _translation(target, direction, math.fsum(old))
        if any(not math.isclose(x, y, rel_tol=1e-12) for row in values for x, y in zip(row, expected)):
            raise ValueError('速度与原始动能、方向或质量记录不符')
        return labels, values, (target, direction, old)
    print(f'警告：手工或旧速度文件缺少目标记录，按 QE {UNIT} 原值读取，不自动换算。'
          '旧版速度请用 qbox --task cluster-velocities 重新生成。', file=sys.stderr)
    return labels, values, None


def _card_rows(qe, name):
    start, end, _ = qe.cards[name]
    return [line.split() for line in mask(qe.text[start:end]).splitlines()[1:] if line.strip()]


def _apply(md_file, velocity_file):
    # Read the actual, staged ATOMIC_SPECIES/ATOMIC_POSITIONS just written.
    qe = parse_qe(Path(md_file).read_text())
    validate_labels(qe.species, velocities=True)
    species = {row[0]: _positive(row[1]) for row in _card_rows(qe, 'ATOMIC_SPECIES')}
    atoms = _card_rows(qe, 'ATOMIC_POSITIONS')
    labels = [row[0] for row in atoms]
    masses = [species[label] for label in labels]
    flags = [row[4:] or ['1']*3 for row in atoms]
    cluster, velocities, meta = _read_velocity_file(velocity_file)
    n = len(cluster)
    matches = [i for i in range(len(labels)-n+1) if labels[i:i+n] == cluster]
    if len(matches) != 1:
        raise ValueError('速度表必须唯一匹配 ATOMIC_POSITIONS 中一组连续且同序的原子')
    start = matches[0]
    cluster_masses = masses[start:start+n]
    mass = math.fsum(cluster_masses)
    if meta is not None:
        target, vector, old_masses = meta
        if cluster_masses != old_masses:
            print('生成时的质量与本次 MD 有差异，按最终质量重新计算同向平动速度。', file=sys.stderr)
            velocities = [_translation(target, vector, mass)] * n
    full = [ZERO] * len(labels)
    full[start:start+n] = velocities
    for i, (row, v) in enumerate(zip(flags, full), 1):
        if any(f == '0' and x != 0 for f, x in zip(row, v)):
            raise ValueError(f'第 {i} 个原子的固定方向存在非零初速度，请检查底层选择和速度表')
    energy = _energy(masses, full)
    first_step = _first_step_energy(masses, full, flags, energy)
    if not math.isclose(energy, first_step, rel_tol=1e-12):
        print('警告：体系没有固定坐标，QE Verlet 将扣除整个体系的质心平动。', file=sys.stderr)
    print(f'匹配原子 {start+1}–{start+n}，总质量 {mass:.12g} amu，速度卡动能 {energy:.12g} eV，'
          f'首步预计动能 {first_step:.12g} eV。', file=sys.stderr)
    if meta is not None:
        if not all(math.isclose(e, target, rel_tol=1e-12) for e in (energy, first_step)):
            raise ValueError(f'无法保留目标 {target:.12g} eV，请核对基底约束或显式提供手工速度')
        print(f' ! qbox target_eV={target:.17g}, cluster_mass_amu={mass:.17g}, unit={UNIT}')
    print(' '+HEADER)
    print(_rows(labels, full), end='')


def main(action, *args):
    if action == 'create':
        _create(*args)
    elif action == 'apply':
        _apply(*args)
    elif action == 'energy':
        _positive(args[0])
    elif action == 'direction':
        _direction(args[0].split())
    else:
        raise ValueError('未知的速度操作')


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except (ValueError, TypeError, KeyError, IndexError, OSError, OverflowError) as exc:
        sys.exit(f'ATOMICs_VELOCITIES 处理失败：{exc}')
