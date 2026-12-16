"""Start-at-login background service (LaunchAgent) - everything the setup window and menu bar need."""
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

from . import paths

LABEL = "app.vaelo.daemon" + (".dev" if paths.DEV else "")
LEGACY_LABELS = ("app.tgdrive.daemon", "app.tgdrive.daemon.dev")      # before the rename
FROZEN = getattr(sys, "frozen", False)


class ServiceError(Exception):
    """message is safe to show the user."""


def _uid() -> int:
    return os.getuid() if hasattr(os, "getuid") else 0


def _domain() -> str:
    return f"gui/{_uid()}"


def program_args(mode: str = "daemon", *more: str) -> list[str]:
    """The command line that runs this app in `mode` (daemon, app, setup ...), packaged or from source."""
    return [sys.executable, mode, *more] if FROZEN else [sys.executable, "-m", "tgdrive", mode, *more]


MENUBAR_LABEL = "app.vaelo.menubar" + (".dev" if paths.DEV else "")


def menubar_plist_dict() -> dict:
    """The menu-bar app starts at login. KeepAlive is OFF: if the user chooses "quit vaelo" it must stay quit."""
    d = plist_dict()
    d.update(Label=MENUBAR_LABEL, ProgramArguments=program_args("app"), ProcessType="Interactive",
             StandardOutPath=str(paths.LOG_DIR / "menubar.out.log"), StandardErrorPath=str(paths.LOG_DIR / "menubar.err.log"))
    d.pop("KeepAlive", None)
    d.pop("ThrottleInterval", None)
    return d


def plist_dict() -> dict:
    env = {"PYTHONUNBUFFERED": "1"}
    if paths.DEV:
        env["TGDRIVE_DEV"] = "1"
    d = {
        "Label": LABEL,
        "ProgramArguments": program_args(),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},            # restart after crashes, not after a clean/"not set up" exit
        "ThrottleInterval": 10,
        "ProcessType": "Interactive",
        "EnvironmentVariables": env,
        "StandardOutPath": str(paths.LOG_DIR / "daemon.out.log"),
        "StandardErrorPath": str(paths.LOG_DIR / "daemon.err.log"),
    }
    if not FROZEN:
        d["WorkingDirectory"] = str(Path(__file__).resolve().parent.parent)
    return d


def _launchctl(*args, check=False):
    r = subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60)
    if check and r.returncode != 0:
        raise ServiceError(f"couldn't start vaelo in the background ({(r.stderr or r.stdout).strip()[:120]}).")
    return r


def is_loaded() -> bool:
    return _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0


def _remove_legacy() -> None:
    """Unload + delete a service installed under the old name, so only one daemon ever runs."""
    for label in LEGACY_LABELS:
        _launchctl("bootout", f"{_domain()}/{label}")
        try:
            (paths.LAUNCH_AGENT.parent / f"{label}.plist").unlink()
        except FileNotFoundError:
            pass


def install() -> None:
    """Write the plist and load it. Refuses to run from macOS's random 'AppTranslocation' copy of the app."""
    if "/AppTranslocation/" in sys.executable:
        raise ServiceError("move vaelo to your applications folder first, then open it again.")
    paths.LAUNCH_AGENT.parent.mkdir(parents=True, exist_ok=True)       # does not exist on a fresh mac
    paths.LOG_DIR.mkdir(parents=True, exist_ok=True)
    _remove_legacy()
    stop()
    with open(paths.LAUNCH_AGENT, "wb") as f:
        plistlib.dump(plist_dict(), f)
    _launchctl("bootstrap", _domain(), str(paths.LAUNCH_AGENT), check=True)


def install_menubar() -> None:
    """Load the menu-bar app (starts it now and at every login). Safe to call again: it replaces the running one."""
    paths.MENUBAR_AGENT.parent.mkdir(parents=True, exist_ok=True)
    _launchctl("bootout", f"{_domain()}/{MENUBAR_LABEL}")
    with open(paths.MENUBAR_AGENT, "wb") as f:
        plistlib.dump(menubar_plist_dict(), f)
    _launchctl("bootstrap", _domain(), str(paths.MENUBAR_AGENT), check=True)


def remove_menubar() -> None:
    _launchctl("bootout", f"{_domain()}/{MENUBAR_LABEL}")
    try:
        paths.MENUBAR_AGENT.unlink()
    except FileNotFoundError:
        pass


def start() -> None:
    if not is_loaded():
        install()
        return
    _launchctl("kickstart", "-k", f"{_domain()}/{LABEL}", check=True)


def stop(wait: float = 8.0) -> None:
    """Unload (SIGTERM -> the daemon unmounts cleanly). Waits until the daemon process is gone."""
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    t = time.time()
    while time.time() - t < wait and is_loaded():
        time.sleep(0.2)


def remove() -> None:
    remove_menubar()
    stop()
    try:
        paths.LAUNCH_AGENT.unlink()
    except FileNotFoundError:
        pass


if sys.platform == "win32":                       # no launchd on Windows: these replace the functions above (same names)
    from .service_win import (install, install_menubar, is_loaded, remove, remove_menubar, start, stop)  # noqa: F401,E402
