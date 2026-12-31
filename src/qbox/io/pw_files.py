"""Inventory QE 7.5 restart density and portable wave functions."""
import math
import struct
import sys

from .file_records import digest
from .qe_lattice import BOHR_ANGSTROM


def version(path):
    """Cheap identity for large files, including replacement with a preserved mtime."""
    stat = path.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def check_saved_pseudos(save, upfs):
    """QE prefers restart_dir over pseudo_dir when a saved copy exists."""
    for name, expected in upfs.items():
        path = save / name
        if path.exists() and digest(path) != expected:
            raise ValueError(f"{path} 与 SCF 输入赝势不同，请从原赝势重新计算 SCF")


def one_file(save, stem):
    files = [save / (stem + ext) for ext in (".dat", ".hdf5") if (save / (stem + ext)).is_file()]
    if len(files) != 1 or not files[0].stat().st_size:
        raise ValueError(f"{save} 中的 {stem} 缺失、为空或有多种格式")
    return files[0]


# PW/src/io_rho_xml.f90 writes these in the same SCF call as charge-density.
AUXILIARY = ("paw.txt", "occup.txt", "Hubbard_m_order.txt", "ekin-density.dat", "ekin-density.hdf5")


def density_inventory(save, names, before=None):
    """Snapshot only active terms. A stale auxiliary from a different model is irrelevant."""
    charge = one_file(save, "charge-density")
    files = [charge]
    for name in sorted(names):
        if name not in AUXILIARY:
            raise ValueError(f"未知的 SCF 密度分量 {name}")
        if name.startswith("ekin-density."):
            path = one_file(save, "ekin-density")
            if path.suffix != charge.suffix or path.name != name:
                raise ValueError("动能密度与 SCF 电荷密度文件格式不一致")
        else:
            path = save / name
        files.append(path)
    records = {}
    for path in files:
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"缺少有效的 SCF 密度分量 {path}")
        stamp = version(path)
        if before is not None and stamp == before.get(path.name):
            raise ValueError(f"本次 SCF 未更新 {path.name}，不能沿用旧密度")
        records[path.name] = dict(name=path.name, sha256=digest(path), version=stamp)
    return records.pop(charge.name), records


def _dataset(handle, name, shape):
    # qeh5_set_space doubles the fastest dimension for complex numbers.
    data = handle[name]
    if data.shape != shape or data.id.get_storage_size() == 0:
        raise ValueError(f"{handle.filename} 的 {name} 数据缺失或维数与文件头不符")
    # Touch the last element to catch an inaccessible final block.
    data[(-1,) * len(shape)]


def _record(stream, order, size):
    marker = struct.pack(order + "i", size) if size <= 2**31 - 1 else None
    if not marker or stream.read(4) != marker:
        raise ValueError(f"{stream.name} 的 Fortran 记录长度无效或不支持")
    stream.seek(size, 1)
    if stream.read(4) != marker:
        raise ValueError(f"{stream.name} 的 Fortran 记录不完整")


def check_density_header(path, *, require_header=True):
    """Check a discovered QE 7.5 density and return the stored channel count."""
    if path.suffix == ".hdf5":
        try:
            import h5py
        except ImportError as exc:
            if require_header:
                raise ValueError("需要 h5py 核验已有的 HDF5 电荷密度") from exc
            print(" 未安装 h5py，电荷密度仅核对来源摘要，未核对内部通道。", file=sys.stderr)
            return None
        with h5py.File(path, "r") as handle:
            ngm, spin = (int(handle.attrs[key].item()) for key in ("ngm_g", "nspin"))
            if ngm < 1 or spin not in (1, 2, 4):
                raise ValueError(f"{path} 的 G 向量数或密度通道数无效")
            _dataset(handle, "MillerIndices", (ngm, 3))
            names = ("rhotot_g", "m_x", "m_y", "m_z") if spin == 4 else ("rhotot_g", "rhodiff_g")
            for name in names[:spin]:
                _dataset(handle, name, (2 * ngm,))
            return spin
    with path.open("rb") as stream:
        header = stream.read(20)
        if len(header) == 20:
            for order in ("<", ">"):
                start, _, ngm, spin, end = struct.unpack(order + "5i", header)
                if start == end == 12 and ngm > 0 and spin in (1, 2, 4):
                    _record(stream, order, 72)
                    _record(stream, order, 12 * ngm)
                    for _ in range(spin):
                        _record(stream, order, 16 * ngm)
                    return spin
    raise ValueError(f"{path} 不是完整的 QE 7.5 电荷密度")


