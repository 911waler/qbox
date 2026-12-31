"""Resolve pp.x spin channels, orbital indices and constant-height STM planes."""
from pathlib import Path
import math
import re
import sys

from .band_count import total_moment
from .qe_energy import RY_TO_EV as RY_EV
from .kpath import load_qe_snapshot
from .lattice_math import cross, dot
from .qe_values import integer as _integer, nint, number as _number
from .qe_xml import OccupationCheck, geometry_vector, read_ks_field, schema_fields
from .qe_lattice import alat_angstrom
from .qe_units import BOHR_ANGSTROM
from .wannier_inputs import parse_namelists

COLLINEAR_ONLY = ("elf", "rdg", "sign_lambda2_rho", "dori", "stm")


def saved_model(prefix, outdir, *, occupation_check=None, sampling_reader=None):
    """Read final geometry and band metadata, streaming optional KS records."""
    path = Path(outdir) / (prefix + ".save") / "data-file-schema.xml"
    if not path.exists():
        return {}
    data = {"schema": path, "atoms": []}
    for stack, node in schema_fields(path):
        tag, value = stack[-1], (node.text or "").strip()
        if sampling_reader is not None:
            sampling_reader(stack, node, data)
        if "input" in stack and tag in ("prefix", "calculation"):
            data[tag] = value
        if "output" not in stack:
            continue
        if occupation_check is not None or sampling_reader is not None:
            read_ks_field(stack, node, data, occupation_check)
        if stack[-2:] == ["output", "two_chem"]:
            data["two_chem"] = True
        group = stack[-3:-1]
        spin_data = group in (["output", "band_structure"], ["output", "magnetization"])
        if ((spin_data and tag in ("lsda", "noncolin", "spinorbit", "do_magnetization"))
                or (group == ["output", "algorithmic_info"] and tag in ("uspp", "paw"))
                or (group == ["output", "basis_set"] and tag == "gamma_only")):
            if value.lower() not in ("true", "false", "t", "f", "1", "0"):
                raise ValueError(f"{path} 的 {tag} 无效")
            flag = value.lower() in ("true", "t", "1")
            if tag in data and data[tag] != flag:
                raise ValueError(f"{path} 的 {tag} 信息不一致")
            data[tag] = flag
        elif spin_data:
            if tag in ("nbnd", "nbnd_up", "nbnd_dw", "nks"):
                data[tag] = _integer(value, tag)
            elif tag in ("occupations_kind", "fermi_energy", "two_fermi_energies"):
                data[tag] = value
            elif tag == "smearing":
                data[tag] = value
                data["degauss_ha"] = node.get("degauss")
        if "atomic_structure" in stack:
            if tag == "atomic_structure":
                data["nat"] = _integer(node.get("nat"), "nat")
                data["alat"] = _number(node.get("alat"), "alat") * BOHR_ANGSTROM
            elif tag in ("a1", "a2", "a3"):
                data[tag] = geometry_vector(value)
            elif tag == "atom":
                data["atoms"].append((node.get("name"), geometry_vector(value)))
    if data.get("prefix") != prefix:
        raise ValueError(f"{path} 的计算前缀不符或缺失")
    return data


def pw_spin(source):
    """Return (lsda, noncolin, spinorbit) following PW/src/input.f90."""
    system = parse_namelists(Path(source).read_text()).get("system", {})
    nspin = system.get("nspin", 1)
    if type(nspin) is not int or nspin not in (1, 2, 4):
        raise ValueError(f"无法确认 {source} 的 nspin")
    flags = {"true": True, "t": True, "false": False, "f": False}
    try:
        noncolin, soc = (flags[str(system.get(key, False)).lower()] for key in ("noncolin", "lspinorb"))
    except KeyError as exc:
        raise ValueError(f"无法确认 {source} 的 noncolin 或 lspinorb") from exc
    noncolin = nspin == 4 or noncolin
    if (nspin == 2 and noncolin) or (soc and not noncolin):
        raise ValueError(f"{source} 的 nspin、noncolin 或 lspinorb 不兼容")
    return nspin == 2, noncolin, soc


