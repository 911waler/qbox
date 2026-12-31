#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function pwin (){
    local -a qe_rows=()
	local pwin_gen_status pwin_context_status pwin_submenu_status
	local -a magarr=() pwin_xc_rows=('1) PBE' '2) PBE0' '4) HSE06（QE hse）' '5) pz' '6) 继承 UPF 泛函')
	local pwin_nbnd_raw pwin_exx_grid="${PWIN_DEFAULT_EXX_GRID:-auto}" pwin_show_exx=0
	local pwin_mag_mode=fraction pwin_total="${PWIN_DEFAULT_TOT_MAGNETIZATION:-}"
	local pwin_soc_dir pwin_soc_cutoff QE_VALIDATED_SPECIES_DIR=""
	local -A pwin_soc_files=()

#check the input file
if [ -z "$fname1" ]; then
    echo
    qe_read_field fname1 ' 请输入结构文件，例如 .cif、.vasp 或 .gjf。' || {
        qe_release_structure_context_with_status "$?"
        return $?
    }
    while [ -z "$fname1" ]; do
        echo
        qe_read_field fname1 ' 请输入结构文件，例如 .cif、.vasp 或 .gjf。' || {
            qe_release_structure_context_with_status "$?"
            return $?
        }
    done
    qe_set_input_path "$fname1" || {
        qe_release_structure_context_with_status 1
        return $?
    }
fi

qe_prepare_structure_context "$fname1"
pwin_context_status=$?
[ "$pwin_context_status" -eq 0 ] || return "$pwin_context_status"
fname1="$QE_STRUCT_INPUT"

#Define pwin menu
systype='Semi-conductor'
rtask='energy'
func="${PWIN_DEFAULT_FUNC:-UPF}"
func="${func^^}"
if [ "$func" = PZ ]; then func=pz; fi
dispcorr='None'
dipcorr='None'
dftu='No'
pwin_nosym='No'
#kpmesh='2*2*1'
kpmesh="${k_1}*${k_2}*${k_3}"
if [ -n "$PWIN_DEFAULT_KMESH_SCALE" ]; then
	kpmesh="$(pwin_scale_kpmesh "$kpmesh" "$PWIN_DEFAULT_KMESH_SCALE")"
fi
nscf_kpmesh="$(pwin_double_kpmesh "$kpmesh")"
band_kpath_mode="${PWIN_DEFAULT_BAND_KPATH_MODE:-fixed}"
band_kpath_points="${PWIN_DEFAULT_BAND_KPATH_POINTS:-20}"
band_kpath_spacing="${PWIN_DEFAULT_BAND_KPATH_SPACING:-0.02}"
case "$band_kpath_mode" in
	fixed|spacing) ;;
	*) band_kpath_mode='fixed' ;;
esac
nbnd='Default'
pwin_ecutwfc_override=''
pwin_ecutrho_override=''
pwin_scf_conv_thr="${PWIN_DEFAULT_SCF_CONV_THR:-1.D-6}"
pwin_diagonalization="${PWIN_DEFAULT_DIAGONALIZATION:-david}"
case "$pwin_diagonalization" in
	david|cg) ;;
	*) pwin_diagonalization='david' ;;
esac
pwin_diago_david_ndim="${PWIN_DEFAULT_DIAGO_DAVID_NDIM:-2}"
pwin_diago_cg_maxiter="${PWIN_DEFAULT_DIAGO_CG_MAXITER:-20}"
pwin_diago_full_acc="${PWIN_DEFAULT_DIAGO_FULL_ACC:-true}"
case "$pwin_diago_full_acc" in
	true|false) ;;
	.true.) pwin_diago_full_acc='true' ;;
	.false.) pwin_diago_full_acc='false' ;;
	*) pwin_diago_full_acc='true' ;;
esac
pwin_diago_thr_init="${PWIN_DEFAULT_DIAGO_THR_INIT:-1.D-8}"
pseudolib="${PWIN_DEFAULT_PSEUDOLIB:-SSSP}"
case "$pseudolib" in
	SOC)
		qe_load_soc_pseudos || { qe_release_structure_context_with_status 1; return 1; } ;;
	SSSP|PD04|SG15) ;;
	*) pseudolib='SSSP' ;;
esac

# 若外部指定了预设任务（scf/nscf/bands/relax/vc-relax），先覆盖默认 rtask，
# 再显示菜单，避免从“执行计算”跳入生成流程时菜单显示旧任务。
if [[ -n "$PRESET_RTASK" ]]; then
  rtask="$PRESET_RTASK"
fi
if [[ -z "$PRESET_RTASK" && "$NONINTERACTIVE_PWIN" != "1" ]]; then
	qe_pwin_select_task || {
		if qe_use_terminal_menu && [ -z "${QE_DIRECT_ACTION:-}" ] && [ "${RETURN_TO_EXEC_CALC:-}" != 1 ] &&
			{ [ "${pwin_task_choice:-}" = 6 ] || [ -z "${pwin_task_choice:-}" ]; }; then
			qe_release_structure_context_with_status 0 || return $?
			qe_request_main_menu
			return 0
		fi
		qe_release_structure_context_with_status 1
		return $?
	}
fi
if [ "$rtask" = nscf ]; then
	systype='NSCF-auto'
	pwin_nosym='Auto'
fi
if [[ "$rtask" = bands && "${PWIN_DEFAULT_BANDS_NBND:-Default}" != Default ]]; then
	nbnd="$(qe_positive_nbnd "$PWIN_DEFAULT_BANDS_NBND")" || {
		qe_release_structure_context_with_status 1
		return 1
	}
fi

qe_pwin_menu
qe_pwin_set_choices

if [[ "$NONINTERACTIVE_PWIN" == "1" ]]; then
  # 直接选择“0) 立即生成输入文件”
  pwin_arg="0"
else
  if ! qe_read_page pwin_arg "pw.x   $rtask   $prefix" 14; then
    qe_release_structure_context_with_status 1
    return $?
  fi
  while [[ ! "$pwin_arg" =~ ^[0-9]+$ ]] || [[ " ${pwin_choice[*]} " != *" $pwin_arg "* ]]
  do
    echo "请输入有效的功能编号..."
    if ! read -r pwin_arg; then
      qe_release_structure_context_with_status 1
      return $?
    fi
  done
fi


#generate the input file

# Generate pwin input in a same-filesystem staging directory, then atomically
# replace only the requested output. Existing inputs remain intact on failure.

############################################################################################################################################
############################################################################################################################################
													# 设置每级菜单显示的内容
