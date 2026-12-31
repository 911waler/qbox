#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calculate effective masses from QE CBM.dat with correct k-unit conversion.

Reconstruct managed paths from the PW input, preserving true discontinuities.
The standalone fitter accepts energy in eV and distance in Angstrom^-1.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Sequence, Tuple

from ..io.band_path import line_path, path_vertices, read_blocks
from ..io.qe_trajectory import _summary_alat


def read_alat_angstrom(paths: Sequence[Path]) -> float:
    for path in paths:
        if not path or not path.is_file():
            continue
        text = path.read_text(errors="ignore").rsplit("Program PWSCF", 1)[-1]
        scale = None
        for line in text.splitlines():
            value = _summary_alat(line.strip())
            if value is not None:
                scale = value
                if line.lstrip().lower().startswith("celldm"):
                    break
        if scale is not None:
            return scale
    raise RuntimeError("未能从 QE 输出文件读取 alat。请用 --alat-angstrom 手动指定。")


def read_band_points(path: Path) -> List[Tuple[float, float]]:
    blocks = read_blocks(path)
    if len(blocks) != 1:
        raise ValueError(f"{path} 需要单条连续的 CBM 数据表")
    return blocks[0]


def read_labels_from_band_input(path: Path) -> List[str]:
    vertices, _ = path_vertices(path.read_text())
    return [label or f"K{n}" for n, (_, label) in enumerate(vertices, 1)]


def read_xcoords_from_bands_output(path: Path) -> List[float]:
    xcoords: List[float] = []
    pattern = re.compile(r"x coordinate\s+([-+]?\d*\.?\d+(?:[Ee][-+]?\d+)?)", re.I)
    for raw in path.read_text(errors="ignore").rsplit("Program BANDS", 1)[-1].splitlines():
        match = pattern.search(raw)
        if match:
            xcoords.append(float(match.group(1)))
    if not xcoords:
        raise RuntimeError(f"未能从 {path} 读取 high-symmetry x coordinate。")
    return xcoords


def merge_adjacent_duplicate_labels(labels: Sequence[str], xcoords: Sequence[float], tol: float) -> List[Tuple[str, float]]:
    if len(labels) != len(xcoords):
        raise RuntimeError(f"高对称点标签数({len(labels)})与 x 坐标数({len(xcoords)})不一致。")
    merged: List[Tuple[str, float]] = []
    for label, x in zip(labels, xcoords):
        clean = label.strip() or "K"
        if merged and abs(x - merged[-1][1]) <= tol:
            prev_label, prev_x = merged[-1]
            merged[-1] = (f"{prev_label}|{clean}", prev_x)
        else:
            merged.append((clean, x))
    return merged


def insert_split_duplicates(
    points: Sequence[Tuple[float, float]],
    split_xcoords: Sequence[float],
    tol: float,
) -> List[Tuple[float, float]]:
    """Duplicate internal high-symmetry points so the VASP fitter sees segments.

    QE crystal_b paths are continuous across most high-symmetry points; the
    existing fitter splits path segments only when adjacent k values repeat.
    """
    if len(points) < 3:
        return list(points)

    duplicate_after = set()
    k_values = [k for k, _ in points]
    for x in split_xcoords:
        idx = min(range(len(points)), key=lambda i: abs(k_values[i] - x))
        if idx == 0 or idx == len(points) - 1:
            continue
        if abs(k_values[idx] - x) > tol:
            raise ValueError(f"高对称点 {x:g} 无法与能带路径匹配，停止拟合。")
        prev_same = k_values[idx] == k_values[idx - 1]
        next_same = k_values[idx] == k_values[idx + 1]
        if prev_same or next_same:
            continue
        duplicate_after.add(idx)

    out: List[Tuple[float, float]] = []
    for idx, point in enumerate(points):
        out.append(point)
        if idx in duplicate_after:
            out.append(point)
    return out


def write_converted_band(points: Iterable[Tuple[float, float]], out: Path, scale: float) -> None:
    with out.open("w", encoding="utf-8") as fw:
        fw.write("# k(Angstrom^-1)  Energy(eV)\n")
        fw.write(f"# Converted from QE bands.x coordinate by scale = 2*pi/alat = {scale:.12f} Angstrom^-1\n")
        for k_qe, energy in points:
            fw.write(f"{k_qe * scale:.17g} {energy:.17g}\n")


