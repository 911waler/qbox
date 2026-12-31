"""QE 7.5 XC, exact exchange and ACE restart conventions."""
from pathlib import Path
import math
import re
import sys

from .band_count import UNSET_MAGNETIZATION
from .band_path import automatic_grid, k_card
from .file_records import digest
from .pw_compat import is_hybrid
from .qe_values import integer, number, plane_wave_cutoff, species
from .upf_header import pseudo_directory, read_header, xc_family
from .wannier_inputs import parse_namelists


# Modules/read_namelists.f90. PW and Wannier must agree on the effective
# Hamiltonian, but the integration mesh, occupations and nbnd may change.
# Subscript positions (zero based) in Modules/input_parameters.f90.
_SPECIES_AXES = {
    **dict.fromkeys(("starting_magnetization", "angle1", "angle2", "london_c6", "london_rvdw",
                     "hubbard_u", "hubbard_u_back", "hubbard_j0", "hubbard_alpha", "hubbard_alpha_back",
                     "hubbard_beta", "hubbard_occ", "reserv", "reserv_back"), 0),
    "hubbard_j": 1, "starting_ns_eigenvalue": 2,
}
_ARRAY_DEFAULTS = {
    **dict.fromkeys(_SPECIES_AXES, 0),
    **dict.fromkeys(("london_c6", "london_rvdw", "hubbard_occ", "starting_ns_eigenvalue"), -1),
    "fixed_magnetization": 0, "b_field": 0, "a_pen": 0, "sigma_pen": .01, "alpha_pen": 0,
    "hubbard_v": 0,
}
_DEFAULTS = {
    "control": dict.fromkeys(("tefield", "dipfield", "lelfield", "lfcp", "gate", "twochem",
                              "trism", "use_spinflip"), False),
    "system": {
        "tot_charge": 0, "lspinorb": False, "lda_plus_u": False, "lambda": 1,
        "assume_isolated": "none", "tot_magnetization": UNSET_MAGNETIZATION,
        "constrained_magnetization": "none", "vdw_corr": "none", "lforcet": False,
        "london": False, "ts_vdw": False, "xdm": False, "mbd_vdw": False,
        "sci_vb": 0, "sci_cb": 0, "sic_gamma": 0, "sic_energy": False, "pol_type": "none",
        "step_pen": False, "hub_pot_fix": False, "orbital_resolved": False, "dmft": False,
        "sic": "none", "sic_alpha": 0, "sic_epsilon": 0, "force_pairing": False,
        "ecfixed": 0, "qcutz": 0, "q2sigma": .01,
        "dftd3_version": 3, "dftd3_threebody": True, "london_s6": .75, "london_rcut": 200,
        "xdm_a1": 0, "xdm_a2": 0, "ts_vdw_isolated": False, "ts_vdw_econv_thr": 1e-6,
        "nelec_cond": 0, "degauss_cond": 0, "nbnd_cond": 0, "lgcscf": False, "gcscf_mu": 1e99,
        "esm_bc": "pbc", "esm_w": 0, "esm_efield": 0, "esm_a": 0, "esm_zb": -2, "esm_nfit": 4,
        "edir": 1, "emaxpos": .5, "eopreg": .1, "eamp": 0, "zgate": .5, "relaxz": False,
        "block": False, "block_1": .45, "block_2": .55, "block_height": 0,
    },
    "electrons": dict.fromkeys(("efield", "efield2", "efield_cart(1)", "efield_cart(2)", "efield_cart(3)"), 0),
}


def physical_settings(model, labels):
    """Only nondefaults, with species indices translated to species labels."""
    settings = {}
    for section, defaults in _DEFAULTS.items():
        for key, value in model.get(section, {}).items():
            name, _, indices = key.partition("(")
            if section == "system" and name in ("qcutz", "ecfixed", "q2sigma") and number(
                    model["system"].get("qcutz", 0), "qcutz") <= 0:
                continue
            if key in defaults:
                default = defaults[key]
                if key in ("assume_isolated", "esm_bc"):
                    value = value.strip().lower()
            elif section == "system" and name == "dmft_prefix" and model["system"].get("dmft"):
                default = model.get("control", {}).get("prefix", "pwscf")
            elif section == "system" and indices and name in _ARRAY_DEFAULTS:
                default = _ARRAY_DEFAULTS[name]
                if name == "starting_magnetization" and value == UNSET_MAGNETIZATION:
                    value = 0
                if name in _SPECIES_AXES:
                    parts = indices[:-1].split(",")
                    axis = _SPECIES_AXES[name]
                    i = int(parts[axis])
                    if i > len(labels):
                        continue
                    parts[axis] = labels[i-1]
                    key = f"{name}({','.join(parts)})"
            else:
                continue
            if value != default:
                settings[section, key] = value
    return settings