#Creat item sections for pwin menu.
while [[ "$pwin_arg" != "14" ]]; do
	case $pwin_arg in
		"0")
			qe_generate_pw_input
			pwin_gen_status=$?
			if [ "$pwin_gen_status" -eq 125 ] && [ "${NONINTERACTIVE_PWIN:-}" != 1 ]; then
				qe_pwin_menu
			else
				if [ "$pwin_gen_status" -eq 0 ]; then
					if [ "$dftu" = No ]; then
						echo ' 输入文件已在当前文件夹生成。'
					else
						echo " 已生成未完成的 $dftu 模板 $QE_TASK_OUTPUT。请先填写 HUBBARD 中的物种、轨道、位点及参数（eV），再启动计算。" >&2
						if [ "${RETURN_TO_EXEC_CALC:-}" = 1 ]; then pwin_gen_status=1; fi
					fi
				fi
				qe_release_structure_context_with_status "$pwin_gen_status"
				return $?
			fi
			;;
		"1")
			PS3=''
			systype_array=(
				"绝缘体：occupations='fixed'，无展宽"
				"半导体：occupations='fixed'，无展宽"
				"导体/金属：occupations='smearing'，smearing='marzari-vanderbilt'，degauss=0.01 Ry"
				"掺杂体系：有带隙，occupations='fixed'，无展宽"
				"掺杂体系：费米面穿过能带，occupations='smearing'，smearing='marzari-vanderbilt'，degauss=0.01 Ry"
				"分子：occupations='fixed'，无展宽，assume_isolated='martyna-tuckerman'"
			)
			if [ "$rtask" = nscf ]; then
				systype_array+=("自动积分：普通网格用四面体法，Gamma 单点用 fixed，标量未满带改用展宽"
					"四面体法：occupations='tetrahedra'，需要自动积分网格")
			fi
			while qe_select_label isystype '设置体系类型' '' "${systype_array[@]}"; do
				case $isystype in
					自动积分*) systype=NSCF-auto; qe_pwin_menu; break ;;
					四面体法*) systype=Tetrahedra; qe_pwin_menu; break ;;
					绝缘体*)
						systype="Insulator"
						qe_pwin_menu
						break
						;;
					半导体*)
						systype="Semi-conductor"
						qe_pwin_menu
						break
						;;
					导体/金属*)
						systype="Conductor"
						qe_pwin_menu
						break
						;;
					掺杂体系：有带隙*)
						systype="Doped-gapped"
						qe_pwin_menu
						break
						;;
					掺杂体系：费米面穿过能带*)
						systype="Doped-metallic"
						qe_pwin_menu
						break
						;;
					分子*)
						systype="Molecule"
						qe_pwin_menu
						break
						;;
					*) echo "请输入有效的功能编号..." >&2
						;;
				esac
			done
			;;
		"3")
            if qe_use_terminal_menu; then
                qe_terminal_pick ifunc '选择理论方法 / 泛函' '' '' "${pwin_xc_rows[@]}" || {
                    pwin_submenu_status=$?
                    if [ "$pwin_submenu_status" != 125 ]; then
                        qe_release_structure_context_with_status "$pwin_submenu_status"
                        return $?
                    fi
                    ifunc=''
                }
            else
                printf ' %s\n' "${pwin_xc_rows[@]}"
                if ! qe_read_choice ifunc '1 2 4 5 6' ' 请输入有效编号 1、2、4、5 或 6。'; then
                    qe_release_structure_context_with_status 1
                    return $?
                fi
            fi
            case "$ifunc" in
                1) func='PBE' ;;
                2) func='PBE0' ;;
                4) func='HSE06' ;;
                5) func='pz' ;;
                6) func='UPF' ;;
            esac
            qe_pwin_menu
            ;;
		"4")
			qe_pwin_exchange_grid || {
				pwin_submenu_status=$?
				if [ "$pwin_submenu_status" != 125 ]; then
					qe_release_structure_context_with_status "$pwin_submenu_status"
					return $?
				fi
			}
			qe_pwin_menu
			;;
		"8")
			if [ "$rtask" = nscf ]; then
				qe_read_kpmesh nscf_kpmesh
			else
				qe_read_kpmesh kpmesh
			fi || {
				qe_release_structure_context_with_status "$?"
				return $?
			}
			echo '完成！'
			qe_pwin_menu
			;;
		"9")
			while true; do
				qe_read_field pwin_nbnd_raw ' 能带数 nbnd（正整数，例如 50。回车恢复自动推荐）：' || {
					[ "$?" = 125 ] && break
					qe_release_structure_context_with_status 1
					return $?
				}
				if [ -z "$pwin_nbnd_raw" ] || [ "$pwin_nbnd_raw" = Default ]; then
					nbnd='Default'
				else
					pwin_nbnd_raw="$(qe_positive_nbnd "$pwin_nbnd_raw")" || continue
					nbnd="$pwin_nbnd_raw"
				fi
				break
			done
			qe_pwin_menu
			;;
		"10")
			qe_select_pseudolib || :
			qe_pwin_menu
			;;
		"11")
			qe_pwin_cutoff_menu
			pwin_submenu_status=$?
			if [ "$pwin_submenu_status" -ne 0 ]; then
				qe_release_structure_context_with_status "$pwin_submenu_status"
				return $?
			fi
			qe_pwin_menu
			;;
		"12")
			qe_pwin_advanced_menu
			pwin_submenu_status=$?
			if [ "$pwin_submenu_status" -ne 0 ]; then
				qe_release_structure_context_with_status "$pwin_submenu_status"
				return $?
			fi
			qe_pwin_menu
			;;
		"13")
			echo
			if ! qe_menu_read value '能带 K 路径采样方式（仅影响 bands 的 crystal_b）' 3 '' \
				"1) 每段固定插值点数，当前：${band_kpath_points}" \
				"2) 按倒空间 K 点间距自动决定每段点数，当前：${band_kpath_spacing} 1/Angstrom" '3) 返回'; then
				qe_release_structure_context_with_status 1
				return $?
			fi
			case "$value" in
				1)
					qe_read_field value " 请输入每段高对称路径的插值点数。直接回车使用：${band_kpath_points}" || {
						qe_release_structure_context_with_status "$?"
						return $?
					}
					if [ -n "$value" ]; then
						if echo "$value" | awk 'NF==1 && $1 ~ /^[0-9]+$/ && $1 > 0 {exit 0} {exit 1}'; then
							band_kpath_points="$value"
						else
							echo ' 输入无效，保留原设置。'
						fi
					fi
					band_kpath_mode='fixed'
					;;
				2)
					echo ' 例如 0.02 较细，0.03-0.05 较快；每段点数会按倒空间路径长度自动取整。'
					qe_read_field value " 请输入目标 K 点间距，单位 1/Angstrom。直接回车使用：${band_kpath_spacing}" || {
						qe_release_structure_context_with_status "$?"
						return $?
					}
					if [ -n "$value" ]; then
						if echo "$value" | awk 'NF==1 && $1 ~ /^[0-9]+([.][0-9]+)?$/ && $1 > 0 {exit 0} {exit 1}'; then
							band_kpath_spacing="$value"
						else
							echo ' 输入无效，保留原设置。'
						fi
					fi
					band_kpath_mode='spacing'
					;;
				3) ;;
				*)
					echo ' 输入无效，保留原设置。'
					;;
			esac
			echo '完成！'
			qe_pwin_menu
			;;
	esac
	unset pwin_arg
	qe_pwin_set_choices
	if ! qe_read_page pwin_arg "pw.x   $rtask   $prefix" 14; then
		qe_release_structure_context_with_status 1
		return $?
	fi
	while [[ ! "$pwin_arg" =~ ^[0-9]+$ ]] || [[ " ${pwin_choice[*]} " != *" $pwin_arg "* ]]
	do
		echo "请输入有效的功能编号..."
		if ! read -r pwin_arg; then
			qe_release_structure_context_with_status 1
			return $?
		fi
	done
