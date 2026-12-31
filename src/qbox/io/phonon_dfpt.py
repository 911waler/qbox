"""QE 7.5 phq_readin restrictions shared by SCF input and saved-model checks."""
from pathlib import Path
import re

from .phonon_vdw import check_saved_vdw, check_vdw_input
from .qe_values import integer, number, validate_pseudo_names
from .species_validation import validate_labels
from .upf_header import pseudo_directory, pseudo_kind, read_header


def scf_pseudo_dir(scf):
    return scf.source.parent / pseudo_directory(scf.namelists['control'])


def _functional(value, *, hybrid=False):
    from .pw_compat import is_hybrid
    name = str(value).strip().upper()
    if hybrid or is_hybrid(name):
        raise ValueError(f'QE 7.5 ph.x 不支持混合泛函 {name}，请选用兼容的泛函并重算 SCF。')
    # XClib/dft_setting_routines.f90: slots 5 and 6 are meta exchange/correlation.
    terms = re.split(r'[\s+,\-]+', name)
    meta = {'TPSS', 'M06L', 'TB09', 'SCAN', 'SCA0', 'RSCAN', 'R2SCAN'}
    if (meta.intersection(terms) or name.startswith(('MGGA_', 'XC_MGGA_'))
            or (terms[0] == 'XC' and any(re.fullmatch(r'(?!000)\d{3}[IL]', t) for t in terms[5:7]))):
        raise ValueError(f'QE 7.5 ph.x 不支持 meta-GGA 泛函 {name}，请选用兼容的泛函并重算 SCF。')


def _check_upf(path, magnetic, *, inherited=False):
    try:
        attrs = read_header(path)
    except OSError:
        # Task 2 may prepare inputs for a different machine. Task 40 checks
        # local file availability separately when snapshotting the SCF.
        return
    if inherited:
        _functional(attrs.get('functional', ''))
    if magnetic and pseudo_kind(attrs) == 'PAW':
        raise ValueError(f'QE 7.5 ph.x 不支持非共线磁性与 PAW 赝势 {path.name} 同时启用。')


def _occupations(value):
    # PW/src/set_occupations.f90: only the unqualified form sets tetra_type=0.
    occupation = str(value).strip().lower()
    if occupation == 'from_input':
        raise ValueError("QE 7.5 ph.x 不支持 occupations='from_input' 的自定义占据，请调整后重算 SCF。")
    if occupation == 'tetrahedra':
        raise ValueError("QE 7.5 ph.x 不支持 occupations='tetrahedra' 的 Blöchl 修正。"
                         "请按体系选择 tetrahedra_lin、tetrahedra_opt 或其他合适的占据方案，重新运行 SCF。")
    return occupation.replace('-', '_')


def _saved_occupations(root):
    base = '{*}output/{*}band_structure/{*}'
    occupation = _occupations(root.findtext(base + 'occupations_kind', ''))
    # qexsd_copy_efermi gives a common Fermi energy priority. On restart,
    # PW sets two_fermi_energies only if BOTH saved spin energies are nonzero.
    if (occupation not in ('smearing', 'tetrahedra_lin', 'tetrahedra_opt')
            or root.find(base + 'fermi_energy') is not None):
        return
    pair = root.find(base + 'two_fermi_energies')
    if pair is not None:
        levels = [number(value, '自旋费米能') for value in (pair.text or '').split()]
        if len(levels) != 2:
            raise ValueError('SCF 保存数据的 two_fermi_energies 必须包含两个自旋费米能。')
        if all(levels):
            raise ValueError(f'QE 7.5 ph.x 不支持 {occupation} 占据且两个自旋费米能均非零的金属。'
                             '请核对磁矩约束和占据方案后重新运行 SCF。')


def _hubbard(projector, kind, multiple, magnetic):
    if projector != 'atomic':
        raise ValueError(f'QE 7.5 DFPT+U 只支持 HUBBARD (atomic)，当前投影为 {projector or "未知"}。'
                         '更改投影会改变 U 的物理含义，请重新确定参数并重算 SCF。')
    if kind != 0:
        raise ValueError(f'QE 7.5 DFPT+U 只支持 lda_plus_u_kind=0，当前为 {kind}。'
                         '不支持 DFT+U+J 或 DFT+U+V。')
    if multiple:
        raise ValueError('QE 7.5 DFPT+U 不支持同一原子类型的多个 Hubbard 通道。')
    if magnetic:
        raise ValueError('QE 7.5 ph.x 不支持非共线磁性与 Hubbard U 同时启用。')


