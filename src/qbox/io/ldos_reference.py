"""Read the LDOS defaults from one consistent PWSCF job."""
import re
import sys

from .qe_energy import last_level, usable_logs


def dense_grid(text):
    """projwfc_box uses dfftp. Never substitute a smooth-grid-only record."""
    dimensions = r"FFT dimensions:\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)"
    fft = re.findall(r"Dense\s+grid:[^\n]*?" + dimensions, text, re.I)
    if not fft:
        fft = re.findall(r"^[ \t]*" + dimensions, text, re.I | re.M)
    if fft:
        grid = tuple(map(int, fft[-1]))
        if min(grid) > 0:
            return grid
    return None


def main(argv=None):
    path, = sys.argv[1:] if argv is None else argv
    _, text = next(usable_logs([path]), (None, ""))
    fermi, _ = last_level(text)
    if fermi:
        fermi = fermi.replace("D", "E").replace("d", "e")
    prefix = ""
    matches = re.findall(r"[/']([^/'\s]+)\.save", text)
    if matches:
        prefix = matches[-1]

    x, y, z = dense_grid(text) or ("", "", "")

    # Whitespace-delimited shell readers must retain the positions of absent
    # fields; otherwise an absent save prefix becomes the Fermi energy.
    print(*(value or "-" for value in (prefix, fermi, x, y, z)))


if __name__ == "__main__":
    main()
