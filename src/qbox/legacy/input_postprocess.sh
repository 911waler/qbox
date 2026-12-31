#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

# Resolve paths in the directory where pw.x is launched, not beside the input
# file passed to -in. Keep these values local to each standalone menu.
function qe_post_target (){
    local result
    result="$(qbox_python -m qbox.io.postprocess_inputs target "$1" "${fname1:-}" "${prefix:-}")" || return 1
    IFS=$'\t' read -r post_prefix post_outdir post_source <<< "$result"
}

function qe_post_render (){
    shift  # qe_atomic_rewrite passes the destination first
    qbox_python -m qbox.io.postprocess_inputs "$@"
}

function hpin (){
    local post_prefix post_outdir post_source choice sites number label
    qe_numbered_menu choice 'hp.x 输入（需要未扰动的 DFT+U SCF）' ' 请输入 1、2 或 3。' \
        '计算全部不等价 Hubbard 位点' '预检并按不等价位点分拆计算，最后汇总' '返回' || return $?
    if [ "${choice:-3}" = 3 ]; then qe_request_main_menu; return 0; fi
    qe_post_target hp || return 1
    local -a hp_args=(hp "$post_prefix" "$post_outdir" "$post_source")
    echo ' hp.x 将根据 SCF 的 Hubbard 占据数确定不等价位点。请核对 2 × 2 × 2 的 q 网格是否适用。'
    if [ "$choice" = 1 ]; then
        qe_atomic_rewrite hp.in qe_post_render "${hp_args[@]}" all || return 1
        echo ' 已生成 hp.in，运行 hp.x -in hp.in > hp.out。'
        return 0
    fi
    qe_atomic_rewrite hp.check.in qe_post_render "${hp_args[@]}" check || return 1
    if [ ! -f hp.check.out ]; then
        echo ' 已生成 hp.check.in。请运行 hp.x -in hp.check.in > hp.check.out，然后再次选择 2。'
        return 0
    fi
    sites="$(qbox_python -m qbox.io.postprocess_inputs perturbations "$post_prefix" "$post_outdir" "$post_source")" || {
        echo ' 请运行 hp.x -in hp.check.in > hp.check.out，核实位点后再次选择 2。' >&2
        return 1
    }
    echo ' 本次需分别运行以下输入，请勿混用旧的响应文件。'
    while IFS=$'\t' read -r number label; do
        qe_atomic_rewrite "hp.atom${number}.in" qe_post_render "${hp_args[@]}" "$number" || return 1
        echo "   原子 $number ($label) → hp.atom${number}.in"
    done <<< "$sites"
    qe_atomic_rewrite hp.tot.in qe_post_render "${hp_args[@]}" total || return 1
    echo ' 各位点作业全部成功后，运行 hp.x -in hp.tot.in > hp.tot.out。'
}