def check_physical_model(left, right, left_labels, right_labels):
    first, second = physical_settings(left, left_labels), physical_settings(right, right_labels)
    for section, key in sorted(first.keys() | second.keys()):
        if first.get((section, key)) != second.get((section, key)):
            raise ValueError(f"对应输入的物理设置 {section}.{key} 与来源 SCF 不一致")


def indexed_hubbard(text):
    """Hubbard V refers to original atom and translated-image serial numbers."""
    return (re.search(r"^\s*HUBBARD\b", text, re.M | re.I) is not None
            and re.search(r"^\s*V\s+\S+-\S+\s+\S+-\S+\s+\d+\s+\d+\s+", text, re.M | re.I) is not None)


def _functional(value):
    name = str(value).strip().upper()
    if name in ("", "NONE"):
        return ""
    return xc_family(name) or name


def _pseudos(text, model, root):
    directory = Path(root or ".") / pseudo_directory(model.get("control", {}))
    return [directory / name for _, name in species(text, model["system"].get("ntyp"))]


def _inherited(paths):
    names = {_functional(read_header(path).get("functional", "")) for path in set(paths)}
    return names.pop() if len(names) == 1 else ""


def uses_hybrid(text, model, root):
    name = _functional(model.get("system", {}).get("input_dft", ""))
    if not name:
        try:
            name = _inherited(_pseudos(text, model, root))
        except OSError:
            return False
    return is_hybrid(name)


def _grid(text):
    _, _, _, unit, rows = k_card(text)
    if unit == "gamma" or (unit != "automatic" and len(rows) == 2):
        return (1, 1, 1)
    if unit == "automatic":
        return tuple(automatic_grid(unit, rows)[:3])
    return (None,) * 3


def exchange_grid(text, system):
    """PW/src/exx_base.f90 takes each nonpositive nqx from its own nk."""
    dims = _grid(text)
    if dims == (1, 1, 1):
        return dims
    values = [system.get(f"nqx{i}", 0) for i in range(1, 4)]
    return tuple(integer(v, "nqx") if v > 0 else n for v, n in zip(values, dims))


def _settings(system, functional):
    # PW/src/input.f90 exx_iosys and XClib/dft_setting_routines.f90.
    wfc, rho = system.get("ecutwfc"), plane_wave_cutoff(system, "ecutrho")
    fock = number(system.get("ecutfock", -1), "ecutfock")
    if fock <= 0:
        fock = min(rho, 4 * wfc) if rho and wfc else None
    scheme = str(system.get("exxdiv_treatment", "gygi-baldereschi")).lower()
    if scheme in ("gygi-bald", "g-b"):
        scheme = "gygi-baldereschi"
    result = dict(ecutfock=fock, exxdiv_treatment=scheme,
                  x_gamma_extrapolation=system.get("x_gamma_extrapolation", True))
    defaults = {"PBE0": (.25, 0.), "HSE": (.25, .106)}.get(functional, (None, None))
    for key, default in zip(("exx_fraction", "screening_parameter"), defaults):
        value = number(system.get(key, -1), key)
        result[key] = default if value < 0 else value
    for key in ("ecutvcut", "yukawa", "localization_thr"):
        result[key] = max(number(system.get(key, 0), key), 0.)
    return result


_EXCHANGE_KEYS = frozenset(_settings({}, "")) | {"nqx1", "nqx2", "nqx3", "ace", "n_proj"}


def explicit_exchange(system):
    """Use the same exchange fields for input matching and unpaired PW logs."""
    return not _EXCHANGE_KEYS.isdisjoint(system)


def _sampling(text, model):
    # The first ACE read indexes old files by k number, not by coordinates.
    _, _, _, unit, rows = k_card(text)
    points = tuple(tuple(number(x, "k 点") for x in row) for row, _ in rows)
    system = model["system"]
    flags = tuple(system.get(k, False) for k in
                  ("nosym", "noinv", "no_t_rev", "nosym_evc", "force_symmorphic"))
    extra = None
    if re.search(r"^\s*ADDITIONAL_K_POINTS\b", text, re.I | re.M):
        from .phonon_inputs import _parse
        name, lines = _parse(text)[1]["ADDITIONAL_K_POINTS"]
        extra = name, tuple(tuple(number(v, "附加 k 点") for v in line.split()) for line in lines)
    return unit, points, flags, extra


