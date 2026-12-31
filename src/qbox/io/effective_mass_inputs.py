"""Adapt a matching SCF/bands pair for the isolated effective-mass directory."""
from pathlib import Path
import sys

from .execution import validate_pair
from .band_path import k_card, path_vertices
from .wannier_inputs import parse_namelists, rewrite_namelists


def main(argv=None):
    first, second, post, destination, prefix, *extra = sys.argv[1:] if argv is None else argv
    directory = Path(destination)
    try:
        # Validate the original roles before any names or paths are normalized.
        validate_pair(first, second, "bands")
        scf, bands, bx = (Path(name).read_text() for name in (first, second, post))
        if "bands" not in parse_namelists(bx):
            raise ValueError("bands.x 输入缺少 &BANDS")
        common = dict(prefix=prefix, outdir="./tmp", verbosity="high")
        scf = rewrite_namelists(scf, {"control": dict(common, tstress=True, tprnfor=True)})
        bands = rewrite_namelists(bands, {"control": common})
        if extra and extra[0]:
            path = Path(extra[0]).read_text()
            path_vertices(path)
            before, _, after, _, _ = k_card(bands)
            bands = before + k_card(path)[1].rstrip() + "\n" + after
        bx = rewrite_namelists(bx, {"bands": dict(prefix=prefix, outdir="./tmp", filband="bands.dat")})
        for name, content in ((f"{prefix}.scf.in", scf), (f"{prefix}.bands.in", bands), ("bands.in", bx)):
            (directory / name).write_text(content)
            print(f"wrote {directory / name}")
    except (OSError, ValueError) as exc:
        raise SystemExit(f"有效质量输入检查失败：{exc}") from exc


if __name__ == "__main__":
    main()
