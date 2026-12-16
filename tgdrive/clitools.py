"""CLI helpers that talk to Telegram. They hold the same lock as the daemon, so they refuse to run while it runs."""
import json
import mimetypes
import os
import time
from pathlib import Path

from . import crypto, keystore, paths
from .lock import AlreadyRunning, ProcessLock
from .meta import Meta, ROOT_ID


def status() -> int:
    if not keystore.is_set_up():
        print("not set up yet")
        return 0
    try:
        s = json.loads(Path(paths.STATUS_PATH).read_text())
    except (OSError, ValueError):
        print("daemon has not run yet")
        return 0
    age = time.time() - s.get("updated", 0)
    running = age < 10 and s.get("state") not in ("stopped", "not_set_up", "logged_out")
    print(f"state: {s.get('state')}{'' if running or s.get('state') in ('logged_out','not_set_up') else ' (daemon not running)'}")
    if s.get("message"):
        print("message:", s["message"])
    if running:
        print(f"mount: {s.get('mount')}   cache: {s.get('cache_bytes', 0)/1e6:.1f} MB   queued: {s.get('queued', 0)}")
        for u in s.get("uploads", []):
            print(f"  uploading {u['name']} {u['percent']}%")
    return 0


def debug_add(local_file: str, drive_path: str) -> int:
    """DEV: encrypt + upload a local file and add it to the drive (daemon must be stopped)."""
    if not paths.DEV:
        print("debug-add is dev-only: run with TGDRIVE_DEV=1")
        return 2
    src = Path(local_file)
    if not src.is_file() or src.stat().st_size == 0:
        print("need a non-empty file")
        return 2
    try:
        lock = ProcessLock(paths.LOCK_PATH).acquire()
    except AlreadyRunning:
        print("stop the daemon first (it holds the Telegram session)")
        return 1
    try:
        if not keystore.get("master_key"):
            keystore.put("master_key", crypto.new_key().hex())      # dev only: real setup shows a recovery key
            print("created a dev master key in the Keychain (TGDrive-dev)")
        master = bytes.fromhex(keystore.get("master_key"))
        from .bridge import Bridge
        bridge = Bridge(keystore.get("session"), int(keystore.get("group_id")), int(keystore.get("group_hash")))
        meta = Meta(paths.DB_PATH)
        try:
            parts = [p for p in drive_path.split("/") if p]
            parent = ROOT_ID
            for folder in parts[:-1]:
                node = meta.lookup(meta.path_of(parent).rstrip("/") + "/" + folder)
                parent = node["id"] if node else meta.create(parent, folder, True)["id"]
            key, uid = crypto.new_key(), crypto.new_uid()
            enc = paths.STAGING_DIR / (uid.hex() + ".enc")
            size = crypto.encrypt_file(src, enc, key, uid)
            t = time.time()
            msg_id = bridge.upload(enc, uid, enc.stat().st_size)
            print(f"uploaded {size/1e6:.1f} MB in {time.time()-t:.1f}s (message {msg_id})")
            enc.unlink()
            meta.create(parent, parts[-1], False, size=size, state="uploaded", msg_id=msg_id, file_uid=uid, up_size=size, up_mtime=time.time(),
                        key_wrapped=crypto.wrap(master, key, uid),
                        mime=mimetypes.guess_type(parts[-1])[0] or "application/octet-stream")
            print("added", drive_path)
        finally:
            bridge.close()
            meta.close()
        return 0
    finally:
        lock.release()


def trash(action: str, node_id=None) -> int:
    """`cli trash list` / `cli trash restore ID` - SQLite only, works while the drive is running."""
    meta = Meta(paths.DB_PATH)
    try:
        if action == "list":
            items = meta.trash_list()
            if not items:
                print("the trash is empty")
            for t in items:
                kind = "folder" if t["is_dir"] else f"{t['size']/1e6:.1f} MB"
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(t["deleted_at"]))
                print(f"{t['id']:>5}  {meta.path_of(t['id'])}  ({kind}, deleted {when})")
            return 0
        if node_id is None:
            print("usage: cli trash restore ID")
            return 2
        try:
            r = meta.restore(node_id)
        except FileNotFoundError:
            print("no such item in the trash")
            return 1
        print("restored", meta.path_of(r["id"]))
        return 0
    finally:
        meta.close()


def doctor() -> int:
    """Plain facts for support: where the app thinks things are and whether the basics work. No secrets."""
    import platform
    import sys
    from . import drive_component, service, setup_app
    ui = setup_app.resource_dir()
    win = paths.IS_WIN
    rows = [("frozen app", getattr(sys, "frozen", False)), ("executable", sys.executable),
            ("dev mode", paths.DEV), ("windows" if win else "macOS", platform.win32_ver()[1] if win else platform.mac_ver()[0]),
            ("machine", platform.machine()),
            ("ui folder", f"{ui}  exists={ui.exists()}  index.html={(ui / 'index.html').exists()}"),
            ("drive component (WinFsp)" if win else "drive component (FUSE-T)", drive_component.is_installed()),
            ("set up (Credential Manager)" if win else "set up (Keychain)", keystore.is_set_up()),
            ("background service loaded", service.is_loaded()), ("mount point", paths.MOUNT_POINT),
            ("app data", paths.APP_SUPPORT)]
    if win:                                                   # the pieces a packaged Windows build can silently miss
        rows += _windows_pieces()
    for k, v in rows:
        print(f"{k:28s} {v}")
    return 0


def _windows_pieces() -> list:
    def piece(load):
        try:
            return load()
        except Exception as e:
            return f"MISSING ({type(e).__name__}: {e})"

    def store():
        import keyring
        return type(keyring.get_keyring()).__name__            # WinVaultKeyring = Windows Credential Manager

    def drive():
        import mfusepy                                          # noqa: F401  (loading it also loads the WinFsp DLL)
        return "ok"

    def tray():
        import pystray                                          # noqa: F401
        from . import tray_win
        tray_win.make_icon("green")
        return "ok"

    return [("password store", piece(store)), ("drive library", piece(drive)), ("tray library", piece(tray))]


def service_cmd(action: str) -> int:
    from . import service
    if action == "status":
        print("loaded:", service.is_loaded(), service.LABEL)
        return 0
    if action == "remove":
        service.remove()
        print("background service removed")
        return 0
    try:
        service.install()                       # removes a service installed under an older name, then starts this one
        service.install_menubar()
        print("background service installed:", service.LABEL)
        return 0
    except service.ServiceError as e:
        print(e)
        return 1
