# Audit workflow fixtures

These are unchanged copies from the 2026-11-12 same-CIF qbox audit on 7B12:
`validation-records/20261112-qbox-full-audit/workflows/fixtures/`.
The original archive is outside the repair worktree and remains read-only.
`SHA256SUMS` records the exact archived file bytes.

- `em-native`: QE 7.5 SCF/bands/bands.x output for the 32-atom same-CIF audit,
  127 electrons, 68 bands and 9 sampled k points. The expected non-spin
  SOMO/LUMO indices are 64/65. Tests replace native execution at the command
  boundary and retain the real extraction, conversion and fitting routines.
- `phonon-native-fixedwidth`: QE 7.5 MATDYN output with 27 q points and
  96 branches, plus its corresponding path input/metadata. The first three
  frequencies are -6532.0875, -5355.4464, -4256.1144 cm^-1. These raw files
  exercise adjacent signed F10.4 fields without whitespace normalization.

These are low-cost, scientifically unconverged audit calculations. Their
frequencies and effective masses are file-format/workflow regression evidence,
not predictions of material properties. Tests run no native MPI calculation.