def write_converted_labels(labels: Sequence[Tuple[str, float]], out: Path, scale: float) -> None:
    with out.open("w", encoding="utf-8") as fw:
        fw.write("# K-Label  K-Coordinate(Angstrom^-1)\n")
        for label, x_qe in labels:
            fw.write(f"{label:16s} {x_qe * scale:.17g}\n")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        description="Convert QE CBM.dat k-units to Angstrom^-1 and calculate effective mass."
    )
    parser.add_argument("-b", "--band", default="CBM.dat", help="QE CBM.dat file.")
    parser.add_argument("--band-input", default="vcrelax.bands.in", help="QE pw.x bands input with a crystal_b or tpiba_b path.")
    parser.add_argument("--bands-output", default="bands.out", help="QE bands.x output with high-symmetry x coordinates.")
    parser.add_argument("--qe-output", default="band.out", help="QE pw.x bands output used to read alat.")
    parser.add_argument("--scf-output", default="scf.out", help="Matching SCF run used to verify the source of the band edges.")
    parser.add_argument("--alat-angstrom", type=float, default=None, help="Override alat in Angstrom.")
    parser.add_argument("--converted-band", default="CBM_Ainv.dat", help="Converted CBM.dat output.")
    parser.add_argument("--converted-labels", default="KLABELS_QE_Ainv", help="Converted KLABELS output.")
    parser.add_argument("--vasp-script", required=True, help="Effective-mass fitting script supplied explicitly by the caller.")
    parser.add_argument("--no-split-at-labels", action="store_true", help="Do not duplicate high-symmetry k points for segment splitting.")
    parser.add_argument("--split-tol", type=float, default=5.0e-4, help="Tolerance in QE k-coordinate units for matching split points.")
    parser.add_argument("--dry-run", action="store_true", help="Only write converted files; do not run the fitting script.")
    args, passthrough = parser.parse_known_args(argv)

    band = Path(args.band)
    band_input = Path(args.band_input)
    bands_output = Path(args.bands_output)
    converted_band = Path(args.converted_band)
    converted_labels = Path(args.converted_labels)

    path = precise = None
    points = read_band_points(band)
    alat_angstrom = args.alat_angstrom
    if alat_angstrom is None or (band.parent / "bands.dat.gnu").is_file():
        from ..io.band_precision import recorded_edges
        from ..io.band_sources import source_paths
        from .band_edges_sources import verify_edges

        folder = band.resolve().parent
        try:
            record = verify_edges(folder, band_input)
            _, scf_log, _, band_log = source_paths(band_input)
            if (band.resolve() != folder / "CBM.dat" or bands_output.resolve() != folder / "bands.out"
                    or Path(args.qe_output).resolve() != band_log or Path(args.scf_output).resolve() != scf_log):
                raise ValueError("拟合输入与带边记录所用的日志或数据不符。")
            if alat_angstrom is not None and not math.isclose(alat_angstrom, record["alat_angstrom"], rel_tol=1e-5):
                raise ValueError("指定的 alat 与能带记录不符。")
            path = line_path(band_input, len(points))
            if path is None:
                raise ValueError("有效质量需要有明确分段的 crystal_b 或 tpiba_b 路径")
            if not math.isclose(path.alat, record["alat_angstrom"], rel_tol=1e-5):
                raise ValueError("输入晶格与输出 alat 不一致")
            alat_angstrom = path.alat
            precise = recorded_edges(folder)
        except (KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
            raise SystemExit(f"无法确认带边来源，请重新提取：{exc}") from exc
    if not math.isfinite(alat_angstrom) or alat_angstrom <= 0:
        raise RuntimeError("alat 必须大于 0。")

    scale = math.tau / alat_angstrom
    if path:
        if precise is None:
            print("警告：旧记录仅有 bands.x 的舍入能量，浅能谷曲率可能失真。", file=sys.stderr)
        else:
            print("使用与 bands.x 逐点核对的 PW XML 高精度导带能量。")
        energies = precise["conduction"] if precise else [e for _, e in points]
        points = list(zip(path.x, energies, strict=True))
        merged_labels = list(zip(*path.ticks()))
        if not args.no_split_at_labels:
            # Breaks already have two distinct k points at the same distance.
            for i, _ in reversed(path.vertices[1:-1]):
                if path.x[i-1] < path.x[i] < path.x[i+1]:
                    points.insert(i, points[i])
    else:
        # Standalone two-column data with an explicit scale and no PW provenance.
        labels = read_labels_from_band_input(band_input)
        xcoords = read_xcoords_from_bands_output(bands_output)
        merged_labels = merge_adjacent_duplicate_labels(labels, xcoords, tol=1.0e-6)
        if not args.no_split_at_labels:
            points = insert_split_duplicates(points, xcoords, tol=args.split_tol)

    write_converted_band(points, converted_band, scale)
    write_converted_labels(merged_labels, converted_labels, scale)

    print(f"[OK] alat = {alat_angstrom:.9f} Angstrom")
    print(f"[OK] k scale = 2*pi/alat = {scale:.12f} Angstrom^-1")
    print(f"[OK] wrote {converted_band}")
    print(f"[OK] wrote {converted_labels}")

    if args.dry_run:
        return

    cmd = [sys.executable]
    if os.environ.get("_QBOX_OFFLINE_ROOT"):
        cmd.extend(["-I", "-B"])
    cmd.extend([
        args.vasp_script,
        "-b",
        str(converted_band),
        "-l",
        str(converted_labels),
        *passthrough,
    ])
    print("[RUN] " + " ".join(cmd))
    raise SystemExit(subprocess.call(cmd))


if __name__ == "__main__":
    main()
