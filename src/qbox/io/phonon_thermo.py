"""Check QE 7.5 Gamma displacements before preparing Shermo wavenumbers.

PH representation numbers are not normal-mode indices. QE writes signed
frequencies to dynmat filout, but clamps imaginary modes to zero in filmol.
The latter supplies the atom identities and coordinates missing from filout.
"""
from __future__ import annotations

import math
from pathlib import Path
import re

import numpy as np

from .phonon_inputs import _number, _parse
from .phonon_provenance import verify_force_structure
from .qe_lattice import BOHR_ANGSTROM


_FREQ = re.compile(r'freq\s*\(\s*(\d+)\s*\)\s*=\s*(\S+)\s*\[THz\]\s*=\s*(\S+)\s*\[cm-1\]', re.I)
# dynmat prints displacements to six decimal places. These tolerances allow
# rounding of a projected zero mode, never removal by frequency alone.
_ZERO_CM = 0.1
_LEAKAGE = 1.e-5


def _values(text, count):
    fields = text.split()
    if len(fields) != count:
        raise ValueError(f'应有 {count} 个数值，实际读到 {text!r}。')
    return [_number(field, '声子数据') for field in fields]


def _gamma(row):
    match = re.fullmatch(r'q\s*=\s*(?:\(([^()]*)\)|([^()]+))', row.strip(), re.I)
    if not match or any(_values(match[1] or match[2], 3)):
        raise ValueError('Shermo 只接受单一 Γ 点（q = 0 0 0）的振动结果。')


def _frequency(row, index):
    match = _FREQ.fullmatch(row.strip())
    if not match or int(match[1]) != index:
        raise ValueError(f'Γ 点频率表应连续、无重复，无法确认第 {index} 模。')
    thz, cm = _values(f'{match[2]} {match[3]}', 2)
    if abs(thz * 1.e12 / 2.99792458e10 - cm) > 2.e-5:
        raise ValueError(f'第 {index} 模的 THz 与 cm⁻¹ 数值不一致。')
    return cm


def _read_modes(path, nat):
    # PHonon/PH/write_eigenvectors.f90:writemodes, not write_eigenvectors.
    rows = [row.strip() for row in path.read_text().splitlines() if row.strip()]
    count = 3 * nat
    if (len(rows) != 4 + count * (nat + 1)
            or not rows[0].lower().startswith('diagonalizing the dynamical matrix')
            or any(not re.fullmatch(r'\*+', rows[i]) for i in (2, -1))):
        raise ValueError(f'{path.name} 应只含一个完整的 dynmat filout 表（{count} 个振型）。')
    _gamma(rows[1])
    frequencies = np.empty(count)
    vectors = np.empty((count, nat, 3), dtype=complex)
    for index in range(count):
        start = 3 + index * (nat + 1)
        frequencies[index] = _frequency(rows[start], index + 1)
        for atom in range(nat):
            row = rows[start + atom + 1]
            if not (row.startswith('(') and row.endswith(')')):
                raise ValueError('dynmat 位移行不完整。')
            parts = np.asarray(_values(row[1:-1], 6))
            vectors[index, atom] = parts[::2] + 1j * parts[1::2]
    if not np.allclose(np.linalg.norm(vectors.reshape(count, count), axis=1), 1., atol=1.e-4, rtol=0):
        raise ValueError('需要 dynmat filout 的归一化位移，不能使用 fileig 或不完整的振型。')
    return frequencies, vectors