#--------------------------------- epsilon.x module----------------------------------------
function epsilonin (){
	local choice value calc_prefix outdir smeartype intersmear intrasmear wmin wmax nbndmin nbndmax nw shift
	local post_prefix post_outdir post_source prompt normalized
	qe_post_target epsilon || return 1
	calc_prefix="$post_prefix"
	outdir="$post_outdir"
	smeartype="gauss"
	intersmear="0.50"
	intrasmear="0.0"
	wmin="0.0"
	wmax="60.0"
	nbndmin="1"
	nbndmax="0"
	nw="2000"
	shift="0.0"

	while true; do
		echo
		qe_menu_read choice 'epsilon.x 输入文件设置' 10 0 \
			' 0) 生成 epsilon.in' \
			" 1) 计算文件前缀：${calc_prefix}" \
			" 2) outdir：${outdir}" \
			" 3) smeartype：${smeartype}（仅 JDOS 使用，eps 忽略）" \
			" 4) 带间跃迁展宽 intersmear：${intersmear} eV" \
			" 5) 带内展宽 intrasmear：${intrasmear} eV" \
			" 6) 能量范围：${wmin} 到 ${wmax} eV" \
			" 7) 能量网格点数 nw：${nw}" \
			" 8) 能带范围：nbndmin=${nbndmin}, nbndmax=${nbndmax}" \
			" 9) 跃迁能平移 shift：${shift} eV" \
			' 10) 返回' || return $?
		case "$choice" in
			"0")
				qe_atomic_rewrite epsilon.in qe_post_render epsilon "$calc_prefix" "$outdir" "$post_source" \
					"$smeartype" "$intersmear" "$intrasmear" "$wmin $wmax" "$nw" "$nbndmin $nbndmax" "$shift" || {
					echo ' 无法生成 epsilon.in，请核对参数和目标文件。' >&2
					return 1
				}
				echo
				echo ' 已生成 epsilon.in。'
				echo ' 参考计算命令：mpirun -np N epsilon.x -in epsilon.in 2>&1 | tee epsilon.out'
				return 0
				;;
			"1")
				qe_read_field value " 请输入计算文件前缀。直接回车使用：${calc_prefix}" "${calc_prefix}" prefix || { [ "$?" = 125 ] && continue; return 1; }
				[ -n "$value" ] && calc_prefix="$value"
				;;
			"2")
				qe_read_field value " 请输入 outdir。直接回车使用：${outdir}" || { [ "$?" = 125 ] && continue; return 1; }
				[ -n "$value" ] && outdir="$value"
				;;
			"3")
				if qe_use_terminal_menu; then
					qe_menu_shortcuts='g=1 l=2' qe_terminal_pick value '展宽函数 smeartype' 0 '' \
						'1) gauss' '2) lorentz' '0) 返回' || return $?
				else
					echo ' 请选择 smeartype：1) gauss  2) lorentz'
					qe_read_choice value '1 2 gauss Gauss lorentz Lorentz' ' 请输入有效选项 1) gauss 或 2) lorentz。' || return 1
				fi
                case "$value" in
					2|lorentz|Lorentz) smeartype="lorentz" ;;
					1|gauss|Gauss) smeartype="gauss" ;;
				esac
				;;
			4|5|6|7|8|9)
				case "$choice" in
					4) prompt="带间展宽 intersmear > 0 (eV)，当前 $intersmear" ;;
					5) prompt="带内展宽 intrasmear ≥ 0 (eV)，当前 $intrasmear" ;;
					6) prompt="wmin wmax (eV)，当前 $wmin $wmax" ;;
					7) prompt="整数网格点数 nw ≥ 2，当前 $nw" ;;
					8) prompt="nbndmin nbndmax（上限 0 表示全部），当前 $nbndmin $nbndmax" ;;
					9) prompt="跃迁能平移 shift (eV)，当前 $shift" ;;
				esac
				while true; do
					qe_read_field value " 请输入 $prompt。回车保留。" || { [ "$?" = 125 ] && break; return 1; }
					[ -n "$value" ] || break
					normalized="$(qbox_python -m qbox.io.postprocess_inputs field "$choice" "$value")" || continue
					case "$choice" in
						4) intersmear="$normalized" ;;
						5) intrasmear="$normalized" ;;
						6) read -r wmin wmax <<< "$normalized" ;;
						7) nw="$normalized" ;;
						8) read -r nbndmin nbndmax <<< "$normalized" ;;
						9) shift="$normalized" ;;
					esac
					break
				done
				;;
			"10")
				if qe_use_terminal_menu; then qe_request_main_menu; fi
				return 0
				;;
			*)
				echo ' 请输入有效编号。'
				;;
		esac
	done
}

#--------------------------------- Dos.x module----------------------------------------
function qe_render_dos_input (){
    local target="$1" mode="$2"
    case "$mode" in tetrahedra|smearing) ;; *) return 1 ;; esac
    qbox_python -m qbox.io.projection_inputs dos-grid "$post_prefix" "$post_outdir" "$mode" || return 1
    echo ' &DOS'
    echo "   prefix          = '${post_prefix}'"
    echo "   outdir          = '${post_outdir}'"
    echo "   bz_sum          = '$mode'"
    if [ "$mode" = smearing ]; then
        echo "   ngauss          = 0"
        echo "   degauss         = 0.01"
    fi
    echo "   DeltaE          = 0.01"
    echo "   Emin            = ${dos_default_emin}"
    echo "   Emax            = ${dos_default_emax}"
    echo "   fildos          = '${post_prefix}.dos'"
    echo ' /'
}

function qe_write_dos_input (){
    qe_atomic_rewrite dos.in qe_render_dos_input "$1"
}

