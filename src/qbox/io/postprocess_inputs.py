"""Standalone QE menus. Resolve the PW run root before choosing a reference."""
from pathlib import Path
import re
import sys

from .ldos_identity import check_name, check_path, check_save_path, pw_identity, relative_outdir, save_locations, selected_prefix
from .ldos_reference import dense_grid
from .qe_values import integer as _integer, number as _number
from .qe_energy import last_level, usable_logs
from .wannier_inputs import parse_namelists


def pw_target(task, filename, alias, root):
    """Respect an explicit PW input. For structure arguments check sibling inputs."""
    source = Path(filename) if filename else None
    # Task 7 also accepts a bare project name in place of a file.
    if task == "bands" and source and filename == alias and not source.exists():
        source = None
    if source:
        check_path(filename)
        if not source.is_file():
            raise ValueError(f"找不到输入文件 {source}")
        if source.suffix.lower() == ".in" or re.search(
                r"(?im)^\s*&control\b", source.read_text(errors="replace")):
            return *pw_identity(source, root), source
    # Task 13 stores its PW input under BAND/ but launches PW from the root.
    stages = {"hp": ("scf",), "bands": ("bands", "band", "scf")}.get(task, ("nscf", "scf"))
    bases = [root, source.resolve().parent] if source else [root]
    if task == "bands":
        bases += [base / "BAND" for base in bases]
    candidates = []
    for base in dict.fromkeys(bases):
        for stage in stages:
            for path in sorted(base.glob(f"*.{stage}.in")):
                if alias and path.name != f"{alias}.{stage}.in":
                    continue
                check_path(str(path))
                candidates.append((*pw_identity(path, root), path))
    if len({(p, d) for p, d, _ in candidates}) > 1:
        paths = ", ".join(str(path) for _, _, path in candidates)
        raise ValueError(f"有多组 PW 保存目录，请显式指定本次 PW 输入文件：{paths}")
    if task == "bands" and len(candidates) > 1:
        from .pp_inputs import pw_spin
        if len({pw_spin(path) for _, _, path in candidates}) > 1:
            raise ValueError("候选 PW 输入的自旋设置不同，请明确指定本次 pw.x 能带输入文件")
        candidates.sort(key=lambda row: row[2].name.endswith(".scf.in"))
    if candidates:
        return candidates[0]
    return None, None, None


def print_target(task, filename, alias):
    root = Path.cwd()
    prefix, directory, source = pw_target(task, filename, alias, root)
    if task == "bands" and source:
        if source.resolve() in {root / name for name in ("bands.in", "bands.up.in", "bands.down.in")}:
            raise ValueError(f"PW 输入 {source} 与 bands.x 目标同名，请先改用独立的 PW 文件名")
        if str(parse_namelists(source.read_text())["control"].get("calculation", "scf")).lower() != "bands":
            print(" 仅借用该 PW 输入的保存位置和自旋设置。运行 bands.x 前请先完成同一位置的 pw.x 能带计算。", file=sys.stderr)
    if not source:
        if not alias and task != "epsilon":
            raise ValueError("请指定 pw.x 输入文件，以确认 prefix 和 outdir")
        prefix = check_name(alias or "prefix")
        directory = root / "tmp"
        if task != "epsilon" and (directory / (prefix + ".save")).exists():
            raise ValueError("文件名推定的保存目录已存在，请指定原始 PW 输入以免引用旧结果")
        print(" 警告：未指定可核实的 PW 输入，仅生成模板。请在计算前确认 prefix 和 outdir。", file=sys.stderr)
    outdir = relative_outdir(directory, root, prefix=prefix)
    print(f" PW 启动目录 {root}，来源 {source or '未绑定模板'}，目标 {directory / (prefix + '.save')}", file=sys.stderr)
    print(prefix, outdir, source or "", sep="\t")


def reference_rows(kind, filename, alias, override, root, generation_dir):
    """Only use a single completed job matching the save, including its directory."""
    root = Path(root).resolve()
    name, directory, source = pw_target(kind, filename, alias, root)
    name = selected_prefix(name, override)
    if kind == "dos" and not source:
        return
    paths = [root / "nscf.out"] if kind == "workflow" else sorted(root.glob("*scf.out"))
    for path, job in usable_logs(paths):
        locations = save_locations(job.splitlines(), root)
        if kind == "workflow" and source:
            # Task 15 has already checked nscf.out and the current NSCF XML.
            # Match execution.saved if PW inherited ESPRESSO_TMPDIR at launch.
            if not locations:
                locations = {(name, directory)}
            elif len(locations) == 1 and "outdir" not in parse_namelists(source.read_text())["control"]:
                directory = next(iter(locations))[1]
        elif "JOB DONE." not in job or re.search(r"(?im)^\s*Program\s+\S+", job):
            continue
        if len(locations) != 1:
            continue
        actual, saved = locations.pop()
        if (name and name != actual) or (directory and directory != saved):
            continue
        try:
            level, meaning = last_level(job, strict=True)
        except ValueError as exc:
            print(f" {path} 能量参考不可用：{exc}", file=sys.stderr)
            continue
        grid = dense_grid(job)
        if level is None or (kind != "dos" and not grid):
            continue
        energy = _number(level, "参考能")
        yield (check_path(str(path)), check_name(actual), relative_outdir(saved, generation_dir, prefix=actual),
               f"{energy:.15g}", meaning, *(grid or ("-", "-", "-")))


