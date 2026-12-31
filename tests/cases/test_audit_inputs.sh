#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/test_helper.sh"
source_qbox

# Interactive input tests require real selected pseudo identities but do not
# require the workstation's shared library. Keep their H/O UPFs private.
sssppath="$TEST_TMP_ROOT/input-pseudos"
mkdir -p "$sssppath"
printf '<UPF version="2.0.1"><PP_HEADER element="H" pseudo_type="US" functional="PBE" z_valence="1"/></UPF>\n' > "$sssppath/${SSSPlib[1]}"
printf '<UPF version="2.0.1"><PP_HEADER element="O" pseudo_type="PAW" functional="PBE" z_valence="6"/></UPF>\n' > "$sssppath/${SSSPlib[8]}"

test_functional_choice_is_stable() {
    local sandbox choice expected
    for choice in 1 2 4 5; do
        sandbox="$(new_sandbox)" || return 1
        cp "$TESTS_DIR/fixtures/structures/water.cif" "$sandbox/water.cif"
        (set +u; cd "$sandbox" && fname1="$sandbox/water.cif" prefix=water PRESET_RTASK=energy pwin <<< "$(printf '3\n%s\n0\n2\n' "$choice")" >menu.log 2>&1) || { cat "$sandbox/menu.log" >&2; fail "input menu exited before generation"; return 1; }
        case "$choice" in
            1) expected="input_dft       = 'PBE'" ;;
            2) expected="input_dft       = 'pbe0'" ;;
            4) expected="input_dft       = 'hse'" ;;
            5) expected="input_dft       = 'pz'" ;;
        esac
        if [ -n "$expected" ]; then
            assert_contains "$(cat "$sandbox/water.scf.in")" "$expected" "functional choice $choice shifted after removed answer 3" || return 1
        else
            assert_not_contains "$(cat "$sandbox/water.scf.in")" 'input_dft' || return 1
        fi
    done
}

test_removed_functional_choice_retries() {
    local sandbox
    sandbox="$(new_sandbox)" || return 1
    cp "$TESTS_DIR/fixtures/structures/water.cif" "$sandbox/water.cif"
    (set +u; cd "$sandbox" && fname1="$sandbox/water.cif" prefix=water PRESET_RTASK=energy pwin <<< $'3\n3\n4\n0\n2' >menu.log 2>&1) || { cat "$sandbox/menu.log" >&2; fail "input menu exited before generation"; return 1; }
    assert_contains "$(cat "$sandbox/menu.log")" '有效' 'removed functional choice silently accepted' || return 1
    assert_contains "$(cat "$sandbox/water.scf.in")" "input_dft       = 'hse'" 'removed choice consumed the next answer as another menu' || return 1
}

test_pw_task_rejects_multi_token_choice() {
    local sandbox
    sandbox="$(new_sandbox)" || return 1
    rtask=energy
    qe_pwin_select_task <<< $'1 2\n2' >"$sandbox/menu.log" 2>&1 || return 1
    assert_eq nscf "$rtask" 'PW task menu accepted a multi-token answer' || return 1
    assert_contains "$(cat "$sandbox/menu.log")" '有效' || return 1
}

test_magnetic_menu_rejects_invalid_type_and_starts_fresh() {
    local sandbox
    sandbox="$(new_sandbox)" || return 1
    cp "$TESTS_DIR/fixtures/structures/water.cif" "$sandbox/water.cif"
    (
        set +u
        cd "$sandbox" || exit 1
        fname1="$sandbox/water.cif" prefix=water PRESET_RTASK=energy
        pwin <<< $'12\n3\n1 2\n1\n-0.5\nq\n8\n0\n2' >menu.log 2>&1 || { cat menu.log >&2; exit 1; }
        assert_contains "$(cat water.scf.in)" 'starting_magnetization(1) = -0.5' || exit 1
        assert_contains "$(cat menu.log)" '有效' || exit 1
        fname1="$sandbox/water.cif" prefix=water
        pwin <<< 0 >menu-second.log 2>&1 || exit 1
        assert_not_contains "$(cat water.scf.in)" 'nspin' 'second PW menu reused the first magnetization'
    )
}

test_epsilon_smearing_rejects_invalid_choice() {
    local sandbox
    sandbox="$(new_sandbox)" || return 1
    (set +u; cd "$sandbox" && prefix=water epsilonin <<< $'3\nbogus\n2\n0' >menu.log 2>&1) || { fail 'epsilon smearing menu did not retry invalid choice'; return 1; }
    assert_contains "$(cat "$sandbox/menu.log")" '有效' || return 1
    assert_contains "$(cat "$sandbox/epsilon.in")" "smeartype  = 'lorentz'" || return 1
}