function qe_pick_reference (){
    local rows="$1" row path name directory energy meaning rest picked_row
    local -a candidates=() labels=()
    [ -n "$rows" ] || return 1
    mapfile -t candidates <<< "$rows"
    for row in "${candidates[@]}"; do
        if [ "${selected_reference:-}" = "$row" ]; then return 0; fi
        IFS=$'\t' read -r path name directory energy meaning rest <<< "$row"
        labels+=("${path##*/}  ($meaning $energy eV)  →  $directory/$name.save")
    done
    if (( ${#candidates[@]} == 1 )); then
        selected_reference="${candidates[0]}"
    else
        qe_numbered_menu picked_row '多个参考来源，请指定一份完整作业' ' 请输入有效的日志编号。' \
            "${labels[@]}" '取消' || return $?
        [[ "$picked_row" =~ ^[1-9][0-9]*$ ]] && (( picked_row <= ${#candidates[@]} )) || return 125
        selected_reference="${candidates[picked_row-1]}"
    fi
}

function qe_post_dos_window (){
    local rows selected_reference='' path name directory level meaning rest bounds
    qe_post_target dos || return 1
    rows="$(qbox_python -m qbox.io.postprocess_inputs references dos "$post_source" "$post_prefix" '' . .)" || return 1
    if [ -z "$rows" ]; then
        echo ' 警告：没有可按保存位置核实的参考能，使用绝对能量范围 -20 至 20 eV。' >&2
        window_min=-20
        window_max=20
        return 0
    fi
    qe_pick_reference "$rows" || return $?
    IFS=$'\t' read -r path name directory level meaning rest <<< "$selected_reference"
    if [ "$name" != "$post_prefix" ] || [ "$directory" != "$post_outdir" ]; then
        echo ' PW 输入或保存位置已变化，请重新选择计算。' >&2
        return 1
    fi
    bounds="$(qe_default_dos_energy_window "$post_prefix" "$level")" || return 1
    read -r window_min window_max <<< "$bounds"
    echo " 参考 $path 的 $meaning = $level eV，能量范围为 $window_min 至 $window_max eV。"
}

function dosin (){
local post_prefix post_outdir post_source window_min window_max dos_default_emin dos_default_emax
qe_post_dos_window || return $?
dos_default_emin="$window_min"
dos_default_emax="$window_max"
PS3=''
dosin_array=("非金属/有带隙掺杂体系" "金属/费米面穿过能带掺杂体系" "返回")
while qe_select_label idosin 'dos.x 体系类型' 3 "${dosin_array[@]}"; do
	case $idosin in 
		"非金属/有带隙掺杂体系")
			qe_write_dos_input "tetrahedra"
			return $?
			;;
		"金属/费米面穿过能带掺杂体系")
			qe_write_dos_input "smearing"
			return $?
			;;
		"返回")
			qe_request_main_menu
			return 0
			;;
		*) echo "请输入有效的功能编号..." >&2
			;;
	esac
done
return 1
}
 
#--------------------------------- Projwfc.x module----------------------------------------
function qe_ldos_generate_boxes (){
	qbox_python -m qbox.io.projection_inputs boxes "$1" "$2" "$3" "$4" "$5" "${6:-fixed}" "${@:7}"
}

function qe_render_ldos_info (){
	awk '
		/Program[[:space:]]+PWSCF/ {info=""}
		/Dense|Fermi|FFT dimensions|highest occupied|lowest unoccupied|Gaussian smearing|tetrahedra|\.save/ {info=info $0 "\n"}
		END {printf "%s", info}
	' "$2"
}

function qe_render_ldos_input (){
	echo '! QE 7.5 box LDOS omits USPP/PAW augmentation. The box sum may differ from total DOS.'
	echo '&PROJWFC'
	echo "   prefix        = '${calc_prefix}',"
	echo "   outdir        = '${outdir}',"
	echo "   ngauss        = 0,"
	echo "   degauss       = ${ldos_ry},  ! Ry, ${ldos_ev} eV"
	echo "   Emin          = ${emin},"
	echo "   Emax          = ${emax},"
	echo "   DeltaE        = ${deltae},"
	echo "   lsym          = .true.,"
	echo "   filpdos       = '${calc_prefix}.pdos',"
	echo "   filproj       = '${calc_prefix}.proj',"
	echo "   tdosinboxes   = .true.,"
	echo "   n_proj_boxes  = ${box_count},"
	if [ "$plotboxes" == ".true." ]; then
		echo "   plotboxes     = .true.,"
	fi
	# Workflow generation checks the complete candidate against NSCF once.
	local -a target_args=()
	if [ "$reference_kind" != workflow ]; then
		target_args=("$calc_prefix" "$gen_dir/$outdir" "$emin" "$emax" "$deltae" "$ldos_ry")
	fi
	qe_ldos_generate_boxes "$axis" "$xgrid" "$ygrid" "$zgrid" "$det" "$det_mode" "${target_args[@]}" || return 1
	echo ' /'
	echo "! qbox-window emin $emin -${width#+}"
	echo "! qbox-window emax $emax ${width#+}"
}

function qe_generate_ldos_input (){
	local gen_mode gen_dir outdir calc_prefix fermi_energy xgrid ygrid zgrid
	local axis axis_grid det_choice1 det_choice2 det_choice3 det="" width emin emax delta_label deltae
	local det_mode=auto det_choices
	local choice value output_file info_file box_count calc_command reference_out run_note reference_search_dir display_reference_path plotboxes
	local ldos_width ldos_ry ldos_ev ldos_bounds
	local prefix_override='' identity_error='' selected_reference='' rows reference_kind=ldos reference_level=''
	local -a reference_args
	if [ "${FUNCNAME[1]:-}" = run_qe_ldos_calculation ]; then reference_kind=workflow; fi
	calc_prefix=''

	if [ "$reference_kind" != workflow ] && [ "${PWD##*/}" == LDOS ]; then
		gen_mode="current"
	else
		gen_mode="ldosdir"
	fi
	axis="z"
	width="5"
	delta_label="中等"
	deltae="0.01"
	plotboxes=".true."
	ldos_width="$(qbox_python -m qbox.io.projection_inputs broadening)" || return 1
	read -r ldos_ry ldos_ev <<< "$ldos_width"

	while true; do
		if [ "$gen_mode" == "ldosdir" ]; then
			gen_dir="LDOS"
			reference_search_dir="."
			run_note="计算时在 LDOS/ 内运行"
		else
			gen_dir="."
			if [ "`basename "$PWD"`" == "LDOS" ]; then
				reference_search_dir=".."
				run_note="计算时在当前 LDOS 目录内运行"
			else
				reference_search_dir="."
				run_note="计算时在当前目录运行"
			fi
		fi

		reference_args=(references "$reference_kind" "${fname1:-}" "${prefix:-}" "$prefix_override" "$reference_search_dir" "$gen_dir")
		rows="$(qbox_python -m qbox.io.postprocess_inputs "${reference_args[@]}")" || return 1
		if [ -n "$rows" ]; then
			qe_pick_reference "$rows" || return $?
			IFS=$'\t' read -r reference_out calc_prefix outdir fermi_energy reference_level \
				xgrid ygrid zgrid <<< "$selected_reference"
			display_reference_path="$reference_out"
			identity_error=''
		else
			identity_error='未找到同时匹配前缀、保存目录和完整 FFT/参考能的作业，请核实 PW 输入和对应日志。'
			selected_reference=''
			reference_out=''
			display_reference_path='未匹配'
			calc_prefix="$prefix_override"
			outdir='未匹配'
			reference_level=''
			fermi_energy=''
			xgrid=''
			ygrid=''
			zgrid=''
			det=''
		fi

		case "$axis" in
			x) axis_grid="$xgrid" ;;
			y) axis_grid="$ygrid" ;;
			*) axis_grid="$zgrid" ;;
		esac
		if [ -n "$axis_grid" ]; then
			det_choices="$(qbox_python -m qbox.io.projection_inputs choices "$axis_grid")" || return 1
			read -r det_choice1 det_choice2 det_choice3 <<< "$det_choices"
			if [ "$det_mode" = full ] && [ -n "$det" ]; then
				det="$axis_grid"
			elif [ -z "$det" ] || [[ " $det_choices " != *" $det "* ]]; then
				[ -z "$det" ] || echo " FFT 网格已变化，重新自动选择 det=$det_choice1。" >&2
				det="$det_choice1"
				det_mode=auto
			fi
			box_count=$((axis_grid / det))
		else
			det_choice1=""
			det_choice2=""
			det_choice3=""
			box_count=""
		fi

		emin=""
		emax=""
		if [ -n "$fermi_energy" ] && ldos_bounds="$(qbox_python -m qbox.io.projection_inputs ldos-window "$fermi_energy" "$width")"; then
			read -r emin emax <<< "$ldos_bounds"
		fi

		echo
		qe_menu_timeout="${QE_LDOS_AUTO_GENERATE_TIMEOUT:-}" qe_menu_read choice "LDOS 输入文件设置${identity_error:+   $identity_error}" 9 0 \
			" 0) 生成 ldos.in" \
			" 1) 生成位置：$([ "$gen_mode" == "ldosdir" ] && echo "LDOS/ldos.in" || echo "./ldos.in")" \
			" 2) 计算文件前缀：${calc_prefix:-未设置}" \
			" 3) outdir：${outdir}，参考：${display_reference_path}" \
			" 4) LDOS 分层方向：${axis}（x/y/z 对应晶格 a₁/a₂/a₃ 的分数坐标）" \
			" 5) det：${det:-未设置}，分箱数：${box_count:-未设置}" \
			" 6) 能量范围：${reference_level:-参考能} ± ${width} eV" \
			" 7) DeltaE：${delta_label} (${deltae} eV)" \
			" 8) 输出 box 可视化文件：$([ "$plotboxes" == ".true." ] && echo "是" || echo "否")" \
			" 10) LDOS 高斯展宽 degauss：$ldos_ry Ry（$ldos_ev eV）" \
			' 9) 返回' || return $?
		QE_LDOS_AUTO_GENERATE_TIMEOUT=""
		case "$choice" in
			"0")
				if [ -n "$identity_error" ]; then
					echo " 错误：${identity_error}" >&2
					continue
				fi
				if [ -z "$calc_prefix" ]; then
					echo ' 错误：计算文件前缀未设置。'
					continue
				fi
				if [ -z "$reference_out" ] || [ ! -f "$reference_out" ]; then
					echo " 错误：未找到 nscf.out、*nscf.out、scf.out 或 *scf.out。"
					continue
				fi
				if [ -z "$xgrid" ] || [ -z "$fermi_energy" ]; then
					echo " 错误：未能从 ${reference_out} 读取 FFT 网格或 Fermi level。"
					continue
				fi
				if [ -z "$emin" ] || [ -z "$emax" ]; then
					echo ' 无法生成有效能量范围，请用 6 调整。' >&2
					continue
				fi
				if [ -z "$det" ]; then
					echo ' 错误：det 未设置。'
					continue
				fi
				rows="$(qbox_python -m qbox.io.postprocess_inputs "${reference_args[@]}")" || return 1
				if ! grep -Fqx -- "$selected_reference" <<< "$rows"; then
					echo ' 参考日志或输入在设置期间已变化，请重新选择。' >&2
					selected_reference=''
					det=''
					continue
				fi
				mkdir -p "$gen_dir" || return 1
				output_file="${gen_dir}/ldos.in"
				info_file="${gen_dir}/info_ldos"
				if [ "$reference_kind" = workflow ]; then
					qe_refresh_calculation_input projection_changed "$output_file" qe_render_new_projection_input \
						"$fname1" ldos qe_render_ldos_input || return 1
				else
					qe_atomic_rewrite "$output_file" qe_render_ldos_input || return 1
				fi
				qe_atomic_rewrite "$info_file" qe_render_ldos_info "$reference_out" || return 1
				echo
				echo " 已生成：${output_file}"
				echo " 已生成：${info_file}"
				echo " LDOS 高斯展宽为 $ldos_ry Ry（$ldos_ev eV），带隙附近可能出现拖尾。改用四面体 NSCF 仍会保留此展宽。"
				if [ "$gen_dir" == "." ]; then
					calc_command="mpirun -np N projwfc.x -in ldos.in 2>&1 | tee ldos.out"
				else
					calc_command="cd LDOS && mpirun -np N projwfc.x -in ldos.in 2>&1 | tee ldos.out"
				fi
				echo " 参考计算命令：${calc_command}"
				return 0
				;;
			"1")
				echo
				if [ "$reference_kind" = workflow ]; then
					echo ' 自动 LDOS 流程固定在 LDOS/ 中生成并执行投影。' >&2
					continue
				fi
				echo ' 当前设置：'
				if [ "$gen_mode" == "ldosdir" ]; then
					echo " 生成位置：LDOS/ldos.in"
					echo " ${run_note}"
					echo " ldos.in 中 outdir 将使用：${outdir}"
				else
					echo " 生成位置：当前目录 ./ldos.in"
					echo " ${run_note}"
					echo " ldos.in 中 outdir 将使用：${outdir}"
				fi
				if qe_use_terminal_menu; then
					qe_terminal_pick value "LDOS 生成位置（当前 $gen_dir）" 2 1 \
						'1) 切换当前目录与 LDOS 子目录' '2) 保留原设置' || return $?
					[ "$value" = 1 ] || continue
				else
					echo ' 按回车切换生成位置。'
					read -r value || return 1
				fi
				if [ "$gen_mode" == "ldosdir" ]; then
					gen_mode="current"
				else
					gen_mode="ldosdir"
				fi
				det=""
				;;
			"2")
				echo
				if [ "$reference_kind" = workflow ]; then
					echo ' 自动 LDOS 使用本轮 NSCF 的前缀和 nscf.out。' >&2
					continue
				fi
				qe_read_field value " 请输入计算文件前缀。直接回车使用：${calc_prefix}" "${calc_prefix}" prefix || { [ "$?" = 125 ] && continue; return 1; }
				if [ -n "$value" ]; then
					calc_prefix="$value"
					prefix_override="$value"
					selected_reference=''
					det=''
				fi
				;;
			"3")
				echo
				echo " 当前 outdir：${outdir}"
				echo " 当前参考输出：$display_reference_path"
				echo ' outdir 按 PW 启动目录和生成位置换算。若有多个匹配日志，将重新显示候选。'
				selected_reference=''
				det=''
				;;
			"4")
				echo
				if [ -n "$xgrid" ]; then
					echo " 已读取 FFT 网格：X=${xgrid}, Y=${ygrid}, Z=${zgrid}"
				else
					echo ' 未读取到 FFT 网格，请确认已存在 nscf.out、*nscf.out、scf.out 或 *scf.out。'
				fi
				echo " 当前参考输出：${display_reference_path}"
				qe_menu_shortcuts='x=1 y=2 z=3' qe_menu_read value 'LDOS 分层方向' 0 3 \
					'1) x' '2) y' '3) z' '0) 返回' || return $?
				[ "$value" = 0 ] && continue
				case "$value" in
					1|x|X) axis="x" ;;
					2|y|Y) axis="y" ;;
					3|z|Z|"") axis="z" ;;
					*) echo ' 无效方向，保持原设置。' ;;
				esac
				det=""
				;;
			"5")
				echo
				if [ -z "$det_choice1" ]; then
					echo ' 未读取到 FFT 网格，无法设置 det。'
				else
					echo " 当前分层方向：${axis}"
					echo " 当前方向 FFT 网格点数：${axis_grid}"
					echo " 当前 det：${det}，box 数：${box_count}"
					local -a det_rows=("1) $det_choice1")
					[ -z "$det_choice2" ] || det_rows+=("2) $det_choice2")
					[ -z "$det_choice3" ] || det_rows+=("3) $det_choice3")
					[[ " $det_choices " == *" $axis_grid "* ]] || det_rows+=("4) $axis_grid（全空间单箱）")
					qe_menu_read value "det   $axis 方向 FFT 网格 $axis_grid，当前 $det" 0 1 \
						"${det_rows[@]}" '0) 返回' || return $?
					case "$value" in
						0) continue ;;
						1|"") det="$det_choice1"; det_mode=fixed ;;
						2) if [ -n "$det_choice2" ]; then det="$det_choice2"; det_mode=fixed; fi ;;
						3) if [ -n "$det_choice3" ]; then det="$det_choice3"; det_mode=fixed; fi ;;
						4) det="$axis_grid"; det_mode=full ;;
						*) echo ' 无效 det 选项，保持原设置。' ;;
					esac
				fi
				;;
			"6")
				echo
				if [ -n "$fermi_energy" ]; then
					echo " 已读取能量参考：${fermi_energy} eV"
					echo " 当前能量范围：${emin} 到 ${emax} eV"
					echo " 当前参考输出：${display_reference_path}"
					echo " 分箱 LDOS 另用高斯展宽 $ldos_ev eV，可用 10 调整。"
				else
					echo ' 未读取到 Fermi level，请确认 nscf.out、*nscf.out、scf.out 或 *scf.out 中包含 Fermi 信息。'
				fi
				qe_read_field value " 请输入参考能两侧的能量宽度，单位 eV。直接回车使用：${width}" || { [ "$?" = 125 ] && continue; return 1; }
				if echo "$value" | awk 'NF==1 && $1 ~ /^[-+]?[0-9]*\.?[0-9]+$/ && $1 > 0 {exit 0} {exit 1}'; then
					width="$value"
				elif [ -n "$value" ]; then
					echo ' 无效宽度，保持原设置。'
				fi
				;;
			"7")
				echo
				echo ' DeltaE 控制能量网格间隔；间隔越小，曲线越细、文件越大、projwfc.x 输出越慢。'
				qe_menu_read value 'DeltaE 能量网格间隔' 0 3 \
					'  1) 粗糙 0.02 eV，适合快速预览' \
					'  2) 中等 0.01 eV，平衡文件大小和分辨率' \
					'  3) 精细 0.005 eV，适合最终出图或细节检查' \
					'  0) 返回' || return $?
				[ "$value" = 0 ] && continue
				case "$value" in
					1) delta_label="粗糙"; deltae="0.02" ;;
					2) delta_label="中等"; deltae="0.01" ;;
					3|"") delta_label="精细"; deltae="0.005" ;;
					*) echo ' 无效选项，保持原设置。' ;;
				esac
				;;
			"8")
				echo
				echo ' 开启后，projwfc.x 会把每个 LDOS box 写成 XSF 3D datagrid 文件：'
				echo '  - box 内部网格点的值为 1.0'
				echo '  - box 外部网格点的值为 0.0'
				echo '  - 可以用 VESTA、XCrySDen 等软件打开，用 0.5 等值面检查 box 是否覆盖了预期空间区域'
				echo " 当前设置：$([ "$plotboxes" == ".true." ] && echo "开启" || echo "关闭")"
				if qe_use_terminal_menu; then
					qe_terminal_pick value "切换 box 可视化输出（当前 $plotboxes）" 2 1 \
						'1) 切换' '2) 保留当前设置' || return $?
					[ "$value" = 1 ] || continue
				else
					echo ' 按回车切换是否输出 box 可视化文件。'
					read -r value || return 1
				fi
				if [ "$plotboxes" == ".true." ]; then
					plotboxes=".false."
				else
					plotboxes=".true."
				fi
				;;
			"9")
				[ "$reference_kind" != workflow ] || return 125
				if qe_use_terminal_menu && [ "${action_id:-}" = 5 ]; then
					qe_request_main_menu
				fi
				return 0
				;;
			"10")
				qe_read_field value " LDOS 高斯展宽 degauss（正数，Ry），回车保留 $ldos_ry。四面体 NSCF 也需要展宽。" || { [ "$?" = 125 ] && continue; return 1; }
				[ -n "$value" ] || continue
				ldos_width="$(qbox_python -m qbox.io.projection_inputs broadening "$value")" || continue
				read -r ldos_ry ldos_ev <<< "$ldos_width"
				;;
			*)
				echo ' 请输入有效编号。'
				;;
		esac
	done
}

