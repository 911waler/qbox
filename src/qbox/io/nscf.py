"""Generate NSCF inputs without dropping other settings on the same line."""
import math
from pathlib import Path
import re
import sys

from .electron_count import count_electrons
from .fatband import k_card
from .qe_energy import usable_logs
from .response_inputs import refine
from .wannier_inputs import _parse_namelists, _qe_value, parse_namelists


def recommended_bands(system, nelec):
    # A noncollinear spinor band holds one electron. For LSDA nbnd is per spin.
    if system.get("noncolin") or system.get("lspinorb") or system.get("nspin") == 4:
        occupied = nelec
    elif system.get("nspin") == 2:
        moment = system.get("tot_magnetization")
        occupied = (nelec + abs(moment)) / 2 if moment is not None else nelec
    else:
        occupied = nelec / 2
    n = math.ceil(occupied - 1e-8)
    return max(system.get("nbnd", 0), math.ceil(1.5 * n), n + 8)


def edit(text, updates):
    """Edit values in place. None removes just that assignment, including its comma."""
    sections, _, _ = _parse_namelists(text)
    changes = []
    for name, settings in updates.items():
        section = sections[name]
        extra = []
        for key, value in settings.items():
            rendered = f"   {key:<16}= {_qe_value(value)}\n" if value is not None else ""
            if key not in section.spans:
                extra.append(rendered)
                continue
            start, end = section.spans[key]
            # Preserve the original qbox layout for single-assignment lines.
            line = text.rfind("\n", 0, start) + 1
            tail = re.match(r"[ \t]*,?[ \t]*(?:![^\n]*)?(?:\n|$)", text[end:])
            if tail and re.fullmatch(rf"\s*{key}\s*=\s*", text[line:start], re.I):
                changes.append((line, end + tail.end(), rendered))
            elif value is not None:
                changes.append((start, end, _qe_value(value)))
            else:
                assignment = re.search(rf"\b{key}\s*=\s*$", text[:start], re.I)
                if not assignment:
                    raise ValueError(f"无法安全删除 {key}")
                comma = re.match(r"[ \t]*,?", text[end:])
                changes.append((assignment.start(), end + comma.end(), ""))
        if any(extra):
            position = section.close
            newline = "" if text[:position].endswith("\n") else "\n"
            changes.append((position, position, newline + "".join(extra)))
    for start, end, value in sorted(changes, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def _from_log(path, prefix):
    _, text = next(usable_logs([path], prefix), (None, ""))
    matches = re.findall(r"number of electrons\s*=\s*([-+0-9.eEdD]+)", text, re.I)
    if matches:
        value = float(matches[-1].lower().replace("d", "e"))
        if math.isfinite(value) and value > 0:
            return value
    return None


def convert(source, mode="auto"):
    text = source.read_text()
    model = parse_namelists(text)
    system = model["system"]
    control = dict(calculation="nscf", verbosity="high")
    changes = {}
    unit = k_card(text)[3]
    if unit == "automatic":
        text = refine(text, 2)
        if mode == "1" or (mode == "auto" and str(system.get("smearing", "")).lower()
                           not in {"methfessel-paxton", "m-p", "mp"}):
            changes.update(occupations="tetrahedra", nosym=True, noinv=True, smearing=None, degauss=None)
    try:
        nelec = count_electrons(text)
    except (OSError, KeyError, TypeError, ValueError):
        # Do not import electrons from a global scf.out belonging to another prefix.
        named = source.with_name(source.name.removesuffix(".scf.in") + ".out")
        nelec = None
        if named.is_file() and named.stat().st_mtime_ns >= source.stat().st_mtime_ns:
            nelec = _from_log(named, model["control"].get("prefix"))
    if nelec:
        changes["nbnd"] = recommended_bands(system, nelec)
        print(f" 已根据电子数 {nelec:g} 为 NSCF 设置推荐 nbnd = {changes['nbnd']}。", file=sys.stderr)
        if (abs(nelec - round(nelec)) < 1e-6 and round(nelec) % 2
                and system.get("nspin", 1) == 1 and not system.get("noncolin")
                and changes.get("occupations", system.get("occupations")) != "smearing"):
            changes.update(occupations="smearing", smearing="marzari-vanderbilt", degauss=0.01)
            print(" 奇数电子标量计算采用展宽占据。", file=sys.stderr)
    else:
        print(" 无法核实电子数，保留原能带设置。请检查空带数。", file=sys.stderr)
    return edit(text, {"control": control, "system": changes})


def main(action, path, value):
    source = Path(path)
    if action == "convert":
        sys.stdout.write(convert(source, value))
    elif action == "nbnd":
        sys.stdout.write(edit(source.read_text(), {"system": {"nbnd": int(value)}}))
    elif action == "recommend":
        print(recommended_bands(parse_namelists(source.read_text())["system"], float(value)))
    else:
        raise ValueError(action)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (KeyError, OSError, ValueError, TypeError) as exc:
        sys.exit(f"NSCF 输入处理失败：{exc}")
