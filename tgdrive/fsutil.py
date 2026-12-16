"""Small file helpers that behave the same on macOS and Windows."""
import os


def write_at(path: str, data: bytes, offset: int) -> None:
    """Write `data` into an existing file at `offset` (growing it with zeros if the offset is past the end)."""
    if hasattr(os, "pwrite"):
        fd = os.open(path, os.O_WRONLY)
        try:
            os.pwrite(fd, data, offset)
        finally:
            os.close(fd)
        return
    with open(path, "r+b") as f:               # Windows has no pwrite
        f.seek(offset)
        f.write(data)