def _spin_mode(prefix, outdir, source, data, *, warn=False):
    """Check input/output consistency without requiring magnetization for density."""
    requested = pw_spin(source) if source else None
    if data:
        if "lsda" not in data or "noncolin" not in data:
            raise ValueError("保存的 XML 缺少自旋模式，无法选择 pp.x 后处理类型")
        lsda, noncolin = data["lsda"], data["noncolin"]
        if (lsda and noncolin) or (data.get("spinorbit") and not noncolin):
            raise ValueError("保存的 XML 自旋设置冲突")
        if requested and any(data[key] != expected for key, expected in
                             zip(("lsda", "noncolin", "spinorbit"), requested) if key in data):
            raise ValueError("PW 输入与保存的 XML 自旋模式不一致，请核实计算来源")
    elif not (Path(outdir) / (prefix + ".save")).exists():
        if not requested:
            return None
        lsda, noncolin, _ = requested
        if warn:
            print(" 警告：尚无目标 XML，仅按 PW 输入生成模板。请在计算完成后核实自旋模式及磁化开关。", file=sys.stderr)
    else:
        raise ValueError("缺少可核实的自旋模式，请指定 PW 输入并检查目标 XML")
    return "lsda" if lsda else "noncolin" if noncolin else "scalar"


def spin_density_mode(prefix, outdir, source, *, warn=False):
    """QE plot_num=6 is identically zero outside LSDA."""
    data = saved_model(prefix, outdir)
    mode = _spin_mode(prefix, outdir, source, data, warn=warn)
    if not mode:
        raise ValueError("自旋密度需要明确的 PW 输入或保存的 XML")
    if mode == "scalar":
        raise ValueError("非自旋极化计算没有可提取的自旋密度，请选择电荷密度")
    # qexsd_copy_magnetization defaults to .false. when the flag is absent.
    if data and mode == "noncolin" and not data.get("do_magnetization"):
        raise ValueError("非共线 XML 未启用 do_magnetization，不能从该计算判断磁化密度")
    return mode


def unavailable_plots(prefix, outdir, source):
    data = saved_model(prefix, outdir)
    mode = _spin_mode(prefix, outdir, source, data)
    return COLLINEAR_ONLY if mode == "noncolin" else ()


def _saved_limits(data):
    if not data.get("nks") or "lsda" not in data:
        raise ValueError("保存的 XML 缺少 k 点数或自旋信息")
    if data["lsda"]:
        if not data.get("nbnd_up") or data["nbnd_up"] != data.get("nbnd_dw"):
            raise ValueError("无法确认两个自旋通道共同的能带范围")
        return data["nks"] * 2, data["nbnd_up"], True
    if "nbnd" not in data:
        raise ValueError("保存的 XML 缺少 nbnd")
    return data["nks"], data["nbnd"], False


def band_limits(prefix, outdir, source):
    data = saved_model(prefix, outdir)
    if data:
        return _saved_limits(data)
    text = Path(source).read_text() if source else ""
    system = parse_namelists(text).get("system", {})
    lsda = system.get("nspin", 1) == 2
    nbnd = _integer(system["nbnd"], "nbnd") if "nbnd" in system else None
    gamma = re.search(r"(?im)^\s*K_POINTS\s*[{(]?\s*gamma\b", text)
    return (2 if lsda else 1) if gamma else None, nbnd, lsda


def _limits(text, name, upper):
    fields = text.split()
    if len(fields) not in (1, 2):
        raise ValueError(f"{name} 需要一个编号或两个端点")
    lo, hi = (_integer(v, name) for v in (fields[0], fields[-1]))
    if hi < lo or hi > (upper or 2147483647):
        raise ValueError(f"{name} 范围倒置或超出上限 {upper or '2147483647'}")
    return lo, hi


