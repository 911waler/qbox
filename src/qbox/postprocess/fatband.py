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

from qbox.io.fatband import k_card, mesh_size, path_vertices, projection_file
from qbox.io.wannier_inputs import parse_namelists


if TYPE_CHECKING:
    from numpy import ndarray


RY_TO_EV = 13.605693122994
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


def orbital_groups(log, selection):
    """Map each projector to zero or more requested sums, without renormalizing."""
    states = {}
    with log.open(errors="replace") as handle:
        for line in handle:
            match = _STATE.search(line)
            if match:
                index, atom, species, angular = match.groups()
                if int(index) in states or int(angular) >= len("spdfghi"):
                    raise ValueError(f"无效的投影态：{line.strip()}")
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


def read_projections(filename, groups, membership, nk):
    """Accumulate |Re + i Im|² per group, retaining only one k-point block."""
    import numpy as np

    def numbers(element, count):
        values = np.asarray((element.text or "").split(), dtype=float)
        if values.size != count or not np.isfinite(values).all():
            raise ValueError(f"无效的 {element.tag} 数据，应有 {count} 个有限数值")
        return values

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
            phase = "PROJS"
        elif tag == "ATOMIC_WFC" and phase == "PROJS":
            index = int(node.attrib["index"])
            if (index in seen or index not in membership
                    or int(node.attrib["spin"]) != spin + 1):
                raise ValueError("XML 投影态编号或自旋顺序错误")
            seen.add(index)
            coeff = numbers(node, 2 * nb).reshape(nb, 2)
            power = np.einsum("ij,ij->i", coeff, coeff)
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


def energy_reference(scf):
    pattern = re.compile(r"(the Fermi energy is|highest occupied[^:]*:)\s*([-+0-9.eE]+)", re.I)
    reference = 0., "absolute"
    with scf.open(errors="replace") as handle:
        for line in handle:
            match = pattern.search(line)
            if match:
                reference = float(match[2]), "F" if "fermi" in match[1].lower() else "HOMO"
    return reference


def path_axis(points, vertices, breaks):
    import numpy as np
    from .band_plot import normalize_klabel

    steps = np.linalg.norm(np.diff(points, axis=0), axis=1)
    steps[breaks] = 0.
    x = np.r_[0., steps.cumsum()]
    if x[-1] <= 0:
        raise ValueError("K 路径没有可绘制的连续区段")
    ticks = {}
    for i, label in vertices:
        tick = ticks.setdefault(x[i], [])
        if label and label not in tick:
            tick.append(label)
    labels = ["|".join(map(normalize_klabel, names)) for names in ticks.values()]
    bounds = [0, *(i + 1 for i in breaks), len(points)]
    segments = [slice(a, b) for a, b in zip(bounds, bounds[1:])]
    return x, list(ticks), labels, segments


def band_edges(data, system):
    """Identify separated occupied/empty manifolds only for fixed occupations."""
    import numpy as np

    if str(system.get("occupations", "fixed")).lower() != "fixed":
        return None
    ns, _, nb = data.energies.shape
    if ns == 2:
        moment = system.get("tot_magnetization")
        if moment is None:
            return None
        counts = [(data.electrons + sign * moment) / 2 for sign in (1, -1)]
    else:
        counts = [data.electrons / (1 if system.get("noncolin") else 2)]
    if any(not (0 < n < nb and abs(n - round(n)) < 1e-6) for n in counts):
        return None
    occupied = np.arange(nb)[None, None, :] < np.rint(counts)[:, None, None]
    energy = data.energies
    val = np.where(occupied, energy, -np.inf)
    cond = np.where(occupied, np.inf, energy)
    if cond.min() - val.max() <= 1e-4:
        return None
    edges = {}
    for name, flat in (("VBM", val.argmax()), ("CBM", cond.argmin())):
        s, k, b = (int(i) for i in np.unravel_index(flat, energy.shape))
        edges[name] = (s, k, b)
    return edges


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


def calculate_pdos(directory, selection, groups, data, spinor):
    mesh_input = directory / "mesh.in"
    if not mesh_input.exists():
        return None, None
    mesh_groups, membership = orbital_groups(directory / "mesh_proj.out", selection)
    mesh = read_projections(directory / "mesh.xml", mesh_groups, membership, mesh_size(mesh_input.read_text()))
    if (groups != mesh_groups or mesh.electrons != data.electrons
            or mesh.energies.shape[0] != data.energies.shape[0]
            or mesh.energies.shape[2] != data.energies.shape[2]):
        raise ValueError("网格和路径的轨道、自旋、电子数或能带数不一致")
    return mesh_dos(mesh, spinor), mesh.points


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


