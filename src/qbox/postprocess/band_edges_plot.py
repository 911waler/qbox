"""postprocess.band edges plot: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    from ..io.band_path import line_path, read_blocks
    from ..io.band_sources import checked_sources, find_input
    from pathlib import Path

    import matplotlib as mpl
    import matplotlib.pyplot as plt

    bands_file = Path(_argv[1])
    vbm_file = Path(_argv[2])
    cbm_file = Path(_argv[3])
    output_prefix = _argv[4]
    bands_out = Path(_argv[5])

    mpl.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans", "sans-serif"],
        "font.size": 7,
        "axes.labelsize": 7,
        "xtick.labelsize": 6,
        "ytick.labelsize": 6,
        "legend.fontsize": 6,
        "axes.linewidth": 0.8,
        "svg.fonttype": "none",
        "savefig.dpi": 600,
        "savefig.bbox": "tight",
        "savefig.pad_inches": 0.02,
    })

    bands = read_blocks(bands_file)
    vbm, cbm = (read_blocks(p, common=False) if p.is_file() else [] for p in (vbm_file, cbm_file))
    path = None
    try:
        source = find_input(bands_file.parent)
        checked_sources(bands_file, source, bands_out)
        path = line_path(source, len(bands[0]))
    except (OSError, KeyError, ValueError, TypeError) as exc:
        print(f"警告：无法核实路径（{exc}），沿用文件横坐标。")

    fig, ax = plt.subplots(figsize=(3.35, 4.2), constrained_layout=True)
    if len(_argv) > 6 and _argv[6] == "2":
        ax.set_title("Path envelopes at a manual reference", fontsize=8)
    def plot(blocks, color, width, order, label=None):
        for block in blocks:
            if path and (len(block) != len(path.x) or any(
                    abs(a[0] - b[0]) > 5.1e-7 for a, b in zip(block, bands[0]))):
                raise ValueError("带边数据与能带路径不匹配")
            x, y = zip(*block)
            for section in path.slices() if path else (slice(None),):
                ax.plot((path.x if path else x)[section], y[section], color=color,
                        linewidth=width, label=label, zorder=order)
                label = None

    plot(bands, "#B8B8B8", .45, 1)
    plot(vbm, "#C43B3B", 1.25, 3, "VBM.dat")
    plot(cbm, "#1F5AA6", 1.25, 4, "CBM.dat")
    xcoords = path.ticks()[1] if path else []
    if xcoords:
        ax.set_xlim(xcoords[0], xcoords[-1])
        ax.set_xticks(xcoords)
        ax.set_xticklabels([""] * len(xcoords))
        for xpos in xcoords:
            ax.axvline(xpos, color="#8A8A8A", linewidth=0.4, zorder=0)
    else:
        all_x = [x for block in bands for x, _ in block]
        if all_x:
            ax.set_xlim(min(all_x), max(all_x))

    edge_values = [y for block in vbm + cbm for _, y in block]
    if edge_values:
        ymin = min(edge_values) - 1.0
        ymax = max(edge_values) + 1.0
        if ymin < ymax:
            ax.set_ylim(ymin, ymax)

    ax.set_xlabel("Wave vector")
    ax.set_ylabel("Energy (eV)")
    ax.legend(frameon=False, loc="best")
    ax.tick_params(axis="both", which="major", pad=2, top=True, right=True)
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_linewidth(0.8)

    for ext in ("png", "svg"):
        fig.savefig(f"{output_prefix}.{ext}", dpi=600 if ext == "png" else None)
    plt.close(fig)
    print(f"已生成 VBM/CBM 叠加能带图：{output_prefix}.png/.svg")


if __name__ == "__main__":
    main()
