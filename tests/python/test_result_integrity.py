"""Regression cases for plausible-looking, numerically wrong QE results."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from qbox.io import execution
from qbox.io.wannier_inputs import parse_namelists
from qbox.postprocess import band_plot, ldos_plot, optics_plot, pdos_plot


class ResultIntegrity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a = self.root / "unit.scf.in"
        self.b = self.root / "unit.nscf.in"
        self.save = self.root / "tmp/unit.save"
        self.save.mkdir(parents=True)
        self.out = self.root / "nscf.out"
        self.text = f"""&CONTROL prefix='unit', calculation='scf', outdir='{self.root}/tmp', pseudo_dir='{self.root}' /
&SYSTEM ibrav=1, A=6, nat=2, ntyp=2, tot_charge=1.d0, ecutwfc=50 /
ATOMIC_SPECIES
Si1 28 Si.UPF
O 16 O.UPF
ATOMIC_POSITIONS crystal
Si1 0 0 0
O 0.3 0.3 0.3
K_POINTS automatic
2 3 4 0 1 0
"""
        self.a.write_text(self.text)
        self.b.write_text(self.text.replace("'scf'", "'nscf'"))
        for label, z in (('Si', 4), ('O', 6)):
            (self.root / f"{label}.UPF").write_text(f'<PP_HEADER z_valence="{z}.0D0"/>')
        self.env = dict(os.environ, QBOX_PYTHON=sys.executable, QBOX_MENU="plain",
                        PYTHONPATH=str(ROOT / "src"))

    def run_cmd(self, *cmd):
        return subprocess.run(cmd, cwd=self.root, env=self.env, capture_output=True,
                              text=True, timeout=30)

    def test_native_lattice_and_sites(self):
        execution.validate_pair(self.a, self.b)
        for old, new in (("A=6", "A=7"), ("O 0.3", "O 0.2"), ("Si1 0", "O 0")):
            with self.subTest(change=new), self.assertRaises(ValueError):
                self.b.write_text(self.text.replace(old, new))
                execution.validate_pair(self.a, self.b)
        self.b.write_text(self.text.replace("O 0.3", "O 1.3"))
        execution.validate_pair(self.a, self.b)

    def test_changed_hubbard_model(self):
        self.a.write_text(self.text + "HUBBARD (ortho-atomic)\n U O-2p 3.0\n")
        self.b.write_text(self.a.read_text().replace("O-2p 3.0", "O-2p 5.0"))
        with self.assertRaises(ValueError):
            execution.validate_pair(self.a, self.b)

    def test_save_needs_density_correct_stage_and_complete_wavefunctions(self):
        def valid():
            self.out.write_text(f"Writing output to {self.save}\nJOB DONE.\n")
            return execution.saved(self.b, self.out, 'unit')
        self.assertFalse(valid())
        xml = self.save / 'data-file-schema.xml'
        full = ('<espresso><input><control_variables><prefix>unit</prefix><calculation>nscf</calculation>'
                '</control_variables></input><output><band_structure><nks>2</nks></band_structure></output></espresso>')
        xml.write_text(full)
        self.assertFalse(valid())
        (self.save / "charge-density.dat").write_bytes(b"charge")
        (self.save / "wfc1.dat").write_bytes(b"wfc")
        self.assertFalse(valid())
        (self.save / "wfc2.dat").write_bytes(b"wfc")
        # Placeholder binary data have no matching launch record.
        self.assertFalse(valid())
        for wrong in (full.replace("nscf", "bands"), full.replace("unit", "foreign"), full[:-10]):
            xml.write_text(wrong)
            self.assertFalse(valid())

    def test_wrong_plot_prefix_and_ambiguous_optical_sources(self):
        for stem in ("epsi", "epsr"):
            (self.root / f"{stem}_A.dat").write_text("1 2 3 4\n")
        self.assertEqual(optics_plot.find_pair(self.root, "B"), (None, None))
        self.assertTrue(all(optics_plot.find_pair(self.root, "")))
        for stem in ("epsi", "epsr"):
            (self.root / f"{stem}_B.dat").write_text("1 2 3 4\n")
        with self.assertRaises(SystemExit):
            optics_plot.find_pair(self.root, "")
        self.assertTrue(all(optics_plot.find_pair(self.root, "B")))

    def test_shell_plot_prefix_mismatch(self):
        result = self.run_cmd('bash', '-c', '''source "$1"
            echo data >epsr_A.dat; echo data >epsi_A.dat; echo data >A.pdos.ldos_boxes.dat
            qe_find_epsilon_plot_data_in_dir . B && exit 1
            qe_find_ldos_plot_data_in_dir . B && exit 2
            qe_find_ldos_plot_data_in_dir . A && qe_find_epsilon_plot_data_in_dir . A
        ''', "test", ROOT / "qbox")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_charge_species_label_and_no_partial_counts(self):
        result = self.run_cmd(sys.executable, "-m", "qbox.io.electron_count", self.a)
        self.assertEqual(result.stdout.strip(), "9", result.stderr)
        for damage in (self.text.replace("nat=2", "nat=3"), self.text.replace("Si1 0", "X1 0")):
            self.a.write_text(damage)
            result = self.run_cmd(sys.executable, "-m", "qbox.io.electron_count", self.a)
            self.assertNotEqual(result.returncode, 0)

    def test_scf2nscf_preserves_model_and_explicit_empty_bands(self):
        # 8 Si sites, 32 electrons and 32 occupied spinor bands.
        atoms = ''.join(f'Si {i/8} 0 0\n' for i in range(8))
        text = f"""&CONTROL calculation='scf', prefix='unit', pseudo_dir='{self.root}' /
