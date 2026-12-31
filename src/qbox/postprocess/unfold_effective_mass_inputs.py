"""postprocess.unfold effective mass inputs: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    import numpy as np
    from ..io.file_records import digest
    from ..io.execution import validate_pair
    from ..io.qe_energy import filled_band_count
    from .unfold_path import reconstruct_k_distance
    import json
    import math
    import pathlib
    import sys

    cbm_path, metadata_path, converted_path, labels_path = map(pathlib.Path, _argv[1:])
    metadata = json.loads(metadata_path.read_text())
    directory = cbm_path.parent
    report_path = directory / "band-edge-summary.json"
    if not report_path.is_file():
        raise SystemExit("缺少展开带边来源与分支记录，请重新提取包络。")
    report = json.loads(report_path.read_text())
    threshold = report.get("normalized_weight_threshold", 0)
    if not 0 < threshold <= 1:
        raise SystemExit("展开有效质量需要正的谱权重阈值，请重新提取包络。")
    if report.get("crossing_bands") or report.get("touching_reference", True):
        raise SystemExit("存在穿越或触及能量分界的展开态，仅保留包络。")
    for name in ("enk.dat", "wnk.dat", "unfold-metadata.json", "CBM.dat", "VBM.dat",
                 "CBM_unfold_detail.dat", "VBM_unfold_detail.dat", "unfold.in", "scf.out",
                 "bands.out", "unfold.prefix"):
        path = directory / name
        if not path.is_file() or report.get("sha256", {}).get(name) != digest(path):
            raise SystemExit(f"展开带边缺少对应的 {name} 或该文件已变化，请核对来源后重新提取包络。")
    prefix = (directory / "unfold.prefix").read_text().strip()
    if not prefix or pathlib.Path(prefix).name != prefix:
        raise SystemExit("展开计算前缀无效。")
    scf, bands = (directory / f"{prefix}.{stage}.in" for stage in ("scf", "bands"))
    try:
        validate_pair(scf, bands, "bands", offline=True)
        for path in (scf, bands):
            if report["sha256"].get(path.name) != digest(path):
                raise ValueError(f"{path} 与展开记录不符。")
        rank = filled_band_count(scf, directory / "scf.out", bands, directory / "bands.out")
    except (ValueError, OSError, KeyError) as exc:
        raise SystemExit(f"展开能带无法确认绝缘填充，仅保留包络：{exc}") from exc
    if report.get("cbm_missing_kpoints") or report.get("vbm_missing_kpoints"):
        raise SystemExit("展开路径存在缺失的带边或权重，仅保留包络。")
    k_distance = reconstruct_k_distance(metadata, report["nk"])
    tick_indices = [int(value) for value in metadata.get("tick_indices", [])]
    tick_labels = [str(value) for value in metadata.get("tick_labels", [])]

    points = []
    for raw in cbm_path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) >= 2:
            points.append((float(fields[0]), float(fields[1])))

    if not points:
        raise SystemExit(f"{cbm_path} 没有可用的 CBM 数据")
    if len(points) != len(k_distance):
        raise SystemExit(
            f"{cbm_path} 仅包含 {len(points)} 个 K 点，但 unfold metadata 包含 "
            f"{len(k_distance)} 个，无法确认完整的展开分支"
        )
    if any(not math.isfinite(k) or not math.isfinite(e) for k, e in points):
        raise SystemExit("展开路径出现非有限数值。")
    if any(abs(k - expected) > 2.0e-6 for (k, _energy), expected in zip(points, k_distance)):
        raise SystemExit(f"{cbm_path} 的 K 距离与 {metadata_path} 不一致")
    if not tick_indices or len(tick_indices) != len(tick_labels):
        raise SystemExit(f"{metadata_path} 缺少完整 tick_indices/tick_labels")
    if tick_indices[0] != 0 or tick_indices[-1] != len(points) - 1:
        raise SystemExit(f"{metadata_path} 的首尾高对称点索引无效")

    if any(i >= j for i, j in zip(tick_indices, tick_indices[1:])):
        raise SystemExit("展开路径标签索引必须递增。")
    ambiguous = set(report["ambiguous_cbm_k_indices"])
    for name in ("VBM", "CBM"):
        detail = np.loadtxt(directory / f"{name}_unfold_detail.dat", ndmin=2)
        if detail.shape != (len(points), 7):
            raise SystemExit("展开带边细表不完整。")
        index, distance, energy, _, band, weight, normalized = detail.T
        if (not np.array_equal(index, np.arange(1, len(points) + 1))
                or not np.allclose(distance, k_distance, rtol=0, atol=2e-9)
                or not np.all(np.isfinite(detail[:, [0, 1, 2, 4, 5, 6]]))
                or np.any(weight <= 0) or np.any(normalized < threshold * (1 - 1e-9))
                or np.any(band != np.round(band))
                or (name == "VBM" and np.any(band > rank))
                or (name == "CBM" and (np.any(band <= rank)
                    or not np.allclose(energy, [e for _, e in points], rtol=0, atol=2e-9)))):
            raise SystemExit(f"{name} 的带号、占据、权重或能量不符，仅保留包络。")
        if name == "CBM":
            points = [(k, e, 0 if i+1 in ambiguous else int(band[i]), normalized[i])
                      for i, (k, e) in enumerate(points)]

    split_indices = set(tick_indices[1:-1])
    converted_points = []
    for index, point in enumerate(points):
        converted_points.append(point)
        if index not in split_indices:
            continue
        previous_same = index > 0 and abs(points[index - 1][0] - point[0]) <= 1.0e-10
        next_same = index + 1 < len(points) and abs(points[index + 1][0] - point[0]) <= 1.0e-10
        if not previous_same and not next_same:
            converted_points.append(point)

    merged_labels = []
    for index, label in zip(tick_indices, tick_labels):
        x = k_distance[index]
        clean = label.strip() or "K"
        if merged_labels and abs(x - merged_labels[-1][1]) <= 1.0e-10:
            merged_labels[-1] = (f"{merged_labels[-1][0]}|{clean}", x)
        else:
            merged_labels.append((clean, x))

    with converted_path.open("w") as handle:
        handle.write("# k(Angstrom^-1)  Energy(eV)  band_index(0=ambiguous)  normalized_weight\n")
        handle.write("# Prepared directly from QE unfold CBM.dat; no alat conversion applied.\n")
        for k, energy, branch, weight in converted_points:
            handle.write(f"{k:14.9f} {energy:16.9f} {branch:d} {weight:.10e}\n")

    with labels_path.open("w") as handle:
        handle.write("# K-Label  K-Coordinate(Angstrom^-1)\n")
        for label, x in merged_labels:
            handle.write(f"{label:16s} {x:14.9f}\n")

    print(f"[OK] unfold CBM K 点：{len(points)}；插入分段边界后：{len(converted_points)}")
    print(f"[OK] wrote {converted_path}")
    print(f"[OK] wrote {labels_path}")


if __name__ == "__main__":
    main()
