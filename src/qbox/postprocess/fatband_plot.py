"""Dominant-channel fat bands and optional uniform-mesh PDOS."""
import re

import matplotlib
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import MultipleLocator, MaxNLocator
import numpy as np

from .band_plot import set_nature_style


COLORS = ["#1035df", "#e51916", "#008d41", "#8542b0", "#c87805", "#078c9b",
          "#ac456a", "#594027", "#384963", "#5b8812"]


def averaged_weights(weights, energy):
    """Only the display uses subspace means. Keep the input array intact."""
    result = weights.copy()
    for k, row in enumerate(energy):
        near = np.flatnonzero(np.abs(np.diff(row)) <= 1e-4)
        if not near.size:
            continue
        for run in np.split(near, np.flatnonzero(np.diff(near) > 1) + 1):
            part = slice(run[0], run[-1] + 2)
            result[:, k, part] = weights[:, k, part].mean(axis=1, keepdims=True)
    return result


def _palette(groups):
    palette = list(COLORS[:len(groups)])
    if len(groups) > len(palette):
        palette.extend(matplotlib.colors.to_hex(c) for c in
                       plt.get_cmap("turbo")(np.linspace(0, 1, len(groups) - len(palette))))
    # Keep the reference perovskite colors when these channels are present.
    preferred = {"C:p": 0, "I:p": 1, "Br:p": 1, "Cl:p": 1, "Pb:p": 2, "Pb:s": 3}
    reserved = {}
    for group in groups:
        if group in preferred and COLORS[preferred[group]] not in reserved.values():
            reserved[group] = COLORS[preferred[group]]
    remaining = iter(c for c in COLORS + palette[len(COLORS):] if c not in reserved.values())
    return [reserved[g] if g in reserved else next(remaining) for g in groups]


def energy_span(run):
    report = run.report
    if report["reference"] == "absolute":
        return float(np.max(np.abs(run.data.energies))) + .5
    # The midpoint of the union need not be the midpoint of the path.
    offsets = [abs(item[key] - report["zero_eV"]) for item in report["samples"].values()
               for key in ("occupied_max_eV", "empty_min_eV")]
    return max(2.5, max(offsets, default=0.) + .8)


def _sampling_note(report):
    if "mesh" not in report["samples"] and "scf_occupations" not in report:
        return ""
    if report.get("alignment_warning"):
        return "No resolved gap on combined samples"
    return f'Combined gap {report["sampled_gap_eV"]:.3f} eV'


def _draw_row(row, run, spin, palette, span, dos_max=None):
    data, report, edges, dos = run.data, run.report, run.edges, run.dos
    x, ticks, labels, segments = run.axis
    zero, label, gap = report["zero_eV"], report["reference"], report["path_gap_eV"]
    ns = len(data.energies)
    ax = row[0]
    energy = data.energies[spin] - zero
    weights = averaged_weights(data.weights[:, spin], energy)
    selected = (energy.min(axis=0) <= span) & (energy.max(axis=0) >= -span)
    for part in segments:
        ax.plot(x[part], energy[part][:, selected], color="#23262b", lw=.45, zorder=1)
    k, band = np.where(np.abs(energy) <= span)
    visible = weights[:, k, band]
    dominant = np.argmax(visible, axis=0)
    ax.scatter(x[k], energy[k, band], s=(5.6 * visible.max(axis=0))**2,
               c=np.asarray(palette)[dominant], edgecolor="none", zorder=2)
    ax.set_xlim(-.015 * x[-1], 1.015 * x[-1])
    ax.set_xticks(ticks, labels if any(labels) else [f"{v:.2f}" for v in ticks], fontsize=8)
    ax.grid(axis="x", lw=.5, ls="--", color="#a1a8b2")
    ax.set_ylim(-span, span)
    if report.get("no_empty_band") or any(value < zero + span for value in report.get("upper_limit_eV", {}).values()):
        note = "No empty bands in one or more channels" if report["no_empty_band"] else "Limited upper band coverage"
        ax.text(.99, .98, note, ha="right", va="top", transform=ax.transAxes, fontsize=7,
                color="#8b3200", bbox=dict(fc="white", ec="none", alpha=.9, pad=1))
    ax.tick_params(axis="y", labelsize=8)
    ax.set_ylabel("Energy (eV)" if label == "absolute" else
                  rf"$E - E_{{\mathrm{{{label}}}}}$ (eV)", fontsize=9)
    if dos_max is not None and span <= 3.5:
        ax.yaxis.set_major_locator(MultipleLocator(.5))
        ax.yaxis.set_minor_locator(MultipleLocator(.1))
    if ns > 1:
        ax.text(.015, .955, ("Spin up", "Spin down")[spin], transform=ax.transAxes,
                va="top", fontsize=8, bbox=dict(fc="white", ec="none", pad=1))
    for name, (s, i, b) in (edges or {}).items():
        if s != spin:
            continue
        at = (x[i], energy[i, b])
        dx = -16 if x[i] > .78 * x[-1] else 16
        dy = 10 if name == "VBM" else -10
        if gap < 1.95:
            dy = -dy
        ax.scatter(*at, s=38, facecolor="none", edgecolor="#15171a", lw=.7, zorder=3)
        ax.annotate(("Path " if dos is not None else "") + name, at, xytext=(dx, dy), textcoords="offset points",
                    ha="left" if dx > 0 else "right", va="center", fontsize=7.5,
                    arrowprops=dict(arrowstyle="-", lw=.6, shrinkB=4),
                    bbox=dict(fc="white", ec="none", pad=.7), zorder=4)
    if dos is not None:
        grid, curves = dos
        pd = row[1]
        show = np.abs(grid - zero) <= span + .01
        y = grid[show] - zero
        total = curves[spin, 0, show]
        pd.fill_betweenx(y, 0, total, color="#e3e6eb")
        pd.plot(total, y, color="#959ca7", lw=.6)
        for curve, color in zip(curves[spin, 2:], palette):
            pd.plot(curve[show], y, color=color, lw=.85)
        pd.set_xlim(0, dos_max or max(float(total.max(initial=0)) * 1.06, .01))
        pd.tick_params(axis="y", which="both", left=False, labelleft=False)
        pd.tick_params(axis="x", labelsize=7)
        pd.set_xlabel(r"DOS (states eV$^{-1}$ cell$^{-1}$)", fontsize=8)
    if label != "absolute":
        for panel in row:
            panel.axhline(0., color="#313840", lw=.6, ls="--")