test_dos_pdos_replace_current_settings() {
    local sandbox kind first second file body
    sandbox="$(new_sandbox)" || return 1
    (
        cd "$sandbox" || exit 1
        prefix=water
        for kind in dos pdos; do
            file="$kind.in"
            for first in 1 2; do
                second=$((3-first))
                if [ "$kind" = dos ]; then
                    dosin <<< "$first" >menu.log 2>&1 || exit 1
                    dosin <<< "$second" >>menu.log 2>&1 || exit 1
                else
                    qe_generate_pdos_input <<< "$first" >menu.log 2>&1 || exit 1
                    qe_generate_pdos_input <<< "$second" >>menu.log 2>&1 || exit 1
                fi
                body="$(cat "$file")"
                assert_eq 1 "$(grep -c '^ *&' "$file")" "$kind appended a second namelist" || exit 1
                if [ "$second" = 1 ]; then
                    assert_not_contains "$body" 'degauss' "$kind retained old smearing" || exit 1
                else
                    assert_contains "$body" 'degauss' "$kind lost new smearing" || exit 1
                fi
                cp "$file" expected
                if [ "$kind" = dos ]; then dosin <<< 3 >menu.log 2>&1; else qe_generate_pdos_input <<< 3 >menu.log 2>&1; fi
                assert_file_equals expected "$file" "cancelled $kind changed old output" || exit 1
            done
        done
    )
}

test_dos_pdos_renderer_failure_preserves_output() {
    local sandbox kind file status
    sandbox="$(new_sandbox)" || return 1
    (
        cd "$sandbox" || exit 1
        prefix=water
        qe_render_dos_input() { printf 'partial\n'; return 42; }
        qe_render_pdos_input() { printf 'partial\n'; return 42; }
        for kind in dos pdos; do
            file="$kind.in"
            printf 'valid old input\n' > "$file"
            cp "$file" expected
            status=0
            if [ "$kind" = dos ]; then dosin <<< 1 >menu.log 2>&1 || status=$?; else qe_generate_pdos_input <<< 1 >menu.log 2>&1 || status=$?; fi
            [ "$status" -ne 0 ] || { fail "$kind swallowed renderer failure"; exit 1; }
            assert_file_equals expected "$file" || exit 1
        done
    )
}

make_neb_fixture() {
    local directory="$1" variant="$2"
    "$QBOX_PYTHON" - "$directory" "$variant" <<'PY'
from pathlib import Path
import sys
root, variant = Path(sys.argv[1]), sys.argv[2]
rows = ['C 0.0 0.0 '+str(i/10) for i in range(31)] + ['Si 1.0 2.0 3.0']
if variant == 'flags': rows[0] = 'C 0 0 0 0 1 0'
text = """&CONTROL calculation='relax', prefix='water', outdir='./tmp', nstep=100 /
&SYSTEM
ibrav=0
nat=32
ntyp=2
/
&ELECTRONS conv_thr=1d-8 /
&IONS ion_dynamics='bfgs' /
&CELL cell_dynamics='bfgs' /
ATOMIC_SPECIES
C 12 C.upf
Si 28 Si.upf
CELL_PARAMETERS angstrom
10 0 0
0 10 0
0 0 10
ATOMIC_POSITIONS angstrom
""" + '\n'.join(rows) + '\nK_POINTS gamma\n'
if variant == 'template_unit': text = text.replace('ATOMIC_POSITIONS angstrom', 'ATOMIC_POSITIONS crystal')
if variant == 'cell_unit': text = text.replace('CELL_PARAMETERS angstrom', 'CELL_PARAMETERS bohr')
if variant == 'ibrav': text = text.replace('ibrav=0', 'ibrav=1')
(root/'template with spaces.in').write_text(text)
for name in ('initial with spaces.out', 'final with spaces.out'):
    data = rows[:]
    unit = 'angstrom'
    if name.startswith('final'):
        data[1] = 'C 0.01 0.0 0.1'
        if variant == 'short': data.pop()
        if variant == 'extra': data.append('Si 0 0 0')
        if variant == 'species': data[0] = 'Si 0 0 0'
        if variant == 'invalid': data[0] = 'C bad 0 0'
        if variant == 'nonfinite': data[0] = 'C 1e999 0 0'
        if variant == 'unit': unit = 'crystal'
        if variant == 'flags': data[0] = 'C 0 0 0 0 1 0'
    end = 'End final coordinates\n'
    if variant == 'incomplete' and name.startswith('final'): end = ''
    output = ('Program PWSCF\nbravais-lattice index = 0\nnumber of atoms/cell = 32\n'
              'Begin final coordinates\nCELL_PARAMETERS (angstrom)\n10 0 0\n0 10 0\n0 0 10\n'
              'ATOMIC_POSITIONS ('+unit+')\n'+'\n'.join(data)+'\n'+end+'JOB DONE.\n')
    if variant == 'last_incomplete' and name.startswith('final'):
        output += 'Begin final coordinates\nATOMIC_POSITIONS (angstrom)\nC 0 0 0\n'
    (root/name).write_text(output)
PY
}

