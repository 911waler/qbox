"""Merge compatible pw.x MD logs, retaining PWSCF headers and verified new frames."""
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile

from .qe_trajectory import _DYNAMICS, _JOB, _STEP_HEADER, iter_frames
from .qe_values import NUMBER_PATTERN, number


# PW/src/run_pwscf.f90 calls electrons() and forces() before move_ions().
# Shortened logs sometimes retain just the converged energy or forces.
_SCF_START = re.compile(r'\s*(?:Self-consistent Calculation\s*$|!\s*total energy\s*=|'
                        r'Forces acting on atoms\b)', re.I)
_SPECIES = re.compile(r'\s*atomic species\s+valence\s+mass\s+pseudopotential\s*$', re.I)
_SPECIES_ROW = re.compile(rf'\s*(\S+)\s+({NUMBER_PATTERN})\s+({NUMBER_PATTERN})(?=\s|$)')


def _fingerprint(frame):
    # Compare every coordinate, cell and constraint on repeated iterations.
    # Require exact agreement at printed precision. Keep memory O(steps+nat).
    data = (frame.ibrav, frame.alat, frame.cell, frame.atoms, frame.flags, number(frame.time))
    return hashlib.sha256(repr(data).encode()).digest()


class _History:
    def __init__(self):
        self.frames = {}
        self.species = {}
        self.last = self.first = None
        self.dt_fs = None
        self.identity = self.fixed_cell = None

    def checked_lines(self, source):
        # summary.f90 prints the complete label and five decimals of mass.
        # md_init prints only two characters of the label and two decimals.
        in_table = False
        for raw in source:
            if in_table and (row := _SPECIES_ROW.match(raw)):
                label, valence, mass = row.groups()
                values = number(valence), number(mass)
                if self.species.setdefault(label, values) != values:
                    raise ValueError(f'物种 {label} 的赝势价电子数或原子质量发生变化')
            else:
                in_table = _SPECIES.match(raw)
            yield raw

    def _check_time(self, earlier, current):
        # QE 7.5 writes F8.4 in ps for elapsed time, F8.4 in fs for dt.
        # Allow half a last digit at each endpoint and in the stated dt.
        count = current[0]-earlier[0]
        elapsed_fs = 1000*(current[1]-earlier[1])
        tolerance = (.1 if earlier[0] else .05) + .00005*count + 1e-7
        if elapsed_fs < 0 or abs(elapsed_fs-count*self.dt_fs) > tolerance:
            raise ValueError('相邻或累计时间与 MD 步长不一致')

    def accept(self, frame, job_first):
        if not frame.dynamics or not frame.step or not frame.time or frame.ibrav is None:
            raise ValueError('缺少独立作业的步号、时间或晶格类型')
        step, time = int(frame.step), number(frame.time)
        if step < 1:
            raise ValueError('MD 步号必须从正整数开始')
        if frame.dt_fs:
            dt_fs = number(frame.dt_fs)
            if self.dt_fs is not None and dt_fs != self.dt_fs:
                raise ValueError('时间步长无效或发生变化')
            self.dt_fs = dt_fs
        if self.dt_fs is None:
            raise ValueError('首段缺少可核对的 Time step（fs）')
        if step == 1:
            self._check_time((0, 0), (step, time))
        identity = (frame.ibrav, tuple(x for x, _ in frame.atoms), frame.flags, frame.variable)
        if self.identity is None:
            self.identity, self.fixed_cell = identity, (frame.alat, frame.cell)
        elif identity != self.identity:
            raise ValueError('晶格类型、原子数、标签、次序、约束或变胞模式发生变化')
        if not frame.variable and (frame.alat, frame.cell) != self.fixed_cell:
            raise ValueError('固定晶胞或 alat 发生变化')
        digest = _fingerprint(frame)
        if step in self.frames:
            if self.frames[step] != digest:
                raise ValueError(f'第 {step} 步与已记录帧冲突，可能为步号重置或不同的计算')
            return False
        if self.last is not None:
            if step != self.last[0]+1:
                raise ValueError(f'步号重置或不连续：{self.last[0]} → {step}')
            if job_first is None and frame.variable:
                raise ValueError('变胞续算需要重叠帧核对边界晶胞和原子坐标')
            for start in (self.first, self.last, job_first):
                if start is not None:
                    self._check_time(start, (step, time))
        else:
            self.first = step, time
        self.last = step, time
        self.frames[step] = digest
        return True


