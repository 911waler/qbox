"""Strict native-format regressions; fixture values are scientifically unconverged."""
import hashlib
from pathlib import Path
import tempfile
import unittest

import numpy as np

from qbox.postprocess.phonon_plot import read_frequencies
from qbox.postprocess.phonon_plot_data import _read_gp, prepare_plot
from qbox.io import phonon_workflow


FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures/audit-workflows/phonon-native-fixedwidth'


class MatdynReaderTests(unittest.TestCase):
    def gp(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sample.freq.gp'
            path.write_text(text)
            return _read_gp(path)

    def test_native_27_by_96_outputs_are_accepted_without_rewriting(self):
        before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in FIXTURE.iterdir()}
        points, modes = read_frequencies((FIXTURE / 'same-cif-audit.freq').read_text())
        x, gp_modes, breaks = _read_gp(FIXTURE / 'same-cif-audit.freq.gp')
        self.assertEqual(points.shape, (27, 3))
        self.assertEqual(modes.shape, (27, 96))
        self.assertEqual(x.shape, (27,))
        self.assertEqual(breaks, set())
        np.testing.assert_array_equal(modes, gp_modes)
        np.testing.assert_array_equal(modes[0, :3], [-6532.0875, -5355.4464, -4256.1144])
        self.assertEqual(modes[0, -1], 399.3716)
        for name in ('same-cif-audit.freq', 'same-cif-audit.freq.gp'):
            segments, ticks, notes = prepare_plot(FIXTURE / name)
            self.assertTrue(segments)
            # The archive has no independently verified SCF / force constants.
            self.assertEqual(ticks, [])
            self.assertTrue(any("高对称点" in note for note in notes))
        self.assertEqual(before, {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in FIXTURE.iterdir()})

    def test_full_width_signed_and_positive_fields_preserve_columns(self):
        values = [-1234.5678, -2345.6789, 12345.6789, 23456.7890, 0.0, -0.25]
        row = ''.join(f'{v:10.4f}' for v in values)
        _, modes = read_frequencies('&plot nbnd=6, nks=1 /\n0 0 0\n' + row + '\n')
        np.testing.assert_array_equal(modes[0], values)
        gp = ''.join(f'{x:10.6f}   {row}\n' for x in [0, .5])
        x, modes, _ = self.gp(gp)
        np.testing.assert_array_equal(x, [0, .5])
        np.testing.assert_array_equal(modes, [values, values])

    def test_all_fortran_exponent_spellings_and_signed_exponents(self):
        row = '-1.25E+01 2.5e-01 -3.75D+00 4.5d+00 0.0 +6.0'
        expected = [-12.5, .25, -3.75, 4.5, 0., 6.]
        _, modes = read_frequencies('&plot nbnd=6, nks=1 /\n0D0 0e0 0d0\n' + row)
        np.testing.assert_array_equal(modes[0], expected)
        _, gp_modes, _ = self.gp('0 ' + row + '\n1 ' + row)
        np.testing.assert_array_equal(gp_modes, [expected, expected])
        fixed = '-1.250E+01+2.500e-01-3.750D+00+4.500d+00'
        _, modes = read_frequencies('&plot nbnd=4, nks=1 /\n0 0 0\n' + fixed)
        np.testing.assert_array_equal(modes[0], expected[:4])

    def test_corrupt_frequency_records_are_never_partially_recovered(self):
        rows = ['-1234.5678-2345.6789', '1 2 3 4', '1 2 garbage3',
                '1 2 **********', '1 2 nan', '1 2 inf', '1 2 1e999',
                '1 2 3 trailing', '-1234.5678-2345.6789oops',
                '12345.678923456.7890  123.4567x', '1 2']
        for row in rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                read_frequencies('&plot nbnd=3, nks=1 /\n0 0 0\n' + row)
        with self.assertRaises(ValueError):
            read_frequencies('&plot nbnd=3, nks=1 /\n0 0 0\n1 2 3\n4 5 6')

    def test_corrupt_gp_rows_reject_counts_garbage_overflow_and_nonfinite(self):
        rows = ['0 1 2', '0 1 2 3 4', '0 1 2 garbage3', '0 1 2 **********',
                '0 1 2 NaN', '0 1 2 Infinity', '0 1 2 1d999', '0 1 2 3oops',
                '  0.000000  -1234.5678-2345.6789  123.4567',
                '  0.000000   -1234.5678-2345.6789  123.4567x']
        for row in rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.gp(row + '\n1 1 2 3\n')

    def test_workflow_artifact_validator_accepts_native_fixed_width_pair(self):
        # Exercise the actual third consumer without launching a QE process or
        # changing a workflow manifest: its matdyn products are independently validated.
        data = {'paths': {'matdyn': {'log': 'matdyn.out', 'freq': 'sample.freq', 'gp': 'sample.freq.gp'},
                          'plot': {'metadata': 'sample.path.json'}}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'matdyn.out').write_text('JOB DONE.\n')
            for suffix in ('freq', 'freq.gp', 'path.json'):
                (root / ('sample.' + suffix)).write_bytes((FIXTURE / ('same-cif-audit.' + suffix)).read_bytes())
            products = phonon_workflow._artifacts(root, data, 'matdyn')
            self.assertTrue(products)
            gp = root / 'sample.freq.gp'
            gp.write_text(gp.read_text() + gp.read_text().splitlines()[0] + '\n')
            with self.assertRaises(ValueError):
                phonon_workflow._artifacts(root, data, 'matdyn')


if __name__ == '__main__':
    unittest.main()