def integer(value, name, minimum=1):
    result = _integer(value, name, minimum)
    if result > 2147483647:
        raise ValueError(f"{name} 超出 QE 整数范围")
    return result


def epsilon_field(key, value):
    fields = value.split()
    if len(fields) != (2 if key in ("6", "8") else 1):
        raise ValueError("数值个数不正确，请按提示完整输入")
    if key == "7":
        return [str(integer(fields[0], "nw", 2))]
    if key == "8":
        lo, hi = integer(fields[0], "nbndmin"), integer(fields[1], "nbndmax", 0)
        if hi and lo > hi:
            raise ValueError("nbndmax 必须为 0 或不小于 nbndmin")
        return [str(lo), str(hi)]
    numbers = [_number(v, "epsilon.x 参数") for v in fields]
    if key == "4" and numbers[0] <= 0:
        raise ValueError("intersmear 必须大于 0")
    if key == "5" and numbers[0] < 0:
        raise ValueError("intrasmear 不能为负")
    if key == "6" and not 0 <= numbers[0] < numbers[1]:
        raise ValueError("能量范围必须满足 0 ≤ wmin < wmax")
    return fields


def epsilon_input(prefix, outdir, source, smear, inter, intra, window, nw, bands, shift):
    from .pp_inputs import band_limits
    check_save_path(prefix, outdir)
    if smear not in ("gauss", "lorentz"):
        raise ValueError("无效的 smeartype")
    (inter,), (intra,), (lo, hi), (nw,), (start, end), (shift,) = [
        epsilon_field(str(i), value) for i, value in enumerate((inter, intra, window, nw, bands, shift), 4)]
    if source and pw_identity(source, Path.cwd()) != (prefix, Path(outdir).resolve()):
        print(" 已手动指定其他保存位置，原 PW 输入的能带数不再适用。", file=sys.stderr)
        source = ""
    _, nbnd, _ = band_limits(prefix, outdir, source)
    if nbnd and max(int(start), int(end)) > nbnd:
        raise ValueError(f"请求的能带超出目标计算的 nbnd={nbnd}")
    if not nbnd:
        print(" 未核实 nbnd，请确认所选范围不超过实际能带数。", file=sys.stderr)
    return f"""&inputpp
    calculation = 'eps',
    prefix      = '{prefix}',
    outdir      = '{outdir}',
/
&energy_grid
    smeartype  = '{smear}'
    intersmear = {inter}
    intrasmear = {intra}
    wmin       = {lo}
    wmax       = {hi}
    nbndmin    = {start}
    nbndmax    = {end}
    nw         = {nw}
    shift      = {shift}
/
"""


def main(action, *args):
    if action == "target":
        print_target(*args)
    elif action == "references":
        for row in reference_rows(*args):
            print(*row, sep="\t")
    elif action == "hp":
        from .hp_inputs import hp_input, check_scf
        prefix, outdir, source, mode = args
        if mode in ("all", "check"):
            check_scf(prefix, outdir, source)
        sys.stdout.write(hp_input(prefix, outdir, mode))
    elif action == "perturbations":
        from .hp_inputs import perturbations
        for number, label in perturbations(*args).items():
            print(number, label, sep="\t")
    elif action == "pp":
        from .pp_inputs import pp_input
        sys.stdout.write(pp_input(*args))
    elif action == "pp-unavailable":
        from .pp_inputs import unavailable_plots
        # Preview only. Returning from the menu must work without a valid
        # target. Resolve and validate the actual input again before writing.
        try:
            prefix, directory, source = pw_target("pp", *args, Path.cwd())
            if source:
                print(*unavailable_plots(prefix, directory, source))
        except (OSError, ValueError) as exc:
            print(f" 暂时无法筛选 pp.x 选项。{exc}", file=sys.stderr)
    elif action == "spin":
        from .pp_inputs import spin_density_mode
        print(spin_density_mode(*args))
    elif action == "limits":
        from .pp_inputs import band_limits
        nk, nb, lsda = band_limits(*args)
        print(f"k 点上限 {nk or '待核实'}，能带上限 {nb or '待核实'}" +
              ("，上下自旋各占一组 k 点编号" if lsda else ""))
    elif action == "field":
        print(*epsilon_field(*args))
    elif action == "epsilon":
        sys.stdout.write(epsilon_input(*args))
    else:
        raise ValueError("未知后处理操作")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (ValueError, OSError, OverflowError) as exc:
        sys.exit(f"后处理输入错误：{exc}")