&SYSTEM nat=8, ntyp=1, ibrav=1, A=12, noncolin=.true., lspinorb=.true., occupations='fixed' /
ATOMIC_SPECIES
Si 28 Si.UPF
ATOMIC_POSITIONS crystal
{atoms}K_POINTS automatic
2 3 4 0 1 0
"""
        (self.root / 'scf.out').write_text("number of electrons = 4\n")
        for extra, count in (('', 48), (', nbnd=100', 100)):
            with self.subTest(existing=extra):
                self.a.write_text(text.replace("A=12", "A=12" + extra))
                result = self.run_cmd(ROOT / 'qbox', '--task', '30', self.a.name)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                namelists = parse_namelists(self.b.read_text())
                self.assertEqual(namelists['control']['calculation'], "nscf")
                self.assertEqual(namelists['control']['prefix'], "unit")
                self.assertTrue(namelists['system']['lspinorb'])
                self.assertEqual(namelists['system']['nbnd'], count)
                self.assertIn('4 6 8 0 1 0', self.b.read_text())

    def test_fixed_edges_and_actual_occupations(self):
        self.out.write_text(" highest occupied, lowest unoccupied level (ev):  1.25   3.50\n")
        for read in (pdos_plot.read_fermi_energy, ldos_plot.read_fermi):
            self.assertEqual(read([self.out])[0], 2.375)
        self.assertEqual(band_plot.read_fermi_energy(self.out)[0], 2.375)
        spinor = """number of electrons = 2
Non magnetic calculation with spin-orbit
k = 0.0 0.0 0.0   bands (ev):
   -3.0000   1.2500   3.5000

occupation numbers
    1.0000   1.0000   0.0000
