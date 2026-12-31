"""Bind unfold.x to the actual bands input and to its generated supercell path."""
import json
import math
import os
from pathlib import Path
import re
import sys

from .file_records import digest, write_text
from .band_path import k_card
from .wannier_inputs import (_determinant, _integer, _number, _parse_namelists,
                              _qe_value, parse_namelists)


def _model(root, prefix):
    text = (root / f"{prefix}.bands.in").read_text()
    model = parse_namelists(text)
    control = model["control"]
    if control.get("prefix", "pwscf") != prefix or control["calculation"].lower() != "bands":
        raise ValueError("bands 的前缀或计算类型不匹配")
    outdir = control.get("outdir", os.getenv("ESPRESSO_TMPDIR", "."))
    if not isinstance(outdir, str) or not outdir.strip():
        raise ValueError("bands 的 outdir 无效")
    nbnd = _integer(model["system"]["nbnd"], "nbnd")
    metadata = json.loads((root / "unfold-metadata.json").read_text())
    if "defect_sha256" in metadata:
        from .cif_structure import check_qe_structure
        defect = root / f"{prefix}.cif"
        if digest(defect) != metadata["defect_sha256"]:
            raise ValueError("缺陷结构与展开路径的来源不一致，请重新生成展开输入")
        check_qe_structure(defect, root / f"{prefix}.bands.in")
    matrix = metadata["SC_for_unfold"]
    if (len(matrix) != 3 or any(len(row) != 3 or any(type(x) is not int for x in row)
                                for row in matrix) or _determinant(matrix) <= 0
            or matrix != metadata["M_rows"] or _determinant(matrix) != metadata["det_M"]):
        raise ValueError("展开超胞矩阵与几何记录不符")
    _, _, _, unit, rows = k_card(text)
    points = metadata["expanded_kpoints_sc_fractional"]
    ticks = metadata["tick_indices"]
    if unit != "crystal_b" or len(rows) < 3 or len(ticks) != len(rows)-1:
        raise ValueError("展开路径顶点数或坐标系不符")
    vertices = []
    for fields, _ in rows[1:]:
        if len(fields) != 4:
            raise ValueError("展开路径需要三维坐标与插值点数")
        vertices.append(([_number(v) for v in fields[:3]], _integer(fields[3], "k steps")))
    index = 0
    for i, (start, steps) in enumerate(vertices):
        if index != ticks[i] or index + steps > len(points):
            raise ValueError("bands 路径分段与展开记录不符")
        end = vertices[min(i+1, len(vertices)-1)][0]
        for j in range(steps):
            expected = [a + (b-a)*j/steps for a, b in zip(start, end)]
            if len(points[index]) != 3 or not all(
                    math.isclose(a, b, abs_tol=1e-8, rel_tol=0)
                    for a, b in zip(points[index], expected)):
                raise ValueError(f"bands 第 {index+1} 个 k 点与展开记录不符")
            index += 1
    if index != len(points) or vertices[-1][1] != 1:
        raise ValueError("展开路径点数不符")
    return outdir, nbnd, matrix


def _validate(text, root, prefix, outdir, nbnd, matrix):
    sections, values, clean = _parse_namelists(text)
    section = sections["inputpp"]
    params = values["inputpp"]
    names = {"prefix", "outdir", "first_band", "last_band", "sumover_g_uc",
             "sc(1,:)", "sc(2,:)", "sc(3,:)"}
    if set(values) != {"inputpp"} or set(params) != names or params["sumover_g_uc"] is not True:
        raise ValueError("unfold.in 设置不完整或不支持，请重新生成")
    if params["prefix"] != prefix or (root / params["outdir"]).resolve() != (root / outdir).resolve():
        raise ValueError("unfold.in 的 prefix/outdir 与 bands 输入不符")
    if not _integer(params["first_band"], "first_band") <= _integer(params["last_band"], "last_band") <= nbnd:
        raise ValueError(f"展开能带范围必须满足 1 ≤ first_band ≤ last_band ≤ {nbnd}")
    for i, row in enumerate(matrix, 1):
        start = section.spans[f"sc({i},:)"][0]
        match = re.match(r"([+-]?\d+)\s*,\s*([+-]?\d+)\s*,\s*([+-]?\d+)(?=\s*,?\s*(?:[a-zA-Z]|$))",
                         clean[start:section.close])
        if not match or list(map(int, match.groups())) != row:
            raise ValueError(f"unfold.in 中 SC({i},:) 与展开超胞矩阵不符")


