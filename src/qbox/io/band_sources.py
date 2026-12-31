"""Tie ordinary bands.x data to the PW inputs and logs that produced it."""
import json
import os
from pathlib import Path
import re
import sys

from .band_precision import EDGES, recorded_edges, save_edges
from .execution import validate_pair
from .file_records import digest, write_text
from .ldos_identity import reference_identities
from .pp_inputs import pw_spin
from .qe_energy import filled_band_count, usable_logs
from .wannier_inputs import parse_namelists, rewrite_namelists


def stems(source):
    lsda, _, _ = pw_spin(source)
    return ("bands.up", "bands.down") if lsda else ("bands",)


def prepare(source, template):
    names = stems(source)
    if len(names) == 2:
        text = template.read_text()
        settings = parse_namelists(text)["bands"]
        base = Path(settings.get("filband", "bands.dat")).parent
        for number, name in enumerate(names, 1):
            options = {"spin_component": number, "filband": str(base / (name + ".dat"))}
            write_text(template.with_name(name + ".in"), rewrite_namelists(text, {"bands": options}))
    print(" ".join(names))


def find_input(directory):
    """Never take the first glob match when multiple calculations share a directory."""
    directory = directory.resolve()
    record = directory / "bands-run.json"
    if record.is_file():
        name = json.loads(record.read_text())["band_input"]
        if Path(name).name != name:
            raise ValueError("能带来源记录中的输入文件名无效。")
        return directory / name
    choices = [p for pattern in ("*.bands.in", "*.band.in") for p in directory.glob(pattern) if p.is_file()]
    if len(choices) > 1:
        raise ValueError("找到多份 pw.x 能带输入，请明确指定所用文件。")
    return choices[0] if choices else None


def scf_directory(directory):
    return directory.parent if directory.name == "BAND" else directory


def source_paths(source):
    source = source.resolve()
    directory = source.parent
    root = scf_directory(directory)
    prefix = re.sub(r"\.bands?\.in$", "", source.name)
    return (root / (prefix + ".scf.in"), root / "scf.out", source, directory / "band.out")


def run_info(source, *, precision=False):
    scf, scf_log, source, band_log = source_paths(source)
    directory = source.parent
    names = stems(source)
    files = [scf, scf_log, source, band_log, directory / "bands.in"]
    if precision:
        files.append(directory / EDGES)
    for name in names:
        files.extend(directory / (name + ext) for ext in (".in", ".out", ".dat.gnu"))
    return {"band_input": source.name, "channels": list(names),
            "sha256": {os.path.relpath(path, directory): digest(path) for path in dict.fromkeys(files)}}


def require_current_data(data):
    """A previous scalar table may remain alongside a newer LSDA calculation."""
    path = data.parent / "bands-run.json"
    if path.is_file():
        info = json.loads(path.read_text())
        if (data.name not in [name + ".dat.gnu" for name in info["channels"]]
                or digest(data) != info["sha256"][data.name]):
            raise ValueError(f"{data} 不属于登记的本轮能带数据，请检查自旋通道与计算来源。")


def verify_run(source):
    path = source.parent / "bands-run.json"
    saved = json.loads(path.read_text()) if path.is_file() else {}
    if not saved or saved != run_info(source, precision=EDGES in saved["sha256"]):
        raise ValueError("能带来源记录缺失或与本轮输入、日志及数据不符。")


