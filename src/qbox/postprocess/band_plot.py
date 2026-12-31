import argparse
import math
import re
import sys
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt

from ..io.band_path import line_path, path_vertices, read_blocks
from ..io.band_precision import recorded_edges
from ..io.band_sources import checked_filling, checked_sources, find_input, require_current_data, stems
from ..io.qe_energy import reference
from ..io.qe_values import NUMBER_PATTERN, number
from ..io.wannier_inputs import parse_namelists


BANDS_FILE = Path("bands.dat.gnu")


def normalize_klabel(label):
    label = label.strip()
    replacements = {
        "GAMMA": r"$\Gamma$",
        "Gamma": r"$\Gamma$",
        "gamma": r"$\Gamma$",
        "\\Gamma": r"$\Gamma$",
        "Γ": r"$\Gamma$",
    }
    return "|".join(replacements.get(name, name) for name in label.split("|"))


def set_nature_style():
    mpl.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans", "sans-serif"],
        "font.size": 7,
        "axes.labelsize": 7,
        "xtick.labelsize": 6,
        "ytick.labelsize": 6,
        "legend.fontsize": 6,
        "axes.linewidth": 0.8,
        "axes.spines.top": True,
        "axes.spines.right": True,
        "xtick.direction": "out",
        "ytick.direction": "out",
        "xtick.major.size": 3,
        "ytick.major.size": 3,
        "xtick.major.width": 0.7,
        "ytick.major.width": 0.7,
        "lines.solid_capstyle": "round",
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
        "savefig.dpi": 600,
        "savefig.bbox": "tight",
        "savefig.pad_inches": 0.02,
    })


def read_high_symmetry_labels(filename):
    """Legacy file readers. The plot itself uses the verified input path."""
    if filename is None or not filename.is_file():
        return [], None
    try:
        vertices, _ = path_vertices(filename.read_text(errors="replace"))
    except ValueError:
        return [], filename
    return [normalize_klabel(label) for _, label in vertices], filename


def read_high_symmetry_xcoords(filename):
    if filename is None or not filename.is_file():
        return [], None
    pattern = rf"high-symmetry point:.*?x coordinate\s+({NUMBER_PATTERN})"
    matches = re.findall(pattern, filename.read_text(errors="replace"))
    return [number(x, "高对称点横坐标") for x in matches], filename


def read_high_symmetry_points(band_input, bands_output):
    labels, source = read_high_symmetry_labels(band_input)
    coords, log = read_high_symmetry_xcoords(bands_output)
    if len(labels) != len(coords):
        labels = [""] * len(coords)
    return labels, coords, source, log


def read_fermi_energy(*filenames):
    return reference(filenames)[:2]


def read_bands(filename):
    return [tuple(zip(*block)) for block in read_blocks(filename)]


def ask_zero_reference(default="fermi"):
    choices = {
        "1": "fermi",
        "2": "cbm",
        "3": "vbm",
        "4": "none",
        "fermi": "fermi",
        "cbm": "cbm",
        "vbm": "vbm",
        "none": "none",
    }
    # Direct file execution also works outside an installed qbox package.
    if __package__:
        from ..terminal_menu import choose, enabled, numbered
    if __package__ and enabled():
        items = numbered(["Fermi level 归零", "CBM 归零", "VBM 归零", "不平移"])
        initial = next((k for k, _ in items if choices[k] == default), "1")
        key = choose("请选择能量零点", items, default=initial)
        return choices.get(key)
    print("请选择能量零点：")
    print("  1) Fermi level 归零")
    print("  2) CBM 归零")
    print("  3) VBM 归零")
    print("  4) 不平移")
    answer = input(f"直接回车使用：{default} ").strip().lower()
    if not answer:
        return default
    return choices.get(answer, default)


def _path_edges(bands, reference, *, homo=False):
    """A gapped path has a constant occupied rank even if bands.x swaps rows."""
    if not bands or reference is None or not math.isfinite(reference):
        return None, None
    kpoints = bands[0][0]
    if not len(kpoints) or any(len(energies) != len(kpoints) or list(k) != list(kpoints)
                               for k, energies in bands):
        return None, None
    rank = None
    valence, conduction = -math.inf, math.inf
    for energies in zip(*(values for _, values in bands)):
        count = 0
        for value in energies:
            if not math.isfinite(value) or (not homo and abs(value-reference) < 1e-8):
                return None, None
            if value <= reference:
                count += 1
                valence = max(valence, value)
            else:
                conduction = min(conduction, value)
        if rank is not None and count != rank:
            return None, None
        rank = count
    return (valence if math.isfinite(valence) else None,
            conduction if math.isfinite(conduction) else None)


def estimate_cbm_energy(bands, fermi_energy):
    return _path_edges(bands, fermi_energy)[1]


def estimate_vbm_energy(bands, fermi_energy):
    return _path_edges(bands, fermi_energy)[0]


