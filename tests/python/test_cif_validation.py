"""CIF semantic validation and publication regressions from the multi-CIF audit."""
from contextlib import redirect_stdout
import io
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import json
import importlib.util

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
FIXTURES = ROOT / 'tests/fixtures/structures/cif-validation'


class ConversionRegressions(unittest.TestCase):
    def convert(self, name, output, backend='basic'):
        args = ['cif2vasp', str(FIXTURES / name), str(output)]
        if backend == 'ase':
            args = args[1:]
        return subprocess.run([sys.executable, '-m', 'qbox.io.convert_'+backend, *args],
                              text=True, capture_output=True)

    def test_semantic_errors_never_produce_poscar(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ('partial_occupancy.cif', 'mixed_occupancy.cif', 'zero_cell.cif',
                         'negative_cell.cif', 'impossible_angle.cif', 'nonfinite_coordinate.cif',
                         'truncated_loop.cif'):
                with self.subTest(name=name):
                    target = Path(folder) / 'out.vasp'
                    target.write_text('old result\n')
                    result = self.convert(name, target)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertEqual(target.read_text(), 'old result\n')

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_symmetry_expands_without_losing_special_positions(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'out.vasp'
            result = self.convert('symmetry_pminus1.cif', target)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(target.read_text().splitlines()[6].split(), ['2'])

    def test_first_block_cell_and_atoms_are_selected_together(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'out.vasp'
            result = self.convert('multiple_blocks.cif', target)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = target.read_text().splitlines()
            self.assertAlmostEqual(float(rows[2].split()[0]), 3.839589821842953)
            self.assertEqual(rows[5].split(), ['Si'])

    def test_failed_backends_preserve_existing_output(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'out.vasp'
            for backend in ('basic', 'ase', 'pymatgen'):
                with self.subTest(backend=backend):
                    target.write_text('old result\n')
                    result = self.convert('missing_cell.cif', target, backend)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(target.read_text(), 'old result\n')

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_magnetic_species_labels_survive_every_backend_roundtrip(self):
        from qbox.io.cif_structure import load_ordered_cif
        text = (FIXTURES/'symmetry_pminus1.cif').read_text().replace(
            'Si1 Si 0.1 0.2 0.3 1', 'Fe1 Fe_up 0.1 0.2 0.3 1\nFe2 Fe_down 0 0 0 1')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'magnetic.cif'
            source.write_text(text)
            expected = load_ordered_cif(source)
            for backend in ('basic','ase','pymatgen'):
                with self.subTest(backend=backend):
                    target, restored = root/'magnetic.vasp', root/'restored.cif'
                    forward = [str(source),str(target)]
                    reverse = [str(target),str(restored)]
                    if backend!='ase':
                        forward.insert(0,'cif2vasp')
                        reverse.insert(0,'vasp2cif')
                    for args in (forward,reverse):
                        result = subprocess.run([sys.executable,'-m','qbox.io.convert_'+backend,*args],
                                                capture_output=True,text=True)
                        self.assertEqual(result.returncode,0,result.stderr)
                    actual = load_ordered_cif(restored)
                    self.assertEqual(actual.labels,expected.labels)
                    self.assertEqual(actual.elements,expected.elements)


@unittest.skipUnless(importlib.util.find_spec('seekpath'),'optional seekpath is absent')
class KpathBasisRegressions(unittest.TestCase):
    def test_path_coordinates_and_spacing_use_original_cell(self):
        import numpy as np
        import seekpath
        from qbox.io import kpath
        from types import SimpleNamespace
        for name in ('si_cubic8.cif', 'triclinic_si2.cif'):
            cell = kpath.load_crystal_structure(FIXTURES / name)
            with self.subTest(name=name):
                self.check_path(cell, kpath, np, seekpath, SimpleNamespace)
                angle = .37
                rotation = np.array([[math.cos(angle),-math.sin(angle),0],
                                     [math.sin(angle),math.cos(angle),0],[0,0,1]])
                rotated = (np.asarray(cell[0])@rotation, cell[1], cell[2])
                self.check_path(rotated, kpath, np, seekpath, SimpleNamespace)

    def check_path(self, cell, kpath, np, seekpath, namespace):
        expected = seekpath.get_path_orig_cell(cell)
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            kpath.print_qe_kpoints(cell, namespace(mode='spacing', spacing=.07, points=20))
        lines = buffer.getvalue().splitlines()
        actual = {row.split('!')[1].strip(): [float(v) for v in row.split()[:3]]
                  for row in lines if '!' in row}
        reciprocal = 2*np.pi*np.linalg.inv(cell[0]).T
        for label, coords in actual.items():
            np.testing.assert_allclose(coords, expected['point_coords'][label], atol=5.1e-7)
        first = next(row for row in lines if '!' in row)
        start,end = expected['path'][0]
        length = np.linalg.norm((np.array(expected['point_coords'][end])-
                                expected['point_coords'][start])@reciprocal)
        self.assertEqual(int(first.split()[3]), math.ceil(length/.07))

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_unfold_uses_primitive_input_reciprocal_basis(self):
        import numpy as np
        import seekpath
        from pymatgen.core import Structure
        from qbox.io.cif_structure import load_ordered_cif
        from qbox.postprocess.unfold_geometry import main
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = load_ordered_cif(FIXTURES/'si_cubic8.cif')
            primitive = Structure(source.lattice,source.elements,source.positions)
            supercell = primitive.copy()
            supercell.make_supercell([2,1,1])
            p, s = root/'primitive.cif', root/'supercell.cif'
            primitive.to(filename=str(p))
            supercell.to(filename=str(s))
            with redirect_stdout(io.StringIO()):
                main([str(p),str(s),str(s),'.07',str(root/'out')])
            result = json.loads((root/'out/unfold-metadata.json').read_text())
            expected = seekpath.get_path_orig_cell(source.seekpath_cell())
            reciprocal = 2*np.pi*np.linalg.inv(source.lattice).T
            for item in result['segment_point_counts']:
                start,end = (expected['point_coords'][item[key]] for key in ('start','end'))
                length = np.linalg.norm((np.array(end)-start)@reciprocal)
                self.assertAlmostEqual(item['length_inverse_angstrom'], length,places=8)
                self.assertEqual(item['points'],math.ceil(length/.07))
            pc = np.asarray(result['expanded_kpoints_pc_fractional'])
            sc = np.asarray(result['expanded_kpoints_sc_fractional'])
            np.testing.assert_allclose(sc,pc@np.array(result['M_rows']).T,atol=1e-12)


class StrictReaderTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_rounded_sic_special_positions_are_not_extra_atoms(self):
        from qbox.io.cif_structure import load_ordered_cif
        structure = load_ordered_cif(FIXTURES/'sic_4h_rounded.cif')
        self.assertEqual(structure.elements, ['Si']*4 + ['C']*4)
        self.assertEqual(structure.source_to_output, [[0,1],[2,3],[4,5],[6,7]])
        self.assertEqual(structure.positions[2], [.33333333,.66666667,.43784198])
        self.assertEqual(structure.labels, ['Si4+']*4 + ['C4-']*4)

    def test_nearby_independent_p1_sites_are_not_merged(self):
        from qbox.io.cif_structure import load_ordered_cif
        text = '''data_close
_cell_length_a 5
_cell_length_b 5
_cell_length_c 5
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_IT_number 1
loop_
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
Si 0.1 0.2 0.3
Si 0.10000005 0.2 0.3
'''
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'close.cif'
            path.write_text(text)
            self.assertEqual(len(load_ordered_cif(path).positions), 2)

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_special_position_source_associations_and_species_labels(self):
        from qbox.io.cif_structure import load_ordered_cif
        text = (FIXTURES/'symmetry_pminus1.cif').read_text().replace(
            'Si1 Si 0.1 0.2 0.3 1', 'Fe1 Fe_up 0.1 0.2 0.3 1\nFe2 Fe_down 0 0 0 1')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'magnetic.cif'
            path.write_text(text)
            structure = load_ordered_cif(path)
            self.assertEqual(structure.labels,['Fe_up','Fe_up','Fe_down'])
            self.assertEqual(structure.elements,['Fe','Fe','Fe'])
            self.assertEqual(structure.source_indices,[0,0,1])
            self.assertEqual(structure.source_to_output,[[0,1],[2]])
            self.assertEqual(structure.positions[0],[.1,.2,.3])
            self.assertEqual(structure.positions[1],[.9,.8,.7])
            self.assertEqual(structure.seekpath_cell()[2],[1,1,2])

    def test_stdlib_only_p1_preserves_measured_coordinates(self):
        text = (FIXTURES/'symmetry_pminus1.cif').read_text().replace("'P -1'", "'P 1'").replace(
            '_space_group_IT_number 2','_space_group_IT_number 1').replace("'-x,-y,-z'\n",'')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'p1.cif'
            path.write_text(text)
            script = ('import sys; sys.path.insert(0,'+repr(str(ROOT/'src'))+'); '
                      'from qbox.io.cif_structure import load_ordered_cif; '
                      's=load_ordered_cif(sys.argv[1]); print(s.positions); '
                      'assert not any(k in sys.modules for k in ("numpy","ase","pymatgen","seekpath"))')
            result = subprocess.run([sys.executable,'-S','-c',script,str(path)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('0.1, 0.2, 0.3',result.stdout)
            path.write_text((FIXTURES/'symmetry_pminus1.cif').read_text())
            result = subprocess.run([sys.executable,'-S','-c',script,str(path)],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('requires optional pymatgen',result.stderr)

    def test_first_block_does_not_borrow_missing_cell_from_later_block(self):
        from qbox.io.cif_structure import load_ordered_cif
        text = (FIXTURES/'multiple_blocks.cif').read_text().replace(
            '_cell_length_a       3.839589821842953','',1)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'blocks.cif'
            path.write_text(text)
            with self.assertRaisesRegex(ValueError,'complete cell'):
                load_ordered_cif(path)

    def test_invalid_occupancy_and_angular_gram(self):
        from qbox.io.cif_structure import load_ordered_cif
        original = (FIXTURES/'symmetry_pminus1.cif').read_text()
        mutations = [original.replace('0.3 1','0.3 '+occupancy) for occupancy in
                     ('?', '.', 'nan', 'inf', '-1', '0', '.5', '1.1')]
        mutations.append(original.replace('_cell_angle_alpha 73','_cell_angle_alpha 170'))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'invalid.cif'
            for text in mutations:
                path.write_text(text)
                with self.subTest(text=text[-100:]), self.assertRaises(ValueError):
                    load_ordered_cif(path)

    def test_qe_snapshot_keeps_rotated_cell_and_distinct_species(self):
        from qbox.io.kpath import load_qe_structure
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'snapshot.in'
            path.write_text('&SYSTEM\n ibrav=0, nat=2, ntyp=2\n/\n'
                            'CELL_PARAMETERS angstrom\n0 4 0\n-5 0 0\n0 0 6\n'
                            'ATOMIC_POSITIONS crystal\nFe1 .123456789 0 0\nFe2 .5 .5 .5\n')
            cell, positions, types = load_qe_structure(path)
            self.assertEqual(cell,((0.,4.,0.),(-5.,0.,0.),(0.,0.,6.)))
            self.assertEqual(positions[0],(.123456789,0.,0.))
            self.assertEqual(types,[1,2])

    def test_multi_block_cli_reports_first_selection_and_rejects_partial(self):
        command = [sys.executable,'-m','qbox.io.cif_structure','validate']
        result = subprocess.run([*command,str(FIXTURES/'multiple_blocks.cif')],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('selected first data block',result.stderr)
        result = subprocess.run([*command,str(FIXTURES/'partial_occupancy.cif')],capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('occupancy',result.stderr)

    def test_control_words_inside_quoted_metadata_are_not_data_blocks(self):
        from qbox.io.cif_structure import load_ordered_cif
        text = (FIXTURES/'multiple_blocks.cif').read_text().replace(
            'data_si\n', "data_si\n_audit_creation_method 'data_label'\n_audit_note '_not_a_tag'\n")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'quoted.cif'
            path.write_text(text)
            result = load_ordered_cif(path)
            self.assertEqual(result.block_count,2)
            self.assertEqual(result.elements,['Si','Si'])


class SourceSnapshotIntegrityTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_original_sic_matches_real_multiwfn_snapshot(self):
        from qbox.io.cif_structure import check_qe_structure
        source = check_qe_structure(FIXTURES/'sic_4h_rounded.cif',
                                    FIXTURES/'sic_4h_multiwfn.in')
        self.assertEqual(len(source.positions), 8)
        self.assertEqual(source.labels, ['Si4+']*4 + ['C4-']*4)

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_oxidation_annotations_can_be_omitted_only_by_qe_backend(self):
        from qbox.io.cif_structure import load_ordered_cif, check_conversion
        from qbox.io.kpath import load_qe_snapshot
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'ionic.cif'
            for label in ('Si4+', 'Si+', 'Si4-'):
                with self.subTest(label=label):
                    source.write_text((FIXTURES/'symmetry_pminus1.cif').read_text().replace('Si1 Si', 'Si1 '+label))
                    snapshot = self.snapshot(root)
                    result = self.check(source, snapshot)
                    self.assertEqual(result.labels, [label, label])
                    cell, positions, labels = load_qe_snapshot(snapshot)
                    with self.assertRaisesRegex(ValueError, 'species'):
                        check_conversion(cell, labels, positions, load_ordered_cif(source))
                    with self.assertRaisesRegex(ValueError, 'species'):
                        self.check(source, self.snapshot(root, labels=('Al','Al')))

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_numbered_and_custom_species_cannot_be_erased(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'custom.cif'
            for label in ('Si1', 'Si_up', 'Si4+_up'):
                with self.subTest(label=label):
                    source.write_text((FIXTURES/'symmetry_pminus1.cif').read_text().replace('Si1 Si', 'Si1 '+label))
                    with self.assertRaisesRegex(ValueError, 'species'):
                        self.check(source, self.snapshot(root))

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_six_decimal_angstrom_backend_rounding_is_not_a_geometry_change(self):
        from qbox.io.cif_structure import check_qe_structure,check_conversion,load_ordered_cif
        from qbox.io.kpath import load_qe_snapshot
        for name in ('triclinic_si2','symmetry_pminus1'):
            with self.subTest(name=name):
                check_qe_structure(FIXTURES/(name+'.cif'),FIXTURES/(name+'-rounded.in'))
                # External-backend precision must not relax converter checks.
                cell,positions,labels = load_qe_snapshot(FIXTURES/(name+'-rounded.in'))
                with self.assertRaisesRegex(ValueError,'periodic coordinates'):
                    check_conversion(cell,labels,positions,load_ordered_cif(FIXTURES/(name+'.cif')))

    def test_cartesian_mutation_above_backend_precision_is_rejected(self):
        from qbox.io.cif_structure import check_qe_structure
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'mutated.in'
            text = (FIXTURES/'triclinic_si2-rounded.in').read_text()
            path.write_text(text.replace('1.079398000','1.079498000'))
            with self.assertRaisesRegex(ValueError,'periodic coordinates'):
                check_qe_structure(FIXTURES/'triclinic_si2.cif',path)

    def test_integrity_cli_accepts_p1_without_scientific_dependencies(self):
        from qbox.io.cif_structure import load_ordered_cif
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'p1.cif'
            source.write_text((FIXTURES/'symmetry_pminus1.cif').read_text().replace(
                "'P -1'", "'P 1'").replace('_space_group_IT_number 2',
                '_space_group_IT_number 1').replace("'-x,-y,-z'\n",''))
            structure = load_ordered_cif(source)
            snapshot = root/'actual.in'
            snapshot.write_text('&SYSTEM\n ibrav=0, nat=1,\n/\nCELL_PARAMETERS angstrom\n'+
                                ''.join(' '.join(str(v) for v in row)+'\n' for row in structure.lattice)+
                                'ATOMIC_POSITIONS crystal\nSi .1 .2 .3\n')
            script = ('import sys; sys.path.insert(0,'+repr(str(ROOT/'src'))+'); '
                      'from qbox.io.cif_structure import main; main(sys.argv[1:]); '
                      'assert not any(k in sys.modules for k in ("numpy","ase","pymatgen","seekpath"))')
            command = [sys.executable,'-S','-c',script,'check-qe',str(source),str(snapshot)]
            result = subprocess.run(command,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            snapshot.write_text(snapshot.read_text().replace('Si .1 .2 .3','Al .1 .2 .3'))
            result = subprocess.run(command,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('Error: CIF validation failed:',result.stderr)
            self.assertIn('species',result.stderr)

    def snapshot(self, root, *, labels=('Si','Si'), positions=((.1,.2,.3),(.9,.8,.7)),
                 scale=1, reverse=False):
        from qbox.io.cif_structure import load_ordered_cif
        structure = load_ordered_cif(FIXTURES/'symmetry_pminus1.cif')
        rows = list(zip(labels,positions))
        if reverse:
            rows.reverse()
        path = root/'actual.in'
        path.write_text('&SYSTEM\n ibrav=0, nat='+str(len(rows))+',\n/\n'
                        'CELL_PARAMETERS angstrom\n'+''.join(
                            ' '.join(str(value*scale) for value in row)+'\n' for row in structure.lattice)+
                        'ATOMIC_POSITIONS crystal\n'+''.join(
                            label+' '+' '.join(str(v) for v in position)+'\n' for label,position in rows))
        return path

    def check(self, cif, snapshot):
        from qbox.io import cif_structure
        self.assertTrue(hasattr(cif_structure,'check_qe_structure'),
                        'source-to-QE integrity validation has not been implemented')
        return cif_structure.check_qe_structure(cif,snapshot)

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_expanded_count_metric_and_periodic_positions_must_match_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = FIXTURES/'symmetry_pminus1.cif'
            self.check(source,self.snapshot(root,reverse=True))
            for kwargs in ({'labels':('Si',),'positions':((.1,.2,.3),)},
                           {'scale':1.01}, {'positions':((.1,.2,.3),(.8,.8,.7))},
                           {'labels':('Si','Al')}):
                with self.subTest(kwargs=kwargs),self.assertRaisesRegex(ValueError,'conversion changed'):
                    self.check(source,self.snapshot(root,**kwargs))

    @unittest.skipUnless(importlib.util.find_spec('pymatgen'),'optional pymatgen is absent')
    def test_magnetic_labels_may_not_be_collapsed_in_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'source.cif'
            source.write_text((FIXTURES/'symmetry_pminus1.cif').read_text().replace('Si1 Si','Fe1 Fe_up'))
            self.check(source,self.snapshot(root,labels=('Fe_up','Fe_up')))
            for labels in (('Fe','Fe'),('Fe_up','Fe_down')):
                with self.subTest(labels=labels),self.assertRaisesRegex(ValueError,'species'):
                    self.check(source,self.snapshot(root,labels=labels))


if __name__ == '__main__':
    unittest.main()
