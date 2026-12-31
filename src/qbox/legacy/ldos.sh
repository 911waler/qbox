#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function qe_embedded_plot_ldos (){
qbox_python -m qbox.postprocess.ldos_plot "$@"
}

function qe_find_ldos_plot_data_in_dir (){
	local base="$1/$2.pdos.ldos_boxes" choice
	if [ -s "$base.dat" ] && [ -s "$base" ]; then
		qe_numbered_menu choice '同一前缀有两份 LDOS 数据，请指定要重绘的文件。' ' 请输入数据文件编号。' \
			"$base.dat" "$base" '取消' >&2 || return $?
		case "$choice" in
			1) echo "$base.dat" ;;
			2) echo "$base" ;;
			*) return 125 ;;
		esac
	elif [ -s "$base.dat" ]; then
		echo "$base.dat"
	elif [ -s "$base" ]; then
		echo "$base"
	else
		echo " 错误：未找到 ${base}(.dat) 数据文件。" >&2
		return 1
	fi
}

function qe_projection_pick_reference (){
	local kind="$1" data="$2" rows path label choice
	local -a paths=() labels=()
	rows="$(qbox_python -m qbox.io.projection_provenance "$kind" references "$data" "${@:3}" "${fermi_from_args[@]}")" || return 1
	[ "$rows" != verified ] || return 0
	while IFS=$'\t' read -r path label; do
		paths+=("$path")
		labels+=("确认与 $path 配套（$label）")
	done <<< "$rows"
	qe_numbered_menu choice "无法确认 $data 的计算来源。请核实后选择配套日志，或返回选择不平移。" \
		' 请输入日志编号。' '取消' "${labels[@]}" || return $?
	[[ "$choice" =~ ^[0-9]+$ ]] && (( choice > 1 )) || return 125
	fermi_from_args=("${paths[choice-2]}")
}

function redraw_qe_ldos_plot (){
	local plot_scope ldos_dir calc_prefix ldos_file ldos_zero_reference output_prefix plot_status
	local plot_command
	local -a fermi_from_args

	echo
	echo ' 该功能只重绘已有 LDOS 图，不重新运行 scf/projwfc。'
	plot_scope=`qe_prompt_plot_data_scope "LDOS 图"` || return $?
	if [ "$plot_scope" == "calcdir" ]; then
		ldos_dir="LDOS"
		fermi_from_args=(nscf.out scf.out)
	else
		ldos_dir="."
		fermi_from_args=(nscf.out scf.out ../nscf.out ../scf.out ../../nscf.out ../../scf.out)
	fi

	if [ ! -d "$ldos_dir" ]; then
		echo
		echo " 错误：未找到 LDOS 绘图数据目录：$ldos_dir"
		return 1
	fi

	calc_prefix=`qe_prompt_calc_prefix` || return $?
	ldos_file="$(qe_find_ldos_plot_data_in_dir "$ldos_dir" "$calc_prefix")" || return $?

	ldos_zero_reference=`qe_prompt_energy_reference "LDOS 图"` || return $?
	if [ "$ldos_zero_reference" = none ]; then
		fermi_from_args=()
	else
		qe_projection_pick_reference ldos "$ldos_file" || return $?
	fi
	output_prefix="${ldos_file%.*}_${ldos_zero_reference}"
	plot_command="qe_embedded_plot_ldos ${ldos_file} --output-prefix ${output_prefix} --zero-reference ${ldos_zero_reference} --fermi-from ${fermi_from_args[*]}"

	echo
	echo " 绘制 LDOS 图：${plot_command}"
	if qe_embedded_plot_ldos "$ldos_file" --output-prefix "$output_prefix" --zero-reference "$ldos_zero_reference" --fermi-from "${fermi_from_args[@]}"; then
		if [ -f "${output_prefix}.png" ] && [ -f "${output_prefix}.pdf" ]; then
			plot_status="success"
		else
			plot_status="failed"
		fi
	else
		plot_status="failed"
	fi

	echo
	echo '=============================== 使用的计算命令 ==============================='
	echo " 1) ${plot_command}"
	echo '================================================================================'
	echo
	echo '=============================== 绘图总结报告 ================================='
	qe_print_status_line 'plot-ldos 是否绘图成功' "$plot_status"
	echo '================================================================================'
	[ "$plot_status" != "failed" ]
}

