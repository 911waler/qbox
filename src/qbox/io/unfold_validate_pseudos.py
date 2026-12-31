"""Check the actual UPFs used for a QE band unfolding calculation."""
from pathlib import Path
import sys

from .qe_values import species
from .upf_header import is_nc
from .wannier_inputs import parse_namelists


def main(argv=None):
    input_path, = sys.argv[1:] if argv is None else argv
    try:
        text = Path(input_path).read_text()
        settings = parse_namelists(text)
        directory = Path(settings["control"]["pseudo_dir"]).expanduser()
        for _, name in species(text, settings["system"]["ntyp"]):
            if not is_nc(directory / name):
                raise ValueError(f"unfold 仅允许 NC 赝势：{directory / name}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"{input_path} 的赝势设置无效：{exc}") from exc


if __name__ == "__main__":
    main()
