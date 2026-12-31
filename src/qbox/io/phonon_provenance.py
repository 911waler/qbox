"""Check ordered SCF structures and masses against PH, Q2R and MATDYN data."""
from __future__ import annotations

import hashlib
from itertools import product
import json
import math
from pathlib import Path
import re
import shlex
import xml.etree.ElementTree as ET

from .qe_lattice import build_cell
from .qe_units import AMU_RY, BOHR_ANGSTROM
from .wannier_inputs import _parse_namelists


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False,
                                     separators=(',', ':')).encode()).hexdigest()


def structure_digest(scf):
    # Include the species identity used by SeeK-path and the spin settings
    # controlling time reversal. A changed convergence threshold is harmless.
    symmetry = {k: v for k, v in scf.namelists['system'].items()
                if k in ('nspin', 'noncolin', 'lspinorb', 'nosym', 'noinv', 'assume_isolated',
                         'ibrav', 'celldm(1)', 'a') or k.startswith('starting_magnetization(')}
    return _digest({'cell': scf.cell, 'atoms': scf.atoms, 'symmetry': symmetry,
                    'species': [(s.label, s.mass, s.pseudo) for s in scf.species]})


def matdyn_input(text):
    """Split after &INPUT without treating quoted slashes or bangs as delimiters."""
    sections, values, _ = _parse_namelists(text)
    if 'input' not in values:
        raise ValueError('MATDYN 输入缺少 &INPUT。')
    return values['input'], text[sections['input'].end:]


def matdyn_annotation(comment):
    """The first token may be a point label. Reserved path markers may follow."""
    words = comment.split()
    label = words[0] if words and not words[0].lower().startswith('qbox:') else ''
    return label, [word.lower() for word in words if word.lower().startswith('qbox:')]


def matdyn_digests(settings, tail):
    """Bind the explicit q list separately from editable response parameters."""
    # Only these changes leave the lattice, masses, q convention, ordering
    # and output selection intact. The execution manifest still tracks them.
    response = {'asr', 'huang', 'loto_disable', 'loto_2d', 'read_lr'}
    fixed = {k: v for k, v in settings.items() if k not in response}
    rows = []
    for line in tail.splitlines():
        body, _, comment = line.partition('!')
        if not body.strip():
            continue
        label, markers = matdyn_annotation(comment)
        rows.append((body.split(), label if rows and markers else '', markers))
    return {'matdyn_path_sha256': _digest((fixed, rows)),
            'matdyn_parameters_sha256': _digest(settings)}


def bind_path(scf, path_data, matdyn):
    identity = structure_digest(scf)
    if path_data.get('structure_sha256', identity) != identity:
        raise ValueError('高对称路径与当前 SCF 结构不一致，请重新生成路径。')
    metadata = {**path_data, 'nat': scf.nat, 'structure_sha256': identity,
                'qbox_path': {'version': 2, 'scf': str(scf.source), 'prefix': scf.file_prefix,
                              **matdyn_digests(*matdyn_input(matdyn)),
                              'matdyn_sha256': hashlib.sha256(matdyn.encode()).hexdigest()}}
    metadata.pop('path_sha256', None)
    metadata['path_sha256'] = _digest(metadata)
    return json.dumps(metadata, ensure_ascii=False, indent=2) + '\n'


def _origin(metadata):
    if not isinstance(metadata, dict) or not isinstance(metadata.get('qbox_path'), dict):
        raise ValueError('缺少路径与 SCF 的来源记录，请重新配置声子路径。')
    origin = metadata['qbox_path']
    if (origin.get('version') not in (1, 2) or not isinstance(origin.get('scf'), str)
            or metadata.get('path_sha256') != _digest({k: v for k, v in metadata.items() if k != 'path_sha256'})):
        raise ValueError('声子路径或标注已改变，请重新生成路径。')
    return origin


