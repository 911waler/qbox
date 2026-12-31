#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

# Resolve relative overrides from the project, before the CIF workflow changed directories.
function qe_load_soc_pseudos (){
    local result row symbol name
    local -a rows
    result="$(cd "${PWIN_SOC_PROJECT:-$PWD}" && qbox_python -m qbox.io.fatband cif-pseudos \
        "${QBOX_SOC_PSEUDO_DIR:-}" "${PWIN_SOC_INTERACTIVE:-1}" "${atmtype[@]:1:ntyp}")" || return 1
    mapfile -t rows <<< "$result"
    [ "${#rows[@]}" -eq "$((ntyp + 2))" ] || return 1
    pwin_soc_dir="${rows[0]}"
    pwin_soc_cutoff="${rows[1]}"
    for row in "${rows[@]:2}"; do
        read -r symbol name <<< "$row"
        pwin_soc_files[$symbol]="$name"
    done
}

# PW and MD share these stable numeric choices. The UPF choice alone never enables lspinorb.
function qe_select_pseudolib (){
    local selected
    qe_select_label selected '选择赝势库' '' SSSP PD04 SG15 'SOC（全相对论 UPF）' || return $?
    case "$selected" in
        SOC*)
            qe_load_soc_pseudos || return 1
            pseudolib=SOC
            echo ' 已选择全相对论赝势。仅更换赝势不会开启自旋轨道耦合。'
            ;;
        SSSP|PD04|SG15) pseudolib="$selected" ;;
        *) return 1 ;;
    esac
}

function pseudo_dir_by_lib (){
	local lib="$1"
	if [ "$lib" == "SSSP" ]; then
		echo "$sssppath"
	elif [ "$lib" == "SOC" ]; then
		echo "$pwin_soc_dir"
	elif [ "$lib" == "PD04" ]; then
		echo "$PD04PBEpath"
	elif [ "$lib" == "SG15" ]; then
		echo "$SG15PBEpath"
	fi
}

function pseudo_file_by_lib (){
	local lib="$1"
	local idx="$2"
	if [ "$lib" == "SSSP" ]; then
		echo "${SSSPlib[$idx]-}"
	elif [ "$lib" == "SOC" ]; then
		echo "${pwin_soc_files[${atm[$idx]}]-}"
	elif [ "$lib" == "PD04" ]; then
		echo "${PD04lib[$idx]-}"
	elif [ "$lib" == "SG15" ]; then
		echo "${SG15lib[$idx]-}"
	fi
}