function qe_ldos_output_success (){
	local calc_prefix="$1" base="LDOS/$1.pdos.ldos_boxes"
	[ -s LDOS/ldos.out ] || return 1
	qe_output_success LDOS/ldos.out || return 1
	if [ "${2:-}" = fresh ]; then
		[ -s "$base" ] && [ ! -e "$base.dat" ]
		return $?
	fi
	[ -s "$base.dat" ] && [ ! -e "$base" ] || return 1
	qbox_python -m qbox.io.ldos_provenance check "$calc_prefix"
}

function qe_ldos_plot_success (){
	local calc_prefix="$1"
	local zero_reference="$2"
	[ -s "LDOS/${calc_prefix}.pdos.ldos_boxes_${zero_reference}.png" ] && [ -s "LDOS/${calc_prefix}.pdos.ldos_boxes_${zero_reference}.pdf" ]
}

function qe_clean_ldos_generated_outputs (){
	local backup file base="LDOS/$1.pdos.ldos_boxes"
	for file in LDOS/ldos.out "LDOS/$1.proj" "$base" "$base.dat" "LDOS/.$1.pdos.ldos_boxes.dat.qbox.json" \
		"${base}_"*.png "${base}_"*.pdf "LDOS/$1.pdos.box#"[0-9]*.xsf; do
		[ -f "$file" ] || continue
		if [[ "$file" = *.xsf && ! "$file" =~ \.box#[0-9]+\.xsf$ ]]; then continue; fi
		[ -n "${backup:-}" ] || backup="$(mktemp -d "LDOS/previous-$(date +%Y%m%d-%H%M%S).XXXXXXXX")" || return 1
		mv -- "$file" "$backup/" || return 1
	done
}

function qe_finalize_ldos_boxes_dat (){
	local file="LDOS/$1.pdos.ldos_boxes"
	[ -s "$file" ] && [ ! -e "$file.dat" ] || return 1
	mv -- "$file" "$file.dat" || return 1
	qbox_python -m qbox.io.ldos_provenance finish "$1" "$2"
}

function qe_ask_recalculate_ldos_completed (){
	local calc_prefix has_completed
	calc_prefix="$1"
	has_completed=0
	if qe_output_success_for_prefix scf.out "$calc_prefix" || qe_output_success_for_prefix nscf.out "$calc_prefix"; then
		has_completed=1
	fi

	qe_prompt_recalculate_completed "$has_completed" \
		' 检测到当前目录已有部分 LDOS 流程结果。是否重新计算已完成步骤？'
}

function run_qe_ldos_calculation (){
	local calc_prefix pw_threads nscf_threads projwfc_threads
	local scf_input nscf_input ldos_input ldos_file
	local scf_status nscf_status ldos_status rename_status plot_status
	local scf_command nscf_command ldos_command rename_command plot_command
	local recalc_completed stage_rc all_ldos_steps_done projection_changed projection_created
	local recommended_scf_threads recommended_nscf_threads recommended_projwfc_threads atom_count
	local ldos_zero_reference output_prefix ldos_token

	echo
	calc_prefix=`qe_prompt_calc_prefix` || return $?

	if ! recalc_completed=`qe_ask_recalculate_ldos_completed "$calc_prefix"`; then
		return 1
	fi
	all_ldos_steps_done=0
	# Validating the LDOS record also verifies its NSCF checkpoint and parent SCF.
	if [ "$recalc_completed" == "no" ] && qe_ldos_output_success "$calc_prefix" &&
		qbox_python -m qbox.io.projection_inputs check LDOS/ldos.in "$calc_prefix.nscf.in" ldos; then
		all_ldos_steps_done=1
	fi
	if [ "$all_ldos_steps_done" != "1" ]; then
		qe_ensure_runtime_for mpirun pw.x projwfc.x || {
			echo ' 错误：QE 运行环境未通过检查，已停止 LDOS 计算。'
			return 1
		}
		local mpi_resources
		mpi_resources="$(qe_mpi_resource_context)"
		recommended_scf_threads=`qe_recommend_pw_threads "$calc_prefix" "scf"`
		recommended_nscf_threads=`qe_recommend_pw_threads "$calc_prefix" "nscf"`
		recommended_projwfc_threads=`qe_recommend_projwfc_threads "$calc_prefix"`
		atom_count=`qe_estimate_atom_count "$calc_prefix"`

		if [ -n "$atom_count" ]; then
			pw_threads=`qe_prompt_positive_int_default " SCF pw.x MPI 进程数 N1 [原子数 ${atom_count}，回车 ${recommended_scf_threads}]：" "$recommended_scf_threads" "$mpi_resources"` || return $?
			nscf_threads=`qe_prompt_positive_int_default " NSCF pw.x MPI 进程数 N2 [原子数 ${atom_count}，回车 ${recommended_nscf_threads}]：" "$recommended_nscf_threads" "$mpi_resources"` || return $?
			projwfc_threads=`qe_prompt_positive_int_default " projwfc.x MPI 进程数 N3 [原子数 ${atom_count}，回车 ${recommended_projwfc_threads}]：" "$recommended_projwfc_threads" "$mpi_resources"` || return $?
		else
			pw_threads=`qe_prompt_positive_int_default " SCF pw.x MPI 进程数 N1 [回车 ${recommended_scf_threads}]：" "$recommended_scf_threads" "$mpi_resources"` || return $?
			nscf_threads=`qe_prompt_positive_int_default " NSCF pw.x MPI 进程数 N2 [回车 ${recommended_nscf_threads}]：" "$recommended_nscf_threads" "$mpi_resources"` || return $?
			projwfc_threads=`qe_prompt_positive_int_default " projwfc.x MPI 进程数 N3 [回车 ${recommended_projwfc_threads}]：" "$recommended_projwfc_threads" "$mpi_resources"` || return $?
		fi
	fi
	ldos_zero_reference=`qe_prompt_energy_reference "LDOS 图"` || return $?

	mkdir -p LDOS || return 1
	scf_input="${calc_prefix}.scf.in"
	nscf_input="${calc_prefix}.nscf.in"
	ldos_input="LDOS/ldos.in"

	if [ ! -f "$scf_input" ]; then
		qe_print_input_generation_header "$scf_input" "pw.x / SCF（LDOS）"
		echo " 缺少 ${scf_input}，转入 pw.x SCF 输入文件生成流程。"
		qe_generate_pwin_for_task "$calc_prefix" "energy" "$scf_input" || {
			echo
			echo ' 错误：SCF 输入文件生成失败，已停止 LDOS 计算。'
			return 1
		}
	fi

	if [ ! -f "$nscf_input" ]; then
		qe_print_input_generation_header "$nscf_input" "pw.x / NSCF（LDOS）"
		echo " 缺少 ${nscf_input}，转入 pw.x NSCF 输入文件生成流程。"
		qe_generate_pwin_for_task "$calc_prefix" "nscf" "$nscf_input" || {
			echo
			echo ' 错误：NSCF 输入文件生成失败，已停止 LDOS 计算。'
			return 1
		}
	fi

	if [ ! -f "$scf_input" ] || [ ! -f "$nscf_input" ]; then
		echo
		echo ' 错误：仍缺少必要输入文件，已停止 LDOS 计算。'
		echo " scf 输入：$scf_input"
		echo " nscf 输入：$nscf_input"
		return 1
	fi

	qbox_python -m qbox.io.execution pair "$scf_input" "$nscf_input" nscf || return 1

	if [ "$all_ldos_steps_done" == "1" ]; then
		scf_command="跳过：scf.out 和对应保存文件已核实"
		nscf_command="跳过：nscf.out 和对应保存文件已核实"
		ldos_command="跳过：已有成功的 LDOS 输出"
	else
		scf_command="mpirun -np ${pw_threads} pw.x -in ${scf_input} 2>&1 | tee scf.out"
		nscf_command="mpirun -np ${nscf_threads} pw.x -in ${nscf_input} 2>&1 | tee nscf.out"
		ldos_command="cd LDOS && mpirun -np ${projwfc_threads} projwfc.x -in ldos.in 2>&1 | tee ldos.out"
	fi
	ldos_file="LDOS/$calc_prefix.pdos.ldos_boxes.dat"
	rename_command="mv ${ldos_file%.dat} $ldos_file"

	echo
	if [ "$all_ldos_steps_done" = 1 ] || { [ "$recalc_completed" == "no" ] && qe_output_success_for_prefix scf.out "$calc_prefix"; }; then
		echo " 跳过 SCF 计算：已有成功的 scf.out。"
		scf_status="skipped"
	else
		echo " 开始 SCF 计算：${scf_command}"
		qe_run_pw_stage scf_status . scf.out "$pw_threads" "$scf_input" "$calc_prefix" scf
		stage_rc=$?
		case "$stage_rc" in 0|1) ;; *) return "$stage_rc" ;; esac
	fi

	echo
	if [ "$all_ldos_steps_done" = 1 ] || { [ "$scf_status" == "skipped" ] && qe_output_success_for_prefix nscf.out "$calc_prefix"; }; then
		echo " 跳过 NSCF 计算：已有成功的 nscf.out。"
		nscf_status="skipped"
	elif [ "$scf_status" == "failed" ]; then
		echo " 跳过 NSCF 计算：SCF 失败。"
		nscf_status="failed"
	else
		echo " 开始 NSCF 计算：${nscf_command}"
		qe_run_pw_stage nscf_status . nscf.out "$nscf_threads" "$nscf_input" "$calc_prefix" nscf
		stage_rc=$?
		case "$stage_rc" in 0|1) ;; *) return "$stage_rc" ;; esac
	fi

	if [ "$all_ldos_steps_done" != "1" ] && [ "$nscf_status" != "failed" ]; then
		qe_review_old_projection_input projection_created "$ldos_input" "$nscf_input" ldos interactive || return 1
		if (( projection_created )); then
			qe_print_input_generation_header "$ldos_input" "projwfc.x / LDOS"
			fname1="$nscf_input" prefix="$calc_prefix" qe_generate_ldos_input || {
				[ "$?" != 125 ] || return 125
				echo
				echo ' 错误：LDOS 输入文件生成失败，已停止 LDOS 计算。'
				return 1
			}
		else
			qe_refresh_calculation_input projection_changed "$ldos_input" qe_render_projection_input "$nscf_input" ldos || return 1
			qe_atomic_rewrite LDOS/info_ldos qe_render_ldos_info nscf.out || return 1
		fi
	fi

	echo
	if [ "$all_ldos_steps_done" = 1 ]; then
		qe_ldos_output_success "$calc_prefix" || {
			echo ' 设置期间 LDOS 或上游结果已改变，请重新选择计算。' >&2
			return 1
		}
		echo " 跳过 projwfc.x LDOS 计算：已有成功的 LDOS 输出。"
		ldos_status="skipped"
	elif [ "$nscf_status" == "failed" ]; then
		echo " 跳过 projwfc.x LDOS 计算：NSCF 失败。"
		ldos_status="failed"
	else
		ldos_token="$(qbox_python -m qbox.io.ldos_provenance begin "$calc_prefix")" || return 1
		qe_clean_ldos_generated_outputs "$calc_prefix" || return 1
		echo " 开始 projwfc.x LDOS 计算：${ldos_command}"
		qe_run_stage ldos_status LDOS ldos.out qe_ldos_output_success "$calc_prefix" fresh -- \
			mpirun -np "$projwfc_threads" projwfc.x -in ldos.in
		stage_rc=$?
		case "$stage_rc" in 0|1) ;; *) return "$stage_rc" ;; esac
	fi

	echo
	if [ "$ldos_status" == "failed" ]; then
		echo " 跳过 LDOS 数据重命名：projwfc.x LDOS 失败。"
		rename_status="failed"
	elif [ "$ldos_status" == skipped ]; then
		rename_command="跳过：已有匹配的 $ldos_file"
		rename_status="skipped"
	else
		echo " 整理 LDOS box 数据：${rename_command}"
		if qe_finalize_ldos_boxes_dat "$calc_prefix" "$ldos_token"; then
			rename_status="success"
		else
			rename_status="failed"
		fi
	fi

	output_prefix="${ldos_file%.dat}_${ldos_zero_reference}"
	plot_command="qe_embedded_plot_ldos ${ldos_file} --output-prefix ${output_prefix} --zero-reference ${ldos_zero_reference} --fermi-from nscf.out scf.out"

	echo
	if [ "$rename_status" == "failed" ]; then
		echo " 跳过 plot-ldos：LDOS box 数据整理失败。"
		plot_status="failed"
	else
		echo " 绘制 LDOS 图：${plot_command}"
		if qe_embedded_plot_ldos "$ldos_file" --output-prefix "$output_prefix" --zero-reference "$ldos_zero_reference" --fermi-from nscf.out scf.out; then
			if qe_ldos_plot_success "$calc_prefix" "$ldos_zero_reference"; then plot_status="success"; else plot_status="failed"; fi
		else
			plot_status="failed"
		fi
	fi

	echo
	echo '=============================== 使用的计算命令 ==============================='
	echo " 1) ${scf_command}"
	echo " 2) ${nscf_command}"
	echo " 3) ${ldos_command}"
	echo " 4) ${rename_command}"
	echo " 5) ${plot_command}"
	echo '================================================================================'
	echo
	echo '=============================== 计算总结报告 ================================='
	qe_print_status_line 'scf 是否计算成功' "$scf_status"
	qe_print_status_line 'nscf 是否计算成功' "$nscf_status"
	qe_print_status_line 'projwfc/ldos 是否计算成功' "$ldos_status"
	qe_print_status_line 'ldos boxes 是否整理成功' "$rename_status"
	qe_print_status_line 'plot-ldos 是否绘图成功' "$plot_status"
	echo '================================================================================'
	if [ "$scf_status" == "failed" ] || [ "$nscf_status" == "failed" ] || [ "$ldos_status" == "failed" ] || [ "$rename_status" == "failed" ] || [ "$plot_status" == "failed" ]; then
		return 1
	fi
	return 0
}

