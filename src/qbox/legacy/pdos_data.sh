#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function qe_builtin_clean_pdos_next_steps (){
		local target="$1"
		echo
		echo "后续建议："
		echo "  继续使用 qbox --task pdos 会自动执行内置 sumdos 与绘图步骤。"
		echo "  若需手动处理，请进入 $target 后确认 sumpdos.x 已在 PATH 中。"
		echo
		echo "绘制元素 DOS 和轨道 DOS："
		echo "  qbox --task plot-pdos"
		echo
		echo "分析掺杂原子及其近邻 PDOS："
		echo "  qbox --task dopant-pdos"
	}
function qe_builtin_clean_pdos (){
	local dest recovered f
	local -a pdos_files=()
	dest="${1:-ATOM_PDOS}"


	if [ -e "$dest" ] && [ ! -d "$dest" ]; then
		recovered="${dest}.recovered.$(date +%Y%m%d%H%M%S)"
		mv -- "$dest" "$recovered" || return 1
		mkdir -p -- "$dest" || return 1
		mv -- "$recovered" "$dest"/ || return 1
		echo "Warning: '$dest' existed as a file; preserved it as '$dest/$recovered'." >&2
	fi

	mkdir -p -- "$dest" || return 1

	for f in ./*.pdos_tot ./*.pdos_atm#*; do
		[ -f "$f" ] || continue
		pdos_files+=("$f")
	done

	if [ "${#pdos_files[@]}" -eq 0 ]; then
		echo "当前目录没有找到新的 PDOS 文件。"
		echo "期望文件名格式：*.pdos_tot 或 *.pdos_atm#*"
		if [ -d "$dest" ]; then
			echo
			echo "PDOS 文件可能已经被移动到 '$dest'。"
			qe_builtin_clean_pdos_next_steps "$dest"
		fi
		return 0
	fi

	for f in "${pdos_files[@]}"; do
		mv -f -- "$f" "$dest"/ || return 1
	done

	echo "已移动 ${#pdos_files[@]} 个 PDOS 文件到 '$dest'。"
	qe_builtin_clean_pdos_next_steps "$dest"
}
# <<< END BUILTIN: cleanPDOS.sh

# >>> BEGIN BUILTIN: sumdos.sh
function qe_builtin_sumdos (){
	local tmpdir outfile file status=0
	local files=()
	qe_ensure_runtime_for sumpdos.x || return 1
	tmpdir="$(mktemp -d ./.qbox-sumdos.XXXXXXXX)" || return 1
	qe_cleanup_register "$tmpdir" || { rm -rf -- "$tmpdir"; return 1; }
	if qbox_python -m qbox.io.pdos_sums plan . > "$tmpdir/plan"; then
		while IFS= read -r -d '' outfile; do
			files=()
			while IFS= read -r -d '' file && [ -n "$file" ]; do
				files+=("$file")
			done
			if ! sumpdos.x "${files[@]}" > "$tmpdir/$outfile"; then
				echo "sumpdos.x 汇总 $outfile 失败，保留原有结果。" >&2
				status=1
				break
			fi
		done < "$tmpdir/plan"
		if [ "$status" -eq 0 ]; then
			qbox_python -m qbox.io.pdos_sums publish . "$tmpdir" || status=1
		fi
	else
		status=1
	fi
	rm -rf -- "$tmpdir"
	qe_cleanup_unregister "$tmpdir"
	return "$status"
}
# <<< END BUILTIN: sumdos.sh
# ===================== End built-in external tools =====================
