"""The native Finder drive (File Provider) as seen from the app: register it, ask whether the user switched it on, find its folder.

The extension itself lives in the app bundle (Contents/PlugIns/VaeloFPExt.appex, built by spike/fileprovider/build_parts.sh) and talks
to the engine over a socket (fpserver.py). macOS only lets the app that CARRIES the extension register it, so we run the small
helper `vaelo-fp-host` from Contents/MacOS. The user has to switch the drive on ONCE: System Settings > General > Login Items &
Extensions > File Providers. Everything here is a no-op (and says so) when the app was not built with the extension.
"""
import json
import logging
import subprocess
import sys
from pathlib import Path

from . import paths

log = logging.getLogger("nativedrive")
DOMAIN_ID = "vaelo-dev" if paths.DEV else "vaelo"
DISPLAY_NAME = "Vaelo"
SETTINGS_URL = "x-apple.systempreferences:com.apple.LoginItems-Settings.extension"        # General > Login Items & Extensions


def host_binary() -> Path | None:
    """The helper inside the running app bundle (Contents/MacOS/vaelo-fp-host), or None when running from source."""
    p = Path(sys.executable).resolve().parent / "vaelo-fp-host"
    return p if getattr(sys, "frozen", False) and p.exists() else None


def _run(*args: str, timeout: float = 30) -> dict:
    exe = host_binary()
    if exe is None:
        return {"ok": False, "error": "not built into this app"}
    try:
        r = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired) as e:
        log.warning("vaelo-fp-host %s failed: %s", args, e)
        return {"ok": False, "error": str(e)}


def ensure_registered() -> dict:
    """Register the drive with macOS (does nothing if it already is). Safe to call on every start."""
    r = _run("add", DOMAIN_ID, DISPLAY_NAME)
    log.info("native drive registration: %s", r)
    return r


def status() -> dict:
    """{"available": bool, "registered": bool, "enabled": bool, "path": str}. 'enabled' = the user switched it on in System Settings."""
    r = _run("status", DOMAIN_ID)
    return parse_status(r, DOMAIN_ID)


def parse_status(r: dict, domain_id: str) -> dict:
    """Pure (tested): turn the helper's JSON into what the UI needs."""
    if not r.get("ok") and "domains" not in r:
        return {"available": r.get("error") != "not built into this app", "registered": False, "enabled": False, "path": ""}
    for d in r.get("domains", []):
        if d.get("id") == domain_id:
            return {"available": True, "registered": True, "enabled": bool(d.get("enabled")), "path": d.get("path") or ""}
    return {"available": True, "registered": False, "enabled": False, "path": ""}


def drive_path() -> Path | None:
    """The folder of the native drive, only when it is registered AND switched on (otherwise None)."""
    st = status()
    return Path(st["path"]) if st["enabled"] and st["path"] else None
