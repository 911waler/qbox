"""Read valences and recommended kinetic-energy cutoffs for selected UPFs."""
from itertools import chain
import math
from pathlib import Path
import re
import sys

from .qe_values import integer, number
from .upf_header import parse_header, read_header, without_comments


def read_valence(path):
    value = number(read_header(path).get("z_valence"), f"{path} 的赝势价电子数")
    if value <= 0:
        raise ValueError(f"无效赝势价电子数 {path}")
    return value


def read_cutoffs(path):
    """Prefer PP_HEADER. Some UPFs only suggest one cutoff in the PP_INFO text."""
    text = without_comments(Path(path).read_text(errors="replace"))
    header = parse_header(text)
    cutoffs = {}
    for key, description in (("wfc_cutoff", r"wavefunctions?"), ("rho_cutoff", r"charge\s+density")):
        # Only number() translates Fortran D exponents. Keep the field names intact.
        pattern = rf"\bcutoff\s+(?:for\s+)?{description}\b\s*[:=]?\s*([^\s<]+)"
        suggestions = (match[1] for match in re.finditer(pattern, text, re.I))
        for raw in chain((header.get(key),), suggestions):
            if raw is None:
                continue
            try:
                value = number(raw, key)
            except ValueError:
                continue
            if value > 0:
                cutoffs[key] = value
                break
    return cutoffs


def cutoff_hints(paths):
    """Per-column maxima of the reported hints, independent of qbox defaults."""
    hints = [read_cutoffs(path) for path in dict.fromkeys(paths)]
    return tuple(max((row.get(key, 0) for row in hints), default=0)
                 for key in ("wfc_cutoff", "rho_cutoff"))


def _defaults(hints, fallback_wfc, fallback_rho, soc=0):
    """Round up by 5 and 50 Ry, retaining qbox's 10× floor outside the SOC table."""
    if soc:
        return soc, 4 * soc
    wfc, rho = hints
    wfc = wfc or fallback_wfc
    wfc = 5 * math.ceil(wfc / 5)
    rho = 50 * math.ceil(rho / 50) if rho else max(450, math.ceil(fallback_rho))
    return wfc, max(10 * wfc, rho)


def default_cutoffs(paths, fallback_wfc, fallback_rho):
    return _defaults(cutoff_hints(paths), fallback_wfc, fallback_rho)


def positive_cutoff(raw):
    value = number(raw, "截断能")
    if value <= 0 or not str(raw).isascii():
        raise ValueError("截断能必须为有限正数（Ry）")
    return value


def cutoff_report(defaults, hints, overrides, soc=0):
    """Match PW/src/input.f90 set_cutoff. Never rescale a user's selection."""
    wfc, rho = [positive_cutoff(raw or default) for raw, default in zip(overrides, defaults)]
    dual = rho / wfc
    suggestions = "/".join(f"{v:g}" if v else "未给出" for v in hints)
    message = (f"ecutwfc={wfc:.12g}，ecutrho={rho:.12g} Ry，ρ/wfc={dual:.8g}。"
               f"UPF 建议 {suggestions} Ry")
    if soc:
        message += f"，SOC 表建议 ecutwfc={soc:g} Ry"
    if dual <= 1 or not math.isfinite(dual):
        return "error", f"错误，ρ/wfc 必须有限且大于 1。{message}"
    warnings = []
    if dual < 4 - 1e-8:
        warnings.append("比值低于 4")
    if wfc < hints[0] or rho < hints[1]:
        warnings.append("低于 UPF 建议")
    if wfc < soc:
        warnings.append("低于 SOC 表建议")
    if warnings:
        return "warning", f"警告，{'、'.join(warnings)}。{message}，请检查截断能收敛性"
    return "ok", message


def selected_electrons(pairs):
    """Each pair is the multiplicity and actual UPF path of one species label."""
    if not pairs or len(pairs) % 2:
        raise ValueError("物种计数与赝势不匹配")
    return valence_total(zip(pairs[::2], pairs[1::2]))


def valence_total(species):
    """Species may share an UPF. Read its charge only once per estimate."""
    charges = {}
    contributions = []
    for count, path in species:
        if path not in charges:
            charges[path] = read_valence(path)
        contributions.append(integer(count, "原子数") * charges[path])
    total = math.fsum(contributions)
    if not math.isfinite(total):
        raise ValueError("无法估算价电子数")
    return total


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) == 1:
            print(f"{read_valence(args[0]):.10g}")
        elif args[0] == "electrons":
            print(f"{selected_electrons(args[1:]):.17g}")
        elif args[0] == "defaults":
            _, wfc, rho, *paths = args
            print(*default_cutoffs(paths, number(wfc), number(rho)))
        elif args[0] == "profile":
            _, wfc, rho, soc, user_wfc, user_rho, *paths = args
            hints = cutoff_hints(paths)
            soc = number(soc)
            defaults = _defaults(hints, number(wfc), number(rho), soc)
            report = cutoff_report(defaults, hints, (user_wfc, user_rho), soc)
            print(*(f"{v:.17g}" for v in defaults), *report)
        elif args[0] == "value":
            positive_cutoff(args[1])
        elif args[0] == "cutoffs":
            hints = read_cutoffs(args[1])
            print(*(f"{hints.get(key, 0):g}" for key in ("wfc_cutoff", "rho_cutoff")))
        else:
            raise ValueError("未知的赝势读取方式")
    except (OSError, ValueError, OverflowError) as exc:
        prefix = "截断能设置无效" if args[0] == "value" else "读取赝势失败"
        sys.exit(f"{prefix}：{exc}")


if __name__ == "__main__":
    main()
