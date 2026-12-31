"""Read-only, conservative QE SCF/NSCF output discovery.

``read_output(path, source, *, run_root=None)`` validates a single completed
PWSCF run against an SCF/NSCF input; ``discover_outputs`` returns every valid output
in the supplied directories (nonrecursive). Relative source UPF paths use
``run_root``, defaulting to the source input's parent. No executable is run.

Energy fields are in eV, on the output's unchanged QE energy reference. Fermi
energy is only an explicitly printed common Fermi energy in the final result;
HOMO/LUMO never substitute for it. Eigenvalue bounds cover the final printed
band blocks, not a validated Wannier interpolation interval. ``nbnd`` is the
reported number of Kohn-Sham states (per spin channel for collinear runs).
``gap_reference`` is a separate sampled-gap occupation reference, available
only for neutral, scalar, fixed-occupation NSCF with complete uniform-grid
eigenvalues and empty bands; it never replaces ``fermi_energy``. A finite
sampling gap is not proof of a gap throughout the interpolated Brillouin zone.

QE prints the same calculation heading for NSCF and bands. NSCF therefore
requires a readable accompanying input to establish its calculation type.
For matching, actual UPFs and their output MD5 checksums must be available;
older/stripped output without sufficient provenance is rejected, not guessed.
Input-file checks cannot prove that a subsequently edited input was the one
used historically; output geometry, cutoffs, spin, electrons, XC and UPF
checksums are independently checked wherever QE prints them.
"""
from decimal import DecimalException
import hashlib
import math
import os
from pathlib import Path
import re
from types import SimpleNamespace

from .band_count import scalar_filling, total_moment
from .lattice_math import crystal_kpoint
from .pw_model import check_exchange, check_physical_model, explicit_exchange, indexed_hubbard, physical_settings
from .qe_energy import _level_fields, last_level, multiple_fermi_levels, occupation_edges
from .qe_values import NUMBER_PATTERN as _NUM, number as _float, plane_wave_cutoff
from .upf_header import parse_header, xc_family
from .wannier_basis_help import _decimal_valence, _electron_count, _upf_paths, _upf_text
from .wannier_inputs import _fractional, _same_sites, parse_qe
from .wannier_mesh import (_alat, _klist, _matches_bands, _mesh, _nscf_input_matches_output,
                           _points_match, _same_kpoint_order)


_FLAGS = re.I | re.M


def _value(text, expression, description):
    match = re.search(expression, text, _FLAGS)
    if match is None:
        raise ValueError(f'输出缺少{description}，无法可靠核对。')
    return _float(match[1])


def _absolute(path):
    return Path(os.path.abspath(Path(path).expanduser()))


def _input(path):
    try:
        return parse_qe(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError) as error:
        raise ValueError(f'无法读取并解析 QE 输入 {path}：{error}') from error


def _source(path, run_root):
    path = _absolute(path)
    qe = _input(path)
    if str(qe.get('control', 'calculation', 'scf')).lower() not in ('scf', 'nscf'):
        raise ValueError('核对来源必须是 calculation=scf 或 nscf 的 QE 输入。')
    return path, qe, _absolute(run_root) if run_root is not None else path.parent


def _companion(path, text, run_root):
    reference = re.search(r'^\s*Reading input from\s+(.+?)\s*$', text, _FLAGS)
    if reference and reference[1].strip().lower() not in ('stdin', 'standard input'):
        name = Path(reference[1].strip().strip('\'"')).expanduser()
        choices = [name] if name.is_absolute() else [run_root / name, path.parent / name]
        for candidate in choices:
            if candidate.exists() or candidate.is_symlink():
                return _absolute(candidate), _input(candidate)
        return None, None  # A missing named input is not evidence for a sibling.
    # Redirected stdin has no recorded input name. The sibling is supporting
    # evidence only; it never replaces the independent output checks below.
    sibling = path.with_suffix('.in')
    if sibling.exists() or sibling.is_symlink():
        return sibling, _input(sibling)
    return None, None


def _same_geometry(first, second):
    # Output uses 6 decimals for lattice vectors and 7 for fractional positions.
    # Permit only that printed precision; no basis/cell/supercell transforms.
    tolerance = max(1e-5, max(math.hypot(*row) for row in first.cell) * 2e-6)
    if any(math.dist(a, b) > tolerance for a, b in zip(first.cell, second.cell)):
        return False
    return _same_sites(first, second, tolerance)