def verify_path(metadata, scf, matdyn, *, managed=False):
    origin = _origin(metadata)
    if (origin.get('prefix') != scf.file_prefix
            or origin.get('scf') != str(scf.source)
            or metadata.get('structure_sha256') != structure_digest(scf)
            or metadata.get('nat') != scf.nat):
        raise ValueError('路径来源或工作 SCF 的结构、物种、质量、自旋已改变，请重新配置声子路径。')
    raw = matdyn.read_bytes()
    settings, tail = matdyn_input(raw.decode())
    if origin['version'] == 1:
        if origin.get('matdyn_sha256') != hashlib.sha256(raw).hexdigest():
            raise ValueError('旧版路径记录需要原始 MATDYN 输入，请恢复文件或重新配置。')
        return settings
    current = matdyn_digests(settings, tail)
    if origin.get('matdyn_path_sha256') != current['matdyn_path_sha256']:
        raise ValueError('MATDYN 的路径、坐标约定、标记或结构设置与原记录不一致，请重新配置。')
    if not managed and origin.get('matdyn_parameters_sha256') != current['matdyn_parameters_sha256']:
        raise ValueError('独立计算的 MATDYN 参数已改变，无法核实原频率的来源。')
    return settings


def _numbers(row, count):
    values = [float(x.replace('d', 'e').replace('D', 'E')) for x in row.split()]
    if len(values) != count or not all(math.isfinite(x) for x in values):
        raise ValueError('力常数文件的几何信息不完整。')
    return values


def _grid_indices(mesh):
    if len(mesh) != 3 or min(mesh) < 1:
        raise ValueError("力常数网格应包含三个正整数")
    nx, ny, nz = mesh
    for k in range(1, nz + 1):
        for j in range(1, ny + 1):
            for i in range(1, nx + 1):
                yield i, j, k


def _text_layout(row, nat):
    # do_q2r.f90 writes every tensor component, then every grid point.
    flag = row().split()[0].strip('.').lower()
    if flag not in ('t', 'true', 'f', 'false'):
        raise ValueError('缺少 Born 电荷标志。')
    born = 0.
    if flag.startswith('t'):
        for _ in range(3):
            _numbers(row(), 3)
        for index in range(1, nat + 1):
            if int(row()) != index:
                raise ValueError('Born 电荷的原子编号错误。')
            for _ in range(3):
                born = max(born, *map(abs, _numbers(row(), 3)))
    mesh = tuple(map(int, row().split()))
    axes, atoms = range(1, 4), range(1, nat+1)
    width = None
    for block in product(axes, axes, atoms, atoms):
        if tuple(map(int, row().split())) != block:
            raise ValueError(f'力常数张量的分量或原子编号与 {block} 不符。')
        for point in _grid_indices(mesh):
            fields = row().split()
            if width is None:
                width = len(fields)
            if (width not in (4, 5) or len(fields) != width or tuple(map(int, fields[:3])) != point
                    or not all(math.isfinite(float(v.replace("D", "e").replace("d", "e"))) for v in fields[3:])):
                raise ValueError(f'力常数记录 {block} {point} 缺失、非有限或长程列不一致。')
    return width == 5, born, mesh


def _xml_layout(nodes, nat):
    # Drop completed blocks from their parent as well as their payloads.
    # Retaining millions of empty Elements would still consume O(nat²*nq).
    has_lr, born, mesh, blocks, parent = None, 0., (), 0, None
    indices = iter(())
    for event, node in nodes:
        if event == 'start':
            if node.tag == 'INTERATOMIC_FORCE_CONSTANTS':
                parent = node
            continue
        if node.tag.startswith('Z_AT_.'):
            born = max(born, *map(abs, _numbers(node.text or '', 9)))
        elif node.tag == 'MESH_NQ1_NQ2_NQ3':
            if mesh:
                raise ValueError("XML 力常数网格重复。")
            mesh = tuple(map(int, (node.text or '').split()))
            indices = ((i, j, *k) for i, j in product(range(1, nat+1), repeat=2)
                       for k in _grid_indices(mesh))
        elif node.tag.startswith('s_s1_m1_m2_m3.'):
            current = node.find('IFC_LR') is not None
            if parent is None or node.find('IFC') is None or (has_lr is not None and current != has_lr):
                raise ValueError('XML 力常数缺少 IFC 或 IFC_LR 格式不一致。')
            if tuple(map(int, node.tag.split('.')[1:])) != next(indices, None):
                raise ValueError(f'XML 力常数索引缺失、重复或顺序错误。{node.tag}')
            for key in (('IFC', 'IFC_LR') if current else ('IFC',)):
                _numbers(node.findtext(key, ''), 9)
            has_lr = current
            blocks += 1
            parent.remove(node)
    if len(mesh) != 3 or min(mesh) < 1 or blocks != nat**2 * math.prod(mesh):
        raise ValueError('XML 力常数块数量与原子数及网格不一致。')
    return has_lr, born, mesh