def orbital(prefix, outdir, source, kpoints, bands):
    nk, nb, lsda = band_limits(prefix, outdir, source)
    k1, k2 = _limits(kpoints, "k 点", nk)
    b1, b2 = _limits(bands, "能带", nb)
    if (k2-k1+1) * (b2-b1+1) > 2147483647:
        raise ValueError("轨道文件数超出 QE 整数范围")
    if not nk or not nb:
        print(" 警告：无完整 XML，无法确认全部上限，请对照 PW 输出核对 k 点和能带编号。", file=sys.stderr)
    detail = f"轨道密度 |psi|²，k 点 {k1}–{k2}，能带 {b1}–{b2}"
    if lsda:
        detail += "，自旋向上和向下依次占用两组 k 点编号"
    print(" " + detail, file=sys.stderr)
    return (f"   kpoint(1) = {k1}, kpoint(2) = {k2}\n"
            f"   kband(1) = {b1}, kband(2) = {b2}\n   lsign = .false.\n"), ""


class _StmBands(OccupationCheck):
    """Retain only limiting channels and endpoint matches, in pp.x Ry."""

    def __init__(self, bias):
        super().__init__(allow_zero_weight=True)
        self.bias = bias
        self.bottom = (-math.inf, "")
        self.top = (math.inf, "")
        self.hits = {}

    def _endpoints(self, energies, ef, ik, nbnd):
        # stm.f90:126–137 has no assignment for et == down or et == up.
        # Match the exact binary Ry values read by QE, never rounded eV.
        endpoints = (ef, ef + self.bias)
        for i, energy in enumerate(energies):
            ry = 2 * energy
            if ry in endpoints and ry not in self.hits:
                spin, band = divmod(i, nbnd)
                self.hits[ry] = f"k 点 {ik}，自旋通道 {spin+1}，带 {band+1}"

    def _add(self, widths, energies, occ, info):
        zero_weight = info["points"][-1][1] == 0
        smearing = info.get("occupations_kind") == "smearing"
        if not smearing and not zero_weight:
            super()._add(widths, energies, occ, info)
        elif smearing and not zero_weight and "fermi_energy" in info:
            self._endpoints(energies, 2 * _number(info["fermi_energy"], "XML Fermi 能"),
                            self.count + 1, widths[0])
        start = 0
        for spin, width in enumerate(widths, 1):
            end = start + width
            channel = f"k 点 {self.count + 1}，自旋通道 {spin}"
            if any(energies[i] < energies[i-1] for i in range(start + 1, end)):
                raise ValueError(f"{channel} 的能带未按能量排序，无法确认 STM 选带范围")
            if zero_weight and not smearing:
                # qexsd_init_band_structure writes wg without dividing by a
                # zero weight. STM still uses these k points in its midgap.
                rank = nint(_number(info["nelec"], "总电子数")) // 2
                if not 0 < rank < width:
                    raise ValueError(f"{channel} 缺少 STM 重建参考能所需的带边")
                self.vbm = max(self.vbm, energies[start + rank - 1])
                self.cbm = min(self.cbm, energies[start + rank])
            self.bottom = max(self.bottom, (2 * energies[start], channel))
            self.top = min(self.top, (2 * energies[end - 1], channel))
            start = end

    def check_bias(self, data, ef, sigma):
        # stm.f90:121–149 sets first_band only for et < down1. The last
        # retained band is strictly below up1, so equality there suffices.
        lo = ef + min(self.bias, 0) - 3 * sigma
        hi = ef + max(self.bias, 0) + 3 * sigma
        window = f"STM 偏压窗含 3σ 为 [{lo*RY_EV:.9g}, {hi*RY_EV:.9g}] eV"
        if self.bottom[0] >= lo:
            raise ValueError(f"{window}。{self.bottom[1]} 的最低能级 {self.bottom[0]*RY_EV:.9g} eV"
                             " 未严格低于下界，QE 7.5 可能未设置 first_band，请调整偏压或检查展宽")
        if self.top[0] < hi:
            raise ValueError(f"{window}。{self.top[1]} 的最高能级 {self.top[0]*RY_EV:.9g} eV"
                             " 未覆盖上界，请增加 nbnd 并重算或调整偏压")
        print(f" {window}，每个 k 点和自旋通道均覆盖。", file=sys.stderr)
        # The non-smearing EF is a global midgap, known only after the last
        # k point. Reread only when the other endpoint reaches a band.
        if data["occupations_kind"] != "smearing" and not 2*self.vbm < ef + self.bias < 2*self.cbm:
            ik = 0
            nbnd = data.get("nbnd_up", data.get("nbnd"))
            for stack, node in schema_fields(data["schema"]):
                if stack[-4:] == ["output", "band_structure", "ks_energies", "eigenvalues"]:
                    ik += 1
                    if data["points"][ik-1][1] > 0:
                        self._endpoints(map(float, (node.text or "").split()), ef, ik, nbnd)
                    if self.hits:
                        break
        for energy, channel in self.hits.items():
            endpoint = "参考能" if energy == ef else "参考能加偏压"
            print(f" 警告：{channel} 的能级精确等于 STM 窗口端点（{endpoint}，{energy:.17g} Ry）。"
                  "QE 7.5 可能保留原占据权重。请核对端点附近的偏压或 k 网格敏感性。", file=sys.stderr)