def _geometry(text):
    nat = _value(text, r'number of atoms/cell\s*=\s*(\d+)', '原子数')
    if not nat.is_integer() or nat < 1:
        raise ValueError('输出原子数无效。')
    alat = _alat(text)
    heading = re.search(r'crystal axes:\s*\(cart\. coord\. in units of alat\)', text, re.I)
    if heading is None:
        raise ValueError('输出缺少可靠的晶胞矢量。')
    triples = r'\s*(' + _NUM + r')\s+(' + _NUM + r')\s+(' + _NUM + r')\s*'
    vectors = re.findall(r'^\s*a\(\s*([123])\s*\)\s*=\s*\(' + triples + r'\)',
                         text[heading.end():], _FLAGS)[:3]
    if len(vectors) != 3 or [row[0] for row in vectors] != ['1', '2', '3']:
        raise ValueError('输出晶胞矢量不完整。')
    cell = [tuple(_float(value) * alat for value in row[1:]) for row in vectors]
    headings = list(re.finditer(r'site n\.\s+atom\s+positions\s*\((cryst\. coord\.|alat units)\)', text, re.I))
    if not headings:
        raise ValueError('输出缺少原子坐标。')
    heading = next((item for item in headings if item[1].lower() == 'cryst. coord.'), headings[0])
    rows = re.findall(r'^\s*\d+\s+(\S+)\s+tau\(\s*\d+\s*\)\s*=\s*\(' + triples + r'\)',
                      text[heading.end():], _FLAGS)[:int(nat)]
    if len(rows) != int(nat):
        raise ValueError('输出原子坐标不完整。')
    atoms = [(row[0], tuple(_float(value) for value in row[1:])) for row in rows]
    if heading[1].lower() == 'alat units':
        atoms = [(label, _fractional(tuple(value * alat for value in point), cell)) for label, point in atoms]
    return SimpleNamespace(cell=cell, atoms=atoms)


def _xc(value):
    if family := xc_family(value):
        return family.lower()
    value = re.sub(r'[^a-z0-9]', '', str(value).lower())
    return {'slapwpbxpbc': 'pbe', 'slapz': 'pz', 'slapznogxnogc': 'pz',
            'slapwpbesolxpbesc': 'pbesol', 'slapwpsxpsc': 'pbesol'}.get(value, value)


def _upfs(qe, root, text):
    paths = _upf_paths(qe, root)
    blocks = list(re.finditer(r'PseudoPot\.\s*#\s*\d+\s+for\s+(\S+)\s+read from file:\s*\n\s*([^\n]+)', text, re.I))
    if len(blocks) != len(paths) or {block[1] for block in blocks} != set(paths):
        raise ValueError('输出赝势物种记录与来源不一致或不完整。')
    valences = {}
    functionals = set()
    for index, block in enumerate(blocks):
        label = block[1]
        path = paths[label]
        try:
            payload = path.read_bytes()
            header = parse_header(_upf_text(payload))
            valences[label] = _decimal_valence(header)
        except (OSError, ValueError, DecimalException) as error:
            raise ValueError(f'无法读取来源 UPF {path}，无法核对赝势及电子数。') from error
        section = text[block.end():blocks[index + 1].start() if index + 1 < len(blocks) else len(text)]
        digest = re.search(r'MD5 check sum:\s*([0-9a-f]{32})\b', section, re.I)
        if digest is None or digest[1].lower() != hashlib.md5(payload).hexdigest():
            raise ValueError(f'输出赝势 {label} 的 MD5 与来源 UPF 不符，或缺少可核对的校验值。')
        functionals.add(_xc(header.get('functional', '')))
    try:
        electrons = _float(_electron_count(qe, valences)[0])
    except DecimalException as error:
        raise ValueError('无法核对 UPF 价电子数和总电荷。') from error
    reported = _value(text, r'number of electrons\s*=\s*(' + _NUM + ')', '电子数')
    if abs(reported - electrons) > 0.0051:  # QE prints two decimal places.
        raise ValueError('输出电子数与来源 UPF 价电子及 tot_charge 不一致。')
    # summary.f90 formats 101/102 distinguish a constrained LSDA run even
    # when its input was subsequently edited. Check each printed population.
    moment = total_moment(qe.namelists['system'])
    spin_counts = re.search(r'number of electrons\s*=[^\n]*?\(up:\s*(' + _NUM +
                            r'),\s*down:\s*(' + _NUM + r')\)', text, re.I)
    if spin_counts:
        if (qe.spin_mode != 'collinear' or moment is None or
                any(abs(_float(value) - expected) > 0.0051 for value, expected in
                    zip(spin_counts.groups(), ((electrons + moment) / 2, (electrons - moment) / 2)))):
            raise ValueError('输出自旋通道电子数与来源 tot_magnetization 不一致或无法核对。')
    functional = qe.get('system', 'input_dft')
    if functional is not None and str(functional).strip().lower() not in ('', 'none'):
        functionals = {_xc(functional)}
    match = re.search(r'Exchange-correlation\s*=\s*([^\n]+)', text, re.I)
    if not match or '' in functionals or functionals != {_xc(match[1])}:
        raise ValueError('无法确认输出交换关联泛函与来源一致；请核对 input_dft 和 UPF 泛函记录。')
    return electrons


