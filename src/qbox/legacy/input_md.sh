#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function mdin (){
    local status=0
    qe_md_configure || status=$?
    qe_release_structure_context_with_status "$status"
}

function qe_md_configure (){
    local -a qe_rows=()
    local -A pwin_soc_files=()
    local pwin_soc_dir pwin_soc_cutoff md_arg status PS3=''
    local kpmesh=gamma pseudolib=SSSP md_time_ps=5 md_timestep_fs=0.25
    local md_fix_bottom=YES md_use_atomic_velocities=YES

    while [ -z "$fname1" ]; do
        qe_read_field fname1 ' 请输入结构文件，例如 .cif、.vasp 或 .gjf。' || return $?
    done
    qe_prepare_structure_context "$fname1" || return $?
    fname1="$QE_STRUCT_INPUT"

    while true; do
        qe_md_menu
        qe_read_page md_arg "MD 分子动力学   $prefix" 7 || return $?
        status=0
        case "$md_arg" in
            0)
                qe_generate_md_input || status=$?
                if [ "$status" -eq 0 ]; then echo ' MD 输入文件已在当前文件夹生成。'; fi
                [ "$status" -eq 125 ] || return "$status"
                ;;
            1) qe_read_kpmesh kpmesh || status=$? ;;
            2) qe_select_pseudolib || continue ;;
            3) qe_md_read_time md_time_ps 'MD 模拟总时间 (ps)' '8' || status=$? ;;
            4) qe_select_label md_fix_bottom '固定底层原子' '' YES NO || status=$? ;;
            5) qe_md_read_time md_timestep_fs 'MD 时间步长 (fs)' '0.01' || status=$? ;;
            6) qe_select_label md_use_atomic_velocities '使用 ATOMICs_VELOCITIES 设置速度' '' YES NO || status=$? ;;
            7) qe_request_main_menu; return 0 ;;
            *) echo '请输入有效的功能编号...' >&2 ;;
        esac
        if [ "$status" -ne 0 ] && [ "$status" -ne 125 ]; then return "$status"; fi
    done
}

function qe_md_read_time (){
    local dest="$1" name="$2" example="$3" raw normalized
    while true; do
        qe_read_field raw "请输入$name，例如 $example" || return $?
        normalized="$(qbox_python -m qbox.io.md_timing value "$raw" "$name")" || continue
        printf -v "$dest" '%s' "$normalized"
        return 0
    done
}

function qe_md_menu (){
    qe_rows=()
    qe_menu_row " 0) 生成 MD 输入文件（nosym=.true.，不使用初始点群对称性）"
    qe_menu_row " 1) 设置 K 点网格，当前：$kpmesh"
    qe_menu_row " 2) 选择赝势库，当前：$pseudolib（MD 设定 input_dft='PBE'）"
    qe_menu_row " 3) 设置模拟总时间，当前：${md_time_ps} ps"
    qe_menu_row " 4) 固定底层原子，当前：$md_fix_bottom（最低 z 层 ${QE_STRUCT_BOTTOM_COUNT-?}/${natm-?} 个原子）"
    qe_menu_row " 5) 设置时间步长，当前：${md_timestep_fs} fs"
    qe_menu_row " 6) 使用 ATOMICs_VELOCITIES 设置团簇/分子速度，当前：$md_use_atomic_velocities（NO 为零初速度）"
    qe_menu_row " 7) 返回"
}

function qe_md_pseudo_dir (){
    printf '%s\n' "${QE_VALIDATED_SPECIES_DIR:-$(pseudo_dir_by_lib "$pseudolib")}"
}

function qe_md_pseudo_file (){
    pseudo_file_by_lib "$pseudolib" "$1"
}

function qe_write_md_geometry (){
    local i symbol x y z bottom
    printf ' ATOMIC_SPECIES\n' || return 1
    for ((i=1; i<=ntyp; i++)); do
        printf '   %s \t%s \t%s\n' "${atmtype[$i]}" "${QE_VALIDATED_SPECIES_MASS[$i]}" \
            "${QE_VALIDATED_SPECIES_PSEUDO[$i]}" || return 1
    done
    printf '\n CELL_PARAMETERS angstrom\n' || return 1
    for ((i=1; i<=3; i++)); do
        read -r x y z <<< "${QE_STRUCT_CELL_LINES[$i]}"
        qe_format_structure_vector 10 || return 1
        printf '     %s    %s    %s\n' "$x" "$y" "$z" || return 1
    done
    printf '\n ATOMIC_POSITIONS angstrom\n' || return 1
    for ((i=1; i<=natm; i++)); do
        IFS=$'\t' read -r symbol x y z bottom <<< "${QE_STRUCT_ATOM_LINES[$i]}"
        qe_format_structure_vector 10 || return 1
        if [ "$md_fix_bottom" = YES ]; then
            case "$bottom" in
                1) bottom='   0 0 0' ;;
                0) bottom='   1 1 1' ;;
                *) echo ' 错误：缺少底层原子标记。' >&2; return 1 ;;
            esac
        else
            bottom=''
        fi
        printf '   %2s      %s    %s    %s%s\n' "$symbol" "$x" "$y" "$z" "$bottom" || return 1
    done
    printf '\n'
}

function qe_generate_md_input_unsafe (){
    local mdfile="${prefix}.md.in" md_nelec md_pseudodir md_cutoffs md_ecutwfc md_ecutrho
    local velocities=default
    md_pseudodir="$(qe_md_pseudo_dir)" || return 1
    md_cutoffs="$(default_cutoffs_from_pseudos 45 400)" || return 1
    read -r md_ecutwfc md_ecutrho <<< "$md_cutoffs"
    md_nelec="$(qe_estimate_nelec_from_current_pwin_context 2>/dev/null)"
    if qe_nelec_is_odd_integer "$md_nelec"; then
        qe_print_odd_electron_notice "$md_nelec" "MD 已使用 occupations='smearing'、smearing='gaussian'、degauss=0.02 Ry"
    fi

    # Without a thermostat or a velocity card md_init starts from rest.
    # Initial point-group operations need not preserve the kick or fixed layer.
    echo " MD 使用 nosym=.true.，避免按初始结构的点群约化运动中的结构。" >&2
    if [ "$md_use_atomic_velocities" = YES ]; then velocities=from_input; fi
    cat > "$mdfile" <<EOF || return 1
 &CONTROL
   calculation     = 'md'
   restart_mode    = 'from_scratch'
   prefix          = '${prefix}_md'
   pseudo_dir      = '${md_pseudodir//\'/\'\'}'
   outdir          = './tmp_md'
   tprnfor         = .true.
   tstress         = .false.
   disk_io         = 'low'
   nstep           = $md_nstep
   dt              = $md_dt_au
 /

 &SYSTEM
   ibrav           = 0
   nat             = $natm
   ntyp            = $ntyp
   nosym           = .true.
   ecutwfc         = $md_ecutwfc
   ecutrho         = $md_ecutrho
   input_dft       = 'PBE'
   occupations     = 'smearing'
   smearing        = 'gaussian'
   degauss         = 0.02
 /

 &ELECTRONS
   conv_thr         = 1.0d-6
   electron_maxstep = 300
   mixing_beta      = 0.07
   mixing_mode      = 'local-TF'
   mixing_ndim      = 8
   diagonalization  = 'david'
   diago_david_ndim = 2
   startingpot      = 'atomic'
   startingwfc      = 'atomic'
 /

 &IONS
   ion_dynamics     = 'verlet'
   ion_velocities   = '$velocities'
   ion_temperature  = 'not_controlled'
 /

EOF
    qe_write_md_geometry >> "$mdfile" || return 1
    if [ "$md_use_atomic_velocities" = YES ]; then
        qbox_python -m qbox.io.md_velocities apply "$mdfile" ATOMICs_VELOCITIES >> "$mdfile" || return 1
        printf '\n' >> "$mdfile" || return 1
    fi
    qbox_python -m qbox.io.pw_edits --card "$kpmesh" >> "$mdfile" || return 1
    qe_check_generated_pw "$mdfile" PBE
}

function qe_generate_md_input (){
    local timing md_nstep md_dt_au fixed=0 ndof QE_VALIDATED_SPECIES_DIR=""
    local -a species_options=() dependencies=()
    qe_validate_calc_prefix "$prefix" || return 1
    qe_ensure_structure_rows || return 1
    if [ "$md_fix_bottom" = YES ]; then fixed="$QE_STRUCT_BOTTOM_COUNT"; fi
    # PW get_ndof removes centre-of-mass motion only if all atoms are free.
    ndof=$((3 * (natm - (fixed ? fixed : 1))))
    echo " MD 固定原子 $fixed/$natm，扣除约束及适用的质心平动后有 $ndof 个自由度。"
    if [ "$ndof" -le 0 ]; then
        echo ' 错误：MD 没有可用自由度。请核对结构，若全部原子共面可在选项 4 取消固定。单原子体系无法保留内部自由度。' >&2
        return 1
    fi
    timing="$(qbox_python -m qbox.io.md_timing "$md_time_ps" "$md_timestep_fs")" || return 1
    read -r md_nstep md_dt_au <<< "$timing"
    if [ "$md_use_atomic_velocities" = YES ]; then
        if [ ! -f ATOMICs_VELOCITIES ] || [ ! -r ATOMICs_VELOCITIES ]; then
            echo ' 错误：已选择使用速度文件，但未找到可读的 ATOMICs_VELOCITIES。请先用 qbox --task cluster-velocities 生成，或在选项 6 选择 NO 使用零初速度。' >&2
            return 1
        fi
        species_options=(--velocities)
        dependencies=("$PWD/ATOMICs_VELOCITIES")
    fi
    qe_validate_selected_species "$pseudolib" "${species_options[@]}" || return 1
    qe_generate_in_staging md "${prefix}.md.in" qe_generate_md_input_unsafe "${dependencies[@]}"
}
