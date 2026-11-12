# qbox multi-CIF repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Follow file ownership and do not revert other workers.

**Goal:** Repair all eleven confirmed multi-CIF defects and release a verified qbox 0.1.2 to the reachable fleet.

**Architecture:** Reuse the existing shell staging/structure context, extract reusable CIF validation and original-cell paths, and add a streaming coordinate-unit reader. Keep computation identity and atom mapping explicit.

**Tech Stack:** Bash, Python >=3.10, optional ASE/pymatgen/SeeK-path/numpy; existing QE/Multiwfn installations.

**Spec:** `docs/superpowers/specs/2026-11-12-qbox-multicif-repair-design.md`.

## Global Constraints

- Start from clean repair worktree at 35f416d; preserve main user changes and original calculation/audit files.
- Product dependency declarations remain optional; CLI task listing/import works without scientific dependencies.
- No automatic physical idealization, occupation ordering, fitting-window expansion or QE nosym workaround.
- Native runs serial, at most 2 MPI ranks and OMP/MKL/OpenBLAS=1; Multiwfn thread limit 1.
- Each owner first writes/runs failing regression tests, then fixes, then runs the relevant suites. Root alone commits/releases after review.

## Review Focus

- Magnetic labels and interleaved species preserve per-atom ordering and velocities (Tasks1/4).
- Partial symmetry special positions and explicitly expanded non-P1 cells do not duplicate atoms (Task1).
- Atomic output failure preserves old bytes/mode across fallback and automatic VASP conversion (Task4).
- Optional dependencies absent retain supported basic cases and fail unsupported semantics explicitly (Task1).
- Restart trajectories, changing frame cell/alat and final incomplete frames have correct scale or explicit failure (Task2).

### Task 1: Validated CIF and actual-cell paths — worker A

**Files:** own `src/qbox/io/cif_structure.py` (new), `io/convert_*.py`, `io/kpath.py`, `io/phonon_paths.py`, `postprocess/unfold_geometry.py`; corresponding new/affected Python tests only. Do not edit shell files.

**Interfaces:** expose `python -m qbox.io.cif_structure validate INPUT.cif` for root's shell preflight (0 success, nonzero diagnostic), and a documented function for strict ordered CIF loading. Provide a kpath CLI mode that consumes the actual QE structure snapshot (cell/atoms), or document its exact proposed arguments to root before integration. Reuse existing optional dependencies without importing them at package top level.

- [x] Add/run failures for partial occupancy, invalid cell/coordinates, symmetry expansion/special positions and first-block ambiguity; normal ordered/P1 cases pass.
- [x] Implement shared validation and prevent semantic-failure fallback; preserve valid ordinary conversions and order-aware mappings.
- [x] Add/run actual-cell path failures on Si8, triclinic and rotated cells, plus unfold path basis; fix using original-cell paths and correct segment metrics.
- [x] Run relevant Python tests and write implementation/test evidence under the task record directory.

### Task 2: Trajectory units and effective-mass outcomes — worker B

**Files:** own `src/qbox/io/qe_trajectory.py` (new), `src/qbox/postprocess/effective_mass_vasp.py`, `src/qbox/legacy/effective_mass.sh` if required, and corresponding new Python/shell tests. Do not edit `legacy/structure.sh`; root wires the reader there.

**Interfaces:** `python -m qbox.io.qe_trajectory INPUT OUTPUT` writes XYZ in Å and returns nonzero before publishing on invalid/missing context. Root supplies a staged OUTPUT. Fitter retains standalone standard-library-compatible file publication.

- [x] Add/run red tests for four coordinate units, per-frame cell/alat, restart reset and truncation against independently known Å coordinates.
- [x] Implement streaming reader using explicit QE scale metadata; keep input order and finite complete frames.
- [x] Add/run empty-fit preservation/non-success and known parabola correctness tests; fix before opening final result.
- [x] Verify shared ordinary/unfold wrapper status behavior and report results.

### Task 3: Species validation and LDOS calculation identity — worker C

**Files:** own `src/qbox/legacy/pw_settings.sh`, `src/qbox/legacy/input_postprocess.sh`, optional focused Python identity helper, and new regression tests. Root owns `input_pw.sh/input_md.sh` and will add agreed validation calls.

**Interfaces:** expose `qe_validate_selected_species LIBRARY` (0 success; nonzero useful diagnostic) using existing loaded QE_STRUCT species state; document any needs before root integration. LDOS resolution reads existing namelists/reference metadata, supports explicit override and checks contradictions.

- [x] Add/run Xx first/last species, missing/mismatched pseudo and valid UPF1/2/PAW/USPP regression cases.
- [x] Implement common finite mass/identity/pseudo validation without stale index inheritance.
- [x] Add/run LDOS `.scf.in/.nscf.in`, actual prefix differs from filename, conflict and explicit-choice cases; fix resolver.
- [x] Run focused shell/Python suites and report evidence.

### Task 4: Shared shell integration, velocities and transactional conversion — root

**Files:** own `legacy/state.sh`, `legacy/cluster.sh`, `legacy/input_md.sh`, `legacy/input_pw.sh`, `legacy/structure.sh`, root's new regression suite, test fixture integration, version/changelog and documentation.

- [x] Capture current public red reproductions for Q01/Q02/Q05/Q07 before changes.
- [x] Add explicit staged dependency argument(s), integrate expanded structure context into task35, preserve subset velocity matching and propagate validation failure.
- [x] Use actual copied geometry/snapshot for bands, integrate shared CIF/species preflights, and publish conversions through existing staging helpers.
- [x] Wire streaming XYZ reader while preserving staged-output error cleanup.
- [x] Run new regressions and existing full shell/Python suites, repair only justified fixture expectations and integration errors.

### Task 5: Review, installed release validation and fleet rollout — root plus independent reviewer

- [x] Review each worker diff against the spec, then independent whole-change review. Resolve all actionable correctness issues; record rulings/evidence.
- [ ] Set patch version 0.1.2; build one wheel; verify fresh installed public reproductions of all eleven defects, prior valid cases and terminal interactions.
- [ ] Run representative native Si/Al/SiC workflows and trajectory fixtures, with resource guard and numerical assertions.
- [ ] Prepare one candidate release per reachable node using isolated record paths; verify same wheel/package hash and ordinary-user launchers before switching current.
- [ ] Activate 7B12 first, verify, then remaining reachable nodes; preserve old releases and wang Bash wrapper. Verify original files, package hashes, process cleanup, account entrypoints and rollback instructions.
- [ ] Commit source changes and complete an evidence-linked Chinese report; no Git push required.
