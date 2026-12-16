"""Windows twin of service.py (launchd). There is no launchd here, so:

- The little tray app starts at login through ONE registry entry (HKCU\\...\\Run), which needs no admin rights.
- The tray app starts the drive process (`daemon`) and starts it again if it dies without having been asked to stop
  (what launchd's KeepAlive does on the Mac). See tray_win.py.
- The drive process is stopped by writing a request file it polls (Windows has no SIGTERM), so it can unmount, finish
  uploads' bookkeeping and make its last backup. Only if it ignores that for too long is it ended by force.

Imported at the bottom of service.py on Windows; the functions below replace the launchd ones of the same name.
"""
import logging
import os
import subprocess
import sys
import time

from . import paths
from .lock import AlreadyRunning, ProcessLock

log = logging.getLogger("service")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "VaeloDev" if paths.DEV else "Vaelo"
TRAY_STOP = paths.APP_SUPPORT / "tray.stop"          # "close the tray icon" (logout and uninstall use it)
DETACHED = 0x00000008 | 0x00000200 | 0x08000000       # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW


def _service():
    from . import service
    return service


def run_command() -> str:
    """What Windows runs at login: the tray app, quoted (the install folder usually has a space in it)."""
    return subprocess.list2cmdline(_service().program_args("app"))


def daemon_running() -> bool:
    """Is a drive process alive? Asks the same lock the drive holds, so a crash can never leave a false 'yes'."""
    try:
        paths.APP_SUPPORT.mkdir(parents=True, exist_ok=True)
        ProcessLock(paths.LOCK_PATH).acquire().release()
        return False
    except AlreadyRunning:
        return True
    except OSError:
        return False


def _spawn(mode: str) -> None:
    paths.LOG_DIR.mkdir(parents=True, exist_ok=True)
    out = open(paths.LOG_DIR / f"{mode}.out.log", "ab")
    subprocess.Popen(_service().program_args(mode), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                     creationflags=DETACHED, close_fds=True)


def is_loaded() -> bool:
    return daemon_running()


def start() -> None:
    if daemon_running():
        stop()
    try:
        paths.STOP_REQUEST.unlink()
    except FileNotFoundError:
        pass
    _spawn("daemon")


def install() -> None:
    """Start the drive now. (It is started again at every login by the tray app, see install_menubar.)"""
    start()


def _status_pid() -> int | None:
    import json
    try:
        return int(json.loads(paths.STATUS_PATH.read_text()).get("pid"))
    except (OSError, ValueError, TypeError):
        return None


def stop(wait: float = 25.0) -> None:
    """Ask the drive to shut down cleanly and wait until it is gone; end it by force only after `wait` seconds."""
    if not daemon_running():
        return
    paths.APP_SUPPORT.mkdir(parents=True, exist_ok=True)
    paths.STOP_REQUEST.write_text(str(time.time()))
    t = time.time()
    while time.time() - t < wait and daemon_running():
        time.sleep(0.25)
    if daemon_running():
        pid = _status_pid()
        log.warning("the drive ignored the stop request; ending process %s", pid)
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=20)
        time.sleep(1)
    try:
        paths.STOP_REQUEST.unlink()
    except FileNotFoundError:
        pass


def _run_key(write: str | None) -> None:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if write is not None:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, write)
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass


def install_menubar() -> None:
    """Tray icon: start it at every login, and now (unless one is already running - it checks itself)."""
    _run_key(run_command())
    try:
        TRAY_STOP.unlink()
    except FileNotFoundError:
        pass
    _spawn("app")


def remove_menubar() -> None:
    _run_key(None)
    paths.APP_SUPPORT.mkdir(parents=True, exist_ok=True)
    TRAY_STOP.write_text(str(time.time()))              # a running tray sees this within a few seconds and closes


def tray_running() -> bool:
    try:
        ProcessLock(paths.MENUBAR_LOCK).acquire().release()
        return False
    except AlreadyRunning:
        return True
    except OSError:
        return False


def remove() -> None:
    """Stop the tray icon and the drive, and return only when both are really gone (an installer that replaces or deletes
    Vaelo.exe right afterwards would otherwise find it still in use)."""
    remove_menubar()
    stop()
    t = time.time()
    while time.time() - t < 10 and tray_running():
        time.sleep(0.25)
