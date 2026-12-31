#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function qbox_extract_convergence_data (){
	local qe_output data_file last_file
	local data_stage last_stage staged_data staged_last status=0
	[ "$#" -eq 3 ] || return 2
	qe_output="$1"
	data_file="$2"
	last_file="$3"
	[ -f "$qe_output" ] && [ ! -L "$qe_output" ] || return 1
	qbox_postprocess_prepare_output "$data_file" || return $?
	qbox_postprocess_prepare_output "$last_file" || return $?
	qbox_output_paths_are_equivalent "$data_file" "$last_file" && return 1
	qbox_postprocess_stage_dir "$data_file" convergence-data data_stage || return $?
	qbox_postprocess_stage_dir "$last_file" convergence-last last_stage || {
		qbox_postprocess_remove_stage "$data_stage"
		return 1
	}
	staged_data="$data_stage/energy-all.dat"
	staged_last="$last_stage/energy-last.dat"
	if [ "$status" -eq 0 ]; then
		qbox_python -m qbox.io.convergence "$qe_output" "$staged_data" "$staged_last" || status=$?
	fi
	if [ "$status" -eq 0 ]; then
		qbox_postprocess_install_output "$staged_data" "$data_file" || status=$?
	fi
	if [ "$status" -eq 0 ]; then
		qbox_postprocess_install_output "$staged_last" "$last_file" || status=$?
	fi
	qbox_postprocess_remove_stage "$data_stage" || status=$?
	qbox_postprocess_remove_stage "$last_stage" || status=$?
	return "$status"
}

function qbox_plot_convergence_data (){
	local data_file last_file output_prefix
	[ "$#" -eq 3 ] || return 2
	data_file="$1"
	last_file="$2"
	output_prefix="$3"
	[ -s "$data_file" ] && [ -s "$last_file" ] || return 1
	qbox_python -m qbox.postprocess.convergence_plot "$data_file" "$last_file" "$output_prefix"
}

function qbox_conver_in_temp (){
	local temp_dir="$1" qe_output="$2" output_prefix="$3"
	qbox_extract_convergence_data "$qe_output" "$temp_dir/energy-all.dat" "$temp_dir/energy-last.dat" || return 1
	qbox_plot_convergence_data "$temp_dir/energy-all.dat" "$temp_dir/energy-last.dat" "$output_prefix"
}

function conver (){
	local qe_output="${fname1-}" output_prefix="${prefix-}_energy_convergence"
	[ -n "$qe_output" ] && [ -n "${prefix-}" ] || return 1
	qe_with_temp_dir qbox_conver_in_temp "$PWD" convergence "$qe_output" "$output_prefix"
}

function qbox_convergence_menu (){
	while [ -z "${fname1-}" ]; do
		qe_read_field fname1 ' 请输入 QE SCF/relax/vc-relax 输出文件名（可以是尚未结束的输出）。' || return $?
	done
	if [ ! -f "$fname1" ] || [ -L "$fname1" ]; then
		echo " 错误：未找到可读取的普通输出文件 '$fname1'。" >&2
		return 1
	fi
	qe_set_input_path "$fname1" || return 1
	local status=0
	conver || status=$?
	if [ "$status" -ne 0 ]; then
		echo " 错误：无法为 '$fname1' 生成收敛图；输出须含至少两个有效 total energy 记录，请检查上方诊断。" >&2
	fi
	return "$status"
}

function qbox_output_paths_are_equivalent (){
	local first="$1" second="$2" first_dir second_dir first_path second_path
	first_dir="$(cd -- "$(dirname -- "$first")" && pwd -P)" || return 1
	second_dir="$(cd -- "$(dirname -- "$second")" && pwd -P)" || return 1
	first_path="$first_dir/$(basename -- "$first")"
	second_path="$second_dir/$(basename -- "$second")"
	[ "$first_path" = "$second_path" ]
}

