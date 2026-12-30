"""Prepare independent pw.x and projwfc.x inputs for a projected band path."""
import argparse
from contextlib import redirect_stdout
import math
from pathlib import Path
import re
import sys

from ..terminal_menu import read_text
from .fatband_soc import PseudoError, band_count, cif_pseudos, soc_pseudos, spin_variant
from .kpath import load_qe_snapshot, reciprocal_lattice_vectors, segment_length_inverse_angstrom
from .wannier_inputs import parse_namelists, rewrite_namelists
from .wannier_paths import automatic_path, qe_path_card


def parse_options(argv):
    parser = argparse.ArgumentParser(prog="qbox --task fatband", description="投影能带计算与重绘")
    parser.add_argument("source", nargs="?", help="SCF 输入文件或 CIF")
    parser.add_argument("--np", type=int, help="所有步骤的 MPI 进程数")
    parser.add_argument("--soc", choices=("off", "on", "both"), help="关闭、开启或对比 SOC（对比自动含 PDOS）")
    parser.add_argument("--soc-pseudo-dir", help="手动指定全相对论 UPF 目录，优先于自动选库，两组共用")
    parser.add_argument("--pdos", action="store_true", help="另算全网格投影，输出 Fatband 和 PDOS 组合图")
    parser.add_argument("--bands", help="从已有 bands 输入中读取 K_POINTS 和 nbnd")
    parser.add_argument("--project", default="", help="逗号分隔的投影组，如 Si:p,C,#2:s（默认按物种和角动量分组）")
    parser.add_argument("--plot-only", type=Path, metavar="DIR", help="从已有 Fatband 目录重绘")
    options = parser.parse_args(argv)
    if options.np is not None and options.np < 1:
        parser.error("--np 必须为正整数")
    if options.soc_pseudo_dir and options.soc not in ("on", "both"):
        parser.error("--soc-pseudo-dir 需要 --soc on 或 --soc both")
    if options.plot_only and (options.source or options.np or options.bands or options.pdos or options.soc):
        parser.error("--plot-only 不能与计算参数一起使用")
    return options


def k_card(text):
    """Locate just the K_POINTS rows, preserving labels and trailing QE cards."""
    lines = text.splitlines(keepends=True)
    headers = [i for i, line in enumerate(lines) if re.match(r"^\s*K_POINTS\b", line, re.I)]
    if len(headers) != 1:
        raise ValueError("输入必须包含一个 K_POINTS 卡片")
    start, = headers
    unit = lines[start].partition("!")[0].strip()[8:].strip(" {}()\t").lower()
    rows = []
    needed = {"automatic": 1, "gamma": 0}.get(unit)
    end = start + 1
    while len(rows) != needed:
        if end == len(lines):
            raise ValueError("K_POINTS 卡片不完整")
        data, _, label = lines[end].partition("!")
        end += 1
        if not data.strip():
            continue
        if needed is None:
            needed = 1 + int(data.strip())
            if needed < 2:
                raise ValueError("K_POINTS 数量无效")
        rows.append((data.split(), label.strip()))
    return "".join(lines[:start]), "".join(lines[start:end]), "".join(lines[end:]), unit, rows


def path_vertices(text):
    """Return expanded path indices, high-symmetry labels and breaks."""
    _, _, _, unit, rows = k_card(text)
    if unit not in ("crystal_b", "tpiba_b") or len(rows) < 3:
        raise ValueError("能带路径需要 K_POINTS crystal_b 或 tpiba_b，至少两个顶点")
    vertices, breaks, index = [], [], 0
    for fields, label in rows[1:]:
        if len(fields) != 4:
            raise ValueError("能带路径每行需要三个坐标和一个插值点数")
        steps = int(fields[3])
        if steps < 0:
            raise ValueError("路径插值点数不能为负")
        vertices.append((index, label.split()[0] if label else ""))
        # qbox's legacy path generator uses 1 between disjoint segments.
        if (steps == 0 or (steps == 1 and len(vertices) > 1)) and len(vertices) < len(rows) - 1:
            breaks.append(index)
        index += max(1, steps)
    return vertices, breaks


