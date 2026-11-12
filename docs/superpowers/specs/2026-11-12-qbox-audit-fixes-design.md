# qbox audit fixes — approved scope

The user approved implementation of the repair proposal on 2026-11-12 after the seven-node audit. PBEsol is explicitly removed because the deployed environment does not support it. Source repair, regression verification, seven-node validation and a reversible fleet release are authorized by that approval.

## Intent

Preserve user choices in generated scientific inputs, make supported workflows complete correctly, and give useful terminal feedback. Audit evidence: `/home/waler/QEtoolkit/validation-records/20261112-qbox-full-audit/REPORT.md`.

## Approach

Use focused changes within the existing Bash/Python architecture. Reuse atomic publication, task registration and existing scientific algorithms. A broad rewrite would expand the regression surface without helping the known failures; changing only menu numbers would leave fragile nested prompts. Use explicit backend helpers for effective mass and a shared MATDYN reader instead.

## Required behavior

- Remove PBEsol; preserve functional choices `1=PBE, 2=PBE0, 4=HSE06, 5=pz`. Old choice `3` is rejected visibly. Unknown functional states cannot silently produce default PBE.
- Magnetization uses numeric nonzero detection, keeps signs, and has no stale cross-generation state or locale dependence.
- DOS/PDOS regenerations publish one current namelist atomically; cancellation/failure leaves existing output intact.
- NEB supports explicit angstrom coordinates with `ibrav=0`; unsupported units, malformed/incomplete endpoints, wrong atom counts or per-index species mismatches are rejected before output publication.
- Effective-mass task18 calls explicit extraction/fitting helpers shared with tasks24/25. Failed extraction cannot consume stale CBM output.
- Phonon plot and workflow validation share parsing for whitespace and QE fixed-width `.freq`/`.freq.gp`; retain valid signed values and E/e/D/d exponents and reject malformed/nonfinite/truncated data.
- Invalid menus explain/retry. Input EOF terminates tasks5/7/9/10/30/35/37/38; blank input, EOF and actual timeout are distinct. Existing back-button semantics remain intact.
- Task32 prompts for a missing file and supports valid partial SCF output. Existing explicit-file use remains supported.
- Help uses stable task names or registry-derived IDs.
- QE C3v backend failure remains a failure with actionable diagnostics. Never silently enable nosym/noinv or reuse results from different settings.
- Repair wang's external unfold dependency and select a supported Bash runtime without replacing the system shell. Preserve user environment integrations and root-owned release permissions.

## Constraints and release

Original user calculation files are read-only. All native validation uses at most 2 MPI ranks and one computational thread, in fresh directories. Low-cost validation results are not material-property predictions. Preserve original main's three uncommitted files; their exact snapshot is in `repair-records/20261112-qbox-0.1.1/` and is copied into the repair branch as its baseline.

Build qbox 0.1.1 once, verify that same wheel on seven nodes, validate the candidate before switching `current`, keep old releases and record rollback instructions. No remote Git push is required. Preserve all audit evidence and record any unresolved backend limitations honestly.
