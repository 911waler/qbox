"""PW k point cards and band paths, in Cartesian units of 2π/alat."""
from dataclasses import dataclass
import math
import re
import sys

from .lattice_math import dot, dual_basis
from .qe_values import nint, number


def k_card(text):
    """Locate just the K_POINTS rows, preserving labels and trailing QE cards."""
    lines = text.splitlines(keepends=True)
    headers = [i for i, line in enumerate(lines) if re.match(r"^\s*K_POINTS\b", line, re.I)]
    if len(headers) != 1:
        raise ValueError("输入必须包含一个 K_POINTS 卡片")
    start, = headers
    unit = lines[start].partition("!")[0].strip()[8:].strip(" {}()\t").lower()
    rows = []
    needed = {"automatic": 1, "gamma": 0}.get(unit)
    end = start + 1
    while len(rows) != needed:
        if end == len(lines):
            raise ValueError("K_POINTS 卡片不完整")
        data, _, label = lines[end].partition("!")
        end += 1
        if not data.strip():
            continue
        if needed is None:
            needed = 1 + int(data.strip())
            if needed < 2:
                raise ValueError("K_POINTS 数量无效")
        rows.append((data.split(), label.strip()))
    return "".join(lines[:start]), "".join(lines[start:end]), "".join(lines[end:]), unit, rows


def path_vertices(text, *, explain_one=False):
    """Return expanded path indices, high-symmetry labels and breaks."""
    return _vertices(*k_card(text)[3:], explain_one=explain_one)


def _vertices(unit, rows, *, explain_one=False):
    if unit not in ("crystal_b", "tpiba_b") or len(rows) < 3:
        raise ValueError("能带路径需要 K_POINTS crystal_b 或 tpiba_b，至少两个顶点")
    vertices, breaks, index = [], [], 0
    for fields, label in rows[1:]:
        if len(fields) != 4:
            raise ValueError("能带路径每行需要三个坐标和一个插值点数")
        for value in fields[:3]:
            number(value, "路径顶点")
        steps = nint(number(fields[3], "路径插值点数"))
        if steps < 0:
            raise ValueError("路径插值点数不能为负")
        vertices.append((index, label.split()[0] if label else ""))
        # QE generate_k_along_lines: one is a real step, zero is a break.
        if explain_one and steps == 1 and len(vertices) < len(rows) - 1:
            print(" 提示：按 QE 规则将中间插值数 1 解释为连续一步。"
                  "若旧模板用 1 表示跳段，请检查原路径并在新模板中用 0 明确断点。", file=sys.stderr)
            explain_one = False
        if steps == 0 and len(vertices) < len(rows) - 1:
            breaks.append(index)
        index += max(1, steps)
    return vertices, breaks


def automatic_grid(unit, rows):
    if unit != "automatic" or len(rows[0][0]) != 6:
        raise ValueError("需要 K_POINTS automatic 及六个有效网格参数")
    grid = [int(x) for x in rows[0][0]]
    if min(grid[:3]) < 1 or any(s not in (0, 1) for s in grid[3:]):
        raise ValueError("无效的均匀 K 点网格")
    return grid


def mesh_size(text):
    return math.prod(automatic_grid(*k_card(text)[3:])[:3])


@dataclass
class LinePath:
    points: list
    x: list
    vertices: list
    breaks: list
    alat: float

    def ticks(self):
        return path_ticks(self.x, self.vertices)

    def slices(self):
        return path_slices(len(self.x), self.breaks)


def path_ticks(x, vertices):
    """Distinct labels at a discontinuity share a tick, in traversal order."""
    labels, coords = [], []
    for n, (i, label) in enumerate(vertices, 1):
        label = label or f"K{n}"
        if coords and x[i] == coords[-1]:
            if label != labels[-1].split("|")[-1]:
                labels[-1] += "|" + label
        else:
            labels.append(label)
            coords.append(x[i])
    return labels, coords


def path_slices(count, breaks):
    start = 0
    for end in breaks:
        yield slice(start, end + 1)
        start = end + 1
    yield slice(start, count)


def line_path(source, count):
    """Expand exactly the requested steps. bands.x guesses jumps from step ratios."""
    from .kpath import load_qe_snapshot
    from .qe_lattice import alat_angstrom
    from .wannier_inputs import parse_namelists

    text = source.read_text()
    unit, rows = k_card(text)[3:]
    if unit not in ("tpiba_b", "crystal_b"):
        return None
    vertices, breaks = _vertices(unit, rows)
    if vertices[-1][0] + 1 != count:
        raise ValueError(f"{source} 展开的 k 点数与能带数据不符")
    cell = load_qe_snapshot(source)[0]
    alat = alat_angstrom(parse_namelists(text)["system"], cell)
    corners = [tuple(number(v, "路径顶点") for v in row[:3]) for row, _ in rows[1:]]
    if unit == "crystal_b":
        axes = tuple(zip(*dual_basis(cell, scale=alat)))
        corners = [tuple(dot(k, axis) for axis in axes) for k in corners]
    x, points = [0.0], [corners[0]]
    for n, ((i, _), (j, _)) in enumerate(zip(vertices, vertices[1:])):
        a, b = corners[n:n+2]
        length = 0.0 if i in breaks else math.dist(a, b)
        for step in range(1, j-i+1):
            t = step / (j-i)
            points.append(tuple(u + t*(v-u) for u, v in zip(a, b)))
            x.append(x[i] + t*length)
    if not math.isfinite(x[-1]) or x[-1] <= 0:
        raise ValueError("K 路径没有可绘制的连续区段")
    return LinePath(points, x, vertices, breaks, alat)


def read_blocks(path, *, common=True):
    """Read QE 2F10.4 or whitespace-separated bands without skipping bad rows."""
    blocks, current = [], []
    with path.open() as stream:
        for n, raw in enumerate(stream, 1):
            line = raw.rstrip("\r\n")
            if not line.strip():
                if current:
                    blocks.append(current)
                    current = []
                continue
            if line.lstrip().startswith("#"):
                continue
            fields = line.split()
            if len(fields) == 1 and len(line) == 20:
                fields = line[:10], line[10:]
            if len(fields) != 2:
                raise ValueError(f"{path} 第 {n} 行需要 k 距离和能量两列")
            x, energy = map(float, fields)
            if not math.isfinite(x) or not math.isfinite(energy) or (current and x < current[-1][0]):
                raise ValueError(f"{path} 第 {n} 行不是有限、非递减路径上的能带记录")
            current.append((x, energy))
    if current:
        blocks.append(current)
    if common:
        if not blocks:
            raise ValueError(f"{path} 中没有能带数据")
        grid = [x for x, _ in blocks[0]]
        if any([x for x, _ in block] != grid for block in blocks[1:]):
            raise ValueError("各条能带的 k 点路径不一致或记录不完整。")
    return blocks
