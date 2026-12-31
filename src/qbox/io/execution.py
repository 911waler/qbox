"""Checks shared by the QE execution menus and their restart paths."""
from pathlib import Path
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

from .kpath import load_qe_snapshot
from .phonon_inputs import _fractional, _parse
from .qe_lattice import BOHR_ANGSTROM

from .ldos_identity import reference_identities
from .wannier_inputs import parse_namelists, rewrite_namelists


def matches_prefix(path, prefix):
    settings = parse_namelists(Path(path).read_text())
    return any(values.get("prefix") == prefix for values in settings.values())


def _nonempty(path):
    return path.is_file() and path.stat().st_size > 0


def _save_info(schema):
    # QEXSD stores lengths in bohr and cutoffs in Hartree. Retain only the
    # actual input and a few scalars, even for very large eigenvalue arrays.
    info, stack = {}, []
    for event, element in ET.iterparse(schema, events=("start", "end")):
        tag = element.tag.rsplit("}", 1)[-1]
        if event == "start":
            stack.append(tag)
            continue
        if tag == "monkhorst_pack" and "input" in stack:
            keys = ("nk1", "nk2", "nk3", "k1", "k2", "k3")
            info["mesh"] = tuple(int(element.get(key, "-1")) for key in keys)
        if element.text:
            value = element.text.strip()
            if tag in {"prefix", "calculation", "lsda", "noncolin", "spinorbit", "nks",
                       "ecutwfc", "ecutrho", "tot_charge", "nbnd"}:
                info.setdefault(tag, value)
            if "input" in stack:
                if tag == "pseudo_file" and "atomic_species" in stack:
                    info.setdefault("pseudos", []).append(value)
                if "atomic_structure" in stack and tag in {"a1", "a2", "a3", "atom"}:
                    vector = tuple(float(x) * BOHR_ANGSTROM for x in value.split())
                    if len(vector) != 3 or not all(map(math.isfinite, vector)):
                        raise ValueError("invalid QEXSD geometry")
                    if tag == "atom":
                        info.setdefault("sites", []).append((element.get("name"), vector))
                    else:
                        info[tag] = vector
        stack.pop()
        element.clear()
    return info


def _save_matches(source, system, info, stage):
    expected = {"lsda": system.get("nspin") == 2,
                "noncolin": system.get("noncolin", False) or system.get("nspin") == 4,
                "spinorbit": system.get("lspinorb", False)}
    for key, setting in expected.items():
        if key in info and (info[key].lower() in ("true", "t", "1")) != setting:
            return False
    if "tot_charge" in info and not math.isclose(
            float(info["tot_charge"]), system.get("tot_charge", 0), abs_tol=1e-7):
        return False
    for cutoff in ("ecutwfc", "ecutrho"):
        if cutoff in system and cutoff in info and not math.isclose(
                2*float(info[cutoff]), system[cutoff], rel_tol=1e-6):
            return False
    if stage and "nbnd" in system and "nbnd" in info and int(info["nbnd"]) != system["nbnd"]:
        return False
    if "mesh" in info and info.get("calculation") == (stage or "scf"):
        # A following NSCF or bands job may replace SCF mesh metadata while
        # retaining the density. Compare only the corresponding stage.
        unit, rows = _parse(source.read_text())[1].get("K_POINTS", ("", []))
        if unit == "automatic" and rows:
            if tuple(map(int, rows[0].split())) != info["mesh"]:
                return False
        elif unit != "gamma" or info["mesh"] != (1, 1, 1, 0, 0, 0):
            return False
    if "pseudos" in info:
        inputs = species(source.read_text(), system.get("ntyp"))
        if info["pseudos"] != [pseudo for _, pseudo in inputs]:
            return False
    if "sites" in info or "a1" in info:
        cell, positions, labels = load_qe_snapshot(source)
        sites = info.get("sites", [])
        if len(sites) != len(positions):
            return False
        for index, row in enumerate(cell, 1):
            other = info.get(f"a{index}")
            if other is None or any(abs(x-y) > 1e-6 for x, y in zip(row, other)):
                return False
        for label, frac, (name, xyz) in zip(labels, positions, sites):
            if name != label or any(abs(x-y-round(x-y)) > 1e-6
                                    for x, y in zip(frac, _fractional(xyz, cell))):
                return False
    return True


