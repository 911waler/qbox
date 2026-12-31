"""Reconcile generated projwfc settings with the current NSCF job.

QE ignores the qbox-window and qbox-boxes comments. They identify only values
that can be regenerated. A manual edit to an energy bound makes it absolute.
"""
from io import StringIO
import math
from pathlib import Path
import re
import sys

from .ldos_identity import control_identity, relative_outdir, save_locations
from .ldos_reference import dense_grid
from .ldos_sampling import check_sampling
from .pp_inputs import saved_model
from .projection_grid import (band_extrema, broadening, check_grid, integration_points,
                              requested_grid, require_tetrahedron_mesh, starting_mesh)
from .qe_arrays import MAX_BOXES
from .qe_values import number
from .qe_energy import last_level, reference, usable_logs
from .wannier_inputs import parse_namelists, rewrite_namelists

_WINDOW = re.compile(r"^! qbox-window (emin|emax) (\S+) (\S+)$", re.M)
_BOXES = re.compile(r"^! qbox-boxes ([xyz]) (\d+) (auto|fixed|full) (\d+) (\d+) (\d+)\n"
                    r".*?^! qbox-end-boxes$", re.M | re.S)
DEFAULT_LDOS_RY = 0.003
_TEMPLATE = "! Template only. Confirm k mesh, box symmetries and FFT dimensions before projection."


def _flag(settings, key, default=False):
    value = str(settings.get(key, default)).lower()
    if value not in ("true", "t", "false", "f"):
        raise ValueError(f"无法确认 projwfc 的逻辑参数 {key}")
    return value in ("true", "t")


def require_ks_energies(settings):
    """Reject GWA replacements in workflows tied to the PW spectrum."""
    # projwfc.f90:140,252–284 may overwrite only et(:,1) from bands.dat.
    if _flag(settings, "lgww"):
        raise ValueError("该流程仅支持 PW 的 KS 能级。请关闭 lgww，QE 7.5 可能只用 bands.dat 替换第一组能级")


def _check_projection_mode(settings, kind, data):
    require_ks_energies(settings)
    if _flag(settings, "kresolveddos"):
        raise ValueError(f"自动汇总 {kind.upper()} 需要 kresolveddos=.false.，逐 k 点等权输出不能直接合并")
    if _flag(settings, "lforcet"):
        raise ValueError("lforcet 模式不输出自动汇总所需的投影态密度，请关闭 lforcet")
    # QE 7.5 PP/src/projwfc.f90:145–158 checks these after read_file_new.
    pawproj = _flag(settings, "pawproj")
    if pawproj and (data.get("paw") is False or data.get("noncolin")):
        raise ValueError("QE 7.5 的 pawproj 要求 PAW 赝势且不能使用非共线自旋")
    if _flag(settings, "diag_basis") and (pawproj or data.get("noncolin") or data.get("gamma_only")):
        raise ValueError("QE 7.5 的 diag_basis 与 pawproj、非共线自旋或 Gamma-only 计算不兼容")
    if kind == "pdos":
        if _flag(settings, "tdosinboxes") or not _flag(settings, "lsym", True):
            raise ValueError("自动汇总 PDOS 需要 tdosinboxes=.false. 和 lsym=.true.")
    elif kind == "ldos":
        if pawproj:
            raise ValueError("QE 7.5 不支持同时开启 pawproj 和 tdosinboxes")
    else:
        raise ValueError(f"未知投影类型 {kind}")