_SOC = re.compile(r'(?:non[ -]?collinear|(?:non\s+)?magnetic) calculation with spin.orbit', re.I)


def _spin(text):
    if re.search(r'non[ -]?collinear', text, re.I) or _SOC.search(text):
        return 'spinor'
    if re.search(r'SPIN[ -]+(?:UP|DOWN)|Starting magnetic structure|total magnetization', text, re.I):
        return 'collinear'
    return 'scalar'


def _card(qe, key):
    if key not in qe.cards:
        return ''
    start, end, _ = qe.cards[key]
    return '\n'.join(' '.join(line.split('!', 1)[0].split())
                     for line in qe.text[start:end].splitlines() if line.split('!', 1)[0].strip())


def _requires_companion(qe):
    # Charge, SOC and XC are independently checked above. Every other explicit
    # nondefault value needs the input because the output parser cannot confirm
    # it. Unknown conditional defaults stay conservative rather than guessed.
    return bool(_card(qe, 'HUBBARD') or explicit_exchange(qe.namelists['system'])) or any(
        key not in {("system", "tot_charge"), ("system", "lspinorb")}
        for key in physical_settings(qe.namelists, qe.species))


def _check_companion(source, companion, source_root=None, companion_root=None, *, restart=False):
    if not _same_geometry(source, companion) or source.spin_mode != companion.spin_mode:
        raise ValueError('对应输入的结构或自旋模式与来源 SCF 不一致。')
    if restart or source.text != companion.text or source_root != companion_root:
        check_exchange(source.text, companion.text, left_root=source_root, right_root=companion_root,
                       restart=restart, models=(source.namelists, companion.namelists))
    check_physical_model(source.namelists, companion.namelists, source.species, companion.species)
    if _card(source, 'HUBBARD') != _card(companion, 'HUBBARD'):
        raise ValueError('对应输入的 HUBBARD 设置与来源 SCF 不一致。')
    if indexed_hubbard(source.text) and any(
            label != symbol or math.dist(a, b) > 1e-6
            for (label, a), (symbol, b) in zip(source.atoms, companion.atoms)):
        raise ValueError('HUBBARD V 指向具体的原子与周期像，不能自动重排或折回坐标。')


def _job(text):
    text = text.replace('\r\n', '\n')
    starts = list(re.finditer(r'^[ \t]*Program PWSCF\b', text, _FLAGS))
    finishes = list(re.finditer(r'^[ \t]*JOB DONE\.', text, _FLAGS))
    if len(starts) != 1 or len(finishes) != 1 or starts[0].start() >= finishes[0].start():
        raise ValueError('需要单次完整且以 JOB DONE 结束的 PWSCF 输出。')
    # Do not use a header or stray energy lines from outside the single job.
    return text[starts[0].start():finishes[0].start()]


