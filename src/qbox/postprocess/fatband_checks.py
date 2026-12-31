"""Cross-check PW and projwfc results before assigning a path or a DOS grid."""
import math
from pathlib import Path
import re

from qbox.io.execution import validate_pair
from qbox.io.qe_energy import PW_FAILURE
from qbox.io.band_path import k_card, line_path
from qbox.io.kpath import load_qe_snapshot
from qbox.io.ldos_identity import save_locations
from qbox.io.qe_lattice import alat_angstrom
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
            if PW_FAILURE.search(line):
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
    expected = "bands" if stage == "bands" else "nscf"
    scf, system = validate_pair(directory/"scf.in", source, expected, offline=True)
    control = parse_namelists(text)["control"]
    from qbox.io.projection_inputs import require_ks_energies
    pp = parse_namelists((directory / f"{proj}.in").read_text())["projwfc"]
    require_ks_energies(pp)
    if (control["prefix"] != pp.get("prefix")
            or Path(control["outdir"]).resolve() != Path(pp["outdir"]).resolve()):
        raise ValueError(f"{proj}.in 和 {stage}.in 的 prefix 或 outdir 不一致")
    ns, nk, nb = data.energies.shape
    if (ns != (2 if system.get("nspin") == 2 else 1) or system.get("nbnd", nb) != nb):
        raise ValueError(f"{stage}.in 自旋或能带数与 XML 不符")
    if stage == "mesh":
        cell = np.asarray(load_qe_snapshot(source)[0])
        alat = alat_angstrom(scf, cell)
        rows = k_card(text)[4]
        grid = np.array(rows[0][0], dtype=int)
        scaled = (data.points @ cell.T / alat)*grid[:3] - .5*grid[3:]
        rounded = np.rint(scaled)
        if not np.allclose(scaled, rounded, rtol=0, atol=1e-6):
            raise ValueError("mesh.xml 的 k 点与 mesh.in 的网格或偏移不符")
        indices = rounded.astype(int) % grid[:3]
        if len(np.unique(indices, axis=0)) != nk:
            raise ValueError("mesh.xml 的均匀网格包含重复的周期 k 点")
    else:
        path = line_path(source, nk)
        if path is None or not np.allclose(data.points, path.points, atol=1e-7, rtol=0):
            raise ValueError("投影 XML 中的 k 点与 bands.in 路径不符")
    for name in (stage, proj):
        check_log(directory / f"{name}.out", control["prefix"], data)


_TERM = re.compile(rf"({_REAL})\s*\*\s*\[\s*#\s*(\d+)\s*\]")


def printed_components(log, nstates):
    """Yield the sparse state -> band weights printed for one spin/k block."""
    block = None
    native = False
    with log.open(errors="replace") as handle:
        for raw in handle:
            line = raw.strip()
            if _PROGRAM.match(line):
                native = True
            if line.startswith("k") and _POINT.fullmatch(line):
                if block is not None:
                    yield block if native or block else None
                block, band = {}, -1
            elif line.startswith("=") and (energy := _ENERGY.match(line)):
                band = int(energy[1])-1
            elif "*[" in line and block is not None:
                terms = _TERM.findall(line)
                if band < 0 or len(terms) != line.count("*["):
                    raise ValueError(f"{log.name} 的投影分量无法解析")
                for value, number in terms:
                    index = int(number)
                    if not 1 <= index <= nstates or band in block.setdefault(index, {}):
                        raise ValueError(f"{log.name} 中投影态 #{index} 重复或超出范围")
                    block[index][band] = float(value)
    if block is not None:
        yield block if native or block else None


def check_component(log, block, index, power, printed):
    # QE print_proj uses f5.3 and a 0.001 cutoff. Do not infer exact zeros
    # for omitted terms. Sorting uses a tolerance near the cutoff.
    import numpy as np
    if printed is None:
        return
    terms = printed.get(index, {})
    for band, value in terms.items():
        if band >= len(power) or abs(power[band] - value) > .000501:
            raise ValueError(f"{log.name} 第 {block+1} 个自旋/k 点，第 {band+1} 条带"
                             f"投影态 #{index} 的分量与 XML 不符")
    if any(band not in terms for band in np.flatnonzero(power > .0015)):
        raise ValueError(f"{log.name} 第 {block+1} 个自旋/k 点缺失投影态 #{index} 的主要分量")


def scf_evidence(directory):
    """Match every recorded PW stage to the same SCF, including offline plots."""
    from ..io.pw_checkpoint import archived_run

    parent = archived_run(directory / "scf.in", directory / "scf.out", "scf")
    for name, role in (("bands", "bands"), ("mesh", "nscf")):
        source = directory / f"{name}.in"
        if not source.exists():
            continue
        child = archived_run(source, directory / f"{name}.out", role)
        if not parent and not child:
            continue  # Pre-checkpoint archives still use log/XML checks.
        if not parent or not child or child["parent"] != parent["id"] or child["inputs"]["upfs"] != parent["inputs"]["upfs"]:
            raise ValueError(f"{name} 与 SCF 的来源记录或赝势不一致")
    if parent:
        return parent["occupations"], parent["inputs"]["upfs"]
    return None, None


def projection_integrity(directory, xml, record):
    """Bind inputs, state tables, PW logs and XML to the freshly computed branch."""
    from ..io.file_records import digest
    import json

    manifest = directory / "projection_integrity.json"
    if not manifest.exists() and not record:
        print(f" 提示：{directory} 没有历史校验清单，本次仅交叉核对已有输入、日志和投影 XML。")
        return
    files = [xml]
    stages = ["scf", "bands", "projwfc"]
    if (directory / "mesh.in").exists():
        stages += ["mesh", "mesh_proj"]
        files.append(directory / "mesh.xml")
    if (directory / "path_source.json").exists():
        files.append(directory / "path_source.json")
    files.extend(directory / f"{name}.{ext}" for name in stages for ext in ("in", "out"))
    for name in stages:
        checkpoint = directory / f".{name}.out.qbox.json"
        if checkpoint.is_file():
            files.append(checkpoint)
    digests = {str(path.relative_to(directory)): digest(path) for path in files}
    if manifest.exists():
        previous = json.loads(manifest.read_text())
        if not isinstance(previous, dict):
            raise ValueError(f"{manifest} 格式错误")
        changed = sorted(k for k in set(previous) | set(digests) if previous.get(k) != digests.get(k))
        if changed:
            raise ValueError(f"{directory} 的投影来源已改变：{', '.join(changed)}")
    else:
        # A replot can never create or replace the reference for an old run.
        with manifest.open("x") as handle:
            json.dump(digests, handle, indent=2, sort_keys=True)
            handle.write("\n")