def decide_zero_reference(args, fermi_energy):
    if args.zero_fermi:
        return "fermi"
    if args.no_zero_fermi:
        return "none"
    if args.zero_reference:
        return args.zero_reference
    if fermi_energy is None:
        return "none"
    if sys.stdin.isatty():
        return ask_zero_reference(default="fermi")

    print("非交互环境：默认将 Fermi level 归零。可用 --zero-reference cbm/vbm/none 调整。")
    return "fermi"


def plot_bands(bands, fermi_energy, reference_energy, reference_label, output_prefix, high_symmetry, spin_label=None, path=None):
    set_nature_style()

    fig, ax = plt.subplots(figsize=(3.35, 4.2), constrained_layout=True)

    if spin_label:
        ax.set_title(spin_label, fontsize=8)
    band_color = "#202124"
    fermi_color = "#B24A48"
    guide_color = "#8A8A8A"

    labels, xcoords = high_symmetry

    for kpoints, energies in bands:
        if reference_energy is not None:
            energies = [value - reference_energy for value in energies]
        if path:
            for section in path.slices():
                ax.plot(path.x[section], energies[section], color=band_color, linewidth=0.65)
        else:
            ax.plot(kpoints, energies, color=band_color, linewidth=0.65)

    if reference_energy is not None:
        ax.axhline(0.0, color=fermi_color, linestyle=(0, (3, 2)), linewidth=0.8)
        ax.set_ylim(-5, 5)
    elif fermi_energy is not None:
        ax.axhline(fermi_energy, color=fermi_color, linestyle=(0, (3, 2)), linewidth=0.8)
        ax.set_ylim(fermi_energy - 5, fermi_energy + 5)

    if xcoords:
        ax.set_xticks(xcoords)
        ax.set_xticklabels(labels)
        ax.set_xlim(xcoords[0], xcoords[-1])
        for xpos in xcoords:
            ax.axvline(xpos, ymin=0, ymax=1, color=guide_color, linewidth=0.45, zorder=0)
        ax.set_xlabel("")
    else:
        all_k = [k for band_k, _ in bands for k in band_k]
        if all_k:
            ax.set_xlim(min(all_k), max(all_k))
        ax.set_xlabel("Wave vector")

    if reference_energy is not None and reference_label == "fermi":
        ax.set_ylabel(r"Energy - $E_F$ (eV)")
    elif reference_energy is not None and reference_label in {"midgap", "HOMO"}:
        ax.set_ylabel(f"Energy - {reference_label} (eV)")
    elif reference_energy is not None and reference_label == "cbm":
        ax.set_ylabel("Energy - CBM (eV)")
    elif reference_energy is not None and reference_label == "vbm":
        ax.set_ylabel("Energy - VBM (eV)")
    else:
        ax.set_ylabel("Energy (eV)")

    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_linewidth(0.8)

    ax.tick_params(axis="both", which="major", pad=2, top=True, right=True)
    ax.grid(False)

    for ext in ("png", "svg"):
        dpi = 600 if ext == "png" else None
        fig.savefig(f"{output_prefix}.{ext}", dpi=dpi)

    plt.close(fig)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Plot Quantum ESPRESSO bands.dat.gnu in a Nature-style format."
    )
    parser.add_argument("-i", "--input", default=str(BANDS_FILE), help="Input bands.dat.gnu file.")
    parser.add_argument("-o", "--output", default="band_structure", help="Output filename prefix.")
    parser.add_argument("--band-input", default=None, help="pw.x input with a labelled crystal_b or tpiba_b path.")
    parser.add_argument("--bands-output", default=None, help="bands.x output log for verifying the data source.")
    parser.add_argument("--zero-reference", choices=("fermi", "cbm", "vbm", "none"), default=None, help="Energy zero reference.")
    parser.add_argument("--all-channels", action="store_true", help="Plot both collinear spin components separately.")
    parser.add_argument("--calc-prefix", help="Only use reference logs matching this QE prefix.")
    parser.add_argument("--zero-fermi", action="store_true", help="Shift Fermi level to 0 eV.")
    parser.add_argument("--no-zero-fermi", action="store_true", help="Keep absolute energy scale.")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    if args.zero_fermi and args.no_zero_fermi:
        raise SystemExit("错误：--zero-fermi 和 --no-zero-fermi 不能同时使用。")

    data = Path(args.input).resolve()
    try:
        source = Path(args.band_input).resolve() if args.band_input else find_input(data.parent)
        model = parse_namelists(source.read_text()) if source else {}
        prefix = model.get("control", {}).get("prefix", args.calc_prefix)
        if args.calc_prefix and prefix != args.calc_prefix:
            raise ValueError("能带输入的 prefix 与指定计算不一致。")
        collinear = source and len(stems(source)) == 2
        spun = [data.with_name(f"bands.{spin}.dat.gnu") for spin in ("up", "down")]
        if args.all_channels and (collinear or not source) and any(path.is_file() for path in spun):
            if not source and data.is_file():
                raise ValueError("同时存在多套能带且无法识别对应输入，请指定所需能带文件。")
            for path, spin in zip(spun, ("up", "down")):
                if not path.is_file():
                    print(f"警告：缺少 {path.name}，仅绘制现有单通道。")
                    continue
                log = path.with_name(f"bands.{spin}.out")
                plot_channel(args, path, source, log, prefix, f"Spin {spin} (single channel)", f"{args.output}_{spin}")
            return
        name = data.name.removesuffix(".dat.gnu")
        log = Path(args.bands_output) if args.bands_output else data.with_name(name + ".out")
        label = None
        if name in ("bands.up", "bands.down"):
            label = f"Spin {name.split('.')[-1]} (single channel)"
        elif collinear:
            template = data.with_name(name + ".in")
            spin = "unknown"
            if template.is_file() and template.stat().st_mtime_ns <= data.stat().st_mtime_ns:
                settings = parse_namelists(template.read_text()).get("bands", {})
                spin = {1:"up", 2:"down"}.get(settings.get("spin_component", 1), "unknown")
            label = f"Spin {spin} (single channel)"
        elif "system" not in model:
            label = "Unverified spin channel"
        plot_channel(args, data, source, log, prefix, label, args.output)
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise SystemExit(f"能带绘图失败：{exc}") from exc


