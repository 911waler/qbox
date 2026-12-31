#!/bin/bash
#PBS -S /bin/bash
#PBS -N <JOB_NAME>
#PBS -j oe
#PBS -q intel
#PBS -l walltime=1440:00:00
#PBS -l nodes=1:ppn=9
#PBS -V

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
