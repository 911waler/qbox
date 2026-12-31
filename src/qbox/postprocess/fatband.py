"""Stream QE 7 atomic_proj.xml in native (spin, k, band) order."""
import csv
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import TYPE_CHECKING
import xml.etree.ElementTree as ET

from qbox.io.band_count import total_moment, unpaired_spinor, uses_spinors
from qbox.io.band_path import k_card, mesh_size, path_slices, path_ticks, path_vertices
from qbox.io.fatband import projection_file
from qbox.io.qe_energy import RY_TO_EV, reference
from qbox.io.kpath import load_qe_snapshot
from qbox.io.wannier_inputs import parse_namelists
from .fatband_checks import check_component, check_inputs, check_log, printed_components, projection_integrity, scf_evidence


if TYPE_CHECKING:
    from numpy import ndarray


_STATE = re.compile(
    r"state\s*#\s*(\d+):\s*atom\s*(\d+)\s*\(\s*([^\s)]+)\s*\),"
    r"\s*wfc\s*\d+\s*\([^)]*?\bl\s*=\s*(\d+)"
)


@dataclass
class ProjectionData:
    points: "ndarray"
    energies: "ndarray"
    weights: "ndarray"
    total: "ndarray"
    k_weights: "ndarray"
    electrons: float


def orbital_groups(log, selection, labels=None):
    """Map each projector to zero or more requested sums, without renormalizing."""
    states = {}
    with log.open(errors="replace") as handle:
        for line in handle:
            match = _STATE.search(line)
            if match:
                index, atom, species, angular = match.groups()
                if int(index) in states or int(angular) >= len("spdfghi"):
                    raise ValueError(f"无效的投影态：{line.strip()}")
                if labels is not None and (not 1 <= int(atom) <= len(labels) or labels[int(atom)-1] != species):
                    raise ValueError(f"{log.name} 第 {atom} 个原子物种与 SCF 结构不符")
                states[int(index)] = (species, "#" + atom, "spdfghi"[int(angular)])
            elif states and line.lstrip().startswith("k ="):
                break
    if not states or sorted(states) != list(range(1, len(states) + 1)):
        raise ValueError("projwfc.out 缺少完整的 state # 轨道表")
    if selection:
        groups = [item.strip() for item in selection.split(",")]
    else:
        groups = list(dict.fromkeys(f"{s}:{l}" for s, _, l in states.values()))
    membership = {index: [] for index in states}
    for i, group in enumerate(groups):
        name, sep, formula = group.partition("=")
        if sep and not re.fullmatch(r"[\w.-]+", name):
            raise ValueError(f"无效的投影组名称：{name!r}")
        groups[i] = name
        for term in (formula if sep else name).split("+"):
            site, colon, orbital = term.partition(":")
            interval = re.fullmatch(r"#(\d+)-(\d+)", site)
            if interval:
                start, end = map(int, interval.groups())
                if not 1 <= start <= end <= max(int(a[1:]) for _, a, _ in states.values()):
                    raise ValueError(f"无效的原子范围：{term}")
                sites = {f"#{n}" for n in range(start, end + 1)}
            else:
                sites = {site}
            matches = [index for index, (species, atom, angular) in states.items()
                       if (species in sites or atom in sites) and (not colon or orbital == angular)]
            if not matches:
                raise ValueError(f"未匹配投影项 {term!r}，请核对 projwfc.out 中的物种、原子编号和轨道")
            for index in matches:
                if i not in membership[index]:
                    membership[index].append(i)
    if len(set(groups)) != len(groups):
        raise ValueError("投影组名称不能重复")
    return groups, membership