def plot_channel(args, data, band_input, bands_output, prefix, spin_label, output):
    require_current_data(data)
    if spin_label:
        print(f"{data.name}：{spin_label}。不能由单通道推断整个体系的带隙。")
    sources = None
    try:
        sources = checked_sources(data, band_input, bands_output)
    except (OSError, KeyError, ValueError, TypeError) as exc:
        print(f"警告：无法核实能带与 SCF 的关联（{exc}），保留绝对能量。")
    fermi_energy, fermi_file, kind = reference([sources[1]], prefix) if sources else (None, None, None)
    if fermi_energy is not None:
        print(f"读取能量参考 {kind}：{fermi_energy:.6f} eV，来源：{fermi_file}")
    elif sources:
        print("警告：本轮 SCF 未提供能量参考，保留绝对能量。")

    bands = read_bands(data)
    zero_reference = decide_zero_reference(args, fermi_energy)
    if zero_reference is None:
        return
    requested_zero = zero_reference
    if zero_reference in {"vbm", "cbm"} and spin_label:
        print("单通道不能确定全体系带边，改用共同的 SCF 能量参考或绝对能量。")
        zero_reference = "fermi"
    path = line_path(sources[2], len(bands[0][0])) if sources else None
    labels, xcoords = [], []
    if path:
        raw, xcoords = path.ticks()
        labels = [normalize_klabel(name) for name in raw]
        print(f"高对称点与路径距离来自 {band_input}，路径为 " + " → ".join(raw))
    else:
        print("警告：缺少已核对的分段路径，使用数据文件横坐标，不附加推测的高对称点。")

    reference_energy = None
    reference_label = None
    if zero_reference == "fermi" and fermi_energy is not None:
        reference_energy = fermi_energy
        reference_label = kind
    elif zero_reference in {"cbm", "vbm"} and sources:
        # A path can miss a partially occupied pocket on the uniform mesh.
        try:
            expected_rank = checked_filling(sources, allow_spinors=True)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        precise = recorded_edges(data.parent)
        if precise is not None:
            valence, conduction = max(precise["valence"]), min(precise["conduction"])
            if conduction - valence <= 1e-7:
                raise ValueError("路径上的占据带和空带未分离。")
        elif fermi_energy is None:
            raise ValueError("旧数据缺少可核实的能量参考，不能自动选带。")
        else:
            valence, conduction = _path_edges(bands, fermi_energy, homo=(kind == "HOMO"))
            if (valence is None or any(sum(value <= fermi_energy for value in column) != expected_rank
                                       for column in zip(*(values for _, values in bands)))):
                raise ValueError("路径上的占据带数与 SCF 填充不一致，请保留绝对能量或使用 SCF 参考。")
            if zero_reference == "vbm" and kind == "HOMO":
                valence = fermi_energy
        reference_energy = conduction if zero_reference == "cbm" else valence
        if reference_energy is None:
            raise SystemExit("能带路径触及或穿过参考能量，或缺少目标带边。请选择费米能归零或保留绝对能量。")
        reference_label = zero_reference

    actual_zero = zero_reference if reference_energy is not None else "none"
    if actual_zero != requested_zero and args.all_channels:
        output = output.replace(f"_band_structure_{requested_zero}", f"_band_structure_{actual_zero}")
    plot_bands(bands, fermi_energy, reference_energy, reference_label, output, (labels, xcoords), spin_label, path)

    if reference_label == "fermi":
        print("已将 Fermi level 归零为 0 eV。")
    elif reference_label in {"midgap", "HOMO"}:
        print(f"已用 {reference_label} 归零，QE 未提供独立的费米能级。")
    elif reference_label == "cbm":
        print(f"已将 CBM 归零为 0 eV。CBM = {reference_energy:.6f} eV。")
    elif reference_label == "vbm":
        print(f"已将 VBM 归零为 0 eV。VBM = {reference_energy:.6f} eV。")
    elif fermi_energy is not None:
        print("保留绝对能量坐标，未进行能量零点平移。")

    print(f"能带图已保存为 {output}.png/.svg")


if __name__ == "__main__":
    main()
