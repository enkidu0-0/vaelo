"""Backend of the setup window (pywebview). Every public method is callable from the page as
`window.pywebview.api.<name>(...)` and must return a JSON-able dict - the contract is mock-api.js.

Rules: never log or store the phone code or 2FA password (they go straight to Telethon); the Telegram session
is created here and saved to the Keychain only at the very end; the setup window DISCONNECTS its client before
the background daemon starts (only one process may use a session). All error strings are plain, lowercase, helpful.
State lives in `self._s` (pywebview exposes public attributes to the page, so nothing sensitive is public).
"""
import asyncio
import concurrent.futures
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from . import backup, crypto, drive_component, fuse_installer, keystore, paths, service, settings
from . import telegram as tg

log = logging.getLogger("setup")
BAD_KEY = "that key doesn't open this drive. check it and try again."


class TgWorker:
    """One asyncio loop in a background thread for all Telethon calls made by the window."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="setup-tg").start()

    def run(self, coro, timeout: float = 60):
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return fut.result(timeout)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise tg.LoginError("telegram didn't answer in time. check your internet connection and try again.")


def resource_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "tgdrive" / "ui"


def page_url() -> str:
    """The address of the setup window's page. "app=1" tells the page to wait for the real program instead of its mock."""
    index = resource_dir() / "index.html"
    if paths.IS_WIN:            # Windows reads "?app=1" in a file:// address as part of the file name ("File not found"), so
        return str(index) + "#app=1"    # hand over a plain path (the webview then serves it from this computer) and use "#"
    return index.as_uri() + "?app=1"


def _fmt_date(d) -> str:
    try:
        return d.strftime("%d %b %Y").lower().lstrip("0")
    except Exception:
        return ""


