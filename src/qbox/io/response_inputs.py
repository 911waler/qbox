"""Build Berry-phase and optical PW inputs from the actual SCF model."""
from pathlib import Path
import math
import os
import re
import sys

from .band_count import occupied_count, requires_partial_filling, total_moment
from .electron_count import count_electrons
from .pw_compat import check_filling
from .qe_values import integer, number, species
from .band_path import automatic_grid, k_card
from .upf_header import fully_relativistic, pseudo_directory, pseudo_kind, read_header
from .wannier_inputs import parse_namelists, rewrite_namelists


def refine(text, factor, direction=None):
    before, _, after, unit, rows = k_card(text)
    grid = automatic_grid(unit, rows)
    factor = integer(factor, "网格倍数")
    # bp_strings sets the longitudinal grid size to one and uses nppstr instead.
    for i in range(3):
        if i + 1 != direction:
            grid[i] *= factor
    return before + "K_POINTS automatic\n" + " ".join(map(str, grid)) + "\n" + after


def polar(text, direction, points, factor):
    if direction not in (1, 2, 3) or points < 2:
        raise ValueError("gdir 必须为 1、2、3，nppstr 至少为 2")
    model = parse_namelists(text)
    from .pw_compat import check_compatibility
    check_compatibility(text, model, berry=True)
    source = model["control"]
    control = dict(calculation="nscf", verbosity="high", lberry=True, gdir=direction, nppstr=points)
    control["outdir"] = str(Path(source.get("outdir", os.getenv("ESPRESSO_TMPDIR", "."))).expanduser().resolve())
    for key in ("pseudo_dir", "wfcdir"):
        if key in source:
            control[key] = str(Path(source[key]).expanduser().resolve())
    system = dict(occupations="fixed")
    if "degauss" in model["system"]:
        system["degauss"] = 0.0
    return rewrite_namelists(refine(text, factor, direction), {"control": control, "system": system})


def _optical_occupations(model):
    # PP/src/epsilon.f90 uses only ef and divides by degauss in its Drude term.
    system = model["system"]
    mode = system.get("occupations", "fixed").lower()
    if mode not in ("fixed", "smearing") or model["control"].get("twochem"):
        raise ValueError("epsilon.x 自动流程仅支持单化学势的展宽占据或固定占据")
    if mode == "smearing":
        if total_moment(system) is not None:
            raise ValueError("epsilon.x 的带内项只使用一个费米能，不能用于指定总磁矩的双费米能展宽计算")
        if number(system.get("degauss", 0), "degauss") <= 0:
            raise ValueError("epsilon.x 展宽计算需要正的 degauss")
    return mode


def optical_bands(text, factor):
    nelec = count_electrons(text)
    system = parse_namelists(text)["system"]
    ratio = number(factor, "带数倍数")
    if ratio <= 0:
        raise ValueError("带数倍数必须为正")
    required = occupied_count(system, nelec) + 1
    nbnd = integer(max(math.ceil(nelec * ratio), required), "nbnd")
    print(f" 光学 NC 自洽输入电子数 {nelec:.12g}，按倍数和空带要求设置 nbnd={nbnd}。", file=sys.stderr)
    return nbnd