def plot(target, run):
    plt.switch_backend("Agg")
    set_nature_style()
    report, dos = run.report, run.dos
    groups = report["groups"]
    palette = _palette(groups)
    span, ns = energy_span(run), len(run.data.energies)
    x, gap = run.axis[0], report["path_gap_eV"]
    ratio = [3.2, 1] if dos is not None else [1]
    legends = [Line2D([], [], color=c, lw=1., marker="o", ms=4.5, label=name)
               for name, c in zip(groups, palette)]
    if dos is not None:
        legends.append(Patch(fc="#e3e6eb", ec="#959ca7", label="Total DOS"))
    cols = min(6, len(legends))
    header = .48 + .20 * int(np.ceil(len(legends) / cols))
    height = 3.2 * ns + header
    fig, axes = plt.subplots(ns, len(ratio), squeeze=False, sharey=True,
                             figsize=(7.2, height), gridspec_kw={"width_ratios": ratio})
    try:
        fig.subplots_adjust(top=1 - header / height, left=.097, right=.97,
                            bottom=.46 / height, wspace=.05, hspace=.27)
        title = "Fatband + PDOS" if dos is not None else "Fatband"
        if report["soc"]:
            title += "   /   SOC"
        fig.text(.097, 1 - .19 / height, title, fontsize=11, weight="bold", va="center")
        note = f'{len(x)} k points'
        if gap is not None:
            note += f"     Path gap = {gap:.3f} eV"
        if detail := _sampling_note(report):
            note = (f"Path gap {gap:.3f} eV     " if gap is not None else "") + detail
        fig.text(.97, 1 - .19 / height, note, fontsize=9, ha="right", va="center")
        fig.legend(handles=legends, loc="upper center", ncol=cols, frameon=False,
                   bbox_to_anchor=(.53, 1 - .29 / height), fontsize=8, columnspacing=1.25)
        for spin, row in enumerate(axes):
            _draw_row(row, run, spin, palette, span)
        for suffix in ("png", "pdf"):
            fig.savefig(target / f"fatband.{suffix}", dpi=450, pad_inches=.055)
    finally:
        plt.close(fig)


def _gap_label(run):
    detail = _sampling_note(run.report)
    if not run.edges:
        return detail
    x, ticks, labels, _ = run.axis
    sites = []
    for key in ("VBM", "CBM"):
        i = run.edges[key][1]
        # A joined X|M tick represents two distinct endpoints.
        label = next((name for tick, name in zip(ticks, labels) if tick == x[i]), "")
        sites.append(label if label and "|" not in label else f"k {i + 1}")
    path = f'Path gap {run.report["path_gap_eV"]:.3f} eV ({sites[0]} → {sites[1]})'
    return "    ·    ".join(filter(None, (path, detail)))


