"""PW Verlet time units, exact step rounding and menu validation."""
from decimal import Decimal, DecimalException
from fractions import Fraction
import math
import sys

from .qe_values import number as _number

# QE 7.5 Modules/constants.f90 (AU_SEC) and dynamics_module.f90 (2*AU_PS).
RY_TIME_FS = 2e15 * (6.62607015e-34 / math.tau / 4.3597447222071e-18)
# run_pwscf.f90 increments its default INTEGER loop counter past nstep.
MAX_STEPS = 2**31 - 2


def time_value(raw, name, *, allow_zero=False):
    """Accept decimal and Fortran exponent notation, never numeric prefixes."""
    numeric = _number(raw, name)
    try:
        value = Decimal(raw.strip().replace('d', 'e').replace('D', 'e'))
    except DecimalException as exc:
        raise ValueError(f'{name} 超出可表示范围') from exc
    if numeric <= 0 and not (allow_zero and value == 0):
        raise ValueError(f'{name} 必须是有限' + ('非负数' if allow_zero else '正数'))
    return value if value else Decimal(0)


def timing(ps, fs):
    total = time_value(ps, 'MD 模拟总时间 (ps)')
    step = time_value(fs, 'MD 时间步长 (fs)')
    # Round the requested decimal ratio half up, including exact half steps.
    count = math.floor(Fraction(total)*1000/Fraction(step) + Fraction(1, 2))
    if not 1 <= count <= MAX_STEPS:
        raise ValueError(f'按最近整数取整后 nstep 必须为 1 至 {MAX_STEPS}，请调整时间或步长')
    dt = float(step) / RY_TIME_FS
    if not 0 < dt*dt < math.inf:
        raise ValueError('换算后的 dt² 超出 QE Verlet 的浮点数范围')
    # repr round-trips the exact double that will be read by pw.x.
    actual = count * (dt * RY_TIME_FS / 1000)
    return count, repr(dt), actual


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'value':
            print(time_value(*sys.argv[2:]))
        else:
            nstep, dt, ps = timing(*sys.argv[1:])
            print(nstep, dt)
            print(f'MD 取整后共 {nstep} 步，dt = {dt} ℏ/Ry，实际总时长 {ps:.15g} ps。', file=sys.stderr)
            if nstep > 99999:
                print('注意：QE 7.5 的 MD 文本日志步号仅有 5 位，超限步号无法据此提取。', file=sys.stderr)
    except (ValueError, OverflowError) as exc:
        sys.exit(f'MD 时间设置错误：{exc}')