function qe_render_pdos_input (){
    local target="$1" mode="$2" degauss=0 deltae=0.01
    case "$mode" in tetrahedra|smearing) ;; *) return 1 ;; esac
    [ "$mode" != smearing ] || degauss=0.01
    qbox_python -m qbox.io.projection_inputs pdos-grid "$post_prefix" "$post_outdir" \
        "$pdos_default_emin" "$pdos_default_emax" "$deltae" "$degauss" || return 1
    echo '&PROJWFC'
    echo "   prefix          = '${post_prefix}'"
    echo "   outdir          = '${post_outdir}'"
    echo "   filpdos         = 'pdos.dat'"
    if [ "$mode" = smearing ]; then
        echo "   ngauss          = 0"
        echo "   degauss         = $degauss"
    fi
    echo "   DeltaE          = $deltae"
    echo "   Emin            = ${pdos_default_emin}"
    echo "   Emax            = ${pdos_default_emax}"
    echo ' /'
    echo "! qbox-window emin $pdos_default_emin -10"
    echo "! qbox-window emax $pdos_default_emax 10"
}

function qe_generate_pdos_input (){
    local post_prefix post_outdir post_source window_min window_max pdos_default_emin pdos_default_emax choice
    qe_post_dos_window || return $?
    pdos_default_emin="$window_min"
    pdos_default_emax="$window_max"
    qe_numbered_menu choice 'PDOS 体系类型' ' 请输入有效编号 1、2 或 3。' \
        '沿用 PW 积分设置（固定占据按 DeltaE 高斯展宽）' '高斯展宽 0.01 Ry' 返回 || return $?
    choice="${choice:-3}"
    case "$choice" in
        1) qe_atomic_rewrite pdos.in qe_render_pdos_input tetrahedra ;;
        2) qe_atomic_rewrite pdos.in qe_render_pdos_input smearing ;;
        3) qe_request_main_menu; return 0 ;;
    esac
}

