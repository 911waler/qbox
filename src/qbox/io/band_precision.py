"""Preserve full-precision PW path edges before another stage rewrites .save."""
import json
import math
from pathlib import Path

from .band_path import line_path, read_blocks
from .file_records import digest, write_text
from .qe_units import RY_TO_EV
from .qe_values import number
from .qe_xml import band_widths, read_ks_field, schema_fields

EDGES = ".qbox-band-edges.json"


def save_edges(source, band_log, prefix, names, spinor):
    from .pw_checkpoint import verify

    record = verify(source, band_log, prefix, "bands")
    xml = Path(record["inputs"]["save"]) / "data-file-schema.xml"
    tables = [read_blocks(source.parent / (name + ".dat.gnu")) for name in names]
    nk = len(tables[0][0])
    path = line_path(source, nk)
    if any(len(table[0]) != nk for table in tables):
        raise ValueError("两个自旋通道的 k 点总数不一致")
    info, edges = {}, {"xml": record["xml"], "scf_occupations": record.get("scf_occupations", {})}
    index = 0
    for stack, node in schema_fields(xml):
        read_ks_field(stack, node, info)
        if stack[-4:] != ["output", "band_structure", "ks_energies", "eigenvalues"]:
            continue
        if index >= nk or len(info.get("points", ())) != index + 1:
            raise ValueError("PW XML 和 bands.x 的 k 点数不符")
        if path and math.dist(path.points[index], info["points"][-1][0]) > 1e-7:
            raise ValueError(f"第 {index+1} 个 PW k 点与输入路径不符")
        if not index:
            widths = band_widths(info)
            if widths != [len(table) for table in tables]:
                raise ValueError("PW XML 与 bands.x 的能带数或自旋通道不符")
            edges["nelec"] = number(info["nelec"], "XML 电子数")
            filling = edges["nelec"] / (1 if spinor else 2)
            rank = round(filling)
            if len(names) == 1 and 0 < rank < widths[0] and abs(filling-rank) <= 5e-8:
                edges.update(rank=rank, valence=[], conduction=[])
        values = [float(v) * (2 * RY_TO_EV) for v in (node.text or "").split()]
        if sum(widths) != len(values):
            raise ValueError("XML 本征值数量不完整")
        start = 0
        for table, width in zip(tables, widths):
            # bands.x may permute levels. Compare multisets, allowing F10.4 rounding.
            levels = sorted(values[start:start+width])
            printed = sorted(band[index][1] for band in table)
            if any(not math.isclose(a, b, abs_tol=5.0001e-5, rel_tol=0)
                   for a, b in zip(levels, printed)):
                raise ValueError(f"第 {index+1} 个 k 点的 bands.x 能级与 PW XML 不符")
            if "rank" in edges:
                edges["valence"].append(levels[rank-1])
                edges["conduction"].append(levels[rank])
            start += width
        index += 1
    if index != nk or len(info.get("points", ())) != nk or digest(xml) != record["xml"]:
        raise ValueError("PW XML 数据不完整或提取期间已变化")
    write_text(source.parent / EDGES, json.dumps(edges, allow_nan=False) + "\n")


def recorded_edges(directory):
    """Return None for legacy data. Never use an unlisted or stale sidecar."""
    name = directory / "bands-run.json"
    if not name.is_file():
        return None
    files = json.loads(name.read_text())["sha256"]
    if EDGES not in files:
        return None
    path = directory / EDGES
    if digest(path) != files[EDGES]:
        raise ValueError("XML 带边数据与能带来源记录不一致")
    return json.loads(path.read_text())
