"""Cross-check PW and projwfc results before assigning a path or a DOS grid."""
import math
from pathlib import Path
import re

from qbox.io.execution import validate_pair
from qbox.io.fatband import k_card
from qbox.io.kpath import load_qe_snapshot
from qbox.io.ldos_identity import save_locations
from qbox.io.qe_lattice import BOHR_ANGSTROM
from qbox.io.wannier_inputs import parse_namelists

_REAL = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_ENERGY = re.compile(rf"=+\s*e\(\s*(\d+)\)\s*=\s*({_REAL})\s*eV", re.I)
_POINT = re.compile(rf"k\s*=\s*({_REAL})\s*({_REAL})\s*({_REAL})\s*$", re.I)
_POWER = re.compile(rf"\|psi\|\^2\s*=\s*({_REAL})")
_PROGRAM = re.compile(r"Program\s+(PWSCF|PROJWFC)\b", re.I)


def check_log(path, prefix, data):
    """Read to EOF, including errors or another job after a completion marker."""
    ns, nk, nb = data.energies.shape
    completed = warning = started = False
    functional = ""
    projector = path.stem in ("projwfc", "mesh_proj")
    point, count, powers = -1, 0, 0
    with path.open(errors="replace") as stream:
        for raw in stream:
            line = raw.strip()
            if _PROGRAM.match(line):
                if started or completed:
                    raise ValueError(f"{path.name} 包含多次计算，无法确定投影归属")
                started = True
            lower = line.lower()
            if "error in routine" in lower or "convergence not achieved" in lower:
                raise ValueError(f"{path.name} 包含未收敛的结果")
            if path.stem == "scf" and re.search(r"iteration +#", line):
                warning = False
            if "eigenvalues not converged" in lower:
                warning = True
            if "JOB DONE" in line:
                if completed:
                    raise ValueError(f"{path.name} 包含多个结束标记")
                completed = True
            if ".save" in line and any(name != prefix for name, _ in save_locations([line], path.parent)):
                raise ValueError(f"{path.name} 使用了其他计算的 .save 目录")
            if not projector:
                if "Exchange-correlation" in line:
                    match = re.search(r"Exchange-correlation\s*=\s*(\S+)", line)
                    if match:
                        functional = match[1]
                electrons = re.match(rf"number of electrons\s*=\s*({_REAL})", line)
                if electrons and abs(float(electrons[1])-data.electrons) > .00501:
                    raise ValueError(f"{path.name} 电子数与 XML 不符")
                states = re.match(r"number of Kohn-Sham states\s*=\s*(\d+)", line)
                if path.stem != "scf" and states and int(states[1]) != nb:
                    raise ValueError(f"{path.name} 能带数与 XML 不符")
                continue
            if line.startswith("k") and (match := _POINT.fullmatch(line)):
                point += 1
                if (point >= ns*nk or count != point*nb
                        or any(abs(float(x)-y) > 1e-7 for x, y in zip(match.groups(), data.points[point % nk]))):
                    raise ValueError(f"{path.name} 的第 {point+1} 个 k 点或记录顺序与 XML 不符")
            elif line.startswith("=") and (match := _ENERGY.match(line)):
                if point < 0 or count//nb != point or int(match[1]) != count % nb + 1:
                    raise ValueError(f"{path.name} 的投影能带编号不连续")
                value = data.energies.flat[count]
                # QE prints energies to five decimals and norms to three.
                if not math.isclose(float(match[2]), value, abs_tol=6e-6, rel_tol=2e-7):
                    raise ValueError(f"{path.name} 第 {point+1} 个 k 点第 {match[1]} 条带能量与 XML 不符")
                count += 1
            elif line.startswith("|psi|") and (match := _POWER.match(line)):
                if powers != count-1 or abs(float(match[1])-data.total.flat[powers]) > .000501:
                    raise ValueError(f"{path.name} 投影权重与 XML 不符")
                powers += 1
    if warning or not completed:
        raise ValueError(f"{path.name} 未收敛或未正常结束")
    if projector and (started or point >= 0 or count) and (count != ns*nk*nb or powers not in (0, count)):
        raise ValueError(f"{path.name} 的投影记录不完整")
    return functional


def check_inputs(directory, stage, proj, data):
    """Match a branch's structure, projectors, spin layout and physical k points."""
    import numpy as np

    source = directory / f"{stage}.in"
    text = source.read_text()
    scf, system = validate_pair(directory/"scf.in", source)
    control = parse_namelists(text)["control"]
    pp = parse_namelists((directory / f"{proj}.in").read_text())["projwfc"]
    expected = "bands" if stage == "bands" else "nscf"
    if str(control.get("calculation", "")).lower() != expected:
        raise ValueError(f"{stage}.in 的 calculation 应为 {expected}")
    if (control["prefix"] != pp.get("prefix")
            or Path(control["outdir"]).resolve() != Path(pp["outdir"]).resolve()):
        raise ValueError(f"{proj}.in 和 {stage}.in 的 prefix 或 outdir 不一致")
    ns, nk, nb = data.energies.shape
    if (ns != (2 if system.get("nspin") == 2 else 1) or system.get("nbnd", nb) != nb):
        raise ValueError(f"{stage}.in 自旋或能带数与 XML 不符")
    cell = np.asarray(load_qe_snapshot(source)[0])
    # In QE, stored k vectors are Cartesian in units of 2 pi / alat.
    # For FCC and other non-primitive conventional cells |a1| need not equal alat.
    if "celldm(1)" in scf:
        alat = scf["celldm(1)"] * BOHR_ANGSTROM
    else:
        alat = scf.get("a", np.linalg.norm(cell[0]))
    unit, rows = k_card(text)[3:]
    if stage == "mesh":
        grid = np.array(rows[0][0], dtype=int)
        scaled = (data.points @ cell.T / alat)*grid[:3] - .5*grid[3:]
        rounded = np.rint(scaled)
        if not np.allclose(scaled, rounded, rtol=0, atol=1e-6):
            raise ValueError("mesh.xml 的 k 点与 mesh.in 的网格或偏移不符")
        indices = rounded.astype(int) % grid[:3]
        if len(np.unique(indices, axis=0)) != nk:
            raise ValueError("mesh.xml 的均匀网格包含重复的周期 k 点")
    else:
        vertices = np.array([[float(x.lower().replace("d", "e")) for x in row[:3]]
                             for row, _ in rows[1:]])
        if unit == "crystal_b":
            vertices = vertices @ np.linalg.inv(cell).T * alat
        start = 0
        for i, (row, _) in enumerate(rows[1:-1]):
            steps = max(1, int(row[3]))
            expected = np.linspace(vertices[i], vertices[i+1], steps+1)
            if not np.allclose(data.points[start:start+steps+1], expected, atol=1e-7, rtol=0):
                raise ValueError(f"路径第 {i+1} 段的 k 点与 bands.in 不符")
            start += steps
    for name in (stage, proj):
        check_log(directory / f"{name}.out", control["prefix"], data)
