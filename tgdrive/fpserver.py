"""Local socket server for the native Finder drive (File Provider extension).

The extension is a sandboxed Swift program; it cannot touch Telegram, the database or the keys. It asks THIS thread, inside
the drive daemon, for folder listings and file bytes. One request per connection: a JSON line in, a JSON line out, then (for
`read`) the raw bytes. Version 1 also changes the tree (mkdir, rename, delete, restore) and takes file contents: put_begin -> put_chunk* -> put_commit.
A file's bytes are collected in a side file and only join the drive in ONE atomic step at put_commit, so a half-copied
file is never visible and never uploaded.
"""
import errno
import json
import logging
import os
import socket
import threading
import time
import uuid

from . import config, crypto

log = logging.getLogger("fpserver")
PROTOCOL = 1
MAX_REQUEST = 64 * 1024
MAX_READ = 8 * 1024 * 1024          # bytes per read request (the client loops)
MAX_PUT_CHUNK = 16 * 1024 * 1024    # bytes per put_chunk request
STALE_INCOMING_S = 6 * 3600         # a transfer nobody finished is swept after this long


def is_junk(name: str) -> bool:
    return name == ".DS_Store" or name.startswith("._")


class FpServer(threading.Thread):
    def __init__(self, meta, cache, master_key: bytes, sock_path, fs=None, problems=None, show_versions=None):
        super().__init__(daemon=True, name="fpserver")
        self.meta, self.cache, self._master, self.sock_path = meta, cache, master_key, str(sock_path)
        self.fs = fs                                      # the FUSE class: its staging folders and write tracker (needed for put_*)
        self.problems = problems or dict                 # () -> {node id: why it can't upload} (the uploader's list)
        self.show_versions = show_versions               # node id -> open the Vaelo window on its previous versions
        self._incoming = os.path.join(fs.staging_dir, "incoming") if fs else None
        self._srv = None
        self._stop_ev = threading.Event()
        self.ready = threading.Event()

    # ---------- lifecycle ----------
    def run(self) -> None:
        if len(self.sock_path.encode()) > 100:                # AF_UNIX limit is 104 bytes on macOS
            log.error("file provider socket path is too long (%s bytes): %s", len(self.sock_path.encode()), self.sock_path)
            return
        try:
            os.unlink(self.sock_path)                       # a stale socket from a crashed run
        except FileNotFoundError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.sock_path)
        os.chmod(self.sock_path, 0o600)                     # only this user
        srv.listen(128)                                    # macOS refuses (ECONNREFUSED) when this queue is full; a big copy fires dozens of requests at once
        srv.settimeout(0.5)
        self._srv = srv
        self.ready.set()
        log.info("file provider socket ready at %s", self.sock_path)
        while not self._stop_ev.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve, args=(conn,), daemon=True, name="fp-conn").start()

    def stop(self) -> None:
        self._stop_ev.set()
        try:
            if self._srv:
                self._srv.close()
            os.unlink(self.sock_path)
        except (OSError, TypeError):
            pass

    # ---------- one connection ----------
    def _serve(self, conn) -> None:
        conn.settimeout(30)
        try:
            buf = b""
            while b"\n" not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_REQUEST and b"\n" not in buf:
                    return self._reply(conn, {"ok": False, "error": "badrequest"})
            line, _, body = buf.partition(b"\n")
            try:
                req = json.loads(line.decode("utf-8"))
                if not isinstance(req, dict):
                    raise ValueError
            except ValueError:
                return self._reply(conn, {"ok": False, "error": "badrequest"})
            want = req.get("bytes", 0)                     # a request may carry raw bytes after its header line (put_chunk)
            if want:
                if req.get("op") != "put_chunk" or not isinstance(want, int) or isinstance(want, bool) or not 0 < want <= MAX_PUT_CHUNK:
                    return self._reply(conn, {"ok": False, "error": "badrequest"})
                while len(body) < want:
                    chunk = conn.recv(min(1 << 20, want - len(body)))
                    if not chunk:
                        return self._reply(conn, {"ok": False, "error": "io"})
                    body += chunk
                req["_data"] = body[:want]
            head, payload = self.handle(req)
            self._reply(conn, head, payload)
        except (OSError, socket.timeout):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _reply(conn, head: dict, payload: bytes = b"") -> None:
        if payload:
            head = dict(head, bytes=len(payload))
        conn.sendall(json.dumps(head, separators=(",", ":")).encode() + b"\n" + payload)

    # ---------- the requests ----------
    def anchor(self) -> str:
        tc, dv = self.meta.change_token()
        return f"{tc}.{dv}"

    def item(self, n: dict) -> dict:
        ver = str(n.get("generation", 0))                # changes ONLY when the bytes change (an upload finishing must not look like new content)
        d = {"id": n["id"], "parent": n["parent_id"] or 1, "name": n["name"], "dir": bool(n["is_dir"]),
             "size": 0 if n["is_dir"] else int(n["size"] or 0), "mtime": float(n["mtime"] or 0),
             "ver": "0" if n["is_dir"] else ver}
        if not n["is_dir"]:
            d["state"] = n.get("state") or "uploaded"      # staged / uploading = still on this Mac; uploaded; local = Finder junk
            if self.meta.has_versions(n["id"]):
                d["versions"] = True                       # Finder's right-click "Previous Versions…"
            why = self.problems().get(n["id"])
            if why and d["state"] in ("staged", "uploading"):
                d["upload_error"] = why                    # red "!" badge in Finder instead of the blue uploading one
        stamp = n.get("deleted_at")
        if stamp is not None:                              # in the trash; "trashed" = at the top level of it (Finder's Trash window)
            p = self.meta.get(n["parent_id"]) if n["parent_id"] else None
            d["trashed"] = not (p and p.get("deleted_at") == stamp)
        return d

    def handle(self, req: dict):
        op = req.get("op")
        try:
            if op == "ping":
                return {"ok": True, "v": PROTOCOL}, b""
            if op == "prefs":                               # what the extension should do (settings window -> settings.json)
                from . import settings
                return {"ok": True, "free_space_after_upload": bool(settings.load().get("free_space_after_upload", True))}, b""
            if op == "show_versions":                       # Finder: right-click -> Previous Versions…
                nid = req.get("id")
                if not isinstance(nid, int) or isinstance(nid, bool) or self.meta.get(nid) is None:
                    return {"ok": False, "error": "notfound"}, b""
                if self.show_versions:
                    self.show_versions(nid)
                return {"ok": True}, b""
            if op == "seq":                                 # the working set's anchor (the change feed)
                return {"ok": True, "seq": self.meta.change_seq()}, b""
            if op == "changes":                             # what changed after `since`: updated items + ids gone for good
                since = req.get("since")
                if not isinstance(since, int) or isinstance(since, bool) or since < 0:
                    return {"ok": False, "error": "badrequest"}, b""
                rows = self.meta.changes_since(since, 500)
                items, gone = [], []
                for c in rows:
                    r = c["row"]
                    if r is None or r["id"] == 1 or is_junk(r["name"]):
                        if r is None or (r["id"] != 1 and is_junk(r["name"])):
                            gone.append(c["node_id"])
                        continue
                    items.append(self.item(r))
                seq = rows[-1]["seq"] if rows else since
                return {"ok": True, "seq": seq, "items": items, "gone": gone, "more": len(rows) == 500}, b""
            if op == "anchor":
                return {"ok": True, "anchor": self.anchor()}, b""
            if op == "list":
                node = self._live(req.get("id"), want_dir=True, trashed_ok=True)
                if isinstance(node, dict) and "ok" in node:
                    return node, b""
                kids = (self.meta.trashed_children(node["id"], node["deleted_at"]) if node.get("deleted_at") is not None
                        else self.meta.children(node["id"]))
                items = [self.item(c) for c in kids if not is_junk(c["name"])]
                return {"ok": True, "anchor": self.anchor(), "items": items}, b""
            if op == "trash_list":                          # the top level of the drive's trash (Finder's Trash window)
                return {"ok": True, "anchor": self.anchor(),
                        "items": [self.item(c) for c in self.meta.trash_list() if not is_junk(c["name"])]}, b""
            if op == "stat":
                node = self._live(req.get("id"), trashed_ok=True)
                if "ok" in node:
                    return node, b""
                return {"ok": True, "item": self.item(node)}, b""
            if op == "read":
                return self._read(req)
            if op in ("mkdir", "rename", "delete", "restore"):
                return self._change(op, req)
            if op in ("put_begin", "put_chunk", "put_commit", "put_abort"):
                return self._put(op, req)
        except Exception:
            log.exception("request %s failed", op)
            return {"ok": False, "error": "io"}, b""
        return {"ok": False, "error": "badrequest"}, b""

    def _live(self, node_id, want_dir=None, trashed_ok=False):
        if not isinstance(node_id, int) or isinstance(node_id, bool):
            return {"ok": False, "error": "badrequest"}
        n = self.meta.get(node_id)
        if n is None or (n.get("deleted_at") is not None and not trashed_ok):
            return {"ok": False, "error": "notfound"}
        if want_dir is True and not n["is_dir"]:
            return {"ok": False, "error": "badrequest"}
        return n

    # ---------- changes to the tree (metadata only; no file bytes) ----------
    def _change(self, op: str, req: dict):
        ints = lambda *k: all(isinstance(req.get(x), int) and not isinstance(req.get(x), bool) for x in k)
        name = req.get("name")
        try:
            if op == "mkdir":
                if not ints("parent") or not isinstance(name, str):
                    return {"ok": False, "error": "badrequest"}, b""
                return {"ok": True, "item": self.item(self.meta.create(req["parent"], name, True))}, b""
            node = self._live(req.get("id"), trashed_ok=(op in ("delete", "restore")))
            if "ok" in node:
                return node, b""
            if node["id"] == 1:
                return {"ok": False, "error": "badrequest"}, b""
            if op == "restore":                             # Put Back: out of the trash (name/parent fixed up if taken)
                if node.get("deleted_at") is None:
                    return {"ok": True, "item": self.item(node)}, b""
                return {"ok": True, "item": self.item(self.meta.restore(node["id"]))}, b""
            if node.get("deleted_at") is not None and op == "delete":
                return {"ok": True}, b""                    # already in the trash; permanent removal is Settings > free up space
            if op == "rename":                              # rename and/or move; parent and name are the NEW ones
                if not ints("parent") or not isinstance(name, str):
                    return {"ok": False, "error": "badrequest"}, b""
                self.meta.rename(node["id"], req["parent"], name)
                return {"ok": True, "item": self.item(self.meta.get(node["id"]))}, b""
            if node["is_dir"] or node["state"] != "local":      # delete: to the 30-day trash, like the FUSE drive
                self.meta.trash(node["id"])
            else:                                           # Finder junk that never left this Mac: gone for good
                self.meta.delete_row(node["id"])
                try:
                    os.unlink(node["staging"])
                except (OSError, TypeError):
                    pass
            return {"ok": True}, b""
        except FileExistsError:
            return {"ok": False, "error": "exists"}, b""
        except (FileNotFoundError, NotADirectoryError):
            return {"ok": False, "error": "notfound"}, b""
        except ValueError:
            return {"ok": False, "error": "badrequest"}, b""
        except OSError as e:
            return {"ok": False, "error": "notempty" if e.errno == errno.ENOTEMPTY else "badrequest"}, b""

    # ---------- file contents coming IN ----------
    def _incoming_path(self, token):
        if not (isinstance(token, str) and len(token) == 32 and all(c in "0123456789abcdef" for c in token)):
            return None
        return os.path.join(self._incoming, token)

    def sweep_incoming(self) -> None:
        if not self._incoming or not os.path.isdir(self._incoming):
            return
        for f in os.listdir(self._incoming):
            p = os.path.join(self._incoming, f)
            try:
                if time.time() - os.path.getmtime(p) > STALE_INCOMING_S:
                    os.unlink(p)
            except OSError:
                pass

    def _put(self, op: str, req: dict):
        if self.fs is None:
            return {"ok": False, "error": "unavailable"}, b""
        os.makedirs(self._incoming, exist_ok=True)
        if op == "put_begin":
            self.sweep_incoming()
            token = uuid.uuid4().hex
            open(self._incoming_path(token), "wb").close()
            return {"ok": True, "token": token}, b""
        path = self._incoming_path(req.get("token"))
        if path is None or not os.path.exists(path):
            return {"ok": False, "error": "notfound"}, b""
        if op == "put_abort":
            os.unlink(path)
            return {"ok": True}, b""
        if op == "put_chunk":
            off, data = req.get("offset"), req.get("_data", b"")
            if not isinstance(off, int) or isinstance(off, bool) or off < 0 or not data:
                return {"ok": False, "error": "badrequest"}, b""
            fd = os.open(path, os.O_WRONLY)
            try:
                os.pwrite(fd, data, off)
            finally:
                os.close(fd)
            return {"ok": True}, b""
        return self._commit(req, path)

    def _commit(self, req: dict, path: str):
        """put_commit {token,size,(id | parent+name[,replace])}: the finished side file becomes the file's content."""
        size, name = req.get("size"), req.get("name")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0 or os.path.getsize(path) != size:
            return {"ok": False, "error": "badrequest"}, b""
        if crypto.enc_size(size) > self.fs.size_limit:
            return {"ok": False, "error": "toobig"}, b""
        tracker, meta = self.fs.tracker, self.meta
        node = None
        if req.get("id") is not None:
            node = self._live(req.get("id"))
            if "ok" in node:
                return node, b""
            if node["is_dir"]:
                return {"ok": False, "error": "badrequest"}, b""
        else:
            parent = req.get("parent")
            if not isinstance(parent, int) or isinstance(parent, bool) or not isinstance(name, str):
                return {"ok": False, "error": "badrequest"}, b""
            clash = self._live_child(parent, name)
            if clash is not None:
                if not req.get("replace") or clash["is_dir"]:
                    return {"ok": False, "error": "exists"}, b""
                node = clash
        try:
            if node is None:                                 # a NEW file
                local = is_junk(name)
                new = meta.create(parent, name, False, size=size, state="local" if local else "staged")
                final = os.path.join(self.fs.local_dir if local else self.fs.staging_dir,
                                     f"{new['id']}.{'local' if local else 'stage'}")
                with tracker.locks.get(new["id"]):
                    os.replace(path, final)
                    meta.update(new["id"], staging=final)
                    tracker.touch(new["id"], complete=True)        # whole file: upload at once
                return {"ok": True, "item": self.item(meta.get(new["id"]))}, b""
            nid = node["id"]                                 # NEW CONTENT for an existing file (copy-on-write without the copy)
            with tracker.locks.get(nid):
                cur = meta.get(nid)
                if cur is None or cur["deleted_at"] is not None:
                    return {"ok": False, "error": "notfound"}, b""
                local = cur["state"] == "local"
                final = os.path.join(self.fs.local_dir if local else self.fs.staging_dir,
                                     f"{nid}.{'local' if local else 'stage'}")
                os.replace(path, final)
                meta.update(nid, staging=final, **({} if local else {"state": "staged"}))
                meta.touch_write(nid, size)                  # generation+1: an upload in flight notices and starts over
                tracker.touch(nid, complete=True)
            return {"ok": True, "item": self.item(meta.get(nid))}, b""
        except FileExistsError:
            return {"ok": False, "error": "exists"}, b""
        except (FileNotFoundError, NotADirectoryError):
            return {"ok": False, "error": "notfound"}, b""
        except ValueError:
            return {"ok": False, "error": "badrequest"}, b""

    def _live_child(self, parent_id: int, name: str):
        for c in self.meta.children(parent_id):
            if c["name"] == name:
                return c
        return None

    def _read(self, req: dict):
        node = self._live(req.get("id"))
        if "ok" in node:
            return node, b""
        off, ln = req.get("offset"), req.get("length")
        if node["is_dir"] or not all(isinstance(x, int) and not isinstance(x, bool) for x in (off, ln)) or off < 0 or ln < 0:
            return {"ok": False, "error": "badrequest"}, b""
        size = int(node["size"] or 0)
        ln = min(ln, MAX_READ, max(0, size - off))
        if ln <= 0:
            return {"ok": True}, b""
        staging = node.get("staging")
        if node["state"] in ("staged", "uploading") and staging and os.path.exists(staging):
            with open(staging, "rb") as f:                  # not uploaded yet: the local copy is the truth
                f.seek(off)
                return {"ok": True}, f.read(ln)
        if not node.get("msg_id"):
            return {"ok": False, "error": "unavailable"}, b""
        wrapped = node.get("key_wrapped")                   # none = imported from another chat, not encrypted
        key = crypto.unwrap(self._master, wrapped, node["file_uid"]) if wrapped else None
        return {"ok": True}, self.cache.read(node, key, off, ln)