def det_choices(n):
    """Offer the three smallest exact widths >= 3, keeping tiny grids usable."""
    if n < 1:
        raise ValueError("FFT 网格点数必须为正整数")
    # Search column counts, bounded even for very long FFT axes.
    upper = min(MAX_BOXES, n // 3 if n >= 3 else n)
    return [n // count for count in range(upper, 0, -1) if n % count == 0][:3]


def check_box_count(count):
    if type(count) is not int or not 1 <= count <= MAX_BOXES:
        raise ValueError(f"QE 7.5 要求 n_proj_boxes 为 1–{MAX_BOXES} 的整数，当前为 {count}，请用 qbox --task pdos-input 重新分箱")


def _check_grid_volume(grid):
    # projwfc_box.f90:256 evaluates the integer product before dividing.
    if math.prod(grid) > 2147483647:
        raise ValueError(f"FFT 网格 {grid} 的体积超出 QE 7.5 默认整数范围，分箱投影归一化可能溢出")


def box_block(axis, det, grid, mode, *, target=(), settings=None):
    direction = "xyz".index(axis)
    if min(grid) < 1 or det < 1 or grid[direction] % det:
        raise ValueError(f"det={det} 无法整分 {axis} 向 FFT 网格 {grid[direction]}，请用 qbox --task pdos-input 重新分箱")
    _check_grid_volume(grid)
    count = grid[direction] // det
    check_box_count(count)
    boxes = [[(i*det+1, (i+1)*det) if dim == direction else (1, size)
              for dim, size in enumerate(grid)] for i in range(count)]
    lines = []
    if target:
        model = check_sampling(*target, grid, boxes, template=True)
        if not model:
            lines.append(_TEMPLATE)
        if settings:
            check_grid(settings, model, "ldos")
    lines.append(f"! qbox-boxes {axis} {det} {mode} {' '.join(map(str, grid))}")
    for i, box in enumerate(boxes, 1):
        lines.append("   " + " ".join(f"irmin({d},{i}) = {lo}, irmax({d},{i}) = {hi},"
                                      for d, (lo, hi) in enumerate(box, 1)))
    lines.append("! qbox-end-boxes")
    return "\n".join(lines)


def validate_boxes(settings, grid):
    """Require an exact, nonoverlapping cover, including for untagged inputs."""
    count = settings.get("n_proj_boxes")
    if not _flag(settings, "tdosinboxes"):
        raise ValueError("LDOS 需要 tdosinboxes=.true.")
    _check_grid_volume(grid)
    check_box_count(count)
    keys = {key for key in settings if key.startswith(("irmin", "irmax"))}
    if len(keys) != 6 * count:
        raise ValueError("LDOS 分箱坐标不完整，请核对 n_proj_boxes、irmin 和 irmax")
    boxes, volume = [], 0
    for i in range(1, count + 1):
        box, size = [], 1
        for dim, n in enumerate(grid, 1):
            lo, hi = (settings.get(f"ir{end}({dim},{i})") for end in ("min", "max"))
            if type(lo) is not int or type(hi) is not int or not 1 <= lo <= hi <= n:
                raise ValueError(f"LDOS 第 {i} 箱在方向 {dim} 超出 FFT 网格 {grid} 或索引无效")
            box.append((lo, hi))
            size *= hi - lo + 1
        if any(all(a <= d and c <= b for (a, b), (c, d) in zip(box, old)) for old in boxes):
            raise ValueError(f"LDOS 第 {i} 箱与前面的分箱重叠")
        volume += size
        boxes.append(box)
    if volume != math.prod(grid):
        raise ValueError(f"LDOS 分箱没有覆盖当前 FFT 网格 {grid}，请用 qbox --task pdos-input 重新分箱")
    return boxes


def _refresh_boxes(text, settings, grid, updates):
    if not grid:
        raise ValueError("无法从本轮 nscf.out 确认密度 FFT 网格")
    block = _BOXES.search(text)
    if block:
        axis, det, mode, *dimensions = block.groups()
        old_grid, det = tuple(map(int, dimensions)), int(det)
        direction = "xyz".index(axis)
        # Do not replace a hand-edited block, including additional settings.
        if (grid != old_grid and det and old_grid[direction] // det == settings.get("n_proj_boxes")
                and block[0] == box_block(axis, det, old_grid, mode)):
            n = grid[direction]
            if mode == "auto":
                det = det_choices(n)[0]
            elif mode == "full":
                det = n
            text = text[:block.start()] + box_block(axis, det, grid, mode) + text[block.end():]
            updates["n_proj_boxes"] = n // det
    return text


def _bound(level, offset, kind):
    bound = level + offset
    if not math.isfinite(bound):
        raise ValueError("投影能量窗超出数值范围")
    return format(bound, ".8f" if kind == "ldos" else ".3f")


def _refresh_window(text, settings, level, kind, updates, overrides, older_input, level_error=None):
    markers = {m[1]: m for m in _WINDOW.finditer(text)}
    for key, override in zip(("deltae", "degauss"), overrides[2:]):
        if override:
            value = number(override, key)
            if value <= 0:
                raise ValueError(f"批处理 QE_PDOS_{key.upper()} 必须为正")
            updates[key] = value
    for key, override in zip(("emin", "emax"), overrides):
        marker = markers.get(key)
        if override:
            updates[key] = number(override)
            label = f"! qbox-window {key} {updates[key]} fixed"
        elif not marker and older_input and key in settings:
            # The check action now invalidates an unreviewed legacy window.
            # Rendering is gated by qe_review_old_projection_input, which
            # requires a decision before retaining unmarked absolute bounds.
            label = f"! qbox-window {key} {number(settings[key])} fixed"
        elif not marker or marker[3] == "fixed":
            continue
        elif settings.get(key) != number(marker[2]):
            label = f"! qbox-window {key} {settings.get(key, 'unset')} fixed"
        else:
            offset = number(marker[3])
            if level is None:
                if level_error:
                    raise ValueError(f"不能自动更新能量窗，请填写绝对范围。{level_error}")
                if kind == "ldos":
                    raise ValueError("无法从本轮 nscf.out 读取 LDOS 参考能")
                print(" 警告：未读取到参考能，PDOS 自动范围回退为 -20 到 20 eV。", file=sys.stderr)
                bound = "-20" if key == "emin" else "20"
            else:
                bound = _bound(level, offset, kind)
            updates[key] = number(bound)
            label = f"! qbox-window {key} {bound} {marker[3]}"
        if marker:
            text = text.replace(marker[0], label, 1)
        else:
            text = text.rstrip() + "\n" + label + "\n"
    return text


def _older_than_nscf(path, source):
    return (source.parent / "nscf.out").stat().st_mtime_ns > path.stat().st_mtime_ns


def review_input(path, source, nscf_status, overrides):
    """Decide before writing whether to keep, regenerate or ask about a legacy window."""
    if not path.is_file():
        return "new"
    text = path.read_text()
    settings = parse_namelists(text)["projwfc"]
    prefix = parse_namelists(source.read_text())["control"].get("prefix", "pwscf")
    if settings.get("prefix", "pwscf") != prefix:
        print(f" {path} 与 {source} 的 prefix 不同，将重新生成并备份原输入。", file=sys.stderr)
        return "new"
    managed = {m[1] for m in _WINDOW.finditer(text)}
    unknown = any(key in settings and not value and key not in managed
                  for key, value in zip(("emin", "emax"), overrides or ("", "")))
    if unknown and (nscf_status == "success" or _older_than_nscf(path, source)):
        print(f" {path} 的能量窗未记录来源，当前范围为 {settings.get('emin', '默认')} 到 {settings.get('emax', '默认')} eV。", file=sys.stderr)
        return "review"
    return "keep"


def refresh(path, nscf_input, kind, overrides=("", ""), *, candidate=None):
    """PDOS runs in the project root, LDOS in the projection input directory."""
    path, source = Path(path), Path(nscf_input)
    text = path.read_text() if candidate is None else candidate
    settings = parse_namelists(text)["projwfc"]
    control = parse_namelists(source.read_text())["control"]
    root = source.parent.resolve()
    prefix, directory = control_identity(control, root)
    if settings.get("prefix", "pwscf") != prefix:
        raise ValueError(f"{path} 与 {source} 的 prefix 不一致")
    _, log = next(usable_logs([root / "nscf.out"], prefix), (None, ""))
    if not log:
        raise ValueError("无法确认本轮 nscf.out 的来源或计算未完成")
    locations = save_locations(StringIO(log), root)
    if locations and locations != {(prefix, directory)}:
        raise ValueError("NSCF 输入与日志的 .save 目录不一致")
    run_dir = path.parent.resolve() if kind == "ldos" else root
    updates = {"outdir": relative_outdir(directory, run_dir, prefix=prefix), "prefix": prefix}
    # A contradictory current NSCF level invalidates the SCF fallback.
    level_error = None
    try:
        level, _ = last_level(log, strict=True)
    except ValueError as exc:
        level_error, level = str(exc), None
    else:
        if level is None and kind == "pdos":
            level = reference([root / "scf.out"], prefix)[0]
    if level is not None:
        level = number(level)
    if kind == "ldos":
        updates["filpdos"] = f"{prefix}.pdos"
        grid = dense_grid(log)
        text = _refresh_boxes(text, settings, grid, updates)
    else:
        updates["filpdos"] = "PDOS/pdos.dat"
    older_input = candidate is None and _older_than_nscf(path, source)
    text = _refresh_window(text, settings, level, kind, updates, overrides, older_input, level_error)
    result = rewrite_namelists(text, {"projwfc": updates})
    final = parse_namelists(result)["projwfc"]
    if kind == "ldos":
        boxes = validate_boxes(final, grid)
        data = check_sampling(prefix, directory, grid, boxes)
        result = result.replace(_TEMPLATE + "\n", "")
    else:
        data = saved_model(prefix, directory, sampling_reader=band_extrema)
        if not data:
            raise ValueError("缺少本轮 NSCF 的 XML，无法确认 PDOS 投影范围")
    _check_projection_mode(final, kind, data)
    check_grid(final, data, kind, sum_pdos=kind == "pdos")
    return result


def batch_pw(wfc, rho, threshold, width, source=None):
    """Preflight overrides before pwin, then apply only to generated templates."""
    if not 0 < number(wfc, "ecutwfc") < number(rho, "ecutrho") or number(threshold, "conv_thr") <= 0:
        raise ValueError("批处理需要 0 < ecutwfc < ecutrho 且 conv_thr > 0")
    broadening(width)
    if source is None:
        return ""
    from .nscf import edit

    # Keep validated Fortran literals such as conv_thr=1.D-9 verbatim.
    system = dict(ecutwfc=wfc.strip(), ecutrho=rho.strip(), nspin=1,
                  occupations="'smearing'", smearing="'marzari-vanderbilt'",
                  degauss=width.strip(), starting_magnetization=None, tot_magnetization=None)
    updates = {"system": system, "electrons": {"conv_thr": threshold.strip()}}
    return edit(Path(source).read_text(), updates, format_value=str)


def main(action, *args):
    if action == "dos-window":
        prefix, selected = args
        level = number(selected) if selected else reference(("nscf.out", "scf.out"), prefix)[0]
        if level is None:
            print(" 警告：未读取到参考能，默认能量范围为 -20 到 20 eV。", file=sys.stderr)
            print("-20 20")
        else:
            if not selected:
                print(f" 已读取参考能 {level:g} eV，默认范围为上下 10 eV。", file=sys.stderr)
            print(_bound(level, -10, "pdos"), _bound(level, 10, "pdos"))
        return 0
    if action == "pdos-values":
        emin, emax, deltae, degauss = args
        requested_grid(emin, emax, deltae)
        if degauss:
            broadening(degauss)
        return 0
    if action == "batch-pw":
        sys.stdout.write(batch_pw(*args))
        return 0
    if action == "ldos-window":
        center, width = map(number, args)
        lower, upper = (_bound(center, w, "ldos") for w in (-width, width))
        if float(lower) >= float(upper):
            raise ValueError("LDOS 窗口宽度太小或无效，写入后 Emin 必须小于 Emax。请用 6 调整。")
        print(lower, upper)
        return 0
    if action == "broadening":
        ry, ev = broadening(args[0] if args else DEFAULT_LDOS_RY)
        print(ry, f"{ev:.6g}")
        return 0
    if action == "choices":
        print(*det_choices(int(args[0])))
        return 0
    if action == "boxes":
        axis, x, y, z, det, mode, *target = args
        grid = tuple(map(int, (x, y, z)))
        settings = dict(zip(("emin", "emax", "deltae", "degauss"), target[2:]))
        print(box_block(axis, int(det), grid, mode, target=target[:2], settings=settings))
        return 0
    if action == "dos-grid":
        prefix, directory, mode = args
        model = saved_model(prefix, directory, sampling_reader=starting_mesh)
        if model:
            integration_points(model)
        if mode == "tetrahedra":
            require_tetrahedron_mesh(model)
        return 0
    if action == "pdos-grid":
        prefix, directory, emin, emax, deltae, degauss = args
        model = saved_model(prefix, directory, sampling_reader=band_extrema)
        check_grid(dict(emin=emin, emax=emax, deltae=deltae, degauss=degauss), model, "pdos")
        return 0
    path, source, kind, *overrides = args
    if action == "review":
        nscf_status, *overrides = overrides
        print(review_input(Path(path), Path(source), nscf_status, overrides))
        return 0
    candidate = sys.stdin.read() if action == "generate" else None
    result = refresh(path, source, kind, overrides or ("", ""), candidate=candidate)
    if action == "check":
        return int(Path(path).read_text() != result)
    if action not in ("render", "generate"):
        raise ValueError(action)
    sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        sys.exit(f"投影输入检查失败：{exc}")
