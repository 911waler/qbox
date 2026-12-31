"""Separate SCF-final and electronic energy histories of the last PW job."""
from decimal import Decimal, DecimalException
from pathlib import Path
import math
import re
import sys

from .qe_energy import RY_TO_EV

_RY_TO_EV = Decimal(str(RY_TO_EV))

_START = re.compile(r"^\s*Program\s+PWSCF\b", re.I)
_ENERGY = re.compile(r"^\s*(!{0,2})\s*total\s+energy\s*=\s*"
                     r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[dDeE][+-]?\d+)?)\s+Ry\s*$", re.I)
_CYCLE = re.compile(r"^\s*(?:Self-consistent Calculation\b|iteration\s*#\s*1\b)", re.I)


def histories(lines):
    finals, electronic = [], []
    jobs = 0
    invalid = None
    closed = hybrid = False
    for n, line in enumerate(lines, 1):
        if _START.match(line):
            jobs += 1
            finals, electronic, invalid, closed, hybrid = [], [], None, False, False
            continue
        if not hybrid and ("EXX: now go back" in line or "cutoff for Fock operator" in line):
            finals, hybrid = [], True
            continue
        if _CYCLE.match(line):
            electronic, closed = [], False
            continue
        if not re.match(r"^\s*!{0,2}\s*total\s+energy\b", line, re.I):
            continue
        match = _ENERGY.match(line)
        if not match:
            invalid = n
            continue
        value = Decimal(match[2].lower().replace("d", "e"))
        if match[1] == "!!":
            # PW electrons.f90: the corrected total is not an inner iteration.
            if not hybrid:
                finals, hybrid = [], True
            finals.append(value)
            continue
        if closed and hybrid and not match[1]:
            # Unconverged outer totals are unmarked, after the inner final.
            continue
        if closed:
            electronic = []
        closed = bool(match[1])
        if closed and not hybrid:
            finals.append(value)
        # A final energy also terminates the last electronic iteration.
        if not closed or electronic:
            electronic.append(value)
    if invalid is not None:
        raise ValueError(f"第 {invalid} 行总能量或单位无效")
    if jobs > 1:
        print(f" 检测到 {jobs} 个 PWSCF 作业，仅显示最后一个，单独计算能量变化。")
    if max(len(finals), len(electronic)) < 2:
        raise ValueError("最后一个作业中没有同一层次的两条能量记录")
    return finals, electronic, closed


def write_history(path, finals, electronic, closed, tail=False):
    with Path(path).open("w") as stream:
        for label, series in (("SCF final energies", finals),
                              ("Latest electronic cycle" + ("" if closed else " (in progress or incomplete)"),
                               electronic)):
            if not series:
                continue
            if electronic:
                print("#", label, file=stream)
            start = max(0, len(series)-5) if tail else 0
            for index in range(start, len(series)):
                delta = (series[index]-series[0]) * _RY_TO_EV
                if not math.isfinite(float(delta)):
                    raise ValueError("能量变化超出数值范围")
                print(index+1, format(float(delta), ".12g"), sep="\t", file=stream)


def main(argv=None):
    source, all_path, last_path = sys.argv[1:] if argv is None else argv
    try:
        with Path(source).open(errors="replace") as stream:
            data = histories(stream)
        write_history(all_path, *data)
        write_history(last_path, *data, tail=True)
    except (ValueError, OSError, DecimalException) as exc:
        raise SystemExit(f"收敛数据读取失败：{exc}") from exc


if __name__ == "__main__":
    main()
