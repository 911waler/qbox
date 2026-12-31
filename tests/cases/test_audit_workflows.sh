#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/test_helper.sh"
source_qbox
unset QBOX_TEST_MODE

audit_em_setup() {
    sandbox="$(new_sandbox)" || return 1
    mkdir -p "$sandbox/EM"
    cp "$TESTS_DIR/fixtures/audit-workflows/em-native/"* "$sandbox/EM/"
    cd "$sandbox" || return 1
    sed -e "s/'bands'/'scf'/" -e '/^K_POINTS/,+3cK_POINTS automatic\n1 1 1 0 0 0' \
        EM/same-cif-audit.bands.in > EM/same-cif-audit.scf.in
    # The archived path belongs to a 127-electron smeared calculation.
    # For a positive offline fitter control, use just its table as numeric
    # sample data for a separate, explicitly synthetic fixed-rank model.
    if [ "${1:-}" = model ]; then
        sed -i -e "s/'smearing'/'fixed'/g" -e '/^   smearing /d; /^   degauss /d' EM/*.in
        for stage in scf band; do
            label='self-consistent'
            [ "$stage" = scf ] || label='band structure'
            cat > "EM/$stage.out" <<EOF_STAGE
Program PWSCF synthetic fixture
lattice parameter (alat) = 11.6244 a.u.
number of electrons = 128.00
End of $label calculation
Writing all to output data dir ./tmp/same-cif-audit.save/ :
JOB DONE.
EOF_STAGE
        done
    fi
    touch EM/scf.out && touch EM/band.out && touch EM/bands.dat.gnu EM/bands.out
}

extract_and_fit() {
    local input=EM/same-cif-audit.bands.in
    qe_extract_band_edge_dat EM EM/band.out "$input" --require-pair || return 1
    qe_fit_effective_mass_for_dir EM "$input" EM/bands.out EM/band.out EM/scf.out 6 1e-5 1e-3 0.20 0.50
}

test_fractional_archive_rejected() {
    local sandbox
    audit_em_setup || return 1
    if extract_and_fit >"$sandbox/output" 2>&1; then fail 'odd scalar filling produced a mass'; return 1; fi
    assert_contains "$(cat "$sandbox/output")" '127' || { cat "$sandbox/output"; return 1; }
    [ ! -e EM/EM.dat ] && [ ! -e EM/CBM.dat ]
}

test_task18_real_band_products_reach_fitted_outputs() {
    local sandbox
    audit_em_setup model || return 1
    extract_and_fit >"$sandbox/output" 2>&1 || {
        tail -60 "$sandbox/output" >&2; return 1;
    }
    [ -s EM/EM.dat ] && [ -s EM/band-em.png ] && [ -s EM/band-em-detail.png ] || {
        tail -60 "$sandbox/output" >&2; fail 'task18 did not produce effective-mass outputs'; return 1;
    }
    "$QBOX_PYTHON" - <<'PY'
import numpy as np
from pathlib import Path
vbm, cbm, converted = (np.loadtxt('EM/' + name) for name in ('VBM.dat', 'CBM.dat', 'CBM_Ainv.dat'))
assert vbm.shape == cbm.shape == (9, 2)
assert np.allclose(vbm[:3, 1], [10.5215, 10.5147, 10.5130], atol=1e-8)
assert np.allclose(cbm[:3, 1], [12.1220, 12.1241, 12.1287], atol=1e-8)
assert np.isfinite(converted).all() and np.allclose(converted[:, 1], cbm[:, 1])
mass = np.loadtxt('EM/EM.dat', usecols=6)
# The crystal_b interval is b1 * .1 / 8. Using F10.4 path abscissae here
# changes the fitted curvature. Project out the constant and linear terms.
step = .1 * 2*np.pi / 8 * np.hypot(1., 3.07569479442363/5.32725801417308) / 6.15138817
assert np.allclose(converted[:, 0], step*np.arange(9), atol=1e-8)
x2 = (np.arange(6)-2.5)**2
weights = x2 - x2.mean()
curvature = 2 * (weights @ cbm[:6,1]) / (weights @ x2 * step**2)
expected = 7.61996424 / curvature
assert abs(float(mass) - expected) < 2e-6, (mass, expected)
PY
}

test_task18_missing_conduction_band_never_fits_stale_cbm() {
    local sandbox
    audit_em_setup model || return 1
    "$QBOX_PYTHON" - <<'PY'
from pathlib import Path
import re
p = Path('EM/bands.dat.gnu')
blocks = [block for block in re.split(r'\n\s*\n', p.read_text()) if block.strip()]
p.write_text('\n\n'.join(blocks[:64]) + '\n')
PY
    printf 'old valid CBM\n' >EM/CBM.dat
    printf 'old valid EM\n' >EM/EM.dat
    cp EM/CBM.dat expected-cbm
    cp EM/EM.dat expected-em
    # This spy detects an unsafe call across the fitter boundary; the first
    # test above verifies the real scientific result from the real fitter.
    qe_builtin_calc_em_qe() { touch "$sandbox/fit-called"; return 0; }
    extract_and_fit >"$sandbox/output" 2>&1
    [ "$?" -ne 0 ] || { tail -60 "$sandbox/output" >&2; fail 'missing conduction band returned success'; return 1; }
    [ ! -e "$sandbox/fit-called" ] || { fail 'failed extraction fitted stale CBM'; return 1; }
    assert_file_equals expected-cbm EM/CBM.dat || return 1
    assert_file_equals expected-em EM/EM.dat || return 1
    assert_contains "$(cat "$sandbox/output")" 'nbnd >= 65' 'task18 did not execute its band extraction'
}

run_test 'archived odd scalar filling is refused' test_fractional_archive_rejected
run_test 'fit a fixed-rank control through the task18 extraction and fitter' test_task18_real_band_products_reach_fitted_outputs
run_test 'task18 refuses stale CBM after incomplete extraction' test_task18_missing_conduction_band_never_fits_stale_cbm
finish_tests