def read_projections(filename, groups, membership, nk, log=None):
    """Accumulate |Re + i Im|² per group, retaining only one k-point block."""
    import numpy as np

    def numbers(element, count):
        values = np.asarray((element.text or "").split(), dtype=float)
        if values.size != count or not np.isfinite(values).all():
            raise ValueError(f"无效的 {element.tag} 数据，应有 {count} 个有限数值")
        return values

    components = printed_components(log, len(membership)) if log else iter(())
    block = 0
    phase = "HEADER"
    for _, node in ET.iterparse(filename):
        tag = node.tag
        if tag == "HEADER" and phase == "HEADER":
            nb = int(node.attrib["NUMBER_OF_BANDS"])
            ns = int(node.attrib["NUMBER_OF_SPIN_COMPONENTS"])
            if (nb <= 0 or ns not in (1, 2) or int(node.attrib["NUMBER_OF_K-POINTS"]) != nk
                    or int(node.attrib["NUMBER_OF_ATOMIC_WFC"]) != len(membership)):
                raise ValueError("XML 的能带、K 点、自旋或轨道数与输入和日志不符")
            electrons = float(node.attrib["NUMBER_OF_ELECTRONS"])
            kpoints = np.empty((nk, 3))
            k_weights = np.empty((ns, nk))
            total = np.zeros((ns, nk, nb))
            energies = np.empty((ns, nk, nb))
            weights = np.zeros((len(groups), ns, nk, nb))
            phase = "K-POINT"
        elif tag == "K-POINT" and phase == "K-POINT":
            spin, k = divmod(block, nk)
            if spin >= ns:
                raise ValueError("XML 存在多余的 K 点")
            k_weights[spin, k] = float(node.attrib["Weight"])
            vector = numbers(node, 3)
            if spin and not np.allclose(kpoints[k], vector, atol=1e-9, rtol=0):
                raise ValueError("上下自旋 K 点顺序不一致")
            kpoints[k] = vector
            phase = "E"
        elif tag == "E" and phase == "E":
            energies[spin, k] = numbers(node, nb) * RY_TO_EV
            seen = set()
            printed = next(components, None)
            phase = "PROJS"
        elif tag == "ATOMIC_WFC" and phase == "PROJS":
            index = int(node.attrib["index"])
            if (index in seen or index not in membership
                    or int(node.attrib["spin"]) != spin + 1):
                raise ValueError("XML 投影态编号或自旋顺序错误")
            seen.add(index)
            coeff = numbers(node, 2 * nb).reshape(nb, 2)
            power = np.einsum("ij,ij->i", coeff, coeff)
            check_component(log, block, index, power, printed)
            total[spin, k] += power
            for group in membership[index]:
                weights[group, spin, k] += power
        elif tag == "PROJS" and phase == "PROJS":
            if len(seen) != len(membership):
                raise ValueError("XML 投影态不完整")
            block += 1
            phase = "K-POINT"
        elif tag in {"HEADER", "K-POINT", "E", "PROJS", "ATOMIC_WFC"}:
            raise ValueError(f"XML 格式错误，预期 {phase}，得到 {tag}")
        node.clear()
    if phase != "K-POINT" or block != ns * nk:
        raise ValueError("XML 投影数据不完整")
    if not np.isfinite(electrons) or electrons <= 0:
        raise ValueError("无效的电子数")
    if not np.isfinite(total).all() or np.max(total) > 1.001:
        raise ValueError("投影权重之和异常，请检查投影基和 XML 文件")
    return ProjectionData(kpoints, energies, weights, total, k_weights, electrons)


def energy_reference(scf, *, allow_homo=True):
    """A Fermi level can serve a metal. An overlapping sample has no midgap."""
    value, _, kind = reference([scf])
    if kind == "fermi":
        return value, "F"
    if allow_homo and kind == "HOMO":
        return value, "HOMO"
    return 0., "absolute"


def path_axis(points, vertices, breaks):
    import numpy as np
    from .band_plot import normalize_klabel

    steps = np.linalg.norm(np.diff(points, axis=0), axis=1)
    steps[breaks] = 0.
    x = np.r_[0., steps.cumsum()]
    if x[-1] <= 0:
        raise ValueError("K 路径没有可绘制的连续区段")
    raw, ticks = path_ticks(x, vertices)
    labels = [normalize_klabel(name) for name in raw]
    return x, ticks, labels, list(path_slices(len(points), breaks))


_EDGE_TOL = 1e-4  # eV. Reject touches and unresolved separations.


