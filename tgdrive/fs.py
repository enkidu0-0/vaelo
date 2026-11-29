"""FUSE operations.

UPLOAD TRIGGER RULE (measured in Phase 0c): `release` is NOT a reliable "file finished" signal - Finder calls
create -> release (empty file!) -> open/release several times -> open+truncate -> writes. A file is uploaded only
when it has NO open write handles AND no write/truncate/close for 5 s (and size > 0) - see uploader.py.

Rules learned in Phase 0: never name an attribute `lock` (Operations has a lock() method); FUSE-T has no xattrs
(macOS fakes them with ._name files); use_ns = False.

File life cycle: create -> state 'staged' (bytes in the staging folder) -> uploader -> 'uploaded' (bytes only in
Telegram, encrypted). Writing to an uploaded file = copy-on-write: download+decrypt it into a staging file first.
.DS_Store and ._* files are state 'local': kept on this Mac, never uploaded.
"""
import errno
import logging
import os
import stat
import threading
import time

from mfusepy import FuseOSError, Operations

from . import config, crypto
from .bridge import AuthLost
from .uploader import WriteTracker

log = logging.getLogger("fs")
ENOATTR = 93                                         # macOS errno for "no such attribute"
VIRTUAL_NOINDEX = "/.metadata_never_index"           # stops Spotlight from downloading every file to index it
COW_BLOCK = 4 * 1024 * 1024
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_TRUNC


def is_junk(name: str) -> bool:
    return name == ".DS_Store" or name.startswith("._")