def _sources(root, prefix):
    if not prefix or Path(prefix).name != prefix:
        raise ValueError("展开前缀无效")
    names = ("unfold.prefix", "unfold-metadata.json", "unfold.in", f"{prefix}.scf.in",
             f"{prefix}.bands.in", "scf.out", "bands.out")
    return {name: digest(root / name) for name in names}


def _results(root):
    return {name: digest(root / name) for name in ("enk.dat", "wnk.dat")}


def check_results(root, band_rows):
    """Check generated results even on a later, independent edge extraction."""
    manifest = root / "unfold-run.json"
    if manifest.exists() or manifest.is_symlink():
        record = json.loads(manifest.read_text())
        prefix = (root / "unfold.prefix").read_text().strip()
        if (not isinstance(record, dict) or record.get("inputs") != _sources(root, prefix)
                or record.get("outputs") != _results(root)):
            raise ValueError("展开未完成，或展开数据、PW 输入、日志及路径记录已不再匹配")
    else:
        print(" 警告：旧展开数据没有运行记录，请人工核实来源。", file=sys.stderr)
    source = root / "unfold.in"
    if not source.exists():
        print(" 缺少 unfold.in，仅按数据行从 1 开始编号。", file=sys.stderr)
        return 1
    settings = parse_namelists(source.read_text())["inputpp"]
    first = _integer(settings.get("first_band", 1), "first_band")
    last = _integer(settings.get("last_band", first+band_rows-1), "last_band")
    if last-first+1 != band_rows:
        raise ValueError("展开输出的行数与请求的能带范围不符")
    return first


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) == 2 and args[0] == "nbnd":
            print(_integer(parse_namelists(Path(args[1]).read_text())["system"]["nbnd"], "nbnd"))
            return
        if len(args) == 3 and args[0] in ("check", "begin", "record"):
            action, prefix, directory = args
            root = Path(directory)
            if (root / "unfold.prefix").read_text().strip() != prefix:
                raise ValueError("展开前缀文件不符")
            _validate((root / "unfold.in").read_text(), root, prefix, *_model(root, prefix))
            if action != "check":
                manifest = root / "unfold-run.json"
                record = {"inputs": _sources(root, prefix)}
                if action == "record":
                    if json.loads(manifest.read_text()) != record:
                        raise ValueError("展开计算期间输入或日志发生变化")
                    for name in ("enk.dat", "wnk.dat"):
                        if not (root / name).stat().st_size:
                            raise ValueError(f"{name} 为空")
                    record["outputs"] = _results(root)
                write_text(manifest, json.dumps(record, sort_keys=True, indent=2) + "\n")
            return
        prefix, first, last, directory = args
        root = Path(directory)
        outdir, nbnd, matrix = _model(root, prefix)
        lines = ["&inputpp", f"  outdir       = {_qe_value(outdir)}",
                 f"  prefix       = {_qe_value(prefix)}",
                 f"  first_band   = {_integer(first, 'first_band')}",
                 f"  last_band    = {_integer(last, 'last_band')}", "  sumover_G_uc = .true."]
        for index, row in enumerate(matrix, 1):
            lines.append(f"  SC({index},:)      = {row[0]}, {row[1]}, {row[2]}")
        text = "\n".join(lines) + "\n/\n"
        _validate(text, root, prefix, outdir, nbnd, matrix)
        write_text(root / "unfold.in", text)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise SystemExit(f"展开输入检查失败：{exc}") from exc


if __name__ == "__main__":
    main()
