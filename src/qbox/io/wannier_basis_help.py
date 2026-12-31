"""Read-only, conservative basis guidance from a QE input and its actual UPFs.

Electron bookkeeping does not determine a useful Wannier subspace or the
unoccupied bands needed by a calculation. This helper never chooses either.
"""
from collections import Counter
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import re

from .band_count import occupied_count, total_moment
from .qe_values import NUMBER_PATTERN as _NUMBER, species
from .upf_header import parse_header, without_comments
from .wannier_inputs import parse_qe


_BASIS_HELP = [
    'nbnd 是 QE 要计算的能带总数；首轮初值会在轨道数和电子容量之外留出空带。',
    'num_wann 是模型中的局域轨道数；初值按投影展开数填写，需要时可按目标能带修改。',
]


def _number(value):
    text = str(value).strip()
    if not re.fullmatch(_NUMBER, text):
        raise ValueError('invalid electron count')
    number = Decimal(text.replace('D', 'E').replace('d', 'e'))
    if not number.is_finite():
        raise ValueError('nonfinite electron count')
    return number


def _path(value, root):
    expanded = os.path.expandvars(os.fspath(value))
    if '$' in expanded:
        raise ValueError('unresolved path variable')
    path = Path(expanded).expanduser()
    return path if path.is_absolute() else root / path


def _valence(path):
    """Read only the standard UPF header, never numbers in prose or cutoffs."""
    return _header_valence(_upf_text(path.read_bytes()))


def _upf_paths(qe, root):
    directory = _path(qe.pseudo_dir or os.environ.get('ESPRESSO_PSEUDO')
                      or Path.home() / 'espresso/pseudo', root)
    return {label: _path(name, directory) for label, name in species(qe.text, qe.ntyp)}


def _electron_count(qe, valences):
    counts = Counter(label for label, _ in qe.atoms)
    neutral = sum(count * valences[label] for label, count in counts.items())
    charge = _number(qe.get('system', 'tot_charge', 0))
    electrons = neutral - charge
    if not electrons.is_finite() or electrons <= 0:
        raise ValueError('UPF 价电子与 tot_charge 得到无效电子数')
    return electrons, neutral, charge


def _upf_text(payload):
    return without_comments(payload.decode('utf-8'))


def _header_valence(text):
    # Use the same header as PW and SOC, keeping decimal arithmetic for the menu.
    return _decimal_valence(parse_header(text))


def _decimal_valence(header):
    value = _number(header.get("z_valence"))
    if value <= 0:
        raise ValueError('UPF valence must be positive')
    return value


def _format(value):
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def describe_basis(config):
    """Return nonblocking Chinese guidance; do not mutate config or any file."""
    help_lines = list(_BASIS_HELP)
    source = config.get('source')
    if not source:
        return ['无法读取电子数：请先选择 QE SCF 输入及其赝势文件。', *help_lines]
    try:
        source = Path(source).expanduser()
        if config.get('mode') == 'existing' or source.suffix.lower() == '.win':
            return ['已有 Wannier 模型的轨道数以原 .win 为准；仅凭 .win 无法读取 QE 价电子数。', *help_lines]
        qe = parse_qe(source.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError, TypeError, InvalidOperation):
        return ['无法读取电子数：请检查所选 QE SCF 输入及 tot_charge 是否有效。', *help_lines]

    try:
        run_root = _path(config.get('run_root') or Path.cwd(), Path.cwd())
        paths = _upf_paths(qe, run_root)
        electrons, valence_sum, charge = _electron_count(
            qe, {label: _valence(path) for label, path in paths.items()})
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, InvalidOperation):
        return ['无法可靠读取电子数：请检查原运行目录下的 UPF 路径、z_valence 和 tot_charge；仍可手动设置能带。', *help_lines]

    lines = [f'价电子数：{_format(electrons)}（实际 UPF 价电子合计 {_format(valence_sum)}'
             f' − tot_charge {_format(charge)}）。']
    occupation = str(qe.get('system', 'occupations', 'fixed')).lower()
    if qe.spin_mode == 'collinear':
        system = qe.namelists['system']
        try:
            moment = total_moment(system)
            capacity = occupied_count(system, float(electrons))
        except (ValueError, OverflowError):
            lines.append('无法核对共线自旋的总磁矩或电子容量，请检查输入。')
        else:
            if moment is None:
                lines.append('共线自旋计算未约束总磁矩，不能由总电子数确定每个通道的带数。首轮按完全极化估算。')
            else:
                lines.append(f'共线自旋总磁矩 M={moment:g}，每通道的 nbnd 至少为 {capacity}（(N + |M|) / 2 向上取整）。仍需检查空带和展宽。')
    elif qe.spin_mode == 'spinor':
        lines.append('旋量计算：不能使用无自旋极化的双占据除以 2 规则；请依据实际能带和占据选择 nbnd。')
    elif occupation != 'fixed' or 'OCCUPATIONS' in qe.cards:
        lines.append('展宽、金属或自定义占据：总电子数不能确定实际占据带数，请检查 SCF 能带和占据。')
    elif electrons != electrons.to_integral_value():
        lines.append('分数电子数：不能据此确定完整双占据轨道数，请检查电荷与实际占据。')
    elif electrons % 2:
        lines.append('奇数电子数：不能构成完整双占据轨道，请检查自旋、电荷与实际占据。')
    else:
        lines.append(f'双占据轨道数参考：{_format(electrons / 2)}（价电子数 / 2）。'
                     '这只是当前无自旋极化、固定占据设置的容量下限，不代表所需空带或目标 Wannier 轨道数。')
    return [*lines, *help_lines]