done

	qe_release_structure_context_with_status 0 || return $?
	if [[ "$RETURN_TO_EXEC_CALC" == "1" ]]; then
		return 1
	fi
	qe_request_main_menu
	return 0
}
function qe_pwin_select_task (){
	echo
	qe_numbered_menu pwin_task_choice '请选择需要生成的 pw.x 输入文件类型：' ' 请输入有效的功能编号。' \
		SCF NSCF bands relax vc-relax 返回 || return $?
	case "$pwin_task_choice" in
		1) rtask='energy' ;;
		2) rtask='nscf' ;;
		3) rtask='bands' ;;
		4) rtask='structural optimization(relax)' ;;
		5) rtask='cell optimization(vc-relax)' ;;
		6|'') return 1 ;;
	esac
	return 0
}

function qe_pwin_exchange_grid (){
	local raw grid
	while true; do
		qe_read_field raw " EXX 的 q 网格，输入 2,2,1 或 auto 跟随 k 网格。回车保留 $pwin_exx_grid。" || return $?
		case "$raw" in
			'') return 0 ;;
			auto|AUTO) pwin_exx_grid=auto; return 0 ;;
		esac
		grid="$(qbox_python -m qbox.io.pw_edits --grid "$raw")" || continue
		[ "$grid" != gamma ] || grid='1*1*1'
		pwin_exx_grid="$grid"
		return 0
	done
}

function qe_pwin_magnetization_menu (){
	local i selected raw choices unit next mode_id=$((ntyp+1)) total_id=$((ntyp+2)) nelec
	local -a rows
	while true; do
		if [ "$pwin_mag_mode" = fraction ]; then
			unit='自旋极化率（每价电子，严格在 -1 与 1 之间）'
			next='逐原子磁矩（μB）'
		else
			unit='逐原子磁矩（μB）'
			next='自旋极化率'
		fi
		choices='q 0'
		rows=()
		for ((i=1; i<=ntyp; i++)); do
			rows+=("$i) ${atmtype[$i]}   $unit：${magarr[$i]:-0}   原子数：${Natmtype[$i]}")
			choices+=" $i"
		done
		rows+=("$mode_id) 全部切换为$next，清空已填磁矩"
			"$total_id) 指定总磁矩，替代逐类初始值（当前：${pwin_total:-未指定}）"
			'0) 返回')
		if qe_use_terminal_menu; then
			qe_terminal_pick selected '统一设置初始磁矩，反铁磁态请拆分物种。逐类赋值会取消总磁矩约束' 0 '' "${rows[@]}" || return $?
		else
			printf '%s\n' ' 反铁磁态请拆分物种。逐类赋值会取消总磁矩约束。' "${rows[@]}" ' 请输入编号，或 q 返回。'
			qe_read_choice selected "$choices $mode_id $total_id" ' 请输入有效编号，或 q 返回。' || return 1
		fi
		case "$selected" in
			0|q) return 0 ;;
			"$mode_id")
				if [ "$pwin_mag_mode" = fraction ]; then pwin_mag_mode=site; else pwin_mag_mode=fraction; fi
				magarr=()
				pwin_total=''
				;;
			"$total_id")
				nelec="$(qe_estimate_nelec_from_current_pwin_context)" || continue
				qe_read_total_moment pwin_total "$nelec" "$(qe_pwin_occupation)" || { [ "$?" = 125 ] && continue; return 1; }
				magarr=()
				;;
			*)
				qe_read_field raw " 请输入 ${atmtype[$selected]} 的$unit" || { [ "$?" = 125 ] && continue; return 1; }
				qbox_python -m qbox.io.pw_spin check "$pwin_mag_mode" "$raw" || continue
				magarr[$selected]="$raw"
				pwin_total=''
				;;
		esac
	done
}

