"""Extract band edges around a reference inside a common energy gap."""
import math
from pathlib import Path
import sys

from .band_edges import ordered_bands, write_edges


def main(argv=None):
    source, reference, vpath, cpath = sys.argv[1:] if argv is None else argv
    try:
        reference = float(reference)
        if not math.isfinite(reference):
            raise ValueError("参考能量必须是有限值。")
        bands = ordered_bands(Path(source))
        split = 0
        for index, band in enumerate(bands, 1):
            energies = [e for _, e in band]
            if max(energies) < reference - 1e-7:
                split = index
            elif min(energies) <= reference + 1e-7:
                raise ValueError(f"第 {index} 个能级触及或穿过参考能量，无法确认带隙。")
        vbm = bands[split-1] if split else None
        cbm = bands[split] if split < len(bands) else None
        status = write_edges(vbm, cbm, (Path(vpath), Path(cpath)))
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc
    print(f"available_bands={len(bands)}")
    print(f"reference_energy={reference:.8f}")
    print("selection_method=manual_reference")
    for name, band, index, extreme in (("vbm", vbm, split, max), ("cbm", cbm, split+1, min)):
        if band:
            k, (_, energy) = extreme(enumerate(band, 1), key=lambda item: item[1][1])
            print(f"{name}_band={index} {name}_k_index={k} {name}_energy={energy:.8f} "
                  f"{name}_relative={energy-reference:.8f}")
    raise SystemExit(status)


if __name__ == "__main__":
    main()
