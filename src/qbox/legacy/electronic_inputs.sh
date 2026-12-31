#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function qe_generate_pwin_for_task (){
	local calc_prefix task required_file structure_file old_fname1 old_prefix old_noninteractive old_preset old_return_to_exec
	local temporary_cif_alias structure_abs structure_label
	calc_prefix="$1"
	task="$2"
	required_file="$3"
	structure_file="$4"

	if [ -z "$structure_file" ]; then
		structure_file=`qe_find_structure_for_prefix "$calc_prefix"`
	fi
	if [ -n "$structure_file" ]; then
		if [ "$QE_GENERATE_PWIN_COMPACT" != "1" ]; then
			structure_label=`basename "$structure_file"`
			echo
			echo " 将使用结构文件 '$structure_label' 生成 ${required_file}。"
			if qe_use_terminal_menu; then
				qe_read_field user_structure_file "生成 ${required_file} 的结构文件" "$structure_file" || return $?
			else
				echo ' 如需改用其他结构文件，请输入文件名；直接回车使用上述文件。'
				read user_structure_file || return 1
			fi
			if [ -n "$user_structure_file" ]; then
				structure_file="$user_structure_file"
			fi
		fi
	fi

	if [ -z "$structure_file" ]; then
		echo
		echo " 未找到可自动识别的结构文件 ${calc_prefix}.cif/.gjf/.xyz/.vasp/.pdb。"
		qe_read_field structure_file " 请输入用于生成 ${required_file} 的结构文件。" || return $?
	fi

	while [ -z "$structure_file" ] || [ ! -f "$structure_file" ]; do
		qe_read_field structure_file " 错误：未找到结构文件 '$structure_file'。请重新输入。" || return $?
	done

	qe_auto_convert_vasp_to_cif "$structure_file" || return 1
	structure_file="$QE_AUTO_CONVERTED_CIF"

	old_fname1="$fname1"
	old_prefix="$prefix"
	old_noninteractive="$NONINTERACTIVE_PWIN"
	old_preset="$PRESET_RTASK"
	old_return_to_exec="$RETURN_TO_EXEC_CALC"

	fname1="$structure_file"
	prefix="$calc_prefix"
	temporary_cif_alias=""
	if [ "$task" == "bands" ] && [ ! -f "${calc_prefix}.cif" ]; then
		if [[ "$structure_file" == *.cif ]]; then
			structure_abs=`readlink -f "$structure_file" 2>/dev/null`
			if [ -n "$structure_abs" ]; then
				ln -s "$structure_abs" "${calc_prefix}.cif"
				temporary_cif_alias="${calc_prefix}.cif"
			fi
		fi
	fi
	PRESET_RTASK="$task"
	RETURN_TO_EXEC_CALC=1
	if [ "$QE_GENERATE_PWIN_COMPACT" == "1" ]; then
		NONINTERACTIVE_PWIN=1
	else
		unset NONINTERACTIVE_PWIN
		echo
		echo " 已进入 ${required_file} 生成菜单。请按需调整参数，选择 0 生成后将继续执行计算。"
	fi
	pwin
	local gen_status=$?

	fname1="$old_fname1"
	prefix="$old_prefix"
	NONINTERACTIVE_PWIN="$old_noninteractive"
	PRESET_RTASK="$old_preset"
	RETURN_TO_EXEC_CALC="$old_return_to_exec"
	if [ -n "$temporary_cif_alias" ]; then
		rm -f "$temporary_cif_alias"
	fi

	return $gen_status
}

function qe_render_bandsx_for_band_dir (){
	local infile="$1"
	awk '
	  BEGIN{filband_done=0}
	  /^[[:space:]]*filband[[:space:]]*=/ {
	    print "   filband         = '\''BAND/bands.dat'\''"
	    filband_done=1
	    next
	  }
	  /^[[:space:]]*\// {
	    if (filband_done==0) {
	      print "   filband         = '\''BAND/bands.dat'\''"
	      filband_done=1
	    }
	    print
	    next
	  }
	  {print}
	' "$infile"
}

function qe_prepare_bandsx_input_for_band_dir (){
	local infile="$1"
	[ -f "$infile" ] || return 1
	qe_atomic_rewrite "$infile" qe_render_bandsx_for_band_dir
}

function qe_render_pdos_for_pdos_dir (){
	local infile="$1"
	awk '
	  BEGIN{filpdos_done=0}
	  /^[[:space:]]*filpdos[[:space:]]*=/ {
	    print "   filpdos         = '\''PDOS/pdos.dat'\''"
	    filpdos_done=1
	    next
	  }
	  /^[[:space:]]*\// {
	    if (filpdos_done==0) {
	      print "   filpdos         = '\''PDOS/pdos.dat'\''"
	      filpdos_done=1
	    }
	    print
	    next
	  }
	  {print}
	' "$infile"
}

