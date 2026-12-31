"""Strict readers for whitespace and native fixed-width MATDYN output.

Native mode rows use 6F10.4; gnuplot rows use F10.6,3X,999F10.4.
Keep the original column offsets until a complete whitespace parse succeeds.
Never recover numbers by searching for numeric substrings in a damaged row.
"""
from __future__ import annotations

import re

import numpy as np

from .qe_values import number


GP_BRANCHES = 999
_COUNTS = re.compile(r'\b(nbnd|nks)\s*=\s*([0-9]+|\*{4})', re.I)


def _values(fields):
    values = [number(field, 'MATDYN 数据') for field in fields]
    if not values:
        raise ValueError('MATDYN 数据行为空。')
    return values


def _fixed_fields(line, *, maximum=None):
    if not line or len(line) % 10 or (maximum is not None and len(line) > 10 * maximum):
        raise ValueError('MATDYN 定宽数值行必须由完整的 10 列字段组成。')
    return _values(line[offset:offset + 10] for offset in range(0, len(line), 10))


def _row(line, kind):
    try:
        return _values(line.split())
    except ValueError:
        # These are the documented Fortran layouts, not a heuristic based on
        # minus signs: adjacent positive values and exponent signs work too.
        if kind == 'gp':
            if len(line) <= 13 or line[10:13] != '   ':
                raise ValueError('MATDYN freq.gp 定宽行需要 F10.6,3X,999F10.4 格式。') from None
            return _values([line[:10]]) + _fixed_fields(line[13:], maximum=GP_BRANCHES)
        if kind == 'point':
            if len(line) != 50 or line[:10] != ' ' * 10:
                raise ValueError('MATDYN q 坐标行需要三个坐标及可选权重。') from None
            return _fixed_fields(line[10:], maximum=4)
        return _fixed_fields(line, maximum=6)


def _frequency_header(text):
    header = re.match(r'\s*&plot\b(.*?)/', text, re.S | re.I)
    if header is None:
        raise ValueError('频率文件缺少 &plot nbnd=..., nks=... / 头部。')
    fields = _COUNTS.findall(header[1])
    counts = {key.lower(): value for key, value in fields}
    if len(fields) != 2 or set(counts) != {'nbnd', 'nks'} or _COUNTS.sub('', header[1]).strip(' ,\r\n\t'):
        raise ValueError('频率文件头部必须恰好声明 nbnd 和 nks。')
    return header.end(), counts


def uses_wrapped_gp(freq_file, gp_file):
    """Check both files before substituting a native table for wrapped GP."""
    try:
        with freq_file.open(encoding='utf-8-sig') as stream:
            _, counts = _frequency_header(stream.readline())
    except (OSError, ValueError):
        return False
    if counts['nbnd'] != '****' and int(counts['nbnd']) <= GP_BRANCHES:
        return False
    with gp_file.open(encoding='utf-8-sig') as stream:
        first = stream.readline().rstrip()
    return len(_row(first, 'gp')) == GP_BRANCHES + 1


def read_frequencies(text, *, metadata=None):
    """Return q coordinates (nks, 3) and modes (nks, nbnd)."""
    text = text.lstrip('\ufeff')
    offset, counts = _frequency_header(text)
    # I4 overflow affects the counts only. Do not infer 3N from wrapped
    # records or guess nq from an output that may be truncated.
    if '****' in counts.values():
        path = metadata if isinstance(metadata, dict) else {}
        nat, points = path.get('nat'), path.get('qpoints_matdyn', path.get('qpoints'))
        for key, expected in (('nbnd', 3 * nat if type(nat) is int else 0),
                              ('nks', len(points) if isinstance(points, list) else 0)):
            if counts[key] == '****':
                if expected <= 9999:
                    raise ValueError(f'MATDYN 的 {key}=**** 超过 I4 上限 9999，需要配套 .path.json 恢复计数。')
                counts[key] = expected
    branches, count = int(counts['nbnd']), int(counts['nks'])
    if branches < 1 or count < 1:
        raise ValueError('频率文件 nbnd 和 nks 必须为正整数。')
    lines = [line for line in text[offset:].splitlines() if line.strip()]
    cursor, points, modes = 0, [], []
    for index in range(count):
        if cursor >= len(lines):
            raise ValueError(f'频率文件不足 {count} 个 q 点，缺少第 {index + 1} 点。')
        point = _row(lines[cursor], 'point')
        cursor += 1
        if len(point) not in (3, 4):
            raise ValueError(f'第 {index + 1} 个 q 点需要三个坐标及可选的权重。')
        values = []
        while len(values) < branches and cursor < len(lines):
            values.extend(_row(lines[cursor], 'modes'))
            cursor += 1
        if len(values) != branches:
            raise ValueError(f'第 {index + 1} 个 q 点的频率数与 nbnd={branches} 不符。')
        points.append(point[:3])
        modes.append(values)
    if cursor != len(lines):
        raise ValueError('频率文件含超出 nks/nbnd 声明的数据。')
    return np.asarray(points), np.asarray(modes)


def read_gnuplot(text, *, expected_points=None, expected_branches=None):
    """Return distances, modes and explicit blank-line breaks, without plotting."""
    rows, breaks, pending_break = [], set(), False
    width = expected_branches + 1 if expected_branches is not None else None
    partial = []
    for number, line in enumerate(text.lstrip('\ufeff').splitlines(), 1):
        if not line.strip():
            if partial:
                raise ValueError('MATDYN freq.gp 的同一 q 点续行中不能插入分段。')
            pending_break = bool(rows)
            continue
        body = re.split(r'[#!]', line, maxsplit=1)[0]
        if not body.strip():
            continue
        # Do not strip the leading spaces: they are part of the fixed layout.
        # Trailing whitespace outside the record is harmless for both formats.
        values = _row(body.rstrip(), 'gp')
        # Format reversion repeats F10.6,3X,999F10.4. Only the very first
        # value is a distance. Join full records only with an external 3N.
        if expected_branches is not None and len(values) == GP_BRANCHES + 1 and len(partial) + len(values) < width:
            partial.extend(values)
            continue
        if partial:
            values = partial + values
            partial = []
        if len(values) < 4 or (len(values) - 1) % 3:
            raise ValueError(f'MATDYN freq.gp 第 {number} 行需要距离列和 3N 个频率列。')
        if width is not None and len(values) != width:
            raise ValueError(f'MATDYN freq.gp 第 {number} 行频率分支数不匹配。')
        if pending_break:
            breaks.add(len(rows))
        pending_break = False
        width = len(values)
        rows.append(values)
    if partial or not rows or (expected_points is not None and len(rows) != expected_points):
        raise ValueError('MATDYN freq.gp 点数不匹配或没有数值数据。')
    data = np.asarray(rows, dtype=float)
    return data[:, 0], data[:, 1:], breaks
