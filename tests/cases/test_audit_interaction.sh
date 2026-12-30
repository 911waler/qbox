#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/test_helper.sh"
source_qbox

test_choice_rejects_multiple_tokens() {
    local sandbox result=unchanged
    sandbox="$(new_sandbox)" || return 1
    qe_read_choice result '1 2 3' 'invalid choice' >"$sandbox/out" 2>"$sandbox/err" <<'INPUT'
1 2
2
INPUT
    assert_eq 2 "$result" 'multi-token choice was accepted' || return 1
    assert_contains "$(cat "$sandbox/err")" 'invalid choice' 'retry prompt was hidden on stdout' || return 1
    assert_eq '' "$(cat "$sandbox/out")" 'reader polluted captured result'
}

test_choice_rejects_blank_and_preserves_navigation() {
    local sandbox result=unchanged QE_RETURN_TO_MAIN=0
    sandbox="$(new_sandbox)" || return 1
    qe_read_choice result '1 2' 'invalid choice' >"$sandbox/out" 2>"$sandbox/err" <<'INPUT'

1
INPUT
    assert_eq 1 "$result" || return 1
    assert_contains "$(cat "$sandbox/err")" 'invalid choice' || return 1
    assert_eq 0 "$QE_RETURN_TO_MAIN"
}

test_timed_blank_is_not_default_or_eof() {
    local result=unchanged QE_RETURN_TO_MAIN=0
    QBOX_INPUT_MENU_TIMEOUT=1 qe_read_choice_with_timeout result 7 <<<' ' >/dev/null || return 1
    assert_eq '' "$result" || return 1
    assert_eq 0 "$QE_RETURN_TO_MAIN" || return 1
    result=unchanged
    if QBOX_INPUT_MENU_TIMEOUT=1 qe_read_choice_with_timeout result 7 </dev/null; then
        fail 'EOF used the timeout default'; return 1
    fi
    assert_eq unchanged "$result"
}

test_task_eof_exits() {
    local task="$1" sandbox status
    sandbox="$(new_sandbox)" || return 1
    (cd "$sandbox" && QBOX_TEST_MODE=0 timeout 4 "$PROJECT_ROOT/qbox" --task "$task" </dev/null >out 2>&1)
    status=$?
    [ "$status" -ne 124 ] || { fail "task $task loops on EOF"; return 1; }
    [ "$status" -ne 0 ] || { fail "task $task reports success on EOF"; return 1; }
    [ "$(wc -l <"$sandbox/out")" -lt 100 ] || fail "task $task repeated prompts after EOF"
}

test_unfold_field_eof_exits() {
    local sandbox status
    sandbox="$(new_sandbox)" || return 1
    (cd "$sandbox" && QE_UNFOLD_PRIMITIVE_CIF=placeholder QBOX_TEST_MODE=0 timeout 4 "$PROJECT_ROOT/qbox" --task unfold-input <<<'1' >out 2>&1)
    status=$?
    [ "$status" -ne 124 ] && [ "$status" -ne 0 ] || { fail 'unfold field EOF did not stop'; return 1; }
    [ ! -e "$sandbox/UNFOLD/placeholder.scf.in" ] || fail 'unfold generated after EOF'
}

test_cluster_invalid_choice_then_back() {
    local sandbox status
    sandbox="$(new_sandbox)" || return 1
    (cd "$sandbox" && QBOX_TEST_MODE=0 timeout 4 "$PROJECT_ROOT/qbox" --task cluster-velocities "$PROJECT_ROOT/tests/fixtures/structures/water.cif" >out 2>&1 <<'INPUT'
1 2
3
INPUT
    )
    status=$?
    assert_eq 0 "$status" 'cluster back choice failed' || return 1
    assert_contains "$(cat "$sandbox/out")" '请输入有效的功能编号' 'cluster silently ignored invalid choice' || return 1
    [ ! -e "$sandbox/ATOMICs_VELOCITIES" ] || fail 'cluster back generated velocities'
}

write_partial_convergence() {
    cat >"$1" <<'OUTPUT'
     iteration #  1
     total energy = -10.0 Ry
     iteration #  2
     total energy = -10.1 Ry
     iteration #  3
     total energy = -10.2 Ry
OUTPUT
}