"""
        self.assertEqual(ldos_plot.estimate_edges_from_bands(spinor), (1.25, 3.5))
        self.assertIsNone(ldos_plot.estimate_edges_from_bands(spinor.split("occupation")[0]))
        self.out.write_text(spinor)
        self.assertEqual(pdos_plot.read_band_edges([self.out], 0.5)[:2], (1.25, 3.5))

    def band_sources(self, log):
        scf, path = self.root / "unit.scf.in", self.root / "unit.bands.in"
        scf.write_text("&CONTROL prefix='unit' /\n&SYSTEM nspin=1 /\n")
        path.write_text(scf.read_text() + "K_POINTS crystal\n2\n0 0 0 1\n.5 0 0 1\n")
        band_log = self.root / "band.out"
        band_log.write_text("number of electrons = 2\nJOB DONE.\n")
        return patch.object(band_plot, "checked_sources", return_value=(scf, log, path, band_log))

    def test_band_reference_uses_final_scf_and_keeps_vbm_at_homo(self):
        self.out.write_text("the Fermi energy is  2.0 ev\nthe Fermi energy is  3.0 ev\n")
        self.assertEqual(band_plot.read_fermi_energy(self.out)[0], 3.)
        self.out.write_text("number of electrons = 2\nhighest occupied level (ev):  9.5779\nJOB DONE.\n")
        data = self.root / "bands.dat.gnu"
        data.write_text("0 9.30\n1 9.5779\n\n0 11.8\n1 12\n")
        with self.band_sources(self.out), patch.object(band_plot, 'plot_bands') as plot:
            band_plot.main(['-i', str(data), '--zero-reference', 'vbm'])
        self.assertEqual(plot.call_args.args[2], 9.5779)

    def test_pdos_edge_priority(self):
        (self.root / 'O_tot.dat').write_text('0 0\n1 30\n2 0\n3 30\n4 0\n')
        self.out.write_text(" highest occupied, lowest unoccupied level (ev):  1.25   3.5\n")
        for extra, expected in ((['--cbm-energy', '3.6'], 3.6),
                                (['--cbm-energy', '3.6', '--fermi-energy', '2'], 3.6),
                                (['--band-edge-from', str(self.out), '--fermi-energy', '2'], 3.5)):
            with self.subTest(extra=extra), redirect_stdout(StringIO()), \
                    patch.object(pdos_plot, 'plot_dos') as plot, patch.object(pdos_plot, 'plot_combined_dos'):
                pdos_plot.main(['--input-dir', str(self.root), '--zero-reference', 'cbm', *extra])
                self.assertEqual(plot.call_args.args[-2], expected)

    def test_band_foreign_log_and_unfinished_run_are_ignored(self):
        for content in ("Writing output to ./tmp/other.save\n the Fermi energy is   12.5 ev\nJOB DONE.\n",
                        " the Fermi energy is 16.5 ev\nconvergence NOT achieved\nJOB DONE.\n"):
            self.out.write_text(content)
            valid = self.root / "scf.out"
            valid.write_text("Writing output to ./tmp/unit.save\n the Fermi energy is   1.5 ev\nJOB DONE.\n")
            data = self.root / "bands.dat.gnu"
            data.write_text("0 1\n1 2\n")
            with self.subTest(content=content), self.band_sources(valid), patch.object(band_plot, "plot_bands") as plot:
                band_plot.main(["-i", str(data), "--band-input", str(self.b), "--zero-reference", "fermi"])
                self.assertEqual(plot.call_args.args[2], 1.5)

    def test_close_image_is_not_componentwise_rounding(self):
        import numpy as np
        from itertools import product
        from qbox.postprocess.dopant_pdos import periodic_neighbors
        cell = np.array([[3., 0, 0], [-1.5, 2.5980762, 0], [0, 0, 6.]])
        frac = np.array([.49, -.49, 0])
        exact = min(np.linalg.norm((frac - d) @ cell) for d in product(range(-2, 3), repeat=3))
        self.assertAlmostEqual(periodic_neighbors(np.array([np.zeros(3), frac @ cell]), cell, 0, 1, None)[0][0], exact)

    def test_dopant_pdos_units_atom_order_and_multiple_dopants(self):
        import numpy as np
        from qbox.postprocess import dopant_pdos as dopant
        self.a.write_text("""&SYSTEM nat=4, ntyp=2, ibrav=0 /