function qe_prepare_pdos_input_for_pdos_dir (){
	local infile="$1"
	[ -f "$infile" ] || return 1
	qe_atomic_rewrite "$infile" qe_render_pdos_for_pdos_dir
}

function qe_prompt_band_precision_mode (){
	local mode
	echo >&2
	qe_menu_read mode '请选择能带计算输入文件生成精度：' '' '' \
		'  1) 普通计算：延续当前默认设置' \
		'  2) 高精度计算：采用有效质量计算使用的默认精度设置' >&2 || return $?
	while [ "$mode" != "1" ] && [ "$mode" != "2" ]; do
		echo ' 请输入 1 或 2。' >&2
		read -r mode || return 1
	done
	if [ "$mode" == "2" ]; then
		echo "high"
	else
		echo "normal"
	fi
}

function qe_generate_band_scf_input_by_precision (){
	local calc_prefix="$1"
	local precision="$2"
	if [ "$precision" == "high" ]; then
		PWIN_DEFAULT_PSEUDOLIB=PD04 \
		PWIN_DEFAULT_SCF_CONV_THR=1.D-10 \
		PWIN_DEFAULT_KMESH_SCALE=1.2 \
		PWIN_DEFAULT_ODD_ELECTRON_DEGAUSS=0.002 \
		qe_generate_pwin_for_task "$calc_prefix" "energy" "${calc_prefix}.scf.in"
	else
		qe_generate_pwin_for_task "$calc_prefix" "energy" "${calc_prefix}.scf.in"
	fi
}

function qe_generate_band_pw_input_by_precision (){
	local calc_prefix="$1"
	local precision="$2"
	if [ "$precision" == "high" ]; then
		PWIN_DEFAULT_PSEUDOLIB=PD04 \
		PWIN_DEFAULT_BAND_KPATH_MODE=spacing \
		PWIN_DEFAULT_BAND_KPATH_SPACING=0.01 \
		PWIN_DEFAULT_BANDS_NBND_FACTOR=1.2 \
		PWIN_DEFAULT_DIAGO_FULL_ACC=true \
		PWIN_DEFAULT_DIAGO_THR_INIT=1.D-8 \
		PWIN_DEFAULT_DIAGONALIZATION=david \
		PWIN_DEFAULT_DIAGO_DAVID_NDIM=2 \
		PWIN_DEFAULT_ODD_ELECTRON_DEGAUSS=0.002 \
		qe_generate_pwin_for_task "$calc_prefix" "bands" "${calc_prefix}.bands.in"
	else
		qe_generate_pwin_for_task "$calc_prefix" "bands" "${calc_prefix}.bands.in"
	fi
}

function qe_render_post_input (){
	qbox_python -m qbox.io.execution post "$1" "$2" "$3"
}

function qe_pdos_input_matches_prefix (){
	[ -f "$1" ] && qbox_python -m qbox.io.execution prefix "$1" "$2"
}

function qe_backup_input (){
	local backup
	[ -f "$1" ] || return 0
	backup="$(mktemp -- "$1.previous.XXXXXXXX")" || return 1
	mv -- "$1" "$backup" || return 1
	echo " 已保留旧输入：$backup"
}

