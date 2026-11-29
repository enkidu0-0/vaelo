"""A fake Telegram for tests: serves encrypted chunks, accepts uploads, records deletes, can inject failures."""
import threading

from tgdrive.config import CHUNK_ENC


class FakeTelegram:
    def __init__(self):
        self.blobs: dict[int, bytes] = {}
        self.deleted: list[int] = []
        self.uploads: list[int] = []
        self.reads: list[tuple[int, int]] = []
        self.fail_uploads = 0                       # next N uploads raise fail_with() (default: ConnectionError)
        self.fail_with = lambda: ConnectionError("injected failure")
        self.during_upload = None                   # callback run after the bytes are "sent", before returning
        self._next = 100
        self._mu = threading.Lock()

    def add(self, msg_id: int, blob: bytes) -> None:
        self.blobs[msg_id] = blob

    def read_enc_chunk(self, msg_id: int, idx: int) -> bytes:
        self.reads.append((msg_id, idx))
        return self.blobs[msg_id][idx * CHUNK_ENC:(idx + 1) * CHUNK_ENC]

    def upload(self, enc_path, file_uid, size_bytes, progress_cb=None, connections=None) -> int:
        self.connections_used = getattr(self, "connections_used", []) + [connections]
        if self.fail_uploads:
            self.fail_uploads -= 1
            raise self.fail_with()
        data = open(enc_path, "rb").read()
        with self._mu:
            self._next += 1
            mid = self._next
        self.blobs[mid] = data
        self.uploads.append(mid)
        if progress_cb:
            progress_cb(len(data), len(data))
        if self.during_upload:
            self.during_upload()
        return mid

    def upload_range(self, enc_path, offset, length, name, progress_cb=None) -> int:
        """One part of a big file: only bytes [offset, offset+length) become the message."""
        if self.fail_uploads:
            self.fail_uploads -= 1
            raise self.fail_with()
        with open(enc_path, "rb") as f:
            f.seek(offset)
            data = f.read(length)
        assert len(data) == length, "range past the end of the file"
        with self._mu:
            self._next += 1
            mid = self._next
        self.blobs[mid] = data
        self.uploads.append(mid)
        self.range_names = getattr(self, "range_names", []) + [name]
        if progress_cb:
            progress_cb(len(data), len(data))
        if self.during_upload:
            self.during_upload()
        return mid

    def upload_source(self, src, name, progress_cb=None, connections=None) -> int:
        """Like the real bridge: the parts come from an upsource (EncryptingSource encrypts them while "sending")."""
        self.connections_used = getattr(self, "connections_used", []) + [connections]
        if self.fail_uploads:
            self.fail_uploads -= 1
            raise self.fail_with()
        with src:
            data = b"".join(src.part(i) for i in range(src.parts()))
        assert len(data) == src.size
        with self._mu:
            self._next += 1
            mid = self._next
        self.blobs[mid] = data
        self.uploads.append(mid)
        if ".p" in name:
            self.range_names = getattr(self, "range_names", []) + [name]
        if progress_cb:
            progress_cb(len(data), len(data))
        if self.during_upload:
            self.during_upload()
        return mid

    def delete(self, msg_ids) -> None:
        for m in msg_ids:
            self.deleted.append(m)
            self.blobs.pop(m, None)
