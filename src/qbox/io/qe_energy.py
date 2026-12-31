"""Consistent reference energies and occupied/empty band edges from PW output."""
from pathlib import Path
import re
import math
import sys
from io import StringIO

from .ldos_identity import save_locations
from .qe_units import RY_TO_EV as RY_TO_EV  # public import for existing clients
from .qe_values import NUMBER_PATTERN as _NUMBER

_LEVEL = re.compile(
    r"(?P<fermi>the\s+Fermi\s+energy\s+is)\s*|"
    r"highest occupied(?P<pair>,\s*lowest unoccupied)? level\s*\(ev\)\s*:\s*", re.I)
_FINAL = re.compile(r"End of (?:self-consistent|band structure) calculation", re.I)
_BANDS = re.compile(r"(?:bands|band energies)\s*\(ev\)\s*:", re.I)


def _number(text):
    return float(text.lower().replace("d", "e"))


PW_FAILURE = re.compile(r"convergence\s+NOT\s+achieved|Error in routine|"
                        r"Calculation \(EXX\) stopped|Error in EXX restart", re.I)


def failed_pw(text, *, hybrid_scf=False):
    """A finished inner SCF does not mean the exchange loop converged."""
    if PW_FAILURE.search(text):
        return True
    hybrid_scf |= "cutoff for Fock operator" in text and "End of self-consistent calculation" in text
    if not hybrid_scf and "EXX: now go back" not in text:
        return False
    final = text.rsplit("End of self-consistent calculation", 1)[-1]
    return "EXX self-consistency reached" not in final.rsplit("EXX: now go back", 1)[-1]


def usable_logs(paths, prefix=None):
    """Yield only the last PWSCF job of each file, excluding known failures."""
    for raw in paths or ():
        path = Path(raw).expanduser()
        if not path.is_file():
            continue
        text = path.read_text(errors="replace")
        # A log may contain appended runs. Only its last PWSCF job is current.
        text = text.rsplit("Program PWSCF", 1)
        if len(text) > 1 and "JOB DONE." not in text[-1]:
            continue
        text = text[-1]
        if failed_pw(text):
            continue
        if "eigenvalues not converged" in text.lower():
            last_iteration = re.split(r"iteration\s+#", text, flags=re.I)[-1]
            if "eigenvalues not converged" in last_iteration.lower():
                continue
        if prefix and any(name != prefix for name, _ in save_locations(StringIO(text), path.parent)):
            continue
        yield path, text


def _level_fields(row, width):
    """PW writes adjacent Fw.4 values. A full-width positive field has no sign."""
    tokens = row.split()
    if all(re.fullmatch(_NUMBER, token) for token in tokens):
        return tokens
    fields = []
    for token in tokens:
        # Keep the first field's leading padding optional, since row is stripped.
        first = (len(token) - 1) % width + 1
        group = [token[:first]] + [token[i:i+width] for i in range(first, len(token), width)]
        if not all(re.fullmatch(r"[+-]?\d+\.\d{4}", value) for value in group):
            return []
        fields.extend(group)
    return fields


def multiple_fermi_levels(final):
    """QE 7.5 print_ks_energies.f90 formats 9041 and 9044, in either order."""
    return bool(re.search(r"\b(?:conduction\s+Fermi\s+energy|Fermi\s+energies|"
                          r"(?:up|down|dw)\s+Fermi\s+energy|Fermi\s+energy\s+(?:up|down|dw))\b",
                          final, re.I))


def _printed_levels(text, summary=None):
    """Parse the last electronic step only, including ambiguous or overflowing levels."""
    final = _FINAL.split(text)[-1]
    if multiple_fermi_levels(final):
        raise ValueError("存在多个费米能，不能自动指定共同零点。")
    last = None
    for match in _LEVEL.finditer(final):
        last = match
    if not last:
        return None, None, None
    count = 2 if last["pair"] else 1
    row = final[last.end():].partition("\n")[0].strip()
    values = _level_fields(row.lower().removesuffix("ev"), 10)
    if len(values) != count or not all(math.isfinite(_number(x)) for x in values):
        raise ValueError("PW 输出能级缺失、非有限或超出打印宽度。")
    if last["fermi"]:
        return values[0], "fermi", None
    if count == 1:
        return values[0], "HOMO", (_number(values[0]), None)
    valence, conduction = map(_number, values)
    if conduction <= valence:
        raise ValueError(f"最高占据态 {valence:g} eV 不低于最低空态 {conduction:g} eV。"
                         "可能存在带重叠或输出精度不足，不能自动确定带隙中心或带边。")
    # Low-verbosity PW may print only the pair. When occupations are present,
    # require the same separated manifolds including both spin channels.
    if re.search(r"occupation numbers", final, re.I):
        inferred = summary[1:] if summary else occupation_edges(text, strict=True)
        if not inferred or any(abs(x-y) > 1.01e-4 for x, y in zip(inferred, (valence, conduction))):
            raise ValueError("打印的占据/空态能级与逐 k 点占据不一致。")
    return f"{valence/2 + conduction/2:.8f}", "midgap", (valence, conduction)


