#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/test_helper.sh"
source_qbox

prepare_species_library() {
    local sandbox="$1"
    sssppath="$sandbox/pseudos"
    PD04PBEpath="$sssppath"
    SG15PBEpath="$sssppath"
    mkdir -p "$sssppath"
    printf '<UPF version="2.0.1"><PP_HEADER element="H" pseudo_type="US"/></UPF>\n' > "$sssppath/H.UPF"
    printf '<UPF version="2.0.1"><PP_HEADER element="O" pseudo_type="PAW"/></UPF>\n' > "$sssppath/O.UPF"
    SSSPlib[1]='H.UPF'; SSSPlib[8]='O.UPF'
    PD04lib[1]='H.UPF'; PD04lib[8]='O.UPF'
    SG15lib[1]='H.UPF'; SG15lib[8]='O.UPF'
    ntyp=2; atmtype=([1]=H [2]=O)
}

test_species_rejects_unknown_without_inherited_index() {
    local sandbox order
    sandbox="$(new_sandbox)"
    prepare_species_library "$sandbox"
    declare -F qe_validate_selected_species >/dev/null || { fail 'shared selected-species validation is missing'; return 1; }
    for order in first last; do
        atmindex=8
        if [ "$order" = first ]; then atmtype=([1]=Xx [2]=O); else atmtype=([1]=H [2]=Xx); fi
        if qe_validate_selected_species SSSP >"$sandbox/$order.log" 2>&1; then fail "accepted unknown $order species"; return 1; fi
        assert_contains "$(cat "$sandbox/$order.log")" Xx || return 1
        assert_eq 8 "$atmindex" 'validator changed ambient element index' || return 1
    done
}

test_species_accepts_selected_upf_versions_and_types() {
    local sandbox library kind
    sandbox="$(new_sandbox)"
    prepare_species_library "$sandbox"
    declare -F qe_validate_selected_species >/dev/null || { fail 'shared selected-species validation is missing'; return 1; }
    atmtype=([1]=H1 [2]=O2)
    for library in SSSP PD04 SG15; do
        for kind in NC US PAW; do
            printf '<UPF version="2.0.1"><PP_HEADER element="H" pseudo_type="%s"/></UPF>\n' "$kind" > "$sssppath/H.UPF"
            qe_validate_selected_species "$library" || return 1
            assert_eq H.UPF "${QE_VALIDATED_SPECIES_PSEUDO[1]}" || return 1
            assert_eq 8 "${QE_VALIDATED_SPECIES_INDEX[2]}" || return 1
        done
    done
    printf '<PP_HEADER>\n0 Version Number\n H Element\n NC Norm-Conserving pseudopotential\n1.0 Z valence\n</PP_HEADER>\n' > "$sssppath/H.UPF"
    qe_validate_selected_species SSSP || return 1
}