def _manifold(data, system):
    """Signed separation for the declared fixed filling, even for overlap."""
    import numpy as np

    if (str(system.get("occupations", "fixed")).lower() != "fixed"
            or unpaired_spinor(system, data.electrons)):
        return None
    ns, _, nb = data.energies.shape
    if ns == 2:
        moment = total_moment(system)
        if moment is None:
            return None
        counts = [(data.electrons + sign * moment) / 2 for sign in (1, -1)]
    else:
        counts = [data.electrons / (1 if uses_spinors(system) else 2)]
    if any(not (0 <= round(n) < nb and abs(n - round(n)) < 1e-6) for n in counts):
        return None
    # Reduce occupied / empty slices separately. Avoid two padded 3D arrays.
    occupied, empty = [], []
    for spin, count in enumerate(counts):
        rank = round(count)
        values = data.energies[spin]
        if rank and np.any(values[:, :rank].max(axis=1) > values[:, rank:].min(axis=1) + _EDGE_TOL):
            raise ValueError("投影能带顺序与固定占据带序不符，不能按带号标注带边")
        for start, stop, reduce, rows in ((0, rank, np.argmax, occupied), (rank, nb, np.argmin, empty)):
            if start == stop:  # A fully polarized fixed filling can have an empty spin channel.
                continue
            k, band = divmod(int(reduce(values[:, start:stop])), stop - start)
            rows.append((float(values[k, band + start]), (spin, k, band + start)))
    if not occupied:
        return None
    val, v_index = max(occupied, key=lambda row: row[0])
    cond, c_index = min(empty, key=lambda row: row[0])
    return dict(occupied_max_eV=val, empty_min_eV=cond, separation_eV=cond - val,
                occupied_index=v_index, empty_index=c_index)


def _positive_gap(bounds):
    if bounds and bounds["separation_eV"] > _EDGE_TOL:
        return bounds["separation_eV"]
    return None


def _indices(bounds):
    if _positive_gap(bounds) is None:
        return None
    return {"VBM": bounds["occupied_index"], "CBM": bounds["empty_index"]}


def band_edges(data, system):
    """Return edge indices only for separated manifolds on this sample."""
    return _indices(_manifold(data, system))


def _sampled_levels(path, mesh, scf, evidence=None):
    """Extrema over the union, including gaps between different samples."""
    samples = {name: item for name, item in (("path", path), ("mesh", mesh)) if item}
    levels = dict(path_gap_eV=_positive_gap(path), mesh_gap_eV=_positive_gap(mesh),
                  sampled_gap_eV=None, samples=samples, edge_index_order="spin,k,band (zero-based)")
    if samples:
        val = max(item["occupied_max_eV"] for item in samples.values())
        cond = min(item["empty_min_eV"] for item in samples.values())
        scope = "+".join(samples)
        unresolved = False
        if evidence is not None:
            levels["scf_occupations"] = evidence
            unresolved = bool(evidence.get("error") and not evidence.get("occupied_only"))
            if not unresolved:
                val = max(val, evidence["vbm_eV"])
                cond = min(cond, evidence.get("cbm_eV", cond))
                scope += "+SCF(VBM)" if evidence.get("occupied_only") else "+SCF"
        levels.update(sampled_occupied_max_eV=val, sampled_empty_min_eV=cond,
                      sampled_separation_eV=cond-val)
        if unresolved:
            levels["alignment_warning"] = "SCF 占据无法证实共同带隙：" + evidence["error"]
        elif cond - val > _EDGE_TOL:
            levels.update(sampled_gap_eV=cond - val, reference="mid", zero_eV=(val + cond) / 2,
                          reference_scope=scope)
            return levels
        else:
            levels["alignment_warning"] = "固定带数的占据与空态在采样点上交叠或间隔过小，不能用路径中点归零。"
    zero, label = energy_reference(scf, allow_homo=not samples)
    levels.update(reference=label, zero_eV=zero, reference_scope="absolute" if label == "absolute" else "SCF")
    return levels


def write_edges(target, groups, data, edges, zero):
    import numpy as np

    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["edge", "spin", "k_index", "band", "kx", "ky", "kz", "degeneracy",
                         "energy_eV", "relative_eV", "sum_projection", *groups,
                         *(f"{name}_fraction" for name in groups)])
        for name, (s, k, b) in edges.items():
            energy = data.energies[s, k, b]
            near = np.abs(data.energies[s, k] - energy) <= 1e-4
            total = data.total[s, k, near].mean()
            weights = data.weights[:, s, k][:, near].mean(axis=1)
            fractions = weights / total if total > 1e-12 else [""] * len(groups)
            writer.writerow([name, s + 1, k + 1, b + 1, *data.points[k], int(near.sum()),
                             energy, energy - zero, total, *weights, *fractions])


