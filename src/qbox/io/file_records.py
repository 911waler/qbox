"""Stream large scientific files and install small records atomically."""
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile


def digest(path):
    result = sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def write_text(path, text):
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"拒绝改写符号链接 {path}")
    if path.is_file() and path.read_text() == text:
        return
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(text)
            stream.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
