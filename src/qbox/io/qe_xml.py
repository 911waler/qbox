"""Stream fields of the QE data-file-schema.xml, independent of the consumer."""
import math
import xml.etree.ElementTree as ET

from .qe_energy import RY_TO_EV, occupied_rank
from .qe_units import BOHR_ANGSTROM
from .qe_values import number


def read_mesh(element):
    """Read QEXSD Monkhorst-Pack dimensions and half-step shifts."""
    return tuple(int(element.get(key, -1)) for key in ("nk1", "nk2", "nk3", "k1", "k2", "k3"))


def geometry_vector(text):
    """Convert a QEXSD cell vector or Cartesian position from bohr to Å."""
    values = tuple(number(v, "XML 晶胞或原子坐标") * BOHR_ANGSTROM for v in text.split())
    if len(values) != 3 or not all(map(math.isfinite, values)):
        raise ValueError("XML 的晶胞或原子坐标向量无效")
    return values


def schema_fields(schema):
    """Yield the current tag path and element until the next iteration."""
    stack = []
    try:
        for event, node in ET.iterparse(schema, events=("start", "end")):
            if event == "start":
                stack.append(node.tag.rsplit("}", 1)[-1])
            else:
                yield stack, node
                stack.pop()
                node.clear()
    except ET.ParseError as exc:
        raise ValueError(f"{schema} 不是完整的 QE XML") from exc


def band_widths(info):
    """Output bands per spin. For LSDA the input nbnd applies to each spin."""
    if "actual_nbnd_up" in info or "actual_nbnd_dw" in info:
        return [info["actual_nbnd_up"], info["actual_nbnd_dw"]]
    return [info["actual_nbnd"]]


def read_ks_field(stack, element, info, occupation_check=None):
    """Accumulate output band dimensions and ordered points for PW and STM."""
    if "output" not in stack or "band_structure" not in stack:
        return
    tag = stack[-1]
    if stack[-3:] == ["band_structure", "ks_energies", "k_point"]:
        point = tuple(float(x) for x in (element.text or "").split())
        weight = float(element.get("weight", 0))
        if len(point) != 3 or not all(map(math.isfinite, (*point, weight))):
            raise ValueError("invalid QEXSD k point")
        info.setdefault("points", []).append((point, weight))
    if tag in {"nbnd", "nbnd_up", "nbnd_dw"}:
        info["actual_" + tag] = int(element.text or 0)
    if stack[-2:] == ["band_structure", "nelec"]:
        info["nelec"] = element.text
    if occupation_check is not None:
        occupation_check.read(tag, element, info)


class OccupationCheck:
    """Reduce output/ks_energies as it streams past, keeping only one k point."""

    def __init__(self, *, allow_zero_weight=False):
        self.allow_zero_weight = allow_zero_weight
        self.ranks = None
        self.missing_empty = False
        self.count = 0
        self.vbm, self.cbm = -math.inf, math.inf
        self.error = None
        self.values = {}

    def read(self, tag, element, info):
        if self.error:
            return
        if tag in ("eigenvalues", "occupations"):
            self.values[tag] = (element.text or "").split()
        elif tag == "ks_energies":
            try:
                widths = band_widths(info)
                energies = list(map(float, self.values["eigenvalues"]))
                occ = list(map(float, self.values["occupations"]))
                points = info["points"]
                weight = points[-1][1]
                if (len(points) != self.count + 1 or weight < 0 or (weight == 0 and not self.allow_zero_weight)
                        or min(widths) <= 0
                        or len(energies) != sum(widths) or len(occ) != len(energies)
                        or not all(map(math.isfinite, energies)) or not all(map(math.isfinite, occ))):
                    raise ValueError("k 点权重、能级或占据数据不完整")
                self._add(widths, energies, occ, info)
                self.count += 1
            except (KeyError, IndexError, ValueError) as exc:
                self.error = str(exc) if isinstance(exc, ValueError) else "缺少能量或占据信息"
            self.values.clear()

    def _add(self, widths, energies, occ, info):
        ranks, start = [], 0
        for width in widths:
            channel = occ[start:start + width]
            rank = occupied_rank(channel, tolerance=1e-6)
            if rank == width:
                self.missing_empty = True
            if rank:
                self.vbm = max(self.vbm, max(energies[start:start + rank]))
            if rank < width:
                self.cbm = min(self.cbm, min(energies[start + rank:start + width]))
            ranks.append(rank)
            start += width
        if self.ranks is not None and ranks != self.ranks:
            raise ValueError("不同 k 点的已占据能带数不同")
        self.ranks = ranks

    def evidence(self, info):
        if self.error:
            return {"error": self.error}
        if not self.ranks or self.count != int(info.get("nks", 0)):
            return {"error": "缺少完整的 k 点占据"}
        spinor = info.get("noncolin", "").lower() in ("true", "t", "1")
        degeneracy = 1 if spinor or len(self.ranks) == 2 else 2
        if not math.isclose(sum(self.ranks) * degeneracy, float(info.get("nelec", -1)),
                            rel_tol=0, abs_tol=1e-6):
            return {"error": "占据数与总电子数不符"}
        valence = self.vbm * (2 * RY_TO_EV)
        if not math.isfinite(valence):
            return {"error": "缺少有限的已占据能级"}
        if self.missing_empty:
            # A default fixed SCF can contain just the occupied manifold.
            # It proves the filling but cannot establish an insulating gap.
            return {"ranks": self.ranks, "kpoints": self.count, "occupied_only": True, "vbm_eV": valence,
                    "error": "缺少空带，请增大 SCF 的 nbnd 后重新计算"}
        gap = (self.cbm - self.vbm) * (2 * RY_TO_EV)
        if not math.isfinite(gap) or gap <= 1e-5:
            return {"error": "采样能隙不为正或过小，不能排除金属态"}
        return {"ranks": self.ranks, "gap_eV": gap, "kpoints": self.count,
                "vbm_eV": valence, "cbm_eV": self.cbm * (2 * RY_TO_EV)}
