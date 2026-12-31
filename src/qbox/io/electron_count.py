"""Count electrons using the complete QE species label and net charge."""
from collections import Counter
import math
from pathlib import Path
import sys

from .phonon_inputs import _parse
from .upf_header import pseudo_directory
from .upf_valence import valence_total


def count_electrons(text):
    sections, cards = _parse(text)
    system = sections.get("system", {})
    pseudo_dir = pseudo_directory(sections.get("control", {}))
    species = {}
    for line in cards["ATOMIC_SPECIES"][1]:
        if line.startswith("#"):
            continue
        label, _, name = line.split()
        if label in species:
            raise ValueError(f"重复物种 {label}")
        species[label] = name
    if not species or system.get("ntyp", len(species)) != len(species):
        raise ValueError("ntyp 与 ATOMIC_SPECIES 不一致")
    unit, rows = cards["ATOMIC_POSITIONS"]
    if unit == "crystal_sg":
        raise ValueError("晶体学不等价位点需要展开后才能估算电子数")
    counts = Counter()
    for row in rows:
        if row.startswith("#"):
            continue
        fields = row.split()
        if len(fields) < 4 or fields[0] not in species:
            raise ValueError(f"ATOMIC_POSITIONS 中有未知或不完整的物种行 {row}")
        counts[fields[0]] += 1
    if not counts or system.get("nat", sum(counts.values())) != sum(counts.values()):
        raise ValueError("nat 与 ATOMIC_POSITIONS 不一致")
    total = valence_total((n, pseudo_dir / species[label]) for label, n in counts.items())
    total -= float(system.get("tot_charge", 0))
    if not math.isfinite(total) or total <= 0:
        raise ValueError("电子数必须是有限正数")
    return total


def main(argv=None):
    path, = sys.argv[1:] if argv is None else argv
    try:
        total = count_electrons(Path(path).read_text())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"无法估算电子数：{exc}") from exc
    print(f"{total:.17g}")


if __name__ == "__main__":
    main()
