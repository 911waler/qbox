"""Group one projwfc calculation and verify sumpdos.x results before use."""
from collections import defaultdict
from pathlib import Path
import re
import sys

_RAW = re.compile(r"(.+)\.pdos_atm#(\d+)\(([A-Za-z][A-Za-z0-9_]*)\)_wfc#(\d+)\(([spdfghi])(?:_j[\d.]+)?\)")
_STATE = re.compile(r"state\s*#\s*\d+:\s*atom\s*(\d+)\s*\(\s*([^\s)]+)\s*\),\s*wfc\s*(\d+)\s*\(\s*l\s*=\s*(\d+)")


def groups(folder):
    """Return exact input lists, keeping separate j channels of the same l."""
    files, sites, orbitals = defaultdict(list), {}, {}
    prefixes = {file.name[:-len(".pdos_tot")] for file in folder.glob("*.pdos_tot")}
    for file in sorted(folder.glob("*.pdos_atm#*")):
        match = _RAW.fullmatch(file.name)
        if not match or not file.is_file() or not file.stat().st_size:
            raise ValueError(f"原子 PDOS 缺失、为空或名称无效 {file.name}")
        prefix, number, label, wfc, angular = match.groups()
        prefixes.add(prefix)
        if len(prefixes) != 1:
            raise ValueError("目录中存在多个 PDOS 文件前缀，请按计算分开保存。")
        key = (int(number), label, int(wfc))
        if sites.setdefault(int(number), label) != label or key in orbitals:
            raise ValueError(f"原子编号、物种或投影轨道重复冲突 {file.name}")
        orbitals[key] = "spdfghi".index(angular)
        for suffix in ("tot", angular):
            files[f"{label}_{suffix}.dat"].append(file)
    # A real projection log lists each atomic wavefunction once per m or m_j.
    folder = folder.resolve()
    if files and folder.name in ("PDOS", "ATOM_PDOS"):
        log = (folder.parent if folder.name == "ATOM_PDOS" else folder) / "pdos.out"
        if log.is_file():
            expected = {}
            with log.open(errors="replace") as stream:
                for line in stream:
                    match = _STATE.search(line)
                    if match:
                        expected[int(match[1]), match[2], int(match[3])] = int(match[4])
                    elif expected and line.lstrip().startswith("k ="):
                        break
            if expected and expected != orbitals:
                raise ValueError("原子投影文件与 pdos.out 的原子、物种或轨道表不符，请核实文件是否完整。")
    return files


def verify(folder, files):
    """Check one common energy grid and spin-resolved sums against the raw LDOS."""
    import numpy as np

    if not files:
        raise ValueError("未找到原子 PDOS 文件。")
    grid = None
    sums = {}
    for output, paths in files.items():
        result = folder / output
        if not result.is_file() or not result.stat().st_size:
            raise ValueError(f"PDOS 汇总文件缺失或为空 {output}")
        if any(path.stat().st_mtime_ns > result.stat().st_mtime_ns for path in paths):
            raise ValueError(f"原子投影已更新，请重新汇总 {output}")
        if not output.endswith("_tot.dat"):
            continue
        for path in paths:
            with path.open(errors="replace") as stream:
                header = stream.readline().lower()
            spin = bool(re.search(r"ldos_?up\(", header))
            raw = np.loadtxt(path, ndmin=2, usecols=(0, 1, 2) if spin else (0, 1))
            if grid is None:
                grid = raw[:, 0]
                nspin = raw.shape[1] - 1
                scale = np.zeros_like(raw[:, 1:])
                prefix = _RAW.fullmatch(path.name)[1]
                total = path.parent / f"{prefix}.pdos_tot"
                if not grid.size or np.any(np.diff(grid) <= 0):
                    raise ValueError("PDOS 能量网格为空或非递增。")
            if (not np.isfinite(raw).all() or raw.shape[0] != grid.size
                    or not np.allclose(raw[:, 0], grid, rtol=0, atol=1e-8)):
                raise ValueError(f"PDOS 能量网格或数值异常 {path.name}")
            if raw.shape[1] != nspin + 1:
                raise ValueError(f"不同原子 PDOS 自旋列不匹配 {path.name}")
            scale += np.abs(raw[:, 1:])
            _, _, species, _, orbital = _RAW.fullmatch(path.name).groups()
            for name in (output, f"{species}_{orbital}.dat"):
                if name not in sums:
                    sums[name] = np.zeros_like(raw[:, 1:])
                sums[name] += raw[:, 1:]
    if total.is_file():
        # projwfc.x prints both the atomic LDOS and their total to three
        # significant digits. Allow for rounding on both sides, including
        # cancellation between signed contributions under MP smearing.
        data = np.loadtxt(total, ndmin=2)
        elements = [name for name in sums if name.endswith("_tot.dat")]
        expected = sum(sums[name] for name in elements)
        columns = (3,) if nspin == 1 else (4, 5)
        if (data.shape[0] != grid.size or data.shape[1] not in columns
                or not np.isfinite(data).all()
                or not np.allclose(data[:, 0], grid, rtol=0, atol=1e-8)
                or np.any(np.abs(data[:, -nspin:] - expected) > .0101 * scale + 1e-12)):
            raise ValueError(f"{total.name} 的能量网格、自旋或投影总和与原子 PDOS 不符")
    for name, expected in sums.items():
        actual = np.loadtxt(folder / name, ndmin=2)
        # sumpdos.x prints three significant digits for each density.
        if (actual.shape != (len(grid), expected.shape[1] + 1) or not np.isfinite(actual).all()
                or not np.allclose(actual[:, 0], grid, rtol=0, atol=1e-7)
                or not np.allclose(actual[:, 1:], expected, rtol=.0051, atol=1e-12)):
            raise ValueError(f"{name} 的能量网格或强度与原子投影求和不一致")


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