function qe_pwin_advanced_menu (){
	local adv_choice idispcorr idipcorr idftu inosym idiago value
	while true; do
		echo
		local -a advanced=(
			"1) 设置色散校正，当前：$dispcorr"
			"2) 设置表面偶极校正，当前：$dipcorr"
			"3) 设置原子初始磁矩或限定总磁矩"
			"4) 设置 DFT+U，当前：$dftu"
			"5) 设置 nosym 模式，当前：$pwin_nosym"
			"6) 设置 diagonalization，当前：$(pwin_diagonalization_label)"
		)
		case "$rtask" in
			energy|energy+force+stress) advanced+=("7) 设置 SCF conv_thr，当前：$pwin_scf_conv_thr") ;;
			nscf|bands) advanced+=("7) 设置非自洽对角化精度，当前：$(pwin_diagonalization_accuracy_label)") ;;
		esac
		local back_id=$((${#advanced[@]} + 1))
		qe_menu_read adv_choice 'pw.x 高级设置' "$back_id" '' "${advanced[@]}" "$back_id) 返回" || return $?
		case "$adv_choice" in
			1)
				PS3=""
				dispcorr_array=("不使用" "DFT-D2" "DFT-D3" "DFT-D3(BJ)")
				echo "DFT-D3 和 DFT-D3(BJ) 声子计算需要与当前结构及色散参数配套的 Hessian。"
				while qe_select_label idispcorr '色散校正' '' "${dispcorr_array[@]}"; do
					case $idispcorr in
					"不使用") dispcorr='None'; break ;;
					"DFT-D2") dispcorr='DFT-D2'; break ;;
					"DFT-D3") dispcorr='DFT-D3'; break ;;
					"DFT-D3(BJ)") dispcorr='DFT-D3(BJ)'; break ;;
					*) echo "请输入有效的功能编号..." >&2 ;;
					esac
				done
				;;
			2)
				PS3=''
				dipcorr_array=("不使用" "saw-like potential（零外场，自动估算真空区）" "ESM-bc1 (推荐)")
				while qe_select_label idipcorr '表面偶极校正' '' "${dipcorr_array[@]}"; do
					case $idipcorr in
						"不使用") dipcorr='None'; break ;;
						"saw-like potential（零外场，自动估算真空区）") dipcorr='saw-like potential'; break ;;
						"ESM-bc1 (推荐)") dipcorr='ESM-bc1 (recommend)'; break ;;
						*) echo "请输入有效的功能编号..." >&2 ;;
					esac
				done
				;;
			3)
				qe_pwin_magnetization_menu || return $?
				;;
			4)
				PS3=''
				dftu_array=("不使用" "DFT+U" "DFT+U+V")
				echo '注意：当前脚本未针对 gamma 点实现 DFT+U。'
				while qe_select_label idftu 'DFT+U 设置（仅生成未完成模板，填写参数前不能执行）' '' "${dftu_array[@]}"; do
					case $idftu in
						"不使用") dftu='No'; break ;;
						"DFT+U"|"DFT+U+V") dftu="$idftu"; echo ' 只生成模板。请根据实际体系填写 HUBBARD 参数。'; break ;;
						*) echo "请输入有效的功能编号..." >&2 ;;
					esac
				done
				;;
			5)
				PS3=''
				nosym_array=("不开启 nosym，保持 QE 默认 nosym=.false." "开启 nosym=.true.")
				if [ "$rtask" = nscf ]; then nosym_array+=("自动，普通网格用 nosym 和 noinv 保留全部 k 点"); fi
				while qe_select_label inosym '设置 nosym' '' "${nosym_array[@]}"; do
					case $inosym in
						"自动，普通网格"*) pwin_nosym='Auto'; break ;;
						"不开启 nosym"*) pwin_nosym='No'; break ;;
						"开启 nosym"*) pwin_nosym='Yes'; break ;;
						*) echo "请输入有效的功能编号..." >&2 ;;
					esac
				done
				;;
			6)
				echo
				local iterations="设置 diago_david_ndim，当前：$pwin_diago_david_ndim"
				if [ "$pwin_diagonalization" = cg ]; then
					iterations="设置 diago_cg_maxiter，当前：$pwin_diago_cg_maxiter"
				fi
				qe_menu_read idiago 'diagonalization 设置' 3 '' "1) 选择 diagonalization，当前：'$pwin_diagonalization'" \
					"2) $iterations" '3) 返回' || return $?
				case "$idiago" in
					1)
						PS3=''
						diagonalization_array=("david" "cg")
						while qe_select_label value '对角化算法' '' "${diagonalization_array[@]}"; do
							case $value in
								"david"|"cg") pwin_diagonalization="$value"; break ;;
								*) echo "请输入有效的功能编号..." >&2 ;;
							esac
						done
						;;
					2)
						if [ "$pwin_diagonalization" == "cg" ]; then
							qe_read_field value " 请输入 diago_cg_maxiter，正整数。直接回车保留当前值 ${pwin_diago_cg_maxiter}。" || { [ "$?" = 125 ] && continue; return 1; }
							if [ -n "$value" ]; then
								if echo "$value" | awk 'NF==1 && $1 ~ /^[0-9]+$/ && $1 > 0 {exit 0} {exit 1}'; then
									pwin_diago_cg_maxiter="$value"
								else
									echo ' 输入无效，保留原设置。'
								fi
							fi
						else
							qe_read_field value " 请输入 diago_david_ndim，正整数且至少为 2。直接回车保留当前值 ${pwin_diago_david_ndim}。" || { [ "$?" = 125 ] && continue; return 1; }
							if [ -n "$value" ]; then
								if echo "$value" | awk 'NF==1 && $1 ~ /^[0-9]+$/ && $1 >= 2 {exit 0} {exit 1}'; then
									pwin_diago_david_ndim="$value"
								else
									echo ' 输入无效，保留原设置。'
								fi
							fi
						fi
						;;
					3) ;;
					*) echo "请输入有效的功能编号..." ;;
				esac
				;;
			7)
				if [ "$rtask" == "energy" ] || [ "$rtask" == "energy+force+stress" ]; then
					echo
					qe_read_field value " 请输入 SCF conv_thr，例如 1.D-8。直接回车保留当前值 ${pwin_scf_conv_thr}。" || { [ "$?" = 125 ] && continue; return 1; }
					if [ -n "$value" ]; then
						if echo "$value" | awk 'NF==1 && $1 ~ /^([0-9]+([.][0-9]*)?|[.][0-9]+)([dDeE][-+]?[0-9]+)?$/ {exit 0} {exit 1}'; then
							pwin_scf_conv_thr="$value"
						else
							echo ' 输入无效，保留原设置。'
						fi
					fi
				elif [ "$rtask" == "nscf" ] || [ "$rtask" == "bands" ]; then
					echo
					qe_menu_read idiago '非自洽对角化精度设置' 3 '' \
						"1) 设置 diago_full_acc，当前：.$pwin_diago_full_acc." \
						"2) 设置 diago_thr_init，当前：$pwin_diago_thr_init" '3) 返回' || return $?
					case "$idiago" in
						1)
							PS3=''
							diago_full_acc_array=("开启 .true.（推荐，空带与占据态同精度）" "关闭 .false.")
							while qe_select_label value '设置空带对角化精度' '' "${diago_full_acc_array[@]}"; do
								case $value in
									"开启 .true."*) pwin_diago_full_acc='true'; break ;;
									"关闭 .false."*) pwin_diago_full_acc='false'; break ;;
									*) echo "请输入有效的功能编号..." >&2 ;;
								esac
							done
							;;
						2)
							qe_read_field value " 请输入 diago_thr_init，例如 1.D-8。直接回车保留当前值 ${pwin_diago_thr_init}。" || { [ "$?" = 125 ] && continue; return 1; }
							if [ -n "$value" ]; then
								if echo "$value" | awk 'NF==1 && $1 ~ /^([0-9]+([.][0-9]*)?|[.][0-9]+)([dDeE][-+]?[0-9]+)?$/ {exit 0} {exit 1}'; then
									pwin_diago_thr_init="$value"
								else
									echo ' 输入无效，保留原设置。'
								fi
							fi
							;;
						3) ;;
						*) echo "请输入有效的功能编号..." ;;
					esac
				else
					break
				fi
				;;
			8)
				if [ "$rtask" == "energy" ] || [ "$rtask" == "energy+force+stress" ] || [ "$rtask" == "nscf" ] || [ "$rtask" == "bands" ]; then
					break
				else
					echo "请输入有效的功能编号..."
				fi
				;;
			*)
				echo "请输入有效的功能编号..."
				;;
		esac
	done
}

