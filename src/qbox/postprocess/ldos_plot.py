import argparse
import sys
from pathlib import Path

import numpy as np

import matplotlib
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap


from ..io.qe_energy import occupation_edges, read_edges, reference as qe_reference


def read_fermi(paths):
    return qe_reference(paths)[:2]


def estimate_edges_from_bands(text):
    return occupation_edges(text)


def estimate_edge_from_ldos(energy, total, fermi, edge):
    if fermi is None or total.size == 0:
        return None
    finite_total = total[np.isfinite(total)]
    if finite_total.size == 0:
        return None
    max_total = float(np.nanmax(finite_total))
    if not np.isfinite(max_total) or max_total <= 0:
        return None
    threshold = max_total * 1e-3
    if edge == "cbm":
        idx = np.where((energy >= fermi) & (total > threshold))[0]
        return float(energy[idx[0]]) if idx.size else None
    idx = np.where((energy <= fermi) & (total > threshold))[0]
    return float(energy[idx[-1]]) if idx.size else None


def matlab_parula_colormap():
    return LinearSegmentedColormap.from_list(
        "matlab_parula",
        [
            "#352a87", "#0f5cdd", "#1481d6", "#06a7c6",
            "#38b99e", "#92bf73", "#d9ba56", "#f9fb0e",
        ],
        N=256,
    )


def read_boxes(infile):
    """Return projected total and one spin-summed row per spatial box."""
    with Path(infile).open() as stream:
        header = stream.readline().lower()
    data = np.loadtxt(infile, comments="#", ndmin=2)
    if "tot_up" in header and "tot_dw" in header:
        if data.shape[1] < 7 or (data.shape[1] - 5) % 2:
            raise ValueError("自旋极化 LDOS 数据缺少配对的空间箱列")
        return data[:, 0], data[:, 3:5].sum(axis=1), (data[:, 5::2] + data[:, 6::2]).T
    if data.shape[1] < 4:
        raise ValueError("LDOS 数据列数不足，需要能量、总态密度、投影总和及至少一个空间箱")
    return data[:, 0], data[:, 2], data[:, 3:].T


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

    energy, total, ldos = read_boxes(infile)
    total = np.where(np.isfinite(total), total, np.nan)
    ldos = np.where(np.isfinite(ldos), ldos, np.nan)
    boxes = np.arange(1, ldos.shape[0] + 1)

    prefix = infile.name.split(".pdos.ldos_boxes")[0] if ".pdos.ldos_boxes" in infile.name else None
    fermi, fermi_path, kind = qe_reference(args.fermi_from, prefix)
    reference = 0.0
    ref_label = "absolute"
    if args.zero_reference == "fermi":
        if fermi is None:
            raise SystemExit("未能读取 Fermi level，无法执行 Fermi 归零。")
        reference = fermi
        ref_label = f"{kind} from {fermi_path.name}"
    elif args.zero_reference in {"cbm", "vbm"}:
        try:
            vbm, cbm, edge_path = read_edges(args.fermi_from, prefix=prefix)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        target = cbm if args.zero_reference == "cbm" else vbm
        if target is None:
            edge_path = None
            target = estimate_edge_from_ldos(energy, total, fermi, args.zero_reference)
        if target is None:
            raise SystemExit(f"未能确定 {args.zero_reference.upper()}，无法归零。")
        reference = target
        ref_label = f"{args.zero_reference.upper()} from DOS threshold" if edge_path is None else f"{args.zero_reference.upper()} from {edge_path.name}"

    shifted_energy = energy - reference

    positive_ldos = ldos[np.isfinite(ldos) & (ldos > 0)]
    if positive_ldos.size == 0:
        raise SystemExit("LDOS 数据没有有限正值；请检查 ldos.in 中是否设置了有限 degauss，并重新运行 projwfc.x。")
    vmax = float(np.nanmax(positive_ldos))
    if vmax <= 0.01:
        levels = np.linspace(0.0, vmax, 80)
    else:
        levels = np.linspace(0.01, vmax, 256)

    ldos_cmap = matlab_parula_colormap()
    ldos_cmap.set_under("white")

    fig, ax = plt.subplots(figsize=(7.2, 4.8))
    contour = ax.contourf(
        shifted_energy,
        boxes,
        ldos,
        levels=levels,
        cmap=ldos_cmap,
        extend="min",
        antialiased=True,
    )
    label = kind if args.zero_reference == "fermi" and kind != "fermi" else args.zero_reference.upper()
    ax.set_xlabel("Energy (eV)" if args.zero_reference == "none" else f"Energy - {label} (eV)")
    ax.set_ylabel("LDOS box index")
    ax.set_title("QE LDOS")
    fig.colorbar(contour, ax=ax, label="LDOS")
    ax.axvline(0.0, color="white", linewidth=0.8, alpha=0.8)
    if vbm is not None and cbm is not None and cbm > vbm:
        vbm_shifted = vbm - reference
        cbm_shifted = cbm - reference
        ax.axvline(vbm_shifted, color="white", linestyle="--", linewidth=0.8, alpha=0.9)
        ax.axvline(cbm_shifted, color="white", linestyle="--", linewidth=0.8, alpha=0.9)
        ymin, ymax = ax.get_ylim()
        ax.text(vbm_shifted, ymax, " VBM", ha="left", va="top", fontsize=8, color="white")
        ax.text(cbm_shifted, ymax, " CBM", ha="left", va="top", fontsize=8, color="white")
    ax.text(0.99, 0.02, ref_label, transform=ax.transAxes, ha="right", va="bottom", fontsize=8, color="white")
    fig.tight_layout()

    output_prefix = args.output_prefix or infile.with_suffix("").name
    png = Path(f"{output_prefix}.png")
    pdf = Path(f"{output_prefix}.pdf")
    fig.savefig(png, dpi=300)
    fig.savefig(pdf)
    print(f"已生成：{png}")
    print(f"已生成：{pdf}")


if __name__ == "__main__":
    main()
