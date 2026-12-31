"""Read-only discovery of authoritative QE inputs and independently proven progress.

Input discovery never repairs or writes QE files. Explicit crystal k points keep
their original order. Use the actual printed order for automatic meshes, or
QE's full-grid order if symmetry reduction is explicitly disabled.
"""
import copy
import hashlib
import math
import os
from pathlib import Path
import re

from .file_records import digest
from .lattice_math import crystal_kpoint, mesh_index
from .pw_checkpoint import check_ace_files, verify
from .pw_files import check_density_header, one_file, wave_inventory
from .pw_model import uses_hybrid
from .qe_values import plane_wave_cutoff
from .execution import _save_info, _save_matches
from .ldos_identity import reference_identities

from .wannier_basis_help import _upf_paths
from .wannier_inputs import _check_mesh_mode, _integer, parse_qe
from .wannier_mesh import (_mesh, _ordered_kpoints, _points_match, _same_kpoint_order,
                           automatic_points, tetrahedra)
from .wannier_outputs import _absolute, _check_companion, _companion, _job, discover_outputs


def _directory(value, fallback, root):
    name = os.path.expandvars(os.path.expanduser(str(fallback if value is None else value)))
    if re.search(r'\$[A-Za-z_{]', name):
        raise ValueError(f'QE 目录含未解析的环境变量：{name}')
    path = Path(name)
    return _absolute(path if path.is_absolute() else root / path)


def _paths(qe, root):
    outdir = _directory(qe.outdir, os.environ.get('ESPRESSO_TMPDIR') or '.', root)
    return outdir, _directory(qe.wfcdir, outdir, root)


def _pseudopotentials(qe, root):
    return {label: path.resolve() for label, path in _upf_paths(qe, root).items()}


def _compatible(source, source_root, candidate, candidate_root):
    if str(source.get('control', 'calculation', 'scf')).lower() == 'nscf':
        source, source_root, candidate, candidate_root = candidate, candidate_root, source, source_root
    _check_companion(source, candidate, source_root, candidate_root, restart=True)
    for key in ('ecutwfc', 'ecutrho'):
        if (plane_wave_cutoff(source.namelists["system"], key)
                != plane_wave_cutoff(candidate.namelists["system"], key)):
            raise ValueError(f'已有输入的 {key} 与来源不一致。')
    if _pseudopotentials(source, source_root) != _pseudopotentials(candidate, candidate_root):
        raise ValueError('已有输入的赝势路径与来源不一致。')
    if source.prefix != candidate.prefix or _paths(source, source_root)[0].resolve() != _paths(candidate, candidate_root)[0].resolve():
        raise ValueError('已有输入的 prefix/outdir 与来源不一致，不能确认使用同一电荷密度。')


def _read_input(path, kind=None):
    try:
        qe = parse_qe(path.read_text(encoding='utf-8'))
        actual = str(qe.get('control', 'calculation', 'scf')).lower()
        if actual not in ('scf', 'nscf') or kind is not None and actual != kind:
            raise ValueError(f'需要 calculation={kind or "scf/nscf"} 的输入。')
        return qe
    except (OSError, UnicodeError, ValueError) as error:
        raise ValueError(f'已有 QE 输入 {path} 无法复用：{error} 原文件保持不变，请检查或明确选择来源。') from error


def _unique(candidates, kind):
    by_target = {}
    for path, qe, root in candidates:
        by_target.setdefault(path.resolve(), (path, qe, root))
    if len(by_target) > 1:
        names = '\n'.join(str(item[0]) for item in by_target.values())
        raise ValueError(f'发现多个兼容的 {kind.upper()} 输入，不能自动选择：\n{names}\n请明确指定所用输入。')
    return next(iter(by_target.values()), None)


