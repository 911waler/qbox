#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function run_qe_phonon_calculation (){
    local choice directory file_prefix prepare_status recalculate has_completed=0 info extra_stage q_scope phase_ok
    local index stage stage_status stage_rc=0 invalid_upstream=0 compute_required=0 all_complete=0
    local scf_processes='' ph_processes='' recommended_processes
    local stages=(scf) labels=('SCF') programs=(mpirun pw.x ph.x q2r.x matdyn.x)
    local completed=() statuses=() scf_required=0 ph_required=0
    local source_args=() command_args=()

    qe_numbered_menu choice ' 请选择声子计算任务：' ' 请输入 1 或 2。' '声子谱' '返回' || return $?
    if [ -z "$choice" ] || [ "$choice" = 2 ]; then
        [ -n "${QE_DIRECT_ACTION:-}" ] || qe_request_main_menu
        return 0
    fi

    directory="$(pwd -P)/PHONON"
    [ -z "${fname1:-}" ] || source_args=(--source "$fname1")
    qbox_python -m qbox.io.phonon_workflow prepare --directory "$directory" "${source_args[@]}"
    prepare_status=$?
    if [ "$prepare_status" -eq 10 ]; then
        [ -n "${QE_DIRECT_ACTION:-}" ] || qe_request_main_menu
        return 0
    elif [ "$prepare_status" -ne 0 ]; then
        return "$prepare_status"
    fi
    info="$(qbox_python -m qbox.io.phonon_workflow info --directory "$directory")" || return 1
    IFS=$'\t' read -r file_prefix extra_stage q_scope <<< "$info"
    qe_validate_calc_prefix "$file_prefix" || return 1
    if [ "$extra_stage" = d3hess ]; then
        stages+=(d3hess)
        labels+=('d3hess.x')
    fi
    stages+=(ph q2r matdyn plot)
    labels+=('ph.x' 'q2r.x' 'matdyn.x' '声子谱绘图')

    # Checking the final stage validates its entire upstream chain, including
    # the potentially large D3 Hessian, once for a complete workflow.
    if qbox_python -m qbox.io.phonon_workflow check --directory "$directory" --stage plot; then
        all_complete=1
    fi
    for stage in "${stages[@]}"; do
        statuses+=(notrun)
        if [ "$all_complete" -eq 1 ] || { [ "$invalid_upstream" -eq 0 ] && [ "$stage" != plot ] &&
            qbox_python -m qbox.io.phonon_workflow check --directory "$directory" --stage "$stage"; }; then
            completed+=(1)
            has_completed=1
        else
            completed+=(0)
            invalid_upstream=1
        fi
    done
    recalculate="$(qe_prompt_recalculate_completed "$has_completed" \
        ' 检测到已有声子计算结果。是否重新计算已完成步骤？')" || return 1

    # Running an upstream stage invalidates all later backend records. Account
    # for that before asking which MPI process counts will actually be needed.
    for index in "${!stages[@]}"; do
        if [ "$recalculate" = yes ] || [ "${completed[$index]}" -eq 0 ]; then
            case "${stages[$index]}" in
                scf) scf_required=1 ;;
                d3hess) programs+=(d3hess.x) ;;
                ph) ph_required=1 ;;
                plot) continue ;;
            esac
            compute_required=1
        fi
    done
    if [ "$ph_required" -eq 1 ] && [ "$q_scope" = finite-q ]; then
        qe_menu_read phase_ok ' QE 7.5 的 D3 非 Γ 点傅里叶相位含额外的 alat 因子。' 1 1 \
            '1) 返回，保留输入（默认）' '2) 已核实所用 ph.x 修正了该相位，继续计算' || return $?
        if [ "$phase_ok" != 2 ]; then
            [ -n "${QE_DIRECT_ACTION:-}" ] || qe_request_main_menu
            return 0
        fi
    fi
    if [ "$compute_required" -eq 1 ]; then
        qe_ensure_runtime_for "${programs[@]}" || return 1
    fi
    if [ "$scf_required" -eq 1 ] || [ "$ph_required" -eq 1 ]; then
        local mpi_resources
        mpi_resources="$(qe_mpi_resource_context)"
        recommended_processes="$(cd "$directory" && qe_recommend_pw_threads "$file_prefix" scf)" || return 1
        if [ "$scf_required" -eq 1 ]; then
            scf_processes="$(qe_prompt_positive_int_default \
                " 请输入 SCF pw.x 使用的 MPI 进程数。直接回车使用推荐值 ${recommended_processes}。" \
                "$recommended_processes" "$mpi_resources")" || return $?
        fi
        if [ "$ph_required" -eq 1 ]; then
            ph_processes="$(qe_prompt_positive_int_default \
                " 请输入 ph.x 使用的 MPI 进程数。直接回车使用推荐值 ${recommended_processes}。" \
                "$recommended_processes" "$mpi_resources")" || return $?
        fi
    fi

    # begin verifies the entire skipped chain at the first stage to run.
    # If everything was complete, recheck once after the user prompt.
    if [ "$recalculate" = no ] && [ "$all_complete" -eq 1 ] &&
        ! qbox_python -m qbox.io.phonon_workflow check --directory "$directory" --stage plot; then
        echo ' 声子计算记录在确认期间发生变化，请重新核对输入和产物。' >&2
        return 1
    fi
    for index in "${!stages[@]}"; do
        stage="${stages[$index]}"
        if [ "$recalculate" = no ] && [ "${completed[$index]}" -eq 1 ]; then
            statuses[$index]=skipped
            continue
        fi
        if ! qbox_python -m qbox.io.phonon_workflow begin --directory "$directory" --stage "$stage"; then
            statuses[$index]=failed
            stage_rc=1
            break
        fi
        case "$stage" in
            scf) command_args=(mpirun -np "$scf_processes" pw.x -in "$file_prefix.scf.in") ;;
            d3hess) command_args=(d3hess.x -in "$file_prefix.d3hess.in") ;;
            ph) command_args=(mpirun -np "$ph_processes" ph.x -in "$file_prefix.ph.in") ;;
            q2r) command_args=(q2r.x -in "$file_prefix.q2r.in") ;;
            matdyn) command_args=(matdyn.x -in "$file_prefix.matdyn.in") ;;
            plot) command_args=(qbox_python -m qbox.postprocess.phonon_plot \
                -i "$file_prefix.freq.gp" --path "$file_prefix.path.json") ;;
        esac
        echo " 开始 ${labels[$index]}。"
        qe_run_stage stage_status "$directory" "$stage.out" qbox_python \
            -m qbox.io.phonon_workflow finish --directory "$directory" --stage "$stage" -- \
            "${command_args[@]}"
        stage_rc=$?
        if [ "$stage_rc" -ne 0 ]; then
            statuses[$index]=failed
            if [ "$stage" = ph ] && grep -Eiq 'Wrong[[:space:]]+classes[[:space:]]+for[[:space:]]+C_?3v' "$directory/ph.out"; then
                echo ' QE ph.x 的 C3v 对称性分类失败（divide_class）；后续声子步骤已停止。' >&2
                echo " 请检查结构与对称性识别，并核对 QE 版本。完整错误日志：$directory/ph.out" >&2
                echo ' 如需关闭对称性进行对照，请先明确选择计算设置，再在独立目录重新计算。当前输入和对称性设置保持不变。' >&2
            fi
            break
        fi
        statuses[$index]="$stage_status"
    done

    echo
    echo ' 声子计算总结：'
    for index in "${!stages[@]}"; do
        if [ "${statuses[$index]}" = notrun ]; then
            echo " ${labels[$index]}：未执行"
        else
            qe_print_status_line "${labels[$index]}" "${statuses[$index]}"
        fi
    done
    echo " 计算文件与日志：$directory"
    return "$stage_rc"
}
