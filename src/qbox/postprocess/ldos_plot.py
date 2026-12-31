import argparse
from pathlib import Path
import sys

import numpy as np

import matplotlib
import matplotlib.pyplot as plt
from matplotlib.colors import Normalize, TwoSlopeNorm

from ..io.projection_spectra import read_boxes
from ..io.projection_provenance import plot_logs
from ..io.qe_energy import occupation_edges, read_edges, reference as qe_reference


def read_fermi(paths):
    return qe_reference(paths)[:2]


def estimate_edges_from_bands(text):
    return occupation_edges(text)


def plot_boxes(ax, energy, ldos):
    """Draw a spectrum for one box and a spatial map for two or more."""
    low, high = float(ldos.min()), float(ldos.max())
    if low == high == 0:
        raise ValueError("LDOS 数据全为零，请核对能量窗和展宽。")
    if low < 0:
        print(f" LDOS 范围 [{low:.6g}, {high:.6g}] states/eV，保留负值。"
              "冷展宽和 Methfessel–Paxton 展宽可产生负值。", file=sys.stderr)
    if len(ldos) == 1:
        ax.plot(energy, ldos[0], color="#0f5caa", linewidth=1.4)
        if low < 0:
            ax.axhline(0, color="0.45", linewidth=0.7)
        ax.set_ylabel("LDOS (states/eV)")
        ax.set_title("QE LDOS — box 1")
        return
    # Draw one cell per measured box/energy, without interpolating between
    # unrelated boxes or masking weak signals with a fixed lower threshold.
    if low < 0 < high:
        cmap, norm = "RdBu_r", TwoSlopeNorm(0, vmin=low, vmax=high)
        ticks = [low, low/2, 0, high/2, high]
    else:
        cmap = "viridis_r" if low < 0 else "viridis"
        norm = Normalize(vmin=min(0, low), vmax=max(0, high))
        ticks = None
    mesh = ax.pcolormesh(energy, np.arange(1, len(ldos) + 1), ldos, shading="nearest",
                         cmap=cmap, norm=norm, rasterized=True)
    ax.set_ylabel("LDOS box index")
    ax.set_title(f"QE LDOS   [{low:.4g}, {high:.4g}] states/eV")
    ax.figure.colorbar(mesh, ax=ax, ticks=ticks, format="%.4g", label="LDOS (states/eV)")


def main(argv=None):
    matplotlib.use("Agg")
    parser = argparse.ArgumentParser(description="Plot QE projwfc.x LDOS boxes data.")
    parser.add_argument("input", help="*.pdos.ldos_boxes or *.pdos.ldos_boxes.dat")
    parser.add_argument("--output-prefix", default=None)
    parser.add_argument("--zero-reference", choices=("fermi", "cbm", "vbm", "none"), default="fermi")
    parser.add_argument("--fermi-from", nargs="*", default=[])
    args = parser.parse_args(argv)

    infile = Path(args.input)
    if not infile.is_file():
        raise SystemExit(f"找不到 LDOS 数据文件：{infile}")

    try:
        energy, _, ldos = read_boxes(infile)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if energy.size < 2:
        raise SystemExit("LDOS 谱至少需要两个能量点，请检查能量窗和 DeltaE。")

    prefix = infile.name.rpartition(".pdos.ldos_boxes")[0] or None
    if args.zero_reference != "none":
        try:
            args.fermi_from = plot_logs(infile, args.fermi_from)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise SystemExit(f"LDOS 来源检查失败：{exc}") from exc
    vbm = cbm = None
    reference = 0.0
    ref_label = "absolute"
    label = args.zero_reference.upper()
    if args.zero_reference == "fermi":
        fermi, fermi_path, kind = qe_reference(args.fermi_from, prefix)
        if fermi is None:
            raise SystemExit("未能确认参考能，请检查 PW 输出或选择绝对能量。")
        reference = fermi
        label = "FERMI" if kind == "fermi" else kind
        ref_label = f"{kind} from {fermi_path.name}"
    elif args.zero_reference in {"cbm", "vbm"}:
        try:
            vbm, cbm, edge_path = read_edges(args.fermi_from, prefix=prefix)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        target = cbm if args.zero_reference == "cbm" else vbm
        if target is None:
            raise SystemExit(f"未能从 PW 输出确认 {label}。展宽后的 LDOS 阈值无法可靠判断带边，请选择其他参考。")
        reference = target
        ref_label = f"{label} from {edge_path.name}"

    shifted_energy = energy - reference
    fig, ax = plt.subplots(figsize=(7.2, 4.8))
    try:
        plot_boxes(ax, shifted_energy, ldos)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    ax.set_xlabel("Energy (eV)" if args.zero_reference == "none" else f"Energy - {label} (eV)")
    ink = "#333333" if len(ldos) == 1 or ldos.min() < 0 < ldos.max() else "white"
    if args.zero_reference != "none" and shifted_energy[0] <= 0 <= shifted_energy[-1]:
        ax.axvline(0.0, color=ink, linewidth=0.8, alpha=0.8)
    if vbm is not None and cbm is not None and cbm > vbm:
        for edge, title in ((vbm, "VBM"), (cbm, "CBM")):
            if energy[0] <= edge <= energy[-1]:
                ax.axvline(edge - reference, color=ink, linestyle="--", linewidth=0.8)
                ax.text(edge - reference, ax.get_ylim()[1], " " + title, va="top", fontsize=8, color=ink)
    ax.text(0.99, 0.02, ref_label, transform=ax.transAxes, ha="right", va="bottom", fontsize=8,
            color="#333333", bbox={"facecolor": "white", "alpha": 0.85, "edgecolor": "none"})
    fig.text(0.5, 0.015, "For USPP/PAW, QE 7.5 box LDOS excludes augmentation contributions.",
             ha="center", fontsize=8, color="#444444")
    fig.tight_layout(rect=(0, 0.045, 1, 1))

    output_prefix = args.output_prefix or infile.with_suffix("").name
    png = Path(f"{output_prefix}.png")
    pdf = Path(f"{output_prefix}.pdf")
    fig.savefig(png, dpi=300)
    fig.savefig(pdf)
    print(f"已生成：{png}")
    print(f"已生成：{pdf}")


if __name__ == "__main__":
    main()
