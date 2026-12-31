"""Read the LDOS defaults from one consistent PWSCF job."""
import re
import sys

from .qe_energy import last_level, usable_logs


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

    dimensions = r"FFT dimensions:\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)"
    # projwfc_box uses dfftp (the dense density grid), not dffts.
    fft = re.findall(r"Dense\s+grid:[^\n]*?" + dimensions, text, re.I)
    if not fft:
        fft = re.findall(dimensions, text, re.I)
    x = y = z = ""
    if fft:
        x, y, z = fft[-1]

    # Whitespace-delimited shell readers must retain the positions of absent
    # fields; otherwise an absent save prefix becomes the Fermi energy.
    print(*(value or "-" for value in (prefix, fermi, x, y, z)))


if __name__ == "__main__":
    main()
