"""Consistent reference energies and occupied/empty band edges from PW output."""
from pathlib import Path
import re
import sys
from io import StringIO

from .ldos_identity import save_locations

_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][-+]?\d+)?"
_LEVEL = re.compile(
    rf"the Fermi energy is\s+(?P<fermi>{_NUMBER})|"
    rf"highest occupied(?:,\s*lowest unoccupied)? level\s*\(ev\)\s*:\s*"
    rf"(?P<homo>{_NUMBER})(?:[ \t]+(?P<lumo>{_NUMBER}))?", re.I)
_BANDS = re.compile(r"bands\s*\(ev\)\s*:", re.I)


def _number(text):
    return float(text.lower().replace("d", "e"))


def usable_logs(paths, prefix=None):
    """Yield only the last PWSCF job of each file, excluding known failures."""
    for raw in paths or ():
        path = Path(raw).expanduser()
        if not path.is_file():
            continue
        text = path.read_text(errors="replace")
        # A log may contain appended runs. Only its last PWSCF job is current.
        text = text.rsplit("Program PWSCF", 1)
        if len(text) > 1 and "JOB DONE." not in text[-1]:
            continue
        text = text[-1]
        if re.search(r"convergence\s+NOT\s+achieved|Error in routine", text, re.I):
            continue
        if "eigenvalues not converged" in text.lower():
            last_iteration = re.split(r"iteration\s+#", text, flags=re.I)[-1]
            if "eigenvalues not converged" in last_iteration.lower():
                continue
        if prefix and any(name != prefix for name, _ in save_locations(StringIO(text), path.parent)):
            continue
        yield path, text


def last_level(text):
    """Retain printed precision for shell users of the LDOS reference reader."""
    last = None
    for match in _LEVEL.finditer(text):
        last = match
    if not last:
        return None, None
    if last["fermi"]:
        return last["fermi"], "fermi"
    if last["lumo"]:
        middle = (_number(last["homo"]) + _number(last["lumo"])) / 2
        return f"{middle:.8f}", "midgap"
    return last["homo"], "HOMO"


def reference(paths, prefix=None):
    """Return the last explicit level in the first usable log, with its meaning."""
    for path, text in usable_logs(paths, prefix):
        level, kind = last_level(text)
        if level is not None:
            return _number(level), path, kind
    return None, None, None


def _rows(text):
    values = []
    for line in text.lstrip().splitlines():
        if not line.strip() or re.sub(_NUMBER, "", line).strip():
            break
        values.extend(_number(x) for x in re.findall(_NUMBER, line))
    return values


def occupation_edges(text, threshold=0.5, *, strict=False):
    """Use the printed occupations for every k point, including spinors/LSDA."""
    # Earlier ionic steps and SCF iterations must not enter the final gap.
    blocks = re.split(r"End of (?:self-consistent|band structure) calculation", text, flags=re.I)
    chunks = _BANDS.split(blocks[-1])[1:]
    vbm, cbm = -float("inf"), float("inf")
    for chunk in chunks:
        pair = re.split(r"occupation numbers\s*", chunk, maxsplit=1, flags=re.I)
        if len(pair) != 2:
            return None
        energies, occupations = map(_rows, pair)
        if not energies or len(occupations) != len(energies):
            return None
        for value, filled in zip(energies, occupations):
            # A threshold alone always partitions smeared metallic states
            # into two groups, even when there is no physical band gap.
            if min(abs(filled - whole) for whole in (0, 1, 2)) > 1e-5:
                if strict:
                    raise ValueError("存在部分占据的能级，无法可靠确定带边。请选择费米能归零或手动指定带边。")
                return None
            if filled > threshold:
                vbm = max(vbm, value)
            else:
                cbm = min(cbm, value)
    if -float("inf") < vbm < cbm < float("inf"):
        return vbm, cbm
    return None


def read_edges(paths, threshold=0.5, prefix=None):
    for path, text in usable_logs(paths, prefix):
        levels = list(_LEVEL.finditer(text))
        if levels and levels[-1]["lumo"]:
            return _number(levels[-1]["homo"]), _number(levels[-1]["lumo"]), path
        inferred = occupation_edges(text, threshold, strict=True)
        if inferred:
            return inferred[0], inferred[1], path
        if levels and levels[-1]["homo"]:
            return _number(levels[-1]["homo"]), None, path
    return None, None, None


if __name__ == "__main__":
    energy, _, _ = reference(("nscf.out", "scf.out"), sys.argv[1] if len(sys.argv) > 1 else None)
    if energy is None:
        sys.exit(1)
    print(f"{energy:.10f}".rstrip("0").rstrip("."))
