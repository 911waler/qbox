"""PW nbnd is per spin channel. Keep the ground-state basis as a lower bound."""
import math
import sys

from .qe_values import integer, nint, number


# Modules/read_namelists.f90 and PW/src/input.f90 distinguish -1 from unset.
UNSET_MAGNETIZATION = -10000


def total_moment(system):
    value = number(system.get("tot_magnetization", UNSET_MAGNETIZATION), "总磁矩")
    return None if value == UNSET_MAGNETIZATION else value


def scalar_filling(nelec):
    """One scalar band takes two electrons, including fractional UPF charges."""
    if abs(nelec - round(nelec)) >= 1e-8:
        return "fractional"
    return "odd" if round(nelec) % 2 else "even"


def uses_spinors(system):
    return system.get("nspin") == 4 or bool(system.get("noncolin"))


def magnetic_model(system):
    """Spin fields and constraints must survive disabling spin-orbit coupling."""
    if (system.get("nspin") == 2 or total_moment(system) is not None or system.get("lforcet")
            or str(system.get("constrained_magnetization", "none")).strip().lower() != "none"):
        return True
    for key, value in system.items():
        if key.startswith("b_field(") and value:
            return True
        if key.startswith("starting_magnetization(") and value not in (0, UNSET_MAGNETIZATION):
            if "ntyp" not in system or int(key.partition("(")[2][:-1]) <= system["ntyp"]:
                return True
    return False


def unpaired_spinor(system, nelec):
    """Without magnetism a time-reversal invariant insulator requires pairs."""
    return uses_spinors(system) and scalar_filling(nelec) == "odd" and not magnetic_model(system)


def requires_partial_filling(system, nelec, *, scf=False):
    """Unconstrained LSDA SCF needs a Fermi level, even at integer N."""
    filling = scalar_filling(nelec)
    if uses_spinors(system):
        return filling == "fractional" or unpaired_spinor(system, nelec)
    if system.get("nspin", 1) == 2:
        return scf and total_moment(system) is None
    return filling != "even"


def occupied_count(system, nelec):
    # A noncollinear spinor band holds one electron. For LSDA nbnd is per spin.
    if uses_spinors(system) or system.get("lspinorb"):
        occupied = nelec
    elif system.get("nspin") == 2:
        moment = total_moment(system)
        occupied = (nelec + abs(moment)) / 2 if moment is not None else nelec
    else:
        occupied = nelec / 2
    return math.ceil(occupied - 1e-8)


def default_pw_bands(system, nelec):
    """QE 7.5 setup.f90:371 and electrons_base.f90:390, not a recommendation."""
    nelec = number(nelec, "XML 电子数")
    if nelec <= 0:
        raise ValueError("无法用非正电子数估计 PW 默认带数")
    spin = total_moment(system)
    integral = abs(nelec - round(nelec)) < 1e-8
    if spin is None:
        up = int(nelec + 1) // 2 if integral else nelec / 2
        down = nelec - up
    else:
        n = int(nelec) if integral and abs(spin - round(spin)) < 1e-8 else nelec
        up, down = (n + spin) / 2, (n - spin) / 2
    population = max(nelec / 2, up, down)
    count = nint(population)
    mode = str(system.get("occupations", "fixed")).lower()
    if mode == "smearing" or mode.startswith("tetrahedra"):
        count = max(count + 4, nint(1.2 * population))
    return 2 * count if uses_spinors(system) else count


def with_empty_bands(occupied, minimum=0, factor=None):
    if factor is None:
        return max(minimum, (3 * occupied + 1) // 2, occupied + 8)
    return max(minimum, math.ceil(occupied * factor), occupied + 1)


def recommended_bands(system, nelec):
    return with_empty_bands(occupied_count(system, nelec), system.get("nbnd", 0))


if __name__ == "__main__":
    try:
        electrons, minimum, factor, *magnetizations = sys.argv[1:]
        nelec = number(electrons, "电子数")
        ratio = number(factor, "空带系数") if factor else None
        if nelec <= 0 or (ratio is not None and ratio <= 0):
            raise ValueError("电子数及带数系数必须为正数")
        total = ""
        if magnetizations[:1] == ["--total"]:
            _, total, *magnetizations = magnetizations
        if total:
            from .pw_spin import bounded_total
            system = {"nspin": 2, "tot_magnetization": bounded_total(total, electrons)}
        else:
            values = [number(v, "初始磁矩") for v in magnetizations]
            system = {"nspin": 2 if any(values) else 1}
        occupied = occupied_count(system, nelec)
        print(with_empty_bands(occupied, integer(minimum or "0", "最低带数", 0), ratio))
    except (ValueError, OverflowError) as exc:
        sys.exit(f"无法估算带数：{exc}")
