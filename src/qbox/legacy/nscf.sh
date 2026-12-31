#!/usr/bin/env bash
# Internal compatibility module; source via legacy/load.sh.

function qe_render_scf_to_nscf (){
	if [ "$#" -ge 3 ]; then
		shift
	fi
	qbox_python -m qbox.io.nscf convert "$1" "$2"
}

function scf2nscf (){
	local infile outfile before_checksum after_checksum outfile_preexisting

	infile="$fname1"
	if [ -z "$infile" ] || { [ -z "${QBOX_TASK_ID:-}" ] && [ "$infile" == "30" ]; }; then
		echo
		qe_read_field infile ' 请输入需要转换的 .scf.in 文件。' || return $?
	fi

	while [ -z "$infile" ]; do
		echo
		qe_read_field infile ' 请输入需要转换的 .scf.in 文件。' || return $?
	done

	if [ ! -f "$infile" ]; then
		echo
		echo " 错误：未找到输入文件 '$infile'。"
		return 1
	fi

	outfile="${infile%.scf.in}.nscf.in"
	before_checksum=`cksum "$infile" | awk '{print $1 " " $2}'`
	outfile_preexisting=0
	[ -e "$outfile" ] && outfile_preexisting=1

	qe_atomic_rewrite "$outfile" qe_render_scf_to_nscf "$infile" auto || return $?
	if [ "$outfile_preexisting" != "1" ]; then
		chmod --reference="$infile" "$outfile" 2>/dev/null || return 1
	fi

	after_checksum=`cksum "$outfile" | awk '{print $1 " " $2}'`
	if [ "$before_checksum" != "$after_checksum" ]; then
		echo
		echo " 已生成 $outfile。"
	else
		echo
		echo " 已复制为 $outfile，但未发现可自动修改的内容。"
	fi
}

#read main functions
