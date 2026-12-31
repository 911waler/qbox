"""postprocess.convergence plot: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    import sys
    from pathlib import Path
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    all_path, last_path, output_prefix = _argv[1:]

    def read_data(path):
        groups = {}
        label = "SCF final energies"
        for line in Path(path).read_text().splitlines():
            if line.startswith("# "):
                label = line[2:]
            elif line.strip():
                x, y = line.split()
                groups.setdefault(label, []).append((int(x), float(y)))
        if not groups:
            raise ValueError("convergence data is empty")
        return groups

    full, tail = read_data(all_path), read_data(last_path)
    fig, axes = plt.subplots(len(full), 2, figsize=(11, 3.8 * len(full)),
                             squeeze=False, constrained_layout=True)
    for row, label in enumerate(full):
        for ax, rows, suffix in zip(axes[row], (full[label], tail[label]), ("", " / last 5")):
            x, y = zip(*rows)
            ax.plot(x, y, marker="o", linewidth=1.8, markersize=4.5, color="#185FA5")
            ax.set_xlabel("SCF cycle" if label.startswith("SCF") else "Electronic energy record")
            ax.set_ylabel("Energy relative to first point (eV)")
            ax.set_title(label + suffix, fontsize=10)
            ax.grid(True, linewidth=0.5, alpha=0.35)
    fig.savefig(output_prefix + ".png", dpi=300)
    fig.savefig(output_prefix + ".svg")


if __name__ == "__main__":
    main()