class SetupApi:
    def __init__(self, page: str = "welcome", *, svc=None, worker=None, installer=None, client_factory=None, svc_mod=None):
        self._page, self._svc = page, svc
        self._node = None                              # "versions:<node id>": the file whose previous versions this window shows
        if page.startswith("versions:") and page[9:].isdigit():
            self._page, self._node = "versions", int(page[9:])
        self._w = worker or TgWorker()
        self._service = svc_mod or service
        self._make_client = client_factory or self._default_client
        self._win = None
        self._s = SimpleNamespace(
            client=None, phone="", hash="", info=None, groups=[], master=None, group=None, mode="new",
            restored_db=None, installer=installer or drive_component.new_installer(),
            steps=["pending", "pending", "pending"], done=False, error="", finishing=False)

    # ---------- plumbing (underscore = not exposed to the page) ----------
    def _bind(self, window) -> None:
        self._win = window

    async def _default_client(self):
        return tg.make_client("")                                       # created INSIDE the worker loop

    def _disconnect(self, client) -> None:
        async def d():                                                      # Telethon's disconnect() is not a plain coroutine
            await client.disconnect()
        self._w.run(d(), 15)

    def _client(self):
        if self._s.client is None:
            self._s.client = self._w.run(self._make_client(), 30)
        return self._s.client

    @staticmethod
    def _err(msg: str) -> dict:
        return {"ok": False, "error": msg}

    # ---------- start ----------
    def state(self):
        return {"fuse_installed": drive_component.is_installed(), "logged_in": False, "os": "windows" if paths.IS_WIN else "mac",
                "set_up": keystore.is_set_up(self._svc), "page": self._page, "node": self._node}

    # ---------- the drive component ----------
    def fuse_install(self):
        self._s.installer.start()
        return {"ok": True}

    def fuse_progress(self):
        return self._s.installer.progress()

    # ---------- telegram login ----------
    def send_code(self, phone):
        phone = re.sub(r"[\s\-()]", "", str(phone or ""))
        if not re.fullmatch(r"\+\d{7,15}", phone):
            return self._err("that phone number isn't valid. use the international format, e.g. +91 98765 43210.")
        try:
            self._s.hash = self._w.run(tg.send_code(self._client(), phone), 60)
            self._s.phone = phone
            return {"ok": True}
        except tg.LoginError as e:
            return self._err(str(e))
        except Exception as e:
            log.exception("send_code")
            return self._err(tg.friendly(e))

    def sign_in_code(self, code):
        try:
            res = self._w.run(tg.sign_in_code(self._client(), self._s.phone, str(code), self._s.hash), 60)
            return {"ok": True, "next": "password" if res == "need_password" else "ok"}
        except tg.LoginError as e:
            return self._err(str(e))
        except Exception as e:
            log.exception("sign_in_code")
            return self._err(tg.friendly(e))

    def sign_in_password(self, password):
        try:
            self._w.run(tg.sign_in_password(self._client(), str(password)), 60)
            return {"ok": True}
        except tg.LoginError as e:
            return self._err(str(e))
        except Exception as e:
            log.exception("sign_in_password")
            return self._err(tg.friendly(e))

    def after_login(self):
        """Who logged in, and is there already a vaelo drive in this account?"""
        try:
            self._s.info = self._w.run(tg.account_info(self._client()), 30)
            self._s.groups = self._w.run(tg.find_groups(self._client(), tg.MARKER), 180)
        except Exception as e:
            log.exception("after_login")
            self._s.groups = []
        return {"existing": [{"name": g[2], "date": _fmt_date(g[3])} for g in self._s.groups]}

    # ---------- recovery key ----------
    def new_drive_prepare(self):
        self._s.mode = "new"
        self._s.master = crypto.new_key()
        return {"key": crypto.to_recovery(self._s.master)}

    def copy_text(self, text):
        try:
            if paths.IS_WIN:
                subprocess.run(["clip"], input=str(text).encode("utf-16-le"), timeout=5, check=True, creationflags=0x08000000)
            else:
                subprocess.run(["pbcopy"], input=str(text).encode(), timeout=5, check=True)
            return {"ok": True}
        except Exception:
            return {"ok": False}

    def save_recovery(self, key):
        if self._win is None:
            return {"ok": False}
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "SAVE", None) or webview.SAVE_DIALOG
        chosen = self._win.create_file_dialog(kind, save_filename="vaelo-recovery-key.txt")
        if not chosen:
            return {"ok": False}
        path = chosen if isinstance(chosen, str) else chosen[0]
        text = ("vaelo recovery key\n\n" + str(key) + "\n\n"
                "keep this somewhere safe. it is the only way to get your files back on a new computer,\n"
                "and nobody (not even us) can recover it for you. anyone who has this key AND access to your\n"
                "telegram account can read your files.\n")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        return {"ok": True, "path": path}

    def restore(self, key):
        try:
            master = crypto.from_recovery(str(key))
        except ValueError:
            return self._err(BAD_KEY)
        if not self._s.groups:
            return self._err("no existing vaelo drive was found in this account.")
        gid, ghash = self._s.groups[0][0], self._s.groups[0][1]
        peer, client = tg.peer(gid, ghash), self._client()
        try:
            msg = self._w.run(backup.find_latest(client, peer), 60)
            if msg is None:
                return self._err("vaelo couldn't find a saved copy of that drive's index. if you never added files to it, start a new drive instead.")
            fd, tmp = tempfile.mkstemp(suffix=".db"); os.close(fd)
            self._w.run(backup.download_and_decrypt(client, peer, master, msg, tmp), 180)
        except crypto.InvalidTag:
            return self._err(BAD_KEY)
        except tg.LoginError as e:
            return self._err(str(e))
        except Exception as e:
            log.exception("restore")
            return self._err("couldn't read the saved drive. check your internet connection and try again.")
        with open(tmp, "rb") as f:
            magic = f.read(16)
        if magic != b"SQLite format 3\x00":            # (deleted after closing: Windows cannot delete an open file)
            os.unlink(tmp)
            return self._err(BAD_KEY)
        self._s.mode, self._s.master, self._s.group, self._s.restored_db = "restore", master, (gid, ghash), tmp
        return {"ok": True}

    # ---------- finish: group + keychain + background service ----------
    def finish_setup(self, opts=None):
        if self._s.finishing:
            return {"ok": True}
        if self._s.master is None or (self._s.mode == "restore" and not self._s.group):
            return self._err("something went wrong. please go back and try again.")
        self._s.finishing, self._s.error, self._s.done = True, "", False
        self._s.steps = ["doing", "pending", "pending"]
        threading.Thread(target=self._finish, daemon=True, name="setup-finish").start()
        return {"ok": True}

    def setup_progress(self):
        return {"steps": list(self._s.steps), "done": self._s.done, "error": self._s.error}

    def _finish(self) -> None:
        s = self._s
        try:
            client = self._client()
            gid, ghash = s.group if s.mode == "restore" else self._w.run(tg.create_group(client, tg.MARKER), 60)
            if s.mode == "restore":                                        # older group: bring its name + logo up to date
                self._w.run(tg.brand_group(client, tg.peer(gid, ghash)), 60)
            self._place_database()
            s.steps = ["done", "doing", "pending"]
            put = lambda k, v: keystore.put(k, str(v), self._svc)
            put("session", client.session.save()); put("master_key", s.master.hex())
            put("group_id", gid); put("group_hash", ghash)
            if s.info:
                put("account_id", s.info["id"]); put("account_name", s.info["name"] or "")
            self._disconnect(client)                                       # golden rule: one process per session
            s.client = None
            s.steps = ["done", "done", "doing"]
            self._service.install()
            self._wait_mounted()
            try:
                self._service.install_menubar()                            # the little icon in the menu bar; cosmetic
            except Exception:
                pass
            s.steps, s.done = ["done", "done", "done"], True
        except (tg.LoginError, service.ServiceError) as e:
            s.error = str(e)
        except Exception as e:
            log.exception("finish_setup")
            s.error = "setup didn't finish. please try again."
        finally:
            s.finishing = False

    def _place_database(self) -> None:
        db = paths.DB_PATH
        if db.exists():                                                    # a previous drive's index must not be reused
            stamp = int(time.time())
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(db) + suffix)
                if p.exists():
                    p.rename(Path(str(db) + f".old-{stamp}{suffix}"))
        if self._s.mode == "restore":
            shutil.move(self._s.restored_db, db)
            os.chmod(db, 0o600)

    def _wait_mounted(self, timeout: float = 45) -> None:
        t = time.time()
        while time.time() - t < timeout:
            try:
                st = json.loads(Path(paths.STATUS_PATH).read_text())
                if time.time() - st.get("updated", 0) < 15:
                    if st["state"] in ("mounted", "uploading"):
                        return
                    if st["state"] in ("error", "logged_out"):
                        raise service.ServiceError(st.get("message") or "the drive couldn't start.")
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.5)
        raise service.ServiceError("the drive didn't start in time. open vaelo again to retry.")

    # ---------- after setup ----------
    def open_drive(self):
        from . import shortcut
        shortcut.open_drive()
        return {"ok": True}

    def close(self):
        """Close the window. On macOS the webview's own destroy() was found NOT to close it when called from the page
        (a dead "done" button), so after a moment the whole setup process exits - it has nothing else to do."""
        if self._win is not None:
            threading.Thread(target=self._win.destroy, daemon=True).start()
            if getattr(sys, "frozen", False):
                threading.Timer(0.5, os._exit, args=(0,)).start()
        return {"ok": True}

    def settings(self):
        total = sum(f.stat().st_size for f in paths.CACHE_DIR.rglob("*") if f.is_file()) if paths.CACHE_DIR.exists() else 0
        files, size = self._trash_totals()
        try:
            last = json.loads(Path(paths.APP_SUPPORT / "last_backup.json").read_text()).get("t", 0)
        except (OSError, ValueError):
            last = 0
        prefs = settings.load()
        return {"account": keystore.get("account_name", self._svc) or "", "cache_gb": round(total / 1024**3, 1),
                "cache_limit_gb": prefs["cache_limit_gb"], "trash_files": files, "trash_bytes": size,
                "last_backup_ago_s": int(time.time() - last) if last else None,
                "free_space_after_upload": bool(prefs.get("free_space_after_upload", True)),
                "upload_limit_mbs": settings.upload_limit_bytes() / 1_000_000,
                "upload_limit_choices": list(settings.UPLOAD_LIMIT_CHOICES)}

    def set_free_space(self, on):
        settings.save(free_space_after_upload=bool(on))
        return {"ok": True}

    def set_upload_limit(self, mbs):
        """Total upload speed in MB/s; 0 = full speed. The running drive picks it up within a few seconds."""
        try:
            v = float(mbs)
        except (TypeError, ValueError):
            return {"ok": False, "error": "not a number"}
        settings.save(upload_limit_mbs=max(0.0, min(1000.0, v)))
        return {"ok": True}

    # ---------- "verify my backup" (a dry-run restore done by the drive, which owns the telegram session) ----------
    def verify_backup(self):
        try:
            st = json.loads(Path(paths.STATUS_PATH).read_text())
        except (OSError, ValueError):
            st = {}
        if st.get("state") not in ("mounted", "uploading") or time.time() - st.get("updated", 0) > 12:
            return self._err("the drive isn't running. start it from the menu bar, then try again.")
        rid = uuid.uuid4().hex
        try:
            Path(paths.VERIFY_RESULT).unlink()
        except FileNotFoundError:
            pass
        Path(paths.VERIFY_REQUEST).write_text(json.dumps({"id": rid}))
        return {"ok": True, "id": rid}

    def verify_backup_result(self, rid):
        try:
            res = json.loads(Path(paths.VERIFY_RESULT).read_text())
        except (OSError, ValueError):
            return {"ok": True, "done": False, "step": "waiting for the drive"}
        if res.get("id") != rid:
            return {"ok": True, "done": False, "step": "waiting for the drive"}
        return {"ok": bool(res.get("ok", True)), **res}

    # ---------- trash ("free up space") ----------
    def _trash_totals(self):
        if not paths.DB_PATH.exists():
            return 0, 0
        from .meta import Meta
        m = Meta(paths.DB_PATH)
        try:
            return m.trash_totals()
        finally:
            m.close()

    def trash_list(self):
        """Deleted items, newest first. They stay in telegram until the user frees the space (or restores them)."""
        if not paths.DB_PATH.exists():
            return {"ok": True, "items": []}
        from .meta import Meta
        m = Meta(paths.DB_PATH)
        try:
            items = [{"id": t["id"], "name": m.path_of(t["id"]).lstrip("/") or t["name"], "folder": bool(t["is_dir"]),
                      "size": t["size"] or 0, "when": time.strftime("%d %b %H:%M", time.localtime(t["deleted_at"]))}
                     for t in m.trash_list() if t["is_dir"] or (t["size"] or 0) > 0]
        finally:
            m.close()
        return {"ok": True, "items": items}

    def trash_restore(self, node_id):
        from .meta import Meta
        m = Meta(paths.DB_PATH)
        try:
            m.restore(int(node_id))
        except FileNotFoundError:
            return self._err("that item isn't in the trash any more.")
        finally:
            m.close()
        return {"ok": True}

    def trash_empty(self):
        """Ask the drive (the only process allowed to talk to telegram) to delete everything in the trash for good."""
        try:
            st = json.loads(Path(paths.STATUS_PATH).read_text())
        except (OSError, ValueError):
            st = {}
        if st.get("state") not in ("mounted", "uploading") or time.time() - st.get("updated", 0) > 12:
            return self._err("the drive isn't running. start it from the menu bar, then try again.")
        rid = uuid.uuid4().hex
        try:
            Path(paths.PURGE_RESULT).unlink()
        except FileNotFoundError:
            pass
        Path(paths.PURGE_REQUEST).write_text(json.dumps({"id": rid}))
        return {"ok": True, "id": rid}

    def trash_empty_result(self, rid):
        try:
            res = json.loads(Path(paths.PURGE_RESULT).read_text())
        except (OSError, ValueError):
            return {"ok": True, "done": False}
        if res.get("id") != rid:
            return {"ok": True, "done": False}
        return {"ok": bool(res.get("ok")), "done": True, "files": res.get("files", 0), "bytes": res.get("bytes", 0),
                "error": res.get("error", "")}

    # ---------- previous versions (opened from Finder's right-click menu) ----------
    @staticmethod
    def _when(t: float) -> str:
        """today 14:32 / yesterday 18:05 / 27 nov 09:12 / 27 nov 2025"""
        lt, now = time.localtime(t), time.localtime()
        day = lambda x: (x.tm_year, x.tm_yday)
        yday = time.localtime(time.time() - 86400)
        hm = time.strftime("%H:%M", lt)
        if day(lt) == day(now):
            return f"today {hm}"
        if day(lt) == day(yday):
            return f"yesterday {hm}"
        if lt.tm_year == now.tm_year:
            return time.strftime("%d %b ", lt).lower().lstrip("0") + hm
        return time.strftime("%d %b %Y", lt).lower().lstrip("0")

    def versions_list(self):
        """The file this window was opened for, and its earlier versions (newest first)."""
        if self._node is None or not paths.DB_PATH.exists():
            return self._err("that file isn't in your drive any more.")
        from .meta import Meta
        m = Meta(paths.DB_PATH)
        try:
            n = m.get(self._node)
            if n is None or n["deleted_at"] is not None:
                return self._err("that file isn't in your drive any more.")
            parent = m.get(n["parent_id"]) if n["parent_id"] else None
            folder = parent["name"] if parent and parent["parent_id"] is not None else "vaelo"
            since = float(m.kv_get("versions_since", time.time()))
            from .versioner import stamp
            vs = [{"id": v["version_id"], "when": self._when(v["mtime"] or v["replaced_at"]), "size": v["size"],
                   "stamp": stamp(v["mtime"] or v["replaced_at"]),
                   "old_name": v["name"] if v["name"] != n["name"] else ""} for v in m.versions_of(n["id"])]
        finally:
            m.close()
        return {"ok": True, "name": n["name"], "folder": folder, "size": n["size"] or 0, "busy": n["state"] != "uploaded",
                "now": self._when(n["mtime"]), "versions": vs,
                "since": time.strftime("%d %b", time.localtime(since)).lower().lstrip("0")}

    def versions_do(self, op, version_id):
        """open / restore / copy one version: the drive (the only process allowed to talk to telegram) does it."""
        if op not in ("open", "restore", "copy") or self._node is None:
            return self._err("that didn't work. close this window and try again.")
        try:
            st = json.loads(Path(paths.STATUS_PATH).read_text())
        except (OSError, ValueError):
            st = {}
        if st.get("state") not in ("mounted", "uploading") or time.time() - st.get("updated", 0) > 12:
            return self._err("the drive isn't running. start it from the menu bar, then try again.")
        rid = uuid.uuid4().hex
        try:
            Path(paths.VERSIONS_RESULT).unlink()
        except FileNotFoundError:
            pass
        tmp = Path(str(paths.VERSIONS_REQUEST) + ".tmp")
        tmp.write_text(json.dumps({"id": rid, "op": op, "node": self._node, "version": int(version_id)}))
        os.replace(tmp, paths.VERSIONS_REQUEST)
        return {"ok": True, "id": rid}

    def versions_result(self, rid):
        try:
            res = json.loads(Path(paths.VERSIONS_RESULT).read_text())
        except (OSError, ValueError):
            return {"ok": True, "done": False}
        if res.get("id") != rid:
            return {"ok": True, "done": False}
        if not res.get("done"):
            return {"ok": True, "done": False, "sent": res.get("sent", 0), "total": res.get("total", 0)}
        return {"ok": bool(res.get("ok")), "done": True, "error": res.get("error", ""), "name": res.get("name", "")}

    # ---------- import from telegram (optional; the drive does the telegram part) ----------
    @staticmethod
    def _drive_up() -> bool:
        try:
            st = json.loads(Path(paths.STATUS_PATH).read_text())
        except (OSError, ValueError):
            return False
        return st.get("state") in ("mounted", "uploading") and time.time() - st.get("updated", 0) <= 12

    @staticmethod
    def _put_json(path, data) -> None:
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, path)

    def _ask_import(self, **req):
        if not self._drive_up():
            return self._err("the drive isn't running. start it from the menu bar, then try again.")
        if Path(paths.IMPORT_JOB).exists():
            return self._err("an import is already running.")
        rid = uuid.uuid4().hex
        Path(paths.IMPORT_RESULT).unlink(missing_ok=True)
        self._put_json(paths.IMPORT_REQUEST, dict(req, id=rid))
        return {"ok": True, "id": rid}

    def import_sources(self):
        return self._ask_import(op="sources")

    def import_counts(self, key):
        return self._ask_import(op="counts", source=str(key))

    def import_result(self, rid):
        try:
            res = json.loads(Path(paths.IMPORT_RESULT).read_text())
        except (OSError, ValueError):
            return {"ok": True, "done": False}
        if res.get("id") != rid:
            return {"ok": True, "done": False}
        return dict(res, done=True)

    def import_start(self, sources, types):
        from .importer import TYPES
        types = [t for t in types if t in TYPES]
        sources = [{"key": str(s["key"]), "name": str(s["name"])} for s in sources]
        if not sources or not types:
            return self._err("pick at least one chat.")
        if not self._drive_up():
            return self._err("the drive isn't running. start it from the menu bar, then try again.")
        if Path(paths.IMPORT_JOB).exists():
            return self._err("an import is already running.")
        Path(paths.IMPORT_CANCEL).unlink(missing_ok=True)
        Path(paths.IMPORT_STATUS).unlink(missing_ok=True)
        self._put_json(paths.IMPORT_JOB, {"id": uuid.uuid4().hex, "sources": sources, "types": types})
        return {"ok": True}

    def import_state(self):
        """running = there is a job; status = how far it got (also the summary of a finished one, until dismissed)."""
        try:
            job = json.loads(Path(paths.IMPORT_JOB).read_text())
        except (OSError, ValueError):
            job = None
        try:
            st = json.loads(Path(paths.IMPORT_STATUS).read_text())
        except (OSError, ValueError):
            st = None
        if job and st and st.get("job") != job.get("id"):
            st = None
        if st and st.get("state") in ("done", "stopped"):
            job = None
        elif not job:
            st = None
        wait = max(0, int(st["wait_until"] - time.time())) if st and st.get("wait_until") else 0
        return {"ok": True, "running": job is not None, "status": st and dict(st, wait_s=wait), "drive": self._drive_up()}

    def import_stop(self):
        if Path(paths.IMPORT_JOB).exists():
            Path(paths.IMPORT_CANCEL).write_text("")
            if not self._drive_up():                         # nobody to stop: just drop the job
                Path(paths.IMPORT_JOB).unlink(missing_ok=True)
        return {"ok": True}

    def import_dismiss(self):
        if not Path(paths.IMPORT_JOB).exists():
            Path(paths.IMPORT_STATUS).unlink(missing_ok=True)
        return {"ok": True}

    def import_show(self):
        """Open the folder the imported files are in."""
        from . import nativedrive, shortcut
        from .importer import ROOT_NAME
        root = Path(nativedrive.drive_path() or paths.MOUNT_POINT)
        shortcut.open_file(root / ROOT_NAME if (root / ROOT_NAME).exists() else root)
        return {"ok": True}

    def set_cache_limit(self, gb):
        settings.save(cache_limit_gb=max(1, min(200, float(gb))))
        return {"ok": True}

    def clear_cache(self):
        freed = 0
        if paths.CACHE_DIR.exists():
            for f in paths.CACHE_DIR.rglob("*"):
                if f.is_file():
                    try:
                        freed += f.stat().st_size
                        f.unlink()
                    except OSError:
                        pass
        return {"ok": True, "freed": f"{freed / 1024**3:.1f} gb"}

    def add_shortcut(self):
        """Put a 'Vaelo' shortcut (with our logo) on the Desktop. macOS asks once to let the app use the Desktop folder."""
        from . import shortcut
        try:
            return {"ok": True, "path": str(shortcut.create())}
        except Exception:
            log.exception("add_shortcut")
            return self._err("couldn't add the shortcut. if macOS asked about the desktop folder, choose allow and try again.")

    def reveal_recovery(self):
        hexkey = keystore.get("master_key", self._svc)
        return {"ok": bool(hexkey), "key": crypto.to_recovery(bytes.fromhex(hexkey)) if hexkey else ""}

    def logout(self):
        """Stop the drive, end the Telegram session on Telegram's side, and delete the Keychain items. The files
        stay in Telegram. Refuses while uploads are still pending (their only copy is on this Mac)."""
        from .meta import Meta
        if paths.DB_PATH.exists():
            m = Meta(paths.DB_PATH)
            try:
                if m.pending_uploads():
                    return self._err("some files are still uploading. wait for them to finish, then log out.")
            finally:
                m.close()
        self._service.remove()
        session = keystore.get("session", self._svc)
        if session:
            try:
                async def bye():
                    c = tg.make_client(session)
                    await c.connect()
                    await c.log_out()
                self._w.run(bye(), 30)
            except Exception:
                log.warning("could not end the telegram session remotely", exc_info=True)
        for p in (paths.IMPORT_JOB, paths.IMPORT_STATUS, paths.IMPORT_REQUEST):    # belong to the account that left
            Path(p).unlink(missing_ok=True)
        for k in (*keystore.REQUIRED, "account_id", "account_name"):
            keystore.delete(k, self._svc)
        return {"ok": True}