function qe_pwin_refresh_cutoff_values (){
	local pwin_cutoffs
	pwin_cutoffs="$(default_cutoffs_from_pseudos 35 400 "$pwin_ecutwfc_override" "$pwin_ecutrho_override")" || return 1
	read -r pwin_default_ecutwfc pwin_default_ecutrho pwin_cutoff_level pwin_cutoff_summary <<< "$pwin_cutoffs"
	pwin_current_ecutwfc="${pwin_ecutwfc_override:-$pwin_default_ecutwfc}"
	pwin_current_ecutrho="${pwin_ecutrho_override:-$pwin_default_ecutrho}"
}

function qe_pwin_cutoff_label (){
	qe_pwin_refresh_cutoff_values 2>/dev/null || { echo "当前赝势不可用，请检查赝势库"; return; }
	printf '%s\n' "$pwin_cutoff_summary"
}

function qe_pwin_cutoff_menu (){
	local cutoff_choice cutoff_value key current
	while true; do
		qe_pwin_refresh_cutoff_values || return 0
		echo
		qe_menu_read cutoff_choice "$pwin_cutoff_summary" 4 '' \
			"1) 设置 ecutwfc，当前：$pwin_current_ecutwfc" \
			"2) 设置 ecutrho，当前：$pwin_current_ecutrho" \
			"3) 恢复默认值 ecutwfc=$pwin_default_ecutwfc，ecutrho=$pwin_default_ecutrho" '4) 返回' || return $?
		case "$cutoff_choice" in
			1|2)
				if [ "$cutoff_choice" = 1 ]; then
					key=ecutwfc current="$pwin_current_ecutwfc"
				else
					key=ecutrho current="$pwin_current_ecutrho"
				fi
				qe_read_field cutoff_value " 请输入 $key，单位 Ry。直接回车保留当前值 $current。" || { [ "$?" = 125 ] && continue; return 1; }
				[ -n "$cutoff_value" ] || continue
				qbox_python -m qbox.io.upf_valence value "$cutoff_value" || continue
				printf -v "pwin_${key}_override" '%s' "$cutoff_value"
				;;
			3)
				pwin_ecutwfc_override=''
				pwin_ecutrho_override=''
				echo ' 已恢复为当前赝势库的默认值。'
				;;
			4)
				break
				;;
			*)
				echo "请输入有效的功能编号..."
				;;
		esac
	done
}

function qe_pwin_menu (){
	local section=scf xc="$func" sampling
	local QE_VALIDATED_SPECIES_DIR="" QE_VALIDATED_SPECIES_XC=""
	qe_rows=()
	qe_menu_row " 0) 立即生成输入文件"
	case "$rtask" in
		bands) section=band ;;
		nscf) section=nscf ;;
		*optimization*) section=relax ;;
	esac
	qe_use_terminal_menu || echo "------------------------------ $section 参数 ------------------------------"
	# Share this preview selection between the XC, nbnd and cutoff rows.
	# Generation revalidates it after any change of library or file.
	qe_validate_selected_species "$pseudolib" 2>/dev/null || QE_VALIDATED_SPECIES_XC='不可用'
	if [ "$func" = UPF ]; then xc='继承'; fi
	local occ_label preview_nelec='' preview_filling='' preview_initial=''
	if preview_nelec="$(qe_estimate_nelec_from_current_pwin_context 2>/dev/null)"; then
		preview_filling="$(qbox_python -m qbox.io.pw_spin filling "$preview_nelec" 2>/dev/null)" || preview_filling=''
		if (( ${#magarr[@]} )); then
			preview_initial="$(qe_pwin_initial_values 2>/dev/null)" || preview_filling=''
		fi
	fi
	occ_label="$(qe_pwin_occupation "$preview_filling" "$preview_initial")"
	if qe_pwin_partial_override "$preview_filling" "$preview_initial"; then occ_label+="，标量未满带"; fi
	if [[ "$rtask" = nscf && "$pwin_nosym" = Auto && "$nscf_kpmesh" != gamma ]]; then
		occ_label+="，全网格 nosym + noinv"
	fi
	qe_menu_row " 1) 设置体系类型，当前：$systype（$occ_label）"
	qe_menu_row " 3) 选择理论方法/泛函，当前：$xc（UPF：$QE_VALIDATED_SPECIES_XC）"
	pwin_show_exx=0
	if [[ "$func" = PBE0 || "$func" = HSE06 || ( "$func" = UPF && "$QE_VALIDATED_SPECIES_XC" =~ ^(PBE0|HSE)$ ) ]]; then
		pwin_show_exx=1
		qe_menu_row " 4) EXX 交换网格，当前：$pwin_exx_grid（auto 跟随积分 k 网格）"
	fi
	case "$rtask" in
		bands) ;;
		nscf) qe_menu_row " 8) 设置 NSCF K 点网格，当前：$nscf_kpmesh（默认 SCF 网格 $kpmesh 的 2 倍）" ;;
		*) qe_menu_row " 8) 设置 K 点网格，当前：$kpmesh" ;;
	esac
	if [[ "$rtask" = bands || "$rtask" = nscf ]]; then
		qe_menu_row " 9) 设置能带数 nbnd，当前：$(pwin_nbnd_label "$preview_nelec")"
	fi
	qe_menu_row " 10) 选择赝势库，当前：$pseudolib"
	qe_menu_row " 11) 截断能，$(qe_pwin_cutoff_label)"
	qe_menu_row " 12) 高级设置"
	if [[ "$rtask" = bands && "${PWIN_LOCK_BANDS_KPATH:-}" != 1 ]]; then
		sampling="每段固定 ${band_kpath_points} 点"
		if [ "$band_kpath_mode" = spacing ]; then sampling="按间距 ${band_kpath_spacing} 1/Angstrom"; fi
		qe_menu_row " 13) 设置 bands 高对称路径采样，当前：$sampling"
	fi
	qe_menu_row " 14) 返回"
}

function qe_pwin_set_choices (){
	pwin_choice=(0 1 3)
	if [ "$pwin_show_exx" = 1 ]; then pwin_choice+=(4); fi
	if [ "$rtask" != bands ]; then pwin_choice+=(8); fi
	if [[ "$rtask" = bands || "$rtask" = nscf ]]; then pwin_choice+=(9); fi
	pwin_choice+=(10 11 12)
	if [[ "$rtask" = bands && "${PWIN_LOCK_BANDS_KPATH:-}" != 1 ]]; then pwin_choice+=(13); fi
	pwin_choice+=(14)
}