def checked_sources(data, source, bands_log):
    """Use a recorded run, or require matching input, stage, save and chronology for older data."""
    if source is None:
        raise ValueError("缺少可核实的 pw.x 能带输入。")
    scf, scf_log, source, band_log = source_paths(source)
    directory = source.parent
    if data.resolve().parent != directory or bands_log.resolve().parent != directory:
        raise ValueError("能带数据、输入和 bands.x 日志所在目录不同。")
    recorded = (directory / "bands-run.json").is_file()
    if recorded:
        verify_run(source)
        if not any(data.name == name + ".dat.gnu" and bands_log.name == name + ".out"
                   for name in stems(source)):
            raise ValueError("能带文件或 bands.x 日志不属于本轮计算。")
    else:
        for earlier, later in ((scf, scf_log), (scf_log, band_log), (source, band_log),
                               (band_log, data), (band_log, bands_log)):
            if earlier.stat().st_mtime_ns > later.stat().st_mtime_ns:
                raise ValueError(f"{earlier} 比 {later} 更新，不能核实历史能带来源。")
    validate_pair(scf, source, "bands", offline=True)
    control = parse_namelists(source.read_text())["control"]
    prefix = control.get("prefix", "pwscf")
    identities = []
    for path, stage, expected in ((scf_log, "self-consistent", scf), (band_log, "band structure", source)):
        log = next(usable_logs([path], prefix), None)
        if not log or "JOB DONE" not in log[1] or f"End of {stage} calculation" not in log[1]:
            raise ValueError(f"{path} 缺少已完成的 {stage} 计算。")
        reading = re.search(r"Reading input from[ \t]+(.+)", log[1], re.I)
        if reading and Path(reading.group(1).strip().strip("'\"")).name != expected.name:
            raise ValueError(f"{path} 读取的输入与 {expected.name} 不符。")
        identities.append(reference_identities(path, scf.parent))
    if not recorded:
        text = bands_log.read_text(errors="replace").rsplit("Program BANDS", 1)[-1]
        if "JOB DONE" not in text or data.name not in text:
            raise ValueError(f"{bands_log} 未确认生成 {data.name}。")
        identities.append(reference_identities(bands_log, scf.parent))
        if not all(identities):
            raise ValueError("历史记录缺少 .save 来源，无法自动关联。")
    locations = set().union(*identities)
    if len(locations) > 1 or any(name != prefix for name, _ in locations):
        raise ValueError("SCF 和能带日志引用了不同的保存目录。")
    if locations and "outdir" in control:
        expected = (scf.parent / Path(control["outdir"]).expanduser()).resolve()
        if locations != {(prefix, expected)}:
            raise ValueError("保存目录与输入 outdir 不一致。")
    return scf, scf_log, source, band_log


def checked_filling(inputs, *, allow_spinors=False):
    edges = recorded_edges(inputs[2].parent)
    evidence = edges.get("scf_occupations") if edges else None
    rank = filled_band_count(*inputs, allow_spinors=allow_spinors, scf_evidence=evidence)
    if edges is not None and edges.get("rank") != rank:
        raise ValueError("PW XML 电子数未确认完整占据及空带，不能按日志舍入值选带。")
    if evidence and "vbm_eV" in evidence:
        valence = max(evidence["vbm_eV"], max(edges["valence"]))
        conduction = min(evidence.get("cbm_eV", float("inf")), min(edges["conduction"]))
        if conduction - valence <= 1e-7:
            raise ValueError("SCF 网格与能带路径的占据态和空态之间没有共同带隙。")
    return rank


def main(argv):
    action, *paths = argv
    paths = list(map(Path, paths))
    if action == "prepare":
        prepare(*paths)
    elif action == "find":
        source = find_input(*paths)
        if source is None:
            return 1
        print(source)
    elif action == "current":
        require_current_data(*paths)
    elif action == "record":
        source, = paths
        control = parse_namelists(source.read_text())["control"]
        save_edges(source, source_paths(source)[3], control.get("prefix", "pwscf"), stems(source), pw_spin(source)[1])
        info = run_info(source, precision=True)
        write_text(source.parent / "bands-run.json", json.dumps(info, indent=2) + "\n")
    elif action == "verify":
        source = paths[0] if paths else find_input(Path("BAND"))
        if source is None:
            return 1
        verify_run(source)
    else:
        raise ValueError("未知能带来源操作。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        sys.exit(f"能带来源检查失败：{exc}")
