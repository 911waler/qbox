"""Local edits to a staged PW input. Preserve unrelated settings and cards."""
import math
from pathlib import Path
import re
import sys

from .band_path import k_card, mesh_size
from .kmesh import validate_grid
from .kpath import load_qe_snapshot
from .lattice_math import cross, dot
from .wannier_inputs import parse_namelists, rewrite_namelists


def dipole_input(path):
    """Find a candidate vacuum interval along the third reciprocal vector."""
    (a, b, c), positions, _ = load_qe_snapshot(path)
    normal = cross(a, b)
    height = abs(dot(c, normal)) / math.sqrt(dot(normal, normal))
    z = sorted(site[2] % 1 for site in positions)
    width = .06
    # Keep both kinks at least 2 Å from atomic planes. This is a geometric
    # screen only. The user must still check the planar charge density.
    margin = 2.0 / height
    gaps = sorted(zip(z, z[1:] + [z[0]+1]), key=lambda gap: gap[1]-gap[0], reverse=True)
    for left, right in gaps:
        candidates = []
        for shift in (0, 1):
            lo = max(left + margin, shift + 1e-7)
            hi = min(right - margin, shift + 1 - 1e-7) - width
            if hi >= lo:
                start = max(lo, min(hi, (left + right - width) / 2))
                candidates.append((min(start-left, right-start-width), start-shift))
        if candidates:
            _, start = max(candidates)
            print(f" 零外场偶极校正：沿第 3 晶向的势下降区 {start:.6f}–{start+width:.6f}。"
                  "仅由原子位置估算，请核对该区间内的平面平均电荷密度接近零。", file=sys.stderr)
            return rewrite_namelists(path.read_text(), {"system": {
                "edir": 3, "emaxpos": start, "eopreg": width, "eamp": 0.0}})
    raise ValueError("第 3 晶向未找到足以放置锯齿势下降区的真空，需检查表面方向及真空厚度")


def grid_dimensions(fields):
    if not all(re.fullmatch(r"\+?[0-9]+", field.strip()) for field in fields):
        raise ValueError("K 点网格需要三个正整数，例如 2,2,1")
    try:
        grid = validate_grid(int(field) for field in fields)
    except ValueError as exc:
        raise ValueError("K 点网格需要三个正整数，例如 2,2,1") from exc
    # PW/src/kpoint_grid.f90 forms nk1*nk2*nk3 in a default INTEGER.
    if math.prod(grid) > 2**31 - 1:
        raise ValueError("K 点网格总点数超出 QE 默认整数范围")
    return tuple(map(str, grid))


def menu_mesh(value):
    if value.strip().lower() == "gamma":
        return "gamma"
    return "*".join(grid_dimensions(value.split(",")))


def mesh_card(mesh):
    if mesh == "gamma":
        return " K_POINTS gamma\n"
    grid = " ".join(grid_dimensions(mesh.split("*")))
    return f" K_POINTS automatic\n {grid} 0 0 0\n"


def mesh_parts(text, *, allow_gamma=False):
    # QE Modules/parser.f90 skips lines starting with '#'. Mask only for
    # locating the old card, retaining the original text for the rewrite.
    before, card, _, unit, _ = k_card(re.sub(r"^#", "!", text, flags=re.M))
    if unit == "automatic":
        mesh_size(card)  # Never consume a following card as a missing grid row.
    elif not allow_gamma or unit != "gamma":
        raise ValueError("此操作需要 automatic 网格" if not allow_gamma else "仅可替换 automatic 或 gamma 网格")
    start = len(before)
    end = start + len(card)
    return text[:start], text[start:end], text[end:]


def replace_kpoints(text, mesh):
    """The old card determines how many lines go away, even on a mode change."""
    before, card, after = mesh_parts(text, allow_gamma=True)
    # Preserve any intervening blank lines and comments from the old card.
    notes = []
    for line in card.splitlines(keepends=True):
        data, mark, comment = line.partition("!")
        if not data.strip() or line.startswith("#"):
            notes.append(line)
        elif mark:
            notes.append(mark + comment)
    gap = "\n" if before and before.splitlines()[-1].strip() else ""
    return before + gap + mesh_card(mesh) + "".join(notes) + after


def scan_input(path, mode, *values):
    from .hubbard import validate_hubbard
    text = path.read_text()
    validate_hubbard(text)
    settings = parse_namelists(text)
    if str(settings.get("control", {}).get("calculation", "scf")).strip().lower() != "scf":
        raise ValueError("收敛扫描需要 SCF 模板")
    if mode == "cutoff":
        keys = ("ecutwfc", "ecutrho")
        if len(values) != 2 or not all(k in settings.get("system", {}) for k in keys):
            raise ValueError("模板 &SYSTEM 中需要 ecutwfc 和 ecutrho")
        updates = dict(zip(keys, map(float, values)))
        if not all(math.isfinite(v) and v > 0 for v in updates.values()):
            raise ValueError("截断能必须为有限正数")
        return rewrite_namelists(text, {"system": updates})
    if mode != "mesh":
        raise ValueError(f"未知扫描模式 {mode}")
    values = grid_dimensions(values)
    before, card, after = mesh_parts(text)
    lines = card.splitlines(keepends=True)
    # k_card ends at the actual mesh row even with blank/comment lines.
    tokens = list(re.finditer(r"\S+", lines[-1]))
    for token, value in reversed(list(zip(tokens, values))):
        lines[-1] = lines[-1][:token.start()] + value + lines[-1][token.end():]
    return before + "".join(lines) + after


if __name__ == "__main__":
    try:
        match sys.argv[1:]:
            case ["--grid", raw]:
                print(menu_mesh(raw))
            case ["--card", mesh]:
                sys.stdout.write(mesh_card(mesh))
            case [source, "kpoints", mesh]:
                sys.stdout.write(replace_kpoints(Path(source).read_text(), mesh))
            case [source]:
                sys.stdout.write(dipole_input(Path(source)))
            case [source, mode, *values]:
                sys.stdout.write(scan_input(Path(source), mode, *values))
            case _:
                raise ValueError("缺少 PW 输入文件")
    except (OSError, ValueError) as exc:
        sys.exit(f"PW 输入修改失败：{exc}")
