"""Group one projwfc calculation and verify sumpdos.x results before use."""
from collections import defaultdict
from pathlib import Path
import re
import sys

from .projection_spectra import inconsistent_projection_sum, projection_header, read_atomic_dos

ORBITALS = "spdfghi"
_RAW = re.compile(rf"(.+)\.pdos_atm#(\d+)\(([A-Za-z][A-Za-z0-9_]*)\)_wfc#(\d+)\(([{ORBITALS}](?:_j\d+(?:\.\d+)?)?)\)")
_STATE = re.compile(r"state\s*#\s*\d+:\s*atom\s*(\d+)\s*\(\s*([^\s)]+)\s*\),\s*"
                    r"wfc\s*(\d+)\s*\(\s*l\s*=\s*(\d+)(?:[,\s]+j\s*=\s*([\d.]+))?", re.I)


def _logged_orbitals(log):
    """Collect a single job's (site, species, wfc) -> (l, j) table."""
    expected = {}
    with log.open(errors="replace") as stream:
        for line in stream:
            if "Program" in line and re.search(r"^\s*Program\s+PROJWFC\b", line, re.I):
                expected.clear()
            if "#" not in line or "state" not in line.lower():
                continue
            match = _STATE.search(line)
            if match:
                key = int(match[1]), match[2], int(match[3])
                channel = int(match[4]), float(match[5]) if match[5] else None
                # The same wfc occurs once per magnetic quantum number.
                if expected.setdefault(key, channel) != channel:
                    raise ValueError(f"{log} 的轨道编号有冲突：{key}")
    return expected


def projection_files(folder):
    """Validate once before either sumpdos or the site-resolved dopant analysis."""
    folder = Path(folder).resolve()
    projections, sites, orbitals = [], {}, {}
    channels = defaultdict(dict)
    prefixes = {file.name[:-len(".pdos_tot")] for file in folder.glob("*.pdos_tot")}
    for file in sorted(folder.glob("*.pdos_atm#*")):
        match = _RAW.fullmatch(file.name)
        if not match or not file.is_file() or not file.stat().st_size:
            raise ValueError(f"原子 PDOS 缺失、为空或名称无效 {file.name}")
        projection_header(file)
        prefix, number, label, wfc, orbital = match.groups()
        prefixes.add(prefix)
        if len(prefixes) != 1:
            raise ValueError("目录中存在多个 PDOS 文件前缀，请按计算分开保存。")
        number, wfc = int(number), int(wfc)
        key = number, label, wfc
        if min(number, wfc) < 1 or sites.setdefault(number, label) != label or key in orbitals:
            raise ValueError(f"原子编号、物种或投影轨道重复冲突 {file.name}")
        angular, _, j = orbital.partition("_j")
        channel = ORBITALS.index(angular), float(j) if j else None
        orbitals[key] = channels[number][wfc] = channel
        projections.append((file, number, label, orbital))
    log = folder / "pdos.out"
    if folder.name == "ATOM_PDOS" and not log.is_file():
        log = folder.parent / "pdos.out"
    expected = _logged_orbitals(log) if projections and log.is_file() else {}
    if expected and expected != orbitals:
        mismatch = next(key for key in sorted(expected.keys() | orbitals.keys())
                        if expected.get(key) != orbitals.get(key))
        number, label, wfc = mismatch
        raise ValueError(f"原子 #{number} ({label}) wfc #{wfc} 的投影与 {log} 的轨道表不符，请核实文件是否完整。")
    # One QE species shares the same UPF. Even without a log, a projection
    # missing on only some sites of that species must not become a zero.
    first = {}
    for number, label in sites.items():
        other = first.setdefault(label, number)
        if channels[number] != channels[other]:
            raise ValueError(f"同物种 {label} 的原子 #{other} 和 #{number} 投影轨道清单不一致。")
    return projections, log if expected else None


