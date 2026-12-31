"""Small QE 7.5 records for testing file handoffs without launching executables."""
from itertools import product
import math
import struct

BOHR = .529177210903
AMU_RY = 1.66053906660e-27 / (2 * 9.1093837015e-31)


def record(payload):
    size = struct.pack('<i', len(payload))
    return size + payload + size


def density(spins=1):
    return (record(struct.pack('<3i', 0, 1, spins)) + record(bytes(72))
            + record(bytes(12)) + spins * record(bytes(16)))


def wave(ik=1, point=(0., 0., 0.), spin=1, nbnd=4, npol=1):
    return (record(struct.pack('<i3diid', ik, *point, spin, 0, 1.))
            + record(struct.pack('<4i', 1, 1, npol, nbnd)) + record(bytes(72))
            + record(bytes(12)) + nbnd * record(bytes(16*npol)))


def silicon_save(saved, lsda=False, *, prefix="silicon", stage="scf"):
    saved.mkdir(parents=True, exist_ok=True)
    a = 5.4 / BOHR
    spin = str(lsda).lower()
    bands = '<nbnd_up>4</nbnd_up><nbnd_dw>4</nbnd_dw>' if lsda else '<nbnd>4</nbnd>'
    grid = '<k_points_IBZ><monkhorst_pack nk1="2" nk2="2" nk3="2" k1="0" k2="0" k3="0"/></k_points_IBZ>' if stage == "scf" else ""
    levels = ('<eigenvalues>.01 .02 .03 .04</eigenvalues><occupations>1 1 1 1</occupations>'
              if not lsda else '')
    points = [(0., 0., 0.), (.5, .5, .5), (1., 0., 0.)]
    ks = []
    for ik, (k, multiplicity) in enumerate(zip(points, (1, 4, 3)), 1):
        coords = ' '.join(map(str, k))
        weight = multiplicity / (8 if lsda else 4)
        ks.append(f'<ks_energies><k_point weight="{weight}">{coords}</k_point>{levels}</ks_energies>')
        for channel, tag in enumerate(('up', 'dw') if lsda else ('',), 1):
            vector = tuple(v * math.tau / a for v in k)
            (saved / f'wfc{tag}{ik}.dat').write_bytes(wave(ik, vector, channel))
    (saved / 'data-file-schema.xml').write_text(f"""<espresso>
<input><control_variables><prefix>{prefix}</prefix><calculation>{stage}</calculation></control_variables>
<atomic_species><species name="Si"><pseudo_file>Si.upf</pseudo_file></species></atomic_species>
<atomic_structure alat="{a}"><atomic_positions>
<atom name="Si">0 0 0</atom><atom name="Si">{a/4} {a/4} {a/4}</atom></atomic_positions>
<cell><a1>0 {a/2} {a/2}</a1><a2>{a/2} 0 {a/2}</a2><a3>{a/2} {a/2} 0</a3></cell></atomic_structure>
<basis><ecutwfc>10</ecutwfc></basis>
{grid}</input>
<output><atomic_structure alat="{a}"/><dft><functional>PBE</functional></dft>
<basis_set><gamma_only>false</gamma_only></basis_set>
<band_structure><lsda>{spin}</lsda><noncolin>false</noncolin><spinorbit>false</spinorbit>
{bands}<nelec>8</nelec><nks>3</nks><occupations_kind>fixed</occupations_kind>
{''.join(ks)}</band_structure></output></espresso>""")
    if stage == 'scf':
        (saved / 'charge-density.dat').write_bytes(density(2 if lsda else 1))


def silicon_force():
    header = (f"1 2 0 {5.4/BOHR} 0 0 0 0 0\n0 .5 .5\n.5 0 .5\n.5 .5 0\n"
              f"1 'Si' {28.085*AMU_RY}\n1 1 0 0 0\n2 1 .25 .25 .25\nF\n4 4 4\n")
    cells = ''.join(f"{i} {j} {k} 0.0\n" for k, j, i in product(range(1, 5), repeat=3))
    axes, atoms = range(1, 4), range(1, 3)
    return header + ''.join(f"{a} {b} {i} {j}\n" + cells for a, b, i, j in product(axes, axes, atoms, atoms))


def silicon_modes(molden, *, ph_log=None):
    """Diatomic [111] stretch or one adsorbate over a fixed silicon atom."""
    import numpy as np
    if ph_log:
        frequencies = [0, 0, 0, 101., 202., 303.]
        basis = np.eye(6)
    else:
        frequencies = [-.01, 0, 0, 0, 0, 123.5]
        # Three translations, two rotations perpendicular to [111], one stretch.
        relative = np.array([[1., -1., 0.], [1., 1., -2.], [1., 1., 1.]])
        basis = np.block([[np.eye(3), np.eye(3)], [relative, -relative]])
        basis /= np.linalg.norm(basis, axis=1)[:, None]
    atoms = ["Si 0 0 0", "Si " + " ".join([str(1.35 / BOHR)] * 3)]
    mold = ["[Molden Format]", "[FREQ]", *(str(max(0, f)) for f in frequencies),
            "[FR-COORD]", *atoms, "[FR-NORM-COORD]"]
    rows = ["Diagonalizing the dynamical matrix", "q = 0 0 0", "********"]
    header = [f"freq ({i}) = {f*.0299792458:.8f} [THz] = {f:.6f} [cm-1]"
              for i, f in enumerate(frequencies, 1)]
    if ph_log:
        ph_log.write_text(f"""Program PHONON
Calculation of q = 0 0 0
number of atoms/cell = 2
lattice parameter (alat) = {5.4/BOHR}
a(1) = (0 .5 .5)
a(2) = (.5 0 .5)
a(3) = (.5 .5 0)
Atoms inside the unit cell:
1 Si 28.085 tau(1) = (0 0 0)
2 Si 28.085 tau(2) = (.25 .25 .25)
Computing dynamical matrix for
q = 0 0 0
Representation 1 3 modes - Not done in this run
Representation 2 3 modes - To be done
Compute atoms : 2,
""" + "\n".join(rows + header + ["********", "JOB DONE."]) + "\n")
    for i, vector in enumerate(basis):
        mold.append(f"vibration {i+1}")
        rows.append(header[i])
        for atom in vector.reshape(2, 3):
            mold.append(" ".join(f"{x:.5f}" for x in atom))
            rows.append("(" + " ".join(f"{x:.6f} 0" for x in atom) + ")")
    modes = molden.with_name("dynmat.out") if molden.name == "dynmat.mold" else molden.with_suffix(".dynmat.modes")
    modes.write_text("\n".join(rows + ["********"]) + "\n")
    molden.write_text("\n".join(mold) + "\n")
