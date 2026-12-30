"""io.unfold validate pair: file-oriented scientific workflow."""

def main(argv=None):
    """Run the workflow with explicit CLI-style arguments."""
    import sys
    _argv = [__file__, *(sys.argv[1:] if argv is None else argv)]
    import pathlib

    scf_path, bands_path = map(pathlib.Path, _argv[1:3])
    scf_nelec, bands_nelec = map(float, _argv[3:5])

    from .execution import require_scalar, validate_pair
    try:
        scf, bands = validate_pair(scf_path, bands_path)
        require_scalar(scf)
        require_scalar(bands)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"unfold 输入检查失败：{exc}") from exc
    for key in ("occupations", "smearing", "degauss"):
        if scf.get(key) != bands.get(key):
            raise SystemExit(f"SCF 与 bands 的 {key} 不一致")

    if abs(scf_nelec - bands_nelec) > 1.0e-6:
        raise SystemExit(
            f"SCF 与 bands 的电子数不一致：SCF={scf_nelec:g}, bands={bands_nelec:g}"
        )
    nearest_nelec = round(scf_nelec)
    is_integer_nelec = abs(scf_nelec - nearest_nelec) <= 1.0e-6
    is_odd_nelec = is_integer_nelec and nearest_nelec % 2 == 1

    for path, system in ((scf_path, scf), (bands_path, bands)):
        occupations = system.get("occupations", "fixed")
        if occupations not in {"fixed", "smearing"}:
            raise SystemExit(
                f"{path} 的 occupations={occupations!r}；当前 unfold 流程仅支持 fixed 或 smearing"
            )
        if is_odd_nelec and occupations != "smearing":
            raise SystemExit(
                f"{path} 是非自旋极化奇电子体系（nelec={scf_nelec:g}），"
                "必须使用 occupations='smearing'"
            )
    occupation = scf.get("occupations", "fixed")
    electron_kind = "奇数电子" if is_odd_nelec else ("偶数电子" if is_integer_nelec else "非整数电子")
    print(
        "SCF 与 bands 的关键参数一致；"
        f"nelec={scf_nelec:g}（{electron_kind}），使用非自旋极化 {occupation} 占据。"
    )


if __name__ == "__main__":
    main()