def optical(text, occ, smearing, degauss, bands, factor, pd04, mapping):
    model = parse_namelists(text)
    system = model["system"]
    directory = pseudo_directory(model["control"]).resolve()
    entries = species(text, system["ntyp"])
    files = [directory / name for _, name in entries]
    attrs = [read_header(path) for path in files]
    spin_orbit = [fully_relativistic(item) for item in attrs]
    if system.get("lspinorb") and not any(spin_orbit):
        raise ValueError("lspinorb 需要全相对论 NC 赝势，请在赝势菜单选择第 4 项 SOC")
    if not all(pseudo_kind(item) == "NC" for item in attrs):
        if any(spin_orbit) or system.get("noncolin") or system.get("nspin") == 4 or system.get("lspinorb"):
            raise ValueError("epsilon.x 需要 NC 赝势，不能将相对论计算改用标量 PD04。请选第 4 项 SOC")
        if not pd04:
            raise ValueError("未配置 PD04 赝势目录")
        directory = Path(pd04).expanduser().resolve()
        for (label, name), header in zip(entries, attrs):
            # Fe1 and Fe2 are distinct labels for the same chemical element.
            element = header.get("element", "").strip().capitalize() or label
            replacement = mapping.get(element)
            if not replacement:
                raise ValueError(f"找不到 {label} 对应的 PD04 NC 赝势")
            target = read_header(directory / replacement)
            if (pseudo_kind(target) != "NC" or fully_relativistic(target)
                    or target.get("element", "").strip().capitalize() != element):
                raise ValueError(f"{replacement} 不是 {label} 所需的 {element} 标量 NC 赝势")
            pattern = rf"^([ \t]*{re.escape(label)}[ \t]+\S+[ \t]+){re.escape(name)}(?=\s|!|$)"
            text, count = re.subn(pattern, lambda m: m[1] + replacement, text, flags=re.M)
            if count != 1:
                raise ValueError(f"无法唯一替换 {label} 的赝势")
        print(" 原赝势含 USPP/PAW，光学计算改用 PD04 NC。请重新检查截断能和收敛性。", file=sys.stderr)
    control = dict(calculation="nscf" if bands else "scf", outdir="./tmp", pseudo_dir=str(directory))
    if bands:
        control["verbosity"] = "high"
    if "wfcdir" in model["control"]:
        control["wfcdir"] = "./tmp"
    # Only the final NC model fixes the number of valence electrons.
    text = rewrite_namelists(text, {"control": control})
    nelec = count_electrons(text)
    if occ == "fixed" and requires_partial_filling(system, nelec, scf=True):
        occ, smearing, degauss = "smearing", "marzari-vanderbilt", "0.002"
        print(f" 光学 NC 输入有 {nelec:.12g} 个电子，当前自旋设置无法固定填充。"
              "采用 marzari-vanderbilt 展宽 0.002 Ry，请核对带内参数。", file=sys.stderr)
    changes = dict(occupations=occ)
    if occ == "smearing":
        changes.update(smearing=smearing, degauss=number(degauss, "degauss"))
    elif "degauss" in system:
        changes["degauss"] = 0.0
    if bands:
        text = refine(text, factor)
        changes.update(nbnd=bands, nosym=True, noinv=True)
    updated = {**system, **changes}
    _optical_occupations({"control": model["control"], "system": updated})
    check_filling(updated, nelec, scf=not bands)
    return rewrite_namelists(text, {"system": changes})


def check_optical_restart(scf_text, nscf_path, epsilon_path):
    """Do not accept a complete legacy chain assembled with mixed occupations."""
    nscf_text = Path(nscf_path).read_text()
    scf, nscf = map(parse_namelists, (scf_text, nscf_text))
    post = parse_namelists(Path(epsilon_path).read_text())["inputpp"]
    left, right = scf["system"], nscf["system"]
    occ = _optical_occupations(scf)
    if (_optical_occupations(nscf) != occ or
            (occ == "smearing" and any(left.get(k) != right.get(k) for k in ("smearing", "degauss")))):
        raise ValueError("已有光学 SCF 和 NSCF 占据设置不一致，请重新检查参数")
    root = Path(nscf_path).parent
    control = nscf["control"]
    default = os.getenv("ESPRESSO_TMPDIR", ".")
    areas = [(root / Path(section.get("outdir", default)).expanduser()).resolve()
             for section in (control, post)]
    if areas[0] != areas[1] or control.get("prefix", "pwscf") != post.get("prefix", "pwscf"):
        raise ValueError("已有 epsilon.x 与 NSCF 的保存目录或前缀不一致")
    _, _, _, unit, rows = k_card(nscf_text)
    if unit != "automatic" or not right.get("nosym") or not right.get("noinv"):
        raise ValueError("无法确认已有光学 NSCF 使用未约化的自动网格")
    print(f" 已有光学计算 occupations={occ}，nbnd={right.get('nbnd', '默认')}，"
          f"K_POINTS automatic {' '.join(rows[0][0])}")


def main(kind, source, *args):
    text = Path(source).read_text()
    if kind == "optical-bands":
        print(optical_bands(text, *args))
        return
    if kind == "check-optical":
        return check_optical_restart(text, *args)
    if kind == "describe-polar":
        control = parse_namelists(text)["control"]
        _, _, _, unit, rows = k_card(text)
        if (not control.get("lberry") or control.get("gdir") != int(args[0])
                or control.get("nppstr", 0) < 2 or unit != "automatic"):
            raise ValueError(f"{source} 的 Berry 相方向、积分点数或网格无法核对")
        print(f" nppstr={control['nppstr']}，K_POINTS automatic {' '.join(rows[0][0])}")
        return
    if kind == "polar":
        result = polar(text, *map(int, args))
    else:
        occ, smear, width, bands, factor, pd04, *table = args
        result = optical(text, occ, smear, width, int(bands), int(factor), pd04,
                         dict(row.split("=", 1) for row in table))
    sys.stdout.write(result)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (KeyError, ValueError, OSError, TypeError, OverflowError) as exc:
        sys.exit(f"生成 QE 响应计算输入失败：{exc}")
