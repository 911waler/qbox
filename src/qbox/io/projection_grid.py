"""QE 7.5 partialdos, partialdos_nc and partialdos_boxes share this mesh."""
import math
import sys

from .qe_units import RY_TO_EV
from .qe_values import nint, number
from .qe_xml import read_mesh


def starting_mesh(stack, node, data):
    """Read the grid dos.x and projwfc.x restore via qexsd_copy_kpoints."""
    if stack[-4:-1] == ["output", "band_structure", "starting_k_points"]:
        if stack[-1] == "monkhorst_pack":
            data["mesh"] = read_mesh(node)
        elif stack[-1] == "nk":
            # An explicit list supersedes any mesh in the original input.
            data.pop("mesh", None)
            data["explicit_k"] = True
    elif stack[-2:] == ["k_points_IBZ", "monkhorst_pack"]:
        data.setdefault("mesh", read_mesh(node))


def require_tetrahedron_mesh(data):
    # PP/src/dos.f90:129 and projwfc.f90:184 require valid nk1, nk2, nk3.
    mesh = data.get("mesh")
    if data.get("gamma_only") or data.get("explicit_k") or (mesh and min(mesh[:3]) <= 0):
        raise ValueError("QE 7.5 的四面体积分需要 K_POINTS automatic，请改用展宽或重算均匀网格")
    if not mesh:
        print(" 尚无可核实的自动 k 网格。四面体积分前请确认 PW 使用 K_POINTS automatic。", file=sys.stderr)


def integration_points(data):
    """Check the PW weights that projwfc uses, without renormalizing them."""
    if data.get("calculation") == "bands":
        raise ValueError("态密度需要积分网格，不能使用 bands 路径")
    points = data.get("points", [])
    if (not points or len(points) != data.get("nks") or not any(w > 0 for _, w in points)
            or any(w < 0 for _, w in points)):
        raise ValueError("目标 XML 缺少完整的 k 点或有效积分权重")
    # PW/src/setup.f90:652–673 doubles only scalar weights. QEXSD stores
    # a single copy of the k grid for the two LSDA spin channels.
    weight = math.fsum(w for _, w in points)
    expected = 1 if data.get("lsda") or data.get("noncolin") else 2
    if not math.isclose(weight, expected, abs_tol=1e-6):
        print(f" 警告：XML 的 k 点权重和为 {weight:.9g}，常规值为 {expected}。"
              "请核对投影态密度的绝对量级，未做归一化。", file=sys.stderr)
    return points


def band_extrema(stack, node, data):
    """Reduce the first/last band of each spin at each k, as projwfc does."""
    starting_mesh(stack, node, data)
    if stack[-4:] != ["output", "band_structure", "ks_energies", "eigenvalues"]:
        return
    widths = ("nbnd_up", "nbnd_dw") if data.get("lsda") else ("nbnd",)
    if data.get("lsda") and data.get("nbnd_up") != data.get("nbnd_dw"):
        raise ValueError("无法核实 QE 按共同 nbnd 读取的两个自旋通道，请检查 XML 带数")
    fields = (node.text or "").split()
    start = 0
    for key in widths:
        end = start + data.get(key, 0)
        if end <= start or end > len(fields):
            raise ValueError("XML 能带数与投影所需的自旋通道不符")
        # QEXSD stores Hartree. Both clipping and stepping are done in Ry.
        first, last = (2 * number(fields[i], "XML 能级") for i in (start, end - 1))
        data["band_min"] = min(first, data.get("band_min", math.inf))
        data["band_max"] = max(last, data.get("band_max", -math.inf))
        start = end
    if start != len(fields):
        raise ValueError("XML 本征值个数与能带数不符")
    data["spectra"] = data.get("spectra", 0) + 1


def broadening(width):
    """Return a positive Ry width and its eV equivalent."""
    ry = number(width, "degauss")
    ev = ry * RY_TO_EV
    if ry <= 0 or not math.isfinite(ev):
        raise ValueError("投影的有效 degauss 必须是有限正数（Ry）")
    return ry, ev