function projwfcin (){
echo
qe_numbered_menu projwfc_input_type '请选择 projwfc.x 输入文件类型：' ' 请输入 1、2 或 3。' \
    'PDOS 输入文件' 'LDOS 输入文件' 返回 || return $?
projwfc_input_type="${projwfc_input_type:-3}"

case "$projwfc_input_type" in
	"1")
		qe_generate_pdos_input
		;;
	"2")
		qe_generate_ldos_input
		;;
	"3")
		qe_request_main_menu
		return 0
		;;
esac
}
 
#--------------------------------- PP.x module----------------------------------------
function ppin (){
    local post_prefix post_outdir post_source choice name kpoints bands direction height bias sampling limits
    local spin_mode component blocked id allowed='' title='pp.x 后处理类型（1–9 输出 cube，10 输出二维 gnuplot 数据）'
    local -a names=('' chgden spinden elf defden esp rdg sign_lambda2_rho dori orb stm)
    local -a labels=('' '电荷密度' '自旋密度' 'ELF' '差分电荷密度（减去原子密度叠加）' '静电势 ESP'
                     'RDG' 'Sign(lambda2)rho' 'DORI' '绘制轨道密度 |psi|²' 'STM')
    local -a args=() rows=()
    blocked="$(qbox_python -m qbox.io.postprocess_inputs pp-unavailable "${fname1:-}" "${prefix:-}")" || return 1
    if [ -n "$blocked" ]; then title='pp.x 后处理类型（非共线，已隐藏 QE 7.5 不支持的选项）'; fi
    for ((id=1; id<${#names[@]}; ++id)); do
        [[ " $blocked " == *" ${names[id]} "* ]] && continue
        rows+=("$id) ${labels[id]}")
        allowed+=" $id"
    done
    rows+=('11) 返回')
    if qe_use_terminal_menu; then
        qe_terminal_pick choice "$title" 11 1 "${rows[@]}" || return $?
    else
        printf '%s\n' "$title" "${rows[@]}"
        qe_read_choice choice "$allowed 11" ' 请输入菜单中可用的编号。' || return $?
    fi
    if [ "${choice:-11}" = 11 ]; then qe_request_main_menu; return 0; fi
    name="${names[choice]}"
    qe_post_target pp || return 1
    case "$name" in
        spinden)
            spin_mode="$(qbox_python -m qbox.io.postprocess_inputs spin "$post_prefix" "$post_outdir" "$post_source")" || return 1
            if [ "$spin_mode" = noncolin ]; then
                qe_numbered_menu component '非共线磁化密度（笛卡尔坐标）' ' 请输入有效编号。' \
                    '磁化模长 |m|' 'x 分量 mx' 'y 分量 my' 'z 分量 mz' '返回' || return $?
                if [ "$component" = 5 ]; then qe_request_main_menu; return 0; fi
                args=("$((component - 1))")
            fi
            ;;
        orb)
            limits="$(qbox_python -m qbox.io.postprocess_inputs limits "$post_prefix" "$post_outdir" "$post_source")" || return 1
            qe_read_field kpoints " $limits。请输入 k 点编号或首末两个编号。" || return $?
            qe_read_field bands " $limits。请输入能带编号或首末两个编号。" || return $?
            args=("$kpoints" "$bands")
            ;;
        stm)
            qe_read_field direction ' 表面外法向沿哪条倒格矢？请输入 1、2、3 或对应负数。' || return $?
            qe_read_field height ' 针尖距最外原子平面的垂直高度（Å），按最大层间隙识别真空。' || return $?
            qe_read_field bias ' 样品偏压（eV），正值选参考能上方，负值选下方。展宽占据用费米能，其他情况由 QE 重建带隙中心。' || return $?
            qe_read_field sampling ' 正交矩形扫描网格 nx ny，两个整数均至少为 2。' || return $?
            args=("$direction" "$height" "$bias" "$sampling")
            ;;
    esac
    qe_atomic_rewrite "$name.pp.in" qe_post_render pp "$post_prefix" "$post_outdir" "$post_source" "$name" "${args[@]}" || return 1
    echo " 已生成 $name.pp.in。运行 pp.x -in $name.pp.in > $name.pp.out。"
    if [ "$name" = stm ]; then echo ' stm.gnu 的前两列为沿 e1、e2 的距离（bohr），第三列为 STM 信号。'; fi
}