def _force_header(path, scf, gamma=False):
    """Read PH or Q2R geometry without loading the O(N²) force array."""
    layout = None
    with path.open('rb') as handle:
        if path.suffix == '.xml':
            # PHonon/PH/io_dyn_mat.f90:write_dyn_mat_header, masses in amu.
            nodes = ET.iterparse(handle, events=('start', 'end'))
            root = next(node for event, node in nodes if event == 'end' and node.tag == 'GEOMETRY_INFO')
            counts = [int(root.findtext(key, '')) for key in
                      ('NUMBER_OF_TYPES', 'NUMBER_OF_ATOMS', 'BRAVAIS_LATTICE_INDEX')]
            celldm = _numbers(root.findtext('CELL_DIMENSIONS', ''), 6)
            matrix = _numbers(root.findtext('AT', ''), 9)
            basis = [matrix[i:i+3] for i in (0, 3, 6)]
            if any(root.find(f'TYPE_NAME.{i}') is None for i in range(1, scf.ntyp + 1)):
                raise ValueError('XML 力常数缺少物种记录。')
            species = [(root.findtext(f'TYPE_NAME.{i}', '').strip(),
                        _numbers(root.findtext(f'MASS.{i}', ''), 1)[0]) for i in range(1, scf.ntyp + 1)]
            atoms = []
            for i in range(1, scf.nat + 1):
                node = root.find(f'ATOM.{i}')
                if node is None:
                    raise ValueError('XML 力常数缺少原子。')
                atoms.append((int(node.attrib['INDEX']), _numbers(node.attrib['TAU'], 3)))
            if gamma:
                point = next(node for event, node in nodes if event == 'end' and node.tag == 'Q_POINT')
                if int(root.findtext('NUMBER_OF_Q', '')) != 1 or any(_numbers(point.text or '', 3)):
                    raise ValueError('需要单个 Γ 点的动力学矩阵。')
            else:
                layout = _xml_layout(nodes, scf.nat)
        else:
            # PHonon/PH/do_q2r.f90: old format stores masses in Ry atomic units.
            def row():
                return next(handle).decode().strip()

            # io_dyn_mat_old.f90 adds a header and a title (possibly blank)
            # before the same records as q2r, and a heading before the axes.
            if gamma:
                if row() != 'Dynamical matrix file':
                    raise ValueError('缺少 PH 动力学矩阵文件头。')
                row()
            fields = row().split()
            counts = list(map(int, fields[:3]))
            celldm = _numbers(' '.join(fields[3:]), 6)
            if gamma and counts[2] == 0 and row() != 'Basis vectors':
                raise ValueError('缺少 PH 晶格基矢。')
            basis = [_numbers(row(), 3) for _ in range(3)] if counts[2] == 0 else None
            species, atoms = [], []
            for i in range(1, scf.ntyp + 1):
                index, name, mass = shlex.split(row())
                if int(index) != i:
                    raise ValueError('力常数的物种序号不连续。')
                species.append((name.strip(), _numbers(mass, 1)[0] / AMU_RY))
            for i in range(1, scf.nat + 1):
                index, kind, *tau = row().split()
                if int(index) != i:
                    raise ValueError('力常数的原子序号不连续。')
                atoms.append((int(kind), _numbers(' '.join(tau), 3)))
            if gamma:
                records = (line.decode().strip() for line in handle if line.strip())
                if ' '.join(next(records).split()) != 'Dynamical Matrix in cartesian axes':
                    raise ValueError('缺少 PH 动力学矩阵。')
                point = re.fullmatch(r'q\s*=\s*\(([^()]+)\)', next(records))
                if not point or any(_numbers(point[1], 3)):
                    raise ValueError('需要 Γ 点动力学矩阵。')
            else:
                layout = _text_layout(row, scf.nat)
    return counts, celldm, basis, species, atoms, layout


