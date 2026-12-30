#!/usr/bin/env python3
"""Build a standalone QE/SOC directory from the PseudoDojo FR PBE 0.4 table."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile
import xml.etree.ElementTree as ET

TABLE = "nc-fr-04_pbe_standard"
URL = f"https://www.pseudo-dojo.org/pseudos/{TABLE}_upf.tgz"
SHA256 = "6452cc23ed346ad04f9d92cea8601d348a76a6487e8931cc886ea4be086f2328"


def inspect_upf(data, symbol):
    root = ET.fromstring(data)
    header = root.find("PP_HEADER")
    spin = root.find("PP_SPIN_ORB")
    required = dict(element=symbol, has_so="T", relativistic="full", functional="PBE", pseudo_type="NC")
    if (root.tag != "UPF" or header is None or spin is None or
            any(header.get(k, "").strip() != value for k, value in required.items())):
        raise ValueError(f"{symbol}: expected a fully relativistic NC PBE UPF")
    for tag, count in (("PP_RELBETA", "number_of_proj"), ("PP_RELWFC", "number_of_wfc")):
        n = int(header.get(count, "0"))
        if n <= 0 or any(spin.find(f"{tag}.{i}") is None for i in range(1, n + 1)):
            raise ValueError(f"{symbol}: incomplete {tag} data")
    return dict(sha256=hashlib.sha256(data).hexdigest(), z_valence=float(header.attrib["z_valence"]))


def cutoff_data(path, metadata):
    # The UPF mesh radius is not a suggested wavefunction cutoff.
    raw = path.read_bytes().rstrip(b"\n") + b"\n"
    if hashlib.sha256(raw).hexdigest() != "e15680010cd372d1ebd2405628aee8586e0f6f49f881f51a9f2d812f3c6e3dcb":
        raise ValueError("expected PseudoDojo ONCVPSP-PBE-FR-PDv0.4 standard.djson")
    hints = json.loads(raw)["pseudos_metadata"]
    normal = {}
    for symbol, item in metadata.items():
        if hints[symbol]["Z_val"] != item["z_valence"]:
            raise ValueError(f"{symbol}: valence differs from the cutoff table")
        normal[symbol] = dict(sha256=item["sha256"], ecutwfc_ry=2 * hints[symbol]["hints"]["normal"]["ecut"])
    return dict(source="https://github.com/PseudoDojo/ONCVPSP-PBE-FR-PDv0.4/blob/"
                       "7aa01a3fcf5ad226caf25bd387a9be9612be9f27/standard.djson", elements=normal)


def build(archive, target, hints=None):
    content = archive.read_bytes()
    if hashlib.sha256(content).hexdigest() != SHA256:
        raise ValueError(f"unexpected archive checksum, expected the table from {URL}")
    files, metadata = {}, {}
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:gz") as bundle:
        for member in bundle:
            match = re.fullmatch(TABLE + r"/([A-Z][a-z]?)\.upf", member.name)
            if not member.isfile() or not match or match[1] in metadata:
                raise ValueError(f"unexpected or duplicate entry: {member.name}")
            symbol = match[1]
            data = bundle.extractfile(member).read()
            metadata[symbol] = inspect_upf(data, symbol)
            files[symbol + ".upf"] = data
    if len(files) != 70:
        raise ValueError("incomplete PseudoDojo FR PBE table")
    cutoffs = cutoff_data(hints, metadata) if hints else None
    target.mkdir(parents=True, exist_ok=False)
    if cutoffs:
        (target / "cutoffs.json").write_text(json.dumps(cutoffs, sort_keys=True, indent=2) + "\n")
    for name, data in files.items():
        (target / name).write_bytes(data)
    index = dict(table=TABLE, url=URL, archive_sha256=SHA256, elements=metadata)
    (target / "library.json").write_text(json.dumps(index, sort_keys=True, indent=2) + "\n")
    (target / "SHA256SUMS").write_text("".join(
        f"{metadata[symbol]['sha256']}  {symbol}.upf\n" for symbol in sorted(metadata)))
    print(f"{len(files)} fully relativistic PBE UPFs verified in {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help=URL)
    parser.add_argument("target", type=Path, help="new directory, typically $QBOX_PSEUDO_ROOT/QE/SOC")
    parser.add_argument("--hints", type=Path, help="PseudoDojo FR PBE 0.4 standard.djson")
    args = parser.parse_args()
    build(args.archive, args.target, args.hints)
