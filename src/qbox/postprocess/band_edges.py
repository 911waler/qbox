"""Extract energy-ranked band edges on a common QE path."""
import math
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile


def ordered_bands(path):
    """bands.x can track symmetry/overlap instead of sorting by energy."""
    blocks, current = [], []
    for line in path.read_text().splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = []
            continue
        fields = line.split()
        if len(fields) < 2:
            raise ValueError("能带文件中存在不完整记录。")
        x, energy = map(float, fields[:2])
        if not math.isfinite(x) or not math.isfinite(energy):
            raise ValueError("能带数据中存在非有限值。")
        current.append((x, energy))
    if current:
        blocks.append(current)
    if not blocks:
        raise ValueError("能带文件为空。")
    grid = [x for x, _ in blocks[0]]
    if any([x for x, _ in block] != grid for block in blocks[1:]):
        raise ValueError("各条能带的 k 点路径不一致或记录不完整。")
    ordered = [[] for block in blocks]
    for x, column in zip(grid, zip(*blocks)):
        for band, energy in zip(ordered, sorted(e for _, e in column)):
            band.append((x, energy))
    return ordered


def write_edges(vbm, cbm, paths, require_pair=False):
    if vbm and cbm and max(e for _, e in vbm) >= min(e for _, e in cbm) - 1e-7:
        raise ValueError("价带与导带接触或重叠，无法提取有带隙的 VBM/CBM。")
    if not (vbm or cbm):
        return 1
    if require_pair and not (vbm and cbm):
        return 2
    for block, path in zip((vbm, cbm), paths):
        if block:
            with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
                out.writelines(f"{k:12.6f} {e:14.8f}\n" for k, e in block)
            Path(out.name).replace(path)
        elif path.is_file() or path.is_symlink():
            with NamedTemporaryFile(dir=path.parent, prefix=path.name+".previous.", delete=False) as backup:
                pass
            path.replace(backup.name)
            print(f"本次缺少 {path.name}，已保留旧文件 {backup.name}", file=sys.stderr)
    return 0 if vbm and cbm else 2


def main(argv=None):
    source, vbm, cbm, vpath, cpath, *flags = sys.argv[1:] if argv is None else argv
    try:
        blocks = ordered_bands(Path(source))
        print(len(blocks))
        edges = [blocks[i-1] if 1 <= i <= len(blocks) else None for i in (int(vbm), int(cbm))]
        if not edges[0]:
            raise SystemExit(1)
        raise SystemExit(write_edges(*edges, (Path(vpath), Path(cpath)), "--require-pair" in flags))
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
