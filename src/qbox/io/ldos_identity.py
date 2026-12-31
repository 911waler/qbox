"""Resolve LDOS save identity from PW namelists and reference output metadata."""

import argparse
import os
from pathlib import Path
import re
import sys

from .wannier_inputs import parse_namelists


def _directory(value, calculation_dir):
    path = Path(value).expanduser()
    return (path if path.is_absolute() else calculation_dir / path).resolve()


def reference_identities(path, calculation_dir=None):
    """Read actual .save locations, including QE's indented path-only lines."""
    if not path or not Path(path).is_file():
        return set()
    source = Path(path).resolve()
    with source.open(errors="replace") as stream:
        return save_locations(stream, calculation_dir or source.parent)


def save_locations(lines, calculation_dir):
    identities = set()
    for line in lines:
        if ".save" not in line:
            continue
        match = re.search(
            r"(?:Writing output to|Writing all to output data dir|Reading[^\n]*?from(?:\s+directory:)?)"
            r"\s*['\"]?(.+?\.save)(?=/|\s|['\"]|$)", line, re.I)
        if not match:
            match = re.search(r"['\"]([^'\"]+\.save)(?=/|['\"])", line)
        if not match:
            match = re.search(r"(?<!\S)([^\s'\"]+\.save)(?=/|\s|['\"]|$)", line)
        if not match:
            continue
        location = match.group(1).strip().strip("'\"")
        save = Path(location)
        identities.add((save.name[:-5], _directory(str(save.parent), calculation_dir)))
    return identities


def resolve_identity(input_path="", reference="", fallback="", override="", generation_dir="."):
    """Return prefix and outdir suitable for running in generation_dir.

    Explicit menu choices override inferred prefixes. Otherwise authoritative
    input/reference identities must agree before an LDOS input is published.
    """
    source = Path(input_path).resolve() if input_path and Path(input_path).is_file() else None
    control = {}
    if source:
        text = source.read_text(errors="replace")
        if source.suffix.lower() == ".in" or re.search(r"(?im)^\s*&control\b", text):
            control = parse_namelists(text).get("control", {})
    input_prefix = control.get("prefix", "")
    if input_prefix and not isinstance(input_prefix, str):
        raise ValueError("control.prefix must be a string")
    input_outdir = None
    if source and "outdir" in control:
        if not isinstance(control["outdir"], str) or not control["outdir"].strip():
            raise ValueError("control.outdir must be a nonempty path")
        input_outdir = _directory(control["outdir"], source.parent)
    references = reference_identities(reference)
    reference_prefixes = {item[0] for item in references}
    if not override:
        if len(references) > 1:
            raise ValueError("LDOS identity conflict: reference contains multiple .save identities; select an explicit prefix")
        if input_prefix and reference_prefixes and reference_prefixes != {input_prefix}:
            raise ValueError(f"LDOS identity conflict: control.prefix={input_prefix!r}, reference={sorted(reference_prefixes)!r}; select an explicit prefix")
        if input_outdir and references and input_outdir != next(iter(references))[1]:
            raise ValueError("LDOS identity conflict: control.outdir differs from reference .save directory")
    basename = re.sub(r"\.(?:scf|nscf)\.in$", "", source.name, flags=re.I) if source else ""
    if source and basename == source.name:
        basename = source.stem
    # Older/default shell inference can leave '.scf' in a filename-derived
    # fallback (including mixed-case suffixes). Explicit menu choices remain
    # separate in override and keep their exact spelling.
    if source and fallback == source.stem:
        fallback = basename
    prefix = override or input_prefix or (next(iter(reference_prefixes)) if len(reference_prefixes) == 1 else "") or fallback or basename
    if not prefix or not re.fullmatch(r"[A-Za-z0-9_.-]+", prefix) or prefix in {".", ".."}:
        raise ValueError(f"invalid LDOS prefix: {prefix!r}; select an explicit prefix")
    matching = {directory for name, directory in references if name == prefix}
    if len(matching) > 1:
        raise ValueError(f"LDOS identity conflict: prefix {prefix!r} has multiple reference directories")
    calculation_dir = Path(reference).resolve().parent if reference else (source.parent if source else Path.cwd())
    directory = next(iter(matching)) if matching else input_outdir or calculation_dir / "tmp"
    relative = os.path.relpath(directory, Path(generation_dir).resolve())
    if not relative.startswith("."):
        relative = "./" + relative
    if any(char in relative for char in "'\n\r\t"):
        raise ValueError("LDOS outdir contains unsupported control or quote characters")
    return prefix, relative


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input")
    parser.add_argument("reference")
    parser.add_argument("fallback")
    parser.add_argument("override")
    parser.add_argument("generation_dir")
    arguments = parser.parse_args(argv)
    try:
        print(*resolve_identity(arguments.input, arguments.reference, arguments.fallback,
                                arguments.override, arguments.generation_dir), sep="\t")
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
