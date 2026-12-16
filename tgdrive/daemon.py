"""Background drive service. Started by launchd; also runnable by hand for development.

Exit codes matter for launchd (KeepAlive SuccessfulExit=false): 0 = do NOT restart (not set up, logged out,
clean stop, another instance running); non-zero = restart me (can't reach Telegram, mount failed).
"""
import json
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import threading
import time

from . import config, keystore, nativedrive, paths, shortcut
from .lock import AlreadyRunning, ProcessLock

log = logging.getLogger("daemon")
IS_WIN = sys.platform == "win32"
READ_ONLY = False           # Phase 10: writing is implemented


def setup_logging() -> None:
    paths.LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(paths.LOG_DIR / "daemon.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    sh = logging.StreamHandler(sys.stderr)
    for h in (fh, sh):
        h.setFormatter(fmt)
        root.addHandler(h)


class Status:
    """status.json is how the menu-bar app (and `cli status`) learns what the daemon is doing."""

    def __init__(self, path):
        self.path, self.state, self.message, self.extra = path, "starting", "", (lambda: {})
        self._mu = threading.Lock()

    def set(self, state: str, message: str = "") -> None:
        self.state, self.message = state, message
        log.info("status: %s %s", state, message)
        self.write()

    def write(self) -> None:
        with self._mu:
            body = dict(state=self.state, message=self.message, pid=os.getpid(), updated=time.time(),
                        mount=str(paths.MOUNT_POINT), **self.extra())
            tmp = f"{self.path}.tmp"
            with open(tmp, "w") as f:
                json.dump(body, f)
            os.replace(tmp, self.path)

    def start_ticker(self, extra, every: float = 2.0) -> None:
        self.extra = extra
        def loop():
            while True:
                try:
                    self.write()
                except Exception:
                    pass
                time.sleep(every)
        threading.Thread(target=loop, daemon=True, name="status").start()


# ---------- mount helpers ----------
def mount_listed(mp) -> bool:
    if IS_WIN:                                       # a mounted WinFsp drive letter exists as a root folder
        return os.path.exists(str(mp))
    out = subprocess.run(["mount"], capture_output=True, text=True).stdout
    return f" on {mp} (" in out


def _responds(mp, timeout: float = 3.0) -> bool:
    """A dead FUSE mount makes listdir hang, so probe it in a thread."""
    done = threading.Event()
    def probe():
        try:
            os.listdir(mp)
        except OSError:
            pass
        done.set()
    threading.Thread(target=probe, daemon=True).start()
    return done.wait(timeout)


def unmount(mp, force_after: float = 0) -> bool:
    if IS_WIN:                                       # WinFsp lets go of the letter when our process exits (see run())
        return True
    subprocess.run(["umount", str(mp)], capture_output=True, timeout=20)
    if mount_listed(mp) and force_after is not None:
        time.sleep(force_after)
        subprocess.run(["diskutil", "unmount", "force", str(mp)], capture_output=True, timeout=30)
    return not mount_listed(mp)


def clear_stale_mount(mp) -> bool:
    """Our own dead mount after a crash/kill -9. Phase 0e measured: access hangs ~7 s, then the mount clears
    itself, and a restarted daemon mounts cleanly on top. So wait up to 15 s, then umount, then force."""
    if not mount_listed(mp):
        return True
    if _responds(mp):
        log.error("%s is already mounted and responding (another drive?)", mp)
        return False
    log.warning("stale mount at %s; waiting for it to clear itself", mp)
    for _ in range(15):
        time.sleep(1)
        if not mount_listed(mp):
            return True
    return unmount(mp)


# ---------- main ----------
def run() -> int:
    paths.ensure_dirs()
    setup_logging()
    status = Status(paths.STATUS_PATH)
    if not keystore.is_set_up():
        status.set("not_set_up")
        return 0
    lock = ProcessLock(paths.LOCK_PATH)
    try:
        lock.acquire()
    except AlreadyRunning as e:
        log.error("%s", e)
        return 0

    stopping = threading.Event()
    mp = paths.MOUNT_POINT
    cleanup_ref = []                                  # run() fills this in: the shutdown work, shared with the Windows stop thread

    if IS_WIN:
        # Windows has no SIGTERM: the tray app / installer writes paths.STOP_REQUEST and this thread acts on it. FUSE() cannot be
        # told to return from another thread, so we do the shutdown work here, then exit; WinFsp frees the drive letter
        # when the process ends.
        try:
            paths.STOP_REQUEST.unlink()               # a leftover request from before must not stop a fresh start
        except FileNotFoundError:
            pass

        def stop_thread():
            while not paths.STOP_REQUEST.exists():
                time.sleep(0.5)
            log.info("stop requested: shutting down")
            stopping.set()
            status.set("stopping")
            try:
                if cleanup_ref:
                    cleanup_ref[0]()
                status.extra = lambda: {}             # what the status reported on is closed now
                status.set("stopped")
            except Exception:
                log.exception("shutting down")
            finally:
                os._exit(0)                           # whatever happened above, the process must end
        threading.Thread(target=stop_thread, daemon=True, name="stop-request").start()
    else:
        # Block SIGTERM/SIGINT in EVERY thread, then take them on one dedicated thread: Python signal handlers
        # cannot run while the main thread is stuck inside FUSE (C code). Must happen before any other thread starts.
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT})

        def signal_thread():
            sig = signal.sigwait({signal.SIGTERM, signal.SIGINT})
            log.info("signal %s: shutting down", sig)
            stopping.set()
            status.set("stopping")
            if not unmount(mp, force_after=10):
                log.error("could not unmount; exiting anyway")
            time.sleep(20)                               # leaves time for the final backup (launchd allows ~20 s)
            os._exit(0)                                  # only reached if FUSE() did not return by itself
        threading.Thread(target=signal_thread, daemon=True, name="signals").start()

    bridge = meta = cache = uploader = backuper = purger = fpserver = verifier = versioner = importer = None
    done_once = threading.Lock()
    cleaned = []

    def cleanup() -> None:
        """Stop everything in order and make the last encrypted backup. Runs once, from whoever gets here first."""
        with done_once:
            if cleaned:
                return
            cleaned.append(True)
            if uploader is not None:
                uploader.stop()
            if purger is not None:
                purger.stop()
            if verifier is not None:
                verifier.stop()
            if versioner is not None:
                versioner.stop()
            if importer is not None:
                importer.stop()
            if fpserver is not None:
                fpserver.stop()
            if backuper is not None:                              # one last encrypted backup if anything changed
                backuper.stop()
                try:
                    backuper.final()
                except Exception:
                    log.exception("final backup failed")
            for c in (cache, bridge, meta):
                try:
                    if c is not None:
                        c.close()
                except Exception:
                    pass
            lock.release()
    cleanup_ref.append(cleanup)
    try:
        status.set("starting")
        if not clear_stale_mount(mp):
            status.set("error", (f"the drive letter {str(mp)[:2]} is already used by something else. disconnect it, then open vaelo again."
                                 if IS_WIN else f"{mp} is still mounted; run: diskutil unmount force {mp}"))
            return 1
        from .bridge import AuthLost, Bridge
        from .cache import ChunkCache
        from .fs import TgDrive
        from .meta import Meta
        from .backuper import Backuper
        from .purger import Purger
        FpServer = None
        if not IS_WIN:                               # the Finder extension's socket server: macOS only
            from .fpserver import FpServer
        from .uploader import Uploader, WriteTracker
        try:
            bridge = Bridge(keystore.get("session"), int(keystore.get("group_id")), int(keystore.get("group_hash")))
        except AuthLost:
            status.set("logged_out", "telegram ended this session. open vaelo and log in again.")
            return 0
        except Exception as e:
            status.set("error", f"cannot reach Telegram ({type(e).__name__}); will retry")
            return 1
        meta = Meta(paths.DB_PATH)
        from . import settings
        cache = ChunkCache(paths.CACHE_DIR, bridge, settings.cache_limit_bytes(), parts_lookup=meta.parts_of)

        def refresh_cache_limit():
            while True:
                time.sleep(30)
                cache.max_bytes = settings.cache_limit_bytes()
        threading.Thread(target=refresh_cache_limit, daemon=True, name="cache-limit").start()

        def refresh_upload_limit():                       # the Settings window writes settings.json; follow it quickly
            while True:
                bridge.upload_limit.rate = settings.upload_limit_bytes()
                time.sleep(3)
        threading.Thread(target=refresh_upload_limit, daemon=True, name="upload-limit").start()
        master = bytes.fromhex(keystore.get("master_key"))

        def on_auth_lost():
            if stopping.is_set():
                return
            stopping.set()
            status.set("logged_out", "telegram ended this session. open vaelo and log in again.")
            def bye():
                unmount(mp, force_after=5)
                os._exit(0)                          # 0: launchd must NOT restart a logged-out daemon
            threading.Thread(target=bye, daemon=True).start()

        tracker = WriteTracker()
        uploader = Uploader(meta, bridge, master, tracker, paths.STAGING_DIR, pause_path=paths.PAUSE_PATH,
                            retry_path=paths.RETRY_REQUEST, on_problem=meta.touch_change)   # touch: Finder redraws the badge
        tracker.on_complete = uploader.wake                       # native drive copies start uploading at once
        uploader.start()
        backuper = Backuper(meta, bridge, master)
        backuper.start()
        purger = Purger(meta, bridge, cache, paths.PURGE_REQUEST, paths.PURGE_RESULT)
        purger.start()
        from .verifier import Verifier
        verifier = Verifier(meta, bridge, cache, master, backuper, paths.VERIFY_REQUEST, paths.VERIFY_RESULT)
        verifier.start()
        from .versioner import Versioner
        versioner = Versioner(meta, cache, master, tracker, paths.STAGING_DIR, paths.VERSIONS_REQUEST, paths.VERSIONS_RESULT,
                              paths.VERSIONS_OPEN_DIR, open_file=shortcut.open_file)
        versioner.start()
        from .importer import Importer, TelegramSources
        importer = Importer(meta, TelegramSources(bridge), paths.IMPORT_REQUEST, paths.IMPORT_RESULT, paths.IMPORT_JOB,
                            paths.IMPORT_STATUS, paths.IMPORT_CANCEL)    # optional: does nothing until the window asks
        importer.start()
        fs = TgDrive(meta, cache, master, paths.STAGING_DIR, local_dir=paths.LOCAL_DIR, tracker=tracker,
                     on_auth_lost=on_auth_lost)
        if FpServer is not None:
            fpserver = FpServer(meta, cache, master, paths.FP_SOCKET, fs=fs, problems=lambda: uploader.stuck,
                                show_versions=shortcut.open_versions_window)  # for the native Finder drive (File Provider extension)
            fpserver.start()
            threading.Thread(target=nativedrive.ensure_registered, daemon=True, name="native-drive").start()   # no-op when already registered
        status.start_ticker(lambda: dict(cache_bytes=cache.size(), uploads=uploader.status(),
                                         queued=uploader.queued(), paused=uploader.paused(), last_backup=backuper.last_backup(), backup_error=backuper.error,
                                         problems=uploader.problems()))

        def mark_mounted():
            for _ in range(60):
                if mount_listed(mp):
                    status.set("mounted")
                    return
                time.sleep(0.5)
        threading.Thread(target=mark_mounted, daemon=True).start()

        status.set("mounting")
        from mfusepy import FUSE                     # imported late: FUSE_LIBRARY_PATH is set by __main__ first
        try:
            if IS_WIN:                               # WinFsp: a drive letter, and the owner shown is whoever is logged in
                FUSE(fs, str(mp).rstrip("\\/"), foreground=True, nothreads=False, volname=config.VOLNAME, ro=READ_ONLY,
                     uid=-1, gid=-1)
            else:
                FUSE(fs, str(mp), foreground=True, nothreads=False, volname=config.VOLNAME, ro=READ_ONLY)
        except RuntimeError as e:
            status.set("error", f"mount failed: {e}")
            return 1
        status.set("stopped")
        return 0
    finally:
        cleanup()
