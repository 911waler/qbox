#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/test_helper.sh"

source_qbox

test_uppercase_nbnd_and_nat() (
    local sandbox
    sandbox="$(new_sandbox)" || return 1
    cd "$sandbox" || return 1

    cat > cell.scf.in <<'EOF'
! NBND = 99,
! NAT = 99,

&SYSTEM
  NBnD = 12,
  nbnd = 18,
  NAT = 3,
  nat = 7,
/
EOF

    if qe_unfold_read_nbnd cell.scf.in; then fail 'duplicate nbnd accepted'; return 1; fi
    sed -i '/^  nbnd = 18/d; /^  nat = 7/d' cell.scf.in
    assert_eq 12 "$(qe_unfold_read_nbnd cell.scf.in)" || return 1
    assert_eq 3 "$(qe_estimate_atom_count cell)"
)

test_nbnd_miss_and_nat_structure_fallback() (
    local sandbox
    sandbox="$(new_sandbox)" || return 1
    cd "$sandbox" || return 1

    printf '&SYSTEM\n  ntyp = 2,\n/\n' > molecule.scf.in
    printf '4\nstructure fallback\nH 0 0 0\nH 0 0 1\nO 0 0 2\nO 0 0 3\n' > molecule.xyz

    assert_eq '' "$(qe_unfold_read_nbnd molecule.scf.in)" || return 1
    assert_eq 4 "$(qe_estimate_atom_count molecule)"
)

test_uppercase_upf_cutoffs_and_numeric_conversion() (
    local sandbox
    sandbox="$(new_sandbox)" || return 1
    cd "$sandbox" || return 1

    cat > sample.upf <<'EOF'
<UPF version="2.0.1">
  <PP_HEADER WFC_CUTOFF="40.0D+0" RHO_CUTOFF="3.2E2"/>
</UPF>
EOF

    assert_eq '40 320' "$(read_upf_cutoffs sample.upf)"
)

test_decimal_frequency_contract() (
    local status
    qe_frequency_is_positive 0.125 || return 1
    qe_frequency_is_positive .5 || return 1
    qe_frequency_is_positive 0.0000000000000000000000000000001 || return 1

    if qe_frequency_is_positive -0.25; then status=0; else status=$?; fi
    assert_eq 1 "$status" || return 1
    if qe_frequency_is_positive 0.0; then status=0; else status=$?; fi
    assert_eq 1 "$status" || return 1
    if qe_frequency_is_positive 1e-20; then status=0; else status=$?; fi
    assert_eq 2 "$status" || return 1
    if qe_frequency_is_positive 1D-20; then status=0; else status=$?; fi
    assert_eq 2 "$status" || return 1
    if qe_frequency_is_positive +.5; then status=0; else status=$?; fi
    assert_eq 2 "$status" || return 1
    if qe_frequency_is_positive ''; then status=0; else status=$?; fi
    assert_eq 2 "$status"
)

prepare_gas_thermo_fixture() {
    local sandbox="$1"
    PYTHONPATH="$TESTS_DIR/python:$PROJECT_ROOT/src" "$QBOX_PYTHON" - "$sandbox" <<'PY'
from pathlib import Path
import sys
from qe_fixture import silicon_modes
from test_phonon_menu import SCF
root = Path(sys.argv[1])
(root / "silicon.scf.in").write_text(SCF)
silicon_modes(root / "dynmat.mold")
PY
}

prepare_bc_failure_path() {
    local controlled_bin="$1" tool
    mkdir -p "$controlled_bin" || return 1
    for tool in awk grep ls sed; do
        ln -s "$(command -v "$tool")" "$controlled_bin/$tool" || return 1
    done
    cat > "$controlled_bin/bc" <<'EOF'
#!/usr/bin/env bash
printf 'bc was invoked\n' >> "$BC_SENTINEL_LOG"
exit 97
EOF
    chmod +x "$controlled_bin/bc"
}

test_gas_thermo_keeps_decimal_bytes_without_bc() (
    local sandbox controlled_bin
    sandbox="$(new_sandbox)" || return 1
    controlled_bin="$sandbox/bin"
    prepare_gas_thermo_fixture "$sandbox" || return 1
    prepare_bc_failure_path "$controlled_bin" || return 1

    (
        cd "$sandbox" || exit 1
        fname1=silicon.scf.in
        export BC_SENTINEL_LOG="$sandbox/bc-called.log"
        PATH="$controlled_bin:$PATH"
        qe_phonon_gas_thermo <<< $'\n1\n1\n' >stdout.txt 2>&1 || { cat stdout.txt; exit 1; }
        grep -Fxq '123.500000' silicon.shm &&
            ! grep -Fq -- '-0.01' silicon.shm || exit 1
        [ ! -e bc-called.log ] || fail 'gas thermochemistry invoked bc'
    )
)

test_invalid_frequency_preserves_existing_output() (
    local sandbox value
    for value in bad NaN Inf 1e999; do
        sandbox="$(new_sandbox)" || return 1
        prepare_gas_thermo_fixture "$sandbox" || return 1
        (
            cd "$sandbox" || exit 1
            sed -i "s/123\\.500000/$value/g" dynmat.out
            grep -Fq "$value" dynmat.out || exit 1
            printf 'existing output\n' > silicon.shm
            fname1=silicon.scf.in
            if qe_phonon_gas_thermo <<< $'\n1\n1\n' >stdout.txt 2>&1; then
                fail "accepted invalid frequency $value"
                exit 1
            fi
            assert_eq 'existing output' "$(cat silicon.shm)" || exit 1
        ) || return 1
    done
)

run_test 'reject duplicate nbnd and read uppercase settings' test_uppercase_nbnd_and_nat
run_test 'nbnd miss and nat structure fallback remain stable' test_nbnd_miss_and_nat_structure_fallback
run_test 'uppercase UPF cutoffs retain numeric conversion' test_uppercase_upf_cutoffs_and_numeric_conversion
run_test 'ordinary decimal frequency contract' test_decimal_frequency_contract
run_test 'gas thermochemistry uses signed modes without bc' test_gas_thermo_keeps_decimal_bytes_without_bc
run_test 'invalid frequencies preserve existing output' test_invalid_frequency_preserves_existing_output
finish_tests
