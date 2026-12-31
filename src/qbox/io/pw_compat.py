"""Preflight QE 7.5 PW/src/setup.f90 combinations before starting expensive SCF."""
import argparse
import math
from pathlib import Path
import re
import sys

from .band_count import occupied_count, scalar_filling, total_moment, unpaired_spinor, uses_spinors
from .qe_values import integer, number, species
from .upf_header import compatible_xc, pseudo_directory, pseudo_kind, read_header, xc_family
from .wannier_inputs import parse_namelists

# Named QE hybrids and the corresponding exact-exchange terms in
# XClib/qe_dft_list.f90 and dft_setting_routines.f90. Do not infer a hybrid
# from the UPF when INPUT_DFT explicitly overrides its functional.
_HYBRIDS = {
    "PBE0", "PBE1PBE", "PBEH", "HSE", "HSE03", "HSE06", "B3LYP", "B3LYP-V1R",
    "HF", "OEP", "X3LYP", "BHAHLYP", "BHANDHLYP", "GAUP", "GAUPBE", "GAU-PBE",
    "B86BPBEX", "PBE-AH", "PBESOL-AH", "SCAN0", "VDW-DF-CX0", "VDW-DF-CX0P",
    "VDW-DF2-0", "VDW-DF-AHCX", "VDW-DF2-AH", "VDW-DF2-AHBR",
}
_EXCHANGE = {"PB0X", "HSE", "CX0P", "AHCX", "AHF2", "AHPB", "AHPS", "AHBR", "GAUP"}


def is_hybrid(functional):
    name = functional.strip().upper()
    terms = re.split(r"[\s+,\-]+", name)
    return (name in _HYBRIDS or name.startswith(("HYB_", "XC_HYB_"))
            or terms[0] in {"HF", "OEP", "B3LP"} or bool(_EXCHANGE.intersection(terms)))


def _headers(text, model):
    directory = pseudo_directory(model.get("control", {}))
    return [(label, filename, read_header(directory / filename))
            for label, filename in species(text, model.get("system", {}).get("ntyp"))]


def check_compatibility(text, model, *, berry=False, headers=None):
    control, system = model.get("control", {}), model.get("system", {})
    berry = berry or control.get("lberry", False)
    moving = str(control.get("calculation", "scf")).strip().lower() in {"relax", "vc-relax", "md", "vc-md"}
    spinor = uses_spinors(system)
    if not (berry or moving or spinor):
        return
    override = str(system.get("input_dft", "")).strip()
    if override.lower() == "none":
        override = ""
    hybrid = is_hybrid(override)
    if berry and hybrid:
        raise ValueError(f"QE 7.5 不支持 {override} 等混合泛函的 Berry 相极化计算")
    if override and not hybrid and not (berry and spinor):
        return
    if headers is None:
        headers = _headers(text, model)
    if not override:
        hybrid = any(is_hybrid(attrs.get("functional", "")) for _, _, attrs in headers)
    if berry and hybrid:
        raise ValueError("赝势指定了混合泛函，QE 7.5 不支持该 Berry 相计算")
    if not (hybrid or (berry and spinor)):
        return
    mode = ("非共线 Berry 相" if berry else
            "混合泛函离子运动" if moving else "非共线混合泛函")
    for label, filename, attrs in headers:
        kind = pseudo_kind(attrs)
        if kind in {"US", "PAW"}:
            raise ValueError(f"QE 7.5 不支持{mode}使用 {label} 的 {kind} 赝势 {filename}。"
                             "请使用合适的 NC 赝势并重新检查截断能。")
        if not kind:
            raise ValueError(f"无法确认 {label} 的赝势类型，请检查 {pseudo_directory(control) / filename} 的 PP_HEADER")


