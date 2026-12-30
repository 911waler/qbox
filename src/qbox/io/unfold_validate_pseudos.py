"""io.unfold validate pseudos: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    import pathlib
    import re
    import sys

    input_path = pathlib.Path(_argv[1])
    text = input_path.read_text()
    from .execution import species
    from .wannier_inputs import parse_namelists
    try:
        settings = parse_namelists(text)
        pseudo_dir = pathlib.Path(settings["control"]["pseudo_dir"]).expanduser()
        files = [name for _, name in species(text, settings["system"]["ntyp"])]
    except (ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"{input_path} 的赝势设置无效：{exc}") from exc
    for name in files:
        path = pseudo_dir / name
        if not path.is_file():
            raise SystemExit(f"赝势文件不存在：{path}")
        header = path.read_text(errors="replace")[:20000]
        if not re.search(r'pseudo_type\s*=\s*["\']NC["\']', header, re.I):
            raise SystemExit(f"unfold 仅允许 NC 赝势：{path}")
        if re.search(r'is_ultrasoft\s*=\s*["\']T["\']|is_paw\s*=\s*["\']T["\']', header, re.I):
            raise SystemExit(f"检测到 USPP/PAW 赝势：{path}")


if __name__ == "__main__":
    main()