def _check_molden(path, scf, coords, frequencies, vectors):
    # writemolden: coordinates in bohr, F8.2 unsigned frequencies (negative
    # eigenvalues become 0), F10.5 real part of normalized Gamma displacements.
    rows = [row.strip() for row in path.read_text().splitlines() if row.strip()]
    count = len(frequencies)
    first = count + 3
    start = first + scf.nat + 1
    if (len(rows) != start + count * (scf.nat + 1)
            or [row.upper() for row in rows[:2]] != ['[MOLDEN FORMAT]', '[FREQ]']
            or rows[first - 1].upper() != '[FR-COORD]' or rows[start - 1].upper() != '[FR-NORM-COORD]'):
        raise ValueError(f'{path.name} 必须是单次 dynmat 生成的完整 Molden 文件，含 3N 个振型和 N 个原子。')
    for i, (label, _) in enumerate(scf.atoms):
        fields = rows[first + i].split()
        if (fields[0] != label or not np.allclose(_values(' '.join(fields[1:]), 3),
                coords[i] / BOHR_ANGSTROM, atol=1.e-5, rtol=1.e-7)):
            raise ValueError(f'Molden 第 {i + 1} 个原子的类型或坐标与 SCF 不符。')
    for index, freq in enumerate(frequencies):
        offset = start + index * (scf.nat + 1)
        if (abs(_number(rows[2 + index], 'Molden 频率') - max(0., freq)) > .005001
                or rows[offset].lower().split() != ['vibration', str(index + 1)]):
            raise ValueError(f'Molden 与 dynmat filout 的第 {index + 1} 模编号或频率不符。')
        parts = [_values(row, 3) for row in rows[offset + 1:offset + scf.nat + 1]]
        if not np.allclose(parts, vectors[index].real, atol=5.6e-6, rtol=0):
            raise ValueError(f'Molden 与 dynmat filout 的第 {index + 1} 模位移不符。')


def _ph_atoms(path, scf, coords, masses):
    """Read one complete PH run, including wrapped Compute atoms records."""
    text = path.read_text()
    starts = list(re.finditer(r'^\s*Program\s+PHONON\b', text, re.M | re.I))
    ends = list(re.finditer(r'^\s*JOB\s+DONE\.', text, re.M | re.I))
    if (len(starts) != 1 or len(ends) != 1 or starts[0].end() >= ends[0].start()
            or re.search(r'Error in routine|convergence NOT achieved', text, re.I)):
        raise ValueError('请提供单个成功结束的 ph.x 作业，拒绝追加、报错或未完成的日志。')
    other = text[:starts[0].start()] + text[ends[0].end():]
    if re.search(r'Compute atoms|Calculation of q|Diagonalizing the dynamical matrix|freq\s*\(', other, re.I):
        raise ValueError('ph.x 日志在完整作业之外另含声子数据，请单独提供本次作业。')
    text = text[starts[0].end():ends[0].start()]
    calculations = re.findall(r'Calculation of (q\s*=.*)', text, re.I)
    if len(calculations) != 1:
        raise ValueError('ph.x 需要单一的 Γ 点计算，不能使用多 q 点或不完整输出。')
    _gamma(calculations[0])
    blocks = re.split(r'Computing dynamical matrix for\s*\n', text, flags=re.I)
    if len(blocks) != 2 or len(re.findall('Diagonalizing the dynamical matrix', text, re.I)) != 1:
        raise ValueError('ph.x 输出需要唯一的 Γ 点计算和对角化结果，不支持多 q 点。')
    header, body = blocks
    _gamma(body.split('\n', 1)[0])
    body, result = re.split('Diagonalizing the dynamical matrix', body, flags=re.I)
    result = [row.strip() for row in result.splitlines() if row.strip()]
    if (len(result) < 3 * scf.nat + 3 or any(not re.fullmatch(r'\*+', result[i])
            for i in (1, 3 * scf.nat + 2)) or len(_FREQ.findall(text)) != 3 * scf.nat):
        raise ValueError('ph.x Γ 点频率表缺失、重复或不满足 3N。')
    _gamma(result[0])
    raw = [_frequency(result[i + 2], i + 1) for i in range(3 * scf.nat)]
    # Restrict the atom match to the PH summary, skipping PW initialization.
    sites = re.split('Atoms inside the unit cell:', header, flags=re.I)
    alat = re.findall(r'lattice parameter\s*\(alat\)\s*=\s*(\S+)', header, re.I)
    counts = re.findall(r'number of atoms/cell\s*=\s*(\d+)', header, re.I)
    if len(sites) != 2 or not alat or not counts or int(counts[-1]) != scf.nat:
        raise ValueError('ph.x 原子摘要缺失或原子数与 SCF 不符。')
    scale = _number(alat[-1], 'PH alat') * BOHR_ANGSTROM
    axes = re.findall(r'^\s*a\(\s*([123])\)\s*=\s*\(([^()]+)\)', sites[0], re.M | re.I)[-3:]
    if (scale <= 0 or [i for i, _ in axes] != ['1', '2', '3']
            or not np.allclose([_values(row, 3) for _, row in axes], np.asarray(scf.cell) / scale,
                               atol=5.1e-5, rtol=3.e-5 / scale)):
        raise ValueError('ph.x 晶胞与 SCF 不符或不完整。')
    atoms = re.findall(r'^\s*(\d+)\s+(.+?)\s+tau\(\s*(\d+)\)\s*=\s*\(([^()]+)\)',
                       sites[1], re.M | re.I)
    if len(atoms) != scf.nat:
        raise ValueError('ph.x 原子位置表不完整。')
    for i, (index, site, tau, xyz) in enumerate(atoms):
        # PH writes A6,F8.4 without an extra separator for heavy species.
        label, mass = (site.split() if len(site.split()) == 2 else (site[:-8].strip(), site[-8:]))
        if (int(index) != i + 1 or int(tau) != i + 1 or label != scf.atoms[i][0]
                or abs(_number(mass, 'PH 原子质量') - masses[i]) > 5.1e-5
                or not np.allclose(_values(xyz, 3), coords[i] / scale, atol=5.1e-6, rtol=3.e-5 / scale)):
            raise ValueError(f'ph.x 第 {i + 1} 个原子的类型、质量或坐标与 SCF 不符。')
    lists = re.split(r'^\s*Compute atoms\s*:\s*', body, flags=re.M | re.I)
    if len(lists) != 2:
        raise ValueError('ph.x 缺少唯一的 Compute atoms 列表，无法确认实际参与振动的原子。')
    selected = []
    for row in lists[1].splitlines():
        if not re.fullmatch(r'(?:\s*\d+\s*,)+\s*', row):
            break
        selected.extend(map(int, re.findall(r'\d+', row)))
    if (not selected or len(set(selected)) != len(selected) or min(selected) < 1
            or max(selected) > scf.nat or len(selected) == scf.nat):
        raise ValueError('Compute atoms 必须给出不重复、未越界且有固定基底的原子子集。')
    # Each selected irrep contributes npert independent perturbations. A
    # partial irrep calculation can move M sites without spanning their 3M DOF.
    reps = re.findall(r'^\s*Representation\s+(\d+)\s+(\d+)\s+modes\s*-(.*)$',
                      lists[0], re.M | re.I)
    active = sum(int(n) for _, n, status in reps
                 if re.search(r'(?:To be done|\bDone)\s*$', status, re.I))
    if ([int(i) for i, _, _ in reps] != list(range(1, len(reps) + 1))
            or sum(int(n) for _, n, _ in reps) != 3 * scf.nat or active != 3 * len(selected)):
        raise ValueError('ph.x 的不可约表示维数未覆盖全部所选原子的 3M 个自由度。')
    return tuple(selected), raw


