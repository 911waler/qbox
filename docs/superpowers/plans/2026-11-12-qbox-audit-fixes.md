# Qbox Audit Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Repair the confirmed qbox defects, remove unsupported PBEsol, and release a verified 0.1.1 consistently to seven reachable NWU-911 nodes.

**Architecture:** Keep the Bash/Python boundary and reuse existing file transactions and scientific routines. Three disjoint owners implement input, workflow and interaction fixes concurrently; the primary agent integrates, reviews, packages and handles fleet runtime/deployment work.

**Tech Stack:** Bash, Python 3.12 deployment runtime, unittest, existing Shell tests, QE 7.5, SSH/Paramiko.

**Spec:** `docs/superpowers/specs/2026-11-12-qbox-audit-fixes-design.md`

## Global Constraints

- Source worktree: `/home/waler/QEtoolkit/qbox-audit-fixes`; never edit `/opt/nwu911` from worker tasks.
- Original user calculation files are read-only. Native validation is capped at 2 MPI ranks and one computational thread.
- Preserve functional numbers `1=PBE, 2=PBE0, 4=HSE06, 5=pz`; reject old `3` visibly.
- Preserve original main's three uncommitted files; the repair branch already includes their exact baseline.
- New failure paths must leave prior valid output intact and return meaningful nonzero status.
- No automatic change to symmetry, scientific method, pseudopotential choice, or input geometry.
- Workers are not alone in the codebase: respect ownership and do not revert others' edits. Root alone commits shared changes and runs the full suite after integration.
- Tests must demonstrate the old failure before implementation and the repaired behavior afterward; use actual generated content and numerical assertions.

## Review Focus

- Repeated generation after an earlier magnetic/metallic choice: no stale state or namelists (Task1).
- Old scripted PBEsol answer3: visible rejection, never silent HSE selection (Task1).
- Missing CBM with an old result on disk: no stale effective-mass fit (Task2).
- Full-width adjacent values and Fortran exponents: no numeric corruption or token skipping (Task2).
- Invalid multi-token menu input, EOF, timeout and user back buttons: separate and bounded behavior (Task3; input-file owners handle their call sites).

## Task 1: Input generation and its menu call sites

**Ownership:** `src/qbox/legacy/input_pw.sh`, `input_phonon.sh`, `input_postprocess.sh`, `input_md.sh`; a focused new NEB validation module under `src/qbox/io/` if useful. Tests: new `tests/cases/test_audit_inputs.sh`, existing `test_pw_generation.sh`, `test_phonon_writers.sh`; new focused Python tests if a validator is extracted. Do not edit shared state/dispatch helpers.

**Interfaces:** Consume existing `qe_read_choice`, `qe_read_choice_with_timeout`, `qe_atomic_rewrite`, staging/publication helpers. Task3 owns shared readers and keeps signatures compatible. Task1 owns EOF fixes for tasks5/7/9 and invalid choices in the input menus. Task3 owns the other EOF sites.

- [ ] Add regression cases that first fail for removed-choice handling, negative magnetization under C locale, repeated DOS/PDOS output and NEB malformed endpoints; save red output in repair records.
- [ ] Replace PBEsol select with explicit stable numeric mapping; guard supported functional state before writing. Correct tests that currently lock in the magnetization bug, preserving baseline user-added tests.
- [ ] Use freshly initialized local numeric magnetic state; preserve positive/negative values and clear state across sequential generations. Test +/-0.5, mixed signs, signed zero and locale consistency.
- [ ] Refactor DOS/PDOS renderers to emit complete content and publish through `qe_atomic_rewrite`. Test both selection orders, one namelist, cancellation and renderer failure preservation.
- [ ] Validate NEB template/endpoints before publication: units, exact nat, finite coordinates, species at each index, last incomplete block rejection, quoted paths. Do not reinterpret unsupported units. Test 31/33 endpoints for nat32 and normal angstrom input.
- [ ] Replace silent invalid menu behavior and honor failed reads for tasks5/7/9; no output on EOF. Keep existing back/exit semantics.
- [ ] Run owned Shell/Python tests and real-CIF focused input checks; report green results, changed files and remaining concerns in the task report. Root performs the final full suite.

## Task 2: Effective-mass and phonon workflows

**Ownership:** `src/qbox/legacy/effective_mass.sh`, `band_edges.sh` if necessary, `phonon_workflows.sh`; `src/qbox/postprocess/phonon_plot.py`, `phonon_plot_data.py`; `src/qbox/io/phonon_workflow.py`; a new shared MATDYN reader. Tests: new `tests/cases/test_audit_workflows.sh`, `test_phonon_workflow.sh`, `test_qbox_postprocess.sh`, focused phonon Python tests. Do not edit input_phonon.sh or shared state/dispatch.