# Validate the complete selection before exposing any rows to PW/MD writers.
# Species labels (e.g. Fe1/Fe2) retain their identity while sharing an element.
function qe_validate_selected_species (){
	local library="$1" ppdir symbol element index ppfile i j
	local -a indices=() masses=() pseudos=() validation_args=()
	if [ "${2:-}" = --velocities ]; then validation_args+=(--velocities); fi
	QE_VALIDATED_SPECIES_DIR=""
	QE_VALIDATED_SPECIES_INDEX=()
	QE_VALIDATED_SPECIES_MASS=()
	QE_VALIDATED_SPECIES_PSEUDO=()
	ppdir="$(pseudo_dir_by_lib "$library")"
	if [ -z "$ppdir" ] || ! [[ "${ntyp:-}" =~ ^[1-9][0-9]*$ ]]; then
		echo " 错误：invalid species count or pseudopotential library: $library" >&2
		return 1
	fi
	# Resolve relative roots before PW/MD change to the staging directory.
	[[ "$ppdir" == /* ]] || ppdir="$PWD/$ppdir"
	for ((i=1; i<=ntyp; i++)); do
		symbol="${atmtype[$i]-}"
		index=''
		element=''
		if [[ "$symbol" =~ ^([A-Z][a-z]?)([0-9_][A-Za-z0-9_]*)?$ ]]; then
			element="${BASH_REMATCH[1]}"
			for j in "${!atm[@]}"; do
				if [ "$element" = "${atm[$j]}" ]; then index="$j"; break; fi
			done
		fi
		if [ -z "$index" ]; then
			echo " 错误：unknown element in species $i: $symbol" >&2
			return 1
		fi
		ppfile="$(pseudo_file_by_lib "$library" "$index")"
		if [ -z "$ppfile" ]; then
			echo " 错误：no selected pseudopotential for species $symbol in $library" >&2
			return 1
		fi
		indices[$i]="$index"
		masses[$i]="${atmmass[$index]-}"
		pseudos[$i]="$ppfile"
		validation_args+=("$symbol" "$element" "${masses[$i]}" "$ppdir/$ppfile")
	done
	QE_VALIDATED_SPECIES_XC="$(qbox_python -m qbox.io.species_validation "${validation_args[@]}")" || return 1
	QE_VALIDATED_SPECIES_DIR="$ppdir"
	for ((i=1; i<=ntyp; i++)); do
		QE_VALIDATED_SPECIES_INDEX[$i]="${indices[$i]}"
		QE_VALIDATED_SPECIES_MASS[$i]="${masses[$i]}"
		QE_VALIDATED_SPECIES_PSEUDO[$i]="${pseudos[$i]}"
	done
}

# Only an XC warning from the staged input may be confirmed. Hard failures,
# including QE's unsupported hybrid/UPF combinations, always stop generation.
function qe_check_generated_pw (){
	local result answer status=0
	result="$(qbox_python -m qbox.io.pw_compat "$1" --generated-xc "$2" "${@:3}")" || status=$?
	case "$status" in
		0) printf '%s\n' "$result" ;;
		125)
			if [ "${NONINTERACTIVE_PWIN:-}" = 1 ]; then
				printf '%s\n' "$result" >&2
				if [ "${PWIN_ALLOW_XC_OVERRIDE:-}" != 1 ]; then
					echo ' 非交互模式已停止。请核对 PWIN_DEFAULT_FUNC 和赝势。确认有意覆盖时可设 PWIN_ALLOW_XC_OVERRIDE=1。' >&2
					return 1
				fi
				echo ' 已按 PWIN_ALLOW_XC_OVERRIDE=1 确认覆盖赝势泛函。' >&2
			else
				qe_prompt_yes_no answer "$result" '返回修改设置' '确认使用所选泛函' || return $?
				[ "$answer" = yes ] || return 125
			fi
			;;
		*) return "$status" ;;
	esac
}

function read_upf_cutoffs (){
	qbox_python -m qbox.io.upf_valence cutoffs "$1"
}

function qe_read_upf_z_valence (){
	qbox_python -m qbox.io.upf_valence "$1"
}

# Before publication the same selection is also used to preview menu defaults.
# Keep one count per species label, even when two labels share a UPF.
function qe_selected_upf_info (){
	local i
	local -a args=("$@")
	if [ -z "${QE_VALIDATED_SPECIES_DIR:-}" ]; then
		qe_validate_selected_species "$pseudolib" || return 1
	fi
	for ((i=1; i<=ntyp; i++)); do
		if [ "$1" = electrons ]; then args+=("${Natmtype[$i]}"); fi
		args+=("$QE_VALIDATED_SPECIES_DIR/${QE_VALIDATED_SPECIES_PSEUDO[$i]}")
	done
	qbox_python -m qbox.io.upf_valence "${args[@]}"
}

function qe_estimate_nelec_from_current_pwin_context (){
	qe_selected_upf_info electrons
}

function qe_estimate_nelec_from_pwin_file (){
	local infile="$1"
	[ -f "$infile" ] || return 1
	qbox_python -m qbox.io.electron_count "$infile"
}

function qe_nelec_is_odd_integer (){
	[ -n "$1" ] && [ "$(qbox_python -m qbox.io.pw_spin filling "$1")" = odd ]
}

function qe_print_odd_electron_notice (){
	local nelec="$1"
	local profile_label="$2"
	echo " 提示：检测到奇数电子体系（nelec=${nelec}），已进入奇数电子体系设定。"
	[ -n "$profile_label" ] && echo " 当前流程：${profile_label}。"
}

function qe_pwin_recommended_bands (){
	local factor="${PWIN_DEFAULT_BANDS_NBND_FACTOR:-}" minimum="${PWIN_DEFAULT_BANDS_NBND_MIN:-}"
	[ -z "$factor" ] || minimum=""
	qbox_python -m qbox.io.band_count "$1" "$minimum" "$factor" --total "${pwin_total-${PWIN_DEFAULT_TOT_MAGNETIZATION:-}}" "${magarr[@]}"
}

function pwin_nbnd_label (){
	local pwin_nelec="${1-}" pwin_recommended_nbnd
	if [ "$nbnd" != "Default" ]; then
		echo "$nbnd"
		return 0
	fi
	if [ -n "$pwin_nelec" ]; then
		pwin_recommended_nbnd=$(qe_pwin_recommended_bands "$pwin_nelec") || { echo "自动（请检查带数设置）"; return; }
		echo "推荐 ${pwin_recommended_nbnd}（电子数 ${pwin_nelec}）"
	else
		echo "自动（未能估算电子数）"
	fi
}

function qe_render_pw_nbnd (){
	qbox_python -m qbox.io.nscf nbnd "$1" "$2"
}

function qe_positive_nbnd (){
	# Match the entire field before passing any part of it to arithmetic or PW.
	if [[ "$1" =~ ^[+]?0*([1-9][0-9]{0,9})$ ]] && (( BASH_REMATCH[1] <= 2147483647 )); then
		printf '%s\n' "${BASH_REMATCH[1]}"
	else
		echo ' nbnd 必须是一个正整数，且不超过 QE 默认整数范围。' >&2
		return 1
	fi
}

function qe_set_pw_nbnd_in_file (){
	local infile="$1" nbnd_value="$2"
	[ -f "$infile" ] || return 1
	nbnd_value="$(qe_positive_nbnd "$nbnd_value")" || return 1
	qe_atomic_rewrite "$infile" qe_render_pw_nbnd "$nbnd_value"
}

function default_cutoffs_from_pseudos (){
	local soc=0 profile wfc rho level summary
	if [ "$pseudolib" = SOC ]; then soc="${pwin_soc_cutoff:-0}"; fi
	profile="$(qe_selected_upf_info profile "$1" "$2" "$soc" "${3:-}" "${4:-}")" || return 1
	if [ "$#" -gt 2 ]; then
		printf '%s\n' "$profile"
	else
		read -r wfc rho level summary <<< "$profile"
		if [ "$level" != ok ]; then printf '%s\n' "$summary" >&2; fi
		[ "$level" != error ] || return 1
		printf '%s %s\n' "$wfc" "$rho"
	fi
}

#--------------------------------- pw.x module----------------------------------------
function qe_pwin_partial_override (){
	[[ "${1-}" = odd || "${1-}" = fractional ]] &&
		[[ -z "${2-}" && -z "${pwin_total-${PWIN_DEFAULT_TOT_MAGNETIZATION:-}}" &&
		   "$systype" != Tetrahedra && "$systype" != Conductor && "$systype" != Doped-metallic ]]
}

function qe_pwin_occupation (){
	if qe_pwin_partial_override "$@"; then
		echo smearing
		return
	fi
	case "$systype" in
		Conductor|Doped-metallic) echo smearing ;;
		Tetrahedra) echo tetrahedra ;;
		NSCF-auto)
			if [ "$nscf_kpmesh" = gamma ]; then echo fixed; else echo tetrahedra; fi ;;
		*) echo fixed ;;
	esac
}

function qe_read_total_moment (){
	local dest="$1" nelec="$2" raw normalized mode=broadened hint='可为小数'
	if [ "$3" = fixed ]; then
		mode=total
		nelec="$(qbox_python -m qbox.io.pw_spin count "$nelec")" || return 125
		hint='须为整数且与电子数同奇偶'
	fi
	while true; do
		qe_read_field raw " 请输入总磁矩 N↑−N↓（$hint，绝对值不超过电子数 $nelec），或 q 返回。" || return $?
		[ "$raw" = q ] && return 125
		normalized="$(qbox_python -m qbox.io.pw_spin "$mode" "$raw" "$nelec")" || continue
		printf -v "$dest" '%s' "$normalized"
		return 0
	done
}

function qe_pwin_initial_values (){
	local i
	local -a args=()
	for ((i=1; i<=ntyp; i++)); do
		args+=("${magarr[$i]-0}" "${QE_VALIDATED_SPECIES_DIR:-}/${QE_VALIDATED_SPECIES_PSEUDO[$i]-}")
	done
	qbox_python -m qbox.io.pw_spin initial "${pwin_mag_mode:-fraction}" "${args[@]}"
}

function pwin_write_occupation_settings (){
	local outfile="$1" nelec="$2" occupation initial choice i filling moment_mode=broadened
	local total="${pwin_total-${PWIN_DEFAULT_TOT_MAGNETIZATION:-}}" smearing=marzari-vanderbilt width=0.01
	local -a values
	filling="$(qbox_python -m qbox.io.pw_spin filling "$nelec")" || return 1
	initial="$(qe_pwin_initial_values)" || return 1
	occupation="$(qe_pwin_occupation "$filling" "$initial")"
	if [ "$systype" = Molecule ]; then echo "   assume_isolated = 'martyna-tuckerman'" >> "$outfile"; fi
	if [ "$occupation" = tetrahedra ] && [ "$nscf_kpmesh" = gamma ]; then
		echo ' Gamma 单点无法采用四面体法，请选自动网格或其他占据方式。' >&2
		return 125
	fi
	if [ "$filling" = odd ]; then
		smearing="${PWIN_DEFAULT_ODD_ELECTRON_SMEARING:-marzari-vanderbilt}"
		width="${PWIN_DEFAULT_ODD_ELECTRON_DEGAUSS:-0.01}"
	fi
	if [ -n "$total" ]; then
		if [ "$occupation" = fixed ]; then moment_mode=total; fi
		total="$(qbox_python -m qbox.io.pw_spin "$moment_mode" "$total" "$nelec")" || return 1
		if [ -n "$initial" ]; then
			echo ' 请只指定总磁矩或逐物种初始值，不能同时设置。' >&2
			return 1
		fi
	elif [ -n "$initial" ] && [ "$occupation" = fixed ] &&
		 [[ "$QE_TASK_CALCULATION" = scf || "$QE_TASK_CALCULATION" = relax || "$QE_TASK_CALCULATION" = vc-relax ]]; then
		# PW/Doc/INPUT_PW.def NOTE 2: do not combine starting_magnetization
		# with tot_magnetization. In particular M=0 is not an AFM seed.
		if [ "${NONINTERACTIVE_PWIN:-}" = 1 ]; then
			echo ' 固定占据的 LSDA 需要明确的总磁矩。请改用 PWIN_DEFAULT_TOT_MAGNETIZATION 替代逐类初始值，或选展宽占据。' >&2
			return 1
		fi
		qe_numbered_menu choice '固定占据的 LSDA 需要总磁矩。总磁矩为零不能指定反铁磁初态。' ' 请输入有效编号。' \
			'保留 fixed，输入整数总磁矩，不写逐类初始值' \
			"保留逐类初始磁矩，改用展宽占据（$smearing，$width Ry）" \
			'返回修改设置' || return $?
		case "$choice" in
			1) qe_read_total_moment total "$nelec" fixed || return $? ;;
			2) occupation=smearing ;;
			*) return 125 ;;
		esac
	fi

	if qe_pwin_partial_override "$filling" "$initial"; then
		if [ "$filling" = odd ]; then
			qe_print_odd_electron_notice "$nelec" "采用 occupations='smearing'、smearing='${smearing}'、degauss=${width} Ry"
		else
			echo " 非整数电子数 $nelec 无法填满标量能带，使用展宽占据（$smearing，$width Ry）。" >&2
		fi
	fi
	if [ "$QE_TASK_CALCULATION" = nscf ]; then
		echo " NSCF 实际占据方式为 $occupation，k 网格为 $nscf_kpmesh。"
	fi
	echo "   occupations     = '$occupation'" >> "$outfile"
	if [ "$occupation" = smearing ]; then
		echo "   degauss         = $width" >> "$outfile"
		echo "   smearing        = '$smearing'" >> "$outfile"
	elif [ "$QE_TASK_CALCULATION" = bands ]; then
		echo " 提示：当前体系使用 occupations='fixed'；bands/nscf 不设置 nbnd 时可能只包含价带。"
	fi

	if [ -n "$total" ] || [ -n "$initial" ]; then
		echo "   nspin           = 2" >> "$outfile"
		if [ -n "$total" ]; then
			echo "   tot_magnetization = $total" >> "$outfile"
		else
			read -r -a values <<< "$initial"
			for ((i=0; i<ntyp; i++)); do
				printf '   starting_magnetization(%s) = %s\n' "$((i+1))" "${values[$i]}" >> "$outfile"
			done
		fi
	fi
}

function pwin_write_symmetry_settings (){
	local outfile="$1"
	if [[ "$pwin_nosym" = Auto && "$QE_TASK_CALCULATION" = nscf && "$nscf_kpmesh" != gamma ]]; then
		printf '   nosym           = .true.\n   noinv           = .true.\n' >> "$outfile"
	elif [ "$pwin_nosym" = Yes ]; then
		echo "   nosym           = .true." >> "$outfile"
	fi
}

function pwin_double_kpmesh (){
	pwin_scale_kpmesh "$1" 2
}

function pwin_scale_kpmesh (){
	local mesh="$1"
	local scale="$2"
	if [ "$mesh" == "gamma" ]; then
		echo "gamma"
	else
		echo "$mesh" | awk -F '*' -v s="$scale" 'NF==3 {
			for(i=1;i<=3;i++){
				v=int($i*s)
				if(v < $i*s) v++
				if(v < 1) v=1
				out[i]=v
			}
			printf "%d*%d*%d\n", out[1], out[2], out[3]
		}'
	fi
}

function pwin_write_diagonalization_accuracy_settings (){
	local outfile="$1"
	echo "   diago_full_acc  = .$pwin_diago_full_acc." >> "$outfile"
	echo "   diago_thr_init  = $pwin_diago_thr_init" >> "$outfile"
}

function pwin_diagonalization_label (){
	if [ "$pwin_diagonalization" == "cg" ]; then
		echo "diagonalization='cg'；diago_cg_maxiter=$pwin_diago_cg_maxiter"
	else
		echo "diagonalization='david'；diago_david_ndim=$pwin_diago_david_ndim"
	fi
}

function pwin_diagonalization_accuracy_label (){
	echo "diago_full_acc=.$pwin_diago_full_acc.；diago_thr_init=$pwin_diago_thr_init"
}

function pwin_write_diagonalization_settings (){
	local outfile="$1"
	echo "   diagonalization = '$pwin_diagonalization'" >> "$outfile"
	if [ "$pwin_diagonalization" == "cg" ]; then
		echo "   diago_cg_maxiter = $pwin_diago_cg_maxiter" >> "$outfile"
	else
		echo "   diago_david_ndim = $pwin_diago_david_ndim" >> "$outfile"
	fi
}

function qe_read_kpmesh (){
	local dest="$1" raw normalized
	while true; do
		qe_read_field raw ' K 点网格（输入三个逗号分隔的正整数，例如 2,2,1，或 gamma）：' || return $?
		normalized="$(qbox_python -m qbox.io.pw_edits --grid "$raw")" || continue
		printf -v "$dest" '%s' "$normalized"
		return 0
	done
}

function qe_render_pwin_kpoints (){
	qbox_python -m qbox.io.pw_edits "$1" kpoints "$2"
}

function pwin_replace_kpoints_in_file (){
	local infile="$1" mesh="$2"
	[ -f "$infile" ] || return 1
	qe_atomic_rewrite "$infile" qe_render_pwin_kpoints "$mesh"
}

function qe_render_pwin_diagonalization_accuracy (){
	local infile="$1" full_acc="$2" thr="$3"
	awk -v full_acc="$full_acc" -v thr="$thr" '
	  BEGIN{in_electrons=0; full_done=0; thr_done=0}
	  /^[[:space:]]*&ELECTRONS/ {in_electrons=1; print; next}
	  in_electrons && /^[[:space:]]*diago_full_acc[[:space:]]*=/ {
	    print "   diago_full_acc  = " full_acc
	    full_done=1
	    next
	  }
	  in_electrons && /^[[:space:]]*diago_thr_init[[:space:]]*=/ {
	    print "   diago_thr_init  = " thr
	    thr_done=1
	    next
	  }
	  in_electrons && /^[[:space:]]*\// {
	    if (full_done==0) print "   diago_full_acc  = " full_acc
	    if (thr_done==0) print "   diago_thr_init  = " thr
	    in_electrons=0
	    print
	    next
	  }
	  {print}
	' "$infile"
}

function pwin_set_diagonalization_accuracy_in_file (){
	local infile="$1"
	[ -f "$infile" ] || return 1
	qe_atomic_rewrite "$infile" qe_render_pwin_diagonalization_accuracy ".${pwin_diago_full_acc}." "$pwin_diago_thr_init"
}

function qe_render_pwin_diagonalization (){
	local infile="$1" diag="$2" david_ndim="$3" cg_maxiter="$4"
	awk -v diag="$diag" -v david_ndim="$david_ndim" -v cg_maxiter="$cg_maxiter" '
	  BEGIN{in_electrons=0; diag_done=0; sub_done=0}
	  /^[[:space:]]*&ELECTRONS/ {in_electrons=1; print; next}
	  in_electrons && /^[[:space:]]*diagonalization[[:space:]]*=/ {
	    print "   diagonalization = '\''" diag "'\''"
	    diag_done=1
	    next
	  }
	  in_electrons && /^[[:space:]]*(diago_david_ndim|diago_cg_maxiter)[[:space:]]*=/ {
	    if (sub_done==0) {
	      if (diag=="cg") print "   diago_cg_maxiter = " cg_maxiter
	      else print "   diago_david_ndim = " david_ndim
	      sub_done=1
	    }
	    next
	  }
	  in_electrons && /^[[:space:]]*\// {
	    if (diag_done==0) print "   diagonalization = '\''" diag "'\''"
	    if (sub_done==0) {
	      if (diag=="cg") print "   diago_cg_maxiter = " cg_maxiter
	      else print "   diago_david_ndim = " david_ndim
	    }
	    in_electrons=0
	    print
	    next
	  }
	  {print}
	' "$infile"
}

function pwin_set_diagonalization_settings_in_file (){
	local infile="$1"
	[ -f "$infile" ] || return 1
	qe_atomic_rewrite "$infile" qe_render_pwin_diagonalization "$pwin_diagonalization" "$pwin_diago_david_ndim" "$pwin_diago_cg_maxiter"
}

function qe_render_pwin_without_charge_mixing (){
	local infile="$1"
	awk '
	  /^[[:space:]]*&ELECTRONS/ {in_electrons=1; print; next}
	  in_electrons && /默认 1[.]D-6 为较粗糙精度/ {next}
	  in_electrons && /^[[:space:]]*(electron_maxstep|conv_thr|mixing_mode|mixing_beta|mixing_ndim)[[:space:]]*=/ {next}
	  in_electrons && /^[[:space:]]*\// {in_electrons=0; print; next}
	  {print}
	' "$infile"
}

function pwin_remove_charge_mixing_settings_from_file (){
	local infile="$1"
	[ -f "$infile" ] || return 1
	qe_atomic_rewrite "$infile" qe_render_pwin_without_charge_mixing
}

function qe_render_nscf_nbnd_update (){
	qbox_python -m qbox.io.nscf generated "$1"
}
