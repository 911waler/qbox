"""Validate explicit angstrom NEB endpoints and render without writing files."""
import argparse
import math
from pathlib import Path
import re
import sys

from .wannier_inputs import _masked, parse_qe

_NUMBER = re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?')
_POSITION = re.compile(r'^\s*ATOMIC_POSITIONS\b(.*)$', re.I)


def _endpoint(text, labels, name):
    lines = text.splitlines()
    headers = [(index, _POSITION.match(line)) for index, line in enumerate(lines)
               if _POSITION.match(line)]
    if not headers:
        raise ValueError(f'{name}: missing ATOMIC_POSITIONS')
    index, match = headers[-1]
    unit = match.group(1).split('!', 1)[0].strip().strip('(){}').strip().lower()
    if unit != 'angstrom':
        raise ValueError(f'{name}: ATOMIC_POSITIONS must explicitly use angstrom, found {unit!r}')
    end = next((i for i in range(index + 1, len(lines))
                if lines[i].strip().lower() == 'end final coordinates'), None)
    if end is None:
        raise ValueError(f'{name}: last ATOMIC_POSITIONS block is incomplete (missing End final coordinates)')
    rows = [line.split('!', 1)[0].strip() for line in lines[index + 1:end]]
    rows = [line for line in rows if line]
    if len(rows) != len(labels):
        raise ValueError(f'{name}: expected nat={len(labels)} endpoint atoms, found {len(rows)}')
    result = []
    for index, (row, label) in enumerate(zip(rows, labels), 1):
        tokens = row.split()
        if len(tokens) not in (4, 7):
            raise ValueError(f'{name}: atom {index} needs a species and three coordinates (optional 0/1 flags)')
        if tokens[0] != label:
            raise ValueError(f'{name}: atom {index} species {tokens[0]!r} differs from template {label!r}')
        for value in tokens[1:4]:
            if not _NUMBER.fullmatch(value) or not math.isfinite(float(value.replace('D', 'e').replace('d', 'e'))):
                raise ValueError(f'{name}: atom {index} has an invalid or nonfinite coordinate {value!r}')
        if len(tokens) == 7 and any(value not in ('0', '1') for value in tokens[4:]):
            raise ValueError(f'{name}: atom {index} has invalid position flags')
        result.append(' '.join(tokens))
    return '\n'.join(result) + '\n'


def _engine_text(template):
    # The preserving parser handles compact namelists, comments and quoted paths.
    qe = parse_qe(template)
    if type(qe.get('system', 'ibrav')) is not int or qe.get('system', 'ibrav') != 0:
        raise ValueError('NEB template requires explicit ibrav=0')
    for card in ('CELL_PARAMETERS', 'ATOMIC_POSITIONS'):
        if qe.cards[card][2] != 'angstrom':
            raise ValueError(f'NEB template {card} must explicitly use angstrom')
    labels = [label for label, _ in qe.atoms]
    text = qe.rewrite({'control': {'calculation': 'scf'}})
    qe = parse_qe(text)
    mask = _masked(text)
    edits = [(*qe.cards['ATOMIC_POSITIONS'][:2], '')]
    for name in ('ions', 'cell'):
        if name in qe._sections:
            section = qe._sections[name]
            edits.append((section.start, section.end, ''))
    control = qe._sections['control']
    for key in ('nstep', 'etot_conv_thr', 'forc_conv_thr'):
        if key not in control.spans:
            continue
        value_start, end = control.spans[key]
        assignment = re.search(r'\b' + key + r'\s*=\s*$', mask[control.start:value_start], re.I)
        if assignment is None:
            raise ValueError(f'cannot locate template control.{key}')
        start = control.start + assignment.start()
        comma = re.match(r'[ \t]*,', text[end:])
        if comma:
            end += comma.end()
        # Remove only assignment tokens; retain intervening comments verbatim.
        equals = mask.index('=', start, value_start)
        edits.extend(((start, start + len(key), ''), (equals, equals + 1, ''),
                      (value_start, end, '')))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text.rstrip() + '\n', labels


def render_neb(template, initial, final):
    """Return complete NEB text only after every template/endpoint check passes."""
    engine, labels = _engine_text(template)
    first = _endpoint(initial, labels, 'initial endpoint')
    last = _endpoint(final, labels, 'final endpoint')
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
""" + engine + 'BEGIN_POSITIONS\nFIRST_IMAGE\nATOMIC_POSITIONS angstrom\n' + first + \
        'LAST_IMAGE\nATOMIC_POSITIONS angstrom\n' + last + \
        'END_POSITIONS\nEND_ENGINE_INPUT\nEND\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('template', type=Path)
    parser.add_argument('initial', type=Path)
    parser.add_argument('final', type=Path)
    args = parser.parse_args(argv)
    try:
        output = render_neb(*(path.read_text(encoding='utf-8') for path in
                              (args.template, args.initial, args.final)))
    except (OSError, UnicodeError, ValueError) as exc:
        print(f'错误：NEB 输入校验失败，未替换原文件：{exc}', file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
