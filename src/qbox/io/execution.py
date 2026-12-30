"""Checks shared by the QE execution menus and their restart paths."""
from pathlib import Path
import os
import re
import sys

from .ldos_identity import reference_identities
from .wannier_inputs import parse_namelists, parse_qe, rewrite_namelists


def matches_prefix(path, prefix):
    settings = parse_namelists(Path(path).read_text())
    return any(values.get("prefix") == prefix for values in settings.values())


def saved(input_path, output, prefix):
    """Check the actual PW save identity, including a custom outdir."""
    source = Path(input_path)
    control = parse_namelists(source.read_text()).get("control", {}) if source.is_file() else {}
    if control.get("prefix", prefix) != prefix:
        return False
    locations = reference_identities(output)
    default = os.getenv("ESPRESSO_TMPDIR", "./tmp")
    if "outdir" not in control and len(locations) == 1:
        default = next(iter(locations))[1]
    directory = Path(control.get("outdir", default)).expanduser().resolve()
    save = directory / (prefix + ".save")
    if not save.is_dir() or (locations and locations != {(prefix, directory)}):
        return False
    # A later bands or Berry-phase run can overwrite the NSCF wave functions
    # under the same prefix. The SCF density itself remains reusable.
    schema = save / "data-file-schema.xml"
    if Path(output).name == "nscf.out" and schema.is_file():
        if schema.stat().st_mtime_ns > Path(output).stat().st_mtime_ns:
            return False
    return True


def require_scalar(system):
    if (system.get("nspin", 1) != 1 or system.get("noncolin") or system.get("lspinorb")):
        raise ValueError("自动按电子数确定带边仅适用于非自旋极化标量体系，请分自旋通道或按旋量带占据分析。")


def species(text, count):
    """Compare species labels and UPFs, tolerating inline comments and mass formatting."""
    if not count:
        return []
    card = re.search(r"^\s*ATOMIC_SPECIES\b.*$", text, re.I | re.M)
    if not card:
        raise ValueError("缺少 ATOMIC_SPECIES")
    rows = []
    for line in text[card.end():].splitlines():
        fields = line.partition("!")[0].split()
        if not fields:
            continue
        if len(fields) != 3:
            break
        rows.append((fields[0], fields[2]))
        if len(rows) == count:
            return rows
    raise ValueError("ATOMIC_SPECIES 行数与 ntyp 不符")


def validate_pair(first, second):
    """Reject incompatible PW inputs before reading another model's density."""
    a, b = [Path(p).read_text() for p in (first, second)]
    left, right = parse_namelists(a), parse_namelists(b)
    for section, keys in (("control", ("prefix", "outdir", "pseudo_dir")),
                          ("system", ("nat", "ntyp", "ibrav", "nspin", "noncolin", "lspinorb",
                                      "tot_charge", "input_dft", "ecutwfc", "ecutrho"))):
        for key in keys:
            default = {"nspin": 1, "noncolin": False, "lspinorb": False, "tot_charge": 0}.get(key)
            x, y = (model.get(section, {}).get(key, default) for model in (left, right))
            if key in ("outdir", "pseudo_dir") and x and y:
                x, y = [str(Path(v).expanduser().resolve()) for v in (x, y)]
            if key == "input_dft" and x and y:
                x, y = x.lower(), y.lower()
            if x != y:
                raise ValueError(f"{first} 与 {second} 的 {key} 不一致（{x!r} / {y!r}）")
    ntyp = left.get("system", {}).get("ntyp")
    if species(a, ntyp) != species(b, ntyp):
        raise ValueError(f"{first} 与 {second} 的 ATOMIC_SPECIES 物种或赝势不同")
    # Use qbox's existing unit conversion for explicit-cell inputs. Keep native
    # QE forms outside that parser's subset (e.g. ibrav != 0) available.
    try:
        ref, other = parse_qe(a), parse_qe(b)
    except ValueError:
        pass
    else:
        if any(abs(x - y) > 1e-6 for u, v in zip(ref.cell, other.cell) for x, y in zip(u, v)):
            raise ValueError(f"{first} 与 {second} 的晶格矢量不一致")
        for i, ((label, u), (symbol, v)) in enumerate(zip(ref.atoms, other.atoms), 1):
            if label != symbol or any(abs(x - y - round(x - y)) > 1e-6 for x, y in zip(u, v)):
                raise ValueError(f"{first} 与 {second} 的第 {i} 个原子物种或位置不一致")
    return left.get("system", {}), right.get("system", {})


def post_input(infile, source, section):
    """Postprocessors launched from the project must read the PW save directory."""
    control = parse_namelists(Path(source).read_text()).get("control", {})
    settings = {"outdir": control.get("outdir", os.getenv("ESPRESSO_TMPDIR", "."))}
    if "prefix" in control:
        settings["prefix"] = control["prefix"]
    if section == "bands":
        settings["filband"] = "BAND/bands.dat"
    elif section == "projwfc":
        settings["filpdos"] = "PDOS/pdos.dat"
    else:
        raise ValueError(f"未知的后处理输入 {section}")
    return rewrite_namelists(Path(infile).read_text(), {section: settings})


def main(argv):
    operation, *args = argv
    if operation == "post":
        sys.stdout.write(post_input(*args))
        return 0
    if operation == "prefix":
        return int(not matches_prefix(*args))
    if operation == "saved":
        return int(not saved(*args))
    if operation == "scalar":
        require_scalar(parse_namelists(Path(args[0]).read_text()).get("system", {}))
    elif operation == "pair":
        validate_pair(*args)
    else:
        raise ValueError(f"未知检查 {operation}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, TypeError, ValueError) as exc:
        sys.exit(f"QE 输入检查失败：{exc}")
