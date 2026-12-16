"""A 'Vaelo' shortcut with our logo that opens the drive.

A FUSE-T drive is a network-type volume, so Finder always draws the generic share icon for it and no flag can change that.
A normal file CAN carry a custom icon, so we make `Vaelo.fileloc` (a plist with a file:// URL, which Finder opens as a folder).
An alias would not work: Finder draws aliases to network volumes with the volume's icon.
"""
import plistlib
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import paths


def _icon_path() -> Path:
    from .setup_app import resource_dir
    return resource_dir() / "img" / "AppIcon.icns"


def _win_open(target) -> None:
    """Windows: open a file or folder with its usual app (Explorer for folders)."""
    import os
    os.startfile(str(target))


def create(dest_dir=None, name: str = "Vaelo") -> Path:
    if sys.platform == "win32":                 # a .url file opens the drive and shows our icon (the installer adds the real shortcuts)
        dest = Path(dest_dir or Path.home() / "Desktop") / f"{name}.url"
        dest.write_text(f"[InternetShortcut]\nURL={paths.MOUNT_POINT.as_uri()}\n")
        return dest
    dest = Path(dest_dir or Path.home() / "Desktop") / f"{name}.fileloc"
    with open(dest, "wb") as f:
        plistlib.dump({"URL": paths.MOUNT_POINT.resolve().as_uri() + "/"}, f, fmt=plistlib.FMT_XML)
    set_icon(dest)
    return dest


def set_icon(path) -> None:
    from AppKit import NSImage, NSURL, NSURLHasHiddenExtensionKey, NSWorkspace
    img = NSImage.alloc().initWithContentsOfFile_(str(_icon_path()))
    if img is None or not NSWorkspace.sharedWorkspace().setIcon_forFile_options_(img, str(path), 0):
        raise OSError("could not set the shortcut's icon")
    NSURL.fileURLWithPath_(str(path)).setResourceValue_forKey_error_(True, NSURLHasHiddenExtensionKey, None)   # show "Vaelo", not "Vaelo.fileloc"


def _via_launchd(cmd: str, label: str) -> None:
    """Run a shell command as a one-shot launchd job (see open_drive for why), removed again when it ends."""
    full = f"{cmd}; /bin/launchctl remove {label}"
    subprocess.Popen(["/bin/launchctl", "submit", "-l", label, "--", "/bin/sh", "-c", full],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def open_versions_window(node_id: int) -> None:
    """The Vaelo window on one file's previous versions (asked for by Finder's right-click menu, via the engine)."""
    from . import service
    if sys.platform == "win32":
        subprocess.Popen(service.program_args("setup", "--page", f"versions:{int(node_id)}"), close_fds=True)
        return
    args = " ".join(shlex.quote(a) for a in service.program_args("setup", "--page", f"versions:{int(node_id)}"))
    _via_launchd(args, f"app.vaelo.versions.{int(time.time() * 1000)}")


def open_file(path) -> None:
    """Open a file in its usual app (a read-only copy of an earlier version)."""
    if sys.platform == "win32":
        return _win_open(path)
    _via_launchd(f"/usr/bin/open {shlex.quote(str(path))}", f"app.vaelo.openfile.{int(time.time() * 1000)}")


def open_drive() -> None:
    """Open the drive in Finder.

    Found live on macOS 15: any `open` (or NSWorkspace.openURL) started from our own app or from a process it spawns hangs
    forever inside macOS (stuck in a sandbox-extension / getxattr call), so "open drive" in the menu bar froze the whole menu
    and "open my drive" did nothing. The same `open` started by launchd itself works at once. So we ask launchd to run it
    (`launchctl submit`), and the one-shot job removes itself afterwards."""
    from . import nativedrive
    if sys.platform == "win32":
        return _win_open(_win_mount())
    target = nativedrive.drive_path() or paths.MOUNT_POINT          # the native drive when it is switched on, else the FUSE mount
    label = f"app.vaelo.open.{int(time.time() * 1000)}"
    cmd = f"/usr/bin/open {shlex.quote(str(target))}; /bin/launchctl remove {label}"
    subprocess.Popen(["/bin/launchctl", "submit", "-l", label, "--", "/bin/sh", "-c", cmd],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _win_mount() -> Path:
    """The drive letter the running drive really got (it writes it into status.json), else the default one."""
    try:
        import json
        return Path(json.loads(paths.STATUS_PATH.read_text()).get("mount") or paths.MOUNT_POINT)
    except (OSError, ValueError):
        return paths.MOUNT_POINT
