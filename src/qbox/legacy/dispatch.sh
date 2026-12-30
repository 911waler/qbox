#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function main_menu (){
    qbox_python -m qbox.registry --menu
}

function qe_calc_prefix_from_path (){
    local path="${1-}" base
    [ -n "$path" ] || { echo ' 错误：输入路径不能为空。' >&2; return 1; }
    base="${path##*/}"
    case "$base" in
        *.vcrelax.in) base="${base%.vcrelax.in}" ;;
        *.relax.in) base="${base%.relax.in}" ;;
        *.nscf.in) base="${base%.nscf.in}" ;;
        *.bands.in) base="${base%.bands.in}" ;;
        *.band.in) base="${base%.band.in}" ;;
        *.scf.in) base="${base%.scf.in}" ;;
        *.in) base="${base%.in}" ;;
        *.[cC][iI][fF]) base="${base%.[cC][iI][fF]}" ;;
        *.[vV][aA][sS][pP]) base="${base%.[vV][aA][sS][pP]}" ;;
        *.gjf) base="${base%.gjf}" ;;
        *.xyz) base="${base%.xyz}" ;;
        *.pdb) base="${base%.pdb}" ;;
        *.*) base="${base%.*}" ;;
    esac
    [ -n "$base" ] && [ "$base" != '.' ] && [ "$base" != '..' ] || {
        echo " 错误：无法从 '$path' 得到有效前缀。" >&2
        return 1
    }
    printf '%s\n' "$base"
}

function qe_set_input_path (){
    fname1="${1-}"
    if [ -n "$fname1" ]; then
        prefix="$(qe_calc_prefix_from_path "$fname1")" || return 1
    else
        prefix=''
    fi
}

 
fname1=''
fname2=''
fname3=''
prefix=''
#####################################################################################################################
 
 
 