function qe_task_profile (){
	local task="${1:-}"
	QE_TASK_OUTPUT=''
	QE_TASK_CALCULATION=''
	QE_TASK_VERBOSITY=''
	QE_TASK_PRINT_FORCE_STRESS=''
	QE_TASK_ETOT_CONV_THR=''
	QE_TASK_FORC_CONV_THR=''
	QE_TASK_NSTEP=''
	QE_TASK_SYSTEM_KIND=''
	QE_TASK_ELECTRONS_KIND=''
	QE_TASK_KPOINTS_KIND=''
	QE_TASK_WRITE_IONS=''
	QE_TASK_WRITE_CELL=''
	QE_TASK_CELL_DOFREE=''
	case "$task" in
		energy)
			QE_TASK_OUTPUT="$prefix.scf.in"
			QE_TASK_CALCULATION='scf'
			QE_TASK_VERBOSITY='low'
			QE_TASK_PRINT_FORCE_STRESS='0'
			QE_TASK_SYSTEM_KIND='scf'
			QE_TASK_ELECTRONS_KIND='scf'
			QE_TASK_KPOINTS_KIND='automatic'
			QE_TASK_WRITE_IONS='0'
			QE_TASK_WRITE_CELL='0'
			;;
		energy+force+stress)
			QE_TASK_OUTPUT="$prefix.scf.in"
			QE_TASK_CALCULATION='scf'
			QE_TASK_VERBOSITY='low'
			QE_TASK_PRINT_FORCE_STRESS='1'
			QE_TASK_SYSTEM_KIND='scf'
			QE_TASK_ELECTRONS_KIND='scf'
			QE_TASK_KPOINTS_KIND='automatic'
			QE_TASK_WRITE_IONS='0'
			QE_TASK_WRITE_CELL='0'
			;;
		"structural optimization(relax)")
			QE_TASK_OUTPUT="$prefix.relax.in"
			QE_TASK_CALCULATION='relax'
			QE_TASK_VERBOSITY='high'
			QE_TASK_PRINT_FORCE_STRESS='0'
			QE_TASK_ETOT_CONV_THR='1.D-6'
			QE_TASK_FORC_CONV_THR='1.D-4'
			QE_TASK_NSTEP='300'
			QE_TASK_SYSTEM_KIND='relax'
			QE_TASK_ELECTRONS_KIND='relax'
			QE_TASK_KPOINTS_KIND='automatic'
			QE_TASK_WRITE_IONS='1'
			QE_TASK_WRITE_CELL='0'
			;;
		"cell optimization(vc-relax)")
			QE_TASK_OUTPUT="$prefix.vcrelax.in"
			QE_TASK_CALCULATION='vc-relax'
			QE_TASK_VERBOSITY='low'
			QE_TASK_PRINT_FORCE_STRESS='0'
			QE_TASK_ETOT_CONV_THR='1.D-5'
			QE_TASK_FORC_CONV_THR='1.D-3'
			QE_TASK_NSTEP='300'
			QE_TASK_SYSTEM_KIND='vc-relax'
			QE_TASK_ELECTRONS_KIND='vc-relax'
			QE_TASK_KPOINTS_KIND='automatic'
			QE_TASK_WRITE_IONS='1'
			QE_TASK_WRITE_CELL='1'
			;;
		"cell optimization for 2D materials")
			QE_TASK_OUTPUT="$prefix.vcrelax.in"
			QE_TASK_CALCULATION='vc-relax'
			QE_TASK_VERBOSITY='low'
			QE_TASK_PRINT_FORCE_STRESS='0'
			QE_TASK_ETOT_CONV_THR='1.D-5'
			QE_TASK_FORC_CONV_THR='1.D-3'
			QE_TASK_NSTEP='300'
			QE_TASK_SYSTEM_KIND='vc-relax'
			QE_TASK_ELECTRONS_KIND='vc-relax'
			QE_TASK_KPOINTS_KIND='automatic'
			QE_TASK_WRITE_IONS='1'
			QE_TASK_WRITE_CELL='1'
			QE_TASK_CELL_DOFREE='2Dxy'
			;;
		bands)
			QE_TASK_OUTPUT="$prefix.bands.in"
			QE_TASK_CALCULATION='bands'
			QE_TASK_VERBOSITY='high'
			QE_TASK_PRINT_FORCE_STRESS='0'
			QE_TASK_SYSTEM_KIND='bands'
			QE_TASK_ELECTRONS_KIND='bands'
			QE_TASK_KPOINTS_KIND='bands'
			QE_TASK_WRITE_IONS='0'
			QE_TASK_WRITE_CELL='0'
			;;
		nscf)
			QE_TASK_OUTPUT="$prefix.nscf.in"
			QE_TASK_CALCULATION='nscf'
			QE_TASK_VERBOSITY='high'
			QE_TASK_PRINT_FORCE_STRESS='0'
			QE_TASK_SYSTEM_KIND='nscf'
			QE_TASK_ELECTRONS_KIND='nscf'
			QE_TASK_KPOINTS_KIND='automatic'
			QE_TASK_WRITE_IONS='0'
			QE_TASK_WRITE_CELL='0'
			;;
		*)
			echo " 错误：未知 pwin 任务：$task" >&2
			return 1
			;;
	esac
	return 0
}

function qe_write_pw_control (){
	local outfile="$1"
	echo ' &CONTROL' >> "$outfile"
	echo "   calculation     = '$QE_TASK_CALCULATION'" >> "$outfile"
	echo "   restart_mode    = 'from_scratch'" >> "$outfile"
	echo "   outdir          = './tmp'" >> "$outfile"
	echo "   pseudo_dir      = '${QE_VALIDATED_SPECIES_DIR:-$(pseudo_dir_by_lib "$pseudolib")}'" >> "$outfile"
	echo "   prefix          = '"$prefix"'" >> "$outfile"
	if [ "$QE_TASK_PRINT_FORCE_STRESS" == "1" ]; then
		echo '   tstress         = .true.' >> "$outfile"
		echo '   tprnfor         = .true.' >> "$outfile"
	fi
	echo "   verbosity       = '$QE_TASK_VERBOSITY'" >> "$outfile"
	if [ -n "$QE_TASK_ETOT_CONV_THR" ]; then
		echo "   etot_conv_thr   = $QE_TASK_ETOT_CONV_THR" >> "$outfile"
		echo "   forc_conv_thr   = $QE_TASK_FORC_CONV_THR" >> "$outfile"
		echo "   nstep           = $QE_TASK_NSTEP" >> "$outfile"
	fi
	if [ "$dipcorr" == "saw-like potential" ]; then
		echo "   tefield         = .true." >> "$outfile"
		echo "   dipfield        = .true." >> "$outfile"
	fi
	echo ' /' >> "$outfile"
}

