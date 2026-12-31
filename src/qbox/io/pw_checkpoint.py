"""Record PW restart families at successful launch boundaries, never on discovery."""
import json
import re
from pathlib import Path
import sys
import uuid
import xml.etree.ElementTree as ET

from .band_count import default_pw_bands
from .berry import check_direction, require_insulator
from .execution import check_stage_xml, validate_pair, validate_stage
from .pw_model import uses_hybrid
from .file_records import digest, write_text
from .ldos_identity import control_identity, reference_identities
from .pw_files import (AUXILIARY, check_density_spin, check_saved_pseudos, density_inventory, one_file,
                       version, wave_inventory)
from .qe_energy import failed_pw
from .qe_values import integer, number, species
from .pw_compat import check_filling
from .qe_xml import OccupationCheck, schema_fields
from .upf_header import pseudo_directory, pseudo_kind, read_header
from .wannier_inputs import parse_namelists


def _path(log):
    return log.with_name(f".{log.name}.qbox.json")


def _load(log):
    path = _path(log)
    if not path.is_file():
        raise ValueError(f"缺少 {path.name} 来源记录，需要重新计算对应 PW 步骤")
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("format") != 1:
        raise ValueError(f"{path} 格式无效")
    return data


def archived_run(source, log, role):
    """A replot can verify saved input and log hashes even after removing scratch."""
    if not _path(log).exists():
        return None
    row = _load(log)
    if (row.get("role") != role or not row.get("id") or "before" in row
            or row.get("log_hash") != digest(log) or row["inputs"]["sha256"] != digest(source)):
        raise ValueError(f"{log} 的 PW 来源记录与输入或日志不符")
    return row