def _append(source, target, history):
    """Stream through the same parser used by XYZ/CIF. Any failure discards the stage."""
    job = added = overlap = 0
    previous = pending = job_first = None

    def lines():
        nonlocal job, added, overlap, previous, pending, job_first
        scf_start = dt_line = None
        keep = True
        for raw in history.checked_lines(source):
            if _JOB.match(raw):
                if pending is not None or (job and not added):
                    raise ValueError('上个 PWSCF 作业存在缺帧或没有可确认的新帧')
                job += 1
                added = overlap = 0
                previous = job_first = None
                scf_start = dt_line = None
                keep = True
            elif _STEP_HEADER.match(raw):
                if ';' in raw:
                    raise ValueError('变胞日志的时间属于移动前的结构，不能按 Verlet 的帧时间合并')
                match = _DYNAMICS.match(raw)
                if not job or not match or pending is not None:
                    raise ValueError('缺少 PWSCF 作业头、有效迭代号或上一步坐标')
                pending = int(match[1])
                if previous is not None and pending != previous+1:
                    raise ValueError('同一 PWSCF 作业内步号重置、重复或跳步')
                keep = pending not in history.frames
                if not keep and scf_start is not None:
                    # Drop this step's preceding SCF, never the next step's.
                    # Rewind the staging file instead of buffering a large SCF.
                    target.seek(scf_start)
                    target.truncate()
                    if dt_line:
                        target.write(dt_line)
                scf_start = dt_line = None
            elif not added and history.frames and pending is None:
                if scf_start is None and _SCF_START.match(raw):
                    scf_start = target.tell()
                    keep = True
                elif scf_start is not None and raw.lstrip().lower().startswith('time step'):
                    dt_line = raw
            if keep:
                target.write(raw)
            yield raw

    before = len(history.frames)
    for frame in iter_frames(lines(), require_cell=True):
        if pending is None or frame.step == '' or pending != int(frame.step) or frame.job != job:
            raise ValueError('每个 Entering Dynamics 块必须对应唯一完整的坐标表')
        new = history.accept(frame, job_first)
        if job_first is None:
            job_first = pending, number(frame.time)
            if not frame.dt_fs:
                print('续段未重印 Time step，按已有步长与输出时间的打印精度核对。', file=sys.stderr)
            if new and len(history.frames) > 1:
                print('续段无重叠帧，日志可核对步号、时间及结构设置，无法独立证明重启来源。', file=sys.stderr)
        if new:
            if not added and overlap:
                print(f'已核对并去除 {overlap} 个重复帧。', file=sys.stderr)
            added += 1
        else:
            overlap += 1
        previous, pending = pending, None
    if pending is not None or not job or not added:
        raise ValueError('缺少完整的 PWSCF 续段，或整段没有可确认的新帧')
    target.write('\n')
    print(f'已核对 {source.name}，新增 {len(history.frames)-before} 帧。', file=sys.stderr)


def merge(output, *files):
    if len(files) < 2:
        raise ValueError('请按时间顺序提供至少两份 MD 日志')
    output = Path(output)
    if os.path.lexists(output):
        raise ValueError(f'输出已存在，请更换文件名：{output}')
    history = _History()
    with tempfile.NamedTemporaryFile(mode='w+', encoding='utf-8', dir=output.parent,
                                     prefix='.qbox-md-merge.') as target:
        for path in files:
            with open(path, encoding='utf-8') as source:
                try:
                    _append(source, target, history)
                except ValueError as exc:
                    raise ValueError(f'{path}: {exc}') from exc
        # Removing overlap must never remove scale/cell metadata needed by
        # another frame. Verify what the downstream menus will actually read.
        target.seek(0)
        count = 0
        for frame in iter_frames(target, require_cell=True):
            expected = history.first[0]+count
            if int(frame.step) != expected or _fingerprint(frame) != history.frames.get(expected):
                raise ValueError('去除重复帧后结构或时间信息发生变化')
            count += 1
        if count != len(history.frames):
            raise ValueError('输出帧数与核对记录不一致')
        os.link(target.name, output)  # Publish without overwriting an existing result.
    print(f'合并后的输出文件：{output}，共 {count} 帧，最终第 {history.last[0]} 步，{history.last[1]} ps。')


if __name__ == '__main__':
    try:
        merge(*sys.argv[1:])
    except (OSError, ValueError, OverflowError) as exc:
        sys.exit(f'MD 合并失败：{exc}')
