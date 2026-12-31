"""Checks for scientific input consistency, restart identity and projection data."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from qbox.io import execution, ldos_reference
from qbox.io.fatband_soc import soc_pseudos
from qbox.io.response_inputs import optical, polar
from qbox.io.wannier_inputs import parse_namelists
from qbox.postprocess.ldos_plot import read_boxes
from qbox.postprocess.pdos_plot import read_dos_file, read_pdos_for_edge


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "mat.scf.in"
        self.data = self.root / "data"
        self.upf = self.root / "Si.upf"
        self.upf.write_text('<PP_HEADER element="Si" z_valence="4" has_so="T" relativistic="full" pseudo_type="NC"/>')
        self.text = f"""&CONTROL prefix='mat',outdir='{self.data}',pseudo_dir='{self.root}',calculation='scf' /
&SYSTEM nat=1,ntyp=1,ecutwfc=40,occupations='smearing',degauss=0.01 /
ATOMIC_SPECIES
Si 28 Si.upf ! an inline comment
K_POINTS automatic
 5 7 3 0 1 0
ATOMIC_POSITIONS crystal
Si 0 0 0
"""
        self.src.write_text(self.text)

    def shell(self, cmd):
        return subprocess.run(["bash", "-c", 'source "$1"\n' + cmd, "test", ROOT / "qbox"],
                              env=dict(os.environ, QBOX_PYTHON=sys.executable, QBOX_MENU="plain"),
                              cwd=self.root, text=True, capture_output=True, timeout=20)

    def test_success_needs_convergence_and_fresh_data(self):
        result = self.shell("""
            mkdir -p data/mat.save
            echo charge >data/mat.save/charge-density.dat
            echo '<espresso><prefix>mat</prefix><calculation>scf</calculation></espresso>' >data/mat.save/data-file-schema.xml
            echo 'JOB DONE.' >scf.out
            # Text completion and unregistered scratch data cannot prove reuse.
            qe_output_success scf.out || exit 1
            ! qe_output_success_for_prefix scf.out mat || exit 1
            touch -d tomorrow mat.scf.in
            ! qe_output_success_for_prefix scf.out mat || exit 2
            printf 'convergence NOT achieved\\nJOB DONE.\\n' >scf.out
            ! qe_output_success scf.out || exit 3
            printf 'iteration # 1\\neigenvalues not converged\\niteration # 2\\nJOB DONE.\\n' >scf.out
            qe_output_success scf.out || exit 5
            printf 'iteration # 1\\neigenvalues not converged\\nJOB DONE.\\n' >scf.out
            ! qe_output_success scf.out || exit 6
            mkdir PDOS
            echo 'Writing data to file' >PDOS/pdos.out
            touch PDOS/a.pdos_tot
            ! qe_pdos_output_success mat || exit 4
        """)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_restart_checks_written_path_and_overwritten_wavefunctions(self):
        self.assertTrue(execution.matches_prefix(self.src, "mat"))
        save = self.data / "mat.save"
        save.mkdir(parents=True)
        (save / "charge-density.dat").write_bytes(b"charge")
        (save / "wfc1.dat").write_bytes(b"wfc")
        (save / "data-file-schema.xml").write_text(
            "<espresso><prefix>mat</prefix><calculation>nscf</calculation><nks>1</nks></espresso>")
        log = self.root / "nscf.out"
        log.write_text("Writing output to data/wrong.save\nJOB DONE.")
        self.assertFalse(execution.saved(self.src, log, "mat"))
        log.write_text("Writing output to data/mat.save\nJOB DONE.")
        self.assertFalse(execution.saved(self.src, log, "mat"))
        self.assertEqual(execution._save_info(save / "data-file-schema.xml")["prefix"], "mat")
        os.utime(log, (1, 1))
        self.assertFalse(execution.saved(self.src, log, "mat"))

    def test_pair_checks_actual_upfs_and_spin(self):
        target = self.root / "mat.bands.in"
        target.write_text(self.text.replace("'scf'", "'bands'"))
        execution.validate_pair(self.src, target)
        for old, new in (("Si.upf", "Si2.upf"), ("nat=1", "nat=1,noncolin=.true."),
                         ("ecutwfc=40", "ecutwfc=50"), ("prefix='mat'", "prefix='mat2'")):
            target.write_text(self.text.replace(old, new))
            with self.assertRaises(ValueError):
                execution.validate_pair(self.src, target)
        for key, value in (("nspin", 2), ("noncolin", True), ("lspinorb", True)):
            with self.assertRaises(ValueError):
                execution.require_scalar({key: value})

    def test_post_input_tracks_custom_outdir_without_rewriting_identical_file(self):
        post = self.root / "bands.in"
        post.write_text("&BANDS prefix='old',filband='file',lsym=.false. /\n")
        result = self.shell("""
            qe_atomic_rewrite bands.in qe_render_post_input mat.scf.in bands || exit 1
            touch -d @1 bands.in
            qe_atomic_rewrite bands.in qe_render_post_input mat.scf.in bands
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(post.stat().st_mtime, 1)
        settings = parse_namelists(post.read_text())["bands"]
        self.assertEqual(settings, dict(prefix="mat", filband="BAND/bands.dat", lsym=False,
                                        outdir=str(self.data)))

    def test_pair_rejects_changed_positions_but_accepts_lattice_translation(self):
        text = self.text + "CELL_PARAMETERS angstrom\n3 0 0\n0 3 0\n0 0 3\n"
        self.src.write_text(text)
        other = self.root / "bands.in"
        other.write_text(text.replace("Si 0 0 0", "Si 1 0 0"))
        execution.validate_pair(self.src, other)
        other.write_text(text.replace("Si 0 0 0", "Si 0.25 0 0"))
        with self.assertRaisesRegex(ValueError, "位置"):
            execution.validate_pair(self.src, other)

    def test_ldos_does_not_reuse_another_prefix(self):
        result = self.shell("""
            mkdir LDOS
            echo 'JOB DONE.' >LDOS/ldos.out
            echo data >LDOS/other.pdos.ldos_boxes.dat
            ! qe_ldos_output_success mat || exit 1
            echo data >LDOS/mat.pdos.ldos_boxes.dat
            ! qe_ldos_output_success mat || exit 2
        """)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dense_fft_precedes_smooth(self):
        path = self.root / "scf.out"
        path.write_text("Dense  grid: 2700 G-vectors FFT dimensions: (40,40,135)\n"
                        "Smooth grid: 1400 G-vectors FFT dimensions: (25,25,81)\n")
        output = StringIO()
        with redirect_stdout(output):
            ldos_reference.main([path])
        self.assertEqual(output.getvalue().split()[-3:], ["40", "40", "135"])

    def test_spin_boxes_are_spatial_pairs(self):
        path = self.root / "ldos"
        path.write_text("# E tot_up(E) tot_dw(E) totldos_up totldos_dw box1 box2\n0 10 20 4 6 1 2 3 4\n")
        energy, total, boxes = read_boxes(path)
        np.testing.assert_equal(total, [10])
        np.testing.assert_equal(boxes, [[3], [7]])
        path.write_text("# E tot(E) totldos box1 box2\n0 30 10 3 7\n")
        np.testing.assert_equal(read_boxes(path)[2], boxes)

    def test_spin_dos_formats(self):
        self.data.write_text("0 2 3\n")
        np.testing.assert_equal(read_dos_file(self.data)[1], [5])
        path = self.root / "a.pdos_tot"
        for line, projected in (("0 12 4", 4), ("0 12 2 3", 5), ("0 11 12 3 4", 7)):
            path.write_text(line + "\n")
            np.testing.assert_equal(read_pdos_for_edge(path)[1], [projected])

    def test_polar_refines_only_transverse_directions(self):
        rendered = polar(self.text, 2, 15, 2)
        model = parse_namelists(rendered)
        self.assertEqual(model["control"]["outdir"], str(self.data))
        self.assertEqual(model["control"]["nppstr"], 15)
        self.assertTrue(model["control"]["lberry"])
        self.assertEqual(model["system"]["occupations"], "fixed")
        self.assertIn("10 7 6 0 1 0\nATOMIC_POSITIONS", rendered)
        with self.assertRaises(ValueError):
            polar(self.text, 1, 1, 1)

    def test_optical_keeps_full_nc_model_and_refuses_relativistic_paw(self):
        text = self.text.replace("nat=1", "nat=1,noncolin=.true.,lspinorb=.true.")
        rendered = optical(text, "fixed", "gauss", "1.d-4", 22, 2, "", {})
        model = parse_namelists(rendered)
        self.assertEqual(model["control"]["pseudo_dir"], str(self.root))
        self.assertTrue(model["system"]["lspinorb"])
        self.assertTrue(model["system"]["noinv"])
        self.assertTrue(model["system"]["nosym"])
        self.assertEqual(model["system"]["nbnd"], 22)
        self.assertIn("10 14 6 0 1 0", rendered)
        self.upf.write_text(self.upf.read_text().replace('"NC"', '"PAW"'))
        with self.assertRaisesRegex(ValueError, "NC"):
            optical(text, "fixed", "gauss", "1.d-4", 0, 1, "", {})

    def test_scalar_paw_uses_validated_pd04(self):
        self.upf.write_text('<PP_HEADER element="Si" z_valence="4" pseudo_type="PAW"/>')
        (self.root / "new.UPF").write_text('<PP_HEADER element="Si" z_valence="4" pseudo_type="NC"/>')
        result = optical(self.text, "smearing", "gauss", "1.d-4", 0, 1,
                         str(self.root), {"Si": "new.UPF"})
        self.assertIn("Si 28 new.UPF !", result)
        self.assertEqual(parse_namelists(result)["system"]["degauss"], 1.e-4)

    def test_full_upf_named_in_input_still_verifies_hash(self):
        (self.root / "library.json").write_text("{}")
        (self.root / "cutoffs.json").write_text(json.dumps({"elements": {"Si": {"sha256": "wrong"}}}))
        with self.assertRaisesRegex(ValueError, "校验失败"):
            soc_pseudos(self.text, parse_namelists(self.text), "")

    def test_projection_retries_only_specific_grid_failure_once(self):
        result = self.shell(r"""
            mpirun() {
                echo "$*" >> calls
                if [[ "$*" == *'-ndiag 1' ]]; then echo 'JOB DONE.'; return 0; fi
                echo "Error in routine $routine"
                echo 'nb less than the number of proc'
                return 1
            }
            routine=blk2cyc_zredist
            qe_run_stage status . try.log qe_output_success try.log -- mpirun -np 56 projwfc.x -in a.in || exit 2
            test "$status" = success || exit 3
            routine=other
            qe_run_stage status . other.log qe_output_success other.log -- mpirun -np 56 projwfc.x -in b.in
            test "$status" = failed
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(list(self.root.glob("try.log.failed.*"))), 1)
        self.assertEqual((self.root / "calls").read_text().splitlines(),
                         ["-np 56 projwfc.x -in a.in", "-np 56 projwfc.x -in a.in -ndiag 1",
                          "-np 56 projwfc.x -in b.in"])

    def test_soc_sumpdos_groups_j_partners_only(self):
        result = self.shell(r"""
            qe_ensure_runtime_for() { :; }
            sumpdos.x() { awk '{a += $2} END {print 0,a}' "$@"; }
            echo '0 1' >'m.pdos_atm#1(Pb)_wfc#1(p_j0.5)'
            echo '0 2' >'m.pdos_atm#1(Pb)_wfc#2(p_j1.5)'
            echo '0 4' >'m.pdos_atm#1(Pb)_wfc#3(s_j0.5)'
            qe_builtin_sumdos
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "Pb_p.dat").read_text().strip(), "0 3")
        self.assertEqual((self.root / "Pb_s.dat").read_text().strip(), "0 4")
        self.assertEqual((self.root / "Pb_tot.dat").read_text().strip(), "0 7")

    def test_last_qe_job_must_finish(self):
        for banner in ("PWSCF", "PROJWFC", "BANDS"):
            (self.root / 'run.out').write_text(f"Program {banner} v.7.6\nJOB DONE.\nProgram {banner} v.7.6\n")
            with self.subTest(banner=banner):
                self.assertNotEqual(self.shell("qe_output_success run.out").returncode, 0)

    def test_reuse_rejects_unconverged_logs_with_mixed_case(self):
        for warning in ("error in routine", "Convergence not achieved", "Eigenvalues NOT converged"):
            (self.root / 'run.out').write_text(warning + "\nJOB DONE.\n")
            with self.subTest(warning=warning):
                self.assertNotEqual(self.shell("qe_output_success run.out").returncode, 0)

    def test_batch_must_redraw_after_resummation(self):
        folder = self.root/'PDOS/ATOM_PDOS'
        folder.mkdir(parents=True)
        for tag in ("element_dos", "orbital_dos", "combined_pdos"):
            image = folder/f"mat_fermi_{tag}.png"
            image.write_bytes(b"png")
        call = "qe_pdos_plot_success mat_fermi"
        self.assertEqual(self.shell(call).returncode, 0)
        for source in (folder/'Si_tot.dat', self.root/'nscf.out'):
            source.write_text("new")
            os.utime(source, (image.stat().st_mtime+2,)*2)
            with self.subTest(source=source):
                self.assertNotEqual(self.shell(call).returncode, 0)
            source.unlink()
        image.write_bytes(b"")
        self.assertNotEqual(self.shell(call).returncode, 0)

    def test_pending_projectors_take_precedence_over_old_cleaned_files(self):
        folder = self.root/'PDOS/ATOM_PDOS'
        folder.mkdir(parents=True)
        filename = 'a.pdos_atm#1(Si)_wfc#1(s)'
        (folder/filename).write_text('0 1\n')
        (folder.parent/filename).write_text('0 2\n')
        self.assertNotEqual(self.shell("qe_pdos_clean_success").returncode, 0)

    def test_spin_channels_checked_before_summing_for_plot(self):
        from qbox.postprocess.pdos_plot import collect_files
        raw = self.root/'a.pdos_atm#1(Si)_wfc#1(s)'
        raw.write_text('# E (eV) ldosup(E) ldosdw(E) pdosup(E) pdosdw(E)\n0 3 2 3 2\n1 4 1 4 1\n')
        for tag in ('s','tot'):
            (self.root/f'Si_{tag}.dat').write_text('0 3 2\n1 4 1\n')
        collect_files(self.root)
        (self.root/'Si_s.dat').write_text('0 2 3\n1 1 4\n')
        with self.assertRaises(ValueError):
            collect_files(self.root)

    def test_sum_rejects_mixed_raw_sources_without_losing_old_data(self):
        first = self.root/'a.pdos_atm#1(Si)_wfc#1(s)'
        first.write_text('0 3\n1 7\n')
        old = self.root/'Si_tot.dat'
        for name, text in (("b.pdos_atm#1(Si)_wfc#1(s)", first.read_text()),
                           ("a.pdos_atm#2(Si)_wfc#1(s)", '0.1 4\n1.1 8\n')):
            with self.subTest(name=name):
                additional = self.root / name
                additional.write_text(text)
                old.write_text('previous\n')
                result = self.shell(r"""
                    qe_ensure_runtime_for() { :; }
                    sumpdos.x() { printf '0 6\n1 14\n'; }
                    qe_builtin_sumdos
                """)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(old.read_text(), 'previous\n')
                additional.unlink()

    def test_failed_sum_keeps_complete_previous_set(self):
        (self.root/'a.pdos_atm#1(Si)_wfc#1(s)').write_text("0 3\n1 7\n")
        for suffix in ("s", "tot"):
            (self.root/f"Si_{suffix}.dat").write_text("previous\n")
        result = self.shell(r"""
            qe_ensure_runtime_for() { :; }
            sumpdos.x() { test ! -f called || return 1; touch called; printf '0 3\n1 7\n'; }
            qe_builtin_sumdos
        """)
        self.assertNotEqual(result.returncode, 0)
        for suffix in ("s", "tot"):
            self.assertEqual((self.root/f"Si_{suffix}.dat").read_text(), "previous\n")

    def test_sum_reuse_needs_all_species_orbitals_and_current_data(self):
        folder = self.root/'PDOS/ATOM_PDOS'
        folder.mkdir(parents=True)
        for i, symbol in enumerate(['Si','C'], 1):
            raw = folder / f'a.pdos_atm#{i}({symbol})_wfc#1(s)'
            raw.write_text('0 1\n1 2\n')
            for label in ('tot','s'):
                (folder/f'{symbol}_{label}.dat').write_text(raw.read_text())
        self.assertEqual(self.shell("qe_pdos_sum_success").returncode, 0)
        output = folder/'C_tot.dat'
        for text in (None, '', '0 10\n1 20\n', '0 1\n2 2\n'):
            with self.subTest(content=text):
                if text is None:
                    output.unlink()
                else:
                    output.write_text(text)
                self.assertNotEqual(self.shell("qe_pdos_sum_success").returncode, 0)
        output.write_text(raw.read_text())
        os.utime(raw, (output.stat().st_mtime+2,)*2)
        self.assertNotEqual(self.shell("qe_pdos_sum_success").returncode, 0)

    def test_redraw_only_includes_current_physical_sums(self):
        from qbox.postprocess.pdos_plot import collect_files
        for file in ('a.pdos_atm#1(Si)_wfc#1(s)', 'Si_tot.dat', 'Si_s.dat', 'C_tot.dat',
                     'C_d.dat', 'other_result.dat'):
            (self.root/file).write_text('0 1\n1 2\n')
        elements, orbitals = collect_files(self.root)
        self.assertEqual([key for key, _ in elements], ['Si'])
        self.assertEqual([key for key, _ in orbitals], ['Si_s'])
        (self.root/'Si_s.dat').write_text('0 1\n1 20\n')
        with self.assertRaises(ValueError):
            collect_files(self.root)

    def test_projection_total_and_spin_layout_must_match_atomic_sums(self):
        from qbox.postprocess.pdos_plot import collect_files
        for name in ("a.pdos_atm#1(Si)_wfc#1(s)", "Si_s.dat", "Si_tot.dat"):
            (self.root/name).write_text("0 1\n1 2\n")
        total = self.root/'a.pdos_tot'
        total.write_text('0 5 1\n1 6 2\n')
        collect_files(self.root)
        for invalid in ('0 5 1\n1 6 0\n', '0 5 1\n1.1 6 2\n', '0 5 1\n1 6 nan\n'):
            with self.subTest(invalid=invalid):
                total.write_text(invalid)
                with self.assertRaises(ValueError):
                    collect_files(self.root)
        total.unlink()
        raw = self.root/'a.pdos_atm#2(C)_wfc#1(s)'
        raw.write_text('# E (eV) ldosup(E) ldosdw(E)\n0 1 2\n1 2 3\n')
        for tag in ('s', 'tot'):
            (self.root/f'C_{tag}.dat').write_text('0 1 2\n1 2 3\n')
        with self.assertRaises(ValueError):
            collect_files(self.root)

    def test_exported_summaries_ignore_unrelated_total_when_estimating_edges(self):
        from qbox.postprocess.pdos_plot import collect_files, estimate_dos_edge_energy
        (self.root/'Si_tot.dat').write_text('-1 2\n0 0\n1 4\n')
        (self.root/'pdos.dat.pdos_tot').write_text('-3 2 2\n0 0 0\n3 4 4\n')
        elements, _ = collect_files(self.root)
        energy, source = estimate_dos_edge_energy(self.root, 0, 1e-4, elements, "cbm")
        self.assertEqual(energy, 1)
        self.assertEqual(source.name, "Si_tot.dat")

    def test_pdos_redraw_rejects_incompatible_external_grids(self):
        from qbox.postprocess.pdos_plot import collect_files
        (self.root/'Si_tot.dat').write_text('0 1\n1 2\n')
        for text in ('0 1\n2 2\n', '0 1\n1 nan\n', '0 1\n0 2\n'):
            (self.root/'C_tot.dat').write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                collect_files(self.root)

    def test_projector_log_detects_missing_orbitals_even_with_all_species(self):
        proj = self.root/'PDOS'
        proj.mkdir()
        raw = proj/'a.pdos_atm#1(Si)_wfc#1(s)'
        raw.write_text('0 1\n1 2\n')
        (proj/'pdos.out').write_text("state # 1: atom 1 (Si ), wfc 1 (l=0)\n"
                                     "state # 2: atom 1 (Si ), wfc 2 (l=1)\nJOB DONE.\n")
        self.assertNotEqual(self.shell("qe_pdos_output_success mat").returncode, 0)
        (proj/'a.pdos_atm#1(Si)_wfc#2(p)').write_text(raw.read_text())
        self.assertEqual(self.shell("qe_pdos_output_success mat").returncode, 0)
        (proj/'a.pdos_atm#1(Si)_wfc#2(p)').rename(proj/'a.pdos_atm#1(Si)_wfc#2(d)')
        self.assertNotEqual(self.shell("qe_pdos_output_success mat").returncode, 0)