def saved(input_path, output, prefix):
    """Verify the density and, for postprocessing, the current PW wave functions."""
    source, log = Path(input_path), Path(output)
    if not source.is_file() or not _nonempty(log):
        return False
    model = parse_namelists(source.read_text())
    control = model.get("control", {})
    if control.get("prefix", prefix) != prefix:
        return False
    # A BAND/band.out log is redirected from the project, not from BAND/.
    root = Path.cwd() if log.name == "band.out" else log.resolve().parent
    locations = reference_identities(log, root)
    default = os.getenv("ESPRESSO_TMPDIR", "./tmp")
    if "outdir" not in control and len(locations) == 1:
        default = next(iter(locations))[1]
    directory = (root / Path(control.get("outdir", default)).expanduser()).resolve()
    save = directory / (prefix + ".save")
    if locations and locations != {(prefix, directory)}:
        return False
    if not any(_nonempty(save / f"charge-density.{ext}") for ext in ("dat", "hdf5")):
        return False
    schema = save / "data-file-schema.xml"
    if not _nonempty(schema):
        return False
    try:
        info = _save_info(schema)
        if info.get("prefix") != prefix:
            return False
        stage = {"nscf.out": "nscf", "band.out": "bands"}.get(log.name)
        if not _save_matches(source, model.get("system", {}), info, stage):
            return False
        if not stage:
            # Bands and NSCF overwrite the XML but keep the SCF density.
            return True
        if info.get("calculation") != stage or schema.stat().st_mtime_ns > log.stat().st_mtime_ns:
            return False
        count = int(info.get("nks", 0))
        stems = ("wfcup", "wfcdw") if info.get("lsda", "").lower() in ("true", "t", "1") else ("wfc",)
        return count > 0 and all(
            any(_nonempty(save / f"{stem}{i}.{ext}") for ext in ("dat", "hdf5"))
            for stem in stems for i in range(1, count + 1))
    except (ET.ParseError, OSError, ValueError):
        return False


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
    # Compare actual lattice vectors and fractional sites, including nonzero ibrav.
    for key in set(left.get("system", {})) | set(right.get("system", {})):
        if key.startswith(("hubbard_", "lda_plus_u", "tot_magnetization", "constrained_magnetization")):
            if left.get("system", {}).get(key) != right.get("system", {}).get(key):
                raise ValueError(f"{first} 与 {second} 的 {key} 不一致")
    if re.search(r"^\s*HUBBARD\b", a + "\n" + b, re.M | re.I):
        if _parse(a)[1].get("HUBBARD") != _parse(b)[1].get("HUBBARD"):
            raise ValueError(f"{first} 与 {second} 的 HUBBARD 设置不一致")
    try:
        cell, positions, labels = load_qe_snapshot(first)
        other, coords, symbols = load_qe_snapshot(second)
    except ValueError:
        # For unsupported QE cards/units allow identical geometry only. Never
        # silently skip the comparison when one parser cannot decode a model.
        for key in ("a", "b", "c", "cosab", "cosac", "cosbc", *(f"celldm({i})" for i in range(1, 7))):
            if left.get("system", {}).get(key) != right.get("system", {}).get(key):
                raise ValueError(f"{first} 与 {second} 的晶格参数 {key} 不一致")
        cards_a, cards_b = _parse(a)[1], _parse(b)[1]
        for card in ("CELL_PARAMETERS", "ATOMIC_POSITIONS"):
            if cards_a.get(card) != cards_b.get(card):
                raise ValueError(f"{first} 与 {second} 的 {card} 不一致")
    else:
        if any(abs(x - y) > 1e-6 for u, v in zip(cell, other) for x, y in zip(u, v)):
            raise ValueError(f"{first} 与 {second} 的晶格矢量不一致")
        for i, (label, symbol, u, v) in enumerate(zip(labels, symbols, positions, coords), 1):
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