def check_generated_xc(requested, system, headers):
    """Return an override question only after all mandatory checks have passed."""
    values = [(label, " ".join(attrs.get("functional", "").split())) for label, _, attrs in headers]
    families = {xc_family(value) for _, value in values}
    details = "、".join(f"{label}={value or '缺少 functional'}" for label, value in values)
    actual = system.get("input_dft", "")
    if requested == "UPF":
        if actual:
            raise ValueError("已选择继承 UPF，但最终输入显式指定了 input_dft")
        if len(families - {""}) > 1:
            raise ValueError(f"不能同时继承不同的赝势泛函。请更换赝势或明确指定泛函。{details}")
        print(f" 继承 UPF 交换关联泛函，未设置 input_dft。{details}")
        if "" in families:
            print(" 部分 UPF 的泛函无法自动识别，请核对各赝势的 functional 是否一致。", file=sys.stderr)
        return
    chosen = xc_family(requested)
    if not chosen or xc_family(actual) != chosen:
        raise ValueError(f"选择的泛函 {requested} 与写入的 input_dft={actual!r} 不一致")
    if not all(compatible_xc(chosen, family) for family in families):
        print(f" UPF 泛函不符或无法核实。{details}", file=sys.stderr)
        return f"确认用 input_dft='{actual}' 覆盖不匹配或未知的 UPF 泛函吗？{details}"
    print(f" 使用 input_dft='{actual}'。UPF 泛函为 {details}")


def check_esm(path, text, model):
    """Mirror esm_check before launch. Positions are not wrapped modulo the cell."""
    system = model.get("system", {})
    if str(system.get("assume_isolated", "")).strip().lower() != "esm":
        return
    from .band_path import k_card
    from .kpath import load_qe_snapshot
    from .qe_lattice import alat_angstrom
    cell, coords, labels = load_qe_snapshot(path)
    alat = alat_angstrom(system, cell)
    if not system.get("x_gamma_extrapolation", True):
        from .pw_model import uses_hybrid
        if uses_hybrid(text, model, Path.cwd()):
            raise ValueError("ESM 混合泛函计算要求 x_gamma_extrapolation=.true.")
    height = cell[2][2]
    if height <= 0 or any(abs(cell[i][j]) > 1e-14 * alat for i, j in ((0, 2), (1, 2), (2, 0), (2, 1))):
        raise ValueError("ESM 需要正向 z 轴的第三晶格矢量，前两条矢量须位于 xy 平面")
    for i, (label, frac) in enumerate(zip(labels, coords), 1):
        z = sum(frac[j] * cell[j][2] for j in range(3))
        if abs(z) >= height / 2:
            raise ValueError(f"ESM 的第 {i} 个原子 {label} 位于 z={z:.9g} Å，需严格满足 "
                             f"−{height/2:.9g} < z < {height/2:.9g} Å。请把薄层居中到 z=0")
    _, _, _, mode, rows = k_card(text)
    if mode == "automatic":
        grid = tuple(map(int, rows[0][0]))
        if len(grid) != 6 or (grid[2], grid[5]) != (1, 0):
            raise ValueError("ESM 要求 kz=0，请把第三方向网格改为 1 且不偏移")
    elif mode != "gamma":
        for i, (row, _) in enumerate(rows[1:], 1):
            kz = number(row[2], "kz") * (alat / height if mode.startswith("crystal") else 1)
            if abs(kz) > 1e-14:
                raise ValueError(f"ESM 要求 kz=0，第 {i} 个 k 点不符。请使用面内路径")
    control = model.get("control", {})
    if (str(system.get("esm_bc", "pbc")).lower() == "bc1" and not control.get("trism")
            and abs(system.get("tot_charge", 0)) > 1e-14):
        raise ValueError("QE 7.5 的普通 ESM-bc1 不支持非零总电荷")
    if (str(control.get("calculation", "")).lower() in ("vc-md", "vc-relax")
            and model.get("cell", {}).get("cell_dofree") not in ("2Dxy", "2Dshape", "xy", "x", "y")):
        raise ValueError("ESM 变胞时必须固定 z 方向，请使用 cell_dofree='2Dxy' 等面内约束")


