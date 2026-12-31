"""Preflight QE 7.5 HUBBARD cards, including qbox's editable U/V templates."""
import re

from .phonon_inputs import _parse
from .qe_values import integer as _integer, number as _number


def _manifold(field, species):
    label, *shells = field.split('-')
    if label not in species or not 1 <= len(label) <= 4:
        raise ValueError(f'HUBBARD 物种 {label} 与 ATOMIC_SPECIES 不符')
    if not 1 <= len(shells) <= 2:
        raise ValueError(f'HUBBARD 需要形如 Fe-3d 的轨道标记，收到 {field}')
    for shell in shells:
        if (not re.fullmatch(r'[1-9][spdfSPDF]', shell)
                or int(shell[0]) <= 'spdf'.index(shell[1].lower())):
            raise ValueError(f'HUBBARD 轨道无效：{field}')
    return label, 'spdf'.index(shells[0][1].lower())


def validate_hubbard(text):
    """Check the PW text before launch. UPF projector availability is left to QE."""
    # Even a removed/commented header must not leave active template rows.
    if re.search(r'^[ \t]*(?:U|V|element)[ \t]+(?=[a-z<])[^!#\n]*(?:[<>]|'
                 r'\b(?:element\d*|[uv]_value)\b)', text, re.M | re.I):
        raise ValueError('HUBBARD 模板未完成，请填写实际物种、轨道、位点和 U/V 参数（eV）后再执行')
    if not re.search(r'^\s*HUBBARD\b', text, re.M | re.I):
        return
    model, cards = _parse(re.sub(r'^#.*$', '', text, flags=re.M))
    projector, rows = cards.get('HUBBARD', ('', []))
    if projector not in ('atomic', 'ortho-atomic', 'norm-atomic', 'wf', 'pseudo'):
        raise ValueError('请在 HUBBARD 中指定有效投影方式，如 {ortho-atomic}')
    if not rows:
        raise ValueError('HUBBARD 卡中没有有效参数')
    system = model.get('system', {})
    names = list(cards)
    if 'ATOMIC_SPECIES' not in cards or names.index('ATOMIC_SPECIES') > names.index('HUBBARD'):
        raise ValueError('ATOMIC_SPECIES 必须位于 HUBBARD 之前')
    species = [row.split()[0] for row in cards['ATOMIC_SPECIES'][1]]
    if len(set(species)) != len(species) or len(species) != _integer(system.get('ntyp'), 'ntyp'):
        raise ValueError('HUBBARD 的物种列表重复或与 ntyp 不符')
    sites = [row.split()[0] for row in cards.get('ATOMIC_POSITIONS', ('', []))[1]]
    spin_factor = 2 if system.get('noncolin') or system.get('nspin', 1) != 1 else 1
    for row in rows:
        kind, *fields = row.split()
        kind = kind.upper()
        if kind == 'V':
            if len(fields) != 5:
                raise ValueError('HUBBARD V 需要两组物种和轨道、两个位点编号及一个能量值')
            if len(sites) != _integer(system.get('nat'), 'nat') or names.index('ATOMIC_POSITIONS') > names.index('HUBBARD'):
                raise ValueError('HUBBARD V 前需要完整的 ATOMIC_POSITIONS 位点表')
            # Modules/read_cards.f90 maps the central cell first, followed by
            # the 26 images in the default (2*sc_size+1)^3 supercell.
            for orbital, index, cells in zip(fields[:2], fields[2:4], (1, 27)):
                label, _ = _manifold(orbital, species)
                site = _integer(index, 'HUBBARD V 位点')
                if len(index) > 8 or site > cells*len(sites) or sites[(site-1) % len(sites)] != label:
                    raise ValueError(f'HUBBARD V 位点 {index} 越界或与物种 {label} 不符')
            value = fields[4]
        else:
            if (kind not in ('U', 'J0', 'J', 'B', 'E2', 'E3', 'ALPHA') or len(fields) < 2
                    or (len(fields) > 2 and kind not in ('U', 'ALPHA'))):
                raise ValueError(f'HUBBARD 参数类型或列数有误：{row}')
            orbital, value, *indices = fields
            _, angular = _manifold(orbital, species)
            if (kind == 'B' and angular != 2) or (kind in ('E2', 'E3') and angular != 3):
                raise ValueError(f'HUBBARD {kind} 与轨道 {orbital} 不相容')
            if any(_integer(i, 'HUBBARD 轨道编号') > spin_factor*(2*angular+1) for i in indices):
                raise ValueError(f'HUBBARD {orbital} 的轨道编号越界')
        # hu_val in QE 7.5 is CHARACTER(LEN=20). Longer values are truncated.
        if len(value) > 20:
            raise ValueError('HUBBARD 参数超过 QE 可读取的 20 个字符，请缩短数值写法')
        _number(value, f'HUBBARD {kind} (eV)')
