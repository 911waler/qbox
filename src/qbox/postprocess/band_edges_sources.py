"""Track the path, filling, length scale and tables used for a QE mass fit."""
import json
import math
import os
from pathlib import Path
import sys

from ..io.band_precision import EDGES, recorded_edges
from ..io.band_sources import checked_filling, checked_sources, digest, find_input, write_text
from .band_edges import ordered_bands


def checked_rank(directory, source=None):
    source = source or find_input(directory)
    data = directory / "bands.dat.gnu"
    inputs = checked_sources(data, source, directory / "bands.out")
    return checked_filling(inputs), inputs


def edge_record(directory, method, selection, source=None):
    from .effective_mass_qe import read_alat_angstrom

    rank, inputs = checked_rank(directory, source)
    data = directory / "bands.dat.gnu"
    bands_log = directory / "bands.out"
    edges = [directory / name for name in ("VBM.dat", "CBM.dat")]
    blocks = ordered_bands(data)
    if len(blocks) <= rank:
        raise ValueError("缺少完整导带。")
    if max(e for _, e in blocks[rank-1]) >= min(e for _, e in blocks[rank]) - 1e-7:
        raise ValueError("能带路径未显示分离的占据带与空带。")
    if method == "manual_reference":
        if not max(e for _, e in blocks[rank-1]) < selection < min(e for _, e in blocks[rank]):
            raise ValueError("指定分界与实际填充不符，仅保留能量包络。")
    elif method != "electron_count" or selection != rank:
        raise ValueError("选带与实际填充不符。")
    for path, block in zip(edges, blocks[rank-1:rank+1]):
        if path.read_text() != "".join(f"{k:12.6f} {e:14.8f}\n" for k, e in block):
            raise ValueError(f"{path} 与本轮能带的逐 k 点数据不一致。")
    alat = read_alat_angstrom([inputs[3]])
    if not math.isfinite(alat) or alat <= 0 or not math.isclose(
            alat, read_alat_angstrom([inputs[1]]), rel_tol=1e-5):
        raise ValueError("SCF 和能带计算的 alat 不一致或无效。")
    paths = [*inputs, bands_log, data, *edges]
    if recorded_edges(directory) is not None:
        paths.append(directory / EDGES)
    return {"selection_method": method, "selection": selection, "valence_rank": rank,
            "alat_angstrom": alat, "band_input": inputs[2].name,
            "sha256": {os.path.relpath(path, directory): digest(path) for path in paths}}


def verify_edges(directory, source=None):
    record = json.loads((directory / "band-edges.json").read_text())
    if source is None:
        name = record["band_input"]
        if Path(name).name != name:
            raise ValueError("带边来源记录中的输入文件名不合法。")
        source = directory / name
    current = edge_record(directory, record["selection_method"], record["selection"], source)
    if current != record:
        raise ValueError("带边、路径或来源与提取记录不一致，请重新提取带边。")
    return record


def main(argv):
    action, directory, *args = argv
    directory = Path(directory).resolve()
    if action == "rank":
        print(checked_rank(directory, Path(args[0]) if args else None)[0])
    elif action == "record":
        method, value, *source = args
        record = edge_record(directory, method, float(value), Path(source[0]) if source else None)
        write_text(directory / "band-edges.json", json.dumps(record, indent=2) + "\n")
    elif action == "verify":
        verify_edges(directory)
    elif action == "input":
        print(directory / verify_edges(directory)["band_input"])
    else:
        raise ValueError("未知带边来源操作。")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (KeyError, OSError, ValueError, RuntimeError, TypeError) as exc:
        sys.exit(f"带边来源检查失败：{exc}")
