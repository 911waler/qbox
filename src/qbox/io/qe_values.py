"""Common QE literals and position-preserving Fortran comment/string masks."""
import math
import re

NUMBER_PATTERN = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?'
NUMBER = re.compile(NUMBER_PATTERN)


def number(value, name='输入'):
    if isinstance(value, bool) or not NUMBER.fullmatch(str(value).strip()):
        raise ValueError(f'{name} 必须是有限数值，不能是表达式')
    result = float(str(value).replace('D', 'e').replace('d', 'e'))
    if not math.isfinite(result):
        raise ValueError(f'{name} 必须是有限数值')
    return result


def namelist_scalar(value, name, *, allow_bare=False):
    """Decode one namelist token. A bare F must never be a truthy string."""
    if not value:
        raise ValueError(f'{name} 缺少数值')
    if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
        return value[1:-1].replace(value[0] * 2, value[0])
    if value.lower() in ('.true.', 'true', '.t.', 't'):
        return True
    if value.lower() in ('.false.', 'false', '.f.', 'f'):
        return False
    if re.fullmatch(r'[+-]?\d+', value):
        return int(value)
    if NUMBER.fullmatch(value):
        return number(value, name)
    if allow_bare:
        return value
    raise ValueError(f'{name} 的值无效：{value}')


def nint(value):
    """Fortran NINT rounds exact ties away from zero."""
    magnitude = abs(value)
    whole = math.floor(magnitude)
    nearest = whole + int(magnitude - whole >= .5)
    return -nearest if value < 0 else nearest


def integer(value, name, minimum=1):
    if isinstance(value, bool) or not re.fullmatch(r'[+-]?\d+', str(value)):
        raise ValueError(f'{name} 必须是大于等于 {minimum} 的整数')
    result = int(value)
    if result < minimum:
        raise ValueError(f'{name} 必须是大于等于 {minimum} 的整数')
    return result


def mask(text, strings=True):
    """Preserve character positions while hiding comments and optionally strings."""
    chars, quote, index = list(text), None, 0
    while index < len(text):
        char = text[index]
        if quote:
            if strings and char != '\n':
                chars[index] = ' '
            if char == quote:
                if index + 1 < len(text) and text[index + 1] == quote:
                    index += 1
                    if strings:
                        chars[index] = ' '
                else:
                    quote = None
        elif char in "'\"":
            quote = char
            if strings:
                chars[index] = ' '
        elif char == '!':
            while index < len(text) and text[index] != '\n':
                chars[index] = ' '
                index += 1
            continue
        index += 1
    if quote:
        raise ValueError('QE 输入中引号未闭合')
    return ''.join(chars)


def plane_wave_cutoff(system, key):
    """PW set_cutoff defaults rho to 4*wfc only with an explicit positive wfc."""
    value = system.get(key)
    if key == "ecutrho" and value is None and system.get("ecutwfc", 0) > 0:
        return 4 * system["ecutwfc"]
    return value


def validate_pseudo_names(names):
    """QE 7.5 stores atom_pfile in CHARACTER(80), excluding pseudo_dir."""
    groups = {}
    for name in dict.fromkeys(names):
        if any(c in name for c in ("!", ",", "\n", "\t", " ")):
            raise ValueError(f"ATOMIC_SPECIES 的赝势文件名不能含分隔符或空白：{name}")
        groups.setdefault(name.encode("utf-8")[:80], []).append(name)
    long_names = [name for group in groups.values() for name in group if len(name.encode("utf-8")) > 80]
    if long_names:
        collisions = [" / ".join(group) for group in groups.values() if len(group) > 1]
        note = "。截短后重名：" + "、".join(collisions) if collisions else ""
        raise ValueError("QE 7.5 的 ATOMIC_SPECIES 赝势文件名最多 80 字节，请缩短文件名或使用短链接："
                         + "、".join(long_names) + note)


def species(text, count):
    """Compare species labels and UPFs, tolerating inline comments and mass formatting."""
    if not count:
        return []
    card = re.search(r"^\s*ATOMIC_SPECIES\b.*$", text, re.I | re.M)
    if not card:
        raise ValueError("缺少 ATOMIC_SPECIES")
    rows = []
    for line in text[card.end():].splitlines():
        fields = line.partition("!")[0].split()
        if not fields:
            continue
        if len(fields) != 3:
            break
        rows.append((fields[0], fields[2]))
        if len(rows) == count:
            validate_pseudo_names(name for _, name in rows)
            return rows
    raise ValueError("ATOMIC_SPECIES 行数与 ntyp 不符")