def load_run(directory, selection):
    functional = ""
    stages = ["scf", "bands", "projwfc"]
    if (directory / "mesh.in").exists():
        stages.extend(["mesh", "mesh_proj"])
    for stage in stages:
        eigenvalue_warning = False
        with (directory / f"{stage}.out").open(errors="replace") as handle:
            for line in handle:
                if stage == "scf" and "Exchange-correlation" in line:
                    match = re.search(r"Exchange-correlation\s*=\s*(\S+)", line)
                    if match:
                        functional = match[1]
                if "convergence NOT achieved" in line or "Error in routine" in line:
                    raise ValueError(f"{stage}.out 包含未收敛的结果")
                if stage == "scf" and re.search(r"iteration +#", line):
                    eigenvalue_warning = False
                if "eigenvalues not converged" in line:
                    eigenvalue_warning = True
                if "JOB DONE" in line:
                    if eigenvalue_warning:
                        raise ValueError(f"{stage}.out 包含未收敛的结果")
                    break
            else:
                raise ValueError(f"{stage}.out 未正常结束")
    band_text = (directory / "bands.in").read_text()
    scf = (directory / "scf.in").read_text()
    settings = parse_namelists(scf)
    system = settings["system"]
    vertices, breaks = path_vertices(band_text)
    groups, membership = orbital_groups(directory / "projwfc.out", selection)
    data = read_projections(projection_file(directory), groups, membership, vertices[-1][0] + 1)
    axis = path_axis(data.points, vertices, breaks)
    edges = band_edges(data, system)
    gap = None
    if edges:
        val, cond = (float(data.energies[edges[key]]) for key in ("VBM", "CBM"))
        zero, label, gap = (val + cond) / 2, "mid", cond - val
    else:
        zero, label = energy_reference(directory / "scf.out")
    dos, mesh_points = calculate_pdos(directory, selection, groups, data, system.get("noncolin", False))
    report = dict(reference=label, zero_eV=zero, path_gap_eV=gap, groups=groups,
                  selection=selection, pdos=dos is not None, k_units="2pi/alat",
                  soc=system.get("lspinorb", False), path_points=len(data.points),
                  prefix=settings["control"]["prefix"], spinor=system.get("noncolin", False),
                  functional=functional)
    if dos is not None:
        report["mesh"] = list(map(int, k_card((directory / "mesh.in").read_text())[4][0][0]))
    return Run(data, axis, report, edges, dos, mesh_points)


def write_run(target, run):
    from .fatband_plot import plot

    report = run.report
    groups, zero = report["groups"], report["zero_eV"]
    target.mkdir(exist_ok=True)
    write_tables(target, groups, run.data, run.axis[0], zero, run.dos)
    if run.edges:
        write_edges(target / "band_edges.csv", groups, run.data, run.edges, zero)
        print(f' 路径带隙：{report["path_gap_eV"]:.5f} eV')
    (target / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    plot(target, run)
    print(f' Fatband 能量零点：{report["reference"]} = {zero:.6f} eV，投影组：{", ".join(groups)}')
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
            or _model(directory / "noSOC") != _model(directory / "SOC")):
        raise ValueError("两组 SCF 结构、赝势或非自旋参数不一致")


def render_pair(directory, selection):
    from .fatband_plot import plot_comparison

    off = load_run(directory / "noSOC", selection)
    # QE may enumerate spinor projectors in a different order.
    on = load_run(directory / "SOC", selection or ",".join(off.report["groups"]))
    on.report["selection"] = selection
    validate_pair(directory, off, on)
    target = directory
    if any((directory / name).exists() for name in ("comparison.json", "noSOC/fatband.csv",
                                                       "SOC/fatband.csv", "Fatband_PDOS_comparison.pdf")):
        target = Path(tempfile.mkdtemp(prefix="redraw-", dir=directory))
    for name, run in (("noSOC", off), ("SOC", on)):
        print(f" {name}")
        write_run(target / name, run)
    gaps = [run.report["path_gap_eV"] for run in (off, on)]
    delta = None if None in gaps else gaps[1] - gaps[0]
    plot_comparison(target, off, on)
    result = {"noSOC": off.report, "SOC": on.report, "path_gap_SOC_minus_noSOC_eV": delta}
    (target / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f" 已生成 SOC 对比图：{target}/Fatband_PDOS_comparison.png、PDF 和 SVG。")
    if delta is not None:
        print(f" 路径带隙变化（SOC − noSOC）：{delta:+.5f} eV。")


def render_run(directory, selection=""):
    try:
        if (directory / "noSOC").is_dir() or (directory / "SOC").is_dir():
            render_pair(directory, selection)
        else:
            run = load_run(directory, selection)
            target = directory
            if (directory / "fatband.csv").exists():
                target = Path(tempfile.mkdtemp(prefix="redraw-", dir=directory))
            write_run(target, run)
        return 0
    except (OSError, ValueError, KeyError, ImportError, ET.ParseError) as exc:
        print(f"Fatband 后处理失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(render_run(Path(sys.argv[1]), sys.argv[2]))