def groups(folder):
    """Keep each j file once in both the species and angular-momentum sums."""
    files = defaultdict(list)
    projections, _ = projection_files(folder)
    for file, _, label, orbital in projections:
        for suffix in ("tot", orbital[0]):
            files[f"{label}_{suffix}.dat"].append(file)
    return files


def verify(folder, files):
    """Check one common energy grid and spin-resolved sums against the raw LDOS."""
    import numpy as np

    if not files:
        raise ValueError("未找到原子 PDOS 文件。")
    first = None
    sums, single = {}, {}
    for output, paths in files.items():
        result = folder / output
        if not result.is_file() or not result.stat().st_size:
            raise ValueError(f"PDOS 汇总文件缺失或为空 {output}")
        if any(path.stat().st_mtime_ns > result.stat().st_mtime_ns for path in paths):
            raise ValueError(f"原子投影已更新，请重新汇总 {output}")
        if not output.endswith("_tot.dat"):
            continue
        for path in paths:
            raw = read_atomic_dos(path, first)
            if first is None:
                first = raw
                grid = raw[:, 0]
                nspin = raw.shape[1] - 1
                scale = np.zeros_like(raw[:, 1:])
                prefix = _RAW.fullmatch(path.name)[1]
                total = path.parent / f"{prefix}.pdos_tot"
            scale += np.abs(raw[:, 1:])
            # sumpdos.f90:35–38,260 adds in file order using default REAL.
            # Single precision and double precision builds can have different
            # residuals when signed lobes cancel. Use the plan's file order.
            raw_single = raw[:, 1:].astype(np.float32)
            _, _, species, _, orbital = _RAW.fullmatch(path.name).groups()
            for name in (output, f"{species}_{orbital[0]}.dat"):
                if name not in sums:
                    sums[name] = np.zeros_like(raw[:, 1:])
                    single[name] = np.zeros_like(raw_single)
                sums[name] += raw[:, 1:]
                single[name] += raw_single
    if total.is_file():
        projection_header(total)
        data = np.loadtxt(total, ndmin=2)
        elements = [name for name in sums if name.endswith("_tot.dat")]
        expected = sum(sums[name] for name in elements)
        columns = (3,) if nspin == 1 else (4, 5)
        if (data.shape[0] != grid.size or data.shape[1] not in columns
                or not np.isfinite(data).all()
                or not np.allclose(data[:, 0], grid, rtol=0, atol=1e-8)
                or inconsistent_projection_sum(data[:, -nspin:], expected, scale)):
            raise ValueError(f"{total.name} 的能量网格、自旋或投影总和与原子 PDOS 不符")
    for name, expected in sums.items():
        projection_header(folder / name)
        actual = np.loadtxt(folder / name, ndmin=2)
        # sumpdos.x prints three significant digits for each density.
        if (actual.shape != (len(grid), expected.shape[1] + 1) or not np.isfinite(actual).all()
                or not np.allclose(actual[:, 0], grid, rtol=0, atol=1e-7)):
            raise ValueError(f"{name} 的能量网格、自旋或数值与原子投影不一致")
        if not np.allclose(actual[:, 1:], expected, rtol=.0051, atol=1e-12):
            if not np.allclose(actual[:, 1:], single[name], rtol=.0051, atol=1e-12):
                raise ValueError(f"{name} 的强度与原子投影求和不一致")
            print(f" 警告：{name} 仅与 sumpdos.x 的单精度累加吻合，请核实弱信号处的舍入误差。", file=sys.stderr)


def main(action, folder, *args):
    folder = Path(folder)
    files = groups(folder)
    if not files:
        raise ValueError("未找到原子 PDOS 文件。")
    if action == "plan":
        for target, sources in sorted(files.items()):
            print(target, *(f"./{s.name}" for s in sources), "", sep="\0", end="\0")
    elif action == "publish":
        staging = Path(args[0])
        verify(staging, files)
        for name in files:
            (staging / name).replace(folder / name)
    elif action == "check":
        verify(folder, files)
    elif action != "raw":
        raise ValueError(action)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError) as exc:
        sys.exit(f"PDOS 检查失败：{exc}")
