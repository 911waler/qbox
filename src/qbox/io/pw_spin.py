"""QE 7.5 collinear spin settings for the PW input generator."""
import sys

from .band_count import scalar_filling
from .qe_values import number
from .upf_valence import read_valence


def initial_value(mode, value):
    if not value.isascii() or mode not in {"fraction", "site"}:
        raise ValueError("请选择统一的自旋极化率或逐原子磁矩模式，并填写数值")
    moment = number(value, "初始磁矩")
    if moment == 0 and any(ch in "123456789" for ch in value.lower().replace("d", "e").split("e")[0]):
        raise ValueError("初始磁矩太小，双精度下会变为零")
    if mode == "fraction" and abs(moment) >= 1:
        raise ValueError("自旋极化率必须严格在 -1 与 1 之间。逐原子磁矩请先切换至 μB 模式")
    return moment


def starting_values(mode, rows):
    """Serialize all initial values in one convention, in ATOMIC_SPECIES order."""
    moments = [initial_value(mode, raw) for raw, _ in rows]
    if not any(moments):
        return []
    if mode == "site":
        valences = [read_valence(path) for _, path in rows]
        for i, (moment, charge) in enumerate(zip(moments, valences), 1):
            if abs(moment) > charge:
                raise ValueError(f"第 {i} 类原子磁矩的绝对值超过赝势价电子数 {charge:g}，QE 会截断")
        # PW/src/input.f90 divides EVERY entry by its own Z when ANY |m| >= 1.
        # For all-small moments explicitly give PW the fractions it expects.
        if max(map(abs, moments)) < 1:
            fractions = [m / z for m, z in zip(moments, valences)]
            if any(abs(f) >= 1 or (f == 0 and m != 0) for f, m in zip(fractions, moments)):
                raise ValueError("这些逐原子磁矩无法用 QE 的统一自旋极化率模式表示")
            print(" 已按各物种的赝势价电子数将全部初始磁矩换算为自旋极化率。", file=sys.stderr)
            return [f"{value:.17g}" for value in fractions]
        print(" QE 7.5 将全部初始磁矩按逐原子 μB 解释。", file=sys.stderr)
    return [raw.strip() for raw, _ in rows]


def fixed_count(electrons):
    if not electrons:
        raise ValueError("无法核对总磁矩，请检查所选 UPF 的价电子数")
    nelec = number(electrons, "电子数")
    if round(nelec) < 1 or abs(nelec - round(nelec)) >= 1e-8:
        raise ValueError("固定占据的自旋通道需要整数电子数")
    return round(nelec)


def bounded_total(raw, electrons):
    """Fractional spin populations are allowed for broadened occupations."""
    moment = number(raw, "tot_magnetization")
    nelec = number(electrons, "电子数")
    if nelec <= 0 or moment < -9999 or abs(moment) > nelec + 1e-8:
        raise ValueError("总磁矩不得小于 -9999，绝对值不能超过总电子数")
    return moment


def fixed_total(raw, electrons):
    """A fixed LSDA state needs nonnegative integral (N ± M)/2 in both channels."""
    total = bounded_total(raw, electrons)
    if not total.is_integer():
        raise ValueError("固定占据的 tot_magnetization 必须是大于等于 -9999 的整数")
    moment, count = int(total), fixed_count(electrons)
    if abs(moment) > count or (count - moment) % 2:
        raise ValueError(f"总磁矩应与电子数 {count} 同奇偶，且绝对值不超过 {count}")
    return moment


if __name__ == "__main__":
    try:
        match sys.argv[1:]:
            case ["check", mode, value]:
                initial_value(mode, value)
            case ["initial", mode, *fields] if len(fields) % 2 == 0:
                print(*starting_values(mode, list(zip(fields[::2], fields[1::2]))))
            case ["filling", electrons]:
                print(scalar_filling(number(electrons, "电子数")))
            case ["broadened", raw, electrons]:
                print(f"{bounded_total(raw, electrons):.17g}")
            case ["count", electrons]:
                print(fixed_count(electrons))
            case ["total", raw, electrons]:
                print(fixed_total(raw, electrons))
            case _:
                raise ValueError("自旋设置参数不完整")
    except (OSError, ValueError) as exc:
        sys.exit(f"自旋设置无效：{exc}")