test_convergence_prompts_and_plots_partial_output() {
    local sandbox status
    sandbox="$(new_sandbox)" || return 1
    write_partial_convergence "$sandbox/partial run.out"
    (cd "$sandbox" && QBOX_TEST_MODE=0 timeout 15 "$PROJECT_ROOT/qbox" --task convergence <<<'partial run.out' >out 2>&1)
    status=$?
    assert_eq 0 "$status" 'task32 did not accept prompted partial output' || return 1
    assert_contains "$(cat "$sandbox/out")" '请输入' || return 1
    [ -s "$sandbox/partial run_energy_convergence.png" ] && [ -s "$sandbox/partial run_energy_convergence.svg" ] || fail 'partial SCF plots missing'
}

test_convergence_explicit_file_still_works() {
    local sandbox
    sandbox="$(new_sandbox)" || return 1
    write_partial_convergence "$sandbox/partial.out"
    (cd "$sandbox" && QBOX_TEST_MODE=0 timeout 15 "$PROJECT_ROOT/qbox" --task 32 partial.out </dev/null >out 2>&1) || return 1
    [ -s "$sandbox/partial_energy_convergence.png" ] || fail 'explicit task32 file stopped working'
}

test_convergence_bad_input_is_visible_and_preserves_output() {
    local sandbox input status output
    sandbox="$(new_sandbox)" || return 1
    printf 'not a QE output\n' >"$sandbox/invalid.out"
    printf 'existing plot\n' >"$sandbox/invalid_energy_convergence.png"
    for input in missing.out invalid.out; do
        (cd "$sandbox" && QBOX_TEST_MODE=0 timeout 5 "$PROJECT_ROOT/qbox" --task convergence "$input" </dev/null >out 2>&1)
        status=$?
        [ "$status" -ne 0 ] && [ "$status" -ne 124 ] || { fail 'invalid convergence input accepted'; return 1; }
        output="$(cat "$sandbox/out")"
        assert_contains "$output" '错误' 'task32 failed silently' || return 1
        assert_contains "$output" "$input" 'task32 error omitted the failing path' || return 1
    done
    assert_eq 'existing plot' "$(cat "$sandbox/invalid_energy_convergence.png")"
}

test_pdos_help_commands_resolve_correct_tasks() {
    local output
    output="$(qe_builtin_clean_pdos_next_steps ATOM_PDOS)"
    assert_contains "$output" 'qbox --task pdos' || return 1
    assert_contains "$output" 'qbox --task plot-pdos' || return 1
    assert_contains "$output" 'qbox --task dopant-pdos' || return 1
    qbox_python -c 'from qbox.registry import get_task; assert [get_task(name).id for name in ("pdos", "plot-pdos", "dopant-pdos")] == [14, 21, 29]'
}

test_cleanup_handles_empty_strict_shell_arrays() {
    "${QBOX_TEST_LEGACY_BASH:-bash}" -uc '
        QBOX_TEST_MODE=1 source "$1"
        QE_CLEANUP_PATHS=()
        qe_cleanup_all || exit
        qe_cleanup_unregister /tmp/.qbox-not-registered || exit
        QE_STRUCT_DIR=/tmp/.qbox-not-registered
        qe_release_structure_context || exit
        [ -z "${QE_STRUCT_DIR-}" ]
    ' _ "$PROJECT_ROOT/qbox"
}

run_test 'choice rejects multiple tokens with visible retry' test_choice_rejects_multiple_tokens
run_test 'blank choice retries without navigation' test_choice_rejects_blank_and_preserves_navigation
run_test 'timed blank and EOF remain distinct' test_timed_blank_is_not_default_or_eof
for task in 10 30 35 37 38; do run_test "task $task exits on closed stdin" test_task_eof_exits "$task"; done
run_test 'unfold field EOF stops generation' test_unfold_field_eof_exits
run_test 'cluster invalid choice retries and back stays safe' test_cluster_invalid_choice_then_back
run_test 'task32 prompts and plots partial SCF output' test_convergence_prompts_and_plots_partial_output
run_test 'task32 explicit filename remains supported' test_convergence_explicit_file_still_works
run_test 'task32 invalid input fails visibly and preserves plots' test_convergence_bad_input_is_visible_and_preserves_output
run_test 'PDOS help resolves intended tasks' test_pdos_help_commands_resolve_correct_tasks
run_test 'cleanup supports empty arrays with nounset' test_cleanup_handles_empty_strict_shell_arrays
finish_tests