def _kind(text, companion, *, bounded=False):
    if not bounded:
        text = _job(text)
    if re.search(r'Error in routine|convergence\s+NOT\s+achieved|maximum\s+(?:cpu|wall)\s+time|'
                 r'\bstopping\s+run|stopped by user|Calculation \(EXX\) stopped|Error in EXX restart', text, re.I):
        raise ValueError('输出报告错误、未收敛或提前终止，不能提供后处理参考。')
    if re.search(r'BFGS|Begin final coordinates|End final coordinates|Entering Dynamics|Car-Parrinello|Wentzcovitch', text, re.I):
        raise ValueError('弛豫或动力学输出不能作为所选 SCF 的能量参考。')
    scf_end = list(re.finditer(r'^[ \t]*End of self-consistent calculation[ \t]*$', text, _FLAGS))
    band_end = list(re.finditer(r'^[ \t]*End of band structure calculation[ \t]*$', text, _FLAGS))
    ace = list(re.finditer(r'^[ \t]*Calculation \(EXX\) restarted with the new ACE potential[ \t]*$', text, _FLAGS))
    kind = str(companion.get('control', 'calculation', 'scf')).lower() if companion else None
    if kind not in (None, 'scf', 'nscf'):
        raise ValueError('对应输入不是 SCF/NSCF（bands、relax 等不接纳）。')
    if scf_end and not band_end and not ace:
        # electrons.f90 runs a complete inner SCF per exchange iteration.
        # An inner convergence message alone does not prove EXX convergence.
        final = text[scf_end[-1].end():]
        if kind not in (None, 'scf') or not re.search(r'convergence has been achieved', final, re.I):
            raise ValueError('SCF 完成类型或电子收敛证据不足。')
        if len(scf_end) > 1 or re.search(r'cutoff for Fock operator|EXX: now go back', text, re.I):
            if not re.search(r'EXX self-consistency reached', final, re.I):
                raise ValueError('缺少 EXX 外层自洽收敛证据。')
            for first, second in zip(scf_end, scf_end[1:]):
                between = text[first.end():second.start()]
                if not re.search(r'convergence has been achieved.*?EXX: now go back to refine exchange calculation',
                                 between, re.I | re.S):
                    raise ValueError('多段 SCF 之间缺少 EXX 迭代证据。')
        return 'scf', final
    if band_end and not scf_end:
        if kind != 'nscf':
            raise ValueError('无法区分 NSCF 与 bands；需要可核对的对应 NSCF 输入。')
        # non_scf.f90 prints the provisional spectrum before rebuilding ACE.
        if not ((len(band_end) == 1 and not ace) or
                (len(band_end) == 2 and len(ace) == 1 and
                 band_end[0].end() < ace[0].start() < band_end[1].start())):
            raise ValueError('NSCF 结束段与 EXX/ACE 重启标记不匹配。')
        if re.search(r'\d+\s+eigenvalues?\s+not converged', text, re.I):
            raise ValueError('NSCF 本征值未收敛。')
        return 'nscf', text[band_end[-1].end():]
    raise ValueError('输出缺少唯一完整的 SCF/NSCF 结束段。')


_BAND_HEADER = re.compile(r'^[ \t]*k\s*=.*?bands\s*\(ev\)\s*:[ \t]*$', _FLAGS)


def _band_blocks(final, nbnd):
    """Parse each F9.4 row once, stopping before occupations and other k points."""
    result = []
    headers = list(_BAND_HEADER.finditer(final))
    for index, header in enumerate(headers):
        coordinates = header[0].partition('=')[2].partition('(')[0]
        # Adjacent negative coordinates can have no separating whitespace.
        numbers = re.findall(_NUM, coordinates)
        point = (tuple(map(_float, numbers))
                 if len(numbers) == 3 and not re.sub(_NUM, '', coordinates).strip() else None)
        values = []
        end = headers[index + 1].start() if index + 1 < len(headers) else len(final)
        for line in final[header.end():end].splitlines():
            if not line.strip() and not values:
                continue
            fields = _level_fields(line, 9)
            if not fields:
                break
            values.extend(_float(token) for token in fields)
            if len(values) > nbnd:
                break
        if len(values) != nbnd:
            raise ValueError('输出打印的能带本征值行不完整或与 nbnd 不一致。')
        result.append((point, values))
    return result