def last_level(text, *, strict=False):
    """A contradictory pair must not be used to center the projection window."""
    try:
        value, kind, _ = _printed_levels(text)
        return value, kind
    except ValueError as exc:
        if strict:
            raise
        print(f" 能量参考不可用：{exc}", file=sys.stderr)
        return None, None


def reference(paths, prefix=None):
    """Do not silently replace contrary evidence with an older SCF level."""
    for path, text in usable_logs(paths, prefix):
        try:
            level, kind, _ = _printed_levels(text)
        except ValueError as exc:
            print(f" 无法从 {path} 自动归零：{exc}", file=sys.stderr)
            break
        if level is not None:
            return _number(level), path, kind
    return None, None, None


def _rows(text):
    values = []
    for line in text.lstrip().splitlines():
        fields = _level_fields(line, 9)
        if not fields:
            break
        values.extend(map(_number, fields))
    return values


def occupied_rank(occupations, threshold=0.5, *, tolerance):
    """Count a filled prefix only. PW logs and QEXSD have different precision."""
    rank = sum(x > threshold for x in occupations)
    if any(not math.isfinite(x) or abs(x - (i < rank)) > tolerance
           for i, x in enumerate(occupations)):
        raise ValueError("存在部分占据或非连续占据，无法可靠确定带边。")
    return rank


def _occupation_summary(text, threshold):
    """Read paired bands and occupations once, allowing different LSDA ranks."""
    if not 0 < threshold < 1:
        raise ValueError("QE 占据阈值必须在 0 和 1 之间。")
    final = _FINAL.split(text)[-1]
    if not re.search(r"occupation numbers", final, re.I):
        return None
    spins = re.split(r"-+\s*SPIN DOWN\s*-+", final, flags=re.I)
    if len(spins) > 2 or (len(spins) == 1 and re.search(r"-+\s*SPIN UP\s*-+", final, re.I)):
        raise ValueError("SPIN UP/DOWN 占据表不完整。")
    nk = re.search(r"number of k points\s*=\s*(\d+)", text, re.I)
    nb = re.search(r"number of Kohn-Sham states\s*=\s*(\d+)", text, re.I)
    vbm, cbm = -math.inf, math.inf
    ranks, sizes = [], []
    for spin in spins:
        chunks = _BANDS.split(spin)[1:]
        if not chunks or (nk and len(chunks) != int(nk[1])):
            raise ValueError("逐 k 点能带与占据表不完整。")
        sizes.append(len(chunks))
        rank = None
        for chunk in chunks:
            pair = re.split(r"occupation numbers\s*", chunk, maxsplit=1, flags=re.I)
            if len(pair) != 2:
                raise ValueError("缺少对应的占据数。")
            energies, occ = map(_rows, pair)
            if (not energies or len(occ) != len(energies) or (nb and len(occ) != int(nb[1]))
                    or not all(map(math.isfinite, energies))):
                raise ValueError("本征值或占据表长度不符，或存在非有限值。")
            filled = occupied_rank(occ, threshold, tolerance=1e-5)
            if rank is not None and rank != filled:
                raise ValueError("同一自旋通道不同 k 点的满带数不同，无法自动确定带边。")
            rank = filled
            if rank:
                vbm = max(vbm, max(energies[:rank]))
            if rank < len(energies):
                cbm = min(cbm, min(energies[rank:]))
        ranks.append(rank)
    if sizes[0] != sizes[-1] or vbm >= cbm:
        raise ValueError("自旋采样不一致或能带重叠，无法自动确定带边。")
    return ranks, vbm, cbm