def _write(log, data):
    write_text(_path(log), json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")


def _inputs(source, prefix, root):
    text = source.read_text()
    model = parse_namelists(text)
    control = model.get("control", {})
    name, directory = control_identity(control, root)
    if name != prefix:
        raise ValueError(f"{source} 的 prefix 与任务不一致")
    save = directory / (prefix + ".save")
    pseudos = root / pseudo_directory(control)
    upfs = {name: digest(pseudos / name) for _, name in species(text, model["system"]["ntyp"])}
    return model, dict(input=str(source), sha256=digest(source), prefix=prefix, save=str(save),
                       root=str(root), upfs=upfs)


def _active_terms(inputs, log, info):
    """Infer the model from the successful SCF, never from a later NSCF XML."""
    source = Path(inputs["input"]).read_text()
    model = parse_namelists(source)
    directory = Path(inputs["root"]) / pseudo_directory(model.get("control", {}))
    required = set()
    paw = info.get("paw")
    if paw is None:
        paw = any(pseudo_kind(read_header(directory / name)) == "PAW" for name in inputs["upfs"])
    if paw:
        required.add("paw.txt")
    if info.get("hubbard") or re.search(r"^\s*HUBBARD\b", source, re.I | re.M):
        required.add("occup.txt")
        # PW/src/ldaU.f90:285. Orbital ALPHA is not serialized by QE 7.5.
        from .phonon_inputs import _parse
        rows = _parse(source)[1].get("HUBBARD", ("", []))[1]
        if info.get("orbital_u") or any(
                len(fields) > 3 and fields[0].upper() in ("U", "ALPHA") and number(fields[2]) != 0
                for fields in map(str.split, rows)):
            required.add("Hubbard_m_order.txt")
    # punch.f90 emits this marker in the same branch as write_scf, including
    # custom Libxc meta-GGA combinations which cannot be inferred by name.
    with log.open(errors="replace") as stream:
        if any("with meta-GGA kinetic term" in line for line in stream):
            required.add(one_file(Path(inputs["save"]), "ekin-density").name)
    return required


def _check_density(record, save):
    check_saved_pseudos(save, record["inputs"]["upfs"])
    auxiliary = record.get("auxiliary")
    if auxiliary is None:
        # Older checkpoints can still prove a plain charge-only calculation.
        if _active_terms(record["inputs"], Path(record["log"]), {}):
            raise ValueError("旧记录缺少 SCF 辅助密度来源，请重新运行 SCF")
        auxiliary = {}
    charge, actual = density_inventory(save, auxiliary)
    if charge != record["density"]:
        raise ValueError("SCF 电荷密度已被替换")
    for name, item in actual.items():
        if item != auxiliary[name]:
            raise ValueError(f"SCF 辅助文件 {name} 已被替换，请重新计算")


def _check_exx(log):
    if failed_pw(log.read_text(errors="replace").rsplit("Program PWSCF", 1)[-1], hybrid_scf=True):
        raise ValueError(f"{log} 未确认 EXX 外层迭代收敛，不能复用混合泛函结果")


def _check_log(record, log, source, prefix, role):
    if (record["role"] != role or record["log"] != str(log) or "before" in record
            or digest(log) != record["log_hash"]):
        raise ValueError(f"{log} 未完成、已替换或阶段不符")
    if role == "scf" and "hybrid" in record:
        _check_exx(log)
    root = Path(record["inputs"]["root"])
    if _inputs(source, prefix, root)[1] != record["inputs"]:
        raise ValueError(f"{source} 输入、赝势或 .save 位置已变化")


def _parent(root, role, inputs, *, check_xml, scf_log=None):
    log = Path(scf_log) if scf_log else (root.parent if role.startswith("polar-") else root) / "scf.out"
    parent = _load(log)
    source = parent["inputs"]
    _check_log(parent, log, Path(source["input"]), inputs["prefix"], "scf")
    if any(source[k] != inputs[k] for k in ("save", "upfs")):
        raise ValueError("SCF 与后续步骤的赝势或保存目录不一致")
    save = Path(inputs["save"])
    _check_density(parent, save)
    if check_xml and digest(save / "data-file-schema.xml") != parent["current_xml"]:
        raise ValueError("当前 XML 无法关联到本次 SCF")
    if role.startswith("polar-"):
        require_insulator(parent)
    return log, parent


def _check_restart_model(parent, source, model, root):
    inputs = parent["inputs"]
    validate_pair(inputs["input"], source, left_root=inputs["root"], right_root=root)
    if "hybrid" in parent or uses_hybrid(source.read_text(), model, root):
        system = model["system"]
        nbnd = system.get("nbnd")
        if not nbnd:
            # PW reads nelec from the *current* XML, including after an NSCF.
            schema = Path(inputs["save"]) / "data-file-schema.xml"
            electrons = next((el.text for tags, el in schema_fields(schema)
                              if tags[-3:] == ["output", "band_structure", "nelec"]), None)
            nbnd = default_pw_bands(system, electrons)
        check_ace_files(parent, nbnd)


def check_ace_files(parent, nbnd):
    """An ACE file is read by ordinal before PW can recompute any bands."""
    if not parent.get("ace"):
        raise ValueError("缺少可核对的 SCF 混合泛函或 ACE 来源，请在目标网格重新计算 SCF")
    save = Path(parent["inputs"]["save"])
    if nbnd is None or integer(nbnd, "后续 nbnd") < parent["ace_nbnd"]:
        raise ValueError(f"后续 nbnd={nbnd or '未核实'}，需至少容纳 SCF 的 {parent['ace_nbnd']} 条 ACE 带。"
                         "请在后续输入中明确设置足够的 nbnd")
    for name, stamp in parent["ace"].items():
        if version(one_file(save, Path(name).stem)) != stamp:
            raise ValueError(f"{name} 不再属于原始 SCF，请重新计算 SCF 后再使用 ACE")


def preview_restart(source, model, root):
    """Warn about existing scratch in the destination, not the staging directory."""
    stage = model["control"]["calculation"]
    if stage not in ("nscf", "bands"):
        return
    prefix, outdir = control_identity(model["control"], root)
    save = outdir / f"{prefix}.save"
    if not save.is_dir():
        print(f" 独立运行 {stage} 前请先在 {outdir} 完成同模型 SCF。", file=sys.stderr)
        return
    try:
        _, inputs = _inputs(source, prefix, root)
        check_saved_pseudos(save, inputs["upfs"])
        log = root / "scf.out"
        parent = _load(log)
        original = Path(parent["inputs"]["input"])
        verify(original, log, prefix, "scf")
        if any(parent["inputs"][k] != inputs[k] for k in ("save", "upfs")):
            raise ValueError("上次 SCF 与新输入的赝势或保存目录不符")
        _check_restart_model(parent, source, model, root)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f" 警告：已有 {save}，未能确认可供本输入使用。{exc}。"
              "直接运行可能读入旧电子数、费米能或赝势。请先使用独立 outdir 完成匹配的 SCF。"
              "仅生成输入，不改变已有数据。", file=sys.stderr)
    else:
        print(f" 已核对 {save} 与原 SCF 及本次输入的来源。", file=sys.stderr)