qbox_find_multiwfn() {
    local command_path
    if [ -n "${QBOX_MULTIWFN_HOME:-}" ] && [ -x "$QBOX_MULTIWFN_HOME/Multiwfn" ]; then
        command_path="$QBOX_MULTIWFN_HOME/Multiwfn"
    else
        command_path="$(command -v Multiwfn 2>/dev/null)" || return 1
    fi
    # Resolve filesystem commands before a caller enters its private working
    # directory. Keep shell functions usable by embedders and legacy shims.
    if [[ "$command_path" != /* ]] && ! declare -F "$command_path" >/dev/null; then
        command_path="$PWD/$command_path"
    fi
    printf '%s\n' "$command_path"
}

qbox_multiwfn() {
    local command_path
    command_path="$(qbox_find_multiwfn)" || {
        echo '错误：未找到 Multiwfn，请设置 QBOX_MULTIWFN_HOME 或将 Multiwfn 加入 PATH。' >&2
        return 1
    }
    "$command_path" "$@"
}

require_multiwfn() {
    qbox_find_multiwfn >/dev/null || {
        echo '错误：未找到 Multiwfn，请设置 QBOX_MULTIWFN_HOME 或将 Multiwfn 加入 PATH。' >&2
        return 1
    }
}

qbox_python() {
    if [ -z "${QBOX_PYTHON:-}" ] || [ ! -x "$QBOX_PYTHON" ]; then
        echo '错误：Python 环境不可用，请设置 QBOX_PYTHON。' >&2
        return 1
    fi
    if [ -n "${_QBOX_OFFLINE_ROOT:-}" ]; then
        local offline_root expected_python configured_python
        offline_root="$(readlink -f -- "$_QBOX_OFFLINE_ROOT" 2>/dev/null || true)"
        expected_python="$offline_root/python/bin/python3"
        configured_python="$(readlink -f -- "$QBOX_PYTHON" 2>/dev/null || true)"
        if [ -z "$offline_root" ] || [ "$offline_root" != "$_QBOX_OFFLINE_ROOT" ] ||
           [ "$configured_python" != "$(readlink -f -- "$expected_python" 2>/dev/null)" ]; then
            echo '错误：QBOX_PYTHON 未指向当前离线版本，请先执行 unset QBOX_PYTHON。' >&2
            return 1
        fi
        "$QBOX_PYTHON" -I -B "$@"
        return $?
    fi
    "$QBOX_PYTHON" "$@"
}

function qe_read_choice (){
	local output_var="$1" allowed="$2" invalid_message="$3" input_value allowed_choice
	[[ "$output_var" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || return 2
	while true; do
		if ! IFS=$' \t' read -r input_value; then
			return 1
		fi
		for allowed_choice in $allowed; do
			if [ "$input_value" = "$allowed_choice" ]; then
				printf -v "$output_var" '%s' "$input_value"
				return 0
			fi
		done
		echo "$invalid_message" >&2
	done
}

# A redirected stream must keep the historical line-oriented protocol.
function qe_use_terminal_menu (){
    [[ -t 0 && "${qe_menu_terminal:-}" != 0 && ( -t 1 || "${qe_menu_terminal:-}" == 1 ) && -t 2 && -n "${TERM:-}" && "$TERM" != dumb && "${QBOX_MENU:-}" != plain ]]
}

# Free-form answers share the menu renderer. The caller can use the status
# (125 for Esc) even when the answer is captured in a command substitution.
function qe_read_field (){
    local field_dest="$1" field_prompt="$2" field_default="${3-}" field_kind="${4:-text}" field_answer
    if qe_use_terminal_menu; then
        field_answer="$(qbox_python -m qbox.terminal_menu --field "$field_prompt" "$field_default" "$field_kind")" || return $?
        printf -v "$field_dest" '%s' "$field_answer"
    else
        echo "$field_prompt"
        if [ "$field_kind" = "optional" ]; then
            read -r "$field_dest" || printf -v "$field_dest" '%s' ''
        else
            read -r "$field_dest"
        fi
    fi
}

# Each parameter page builds its rows in the scope of the calling workflow.
function qe_menu_row (){
    qe_rows+=("$1")
    if ! qe_use_terminal_menu; then printf '%s\n' "$1"; fi
}

function qe_read_page (){
    if qe_use_terminal_menu; then
        qe_menu_timeout="${QBOX_INPUT_MENU_TIMEOUT:-}" qe_terminal_pick "$1" "$2" "$3" 0 "${qe_rows[@]}"
    else
        qe_read_choice_with_timeout "$1" 0
    fi
}

# Rows carry their original IDs, including 0, gaps, and task-dependent entries.
# An absent back ID cancels the calling operation without choosing a default.
function qe_terminal_pick (){
    local dest="$1" title="$2" back="$3" initial="$4" picked
    [[ "$dest" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || return 2
    shift 4
    picked="$(qbox_python -m qbox.terminal_menu --rows "$title" "$back" "$initial" \
        "${qe_menu_timeout:-}" "${qe_menu_shortcuts:-}" "$@")" || return $?
    [ -n "$picked" ] || return 125
    printf -v "$dest" '%s' "$picked"
}

function qe_menu_read (){
    local dest="$1" title="$2" back="$3" initial="$4"
    shift 4
    if qe_use_terminal_menu; then
        qe_terminal_pick "$dest" "$title" "$back" "$initial" "$@"
    else
        printf '%s\n' "$title" "$@"
        if [ -n "${qe_menu_timeout:-}" ]; then
            QBOX_INPUT_MENU_TIMEOUT="$qe_menu_timeout" qe_read_choice_with_timeout "$dest" "$initial"
        else
            read -r "$dest"
        fi
    fi
}

# Preserve Bash select's labels and plain-mode input, including errors and EOF.
function qe_select_label (){
    local dest="$1" title="$2" back="$3" item index=0 picked_id
    local -a rows=()
    shift 3
    if qe_use_terminal_menu; then
        for item in "$@"; do
            index=$((index + 1))
            rows+=("$index) $item")
        done
        qe_terminal_pick picked_id "$title" "$back" '' "${rows[@]}" || return $?
        item="${!picked_id}"
    else
        select item in "$@"; do
            [ -n "$item" ] && break
            echo '请输入有效的功能编号...' >&2
        done
        [ -n "$item" ] || return 1
    fi
    printf -v "$dest" '%s' "$item"
}

# Numbered choices start at 1. An empty selection means the user cancelled.
function qe_numbered_menu (){
    local dest="$1" title="$2" invalid="$3" picked label allowed='' index=0
    [[ "$dest" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || return 2
    shift 3
    if qe_use_terminal_menu; then
        picked="$(qbox_python -m qbox.terminal_menu "$title" "$@")" || return $?
    else
        printf '%s\n' "$title"
        for label in "$@"; do
            index=$((index + 1))
            allowed+=" $index"
            printf '  %d) %s\n' "$index" "$label"
        done
        qe_read_choice picked "$allowed" "$invalid" || return 1
    fi
    printf -v "$dest" '%s' "$picked"
}

function qe_prompt_yes_no (){
	local output_var="$1" question="$2" no_label="$3" yes_label="$4" selected_choice
	if qe_use_terminal_menu; then
		qe_terminal_pick selected_choice "$question" '' 1 "1) $no_label" "2) $yes_label" || return $?
	else
		echo >&2
		echo "$question" >&2
		echo "  1) $no_label" >&2
		echo "  2) $yes_label" >&2
		qe_read_choice selected_choice '1 2' ' 请输入 1 或 2。' || return 1
	fi
	if [ "$selected_choice" = 2 ]; then
		printf -v "$output_var" '%s' yes
	else
		printf -v "$output_var" '%s' no
	fi
}

function qe_request_main_menu (){
	QE_RETURN_TO_MAIN=1
	return 0
}

function qe_invocation_action_id (){
	local arg1="${1-}" arg2="${2-}" arg3="${3-}" action_id
	if [ -n "${QBOX_TASK_ID:-}" ]; then
		qe_action_handler "$QBOX_TASK_ID" >/dev/null || return 1
		printf '%s\n' "$QBOX_TASK_ID"
		return 0
	fi
	if [ -f "$arg1" ] && [ -f "$arg2" ] && [ -f "$arg3" ]; then
		printf '%s\n' 1
		return 0
	fi
	for action_id in {9..41}; do
		if [ "$arg1" = "$action_id" ] || [ "$arg2" = "$action_id" ] ||
			{ [ "$action_id" = 36 ] && [ "$arg3" = "$action_id" ]; }; then
			printf '%s\n' "$action_id"
			return 0
		fi
	done
	case "$arg2" in
		00|0250|0260|0230|0240)
			printf '%s\n' 0
			return 0
			;;
		7)
			printf '%s\n' 7
			return 0
			;;
	esac
	return 1
}

function qe_prepare_invocation (){
	local direct_action
	if [ "${QE_INVOCATION_PREPARED:-0}" = 1 ]; then
		NONINTERACTIVE_PWIN=''
		PRESET_RTASK=''
		DIRECT_BANDIN=''
	fi
	fname1="${1-}"		# 当输入命令为 qbox structure.cif/.vasp 时保存第一个文件名
	fname2="${2-}"
	fname3="${3-}"
	prefix=''
	QE_INVOCATION_ARG1="$fname1"
	QE_INVOCATION_ARG2="$fname2"
	QE_INVOCATION_ARG3="$fname3"
	QE_INVOCATION_PREPARED=1
	QE_DIRECT_ACTION=''
	if [ -n "$fname1" ]; then
		prefix="$(qe_calc_prefix_from_path "$fname1")" || return 1
	fi

	# Explicit --task inputs are data, never legacy numeric selectors/presets.
	if [ -n "${QBOX_TASK_ID:-}" ]; then
		qe_action_handler "$QBOX_TASK_ID" >/dev/null || return 1
		return 0
	fi

	case "$fname2" in
		00)
			export NONINTERACTIVE_PWIN=1
			export PRESET_RTASK='energy'   # scf
			;;
		0250)
			export NONINTERACTIVE_PWIN=1
			export PRESET_RTASK='nscf'     # pw.x nscf
			;;
		0260)
			export NONINTERACTIVE_PWIN=1
			export PRESET_RTASK='bands'    # pw.x bands
			;;
		7)
			export DIRECT_BANDIN=1         # bands.x input
			;;
		0230)
			export NONINTERACTIVE_PWIN=1
			export PRESET_RTASK='structural optimization(relax)'  # QE relax
			;;
		0240)
			export NONINTERACTIVE_PWIN=1
			export PRESET_RTASK='cell optimization(vc-relax)'     # QE vc-relax
			;;
	esac

	if direct_action="$(qe_invocation_action_id "$QE_INVOCATION_ARG1" "$QE_INVOCATION_ARG2" "$QE_INVOCATION_ARG3")"; then
		case "$direct_action" in
			9|11|12|13|14|15|16|17|18|20|30|31|32|33|34|35|37|38|39|40|41)
				if [ "$QE_INVOCATION_ARG1" = "$direct_action" ]; then
					qe_set_input_path "$QE_INVOCATION_ARG2" || return 1
				fi
				;;
			10|19)
				;;
			21|22|23|24|25|26|27)
				if [ "$QE_INVOCATION_ARG1" = "$direct_action" ]; then
					fname1=''
				fi
				;;
			28)
				if [ "$QE_INVOCATION_ARG1" = 28 ]; then
					qe_set_input_path "$QE_INVOCATION_ARG2" || return 1
				fi
				fname2="$QE_INVOCATION_ARG3"
				;;
			29)
				if [ "$QE_INVOCATION_ARG1" = 29 ]; then
					fname1="$QE_INVOCATION_ARG2"
				fi
				;;
			36)
				if [ "$QE_INVOCATION_ARG1" = 36 ]; then
					fname1=''
				fi
				if [ "$QE_INVOCATION_ARG2" = 36 ]; then
					fname2=''
				fi
				;;
		esac
	fi
}

function qe_detect_direct_action (){
	local arg1 arg2 arg3 action_id
	QE_DIRECT_ACTION=''
	if [ "${QE_INVOCATION_PREPARED:-0}" = 1 ]; then
		arg1="${QE_INVOCATION_ARG1-}"
		arg2="${QE_INVOCATION_ARG2-}"
		arg3="${QE_INVOCATION_ARG3-}"
	else
		arg1="${fname1-}"
		arg2="${fname2-}"
		arg3="${fname3-}"
	fi
	if action_id="$(qe_invocation_action_id "$arg1" "$arg2" "$arg3")"; then
		QE_DIRECT_ACTION="$action_id"
		return 0
	fi
	return 1
}

function qe_action_pdos (){
	if [ "${QE_PDOS_BATCH_MODE:-0}" = 1 ]; then
		run_qe_pdos_batch_stage
	else
		run_qe_pdos_calculation
	fi
}

function qbox_require_pw_input (){
	while [ -z "${fname1-}" ]; do
		qe_read_field fname1 ' 请输入 pw.x 输入文件名。' || return $?
	done
	if [ ! -f "$fname1" ] || [ -L "$fname1" ] || \
		! grep -q '&CONTROL' "$fname1" || \
		! grep -q 'CELL_PARAMETERS' "$fname1" || \
		! grep -q 'angstrom' "$fname1"; then
		echo ' 输入文件格式不受支持！'
		return 1
	fi
	qe_set_input_path "$fname1"
}

function qe_action_fix_atoms (){
	qbox_constraints_menu
}

function qe_action_ecut_scan (){
	qbox_require_pw_input && qbox_ecut_scan_menu "$fname1" "$PWD/scan_ecut"
}

function qe_action_kpoint_scan (){
	qbox_require_pw_input && qbox_kpoint_scan_menu "$fname1" "$PWD/scan_kp"
}

function qe_action_cif_to_vasp (){
	structure_format_convert cif2vasp
}

function qe_action_vasp_to_cif (){
	structure_format_convert vasp2cif
}

function qe_action_handler (){
	qbox_python -m qbox.registry --handler "${1-}"
}

function qe_dispatch_action (){
	local action_id handler
	[ "$#" -ge 1 ] || return 2
	action_id="$1"
	shift
	handler="$(qe_action_handler "$action_id")" || return 1
	[ -n "$handler" ] || return 1
	"$handler" "$@"
}

function qe_main_loop (){
	local status selection response default_prefix qe_menu_prefix
	while true; do
		QE_RETURN_TO_MAIN=0
		if qe_use_terminal_menu; then
			default_prefix=""
			if [ -f "${fname1:-}" ]; then
				default_prefix="$(qe_calc_prefix_from_path "$fname1")" || default_prefix=""
			fi
			response="$(qbox_python -m qbox.terminal_menu --tasks "$default_prefix" "${QE_PDOS_BATCH_MODE:-0}")" || return $?
			IFS=$'\t' read -r selection qe_menu_prefix <<< "$response"
			[ -n "$selection" ] || return 0
			qe_dispatch_action "$selection"
		else
			main_menu
			rmainfunc
		fi
		status=$?
		# Unnumbered back actions also work through command substitutions.
		if [ "$status" = 125 ] && qe_use_terminal_menu; then continue; fi
		[ "${QE_RETURN_TO_MAIN:-0}" = 1 ] || return "$status"
	done
}

function qe_main (){
	local invocation_first invocation_second qe_menu_terminal qe_menu_prefix="" status
	# Some workflows capture a choice with $(...). Keep the entry point's TTY state.
	if qe_use_terminal_menu; then qe_menu_terminal=1; else qe_menu_terminal=0; fi
	qe_install_cleanup_traps
	qe_prepare_invocation "$@" || return 1
	invocation_first="${QE_INVOCATION_ARG1-}"
	invocation_second="${QE_INVOCATION_ARG2-}"
	# In explicit mode every positional argument is data, including 37 and 38.
	if qe_is_vasp_structure_file "$invocation_first" && \
		[ "${QBOX_TASK_ID:-}" != 37 ] && [ "${QBOX_TASK_ID:-}" != 38 ] && \
		{ [ -n "${QBOX_TASK_ID:-}" ] || { [ "$invocation_second" != 37 ] && [ "$invocation_second" != 38 ]; }; }; then
		qe_auto_convert_vasp_to_cif "$invocation_first" || return 1
		qe_set_input_path "$QE_AUTO_CONVERTED_CIF" || return 1
	fi
	if qe_detect_direct_action; then
		qe_dispatch_action "$QE_DIRECT_ACTION"
		status=$?
		if [ "$status" = 125 ] && qe_use_terminal_menu; then return 0; fi
		return "$status"
	fi
	qe_main_loop
}
