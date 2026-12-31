"""Read valence charges in UPF2 attributes and legacy UPF1 headers."""
import math
from pathlib import Path
import re
import sys

_NUMBER = r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eEdD][-+]?\d+)?'


def read_valence(path):
    text = Path(path).read_text(errors="ignore")
    patterns = [
        rf"""z_valence\s*=\s*['"]?\s*({_NUMBER})""",
        rf"^\s*({_NUMBER})\s+Z\s+valence\b",
        rf"Z\s+valence\s*[:=]?\s*({_NUMBER})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I | re.M)
        if match:
            value = float(match[1].replace("D", "E").replace("d", "e"))
            if math.isfinite(value) and value > 0:
                return value
            break
    raise ValueError(f"无效赝势价电子数 {path}")


def main(argv=None):
    path, = sys.argv[1:] if argv is None else argv
    try:
        print(f"{read_valence(path):.10g}")
    except (OSError, ValueError):
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
