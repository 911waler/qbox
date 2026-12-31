"""Pure rendering contracts supplement the shell NEB failure/publication tests."""
import unittest

from qbox.io.neb_inputs import render_neb
from qbox.io.wannier_inputs import parse_namelists


TEMPLATE = """&CONTROL calculation='relax', prefix='quoted ! name', outdir='./scratch dir',
 nstep=20, etot_conv_thr=1d-5, forc_conv_thr=1d-4 /
&SYSTEM ibrav=0, nat=2, ntyp=2 /
&ELECTRONS conv_thr=1d-8 /
&IONS ion_dynamics='bfgs' /
&CELL cell_dynamics='bfgs' /
ATOMIC_SPECIES
C 12 C.upf
Si 28 Si.upf
CELL_PARAMETERS angstrom
5 0 0
0 5 0
0 0 5
ATOMIC_POSITIONS angstrom
C 0 0 0 0 1 0
Si 1 2 3
K_POINTS gamma
"""
ENDPOINT = """Program PWSCF
bravais-lattice index = 0
number of atoms/cell = 2
Begin final coordinates
CELL_PARAMETERS (angstrom)
5 0 0
0 5 0
0 0 5
ATOMIC_POSITIONS (angstrom)
C -0.5 +0.0 1D-2 0 1 0
Si 1 2 3
End final coordinates
JOB DONE.
"""
FINAL = ENDPOINT.replace("+0.0", "+0.3")


class NEBInputTests(unittest.TestCase):
    def test_compact_template_keeps_physical_settings_and_quoted_paths(self):
        output = render_neb(TEMPLATE, ENDPOINT, FINAL)
        engine = output.split('BEGIN_ENGINE_INPUT\n', 1)[1].split('BEGIN_POSITIONS', 1)[0]
        values = parse_namelists(engine)
        self.assertEqual(values['control'], {
            'calculation': 'scf', 'prefix': 'quoted ! name', 'outdir': './scratch dir', 'restart_mode': 'from_scratch'})
        self.assertEqual(values['electrons']['conv_thr'], 1e-8)
        self.assertNotIn('ions', values)
        self.assertNotIn('cell', values)
        self.assertIn('K_POINTS gamma', output)
        self.assertEqual(output.count('C -0.5 +0.0 1D-2 0 1 0'), 1)
        self.assertEqual(output.count('C -0.5 +0.3 1D-2 0 1 0'), 1)

    def test_coincident_endpoints_are_not_a_path(self):
        with self.assertRaisesRegex(ValueError, '0.01 bohr'):
            render_neb(TEMPLATE, ENDPOINT, ENDPOINT)

    def test_control_comments_between_assignment_and_value_are_preserved(self):
        for key, value in (('nstep', '20'), ('etot_conv_thr', '1d-5'),
                           ('forc_conv_thr', '1d-4')):
            with self.subTest(key=key):
                before_equals = f'! keep comment before {key} equals'
                before_value = f'! keep comment before {key} value; {key}=99'
                template = TEMPLATE.replace(
                    f'{key}={value}',
                    f'{key} {before_equals}\n = {before_value}\n {value}')
                output = render_neb(template, ENDPOINT, FINAL)
                engine = output.split('BEGIN_ENGINE_INPUT\n', 1)[1].split('BEGIN_POSITIONS', 1)[0]
                self.assertEqual(parse_namelists(engine)['control'], {
                    'calculation': 'scf', 'prefix': 'quoted ! name', 'outdir': './scratch dir', 'restart_mode': 'from_scratch'})
                self.assertIn(before_equals, engine)
                self.assertIn(before_value, engine)
                self.assertIn("prefix='quoted ! name'", engine)
                self.assertIn("outdir='./scratch dir'", engine)

    def test_last_incomplete_block_cannot_fall_back_to_earlier_valid_geometry(self):
        incomplete = ENDPOINT + '\nATOMIC_POSITIONS (angstrom)\nC 0 0 0\n'
        with self.assertRaisesRegex(ValueError, 'final endpoint:.*完整末态'):
            render_neb(TEMPLATE, ENDPOINT, incomplete)

    def test_invalid_endpoint_rows_are_never_coerced_to_zero(self):
        for row in ('C nan 0 0', 'C 1e999 0 0', 'C bad 0 0', 'C 0 0',
                    'C 0 0 0 0 1 9', 'Si 0 0 0'):
            with self.subTest(row=row), self.assertRaises(ValueError):
                render_neb(TEMPLATE, ENDPOINT.replace('C -0.5 +0.0 1D-2 0 1 0', row), FINAL)

    def test_template_geometry_must_be_complete_and_explicit_angstrom(self):
        for source in (TEMPLATE.replace('nat=2', 'nat=3'),
                       TEMPLATE.replace('Si 1 2 3', 'Si nan 2 3'),
                       TEMPLATE.replace('ibrav=0, ', ''),
                       TEMPLATE.replace('ATOMIC_POSITIONS angstrom', 'ATOMIC_POSITIONS crystal'),
                       TEMPLATE.replace('CELL_PARAMETERS angstrom', 'CELL_PARAMETERS bohr')):
            with self.subTest(source=source), self.assertRaises(ValueError):
                render_neb(source, ENDPOINT, FINAL)


if __name__ == '__main__':
    unittest.main()