def _gas_weights(coords, masses, weighted):
    # Translate about the center of mass, then construct infinitesimal
    # rotations. SVD automatically drops rotation about a linear molecule.
    centered = coords - np.average(coords, axis=0, weights=masses)
    basis = np.concatenate((np.broadcast_to(np.eye(3), (len(masses), 3, 3)),
                            np.cross(np.eye(3), centered[:, None, :])), axis=1)
    basis *= np.sqrt(masses)[:, None, None]
    basis = basis.transpose(0, 2, 1).reshape(-1, 6)
    try:
        u, singular, _ = np.linalg.svd(basis, full_matrices=False)
    except np.linalg.LinAlgError as exc:
        raise ValueError('气相分子平动及转动子空间计算未收敛，请检查原子坐标和质量。') from exc
    rank = int(np.count_nonzero(singular > singular[0] * 1.e-8))
    if rank not in (5, 6):
        raise ValueError('无法确认气相分子的平动和转动自由度，请检查坐标。')
    return np.sum(abs(weighted @ u[:, :rank])**2, axis=1), rank


def _paired_files(source, system, prefix):
    root = source.parent
    modes = root / (prefix + '.dynmat.modes')
    molden = root / (prefix + '.molden')
    if system == 'gas':
        if source.name.endswith('.dynmat.modes'):
            modes = source
            molden = root / (source.name.removesuffix('.dynmat.modes') + '.molden')
        else:
            molden = source
            if source.name.endswith('.molden'):
                modes = source.with_suffix('.dynmat.modes')
            elif source.name == 'dynmat.mold' and not modes.is_file():
                modes = root / 'dynmat.out'
    if not modes.is_file() or not molden.is_file():
        raise ValueError(f'需要同一 Γ 点 dynmat 的 {modes.name} 和 {molden.name}。'
                         'Molden 会把虚频记为零，不能单独使用。请按声子输入说明运行 dynmat.x。')
    return modes, molden


