"""Check that each QE box has the same contributions over a reduced k star."""
import math
import sys

from .lattice_math import crystal_kpoint, dot, mesh_index
from .pp_inputs import saved_model
from .projection_grid import band_extrema, integration_points


def _sampling_field(stack, node, data):
    band_extrema(stack, node, data)
    value = (node.text or "").strip()
    if stack[-3:] == ["output", "basis_set", "fft_grid"]:
        data["grid"] = tuple(int(node.get(key, 0)) for key in ("nr1", "nr2", "nr3"))
    elif stack[-2:] == ["symmetry_flags", "noinv"]:
        data["noinv"] = value.lower() in ("true", "t", "1")
    elif stack[-2:] == ["symmetries", "nsym"]:
        data["nsym"] = int(value)
    elif stack[-2:] == ["symmetry", "info"]:
        data["reverses"] = node.get("time_reversal", "").lower() in ("true", "t", "1")
    elif stack[-2:] == ["symmetry", "rotation"]:
        # qes_write_matrix writes the columns of s. These rows act on
        # direct fractional coordinates, and their transpose acts on k.
        values = tuple(map(float, value.split()))
        data["rotation"] = tuple(values[i:i+3] for i in range(0, len(values), 3))
    elif stack[-2:] == ["symmetry", "fractional_translation"]:
        # QE writes ft only for the crystal operations, not the other
        # rotations of the Bravais lattice (qexsd_init_symmetries).
        data.setdefault("operations", []).append(
            (data.pop("rotation"), tuple(map(float, value.split())), data.pop("reverses", False)))


def _keeps_boxes(rotation, translation, grid, boxes):
    """Test restricted FFT intervals in zero-based coordinates, r' = sᵀr − ft."""
    for axis, (row, shift, size) in enumerate(zip(rotation, translation, grid)):
        # use_all_frac can retain an operation that does not map the
        # discrete FFT grid onto itself, even on an unrestricted axis.
        displacement = round(shift * size)
        if abs(shift * size - displacement) > 1e-6 or any((s * size) % n for s, n in zip(row, grid)):
            return False
        intervals = {box[axis] for box in boxes} - {(1, size)}
        if not intervals:
            continue
        if abs(row[axis]) != 1 or sum(map(abs, row)) != 1:
            return False
        # A reflection preserves a closed interval if it swaps its endpoints.
        for lo, hi in intervals:
            if (displacement + (lo + hi - 2 if row[axis] < 0 else 0)) % size:
                return False
    return True


def _covers_mesh(points, mesh, rotations, reverse):
    """Recover the MP mesh using only box-preserving symmetry partners."""
    total = math.prod(mesh[:3])
    weight_sum = math.fsum(weight for _, weight in points)
    covered = set()
    for point, weight in points:
        star = {mesh_index(point, mesh)}
        if None in star:
            return False
        for rotation in rotations:
            partner = tuple(dot(row, point) for row in rotation)
            index = mesh_index(partner, mesh)
            if index is not None:
                star.add(index)
        if reverse:
            star |= {tuple((-i - shift) % n for i, n, shift in zip(key, mesh, mesh[3:])) for key in star}
        if not covered.isdisjoint(star) or not math.isclose(weight * total / weight_sum, len(star), abs_tol=1e-6):
            return False
        covered.update(star)
    return len(covered) == total


def _explicit_mesh(points):
    """Recognize a full uniform explicit grid, including half-step shifts."""
    axes = [{round(point[i] % 1, 9) % 1 for point, _ in points} for i in range(3)]
    dims = tuple(map(len, axes))
    shifts = tuple(round(2 * n * min(axis)) for n, axis in zip(dims, axes))
    if math.prod(dims) == len(points) and max(shifts) <= 1:
        return dims + shifts
    return None


def _box_rotations(model, grid, boxes):
    for matrix, shift, reverses in model.get("operations", []):
        if len(matrix) != 3 or len(shift) != 3 or any(len(row) != 3 for row in matrix):
            raise ValueError("XML 中的晶体对称操作不完整")
        if (reverses and model.get("lsda")) or not _keeps_boxes(matrix, shift, grid, boxes):
            continue
        yield tuple(tuple(-x if reverses else x for x in row) for row in zip(*matrix))


def check_sampling(prefix, directory, grid, boxes, *, template=False):
    model = saved_model(prefix, directory, sampling_reader=_sampling_field)
    if model.get("uspp") or model.get("paw"):
        print(" 目标 XML 使用 USPP/PAW。QE 7.5 分箱 LDOS 不含增广项，全空间分箱和也可能与总 DOS 不同。", file=sys.stderr)
    elif "uspp" not in model or "paw" not in model:
        print(" 若使用 USPP/PAW，分箱 LDOS 不含增广项，全空间分箱和也可能与总 DOS 不同。", file=sys.stderr)
    if not model:
        if template:
            print(" 警告：尚无目标 XML，仅生成模板。投影前请核实完整 k 网格、分箱对称性及 FFT 尺寸。", file=sys.stderr)
            return model
        raise ValueError("无法读取目标 XML，不能核实 LDOS 分箱及 k 网格")
    if model.get("grid") != grid:
        raise ValueError(f"参考日志的 FFT 网格 {grid} 与目标 XML 的 {model.get('grid')} 不一致")
    points = integration_points(model)
    if len(boxes) == 1:
        return model  # The entire FFT grid, invariant under every operation.
    if model.get("alat", 0) <= 0:
        raise ValueError("无法按 XML 的 alat 核实 LDOS k 网格")
    cell = [model[key] for key in ("a1", "a2", "a3")]
    points = [(crystal_kpoint(k, cell, model["alat"]), w) for k, w in points if w > 0]
    mesh = model.get("mesh") or _explicit_mesh(points)
    if mesh and (min(mesh[:3]) < 1 or not set(mesh[3:]) <= {0, 1}):
        raise ValueError("XML 的 Monkhorst-Pack 网格维数或偏移无效")
    if mesh and len(points) == math.prod(mesh[:3]) and _covers_mesh(points, mesh, (), False):
        return model
    rotations = list(_box_rotations(model, grid, boxes))
    # C1 is also safe with respect to *spatial* exchanges of boxes. Only
    # admit this exception for an explicit mesh, never a failed MP check.
    if "mesh" not in model and rotations and len(rotations) == model.get("nsym"):
        print(" 显式加权 k 点的全部晶体对称操作保持各箱不变。请另行确认积分网格和权重。", file=sys.stderr)
        return model
    if mesh:
        # PW/src/setup.f90 uses k <-> -k separately from spatial rotations.
        # qexsd_copy_magnetization defaults an absent do_magnetization to false.
        reverse = not model.get("noinv") and not (model.get("noncolin") and model.get("do_magnetization"))
        if _covers_mesh(points, mesh, rotations, reverse):
            return model
    raise ValueError("无法用保持各箱不变的对称操作和实际权重还原完整 k 网格。"
                     "QE 7.5 的分箱 LDOS 不按 lsym 补齐交换不同箱的贡献。"
                     "请使用完整等权网格（automatic 时设 nosym=.true.、noinv=.true.）重新计算，或选择全空间单箱")