def mesh_size(text):
    _, _, _, unit, rows = k_card(text)
    if unit != "automatic" or len(rows[0][0]) != 6:
        raise ValueError("--pdos 需要 SCF 使用 K_POINTS automatic 均匀网格")
    grid = [int(x) for x in rows[0][0]]
    if min(grid[:3]) < 1 or any(s not in (0, 1) for s in grid[3:]):
        raise ValueError("无效的均匀 K 点网格")
    return math.prod(grid[:3])


def automatic_card(source, magnetic):
    cell, positions, species = load_qe_snapshot(source)
    path = automatic_path(cell, positions, species, magnetic=magnetic)
    for warning in path.warnings:
        print(f" 提示：{warning}")
    reciprocal = reciprocal_lattice_vectors(cell)
    lines = qe_path_card(path.segments).splitlines()
    starts = iter(path.segments)
    for i in range(2, len(lines)):
        data, _, label = lines[i].partition("!")
        coords, count = data.rsplit(maxsplit=1)
        if int(count) > 1:
            segment = next(starts)
            length = segment_length_inverse_angstrom(segment.start, segment.end, reciprocal)
            lines[i] = f"{coords} {max(4, math.ceil(length / .04))} !{label}"
    return "\n".join(lines) + "\n"


def print_cif_pseudos(labels, override, interactive):
    # Stdout is a private line protocol for the Bash PW input writer.
    with redirect_stdout(sys.stderr):
        try:
            directory, cutoff, matches = cif_pseudos(labels, override)
        except PseudoError as exc:
            if not interactive:
                raise
            selected = prompt_soc_directory(exc)
            directory, cutoff, matches = cif_pseudos(labels, selected)
        print(f" CIF 使用全相对论赝势库：{directory}")
        if cutoff:
            print(f" 采用 PseudoDojo normal 建议值，ecutwfc = {cutoff:g} Ry，请检查截断能收敛性。")
    print(directory)
    print(f"{cutoff:g}")
    for element, name in matches:
        print(element, name)


def prompt_soc_directory(exc):
    print(f" {exc}")
    selected = read_text(" 请输入每个元素仅含一个全相对论 UPF 的目录：", input_fn=input, cancel="").strip()
    if not selected:
        raise exc
    return selected


def prepare(directory, source, bands, pdos=False, mode="input", pseudo_dir="", interactive=False):
    text = source.read_text(encoding="utf-8")
    settings = parse_namelists(text)
    control = settings.get("control", {})
    system = settings.get("system", {})
    if str(control.get("calculation", "scf")).lower() != "scf" or not system:
        raise ValueError("需要 pw.x SCF 输入文件")
    if not control:
        raise ValueError("缺少 &CONTROL")
    prefix = control.get("prefix", "pwscf")
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", prefix):
        raise ValueError("无效的 QE prefix")
    if re.search(r"^\s*ADDITIONAL_K_POINTS\b", text, re.M | re.I):
        raise ValueError("暂不支持附加 K 点，请移除 ADDITIONAL_K_POINTS")
    if mode not in ("input", "on", "off", "both"):
        raise ValueError("无效的 SOC 计算模式")
    if mode in ("both", "on") or (mode == "input" and system.get("lspinorb")):
        try:
            text = soc_pseudos(text, settings, pseudo_dir)
        except PseudoError as exc:
            if not interactive:
                raise ValueError(f"{exc}。请使用 --soc-pseudo-dir 或 QBOX_SOC_PSEUDO_DIR 指定赝势目录") from exc
            text = soc_pseudos(text, settings, prompt_soc_directory(exc))
    pdos = pdos or mode == "both"
    # Generate the path once, including any segment breaks, for both variants.
    template_spinor = system.get("noncolin", False)
    nbnd = None
    if bands:
        template = Path(bands).read_text(encoding="utf-8")
        card = k_card(template)[1]
        template_system = parse_namelists(template).get("system", {})
        nbnd = template_system.get("nbnd")
        template_spinor = template_system.get("noncolin", template_spinor)
        print(f" 使用 {bands} 的能带路径和可用的 nbnd。")
    else:
        magnetic = system.get("nspin", 1) != 1 or system.get("noncolin", False)
        card = automatic_card(source, magnetic)
        print(" 使用 SeeK-path 自动生成高对称路径。")
    path_vertices(card)
    if pdos:
        print(f" PDOS 均匀网格：{mesh_size(text)} 个 K 点。")
    for variant in (("off", "on") if mode == "both" else (mode,)):
        target = directory
        if mode == "both":
            target = directory / ("SOC" if variant == "on" else "noSOC")
            target.mkdir()
        scf, count = text, nbnd
        if variant != "input":
            scf, spinor = spin_variant(text, system, variant == "on")
            if count is not None:
                count = band_count(count, template_spinor, spinor)
        _write_branch(target, scf, control, system, prefix, card, count, pdos)