function qe_ensure_band_inputs (){
	local calc_prefix status generated_band_input generated_bandsx_input band_precision_mode need_pwin_generation
	calc_prefix="$1"
	status=0
	generated_band_input=0
	generated_bandsx_input=0
	band_precision_mode="normal"
	need_pwin_generation=0

	mkdir -p BAND

	if [ ! -f "${calc_prefix}.scf.in" ] || { [ ! -f "BAND/${calc_prefix}.bands.in" ] && [ ! -f "BAND/${calc_prefix}.band.in" ]; }; then
		need_pwin_generation=1
	fi
	if [ "$need_pwin_generation" == "1" ]; then
		band_precision_mode=`qe_prompt_band_precision_mode` || return $?
		if [ "$band_precision_mode" == "high" ]; then
			echo " 已选择：高精度能带计算输入生成。"
		else
			echo " 已选择：普通能带计算输入生成。"
		fi
	fi

	if [ ! -f "${calc_prefix}.scf.in" ]; then
		qe_print_input_generation_header "${calc_prefix}.scf.in" "pw.x / SCF（能带）"
		echo " 缺少 ${calc_prefix}.scf.in，转入 pw.x 输入文件生成流程。"
		qe_generate_band_scf_input_by_precision "$calc_prefix" "$band_precision_mode" || status=1
	fi

	if [ ! -f "BAND/${calc_prefix}.bands.in" ] && [ ! -f "BAND/${calc_prefix}.band.in" ]; then
		qe_print_input_generation_header "BAND/${calc_prefix}.bands.in" "pw.x / bands"
		echo " 缺少 BAND/${calc_prefix}.bands.in，转入 pw.x bands 输入文件生成流程。"
		qe_generate_band_pw_input_by_precision "$calc_prefix" "$band_precision_mode" && generated_band_input=1 || status=1
	fi

	if [ ! -f "BAND/${calc_prefix}.bands.in" ] && [ -f "${calc_prefix}.bands.in" ]; then
		if [ "$generated_band_input" == "1" ]; then
			mv "${calc_prefix}.bands.in" "BAND/${calc_prefix}.bands.in"
		else
			cp "${calc_prefix}.bands.in" "BAND/${calc_prefix}.bands.in"
		fi
	fi

	if [ ! -f "BAND/${calc_prefix}.band.in" ] && [ -f "${calc_prefix}.band.in" ]; then
		if [ "$generated_band_input" == "1" ]; then
			mv "${calc_prefix}.band.in" "BAND/${calc_prefix}.band.in"
		else
			cp "${calc_prefix}.band.in" "BAND/${calc_prefix}.band.in"
		fi
	fi

	if [ ! -f "BAND/bands.in" ]; then
		qe_print_input_generation_header "BAND/bands.in" "bands.x / 能带后处理"
		echo " 缺少 BAND/bands.in，转入 bands.x 输入文件生成流程。"
		echo " 将使用前缀 '${calc_prefix}' 生成 bands.x 输入文件。直接回车继续，输入 q 取消。"
		if qe_use_terminal_menu; then
			qe_terminal_pick bandsx_confirm "为 $calc_prefix 生成 bands.x 输入文件" 2 1 \
				'1) 继续' '2) 取消' || return $?
			[ "$bandsx_confirm" != 2 ] || bandsx_confirm=q
		else
			read -r bandsx_confirm || return 1
		fi
		if [ "$bandsx_confirm" == "q" ]; then
			status=1
		else
		local old_prefix="$prefix"
		prefix="$calc_prefix"
		bandin && generated_bandsx_input=1 || status=1
		prefix="$old_prefix"
		fi
	fi

	if [ ! -f "BAND/bands.in" ] && [ -f "bands.in" ]; then
		if [ "$generated_bandsx_input" == "1" ]; then
			mv bands.in BAND/bands.in
		else
			cp bands.in BAND/bands.in
		fi
	fi

	if [ -f "BAND/bands.in" ]; then
		qe_atomic_rewrite "BAND/bands.in" qe_render_post_input "$calc_prefix.scf.in" bands || return 1
	fi

	return $status
}

function qe_output_success (){
	local outfile="$1"
	[ -s "$outfile" ] || return 1
	# An earlier job can have finished successfully before a new job was
	# appended to the same log. Only the last job can supply current data.
	awk '
		/^[[:space:]]*Program[[:space:]]+[[:alnum:]_.-]+[[:space:]]+v[.0-9]/ ||
		/^[[:space:]]*Program[[:space:]]+(PWSCF|PROJWFC|BANDS|EPSILON)([[:space:]]|$)/ {
			done=0; bad=0; failed=0
		}
		/iteration +#/ {bad=0}
		{line=tolower($0)}
		line ~ /eigenvalues not converged/ {bad=1}
		line ~ /error in routine|convergence not achieved/ {failed=1}
		/JOB DONE/ {done=1}
		END {exit !(done && !failed && !bad)}
	' "$outfile"
}

function qe_output_success_for_prefix (){
	local outfile="$1"
	local calc_prefix="$2"
	qe_output_success "$outfile" || return 1
	local input="${calc_prefix}.${outfile%.out}.in"
	[ "$outfile" != nscf.out ] || [ ! scf.out -nt "$outfile" ] || return 1
	[ ! "$input" -nt "$outfile" ] || return 1
	qbox_python -m qbox.io.execution saved "$input" "$outfile" "$calc_prefix"
}

function qe_band_pw_output_success (){
	local calc_prefix="$1"
	local band_input=""
	[ -s BAND/band.out ] || return 1
	qe_output_success BAND/band.out || return 1
	if [ -f "BAND/${calc_prefix}.bands.in" ]; then
		band_input="BAND/${calc_prefix}.bands.in"
	elif [ -f "BAND/${calc_prefix}.band.in" ]; then
		band_input="BAND/${calc_prefix}.band.in"
	fi
	[ ! scf.out -nt BAND/band.out ] && [ ! "$band_input" -nt BAND/band.out ] || return 1
	[ -n "$band_input" ] && qe_pdos_input_matches_prefix "$band_input" "$calc_prefix" || return 1
	qbox_python -m qbox.io.execution saved "$band_input" BAND/band.out "$calc_prefix"
}

