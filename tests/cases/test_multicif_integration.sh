#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/test_helper.sh"
source_qbox

prepare_md() {
    set +u
    prefix=water
    cp "$PROJECT_ROOT/tests/fixtures/qe-inputs/water_QE.tmp" "$PWD/water_QE.tmp"
    QE_STRUCT_TMP="$PWD/water_QE.tmp"
    natm=3; ntyp=2; begcellpos=7; endcellpos=9; begatmpos=11; endatmpos=13
    atmtype[1]=H; atmtype[2]=O
    kpmesh=gamma; pseudolib=SSSP; md_time_ps=5; md_timestep_fs=0.25
    md_fix_bottom=NO; md_use_atomic_velocities=YES
    qe_md_pseudo_dir() { echo /mock/SSSP; }
    qe_md_pseudo_file() { echo "${atm[$1]}.UPF"; }
    default_cutoffs_from_pseudos() { echo '45 400'; }
    qe_estimate_nelec_from_current_pwin_context() { echo 10; }
    # This test isolates staging/velocity behavior; species validation has its own suite.
    qe_validate_selected_species() {
        QE_VALIDATED_SPECIES_MASS=([1]=1.008 [2]=15.999)
        QE_VALIDATED_SPECIES_PSEUDO=([1]=H.UPF [2]=O.UPF)
    }
}
test_velocities_reach_staged_md() {
    cd "$(new_sandbox)" || return 1
    prepare_md
    printf 'ATOMIC_VELOCITIES a.u.\nO 0 0 -0.01\nH 0 0 -0.01\nH 0 0 -0.01\n' > ATOMICs_VELOCITIES
    qe_generate_md_input >/dev/null || return 1
    assert_eq 3 "$(sed -n '/ATOMIC_VELOCITIES/,/K_POINTS/p' water.md.in | grep -c -- '-0.010000000')"
}
test_bad_velocity_preserves_output() {
    cd "$(new_sandbox)" || return 1
    prepare_md
    local body
    for body in 'H 0 0 0.01' 'O NaN 0 1' 'O 0 0 1
H nonsense 0 1' 'C 0 0 1'; do
        printf 'previous result\n' > water.md.in
        chmod 640 water.md.in
        printf 'ATOMIC_VELOCITIES a.u.\n%s\n' "$body" > ATOMICs_VELOCITIES
        if qe_generate_md_input >/dev/null 2>&1; then fail "accepted malformed or ambiguous velocities: $body"; return 1; fi
        assert_eq 'previous result' "$(cat water.md.in)" || return 1
        assert_eq 640 "$(stat -c %a water.md.in)" || return 1
    done
}
test_unique_subset_and_opt_out() {
    cd "$(new_sandbox)" || return 1
    prepare_md
    printf 'O 0 0 -1d-2\n' > ATOMICs_VELOCITIES
    qe_generate_md_input >/dev/null || return 1
    assert_eq 1 "$(grep -c -- '-0.010000000' water.md.in)" || return 1
    md_use_atomic_velocities=NO
    printf 'invalid\n' > ATOMICs_VELOCITIES
    qe_generate_md_input >/dev/null || return 1
    assert_not_contains "$(cat water.md.in)" '-0.010000000'
}
test_conversion_failure_preserves_target() {
    cd "$(new_sandbox)" || return 1
    local mode src dest
    for mode in cif2vasp vasp2cif; do
        if [ "$mode" = cif2vasp ]; then src=water.cif; dest=water.vasp; else src=water.vasp; dest=water.cif; fi
        cp "$PROJECT_ROOT/tests/fixtures/structures/water.cif" "$src"
        printf 'old content\n' > "$dest"
        chmod 640 "$dest"
        fname1="$src"
        # A backend opens its target then fails; no partial target may escape staging.
        qbox_python() {
            if [ "$2" = qbox.io.cif_structure ]; then return 0; fi
            local output="${!#}"
            printf 'partial\n' > "$output"
            return 1
        }
        if structure_format_convert "$mode" >/dev/null 2>&1; then return 1; fi
        assert_eq 'old content' "$(cat "$dest")" || return 1
        assert_eq 640 "$(stat -c %a "$dest")" || return 1
    done
}
test_species_labels_in_velocities() {
    cd "$(new_sandbox)" || return 1
    fname1=labels.cif; cv_energy=200; cv_direction='0 0 -1'
    qe_prepare_structure_context() { QE_STRUCT_ATOM_LINES=([1]=$'Fe1\t0\t0\t0' [2]=$'Fe2\t1\t1\t1'); }
    qe_release_structure_context() { unset QE_STRUCT_ATOM_LINES; }
    mkdir work
    qe_cluster_generate_velocities "$PWD/work" >/dev/null || return 1
    assert_eq 'Fe1 Fe2 ' "$(awk 'NR>1 {printf "%s ",$1}' ATOMICs_VELOCITIES)"
}
test_selected_source_ignores_cwd_shadow() {
    cd "$(new_sandbox)" || return 1
    mkdir selected water.cif
    cp "$PROJECT_ROOT/tests/fixtures/structures/water.cif" selected/water.cif
    cp "$PROJECT_ROOT/tests/fixtures/qe-inputs/water_QE.tmp" water_QE.tmp
    prefix=water; QE_STRUCT_TMP="$PWD/water_QE.tmp"; QE_STRUCT_INPUT="$PWD/selected/water.cif"
    generate() { cmp "$QE_STRUCT_INPUT" water.cif || return 1; printf 'generated\n' > water.scf.in; }
    qe_generate_in_staging pwin water.scf.in generate >stage.log 2>&1 || { cat stage.log; fail 'cwd shadow interfered with selected input'; return 1; }
    assert_eq generated "$(cat water.scf.in)"
}
test_dangling_velocity_sidecar_is_not_missing_default() {
    cd "$(new_sandbox)" || return 1
    prepare_md
    ln -s missing ATOMICs_VELOCITIES
    printf 'previous result\n' > water.md.in
    if qe_generate_md_input >/dev/null 2>&1; then fail 'dangling sidecar silently became zero velocities'; return 1; fi
    assert_eq 'previous result' "$(cat water.md.in)"
}
run_test 'selected external CIF ignores cwd shadow' test_selected_source_ignores_cwd_shadow
run_test 'dangling supplied velocity file fails atomically' test_dangling_velocity_sidecar_is_not_missing_default
run_test 'velocity masses retain distinct species labels' test_species_labels_in_velocities
run_test 'MD preserves supplied velocities across staging' test_velocities_reach_staged_md
run_test 'bad/ambiguous velocity input preserves old MD' test_bad_velocity_preserves_output
run_test 'unique velocity subset and explicit opt out' test_unique_subset_and_opt_out
run_test 'conversion backend failures preserve old target' test_conversion_failure_preserves_target
finish_tests
