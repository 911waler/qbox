"""Checks shared by the QE execution menus and their restart paths."""
from pathlib import Path
import math
import os
import re
import sys

from .kpath import load_qe_snapshot
from .phonon_inputs import _fractional, _parse
from .qe_lattice import BOHR_ANGSTROM
from .qe_values import plane_wave_cutoff, species
from .qe_xml import band_widths, geometry_vector, read_ks_field, read_mesh, schema_fields
from .pw_model import check_exchange, check_physical_model, indexed_hubbard
from .upf_header import pseudo_directory
from .wannier_inputs import parse_namelists, rewrite_namelists


def matches_prefix(path, prefix):
    settings = parse_namelists(Path(path).read_text())
    return any(values.get("prefix") == prefix for values in settings.values())


def _save_info(schema, *, include_kpoints=False, occupation_check=None):
    # QEXSD stores lengths in bohr and cutoffs in Hartree. Retain only the
    # actual input and a few scalars, even for very large eigenvalue arrays.
    info = {}
    for stack, element in schema_fields(schema):
        tag = stack[-1]
        if include_kpoints:
            if tag == "atomic_structure" and "output" in stack:
                info["alat"] = float(element.get("alat", 0)) * BOHR_ANGSTROM
            read_ks_field(stack, element, info, occupation_check)
        if stack[-3:] == ["output", "magnetization", "do_magnetization"]:
            info["domag"] = (element.text or "").strip().lower() in {"t", "true", "1"}
        if stack[-3:] == ["output", "algorithmic_info", "paw"]:
            info["paw"] = (element.text or "").strip().lower() in {"t", "true", "1"}
        if stack[-3:] == ["output", "dft", "dftU"]:
            info["hubbard"] = True
        if stack[-3:] == ["dft", "dftU", "Hubbard_Um"] and "output" in stack:
            info["orbital_u"] = True
        if tag == "monkhorst_pack" and "input" in stack:
            info["mesh"] = read_mesh(element)
        if "output" in stack and "hybrid" in stack and "dft" in stack:
            hybrid = info.setdefault("hybrid", {})
            if tag == "qpoint_grid":
                hybrid["qpoint_grid"] = [int(element.get(f"nqx{i}", 0)) for i in (1, 2, 3)]
            elif tag in {"exx_fraction", "screening_parameter", "ecutfock", "ecutvcut"}:
                hybrid[tag] = float(element.text)
            elif tag in {"exxdiv_treatment", "x_gamma_extrapolation"}:
                hybrid[tag] = (element.text or "").strip().lower()
        if element.text:
            value = element.text.strip()
            if tag in {"prefix", "calculation", "lsda", "noncolin", "spinorbit", "nks",
                       "ecutwfc", "ecutrho", "tot_charge", "nbnd"}:
                if stack[-3:-1] == ["output", "band_structure"] and tag in {"lsda", "noncolin", "spinorbit", "nks"}:
                    info[tag] = value
                else:
                    info.setdefault(tag, value)
            if "input" in stack:
                if tag == "pseudo_file" and "atomic_species" in stack:
                    info.setdefault("pseudos", []).append(value)
                if "atomic_structure" in stack and tag in {"a1", "a2", "a3", "atom"}:
                    vector = geometry_vector(value)
                    if tag == "atom":
                        info.setdefault("sites", []).append((element.get("name"), vector))
                    else:
                        info[tag] = vector
    return info


def _save_matches(source, system, info, stage, *, berry=False):
    expected = {"lsda": system.get("nspin") == 2,
                "noncolin": system.get("noncolin", False) or system.get("nspin") == 4,
                "spinorbit": system.get("lspinorb", False)}
    for key, setting in expected.items():
        if key in info:
            allowed = ("true", "t", "1") if setting else ("false", "f", "0")
            if info[key].lower() not in allowed:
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
    if stage and any(key.startswith("actual_nbnd") for key in info):
        widths = band_widths(info)
        if len(widths) != (2 if expected["lsda"] else 1) or min(widths) <= 0:
            return False
        if "nbnd" in system and any(width != system["nbnd"] for width in widths):
            return False
    if not berry and "mesh" in info and info.get("calculation") == (stage or "scf"):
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


def check_stage_xml(schema, source, system, prefix, stage, *, berry=False, occupation_check=None):
    """Verify a freshly written PW schema before any workflow consumes it."""
    info = _save_info(schema, include_kpoints=True, occupation_check=occupation_check)
    if (info.get("prefix") != prefix or info.get("calculation", "").lower() != stage
            or not {"sites", "pseudos", "ecutwfc", "lsda", "noncolin"} <= info.keys()
            or not _save_matches(source, system, info, stage, berry=berry)):
        raise ValueError("XML 中的阶段、结构、自旋或计算参数与实际输入不符")
    return info


def saved(input_path, output, prefix, stage=None):
    """Recheck the recorded PW family before automatically skipping a stage."""
    from .pw_checkpoint import verify
    try:
        verify(input_path, output, prefix, stage)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        if Path(output).is_file():
            print(f" {output} 不自动复用：{exc}", file=sys.stderr)
        return False
    return True


def require_scalar(system):
    if (system.get("nspin", 1) != 1 or system.get("noncolin") or system.get("lspinorb")):
        raise ValueError("自动按电子数确定带边仅适用于非自旋极化标量体系，请分自旋通道或按旋量带占据分析。")


