"""Shared UPF1/UPF2 type and spin metadata, independent of the caller's policy."""
import os
from pathlib import Path
import re

_HEADER = re.compile(r"<PP_HEADER\b([^>]*)>", re.I)
_ATTR = re.compile(r"""(\w+)\s*=\s*(['"])(.*?)\2""", re.S)
_COMMENTS = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
_TRUE = {"true", "t", "1"}


def pseudo_directory(control):
    """The run directory resolves relative paths, as in PW read_namelists."""
    default = os.getenv("ESPRESSO_PSEUDO") or "~/espresso/pseudo"
    return Path(control.get("pseudo_dir", default)).expanduser()


def without_comments(text):
    """Metadata examples inside XML comments do not describe the active UPF."""
    return _COMMENTS.sub("", text) if "<!--" in text else text


def parse_header(text):
    """Preserve attribute values and normalize only the keys.

    UPF1 has positional records (QE upflib/read_upf_v1.f90), including
    an optional PP_ADDINFO block outside the header for spin-orbit data.
    """
    text = without_comments(text)
    match = _HEADER.search(text)
    if not match:
        return {}
    if _HEADER.search(text, match.end()):
        raise ValueError("UPF 中有多份 PP_HEADER，无法确定赝势参数")
    attrs = {}
    for key, _, value in _ATTR.findall(match[1]):
        key = key.lower()
        if key in attrs:
            raise ValueError(f"UPF 的 PP_HEADER 重复定义了 {key}")
        attrs[key] = value.strip()
    if attrs:
        return attrs
    block = re.split(r"</PP_HEADER\s*>", text[match.end():], maxsplit=1, flags=re.I)[0]
    lines = [s for s in block.splitlines() if s.strip()]
    if len(lines) >= 3 and lines[0].split()[0].isdigit():
        attrs["element"] = lines[1].split()[0]
        attrs["pseudo_type"] = lines[2].split()[0]
        if len(lines) >= 6:
            # UPF1 reads exactly A20, including leading spaces.
            attrs["functional"] = lines[4][:20].strip()
            attrs["z_valence"] = lines[5].split()[0]
        if len(lines) >= 8:
            attrs.update(zip(("wfc_cutoff", "rho_cutoff"), lines[7].split()[:2]))
    else:
        for key, pattern in (
            ("element", r"^\s*([A-Za-z]{1,2})\s+Element\b"),
            ("pseudo_type", r"^\s*(NC|US|PAW)\b"),
            ("functional", r"^\s*(.*?)\s+Exchange-Correlation functional"),
        ):
            field = re.search(pattern, block, re.M | re.I)
            if field:
                attrs[key] = field[1]
    if "z_valence" not in attrs:
        valence = re.findall(r"^[ \t]*(\S+)[ \t]+Z[ \t]+valence\b|"
                            r"^[ \t]*Z[ \t]+valence[ \t]*[:=]?[ \t]*(\S+)", block, re.M | re.I)
        if len(valence) > 1:
            raise ValueError("UPF1 中有多个价电子数")
        if valence:
            attrs["z_valence"] = valence[0][0] or valence[0][1]
    if re.search(r"<PP_ADDINFO\b", text, re.I):
        attrs["has_so"] = "true"
    return attrs


def read_header(path):
    """Modern files need no radial arrays. UPF1 may put PP_ADDINFO at EOF."""
    with Path(path).open(errors="replace") as stream:
        text = stream.read(131072)
        match = _HEADER.search(without_comments(text))
        if not match or not match[1].strip():
            text += stream.read()
    return parse_header(text)


def xc_family(value):
    """Canonical names for the common UPF spellings in QE's XClib."""
    name = " ".join(re.split(r"[\s+,\-]+", str(value).strip().upper()))
    if name in {"PBE", "SLA PW PBX PBC", "SLA PW PBX PBC PBE",
                "SLA PW PBE PBE", "SLA PW PBE PBE PBE"}:
        return "PBE"
    if name in {"PBESOL", "SLA PW PSX PSC"}:
        return "PBEsol"
    if name in {"PZ", "LDA", "SLA PZ NOGX NOGC"}:
        return "PZ"
    if name in {"PW", "SLA PW NOGX NOGC"}:
        return "PW"
    if name in {"PBE0", "PB0X PW PB0X PBC"}:
        return "PBE0"
    if name in {"HSE", "HSE06", "SLA PW HSE PBC"}:
        return "HSE"
    return ""


def compatible_xc(requested, upf):
    """Match canonical names, allowing PBE UPFs for the menu's PBE hybrids."""
    return bool(upf) and (requested == upf or (requested in {"PBE0", "HSE"} and upf == "PBE"))


def _flag(attrs, key):
    return attrs.get(key, "").strip(".").lower() in _TRUE


def pseudo_kind(attrs):
    kind = attrs.get("pseudo_type", "").upper()
    if _flag(attrs, "is_paw") or kind == "PAW":
        return "PAW"
    if _flag(attrs, "is_ultrasoft") or kind in {"US", "USPP", "ULTRASOFT"}:
        return "US"
    return kind


def is_nc(path):
    return pseudo_kind(read_header(path)) == "NC"


def fully_relativistic(attrs):
    return _flag(attrs, "has_so") and attrs.get("relativistic", "full").lower() == "full"
