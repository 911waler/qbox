"""Prepare independent pw.x and projwfc.x inputs for a projected band path."""
import argparse
from contextlib import redirect_stdout
import json
import math
from pathlib import Path
import re
import sys

from ..terminal_menu import read_text
from .band_count import recommended_bands, uses_spinors, with_empty_bands
from .band_path import k_card, mesh_size, path_vertices
from .fatband_soc import PseudoError, band_count, cif_pseudos, soc_pseudos, spin_variant
from .kpath import load_qe_snapshot, reciprocal_lattice_vectors, segment_length_inverse_angstrom
from .wannier_inputs import _qe_value, parse_namelists, rewrite_namelists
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
        print(f" 使用全相对论赝势库：{directory}")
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


def _check_discovered_path(source, bands, settings, template, unit):
    """An automatically found path is meaningful only in the original basis."""
    if str(template.get("control", {}).get("calculation", "")).lower() != "bands":
        raise ValueError("缺少可验证的 bands 计算类型")
    if template["control"].get("prefix", "pwscf") != settings["control"].get("prefix", "pwscf"):
        raise ValueError("prefix 不一致")
    cell, sites, labels = load_qe_snapshot(source)
    other, positions, symbols = load_qe_snapshot(bands)
    if any(abs(x-y) > 1e-6 for a, b in zip(cell, other) for x, y in zip(a, b)):
        raise ValueError("晶格基矢不一致")
    if labels != symbols or any(abs(x-y-round(x-y)) > 1e-6
                                for a, b in zip(sites, positions) for x, y in zip(a, b)):
        raise ValueError("原子标签、顺序或位置不一致")
    left, right = settings["system"], template["system"]
    for key, default in (("nspin", 1), ("noncolin", False), ("lspinorb", False), ("tot_charge", 0)):
        if left.get(key, default) != right.get(key, default):
            raise ValueError(f"{key} 不一致，不能沿用旧路径和 nbnd")
    if unit == "tpiba_b":
        from .qe_lattice import alat_angstrom
        if not math.isclose(alat_angstrom(left, cell), alat_angstrom(right, other), abs_tol=1e-7):
            raise ValueError("tpiba_b 的 alat 不一致")


def prepare(directory, source, bands, pdos=False, mode="input", pseudo_dir="", interactive=False,
            auto_bands=False):
    from .hubbard import validate_hubbard
    text = source.read_text(encoding="utf-8")
    validate_hubbard(text)
    settings = parse_namelists(text)
    control = settings.get("control", {})
    system = settings.get("system", {})
    if str(control.get("calculation", "scf")).lower() != "scf" or not system:
        raise ValueError("需要 pw.x SCF 输入文件")
    if any(str(settings.get("electrons", {}).get(key, "")).lower().strip() == "file"
           for key in ("startingpot", "startingwfc")):
        raise ValueError("Fatband 使用独立空目录，无法继承 startingpot/startingwfc='file'。请提供可从头计算的 SCF 输入")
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
    template_spinor = uses_spinors(system)
    nbnd = None
    card = None
    provenance = {"source": "automatic"}
    if bands:
        try:
            template = Path(bands).read_text(encoding="utf-8")
            model = parse_namelists(template)
            _, candidate, _, unit, _ = k_card(template)
            path_vertices(candidate)
            if auto_bands:
                _check_discovered_path(source, bands, settings, model, unit)
            count = model.get("system", {}).get("nbnd")
            if count is not None and (type(count) is not int or count < 1):
                raise ValueError("模板 nbnd 不是正整数")
        except (OSError, ValueError) as exc:
            if not auto_bands:
                raise
            print(f" 忽略自动找到的 {bands} 及其 nbnd：{exc}。", file=sys.stderr)
        else:
            card, nbnd = candidate, count
            template_system = model.get("system", {})
            if "nspin" in template_system or "noncolin" in template_system:
                template_spinor = uses_spinors(template_system)
            origin = "matched" if auto_bands else "explicit"
            provenance = {"source": origin, "template": str(Path(bands).resolve())}
            print(f" 使用 {bands} 的 {unit} 路径及可用的 nbnd。")
            if not auto_bands:
                print(" --bands 是显式模板，坐标按当前 SCF 的倒格基矢或 2π/alat 解释，请确认路径适用。")
    if card is None:
        magnetic = system.get("nspin", 1) != 1 or uses_spinors(system)
        card = automatic_card(source, magnetic)
        print(" 使用 SeeK-path 自动生成高对称路径。")
    path_vertices(card, explain_one=True)
    provenance["band_count_source"] = ("template" if nbnd is not None else
                                       "scf" if "nbnd" in system else "auto")
    provenance["unit"] = k_card(card)[3]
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
        elif count is not None:
            count = band_count(count, template_spinor, uses_spinors(system))
        _write_branch(target, scf, control, system, prefix, card, count, pdos)
        (target / "path_source.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + "\n")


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
    proj = f"&PROJWFC\n  prefix = '{prefix}',\n  outdir = {_qe_value(str(tmp))},\n  lsym = .false.,\n/\n"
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
    from .execution import validate_pair
    from .electron_count import count_electrons
    from .pw_compat import check_filling
    from .ldos_identity import check_save_path
    check_save_path(prefix, str(tmp))
    for name, content in inputs.items():
        (directory / f"{name}.in").write_text(content, encoding="utf-8")
    # Fatband runs in its own scratch directory, outside the shared PW runner.
    # Validate the actual spin variant and its UPFs before any SCF is launched.
    check_filling(parse_namelists(scf)["system"], count_electrons(scf), scf=True)
    validate_pair(directory / "scf.in", directory / "bands.in", "bands")
    if pdos:
        validate_pair(directory / "scf.in", directory / "mesh.in", "nscf")


def complete_nbnd(directory, paired_scalar=None):
    target = directory / "bands.in"
    text = target.read_text()
    system = parse_namelists(text)["system"]
    nbnd = system.get("nbnd")
    record = directory / "path_source.json"
    origin = json.loads(record.read_text()).get("band_count_source") if record.exists() else None
    if nbnd is None or origin in ("scf", "auto"):
        # A ground-state basis can contain only occupied states. Keep any
        # explicit path request, and expand inherited counts for spectroscopy.
        log = (directory / "scf.out").read_text()
        match = re.search(r"number of Kohn-Sham states\s*=\s*(\d+)", log)
        electrons = re.search(r"number of electrons\s*=\s*([0-9.]+)", log)
        if not match:
            raise ValueError("无法从 SCF 获取能带数，请指定 nbnd")
        n = int(match[1])
        nbnd = (max(n, recommended_bands(system, float(electrons[1]))) if electrons
                else with_empty_bands(n, nbnd or 0))
        if paired_scalar:
            scalar = parse_namelists((paired_scalar / "bands.in").read_text())["system"]
            nbnd = band_count(scalar["nbnd"], uses_spinors(scalar), True)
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
                    sys.argv[6], sys.argv[7], sys.argv[8] == "1", sys.argv[9:10] == ["1"])
        elif sys.argv[1] == "save-mesh":
            directory = Path(sys.argv[2])
            projection_file(directory).rename(directory / "mesh.xml")
        elif sys.argv[1] == "nbnd":
            complete_nbnd(Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)
        else:
            raise ValueError("未知的工作流步骤")
    except (OSError, ValueError, ImportError, EOFError) as exc:
        sys.exit(f"Fatband 输入错误：{exc}")