#--------------------------------- Bands.x module----------------------------------------
function qe_bandin_menu (){
    qe_rows=()
	qe_menu_row " 0) 立即生成 bands.x 输入文件"
	qe_menu_row " 1) 设置 lsym，当前：.${bands_lsym}."
	qe_menu_row " 2) 返回"
}
function qe_render_bands_input (){
	cat <<EOF
&BANDS
   prefix          = '${post_prefix}'
   outdir          = '${post_outdir}'
   filband         = 'bands.dat'
   lsym            = .${bands_lsym}.
 /
EOF
}

function bandin (){
    local -a qe_rows=()
local bands_lsym bands_arg bands_lsym_choice
local post_prefix post_outdir post_source channels pw_input
bands_lsym="${QE_BANDIN_DEFAULT_LSYM:-false}"
case "$bands_lsym" in
	true|false) ;;
	.true.) bands_lsym='true' ;;
	.false.) bands_lsym='false' ;;
	*) bands_lsym='false' ;;
esac


if [ "$QE_BANDIN_COMPACT" != "1" ]; then
	echo " * 非共线或非磁性运行示例：mpirun -np 6 bands.x -i bands.in > bands.out"
	echo " * lsym=.false. 会保持输入 K 路径顺序，适合常规能带绘图和有效质量分析。"
	echo " * lsym=.true. 会让 bands.x 使用小群对称性分析能带。"
	echo
	qe_bandin_menu
	qe_read_page bands_arg "bands.x   $prefix" 2 || return 1
	while [ "$bands_arg" != "0" ]; do
		case "$bands_arg" in
			1)
				PS3=''
				bands_lsym_array=("保持 lsym=.false.（推荐用于常规能带路径）" "开启 lsym=.true.（对称性分析）")
				while qe_select_label bands_lsym_choice 'bands.x 对称性分析' '' "${bands_lsym_array[@]}"; do
					case $bands_lsym_choice in
						"保持 lsym=.false."*) bands_lsym='false'; break ;;
						"开启 lsym=.true."*) bands_lsym='true'; break ;;
						*) echo "请输入有效的功能编号..." >&2 ;;
					esac
				done
				;;
			2)
				if qe_use_terminal_menu && [ "${action_id:-}" = 7 ]; then
					qe_request_main_menu
					return 0
				fi
				return 1
				;;
			*)
				echo "请输入有效的功能编号..."
				;;
		esac
		qe_bandin_menu
		qe_read_page bands_arg "bands.x   $prefix" 2 || return 1
	done