def _stage(role):
    return "nscf" if role.startswith("polar-") else role


def begin(source, log, prefix, role, scf_log=None):
    root = Path.cwd()
    validate_stage(source, _stage(role))
    model, inputs = _inputs(source, prefix, root)
    save = Path(inputs["save"])
    record = dict(format=1, id=uuid.uuid4().hex, role=role, inputs=inputs, log=str(log))
    if role != "scf":
        if scf_log:
            record["scf_log"] = str(Path(scf_log).resolve())
        _, parent = _parent(root, role, inputs, check_xml=True, scf_log=record.get("scf_log"))
        _check_restart_model(parent, source, model, root)
        record["parent"] = parent["id"]
    elif not (model["control"].get("lfcp") or model["system"].get("lgcscf")):
        from .electron_count import count_electrons
        check_filling(model["system"], count_electrons(source.read_text()), scf=True)
    files = [save / "data-file-schema.xml"]
    if role == "scf":
        if str(model["control"].get("restart_mode", "")).strip().lower() == "restart":
            check_saved_pseudos(save, inputs["upfs"])
        files.extend(save.glob("charge-density.*"))
        files.extend(save.glob("ace*.*"))
        files.extend(save / name for name in AUXILIARY)
    elif not role.startswith("polar-"):
        files.extend(save.glob("wfc*.*"))
    record["before"] = {p.name: version(p) for p in files if p.is_file()}
    _write(log, record)
    return record["id"]


def finish(source, log, prefix, role, token):
    root = Path.cwd()
    model, inputs = _inputs(source, prefix, root)
    save = Path(inputs["save"])
    record = _load(log)
    if (token != record["id"] or record["role"] != role or inputs != record["inputs"]
            or record["log"] != str(log) or "before" not in record):
        raise ValueError("启动记录、输入或赝势在运行期间发生变化")
    before = record.pop("before")
    schema = save / "data-file-schema.xml"
    if before.get(schema.name) == version(schema):
        raise ValueError("本次运行没有刷新 XML")
    locations = reference_identities(log, root)
    if locations != {(prefix, save.parent)}:
        raise ValueError(f"{log} 中的保存目录与输入不符")
    polar = role.startswith("polar-")
    occupations = OccupationCheck() if role == "scf" or polar else None
    info = check_stage_xml(schema, source, model["system"], prefix, _stage(role),
                           berry=polar, occupation_check=occupations)
    record.update(log_hash=digest(log), xml=digest(schema))
    if occupations:
        record["occupations"] = occupations.evidence(info)
    if role == "scf":
        check_saved_pseudos(save, inputs["upfs"])
        terms = _active_terms(inputs, log, info)
        density, auxiliary = density_inventory(save, terms, before)
        spinor = check_density_spin(save / density["name"], info)
        record.update(density=density, auxiliary=auxiliary, current_xml=record["xml"])
        if spinor and "domag" in info:
            record["domag"] = info["domag"]
        if info.get("hybrid") or uses_hybrid(source.read_text(), model, root):
            _check_exx(log)
            record["hybrid"] = info.get("hybrid", {})
            print(f" SCF 实际 EXX 交换网格 {record['hybrid'].get('qpoint_grid', '未报告')}。")
            if model["system"].get("ace", True) and any(save.glob("ace*.*")):
                try:
                    bands = max(v for k, v in info.items() if k.startswith("actual_nbnd"))
                    if model["system"].get("n_proj", 0) not in (0, bands):
                        raise ValueError("SCF 的 n_proj 与实际带数不一致")
                    record["ace"] = wave_inventory(save, info, Path(density["name"]).suffix,
                                                   before, stem_prefix="ace", require_header=True)
                except (OSError, KeyError, TypeError, ValueError) as exc:
                    print(f" 无法核实 SCF 的 ACE 文件，不用于自动续算。{exc}", file=sys.stderr)
                else:
                    record["ace_nbnd"] = bands
                    record["ace_points"] = [list(k) for k, _ in info["points"]]
    else:
        scf_log, parent = _parent(root, role, inputs, check_xml=False, scf_log=record.get("scf_log"))
        if record["parent"] != parent["id"]:
            raise ValueError("SCF 在后续计算期间被替换")
        if "domag" in parent and info.get("domag") != parent["domag"]:
            raise ValueError("后续步骤的非共线磁化开关与 SCF 不符，请核对逐物种初始磁矩")
        if info.get("hybrid", {}) != parent.get("hybrid", {}):
            raise ValueError("后续 XML 中实际交换参数或 EXX 网格与 SCF 不符")
        if "ace_points" in parent and parent["ace_points"] != [list(k) for k, _ in info["points"]]:
            raise ValueError("实际 k 点顺序与 SCF 保存的 ACE 势不一致")
        if role == "bands":
            record["scf_occupations"] = parent.get("occupations", {})
        if polar:
            check_direction(source, model["control"], log, role[-1])
            if require_insulator(record)["ranks"] != require_insulator(parent)["ranks"]:
                raise ValueError("Berry 相与 SCF 的占据能带数不同")
        else:
            suffix = Path(parent["density"]["name"]).suffix
            record["waves"] = wave_inventory(save, info, suffix, before)
        # A successful child overwrites the XML, never the SCF density. Keep
        # the original SCF evidence and allow reuse only with this new XML.
        parent["current_xml"] = record["xml"]
        _write(scf_log, parent)
    _write(log, record)


