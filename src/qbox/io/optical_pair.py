"""Keep both dielectric spectra tied to one completed epsilon.x run."""
import json
import math
from pathlib import Path
import sys
from tempfile import mkdtemp

from .file_records import digest, write_text
from .wannier_inputs import _integer, _number, parse_namelists


def thickness(value):
    result = _number(value, "样品厚度 (nm)")
    if result <= 0 or result * 1e-7 == 0:
        raise ValueError("样品厚度必须是有限正数，单位 nm")
    return result


def spectrum(path):
    """Read QE's 4F15.9 records, including adjacent full-width columns."""
    rows = []
    with path.open() as stream:
        for line in stream:
            part = line.partition("#")[0].rstrip()
            if not part:
                continue
            fields = part.split()
            if len(fields) < 4 and len(part) == 60:
                fields = [part[i:i+15].strip() for i in range(0, 60, 15)]
            if len(fields) != 4:
                raise ValueError(f"{path} 需要能量与 x、y、z 四列")
            row = tuple(map(_number, fields))
            if rows and rows[-1][0] >= row[0]:
                raise ValueError(f"{path} 能量网格非严格递增")
            rows.append(row)
    if len(rows) < 2:
        raise ValueError(f"{path} 光谱不足两个点")
    return rows


def _check_grid(spectra, settings, nscf):
    first, second = ([row[0] for row in spectrum(path)] for path in spectra)
    params = settings["energy_grid"]
    count = _integer(params["nw"], "nw", 2)
    low, high = _number(params["wmin"]), _number(params["wmax"])
    occupations = parse_namelists(nscf.read_text())["system"].get("occupations", "fixed")
    # QE 7.5 grid_build moves the metallic zero-frequency sample to 0.001 eV.
    if occupations.lower() in ("smearing", "tetrahedra", "tetrahedra_lin", "tetrahedra_opt"):
        low = max(low, 0.001)
    if (low < 0 or high <= low or len(first) != count or first != second
            or any(not math.isclose(energy, low+(high-low)*i/(count-1), abs_tol=5.1e-10, rel_tol=1e-13)
                   for i, energy in enumerate(first))):
        raise ValueError("epsr/epsi 网格或点数与本轮输入不符")


def _hashes(paths):
    return {p.name: digest(p) for p in paths}


def pair(action, directory, prefix):
    if not prefix or Path(prefix).name != prefix:
        raise ValueError("无效光谱前缀")
    root = Path(directory)
    manifest = root / f"epsilon_{prefix}.json"
    spectra = [root / f"eps{part}_{prefix}.dat" for part in "ri"]
    inputs = [root / name for name in ("epsilon.in", f"{prefix}.epsilon.nscf.in", "nscf.out",
                                       f"{prefix}.epsilon.scf.in", "scf.out")]
    log = root / "epsilon.out"
    if action == "begin":
        before = _hashes(inputs)
        previous = [p for p in [manifest, *spectra, log] if p.exists() or p.is_symlink()]
        if previous:
            backup = Path(mkdtemp(dir=root, prefix=".epsilon-previous-"))
            for path in previous:
                if path.is_symlink() or not path.is_file():
                    raise ValueError(f"无法安全备份 {path}")
            for path in previous:
                path.rename(backup / path.name)
            print(f" 上一次光谱及运行记录已备份到 {backup}")
        write_text(manifest, json.dumps({"state": "pending", "inputs": before}))
        return
    if not manifest.exists() and not manifest.is_symlink() and action == "plot":
        return False
    record = json.loads(manifest.read_text())
    if not isinstance(record, dict):
        raise ValueError("光谱来源记录格式无效")
    if action == "record":
        if record.get("state") != "pending" or record.get("inputs") != _hashes(inputs):
            raise ValueError("计算期间光学输入或 PW 输出发生变化")
        settings = parse_namelists(inputs[0].read_text())
        if settings["inputpp"].get("prefix", "pwscf") != prefix:
            raise ValueError("epsilon.x 前缀与本轮输入不符")
        _check_grid(spectra, settings, inputs[1])
        record.update(state="complete", spectra=_hashes(spectra), log=digest(log))
        write_text(manifest, json.dumps(record, sort_keys=True, indent=2) + "\n")
    elif action in ("plot", "check"):
        if record.get("state") != "complete" or record.get("spectra") != _hashes(spectra):
            raise ValueError("计算未完成或 epsr/epsi 已更改，无法确认同源")
        if action == "check" and (record.get("inputs") != _hashes(inputs) or record.get("log") != digest(log)):
            raise ValueError("光学输入或运行日志已变化，不能跳过计算")
    else:
        raise ValueError("未知光谱操作")
    return True


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) == 2 and args[0] == "thickness":
            print(str(thickness(args[1])).removesuffix(".0"))
        elif pair(*args) is False:
            raise SystemExit(3)
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise SystemExit(f"光学数据检查失败：{exc}") from exc


if __name__ == "__main__":
    main()
