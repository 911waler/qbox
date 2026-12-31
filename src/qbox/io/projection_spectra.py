"""Read projwfc.x spectra with their native energy and spin-column conventions."""
from pathlib import Path
import re


def projection_header(path):
    """Identify the energy column before reading any projwfc.x spectrum."""
    with Path(path).open() as stream:
        for raw in stream:
            line = raw.strip().lower()
            if not line:
                continue
            if not line.startswith("#"):
                break
            if re.match(r"#\s*ik\b", line):
                raise ValueError(f"{path} 带 ik 列。kresolveddos 按 k 点等权输出，不能直接合并，请关闭后重新投影。")
            if re.match(r"#\s*e\b", line):
                return line
    return ""


def read_atomic_dos(path, reference=None):
    """Read the orbital total per spin, excluding the following m-resolved columns."""
    import numpy as np

    header = projection_header(path)
    channels = re.findall(r"\bldos_?(up|dw)?\(", header)
    if channels == ["up", "dw"]:
        columns = (0, 1, 2)
    elif channels == [""]:
        columns = (0, 1)
    elif not channels:
        columns = None  # A two-column export is unambiguous without a header.
    else:
        raise ValueError(f"PDOS 自旋列缺失或顺序不符，请核对 LDOS 表头：{path}")
    raw = np.loadtxt(path, ndmin=2, usecols=columns)
    if columns is None and raw.shape[1] != 2:
        raise ValueError(f"多列原子 PDOS 需要原始表头以区分自旋和磁量子数：{path}")
    if not raw.size or not np.isfinite(raw).all() or np.any(np.diff(raw[:, 0]) <= 0):
        raise ValueError(f"PDOS 能量网格为空、非递增或数值异常：{path}")
    if reference is not None:
        if raw.shape[0] != len(reference) or not np.allclose(raw[:, 0], reference[:, 0], rtol=0, atol=1e-8):
            raise ValueError(f"原子 PDOS 能量网格不一致：{path}")
        if raw.shape[1] != reference.shape[1]:
            raise ValueError(f"原子 PDOS 自旋列数不一致：{path}")
    return raw


def inconsistent_projection_sum(total, summed, absolute_sum):
    """Compare printed projwfc E11.3 sums channel by channel, before spin summing.

    The worst relative rounding error is r = 0.005 for each printed value.
    Allow 2r/(1-r) against the sum of absolute printed parts, including
    signed lobes of MP and cold smearing that cancel in the total.
    """
    import numpy as np

    return np.any(np.abs(total - summed) > .0101 * absolute_sum + 1e-12)


def read_boxes(infile):
    """Return projected total and one spin-summed row per spatial box."""
    import numpy as np

    header = projection_header(infile)
    spin = "tot_up(e)" in header and "tot_dw(e)" in header
    if spin and "totldos_up totldos_dw" not in " ".join(header.split()):
        raise ValueError("自旋极化 LDOS 表头缺少配对的投影总和列")
    if not spin and ("tot(e)" not in header or "totldos" not in header):
        raise ValueError("未识别 QE LDOS 表头，无法确认能量、自旋和分箱列，请保留原始表头。")
    data = np.loadtxt(infile, comments="#", ndmin=2)
    if data.size == 0 or not np.isfinite(data).all() or np.any(np.diff(data[:, 0]) <= 0):
        raise ValueError("LDOS 数据含非有限值或能量未严格递增，请核对展宽及能量步长。")
    if spin:
        if data.shape[1] < 7 or (data.shape[1] - 5) % 2:
            raise ValueError("自旋极化 LDOS 数据缺少配对的空间箱列")
        total, boxes = data[:, 3:5], data[:, 5:].reshape(len(data), -1, 2)
    else:
        if data.shape[1] < 4:
            raise ValueError("LDOS 数据列数不足，需要能量、总态密度、投影总和及至少一个空间箱")
        total, boxes = data[:, 2:3], data[:, 3:, None]
    # Only totldos is the sum of the boxes. tot(E) can differ for USPP/PAW.
    indices = [int(n) for n in re.findall(r"#\s*(\d+)", header)]
    if indices and indices != [i for i in range(1, boxes.shape[1]+1) for _ in range(boxes.shape[2])]:
        raise ValueError("LDOS 表头的空间箱编号与数据列不符，请检查列顺序和完整性。")
    if spin and indices and re.findall(r"#\s*\d+\s*(up|dw)\(", header) != ["up", "dw"] * boxes.shape[1]:
        raise ValueError("LDOS 表头的上下自旋分箱列顺序不符。")
    if inconsistent_projection_sum(total, boxes.sum(axis=1), np.abs(boxes).sum(axis=1)):
        raise ValueError("LDOS 分箱列的和与对应自旋的 totldos 不符，请检查分箱数据是否完整。")
    if spin:
        return data[:, 0], total.sum(axis=1), boxes.sum(axis=2).T
    return data[:, 0], total[:, 0], boxes[:, :, 0].T