**Interfaces:** Reuse `qe_extract_band_edge_dat` and `qe_builtin_calc_em_qe`; introduce a small explicit-argument fitter used by18 and25 instead of nested interactive CLI calls. Shared parser returns the same shapes current consumers expect, with stricter validation.

- [ ] Add failing tests for task18 real fixture postprocessing/stale CBM and raw native fixed-width files; save red output.
- [ ] Replace task18's numeric menu dispatch with shared extraction/fitting routines. Keep task24/25 interactive compatibility and current checks. Correct command-report text via stable task names.
- [ ] Implement the shared `.freq`/`.freq.gp` reader: ordinary whitespace, exact fixed widths (6F10.4 / F10.6,3X,999F10.4), E/e/D/d exponent support, finite numbers and exact expected counts. Preserve leading columns; do not use partial regex token recovery or split on minus signs.
- [ ] Route all three consumers through the reader, retaining path/segment validation. Test raw27x96 fixture unchanged, adjacent signed/full-width positive fields, exponents, truncated/extra/garbage/asterisk/nonfinite data.
- [ ] Add actionable C3v failure summary with log location, keeping nonzero status and stopped downstream steps; never retry with changed symmetry automatically.
- [ ] Run owned tests plus existing real-data replay with adjusted success expectations; report green evidence and changed files. Root runs bounded native validation later.

## Task 3: Shared interaction, EOF and help

**Ownership:** `src/qbox/legacy/dispatch.sh`, `state.sh`, `convergence.sh`, `nscf.sh`, `cluster.sh`, `structure.sh`, `unfold.sh`, `pdos.sh`, `pdos_data.sh`; registry only if needed. Tests: new `tests/cases/test_audit_interaction.sh`, existing prompt/dispatch/cleanup/structure tests as needed. Do not edit Task1 input files or Task2 workflow files.

**Interfaces:** Keep `qe_read_choice` and timed helper signatures compatible; require exact one-token membership, visible retry output, meaningful EOF failure. Tell Task1 about any contract clarification promptly. Add a task32 menu adapter around `conver` using existing path/context helpers.

- [ ] Add red tests for invalid/multi-token choice, EOF, task32 missing-file prompt and old help commands; save evidence.
- [ ] Correct shared reader validation and keep prompt output visible. Distinguish successful blank line, EOF and real timeout; readers never decide main-menu navigation.
- [ ] Check failed reads in tasks10/30/35/37/38 and return promptly. Task1 handles5/7/9. Preserve each back-button convention and explicit-task behavior.
- [ ] Task32 asks for missing filename, rejects missing/invalid paths clearly and accepts valid partial output; existing file arguments still work.
- [ ] Replace stale PDOS/help numbers with stable supported `qbox --task` names or registry-derived numbers.
- [ ] If the demonstrated empty-array strict-shell failure can be repaired locally, add safe guards without altering staging-copy baseline. Runtime selection on wang remains root's responsibility; no dependency installation.
- [ ] Run owned tests and PTY recovery/EOF checks; report green evidence and changed files.

## Task 4: Integration, runtime repair and fleet release

**Ownership:** Primary agent; version/docs, integration harnesses and `repair-records/20261112-qbox-0.1.1/` / new deployment-records. No worker overlaps.

**Interfaces:** Consume worker reports and existing audit fixtures; use one built wheel and exact source commit for every node. Credentials remain memory-only through existing connection helpers.

- [ ] Preserve user diff/hashes, establish baseline, maintain ledger, inspect each task diff for specification and quality; fix review findings with the responsible worker.
- [ ] Run full `QBOX_PYTHON=/opt/nwu911/qetoolkit/current/venv/bin/python bash tests/run.sh`, Shell syntax, Python compilation and diff whitespace checks. Update audit probes to test fixed expectations while preserving original audit artifacts.
- [ ] Inspect wang runtime paths first; use an existing compatible private Bash if present. Otherwise provision a private Bash runtime. Provide a compatible unfold.x in the managed QE environment, test dependency resolution and native execution. Never replace system Bash.
- [ ] Version0.1.1, build wheel without modifying the production venv, inspect archive and verify source/wheel behavior. Prepare root-owned new releases with independent dependency copies and rollback records; do not mutate old releases.
- [ ] Candidate validation as ordinary users: full regressions, PTY/input defect cases, analytic/real-data postprocessing, bounded native SCF/bands/PDOS/LDOS/optics/effective-mass/unfold. Original-symmetry phonon may still fail in QE; verify accurate diagnostics and explicit separate nosym control/parser checks without changing user inputs.
- [ ] Activate on7B12 after candidate verification, then other6. Verify all login entries, version, wheel/file hashes, resolved Bash/unfold paths, outputs and clean process termination. Roll back an activation if its post-switch checks fail.
- [ ] Complete whole-branch independent review, final report and evidence index; keep original main changes intact and clearly identify final source branch/release/rollback paths.
