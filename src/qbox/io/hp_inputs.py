"""Generate hp.x jobs from its own occupation-based equivalence analysis."""
from pathlib import Path
import re

from .ldos_identity import save_locations
from .pp_inputs import saved_model
from .wannier_inputs import parse_namelists


def hp_input(prefix, outdir, mode):
    if mode == "check":
        choice = "   determine_num_pert_only = .true.\n"
    elif mode == "total":
        choice = "   compute_hp = .true.\n"
    elif mode == "all":
        choice = ""
    elif re.fullmatch("[1-9][0-9]*", mode):
        choice = f"   perturb_only_atom({mode}) = .true.\n"
    else:
        raise ValueError("无效的 hp.x 作业类型")
    return f"""&INPUTHP
   prefix = '{prefix}'
   outdir = '{outdir}'
   iverbosity = 2
   nq1 = 2, nq2 = 2, nq3 = 2
   conv_thr_chi = 1.0d-5
   find_atpert = 1
{choice}/
"""


def check_scf(prefix, outdir, source):
    if source:
        control = parse_namelists(Path(source).read_text())["control"]
        if str(control.get("calculation", "scf")).lower() != "scf":
            raise ValueError("hp.x 需要 DFT+U SCF，请指定对应的 SCF 输入")
    data = saved_model(prefix, outdir)
    if data and data.get("calculation") != "scf":
        raise ValueError("目标保存目录并非 SCF 阶段，请核实未扰动的 DFT+U 计算")
    return data


def perturbations(prefix, outdir, source):
    """Read the final HP summary, never infer inequivalence from species order."""
    data = check_scf(prefix, outdir, source)
    if not data or data.get("nat") != len(data["atoms"]) or data.get("alat", 0) <= 0:
        raise ValueError("拆分前需要原 SCF 保存目录中的完整结构 XML")
    path, control = Path("hp.check.out"), Path("hp.check.in")
    if control.read_text() != hp_input(prefix, outdir, "check"):
        raise ValueError("预检输入不再对应当前保存目录")
    dependencies = [control, data["schema"]]
    if source:
        dependencies.append(Path(source))
    if any(p.stat().st_mtime_ns > path.stat().st_mtime_ns for p in dependencies):
        raise ValueError("hp.check.out 早于预检输入或 SCF，请重新预检")
    jobs = re.split(r"(?im)^\s*Program\s+HP\b", path.read_text(errors="replace"))
    text = jobs[-1]
    if (len(jobs) < 2 or "JOB DONE." not in text or
            re.search(r"Error in routine|PERTURBED ATOM\s*#|convergence NOT achieved", text, re.I)):
        raise ValueError("hp.check.out 的最后一次 HP 作业不是完整的独立预检")
    if save_locations(text.splitlines(), Path.cwd()) != {(prefix, Path(outdir).resolve())}:
        raise ValueError("预检输出的 .save 来源与目标不一致或不唯一")
    summaries = list(re.finditer(
        r"(?:List of\s*(\d+)\s+atoms which will be perturbed \(one at a time\)|Atom which will be perturbed):",
        text, re.I))
    if len(summaries) != 1:
        raise ValueError("无法确认预检输出的唯一扰动原子列表")
    summary = summaries[0]
    count = int(summary[1] or 1)
    selected = {}
    for line in text[summary.end():].strip().splitlines():
        if not line.strip():
            break
        match = re.fullmatch(r"\s*(\d+)\s+(\S+)\s+\S+\s+tau\(\s*(\d+)\)\s*=\s*\(([^()]+)\)\s*", line)
        if not match:
            raise ValueError("hp.x 的扰动位点记录不完整或超出输出格式，请改用完整计算")
        index, label = int(match[1]), match[2]
        if index in selected or index != int(match[3]) or not 1 <= index <= data["nat"]:
            raise ValueError("预检的原子编号重复或无效")
        expected, position = data["atoms"][index-1]
        xyz = match[4].split()
        # hp_summary.f90 prints Cartesian coordinates / alat to five decimals.
        if label != expected or len(xyz) != 3 or not all(
                abs(float(v) - x/data["alat"]) <= 5.1e-6 for v, x in zip(xyz, position)):
            raise ValueError(f"位点 {index} 的标签或坐标与 SCF XML 不符")
        selected[index] = label
    if not selected or len(selected) != count:
        raise ValueError("hp.x 扰动位点数与列表不符")
    return selected