function qbox_scan_stage_dir (){
	local scan_dir="$1" label="$2" result_var="$3" parent created_stage_dir
	[ -n "$scan_dir" ] && [ ! -e "$scan_dir" ] && [ ! -L "$scan_dir" ] || return 1
	[[ "$result_var" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || return 2
	parent="$(dirname -- "$scan_dir")"
	mkdir -p -- "$parent" || return 1
	parent="$(cd -- "$parent" && pwd -P)" || return 1
	created_stage_dir="$(mktemp -d "$parent/.qbox-${label}.XXXXXX")" || return 1
	qe_cleanup_register "$created_stage_dir" || { rm -rf -- "$created_stage_dir"; return 1; }
	printf -v "$result_var" '%s' "$created_stage_dir"
}

function qbox_scan_remove_stage (){
	local stage_dir="$1" status=0
	[ -n "$stage_dir" ] || return 0
	rm -rf -- "$stage_dir" || status=$?
	qe_cleanup_unregister "$stage_dir"
	return "$status"
}

function qbox_scan_publish_stage (){
	local stage_dir="$1" scan_dir="$2"
	[ -d "$stage_dir" ] && [ ! -L "$stage_dir" ] || return 1
	[ ! -e "$scan_dir" ] && [ ! -L "$scan_dir" ] || return 1
	mv -T -- "$stage_dir" "$scan_dir" || return 1
	qe_cleanup_unregister "$stage_dir"
}

function qbox_prepare_ecut_scan (){
	local template scan_dir start step end dual_list
	local i ecutwfc dual ecutrho output temporary status stage_dir target_name existing
	local -a ecutwfc_values=() ecutrho_values=() target_names=()
	[ "$#" -eq 6 ] || return 2
	template="$1"
	scan_dir="$2"
	start="$3"
	step="$4"
	end="$5"
	dual_list="$6"
	[ -f "$template" ] && [ ! -L "$template" ] || return 1
	awk -v a="$start" -v b="$step" -v c="$end" 'BEGIN {exit !(a ~ /^[0-9]+([.][0-9]+)?$/ && b ~ /^[0-9]+([.][0-9]+)?$/ && c ~ /^[0-9]+([.][0-9]+)?$/ && a>0 && b>0 && c>=a)}' || return 1
	awk -v list="$dual_list" 'BEGIN {if (list !~ /[^[:space:]]/) exit 1; n=split(list, a, /[[:space:]]+/); if (n < 1) exit 1; for (i=1; i<=n; i++) if (a[i] !~ /^[0-9]+([.][0-9]+)?$/ || a[i]<=0) exit 1}' || return 1
	[ -n "$scan_dir" ] && [ ! -e "$scan_dir" ] && [ ! -L "$scan_dir" ] || return 1
	for ecutwfc in $(seq "$start" "$step" "$end"); do
		for dual in $dual_list; do
			ecutrho="$(awk -v e="$ecutwfc" -v d="$dual" 'BEGIN {printf "%.12g", e*d}')" || return 1
			target_name="scan_${ecutwfc}_${ecutrho}.scf.in"
			for existing in "${target_names[@]}"; do
				[ "$existing" != "$target_name" ] || return 1
			done
			ecutwfc_values+=("$ecutwfc")
			ecutrho_values+=("$ecutrho")
			target_names+=("$target_name")
		done
	done
	[ "${#target_names[@]}" -gt 0 ] || return 1
	qbox_scan_stage_dir "$scan_dir" scan-ecut stage_dir || return $?
	for ((i=0; i<${#target_names[@]}; i++)); do
		ecutwfc="${ecutwfc_values[$i]}"
		ecutrho="${ecutrho_values[$i]}"
		output="$stage_dir/${target_names[$i]}"
		temporary="$(mktemp "$stage_dir/.qbox-scan-input.XXXXXX")" || {
			qbox_scan_remove_stage "$stage_dir"
			return 1
		}
		qe_cleanup_register "$temporary" || {
			rm -f -- "$temporary"
			qbox_scan_remove_stage "$stage_dir"
			return 1
		}
		qbox_python -m qbox.io.pw_edits "$template" cutoff "$ecutwfc" "$ecutrho" >"$temporary"
		status=$?
		if [ "$status" -eq 0 ]; then
			chmod --reference="$template" -- "$temporary" || status=$?
		fi
		if [ "$status" -eq 0 ]; then
			mv -f -- "$temporary" "$output" || status=$?
		fi
		[ "$status" -eq 0 ] || rm -f -- "$temporary"
		qe_cleanup_unregister "$temporary"
		if [ "$status" -ne 0 ]; then
			qbox_scan_remove_stage "$stage_dir"
			return "$status"
		fi
	done
	printf '%s\n' "${target_names[@]}" >"$stage_dir/scan-order.txt" || {
		qbox_scan_remove_stage "$stage_dir"
		return 1
	}
	qbox_scan_publish_stage "$stage_dir" "$scan_dir" || {
		qbox_scan_remove_stage "$stage_dir"
		return 1
	}
}

function qbox_prepare_kpoint_scan (){
	local template scan_dir mesh_list
	local i mesh name output temporary status stage_dir target_name existing
	local -a meshes=() target_names=()
	[ "$#" -eq 3 ] || return 2
	template="$1"
	scan_dir="$2"
	mesh_list="$3"
	[ -f "$template" ] && [ ! -L "$template" ] || return 1
	printf '%s\n' "$mesh_list" | awk -F, 'BEGIN {count=0} {for (i=1; i<=NF; i++) {gsub(/[[:space:]]+/, " ", $i); sub(/^ /, "", $i); sub(/ $/, "", $i); n=split($i, a, " "); if (n != 3 || a[1] !~ /^[1-9][0-9]*$/ || a[2] !~ /^[1-9][0-9]*$/ || a[3] !~ /^[1-9][0-9]*$/) exit 1; count++}} END {exit !(count > 0)}' || return 1
	[ -n "$scan_dir" ] && [ ! -e "$scan_dir" ] && [ ! -L "$scan_dir" ] || return 1
	while IFS= read -r mesh; do
		name="$(printf '%s\n' "$mesh" | tr -d ' ')" || return 1
		target_name="scan_${name}.scf.in"
		for existing in "${target_names[@]}"; do
			[ "$existing" != "$target_name" ] || return 1
		done
		meshes+=("$mesh")
		target_names+=("$target_name")
	done < <(printf '%s\n' "$mesh_list" | awk -F, '{for (i=1; i<=NF; i++) {gsub(/[[:space:]]+/, " ", $i); sub(/^ /, "", $i); sub(/ $/, "", $i); print $i}}')
	[ "${#target_names[@]}" -gt 0 ] || return 1
	qbox_scan_stage_dir "$scan_dir" scan-kpoint stage_dir || return $?
	for ((i=0; i<${#target_names[@]}; i++)); do
		mesh="${meshes[$i]}"
		output="$stage_dir/${target_names[$i]}"
		temporary="$(mktemp "$stage_dir/.qbox-scan-input.XXXXXX")" || {
			qbox_scan_remove_stage "$stage_dir"
			return 1
		}
		qe_cleanup_register "$temporary" || {
			rm -f -- "$temporary"
			qbox_scan_remove_stage "$stage_dir"
			return 1
		}
		local -a dimensions
		read -r -a dimensions <<< "$mesh"
		qbox_python -m qbox.io.pw_edits "$template" mesh "${dimensions[@]}" >"$temporary"
		status=$?
		if [ "$status" -eq 0 ]; then
			chmod --reference="$template" -- "$temporary" || status=$?
		fi
		if [ "$status" -eq 0 ]; then
			mv -f -- "$temporary" "$output" || status=$?
		fi
		[ "$status" -eq 0 ] || rm -f -- "$temporary"
		qe_cleanup_unregister "$temporary"
		if [ "$status" -ne 0 ]; then
			qbox_scan_remove_stage "$stage_dir"
			return "$status"
		fi
	done
	printf '%s\n' "${target_names[@]}" >"$stage_dir/scan-order.txt" || {
		qbox_scan_remove_stage "$stage_dir"
		return 1
	}
	qbox_scan_publish_stage "$stage_dir" "$scan_dir" || {
		qbox_scan_remove_stage "$stage_dir"
		return 1
	}
}

function qbox_render_scan_batch_script (){
	local target="$1" job_name="$2"
	cat <<EOF
#!/bin/bash
#PBS -S /bin/bash
#PBS -N ${job_name}
#PBS -j oe
#PBS -q intel
#PBS -l walltime=1440:00:00
#PBS -l nodes=1:ppn=9
#PBS -V
EOF
	cat <<'EOF'

set -euo pipefail
cd -- "${PBS_O_WORKDIR:-.}"
[ -s scan-order.txt ] || { echo 'Missing scan-order.txt' >&2; exit 1; }
data="$(mktemp .energy.XXXXXXXX)"
trap 'rm -f -- "$data"' EXIT
n=0
while IFS= read -r inf; do
    [[ "$inf" == scan_*.scf.in && "$inf" != */* && -f "$inf" ]] || exit 1
    n=$((n+1))
    out="${inf%.in}.out"
    mpirun -np 9 pw.x -i "$inf" >"$out" 2>&1 </dev/null
    awk -v n="$n" -v name="$inf" '
        /JOB DONE/ {done=1}
        tolower($0) ~ /error in routine|convergence not achieved|calculation \(exx\) stopped|error in exx restart/ {bad=1}
        /EXX: now go back|cutoff for Fock operator/ {hybrid=1}
        /EXX self-consistency reached/ {converged=1}
        $2=="total" && $3=="energy" && $4=="=" && $6=="Ry" {
            if ($1=="!") value=$5
            if ($1=="!!") {hybrid=1; corrected=$5}
        }
        END {
            if (hybrid) {if (!converged) exit 1; value=corrected}
            gsub(/[dD]/, "E", value)
            if (!done || bad || value !~ /^[+-]?([0-9]+[.]?[0-9]*|[.][0-9]+)([Ee][+-]?[0-9]+)?$/) exit 1
            print n "\t" value "\t" name
        }' "$out" >>"$data"
done <scan-order.txt
[ "$n" -gt 0 ]
mv -- "$data" energy.dat
EOF
}

function qbox_render_scan_plot_script (){
	cat <<'EOF'
set grid
set xlabel "Number"
set ylabel "Total Energy (Ry)"
unset key
plot 'energy.dat' u 1:2 w lp lw 2 lc rgb "dark-blue" ps 1.5 pt 7
pause -1
EOF
}

function qbox_write_ecut_batch_script (){
	local scan_dir
	[ "$#" -eq 1 ] || return 2
	scan_dir="$1"
	[ -d "$scan_dir" ] && [ ! -L "$scan_dir" ] || return 1
	qe_atomic_rewrite "$scan_dir/sub_qe.sh" qbox_render_scan_batch_script scan_ecut || return 1
	qe_atomic_rewrite "$scan_dir/scan_ecut.gp" qbox_render_scan_plot_script
}

function qbox_write_kpoint_batch_script (){
	local scan_dir
	[ "$#" -eq 1 ] || return 2
	scan_dir="$1"
	[ -d "$scan_dir" ] && [ ! -L "$scan_dir" ] || return 1
	qe_atomic_rewrite "$scan_dir/sub_qe.sh" qbox_render_scan_batch_script scan_kp || return 1
	qe_atomic_rewrite "$scan_dir/scan_kp.gp" qbox_render_scan_plot_script
}

function qbox_ecut_scan_menu (){
	local template="$1" scan_dir="$2" start step end extra dual_list scan_range
	qe_read_field scan_range ' 请输入 ecutwfc 的起始值、步长和终止值，例如 30 5 60' || return $?
	read -r start step end extra <<< "$scan_range"
	[ -z "$extra" ] || return 1
	echo ' 请输入 dual，例如 4'
	echo ' dual 表示 ecutrho = ecutwfc*dual。如果输入多个 dual，例如 4 8 12，则每个 ecutwfc 都会在不同 dual 下扫描。'
	qe_read_field dual_list ' 请输入 dual（可用空格分隔多个值），PAW 通常约为 4，USPP 通常为 8~12。' || return $?
	qbox_prepare_ecut_scan "$template" "$scan_dir" "$start" "$step" "$end" "$dual_list" || return 1
	qbox_write_ecut_batch_script "$scan_dir"
}

function qbox_kpoint_scan_menu (){
	local template="$1" scan_dir="$2" mesh_list
	qe_read_field mesh_list ' 请输入需要扫描的 K 点网格，例如 1 1 1,2 2 2,4 5 5' || return $?
	qbox_prepare_kpoint_scan "$template" "$scan_dir" "$mesh_list" || return 1
	qbox_write_kpoint_batch_script "$scan_dir"
}

function ecuttest (){
	qbox_ecut_scan_menu "${fname1-}" "$PWD/scan_ecut"
}

function script_ecut (){
	qbox_write_ecut_batch_script "${1:-$PWD/scan_ecut}"
}

function kptest (){
	qbox_kpoint_scan_menu "${fname1-}" "$PWD/scan_kp"
}

function script_kp (){
	qbox_write_kpoint_batch_script "${1:-$PWD/scan_kp}"
}
 
#--------------------------------- scf.in -> nscf.in converter ----------------------------------------