# Optical-property formulas used by the epsilon plotting helper.
#
# Literature basis: Journal of Physics D: Applied Physics 54, 405303 (2021),
# equations (3)-(6), and 55, 375303 (2022), equations (3)-(4), define the
# refractive index, extinction coefficient, energy-loss function and absorption.
#
# Both papers use the dielectric function epsilon(E)=epsilon1(E)+i*epsilon2(E).
# With the complex refractive index N(E)=n(E)+i*kappa(E)=sqrt(epsilon(E)):
#   n(E)     = sqrt((sqrt(epsilon1^2+epsilon2^2)+epsilon1)/2)
#              refractive index; phase velocity reduction in the material.
#   kappa(E) = sqrt((sqrt(epsilon1^2+epsilon2^2)-epsilon1)/2)
#              extinction coefficient; attenuation part of the complex index.
#   alpha(E) = 2*E*kappa(E)/(hbar*c)
#            = sqrt(2)*E/(hbar*c)*sqrt(sqrt(epsilon1^2+epsilon2^2)-epsilon1)
#              absorption coefficient; exponential intensity attenuation.
#
# Code-unit convention:
#   QE epsilon.x outputs photon energy E in eV. The code converts E to angular
#   frequency as omega=E*e/hbar, so alpha=2*omega*kappa/c is identical to the
#   paper formula alpha=2*E*kappa/(hbar*c). The output alpha is converted from
#   m^-1 to cm^-1 by dividing by 100.
#
# Extra post-processing quantities:
#   A(E) = 1-exp(-alpha(E)*d)
#          single-pass absorptance for thickness d, neglecting interface
#          reflection and multiple internal reflections.
#   R(E) = ((n-1)^2+kappa^2)/((n+1)^2+kappa^2)
#          normal-incidence reflectance from air/vacuum.
#
# Formula check:
# The n and kappa equations follow exactly from equating
# (n+i*kappa)^2 = epsilon1+i*epsilon2. The alpha equation follows from
# I(z)=I0*exp(-alpha*z). The reflectance equation is the normal-incidence
# Fresnel expression for a complex refractive index. A(E) is correct only for
# the simple single-pass estimate above, so the plotting function asks for d.
