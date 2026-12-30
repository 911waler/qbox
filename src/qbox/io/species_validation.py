"""Validate selected PW/MD species without restricting the UPF projector type."""

from pathlib import Path
import math
import os
import re
import sys


def validate_species(label, element, mass, filename):
    """Require finite positive mass and a readable UPF with matching identity."""
    try:
        numeric_mass = float(mass.replace("D", "E").replace("d", "e"))
    except ValueError:
        numeric_mass = math.nan
    if not math.isfinite(numeric_mass) or numeric_mass <= 0:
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
    # UPF2 stores identity as an attribute; UPF1 stores 'Si Element' in its body.
    match = re.search(r"\belement\s*=\s*(['\"])(.*?)\1", header.group(1), re.I | re.S)
    if match:
        actual = match.group(2).strip()
    else:
        match = re.search(r"^\s*([A-Za-z]{1,2})\s+Element\b", header.group(2) or "", re.I | re.M)
        actual = match.group(1) if match else ""
    if actual.lower() != element.lower():
        raise ValueError(f"species {label}: UPF element {actual or '<missing>'} does not match {element}: {path}")


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments or len(arguments) % 4:
        raise SystemExit("expected LABEL ELEMENT MASS UPF for each selected species")
    try:
        for offset in range(0, len(arguments), 4):
            validate_species(*arguments[offset:offset + 4])
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