test_species_rejects_bad_mass_and_pseudo() {
    local sandbox mass
    sandbox="$(new_sandbox)"
    prepare_species_library "$sandbox"
    declare -F qe_validate_selected_species >/dev/null || { fail 'shared selected-species validation is missing'; return 1; }
    for mass in 0 -1 nan inf 1e999 rubbish ''; do
        atmmass[1]="$mass"
        if qe_validate_selected_species SSSP >"$sandbox/reject.log" 2>&1; then fail "accepted mass <$mass>"; return 1; fi
        assert_contains "$(cat "$sandbox/reject.log")" mass || return 1
    done
    atmmass[1]=1.008
    printf '<UPF><PP_HEADER element="He" pseudo_type="NC"/></UPF>\n' > "$sssppath/H.UPF"
    if qe_validate_selected_species SSSP >"$sandbox/reject.log" 2>&1; then fail 'accepted mismatched UPF element'; return 1; fi
    assert_contains "$(cat "$sandbox/reject.log")" He || return 1
    printf 'ordinary text mentioning H\n' > "$sssppath/H.UPF"
    if qe_validate_selected_species SSSP >/dev/null 2>&1; then fail 'accepted unidentified non-UPF file'; return 1; fi
    rm "$sssppath/H.UPF"
    if qe_validate_selected_species SSSP >/dev/null 2>&1; then fail 'accepted absent selected pseudo'; return 1; fi
    printf '<UPF><PP_HEADER element="H"/></UPF>\n' > "$sssppath/H.UPF"
    chmod 000 "$sssppath/H.UPF"
    if qe_validate_selected_species SSSP >/dev/null 2>&1; then fail 'accepted unreadable selected pseudo'; chmod 600 "$sssppath/H.UPF"; return 1; fi
    chmod 600 "$sssppath/H.UPF"
    rm "$sssppath/H.UPF"
    mkdir "$sssppath/H.UPF"
    if qe_validate_selected_species SSSP >/dev/null 2>&1; then fail 'accepted directory as pseudo'; return 1; fi
    unset 'SSSPlib[1]'
    if qe_validate_selected_species SSSP >"$sandbox/unselected.log" 2>&1; then fail 'accepted absent configured pseudo selection'; return 1; fi
    assert_not_contains "$(cat "$sandbox/unselected.log")" 'unbound variable' || return 1
}

prepare_ldos_case() {
    local sandbox="$1" input_name="$2" input_prefix="$3" reference_prefix="$4" calculation=nscf
    case "$input_name" in *.scf.in) calculation=scf ;; esac
    mkdir -p "$sandbox/saved data"
    printf "&CONTROL calculation='%s', prefix='%s', outdir='./saved data' /\n" "$calculation" "$input_prefix" > "$sandbox/$input_name"
    printf 'Writing output to ./saved data/%s.save/\nFFT dimensions: ( 12, 12, 12 )\nthe Fermi energy is 5.0 ev\nJOB DONE.\n' "$reference_prefix" > "$sandbox/nscf.out"
    fname1="$sandbox/$input_name"
    prefix="${input_name%.*}"
}

test_ldos_reads_actual_prefix_and_outdir_for_scf_nscf_paths() {
    local sandbox suffix
    for suffix in scf nscf; do
        sandbox="$(new_sandbox)"
        prepare_ldos_case "$sandbox" "different.$suffix.in" real real
        ( set +u; cd "$sandbox" && qe_generate_ldos_input <<<0 >run.log 2>&1 ) || { cat "$sandbox/run.log"; return 1; }
        assert_contains "$(cat "$sandbox/LDOS/ldos.in")" "prefix        = 'real'" || return 1
        assert_contains "$(cat "$sandbox/LDOS/ldos.in")" "outdir        = '../saved data'" || return 1
    done
}

test_ldos_conflict_preserves_old_output_and_explicit_choice_resolves() {
    local sandbox
    sandbox="$(new_sandbox)"
    prepare_ldos_case "$sandbox" model.scf.in input_identity reference_identity
    mkdir "$sandbox/LDOS"
    printf 'KEEP\n' > "$sandbox/LDOS/ldos.in"
    if ( set +u; cd "$sandbox" && qe_generate_ldos_input <<<0 >run.log 2>&1 ); then fail 'accepted conflicting input/reference identities'; return 1; fi
    assert_eq KEEP "$(cat "$sandbox/LDOS/ldos.in")" || return 1
    assert_contains "$(cat "$sandbox/run.log")" '未找到同时匹配' || return 1
    if (set +u; cd "$sandbox" && qe_generate_ldos_input <<< $'2\nreference_identity\n0' >override.log 2>&1); then
        fail 'a prefix alone must not override the selected PW file'
        return 1
    fi
    assert_eq KEEP "$(cat "$sandbox/LDOS/ldos.in")" || return 1
    sed -i s/input_identity/reference_identity/g "$fname1"
    (set +u; cd "$sandbox" && qe_generate_ldos_input <<<0 >resolved.log 2>&1) || return 1
    assert_contains "$(cat "$sandbox/LDOS/ldos.in")" "prefix        = 'reference_identity'"
}

