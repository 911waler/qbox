"""Generate NSCF inputs without dropping other settings on the same line."""
import math
from pathlib import Path
import re
import sys

from .band_count import recommended_bands, requires_partial_filling
from .electron_count import count_electrons
from .execution import validate_stage
from .band_path import k_card
from .qe_energy import usable_logs
from .response_inputs import refine
from .wannier_inputs import _parse_namelists, _qe_value, parse_namelists


def _remove_assignment(text, start, end):
    """Remove the separator too, keeping comments on and between value lines."""
    line = text.rfind("\n", 0, start) + 1
    tail = re.match(r"[ \t]*,?[ \t]*", text[end:])
    stop = end + tail.end()
    if not text[line:start].strip() and text[stop:stop+1] in ("", "\n"):
        start, stop = line, min(stop + 1, len(text))
    comments = re.findall(r"![^\n]*\n", text[start:end])
    return start, stop, "".join(comments)


def edit(text, updates, *, format_value=_qe_value):
    """Edit scalar values. None removes the named scalar or entire array."""
    sections, _, _ = _parse_namelists(text)
    changes = []
    for name, settings in updates.items():
        section = sections[name]
        extra = []
        removals = {key for key, value in settings.items() if value is None}
        # A multi-value assignment (including count*value) has a span per
        # array member, all referring to the same source range.
        for span in {span for key, span in section.assignments.items()
                     if key.partition("(")[0] in removals}:
            changes.append(_remove_assignment(text, *span))
        for key, value in settings.items():
            if value is None:
                continue
            literal = format_value(value)
            rendered = f"   {key:<16}= {literal}\n"
            if key not in section.spans:
                extra.append(rendered)
                continue
            start, end = section.spans[key]
            # Preserve the original qbox layout for single-assignment lines.
            line = text.rfind("\n", 0, start) + 1
            tail = re.match(r"[ \t]*,?[ \t]*(?:\n|$)", text[end:])
            if tail and re.fullmatch(rf"\s*{re.escape(key)}\s*=\s*", text[line:start], re.I):
                changes.append((line, end + tail.end(), rendered))
            else:
                changes.append((start, end, literal))
        if extra:
            position = section.close
            line = text.rfind("\n", 0, position) + 1
            if not text[line:position].strip():
                position = line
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


def partial_occupation(system, nelec, width=0.01):
    """Preserve a selected integration method. Adjust only impossible fixed filling."""
    if (str(system.get("occupations", "fixed")).lower() != "fixed"
            or not requires_partial_filling(system, nelec)):
        return {}
    if not math.isfinite(width) or width <= 0:
        raise ValueError("degauss 应为有限正数")
    print(f" 电子数 {nelec:.12g} 无法固定填满能带，采用 marzari-vanderbilt 展宽 {width:g} Ry。", file=sys.stderr)
    return dict(occupations="smearing", smearing="marzari-vanderbilt", degauss=width)


def convert(source, mode="auto"):
    validate_stage(source, "scf")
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
        changes.update(partial_occupation({**system, **changes}, nelec))
    else:
        print(" 无法核实电子数，保留原能带设置。请检查空带数。", file=sys.stderr)
    return edit(text, {"control": control, "system": changes})


def main(action, path, value=None):
    source = Path(path)
    if action == "convert":
        sys.stdout.write(convert(source, value))
    elif action == "generated":
        text = source.read_text()
        # The PW menu has already resolved the user's occupations and symmetry.
        sys.stdout.write(edit(text, {"control": dict(calculation="nscf", verbosity="high")}))
    elif action == "odd":
        text = source.read_text()
        system = parse_namelists(text)["system"]
        if str(system.get("occupations", "fixed")).lower() != "fixed" or system.get("nspin") == 2:
            sys.stdout.write(text)
            return
        updates = partial_occupation(system, count_electrons(text), float(value.lower().replace("d", "e")))
        sys.stdout.write(edit(text, {"system": updates}) if updates else text)
    elif action == "polar":
        text = source.read_text()
        system = parse_namelists(text)["system"]
        if "nbnd" not in system:
            count = recommended_bands(system, count_electrons(text))
            text = edit(text, {"system": {"nbnd": count}})
            print(f" 极化 SCF 需留空带检查采样带隙，生成 nbnd={count}。", file=sys.stderr)
        sys.stdout.write(text)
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
