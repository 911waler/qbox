"""Standalone effective-mass fitter publishes only usable results."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT/'src/qbox/postprocess/effective_mass_vasp.py'


class EffectiveMassOutcomeTests(unittest.TestCase):
    def fit(self, directory, points):
        root = Path(directory)
        script = root/'copied-fitter.py'
        shutil.copyfile(SCRIPT, script)
        (root/'CBM.dat').write_text('\n'.join(f'{k} {e}' for k, e in points)+'\n')
        (root/'KLABELS').write_text('G 0\nX 1\n')
        # No repository import path: this is the actual script copied by both wrappers.
        env = dict(os.environ, MPLBACKEND='Agg', MPLCONFIGDIR=str(root/'mplconfig'), PYTHONPATH='')
        return subprocess.run([sys.executable, str(script)], cwd=root, env=env,
                              text=True, capture_output=True)

    def test_zero_usable_rows_fails_without_overwriting_old_data_or_plots(self):
        for points in ([(0, 0), (.01, 1), (.02, 2)],
                       [(0, 0), (.01, .01), (.02, .011)]):
            with self.subTest(points=points), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for name in ('EM.dat', 'band-em.png', 'band-em-detail.png'):
                    (root/name).write_bytes(b'previous valid result\x00\n')
                result = self.fit(directory, points)
                self.assertNotEqual(result.returncode, 0, result.stdout+result.stderr)
                self.assertNotIn('[OK]', result.stdout)
                for name in ('EM.dat', 'band-em.png', 'band-em-detail.png'):
                    self.assertEqual((root/name).read_bytes(), b'previous valid result\x00\n')

    def test_empty_fit_leaves_no_new_result(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.fit(directory, [(0, 0), (.01, 1), (.02, 2)])
            self.assertNotEqual(result.returncode, 0)
            for name in ('EM.dat', 'band-em.png', 'band-em-detail.png'):
                self.assertFalse((Path(directory)/name).exists())

    def test_ordinary_and_unfold_wrappers_reject_unbound_edge_tables(self):
        for mode in ('ordinary', 'unfold'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root/'CBM.dat').write_text('0 0\n.01 1\n.02 2\n')
                (root/'VBM.dat').write_text('0 -1\n.01 -1\n.02 -1\n')
                (root/'EM.dat').write_bytes(b'previous mass\x00\n')
                (root/'bands.in').write_text('K_POINTS crystal_b\n2\n0 0 0 2 ! G\n.5 0 0 1 ! X\n')
                (root/'bands.out').write_text('high-symmetry point x coordinate 0\nhigh-symmetry point x coordinate .02\n')
                (root/'band.out').write_text('lattice parameter (alat) = 10 a.u.\n')
                (root/'scf.out').write_text('lattice parameter (alat) = 10 a.u.\n')
                (root/'unfold-metadata.json').write_text(json.dumps({
                    'k_distance_inverse_angstrom': [0, .01, .02],
                    'tick_indices': [0, 2], 'tick_labels': ['G', 'X']}))
                command = ('qe_fit_effective_mass_for_dir . bands.in bands.out band.out scf.out 6 1e-5 1e-3 .20 .50'
                           if mode == 'ordinary' else 'calc_qe_unfold_effective_mass .')
                script = 'QBOX_TEST_MODE=1 source "$1"; '+command
                env = dict(os.environ, QBOX_PYTHON=sys.executable, PYTHONPATH=str(ROOT/'src'),
                           MPLBACKEND='Agg', MPLCONFIGDIR=str(root/'mplconfig'))
                result = subprocess.run(['bash', '-c', script, 'wrapper-test', str(ROOT/'qbox')],
                                        cwd=root, env=env, input='\n'*5, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0, result.stdout+result.stderr)
                if mode == 'ordinary':
                    self.assertIn('带边来源', result.stderr)
                else:
                    self.assertIn('未检测到完整', result.stdout)
                self.assertNotIn('是否计算成功：成功', result.stdout)
                self.assertNotIn('[OK] 图片', result.stdout)
                self.assertEqual((root/'EM.dat').read_bytes(), b'previous mass\x00\n')
                self.assertFalse((root/'band-em.png').exists())
                self.assertFalse((root/'band-em-detail.png').exists())

    def test_known_parabola_keeps_default_fit_parameters_and_physical_mass(self):
        # E=3.80998212*k^2 in eV, Å^-1 has curvature 7.61996424 eV Å² and m*=m0.
        with tempfile.TemporaryDirectory() as directory:
            result = self.fit(directory, [(i*.01, 3.80998212*(i*.01)**2) for i in range(7)])
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [line.split() for line in (Path(directory)/'EM.dat').read_text().splitlines()
                    if line and not line.startswith('#')]
            self.assertEqual(len(rows), 1)
            self.assertAlmostEqual(float(rows[0][5]), 7.61996424, places=5)
            self.assertAlmostEqual(float(rows[0][6]), 1., places=5)
            self.assertGreater((Path(directory)/'band-em.png').stat().st_size, 100)
            self.assertGreater((Path(directory)/'band-em-detail.png').stat().st_size, 100)


if __name__ == '__main__':
    unittest.main()