fi

case "${FUNCNAME[1]:-}" in
	qe_ensure_band_inputs)
		# Task 13 launches both PW and bands.x from the project root.
		pw_input="BAND/${prefix}.bands.in"
		[ -f "$pw_input" ] || pw_input="BAND/${prefix}.band.in"
		;;
	qe_prepare_em_source_inputs) pw_input="${prefix}.bands.in" ;;
	*) pw_input="${fname1:-}" ;;
esac
fname1="$pw_input" qe_post_target bands || return 1
qe_atomic_rewrite bands.in qe_render_bands_input || return 1
# Task 13 moves the template to BAND/ and sets filband before splitting channels.
[ "${FUNCNAME[1]:-}" != qe_ensure_band_inputs ] || return 0
if [ -n "$post_source" ]; then
	channels=$(qbox_python -m qbox.io.band_sources prepare "$post_source" bands.in) || return 1
	if [ "$channels" = 'bands.up bands.down' ]; then
		echo ' 共线双自旋：请分别运行 bands.up.in 和 bands.down.in。bands.in 仅为模板。'
	fi
else
	echo ' 未找到 PW 输入，暂时仅生成 bands.in 模板；共线双自旋需要分别指定 spin_component=1 和 2。'
fi
}
 
 
 
 
 
#--------------------------------- post processing ----------------------------------------