function qe_bandsx_output_success (){
	[ -s BAND/bands.out ] || return 1
	qe_output_success BAND/bands.out || return 1
	[ -s BAND/bands.dat.gnu ] && [ ! BAND/band.out -nt BAND/bands.out ] &&
		[ ! BAND/bands.in -nt BAND/bands.out ] && [ ! BAND/band.out -nt BAND/bands.dat.gnu ]
}

function qe_pdos_output_success (){
	local calc_prefix="$1"
	[ -s PDOS/pdos.out ] || return 1
	qe_output_success PDOS/pdos.out || return 1
	[ ! nscf.out -nt PDOS/pdos.out ] && [ ! PDOS/pdos.in -nt PDOS/pdos.out ] || return 1
	if [ -n "$calc_prefix" ] && [ -f PDOS/pdos.in ]; then
		qe_pdos_input_matches_prefix PDOS/pdos.in "$calc_prefix" || return 1
	fi
	if compgen -G "PDOS/*.pdos_atm#*" >/dev/null; then
		qbox_python -m qbox.io.pdos_sums raw PDOS
	else
		qe_pdos_clean_success
	fi
}

function qe_pdos_clean_success (){
	# Fresh projection files in PDOS/ have not been moved into ATOM_PDOS yet.
	if compgen -G "PDOS/*.pdos_atm#*" >/dev/null; then return 1; fi
	[ -d PDOS/ATOM_PDOS ] && qbox_python -m qbox.io.pdos_sums raw PDOS/ATOM_PDOS
}

function qe_pdos_sum_success (){
	[ -d PDOS/ATOM_PDOS ] && qbox_python -m qbox.io.pdos_sums check PDOS/ATOM_PDOS
}

function qe_pdos_sum_success_in_dir (){
	local pdos_dir="$1"
	[ -d "$pdos_dir" ] && { compgen -G "${pdos_dir}/*_tot.dat" >/dev/null || compgen -G "${pdos_dir}/*_s.dat" >/dev/null || compgen -G "${pdos_dir}/*_p.dat" >/dev/null || compgen -G "${pdos_dir}/*_d.dat" >/dev/null; }
}

function qe_pdos_plot_success (){
	local plot_prefix="$1" file image kind
	for kind in element_dos orbital_dos combined_pdos; do
		image="PDOS/ATOM_PDOS/${plot_prefix}_${kind}.png"
		[ -s "$image" ] || return 1
		for file in scf.out nscf.out PDOS/pdos.out PDOS/ATOM_PDOS/*_tot.dat PDOS/ATOM_PDOS/*_[spdfghi].dat; do
			[ ! "$file" -nt "$image" ] || return 1
		done
	done
}

function qe_pdos_plot_success_in_dir (){
	local pdos_dir="$1"
	local calc_prefix="$2"
	[ -s "${pdos_dir}/${calc_prefix}_combined_pdos.png" ]
}

function qe_clean_pdos_generated_outputs (){
	local backup file
	[ -f PDOS/pdos.out ] || [ -d PDOS/ATOM_PDOS ] || compgen -G "PDOS/*.pdos_*" >/dev/null || return 0
	backup="$(mktemp -d "PDOS/previous-$(date +%Y%m%d-%H%M%S).XXXXXXXX")" || return 1
	for file in PDOS/pdos.out PDOS/*.pdos_*; do
		[ ! -f "$file" ] || mv -- "$file" "$backup/" || return 1
	done
	if [ -d PDOS/ATOM_PDOS ]; then
		mkdir -p "$backup/ATOM_PDOS" || return 1
		for file in PDOS/ATOM_PDOS/pdos.dat.pdos_* PDOS/ATOM_PDOS/*.pdos_* PDOS/ATOM_PDOS/*_tot.dat PDOS/ATOM_PDOS/*_s.dat PDOS/ATOM_PDOS/*_p.dat PDOS/ATOM_PDOS/*_d.dat PDOS/ATOM_PDOS/*_f.dat PDOS/ATOM_PDOS/*_g.dat PDOS/ATOM_PDOS/*_element_dos.png PDOS/ATOM_PDOS/*_orbital_dos.png PDOS/ATOM_PDOS/*_combined_pdos.png; do
			[ ! -f "$file" ] || mv -- "$file" "$backup/ATOM_PDOS/" || return 1
		done
	fi
}

# ======================= Built-in external tools =======================
# >>> BEGIN BUILTIN: cleanPDOS.sh
