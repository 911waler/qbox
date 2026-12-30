"""Build Berry-phase and optical PW inputs from the actual SCF model."""
from pathlib import Path
import os
import re
import sys

from .execution import species
from .fatband import k_card
from .fatband_soc import _upf_metadata
from .wannier_inputs import parse_namelists, rewrite_namelists


def refine(text, factor, direction=None):
    before, _, after, unit, rows = k_card(text)
    if unit != "automatic" or len(rows[0][0]) != 6 or factor < 1:
        raise ValueError("需要 K_POINTS automatic 及正整数网格倍数")
    grid = list(map(int, rows[0][0]))
    if min(grid[:3]) < 1 or any(s not in (0, 1) for s in grid[3:]):
        raise ValueError("K_POINTS 网格尺寸或偏移无效")
    # bp_strings sets the longitudinal grid size to one and uses nppstr instead.
    for i in range(3):
        if i + 1 != direction:
            grid[i] *= factor
    return before + "K_POINTS automatic\n" + " ".join(map(str, grid)) + "\n" + after


def polar(text, direction, points, factor):
    if direction not in (1, 2, 3) or points < 2:
        raise ValueError("gdir 必须为 1、2、3，nppstr 至少为 2")
    model = parse_namelists(text)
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


def is_nc(path):
    with path.open(errors="replace") as handle:
        header = handle.read(131072)
    return bool(re.search(r"""pseudo_type\s*=\s*['"]\s*NC\s*['"]|^\s*NC\s+Norm.Conserving""",
                          header, re.I | re.M))


def optical(text, occ, smearing, degauss, bands, factor, pd04, mapping):
    model = parse_namelists(text)
    system = model["system"]
    directory = Path(model["control"].get("pseudo_dir", os.getenv("ESPRESSO_PSEUDO", "~/espresso/pseudo"))).expanduser().resolve()
    entries = species(text, system["ntyp"])
    files = [directory / name for _, name in entries]
    spin_orbit = [_upf_metadata(path)[1] for path in files]
    if system.get("lspinorb") and not any(spin_orbit):
        raise ValueError("lspinorb 需要全相对论 NC 赝势，请在赝势菜单选择第 4 项 SOC")
    if not all(is_nc(path) for path in files):
        if any(spin_orbit) or system.get("noncolin") or system.get("lspinorb"):
            raise ValueError("epsilon.x 需要 NC 赝势，不能将相对论计算改用标量 PD04。请选第 4 项 SOC")
        if not pd04:
            raise ValueError("未配置 PD04 赝势目录")
        directory = Path(pd04).expanduser().resolve()
        for label, name in entries:
            replacement = mapping.get(label)
            if not replacement or not is_nc(directory / replacement):
                raise ValueError(f"找不到 {label} 对应的 PD04 NC 赝势")
            pattern = rf"^([ \t]*{re.escape(label)}[ \t]+\S+[ \t]+){re.escape(name)}(?=\s|!|$)"
            text, count = re.subn(pattern, lambda m: m[1] + replacement, text, flags=re.M)
            if count != 1:
                raise ValueError(f"无法唯一替换 {label} 的赝势")
        print(" 原赝势含 USPP/PAW，光学计算改用 PD04 NC。请重新检查截断能和收敛性。", file=sys.stderr)
    control = dict(calculation="nscf" if bands else "scf", outdir="./tmp", pseudo_dir=str(directory))
    if "wfcdir" in model["control"]:
        control["wfcdir"] = "./tmp"
    changes = dict(occupations=occ)
    if occ == "smearing":
        changes.update(smearing=smearing, degauss=float(degauss.lower().replace("d", "e")))
    elif "degauss" in system:
        changes["degauss"] = 0.0
    if bands:
        text = refine(text, factor)
        changes.update(nbnd=bands, nosym=True, noinv=True)
        control["verbosity"] = "high"
    return rewrite_namelists(text, {"control": control, "system": changes})


def main(kind, source, *args):
    text = Path(source).read_text()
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
    except (KeyError, ValueError, OSError, TypeError) as exc:
        sys.exit(f"生成 QE 响应计算输入失败：{exc}")