def _energies(final, blocks, notes, *, dual):
    fermi = None
    if not dual and re.search(r'\bthe\s+Fermi\s+energy\s+is\b', final, re.I):
        try:
            value, kind = last_level(final, strict=True)
            if kind == 'fermi':
                fermi = _float(value)
        except ValueError as exc:
            notes.append(f'不能自动选取能量参考。{exc}')
    if dual:
        notes.append('计算包含双化学势或分自旋费米能，无法自动指定共同零点。需要能量参考时请明确填写。')
    elif fermi is None:
        notes.append('输出未明确报告共同费米能；HOMO、LUMO 或中隙估计不会冒充 QE 报告值。')
    homo = lumo = None
    edges = re.findall(r'highest occupied(,\s*lowest unoccupied)? level\s*\(ev\)\s*:\s*([^\n]+)', final, re.I)
    if edges:
        pair, row = edges[-1]
        fields = _level_fields(row, 10)
        if len(fields) == (2 if pair else 1):
            homo = _float(fields[0])
            if pair:
                lumo = _float(fields[1])
    notes.append('能量范围仅为最终打印的 QE 本征值范围，不是 Wannier 模型的可信能窗。'
                 if blocks else '输出未打印最终能带本征值；无法提供能量范围参考。')
    return dict(fermi_energy=fermi, homo=homo, lumo=lumo,
                eigenvalue_min=min((min(row) for _, row in blocks), default=None),
                eigenvalue_max=max((max(row) for _, row in blocks), default=None))


def _gap_reference(text, source, companion, kind, electrons, nbnd, blocks, *, final='', energies=None):
    if (kind != 'nscf' or companion is None or source.spin_mode != 'scalar'
            or source.get('system', 'occupations', 'fixed') != 'fixed'
            or companion.get('system', 'occupations', 'fixed') != 'fixed'
            or abs(_float(source.get('system', 'tot_charge', 0))) > 1e-12
            or electrons <= 0 or scalar_filling(electrons) != 'even'
            or re.search(r'\bthe Fermi energy is\b', final, re.I)):
        return None
    occupied = round(electrons) // 2
    if nbnd <= occupied:
        return None
    try:
        mesh = _mesh(companion)
        if mesh is None:
            return None
        grid, expected = mesh
        count = len(expected)
        marker = re.search(r'number of k points\s*=\s*(\d+)', text, re.I)
        if marker is None or int(marker[1]) != count or len(blocks) != count:
            return None
        listed = text[marker.end():]
        fractional = _klist(listed, r'cryst\. coord\.', count)
        cartesian = _klist(listed, r'cart\. coord\. in units 2\s*pi/alat', count)
        if fractional is None or cartesian is None or not _points_match(expected, fractional, 2e-6, True):
            return None
        # Tie the two printed coordinate conventions together, then verify all
        # final energy-block k points against the more precise Cartesian list.
        alat = _alat(text)
        converted = [crystal_kpoint(point, source.cell, alat) for point in cartesian]
        if not _same_kpoint_order(converted, fractional, periodic=False) or not _matches_bands(blocks, cartesian):
            return None
    except (ValueError, IndexError, TypeError, ZeroDivisionError):
        return None
    if any(any(a > b for a, b in zip(values, values[1:])) for _, values in blocks):
        return None
    vbm = max(values[occupied - 1] for _, values in blocks)
    cbm = min(values[occupied] for _, values in blocks)
    if energies and any(energies[key] is not None and abs(energies[key] - edge) > 1.01e-4
                        for key, edge in (('homo', vbm), ('lumo', cbm))):
        return None
    if re.search(r'occupation numbers', final, re.I):
        printed = occupation_edges(final)
        if printed is None or any(abs(x-y) > 1.01e-4 for x, y in zip(printed, (vbm, cbm))):
            return None
    # QE prints these bands to 0.0001 eV. Keep a conservative 0.001 eV
    # separation; a smaller apparent gap is not reliable rounding evidence.
    if cbm - vbm <= 0.001:
        return None
    return dict(method='sampled_midgap', value_eV=(vbm + cbm) / 2, vbm=vbm, cbm=cbm,
                gap_eV=cbm - vbm, electron_count=round(electrons), occupied_bands=occupied,
                kpoint_count=count, grid=grid, basis='complete_uniform_nscf_eigenvalues',
                scope='sampled_grid_only', minimum_gap_eV=0.001)


