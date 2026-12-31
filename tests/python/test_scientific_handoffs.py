"""Scientific boundary cases using small, local format fixtures."""
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from qe_fixture import silicon_save
from test_phonon_workflow import SCF
from qbox.io import pw_checkpoint as checkpoint
from qbox.io.band_path import path_vertices
from qbox.io.band_sources import checked_filling
from qbox.io.band_precision import EDGES
from qbox.io.fatband_soc import spin_variant
from qbox.io.file_records import digest
from qbox.io.phonon_provenance import _text_layout, _xml_layout
from qbox.io.upf_header import parse_header
from qbox.io.wannier_inputs import parse_namelists
from qbox.postprocess.band_edges import ordered_bands


class ScientificHandoffs(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.root = Path.cwd()

    def test_branch_can_only_reuse_its_own_scf_and_complete_wave_set(self):
        branch = self.root / "FATBAND/si/noSOC"
        branch.mkdir(parents=True)
        Path("pseudo").mkdir()
        Path("pseudo/Si.upf").write_text('<PP_HEADER element="Si" pseudo_type="NC" z_valence="4"/>')
        source, log = branch / "scf.in", branch / "scf.out"
        scf = SCF.replace('../old-tmp', 'FATBAND/si/noSOC/tmp').replace(", wfcdir='../old-wfc'", "")
        source.write_text(scf)
        saved = branch / 'tmp/silicon.save'
        token = checkpoint.begin(source, log, "silicon", "scf")
        silicon_save(saved)
        log.write_text(f"Writing output to {saved}/\nJOB DONE.\n")
        checkpoint.finish(source, log, "silicon", "scf", token)
        parent = checkpoint.verify(source, log, "silicon", "scf")
        mesh, output = branch / "mesh.in", branch / "mesh.out"
        mesh.write_text(scf.replace("'scf'", "'nscf'"))
        token = checkpoint.begin(mesh, output, "silicon", "nscf", log)
        xml = saved / "data-file-schema.xml"
        xml.write_text(xml.read_text().replace(">scf<", ">nscf<"))
        for wave in saved.glob("wfc*.dat"):
            original = wave.read_bytes()
            wave.unlink()
            wave.write_bytes(original)
        output.write_text(log.read_text())
        checkpoint.finish(mesh, output, "silicon", "nscf", token)
        record = checkpoint.verify(mesh, output, "silicon", "nscf")
        self.assertEqual(record["parent"], parent["id"])
        (saved / "wfc2.dat").unlink()
        with self.assertRaises(ValueError):
            checkpoint.verify(mesh, output, "silicon", "nscf")
        (saved / "charge-density.dat").write_bytes(b"foreign")
        with self.assertRaises(ValueError):
            checkpoint.verify(source, log, "silicon", "scf")

    def test_scf_extrema_limit_the_fatband_midpoint(self):
        from qbox.postprocess.fatband import _sampled_levels
        bands = dict(occupied_max_eV=1., empty_min_eV=3., separation_eV=2.)
        scf = self.root / "scf.out"
        scf.write_text("the Fermi energy is 1.5 ev\nJOB DONE.\n")
        def levels(**kwargs):
            return _sampled_levels(bands, None, scf, kwargs)
        self.assertEqual(levels(vbm_eV=2., cbm_eV=2.5)["zero_eV"], 2.25)
        self.assertEqual(levels(vbm_eV=2., occupied_only=True, error="缺少空带")["sampled_gap_eV"], 1.)
        for evidence in [dict(vbm_eV=4., cbm_eV=5.), dict(error="部分占据")]:
            report = levels(**evidence)
            self.assertIsNone(report["sampled_gap_eV"])
            self.assertEqual(report["path_gap_eV"], 2.)
            self.assertEqual(report["zero_eV"], 1.5)

    def test_xml_output_spin_and_width_override_input(self):
        from qbox.io.execution import _save_info, _save_matches
        xml = self.root / "schema.xml"
        xml.write_text("<espresso><input><lsda>false</lsda><nbnd>4</nbnd></input>"
                       "<output><band_structure><lsda>true</lsda><nbnd_up>4</nbnd_up>"
                       "<nbnd_dw>3</nbnd_dw></band_structure></output></espresso>")
        info = _save_info(xml, include_kpoints=True)
        self.assertEqual(info["lsda"], "true")
        self.assertFalse(_save_matches(None, {"nbnd": 4, "nspin": 2}, info, "bands"))

    def test_rounded_log_cannot_hide_fractional_occupation_or_close_path_gap(self):
        inputs = [self.root / name for name in ("scf.in", "scf.out", "bands.in", "band.out")]
        for source, log in zip(inputs[::2], inputs[1::2]):
            source.write_text("&SYSTEM occupations='smearing' /\n")
            log.write_text("number of electrons = 2\nJOB DONE.\n")
        data = self.root / "bands.dat.gnu"
        data.write_text("0 0.1000\n1 0.0999\n\n0 0.1000\n1 0.1001\n")
        edges = dict(rank=1, valence=[.09998, .09990], conduction=[.10002, .10010])
        def publish(evidence):
            path = self.root / EDGES
            path.write_text(json.dumps(dict(edges, scf_occupations=evidence)))
            (self.root / "bands-run.json").write_text(json.dumps(
                dict(channels=["bands"], sha256={data.name: digest(data), EDGES: digest(path)})))
        publish({"error": "存在部分占据"})
        with self.assertRaisesRegex(ValueError, "部分占据"):
            checked_filling(inputs)
        publish(dict(ranks=[1], gap_eV=.01, vbm_eV=.09, cbm_eV=.1))
        self.assertEqual(checked_filling(inputs), 1)
        vbm, cbm = ordered_bands(data)
        self.assertAlmostEqual(min(e for _, e in cbm) - max(e for _, e in vbm), .00004)
        publish(dict(ranks=[1], gap_eV=.01, vbm_eV=.11, cbm_eV=.12))
        with self.assertRaisesRegex(ValueError, "共同带隙"):
            checked_filling(inputs)

    def test_soc_off_keeps_spin_constraints(self):
        for field in ("b_field(3)=0.1", "constrained_magnetization='atomic'", "lforcet=.true."):
            text = "&system noncolin=.true., lspinorb=.true., nbnd=14, " + field + " /"
            result, spinor = spin_variant(text, parse_namelists(text)["system"], False)
            self.assertTrue(spinor)
            system = parse_namelists(result)["system"]
            self.assertFalse(system["lspinorb"])
            self.assertTrue(system["noncolin"])
            self.assertEqual(system["nbnd"], 14)

    def test_path_interpolation_uses_qe_rounding(self):
        card = "K_POINTS crystal_b\n4\n0 0 0 2.5\n.5 0 0 0d0\n.5 .5 0 1.0\n0 0 0 0\n"
        vertices, breaks = path_vertices(card)
        self.assertEqual([index for index, _ in vertices], [0, 3, 4, 5])
        self.assertEqual(breaks, [3])

    def test_upf_headers_ignore_commented_examples(self):
        text = '<!-- <PP_HEADER z_valence="6"/> --><PP_HEADER z_valence="4"/>'
        self.assertEqual(parse_header(text)["z_valence"], "4")
        for other in (text + text, '<PP_HEADER z_valence="4" Z_VALENCE="6"/>'):
            with self.assertRaises(ValueError):
                parse_header(other)

    def test_force_grids_need_finite_complete_ordered_tensors(self):
        rows = ["F", "1 1 1"]
        for i in range(1, 4):
            for j in range(1, 4):
                rows += [f"{i} {j} 1 1", "1 1 1 1e-4"]
        self.assertEqual(_text_layout(iter(rows).__next__, 1), (False, 0., (1, 1, 1)))
        for bad in ("1 1 2 1e-4", "1 1 1 nan", "1 1 1 1.0 0.1"):
            with self.assertRaises(ValueError):
                _text_layout(iter(rows[:-1] + [bad]).__next__, 1)
        def xml_layout(index):
            data = "<INTERATOMIC_FORCE_CONSTANTS><MESH_NQ1_NQ2_NQ3>1 1 1</MESH_NQ1_NQ2_NQ3>"
            tag = f"s_s1_m1_m2_m3.1.1.1.1.{index}"
            data += f"<{tag}><IFC>1 0 0 0 1 0 0 0 1</IFC></{tag}></INTERATOMIC_FORCE_CONSTANTS>"
            return _xml_layout(ET.iterparse(BytesIO(data.encode()), ("start", "end")), 1)
        self.assertEqual(xml_layout(1), (False, 0., (1, 1, 1)))
        with self.assertRaises(ValueError):
            xml_layout(2)