def check_filling(system, nelec, *, scf=False):
    """Separate the integral occupancy rule from the available band capacity."""
    from .pw_spin import fixed_total, bounded_total
    fixed = str(system.get("occupations", "fixed")).lower() == "fixed"
    moment = total_moment(system)
    nbnd = integer(system["nbnd"], "nbnd") if "nbnd" in system else None
    if nbnd is not None and nbnd > 2**31 - 1:
        raise ValueError("nbnd 超出 QE 默认整数范围")
    if system.get("nspin", 1) == 2:
        if moment is not None:
            (fixed_total if fixed else bounded_total)(moment, nelec)
            charge = number(system.get("tot_charge", 0), "总电荷")
            if scf and fixed and abs(charge - round(charge)) > 1e-8:
                raise ValueError("固定占据的 LSDA 自洽计算需要整数 tot_charge")
        else:
            if scf and fixed:
                raise ValueError("固定占据的 LSDA 自洽计算须指定 tot_magnetization 或改用展宽")
            # Without a known M only the mean spin population is a lower bound.
            if nbnd is not None and 2 * nbnd < nelec - 1e-8:
                raise ValueError("两个自旋通道的总容量不足，请增大 nbnd")
            return
    elif fixed and not uses_spinors(system) and scalar_filling(nelec) != "even":
        raise ValueError(f"标量固定占据需要 N/2 为整数，当前有 {nelec:.12g} 个电子。请核对电荷或使用展宽")
    elif fixed and uses_spinors(system) and scalar_filling(nelec) == "fractional":
        raise ValueError("固定占据的旋量体系需要整数电子数，请核对电荷或使用展宽")
    elif fixed and scf and unpaired_spinor(system, nelec):
        raise ValueError("非磁性旋量体系有奇数电子，不能固定填满成对能带，请采用展宽或核对磁性模型")
    if nbnd is not None:
        required = occupied_count(system, nelec)
        if nbnd < required:
            raise ValueError(f"nbnd 不足以容纳当前电子数，每通道至少需要 {required} 条带")


def check_generated_electrons(text, system, expected):
    """Use the final cards and net charge after all edits to the staged input."""
    from .electron_count import count_electrons
    nelec = count_electrons(text)
    if not math.isclose(nelec, number(expected, "预计电子数"), rel_tol=0, abs_tol=1e-8):
        raise ValueError(f"最终输入的电子数 {nelec:.17g} 与生成时的 {expected} 不符，请核对物种和 tot_charge")
    check_filling(system, nelec)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="检查 QE 泛函、赝势与计算类型是否兼容")
    parser.add_argument("source", type=Path)
    parser.add_argument("--berry", action="store_true")
    parser.add_argument("--run-root", type=Path)
    parser.add_argument("--generated-xc", help="核对 qbox 生成的泛函选择，UPF 表示继承")
    parser.add_argument("--expected-electrons", help="PW 菜单据以选择占据和带数的电子数")
    args = parser.parse_args()
    try:
        text = args.source.read_text()
        model = parse_namelists(text)
        headers = _headers(text, model) if args.generated_xc else None
        check_compatibility(text, model, berry=args.berry, headers=headers)
        check_esm(args.source, text, model)
        if args.expected_electrons is not None:
            check_generated_electrons(text, model["system"], args.expected_electrons)
        if args.generated_xc:
            from .pw_model import report_exchange
            report_exchange(text, model, headers)
            if args.run_root is not None:
                from .pw_checkpoint import preview_restart
                preview_restart(args.source, model, args.run_root)
            question = check_generated_xc(args.generated_xc, model["system"], headers)
            if question:
                # Only the PW/MD menu may confirm this override.
                print(question)
                sys.exit(125)
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        parser.exit(1, f"PW 兼容性检查失败：{exc}\n")