def occupation_edges(text, threshold=0.5, *, strict=False):
    try:
        summary = _occupation_summary(text, threshold)
    except ValueError:
        if strict:
            raise
        return None
    if summary and all(map(math.isfinite, summary[1:])):
        return summary[1:]
    return None


def filled_band_count(scf_input, scf_log, band_input, band_log, *, allow_spinors=False, scf_evidence=None):
    """Verify a fully occupied rank on the SCF mesh before using a path."""
    from .band_count import unpaired_spinor
    from .execution import require_scalar
    from .wannier_inputs import parse_namelists

    rank = None
    for source, log in ((scf_input, scf_log), (band_input, band_log)):
        system = parse_namelists(source.read_text())["system"]
        spinor = allow_spinors and (system.get("noncolin") or system.get("nspin") == 4)
        if not spinor:
            require_scalar(system)
        capacity = 1 if spinor else 2
        record = next(usable_logs([log]), None)
        if not record or "JOB DONE" not in record[1]:
            raise ValueError(f"缺少完整的 {log}。")
        text = record[1]
        if not spinor and re.search(r"with spin-orbit|non[- ]?collinear (calculation|magnetism)|SPIN (UP|DOWN)|total magnetization\s*=", text, re.I):
            raise ValueError(f"{log} 含自旋或旋量态，无法按标量电子数确定带边。")
        match = re.search(rf"number of electrons\s*=\s*({_NUMBER})", text, re.I)
        count = _number(match.group(1)) if match else 0
        charge = float(system.get("tot_charge", 0))
        if not math.isfinite(count) or count <= 0 or abs(count - round(count/capacity)*capacity) > 1e-7 or (
                not math.isfinite(charge) or abs(charge - round(charge)) > 1e-7):
            required = "正整数" if spinor else "正偶数"
            raise ValueError(f"{log} 未确认{required}电子（读取值 {count:g}），可能存在部分占据，停止自动带边分析。")
        if unpaired_spinor(system, count):
            raise ValueError("非磁性奇电子旋量体系无法确认成对满带。")
        if rank and count != capacity*rank:
            raise ValueError("SCF 与能带计算电子数不一致。")
        rank = round(count/capacity)
        fixed = str(system.get("occupations", "fixed")).lower() == "fixed"
        if log == scf_log and scf_evidence is not None:
            if (scf_evidence.get("ranks") != [rank] or
                    not ("gap_eV" in scf_evidence or fixed and scf_evidence.get("occupied_only"))):
                reason = scf_evidence.get("error", "缺少与电子数匹配的 SCF 占据证据")
                raise ValueError(f"SCF XML 无法确认完整填充。{reason}")
            # The XML proves the rank. The rounded PW log can close a narrow gap.
            continue
        if not fixed and log == scf_log:
            raise ValueError("非固定占据的旧记录只有舍入日志，需重算 SCF 和能带以核实 XML 占据。")
        summary = _occupation_summary(text, .5)
        if log == scf_log:
            _printed_levels(text, summary)
        if summary is None:
            if fixed or log == band_log:
                continue
            raise ValueError(f"{log} 无完整的逐 k 点占据表，请提供 verbosity='high' 的 SCF 输出。")
        if summary[0] != [rank] or not re.search(r"number of k points\s*=\s*\d+", text, re.I):
            raise ValueError(f"{log} 的占据带数与电子数不符或缺少 k 点总数。")
        if not fixed and not math.isfinite(summary[2]):
            raise ValueError("无法从 SCF 逐 k 点占据确认分离的占据带和空带。")
    return rank


def read_edges(paths, threshold=0.5, prefix=None):
    for path, text in usable_logs(paths, prefix):
        _, _, printed = _printed_levels(text)
        if printed and printed[1] is not None:
            return *printed, path
        inferred = occupation_edges(text, threshold, strict=True)
        if inferred:
            return *inferred, path
        if printed:
            return *printed, path
    return None, None, None


if __name__ == "__main__":
    energy, _, _ = reference(("nscf.out", "scf.out"), sys.argv[1] if len(sys.argv) > 1 else None)
    if energy is None:
        sys.exit(1)
    print(f"{energy:.10f}".rstrip("0").rstrip("."))
