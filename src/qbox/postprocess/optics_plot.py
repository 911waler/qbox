import argparse
import re
import sys
from pathlib import Path

from ..io.optical_pair import pair, spectrum, thickness

import numpy as np

import matplotlib
import matplotlib.pyplot as plt


def load_eps_file(path):
    try:
        data = np.asarray(spectrum(Path(path)))
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    return data[:, 0], data[:, 1:4]


def find_pair(directory, prefix):
    directory = Path(directory)
    pairs = []
    candidates = [directory / f"epsr_{prefix}.dat"] if prefix else sorted(directory.glob("epsr_*.dat"))
    for epsr in candidates:
        epsi = directory / f"epsi_{epsr.name[5:]}"
        if all(p.is_file() and p.stat().st_size for p in (epsr, epsi)):
            pairs.append((epsr, epsi))
    if len(pairs) > 1:
        raise SystemExit("目录含多组光谱，请用 --prefix 明确指定计算前缀。")
    return pairs[0] if pairs else (None, None)


def sanitize_label(text):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_")


def compute_quantity(kind, energy_ev, eps1, eps2, thickness_nm):
    # Complex sqrt obtains the smaller component by division. Subtracting
    # nearly equal real numbers would round weak absorption down to zero.
    index = np.sqrt(eps1 + 1j * eps2)
    # Keep 2*n*kappa = Im(epsilon). Negative spectral weights are diagnostic,
    # not a positive absorption peak. Never turn them into one via abs().
    n, kappa = index.real, index.imag

    if kind == "dielectric":
        return eps1, eps2, "epsilon", "Dielectric function"
    if kind == "n":
        return n, None, "n", "Refractive index"
    if kind == "kappa":
        return kappa, None, "kappa", "Extinction coefficient"
    if kind in ("alpha", "absorptance"):
        # alpha = 2 omega kappa / c. For photon energy E in eV:
        # omega = E*e/hbar, alpha[cm^-1] = 2*E[eV]*e*kappa/(hbar*c*100).
        if np.any(energy_ev < 0):
            raise ValueError("吸收光谱需要非负光子能量")
        alpha_cm = 2.0 * energy_ev[:, None] * 1.602176634e-19 * kappa / (1.054571817e-34 * 299792458.0 * 100.0)
        if kind == "alpha":
            return alpha_cm, None, "alpha_cm-1", "Absorption coefficient (cm$^{-1}$)"
        if np.any(alpha_cm < 0):
            raise ValueError("存在负吸收系数，不能推算被动样品的单程吸收率。请先核对介电虚部、展宽及 k 网格。")
        thickness_nm = thickness(thickness_nm)
        thickness_cm = thickness_nm * 1.0e-7
        absorptance = -np.expm1(-alpha_cm * thickness_cm)
        return absorptance, None, f"absorptance_{str(thickness_nm).removesuffix('.0')}nm", "Absorptance"
    if kind == "reflectance":
        reflectance = ((n - 1.0) ** 2 + kappa ** 2) / ((n + 1.0) ** 2 + kappa ** 2)
        return reflectance, None, "reflectance", "Normal-incidence reflectance"
    raise SystemExit(f"未知绘图类型：{kind}")


def add_average(values):
    avg = values.mean(axis=1, keepdims=True)
    return np.hstack([values, avg])


def plot_lines(energy, values, ylabel, title, output_prefix, second_values=None):
    labels = ["x", "y", "z", "avg"]
    fig, ax = plt.subplots(figsize=(7.2, 4.8))
    for idx, label in enumerate(labels):
        ax.plot(energy, values[:, idx], label=label, linewidth=1.4 if label == "avg" else 1.0)
    if second_values is not None:
        for idx, label in enumerate(labels):
            ax.plot(energy, second_values[:, idx], linestyle="--", label=f"{label} imag", linewidth=1.0)
        ylabel = "epsilon"
    ax.set_xlabel("Photon energy (eV)")
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    ax.grid(True, alpha=0.25)
    ax.legend(frameon=False, ncol=2)
    fig.tight_layout()
    png = Path(f"{output_prefix}.png")
    svg = Path(f"{output_prefix}.svg")
    fig.savefig(png, dpi=300)
    fig.savefig(svg)
    print(f"已生成：{png}")
    print(f"已生成：{svg}")


def main(argv=None):
    matplotlib.use("Agg")
    parser = argparse.ArgumentParser(description="Plot optical quantities from QE epsilon.x epsr/epsi data.")
    parser.add_argument("--directory", default=".", help="Directory containing epsr_*.dat and epsi_*.dat")
    parser.add_argument("--prefix", default="", help="QE prefix used in epsr_PREFIX.dat / epsi_PREFIX.dat")
    parser.add_argument("--kind", required=True, choices=("dielectric", "n", "kappa", "alpha", "absorptance", "reflectance"))
    parser.add_argument("--thickness-nm", type=thickness, default=100.0, help="Thickness for absorptance A=1-exp(-alpha*d), nm")
    parser.add_argument("--allow-unverified", action="store_true",
                        help="已人工核对缺少来源清单的旧光谱，图中保留标记")
    parser.add_argument("--output-prefix", default=None)
    args = parser.parse_args(argv)

    epsr_path, epsi_path = find_pair(args.directory, args.prefix)
    if epsr_path is None:
        raise SystemExit(f"未在 {args.directory} 找到 epsr_*.dat 和 epsi_*.dat 配对文件。")

    prefix = epsr_path.stem[5:]
    try:
        verified = pair("plot", args.directory, prefix)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"光谱来源核对失败：{exc}") from exc
    if not verified and not args.allow_unverified:
        raise SystemExit("没有配对记录，请人工核对后使用 --allow-unverified")
    energy_r, eps1 = load_eps_file(epsr_path)
    energy_i, eps2 = load_eps_file(epsi_path)
    if energy_r.shape != energy_i.shape or not np.array_equal(energy_r, energy_i):
        raise SystemExit("epsr 和 epsi 的能量网格不一致。")

    negative = np.any(eps2 < 0)
    if negative:
        print("警告：存在负介电虚部，保留原符号。请核对展宽和 k 网格，不能据此认定光学增益。", file=sys.stderr)
    try:
        primary, secondary, suffix, ylabel = compute_quantity(args.kind, energy_r, eps1, eps2, args.thickness_nm)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    primary = add_average(primary)
    if secondary is not None:
        secondary = add_average(secondary)
    output_prefix = args.output_prefix or str(Path(args.directory) / f"{prefix}_{sanitize_label(suffix)}")
    title = f"{prefix} {ylabel}"
    if negative:
        title += " [negative Im(epsilon)]"
    if args.kind == "absorptance":
        title += f" (d = {args.thickness_nm} nm)"
    if not verified:
        title += " [no run record]"
    plot_lines(energy_r, primary, ylabel, title, output_prefix, secondary)


if __name__ == "__main__":
    main()