def _gas_masses(scf, modes, molden):
    """Resolve dynmat's effective masses, including per-species overrides."""
    root = modes.parent
    stem = modes.name.removesuffix('.dynmat.modes')
    control = root / ('dynmat.in' if modes.name == 'dynmat.out' else stem + '.dynmat.in')
    if not control.is_file():
        # A matching header alone cannot exclude a dynmat mass override.
        # Reject a conflict instead of treating it as missing evidence.
        matrix = root / ('matdyn' if modes.name == 'dynmat.out' else
                         stem + ('.dynG.xml' if scf.use_xml else '.dynG'))
        if matrix.is_file():
            verify_force_structure(matrix, scf, gamma=True)
            return False, f'{matrix} 的质量与 SCF 一致，但缺少 {control.name}，无法排除 amass 覆盖。'
        return False, f'缺少 {control.name}，无法确认动力学矩阵来源及 amass 覆盖。'
    # Use the strict parser here: a packed array must never be silently
    # truncated to its first item when matching the mass table.
    settings = _parse(control.read_text())[0].get('input')
    if settings is None:
        raise ValueError(f'{control.name} 缺少 &INPUT。')
    for key, default, product in (('filout', 'dynmat.out', modes), ('filmol', 'dynmat.mold', molden)):
        if (root / str(settings.get(key, default))).resolve() != product.resolve():
            raise ValueError(f'{control.name} 中的 {key} 与所选振型文件不符。')
    matrix = (root / str(settings.get('fildyn', 'matdyn'))).resolve()
    overrides = {}
    for key, value in settings.items():
        if not key.startswith('amass'):
            continue
        match = re.fullmatch(r'amass(?:\((\d+)\))?', key)
        if not match:
            raise ValueError(f'无法核对 {key}，请在 dynmat 输入中按物种明确填写 amass(i)。')
        index = int(match[1] or '1')
        mass = _number(value, key)
        # dynmat.f90:170,178 takes nonpositive entries from the PH header.
        if mass > 0 and 1 <= index <= scf.ntyp:
            if not math.isclose(mass, scf.species[index - 1].mass, rel_tol=1.e-9):
                raise ValueError(f'{control.name} 中 {key}={mass} 与 SCF 质量不符，请核对同位素并重算振型。')
            overrides[index] = mass
    if not matrix.is_file():
        return False, f'缺少 {control.name} 指定的 {matrix}，无法核对原始动力学矩阵。'
    verify_force_structure(matrix, scf, gamma=True, mass_overrides=overrides)
    if min(p.stat().st_mtime_ns for p in (modes, molden)) < max(
            p.stat().st_mtime_ns for p in (matrix, control)):
        raise ValueError('振型早于 dynmat 输入或原始动力学矩阵，请使用同批文件或重新运行 dynmat.x。')
    return True, f'已按 {control} 及 {matrix} 核对 Γ 点结构和有效质量（含 amass 覆盖）。'