def _read(path, source, root):
    path = _absolute(path)
    try:
        if not path.is_file():
            raise ValueError('不是可读取的普通输出文件。')
        payload = path.read_bytes()
        text = _job(payload.decode('utf-8'))
    except (OSError, UnicodeError) as error:
        raise ValueError(f'无法读取 QE 输出 {path}：{error}') from error
    companion_path, companion = _companion(path, text, root)
    renamed_nscf = (companion is None and
                    bool(re.search(r'End of band structure calculation', text, re.I)) and
                    str(source.get('control', 'calculation', 'scf')).lower() == 'nscf' and
                    not _requires_companion(source) and
                    _nscf_input_matches_output(text, source))
    if renamed_nscf:
        companion = source
    kind, final = _kind(text, companion, bounded=True)
    geometry = _geometry(text)
    if not _same_geometry(source, geometry):
        raise ValueError('输出晶胞、原子或物种标签与来源 SCF 不匹配。')
    if _spin(text) != source.spin_mode:
        raise ValueError('输出自旋模式与来源 SCF 不匹配。')
    soc = bool(_SOC.search(text))
    if soc != bool(source.get('system', 'lspinorb', False)):
        raise ValueError('输出自旋轨道耦合设置与来源 SCF 不匹配。')
    for key, label in [('ecutwfc', 'kinetic-energy'), ('ecutrho', 'charge density')]:
        expected = plane_wave_cutoff(source.namelists['system'], key)
        actual = _value(text, re.escape(label) + r' cutoff\s*=\s*(' + _NUM + r')\s*Ry', key)
        if expected is None or abs(actual - _float(expected)) > 0.000051:
            raise ValueError(f'输出 {key} 与来源 SCF 不一致或无法核对。')
    electrons = _upfs(source, root, text)
    if companion is not None:
        _check_companion(source, companion, root, root)
    elif _requires_companion(source):
        raise ValueError('来源含附加物理设置，需要对应输入辅助核对。')
    bands = _value(text, r'number of Kohn-Sham states\s*=\s*(\d+)', 'nbnd')
    if not bands.is_integer() or bands < 1:
        raise ValueError('输出 nbnd 无效。')
    if companion and companion.nbnd is not None and companion.nbnd != int(bands):
        raise ValueError('输出 nbnd 与其对应输入不符，可能不是该输入的计算结果。')
    notes = ['已核对输出晶胞、原子、自旋、截断能、电子数、交换关联泛函及实际 UPF 的 MD5。']
    if renamed_nscf:
        notes.append('输出记录的对应输入不可用；已用所选 NSCF 输入核对完整 k 点顺序、网格及 nbnd。')
    elif companion_path:
        notes.append(f'计算类型及附加物理设置已辅助核对对应输入：{companion_path}')
    else:
        notes.append('无对应输入，SCF 类型由单次作业的最终收敛段确定。')
    blocks = _band_blocks(final, int(bands))
    dual = bool(source.get('control', 'twochem', False)) or multiple_fermi_levels(final)
    energies = _energies(final, blocks, notes, dual=dual)
    gap = None if dual else _gap_reference(text, source, companion, kind, electrons, int(bands), blocks,
                                           final=final, energies=energies)
    if gap is not None:
        notes.append('采样均匀 NSCF 网格存在正带隙：其中点仅作为未掺杂零温的占据参考，不是 QE 报告的费米能；须检查插值后全布里渊区带隙。')
    return dict(path=str(path), kind=kind, sha256=hashlib.sha256(payload).hexdigest(),
                nbnd=int(bands), notes=notes, gap_reference=gap, **energies)


def read_output(path, source, *, run_root=None):
    """Return a validated record or raise ValueError; never alter any file."""
    _, qe, root = _source(source, run_root)
    return _read(path, qe, root)


def discover_outputs(source, directories, *, run_root=None):
    """Return all compatible .out/.pwo/.log files, sorted by absolute path.

    Invalid candidates and unreadable/missing search directories are skipped.
    An unavailable/invalid source returns no candidates, so optional discovery
    cannot block manual input setup. No choice is made by mtime/name.
    """
    try:
        _, qe, root = _source(source, run_root)
    except (ValueError, OSError, UnicodeError):
        return []
    paths = set()
    for directory in directories:
        try:
            paths.update(path for path in _absolute(directory).iterdir()
                         if path.suffix.lower() in ('.out', '.pwo', '.log'))
        except OSError:
            continue
    records = []
    for path in sorted(paths):
        try:
            records.append(_read(path, qe, root))
        except (ValueError, OSError, UnicodeError):
            continue
    return records
