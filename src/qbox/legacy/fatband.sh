#!/usr/bin/env bash
# Keep the original project as the working directory for relative pseudo_dir.
function qe_fatband_output_success (){
    qe_output_success "$1" && ! grep -Eq 'convergence NOT achieved|eigenvalues not converged' "$1"
}

function run_qe_fatband_calculation (){
    local source_file="${fname1:-}" calc_prefix directory structure scf_input
    local pdos="${QBOX_FATBAND_PDOS:-0}" soc="${QBOX_FATBAND_SOC:-}" interactive=0 choice
    local soc_dir="${QBOX_SOC_PSEUDO_DIR:-}"
    local processes="${QBOX_FATBAND_NP:-}"
    local bands_input="${QBOX_FATBAND_BANDS:-}" candidate

    if [ -z "$source_file" ]; then
        qe_read_field source_file ' 请输入 SCF 输入文件或 CIF 文件名。' || return $?
    fi
    [ -f "$source_file" ] || { echo " 错误：找不到输入文件 $source_file" >&2; return 1; }
    calc_prefix="$(qe_calc_prefix_from_path "$source_file")" || return 1
    qe_validate_calc_prefix "$calc_prefix" || return 1
    if [ -z "$bands_input" ]; then
        for candidate in "BAND/$calc_prefix.bands.in" "BAND/$calc_prefix.band.in" \
                         "$calc_prefix.bands.in" "$calc_prefix.band.in"; do
            if [ -f "$candidate" ]; then
                bands_input="$candidate"
                break
            fi
        done
    fi
    qbox_python -c 'import numpy, matplotlib' || {
        echo ' 错误：请将 QBOX_PYTHON 指向安装了 numpy 和 matplotlib 的 Python。' >&2
        return 1
    }
    qe_ensure_runtime_for mpirun pw.x projwfc.x || return 1
    if [ -z "${QBOX_TASK_ID:-}" ] || [ -z "$processes" ]; then
        interactive=1
    fi
    if [ -z "$soc" ] && [ "$interactive" = 1 ]; then
        qe_numbered_menu choice ' 请选择自旋轨道耦合（SOC）计算模式' ' 请输入 1、2 或 3。' \
            '不开启 SOC' '开启 SOC' '关闭和开启 SOC 都计算，自动绘制 Fatband 与 PDOS 组合对比图' || return $?
        case "$choice" in
            '') [ -n "${QE_DIRECT_ACTION:-}" ] || qe_request_main_menu; return 0 ;;
            1) soc=off ;;
            2) soc=on ;;
            3) soc=both ;;
        esac
    fi
    if [ -z "$processes" ]; then
        local mpi_resources
        mpi_resources="$(qe_mpi_resource_context)"
        processes="$(qe_prompt_positive_int_default ' 请输入 pw.x 和 projwfc.x 的 MPI 进程数 [回车 1]。' 1 "$mpi_resources")" || return $?
    fi
    [[ "$processes" =~ ^[1-9][0-9]*$ ]] || return 1

    if [ "$soc" = both ]; then
        pdos=1
    elif [ "$interactive" = 1 ] && [ "$pdos" = 0 ]; then
        qe_numbered_menu pdos ' 同时计算均匀网格 PDOS 并绘制组合图？' ' 请输入 1 或 2。' '否' '是' || return $?
        if [ -z "$pdos" ]; then
            [ -n "${QE_DIRECT_ACTION:-}" ] || qe_request_main_menu
            return 0
        fi
        pdos=$((pdos - 1))
    fi

    mkdir -p FATBAND || return 1
    directory="FATBAND/$calc_prefix"
    if ! mkdir -- "$directory" 2>/dev/null; then
        directory="$(mktemp -d -- "$directory.XXXXXXXX")" || return 1
    fi
    echo " Fatband 工作目录：$directory"
    scf_input="$source_file"
    if [[ "${source_file,,}" == *.cif ]]; then
        structure="$(readlink -f -- "$source_file")" || return 1
        (
            if [ "$soc" = on ] || [ "$soc" = both ]; then
                PWIN_DEFAULT_PSEUDOLIB=SOC
                PWIN_SOC_PROJECT="$PWD"
                PWIN_SOC_INTERACTIVE="$interactive"
            fi
            cd "$directory" || exit 1
            QE_GENERATE_PWIN_COMPACT=1 qe_generate_pwin_for_task "$calc_prefix" energy "$calc_prefix.scf.in" "$structure"
        ) || return 1
        # The generated SCF already names the selected files, including any interactive correction.
        soc_dir=""
        scf_input="$directory/$calc_prefix.scf.in"
    fi
    qbox_python -m qbox.io.fatband prepare "$directory" "$scf_input" "$bands_input" "$pdos" \
        "${soc:-input}" "$soc_dir" "$interactive" || return 1
    if [ "$soc" = both ]; then
        echo ' 第一组：不开启 SOC'
        qe_fatband_branch "$directory/noSOC" "$processes" || return $?
        echo ' 第二组：开启 SOC'
        qe_fatband_branch "$directory/SOC" "$processes" "$directory/noSOC" || return $?
    else
        qe_fatband_branch "$directory" "$processes" || return $?
    fi
    qbox_python -m qbox.postprocess.fatband "$directory" "${QBOX_FATBAND_PROJECT:-}"
}

function qe_fatband_branch (){
    local directory="$1" processes="$2" stage executable stage_status stage_rc
    local stages=(scf bands projwfc)
    if [ -f "$directory/mesh.in" ]; then
        stages=(scf mesh mesh_proj bands projwfc)
    fi
    for stage in "${stages[@]}"; do
        executable=pw.x
        if [ "$stage" = projwfc ] || [ "$stage" = mesh_proj ]; then
            executable=projwfc.x
        fi
        echo " 开始 $stage 计算，MPI 进程数 $processes。"
        qe_run_stage stage_status . "$directory/$stage.out" qe_fatband_output_success "$directory/$stage.out" -- \
            mpirun -np "$processes" "$executable" -in "$directory/$stage.in" || {
            stage_rc=$?
            echo " 错误：$stage 失败，请检查 $directory/$stage.out" >&2
            return "$stage_rc"
        }
        if [ "$stage" = scf ]; then
            qbox_python -m qbox.io.fatband nbnd "$directory" "${@:3}" || return 1
        elif [ "$stage" = mesh_proj ]; then
            qbox_python -m qbox.io.fatband save-mesh "$directory" || return 1
        fi
    done
}


# Resolve relative overrides from the project, before the CIF workflow changed directories.
function qe_fatband_cif_pseudos (){
    local result row symbol name
    local -a rows
    result="$(cd "$PWIN_SOC_PROJECT" && qbox_python -m qbox.io.fatband cif-pseudos \
        "${QBOX_SOC_PSEUDO_DIR:-}" "$PWIN_SOC_INTERACTIVE" "${atmtype[@]:1:ntyp}")" || return 1
    mapfile -t rows <<< "$result"
    [ "${#rows[@]}" -eq "$((ntyp + 2))" ] || return 1
    pwin_soc_dir="${rows[0]}"
    pwin_soc_cutoff="${rows[1]}"
    for row in "${rows[@]:2}"; do
        read -r symbol name <<< "$row"
        pwin_soc_files[$symbol]="$name"
    done
}