def _find_input(config, source_path, source, source_root, directories, kind):
    source_kind = str(source.get('control', 'calculation', 'scf')).lower()
    if source_kind == kind:
        return source_path, source, source_root
    explicit = config.get('source_nscf') if kind == 'nscf' else None
    stems = [str(config.get('seed') or ''), re.sub(r'\.(?:scf|nscf)$', '', source_path.stem)]
    names = list(dict.fromkeys([f'{stem}.{kind}.in' for stem in stems if stem] + [f'{kind}.in']))
    preferred = ([_absolute(explicit)] if explicit else
                 [directory / name for directory in directories for name in names])

    def read(path):
        root = source_root if path.parent == source_path.parent else path.parent
        qe = _read_input(path, kind)
        try:
            _compatible(source, source_root, qe, root)
        except ValueError as error:
            raise ValueError(f'已有 {kind.upper()} 输入 {path} 无法复用：{error} 原文件保持不变，请检查或明确选择来源。') from error
        return path, qe, root

    matches = []
    for path in dict.fromkeys(preferred):
        if path.exists() or path.is_symlink() or explicit:
            matches.append(read(path))
    if matches:
        return _unique(matches, kind)
    for directory in directories:
        try:
            paths = sorted(directory.glob('*.in'))
        except OSError:
            continue
        for path in paths:
            if path == source_path:
                continue
            try:
                matches.append(read(path))
            except ValueError:
                continue
    return _unique(matches, kind)


def _unshifted_mesh(qe, path):
    try:
        _check_mesh_mode(qe)
        mesh = _mesh(qe)
        if mesh is None:
            raise ValueError('需要完整、等权重、无偏移的均匀三维网格。')
        grid, expected = mesh
        unshifted = (*grid, 0, 0, 0)
        if any(mesh_index(point, unshifted, tolerance=2e-7) is None for point in expected):
            raise ValueError('网格含偏移；Wannier 复用需要无偏移网格。')
        nbnd = _integer(qe.nbnd, 'NSCF nbnd')
        points = expected if qe.cards['K_POINTS'][2] == 'crystal' else None
        if points is not None and tetrahedra(qe):
            raise ValueError('QE 7.5 的四面体占据需要 K_POINTS automatic。')
        return grid, points, expected, nbnd
    except (ValueError, IndexError, TypeError, OverflowError) as error:
        raise ValueError(f'已有 NSCF 输入 {path} 无法复用：{error} 原文件保持不变，不会重写 K_POINTS。') from error


def _restart_files(qe, root, kind, source, log, points, nbnd, *, log_hash, input_hash):
    """Separate readable files from a run recorded at both launch boundaries."""
    outdir, _ = _paths(qe, root)
    save = outdir / f'{qe.prefix}.save'
    schema = save / 'data-file-schema.xml'
    density = one_file(save, 'charge-density')
    # io_rho_xml.f90 stores just rho for nonmagnetic spinors, all four
    # components when domag is true. A spinor WFC always has npol=2.
    channels = {'scalar': (1,), 'collinear': (2,), 'spinor': (1, 4)}
    if check_density_header(density) not in channels[qe.spin_mode]:
        raise ValueError('电荷密度的自旋分量与输入不符')
    files = [schema, density]
    try:
        checkpoint = verify(source, log, qe.prefix, kind)
        inputs = checkpoint['inputs']
        if (not checkpoint.get('id') or checkpoint['log_hash'] != log_hash
                or inputs['sha256'] != input_hash or kind == 'nscf' and not checkpoint.get('parent')):
            raise ValueError('记录不完整或输入与日志已变化')
        if Path(inputs['root']).resolve() != root.resolve() or Path(inputs['save']).resolve() != save.resolve():
            raise ValueError('来源记录的运行或保存目录不同')
    except (OSError, KeyError, TypeError, ValueError) as exc:
        checkpoint = None
        note = f'发现保存文件，未核实来源，不能自动跳过 PW。{exc}'
    else:
        note = '已核对 PW 运行记录、输入、赝势、日志和保存数据。'
    # A verified child replaces the XML, but not the recorded SCF density.
    if checkpoint and kind == 'scf':
        files.extend(save / name for name in checkpoint.get('auxiliary', {}))
        return [str(path) for path in files], checkpoint, note
    info = _save_info(schema, include_kpoints=kind == 'nscf')
    if info.get('calculation', '').lower() != kind or info.get('prefix') != qe.prefix:
        raise ValueError(f'当前 XML 的计算阶段或前缀与 {kind.upper()} 不符')
    if reference_identities(log, root) != {(qe.prefix, outdir.resolve())}:
        raise ValueError('无法将日志关联到当前 .save 目录')
    required = {'sites', 'a1', 'a2', 'a3', 'pseudos', 'lsda', 'noncolin', 'spinorbit', 'ecutwfc'}
    if not required <= info.keys() or not _save_matches(source, qe.namelists['system'], info, kind):
        raise ValueError('保存的结构、赝势、截断能或自旋与输入不符')
    if kind == 'nscf':
        alat = info.get('alat', 0)
        listed = info.get('points', [])
        channels = ('nbnd_up', 'nbnd_dw') if qe.spin_mode == 'collinear' else ('nbnd',)
        if (not math.isfinite(alat) or alat <= 0 or int(info.get('nks', 0)) != len(points)
                or len(listed) != len(points)
                or any(info.get('actual_' + key) != nbnd for key in channels)):
            raise ValueError('XML 中的实际带数或 k 点数与 NSCF 不同')
        crystal = [crystal_kpoint(k, qe.cell, alat) for k, _ in listed]
        if (not _same_kpoint_order(points, crystal, periodic=False) or
                any(w <= 0 or not math.isclose(w, listed[0][1], rel_tol=1e-7) for _, w in listed)):
            raise ValueError('XML 中的 k 点顺序或权重与 NSCF 网格不符')
        waves = wave_inventory(save, info, density.suffix, {}, require_header=True)
        if checkpoint and waves != checkpoint['waves']:
            raise ValueError('NSCF 波函数清单与当前运行记录不符')
        files.extend(save / name for name in waves)
    if not checkpoint:
        start, finish = source.stat().st_mtime_ns, log.stat().st_mtime_ns
        for path in files:
            modified = path.stat().st_mtime_ns
            if modified > finish or (modified < start and (kind == 'scf' or path != density)):
                raise ValueError(f'{path.name} 的修改时间不属于本次计算')
            if path == density:
                start = max(start, modified)
    return [str(path) for path in files], checkpoint, note


