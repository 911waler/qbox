"""Replace just the k path and the required PW I/O flags."""
from pathlib import Path
import sys

from .file_records import write_text
from .band_path import k_card
from .wannier_inputs import rewrite_namelists


def main(argv=None):
    path, points = map(Path, sys.argv[1:] if argv is None else argv)
    before, _, after, _, _ = k_card(path.read_text())
    _, card, _, unit, _ = k_card(points.read_text())
    if unit != "crystal_b":
        raise SystemExit("展开需要 K_POINTS crystal_b")
    text = rewrite_namelists(before + card.rstrip() + "\n" + after,
                             {"control": {"wf_collect": True, "disk_io": "low"}})
    write_text(path, text)


if __name__ == "__main__":
    main()