def check_scf_model(scf):
    system = scf.namelists['system']
    validate_labels(sp.label for sp in scf.species)
    validate_pseudo_names(sp.pseudo for sp in scf.species)
    if scf.ntyp > 10:
        raise ValueError('QE 7.5 的 q2r.x、matdyn.x 和 dynmat.x 使用 ntypx=10，请核对物种数及编译版本。')
    _occupations(system.get('occupations', 'fixed'))
    check_vdw_input(scf)
    override = str(system.get('input_dft', 'none')).strip()
    inherited = override == 'none'
    _functional(override)
    magnetic = scf.use_xml and any(
        abs(number(value, key)) > 1e-6 for key, value in system.items()
        if key.startswith('starting_magnetization('))
    if magnetic or inherited:
        directory = scf_pseudo_dir(scf)
        for species in scf.species:
            _check_upf(directory / species.pseudo, magnetic, inherited=inherited)
    if (system.get('lda_plus_u') or system.get('lda_plus_u_kind', -1) != -1
            or system.get('u_projection_type')):
        raise ValueError('QE 7.5 已停用 &SYSTEM 中的旧式 DFT+U 参数，请使用 HUBBARD 卡。')
    if 'HUBBARD' not in scf.cards:
        return
    projector, rows = scf.cards['HUBBARD']
    # Modules/read_cards.f90: J0 stays in kind 0. Only shell-averaged
    # U rows advance counter_u; orbital-resolved U rows carry extra indices.
    kind, multiple, seen_u = 0, False, set()
    for row in rows:
        fields = row.split()
        key = fields[0].upper()
        if key == 'ALPHA' and len(fields) > 3 and abs(number(fields[2], 'HUBBARD ALPHA')) > 1e-16:
            raise ValueError('QE 7.5 从 SCF 的 XML 恢复时会清零轨道分辨的 Hubbard_alpha_m。'
                             '非零且带轨道编号的 ALPHA 不能直接用于 ph.x，请重新确定模型并重算 SCF。')
        if key in ('V', 'J', 'B', 'E2', 'E3'):
            index = 5 if key == 'V' else 2
            if len(fields) <= index:
                raise ValueError(f'HUBBARD 参数不完整：{row}')
            if abs(number(fields[index], f'HUBBARD {key}')) > 1e-16:
                kind = 2 if key == 'V' else 1
        elif key == 'U' and len(fields) == 3:
            label = fields[1].split('-', 1)[0]
            if label in seen_u and number(fields[2], 'HUBBARD U') != 0:
                multiple = True
            seen_u.add(label)
    _hubbard(projector, kind, multiple, magnetic)


def check_saved_model(root, save_dir=None, scf=None):
    """Read the output fields consumed by pw_restart_new and qexsd_copy."""
    _saved_occupations(root)
    check_saved_vdw(root, save_dir, scf)
    _functional(root.findtext('{*}output/{*}dft/{*}functional', ''),
                hybrid=root.find('{*}output/{*}dft/{*}hybrid') is not None)
    magnetic = all(root.findtext('{*}output/{*}magnetization/{*}' + name, '').strip().lower()
                   in ('true', 't', '.true.', '1') for name in ('noncolin', 'do_magnetization'))
    if magnetic:
        # Modules/read_pseudo.f90 prefers the .save copy on restart.
        original = Path(root.findtext('{*}output/{*}atomic_species/{*}pseudo_dir', '').strip())
        for item in root.findall('{*}output/{*}atomic_species/{*}species/{*}pseudo_file'):
            name = (item.text or '').strip()
            saved = Path(save_dir) / name if save_dir is not None else None
            if saved is not None and saved.is_file():
                _check_upf(saved, magnetic)
            elif original.is_absolute():
                _check_upf(original / name, magnetic)
    hub = root.find('{*}output/{*}dft/{*}dftU')
    if hub is None:
        return
    projector = hub.findtext('{*}U_projection_type', '').strip().lower()
    kind = integer(hub.findtext('{*}lda_plus_u_kind', '').strip(), 'lda_plus_u_kind', minimum=0)
    multiple = hub.find('{*}Hubbard_back') is not None
    _hubbard(projector, kind, multiple, magnetic)