def mesh_dos(mesh, spinor):
    """Gaussian DOS in states/(eV cell) using only the uniform grid."""
    import numpy as np

    ns, nk, nb = mesh.energies.shape
    if not (np.isfinite(mesh.k_weights).all() and (mesh.k_weights > 0).all()
            and np.allclose(mesh.k_weights, mesh.k_weights[0, 0], atol=1e-12, rtol=1e-6)):
        raise ValueError("PDOS 需要完整等权的均匀 K 点网格")
    step, delta = .005, .005 * RY_TO_EV
    factor = 1 if spinor or ns == 2 else 2
    low, high = np.floor(mesh.energies.min() - 1), np.ceil(mesh.energies.max() + 1)
    grid = np.arange(round((high - low) / step) + 1) * step + low
    result = np.zeros((ns, 2 + len(mesh.weights), len(grid)))
    shifts = np.arange(-int(8 * delta / step), int(8 * delta / step) + 1)
    for s in range(ns):
        values = mesh.energies[s].ravel()
        channels = np.vstack([np.ones(nk * nb), mesh.total[s].ravel(),
                              mesh.weights[:, s].reshape(len(mesh.weights), -1)])
        for start in range(0, len(values), 512):
            part = slice(start, start + 512)
            centers = values[part, None]
            idx = np.rint((centers - low) / step).astype(int) + shifts
            kernel = np.exp(-((grid[idx] - centers) / delta)**2) * (factor / nk / (delta * np.sqrt(np.pi)))
            for row, channel in zip(result[s], channels):
                np.add.at(row, idx, kernel * channel[part, None])
    if not np.allclose(result[:, 0].sum(axis=1) * step, factor * nb):
        raise ValueError("DOS 积分与能带数不符")
    return grid, result


def _upper_limit(data):
    """Lowest over k and spin of the highest available eigenvalue."""
    return float(data.energies.max(axis=-1).min())


def calculate_pdos(directory, selection, groups, data, system, labels):
    mesh_input = directory / "mesh.in"
    if not mesh_input.exists():
        return None, None, None, None
    mesh_groups, membership = orbital_groups(directory / "mesh_proj.out", selection, labels)
    mesh = read_projections(directory / "mesh.xml", mesh_groups, membership, mesh_size(mesh_input.read_text()),
                            directory / "mesh_proj.out")
    check_inputs(directory, "mesh", "mesh_proj", mesh)
    if (groups != mesh_groups or mesh.electrons != data.electrons
            or mesh.energies.shape[0] != data.energies.shape[0]
            or mesh.energies.shape[2] != data.energies.shape[2]):
        raise ValueError("网格和路径的轨道、自旋、电子数或能带数不一致")
    return mesh_dos(mesh, uses_spinors(system)), mesh.points, _upper_limit(mesh), _manifold(mesh, system)


