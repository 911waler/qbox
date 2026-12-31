"""Evidence required before using QE's insulating Berry-phase workflow."""
import math
import re

from .kpath import load_qe_snapshot
from .qe_energy import _NUMBER, _number


def require_insulator(record):
    evidence = record.get("occupations", {})
    if "gap_eV" not in evidence:
        reason = evidence.get("error", "缺少 SCF 占据记录")
        raise ValueError(f"Berry 相要求绝缘态。{reason}。请核对网格、展宽及自旋模型")
    return evidence


def check_direction(source, control, log, axis):
    """QE 7.5 bp_c_phase prints a reciprocal index and a direct unit vector."""
    gdir = "xyz".index(axis) + 1
    if (not control.get("lberry") or control.get("gdir") != gdir
            or control.get("nppstr", 0) < 2):
        raise ValueError(f"{source} 的 lberry、gdir 或 nppstr 无效")
    vector = load_qe_snapshot(source)[0][gdir - 1]
    length = math.hypot(*vector)
    if not math.isfinite(length) or length <= 0:
        raise ValueError("无效的晶向")
    text = log.read_text(errors="replace")
    indices = re.findall(r"calculation of phases done along the direction of vector\s+(\d+)", text, re.I)
    directions = re.findall(r"The polarization direction is:\s*\(([^)]+)\)", text, re.I)
    values = re.findall(rf"P\s*=\s*({_NUMBER})\s*\(mod\s+({_NUMBER})\s*\)\s*C/m\^2", text)
    if (indices != [str(gdir)] or len(directions) != 1 or len(values) != 1
            or "POLARIZATION CALCULATION" not in text):
        raise ValueError(f"{log} 的 Berry 相方向编号或 SI 极化输出不唯一或不匹配")
    xyz = [_number(v) for v in directions[0].split(",")]
    value, quantum = map(_number, values[0])
    if (len(xyz) != 3 or not all(map(math.isfinite, (*xyz, value, quantum))) or quantum <= 0
            or any(abs(x - a / length) > 5.1e-6 for x, a in zip(xyz, vector))):
        raise ValueError(f"{log} 的极化方向与实际晶胞不符，或极化值无效")