# ---------- the window ----------
def _style_window(window) -> None:
    """Hide the title bar text and let the page run under the traffic lights (cosmetic; ignored if it fails)."""
    try:
        from webview.platforms.cocoa import BrowserView
        ns = BrowserView.instances[window.uid].window
        ns.setTitlebarAppearsTransparent_(True)
        ns.setTitleVisibility_(1)                                          # NSWindowTitleHidden
        ns.setStyleMask_(ns.styleMask() | (1 << 15))                       # full-size content view
        ns.setMovableByWindowBackground_(True)
    except Exception:
        log.debug("could not style the window", exc_info=True)


def _bring_to_front(window) -> None:
    """Opened by Finder's right-click menu through launchd, the window would otherwise appear BEHIND Finder."""
    try:
        from AppKit import NSApplication
        from PyObjCTools import AppHelper
        from webview.platforms.cocoa import BrowserView
        ns = BrowserView.instances[window.uid].window

        def front():
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            ns.makeKeyAndOrderFront_(None)
        AppHelper.callAfter(front)
    except Exception:
        log.debug("could not bring the window to the front", exc_info=True)


def _system_is_dark() -> bool:
    """macOS dark mode? (the page follows it by itself; this only colours the window behind the page, so there is no white flash)"""
    try:
        from Foundation import NSUserDefaults
        return NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle") == "Dark"
    except Exception:
        return False


