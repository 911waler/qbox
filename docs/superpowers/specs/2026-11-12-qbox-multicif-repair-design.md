# qbox multi-CIF repair — approved design

The user approved the eleven-item repair proposal with “进行修复”. This authorizes implementation, regression verification and the reversible seven-node release described in that proposal. No additional design confirmation is needed. Evidence: `/home/waler/QEtoolkit/validation-records/20261112-qbox-multicif/REPORT.md`.

Use focused changes within the existing Bash/Python architecture: shared CIF validation, existing staging/publication helpers, actual-cell reciprocal paths, and a small streaming QE trajectory reader. Preserve existing atom order and distinguish species labels from chemical elements. Reuse mature symmetry expansion; do not infer higher symmetry, round the source geometry, silently order disordered sites, change physical fitting parameters, or work around external QE C3v failures.

Required outcomes, matching audit IDs:

- Q01: Explicitly carry the selected velocity sidecar into MD staging. Preserve the existing unique cluster-subset matching semantics; reject malformed or ambiguous provided velocities rather than silently zeroing them. Explicit NO still gives zero velocities.
- Q02: Task35 uses the same expanded atom list/order as tasks0/8, including symmetry special positions. Preserve source-to-output atom associations and magnetic species distinctions.
- Q03/Q04: Reject fractional/mixed/invalid occupancy and invalid geometry before conversion/publication. Missing occupancy means 1. Validate finite coordinates, positive CIF lengths, valid angular Gram matrix, nonsingular cell and complete atom loops. A semantic failure must not become successful through a permissive fallback. Ordered supported P1/basic cases remain usable with optional dependencies absent; unsupported semantics must fail explicitly.
- Q05: All structure conversion backends write a fresh staged target with explicit format/appropriate suffix, validate, then atomically publish. Failure preserves an old output byte-for-byte and leaves no empty new result; cover tasks37/38 and automatic conversion.
- Q06/Q07: Generate reciprocal paths in the actual QE cell from the selected geometry snapshot. Use original-cell SeeK-path transformation, retain segment discontinuities, and cover shared unfold callers. Never locate a different geometry using cwd basename guessing.
- Q08: Before PW/MD publication, validate every species' element, finite positive mass, selected readable UPF and identity. Support configured NC/USPP/PAW libraries and UPF1/UPF2; do not reuse NC-only unfold restrictions.
- Q09: LDOS uses the actual control.prefix and reference save identity, preserving explicit user configuration; path-based defaults are last resort. Detect incompatible identities and support scf/nscf inputs.
- Q10: Zero usable effective-mass fits is a non-success status. Preserve old EM.dat and stop downstream success/plot claims. Normal fits remain numerically valid; keep the fitter standalone when copied by workflows.
- Q11: Convert trajectory positions to Å: angstrom direct, bohr constant, crystal times the latest complete frame cell, alat times its explicit valid scale. Correctly handle changing cell/scale, restarts, D exponents and truncation; missing required context or unknown units must not claim complete success.

PBEsol remains removed. Preserve all audit artifacts, the user's original calculation directory and the main checkout's existing edits. Existing repair worktree starts clean at `35f416d`. Actual calculations run serially at max 2 MPI ranks, one thread per rank; also constrain Multiwfn with OMP_THREAD_LIMIT=1/private settings as necessary. No PBS submissions or remote Git push.

Deliver qbox 0.1.2 only after source tests, installed-wheel public reproductions, representative native workflows and seven-node candidate checks pass. Keep 0.1.1 and prior releases for rollback; preserve the special Bash launcher on wang. Unsupported/offline nodes are reported, not assumed updated.