def verify_force_structure(path, scf, *, gamma=False, mass_overrides=None, read_lr=None, asr='no', q_grid=None):
    """Compare the PH/Q2R header and the masses actually used with the SCF."""
    import numpy as np
    try:
        counts, celldm, basis, species, atoms, layout = _force_header(path, scf, gamma)
    except (StopIteration, IndexError, KeyError, TypeError, ET.ParseError, ValueError) as exc:
        raise ValueError(f'无法核对 {path.name} 的力常数结构、格式或 q 点。{exc}') from exc
    if layout is not None:
        has_lr, born, mesh = layout
        if q_grid is not None and mesh != q_grid:
            raise ValueError(f'{path.name} 力常数网格 {mesh} 与 PH 网格 {q_grid} 不一致。')
        if read_lr is not None and has_lr != read_lr:
            raise ValueError(f'{path.name} 的长程力常数列与 write_lr / read_lr 不一致，请重新运行 Q2R。')
        # In a managed calculation we cannot tell infrared activity from
        # numerical noise. Require the LR data if above QE's warning limit.
        if asr == 'all' and born > 1.e-5 and not has_lr:
            raise ValueError(f"asr='all' 且 Born 有效电荷最大绝对值 {born:.6g} 超过 1e-5，"
                             "请启用 write_lr 和 read_lr，重新生成含长程项的力常数。")
    if counts != [scf.ntyp, scf.nat, scf.get('system', 'ibrav', 0)] or celldm[0] <= 0:
        raise ValueError('力常数与 SCF 的物种数、原子数或晶格类型不一致。')
    scale = celldm[0] * BOHR_ANGSTROM
    if basis is not None:
        cell = np.asarray(basis) * scale
    else:
        system = {f'celldm({i})': value for i, value in enumerate(celldm, 1)}
        cell = build_cell({'system': {**system, 'ibrav': counts[2]}})
    if not np.allclose(cell, scf.cell, atol=2.e-6, rtol=2.e-7):
        raise ValueError('力常数晶胞与 SCF 不符。')
    labels = [sp.label for sp in scf.species]
    names = [name for name, _ in species]
    if names != labels:
        # QE 7.5 dynmatrix passes CHARACTER(6) atm to io_dyn_mat's
        # CHARACTER(3) atm(ntyp) by sequence association. Only the managed
        # chain independently proves the SCF species when names lose bytes.
        packed = ''.join(label.ljust(6) for label in labels)
        if (q_grid is None or path.suffix != '.xml'
                or names != [packed[i:i+3].strip() for i in range(0, 3*scf.ntyp, 3)]):
            raise ValueError(f'{path.name} 的物种名称或顺序与 SCF 不符。')
    for i, ((name, mass), expected) in enumerate(zip(species, scf.species), 1):
        effective = (mass_overrides or {}).get(i, mass)
        if not math.isclose(effective, expected.mass, rel_tol=1.e-9 if gamma else 1.e-6):
            raise ValueError(f'{path.name} 第 {i} 种原子的物种或有效质量与 SCF 不符'
                             f'（{name} {effective:.12g} 与 {expected.label} {expected.mass:.12g} u）。')
    for (index, tau), (label, xyz) in zip(atoms, scf.atoms):
        if (not 1 <= index <= scf.ntyp or labels[index - 1] != label
                or not np.allclose(np.asarray(tau) * scale, np.asarray(xyz) @ scf.cell,
                                   atol=2.e-6, rtol=2.e-7)):
            raise ValueError('力常数原子顺序、物种或内部坐标与 SCF 不符。')


def verify_standalone(metadata, path, freq_file, input_path):
    """Task 2 has no execution manifest. Require the SCF, q2r and native q data."""
    from .phonon_inputs import load_scf
    origin = _origin(metadata)
    if not Path(origin['scf']).is_file():
        return False
    scf = load_scf(origin['scf'])
    prefix = scf.file_prefix
    matdyn = path.with_name(prefix + '.matdyn.in')
    if (path.parent / (prefix + '.freq')).resolve() != freq_file.resolve():
        raise ValueError('声子路径指定的频率文件与当前文件不匹配。')
    if not matdyn.is_file():
        return False
    verify_path(metadata, scf, matdyn)
    xml = scf.use_xml if origin['version'] == 1 else scf.dispersion_xml
    force = path.with_name(prefix + ('.fc.xml' if xml else '.fc'))
    if not force.is_file() or not freq_file.is_file():
        return False
    verify_force_structure(force, scf)
    # Version 2 proves the same path and calculation even after a comment
    # edit. The original binding and force constants must predate the data.
    sources = (force, path) if origin['version'] == 2 else (matdyn, force, path)
    if min(p.stat().st_mtime_ns for p in (freq_file, input_path)) < max(p.stat().st_mtime_ns for p in sources):
        raise ValueError('频率产物早于 MATDYN 输入、路径或力常数，请重新计算。')
    return True