function qe_write_pw_system (){
	local outfile="$1" pwin_nelec="${2:-}" pwin_recommended_nbnd
	case "$func" in
		UPF|PBE|PBE0|HSE06|pz) ;;
		*) echo " 错误：不支持的泛函：$func。请选择 UPF、PBE、PBE0、HSE06 或 pz。" >&2; return 1 ;;
	esac
	[ -n "$pwin_nelec" ] || pwin_nelec="$(qe_estimate_nelec_from_current_pwin_context)" || return 1
	echo ' &SYSTEM' >> "$outfile"
	echo "   ibrav           = 0" >> "$outfile"
	echo "   nat             = $natm" >> "$outfile"
	echo "   ntyp            = $ntyp" >> "$outfile"
	echo "   ecutwfc         = $pwin_ecutwfc" >> "$outfile"
	echo "   ecutrho         = $pwin_ecutrho" >> "$outfile"
	pwin_write_symmetry_settings "$outfile"

	if [ "$nbnd" != Default ]; then
		pwin_recommended_nbnd="$(qe_positive_nbnd "$nbnd")" || return 1
		echo "   nbnd            = $pwin_recommended_nbnd" >> "$outfile"
	elif [ "$QE_TASK_SYSTEM_KIND" = bands ]; then
		pwin_recommended_nbnd="$(qe_pwin_recommended_bands "$pwin_nelec")" || return 1
		echo "   nbnd            = $pwin_recommended_nbnd" >> "$outfile"
		echo " 已根据估算价电子数 $pwin_nelec 为 bands 计算设置推荐 nbnd = $pwin_recommended_nbnd。"
	fi
	pwin_write_occupation_settings "$outfile" "$pwin_nelec" || return $?

	if [ "$func" = pz ] || [ "$func" = PBE ]; then
		echo "   input_dft       = '$func'" >> "$outfile"
	elif [ "$func" = HSE06 ] || [ "$func" = PBE0 ]; then
		local hybrid=pbe0
		if [ "$func" = HSE06 ]; then hybrid=hse; fi
		echo "   input_dft       = '$hybrid'" >> "$outfile"
		echo "   exxdiv_treatment = 'gygi-baldereschi'" >> "$outfile"
		echo "   x_gamma_extrapolation = .true." >> "$outfile"
	fi
	if [[ "${pwin_show_exx:-0}" = 1 && "${pwin_exx_grid:-auto}" != auto ]]; then
		local grid q1 q2 q3
		grid="$(qbox_python -m qbox.io.pw_edits --grid "${pwin_exx_grid//\*/,}")" || return 1
		[ "$grid" != gamma ] || grid='1*1*1'
		IFS='*' read -r q1 q2 q3 <<< "$grid"
		printf '   nqx1            = %s\n   nqx2            = %s\n   nqx3            = %s\n' "$q1" "$q2" "$q3" >> "$outfile"
	fi

	if [ "$dipcorr" == "ESM-bc1 (recommend)" ]; then
		echo "   assume_isolated = 'esm'" >> "$outfile"
		echo "   esm_bc          = 'bc1'" >> "$outfile"
	fi
	if [ "$dispcorr" == "DFT-D2" ]; then
		echo "   vdw_corr        = 'grimme-d2'" >> "$outfile"
	elif [ "$dispcorr" == "DFT-D3" ]; then
		echo "   vdw_corr        = 'grimme-d3'" >> "$outfile"
		echo "   dftd3_version   = 3" >> "$outfile"
	elif [ "$dispcorr" == "DFT-D3(BJ)" ]; then
		echo "   vdw_corr        = 'grimme-d3'" >> "$outfile"
		echo "   dftd3_version   = 4" >> "$outfile"
	fi
	echo ' /' >> "$outfile"
}

function qe_write_pw_electrons (){
	local outfile="$1" threshold=1.D-6
	echo ' &ELECTRONS' >> "$outfile"
	case "$QE_TASK_ELECTRONS_KIND" in
		scf|relax|vc-relax)
			echo "   electron_maxstep = 128" >> "$outfile"
			if [ "$QE_TASK_ELECTRONS_KIND" = scf ]; then
				threshold="$pwin_scf_conv_thr"
				case "$threshold" in
					1.D-6|1.d-6|1.0D-6|1.0d-6)
						echo "   ! 默认 1.D-6 为较粗糙精度；如需更高精度，请改为 1.D-8。" >> "$outfile"
						;;
				esac
			fi
			echo "   conv_thr        = $threshold" >> "$outfile"
			echo "   mixing_mode     = 'plain'" >> "$outfile"
			echo "   mixing_beta     = 0.7" >> "$outfile"
			echo "   mixing_ndim     = 8" >> "$outfile"
			pwin_write_diagonalization_settings "$outfile"
			;;
		bands|nscf)
			pwin_write_diagonalization_settings "$outfile"
			pwin_write_diagonalization_accuracy_settings "$outfile"
			;;
		*) return 1 ;;
	esac
	echo ' /' >> "$outfile"
}

function qe_write_pw_ions_cell (){
	local outfile="$1"
	if [ "$QE_TASK_WRITE_IONS" == "1" ]; then
		echo ' &IONS' >> "$outfile"
		echo "   ion_dynamics    = 'bfgs'" >> "$outfile"
		echo ' /' >> "$outfile"
	fi
	if [ "$QE_TASK_WRITE_CELL" == "1" ]; then
		echo ' &CELL' >> "$outfile"
		echo "   cell_dynamics   = 'bfgs'" >> "$outfile"
		echo "   press           = 0" >> "$outfile"
		echo "   press_conv_thr  = 0.5" >> "$outfile"
		if [ -n "$QE_TASK_CELL_DOFREE" ]; then
			echo "   cell_dofree     = '$QE_TASK_CELL_DOFREE'" >> "$outfile"
		fi
		echo ' /' >> "$outfile"
	fi
}

function qe_write_pw_structure (){
	local outfile="$1" i symbol x y z bottom
	qe_ensure_structure_rows || return 1
	echo " CELL_PARAMETERS angstrom" >> "$outfile"
	for ((i=1; i<=3; i++)); do
		read -r x y z <<< "${QE_STRUCT_CELL_LINES[$i]}"
		qe_format_structure_vector 9 || return 1
		printf '     %s    %s    %s\n' "$x" "$y" "$z" >> "$outfile"
	done

	echo " " >> "$outfile"
	echo " ATOMIC_SPECIES" >> "$outfile"
	for ((i=1; i<=ntyp; i++)); do
		echo -e "   ${atmtype[$i]} \t${QE_VALIDATED_SPECIES_MASS[$i]} \t${QE_VALIDATED_SPECIES_PSEUDO[$i]}" >> "$outfile"
	done
	echo " " >> "$outfile"
	echo " ATOMIC_POSITIONS angstrom" >> "$outfile"
	for ((i=1; i<=natm; i++)); do
		IFS=$'\t' read -r symbol x y z bottom <<< "${QE_STRUCT_ATOM_LINES[$i]}"
		qe_format_structure_vector 9 || return 1
		printf '   %2s      %s    %s    %s\n' "$symbol" "$x" "$y" "$z" >> "$outfile"
	done
}

