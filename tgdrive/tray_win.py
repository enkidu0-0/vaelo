"""The Windows tray icon (twin of menubar.py): a small icon by the clock; its menu shows how the drive is doing.

It also does launchd's job (service_win.py explains): it starts the drive at login and starts it again if it dies. The drive
itself never depends on this icon: "quit vaelo" only removes the icon, uploads and Explorer keep working.
The wording and the status logic are shared with the Mac menu bar (menubar.summarize and friends).
"""
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import paths
from .menubar import View, new_alert, note, problem_rows, read_status, settings_command, summarize

log = logging.getLogger("tray")
COLORS = {"green": (52, 199, 89), "amber": (255, 159, 10), "red": (255, 69, 58), "gray": (142, 142, 147)}
CHECK_EVERY = 2.0                                       # seconds between looking at status.json
WATCH_EVERY = 10.0                                      # seconds between "is the drive still alive?" (launchd's ThrottleInterval is 10 too)
DONT_RESTART = ("logged_out", "not_set_up", "stopped")


def make_icon(dot: str, badge: bool = False):
    """64x64 tray image: the Vaelo glyph on a dark rounded square, with a small status light in the corner."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 61, 61), radius=14, fill=(34, 34, 40, 255))
    try:
        from .setup_app import resource_dir
        g = Image.open(resource_dir() / "img" / "glyph-white.png").convert("RGBA")
        g.thumbnail((40, 40))
        img.alpha_composite(g, ((64 - g.width) // 2, (64 - g.height) // 2 - 2))
    except Exception:
        d.rectangle((20, 20, 44, 44), fill=(255, 255, 255, 255))
    r = 11
    d.ellipse((64 - 2 * r - 1, 64 - 2 * r - 1, 63, 63), fill=COLORS[dot] + (255,), outline=(34, 34, 40, 255), width=3)
    if badge:
        d.ellipse((2, 2, 22, 22), fill=COLORS["red"] + (255,))
    return img


def should_restart(st: dict | None, running: bool, first_check: bool) -> bool:
    """Pure (tested): start the drive again? Never when it is on purpose off (logged out, not set up); and only at the very
    start of the tray, not while 'stopped', so a clean stop is not undone a moment later."""
    if running:
        return False
    state = (st or {}).get("state")
    if state in ("logged_out", "not_set_up"):
        return False
    return first_check or state != "stopped"


def run() -> int:
    from .lock import AlreadyRunning, ProcessLock
    try:
        lock = ProcessLock(paths.MENUBAR_LOCK).acquire()
    except AlreadyRunning:
        return 0                                        # the icon is already there
    import pystray
    from . import service, service_win
    try:
        service_win.TRAY_STOP.unlink()                  # an old "close the icon" request (e.g. from an update) must not close this one
    except FileNotFoundError:
        pass
    try:
        service_win._run_key(service_win.run_command())   # start at login, and keep the entry pointing at where Vaelo really is
    except Exception:
        log.debug("could not set start-at-login", exc_info=True)

    state = {"view": None, "alerted": set(), "rows": [], "child": None, "page": None, "icon_key": None}

    def primary_label() -> str:
        return {"pause": "pause uploads", "resume": "resume uploads", "start": "start the drive",
                "login": "log in again", "setup": "set up vaelo"}.get((state["view"] or View("gray", "", "")).action, "pause uploads")

    def open_page(page: str):
        child = state["child"]
        if child is not None and child.poll() is None:
            if page != state["page"] and {page, state["page"]} <= {"settings", "import"}:
                child.terminate()                       # an ordinary window on another page: swap it
            else:
                return
        state["child"], state["page"] = subprocess.Popen(settings_command(page)), page

    def on_primary(icon, item):
        a = (state["view"] or View("gray", "", "")).action
        note("primary action: " + a)
        if a == "pause":
            paths.PAUSE_PATH.write_text("paused")
        elif a == "resume":
            try:
                paths.PAUSE_PATH.unlink()
            except FileNotFoundError:
                pass
        elif a == "start":
            threading.Thread(target=service.start, daemon=True).start()
        else:
            open_page("loggedout" if a == "login" else "welcome")

    def on_open_drive(icon, item):
        from . import shortcut
        shortcut.open_drive()

    def on_retry(icon, item):
        paths.RETRY_REQUEST.write_text("retry")

    def on_quit(icon, item):
        lock.release()
        icon.stop()

    def build_menu():
        v = state["view"] or View("gray", "starting…", "")
        items = [pystray.MenuItem(f"{v.title}", None, enabled=False),
                 pystray.MenuItem(v.detail or " ", None, enabled=False)]
        if state["rows"]:
            items.append(pystray.Menu.SEPARATOR)
            items += [pystray.MenuItem(r if len(r) <= 60 else r[:59] + "…", None, enabled=False) for r in state["rows"]]
            items.append(pystray.MenuItem("try again now", on_retry))
        items += [pystray.Menu.SEPARATOR,
                  pystray.MenuItem(lambda item: primary_label(), on_primary),
                  pystray.MenuItem("open drive", on_open_drive, default=True),
                  pystray.MenuItem("settings…", lambda i, it: open_page("settings")),
                  pystray.MenuItem("import from telegram…", lambda i, it: open_page("import")),
                  pystray.Menu.SEPARATOR,
                  pystray.MenuItem("quit vaelo", on_quit)]
        return pystray.Menu(*items)

    icon = pystray.Icon("vaelo", make_icon("gray"), "vaelo", build_menu())

    def refresh():
        st = read_status()
        v = summarize(st, paths.DB_PATH.exists(), os.path.exists(paths.PAUSE_PATH))
        state["view"] = v
        rows = problem_rows(st) if v.title == "connected" else []
        alert, state["alerted"] = new_alert(st, state["alerted"])
        key = (v.dot, v.badge, v.title, v.detail, tuple(rows))
        if key != state["icon_key"]:
            state["icon_key"], state["rows"] = key, rows
            icon.icon = make_icon(v.dot, v.badge)
            icon.title = f"vaelo · {v.title}"
            icon.menu = build_menu()
            icon.update_menu()
        if alert:
            note(f"notification: {alert[0]}")
            try:
                icon.notify(alert[1], alert[0])
            except Exception:
                log.debug("notification failed", exc_info=True)

    def loop():
        first, last_watch = True, 0.0
        while icon.visible or first:
            try:
                if service_win.TRAY_STOP.exists():           # logout / uninstall asked the icon to go
                    icon.stop()
                    return
                refresh()
                if time.time() - last_watch >= WATCH_EVERY or first:
                    last_watch = time.time()
                    if paths.DB_PATH.exists() and should_restart(read_status(), service_win.daemon_running(), first):
                        note("starting the drive")
                        service.start()
                first = False
            except Exception:
                log.exception("tray loop")
            time.sleep(CHECK_EVERY)

    def setup(icon_):
        icon_.visible = True
        threading.Thread(target=loop, daemon=True, name="tray-loop").start()

    icon.run(setup)
    lock.release()
    return 0