def verify(source, log, prefix, role=None):
    source, log = Path(source).resolve(), Path(log).resolve()
    role = role or {"band.out": "bands", "bands.out": "bands", "nscf.out": "nscf"}.get(log.name, "scf")
    record = _load(log)
    _check_log(record, log, source, prefix, role)
    inputs = record["inputs"]
    save = Path(inputs["save"])
    schema = save / "data-file-schema.xml"
    if role == "scf":
        _check_density(record, save)
        if record["current_xml"] != digest(schema):
            raise ValueError("SCF 所关联的 XML 已变化")
    else:
        _, parent = _parent(Path(inputs["root"]), role, inputs, check_xml=True,
                            scf_log=record.get("scf_log"))
        if parent["id"] != record["parent"]:
            raise ValueError("上游 SCF 已变化")
        # A historic record may predate physical-model checks. A completed
        # NSCF may have rewritten ACE, so do not require original ACE files.
        validate_pair(parent["inputs"]["input"], source, left_root=parent["inputs"]["root"],
                      right_root=inputs["root"])
        if not role.startswith("polar-"):
            if record["xml"] != parent["current_xml"]:
                raise ValueError("波函数与当前 XML 不属于同一阶段")
            for name, stamp in record["waves"].items():
                if version(one_file(save, Path(name).stem)) != stamp:
                    raise ValueError(f"{name} 与本次记录不同")
    return record


if __name__ == "__main__":
    try:
        command, source, log, prefix, role, *args = sys.argv[1:]
        source, log = Path(source).resolve(), Path(log).resolve()
        if not prefix:
            prefix = parse_namelists(source.read_text())["control"].get("prefix", "pwscf")
        if command == "begin":
            print(begin(source, log, prefix, role, *args))
        elif command == "finish":
            finish(source, log, prefix, role, *args)
        elif command == "insulator":
            evidence = require_insulator(verify(source, log, prefix, role))
            print(f" SCF 采样能隙 {evidence['gap_eV']:.6g} eV，占据带数 {evidence['ranks']}。"
                  "请确认 k 网格收敛，有限采样无法排除网格之间的能带交叉。")
        else:
            raise ValueError(command)
    except (OSError, TypeError, KeyError, ValueError, ET.ParseError) as exc:
        sys.exit(f"PW 来源检查失败：{exc}")
