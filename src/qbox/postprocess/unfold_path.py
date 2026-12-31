"""Distances and discontinuities shared by unfold plots and mass fits."""
import math

import numpy as np


def reconstruct_k_distance(meta, expected_nk):
    if expected_nk < 2:
        raise SystemExit("展开路径至少需要两个 k 点。")
    saved = np.asarray(meta.get("k_distance_inverse_angstrom", []), dtype=float)
    segments = meta.get("segment_point_counts", [])
    if not segments:
        if (saved.shape == (expected_nk,) and np.all(np.isfinite(saved))
                and np.all(np.diff(saved) >= 0) and saved[-1] > saved[0]):
            return saved
        raise SystemExit("unfold-metadata.json 缺少路径分段信息")
    result = np.full(expected_nk, np.nan, dtype=float)
    cursor = None
    cumulative = 0.0
    previous_end = None
    for item in segments:
        count = int(item["points"])
        if cursor is None:
            start = 0
        elif previous_end == item["start"]:
            start = cursor
        else:
            start = cursor + 1
        end = start + count
        if end >= expected_nk:
            raise SystemExit("metadata 路径点数超过 enk.dat 的 nk")
        length = float(item["length_inverse_angstrom"])
        if count < 1 or not math.isfinite(length) or length <= 0:
            raise SystemExit("展开路径存在无效的段长或点数")
        result[start:end + 1] = np.linspace(cumulative, cumulative + length, count + 1)
        cumulative += length
        cursor = end
        previous_end = item["end"]
    if cursor != expected_nk - 1 or np.any(~np.isfinite(result)):
        raise SystemExit(
            f"metadata 与 enk.dat 的 K 点数不一致：metadata last={cursor}, nk={expected_nk}"
        )
    if saved.size and (saved.shape != result.shape or not np.allclose(saved, result, rtol=1e-9, atol=1e-10)):
        raise SystemExit("展开路径距离与分段信息不符")
    return result


def continuous_sections(distance):
    cuts = np.flatnonzero(np.diff(distance) <= 1e-12) + 1
    for start, stop in zip([0, *cuts], [*cuts, len(distance)]):
        yield slice(start, stop)


def scf_reference(output):
    from ..io.qe_energy import reference

    scf = output / "scf.out"
    prefix_file = output / "unfold.prefix"
    prefix = prefix_file.read_text().strip() if prefix_file.is_file() else None
    if not scf.is_file() or any(scf.stat().st_mtime_ns > (output / name).stat().st_mtime_ns
                                for name in ("enk.dat", "wnk.dat")):
        return None, None
    level, _, kind = reference([scf], prefix)
    if level is None or not math.isfinite(level):
        return None, None
    print(f"展开图能量参考 {kind} = {level:.8f} eV，来源 {scf}")
    return level, kind
