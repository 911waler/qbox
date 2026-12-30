"""SOC variants of a QE input. Both comparison branches use the same UPFs."""
import os
from pathlib import Path
import re

from .wannier_inputs import rewrite_namelists


class PseudoError(ValueError):
    """The selected pseudopotentials cannot support an SOC calculation."""


def _upf_metadata(path):
    """Read UPF2 header attributes, with a fallback for UPF1 spin-orbit data."""
    if not path.is_file():
        return None, False
    with path.open(errors="replace") as handle:
        text = handle.read(131072)
        header = re.search(r"<PP_HEADER\b([^>]*)>", text, re.I)
        if not header:
            return None, False
        attrs = {key.lower(): value.strip().lower() for key, _, value in
                 re.findall(r"""(\w+)\s*=\s*(['"])(.*?)\2""", header[1], re.S)}
        if "element" in attrs:
            has_so = attrs.get("has_so", "").strip(".") in {"true", "t", "1"}
            return attrs["element"], has_so
        legacy = re.search(r"^\s*([A-Za-z]{1,2})\s+Element\b", text, re.M | re.I)
        if legacy:
            return legacy[1].lower(), bool(re.search(r"<PP_ADDINFO\b", text + handle.read(), re.I))
    return None, False


def soc_pseudos(text, settings, override):
    """Honor the named input files, or select one fully relativistic UPF per element."""
    directory = Path(override or settings["control"].get("pseudo_dir") or
                     os.getenv("ESPRESSO_PSEUDO", "~/espresso/pseudo")).expanduser()
    if not directory.is_dir():
        raise PseudoError(f"赝势目录不存在：{directory}")
    candidates = {}
    if override:
        for path in sorted(directory.iterdir()):
            if path.suffix.lower() == ".upf":
                element, has_so = _upf_metadata(path)
                if element and has_so:
                    candidates.setdefault(element, []).append(path.name)
    lines = text.splitlines(keepends=True)
    start = next((i + 1 for i, line in enumerate(lines)
                  if re.match(r"^\s*ATOMIC_SPECIES\b", line, re.I)), None)
    left = settings["system"].get("ntyp", 0)
    if start is None or not left:
        raise ValueError("缺少 ATOMIC_SPECIES 或 ntyp")
    full, scalar = [], []
    for i in range(start, len(lines)):
        line = lines[i].partition("!")[0]
        if not line.strip():
            continue
        row = re.match(r"\s*(\S+)\s+\S+\s+(\S+)\s*$", line)
        if not row:
            raise ValueError(f"无效的 ATOMIC_SPECIES 行：{line.strip()}")
        label, name = row.groups()
        element = re.match(r"[A-Za-z]{1,2}", label)
        if not element:
            raise ValueError(f"无法识别元素：{label}")
        key = element[0].lower()
        if override:
            choices = candidates.get(key, [])
            if len(choices) != 1:
                raise PseudoError(f"{directory} 中 {label} 需要唯一的全相对论 UPF，匹配到 {choices}")
            name = choices[0]
            lines[i] = lines[i][:row.start(2)] + name + lines[i][row.end(2):]
        actual, has_so = _upf_metadata(directory / name)
        if actual != key:
            raise PseudoError(f"{label} 缺少元素匹配的 UPF：{directory / name}")
        (full if has_so else scalar).append(label)
        left -= 1
        if left == 0:
            break
    if left:
        raise ValueError("ATOMIC_SPECIES 行数不足")
    if not full:
        raise PseudoError("全部赝势均不含自旋轨道信息，开启 SOC 需要全相对论 UPF（has_so）")
    if scalar:
        print(f" 提示：仅 {', '.join(full)} 的赝势含 SOC，{', '.join(scalar)} 使用标量赝势。")
    print(f" SOC 计算使用的赝势目录：{directory.resolve()}")
    return rewrite_namelists("".join(lines), {"control": {"pseudo_dir": str(directory.resolve())}})


def band_count(nbnd, from_spinor, to_spinor):
    if type(nbnd) is not int or nbnd < 1:
        raise ValueError("nbnd 必须为正整数")
    if from_spinor == to_spinor:
        return nbnd
    return 2 * nbnd if to_spinor else (nbnd + 1) // 2


def spin_variant(text, system, enabled):
    """Switch nonmagnetic inputs without silently discarding an input magnetization."""
    spinor = system.get("noncolin", False)
    magnetic = (system.get("nspin") == 2 or "tot_magnetization" in system or
                any(value for key, value in system.items() if key.startswith("starting_magnetization")))
    if magnetic and enabled and not spinor:
        raise ValueError("请先将磁性输入转换为非共线磁性模型，无法自动将共线磁性切换到 SOC")
    use_spinor = enabled or (spinor and magnetic)
    updates = {"noncolin": use_spinor, "lspinorb": enabled}
    if system.get("nspin") == 4 and not use_spinor:
        updates["nspin"] = 1
    if "nbnd" in system:
        updates["nbnd"] = band_count(system["nbnd"], spinor, use_spinor)
    return rewrite_namelists(text, {"system": updates}), use_spinor