def write_tables(target, groups, data, x, zero, dos):
    with (target / "fatband.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["spin", "k_index", "band", "kx", "ky", "kz", "distance",
                         "energy_eV", "relative_eV", "sum_projection", *groups])
        for spin, bands in enumerate(data.energies):
            for k, row in enumerate(bands):
                for b, energy in enumerate(row):
                    writer.writerow([spin + 1, k + 1, b + 1, *data.points[k], x[k],
                                     energy, energy - zero, data.total[spin, k, b],
                                     *data.weights[:, spin, k, b]])
    if dos is not None:
        grid, values = dos
        with (target / "pdos.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["spin", "energy_eV", "relative_eV", "DOS", "sum_PDOS", *groups])
            for s, curves in enumerate(values):
                for energy, row in zip(grid, curves.T):
                    writer.writerow([s + 1, energy, energy - zero, *row])


@dataclass
class Run:
    data: ProjectionData
    axis: tuple
    report: dict
    edges: dict
    dos: tuple
    mesh_points: "ndarray"


def load_run(directory, selection, record=False):
    xml = projection_file(directory)
    if not record:
        projection_integrity(directory, xml, False)
    band_text = (directory / "bands.in").read_text()
    scf = (directory / "scf.in").read_text()
    settings = parse_namelists(scf)
    system = settings["system"]
    vertices, breaks = path_vertices(band_text, explain_one=not record)
    labels = load_qe_snapshot(directory / "scf.in")[2]
    groups, membership = orbital_groups(directory / "projwfc.out", selection, labels)
    data = read_projections(xml, groups, membership, vertices[-1][0] + 1, directory / "projwfc.out")
    functional = check_log(directory / "scf.out", settings["control"]["prefix"], data)
    check_inputs(directory, "bands", "projwfc", data)
    axis = path_axis(data.points, vertices, breaks)
    path_levels = _manifold(data, system)
    edges = _indices(path_levels)
    dos, mesh_points, mesh_max, mesh_levels = calculate_pdos(directory, selection, groups, data, system, labels)
    evidence, upfs = scf_evidence(directory)
    report = dict(**_sampled_levels(path_levels, mesh_levels, directory / "scf.out", evidence), groups=groups,
                  upf_sha256=upfs,
                  selection=selection, pdos=dos is not None, k_units="2pi/alat",
                  soc=system.get("lspinorb", False), path_points=len(data.points),
                  prefix=settings["control"]["prefix"], spinor=uses_spinors(system),
                  functional=functional)
    report["upper_limit_eV"] = {"path": _upper_limit(data)}
    ns, _, nb = data.energies.shape
    capacity = nb * (1 if uses_spinors(system) else 2)
    if ns == 2:
        capacity -= abs(total_moment(system) or 0)
    report["no_empty_band"] = bool(data.electrons >= capacity - 1e-6)
    if dos is not None:
        report["upper_limit_eV"]["mesh"] = mesh_max
        report["mesh"] = list(map(int, k_card((directory / "mesh.in").read_text())[4][0][0]))
    if record:
        projection_integrity(directory, xml, True)
    if (directory / "path_source.json").is_file():
        report["path"] = json.loads((directory / "path_source.json").read_text())
    return Run(data, axis, report, edges, dos, mesh_points)


def write_run(target, run, comparison_span=None):
    from .fatband_plot import plot, energy_span

    report = run.report
    span = comparison_span or energy_span(run)
    ceiling = float(report["zero_eV"] + span)
    warnings = []
    if report["no_empty_band"]:
        warnings.append("至少一个自旋通道未留空带，导带及空态投影可能缺失。")
    for source, limit in report["upper_limit_eV"].items():
        if limit < ceiling:
            warnings.append(f"{source} 部分 k 点的最高已算能量仅为 {limit:.4f} eV，"
                            f"低于图窗上界 {ceiling:.4f} eV（均为绝对能量），高能区可能截断。")
    report["coverage_warnings"] = warnings
    for warning in warnings:
        print(f" 警告：{warning} 请检查 nbnd。", file=sys.stderr)
    groups, zero = report["groups"], report["zero_eV"]
    target.mkdir(exist_ok=True)
    write_tables(target, groups, run.data, run.axis[0], zero, run.dos)
    if run.edges:
        write_edges(target / "band_edges.csv", groups, run.data, run.edges, zero)
        print(f' 路径带隙：{report["path_gap_eV"]:.5f} eV')
    if "mesh" in report["samples"]:
        print(f' 网格占据与空态间隔 {report["samples"]["mesh"]["separation_eV"]:.5f} eV，'
              f'已核对采样的合并间隔 {report["sampled_separation_eV"]:.5f} eV。')
    if report.get("alignment_warning"):
        print(f' 警告：{report["alignment_warning"]}', file=sys.stderr)
    (target / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    plot(target, run)
    print(f' Fatband 能量零点（{report["reference_scope"]}）：{report["reference"]} = {zero:.6f} eV，投影组：{", ".join(groups)}')
    print(f" 已生成 {target}/fatband.csv、PNG 和 PDF。")
    if run.dos is not None:
        print(f" 全网格态密度：{target}/pdos.csv")


def _model(directory):
    """Compare input geometry, species, mesh, cutoffs and all non-spin SCF settings."""
    scf = (directory / "scf.in").read_text()
    settings = parse_namelists(scf)
    for field in ("outdir", "wfcdir"):
        settings["control"].pop(field, None)
    for field in ("nspin", "noncolin", "lspinorb", "nbnd"):
        settings["system"].pop(field, None)
    cards = re.search(r"^\s*(?:ATOMIC_SPECIES|ATOMIC_POSITIONS|CELL_PARAMETERS|K_POINTS)\b",
                      scf, re.M | re.I)
    if not cards:
        raise ValueError("SCF 输入缺少结构或 K 点")
    return settings, scf[cards.start():].strip()


def validate_pair(directory, off, on):
    import numpy as np

    def matches(first, second):
        return first.shape == second.shape and np.allclose(first, second, atol=1e-8, rtol=0)

    if off.report["soc"] or not on.report["soc"] or not on.report["spinor"]:
        raise ValueError("需要 noSOC 和 SOC 两组不同的自旋轨道耦合设置")
    if (off.data.electrons != on.data.electrons or off.report["groups"] != on.report["groups"]
            or off.data.energies.shape[0] != 1 or on.data.energies.shape[0] != 1):
        raise ValueError("两组的电子数、投影组或自旋通道不匹配")
    if (not matches(off.data.points, on.data.points) or off.axis[2:] != on.axis[2:]
            or not matches(np.asarray(off.axis[1]), np.asarray(on.axis[1]))):
        raise ValueError("两组能带路径或高对称点标记不匹配")
    if (off.dos is None or on.dos is None or off.report["mesh"] != on.report["mesh"]
            or not matches(off.mesh_points, on.mesh_points)):
        raise ValueError("对比需要两组相同的均匀网格 PDOS")
    if (off.report["functional"] != on.report["functional"]
            or off.report.get("upf_sha256") != on.report.get("upf_sha256")
            or _model(directory / "noSOC") != _model(directory / "SOC")):
        raise ValueError("两组 SCF 结构、赝势或非自旋参数不一致")


def render_pair(directory, selection, record=False):
    from .fatband_plot import energy_span, plot_comparison

    off = load_run(directory / "noSOC", selection, record)
    # QE may enumerate spinor projectors in a different order.
    on = load_run(directory / "SOC", selection or ",".join(off.report["groups"]), record)
    on.report["selection"] = selection
    validate_pair(directory, off, on)
    target = directory
    if any((directory / name).exists() for name in ("comparison.json", "noSOC/fatband.csv",
                                                       "SOC/fatband.csv", "Fatband_PDOS_comparison.pdf")):
        target = Path(tempfile.mkdtemp(prefix="redraw-", dir=directory))
    span = max(energy_span(off), energy_span(on))
    for name, run in (("noSOC", off), ("SOC", on)):
        print(f" {name}")
        write_run(target / name, run, span)
    plot_comparison(target, off, on, span)
    result = {"noSOC": off.report, "SOC": on.report, "independent_references": True}
    if off.report["reference"] != on.report["reference"] or off.report["reference"] == "absolute":
        result["alignment_warning"] = "两组零点分别确定，不能从图中直接读取跨计算的绝对带边位移。"
        print(f' 警告：{result["alignment_warning"]}', file=sys.stderr)
    samples = (("path", "路径"), ("mesh", "网格"), ("sampled", "合并采样"))
    for sample, label in samples:
        gaps = [run.report[sample + "_gap_eV"] for run in (off, on)]
        delta = None if None in gaps else gaps[1] - gaps[0]
        result[sample + "_gap_SOC_minus_noSOC_eV"] = delta
        if delta is not None:
            print(f" {label}带隙变化（SOC − noSOC）：{delta:+.5f} eV。")
    (target / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f" 已生成 SOC 对比图：{target}/Fatband_PDOS_comparison.png、PDF 和 SVG。")


def render_run(directory, selection="", record=False):
    try:
        if (directory / "noSOC").is_dir() or (directory / "SOC").is_dir():
            render_pair(directory, selection, record)
        else:
            run = load_run(directory, selection, record)
            target = directory
            if (directory / "fatband.csv").exists():
                target = Path(tempfile.mkdtemp(prefix="redraw-", dir=directory))
            write_run(target, run)
        return 0
    except (OSError, ValueError, KeyError, ImportError, ET.ParseError) as exc:
        print(f"Fatband 后处理失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(render_run(Path(sys.argv[1]), sys.argv[2], sys.argv[3:] == ["--record-integrity"]))
