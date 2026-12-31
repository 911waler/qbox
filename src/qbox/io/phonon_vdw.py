"""Dispersion data read by QE 7.5 PH in addition to the PW density."""
import math
from pathlib import Path

from .qe_values import integer, number


# Modules/set_vdw_corr.f90 uses case-sensitive spellings. Unknown names
# silently turn off dispersion after an informational message from QE.
_D3 = {'grimme-d3', 'Grimme-D3', 'DFT-D3', 'dft-d3'}
_D2 = {'grimme-d2', 'Grimme-D2', 'DFT-D', 'dft-d'}
_XDM = {'xdm', 'XDM'}
D3_Q_NOTE = ('QE 7.5 的 d2ionq_disp.f90 在 D3 非 Γ 点相位中使用了额外的 alat 因子。'
             '请核实所用 QE 版本的相位实现，再解读非 Γ 点频率。')


def _method(scf):
    return str(scf.get('system', 'vdw_corr', '')).rstrip()


def uses_d3(scf):
    return _method(scf) in _D3


def _check_method(method):
    if method.lower() in {'ts', 'ts-vdw', 'tkatchenko-scheffler', 'mbd', 'many-body-dispersion', 'mbd_vdw'}:
        raise ValueError('QE 7.5 ph.x 不支持 TS-vdW 或 MBD 色散修正，请调整模型并重算 SCF。')
    if method not in _D2 | _D3 | _XDM | {'none', ''}:
        raise ValueError(f"QE 7.5 不识别 vdw_corr='{method}'，会忽略该修正。请核对名称、大小写并重算 SCF。")


def check_vdw_input(scf):
    system = scf.namelists['system']
    method = _method(scf)
    _check_method('TS' if system.get('ts_vdw') or system.get('mbd_vdw') else method)
    if not system.get('london') and method not in _D2:
        return
    # mm_dispersion.f90:init_london chooses database values below these
    # thresholds. qexsd_copy restores london_s6/rcut but not in_C6/in_rvdw.
    for key, value in system.items():
        name, _, index = key.rstrip(')').partition('(')
        if name not in ('london_c6', 'london_rvdw'):
            continue
        if index.isdigit() and int(index) > scf.ntyp:
            continue
        if number(value, key) > (-1e-16 if name == 'london_c6' else 0):
            raise ValueError(f'QE 7.5 ph.x 无法从 SCF 保存数据恢复自定义 D2 参数 {key}。'
                             '请核对所用版本的重启支持，不要直接用默认值替代。')


def hessian_name(prefix, *, dispersion):
    # Separate files so a standalone Gamma run never replaces the full grid.
    return prefix + ('.d3.hess' if dispersion else '.gamma.d3.hess')


def check_saved_vdw(root, saved, scf):
    """Match the settings restored by pw_restart_new, including D3's version-2 default."""
    base = '{*}output/{*}dft/{*}vdW/{*}'
    method = root.findtext(base + 'vdw_corr', '').strip()
    _check_method(method)
    if scf is None:
        return
    if (method in _D3) != uses_d3(scf):
        raise ValueError('保存数据与 SCF 的 DFT-D3 开关不一致，请重新运行 SCF。')
    if method in _D3:
        version = scf.get('system', 'dftd3_version', 3)
        threebody = version != 2 and scf.get('system', 'dftd3_threebody', True)
        actual = root.findtext(base + 'dftd3_threebody', '').strip().lower().strip('.')
        if (integer(root.findtext(base + 'dftd3_version', '').strip(), 'dftd3_version') != version
                or actual not in (('t', 'true', '1') if threebody else ('f', 'false', '0'))):
            raise ValueError('保存数据与 SCF 的 DFT-D3 版本或三体项不一致，请重新运行 SCF。')
    london = scf.get('system', 'london', False) or _method(scf) in _D2
    if (method in _D2) != london:
        raise ValueError('保存数据与 SCF 的 DFT-D2 开关不一致，请重新运行 SCF。')
    xdm = scf.get('system', 'xdm', False) or _method(scf) in _XDM
    if (method in _XDM) != xdm:
        raise ValueError('保存数据与 SCF 的 XDM 开关不一致，请重新运行 SCF。')
    if xdm and saved is not None and not (Path(saved) / 'xdm.dat').is_file():
        raise ValueError('ph.x 需要本次 SCF 保存的 XDM 系数，缺少 .save/xdm.dat。')


def verify_hessian(path, nat):
    """Verify the full-q header and minimum matrix payload of d3hess_mod.f90."""
    with path.open('rb') as stream:
        stream.readline()
        fields = stream.readline().split()
        offset = stream.tell()
    if len(fields) != 7 or fields[0] != b'System:':
        raise ValueError('DFT-D3 Hessian 的 System 记录无效。')
    if fields[-1].lower().strip(b'.') not in (b'f', b'false'):
        raise ValueError('DFT-D3 色散需要 q_gamma=.false. 的完整 Hessian，不能使用仅限 Γ 的文件。')
    *rep, n, nn = map(int, fields[1:-1])
    cells = math.prod(2 * r + 1 for r in rep)
    if min(rep) < 0 or n != nat or nn != nat * cells:
        raise ValueError('DFT-D3 Hessian 的原胞或超胞原子数不匹配。')
    # Each replica contains (3*nat)^2 F24.16 values, plus indices and newlines.
    if path.stat().st_size - offset < 24 * (3 * nat)**2 * cells:
        raise ValueError('DFT-D3 Hessian 的矩阵数据不完整。')