def check_density_spin(path, info):
    """SCF densities have one, two, or four channels depending on magnetization."""
    channels = check_density_header(path, require_header=False)
    spinor = info["noncolin"].lower() in ("true", "t", "1")
    lsda = info["lsda"].lower() in ("true", "t", "1")
    if channels is not None and (not spinor or "domag" in info):
        expected = 4 if spinor and info["domag"] else 2 if lsda else 1
        if channels != expected:
            raise ValueError("SCF 保存密度的通道数与 XML 中的自旋和磁化开关不符")
    return spinor


def _header(path, h5py):
    # QE Modules/io_base.f90 write_wfc, standard 4-byte Fortran record markers.
    if path.suffix == ".hdf5":
        if h5py is None:
            return None
        with h5py.File(path, "r") as handle:
            attrs = handle.attrs
            values = [int(attrs[name].item()) for name in ("ik", "ispin", "npol", "nbnd")]
            igwx = int(attrs["igwx"].item())
            _dataset(handle, "MillerIndices", (igwx, 3))
            _dataset(handle, "evc", (values[3], 2 * values[2] * igwx))
            return (*values, attrs["xk"].reshape(-1).tolist())
    with path.open("rb") as stream:
        data = stream.read(76)
    if len(data) != 76:
        raise ValueError(f"{path} 波函数文件头不完整")
    for order in ("<", ">"):
        if struct.unpack_from(order + "i", data)[0] == 44:
            ik, x, y, z, spin = struct.unpack_from(order + "i3di", data, 4)
            end, size, _, igwx, npol, nbnd, tail = struct.unpack_from(order + "7i", data, 48)
            # Header, reciprocal vectors, Miller indices, then nbnd complex arrays.
            minimum = 76 + 80 + 8 + 12*igwx + nbnd*(8 + 16*igwx*npol)
            if (end, size, tail) != (44, 16, 16) or igwx <= 0 or path.stat().st_size < minimum:
                raise ValueError(f"{path} 波函数记录损坏或截断")
            if npol not in (1, 2) or nbnd < 1:
                raise ValueError(f"{path} 的旋量维数或能带数无效")
            with path.open("rb") as stream:
                stream.seek(76)
                _record(stream, order, 72)
                _record(stream, order, 12 * igwx)
                # QE uses a fixed size for every band. Check the last record
                # without seeking through all bands on a shared filesystem.
                stream.seek((nbnd - 1) * (8 + 16 * igwx * npol), 1)
                _record(stream, order, 16 * igwx * npol)
            return ik, spin, npol, nbnd, [x, y, z]
    raise ValueError(f"{path} 不是支持的 QE 7.5 Fortran 波函数格式")


def wave_inventory(save, info, suffix, before, *, require_header=False, stem_prefix="wfc"):
    points, alat = info["points"], info["alat"]
    if not math.isfinite(alat) or alat <= 0 or len(points) != int(info["nks"]) or not points:
        raise ValueError("XML 中晶格尺度或 k 点数无效")
    channels = ("up", "dw") if "actual_nbnd_up" in info else ("",)
    npol = 2 if info["noncolin"].lower() in ("true", "t", "1") else 1
    if suffix == ".hdf5":
        try:
            import h5py
        except ImportError as exc:
            if require_header:
                raise ValueError(f"需要 h5py 核对 {stem_prefix} 的 HDF5 文件头和数据") from exc
            print(" 未安装 h5py，仅核对 HDF5 波函数文件版本和完整编号，未比对内部属性。", file=sys.stderr)
            h5py = None
    else:
        h5py = None
    records = {}
    for spin, channel in enumerate(channels, 1):
        nbnd = info["actual_nbnd" + ("_" + channel if channel else "")]
        for ik, (point, _) in enumerate(points, 1):
            path = one_file(save, f"{stem_prefix}{channel}{ik}")
            current = version(path)
            if path.suffix != suffix or current == before.get(path.name):
                raise ValueError(f"{path} 格式不一致或不是本次生成")
            header = _header(path, h5py)
            if header is not None:
                expected = [x * math.tau * BOHR_ANGSTROM / alat for x in point]
                if (header[:4] != (ik, spin, npol, nbnd) or len(header[4]) != 3 or
                        not all(math.isclose(a, b, abs_tol=1e-7, rel_tol=1e-6)
                                for a, b in zip(header[4], expected))):
                    raise ValueError(f"{path} 与 XML 的 k 点、自旋、旋量维数或带数不符")
            records[path.name] = current
    return records