class TgDrive(Operations):
    use_ns = False

    def __init__(self, meta, cache, master_key: bytes, staging_dir, local_dir=None, tracker=None,
                 on_auth_lost=None, size_limit: int = config.MAX_FILE_ENC):
        self.meta, self.cache, self._master = meta, cache, master_key
        self.staging_dir = str(staging_dir)
        self.local_dir = str(local_dir or staging_dir)
        self.tracker = tracker or WriteTracker()
        self._on_auth_lost, self.size_limit = on_auth_lost, size_limit
        self._fhs: dict[int, dict] = {}
        self._fh_mu = threading.Lock()
        self._next_fh = 1
        self._uid, self._gid = os.getuid(), os.getgid()

    # ---------- helpers ----------
    def _node(self, path: str) -> dict:
        n = self.meta.lookup(path)
        if n is None:
            raise FuseOSError(errno.ENOENT)
        return n

    def _parent_and_name(self, path: str):
        parent_path, name = os.path.split(path)
        parent = self._node(parent_path or "/")
        if not parent["is_dir"]:
            raise FuseOSError(errno.ENOTDIR)
        return parent, name

    def _attr(self, mode: int, size: int, mtime: float, ctime: float, nlink: int) -> dict:
        return dict(st_mode=mode, st_nlink=nlink, st_size=size, st_mtime=mtime, st_atime=mtime, st_ctime=ctime,
                    st_uid=self._uid, st_gid=self._gid)

    def _file_key(self, node: dict):
        if not node.get("msg_id") or not node.get("key_wrapped"):
            return None                                    # empty or not-yet-uploaded file
        return crypto.unwrap(self._master, node["key_wrapped"], node["file_uid"])

    def _new_handle(self, node, key, write: bool) -> int:
        with self._fh_mu:
            fh = self._next_fh
            self._next_fh += 1
            self._fhs[fh] = dict(id=node["id"] if node else None, key=key, uid=node["file_uid"] if node else None,
                                 write=write)
        if write:
            self.tracker.open_writer(node["id"])
        return fh

    def _check_size(self, new_size: int) -> None:
        if crypto.enc_size(new_size) > self.size_limit:
            raise FuseOSError(errno.EFBIG)

    def _ensure_staged(self, node_id: int, discard: bool = False) -> dict:
        """Make sure the file's bytes are in a local staging file (copy-on-write for uploaded files).
        Caller holds the node lock."""
        n = self.meta.get(node_id)
        if n["state"] in ("staged", "local"):
            return n
        if n["state"] == "uploading":
            self.meta.update(node_id, state="staged")      # the uploader will notice the generation change
            return self.meta.get(node_id)
        path = os.path.join(self.staging_dir, f"{node_id}.stage")
        if n["msg_id"] and n["size"] > 0 and not discard:
            key = self._file_key(n)
            tmp = path + ".part"
            with open(tmp, "wb") as out:
                off = 0
                while off < n["size"]:
                    part = self.cache.read(n, key, off, COW_BLOCK)
                    if not part:
                        raise FuseOSError(errno.EIO)
                    out.write(part)
                    off += len(part)
            os.replace(tmp, path)
        else:
            open(path, "wb").close()
        self.meta.update(node_id, state="staged", staging=path)
        return self.meta.get(node_id)

    def _io_error(self, e: Exception, what: str):
        if isinstance(e, FuseOSError):
            raise e
        if isinstance(e, AuthLost):
            log.error("Telegram session lost")
            if self._on_auth_lost:
                self._on_auth_lost()
        elif isinstance(e, crypto.InvalidTag):
            log.error("corrupt or tampered chunk while %s", what)
        else:
            log.error("%s failed: %s %s", what, type(e).__name__, e)
        raise FuseOSError(errno.EIO)

    # ---------- metadata ----------
    def getattr(self, path, fh=None):
        if path == VIRTUAL_NOINDEX:
            now = time.time()
            return self._attr(stat.S_IFREG | 0o444, 0, now, now, 1)
        n = self._node(path)
        if n["is_dir"]:
            return self._attr(stat.S_IFDIR | 0o755, 0, n["mtime"], n["ctime"], 2)
        return self._attr(stat.S_IFREG | 0o644, n["size"], n["mtime"], n["ctime"], 1)

    def readdir(self, path, fh):
        n = self._node(path)
        if not n["is_dir"]:
            raise FuseOSError(errno.ENOTDIR)
        names = [".", ".."] + [c["name"] for c in self.meta.children(n["id"])]
        if path == "/":
            names.append(VIRTUAL_NOINDEX.lstrip("/"))
        return names

    def access(self, path, amode):
        if path != VIRTUAL_NOINDEX:
            self._node(path)
        return 0

    def statfs(self, path):
        return dict(f_bsize=4096, f_frsize=4096, f_blocks=1 << 28, f_bfree=1 << 28, f_bavail=1 << 28,
                    f_files=1 << 20, f_ffree=1 << 20)

    def getxattr(self, path, name, position=0):
        raise FuseOSError(ENOATTR)

    def listxattr(self, path):
        return []

    def setxattr(self, path, name, value, options, position=0):
        return 0

    def removexattr(self, path, name):
        return 0

    def chmod(self, path, mode):
        return 0

    def chown(self, path, uid, gid):
        return 0

    def utimens(self, path, times=None):
        if path == VIRTUAL_NOINDEX:
            return 0
        n = self._node(path)
        if times and times[1]:
            self.meta.update(n["id"], mtime=float(times[1]))
        return 0

    def flush(self, path, fh):
        return 0

    def fsync(self, path, datasync, fh):
        return 0

    # ---------- folders ----------
    def mkdir(self, path, mode):
        parent, name = self._parent_and_name(path)
        try:
            self.meta.create(parent["id"], name, True)
        except FileExistsError:
            raise FuseOSError(errno.EEXIST)
        except ValueError:
            raise FuseOSError(errno.EINVAL)
        return 0

    def rmdir(self, path):
        n = self._node(path)
        if not n["is_dir"]:
            raise FuseOSError(errno.ENOTDIR)
        if n["id"] == 1:
            raise FuseOSError(errno.EBUSY)
        if self.meta.children(n["id"]):
            raise FuseOSError(errno.ENOTEMPTY)
        self.meta.trash(n["id"])
        return 0

    def rename(self, old, new):
        src = self._node(old)
        parent, name = self._parent_and_name(new)
        try:
            self.meta.rename(src["id"], parent["id"], name)
        except FileNotFoundError:
            raise FuseOSError(errno.ENOENT)
        except FileExistsError:
            raise FuseOSError(errno.EEXIST)
        except NotADirectoryError:
            raise FuseOSError(errno.ENOTDIR)
        except ValueError:
            raise FuseOSError(errno.EINVAL)
        except OSError as e:
            raise FuseOSError(e.errno or errno.EIO)
        return 0

    def unlink(self, path):
        n = self._node(path)
        if n["is_dir"]:
            raise FuseOSError(errno.EISDIR)
        if n["state"] == "local":                           # Finder junk: gone for good, it was never in Telegram
            with self.tracker.locks.get(n["id"]):
                self.meta.delete_row(n["id"])
                try:
                    os.unlink(n["staging"])
                except (OSError, TypeError):
                    pass
        else:
            with self.tracker.locks.get(n["id"]):
                if n["state"] == "staged" and n["size"] == 0:        # empty and never uploaded: nothing worth keeping
                    ok, _ = self.meta.finalize_empty(n["id"], n["generation"])
                    if ok and n["staging"]:
                        try:
                            os.unlink(n["staging"])
                        except OSError:
                            pass
                self.meta.trash(n["id"])                    # 30-day trash; a staged file WITH data keeps its staging
        return 0

    # ---------- opening / creating ----------
    def create(self, path, mode, fi=None):
        parent, name = self._parent_and_name(path)
        local = is_junk(name)
        try:
            node = self.meta.create(parent["id"], name, False, size=0, state="local" if local else "staged")
        except FileExistsError:
            raise FuseOSError(errno.EEXIST)
        except ValueError:
            raise FuseOSError(errno.EINVAL)
        folder = self.local_dir if local else self.staging_dir
        staging = os.path.join(folder, f"{node['id']}.{'local' if local else 'stage'}")
        open(staging, "wb").close()
        self.meta.update(node["id"], staging=staging)
        return self._new_handle(self.meta.get(node["id"]), None, write=True)

    def open(self, path, flags):
        if path == VIRTUAL_NOINDEX:
            if flags & WRITE_FLAGS:
                raise FuseOSError(errno.EACCES)
            return self._new_handle(None, None, write=False)
        node = self._node(path)
        if node["is_dir"]:
            raise FuseOSError(errno.EISDIR)
        write = bool(flags & WRITE_FLAGS)
        try:
            key = self._file_key(node)
        except crypto.InvalidTag:
            log.error("cannot unwrap the key of %s (wrong master key?)", path)
            raise FuseOSError(errno.EIO)
        fh = self._new_handle(node, key, write=write)
        if flags & os.O_TRUNC:
            try:
                self.truncate(path, 0)
            except FuseOSError:
                self.release(path, fh)
                raise
        return fh

    def release(self, path, fh):
        with self._fh_mu:
            h = self._fhs.pop(fh, None)
        if h and h["write"] and h["id"] is not None:
            self.tracker.close_writer(h["id"])
        return 0

    # ---------- reading ----------
    def read(self, path, size, offset, fh):
        h = self._fhs.get(fh)
        if h is None:
            raise FuseOSError(errno.EBADF)
        if h["id"] is None:
            return b""                                     # the virtual .metadata_never_index file
        try:
            for attempt in (1, 2):
                node = self.meta.get(h["id"])
                if node is None or node["deleted_at"] is not None:
                    raise FuseOSError(errno.ENOENT)
                if node["state"] != "uploaded":            # staged / uploading / local: serve from the local file
                    try:
                        with open(node["staging"], "rb") as f:
                            f.seek(offset)
                            return f.read(size)
                    except FileNotFoundError:
                        if attempt == 2:
                            raise
                        continue                           # an upload just committed and removed it: re-read the row
                if node["size"] == 0 or not node["msg_id"]:
                    return b""
                key = h["key"]
                if node["file_uid"] != h["uid"]:           # file was edited + re-uploaded since this handle opened
                    key, h["key"], h["uid"] = self._file_key(node), self._file_key(node), node["file_uid"]
                return self.cache.read(node, key, offset, size)
        except Exception as e:
            self._io_error(e, f"reading {path} at {offset}")

    # ---------- writing ----------
    def write(self, path, data, offset, fh):
        h = self._fhs.get(fh)
        if h is None or h["id"] is None or not h["write"]:
            raise FuseOSError(errno.EBADF)
        nid = h["id"]
        try:
            with self.tracker.locks.get(nid):
                n = self.meta.get(nid)
                if n is None or n["deleted_at"] is not None:
                    raise FuseOSError(errno.ENOENT)
                new_size = max(n["size"], offset + len(data))
                if n["state"] != "local":
                    self._check_size(new_size)
                n = self._ensure_staged(nid)
                fd = os.open(n["staging"], os.O_WRONLY)
                try:
                    os.pwrite(fd, data, offset)
                finally:
                    os.close(fd)
                self.meta.touch_write(nid, new_size)
                self.tracker.touch(nid)
            return len(data)
        except Exception as e:
            self._io_error(e, f"writing {path}")

    def truncate(self, path, length, fh=None):
        if path == VIRTUAL_NOINDEX:
            return 0
        h = self._fhs.get(fh) if fh is not None else None
        n = self.meta.get(h["id"]) if h and h["id"] is not None else self._node(path)
        if n is None:
            raise FuseOSError(errno.ENOENT)
        if n["is_dir"]:
            raise FuseOSError(errno.EISDIR)
        nid = n["id"]
        try:
            with self.tracker.locks.get(nid):
                if n["state"] != "local":
                    self._check_size(length)
                n = self._ensure_staged(nid, discard=(length == 0))
                os.truncate(n["staging"], length)
                self.meta.touch_write(nid, length)
                self.tracker.touch(nid)
            return 0
        except Exception as e:
            self._io_error(e, f"truncating {path}")