def _stage(selected, kind, directories, default_root, reference=None, *, child_nbnd=None):
    result = dict(input=None, output=None, completed=False, data_present=False, data_verified=False,
                  run_root=str(default_root), outputs=[], data_files=[])
    if kind == 'nscf':
        result.update(grid=None, nbnd=None, kpoints=[], prefix=None, outdir=None, reusable=False)
    if selected is None and (kind != 'scf' or reference is None):
        return result
    path, qe, root = selected or reference
    outdir, wfcdir = _paths(qe, root)
    points = None
    if kind == 'nscf':
        grid, points, expected, nbnd = _unshifted_mesh(qe, path)
        result.update(grid=grid, nbnd=nbnd)
    result.update(prefix=qe.prefix, outdir=str(outdir), wfcdir=str(wfcdir), run_root=str(root),
                  data_note='未能将保存数据与完成日志及输入关联')
    explicit, ambiguous = points, False
    if selected is not None:
        result.update(input=str(path), sha256=digest(path))
    for record in discover_outputs(path, directories, run_root=root):
        if record['kind'] != kind:
            continue
        output_path = Path(record['path'])
        needs_xml = False
        try:
            payload = output_path.read_bytes()
            if hashlib.sha256(payload).hexdigest() != record['sha256']:
                continue
            text = _job(payload.decode('utf-8'))
            companion_path, _ = _companion(output_path, text, root)
            if selected is not None and companion_path is not None and companion_path.resolve() != path.resolve():
                continue
            if kind == 'nscf':
                actual = _ordered_kpoints(text, qe, math.prod(grid))
                if record['nbnd'] != nbnd:
                    continue
                if actual is None:
                    # PW suppresses the list at 100 points unless verbosity
                    # is high. Only a bound XML can then prove this order.
                    if not re.search(r'Number of k-points >= 100:.*to print them\.', text, re.I):
                        continue
                    actual = explicit or automatic_points(grid)
                    needs_xml = True
                if explicit is None:
                    if not _points_match(expected, actual, 2e-6, True):
                        continue
                    # Restore the exact grid after PW's F12.7 rounding. Keep
                    # the actual image since pw2wannier90 does not fold k+G.
                    actual = [[round(x * n) / n for x, n in zip(point, grid)] for point in actual]
                    if not needs_xml and points is not None and not _same_kpoint_order(points, actual, periodic=False):
                        ambiguous = True
                elif not _same_kpoint_order(explicit, actual, periodic=False):
                    continue
        except (OSError, UnicodeError, ValueError):
            continue
        if not needs_xml:
            result['outputs'].append(record['path'])
        if result['data_verified']:
            continue
        if not needs_xml and result['output'] is None:
            result.update(output=record['path'], output_sha256=record['sha256'], completed=True)
            if kind == 'nscf' and explicit is None:
                points = actual
        if selected is None:
            continue
        try:
            files, checkpoint, note = _restart_files(
                qe, root, kind, path, output_path, actual if kind == 'nscf' else None, record['nbnd'],
                log_hash=record['sha256'], input_hash=result['sha256'])
        except (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError) as exc:
            if not result['data_present']:
                result['data_note'] = str(exc)
            continue
        if needs_xml:
            if not checkpoint:
                continue
            result['outputs'].append(record['path'])
        if result['data_present'] and not checkpoint:
            continue
        result.update(output=record['path'], output_sha256=record['sha256'], completed=True, data_present=True,
                      data_files=files, data_note=note, data_verified=bool(checkpoint))
        if checkpoint:
            result.update(checkpoint_id=checkpoint['id'], parent_id=checkpoint.get('parent'))
            if kind == 'scf' and ('hybrid' in checkpoint or uses_hybrid(qe.text, qe.namelists, root)):
                try:
                    check_ace_files(checkpoint, child_nbnd)
                except (OSError, KeyError, ValueError, TypeError) as exc:
                    result['ace_error'] = str(exc)
                else:
                    result['data_files'].extend(str(outdir / f'{qe.prefix}.save' / name)
                                                for name in checkpoint['ace'])
        if kind == 'nscf' and explicit is None:
            points = actual
    if kind == 'nscf':
        if ambiguous and not result['data_verified']:
            raise ValueError('多个 NSCF 输出给出了不同的 k 点顺序，无法确定哪个属于当前自动网格。')
        if points is None and qe.get('system', 'nosym') is True and qe.get('system', 'noinv') is True:
            points = automatic_points(grid)
        if points is None:
            raise ValueError(f'已有 NSCF 输入 {path} 使用 K_POINTS automatic；缺少可核对完整 k 点顺序的已完成输出。'
                             '请保留原输入并提供该计算的完整 QE 输出（含晶体或笛卡尔 k 点列表），不会自动重写。')
        result.update(kpoints=points, reusable=True)
    return result


def inspect_qe(config, output_dir=None):
    """Return SCF/NSCF progress without importing energy defaults or writing files.

    Preferred or explicitly selected inputs that cannot be reused raise instead
    of silently enabling generation. Nonpreferred unrelated inputs are skipped.
    ``run_root`` retains the original input's execution-directory semantics.
    """
    source_value = config.get('reference_source') if config.get('mode') == 'existing' else config.get('source')
    source_path = _absolute(source_value) if source_value else None
    root = _absolute(config.get('run_root') or (source_path.parent if source_path else Path.cwd()))
    empty = {kind: _stage(None, kind, [], root) for kind in ('scf', 'nscf')}
    if source_path is None or source_path.suffix.lower() in ('.cif', '.win'):
        return empty
    source = _read_input(source_path)
    directories = list(dict.fromkeys(_absolute(path) for path in
        [Path.cwd(), output_dir or Path.cwd(), source_path.parent, root]))
    selected = {kind: _find_input(config, source_path, source, root, directories, kind)
                for kind in ('scf', 'nscf')}
    nscf = _stage(selected['nscf'], 'nscf', directories, root)
    scf = _stage(selected['scf'], 'scf', directories, root, reference=(source_path, source, root),
                 child_nbnd=nscf.get('nbnd') or config.get('nbnd'))
    if (selected['scf'] and nscf['data_verified'] and
            nscf['parent_id'] != scf.get('checkpoint_id')):
        nscf.update(data_verified=False, data_note='NSCF 来源记录无法关联到所选 SCF，不能自动跳过 PW。')
    # Final NSCF wavefunctions no longer depend on the old ACEs. Rerunning
    # NSCF, however, reads them before the first diagonalization.
    if (reason := scf.pop('ace_error', None)) and not nscf['data_verified']:
        scf.update(data_verified=False, data_note='无法核实混合泛函 ACE，不能自动跳过 SCF。' + reason)
    return {'scf': scf, 'nscf': nscf}


def adopt_nscf(config, progress):
    """Adopt existing NSCF basis dimensions on startup; return the same config."""
    config['qe_progress'] = copy.deepcopy(progress)
    nscf = progress.get('nscf') or {}
    if nscf.get('reusable'):
        config.update(grid=list(nscf['grid']), nbnd=nscf['nbnd'],
                      source_nscf=nscf['input'], nbnd_confirmed=True)
        config.setdefault('basis_defaults', {}).update(
            grid='已读取 NSCF 输入的完整均匀网格；保留原 k 点顺序。',
            nbnd='已读取 NSCF 输入，保留原能带数。')
    return config
