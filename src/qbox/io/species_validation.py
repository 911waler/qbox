"""Validate selected PW/MD species without restricting the UPF projector type."""

from pathlib import Path
import os
import re
import sys

from .qe_values import number, validate_pseudo_names
from .upf_header import parse_header, xc_family


def validate_labels(labels, *, velocities=False):
    """QE 7.5 read_cards.f90 uses 6 for lb_pos but only 4 for lb_vel."""
    width = 4 if velocities else 6
    card = "ATOMIC_VELOCITIES" if velocities else "ATOMIC_SPECIES"
    groups = {}
    truncated = []
    for label in labels:
        short = label[:width]
        groups.setdefault(short, []).append(label)
        if label != short:
            truncated.append(f"{label} → {short}")
    collisions = [f"{key} ({', '.join(values)})"
                  for key, values in groups.items() if len(values) > 1]
    problems = []
    if truncated:
        problems.append(f"QE 7.5 的 {card} 会截短超过 {width} 个字符的物种标签 " + "、".join(truncated))
    if collisions:
        problems.append("重复标签 " + "、".join(collisions))
    if problems:
        raise ValueError("。".join(problems) + f"。请使用最多 {width} 个字符的唯一标签。")


def validate_species(label, element, mass, filename):
    """Require finite positive mass and a readable UPF with matching identity."""
    if number(mass, f"species {label} mass") <= 0:
        raise ValueError(f"species {label}: mass must be finite and positive (got {mass!r})")
    path = Path(filename)
    if not path.is_file() or not os.access(path, os.R_OK):
        raise ValueError(f"species {label}: selected UPF is not readable: {path}")
    try:
        text = path.read_text(errors="replace")
    except OSError as exc:
        raise ValueError(f"species {label}: cannot read selected UPF: {path}: {exc}") from exc
    header = re.search(r"<PP_HEADER\b([^>]*?)(?:/\s*>|>(.*?)</PP_HEADER\s*>)", text, re.I | re.S)
    if not header:
        raise ValueError(f"species {label}: selected file has no UPF PP_HEADER: {path}")
    attrs = parse_header(text)
    actual = attrs.get("element", "")
    if actual.lower() != element.lower():
        raise ValueError(f"species {label}: UPF element {actual or '<missing>'} does not match {element}: {path}")
    return attrs


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    velocities = arguments[:1] == ["--velocities"]
    if velocities:
        arguments = arguments[1:]
    if not arguments or len(arguments) % 4:
        raise SystemExit("expected LABEL ELEMENT MASS UPF for each selected species")
    try:
        validate_labels(arguments[::4], velocities=velocities)
        validate_pseudo_names(Path(item).name for item in arguments[3::4])
        families = []
        for offset in range(0, len(arguments), 4):
            attrs = validate_species(*arguments[offset:offset + 4])
            families.append(xc_family(attrs.get("functional", "")) or "未识别")
        print("/".join(dict.fromkeys(families)))
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
