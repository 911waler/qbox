"""QE 7 projection, path, PDOS and workflow contracts, without running QE."""
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from qbox.io.fatband import complete_nbnd, mesh_size, path_vertices, prepare
from qbox.io.wannier_inputs import parse_namelists
from qbox.postprocess.fatband import (
    RY_TO_EV, band_edges, mesh_dos, orbital_groups, path_axis, read_projections, render_pair, load_run,
)
from qbox.postprocess.fatband_plot import averaged_weights

SCF = """&CONTROL calculation='scf', prefix='silicon', outdir='./old', pseudo_dir='./pp' /
&SYSTEM ibrav=2, celldm(1)=10.26, nat=2, ntyp=1, ecutwfc=20 /
&ELECTRONS conv_thr=1.d-8 /
ATOMIC_SPECIES
Si 28.085 Si.UPF
ATOMIC_POSITIONS crystal
Si 0 0 0
Si 0.25 0.25 0.25
K_POINTS automatic
 3 1 1 0 0 0
! keep this line
"""
BANDS = """K_POINTS {crystal_b}
2
0 0 0 2 ! GAMMA
0.5 0 0.5 1 ! X
"""
LOG = """state #   1: atom   1 (Si ), wfc  1 (l=0 m= 1)
state #   2: atom   2 (Si ), wfc  2 (l=1 j=1.5 m_j=-1.5)
JOB DONE.
"""


def projections(spins=1):
    header = (f'<PROJECTIONS><HEADER NUMBER_OF_BANDS="2" NUMBER_OF_K-POINTS="3" '
              f'NUMBER_OF_SPIN_COMPONENTS="{spins}" NUMBER_OF_ATOMIC_WFC="2" '
              'NUMBER_OF_ELECTRONS="2"/><EIGENSTATES>')
    blocks = []
    for spin in range(1, spins + 1):
        for k in range(3):
            blocks.append(f"""<K-POINT Weight="0.333333333">{-k * .5} 0 0</K-POINT>
                <E>{-.10 + .01 * k} {spin * .1 + .02 * k}</E>
                <PROJS>
                <ATOMIC_WFC index="1" spin="{spin}">.3 -.4  0 -.6</ATOMIC_WFC>
                <ATOMIC_WFC index="2" spin="{spin}">.5 0  .1 .2</ATOMIC_WFC>
                </PROJS>""")
    return header + "".join(blocks) + "</EIGENSTATES></PROJECTIONS>"


def mesh_projections(xml):
    # FCC reciprocal vector b1=(-1,-1,1) in 2pi/alat units.
    points = iter(("0 0 0", "-0.333333333 -0.333333333 0.333333333",
                   "0.333333333 0.333333333 -0.333333333"))
    return re.sub(r'(?<=>)[^<>]+(?=</K-POINT>)', lambda _: next(points), xml)


class FatbandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = self.root / "tables" / "current"
        env = patch.dict(os.environ, QBOX_PSEUDO_ROOT=str(self.library), QBOX_SOC_PSEUDO_DIR="")
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        Path("pp").mkdir()
        Path("pp/Si.UPF").write_text('<PP_HEADER element="Si" z_valence="4" has_so="F"/>')
        self.source = self.root / "si.scf.in"
        self.source.write_text(SCF)
        self.template = self.root / "path.in"
        self.template.write_text(BANDS)
        self.run = self.root / "run"
        self.run.mkdir()
        self.log = self.run / "projwfc.out"
        self.log.write_text(LOG)
        self.xml = self.root / "proj.xml"

    def read(self, xml=None, selection=""):
        self.xml.write_text(xml or projections())
        return read_projections(self.xml, *orbital_groups(self.log, selection), 3)

    def test_prepare_isolated_inputs_with_trailing_card_and_mesh(self):
        self.source.write_text(SCF + "HUBBARD (ortho-atomic)\nU Si-3p 1.0\n")
        before = self.source.read_bytes()
        prepare(self.run, self.source, self.template, True)
        (self.run / "scf.out").write_text("number of Kohn-Sham states= 4\n")
        complete_nbnd(self.run)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(self.template.read_text(), BANDS)
        for name in ("scf", "bands", "mesh"):
            text = (self.run / f"{name}.in").read_text()
            control = parse_namelists(text)["control"]
            self.assertEqual(control["outdir"], str(self.run / "tmp"))
            self.assertEqual(control["pseudo_dir"], "./pp")
            self.assertIn("U Si-3p 1.0", text)
            if name != "scf":
                self.assertEqual(parse_namelists(text)["system"]["nbnd"], 12)
        self.assertEqual(mesh_size((self.run / "mesh.in").read_text()), 3)
        self.assertIn(BANDS, (self.run / "bands.in").read_text())
        self.assertFalse(parse_namelists((self.run / "projwfc.in").read_text())["projwfc"]["lsym"])

    def test_auto_path_and_template_nbnd(self):
        prepare(self.run, self.source, "")
        vertices, _ = path_vertices((self.run / "bands.in").read_text())
        self.assertGreater(vertices[-1][0], 10)
        self.template.write_text("&SYSTEM nbnd=21 /\n" + BANDS)
        other = self.root / "other"
        other.mkdir()
        prepare(other, self.source, self.template, True)
        complete_nbnd(other)
        self.assertEqual(parse_namelists((other / "mesh.in").read_text())["system"]["nbnd"], 21)

    def test_break_is_not_integrated_or_connected(self):
        path = BANDS.replace("\n2\n", "\n4\n").replace("1 ! X", "0 ! X\n0 0 .5 2 ! L\n0 0 0 1 ! GAMMA")
        vertices, breaks = path_vertices(path)
        x, ticks, names, segments = path_axis(np.array([[i, 0, 0] for i in range(6)]), vertices, breaks)
        np.testing.assert_allclose(x, [0, 1, 2, 2, 3, 4])
        self.assertEqual(names[1], "X|L")
        self.assertEqual(segments, [slice(0, 3), slice(3, 6)])

    def test_complex_modulus_groups_and_spin_order(self):
        data = self.read(projections(2), "Si:s,#2:p,all=#1-2+Si:s")
        np.testing.assert_allclose(data.weights[:, 1, 1], [[.25, .36], [.25, .05], [.5, .41]])
        np.testing.assert_allclose(data.total, data.weights[2])
        self.assertAlmostEqual(data.energies[1, 1, 1], .22 * RY_TO_EV)
        self.assertIsNone(band_edges(data, {}))
        with self.assertRaises(ValueError):
            self.read(selection="Si:d")

    def test_damaged_projections_cannot_produce_a_plot(self):
        xml = projections()
        for corrupted in (xml.replace('index="2"', 'index="1"', 1),
                          xml.replace(".3 -.4", "nan -.4", 1), xml.replace(".3 -.4", "0", 1),
                          xml.replace('K-POINTS="3"', 'K-POINTS="9"'),
                          xml.replace('spin="1"', 'spin="2"', 1)):
            with self.assertRaises(ValueError):
                self.read(corrupted)

    def test_fixed_gap_and_display_only_degeneracy_average(self):
        data = self.read()
        self.assertEqual(band_edges(data, {}), {"VBM": (0, 2, 0), "CBM": (0, 0, 1)})
        self.assertIsNone(band_edges(data, {"occupations": "smearing"}))
        self.assertIsNone(band_edges(data, {"noncolin": True}))
        data.energies[0, 0, 1] = data.energies[0, 0, 0] + .00009
        self.assertIsNone(band_edges(data, {}))
        display = averaged_weights(data.weights[:, 0], data.energies[0])
        np.testing.assert_allclose(display[0, 0], [.305, .305])
        np.testing.assert_allclose(data.weights[0, 0, 0], [.25, .36])

    def test_pdos_normalization_and_grid_validation(self):
        for ns, spinor, count in ((1, False, 4), (1, True, 2), (2, False, 2)):
            data = self.read(projections(ns))
            grid, dos = mesh_dos(data, spinor)
            np.testing.assert_allclose(dos[:, 0].sum(axis=1) * .005, count)
            np.testing.assert_allclose(dos[:, 1], dos[:, 2:].sum(axis=1), atol=1e-12)
            data.k_weights[0, 0] = 0
            with self.assertRaises(ValueError):
                mesh_dos(data, spinor)
        with self.assertRaises(ValueError):
            mesh_size(BANDS)

    def full_pseudos(self):
        pp = self.root / "full potentials"
        pp.mkdir()
        (pp / "Si.rel.upf").write_text('<PP_HEADER element="Si " z_valence="4" has_so="T" relativistic="full"/>')
        return pp

    def soc_library(self, shared=False):
        pp = self.library.parent / "soc/current" if shared else self.library / "QE/SOC"
        pp.mkdir(parents=True)
        (pp / "FR-Si.upf").write_text(
            '<PP_HEADER element="Si" z_valence="4" relativistic="full" functional="PBE" has_so="T"/>')
        return pp

    def test_auto_soc_pair_replaces_scalar_species_in_every_pw_input(self):
        pp = self.soc_library(shared=True)
        scalar = self.root / "scalar"
        scalar.mkdir()
        (scalar / "Si.UPF").write_text('<PP_HEADER element="Si" has_so="F"/>')
        original = SCF.replace("./pp", str(scalar)).replace("Si 28.085 Si.UPF", "Si1 28.085 Si.UPF ! keep")
        original = original.replace("\nSi 0", "\nSi1 0")
        self.source.write_text(original)
        with patch("qbox.io.fatband.read_text", side_effect=AssertionError("unexpected prompt")):
            prepare(self.run, self.source, self.template, mode="both", interactive=True)
        for variant in ("noSOC", "SOC"):
            for stage in ("scf", "mesh", "bands"):
                text = (self.run / variant / f"{stage}.in").read_text()
                self.assertIn("Si1 28.085 FR-Si.upf ! keep", text)
                self.assertEqual(parse_namelists(text)["control"]["pseudo_dir"], str(pp))
        self.assertEqual(self.source.read_text(), original)

    def test_auto_soc_on_and_input_soc_use_portable_table_but_off_never_switches(self):
        pp = self.soc_library()
        for mode in ("on", "input", "off"):
            target = self.run / mode
            target.mkdir()
            self.source.write_text(SCF.replace("nat=2", "nat=2, noncolin=.true., lspinorb=.true.")
                                   if mode == "input" else SCF)
            prepare(target, self.source, self.template, mode=mode)
            text = (target / "scf.in").read_text()
            self.assertEqual(parse_namelists(text)["control"]["pseudo_dir"],
                             "./pp" if mode == "off" else str(pp))
            self.assertIn("Si.UPF" if mode == "off" else "FR-Si.upf", text)

    def test_named_full_and_explicit_override_take_precedence_over_default(self):
        self.soc_library()
        named = self.full_pseudos()
        self.source.write_text(SCF.replace("./pp", str(named)).replace("Si.UPF", "Si.rel.upf"))
        prepare(self.run, self.source, self.template, mode="on")
        self.assertIn("Si.rel.upf", (self.run / "scf.in").read_text())
        override = self.root / "explicit"
        override.mkdir()
        (override / "other.UPF").write_bytes((named / "Si.rel.upf").read_bytes())
        prepare(override, self.source, self.template, mode="on", pseudo_dir=override)
        self.assertIn("other.UPF", (override / "scf.in").read_text())
        with self.assertRaisesRegex(ValueError, "目录不存在"):
            prepare(self.run, self.source, self.template, mode="both", pseudo_dir=self.root / "typo")

    def test_auto_soc_rejects_incomplete_or_ambiguous_table_before_launch(self):
        pp = self.soc_library()
        (pp / "also.UPF").write_bytes((pp / "FR-Si.upf").read_bytes())
        with self.assertRaisesRegex(ValueError, "唯一"):
            prepare(self.run, self.source, self.template, mode="on")
        self.source.write_text(SCF.replace("ntyp=1", "ntyp=2").replace(
            "Si 28.085 Si.UPF", "Si 28.085 Si.UPF\nO 16 O.upf"))
        (pp / "also.UPF").write_text('<PP_HEADER element="O" relativistic="scalar" has_so="T"/>')
        with self.assertRaisesRegex(ValueError, "O .*全相对论"):
            prepare(self.run, self.source, self.template, mode="both")
        self.assertFalse((self.run / "noSOC").exists())

    def test_cif_soc_only_table_resolves_relative_override_and_cutoffs_before_pw(self):
        pp = self.soc_library()
        self.assertFalse((self.library / "QE/SSSP").exists())
        (pp / "oxygen.UPF").write_text('<PP_HEADER element="O" has_so="T"/>')
        (pp / "library.json").write_text("{}")
        hints = {element: dict(sha256=hashlib.sha256((pp / filename).read_bytes()).hexdigest(),
                               ecutwfc_ry=cutoff)
                 for element, filename, cutoff in (("Si", "FR-Si.upf", 36), ("O", "oxygen.UPF", 84))}
        (pp / "cutoffs.json").write_text(json.dumps(dict(elements=hints)))
        script = r"""
            QBOX_TEST_MODE=1 source "$1" || exit
            PWIN_SOC_PROJECT="$PWD"
            PWIN_SOC_INTERACTIVE=0
            cd run || exit
            ntyp=2; atmtype=([1]=Si [2]=O)
            declare -A pwin_soc_files
            qe_load_soc_pseudos || exit
            pseudolib=SOC
            pseudo_dir_by_lib SOC
            pseudo_file_by_lib SOC 14
            pseudo_file_by_lib SOC 8
            default_cutoffs_from_pseudos 35 400
        """
        env = dict(os.environ, QBOX_PYTHON=sys.executable, QBOX_SOC_PSEUDO_DIR=str(pp.relative_to(self.root)),
                   QBOX_PSEUDO_ROOT="")
        result = subprocess.run(["bash", "-c", script, "test-soc", str(ROOT / "qbox")], env=env,
                                cwd=self.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [str(pp), "FR-Si.upf", "oxygen.UPF", "84 336"])
        (pp / "FR-Si.upf").write_text('<PP_HEADER element="Si" has_so="T"/>')
        with self.assertRaisesRegex(ValueError, "校验失败"):
            prepare(self.run, self.source, self.template, mode="on")

    def test_auto_soc_does_not_silently_substitute_a_different_functional(self):
        self.soc_library()
        self.source.write_text(SCF.replace("nat=2", "nat=2, input_dft='PBEsol'"))
        with self.assertRaisesRegex(ValueError, "泛函不同"):
            prepare(self.run, self.source, self.template, mode="on")

    def test_missing_element_allows_interactive_replacement_once(self):
        auto = self.soc_library()
        (auto / "FR-Si.upf").unlink()
        pp = self.full_pseudos()
        with patch("qbox.io.fatband.read_text", return_value=str(pp)) as prompt:
            prepare(self.run, self.source, self.template, mode="on", interactive=True)
        prompt.assert_called_once()
        self.assertIn("Si.rel.upf", (self.run / "scf.in").read_text())

    def test_both_reuses_input_path_and_grid_and_scales_empty_bands(self):
        before = self.source.read_bytes()
        pp = self.full_pseudos()
        prepare(self.run, self.source, self.template, mode="both", pseudo_dir=pp)
        self.assertEqual(self.source.read_bytes(), before)
        off, on = self.run / "noSOC", self.run / "SOC"
        for branch, flag, n, expected in ((off, False, 4, 12), (on, True, 8, 24)):
            (branch / "scf.out").write_text(f"number of Kohn-Sham states= {n}\n")
            complete_nbnd(branch, off if flag else None)
            for stage in ("scf", "bands", "mesh"):
                text = (branch / f"{stage}.in").read_text()
                config = parse_namelists(text)
                self.assertIn("Si 28.085 Si.rel.upf", text)
                self.assertEqual(config["control"]["pseudo_dir"], str(pp))
                self.assertEqual(config["control"]["outdir"], str(branch / "tmp"))
                for field in ("noncolin", "lspinorb"):
                    self.assertIs(config["system"][field], flag)
                if stage != "scf":
                    self.assertEqual(config["system"]["nbnd"], expected)
            self.assertIn(BANDS, (branch / "bands.in").read_text())
            self.assertIn("3 1 1 0 0 0", (branch / "mesh.in").read_text())

    def test_single_soc_switches_respect_explicit_state_counts(self):
        self.template.write_text("&SYSTEM nbnd=10, noncolin=.false. /\n" + BANDS)
        prepare(self.run, self.source, self.template, mode="on", pseudo_dir=self.full_pseudos())
        self.assertEqual(parse_namelists((self.run / "bands.in").read_text())["system"]["nbnd"], 20)
        self.assertFalse((self.run / "mesh.in").exists())
        self.source.write_text(SCF.replace("nat=2", "nat=2, noncolin=.true., lspinorb=.true., nspin=4, nbnd=14"))
        off = self.root / "off"
        off.mkdir()
        prepare(off, self.source, self.template, mode="off")
        scf = parse_namelists((off / "scf.in").read_text())["system"]
        self.assertFalse(scf["noncolin"] or scf["lspinorb"])
        self.assertEqual((scf["nspin"], scf["nbnd"]), (1, 7))
        self.assertEqual(parse_namelists((off / "bands.in").read_text())["system"]["nbnd"], 10)

    def test_soc_fails_before_launch_on_scalar_or_ambiguous_potentials(self):
        pp = self.full_pseudos()
        self.source.write_text(SCF.replace("./pp", str(pp)))
        (pp / "Si.UPF").write_text('<PP_HEADER element="Si" has_so="F"/>')
        with self.assertRaisesRegex(ValueError, "全相对论"):
            prepare(self.run, self.source, self.template, mode="both")
        self.assertFalse((self.run / "noSOC").exists())
        (pp / "other.upf").write_bytes((pp / "Si.rel.upf").read_bytes())
        with self.assertRaisesRegex(ValueError, "唯一"):
            prepare(self.run, self.source, self.template, mode="on", pseudo_dir=pp)

    def test_magnetic_model_is_not_silently_discarded(self):
        self.source.write_text(SCF.replace("nat=2", "nat=2, nspin=2, starting_magnetization(1)=0.5"))
        with self.assertRaisesRegex(ValueError, "共线磁性"):
            prepare(self.run, self.source, self.template, mode="on", pseudo_dir=self.full_pseudos())

    def mock_pair(self):
        prepare(self.run, self.source, self.template, mode="both", pseudo_dir=self.full_pseudos())
        for branch in ("noSOC", "SOC"):
            root = self.run / branch
            for stage in ("scf", "mesh", "mesh_proj", "bands", "projwfc"):
                (root / f"{stage}.out").write_text(LOG)
            xml = projections()
            if branch == "SOC":
                xml = xml.replace('BANDS="2"', 'BANDS="4"')
                xml = re.sub(r"<E>(\S+) (\S+)</E>", r"<E>\1 \1 \2 \2</E>", xml)
                xml = xml.replace("</ATOMIC_WFC>", " 0.1 0 0.1 0</ATOMIC_WFC>")
            saved = root / "tmp/silicon.save"
            saved.mkdir()
            (saved / "atomic_proj.xml").write_text(xml)
            (root / "mesh.xml").write_text(mesh_projections(xml))

    def test_redraw_checks_each_branch_before_comparison(self):
        self.mock_pair()
        root = self.run / "noSOC"
        load_run(root, "")
        for file, old, new in (
                ("bands.in", "0.5 0 0.5", "0.5 0 0.25"),
                ("mesh.in", "3 1 1 0 0 0", "3 1 1 1 0 0"),
                ("mesh.in", "Si 0.25", "Si 0.20"),
                ("mesh.xml", "-0.333333333 -0.333333333 0.333333333", "0 0 0"),
                ("projwfc.in", "silicon", "germanium"),
                ("mesh_proj.in", "silicon", "germanium"),
                ("bands.out", "JOB DONE.", "JOB DONE.\nProgram PWSCF v.7.5\n"),
                ("scf.out", "JOB DONE.", "JOB DONE.\nError in routine electrons\n"),
                ("mesh.out", "JOB DONE.", "number of electrons = 4.00\nJOB DONE."),
                ("bands.out", "JOB DONE.", "number of Kohn-Sham states= 4\nJOB DONE."),
                ("bands.in", "ecutwfc=20", "ecutwfc=30")):
            with self.subTest(file=file, change=new):
                path = root / file
                original = path.read_text()
                self.assertIn(old, original)
                path.write_text(original.replace(old, new))
                try:
                    with self.assertRaises(ValueError):
                        load_run(root, "")
                finally:
                    path.write_text(original)

    def test_projectors_must_match_sites_even_when_groups_do_not_change(self):
        self.mock_pair()
        root = self.run / "noSOC"
        for file in ("projwfc.out", "mesh_proj.out"):
            (root / file).write_text(LOG.replace('atom   1 (Si', 'atom   1 (Ge'))
        with self.assertRaisesRegex(ValueError, "物种"):
            load_run(root, "")

    def test_projection_log_must_correspond_to_xml(self):
        self.mock_pair()
        root = self.run / "noSOC"
        lines = [LOG.split("JOB DONE.")[0]]
        for k in range(3):
            lines.append(f"k = {-k*.5} 0 0")
            for i, e in enumerate((-.10 + .01*k, .10 + .02*k), 1):
                lines.append(f"==== e({i:4}) = {e*RY_TO_EV:.5f} eV ====")
        lines.append("JOB DONE.")
        log = root / "projwfc.out"
        log.write_text("\n".join(lines))
        load_run(root, "")
        for old, new in (('-1.36057', '-1.30057'), ('-0.5 0 0', '-0.25 0 0'),
                         ('e(   2)', 'e(   1)')):
            with self.subTest(change=new):
                self.assertIn(old, "\n".join(lines))
                log.write_text("\n".join(lines).replace(old, new, 1))
                with self.assertRaises(ValueError):
                    load_run(root, "")

    def test_comparison_regroups_and_preserves_old_figure(self):
        self.mock_pair()
        old = self.run / "Fatband_PDOS_comparison.pdf"
        old.write_bytes(b"old")
        result = subprocess.run([str(ROOT / "qbox"), "--task", "41", "--plot-only", str(self.run),
                                 "--project", "Si:p,Si:s"], text=True, capture_output=True,
                                env=dict(os.environ, QBOX_PYTHON=sys.executable), timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        target, = self.run.glob("redraw-*")
        self.assertEqual(old.read_bytes(), b"old")
        report = json.loads((target / "comparison.json").read_text())
        self.assertFalse(report["noSOC"]["soc"])
        self.assertTrue(report["SOC"]["soc"])
        self.assertAlmostEqual(report["path_gap_SOC_minus_noSOC_eV"], 0.)
        for name in ("SOC", "noSOC"):
            self.assertEqual(report[name]["groups"], ["Si:p", "Si:s"])
            self.assertTrue((target / name / "pdos.csv").is_file())
        for suffix in ("png", "pdf", "svg"):
            self.assertGreater((target / f"Fatband_PDOS_comparison.{suffix}").stat().st_size, 100)

    def test_comparison_rejects_mismatches_and_incomplete_runs(self):
        self.mock_pair()
        on = self.run / "SOC"
        for filename, original, replacement in (
                ("mesh.xml", "0 0 0</K-POINT>", "0.6 0 0</K-POINT>"),
                ("bands.in", "! X", "! L"),
                ("scf.in", "ecutwfc=20", "ecutwfc=30"),
                ("mesh_proj.out", "JOB DONE.", "convergence NOT achieved")):
            with self.subTest(filename=filename):
                path = on / filename
                text = path.read_text()
                self.assertIn(original, text)
                path.write_text(text.replace(original, replacement))
                with self.assertRaises(ValueError):
                    render_pair(self.run, "")
                self.assertFalse((self.run / "Fatband_PDOS_comparison.png").exists())
                path.write_text(text)

    def test_numeric_menu_stops_on_failed_soc_branch_without_plotting(self):
        pp = self.full_pseudos()
        script = r"""
            QBOX_TEST_MODE=1 source "$1" || exit
            qe_ensure_runtime_for() { return 0; }
            # These tests isolate interactive dispatch and stop-on-error.
            # PW binary checkpoint verification has separate fixture coverage.
            qe_run_pw_stage() {
                qe_run_stage "$1" "$2" "$3" qe_output_success "$3" -- mpirun -np "$4" pw.x -in "$5"
            }
            qe_report_compute_resources() { :; }
            mpirun() {
                echo "$5" >> stages
                case "$5" in
                    */noSOC/scf.in) echo "number of Kohn-Sham states= 4";;
                    */noSOC/mesh_proj.in) mkdir -p FATBAND/si/noSOC/tmp/silicon.save
                        touch FATBAND/si/noSOC/tmp/silicon.save/atomic_proj.xml;;
                    */SOC/scf.in) echo "convergence NOT achieved";;
                esac
                echo "JOB DONE."
            }
            QBOX_FATBAND_BANDS=path.in qe_main 41 si.scf.in
        """
        env = dict(os.environ, QBOX_PYTHON=sys.executable, QBOX_SOC_PSEUDO_DIR=str(pp))
        result = subprocess.run(["bash", "-c", script, "test-fatband", str(ROOT / "qbox")],
                                cwd=self.root, env=env, input="0\n3\n1\n", text=True,
                                capture_output=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("1) 不开启 SOC", result.stdout)
        self.assertIn("2) 开启 SOC", result.stdout)
        self.assertIn("3) 关闭和开启 SOC 都计算", result.stdout)
        self.assertIn("请输入 1、2 或 3", result.stderr)
        self.assertIn("scf 失败", result.stderr)
        self.assertNotIn("同时计算均匀网格 PDOS", result.stdout)
        self.assertEqual((self.root / "stages").read_text().splitlines(),
                         [f"FATBAND/si/noSOC/{stage}.in" for stage in
                          ("scf", "mesh", "mesh_proj", "bands", "projwfc")] + ["FATBAND/si/SOC/scf.in"])
        self.assertFalse((self.root / "FATBAND/si/comparison.json").exists())

    def test_failed_band_stage_stops_projection_and_keeps_old_run(self):
        previous = self.root / "FATBAND/si"
        previous.mkdir(parents=True)
        (previous / "fatband.csv").write_text("old")
        script = r"""
            QBOX_TEST_MODE=1 source "$1" || exit
            qe_ensure_runtime_for() { return 0; }
            # These tests isolate interactive dispatch and stop-on-error.
            # PW binary checkpoint verification has separate fixture coverage.
            qe_run_pw_stage() {
                qe_run_stage "$1" "$2" "$3" qe_output_success "$3" -- mpirun -np "$4" pw.x -in "$5"
            }
            mpirun() {
                echo "$5" >> stages
                case "$5" in
                    */scf.in) echo "number of Kohn-Sham states= 4";;
                    */bands.in) echo "eigenvalues not converged";;
                esac
                echo "JOB DONE."
            }
            QBOX_TASK_ID=41 QBOX_FATBAND_NP=1 QBOX_FATBAND_BANDS=path.in qe_main si.scf.in
        """
        result = subprocess.run(["bash", "-c", script, "test-fatband", str(ROOT / "qbox")],
                                cwd=self.root, env=dict(os.environ, QBOX_PYTHON=sys.executable),
                                text=True, capture_output=True, timeout=45)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bands 失败", result.stderr)
        self.assertEqual([Path(f).name for f in (self.root / "stages").read_text().splitlines()],
                         ["scf.in", "bands.in"])
        self.assertEqual((previous / "fatband.csv").read_text(), "old")

    def test_public_redraw_writes_raw_weights_edges_and_pdos_without_qe(self):
        prepare(self.run, self.source, self.template, True)
        for stage in ("scf", "mesh", "bands", "mesh_proj"):
            (self.run / f"{stage}.out").write_text(LOG)
        saved = self.run / "tmp/silicon.save"
        saved.mkdir()
        (saved / "atomic_proj.xml").write_text(projections())
        (self.run / "mesh.xml").write_text(mesh_projections(projections()))
        result = subprocess.run([str(ROOT / "qbox"), "--task", "fatband", "--plot-only", str(self.run)],
                                env=dict(os.environ, QBOX_PYTHON=sys.executable), capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ("fatband.png", "fatband.pdf", "pdos.csv"):
            self.assertGreater((self.run / name).stat().st_size, 100)
        self.assertEqual(json.loads((self.run / "summary.json").read_text())["reference"], "mid")
        rows = list(csv.DictReader((self.run / "band_edges.csv").read_text().splitlines()))
        self.assertAlmostEqual(float(rows[0]["Si:s_fraction"]), .5)
        self.assertAlmostEqual(float(rows[0]["relative_eV"]), -float(rows[1]["relative_eV"]))


if __name__ == "__main__":
    unittest.main()
