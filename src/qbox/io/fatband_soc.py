"""SOC variants of a QE input. Both comparison branches use the same UPFs."""
import hashlib
import json
import math
import os
from pathlib import Path
import re

from .wannier_inputs import rewrite_namelists


class PseudoError(ValueError):
    """The selected pseudopotentials cannot support an SOC calculation."""


def _upf_metadata(path):
    """Read UPF2 header attributes, with a fallback for UPF1 spin-orbit data."""
    if not path.is_file():
        return None, False, ""
    with path.open(errors="replace") as handle:
        text = handle.read(131072)
        header = re.search(r"<PP_HEADER\b([^>]*)>", text, re.I)
        if not header:
            return None, False, ""
        attrs = {key.lower(): value.strip().lower() for key, _, value in
                 re.findall(r"""(\w+)\s*=\s*(['"])(.*?)\2""", header[1], re.S)}
        if "element" in attrs:
            has_so = attrs.get("has_so", "").strip(".") in {"true", "t", "1"}
            full = has_so and attrs.get("relativistic", "full") == "full"
            return attrs["element"], full, attrs.get("functional", "")
        legacy = re.search(r"^\s*([A-Za-z]{1,2})\s+Element\b", text, re.M | re.I)
        if legacy:
            full = bool(re.search(r"<PP_ADDINFO\b", text + handle.read(), re.I))
            xc = re.search(r"^\s*(.*?)\s+Exchange-Correlation functional", text, re.M | re.I)
            return legacy[1].lower(), full, xc[1] if xc else ""
    return None, False, ""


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
            if item["sha256"] != hashlib.sha256((directory / name).read_bytes()).hexdigest():
                raise ValueError(f"{label} 的 UPF 校验失败")
            value = float(item["ecutwfc_ry"])
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{label} 的建议截断能无效")
            cutoff = max(cutoff, value)
        return cutoff
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise PseudoError(f"请检查 SOC 赝势库 {table}，{exc}") from exc


def _xc_family(value):
    # QE headers may encode PBE as four exchange/correlation components.
    normalized = " ".join(str(value).upper().split())
    if normalized in ("PBE", "SLA PW PBX PBC", "SLA PW PBX PBC PBE", "SLA PW PBE PBE PBE"):
        return "PBE"
    if normalized in ("PBESOL", "SLA PW PSX PSC"):
        return "PBEsol"
    if normalized in ("PZ", "LDA", "SLA PZ NOGX NOGC"):
        return "LDA"
    return ""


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
    directory = Path(settings["control"].get("pseudo_dir") or
                     os.getenv("ESPRESSO_PSEUDO", "~/espresso/pseudo")).expanduser()
    if override:
        selected = Path(override).expanduser()
    else:
        full, scalar, missing = [], [], []
        source_xc = {_xc_family(settings["system"].get("input_dft", ""))}
        for _, row in rows:
            label, name = row.groups()
            actual, has_so, xc = _upf_metadata(directory / name)
            source_xc.add(_xc_family(xc))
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
            target_xc = {_xc_family(_upf_metadata(directory / name)[2]) for name in names}
            if target_xc - {""} and (source_xc - {""}) - target_xc:
                raise PseudoError("原输入与自动选择的 SOC 库泛函不同，请明确指定匹配的全相对论 UPF")
        for (i, row), name in zip(rows, names):
            lines[i] = lines[i][:row.start(2)] + name + lines[i][row.end(2):]
        if not override:
            print(" 已自动切换到全相对论赝势库，请核对泛函、价电子数、能带数和截断能。")
    else:
        names = [row[2] for _, row in rows]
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