def validate_stage(path, stage, *, offline=False):
    """Check PW role and sampling before launch, independently of the filename."""
    from .band_path import automatic_grid, k_card, path_vertices
    from .hubbard import validate_hubbard
    from .pw_compat import check_compatibility, check_esm
    text = Path(path).read_text()
    validate_hubbard(text)
    settings = parse_namelists(text)
    actual = str(settings.get("control", {}).get("calculation", "scf")).strip().lower()
    if stage not in {"scf", "bands", "nscf"} or actual != stage:
        raise ValueError(f"{path} 需要 calculation='{stage}'，实际为 '{actual}'")
    system = settings.get("system", {})
    if not offline:
        check_compatibility(text, settings)
        check_esm(path, text, settings)
    _, _, _, unit, rows = k_card(text)
    if unit != "automatic" and str(system.get("occupations", "")).lower().startswith("tetrahedra"):
        raise ValueError(f"{path} 的四面体占据需要 K_POINTS automatic，不能用于显式路径或 gamma 单点")
    path_mode = unit in ("tpiba_b", "crystal_b")
    if unit in ("automatic", "gamma") and stage != "bands":
        if unit == "automatic":
            automatic_grid(unit, rows)
        return
    if path_mode and stage == "bands":
        path_vertices(text)
    elif unit not in ("", "crystal", "tpiba"):
        raise ValueError(f"{path} 的 K_POINTS {unit} 不适用于 {stage}，请区分积分网格与能带路径")
    elif stage == "bands" and len(rows) < 3:
        raise ValueError(f"{path} 的能带路径不足两个点")
    positive = False
    for fields, _ in rows[1:]:
        if len(fields) != 4:
            raise ValueError(f"{path} 的 K_POINTS 行应有四列")
        values = [float(x.replace("D", "e").replace("d", "e")) for x in fields]
        if not all(map(math.isfinite, values)) or (stage != "bands" and values[3] < 0):
            raise ValueError(f"{path} 有非有限坐标、负权重或无效插值数")
        positive |= values[3] > 0
    if stage != "bands":
        if not positive:
            raise ValueError(f"{path} 的积分权重不能全为零")
        if stage == "nscf":
            print(f" 提示：{path} 使用显式加权 k 点，请确认覆盖布里渊区，不能用路径点计算 DOS。", file=sys.stderr)


def validate_pair(first, second, stage=None, *, offline=False, left_root=None, right_root=None):
    """Compare PW models, additionally checking roles at each workflow entry."""
    if stage is not None:
        if stage not in ("bands", "nscf"):
            raise ValueError(f"不支持的后续计算类型 {stage}")
        validate_stage(first, "scf", offline=offline)
        validate_stage(second, stage, offline=offline)
    a, b = [Path(p).read_text() for p in (first, second)]
    left, right = parse_namelists(a), parse_namelists(b)
    defaults = {"prefix": "pwscf", "outdir": os.getenv("ESPRESSO_TMPDIR", "."), "nspin": 1, "noncolin": False}
    for section, keys in (("control", ("prefix", "outdir", "pseudo_dir")),
                          ("system", ("nat", "ntyp", "ibrav", "nspin", "noncolin", "ecutwfc", "ecutrho"))):
        for key in keys:
            default = defaults.get(key)
            x, y = (model.get(section, {}).get(key, default) for model in (left, right))
            if key == "ecutrho":
                x, y = (plane_wave_cutoff(model["system"], key) for model in (left, right))
            if key in ("outdir", "pseudo_dir"):
                paths = ([pseudo_directory(m.get("control", {})) for m in (left, right)]
                         if key == "pseudo_dir" else [Path(v).expanduser() for v in (x, y)])
                x, y = [(Path(root or ".") / path).resolve()
                        for root, path in zip((left_root, right_root), paths)]
            if x != y:
                raise ValueError(f"{first} 与 {second} 的 {key} 不一致（{x!r} / {y!r}）")
    ntyp = left.get("system", {}).get("ntyp")
    entries = species(a, ntyp)
    if entries != species(b, ntyp):
        raise ValueError(f"{first} 与 {second} 的 ATOMIC_SPECIES 物种或赝势不同")
    check_exchange(a, b, offline=offline, models=(left, right),
                   left_root=left_root, right_root=right_root)
    labels = [label for label, _ in entries]
    check_physical_model(left, right, labels, labels)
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
        if len(positions) != len(coords) or len(labels) != len(symbols):
            raise ValueError(f"{first} 与 {second} 的原子数不一致")
        indexed = indexed_hubbard(a)
        for i, (label, symbol, u, v) in enumerate(zip(labels, symbols, positions, coords), 1):
            delta = (x-y for x, y in zip(u, v))
            if label != symbol or any(abs(d if indexed else d - round(d)) > 1e-6 for d in delta):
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
    elif operation == "stage":
        validate_stage(*args)
    elif operation == "pair":
        if len(args) != 3:
            raise ValueError("pair 缺少预期的计算类型")
        validate_pair(*args)
    else:
        raise ValueError(f"未知检查 {operation}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, TypeError, ValueError) as exc:
        sys.exit(f"QE 输入检查失败：{exc}")
