"""Extract energy-ranked band edges on a common QE path."""
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from ..io.band_path import read_blocks
from ..io.band_precision import recorded_edges
from ..io.band_sources import require_current_data


def ordered_bands(path):
    """bands.x can track symmetry/overlap instead of sorting by energy."""
    blocks = read_blocks(path)
    grid = [x for x, _ in blocks[0]]
    ordered = [[] for block in blocks]
    for x, column in zip(grid, zip(*blocks)):
        for band, energy in zip(ordered, sorted(e for _, e in column)):
            band.append((x, energy))
    if path.name == "bands.dat.gnu":
        require_current_data(path)
        precise = recorded_edges(path.parent)
        if precise and "rank" in precise:
            first = precise["rank"] - 1
            for i, key in enumerate(("valence", "conduction"), first):
                ordered[i] = list(zip(grid, precise[key], strict=True))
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
