"""Bind projwfc spectra to PW and projection inputs, independent of plotting."""
import json
from pathlib import Path
import sys

from .file_records import digest, write_text
from .ldos_identity import control_identity, save_locations
from .projection_spectra import read_boxes
from .qe_energy import usable_logs
from .wannier_inputs import parse_namelists


def _sidecar(data, kind):
    if kind == "pdos":
        directory = data.parent if data.name == "ATOM_PDOS" else data
        return directory / ".pdos.out.qbox.json"
    return data.with_name(f".{data.name}.qbox.json")


def _spectra(data, kind):
    if kind == "ldos":
        return digest(data)
    # cleanPDOS moves all these files into ATOM_PDOS without renaming them.
    return {path.name: digest(path) for mask in ("*.pdos_atm#*", "*.pdos_tot")
            for path in data.glob(mask)}


def _load(path):
    if not path.is_file():
        return None
    record = json.loads(path.read_text())
    if not isinstance(record, dict) or record.get("format") != 1:
        raise ValueError(f"无效的投影来源记录 {path}")
    return record


def _inputs(prefix, kind):
    from .pw_checkpoint import verify

    nscf = verify(f"{prefix}.nscf.in", "nscf.out", prefix, "nscf")
    source = Path(kind.upper()) / f"{kind}.in"
    settings = parse_namelists(source.read_text())["projwfc"]
    run_dir = source.parent if kind == "ldos" else Path.cwd()
    name, directory = control_identity(settings, run_dir)
    if name != prefix or directory / f"{name}.save" != Path(nscf["inputs"]["save"]):
        raise ValueError(f"{source} 的 prefix 或 outdir 指向的保存目录与本轮 NSCF 不符")
    record = dict(format=1, prefix=prefix, id=nscf["id"], projection=digest(source),
                  nscf=nscf["log_hash"], scf=digest("scf.out"))
    return record, settings


def workflow(action, prefix, *args, kind="ldos"):
    label = kind.upper()
    data = Path(f"LDOS/{prefix}.pdos.ldos_boxes.dat") if kind == "ldos" else Path("PDOS")
    if kind == "pdos" and action == "check" and not any(data.glob("*.pdos_atm#*")):
        data /= "ATOM_PDOS"
    path = _sidecar(data, kind)
    if action == "check" and not path.is_file():
        raise ValueError(f"缺少 {label} 来源记录。旧结果仍可用 qbox --task plot-{kind} 重绘")
    current, settings = _inputs(prefix, kind)
    if action == "begin":
        print(json.dumps(current))
        return
    if action == "finish" and current != json.loads(args[0]):
        raise ValueError(f"投影过程中 {label} 输入或上游 PW 作业已经改变")
    if kind == "ldos" and action == "finish":
        # Do not mark truncated, mispaired or non-monotone output reusable.
        energy, _, boxes = read_boxes(data)
        count = settings["n_proj_boxes"]
        if len(energy) < 2 or len(boxes) != count:
            raise ValueError(f"{data} 应包含 {count} 个空间箱及至少两个能量点")
    spectra = _spectra(data, kind)
    if kind == "pdos" and ("pdos.dat.pdos_tot" not in spectra or len(spectra) < 2):
        raise ValueError(f"{data} 缺少 PDOS 总谱或原子投影")
    current.update(data=spectra, log=digest(f"{label}/{kind}.out"))
    if action == "finish":
        write_text(path, json.dumps(current, sort_keys=True) + "\n")
    elif action != "check" or _load(path) != current:
        raise ValueError(f"{label} 数据、投影输入或日志与本轮计算不符")


def references(data, paths, *, kind="ldos", prefix=None):
    """A redraw needs the spectral data and logs only. Never rebuild a binding."""
    if kind == "ldos":
        prefix = data.name.rpartition(".pdos.ldos_boxes")[0] or None
    else:
        data = data.resolve()
    record = _load(_sidecar(data, kind))
    if record and record.get("data") == _spectra(data, kind):
        if prefix is not None and prefix != record.get("prefix"):
            raise ValueError(f"{kind.upper()} 所选前缀与来源记录不同")
        by_hash = {digest(path): path for path in map(Path, paths) if path.is_file()}
        matched = [by_hash[record[role]] for role in ("nscf", "scf") if record[role] in by_hash]
        if not matched:
            raise ValueError(f"未找到该 {kind.upper()} 的配套 PW 日志，请恢复原日志或选择绝对能量")
        if record["nscf"] not in by_hash:
            return False, [(matched[0], "仅 SCF 日志匹配，未找到原 NSCF 日志")]
        return True, [(path, "来源摘要吻合") for path in matched]

    # Old or independently generated files have no job record. A matching
    # prefix and an earlier timestamp alone cannot identify their PW run.
    choices = []
    for path, text in usable_logs(paths, prefix):
        locations = save_locations(text.splitlines(), path.parent)
        if len(locations) > 1:
            continue
        if locations:
            name, directory = locations.pop()
            label = str(directory / (name + ".save"))
        else:
            label = "日志未标明保存位置"
        if kind == "ldos" and path.stat().st_mtime_ns > data.stat().st_mtime_ns:
            label += "，日志比数据新"
        choices.append((path, label))
    if not choices:
        raise ValueError("缺少可用的同前缀 PW 日志，请指定配套日志或选择绝对能量")
    return False, choices


def plot_logs(data, paths, *, kind="ldos", prefix=None):
    verified, choices = references(data, paths, kind=kind, prefix=prefix)
    if not verified:
        if len(paths) != 1:
            raise ValueError(f"该 {kind.upper()} 无匹配来源记录，请用 --fermi-from 明确指定一份配套日志，或选择绝对能量")
        path, label = choices[0]
        print(f" {kind.upper()} 按手动指定的 {path} 归零（{label}）。", file=sys.stderr)
    return [path for path, _ in choices]


def main(kind, command, name, *rest):
    try:
        if kind not in ("ldos", "pdos"):
            raise ValueError("未知投影类型")
        if command == "references":
            prefix = None
            if kind == "pdos":
                prefix, *rest = rest
            verified, choices = references(Path(name), rest, kind=kind, prefix=prefix)
            if verified:
                print("verified")
            else:
                for path, label in choices:
                    print(path, label, sep="\t")
        else:
            workflow(command, name, *rest, kind=kind)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        sys.exit(f"{kind.upper()} 来源检查失败：{exc}")


if __name__ == "__main__":
    main(*sys.argv[1:])