CELL_PARAMETERS bohr
10 0 0
0 10 0
0 0 10
ATOMIC_POSITIONS crystal
Al 0 0 0
Al .5 .5 .5
Si .1 0 0
Si .6 .5 .5
K_POINTS gamma
""")
        for i, atom in enumerate(["Al", "Al", "Si", "Si"], 1):
            (self.root / f"p.pdos_atm#{i}({atom})_wfc#1(s)").write_text(f"0 {i}\n1 {2*i}\n")
        args = ['--structure', str(self.a), '--pdos-dir', str(self.root),
                '--dopant', 'Al', '--nearest', '1', '--output-dir', str(self.root / 'out')]
        with patch.object(dopant, "plot_curves"), redirect_stdout(StringIO()):
            dopant.main(args)
            report = (self.root/'out/neighbor_report.txt').read_text()
            self.assertIn("0.5292", report)
            for i in [1,2]:
                data = np.loadtxt(self.root/f"out/dopant_Al{i}_nearest1_avg.dat")
                self.assertEqual(data[0,1], i+2)
            self.a.write_text(self.a.read_text().replace("Al 0 0 0", "Si 0 0 0"))
            with self.assertRaisesRegex(ValueError, "物种"):
                dopant.main(args)

    def test_dopant_spin_sum_and_mismatched_grid(self):
        from qbox.postprocess import dopant_pdos as dopant
        path = self.root / "p.pdos_atm#1(Fe1)_wfc#1(s)"
        path.write_text("# E (eV) ldosup(E) ldosdw(E) pdosup(E) pdosdw(E)\n0 3 5 3 5\n1 4 6 4 6\n")
        self.assertEqual(dopant.read_pdos(path)[1].tolist(), [8,10])
        (self.root / "p.pdos_atm#2(O)_wfc#1(s)").write_text("0.5 1\n1.5 2\n")
        with self.assertRaisesRegex(ValueError, "能量网格"):
            dopant.collect_atom_pdos(self.root)

    def test_small_cells_keep_periodic_neighbor_multiplicity(self):
        from qbox.postprocess import dopant_pdos as dopant
        import numpy as np
        cell = np.eye(3)*3
        sites = np.array([[0.,0.,0.],[1.5,0.,0.],[0.,2.,0.]])
        for radius in (None, 1.6):
            neighbors = dopant.periodic_neighbors(sites, cell, 0, 3, radius)
            self.assertEqual([i for _, i, _ in neighbors], [2,1,1])
            self.assertEqual(len({image for _, i, image in neighbors if i == 1}), 2)
        shell = dopant.periodic_neighbors(sites[:1], cell, 0, 6, None)
        self.assertEqual(len(shell), 6)
        self.assertTrue(all(d == 3 and i == 0 for d, i, _ in shell))

    def test_restart_same_prefix_but_other_physics(self):
        from qbox.io.qe_lattice import BOHR_ANGSTROM
        log = self.root / 'scf.out'
        log.write_text("JOB DONE.\n")
        xml = self.save / "data-file-schema.xml"
        (self.save / "charge-density.dat").write_bytes(b"density")
        length = 6/BOHR_ANGSTROM
        q = .3 * length
        schema = f"""<espresso><input><control_variables><prefix>unit</prefix>
