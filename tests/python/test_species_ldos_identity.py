import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from qbox.io.ldos_identity import reference_identities, resolve_identity
from qbox.io.ldos_reference import main as reference_main
from qbox.io.species_validation import validate_species


class LDOSIdentityTests(unittest.TestCase):
    def test_pw_default_prefix_takes_precedence_over_filename_hints(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for suffix in ('scf', 'nscf', 'SCF', 'NSCF'):
                source = root / f'model.{suffix}.in'
                source.write_text('&CONTROL /\n')
                with self.subTest(suffix=suffix):
                    self.assertEqual(resolve_identity(source, fallback=source.stem,
                                                      generation_dir=root / 'LDOS')[0], 'pwscf')
                    self.assertEqual(resolve_identity(source, fallback='configured_name',
                                                      generation_dir=root / 'LDOS')[0], 'pwscf')
                    with self.assertRaisesRegex(ValueError, "conflict"):
                        resolve_identity(source, override=source.stem, generation_dir=root / 'LDOS')

    def test_reference_bare_relative_save_location(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "nscf.out"
            reference.write_text("Writing output to work/real.save/\n")
            self.assertEqual(reference_identities(reference), {("real", root / "work")})

    def test_input_namelist_quotes_comments_and_nscf(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "different.nscf.in"
            source.write_text("&CONTROL calculation='nscf', prefix='chosen', ! prefix='wrong'\n outdir='./data space' /\n")
            self.assertEqual(resolve_identity(source, generation_dir=root / "LDOS"),
                             ("chosen", "../data space"))

    def test_outdir_disagreement_is_a_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "model.scf.in"
            source.write_text("&CONTROL prefix='same', outdir='./input-data' /\n")
            reference = root / "nscf.out"
            reference.write_text("Writing output to ./reference-data/same.save/\n")
            with self.assertRaisesRegex(ValueError, "conflict.*outdir"):
                resolve_identity(source, reference, generation_dir=root / "LDOS")

    def test_multiple_reference_identities_cannot_be_disambiguated_by_renaming(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "nscf.out"
            reference.write_text("./tmp/first.save/\n./tmp/second.save/\n")
            with self.assertRaisesRegex(ValueError, "conflict"):
                resolve_identity(reference=reference)
            with self.assertRaisesRegex(ValueError, "conflict"):
                resolve_identity(reference=reference, override="second", generation_dir=root / "LDOS")
            reference.write_text("./tmp/second.save/\n")
            self.assertEqual(resolve_identity(reference=reference, override="second", generation_dir=root / "LDOS"),
                             ("second", "../tmp"))

    def test_missing_reference_fields_remain_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            reference = Path(directory) / "scf.out"
            reference.write_text("the Fermi energy is 5.0 ev\nFFT dimensions: ( 12, 14, 16 )\n")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                reference_main([str(reference)])
            self.assertEqual(output.getvalue(), "- 5.0 12 14 16\n")


class SpeciesIdentityTests(unittest.TestCase):
    def test_upf1_identity_comes_from_header_not_info(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "selected.UPF"
            path.write_text("<PP_INFO>H Element</PP_INFO>\n<PP_HEADER>\n0 Version Number\nHe Element\nNC\n</PP_HEADER>\n")
            with self.assertRaisesRegex(ValueError, "He.*does not match H"):
                validate_species("H1", "H", "1.008", path)

    def test_mass_fortran_exponent_and_nonfinite(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "selected.UPF"
            path.write_text('<PP_HEADER element="H" pseudo_type="PAW"/>')
            validate_species("H1", "H", "1.008D+0", path)
            for mass in ("nan", "inf", "-inf", "1D999", "0", "-1"):
                with self.subTest(mass=mass), self.assertRaisesRegex(ValueError, "mass"):
                    validate_species("H1", "H", mass, path)


if __name__ == "__main__":
    unittest.main()
