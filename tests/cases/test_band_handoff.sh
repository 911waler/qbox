#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/test_helper.sh"
source_qbox

# Exercise the real input preparation and stage runner. The mock executables
# enforce QE's directory/prefix contract instead of accepting empty inputs.
test_band_stages_share_scf_data() {
    local sandbox bin scratch="$1" reuse="$2" output
    sandbox="$(new_sandbox)" || return 1
    bin="$sandbox/bin"
    mkdir -p "$bin" "$sandbox/BAND"
    [ "$scratch" != absolute ] || scratch="$sandbox/custom scratch"
    cp "$TESTS_DIR/python/qe_fixture.py" "$bin/"
    mkdir "$sandbox/pseudo"
    printf '%s\n' '<PP_HEADER element="Si" pseudo_type="NC" z_valence="4" functional="PBE"/>' >"$sandbox/pseudo/Si.upf"
    cat >"$sandbox/sample.scf.in" <<EOF_SCF
&CONTROL
 calculation = 'scf',
 prefix = 'sample',
 outdir = '$scratch',
 pseudo_dir = './pseudo',
/
&SYSTEM ibrav=0, nat=2, ntyp=1, ecutwfc=20, occupations='fixed', nbnd=4 /
&ELECTRONS conv_thr=1d-10 /
ATOMIC_SPECIES
Si 28.085 Si.upf
CELL_PARAMETERS angstrom
0 2.7 2.7
2.7 0 2.7
2.7 2.7 0
ATOMIC_POSITIONS crystal
Si 0 0 0
Si .25 .25 .25
K_POINTS automatic
2 2 2 0 0 0
EOF_SCF
    sed -e "s/'scf'/'bands'/" -e '/^K_POINTS/,$d' "$sandbox/sample.scf.in" >"$sandbox/BAND/sample.bands.in"
    printf 'K_POINTS tpiba\n3\n0 0 0 1\n.5 .5 .5 1\n1 0 0 1\n' >>"$sandbox/BAND/sample.bands.in"
    cat >"$sandbox/BAND/bands.in" <<EOF_BANDS
&BANDS
 prefix = 'sample',
 outdir = '$scratch',
 filband = 'bands.dat',
/
EOF_BANDS
    cat >"$bin/qe-mock" <<'EOF_MOCK'
#!/usr/bin/env python3
import os
from pathlib import Path
import re
import sys
from qe_fixture import silicon_save

text = Path(sys.argv[sys.argv.index('-in') + 1]).read_text()
def value(name):
    return re.search(r"\b" + name + r"\s*=\s*'([^']+)'", text).group(1)
saved = Path(value('outdir')) / (value('prefix') + '.save')
stage = value('calculation') if Path(sys.argv[0]).name == 'pw.x' else 'bands.x'
with open(os.environ['QBOX_HANDOFF_LOG'], 'a') as log:
    log.write(stage + '|' + str(saved.resolve()) + '\n')
if stage != 'scf' and not (saved / 'charge-density.dat').is_file():
    print('Error in routine iosys (1):')
    print('bands or non-scf calculation not possible: needed files are missing')
    sys.exit(1)
if stage == 'bands.x':
    Path(value('filband') + '.gnu').write_text('\n'.join(
        ''.join(f'{x:.4f} {e:.4f}\n' for x in (0, .8660254, 1.7320508))
        for e in (.27211386, .54422772, .81634158, 1.08845544)))
else:
    silicon_save(saved, prefix='sample', stage=stage)
    print('Writing output to', str(saved) + '/')
print('JOB DONE.')
EOF_MOCK
    chmod +x "$bin/qe-mock"
    ln -s qe-mock "$bin/pw.x"
    ln -s qe-mock "$bin/bands.x"
    cp "$PROJECT_ROOT/tests/mocks/mpirun" "$bin/mpirun"
    chmod +x "$bin/mpirun"
    (
        cd "$sandbox" || exit 1
        export PATH="$bin:$PATH" QBOX_HANDOFF_LOG="$sandbox/stages.log" QBOX_MOCK_COMMAND_LOG="$sandbox/commands.log"
        if [ "$reuse" = yes ]; then
            token="$(qbox_python -m qbox.io.pw_checkpoint begin sample.scf.in scf.out sample scf)" || exit 1
            pw.x -in sample.scf.in >scf.out || exit 1
            qbox_python -m qbox.io.pw_checkpoint finish sample.scf.in scf.out sample scf "$token" || exit 1
            : >"$QBOX_HANDOFF_LOG"
        fi
        qe_prompt_calc_prefix() { printf 'sample\n'; }
        qe_ask_recalculate_band_completed() { printf 'no\n'; }
        qe_prompt_positive_int() { printf '1\n'; }
        qe_ensure_runtime_for() { return 0; }
        qe_report_compute_resources() { :; }
        qe_prompt_energy_reference() { printf 'fermi\n'; }
        qe_embedded_plot_band() { touch "$sandbox/plotted"; }
        run_qe_band_calculation
    ) >"$sandbox/output" 2>&1 || {
        cat "$sandbox/output" >&2
        fail 'bands could not read the SCF save directory'
        return 1
    }
    output="$(cat "$sandbox/output")"
    [ -s "$sandbox/BAND/bands.dat.gnu" ] || { fail 'bands.x wrote outside BAND'; return 1; }
    [ -f "$sandbox/plotted" ] || { fail 'band result was not plotted'; return 1; }
    [ ! -e "$sandbox/BAND/tmp" ] && [ ! -e "$sandbox/BAND/BAND" ] || return 1
    assert_eq 1 "$(cut -d '|' -f 2 "$sandbox/stages.log" | sort -u | wc -l)" \
        'SCF, bands and bands.x resolved different save directories' || return 1
    if [ "$reuse" = yes ]; then
        assert_contains "$output" '跳过 SCF 计算' || return 1
        assert_eq 2 "$(wc -l <"$sandbox/stages.log")" 'existing SCF was recomputed' || return 1
    fi
}

run_test 'band stages share default SCF save directory' test_band_stages_share_scf_data ./tmp no
run_test 'band stages share custom relative SCF save directory' test_band_stages_share_scf_data './scratch data' no
run_test 'band stages share absolute SCF save directory' test_band_stages_share_scf_data absolute no
run_test 'bands resumes a completed SCF from the project directory' test_band_stages_share_scf_data ./tmp yes
finish_tests