<calculation>scf</calculation></control_variables>
<spin><lsda>false</lsda><noncolin>false</noncolin><spinorbit>false</spinorbit></spin>
<atomic_structure nat="2"><atomic_positions><atom name="Si1">0 0 0</atom>
<atom name="O">{q} {q} {q}</atom></atomic_positions>
<cell><a1>{length} 0 0</a1><a2>0 {length} 0</a2><a3>0 0 {length}</a3></cell></atomic_structure>
<tot_charge>1</tot_charge><ecutwfc>25</ecutwfc></input></espresso>"""
        xml.write_text(schema)
        def matches():
            return execution._save_matches(self.a, parse_namelists(self.text)["system"],
                                           execution._save_info(xml), "scf")
        self.assertTrue(matches())
        for part, replacement in (("noncolin>false", "noncolin>true"), ("charge>1", "charge>0"),
                                  ("ecutwfc>25", "ecutwfc>30"), ("a1>"+str(length), "a1>9"),
                                  ('name="O"', 'name="C"'), (f">{q} {q}", f">0 {q}")):
            with self.subTest(part=part):
                xml.write_text(schema.replace(part, replacement))
                self.assertFalse(matches())

    def test_partial_band_extraction_cannot_leave_a_stale_partner(self):
        data, vb, cb = [self.root / f for f in ("bands.dat.gnu", "VBM.dat", "CBM.dat")]
        data.write_text("0 -2\n1 -1\n\n0 1\n1 3\n")
        for module, argv in (("band_edges", ("2", "3")), ("band_edges_reference", ("4",))):
            cb.write_text("previous CBM\n")
            result = self.run_cmd(sys.executable, "-m", "qbox.postprocess."+module, data, *argv, vb, cb)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(cb.exists())
            self.assertTrue(any(f.read_text() == "previous CBM\n" for f in self.root.glob("CBM.dat.previous.*")))

    def test_band_extraction_uses_energy_order_and_rejects_metallic_crossings(self):
        data, vb, cb = [self.root / f for f in ("bands.dat.gnu", "VBM.dat", "CBM.dat")]
        data.write_text("0 -2\n1 -1\n\n0 -1\n1 -3\n\n0 1\n1 3\n")
        result = self.run_cmd(sys.executable, "-m", "qbox.postprocess.band_edges", data, "2", "3", vb, cb)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([float(x.split()[1]) for x in vb.read_text().splitlines()], [-1., -1.])
        data.write_text("0 -2\n1 -1\n\n0 -1\n1 1\n\n0 1\n1 3\n")
        for module, argv in (("band_edges", ("2","3")), ("band_edges_reference", ("0",))):
            result = self.run_cmd(sys.executable, "-m", "qbox.postprocess."+module, data, *argv, vb, cb)
            self.assertEqual(result.returncode, 1)

    def test_spinor_log_alone_must_not_use_scalar_band_count(self):
        (self.root / "band.out").write_text("Non magnetic calculation with spin-orbit\nnumber of electrons = 2\n")
        (self.root / "bands.dat.gnu").write_text("0 -2\n1 -1\n\n0 1\n1 3\n")
        result = self.run_cmd("bash", "-c", 'source "$1"; qe_extract_band_edge_dat . band.out', "test", ROOT / "qbox")
        self.assertNotEqual(result.returncode, 0)

    def test_dos_windows_skip_foreign_jobs_and_final_diagonalization_failure(self):
        (self.root / "scf.out").write_text("Writing output to ./tmp/unit.save\n"
                                           "highest occupied, lowest unoccupied level (ev): 1.0 5.0\nJOB DONE.\n")
        for bad in ("Writing output to ./tmp/wrong.save\n", "c_bands: 2 eigenvalues not converged\n"):
            self.out.write_text(bad+"the Fermi energy is 550.0 ev\nJOB DONE.\n")
            result = self.run_cmd("bash", "-c", 'source "$1"; qe_default_dos_energy_window unit', "test", ROOT / "qbox")
            self.assertEqual(result.stdout.strip(), "-7.000 13.000")
        self.out.write_text("iteration # 1\nc_bands: 2 eigenvalues not converged\niteration # 2\n"
                            "the Fermi energy is 4.0 ev\nJOB DONE.\n")
        self.assertEqual(pdos_plot.read_fermi_energy([self.out])[0], 4.)

    def test_reuse_needs_the_right_mesh(self):
        (self.save / "charge-density.dat").write_bytes(b"x")
        xml = self.save / "data-file-schema.xml"
        for n in (3, 4):
            xml.write_text(f'<espresso><input><prefix>unit</prefix><calculation>scf</calculation>'
                           f'<monkhorst_pack nk1="2" nk2="{n}" nk3="4" k1="0" k2="1" k3="0"/>'
                           '</input></espresso>')
            log = self.root / 'scf.out'
            log.write_text('JOB DONE.\n')
            self.assertEqual(execution._save_matches(self.a, parse_namelists(self.text)["system"],
                                                     execution._save_info(xml), 'scf'), n == 3)

    def test_metallic_occupations_do_not_define_a_gap(self):
        self.out.write_text("bands (ev):\n -1 0.2 0.7 1.0\noccupation numbers\n 1 .65 .35 0\n"
                            "the Fermi energy is 0.5 ev\n")
        self.assertIsNone(ldos_plot.estimate_edges_from_bands(self.out.read_text()))
        with self.assertRaisesRegex(ValueError, "部分占据"):
            pdos_plot.read_band_edges([self.out], 0.5)
        self.assertEqual(pdos_plot.read_fermi_energy([self.out])[0], .5)

    def test_band_path_crossing_or_touching_fermi_has_no_automatic_gap(self):
        for levels in ([-.3, .4], [-.3, 0.0]):
            bands = [([0, 1], [-1., -2.]), ([0, 1], levels), ([0, 1], [1., 1.5])]
            with self.subTest(levels=levels):
                self.assertIsNone(band_plot.estimate_cbm_energy(bands, 0.))
                self.assertIsNone(band_plot.estimate_vbm_energy(bands, 0.))
        ordered = [([0, 1], [-1., .6]), ([0, 1], [.5, -.4])]
        self.assertEqual(band_plot.estimate_cbm_energy(ordered, 0.), .5)
        self.assertEqual(band_plot.estimate_vbm_energy(ordered, 0.), -.4)

    def test_plot_does_not_use_partly_filled_bands_as_band_edges(self):
        self.out.write_text("bands (ev):\n -1 .2 .7 1\noccupation numbers\n 1 .65 .35 0\n"
                            "the Fermi energy is 0.5 ev\n")
        self.out.write_text("number of electrons = 2\n" + self.out.read_text() + "JOB DONE.\n")
        src = self.root / 'bands.dat.gnu'
        src.write_text('0 0.20\n1 0.25\n\n0 0.80\n1 0.75\n')
        with self.band_sources(self.out), patch.object(band_plot, 'plot_bands') as plot:
            with self.assertRaisesRegex(SystemExit, '部分占据'):
                band_plot.main(['-i', str(src), '--zero-reference', 'cbm'])
            plot.assert_not_called()
            band_plot.main(['-i', str(src), '--zero-reference', 'fermi'])
            self.assertEqual(plot.call_args.args[2], .5)

    def test_ldos_input_uses_final_valid_level_and_grid(self):
        from qbox.io.ldos_reference import main
        self.out.write_text("Program PWSCF\n./tmp/old.save\n"
                            "the Fermi energy is 99.5 ev\nDense grid: FFT dimensions: (10,12,14)\nJOB DONE.\n"
                            "Program PWSCF\n./tmp/unit.save\n"
                            "highest occupied level (ev): 5.2600\nDense grid: FFT dimensions: (21,22,23)\nJOB DONE.\n")
        with redirect_stdout(StringIO()) as output:
            main([self.out])
        self.assertEqual(output.getvalue().split(), ["unit", "5.2600", "21", "22", "23"])

    def test_scf_to_nscf_avoids_rejected_log_and_prints_occupations(self):
        from qbox.io.nscf import convert
        (self.root / "Si.UPF").unlink()
        log = self.root / 'unit.out'
        for text in ("Writing output to ./tmp/wrong.save\n", "convergence NOT achieved\n"):
            log.write_text(text+"number of electrons = 200\nJOB DONE.\n")
            result = parse_namelists(convert(self.a))
            self.assertNotIn('nbnd', result['system'])
            self.assertEqual(result['control']['verbosity'], 'high')