def run(page: str = "welcome") -> int:
    import webview
    paths.ensure_dirs()
    api = SetupApi(page)
    url = page_url()
    win = webview.create_window("vaelo", url=url, js_api=api, width=520, height=540 + (39 if paths.IS_WIN else 0), resizable=False,
                                background_color="#1E1E20" if _system_is_dark() else "#FFFFFF", text_select=False)
    api._bind(win)

    def after_start():
        _style_window(win)
        if api._page in ("versions", "import"):
            _bring_to_front(win)
        if os.environ.get("TGDRIVE_UI_DEBUG"):                              # diagnostics: what did the page load / do?
            probe = ("JSON.stringify({ready: document.readyState, pywebview: typeof window.pywebview, errors: window.__errs, "
                     "address: location.href.slice(-40), text: document.body.innerText.slice(0, 300), html: document.body.innerHTML.length})")
            out = []
            try:
                started = time.time()
                while True:                                   # a cold first start of the webview can take a while
                    time.sleep(2)
                    try:
                        seen = win.evaluate_js(probe)         # raises while the window is still starting
                        ready = bool(seen) and '"text":""' not in seen
                    except Exception as e:
                        seen, ready = f"not ready: {e}", False
                    if ready or time.time() - started > 70:
                        break
                out.append(f"after {time.time() - started:.0f} s: {seen}")
                script = os.environ.get("TGDRIVE_UI_DEBUG_JS")
                if script:
                    win.evaluate_js(script)
                    time.sleep(float(os.environ.get("TGDRIVE_UI_DEBUG_WAIT", "4")))
                    out.append(win.evaluate_js(probe))
            except Exception as e:
                out.append(f"evaluate_js failed: {e}")
            (paths.LOG_DIR / "ui-debug.txt").write_text("\n".join(map(str, out)))
    webview.start(after_start, debug=False)
    return 0
