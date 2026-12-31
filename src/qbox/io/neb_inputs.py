"""Validate explicit angstrom NEB endpoints and render without writing files."""
import argparse
import math
from pathlib import Path
import sys

from .lattice_math import dual_basis, dot
from .nscf import edit
from .qe_structure import _relax
from .qe_trajectory import _flags
from .qe_units import BOHR_ANGSTROM
from .qe_values import mask
from .wannier_inputs import parse_qe


def _endpoint(text, template, flags, name):
    try:
        geometry, status = _relax(text)
    except ValueError as exc:
        raise ValueError(f'{name}: {exc}') from exc
    if status['converged'] != 'YES' or status['normal_exit'] != 'YES':
        raise ValueError(f'{name}: 最后作业缺少已收敛的完整末态与正常结束记录')
    if status['position_unit'] != 'angstrom':
        raise ValueError(f'{name}: ATOMIC_POSITIONS 必须显式使用 angstrom')
    if geometry.labels != [label for label, _ in template.atoms]:
        raise ValueError(f'{name}: 原子数、标签或顺序与模板不符')
    # QE rounds initial axes and alat much more than CELL_PARAMETERS.
    axes = status['cell_source'] == 'axes'
    if any(not math.isclose(x, y, rel_tol=2e-5 if axes else 1e-8, abs_tol=1e-4 if axes else 1e-7)
           for a, b in zip(geometry.cell, template.cell) for x, y in zip(a, b)):
        raise ValueError(f'{name}: 末态晶胞与 NEB 模板不符')
    if _flags(geometry.rows) != flags:
        raise ValueError(f'{name}: 末态 if_pos 约束与 NEB 模板不符')
    return geometry, status.get('nelec')


def _template(text):
    qe = parse_qe(text)
    if qe.get('system', 'ibrav') != 0:
        raise ValueError('NEB template requires explicit ibrav=0')
    for card in ('CELL_PARAMETERS', 'ATOMIC_POSITIONS'):
        if qe.cards[card][2] != 'angstrom':
            raise ValueError(f'NEB template {card} must explicitly use angstrom')
    if 'CONSTRAINTS' in qe.cards:
        raise ValueError('无法从端点输出核对额外的 CONSTRAINTS 卡')
    if qe.get('control', 'lfcp'):
        raise ValueError('NEB 恒电势计算需在 &PATH 设置 FCP 参数，不能沿用 PW 弛豫的 lfcp')
    return qe


def _engine_text(qe, positions):
    # Replace positions in place: read_cards requires them before ATOMIC_FORCES.
    text = qe.text
    edits = [(*qe.cards['ATOMIC_POSITIONS'][:2], positions)]
    for name in ('ions', 'cell'):
        if name in qe._sections:
            section = qe._sections[name]
            edits.append((section.start, section.end, ''))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    # Each image starts a new SCF, independently of the relaxation's restart.
    control = dict(calculation='scf', restart_mode='from_scratch', nstep=None,
                   etot_conv_thr=None, forc_conv_thr=None)
    return edit(text, {'control': control}).rstrip() + '\n'


def _positions(model, initial, final):
    start, end, _ = model.cards['ATOMIC_POSITIONS']
    flags = _flags(mask(model.text[start:end]).splitlines()[1:])
    left, n1 = _endpoint(initial, model, flags, 'initial endpoint')
    right, n2 = _endpoint(final, model, flags, 'final endpoint')
    if n1 is not None and n2 is not None and n1 != n2 and not model.get('system', 'lgcscf'):
        raise ValueError('两端点的电子数不同，请核对赝势和体系电荷')

    # QE 7.5 NEB/src/path_base.f90 (initial_guess) uses the Euclidean
    # distance in 3N Cartesian coordinates, in bohr, before interpolation.
    dual = dual_basis(model.cell)
    distances, jumps = [], []
    for i, ((_, x), (_, y), fixed) in enumerate(zip(left.atoms, right.atoms, flags), 1):
        delta = [b-a for a, b in zip(x, y)]
        if any(f == '0' and abs(d) > 1e-7 for d, f in zip(delta, fixed)):
            raise ValueError(f'原子 {i} 的固定坐标在两端点之间发生变化')
        distances.extend(delta)
        if any(abs(dot(delta, axis)) > .5 for axis in dual):
            jumps.append(str(i))
    if math.hypot(*distances) < .01 * BOHR_ANGSTROM:
        raise ValueError('两端点在全部原子坐标构成的空间中相距不足 0.01 bohr，QE 无法插值')
    if jumps:
        print(f'原子 {", ".join(jumps)} 的分数坐标变化超过半个周期。按原坐标插值，请核对跨边界路径和原子顺序。',
              file=sys.stderr)

    return '\n'.join(('BEGIN_POSITIONS', 'FIRST_IMAGE', 'ATOMIC_POSITIONS angstrom', *left.rows,
                      'LAST_IMAGE', 'ATOMIC_POSITIONS angstrom', *right.rows, 'END_POSITIONS', ''))


def render_neb(template, initial, final):
    """Return complete NEB text only after every template/endpoint check passes."""
    model = _template(template)
    engine = _engine_text(model, _positions(model, initial, final))
    return """BEGIN
BEGIN_PATH_INPUT
&PATH
   string_method   = 'neb'
   restart_mode    = 'from_scratch'
   num_of_images   = 5
   nstep_path      = 100
   opt_scheme      = 'broyden'
   CI_scheme       = 'auto'
   path_thr        = 0.05
   k_max           = 0.3
   k_min           = 0.2
 /
END_PATH_INPUT
BEGIN_ENGINE_INPUT
""" + engine + 'END_ENGINE_INPUT\nEND\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('template', type=Path)
    parser.add_argument('initial', type=Path)
    parser.add_argument('final', type=Path)
    args = parser.parse_args(argv)
    try:
        output = render_neb(*(path.read_text(encoding='utf-8') for path in
                              (args.template, args.initial, args.final)))
    except (KeyError, OSError, TypeError, ValueError, OverflowError) as exc:
        print(f'错误：NEB 输入校验失败，未替换原文件：{exc}', file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
