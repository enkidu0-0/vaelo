"""What an upload reads its 512 KiB parts from.

EncryptingSource encrypts each part just before it is sent, straight from the plain staging file: no encrypted copy
is written first, so the first byte leaves at once and the Mac writes the data once instead of twice. This works
because one upload part is exactly one encrypted chunk (crypto.py: chunk i = 12-byte nonce + AES-GCM of plain bytes
[i*CHUNK_PLAIN, (i+1)*CHUNK_PLAIN) + tag, bound to its index and to "last"), so any part can be made on its own and
a big file's later Telegram upload ("part" message) can be made again after a restart from the same key.

The file is opened once; a file replaced by the native drive (os.replace = new inode) keeps being read consistently.
A file changed in place so that it got shorter raises FileChanged; any other change is caught by the generation
check when the upload is committed (the upload is then thrown away and done again).
"""
import os

from . import crypto
from .config import CHUNK_ENC, CHUNK_PLAIN, OVERHEAD

PART = CHUNK_ENC                       # Telegram upload part size (512 KiB) == one encrypted chunk


class FileChanged(Exception):
    """The file is not the size it was when its upload started: it is being changed. Try again later."""


class EncryptingSource:
    """Encrypted chunks [first, first+count) of a plain file, made while uploading. size = their encrypted bytes."""

    def __init__(self, path, file_key: bytes, file_uid: bytes, plain_size: int, first: int = 0, count: int | None = None):
        self.path, self.key, self.uid, self.plain_size = path, file_key, file_uid, plain_size
        self.n_total = crypto.chunk_count(plain_size)
        self.first = first
        self.count = self.n_total - first if count is None else count
        if self.first < 0 or self.count < 1 or self.first + self.count > self.n_total:
            raise ValueError("chunk range outside the file")
        last = self.first + self.count - 1
        self.size = (self.count - 1) * CHUNK_ENC + self._plain_len(last) + OVERHEAD
        self._f = None

    def _plain_len(self, idx: int) -> int:
        return min(CHUNK_PLAIN, self.plain_size - idx * CHUNK_PLAIN)

    def __enter__(self):
        self._f = open(self.path, "rb")
        if os.fstat(self._f.fileno()).st_size != self.plain_size:
            self._f.close()
            raise FileChanged(f"{self.path} is not {self.plain_size} bytes any more")
        return self

    def __exit__(self, *exc):
        if self._f:
            self._f.close()
            self._f = None

    def parts(self) -> int:
        return self.count

    def part(self, i: int) -> bytes:
        """Upload part i of this range (= encrypted chunk first+i of the file)."""
        idx = self.first + i
        want = self._plain_len(idx)
        self._f.seek(idx * CHUNK_PLAIN)
        plain = self._f.read(want)
        if len(plain) != want:
            raise FileChanged(f"{self.path} got shorter while uploading")
        return crypto.encrypt_chunk(self.key, self.uid, idx, plain, idx == self.n_total - 1)

    def read_all(self) -> bytes:
        """Every part joined (tests and the fake Telegram)."""
        with self:
            return b"".join(self.part(i) for i in range(self.count))


class FileRangeSource:
    """Bytes [offset, offset+length) of a file that is already encrypted (index backups, dev tools)."""

    def __init__(self, path, offset: int = 0, length: int | None = None):
        self.path, self.offset = path, offset
        self.size = (os.path.getsize(path) - offset) if length is None else length
        self._f = None

    def __enter__(self):
        self._f = open(self.path, "rb")
        return self

    def __exit__(self, *exc):
        if self._f:
            self._f.close()
            self._f = None

    def parts(self) -> int:
        return -(-self.size // PART)

    def part(self, i: int) -> bytes:
        self._f.seek(self.offset + i * PART)
        return self._f.read(min(PART, self.size - i * PART))