def check_exchange(left_text, right_text, *, offline=False, left_root=None, right_root=None,
                   restart=True, models=None):
    """Compare the actual model. Only running a child needs compatible ACE files."""
    texts = left_text, right_text
    models = models or tuple(map(parse_namelists, texts))
    systems = [m.get("system", {}) for m in models]
    names = [_functional(s.get("input_dft", "")) for s in systems]
    if not all(names) and not (offline and names[0] == names[1]):
        roots = left_root, right_root
        try:
            paths = [_pseudos(t, m, root) for t, m, root in zip(texts, models, roots)]
            # An explicit override may equal the inherited functional only
            # when the original species really point to the same UPFs.
            if names[0] != names[1] and ([digest(p) for p in paths[0]] != [digest(p) for p in paths[1]]):
                raise ValueError("不能将不同赝势的显式 input_dft 与继承设置视为相同")
            names = [name or _inherited(files) for name, files in zip(names, paths)]
        except OSError:
            if names[0] != names[1]:
                raise ValueError("缺少 UPF，无法核对显式 input_dft 与继承设置") from None
    if names[0] != names[1]:
        raise ValueError(f"input_dft 的有效泛函不一致（{names[0] or '未确认'} / {names[1] or '未确认'}）")
    hybrid = is_hybrid(names[0])
    if not hybrid and names[0]:
        return False
    # For templates with unavailable UPFs, still catch explicit EXX edits.
    left, right = (_settings(s, names[0]) for s in systems)
    for key, x in left.items():
        if x != right[key]:
            raise ValueError(f"交换参数 {key} 不一致（{x} / {right[key]}）")
    if hybrid or any(f"nqx{i}" in s for i in (1, 2, 3) for s in systems):
        grids = [exchange_grid(t, s) for t, s in zip(texts, systems)]
        if grids[0] != grids[1]:
            raise ValueError(f"EXX 交换网格 nqx 不一致（{grids[0]} / {grids[1]}），请核对 SCF 与后续设置")
    if hybrid and restart:
        if any(None in grid for grid in grids):
            raise ValueError("多点显式混合泛函计算需要明确给出与采样相容的 nqx1、nqx2 和 nqx3")
        if any(s.get("ace", True) is False for s in systems):
            raise ValueError("QE 7.5 混合泛函后续计算需要 SCF 保存的 ACE 势，不能用 ace=.false. 继续")
        # exx.f90 sizes xi by nbndproj, but pw_restart_new writes nbnd
        # columns. The file header cannot prove a reduced projector count.
        projected = systems[0].get("n_proj", 0)
        if projected and "nbnd" in systems[0] and projected != systems[0]["nbnd"]:
            raise ValueError("SCF 的 n_proj 与 nbnd 不同，不能按完整 ACE 文件自动续算。"
                             "请采用 n_proj=0 或与实际 nbnd 相同的值")
        if _sampling(left_text, models[0]) != _sampling(right_text, models[1]):
            raise ValueError("QE 7.5 按 k 点序号读取混合泛函 ACE 势。当前网格、顺序或对称约化已变，"
                             "不能直接沿用。请先按目标积分网格运行 SCF。另选路径可用经验证的 Wannier 插值。")
    return hybrid


def report_exchange(text, model, headers):
    """Preview the requested grid. QE can adjust it in exx_grid_init."""
    system = model["system"]
    name = _functional(system.get("input_dft", ""))
    if not (is_hybrid(name) if name else any(is_hybrid(a.get("functional", "")) for _, _, a in headers)):
        return
    grid = exchange_grid(text, system)
    if None in grid:
        print(" 混合泛函路径没有自动积分网格，不能直接用原 SCF 的 ACE 势计算另一条路径。", file=sys.stderr)
        return
    if math.prod(grid) > 2**31 - 1:
        raise ValueError("EXX 交换网格总点数超出 QE 默认整数范围")
    mesh = _grid(text)
    if None not in mesh and any(q > n for q, n in zip(grid, mesh)):
        raise ValueError(f"交换网格 {grid} 超过积分网格 {mesh}，请检查 nqx")
    print(f" EXX 请求的交换网格为 {grid}。请核对 PW 输出的实际网格并检查交换采样收敛性。", file=sys.stderr)
    if None not in mesh and grid != mesh:
        print(f" 交换网格与 k 网格 {mesh} 不同，QE 可能调整不相容的网格。", file=sys.stderr)
