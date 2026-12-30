#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/test_helper.sh"
source_qbox
unset QBOX_TEST_MODE

audit_em_setup() {
    sandbox="$(new_sandbox)" || return 1
    mkdir -p "$sandbox/EM"
    cp "$TESTS_DIR/fixtures/audit-workflows/em-native/"* "$sandbox/EM/"
    sed "s/'bands'/'scf'/" "$sandbox/EM/same-cif-audit.bands.in" >"$sandbox/EM/same-cif-audit.scf.in"
    cd "$sandbox" || return 1
    # Native calculation is the slow external boundary. Replay its exact
    # products, keeping extraction, unit conversion and fitting real.
    qe_detect_prefix_for_em() { printf 'same-cif-audit\n'; }
    qe_prepare_em_source_inputs() { :; }
    qe_prepare_em_inputs() { :; }
    qe_ensure_runtime_for() { :; }
    qe_report_compute_resources() { :; }
    mpirun() {
        case "$3:$5" in
            pw.x:*.scf.in) cat "$TESTS_DIR/fixtures/audit-workflows/em-native/scf.out" ;;
            pw.x:*.bands.in) cat "$TESTS_DIR/fixtures/audit-workflows/em-native/band.out" ;;
            bands.x:bands.in) cat "$TESTS_DIR/fixtures/audit-workflows/em-native/bands.out" ;;
            *) return 2 ;;
        esac
    }
}

test_task18_real_band_products_reach_fitted_outputs() {
    local sandbox
    audit_em_setup || return 1
    run_qe_effective_mass_calculation <<< $'y\n1\n1' >"$sandbox/output" 2>&1 || {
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
# Independently archived successful task24/25 replay from the original audit.
assert abs(float(mass) - 0.492054) < 1e-6
PY
}

test_task18_missing_conduction_band_never_fits_stale_cbm() {
    local sandbox
    audit_em_setup || return 1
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
    run_qe_effective_mass_calculation <<< $'y\n1\n1' >"$sandbox/output" 2>&1
    [ "$?" -ne 0 ] || { tail -60 "$sandbox/output" >&2; fail 'missing conduction band returned success'; return 1; }
    [ ! -e "$sandbox/fit-called" ] || { fail 'failed extraction fitted stale CBM'; return 1; }
    assert_file_equals expected-cbm EM/CBM.dat || return 1
    assert_file_equals expected-em EM/EM.dat || return 1
    assert_contains "$(cat "$sandbox/output")" 'nbnd >= 65' 'task18 did not execute its band extraction'
}

run_test 'task18 fits real same-CIF band products without nested menus' test_task18_real_band_products_reach_fitted_outputs
run_test 'task18 refuses stale CBM after incomplete extraction' test_task18_missing_conduction_band_never_fits_stale_cbm
finish_tests