test_ldos_reference_precedes_cif_path_and_suffix_fallback() {
    local sandbox suffix
    sandbox="$(new_sandbox)"
    prepare_ldos_case "$sandbox" unrelated.cif real real
    printf 'data_structure\n' > "$fname1"
    ( set +u; cd "$sandbox" && qe_generate_ldos_input <<<0 >run.log 2>&1 ) || return 1
    assert_contains "$(cat "$sandbox/LDOS/ldos.in")" "prefix        = 'real'" || return 1
    for suffix in scf nscf SCF NSCF; do
        sandbox="$(new_sandbox)"
        prepare_ldos_case "$sandbox" "model.$suffix.in" model model
        printf '&CONTROL calculation="%s", outdir="./saved data" /\n' "${suffix,,}" > "$fname1"
        sed -i 's/model.save/pwscf.save/' "$sandbox/nscf.out"
        qe_set_input_path "$fname1" || return 1
        ( set +u; cd "$sandbox" && qe_generate_ldos_input <<<0 >run.log 2>&1 ) || return 1
        assert_contains "$(cat "$sandbox/LDOS/ldos.in")" "prefix        = 'pwscf'" || return 1
    done
}

test_public_ldos_normalizes_inferred_suffix_fallback() {
    local sandbox suffix
    for suffix in scf nscf SCF NSCF; do
        sandbox="$(new_sandbox)"
        prepare_ldos_case "$sandbox" "model.$suffix.in" model model
        printf '&CONTROL calculation="%s", outdir="./saved data" /\n' "${suffix,,}" > "$fname1"
        sed -i 's/model.save/pwscf.save/' "$sandbox/nscf.out"
        ( cd "$sandbox" && QBOX_TEST_MODE=0 bash "$PROJECT_ROOT/qbox" --task 5 "$fname1" <<< $'2\n0' >public.log 2>&1 ) || { cat "$sandbox/public.log"; return 1; }
        assert_contains "$(cat "$sandbox/LDOS/ldos.in")" "prefix        = 'pwscf'" || return 1
    done
}

test_public_ldos_path_preserves_calculation_identity() {
    local sandbox
    sandbox="$(new_sandbox)"
    prepare_ldos_case "$sandbox" unlike-name.nscf.in public_prefix public_prefix
    ( cd "$sandbox" && QBOX_TEST_MODE=0 bash "$PROJECT_ROOT/qbox" --task 5 "$fname1" <<< $'2\n0' >public.log 2>&1 ) || { cat "$sandbox/public.log"; return 1; }
    assert_contains "$(cat "$sandbox/LDOS/ldos.in")" "prefix        = 'public_prefix'" || return 1
    assert_contains "$(cat "$sandbox/LDOS/ldos.in")" "outdir        = '../saved data'"
}

run_test 'unknown first/last element never inherits a stale index' test_species_rejects_unknown_without_inherited_index
run_test 'selected UPF1/UPF2 NC USPP PAW and species labels' test_species_accepts_selected_upf_versions_and_types
run_test 'invalid mass, mismatched/missing/unreadable pseudo rejected' test_species_rejects_bad_mass_and_pseudo
run_test 'LDOS actual prefix/outdir from SCF and NSCF input paths' test_ldos_reads_actual_prefix_and_outdir_for_scf_nscf_paths
run_test 'LDOS identity conflict and explicit user resolution' test_ldos_conflict_preserves_old_output_and_explicit_choice_resolves
run_test 'LDOS CIF reference and default PW prefix identities' test_ldos_reference_precedes_cif_path_and_suffix_fallback
run_test 'public task5 NSCF input retains actual calculation identity' test_public_ldos_path_preserves_calculation_identity
run_test 'public task5 uses the PW default for implicit prefixes' test_public_ldos_normalizes_inferred_suffix_fallback
finish_tests
