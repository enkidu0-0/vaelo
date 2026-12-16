"""Previous versions: open, restore or save a copy of an earlier version.

The versions window cannot talk to Telegram (one process per session = the daemon), so like the purger it drops a request
file ({"id", "op": open|restore|copy, "node", "version"}) and this thread, inside the daemon, does the work. While a
download runs the result file says how far it got, so the window can show "getting it from telegram… 42%".
  open    -> a read-only copy in ~/Library/Caches/<app>/versions/, opened in its usual app
  restore -> the file points at that version's Telegram copy again (nothing uploaded; Meta.restore_version)
  copy    -> a new file next to it, "name (29 nov 14.32).ext", uploaded like any new file
"""
import json
import logging
import os
import shutil
import threading
import time

from . import crypto

log = logging.getLogger("versioner")
BLOCK = 4 << 20                          # read the old version in 4 MiB pieces (the cache fetches their chunks in parallel)
OPEN_KEEP_S = 86400                      # read-only copies opened to look at are deleted a day later


def stamp(t: float) -> str:
    """'29 nov 14.32' - goes into a copy's file name (no ':' in file names)."""
    return time.strftime("%d %b %H.%M", time.localtime(t)).lower().lstrip("0")


def copy_name(name: str, t: float, taken) -> str:
    stem, ext = os.path.splitext(name)
    if not stem:                                         # ".bashrc"
        stem, ext = name, ""
    base = f"{stem} ({stamp(t)})"
    cand, i = base + ext, 2
    while cand in taken:
        cand, i = f"{base} {i}{ext}", i + 1
    return cand


class Versioner(threading.Thread):
    def __init__(self, meta, cache, master_key: bytes, tracker, staging_dir, request_path, result_path, open_dir,
                 open_file=None, poll: float = 0.5):
        super().__init__(daemon=True, name="versioner")
        self.meta, self.cache, self._master, self.tracker = meta, cache, master_key, tracker
        self.staging_dir, self.open_dir = str(staging_dir), str(open_dir)
        self.request_path, self.result_path, self.poll = str(request_path), str(result_path), poll
        self.open_file = open_file or (lambda path: None)
        self._stop_ev = threading.Event()

    def stop(self) -> None:
        self._stop_ev.set()

    def run(self) -> None:
        self._clean_open_dir()
        while not self._stop_ev.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("versions loop error")
            self._stop_ev.wait(self.poll)

    # ---------- request / result files ----------
    def tick(self) -> bool:
        try:
            with open(self.request_path) as f:
                req = json.load(f)
        except FileNotFoundError:
            return False
        except ValueError:
            req = {}
        try:
            os.unlink(self.request_path)
        except FileNotFoundError:
            pass
        rid = req.get("id", "")
        try:
            res = self.handle(req)
        except Exception as e:
            log.exception("versions request failed")
            res = {"ok": False, "error": f"something went wrong ({type(e).__name__}). nothing was changed."}
        self._write(dict(res, id=rid, done=True))
        return True

    def _write(self, res: dict) -> None:
        tmp = self.result_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(res, f)
        os.replace(tmp, self.result_path)

    # ---------- the three actions ----------
    def handle(self, req: dict) -> dict:
        op, nid, vid = req.get("op"), req.get("node"), req.get("version")
        if op not in ("open", "restore", "copy") or not isinstance(nid, int) or not isinstance(vid, int):
            return {"ok": False, "error": "that didn't work. close this window and try again."}
        v = self.meta.version(vid)
        n = self.meta.get(nid)
        if v is None or v["node_id"] != nid or n is None or n["deleted_at"] is not None:
            return {"ok": False, "error": "that version isn't there any more."}
        if op == "restore":
            return self._restore(n, v)
        if v["size"] is None:
            return {"ok": False, "error": "vaelo doesn't know this version's size, so it can't get it back."}
        if op == "open":
            return self._open(req.get("id", ""), n, v)
        return self._copy(req.get("id", ""), n, v)

    def _restore(self, n, v) -> dict:
        with self.tracker.locks.get(n["id"]):
            if self.tracker.has_writers(n["id"]):
                why = "busy"
            else:
                why = self.meta.restore_version(n["id"], v["version_id"])
        if why == "busy":
            return {"ok": False, "error": "this file is still uploading. try again in a moment."}
        if why == "nosize":
            return {"ok": False, "error": "vaelo doesn't know this version's size, so it can't get it back."}
        if why:
            return {"ok": False, "error": "that version isn't there any more."}
        log.info("restored %s to its version from %s", n["name"], stamp(v["mtime"] or v["replaced_at"]))
        return {"ok": True}

    def _download(self, rid: str, v: dict, dest: str) -> None:
        """Decrypt the whole version into `dest`, reporting progress in the result file."""
        key = crypto.unwrap(self._master, v["key_wrapped"], v["file_uid"]) if v["key_wrapped"] else None
        tmp = dest + ".part"
        last = 0.0
        with open(tmp, "wb") as out:
            off = 0
            while off < v["size"]:
                data = self.cache.read(v, key, off, BLOCK)
                if not data:
                    raise IOError("version ended early")
                out.write(data)
                off += len(data)
                if time.time() - last > 0.3:
                    self._write({"id": rid, "done": False, "sent": off, "total": v["size"]})
                    last = time.time()
        os.replace(tmp, dest)

    def _open(self, rid: str, n, v) -> dict:
        folder = os.path.join(self.open_dir, str(v["version_id"]))
        os.makedirs(folder, exist_ok=True)
        name = copy_name(v["name"], v["mtime"] or v["replaced_at"], ())
        dest = os.path.join(folder, name)
        if not os.path.exists(dest):
            self._download(rid, v, dest)
            os.chmod(dest, 0o444)                              # read-only: it's a look at the past, not a file to edit
        self.open_file(dest)
        return {"ok": True}

    def _copy(self, rid: str, n, v) -> dict:
        parent = n["parent_id"]
        taken = {c["name"] for c in self.meta.children(parent)}
        name = copy_name(n["name"], v["mtime"] or v["replaced_at"], taken)
        incoming = os.path.join(self.staging_dir, "incoming")
        os.makedirs(incoming, exist_ok=True)
        tmp = os.path.join(incoming, f"version-{v['version_id']}-{int(time.time() * 1000)}")
        try:
            self._download(rid, v, tmp)
            new = self.meta.create(parent, name, False, size=v["size"], state="staged")
            final = os.path.join(self.staging_dir, f"{new['id']}.stage")
            with self.tracker.locks.get(new["id"]):
                os.replace(tmp, final)
                self.meta.update(new["id"], staging=final)
                self.tracker.touch(new["id"], complete=True)           # a whole file: upload at once
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
        log.info("saved %s as a copy of an earlier version of %s", name, n["name"])
        return {"ok": True, "name": name}

    def _clean_open_dir(self) -> None:
        try:
            entries = os.listdir(self.open_dir)
        except FileNotFoundError:
            return
        for e in entries:
            p = os.path.join(self.open_dir, e)
            try:
                if time.time() - os.path.getmtime(p) > OPEN_KEEP_S:
                    for root, dirs, files in os.walk(p):
                        for x in files:
                            os.chmod(os.path.join(root, x), 0o644)
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass
