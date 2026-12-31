#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function qbox_structure_output (){
    local action="$1" source="$2" output_file="$3" stage_dir staged_output status
    shift 3
    [ -r "$source" ] && [ -f "$source" ] && [ -n "$output_file" ] || return 2
    qbox_postprocess_stage_dir "$output_file" structure stage_dir || return $?
    staged_output="$stage_dir/structure"
    qbox_python -m qbox.io.qe_structure "$action" "$source" "$@" >"$staged_output"
    status=$?
    if [ "$status" -eq 0 ]; then
        qbox_postprocess_install_output "$staged_output" "$output_file"
        status=$?
    fi
    qbox_postprocess_remove_stage "$stage_dir" || [ "$status" -ne 0 ] || status=$?
    return "$status"
}

function qbox_parse_relax_output () { qbox_structure_output relax "$@"; }
function qbox_parse_pw_input () { qbox_structure_output input "$@"; }
function qbox_write_gjf () { qbox_structure_output gjf "$@"; }
function qbox_write_md_gjf () { qbox_structure_output md-slice "$@"; }

function qbox_convert_gjf_to_cif (){
    local gjf_file="$1" cif_file="$2" stage_dir staged_output status cleanup_status
    [ -r "$gjf_file" ] && [ -f "$gjf_file" ] && [ -n "$cif_file" ] || return 2
    qbox_postprocess_prepare_output "$cif_file" || return $?
    require_multiwfn || return 1
    qbox_postprocess_stage_dir "$cif_file" cif stage_dir || return $?
    staged_output="$stage_dir/structure.cif"
    qbox_multiwfn "$gjf_file" <<EOF_MW
100
2
33
$staged_output
0
q
EOF_MW
    status=$?
    if [ "$status" -eq 0 ] && { [ ! -f "$staged_output" ] || [ -L "$staged_output" ] || [ ! -s "$staged_output" ]; }; then
        echo ' 错误：Multiwfn 未产生有效的 CIF 输出。' >&2
        status=1
    fi
    if [ "$status" -eq 0 ]; then
        qbox_postprocess_install_output "$staged_output" "$cif_file"
        status=$?
    fi
    qbox_postprocess_remove_stage "$stage_dir"
    cleanup_status=$?
    if [ "$status" -eq 0 ] && [ "$cleanup_status" -ne 0 ]; then
        status="$cleanup_status"
    fi
    return "$status"
}

function qbox_convert_md_to_xyz (){
    local md_output="$1" xyz_output="$2" stage_dir staged_output status
    [ -r "$md_output" ] && [ -f "$md_output" ] && [ -n "$xyz_output" ] || return 2
    qbox_postprocess_stage_dir "$xyz_output" xyz stage_dir || return $?
    staged_output="$stage_dir/trajectory.xyz"
    qbox_python -m qbox.io.qe_trajectory "$md_output" "$staged_output"
    status=$?
    if [ "$status" -eq 0 ]; then
        qbox_postprocess_install_output "$staged_output" "$xyz_output"
        status=$?
    fi
    qbox_postprocess_remove_stage "$stage_dir" || [ "$status" -ne 0 ] || status=$?
    return "$status"
}

function qbox_postprocess_relax () { qbox_parse_relax_output "$1" "$2"; }
function qbox_postprocess_gjf () { qbox_write_gjf "$1" "$2"; }
function qbox_postprocess_cif () { qbox_convert_gjf_to_cif "$1" "$2"; }
function qbox_postprocess_xyz () { qbox_convert_md_to_xyz "$1" "$2"; }

function qbox_render_nscf_input (){
    qbox_python -m qbox.io.qe_structure nscf "$1" "$2"
}

function qbox_build_nscf_input (){
    local relax_input="${1-}" relax_output="${2-}" nscf_output="${3-}"
    local stage_dir staged_input relax_context status cleanup_status
    [ -r "$relax_input" ] && [ -f "$relax_input" ] || return 2
    [ -r "$relax_output" ] && [ -f "$relax_output" ] || return 2
    [ -n "$nscf_output" ] || return 2
    qbox_postprocess_prepare_output "$nscf_output" || return $?
    qbox_postprocess_stage_dir "$nscf_output" nscf stage_dir || return $?
    staged_input="$stage_dir/nscf.in"
    relax_context="$stage_dir/relax.context"
    qbox_parse_relax_output "$relax_output" "$relax_context" "$relax_input"
    status=$?
    if [ "$status" -eq 0 ]; then
        qbox_render_nscf_input "$relax_input" "$relax_context" >"$staged_input"
        status=$?
    fi

    if [ "$status" -eq 0 ] && grep -qi "^[[:space:]]*occupations[[:space:]]*=[[:space:]]*['\"]\?fixed" "$staged_input"; then
        echo " 提示：当前 NSCF 使用 occupations='fixed'；bands/nscf 不设置 nbnd 时可能只包含价带。"
    fi
    if [ "$status" -eq 0 ]; then
        qbox_postprocess_install_output "$staged_input" "$nscf_output"
        status=$?
    fi

    qbox_postprocess_remove_stage "$stage_dir"
    cleanup_status=$?
    if [ "$status" -eq 0 ] && [ "$cleanup_status" -ne 0 ]; then
        status="$cleanup_status"
    fi
    return "$status"
}

function qbox_postprocess_nscf () { qbox_build_nscf_input "$1" "$2" "$3"; }

function qbox_apply_constraints (){
    local input_file="${1-}" atom_spec="${2-}" if_pos="${3-}" output_file="${4-}" indices
    indices="$(qbox_expand_index_spec "$atom_spec")" || return 1
    [ -n "$indices" ] || return 1
    qbox_structure_output constraints "$input_file" "$output_file" "$if_pos" <<< "$indices"
}

function qbox_postprocess_constraints () { qbox_apply_constraints "$1" "$2" "$3" "$4"; }

function md2cif_extract_target (){
    local md_file="$1" md_mode="$2" md_base md_index md_step md_time md_job md_dt_fs
    local stage_dir cif_file status
    shift 2
    md_base="${md_file##*/}"
    md_base="${md_base%.*}"
    qbox_postprocess_stage_dir "${md_base}.cif" md-context stage_dir || return $?
    # Stage all matched inputs before publishing any CIF. A bad interval,
    # ambiguous time or repeated match invalidates the entire selection.
    qbox_python -m qbox.io.qe_structure md-select "$md_file" "$md_mode" "$stage_dir" "$@" > "$stage_dir/index"
    status=$?
    if [ "$status" -eq 0 ]; then
        while read -r md_index md_step md_time md_job md_dt_fs; do
            if [ "$md_mode" = 1 ]; then
                cif_file="${md_base}_step_${md_step}.cif"
            else
                cif_file="${md_base}_ps_${md_time}.cif"
            fi
            [ "$md_step" != - ] || md_step="未打印或溢出"
            if [ "$md_time" = - ]; then md_time="未打印或溢出"; else md_time="$md_time ps"; fi
            echo " 匹配到的 PWSCF 作业：$md_job，MD 步数：$md_step，时间：$md_time"
            if [ -n "$md_dt_fs" ]; then
                echo " 输出文件中的时间步长：$md_dt_fs fs"
            fi
            echo " 输出 CIF 文件：$cif_file"
            qbox_postprocess_cif "$stage_dir/$md_index.gjf" "$cif_file" || { status=$?; break; }
        done < "$stage_dir/index"
    fi
    qbox_postprocess_remove_stage "$stage_dir" || [ "$status" -ne 0 ] || status=$?
    return "$status"
}

function md2cif_read_mode (){
	local md_mode
	echo
	qe_menu_read md_mode '选择 MD 结构提取方式' '' '' \
		'  1) 按 MD 步数 / iteration 提取' \
		'  2) 按时间提取（ps），限轨迹范围内最近半步，无步长记录时须精确匹配' || return $?
	while [ "$md_mode" != "1" ] && [ "$md_mode" != "2" ]
	do
		echo "请输入 1 或 2。"
		read -r md_mode || return 1
	done
	md2cif_selected_mode="$md_mode"
}

function md2cif (){
	if [ -z "$fname1" ]; then
		qe_read_field fname1 " 请输入 QE 分子动力学输出文件名。" || return $?
		while [ -z "$fname1" ]
		do
			qe_read_field fname1 " 请输入 QE 分子动力学输出文件名。" || return $?
		done
	fi

	if [ ! -f "$fname1" ]; then
		echo " 错误：未找到输出文件 '$fname1'。"
		exit 1
	fi

	local md_scope md_mode md_start md_end md_interval md_label md2cif_selected_mode
	echo
	qe_menu_read md_scope '选择 MD CIF 提取范围' '' '' \
		'  1) 提取单个时间点/步数' \
		'  2) 连续提取多个时间点/步数' || return $?
	while [ "$md_scope" != "1" ] && [ "$md_scope" != "2" ]
	do
		echo "请输入 1 或 2。"
		read -r md_scope || return 1
	done

	md2cif_read_mode || return $?
	md_mode="$md2cif_selected_mode"

	if [ "$md_mode" = 1 ]; then
		md_label='步数 / iteration（正整数）'
	else
		md_label='时间（非负数，单位 ps）'
		echo ' 仅在轨迹范围内选取最近帧，最多偏差半个时间步。无可核对步长时须精确匹配。'
	fi
	if [ "$md_scope" = 1 ]; then
		qe_read_field md_start " 请输入 MD $md_label" || return $?
		md2cif_extract_target "$fname1" "$md_mode" "$md_start"
	else
		qe_read_field md_start " 请输入开始$md_label" || return $?
		qe_read_field md_interval " 请输入提取间隔，必须大于零，单位同$md_label" || return $?
		qe_read_field md_end " 请输入结束$md_label" || return $?
		md2cif_extract_target "$fname1" "$md_mode" "$md_start" "$md_interval" "$md_end"
	fi
}

function relax2cif_menu (){
	local cif_mode relax_input cif_output default_output stage_dir context_file gjf_file status cleanup_status
	echo
	qe_menu_read cif_mode '选择 CIF 提取模式' '' '' \
		'  1) 提取 (vc)relax 最终/最后一个结构' \
		'  2) 按 MD 步数或 ps 时间提取分子动力学结构' || return $?
	while [ "$cif_mode" != "1" ] && [ "$cif_mode" != "2" ]
	do
		echo "请输入 1 或 2。"
		read -r cif_mode || return 1
	done

	if [ "$cif_mode" == "1" ]; then
		relax_input="${fname1-}"
		if [ -z "$relax_input" ] && [ -f "${fname2-}" ]; then
			relax_input="$fname2"
			cif_output="${fname3-}"
		else
			cif_output="${fname2-}"
		fi
		if [ -z "$relax_input" ]; then
			qe_read_field relax_input ' 请输入 (vc)relax 输出文件名。' || return $?
		fi
		[ -f "$relax_input" ] || {
			echo " 错误：未找到输出文件 '$relax_input'。"
			return 1
		}
		default_output="${relax_input%.*}.cif"
		if [ -z "$cif_output" ] || [ "$cif_output" = "$relax_input" ]; then
			qe_read_field cif_output " 请输入输出 CIF 文件名（默认：$default_output）。" || return $?
			[ -n "$cif_output" ] || cif_output="$default_output"
		fi
		qbox_postprocess_stage_dir "$cif_output" relax-context stage_dir || return $?
		context_file="$stage_dir/context.txt"
		gjf_file="$stage_dir/structure.gjf"
		status=0
		qbox_postprocess_relax "$relax_input" "$context_file"
		status=$?
		if [ "$status" -eq 0 ]; then
			qbox_postprocess_gjf "$context_file" "$gjf_file"
			status=$?
		fi
		if [ "$status" -eq 0 ]; then
			qbox_postprocess_cif "$gjf_file" "$cif_output"
			status=$?
		fi
		qbox_postprocess_remove_stage "$stage_dir"
		cleanup_status=$?
		if [ "$status" -eq 0 ] && [ "$cleanup_status" -ne 0 ]; then
			status="$cleanup_status"
		fi
		return "$status"
	else
		md2cif
	fi
}

function merge_md_outputs (){
	local md_files_line md_output auto_files
	local -a md_files=()

	echo
	echo ' 合并 QE 分子动力学输出文件。'
	echo ' 输入文件必须按时间顺序从旧到新排列，例如 md.out md-1.out'
	echo

	# A legacy action number can appear before, between, or after two paths.
	# Under --task all three positional arguments are data.
	if [ -n "${QBOX_TASK_ID:-}" ]; then
		md_files=("${fname1-}" "${fname2-}")
		if [ -n "${fname3-}" ]; then md_files+=("$fname3"); fi
	elif [ "${QE_INVOCATION_ARG1-}" = 36 ]; then
		md_files=("${fname2-}" "${fname3-}")
	elif [ "${QE_INVOCATION_ARG2-}" = 36 ]; then
		md_files=("${fname1-}" "${fname3-}")
	else
		md_files=("${fname1-}" "${fname2-}")
	fi
	if [ -z "${md_files[0]}" ] || [ -z "${md_files[1]}" ]; then
		auto_files=`{ [ -f md.out ] && printf '%s\n' md.out; ls -1v md-*.out 2>/dev/null; } | awk '!seen[$0]++' | tr '\n' ' '`
		if [ -n "$auto_files" ]; then
			echo " 检测到可能的 MD 输出文件：${auto_files}"
		fi
		echo ' 请按时间顺序输入需要合并的 MD 输出文件。'
		qe_read_field md_files_line " 请按时间顺序输入 MD 输出文件，直接回车使用：$auto_files" || return $?
		if [ -z "$md_files_line" ]; then
			md_files_line="$auto_files"
		fi
		read -r -a md_files <<< "$md_files_line"
	fi

	if [ "${#md_files[@]}" -eq 0 ]; then
		echo ' 未指定 MD 输出文件。'
		return 1
	fi

	qe_read_field md_output ' 请输入合并后的输出文件名，默认：merged.md.out' || return $?
	if [ -z "$md_output" ]; then
		md_output='merged.md.out'
	fi

	qbox_python -m qbox.io.md_merge "$md_output" "${md_files[@]}"
}

function qbox_md_to_xyz_menu (){
    local md_output="${fname1-}" xyz_output="${fname2-}" default_output

    if [ -z "$md_output" ] && [ -f "$xyz_output" ]; then
        md_output="$xyz_output"
        xyz_output=''
    fi
    if [ -z "$md_output" ]; then
        qe_read_field md_output ' 请输入 QE 分子动力学输出文件，例如 merged.md.out' || return $?
    fi
    [ -f "$md_output" ] || {
        echo " 错误：未找到 MD 输出文件 '$md_output'。"
        return 1
    }

    if [ -z "$xyz_output" ]; then
        if [[ "$md_output" == *.md.out ]]; then
            default_output="${md_output%.md.out}.md.xyz"
        else
            default_output="${md_output%.*}.xyz"
        fi
        qe_read_field xyz_output " 请输入输出 XYZ 文件名（默认：$default_output）。" "" optional || return $?
        [ -n "$xyz_output" ] || xyz_output="$default_output"
    fi

    qbox_postprocess_xyz "$md_output" "$xyz_output" || return $?
    echo " 已写出 xyz 轨迹文件：$xyz_output"
}
function qbox_nscf_menu (){
    local relax_input="${fname1-}" relax_output="${fname2-}" nscf_output="${fname3-}" default_output

    if [ -z "$relax_input" ]; then
        qe_read_field relax_input ' 请输入 (vc)relax 输入文件。' || return $?
    fi
    [ -f "$relax_input" ] || {
        echo " 错误：未找到输入文件 '$relax_input'。"
        return 1
    }

    if [ -z "$relax_output" ]; then
        qe_read_field relax_output ' 请输入对应的 (vc)relax 输出文件。' || return $?
    fi
    [ -f "$relax_output" ] || {
        echo " 错误：未找到输出文件 '$relax_output'。"
        return 1
    }

    if [ -z "$nscf_output" ]; then
        default_output="${relax_input%.in}.nscf.in"
        qe_read_field nscf_output " 请输入输出 NSCF 文件名（默认：$default_output）。" "" optional || return $?
        [ -n "$nscf_output" ] || nscf_output="$default_output"
    fi

    qbox_postprocess_nscf "$relax_input" "$relax_output" "$nscf_output" || return $?
    echo " 已写出 NSCF 输入文件：$nscf_output"
}
#--------------------------------- other functions ----------------------------------------
function qbox_constraints_menu (){
    local input_file="${fname1-}" atom_spec="${fname2-}" if_pos="${fname3-}" output_file default_output

    if [ -z "${QBOX_TASK_ID:-}" ] && { [ "${QE_INVOCATION_ARG1-}" = 31 ] || [ "${QE_INVOCATION_ARG2-}" = 31 ]; }; then
        # The dispatch layer already extracted the filename. Never interpret
        # a legacy action number as a request to move or freeze atom 31.
        atom_spec="${fname3-}"
        if_pos=''
    fi

    if [ -z "$input_file" ]; then
        qe_read_field input_file ' 请输入 QE 输入文件。' || return $?
    fi
    [ -f "$input_file" ] || {
        echo " 错误：未找到输入文件 '$input_file'."
        return 1
    }

    if [ -z "$atom_spec" ]; then
        qe_read_field atom_spec ' 请输入需要固定的原子编号，例如 1,5,9-12,14-18' || return $?
    fi
    if [ -z "$if_pos" ]; then
        qe_read_field if_pos ' 请输入 if_pos(i)，例如 0 0 0 表示同时固定 x、y、z 三个方向。' || return $?
    fi

    default_output="${input_file%.in}.fixed.in"
    qe_read_field output_file " 请输入输出 QE 输入文件名（默认：$default_output）。" "" optional || return $?
    [ -n "$output_file" ] || output_file="$default_output"

    qbox_postprocess_constraints "$input_file" "$atom_spec" "$if_pos" "$output_file" || return $?
    echo " 已写出带约束的 QE 输入文件：$output_file"
}
function structure_format_convert (){
	local mode="$1" context="${2:-manual}"
	local in_ext out_ext label infile outfile stage_dir staged_output status=1 backend

	if [ "$mode" == "cif2vasp" ]; then
		in_ext="cif"
		out_ext="vasp"
		label="cif 转 vasp"
	elif [ "$mode" == "vasp2cif" ]; then
		in_ext="vasp"
		out_ext="cif"
		label="vasp 转 cif"
	else
		echo
		echo " 错误：未知转换模式 '$mode'。"
		return 1
	fi

	infile="$fname1"
	if [ -z "$infile" ] || { [ -z "${QBOX_TASK_ID:-}" ] && { [ "$infile" == "37" ] || [ "$infile" == "38" ]; }; }; then
		echo
		qe_read_field infile " 请输入需要转换的 .${in_ext} 文件。" || return $?
	fi

	while [ -z "$infile" ]; do
		echo
		qe_read_field infile " 请输入需要转换的 .${in_ext} 文件。" || return $?
	done

	if [ ! -f "$infile" ]; then
		echo
		echo " 错误：未找到输入文件 '$infile'。"
		return 1
	fi

	case "$infile" in
		*.${in_ext}|*.${in_ext^^}) ;;
		*)
			echo
			echo " 警告：输入文件后缀不是 .${in_ext}，仍将尝试转换。"
			;;
	esac

	outfile="${infile%.*}.${out_ext}"
	if [ "$outfile" == "$infile" ]; then
		outfile="${infile}.${out_ext}"
	fi

	echo
	echo " 正在执行 ${label}："
	echo " 输入文件：$infile"
	echo " 输出文件：$outfile"

	if [ "$mode" = cif2vasp ]; then
		qbox_python -m qbox.io.cif_structure validate "$infile" || return 1
	fi
	qbox_postprocess_stage_dir "$outfile" convert stage_dir || return $?
	staged_output="$stage_dir/converted.$out_ext"
	for backend in pymatgen ase basic; do
		rm -f -- "$staged_output"
		if [ "$backend" = ase ]; then
			qbox_python -m qbox.io.convert_ase "$infile" "$staged_output"
		else
			qbox_python -m "qbox.io.convert_$backend" "$mode" "$infile" "$staged_output"
		fi
		status=$?
		if [ "$status" -eq 0 ] && [ -s "$staged_output" ]; then
			if [ "$context" = auto ] && { [ -e "$outfile" ] || [ -L "$outfile" ]; }; then
				if [ -f "$outfile" ] && cmp -s -- "$staged_output" "$outfile"; then
					echo " 已核对同名 CIF 与本次转换结果完全一致。"
					status=0
					break
				fi
				echo " 同名 CIF 与当前 VASP 结构的转换结果不一致，已保留原文件。请显式转换或另选结构前缀。" >&2
				status=1
				break
			fi
			qbox_postprocess_install_output "$staged_output" "$outfile"
			status=$?
			break
		fi
		status=1
	done
	qbox_postprocess_remove_stage "$stage_dir" || { [ "$status" -ne 0 ] || status=$?; }
	if [ "$status" -eq 0 ]; then
		echo " 转换完成：$outfile"
	else
		echo " 错误：转换失败，原有输出文件已保留。" >&2
	fi
	return "$status"
}

function qe_is_vasp_structure_file (){
	case "${1##*/}" in
		*.vasp|*.VASP) return 0 ;;
		*) return 1 ;;
	esac
}

function qe_auto_convert_vasp_to_cif (){
	local input_file output_file old_fname1 convert_status
	input_file="$1"
	QE_AUTO_CONVERTED_CIF="$input_file"

	qe_is_vasp_structure_file "$input_file" || return 0
	if [ ! -f "$input_file" ]; then
		echo " 错误：未找到 VASP 结构文件 '$input_file'。" >&2
		return 1
	fi

	output_file="${input_file%.*}.cif"
	echo " 检测到 VASP 结构文件，自动调用 38) vasp 转 cif。"
	old_fname1="$fname1"
	fname1="$input_file"
	if structure_format_convert "vasp2cif" auto; then
		convert_status=0
	else
		convert_status=1
	fi
	fname1="$old_fname1"

	if [ "$convert_status" -ne 0 ] || [ ! -s "$output_file" ]; then
		echo " 错误：无法将 '$input_file' 自动转换为 CIF，已停止后续功能。" >&2
		return 1
	fi

	QE_AUTO_CONVERTED_CIF="$output_file"
	echo " 后续功能将使用并保留：$QE_AUTO_CONVERTED_CIF"
	return 0
}