def plot_comparison(target, off, on, span=None):
    """Two aligned Fatband/PDOS rows with independent energy references."""
    plt.switch_backend("Agg")
    set_nature_style()
    runs = (off, on)
    span = span or max(energy_span(run) for run in runs)
    groups = off.report["groups"]
    palette = _palette(groups)
    handles = [Line2D([], [], color=c, lw=1., marker="o", ms=4.6, label=g.replace(":", " "))
               for c, g in zip(palette, groups)]
    total = Patch(fc="#e3e6eb", ec="#959ca7", lw=.7, label="Total DOS")
    peaks = []
    for run in runs:
        grid, curves = run.dos
        visible = np.abs(grid - run.report["zero_eV"]) <= span + .01
        peaks.append(curves[0, :, visible].max(initial=0))
    limit = max(.01, 1.06 * max(peaks))
    dos_ticks = MaxNLocator(nbins=5, steps=(1, 2, 2.5, 3, 4, 5, 6, 8, 10)).tick_values(0, limit)
    dos_max = dos_ticks[-1]
    cols = min(7, len(groups))
    while cols > 1 and sum(max(map(len, groups[i::cols])) + 6 for i in range(cols)) > 80:
        cols -= 1
    lines = int(np.ceil(len(groups) / cols))
    width, height = 183., 209. + 12. * (lines - 1)
    fig = plt.figure(figsize=(width / 25.4, height / 25.4))
    try:
        for i, run in enumerate(runs):
            top = height - 10. - i * height / 2
            bottom = height / 2 * (1 - i) + 12.
            report = run.report
            # A small gap has no room for a legend or an edge annotation.
            gap_note = _gap_label(run)
            gap = report["sampled_gap_eV"] or 0
            inside = lines == 1 and gap >= .52 * span
            reserve = 0 if inside else 6. * lines + (7. if gap_note else 1.)
            h = top - bottom - reserve
            ax = fig.add_axes([14.2/width, bottom/height, 118./width, h/height])
            pd = fig.add_axes([134.8/width, bottom/height, 44.3/width, h/height], sharey=ax)
            _draw_row((ax, pd), run, 0, palette, span, dos_max)
            pd.set_xticks(dos_ticks)
            header = (top + 4.6) / height
            fig.text(4.4/width, header, "ab"[i], fontsize=11, weight="bold", va="center")
            xc = report["functional"]
            xc = "PBEsol" if xc.upper() == "PBESOL" else xc
            title = "With SOC" if i else "Without SOC"
            if xc and len(xc) <= 10:
                title = xc + (" + SOC" if i else " without SOC")
            prefix = report["prefix"]
            if len(prefix) > 19:
                prefix = prefix[:18] + "…"
            elif re.fullmatch(r"(?:[A-Z][a-z]?\d*)+", prefix):
                prefix = re.sub(r"(\d+)", r"$_{\1}$", prefix)
            fig.text(14.2/width, header, f"{prefix}    /    {title}", fontsize=9.8,
                     weight="bold", va="center")
            mesh = " × ".join(str(n) for n in report["mesh"][:3])
            desc = f'QE    ·    {report["path_points"]} k points    ·    {mesh} PDOS'
            fig.text(179.1/width, header, desc, fontsize=8.2, ha="right", va="center", color="#444952")
            shift = min(.086, .21 * gap / (2 * span))
            legend_y = .5 + shift if inside else 1 + 3.2 * lines / h
            opts = dict(loc="center", bbox_to_anchor=(.5, legend_y), fontsize=8.2,
                        handlelength=1.3, handletextpad=.45, borderpad=.24, frameon=True,
                        facecolor="white", edgecolor="none", framealpha=1, fancybox=False)
            ax.legend(handles=handles, ncol=cols, columnspacing=1., **opts)
            pd.legend(handles=[total], **opts)
            if gap_note:
                gap_y = .5 - shift if inside else 1 + (6. * lines + 3.6) / h
                ax.text(.5, gap_y, gap_note, transform=ax.transAxes, ha="center",
                        va="center", fontsize=8.7, bbox=dict(fc="white", ec="none", pad=1.5))
        for suffix in ("png", "pdf", "svg"):
            fig.savefig(target / f"Fatband_PDOS_comparison.{suffix}", dpi=450, pad_inches=.075)
    finally:
        plt.close(fig)
