"""postprocess.unfold plot: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    from ..io.unfold_write_input import check_results
    from .unfold_path import continuous_sections, reconstruct_k_distance, scf_reference
    import json
    import pathlib
    import sys

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    output = pathlib.Path(_argv[1])
    enk = np.loadtxt(output / "enk.dat", ndmin=2)
    wnk = np.loadtxt(output / "wnk.dat", ndmin=2)
    if enk.shape != wnk.shape:
        raise SystemExit(f"enk.dat 与 wnk.dat 形状不一致：{enk.shape} != {wnk.shape}")

    check_results(output, enk.shape[0])
    from qbox.io.qe_energy import RY_TO_EV
    energy = enk * RY_TO_EV
    fermi, kind = scf_reference(output)
    if fermi is not None:
        energy -= fermi

    metadata = json.loads((output / "unfold-metadata.json").read_text())
    nk = energy.shape[1]
    x = reconstruct_k_distance(metadata, nk)
    valid = np.isfinite(energy) & np.isfinite(wnk) & (wnk > 0)
    if not np.any(valid):
        raise SystemExit("展开数据没有正的有限谱权重")
    normalized = np.where(valid, wnk / np.max(wnk[valid]), 0)
    sections = list(continuous_sections(x))

    fig, ax = plt.subplots(figsize=(7.2, 5.4), constrained_layout=True)
    for band_energy, band_weight in zip(energy, normalized):
        mask = band_weight > 0
        visible = np.where(mask, band_energy, np.nan)
        for section in sections:
            ax.plot(x[section], visible[section], color="0.78", linewidth=0.35, zorder=1)
        ax.scatter(
            x[mask], band_energy[mask], s=2.0 + 18.0 * band_weight[mask],
            c=band_weight[mask], cmap="viridis", vmin=0.0, vmax=1.0,
            linewidths=0, alpha=0.85, zorder=2,
        )

    indices = metadata.get("tick_indices", [])
    labels = metadata.get("tick_labels", [])
    valid = [(x[int(i)], str(label)) for i, label in zip(indices, labels) if 0 <= int(i) < nk]
    if valid:
        combined = []
        for index, label in valid:
            label = r"$\Gamma$" if label.upper() == "GAMMA" else label
            if combined and abs(index - combined[-1][0]) <= 1e-12:
                previous_index, previous_label = combined.pop()
                combined.append(((previous_index + index) / 2, previous_label + "|" + label))
            else:
                combined.append((index, label))
        for index, _label in combined:
            ax.axvline(index, color="0.82", linewidth=0.6, zorder=0)
        ax.set_xticks(
            [item[0] for item in combined], [item[1] for item in combined], fontsize=8
        )
    if fermi is not None:
        ax.axhline(0.0, color="black", linewidth=0.7, linestyle="--")
    ax.set_xlim(x[0], x[-1])
    ax.set_xlabel(r"Primitive-cell k path ($\mathrm{\AA}^{-1}$)")
    label = "$E_F$" if kind == "fermi" else kind
    ax.set_ylabel(f"Energy - {label} (eV)" if fermi is not None else "Energy (eV)")
    ax.set_title("Unfolded band structure")
    fig.savefig(output / "unfold_band.png", dpi=300)
    fig.savefig(output / "unfold_band.svg")
    plt.close(fig)
    print(f"已生成 {output / 'unfold_band.png'} 和 {output / 'unfold_band.svg'}")


if __name__ == "__main__":
    main()
