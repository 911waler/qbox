"""Prepare an isolated PHONON workspace and validate its resumable stages.

This module never launches QE.  The shell runner calls begin immediately before
each command and finish only after that command exits successfully.  Completion
is tied to input hashes, upstream records, and validated products; large SCF
binary data use size/mtime inventories instead of repeated full-file hashing.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from .file_records import digest as _hash
from .hubbard import validate_hubbard
from .phonon_dfpt import scf_pseudo_dir
from .phonon_inputs import (Q2R_MAX_FILES, PhononSettings, check_ph_saved_basis, load_scf, resolve_settings,
                            write_inputs)
from .phonon_provenance import bind_path, matdyn_digests, matdyn_input, verify_force_structure, verify_path
from .phonon_vdw import D3_Q_NOTE, hessian_name, uses_d3, verify_hessian
from .pw_files import AUXILIARY, check_density_spin, check_saved_pseudos, one_file, wave_inventory
from .qe_values import number as qe_number
from .wannier_inputs import parse_namelists, rewrite_namelists


STAGES = ('scf', 'ph', 'q2r', 'matdyn', 'plot')
D3_STAGES = ('scf', 'd3hess', *STAGES[1:])
MANIFEST = '.qbox-phonon.json'
SCHEMA = 1


def _root(directory):
    path = Path(directory).expanduser()
    if not path.is_absolute() or path.name != 'PHONON':
        raise ValueError('声子执行目录必须是绝对路径且名称为 PHONON')
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('PHONON 执行目录不能通过符号链接访问')
    if path.exists() and not path.is_dir():
        raise ValueError('PHONON 已存在但不是目录')
    return path


def _inside(directory, relative):
    relative = Path(relative)
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise ValueError('工作流文件路径不能逃逸 PHONON 目录')
    current = directory
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f'工作流文件不能是符号链接：{current.name}')
    return current


def _prefix(raw):
    value = re.sub(r'[^A-Za-z0-9_.-]', '_', raw)
    while '..' in value:
        value = value.replace('..', '_')
    value = value.strip('.') or 'pwscf'
    if not re.match(r'[A-Za-z0-9_]', value):
        value = 'qbox_' + value
    return value


def _paths(prefix, xml, d3=False):
    paths = {
        'scf': {'input': prefix + '.scf.in', 'log': 'scf.out', 'save': 'tmp/' + prefix + '.save'},
        'ph': {'input': prefix + '.ph.in', 'log': 'ph.out', 'dyn_prefix': prefix + '.dyn', 'xml': xml},
        'q2r': {'input': prefix + '.q2r.in', 'log': 'q2r.out', 'fc': prefix + '.fc' + ('.xml' if xml else '')},
        'matdyn': {'input': prefix + '.matdyn.in', 'log': 'matdyn.out',
                   'freq': prefix + '.freq', 'gp': prefix + '.freq.gp'},
        'plot': {'log': 'plot.out', 'metadata': prefix + '.path.json',
                 'png': prefix + '_phonon.png', 'svg': prefix + '_phonon.svg'},
    }
    if d3:
        paths['d3hess'] = {'input': prefix + '.d3hess.in', 'log': 'd3hess.out',
                           'hessian': 'tmp/' + hessian_name(prefix, dispersion=True)}
    return paths


def _stages(data):
    return D3_STAGES if 'd3hess' in data['paths'] else STAGES


def _read(directory):
    directory = _root(directory)
    path = _inside(directory, MANIFEST)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError('PHONON 中没有可读取的本流程状态文件') from exc
    if (not isinstance(data, dict) or data.get('schema') != SCHEMA
            or data.get('workflow') != 'qbox-phonon' or data.get('directory') != str(directory)):
        raise ValueError('PHONON 状态文件版本、归属或目录不匹配')
    prefix = data.get('file_prefix')
    if not isinstance(prefix, str) or not prefix or _prefix(prefix) != prefix:
        raise ValueError('PHONON 状态文件的 file_prefix 不安全')
    if (type(data.get('xml')) is not bool or not isinstance(data.get('paths'), dict)
            or data['paths'] != _paths(prefix, data['xml'], 'd3hess' in data['paths'])):
        raise ValueError('PHONON 状态文件含非本流程拥有的路径')
    if not isinstance(data.get('stages'), dict) or set(data['stages']) != set(_stages(data)):
        raise ValueError('PHONON 状态文件的阶段信息不完整')
    for record in data['stages'].values():
        if not isinstance(record, dict) or record.get('status') not in ('pending', 'running', 'complete'):
            raise ValueError('PHONON 阶段状态无效')
    return directory, data


def _save(directory, data):
    target = _inside(directory, MANIFEST)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='.qbox-phonon-state-',
                                     dir=directory, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _regular(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
        raise ValueError(f'阶段产物缺失、为空或不是普通文件：{path.name}')
    return path


def _snapshot(directory, paths, binary=False):
    result = {}
    for path in sorted(set(paths)):
        relative = str(path.relative_to(directory))
        path = _regular(_inside(directory, relative))
        stat = path.stat()
        item = {'size': stat.st_size}
        fingerprint = path.name in ('xdm.dat', 'data-file-schema.xml') or path.suffix in ('.hess', '.freq', '.gp')
        large = stat.st_size > 8 * 1024 * 1024 or (binary and path.suffix.lower() in ('.dat', '.hdf5', '.h5'))
        if large and not fingerprint:
            item['mtime_ns'] = stat.st_mtime_ns
        else:
            item['sha256'] = _hash(path)
        result[relative] = item
    return result


def _logical(settings, key):
    # The shared parser already decodes .true./.false. and .t./.f.
    value = settings.get(key, False)
    if type(value) is bool:
        return value
    flag = str(value).lower()
    if flag in ('t', 'f', '.true', '.false', '.t', '.f'):
        return flag.lstrip('.').startswith('t')
    raise ValueError(f'{key} 必须是 Fortran 逻辑值。')


def _ph_grid(settings):
    return tuple(settings.get(f'nq{i}') for i in (1, 2, 3))


def finite_q_d3(directory, data):
    if 'd3hess' not in data['paths']:
        return False
    ph = _inside(directory, data['paths']['ph']['input'])
    return _ph_grid(parse_namelists(ph.read_text())['inputph']) != (1, 1, 1)


def _check_path(directory, data, scf):
    if uses_d3(scf) != ('d3hess' in data['paths']):
        raise ValueError('DFT-D3 开关与声子阶段不匹配，请重新配置以绑定本次 SCF 的 Hessian。')
    path = _regular(_inside(directory, data['paths']['plot']['metadata']))
    matdyn = _regular(_inside(directory, data['paths']['matdyn']['input']))
    if data.get('path_sha256') != _hash(path):
        raise ValueError('缺少与本工作流匹配的路径记录，或路径文件已改变，请重新配置。')
    metadata = json.loads(path.read_text())
    # Recheck legacy runs and hand-edited inputs against the *bound* path.
    # tr2_ph or grid edits are allowed, but only the actual nq values determine
    # the axis inferred by q2r and matdyn. A stale settings record cannot prove it.
    ph = parse_namelists(_inside(directory, data['paths']['ph']['input']).read_text())['inputph']
    q2r = parse_namelists(_inside(directory, data['paths']['q2r']['input']).read_text())['input']
    if str(q2r.get('prefix', '')).strip():
        raise ValueError('设置 Q2R prefix 会改从其他 .save 目录读取动力学矩阵，请使用本流程的 fildyn。')
    if _logical(ph, 'lshift_q') or _logical(ph, 'qplot'):
        raise ValueError('Q2R 色散需要含 Γ 的未平移均匀网格，请关闭 PH 的 lshift_q 和 qplot。')
    if 'd3hess' in data['paths'] and ph.get('dftd3_hess') != Path(data['paths']['d3hess']['hessian']).name:
        raise ValueError('PH 的 dftd3_hess 必须指向本次 d3hess.x 生成的完整 Hessian。')
    mat = verify_path(metadata, scf, matdyn, managed=True)
    # QE 7.5 defaults both options to false. The long-range interaction
    # subtracted by q2r and restored by matdyn must use the same model.
    loto_2d = _logical(q2r, 'loto_2d')
    if loto_2d != _logical(mat, 'loto_2d'):
        raise ValueError('Q2R 与 MATDYN 的 loto_2d 必须一致，两者省略时均为 .false.。')
    if _logical(q2r, 'write_lr') != _logical(mat, 'read_lr'):
        raise ValueError('Q2R 的 write_lr 与 MATDYN 的 read_lr 必须一致，省略时均为 .false.。')
    dimension = metadata['dimension']
    axis = metadata['nonperiodic_axis'] if dimension == 2 else metadata['periodic_axis']
    if dimension in (1, 2) and axis is None:
        raise ValueError('低维声子路径缺少轴方向，请重新配置。')
    # phq_readin.f90:494–498 forces trans for ordinary dispersion only.
    trans = ph.get('trans', True)
    if trans is False and ph.get('ldisp') is True and not ph.get('electron_phonon'):
        trans = True
    resolve_settings(scf, PhononSettings(
        task='dispersion', dimension=dimension, periodic_axis=axis,
        q_grid=_ph_grid(ph), trans=trans,
        loto_2d=loto_2d, loto_disable=_logical(mat, 'loto_disable'),
        asr=mat.get('asr', 'no'), zasr=q2r.get('zasr', 'no')))


def _input_snapshot(directory, data, stage):
    descriptor = data['paths'][stage]
    names = [descriptor['input']] if 'input' in descriptor else []
    if stage in ('matdyn', 'plot'):
        names.append(data['paths']['plot']['metadata'])
    result = {name: _hash(_regular(_inside(directory, name))) for name in names}
    if stage == 'scf':
        scf = load_scf(_inside(directory, descriptor['input']))
        validate_hubbard(scf.source.read_text())
        # Every begin/finish/check reaches the SCF snapshot via its upstream
        # chain. Reject a changed structure before invalidating any products.
        _check_path(directory, data, scf)
        if scf.prefix != data['file_prefix'] or scf.outdir != str(directory / 'tmp'):
            raise ValueError('工作 SCF 的 prefix/outdir 已偏离本流程，必须重新配置')
        if scf.get('control', 'wfcdir') != str(directory / 'tmp'):
            raise ValueError('工作 SCF 的 wfcdir 必须位于 PHONON/tmp')
        if (scf.get('control', 'restart_mode') != 'from_scratch'
                or scf.get('control', 'disk_io') not in ('low', 'medium', 'high')
                or scf.get('electrons', 'startingpot') == 'file'
                or scf.get('electrons', 'startingwfc') == 'file'):
            raise ValueError('隔离 SCF 必须从头开始并保留 PH 所需波函数；请重新配置')
        pseudo_dir = Path(scf.get('control', 'pseudo_dir', ''))
        if not pseudo_dir.is_absolute():
            raise ValueError('工作 SCF 的 pseudo_dir 必须为绝对路径')
        for species in scf.species:
            pseudo = pseudo_dir / species.pseudo
            if not pseudo.is_file():
                raise ValueError(f'缺少赝势：{pseudo}')
            result['pseudo:' + str(pseudo)] = _hash(pseudo)
    elif stage in ('d3hess', 'ph', 'q2r', 'matdyn'):
        text = _inside(directory, descriptor['input']).read_text()
        if stage == 'matdyn':
            settings, tail = matdyn_input(text)
            metadata = json.loads(_inside(directory, data['paths']['plot']['metadata']).read_text())
            if metadata['qbox_path']['version'] == 2:
                result[descriptor['input']] = matdyn_digests(settings, tail)
        else:
            settings = parse_namelists(text)['inputph' if stage == 'ph' else 'input']
        prefix = data['file_prefix']
        xml = '.xml' if data['xml'] else ''
        required = {
            'd3hess': {'prefix': prefix, 'outdir': str(directory / 'tmp'),
                       'filhess': hessian_name(prefix, dispersion=True)},
            'ph': {'prefix': prefix, 'outdir': str(directory / 'tmp'), 'fildyn': prefix + '.dyn' + xml, 'ldisp': True},
            'q2r': {'fildyn': prefix + '.dyn' + xml, 'flfrc': prefix + '.fc'},
            'matdyn': {'flfrc': prefix + '.fc' + xml, 'flfrq': prefix + '.freq'},
        }[stage]
        if any(settings.get(key) != value for key, value in required.items()):
            raise ValueError(f'{stage} 输入的路径或色散模式被修改，必须重新配置')
        if stage == 'd3hess':
            if _logical(settings, 'q_gamma'):
                raise ValueError('声子色散的 d3hess.x 输入需要 q_gamma=.false.，不可仅计算 Γ 点。')
            if 'step' in settings and qe_number(settings['step'], 'd3hess step') <= 0:
                raise ValueError('d3hess.x 的差分步长 step 必须为正。')
        # Extra QE output path options must not redirect writes out of this workspace.
        for key in ('fildvscf', 'fildrho', 'flvec', 'fleig', 'fldyn', 'wpot_dir'):
            value = settings.get(key)
            if value:
                _inside(directory, str(value))
    return result


def _log(directory, data, stage):
    from .qe_energy import failed_pw

    path = _regular(_inside(directory, data['paths'][stage]['log']))
    text = path.read_text(errors='replace')
    if stage != 'plot':
        last = re.split(r'iteration +#', text)[-1] if stage == 'scf' else text
        if (not re.search(r'\bJOB\s+DONE\.', text, re.I)
                or failed_pw(text)
                or re.search(r'eigenvalues not converged', last, re.I)):
            raise ValueError(f'{stage} 日志未确认成功完成')
    if stage == 'scf' and not re.search(r'convergence has been achieved', text, re.I):
        raise ValueError('SCF 日志未确认自洽收敛')
    if stage == 'ph' and 'd3hess' in data['paths'] and 'Grimme-D3 Hessian read' not in text:
        raise ValueError('PH 日志未确认已读取本次 DFT-D3 Hessian。')
    return path


def _xml(path):
    try:
        return ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise ValueError(f'XML 产物不完整：{path.name}') from exc


def _artifacts(directory, data, stage):
    descriptor = data['paths'][stage]
    paths = [_log(directory, data, stage)]
    if stage == 'scf':
        saved = _inside(directory, descriptor['save'])
        if not saved.is_dir():
            raise ValueError('SCF 缺少保存数据目录')
        xml = _regular(_inside(directory, descriptor['save'] + '/data-file-schema.xml'))
        scf = load_scf(_inside(directory, descriptor['input']))
        check_ph_saved_basis(_xml(xml), saved, scf)
        from .execution import check_stage_xml
        info = check_stage_xml(xml, scf.source, scf.namelists["system"], scf.prefix, "scf")
        charge = one_file(saved, "charge-density")
        check_density_spin(charge, info)
        pseudo_dir = Path(scf.get('control', 'pseudo_dir'))
        inputs = data['stages']['scf']['inputs']
        check_saved_pseudos(saved, {sp.pseudo: inputs['pseudo:' + str(pseudo_dir / sp.pseudo)]
                                     for sp in scf.species})
        # This workspace clears tmp before every SCF, so all such files
        # belong to this generation, unlike in a shared PW scratch directory.
        paths.extend(saved / name for name in (*AUXILIARY, 'xdm.dat') if (saved / name).is_file())
        # PH can create its own scratch prefix.wfcN. These copies do not
        # establish that the collected SCF includes every k point and spin.
        waves = wave_inventory(saved, info, charge.suffix, {})
        paths.extend([xml, charge, *(saved / name for name in waves)])
    elif stage == 'd3hess':
        hessian = _regular(_inside(directory, descriptor['hessian']))
        scf = load_scf(_inside(directory, data['paths']['scf']['input']))
        verify_hessian(hessian, scf.nat)
        paths.append(hessian)
    elif stage == 'ph':
        prefix = descriptor['dyn_prefix']
        # do_q2r prefers dyn0.xml for XML matrices, falling back to dyn0.
        grid_file = _inside(directory, prefix + '0' + ('.xml' if data['xml'] else ''))
        if data['xml'] and not grid_file.is_file():
            grid_file = _inside(directory, prefix + '0')
        if not grid_file.is_file():
            raise ValueError('PH 缺少 dyn0 网格清单')
        rows = [line.split() for line in grid_file.read_text().splitlines() if line.strip()]
        if len(rows) > 1 and rows[1] == ['****']:
            raise ValueError(f'PH dyn0 的独立动力学矩阵文件数已溢出 I4，超过 q2r.x 的 {Q2R_MAX_FILES} 个文件上限。')
        try:
            grid = tuple(int(value) for value in rows[0])
            count = int(rows[1][0])
            settings = parse_namelists(_inside(directory, descriptor['input']).read_text())['inputph']
            expected = _ph_grid(settings)
            if grid != expected or count < 1 or count > math.prod(grid) or len(rows) != count + 2:
                raise ValueError
            if any(len(row) != 3 or not all(math.isfinite(float(x.replace('D', 'e').replace('d', 'e'))) for x in row)
                   for row in rows[2:]):
                raise ValueError
        except (IndexError, KeyError, ValueError):
            raise ValueError('PH dyn0 网格维度、计数或 q 坐标不完整') from None
        if count > Q2R_MAX_FILES:
            raise ValueError(f'PH dyn0 中有 {count} 个独立动力学矩阵文件，超过 QE 7.5 q2r.x 的'
                             f' {Q2R_MAX_FILES} 个文件上限。请调整 q 网格并重新收敛。')
        paths.append(grid_file)
        for number in range(1, count + 1):
            path = _regular(_inside(directory, prefix + str(number) + ('.xml' if data['xml'] else '')))
            if data['xml']:
                _xml(path)
            paths.append(path)
    elif stage == 'q2r':
        force = _regular(_inside(directory, descriptor['fc']))
        mat = parse_namelists(_inside(directory, data['paths']['matdyn']['input']).read_text())['input']
        ph = parse_namelists(_inside(directory, data['paths']['ph']['input']).read_text())['inputph']
        verify_force_structure(force, load_scf(_inside(directory, data['paths']['scf']['input'])),
                               read_lr=_logical(mat, 'read_lr'), asr=mat.get('asr', 'no'), q_grid=_ph_grid(ph))
        paths.append(force)
    elif stage == 'matdyn':
        from qbox.postprocess.phonon_plot import prepare_segments
        from qbox.io.matdyn import GP_BRANCHES, read_frequencies, read_gnuplot
        from qbox.postprocess.phonon_plot_data import _check_axis
        import numpy as np
        frequency = _regular(_inside(directory, descriptor['freq']))
        gp = _regular(_inside(directory, descriptor['gp']))
        metadata = json.loads(_inside(directory, data['paths']['plot']['metadata']).read_text())
        points, modes = read_frequencies(frequency.read_text(), metadata=metadata)
        prepare_segments(points, modes, metadata)
        # Format reversion can overflow the narrower F10.6 on a continuation
        # even when every frequency fits the native F10.4. Plot .freq then.
        if modes.shape[1] <= GP_BRANCHES:
            x, table, breaks = read_gnuplot(gp.read_text(), expected_points=len(points),
                                             expected_branches=modes.shape[1])
            _check_axis(x, points)
            if breaks or not np.array_equal(table, modes):
                raise ValueError('MATDYN .freq 和 .freq.gp 的频率或分段不一致。')
        paths.extend((frequency, gp))
    elif stage == 'plot':
        png = _regular(_inside(directory, descriptor['png']))
        svg = _regular(_inside(directory, descriptor['svg']))
        payload = png.read_bytes()
        if not payload.startswith(b'\x89PNG\r\n\x1a\n') or b'IEND' not in payload[-12:]:
            raise ValueError('绘图 PNG 文件不完整')
        if _xml(svg).tag.rsplit('}', 1)[-1] != 'svg':
            raise ValueError('绘图 SVG 文件无效')
        paths.extend((png, svg))
    return _snapshot(directory, paths, binary=stage == 'scf')


def _upstream(data, stage):
    stages = _stages(data)
    index = stages.index(stage)
    return data['stages'][stages[index - 1]].get('stamp') if index else None


def _check(directory, data, stage):
    stages = _stages(data)
    index = stages.index(stage)
    record = data['stages'][stage]
    return (record.get('status') == 'complete'
            and (not index or _check(directory, data, stages[index - 1]))
            and record.get('inputs') == _input_snapshot(directory, data, stage)
            and record.get('upstream') == _upstream(data, stage)
            and record.get('products') == _artifacts(directory, data, stage))


def check(directory, stage):
    try:
        root, data = _read(directory)
        return _check(root, data, stage)
    except (OSError, ValueError, KeyError, TypeError, ImportError):
        return False


def _cleanup_paths(directory, data, first):
    prefix = data['file_prefix']
    result = []
    stages = _stages(data)
    for stage in stages[stages.index(first):]:
        descriptor = data['paths'][stage]
        result.append(directory / descriptor['log'])
        if stage == 'scf':
            result.append(directory / 'tmp')
        elif stage == 'd3hess' and first != 'scf':
            result.append(directory / descriptor['hessian'])
        elif stage == 'ph':
            result.extend(path for path in directory.iterdir()
                          if re.fullmatch(re.escape(prefix) + r'\.dyn\d+(?:\.xml)?', path.name))
            temporary = _inside(directory, 'tmp')
            if temporary.is_dir() and first != 'scf':
                result.extend(p for p in temporary.iterdir() if re.fullmatch(r'_ph\d+', p.name))
        elif stage == 'q2r':
            result.append(directory / descriptor['fc'])
        elif stage == 'matdyn':
            result.extend(directory / descriptor[key] for key in ('freq', 'gp'))
            result.extend(directory / name for name in ('matdyn.modes', 'matdyn.eig'))
        elif stage == 'plot':
            result.extend(directory / descriptor[key] for key in ('png', 'svg'))
    # Validate the whole removal set before removing any member.
    for path in result:
        _inside(directory, path.relative_to(directory))
        if path.is_dir() and any(child.is_symlink() for child in path.rglob('*')):
            raise ValueError(f'拒绝清理含符号链接的工作目录：{path.name}')
    return result


def _invalidate(directory, data, first):
    paths = _cleanup_paths(directory, data, first)
    stages = _stages(data)
    for stage in stages[stages.index(first):]:
        data['stages'][stage] = {'status': 'pending'}
    _save(directory, data)
    for path in paths:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)


def begin(directory, stage):
    root, data = _read(directory)
    stages = _stages(data)
    if stage not in stages:
        raise ValueError('未知声子阶段')
    index = stages.index(stage)
    if index and not _check(root, data, stages[index - 1]):
        raise ValueError(f'{stage} 的上游计算尚未有效完成')
    inputs = _input_snapshot(root, data, stage)
    _invalidate(root, data, stage)
    data['stages'][stage] = {'status': 'running', 'inputs': inputs,
                              'upstream': _upstream(data, stage), 'started_at': time.time_ns()}
    if stage == 'matdyn':
        data['stages'][stage]['input_sha256'] = _hash(_inside(root, data['paths'][stage]['input']))
    _save(root, data)


def finish(directory, stage):
    root, data = _read(directory)
    stages = _stages(data)
    if stage not in stages:
        raise ValueError('未知声子阶段')
    record = data['stages'][stage]
    if record.get('status') != 'running':
        raise ValueError(f'{stage} 没有对应的 begin 记录，不能凭旧产物标记完成')
    index = stages.index(stage)
    if index and not _check(root, data, stages[index - 1]):
        raise ValueError(f'{stage} 运行期间上游产物已改变')
    if record.get('inputs') != _input_snapshot(root, data, stage) or record.get('upstream') != _upstream(data, stage):
        raise ValueError(f'{stage} 运行期间输入发生变化，不能记录成功')
    products = _artifacts(root, data, stage)
    complete = {**record, 'status': 'complete', 'products': products, 'completed_at': time.time_ns()}
    complete['stamp'] = hashlib.sha256(json.dumps(complete, sort_keys=True).encode()).hexdigest()
    data['stages'][stage] = complete
    _save(root, data)


def prepare(directory, source=None, *, input_fn=input, output=print):
    """Return 0 prepared/reused, 10 cancelled, or 1 failed; never launch QE."""
    created = False
    root = None
    try:
        from .phonon_menu import prepare_interactive, _phonon_readme, _choose
        root = _root(directory)
        source = Path(source).expanduser().resolve() if source is not None else None
        previous = None
        if root.exists():
            if _inside(root, MANIFEST).is_file():
                _, previous = _read(root)
                origin = previous.get('source', {})
                requested = source if source is not None else Path(origin.get('path', ''))
                changed_source = (str(requested) != origin.get('path')
                                  or not requested.is_file()
                                  or _hash(requested) != origin.get('sha256'))
                changed_scf = False
                if (Path(origin.get('path', '')).suffix.lower() == '.cif'
                        and origin.get('generated_from_cif') is False):
                    linked_scf = Path(origin.get('scf_path', ''))
                    changed_scf = (not linked_scf.is_file()
                                   or _hash(linked_scf) != origin.get('scf_sha256'))
                if changed_source:
                    output(f"来源已改变：原来源 {origin.get('path', '未知')}；本次来源 {requested}")
                if changed_scf:
                    output(f'关联 SCF 来源已改变或缺失：{linked_scf}')
                changed_path = False
                try:
                    working = load_scf(_inside(root, previous['paths']['scf']['input']))
                    _check_path(root, previous, working)
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    output(f'不能复用声子路径或输入：{exc} 重新配置将读取 {requested}。')
                    changed_path = True
                if changed_source or changed_scf or changed_path:
                    choice = _choose(input_fn, output, {'1': '重新配置', '2': '返回'},
                                     '1) 重新配置（回车）  2) 返回：', '1', back='2',
                                     title='声子工作流的结构或关联 SCF 已改变')
                else:
                    choice = _choose(input_fn, output, {'0': '复用输入', '1': '重新配置', '2': '返回'},
                                     '已有声子工作流：0) 复用输入（回车）  1) 重新配置  2) 返回：', '0',
                                     back='2', title='已有声子工作流')
                if choice == '2':
                    return 10
                if choice == '0':
                    for stage in _stages(previous):
                        _input_snapshot(root, previous, stage)
                    if finite_q_d3(root, previous):
                        output(D3_Q_NOTE)
                    output(f'复用声子输入：{root}')
                    return 0
                if source is None:
                    source = previous['source']['path']
            elif any(root.iterdir()):
                raise ValueError('PHONON 已有不属于本流程的文件，未覆盖；请另选空工作位置')
        else:
            root.mkdir(parents=True)
            created = True
        source = Path(source).expanduser().resolve() if source is not None else None
        identity = {}
        with tempfile.TemporaryDirectory(prefix='.qbox-phonon-prepare-', dir=root) as temporary:
            stage_dir = Path(temporary)

            def relocate(scf):
                prefix = _prefix(scf.file_prefix)
                original = scf.source.read_text(encoding='utf-8')
                pseudo = scf_pseudo_dir(scf)
                origin = source if source is not None else scf.source
                generated = scf.source.parent == stage_dir
                identity.update(path=str(origin), sha256=_hash(origin),
                                scf_path=str(root / (prefix + '.scf.in') if generated else scf.source),
                                scf_sha256=hashlib.sha256(original.encode()).hexdigest(),
                                generated_from_cif=generated)
                copied = rewrite_namelists(original, {'control': {
                    'prefix': prefix, 'outdir': str(root / 'tmp'), 'wfcdir': str(root / 'tmp'),
                    'pseudo_dir': str(pseudo.resolve()), 'restart_mode': 'from_scratch', 'disk_io': 'low',
                }, 'electrons': {'startingpot': 'atomic', 'startingwfc': 'atomic+random'}})
                path = stage_dir / (prefix + '.scf.in')
                path.write_text(copied, encoding='utf-8')
                return load_scf(path)

            bundle = prepare_interactive(source, output_dir=stage_dir, input_fn=input_fn,
                                         output=output, task='dispersion', transform_source=relocate)
            if bundle is None:
                return 10
            prefix = bundle.scf.file_prefix
            final_scf = replace(bundle.scf, source=root / (prefix + '.scf.in'))
            files = {prefix + '.scf.in': bundle.scf.source.read_text(encoding='utf-8'), **bundle.files}
            files[prefix + '.README.txt'] = _phonon_readme(final_scf, bundle.settings, root)
            # Bind the final working SCF, never the staging path that disappears.
            path_text = bind_path(final_scf, bundle.path_data, files[prefix + '.matdyn.in'])
            files[prefix + '.path.json'] = path_text
            old_inputs = set()
            if previous:
                old_inputs = {item['input'] for item in previous['paths'].values() if 'input' in item}
                old_inputs.update((previous['file_prefix'] + '.path.json', previous['file_prefix'] + '.README.txt'))
            for name in files:
                target = _inside(root, name)
                if target.exists() and name not in old_inputs:
                    raise ValueError(f'不能覆盖不属于本流程的文件：{name}')
            xml = final_scf.dispersion_xml
            paths = _paths(prefix, xml, uses_d3(final_scf))
            data = {'schema': SCHEMA, 'workflow': 'qbox-phonon', 'directory': str(root),
                    'source': identity, 'file_prefix': prefix, 'xml': xml,
                    'path_sha256': hashlib.sha256(path_text.encode()).hexdigest(),
                    'settings': asdict(bundle.settings), 'paths': paths,
                    'stages': {name: {'status': 'pending'} for name in paths}}
            if previous:
                _invalidate(root, previous, 'scf')
            write_inputs(files, root, overwrite=bool(previous))
            _save(root, data)
            for name in sorted(old_inputs - set(files)):
                _inside(root, name).unlink(missing_ok=True)
            output(f'声子谱工作目录已准备：{root}')
            return 0
    except (EOFError, StopIteration, OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        output(f'声子工作流准备失败：{exc}')
        return 1
    finally:
        if created and root is not None and root.is_dir() and not any(root.iterdir()):
            root.rmdir()


def main(argv=None):
    parser = argparse.ArgumentParser(description='准备及校验 PHONON 声子谱执行工作流')
    subparsers = parser.add_subparsers(dest='command', required=True)
    for command in ('prepare', 'info', 'check', 'begin', 'finish'):
        item = subparsers.add_parser(command)
        item.add_argument('--directory', type=Path, required=True)
        if command == 'prepare':
            item.add_argument('--source', type=Path)
        elif command in ('check', 'begin', 'finish'):
            item.add_argument('--stage', choices=D3_STAGES, required=True)
    args = parser.parse_args(argv)
    if args.command == 'prepare':
        return prepare(args.directory, args.source)
    if args.command == 'check':
        return 0 if check(args.directory, args.stage) else 1
    try:
        if args.command == 'info':
            directory, data = _read(args.directory)
            fields = [data['file_prefix']]
            if 'd3hess' in data['paths']:
                fields.append('d3hess')
                if finite_q_d3(directory, data):
                    fields.append('finite-q')
            print(*fields, sep='\t')
        elif args.command == 'begin':
            begin(args.directory, args.stage)
        else:
            finish(args.directory, args.stage)
    except (OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        print(f'声子阶段验证失败：{exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