def shermo_modes(scf, system, source, *, confirm_masses=None):
    """Return checked frequencies, atoms and notes, or None on cancellation."""
    source = Path(source).expanduser().resolve()
    labels = {item.label: item.mass for item in scf.species}
    masses = np.array([labels[name] for name, _ in scf.atoms])
    coords = np.array([xyz for _, xyz in scf.atoms]) @ np.asarray(scf.cell)
    notes = []
    if system == 'adsorbate':
        selected, raw = _ph_atoms(source, scf, coords, masses)
        notes += [f'ph.x 单作业 Γ 点原子列表来自 {source}，实际参与原子为 ' + ' '.join(map(str, selected)),
                  f'PH 原始全矩阵有 {sum(f < 0 for f in raw)} 个负频，吸附振动按去除固定块耦合后的 dynmat 结果判定。']
    else:
        selected = tuple(range(1, scf.nat + 1))
    modes, molden = _paired_files(source, system, scf.file_prefix)
    if system == 'adsorbate' and min(p.stat().st_mtime_ns for p in (modes, molden)) < source.stat().st_mtime_ns:
        raise ValueError('dynmat 结果早于所选 ph.x 日志，请用同一作业的动力学矩阵重新运行 dynmat.x。')
    frequencies, vectors = _read_modes(modes, scf.nat)
    _check_molden(molden, scf, coords, frequencies, vectors)
    if system == 'gas':
        # Normalization and subspace checks are invariant under m -> c*m.
        verified, detail = _gas_masses(scf, modes, molden)
        table = 'SCF 物种质量（u） ' + '、'.join(f'{s.label}={s.mass}' for s in scf.species)
        if not verified:
            if confirm_masses is None:
                raise ValueError(f'{detail} 请核对生成振型时使用的质量。{table}')
            if not confirm_masses(detail, table):
                return None
            detail += '原质量未经程序验证，用户已确认生成振型时质量与 SCF 一致。'
        notes.extend((detail, table))
    if system == 'adsorbate':
        # Removing off-diagonal coupling to a zero fixed block preserves
        # tr(D) = sum(sign(nu)*nu²), even though individual eigenvalues move.
        # Allow for F12.8 force constants and F15.6 signed frequencies in QE.
        trace_ph = math.fsum(f * abs(f) for f in raw)
        trace_dyn = math.fsum(f * abs(f) for f in frequencies)
        tolerance = .25 * np.sum(1. / masses) + 1.1e-6 * (sum(map(abs, raw)) + np.sum(abs(frequencies)))
        if abs(trace_ph - trace_dyn) > tolerance:
            raise ValueError('ph.x 与 dynmat 的质量加权动力学矩阵迹不符，请核对 Γ 点作业、质量和 ASR。')
    notes.append(f'Γ 点带符号频率及位移来自 {modes}，已用 {molden} 核对原子、坐标和振型。')
    weighted = (vectors * np.sqrt(masses)[None, :, None]).reshape(len(frequencies), -1)
    weighted /= np.linalg.norm(weighted, axis=1, keepdims=True)
    if not np.allclose(weighted @ weighted.conj().T, np.eye(len(weighted)), rtol=0, atol=2.e-4):
        raise ValueError('dynmat 振型在 SCF 质量加权后不正交，请检查原子质量、顺序和文件来源。')
    if system == 'gas':
        weights, expected = _gas_weights(coords, masses, weighted)
        kind = '平动和转动'
        remedy = "请检查分子几何并使用 dynmat asr='zero-dim'。"
    else:
        fixed = ~np.isin(np.arange(1, scf.nat + 1), selected)
        weights = np.sum(abs(weighted.reshape(vectors.shape)[:, fixed, :])**2, axis=(1, 2))
        expected = 3 * (scf.nat - len(selected))
        kind = '固定原子'
        remedy = "请检查 nat_todo，并使用 dynmat asr='no' 和 remove_interaction_blocks=.true.。"
    excluded = weights >= 1. - _LEAKAGE
    if (np.count_nonzero(excluded) != expected or np.any(weights[~excluded] > _LEAKAGE)
            or np.any(abs(frequencies[excluded]) > _ZERO_CM)):
        raise ValueError(f'无法按质量加权位移确认 {expected} 个{kind}近零模（|ν| ≤ {_ZERO_CM} cm⁻¹）。{remedy}')
    bad = np.flatnonzero(~excluded & (frequencies <= 0))
    if len(bad):
        details = '、'.join(f'{i + 1} ({frequencies[i]:.6f} cm⁻¹)' for i in bad)
        raise ValueError(f'内部振动存在虚频或零频，第 {details} 模。请核查结构和收敛性，未生成 Shermo 输入。')
    notes.append(f'按质量加权位移排除 {expected} 个{kind}近零模（|ν| ≤ {_ZERO_CM} cm⁻¹，'
                 f'其中 {np.count_nonzero(frequencies[excluded] < 0)} 个负频）。保留全部正频内部振动。')
    return [f'{value:.6f}' for value in frequencies[~excluded]], selected, notes