def _stm_reference(data, check):
    """Mirror stm.f90:81–110. Only the smearing branch uses the saved EF."""
    _, nbnd, lsda = _saved_limits(data)
    kind = data.get("occupations_kind", "")
    # postproc.f90 rejects constrained magnetization before entering stm.
    # pw_restart_new.f90 sets the flag only if both spin levels are nonzero.
    if "two_fermi_energies" in data:
        split = [_number(x, "自旋费米能") for x in data["two_fermi_energies"].split()]
        if len(split) != 2 or all(split) or kind == "smearing":
            raise ValueError("QE 7.5 的 STM 不能使用分自旋费米能，请核对总磁矩约束")
    if data.get("two_chem"):
        raise ValueError("STM 需要唯一的能量参考，不能使用两个化学势")
    if check.error or check.count != data["nks"]:
        raise ValueError(f"无法确认 STM 的能带范围。{check.error or 'k 点能级不完整'}")
    if not any(w > 0 for _, w in data["points"]):
        raise ValueError("STM 至少需要一个正权重的积分 k 点")
    if kind == "smearing":
        if "fermi_energy" not in data:
            raise ValueError("展宽占据的 STM 需要 XML 中唯一的 Fermi 能")
        sigma = 2 * _number(data.get("degauss_ha"), "XML smearing degauss")
        if sigma <= 0:
            raise ValueError("STM 的 smearing 展宽必须为正")
        ef = 2 * _number(data["fermi_energy"], "XML Fermi 能")
        check.check_bias(data, ef, sigma)
        return f"XML 费米能 {ef*RY_EV:.9g} eV"
    if kind not in ("fixed", "from_input") and not kind.startswith("tetrahedra"):
        raise ValueError("无法确认 STM 的 XML occupations_kind")
    # Noncollinear data have already been excluded. A scalar filled band
    # holds two electrons and a collinear spin channel holds one per band.
    evidence = check.evidence({"nelec": _number(data.get("nelec"), "总电子数"), "nks": data["nks"]})
    if "error" in evidence:
        raise ValueError(f"无法确认非展宽 STM 的占据与能隙。{evidence['error']}")
    ranks = evidence["ranks"]
    if len(ranks) != (2 if lsda else 1) or len(set(ranks)) != 1:
        raise ValueError(f"STM 对两个自旋使用同一占据带数，保存的各通道占据带数为 {ranks}")
    # Equal integer ranks plus the electron-count check give exactly
    # nint(nelec)/2 in both cases. QE requires nbnd > rank + 1.
    rank = ranks[0]
    if nbnd < rank + 2:
        raise ValueError(f"STM 每通道需至少两条空带，当前占据 {rank} 条，请将 nbnd 增至至少 {rank + 2}")
    midgap = check.vbm + check.cbm  # Mean of two Hartree energies, in Ry.
    check.check_bias(data, midgap, 1e-5)
    return f"QE 重建的带隙中心 {midgap*RY_EV:.9g} eV（各通道占据 {rank}/{nbnd} 条）"


