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
            r"(?:Writing output to|Writing output data file|Writing all to output data dir|Reading[^\n]*?from(?:\s+directory:)?)"
            r"\s*['\"]?(.+?\.save)(?=/|\s|['\"]|$)", line, re.I)
        if not match:
            # pw.x also prints the path by itself on the next line.
            match = re.fullmatch(r"\s*((?:[./]|[^\s]+/).+?\.save)(?:/[^\s]*)?\s*", line)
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


def check_name(prefix):
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", prefix) or prefix in {".", ".."}:
        raise ValueError(f"无效的计算前缀 {prefix!r}")
    return prefix


def check_path(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or any(
            ch in value for ch in "'\n\r\t\0"):
        raise ValueError(f"无效路径或包含不支持的引号、制表符等字符 {value!r}")
    if value.startswith("~"):
        raise ValueError("QE 不会按 Shell 规则展开 ~，请使用绝对路径")
    return value


def check_save_path(prefix, outdir):
    """io_files.f90 restart_dir holds the literal tmp_dir/prefix.save/."""
    check_name(prefix)
    check_path(outdir)
    separator = "" if outdir.endswith("/") else "/"
    if len(os.fsencode(f"{outdir}{separator}{prefix}.save/")) > 256:
        raise ValueError("QE 7.5 的 outdir 加 prefix.save/ 超过 256 字节，保存路径会被截短，请使用较短的路径或前缀")
    return outdir


def relative_outdir(directory, generation_dir, *, prefix=None):
    relative = os.path.relpath(directory, Path(generation_dir).resolve())
    if relative == ".":
        relative = "./"
    elif not relative.startswith("../") and relative != "..":
        relative = "./" + relative
    return check_save_path(prefix, relative) if prefix else check_path(relative)


def pw_identity(source, root):
    """CONTROL paths are relative to the PW process, even for -in subdir/file."""
    control = parse_namelists(Path(source).read_text()).get("control")
    if control is None:
        raise ValueError(f"{source} 缺少 &CONTROL")
    return control_identity(control, root)


def control_identity(control, root):
    name = control.get("prefix", "pwscf")
    outdir = check_save_path(name, control.get("outdir", os.getenv("ESPRESSO_TMPDIR") or "./"))
    return name, _directory(outdir, Path(root))


def selected_prefix(name, override):
    """A user-entered prefix cannot redirect a selected PW input to another save."""
    if not override:
        return name
    if name and name != override:
        raise ValueError(f"LDOS identity conflict: prefix={name!r} 与指定前缀 {override!r} 不符")
    return check_name(override)


def resolve_identity(input_path="", reference="", fallback="", override="", generation_dir=".",
                     *, calculation_dir=None):
    """Resolve one reference, rejecting overrides that would reuse another save."""
    from .qe_energy import usable_logs

    source = Path(input_path) if input_path else None
    if source and not source.is_file():
        raise ValueError(f"找不到输入文件 {source}")
    root = Path(calculation_dir or (Path(reference).resolve().parent if reference else
                                    source.resolve().parent if source else Path.cwd()))
    name, directory = None, None
    if source and (source.suffix.lower() == ".in" or re.search(
            r"(?im)^\s*&control\b", source.read_text(errors="replace"))):
        name, directory = pw_identity(source, root)
    name = selected_prefix(name, override)
    if reference:
        _, job = next(usable_logs([reference]), (None, ""))
        identities = save_locations(job.splitlines(), root)
        if len(identities) != 1:
            raise ValueError("LDOS identity conflict: 最后作业必须有唯一的 .save 来源")
        actual, location = identities.pop()
        if name and name != actual:
            raise ValueError(f"LDOS identity conflict: prefix={name!r} 与 {actual!r} 不符")
        if directory and directory != location:
            raise ValueError(f"LDOS identity conflict: outdir={directory} 与 {location} 不符")
        name, directory = actual, location
    if not directory:
        raise ValueError("LDOS 缺少 PW 输入或有保存位置的参考日志")
    return check_name(name), relative_outdir(directory, generation_dir, prefix=name)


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
