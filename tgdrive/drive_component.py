"""The system piece that lets Vaelo show a drive: FUSE-T on the Mac, WinFsp on Windows. One face for both, so the setup window
does not care which one it is talking to.

On Windows the installer (tools/windows/vaelo.iss) already installs WinFsp, so normally this just says "installed". If a user
removed it later, the 'install' step runs the copy of the WinFsp installer that ships next to Vaelo (no download needed).
"""
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import fuse_installer

log = logging.getLogger("drive_component")
IS_WIN = sys.platform == "win32"


def winfsp_dir() -> Path | None:
    """WinFsp's install folder from the registry, or None."""
    if not IS_WIN:
        return None
    import winreg
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WinFsp", 0, winreg.KEY_READ | view) as k:
                return Path(winreg.QueryValueEx(k, "InstallDir")[0])
        except OSError:
            continue
    return None


def is_installed() -> bool:
    if not IS_WIN:
        return fuse_installer.is_installed()
    d = winfsp_dir()
    return bool(d) and any((d / "bin").glob("winfsp-*.dll"))


def bundled_msi() -> Path | None:
    """The WinFsp installer that ships with Vaelo (in a 'redist' folder next to the program)."""
    base = Path(sys.executable).resolve().parent
    for folder in (base / "redist", base.parent / "redist"):
        found = sorted(folder.glob("winfsp-*.msi")) if folder.exists() else []
        if found:
            return found[-1]
    return None


class WinfspInstaller:
    """Same interface as FuseInstaller (start / progress), used by the setup window's 'install the drive component' step."""

    def __init__(self):
        self._mu = threading.Lock()
        self._thread = None
        self._state = dict(phase="idle", done=0.0, total=1.0, message="")

    def progress(self) -> dict:
        with self._mu:
            return dict(self._state)

    def _set(self, **kw) -> None:
        with self._mu:
            self._state.update(kw)

    def start(self) -> bool:
        with self._mu:
            if self._thread and self._thread.is_alive():
                return False
            self._state = dict(phase="installing", done=0.0, total=1.0, message="")
            self._thread = threading.Thread(target=self._main, daemon=True, name="winfsp-installer")
            self._thread.start()
            return True

    def _main(self) -> None:
        try:
            msi = bundled_msi()
            if msi is None:
                self._set(phase="error", message="the drive component is missing. reinstall vaelo from its setup file.")
                return
            import ctypes
            # "runas" shows Windows' own permission dialog; we never see anything typed there.
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "msiexec.exe", f'/i "{msi}" /qb /norestart', None, 1)
            if rc <= 32:
                self._set(phase="error", message="windows didn't let the install start. say yes in the permission window and try again.")
                return
            for _ in range(240):
                if is_installed():
                    self._set(phase="done", done=1.0)
                    return
                time.sleep(1)
            self._set(phase="error", message="the install didn't finish. try again.")
        except Exception:
            log.exception("winfsp install")
            self._set(phase="error", message="couldn't install the drive component.")


def new_installer():
    if IS_WIN:
        return WinfspInstaller()
    from . import paths
    return fuse_installer.FuseInstaller(paths.CACHE_DIR.parent / "fuse-t")