function qe_write_pw_kpoints (){
	local outfile="$1" mesh="$kpmesh" kpath_tmp kpath_err kpath_status
	if [ "$QE_TASK_KPOINTS_KIND" == "bands" ]; then
		echo " " >> "$outfile"
		kpath_tmp="$(mktemp "$PWD/.qbox-kpath.stdout.XXXXXX")" || return 1
		qe_cleanup_register "$kpath_tmp" || {
			rm -f "$kpath_tmp"
			return 1
		}
		kpath_err="$(mktemp "$PWD/.qbox-kpath.stderr.XXXXXX")" || {
			qe_cleanup_unregister "$kpath_tmp"
			rm -f "$kpath_tmp"
			return 1
		}
		qe_cleanup_register "$kpath_err" || {
			qe_cleanup_unregister "$kpath_tmp"
			rm -f "$kpath_tmp" "$kpath_err"
			return 1
		}
		if [ "$band_kpath_mode" == "spacing" ]; then
			qe_embedded_find_path --qe-structure "$QE_STRUCT_TMP" --mode spacing --spacing "$band_kpath_spacing" > "$kpath_tmp" 2> "$kpath_err"
		else
			qe_embedded_find_path --qe-structure "$QE_STRUCT_TMP" --mode fixed --points "$band_kpath_points" > "$kpath_tmp" 2> "$kpath_err"
		fi
		kpath_status=$?
		if [ "$kpath_status" -eq 0 ]; then
			cat "$kpath_tmp" >> "$outfile"
			rm -f "$kpath_tmp" "$kpath_err"
			qe_cleanup_unregister "$kpath_tmp"
			qe_cleanup_unregister "$kpath_err"
			return 0
		fi
		echo " Error: failed to generate K_POINTS path from $QE_STRUCT_TMP." >&2
		cat "$kpath_err" >&2
		rm -f "$kpath_tmp" "$kpath_err"
		qe_cleanup_unregister "$kpath_tmp"
		qe_cleanup_unregister "$kpath_err"
		rm -f "$outfile"
		return 1
	fi
	if [ "$QE_TASK_CALCULATION" = nscf ]; then
		mesh="$nscf_kpmesh"
		printf ' \n\n' >> "$outfile"
	elif [ "$mesh" != gamma ]; then
		echo " " >> "$outfile"
	fi
	qbox_python -m qbox.io.pw_edits --card "$mesh" >> "$outfile"
}

function qe_write_pw_hubbard (){
	local outfile="$1"
	[ "$dftu" = 'DFT+U' ] || [ "$dftu" = 'DFT+U+V' ] || return 0
	printf '%s\n' ' ! qbox HUBBARD template. Replace all <...> fields before running.' \
		' ! Use ATOMIC_SPECIES labels, n/l shells, 1-based site indices and energies in eV.' \
		' HUBBARD {ortho-atomic}' >> "$outfile" || return 1
	if [ "$dftu" == "DFT+U" ]; then
		echo ' U <species>-<nl> <u_value>' >> "$outfile"
	else
		printf '%s\n' ' V <species1>-<nl1> <species1>-<nl1> <site1> <site1> <u_value>' \
			' V <species1>-<nl1> <species2>-<nl2> <site1> <site2> <v_value>' >> "$outfile"
	fi
}

function qe_render_dipole_input (){
	qbox_python -m qbox.io.pw_edits "$1"
}

function qe_generate_pw_input_unsafe (){
	local pwin_nelec pwin_ecutwfc pwin_ecutrho
	if [ "$systype" = "Molecule" ] && [ "$dipcorr" != "None" ]; then
		echo ' 错误：分子孤立边界与表面偶极校正不兼容，请取消表面校正。' >&2
		return 1
	fi
	# Render directly in the requested profile. NSCF is not an SCF run and
	# must not ask for a fixed LSDA constraint just to build an intermediate.
	: > "$QE_TASK_OUTPUT" || return 1
	qe_pwin_refresh_cutoff_values || return 1
	if [ "$pwin_cutoff_level" != ok ]; then printf '%s\n' "$pwin_cutoff_summary" >&2; fi
	if [ "$pwin_cutoff_level" = error ]; then
		if [ "${NONINTERACTIVE_PWIN:-}" = 1 ]; then return 1; fi
		return 125
	fi
	pwin_ecutwfc="$pwin_current_ecutwfc"
	pwin_ecutrho="$pwin_current_ecutrho"
	pwin_nelec="$(qe_estimate_nelec_from_current_pwin_context)" || return 1
	qe_write_pw_control "$QE_TASK_OUTPUT" || return 1
	qe_write_pw_system "$QE_TASK_OUTPUT" "$pwin_nelec" || return $?
	qe_write_pw_electrons "$QE_TASK_OUTPUT" || return 1
	qe_write_pw_ions_cell "$QE_TASK_OUTPUT" || return 1
	qe_write_pw_structure "$QE_TASK_OUTPUT" || return 1
	qe_write_pw_kpoints "$QE_TASK_OUTPUT" || return 1
	qe_write_pw_hubbard "$QE_TASK_OUTPUT" || return 1
	if [ "$dipcorr" = "saw-like potential" ]; then
		qe_atomic_rewrite "$QE_TASK_OUTPUT" qe_render_dipole_input || return 1
	fi
	if [ "$QE_TASK_CALCULATION" = nscf ]; then
		qe_atomic_rewrite "$QE_TASK_OUTPUT" qe_render_nscf_nbnd_update || return 1
		local nscf_recommended_nbnd
		if [ "$nbnd" = Default ]; then
			nscf_recommended_nbnd="$(qbox_python -m qbox.io.nscf recommend "$QE_TASK_OUTPUT" "$pwin_nelec")" || return 1
			qe_set_pw_nbnd_in_file "$QE_TASK_OUTPUT" "$nscf_recommended_nbnd" || return 1
			echo " 已根据估算价电子数 ${pwin_nelec} 为 nscf 计算设置推荐 nbnd = ${nscf_recommended_nbnd}。"
		fi
	fi
	qe_check_generated_pw "$QE_TASK_OUTPUT" "$func" --expected-electrons "$pwin_nelec" --run-root "$pwin_run_root"
}


function qe_generate_pw_input (){
	local output QE_VALIDATED_SPECIES_DIR="" pwin_run_root="$PWD"
	qe_validate_calc_prefix "$prefix" || return 1
	qe_task_profile "$rtask" || return 1
	qe_validate_selected_species "$pseudolib" || return 1
	output="$QE_TASK_OUTPUT"
	qe_generate_in_staging pwin "$output" qe_generate_pw_input_unsafe
}

#--------------------------------- pw.x MD input module----------------------------------------