test_neb_variant() {
    local variant="$1" sandbox status=0 body
    sandbox="$(new_sandbox)" || return 1
    make_neb_fixture "$sandbox" "$variant" || return 1
    (
        cd "$sandbox" || exit 1
        prefix=water
        cp 'template with spaces.in' template.in
        cp 'initial with spaces.out' initial.out
        cp 'final with spaces.out' final.out
        fname1=template.in fname2=initial.out fname3=final.out
        if [ "$variant" = valid ]; then
            fname1='template with spaces.in' fname2='initial with spaces.out' fname3='final with spaces.out'
        fi
        printf 'valid old neb\n' > water.neb.in
        cp water.neb.in expected
        nebin >neb.log 2>&1 || status=$?
        if [ "$variant" = valid ] || [ "$variant" = flags ]; then
            assert_eq 0 "$status" "valid NEB endpoints failed: $(cat neb.log)" || exit 1
            body="$(cat water.neb.in)"
            assert_contains "$body" 'FIRST_IMAGE' || exit 1
            assert_eq 64 "$(sed -n '/BEGIN_POSITIONS/,/END_POSITIONS/p' water.neb.in | grep -Ec '^ *[A-Z][a-z]? +[+-]?[0-9]')" 'NEB changed atom count' || exit 1
            assert_not_contains "$body" '&IONS' || exit 1
            assert_not_contains "$body" '&CELL' || exit 1
            [ "$variant" != flags ] || assert_contains "$body" 'C 0 0 0 0 1 0' 'NEB discarded endpoint flags'
        else
            [ "$status" -ne 0 ] || { fail "NEB accepted $variant endpoints"; exit 1; }
            assert_file_equals expected water.neb.in 'NEB failure replaced old valid output'
        fi
    )
}

test_input_eof_is_bounded() {
    local sandbox handler answers status
    for handler in projwfcin bandin epsilonin qe_generate_ldos_input; do
        sandbox="$(new_sandbox)" || return 1
        status=0
        timeout 3 bash -c 'QBOX_TEST_MODE=1 source "$1"; cd "$2"; prefix=water; QE_LDOS_AUTO_GENERATE_TIMEOUT=1; "$3"' _ "$PROJECT_ROOT/qbox" "$sandbox" "$handler" </dev/null >"$sandbox/terminal.log" 2>&1 || status=$?
        [ "$status" -ne 0 ] && [ "$status" -ne 124 ] || { fail "$handler EOF status=$status"; return 1; }
        assert_eq 0 "$(find "$sandbox" -maxdepth 1 -name '*.in' | wc -l)" "$handler generated on EOF" || return 1
    done
}

test_select_invalid_choice_is_visible() {
    local sandbox handler
    sandbox="$(new_sandbox)" || return 1
    for handler in dosin qe_generate_pdos_input; do
        (cd "$sandbox" && prefix=water "$handler" <<< $'nonsense\n1 2\n3' >menu.log 2>&1) || { cat "$sandbox/menu.log" >&2; fail "input menu exited before generation"; return 1; }
        assert_contains "$(cat "$sandbox/menu.log")" '有效' "$handler silently ignored invalid answer" || return 1
        assert_eq 0 "$(find "$sandbox" -maxdepth 1 -name '*.in' | wc -l)" "$handler generated on invalid answer or cancel" || return 1
    done
}

run_test 'functional choices preserve 1/2/4/5' test_functional_choice_is_stable
run_test 'removed functional 3 retries visibly' test_removed_functional_choice_retries
run_test 'PW task rejects multi-token selection' test_pw_task_rejects_multi_token_choice
run_test 'PW magnetic menu rejects invalid types and resets later generations' test_magnetic_menu_rejects_invalid_type_and_starts_fresh
run_test 'epsilon smearing rejects invalid choice' test_epsilon_smearing_rejects_invalid_choice
run_test 'DOS/PDOS regenerate one current namelist in both orders' test_dos_pdos_replace_current_settings
run_test 'DOS/PDOS renderer failure preserves old input' test_dos_pdos_renderer_failure_preserves_output
for variant in valid flags short extra species invalid nonfinite unit template_unit cell_unit ibrav incomplete last_incomplete; do
    run_test "NEB validates $variant" test_neb_variant "$variant"
done
run_test 'input tasks terminate without output on EOF' test_input_eof_is_bounded
run_test 'invalid DOS/PDOS choices retry visibly' test_select_invalid_choice_is_visible
finish_tests
