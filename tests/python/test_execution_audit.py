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
        self.upf.write_text('<PP_HEADER element="Si" has_so="T" relativistic="full" pseudo_type="NC"/>')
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
            qe_output_success_for_prefix scf.out mat || exit 1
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
        self.assertTrue(execution.saved(self.src, log, "mat"))
        (save / "data-file-schema.xml").touch()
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
            qe_ldos_output_success mat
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
        self.upf.write_text('<PP_HEADER element="Si" pseudo_type="PAW"/>')
        (self.root / "new.UPF").write_text('<PP_HEADER element="Si" pseudo_type="NC"/>')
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
            sumpdos.x() { printf '%s\n' "$@"; }
            touch 'm.pdos_atm#1(Pb)_wfc#1(p_j0.5)' 'm.pdos_atm#1(Pb)_wfc#2(p_j1.5)' 'm.pdos_atm#1(Pb)_wfc#3(s_j0.5)'
            qe_builtin_sumdos
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len((self.root / "Pb_p.dat").read_text().splitlines()), 2)
        self.assertEqual(len((self.root / "Pb_tot.dat").read_text().splitlines()), 3)