def _geometry(prefix, outdir, source, bias):
    check = _StmBands(bias)
    data = saved_model(prefix, outdir, occupation_check=check)
    mode = _spin_mode(prefix, outdir, source, data)
    if mode == "noncolin":
        raise ValueError("QE 7.5 的 STM 不支持非共线计算")
    if data:
        if data.get("calculation") == "bands":
            raise ValueError("STM 需要积分网格，不能使用 bands 路径")
        if len(data["atoms"]) != data.get("nat") or not all(k in data for k in ("a1", "a2", "a3")):
            raise ValueError("目标 XML 缺少完整的最终晶胞或原子列表")
        reference = _stm_reference(data, check)
        print(f" 使用 {data['schema']} 的输出结构。", file=sys.stderr)
        return [data[k] for k in ("a1", "a2", "a3")], [r for _, r in data["atoms"]], data["alat"], reference
    if not source:
        raise ValueError("STM 需要目标 XML 或明确的固定结构 PW 输入")
    model = parse_namelists(Path(source).read_text())
    system = model.get("system", {})
    if model["control"].get("calculation", "scf").lower() not in ("scf", "nscf"):
        raise ValueError("缺少最终 XML 时 STM 只接受固定结构的 SCF/NSCF 输入")
    if model["control"].get("twochem") or total_moment(system) is not None:
        raise ValueError("STM 需要唯一的能量参考，不能使用多个化学势或分自旋费米能")
    cell, frac, _ = load_qe_snapshot(source)
    atoms = [tuple(dot(f, column) for column in zip(*cell)) for f in frac]
    alat = alat_angstrom(system, cell)
    print(f" 警告：尚无目标 XML，仅按 {source} 生成 STM 模板。PW 完成后请重新生成以核实几何、占据、空带及偏压窗覆盖。", file=sys.stderr)
    return cell, atoms, alat, "尚未核实的 STM 参考能及偏压窗（模板，PW 完成后请重新生成）"