def _effective_width(settings, data, kind, step):
    """Follow projwfc.f90:162–211, including inherited and fallback widths."""
    width = number(settings.get("degauss", 0), "degauss")
    occupations = data.get("occupations_kind", "")
    optimized = occupations in ("tetrahedra_opt", "tetrahedra-opt")
    if width:
        order = settings.get("ngauss", 0)
        if type(order) is not int or not (order in (-99, -1) or 0 <= order <= 10):
            raise ValueError("QE 7.5 w0gauss 需要整数 ngauss = -99、-1 或 0–10")
        # partialdos.f90:84 tests (ltetra AND type==1) OR type==2.
        # Explicit broadening skips opt_tetra_init but leaves type==2.
        if kind == "pdos" and not data.get("noncolin") and optimized:
            raise ValueError("QE 7.5 标量或共线 tetrahedra_opt 与显式 PDOS 展宽组合会进入未初始化的四面体分支。"
                             "请移除投影 degauss 沿用四面体法，或改用其他 NSCF 积分方式")
        origin = f"{kind}.in，ngauss={order}"
    elif occupations.startswith("tetrahedra"):
        if kind == "ldos":
            raise ValueError("四面体 NSCF 使分箱 LDOS 的有效展宽为零。请在 ldos.in 显式设置正 degauss（Ry），避免除零")
        require_tetrahedron_mesh(data)
        method = "优化" if optimized else "线性"
        print(f" PDOS 采用{method}四面体法（XML {occupations}），能窗不外扩。", file=sys.stderr)
        return 0.0
    elif occupations == "smearing":
        width = 2 * number(data.get("degauss_ha"), "XML smearing degauss")
        origin = f"继承 PW XML，{data.get('smearing', 'smearing')}"
    elif occupations in ("fixed", "from_input"):
        width = step
        origin = "QE 默认值，按 DeltaE 作高斯展宽"
    else:
        raise ValueError("无法确认投影展宽，请核对 XML 的 occupations_kind 或显式设置正 degauss（Ry）")
    ry, ev = broadening(width)
    print(f" {kind.upper()} 有效展宽 {ry:.8g} Ry（{ev:.8g} eV，{origin}）。带隙附近可能出现拖尾。", file=sys.stderr)
    return ry


def requested_grid(emin, emax, deltae):
    """Check the user-supplied bounds and step, returning QE's Ry values."""
    lower, upper, step = (number(x, name) / RY_TO_EV for x, name in
                          ((emin, "Emin"), (emax, "Emax"), (deltae, "DeltaE")))
    if lower >= upper or step <= 0:
        raise ValueError("投影需要 Emin < Emax 且 DeltaE 为正，请核对自动和手动设置")
    return lower, upper, step


def check_grid(settings, data, kind, *, sum_pdos=False):
    """Predict the actual printed interval without allocating an energy grid."""
    lower, upper, step = requested_grid(settings.get("emin", -1e6), settings.get("emax", 1e6),
                                        settings.get("deltae", 0.01))
    if not data:
        print(" 尚无目标 XML，无法预判投影裁剪范围和点数。请在 PW 完成后复核，"
              "QE 的 F8.3 能量列可打印 −999.999 至 9999.999 eV。", file=sys.stderr)
        return
    if kind == "pdos":
        integration_points(data)  # LDOS also needs them earlier, for its box symmetry check.
    if not data.get("spectra") or data["spectra"] != data.get("nks"):
        raise ValueError("目标 XML 的逐 k 点能级不完整，无法确认投影能量网格")
    sigma = _effective_width(settings, data, kind, step)
    first, last = data["band_min"], data["band_max"]
    lo, hi = max(lower, first - 3 * sigma), min(upper, last + 3 * sigma)
    window = f"{kind.upper()} 裁剪后能窗 [{lo*RY_TO_EV:.10g}, {hi*RY_TO_EV:.10g}] eV"
    if lo > hi:
        raise ValueError(f"{window} 为空，请调整 Emin、Emax 或核对目标 PW 作业")
    # QE uses NINT for positive arguments, with 0:ne inclusive. Even an
    # integral number of steps therefore produces one extra printed point.
    count = (hi - lo) / step + 0.500001
    span = max(abs(first - lo), abs(last - lo))
    if (count >= 2147483646.5 or
            (sigma and span / step + 0.5 + (5 * sigma / step + 1) >= 2147483648)):
        raise ValueError(f"{window} 的网格索引超出 QE 整数范围，请增大 DeltaE 或缩小展宽")
    ne = nint(count)
    start, end = (f"{(lo + i*step)*RY_TO_EV:.3f}" for i in (0, ne))
    summary = f"{window}，预计写出 {ne + 1} 点，首末点为 {start} 和 {end} eV"
    if max(len(start), len(end)) > 8:
        raise ValueError(f"{summary}。超出 F8.3 可打印范围 −999.999 至 9999.999 eV，请收窄能窗或检查步长")
    # PP/src/sumpdos.f90:293 rewrites the already rounded energy as F7.3.
    # Standalone projwfc users can still use raw F8.3 spectra outside it.
    if kind == "pdos" and max(len(start), len(end)) > 7:
        reason = f"{summary}。超过 sumpdos.x 的 F7.3 能量范围 −99.999 至 999.999 eV"
        if sum_pdos:
            raise ValueError(reason + "，请调整能窗或步长以完成汇总")
        print(" 警告：" + reason + "，如需汇总请调整能窗或步长。", file=sys.stderr)
    # There must be at least one printable millielectronvolt per interval.
    if round(float(end)*1000) - round(float(start)*1000) < ne:
        raise ValueError(f"{summary}。F8.3 将产生重复能量，请将 DeltaE 调至至少 0.001 eV")
    print(f" {summary}（F8.3 可打印 −999.999 至 9999.999 eV，分辨率 0.001 eV）。", file=sys.stderr)
    if step <= .001 / RY_TO_EV:
        print(" 警告：DeltaE 不大于输出分辨率，半刻度附近可能舍入到同一能量，请核对输出或增大步长。", file=sys.stderr)
    if hi - lo < step:
        print(" 警告：裁剪后能窗不足一个步长，末点在窗外，请核实所需能量分辨率。", file=sys.stderr)
