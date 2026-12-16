"""Entry point. One executable, several modes: (none)=menu-bar app | setup | daemon | cli ...

IMPORT ORDER MATTERS: mfusepy reads FUSE_LIBRARY_PATH when it is imported, so the `daemon` branch sets the
variable first and only then imports tgdrive.fs. Never import mfusepy at module level here.
"""
import argparse
import os
import sys

from . import config, keystore, paths


def _fix_std_streams() -> None:
    """A windowed Windows exe has no console, so sys.stdout/sys.stderr are None and every print() would crash.
    Started from a terminal, the `cli` commands attach to that terminal so their output shows; otherwise the text is dropped."""
    if sys.platform != "win32":
        return
    target = os.environ.get("TGDRIVE_STDOUT")              # "send everything the program prints into this file" (support, CI)
    if target:
        sys.stdout = sys.stderr = open(target, "a", encoding="utf-8", errors="replace", buffering=1)
        return
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        import ctypes
        ctypes.windll.kernel32.AttachConsole(-1)           # ATTACH_PARENT_PROCESS
        con = open("CONOUT$", "w", buffering=1)
    except Exception:
        con = open(os.devnull, "w")
    if sys.stdout is None:
        sys.stdout = con
    if sys.stderr is None:
        sys.stderr = con


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tgdrive", description="Encrypted Finder drive on your own Telegram account")
    sub = p.add_subparsers(dest="mode")
    sub.add_parser("app", help="menu-bar app (default)")
    s = sub.add_parser("setup", help="setup window")
    s.add_argument("--page", default="welcome")
    sub.add_parser("daemon", help="background drive service (started by launchd)")
    cli = sub.add_parser("cli", help="admin commands")
    csub = cli.add_subparsers(dest="cmd", required=True)
    csub.add_parser("status")
    csub.add_parser("doctor", help="print what the app sees (for support)")
    sv = csub.add_parser("service", help="manage the background service"); sv.add_argument("action", choices=["reinstall", "remove", "status"])
    da = csub.add_parser("debug-add", help="DEV: upload a local file into the drive (TGDRIVE_DEV=1, daemon stopped)")
    da.add_argument("local_file"); da.add_argument("drive_path")
    csub.add_parser("backup")
    r = csub.add_parser("restore"); r.add_argument("msg_id", type=int)
    t = csub.add_parser("trash")
    t.add_argument("action", choices=["list", "restore"]); t.add_argument("id", nargs="?", type=int)
    u = csub.add_parser("purge"); u.add_argument("--older-than", default="30d")
    csub.add_parser("logout")
    return p


def main(argv=None) -> int:
    _fix_std_streams()
    args = build_parser().parse_args(argv)
    mode = args.mode or "app"
    paths.ensure_dirs()
    if mode == "daemon":
        if sys.platform != "win32":                       # on Windows mfusepy finds WinFsp through the registry itself
            os.environ.setdefault("FUSE_LIBRARY_PATH", config.FUSE_LIB)   # BEFORE anything imports mfusepy
        from . import daemon
        return daemon.run()
    if mode == "app":                                       # not set up yet -> the setup window; otherwise the menu-bar icon
        if not keystore.is_set_up():
            from . import setup_app
            return setup_app.run("welcome")
        if sys.platform == "win32":
            from . import tray_win
            return tray_win.run()
        from . import menubar
        return menubar.run()
    if mode == "setup":
        from . import setup_app
        return setup_app.run(args.page)
    if mode == "cli" and args.cmd == "service":
        from . import clitools
        return clitools.service_cmd(args.action)
    if mode == "cli" and args.cmd == "doctor":
        from . import clitools
        return clitools.doctor()
    if mode == "cli" and args.cmd == "status":
        from . import clitools
        return clitools.status()
    if mode == "cli" and args.cmd == "trash":
        from . import clitools
        return clitools.trash(args.action, args.id)
    if mode == "cli" and args.cmd == "debug-add":
        from . import clitools
        return clitools.debug_add(args.local_file, args.drive_path)
    print(f"{mode}{' ' + args.cmd if mode == 'cli' else ''}: not implemented yet")
    return 0


if __name__ == "__main__":
    sys.exit(main())
