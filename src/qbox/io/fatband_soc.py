"""SOC variants of a QE input. Both comparison branches use the same UPFs."""
import json
import math
import os
from pathlib import Path
import re

from .file_records import digest
from .band_count import magnetic_model, uses_spinors
from .qe_values import validate_pseudo_names
from .upf_header import compatible_xc, fully_relativistic, pseudo_directory, read_header, xc_family
from .wannier_inputs import rewrite_namelists


class PseudoError(ValueError):
    """The selected pseudopotentials cannot support an SOC calculation."""


def _upf_metadata(path):
    """Read UPF2 header attributes, with a fallback for UPF1 spin-orbit data."""
    if not path.is_file():
        return None, False, ""
    attrs = read_header(path)
    return (attrs.get("element", "").lower() or None, fully_relativistic(attrs),
            attrs.get("functional", "").lower())


def default_soc_dir():
    """Discover a portable table or a sibling of a managed 'current' tree."""
    root = os.getenv("QBOX_PSEUDO_ROOT")
    if not root:
        return None
    root = Path(root).expanduser()
    candidates = [root / "QE" / "SOC"]
    if root.name == "current":
        candidates.append(root.parent / "soc" / "current")
    return next((path for path in candidates if path.is_dir()), None)


def _element(label):
    match = re.match(r"[A-Za-z]{1,2}", label)
    if not match:
        raise ValueError(f"无法识别元素：{label}")
    return match[0].lower()


def _match_files(directory, labels):
    if not directory.is_dir():
        raise PseudoError(f"赝势目录不存在：{directory}")
    candidates = {}
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() == ".upf":
            element, has_so, _ = _upf_metadata(path)
            if element and has_so:
                candidates.setdefault(element, []).append(path.name)
    names = []
    for label in labels:
        choices = candidates.get(_element(label), [])
        if len(choices) != 1:
            raise PseudoError(f"{directory} 中 {label} 需要唯一的全相对论 UPF，匹配到 {choices}")
        if re.search(r"[!\s]", choices[0]):
            raise PseudoError(f"UPF 文件名不能含空白或 !：{choices[0]}")
        names.append(choices[0])
    validate_pseudo_names(names)
    return names


def cif_pseudos(labels, override):
    """Resolve the actual UPFs before the CIF writer estimates electrons and cutoffs."""
    directory = Path(override).expanduser() if override else default_soc_dir()
    if directory is None:
        raise PseudoError("找不到 SOC 赝势库，请配置 QBOX_PSEUDO_ROOT/QE/SOC 或 QBOX_SOC_PSEUDO_DIR")
    directory = directory.resolve()
    names = _match_files(directory, labels)
    cutoff = _cutoff_hint(directory, labels, names)
    return directory, cutoff, [(_element(label).capitalize(), name) for label, name in zip(labels, names)]


def _cutoff_hint(directory, labels, names):
    """Use the highest normal hint, only for the exact UPFs in the prepared table."""
    table = directory / "cutoffs.json"
    if not table.is_file() or not (directory / "library.json").is_file():
        return 0
    try:
        data = json.loads(table.read_text(encoding="utf-8"))["elements"]
        cutoff = 0
        for label, name in zip(labels, names):
            item = data[_element(label).capitalize()]
            if item["sha256"] != digest(directory / name):
                raise ValueError(f"{label} 的 UPF 校验失败")
            value = float(item["ecutwfc_ry"])
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{label} 的建议截断能无效")
            cutoff = max(cutoff, value)
        return cutoff
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise PseudoError(f"请检查 SOC 赝势库 {table}，{exc}") from exc


def _species_rows(lines, ntyp):
    start = next((i + 1 for i, line in enumerate(lines)
                  if re.match(r"^\s*ATOMIC_SPECIES\b", line, re.I)), None)
    if start is None or not ntyp:
        raise ValueError("缺少 ATOMIC_SPECIES 或 ntyp")
    rows = []
    for i in range(start, len(lines)):
        line = lines[i].partition("!")[0]
        if not line.strip():
            continue
        row = re.match(r"\s*(\S+)\s+\S+\s+(\S+)\s*$", line)
        if not row:
            raise ValueError(f"无效的 ATOMIC_SPECIES 行：{line.strip()}")
        rows.append((i, row))
        if len(rows) == ntyp:
            return rows
    raise ValueError("ATOMIC_SPECIES 行数不足")


def soc_pseudos(text, settings, override):
    """Keep an explicit fully relativistic model, otherwise switch the whole set."""
    lines = text.splitlines(keepends=True)
    rows = _species_rows(lines, settings["system"].get("ntyp"))
    labels = [row[1] for _, row in rows]
    directory = pseudo_directory(settings["control"])
    if override:
        selected = Path(override).expanduser()
    else:
        full, scalar, missing = [], [], []
        forced_xc = xc_family(settings["system"].get("input_dft", ""))
        source_xc = set()
        for _, row in rows:
            label, name = row.groups()
            actual, has_so, xc = _upf_metadata(directory / name)
            source_xc.add(xc_family(xc))
            if actual != _element(label):
                missing.append(f"{label} 缺少元素匹配的 UPF：{directory / name}")
            else:
                (full if has_so else scalar).append(label)
        selected = default_soc_dir() if scalar or missing else None
        if selected is None:
            if missing:
                raise PseudoError(missing[0])
            if not full:
                raise PseudoError("全部赝势均不含自旋轨道信息，开启 SOC 需要全相对论 UPF（has_so）")
            if scalar:
                print(f" 提示：仅 {', '.join(full)} 的赝势含 SOC，{', '.join(scalar)} 使用标量赝势。")
    if selected is not None:
        directory = selected
        names = _match_files(directory, labels)
        if not override:
            target_xc = {xc_family(_upf_metadata(directory / name)[2]) for name in names} - {""}
            # Only an explicit INPUT_DFT keeps a hybrid when switching to PBE UPFs.
            if target_xc and (len(target_xc) > 1 or (source_xc - {""}) - target_xc
                              or (forced_xc and not all(compatible_xc(forced_xc, xc) for xc in target_xc))):
                raise PseudoError("原输入与自动选择的 SOC 库泛函不同，请明确指定匹配的全相对论 UPF")
        for (i, row), name in zip(rows, names):
            lines[i] = lines[i][:row.start(2)] + name + lines[i][row.end(2):]
        if not override:
            print(" 已自动切换到全相对论赝势库，请核对泛函、价电子数、能带数和截断能。")
    else:
        names = [row[2] for _, row in rows]
    validate_pseudo_names(names)
    cutoff = _cutoff_hint(directory, labels, names)
    ecutwfc = settings["system"].get("ecutwfc")
    if cutoff and isinstance(ecutwfc, (float, int)) and ecutwfc < cutoff:
        print(f" 提示：保留原输入 ecutwfc = {ecutwfc:g} Ry，低于新赝势建议值 {cutoff:g} Ry。")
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
    spinor = uses_spinors(system)
    magnetic = magnetic_model(system)
    if magnetic and enabled and not spinor:
        raise ValueError("请先将磁性输入转换为非共线磁性模型，无法自动将共线磁性切换到 SOC")
    use_spinor = enabled or (spinor and magnetic)
    updates = {"noncolin": use_spinor, "lspinorb": enabled}
    if system.get("nspin") == 4 and not use_spinor:
        updates["nspin"] = 1
    if "nbnd" in system:
        updates["nbnd"] = band_count(system["nbnd"], spinor, use_spinor)
    return rewrite_namelists(text, {"system": updates}), use_spinor