def _write_branch(directory, text, control, system, prefix, card, nbnd, pdos):
    tmp = directory / "tmp"
    tmp.mkdir()
    common = dict(prefix=prefix, outdir=str(tmp), restart_mode="from_scratch", disk_io="low")
    if "wfcdir" in control:
        common["wfcdir"] = str(tmp)
    scf = rewrite_namelists(text, {"control": common})
    before, _, after, _, _ = k_card(scf)
    updates = {"control": {"calculation": "bands"},
               "electrons": {"startingpot": "file", "startingwfc": "atomic+random",
                             "diago_full_acc": True}}
    if nbnd is not None:
        if type(nbnd) is not int or nbnd < 1:
            raise ValueError("nbnd 必须为正整数")
        updates["system"] = {"nbnd": nbnd}
    if str(system.get("occupations", "")).lower().startswith("tetrahedra"):
        # A line path has no tetrahedra. Its eigenvalues use the SCF density.
        updates.setdefault("system", {})["occupations"] = "fixed"
    band_text = rewrite_namelists(before + card.rstrip() + "\n" + after, updates)
    proj = f"&PROJWFC\n  prefix = '{prefix}',\n  outdir = '{tmp}',\n  lsym = .false.,\n/\n"
    inputs = {"scf": scf, "bands": band_text, "projwfc": proj}
    if pdos:
        # Sample the full grid without reconstructing orbital or site weights
        # by symmetry. Both NSCF and bands read the identical SCF density.
        inputs["mesh"] = rewrite_namelists(scf, {
            "control": {"calculation": "nscf"},
            "system": {"nosym": True, "noinv": True},
            "electrons": updates["electrons"],
        })
        inputs["mesh_proj"] = proj
    for name, content in inputs.items():
        (directory / f"{name}.in").write_text(content, encoding="utf-8")


def complete_nbnd(directory, paired_scalar=None):
    target = directory / "bands.in"
    text = target.read_text()
    nbnd = parse_namelists(text)["system"].get("nbnd")
    if nbnd is None:
        # Use the actual SCF state count, including the spinor case.
        match = re.search(r"number of Kohn-Sham states\s*=\s*(\d+)", (directory / "scf.out").read_text())
        if not match:
            raise ValueError("无法从 SCF 获取能带数，请指定 nbnd")
        n = int(match[1])
        nbnd = max(n + 8, (3 * n + 1) // 2)
        if paired_scalar:
            scalar = parse_namelists((paired_scalar / "bands.in").read_text())["system"]
            nbnd = band_count(scalar["nbnd"], scalar.get("noncolin", False), True)
            if nbnd < n:
                raise ValueError("对照组能带数不足，请核对两组电子数")
        target.write_text(rewrite_namelists(text, {"system": {"nbnd": nbnd}}))
        print(f" 根据 SCF 的 {n} 条能带设置 bands 的 nbnd = {nbnd}。")
    mesh = directory / "mesh.in"
    if mesh.exists():
        mesh.write_text(rewrite_namelists(mesh.read_text(), {"system": {"nbnd": nbnd}}))


def projection_file(directory):
    prefix = parse_namelists((directory / "bands.in").read_text())["control"]["prefix"]
    return directory / "tmp" / f"{prefix}.save" / "atomic_proj.xml"


if __name__ == "__main__":
    try:
        if sys.argv[1] == "cif-pseudos":
            print_cif_pseudos(sys.argv[4:], sys.argv[2], sys.argv[3] == "1")
        elif sys.argv[1] == "prepare":
            prepare(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5] == "1",
                    sys.argv[6], sys.argv[7], sys.argv[8] == "1")
        elif sys.argv[1] == "save-mesh":
            directory = Path(sys.argv[2])
            projection_file(directory).rename(directory / "mesh.xml")
        elif sys.argv[1] == "nbnd":
            complete_nbnd(Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)
        else:
            raise ValueError("未知的工作流步骤")
    except (OSError, ValueError, ImportError, EOFError) as exc:
        sys.exit(f"Fatband 输入错误：{exc}")
