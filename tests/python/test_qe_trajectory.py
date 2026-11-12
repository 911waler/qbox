"""QE trajectory coordinates must have independently checked Angstrom values."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HEADER = 'Program PWSCF\nnumber of atoms/cell = 2\n'
CELL = 'CELL_PARAMETERS (angstrom)\n2 0 0\n1 3 0\n0 1 4\n'
ATOMS = 'C2 .5 .25 .125\nSi1 0 0 0\n'


class TrajectoryTests(unittest.TestCase):
    def run_conversion(self, text, old=None):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory)/'qe.out', Path(directory)/'frames.xyz'
            source.write_text(text)
            if old is not None:
                target.write_text(old)
            result = subprocess.run(
                [sys.executable, '-m', 'qbox.io.qe_trajectory', str(source), str(target)],
                env=dict(os.environ, PYTHONPATH=str(ROOT/'src')), text=True, capture_output=True)
            output = target.read_text() if target.exists() else None
            leftovers = [p.name for p in Path(directory).iterdir() if p not in (source, target)]
        self.assertEqual(leftovers, [], 'conversion leaked staging files')
        return result, output

    def frames(self, result, output):
        self.assertEqual(result.returncode, 0, result.stderr)
        lines, frames = output.splitlines(), []
        while lines:
            nat = int(lines[0])
            self.assertIn('angstrom', lines[1].lower())
            frames.append([(row.split()[0], [float(x) for x in row.split()[1:]])
                           for row in lines[2:2+nat]])
            lines = lines[2+nat:]
        return frames

    def assert_point(self, frame, expected):
        self.assertEqual([row[0] for row in frame], ['C2', 'Si1'])
        for actual, want in zip(frame[0][1], expected):
            self.assertAlmostEqual(actual, want, places=9)
        self.assertEqual(frame[1][1], [0, 0, 0])

    def test_four_units_are_converted_to_angstrom_preserving_order(self):
        # Expected crystal point: .5*(2,0,0)+.25*(1,3,0)+.125*(0,1,4).
        for unit, metadata, expected in (
            ('angstrom', '', [.5, .25, .125]),
            ('bohr', '', [.2645886054515, .13229430272575, .066147151362875]),
            ('crystal', CELL, [1.25, .875, .5]),
            ('alat', 'lattice parameter (alat) = 2D0 a.u.\n',
             [.529177210903, .2645886054515, .13229430272575]),
        ):
            with self.subTest(unit=unit):
                frames = self.frames(*self.run_conversion(HEADER+metadata+f'ATOMIC_POSITIONS ({unit})\n'+ATOMS))
                self.assertEqual(len(frames), 1)
                self.assert_point(frames[0], expected)

    def test_crystal_uses_each_complete_frame_cell_including_bohr(self):
        text = (HEADER+CELL+'ATOMIC_POSITIONS {crystal}\n'+ATOMS+
                'CELL_PARAMETERS (bohr)\n4 0 0\n0 6 0\n0 0 8\n'
                'ATOMIC_POSITIONS crystal\n'+ATOMS)
        frames = self.frames(*self.run_conversion(text))
        self.assertEqual(len(frames), 2)
        self.assert_point(frames[0], [1.25, .875, .5])
        self.assert_point(frames[1], [1.058354421806, .7937658163545, .529177210903])

    def test_explicit_cell_alat_updates_scale_for_following_frames(self):
        text = (HEADER+'lattice parameter (alat) = 2 a.u.\n'
                'CELL_PARAMETERS (alat= 4D0)\n1 0 0\n0 1 0\n0 0 1\n'
                'ATOMIC_POSITIONS (alat)\n'+ATOMS+
                'lattice parameter (alat) = 8d0 a.u.\n'
                'ATOMIC_POSITIONS (alat)\n'+ATOMS)
        frames = self.frames(*self.run_conversion(text))
        self.assertEqual(len(frames), 2)
        self.assert_point(frames[0], [1.058354421806, .529177210903, .2645886054515])
        self.assert_point(frames[1], [2.116708843612, 1.058354421806, .529177210903])

    def test_fortran_exponents_and_constraints_are_numeric_not_atom_reordering(self):
        text = (HEADER+'CELL_PARAMETERS (angstrom)\n2D0 0 0\n1d0 3D0 0\n0 1D0 4d0\n'
                'ATOMIC_POSITIONS (crystal)\nC2 5D-1 2.5d-1 1.25D-1 1 0 1\nSi1 0d0 0D0 0d0 0 0 0\n')
        self.assert_point(self.frames(*self.run_conversion(text))[0], [1.25, .875, .5])

    def test_restart_replaces_atom_count_and_requires_it_again(self):
        first = HEADER+CELL+'ATOMIC_POSITIONS crystal\n'+ATOMS
        second = ('Program PWSCF\nnumber of atoms/cell = 1\n'
                  'ATOMIC_POSITIONS angstrom\nH .1 .2 .3\n')
        frames = self.frames(*self.run_conversion(first+second))
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[1], [('H', [.1, .2, .3])])
        result, output = self.run_conversion(first+second.replace('number of atoms/cell = 1\n', ''), 'old')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output, 'old')

    def test_initial_crystal_axes_supply_fixed_cell(self):
        text = (HEADER+'lattice parameter (alat) = 2 a.u.\n'
                'crystal axes: (cart. coord. in units of alat)\n'
                'a(1) = ( 1 0 0 )\na(2) = ( 0 2 0 )\na(3) = ( 0 0 3 )\n'
                'ATOMIC_POSITIONS (crystal)\n'+ATOMS)
        self.assert_point(self.frames(*self.run_conversion(text))[0],
                          [.529177210903, .529177210903, .39688290817725])

    def test_restart_replaces_cell_and_scale_without_reordering(self):
        first = HEADER+CELL+'ATOMIC_POSITIONS crystal\n'+ATOMS
        second = (HEADER+'lattice parameter (alat) = 4 a.u.\n'
                  'CELL_PARAMETERS (alat)\n1 0 0\n0 1 0\n0 0 1\n'
                  'ATOMIC_POSITIONS crystal\n'+ATOMS)
        frames = self.frames(*self.run_conversion(first+second))
        self.assertEqual(len(frames), 2)
        self.assert_point(frames[1], [1.058354421806, .529177210903, .2645886054515])

    def test_missing_restart_context_cannot_reuse_previous_run_cell_or_scale(self):
        first = HEADER+'lattice parameter (alat) = 4 a.u.\n'+CELL+'ATOMIC_POSITIONS crystal\n'+ATOMS
        for unit in ('crystal', 'alat'):
            with self.subTest(unit=unit):
                result, output = self.run_conversion(first+HEADER+f'ATOMIC_POSITIONS {unit}\n'+ATOMS, 'old valid xyz\n')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, 'old valid xyz\n')
                self.assertIn(unit, result.stderr.lower())

    def test_truncated_or_malformed_tail_does_not_publish_partial_success(self):
        valid = HEADER+CELL+'ATOMIC_POSITIONS crystal\n'+ATOMS
        for tail in (
            'ATOMIC_POSITIONS angstrom\nC 0 0 0\n',
            'CELL_PARAMETERS angstrom\n1 0 0\n0 1 0\n',
            'ATOMIC_POSITIONS angstrom\nC nan 0 0\nSi 0 0 0\n',
            'ATOMIC_POSITIONS crystal_sg\n'+ATOMS,
            'number of atoms/cell = invalid\nATOMIC_POSITIONS angstrom\n'+ATOMS,
            'CELL_PARAMETERS furlong\n1 0 0\n0 1 0\n0 0 1\n',
            'CELL_PARAMETERS angstrom\n1 0 0\n0 0 0\n0 0 1\n',
            'ATOMIC_POSITIONS angstrom\n'+ATOMS+'H 1 2 3\n',
        ):
            with self.subTest(tail=tail):
                result, output = self.run_conversion(valid+tail, 'old valid xyz\n')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, 'old valid xyz\n')

    def test_missing_context_and_empty_input_leave_no_new_output(self):
        for text in ('', HEADER+'ATOMIC_POSITIONS crystal\n'+ATOMS,
                     HEADER+'ATOMIC_POSITIONS alat\n'+ATOMS,
                     HEADER+'ATOMIC_POSITIONS\n'+ATOMS,
                     'ATOMIC_POSITIONS angstrom\n'+ATOMS):
            with self.subTest(text=text):
                result, output = self.run_conversion(text)
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(output)


if __name__ == '__main__':
    unittest.main()