def stm(prefix, outdir, source, direction, height, bias, sampling):
    if direction not in ("1", "2", "3", "-1", "-2", "-3"):
        raise ValueError("方向必须为 ±1、±2 或 ±3")
    axis = abs(int(direction))-1
    tip = _number(height, "针尖高度")
    ev = _number(bias, "样品偏压")
    bias_ry = ev / RY_EV
    if not bias_ry:
        raise ValueError("样品偏压不能为零")
    if len(sampling.split()) != 2:
        raise ValueError("请输入 nx ny 两个网格点数")
    nx, ny = (_integer(v, "扫描点数", 2) for v in sampling.split())
    if nx * ny > 2147483647:
        raise ValueError("扫描网格过大")
    cell, atoms, alat, reference = _geometry(prefix, outdir, source, bias_ry)

    # A plane normal to reciprocal axis i. QE requires orthogonal plot vectors.
    a, b, c = cell[(axis+1) % 3], cell[(axis+2) % 3], cell[axis]
    n = cross(a, b)
    area = math.hypot(*n)
    if min(area, alat) <= 0:
        raise ValueError("晶胞或 alat 无效")
    normal = tuple(x/area for x in n)
    period = dot(c, normal)
    if period <= 1e-9:
        raise ValueError("需要右手、非退化晶胞")
    projected = sorted(dot(r, normal) % period for r in atoms)
    gaps = sorted(((y-x, x, y) for x, y in zip(projected, projected[1:] + [projected[0]+period])),
                  reverse=True)
    width, left, right = gaps[0]
    if len(gaps) > 1 and abs(gaps[1][0] - width) < 1e-6:
        raise ValueError("最大层间空隙不唯一，无法识别表面")
    if not 0 < tip < width / 2:
        raise ValueError(f"针尖高度必须为正且小于最大层间空隙的一半（{width/2:.6g} Å）")
    z = left + tip if int(direction) > 0 else right - tip
    x0 = tuple(component * ((z % period)/period) for component in c)
    projection = dot(a, b) / dot(a, a)
    e2 = tuple(y - x * projection for x, y in zip(a, b))
    if min(math.hypot(*a), math.hypot(*e2)) / alat < 1e-3:
        raise ValueError("扫描向量过短，不符合 pp.x 的长度要求")
    describe = (f"法向 {direction}（倒格矢），按最大层间隙 {width:.6g} Å 估计表面，"
                f"针尖高 {tip:g} Å，样品偏压 {ev:+g} eV（相对{reference}），"
                f"正交扫描 {math.hypot(*a):.6g} × {math.hypot(*e2):.6g} Å，{nx} × {ny} 点")
    print(" " + describe + "。请核实该间隙确为真空。", file=sys.stderr)
    lines = [f"   nx = {nx}, ny = {ny}"]
    for name, vector in (("x0", x0), ("e1", a), ("e2", e2)):
        print(f" {name} (Å) = " + " ".join(f"{x:.8g}" for x in vector), file=sys.stderr)
        lines.append("   " + ", ".join(f"{name}({i}) = {x/alat:.16g}" for i, x in enumerate(vector, 1)))
    return (f"   sample_bias = {bias_ry:.17g}  ! Ry\n",
            "\n".join(lines) + "\n! " + describe + "\n")


def pp_input(prefix, outdir, source, name, *settings):
    numbers = {"chgden": 0, "elf": 8, "defden": 9, "esp": 11, "rdg": 19,
               "sign_lambda2_rho": 20, "dori": 123, "orb": 7, "stm": 5}
    stem = name
    extra = grid = ""
    if name == "spinden":
        mode = spin_density_mode(prefix, outdir, source, warn=True)
        if mode == "lsda":
            if settings:
                raise ValueError("共线自旋密度不使用非共线磁化分量")
            numbers[name] = 6
        else:
            if len(settings) != 1 or settings[0] not in ("0", "1", "2", "3"):
                raise ValueError("非共线自旋密度需要选择磁化模长或 x、y、z 分量")
            component = int(settings[0])
            numbers[name] = 13
            extra = f"   spin_component(1) = {component}\n"
            stem += "." + ("magnitude", "mx", "my", "mz")[component]
            print(f" 非共线磁化密度将输出到 {stem}.cube。", file=sys.stderr)
    elif name == "stm":
        extra, grid = stm(prefix, outdir, source, *settings)
    elif name == "orb":
        extra, grid = orbital(prefix, outdir, source, *settings)
    elif name in COLLINEAR_ONLY and name in unavailable_plots(prefix, outdir, source):
        raise ValueError(f"QE 7.5 不支持非共线计算的 {name}（plot_num={numbers[name]}）")
    filplot = ("pp11" if name == "esp" else stem) + ".dat"
    fileout = "stm.gnu" if name == "stm" else stem + ".cube"
    return f"""&INPUTPP
   prefix          = '{prefix}'
   outdir          = '{outdir}'
   filplot         = '{filplot}'
   plot_num        = {numbers[name]}
{extra} /
&PLOT
   nfile           = 1
   filepp(1)       = '{filplot}'
   weight(1)       = 1.0
   fileout         = '{fileout}'
   iflag           = {2 if name == "stm" else 3}
   output_format   = {7 if name == "stm" else 6}
{grid} /
"""
