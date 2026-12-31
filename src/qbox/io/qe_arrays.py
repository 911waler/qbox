"""Expand PW namelist arrays while keeping their original token positions."""
from itertools import islice, product
import math
import re

from .qe_values import integer, namelist_scalar, number


# QE 7.5 Modules/input_parameters.f90, Modules/parameters.f90 and
# upflib/upf_params.f90. The leading dimension varies fastest in Fortran.
_NSX, _LQMAX, _NATX = 10, 9, 50
_LOGICAL = ('reserv', 'reserv_back')
_SYSTEM = {
    **dict.fromkeys(_LOGICAL, (_NSX,)),
    **dict.fromkeys(('starting_charge', 'starting_magnetization', 'angle1', 'angle2',
                     'london_c6', 'london_rvdw', 'hubbard_u', 'hubbard_u_back', 'hubbard_j0',
                     'hubbard_alpha', 'hubbard_alpha_back', 'hubbard_beta'), (_NSX,)),
    'celldm': (6,), 'b_field': (3,), 'fixed_magnetization': (3,),
    'starting_ns_eigenvalue': (_LQMAX, 2, _NSX),
    'hubbard_occ': (_NSX, 3), 'hubbard_j': (3, _NSX),
    'hubbard_v': (_NATX, 27 * _NATX, 4),
    'a_pen': (10, 2), 'alpha_pen': (10,), 'sigma_pen': (10,),
}
MAX_BOXES = 999  # QE 7.5 PP/src/projwfc.f90: N_MAX_BOXES
_ARRAYS = {
    'system': _SYSTEM,
    'electrons': {'efield_cart': (3,)},
    'projwfc': {'irmin': (3, MAX_BOXES), 'irmax': (3, MAX_BOXES)},
}
_ASSIGNMENT = re.compile(r'\b([A-Za-z][A-Za-z0-9_]*(?:\s*\([^()]*\))?)\s*=')


def _axis(selector, size, key):
    """Return the inclusive Fortran section or a single subscript."""
    if ':' not in selector:
        start = stop = integer(selector, key)
        step = 1
    else:
        fields = selector.split(':')
        if len(fields) > 3 or (len(fields) == 3 and not re.fullmatch(r'[+-]?\d+', fields[2])):
            raise ValueError(f'{key} 数组切片无效，请逐项指定下标')
        start = integer(fields[0] or 1, key)
        stop = integer(fields[1] or size, key)
        step = int(fields[2]) if len(fields) == 3 else 1
    if max(start, stop) > size or step == 0 or (stop - start) * step < 0:
        raise ValueError(f'{key} 数组下标或范围与 QE 7.5 不符，请核对编译参数及输入')
    return range(start, stop + (1 if step > 0 else -1), step)


def _indices(key, shape):
    selectors = key.split('(', 1)[1][:-1].split(',') if '(' in key else [':'] * len(shape)
    if len(selectors) != len(shape):
        raise ValueError(f'{key} 需要 {len(shape)} 维数组下标')
    axes = [_axis(s, n, key) for s, n in zip(selectors, shape)]
    if any(':' in s for s in selectors):
        return product(*reversed(axes))
    # A list starting at an explicit element continues in storage order.
    offset = 0
    for axis, size in reversed(list(zip(axes, shape))):
        offset = offset * size + axis.start - 1
    full = product(*(range(1, n + 1) for n in reversed(shape)))
    return islice(full, offset, None)


def _element(name, index):
    return name + '(' + ','.join(map(str, reversed(index))) + ')'


def scalar_key(section, key):
    """Canonical target for a scalar lookup or edit, including a bare array."""
    name = key.partition('(')[0]
    shape = _ARRAYS.get(section, {}).get(name)
    return _element(name, next(_indices(key, shape))) if shape else key


def _array_values(name, key, shape, clean, start, end):
    """Yield canonical keys, spans and values for one array assignment.

    Commas can introduce null entries, which leave the QE defaults unchanged.
    Each copy of a repeated value retains a reference to the same source token.
    """
    indices = _indices(key, shape)
    assigned = False
    after_comma = True
    for token in re.finditer(r'[^,\s]+|,', clean[start:end]):
        raw = token[0]
        if raw == ',' and not after_comma:
            after_comma = True
            continue
        after_comma = raw == ','
        count, mark, value = raw.partition('*')
        repeats = integer(count, key) if mark else 1
        if repeats > math.prod(shape):
            raise ValueError(f'{key} 的重复次数超过 QE 7.5 数组容量')
        if not mark:
            value = '' if after_comma else raw
        # Keep integer literals as integers, as in the original scalar
        # decoders. Existing structure records include celldm(1) in JSON.
        parsed = None
        if value and name in _LOGICAL:
            parsed = namelist_scalar(value, key)
            if type(parsed) is not bool:
                raise ValueError(f'{key} 需要逻辑值')
        elif value:
            parsed = int(value) if re.fullmatch(r'[+-]?\d+', value) else number(value, key)
        for _ in range(repeats):
            index = next(indices, None)
            if index is None:
                raise ValueError(f'{key} 的值多于可用下标，请核对数组范围')
            if parsed is not None:
                assigned = True
                yield _element(name, index), start + token.start(), start + token.end(), parsed
    if not assigned:
        raise ValueError(f'{key} 缺少可核对的数组值，请逐项指定下标和数值')


def assignments(section, masked, clean, body, close, *, spans=None):
    """Expand known arrays. Optionally bind each key to its whole assignment."""
    matches = list(_ASSIGNMENT.finditer(masked, body, close))
    for i, match in enumerate(matches):
        key = re.sub(r'\s+', '', match[1]).lower()
        end = matches[i + 1].start() if i + 1 < len(matches) else close
        name = key.partition('(')[0]
        shape = _ARRAYS.get(section, {}).get(name)
        entries = (_array_values(name, key, shape, clean, match.end(), end) if shape
                   else [(key, match.end(), end, None)])
        if spans is not None:
            # Exclude the separator and any trailing comment. All members of
            # a list share this span, even if it crosses a line boundary.
            raw = clean[match.start():end].rstrip().removesuffix(',').rstrip()
            span = match.start(), match.start() + len(raw)
        for entry in entries:
            if spans is not None:
                spans[entry[0]] = span
            yield entry
