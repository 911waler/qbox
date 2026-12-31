#!/usr/bin/env python3
"""
脚本名称：
    plot-pdos-QE.py

作用：
    对 sumdos.sh 汇总得到的 QE PDOS 数据作图，用于快速比较不同元素
    以及不同元素-轨道对总态密度的贡献。

使用方法：
    1. 先运行 sumdos.sh，确保当前目录已有 *_tot.dat 和 元素_轨道.dat。
    2. 在该目录运行：
           python3 plot-pdos-QE.py
    3. 如果数据不在当前目录，可指定目录：
           python3 plot-pdos-QE.py --input-dir ATOM_PDOS
    4. 如果希望输出文件带前缀：
           python3 plot-pdos-QE.py --output-prefix SiC_Al

输入文件：
    *_tot.dat
        元素总 DOS，例如 Si_tot.dat、C_tot.dat、Al_tot.dat。
    元素_轨道.dat
        元素-轨道 DOS，例如 Si_s.dat、Si_p.dat、C_p.dat、Al_s.dat。

输出文件：
    element_dos.png
        元素 DOS 图。每个 *_tot.dat 文件对应一条线，所有元素画在同一张图。
    orbital_dos.png
        轨道 DOS 图。每个 元素_轨道.dat 文件对应一条线，所有元素和轨道画在同一张图。
    combined_pdos.png
        组合 PDOS 图。轨道 DOS 以线条显示；元素总 DOS 用半透明填充显示，
        用于同时观察总贡献和轨道分解贡献。
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from ..io import pdos_sums
from ..io.projection_spectra import projection_header
from ..io.projection_provenance import plot_logs
from ..io.qe_energy import read_edges, reference


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="绘制 sumdos.sh 输出的元素 DOS 和轨道 DOS。")
    parser.add_argument("--calc-prefix", help="只采用与该 QE 前缀匹配的能量参考。")
    parser.add_argument(
        "--input-dir",
        default=".",
        help="包含 *_tot.dat 和 元素_轨道.dat 的目录。默认：当前目录。",
    )
    parser.add_argument(
        "--output-prefix",
        default="",
        help="输出图片前缀。例如 SiC_Al 会生成 SiC_Al_element_dos.png。",
    )
    parser.add_argument(
        "--xmin",
        type=float,
        default=None,
        help="x 轴显示的最小能量。",
    )
    parser.add_argument(
        "--xmax",
        type=float,
        default=None,
        help="x 轴显示的最大能量。",
    )
    parser.add_argument(
        "--ymax",
        type=float,
        default=None,
        help="y 轴显示的最大 DOS。",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=300,
        help="输出图片 DPI。默认：300。",
    )
    parser.add_argument(
        "--format",
        default="png",
        choices=("png", "pdf", "svg"),
        help="输出图片格式。默认：png。",
    )
    parser.add_argument(
        "--fermi-energy",
        type=float,
        default=None,
        help="Fermi level，单位 eV。设置后横坐标绘制为 E - E_F。",
    )
    parser.add_argument(
        "--fermi-from",
        nargs="*",
        default=None,
        help="从 QE 输出文件读取 Fermi level，例如 ../../nscf.out ../../scf.out。",
    )
    parser.add_argument(
        "--no-shift-fermi",
        action="store_true",
        help="即使提供 Fermi level，也保留原始绝对能量坐标。",
    )
    parser.add_argument(
        "--zero-reference",
        default="fermi",
        choices=("fermi", "cbm", "vbm", "none"),
        help="能量零点：fermi 为 E_F 归零，cbm 为 CBM 归零，vbm 为 VBM 归零，none 保留绝对能量。默认：fermi。",
    )
    parser.add_argument(
        "--cbm-energy",
        type=float,
        default=None,
        help="手动指定 CBM 能量，单位 eV。设置 --zero-reference cbm 时优先使用。",
    )
    parser.add_argument(
        "--vbm-energy",
        type=float,
        default=None,
        help="手动指定 VBM 能量，单位 eV。设置 --zero-reference vbm 时优先使用。",
    )
    parser.add_argument(
        "--band-edge-from",
        nargs="*",
        default=None,
        help="从 QE 输出文件读取 VBM/CBM，例如 ../../nscf.out ../../scf.out。默认使用 --fermi-from。",
    )
    parser.add_argument(
        "--occupation-threshold",
        type=float,
        default=0.5,
        help="从 QE 占据数判断占据/未占据态的阈值。默认：0.5。",
    )
    parser.add_argument(
        "--cbm-threshold",
        type=float,
        default=None,
        help="显式允许用 DOS 阈值估计谱起点（非真实带边）。默认关闭，按所选目录投影总谱取非负绝对阈值，且至少取总谱峰值的千分之一。",
    )
    parser.add_argument("--energy-axis", choices=("absolute", "fermi-shifted"), default="absolute",
                        help="QE 原始能量默认绝对值。外部数据已减去费米能级时选 fermi-shifted。")
    return parser.parse_args(argv)


def natural_key(text: str) -> list[object]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def orbital_key(label: str) -> tuple[str, int, str]:
    element, orbital = label.rsplit("_", 1)
    return (element, pdos_sums.ORBITALS.index(orbital), orbital)


def _summary_table(path: Path) -> np.ndarray:
    header = projection_header(path)
    try:
        data = np.loadtxt(path, comments="#", ndmin=2)
    except ValueError as exc:
        raise ValueError(f"无法读取数据文件：{path}") from exc

    if not data.size or data.shape[1] not in (2, 3) or not np.isfinite(data).all():
        raise ValueError(f"汇总 DOS 数据应为有限的两列或三列数值 {path}")
    if np.any(np.diff(data[:, 0]) <= 0):
        raise ValueError(f"汇总 DOS 能量网格必须严格递增 {path}")

    # A truncated spin pair can still look like a valid two-column export.
    expected = re.findall(r"\bpdos_?(up|dw)?\(", header)
    if expected and expected != (["up", "dw"] if data.shape[1] == 3 else [""]):
        raise ValueError(f"汇总 PDOS 的自旋列与原始表头不符 {path}")
    return data


def read_dos_file(path: Path) -> tuple[np.ndarray, np.ndarray]:
    # sumpdos.x writes E,PDOS or E,PDOS_up,PDOS_down.
    data = _summary_table(path)
    return data[:, 0], data[:, 1:].sum(axis=1)


def _check_grid(energy, grid, path):
    if energy.shape != grid.shape or not np.allclose(energy, grid, atol=1e-8, rtol=0):
        raise ValueError(f"不同汇总 DOS 文件使用了不同的能量网格 {path}")


def read_pdos_for_edge(path: Path) -> tuple[np.ndarray, np.ndarray]:
    if not path.name.endswith(".pdos_tot"):
        return read_dos_file(path)
    projection_header(path)
    data = np.loadtxt(path, comments="#", ndmin=2)
    # projwfc.x totals end in one projected DOS column, or an up/down pair.
    if data.shape[1] in (4, 5):
        return data[:, 0], data[:, -2:].sum(axis=1)
    if data.shape[1] in (2, 3):
        return data[:, 0], data[:, -1]
    raise ValueError(f"无法解析投影总态密度列：{path}")


def read_fermi_energy(paths):
    return reference(paths)[:2]


def read_band_edges(paths, occupation_threshold):
    return read_edges(paths, occupation_threshold)


def estimate_dos_edge_energy(
    input_dir: Path,
    fermi_coord: float,
    threshold: float,
    element_files: list[tuple[str, Path]],
    edge: str,
) -> tuple[float | None, Path | None]:
    total_path = input_dir / "pdos.dat.pdos_tot"
    # collect_files verifies the QE total only when its atomic sources exist.
    # A directory of exported summaries may still contain an unrelated total.
    verified_total = total_path.is_file() and any(input_dir.glob("pdos.dat.pdos_atm#*"))
    source_files = [total_path] if verified_total else [path for _, path in element_files]

    if not source_files:
        return None, None
    # Use one threshold on the summed projected DOS, even when the raw total
    # has been archived. Per-element thresholds shift the apparent onset.
    energy, total = read_pdos_for_edge(source_files[0])
    for path in source_files[1:]:
        other, dos = read_pdos_for_edge(path)
        _check_grid(other, energy, path)
        total += dos
    effective_threshold = max(threshold, float(np.max(total)) * 1e-3)
    side = energy >= fermi_coord if edge == "cbm" else energy <= fermi_coord
    indices = np.flatnonzero(side & (total > effective_threshold))
    if not indices.size:
        return None, None
    index = indices[0 if edge == "cbm" else -1]
    return float(energy[index]), source_files[0] if len(source_files) == 1 else input_dir


def collect_files(input_dir: Path) -> tuple[list[tuple[str, Path]], list[tuple[str, Path]]]:
    element_files: list[tuple[str, Path]] = []
    orbital_files: list[tuple[str, Path]] = []

    current = pdos_sums.groups(input_dir)
    if current:
        pdos_sums.verify(input_dir, current)
    for path in input_dir.glob("*.dat"):
        name = path.name
        if current and name not in current:
            continue
        if name.endswith("_tot.dat"):
            label = name[: -len("_tot.dat")]
            element_files.append((label, path))
            continue

        match = re.fullmatch(rf"([A-Za-z][A-Za-z0-9_]*)_([{pdos_sums.ORBITALS}])\.dat", name)
        if match:
            label = f"{match.group(1)}_{match.group(2)}"
            orbital_files.append((label, path))

    if not current:
        # A user can redraw exported summaries without keeping atomic files.
        grid = columns = None
        for _, path in element_files + orbital_files:
            data = _summary_table(path)
            if grid is None:
                grid, columns = data[:, 0], data.shape[1]
            else:
                _check_grid(data[:, 0], grid, path)
                if data.shape[1] != columns:
                    raise ValueError(f"汇总 PDOS 自旋列数不一致，请核对是否混用了不同来源 {path}")
    element_files.sort(key=lambda item: natural_key(item[0]))
    orbital_files.sort(key=lambda item: orbital_key(item[0]))
    return element_files, orbital_files


def output_name(prefix: str, stem: str, fmt: str) -> str:
    return f"{prefix}_{stem}.{fmt}" if prefix else f"{stem}.{fmt}"


def style_dos_axes(title, reference_label, xmin, xmax, ymax):
    plt.xlabel(f"Energy - {reference_label} (eV)" if reference_label else "Energy (eV)")
    plt.ylabel("PDOS (states/eV)")
    plt.title(title)
    plt.xlim(left=xmin, right=xmax)
    # MP and cold smearing can have negative lobes. Keep those visible.
    negative = plt.gca().dataLim.ymin < 0
    plt.ylim(bottom=None if negative else 0, top=ymax)
    if negative:
        plt.axhline(0, color="0.45", linewidth=0.7)
    if reference_label and plt.xlim()[0] <= 0 <= plt.xlim()[1]:
        plt.axvline(0, color="0.45", linestyle="--", linewidth=0.8)
    plt.legend(frameon=False, fontsize=9, ncol=2)
    plt.tight_layout()


def plot_dos(
    files: list[tuple[str, Path]],
    title: str,
    output_path: Path,
    xmin: float | None,
    xmax: float | None,
    ymax: float | None,
    dpi: int,
    reference_energy: float | None,
    reference_label: str | None,
) -> None:
    if not files:
        print(f"跳过：未找到 {title} 对应的数据文件。")
        return

    plt.figure(figsize=(8, 5.5))

    for label, path in files:
        energy, dos = read_dos_file(path)
        if reference_energy is not None:
            energy = energy - reference_energy
        plt.plot(energy, dos, linewidth=1.6, label=label)

    style_dos_axes(title, reference_label, xmin, xmax, ymax)
    plt.savefig(output_path, dpi=dpi)
    plt.close()
    print(f"已保存：{output_path}")


def plot_combined_dos(
    element_files: list[tuple[str, Path]],
    orbital_files: list[tuple[str, Path]],
    output_path: Path,
    xmin: float | None,
    xmax: float | None,
    ymax: float | None,
    dpi: int,
    reference_energy: float | None,
    reference_label: str | None,
) -> None:
    if not element_files and not orbital_files:
        print("跳过：未找到组合 PDOS 图对应的数据文件。")
        return

    plt.figure(figsize=(8, 5.8))
    color_cycle = plt.rcParams["axes.prop_cycle"].by_key().get("color", [])

    for idx, (label, path) in enumerate(element_files):
        energy, dos = read_dos_file(path)
        if reference_energy is not None:
            energy = energy - reference_energy
        color = color_cycle[idx % len(color_cycle)] if color_cycle else None
        plt.fill_between(
            energy,
            dos,
            0,
            color=color,
            alpha=0.18,
            linewidth=0,
            label=f"{label} total",
        )

    for label, path in orbital_files:
        energy, dos = read_dos_file(path)
        if reference_energy is not None:
            energy = energy - reference_energy
        plt.plot(energy, dos, linewidth=1.3, label=label)

    style_dos_axes("Orbital-resolved DOS with Element Totals", reference_label, xmin, xmax, ymax)
    plt.savefig(output_path, dpi=dpi)
    plt.close()
    print(f"已保存：{output_path}")


def main(argv=None) -> None:
    args = parse_args(argv)
    input_dir = Path(args.input_dir).expanduser().resolve()
    if not input_dir.is_dir():
        raise SystemExit(f"错误：输入目录不存在：{input_dir}")

    try:
        element_files, orbital_files = collect_files(input_dir)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"PDOS 数据核对失败，请重新汇总。{exc}") from exc
    if not element_files and not orbital_files:
        raise SystemExit(
            f"错误：未在 {input_dir} 中找到 sumdos.sh 输出文件：*_tot.dat 或 元素_轨道.dat"
        )

    element_output = input_dir / output_name(args.output_prefix, "element_dos", args.format)
    orbital_output = input_dir / output_name(args.output_prefix, "orbital_dos", args.format)
    combined_output = input_dir / output_name(args.output_prefix, "combined_pdos", args.format)

    zero_reference = "none" if args.no_shift_fermi else args.zero_reference
    reference_energy = None
    reference_label = None
    shifted = args.energy_axis == "fermi-shifted"

    def logs(paths):
        if not paths:
            return paths
        try:
            return plot_logs(input_dir, paths, kind="pdos", prefix=args.calc_prefix)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise SystemExit(f"PDOS 来源检查失败：{exc}") from exc

    def fermi_level():
        if args.fermi_energy is not None:
            return args.fermi_energy, None, "fermi"
        return reference(logs(args.fermi_from), args.calc_prefix)

    if zero_reference == "fermi":
        coord, source, kind = (0.0, None, "fermi") if shifted else fermi_level()
        if coord is None:
            if args.calc_prefix:
                raise SystemExit("未能确认本次 PDOS 的能量参考，请核实 PW 日志或选择绝对能量。")
            print("警告：无法读取能量参考，保留绝对能量坐标。")
        else:
            reference_energy = coord
            reference_label = "$E_F$" if kind == "fermi" else kind
            print(f"能量参考 {reference_label} = {coord:.6f} eV，来源 {source or '指定的坐标轴或数值'}")
    elif zero_reference in {"cbm", "vbm"}:
        reference_label = zero_reference.upper()
        reference_energy = args.cbm_energy if zero_reference == "cbm" else args.vbm_energy
        origin = "手动指定"
        if reference_energy is None:
            paths = args.band_edge_from if args.band_edge_from is not None else args.fermi_from
            try:
                valence, conduction, edge_file = read_edges(logs(paths), args.occupation_threshold, args.calc_prefix)
            except ValueError as exc:
                raise SystemExit(str(exc)) from exc
            reference_energy = conduction if zero_reference == "cbm" else valence
            origin = f"QE 能级与占据数 {edge_file}"
            if shifted and reference_energy is not None:
                fermi, _, kind = fermi_level()
                if fermi is None or kind != "fermi":
                    raise SystemExit("已平移的外部 PDOS 需要原始 --fermi-energy 才能对齐 QE 带边。")
                reference_energy -= fermi
        if reference_energy is None and args.cbm_threshold is not None:
            if not np.isfinite(args.cbm_threshold) or args.cbm_threshold < 0:
                raise SystemExit("--cbm-threshold 需要有限非负数。")
            coord = 0.0 if shifted else fermi_level()[0]
            if coord is None or not np.isfinite(coord):
                raise SystemExit("估计 DOS 阈值需要可核实的能量参考。")
            reference_label = "DOS onset"
            reference_energy, dos_file = estimate_dos_edge_energy(
                input_dir, coord, args.cbm_threshold, element_files, zero_reference)
            origin = f"投影总谱阈值估计 {dos_file}，受展宽和已导出组分的完整性影响"
        if reference_energy is None:
            raise SystemExit(f"无法确定 {reference_label}，请提供能带输出或手动指定带边。")
        print(f"能量参考 {reference_label} = {reference_energy:.6f} eV，来源 {origin}")
    if reference_energy is not None and not np.isfinite(reference_energy):
        raise SystemExit("能量参考必须是有限数值。")

    plot_dos(
        element_files,
        "Element-resolved DOS",
        element_output,
        args.xmin,
        args.xmax,
        args.ymax,
        args.dpi,
        reference_energy,
        reference_label,
    )
    plot_dos(
        orbital_files,
        "Orbital-resolved DOS",
        orbital_output,
        args.xmin,
        args.xmax,
        args.ymax,
        args.dpi,
        reference_energy,
        reference_label,
    )
    plot_combined_dos(
        element_files,
        orbital_files,
        combined_output,
        args.xmin,
        args.xmax,
        args.ymax,
        args.dpi,
        reference_energy,
        reference_label,
    )


if __name__ == "__main__":
    main()
