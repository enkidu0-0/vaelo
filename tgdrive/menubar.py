"""The menu-bar app (design screen 10): a small cloud icon; its menu shows how the drive is doing and a few actions.

summarize() is plain Python (unit-tested). run() builds the native macOS menu with PyObjC (already installed for the
setup window), so dark mode, highlights and the icon tint are all handled by macOS. The drive itself never depends on
this app: "quit vaelo" only removes the icon, uploads and Finder keep working.
"""
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import paths

STALE_AFTER = 12.0                                      # status.json is rewritten every 2 s by the daemon


@dataclass
class View:
    dot: str                                            # green | amber | red | gray
    title: str
    detail: str
    progress: float | None = None                       # 0..1 when something is uploading
    action: str = "pause"                               # pause | resume | login | start | setup
    badge: bool = False                                 # show a "!" next to the icon


def _files(n: int) -> str:
    return f"{n} file" + ("" if n == 1 else "s")


def read_status(path=None):
    try:
        return json.loads(open(path or paths.STATUS_PATH).read())
    except (OSError, ValueError):
        return None


def summarize(st: dict | None, set_up: bool, paused_flag: bool = False, now: float | None = None) -> View:
    now = time.time() if now is None else now
    if not set_up:
        return View("gray", "not set up yet", "create your drive to start", action="setup")
    state = (st or {}).get("state")
    if state == "logged_out":
        return View("red", "logged out", "log in again to reconnect", action="login", badge=True)
    if not st or now - st.get("updated", 0) > STALE_AFTER or state in ("stopped", "not_set_up"):
        return View("gray", "drive is off", "start it to use your files", action="start")
    if state == "error":
        return View("red", "problem", (st.get("message") or "see the log for details")[:40], action="start", badge=True)
    if state != "mounted" and state != "uploading":
        return View("gray", "starting…", "just a moment", action="pause")
    queued = int(st.get("queued", 0) or 0)
    ups = st.get("uploads") or []
    paused = paused_flag or bool(st.get("paused"))
    if paused:
        waiting = f"{_files(queued)} waiting" if queued else "nothing waiting"
        return View("amber", "uploads paused", waiting, action="resume")
    if ups:
        pct = sum(u.get("percent", 0) for u in ups) / len(ups)
        n = max(queued, len(ups))
        return View("green", "connected", f"uploading {_files(n)} · {int(pct)}%", progress=pct / 100)
    if queued:
        return View("green", "connected", f"{_files(queued)} waiting to upload")
    bad = st.get("problems") or []
    if bad:
        return View("amber", "connected", f"{_files(len(bad))} couldn't upload", badge=True)
    return View("green", "connected", "everything is uploaded")


PROBLEM_ROWS = 5                                        # files listed in the menu; the rest become "and N more"


def problem_rows(st: dict | None, limit: int = PROBLEM_ROWS) -> list[str]:
    """Menu lines for files that couldn't upload: "photo.jpg · why"."""
    bad = (st or {}).get("problems") or []
    rows = [f"{p.get('name') or 'a file'} · {p.get('error') or 'couldn\'t upload'}" for p in bad[:limit]]
    if len(bad) > limit:
        rows.append(f"and {_files(len(bad) - limit)} more")
    return rows


def new_alert(st: dict | None, seen: set) -> tuple[tuple[str, str] | None, set]:
    """(title, body) for a notification about problems not alerted yet, or None; plus the updated `seen`.
    A problem counts as new when its file or its reason is new. Problems that went away are forgotten, so they alert
    again if they come back."""
    bad = (st or {}).get("problems") or []
    now = {(p.get("id"), p.get("error")) for p in bad}
    fresh = [p for p in bad if (p.get("id"), p.get("error")) not in seen]
    if not fresh:
        return None, now
    if len(fresh) == 1:
        p = fresh[0]
        return (f"{p.get('name') or 'a file'} couldn't upload", p.get("error") or "it's still safe on this mac."), now
    return (f"{_files(len(fresh))} couldn't upload", "open the vaelo menu to see why. they're still safe on this mac."), now


def note(msg: str) -> None:
    """One line in menubar.err.log per click - this app has no window to show what it did."""
    print(time.strftime("%H:%M:%S"), "menubar:", msg, file=sys.stderr, flush=True)


def settings_command(page: str) -> list[str]:
    from . import service
    return service.program_args("setup", "--page", page)


# ----------------------------------------------------------------------------------------------- AppKit part
def run(selftest: bool = False, snapshot_dir: str | None = None) -> int:
    from .lock import AlreadyRunning, ProcessLock
    try:
        lock = ProcessLock(paths.MENUBAR_LOCK).acquire()
    except AlreadyRunning:
        return 0                                         # the icon is already there
    import objc
    from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSBezierPath, NSColor, NSFont, NSImage,
                        NSMenu, NSMenuItem, NSProgressIndicator, NSRunningApplication, NSStatusBar, NSTextField,
                        NSVariableStatusItemLength, NSView)
    from Foundation import NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer
    try:                                                 # deprecated but still delivered, and needs no code signing / permission prompt
        from Foundation import NSUserNotification, NSUserNotificationCenter
    except ImportError:
        NSUserNotification = NSUserNotificationCenter = None

    DOTS = {"green": NSColor.systemGreenColor, "amber": NSColor.systemOrangeColor, "red": NSColor.systemRedColor,
            "gray": NSColor.tertiaryLabelColor}
    W = 300.0

    def glyph(name):
        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
        return img

    def label(text, size, weight_bold=False, secondary=False):
        t = NSTextField.labelWithString_(text)
        t.setFont_(NSFont.systemFontOfSize_weight_(size, 0.4 if weight_bold else 0.0))
        t.setTextColor_(NSColor.secondaryLabelColor() if secondary else NSColor.labelColor())
        return t

    class Dot(NSView):
        color = None

        def drawRect_(self, rect):
            (self.color or NSColor.grayColor()).setFill()
            NSBezierPath.bezierPathWithOvalInRect_(self.bounds()).fill()

    class Header:
        """Status block at the top of the menu: coloured dot + title, a detail line and a thin progress bar."""

        def __init__(self):
            self.view = NSView.alloc().initWithFrame_(((0, 0), (W, 70)))
            self.dot = Dot.alloc().initWithFrame_(((16, 0), (9, 9)))
            self.title = label("", 13, True)
            self.detail = label("", 13, secondary=True)
            self.bar = NSProgressIndicator.alloc().initWithFrame_(((16, 0), (W - 32, 6)))
            self.bar.setIndeterminate_(False)
            self.bar.setMinValue_(0.0)
            self.bar.setMaxValue_(1.0)
            for v in (self.dot, self.title, self.detail, self.bar):
                self.view.addSubview_(v)

        def update(self, v: View):
            h = 70 if v.progress is not None else 58
            self.view.setFrameSize_((W, h))
            self.dot.color = DOTS[v.dot]()
            self.dot.setNeedsDisplay_(True)
            self.title.setStringValue_(v.title)
            self.detail.setStringValue_(v.detail)
            self.title.sizeToFit()
            self.detail.sizeToFit()
            self.detail.setLineBreakMode_(4)                                  # truncate with … instead of running off the menu
            self.detail.setFrameSize_((min(self.detail.frame().size.width, W - 32), self.detail.frame().size.height))
            self.title.setFrameOrigin_((33, h - 12 - self.title.frame().size.height))
            self.dot.setFrameOrigin_((17, h - 12 - self.title.frame().size.height + 4.5))
            self.detail.setFrameOrigin_((16, h - 12 - self.title.frame().size.height - 5 - self.detail.frame().size.height))
            self.bar.setHidden_(v.progress is None)
            if v.progress is not None:
                self.bar.setDoubleValue_(v.progress)
                self.bar.setFrameOrigin_((16, 10))

    ROW_ICONS = {"pause": ("pause.circle", "pause uploads"), "resume": ("play.circle", "resume uploads"),
                 "login": ("person.crop.circle", "log in again…"), "start": ("power.circle", "start the drive"),
                 "setup": ("sparkles", "set up vaelo…")}

    class Controller(NSObject):
        def initWithMenu_(self, menu):
            self = objc.super(Controller, self).init()
            self.menu, self.view, self.child, self.page = menu, None, None, None
            self.problem_items, self.rows, self.alerted = [], [], set()
            return self

        # --- keep what's shown in sync with status.json
        def refresh_(self, _timer=None):
            # never read the Keychain here (it runs every 2 s and could pop up macOS password dialogs): the database file is enough
            st = read_status()
            v = summarize(st, paths.DB_PATH.exists(), os.path.exists(paths.PAUSE_PATH))
            self.view = v
            self.showProblems_(problem_rows(st) if v.title == "connected" else [])
            alert, self.alerted = new_alert(st, self.alerted)
            if alert:
                self.notify_(alert)
            self.header.update(v)
            sym, title = ROW_ICONS[v.action]
            self.primary.setTitle_(title)
            self.primary.setImage_(glyph(sym))
            self.item.button().setTitle_(" !" if v.badge else "")

        def showProblems_(self, rows):
            """Files that couldn't upload, listed under the status block, plus "try again now"."""
            if rows == self.rows:
                return
            self.rows = rows
            for it in self.problem_items:
                self.menu.removeItem_(it)
            self.problem_items = []
            if not rows:
                return
            at = 2                                                             # after the status block and its separator
            for r in rows:
                it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(r if len(r) <= 60 else r[:59] + "…", None, "")
                it.setEnabled_(False)
                it.setToolTip_(r)
                self.menu.insertItem_atIndex_(it, at); at += 1
                self.problem_items.append(it)
            retry = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("try again now", "retry:", "")
            retry.setTarget_(self)
            retry.setImage_(glyph("arrow.clockwise"))
            self.menu.insertItem_atIndex_(retry, at); at += 1
            sep = NSMenuItem.separatorItem()
            self.menu.insertItem_atIndex_(sep, at)
            self.problem_items += [retry, sep]

        def notify_(self, alert):
            title, body = alert
            note(f"notification: {title}")
            if NSUserNotificationCenter is None:
                return
            n = NSUserNotification.alloc().init()
            n.setTitle_(title)
            n.setInformativeText_(body)
            NSUserNotificationCenter.defaultUserNotificationCenter().deliverNotification_(n)

        def retry_(self, _s):
            note("try again now")
            paths.RETRY_REQUEST.write_text("retry")

        def menuWillOpen_(self, menu):
            self.refresh_(None)

        # --- actions
        def openDrive_(self, _s):
            note("open drive")
            from . import shortcut
            shortcut.open_drive()                                              # see its docstring: never `open` the mount path directly

        def primary_(self, _s):
            a = self.view.action if self.view else "pause"
            note("primary action: " + a)
            if a == "pause":
                paths.PAUSE_PATH.write_text("paused")
            elif a == "resume":
                try:
                    paths.PAUSE_PATH.unlink()
                except FileNotFoundError:
                    pass
            elif a == "start":
                from . import service
                subprocess.Popen(service.program_args("cli", "service", "reinstall"))
            else:
                self.openPage_("loggedout" if a == "login" else "welcome")
            self.refresh_(None)

        def settings_(self, _s):
            note("settings")
            self.openPage_("settings")

        def importFiles_(self, _s):
            note("import")
            self.openPage_("import")

        def openPage_(self, page):
            if self.child is not None and self.child.poll() is None:          # already open: bring it to the front
                if page != self.page and {page, self.page} <= {"settings", "import"}:
                    self.child.terminate()                                   # an ordinary window on another page: swap it
                    self.child, self.page = subprocess.Popen(settings_command(page)), page
                    return
                app = NSRunningApplication.runningApplicationWithProcessIdentifier_(self.child.pid)
                if app is not None:
                    app.activateWithOptions_(2)
                return
            self.child, self.page = subprocess.Popen(settings_command(page)), page

        def quit_(self, _s):
            lock.release()
            NSApplication.sharedApplication().terminate_(None)

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)             # no Dock icon
    menu = NSMenu.alloc().init()
    menu.setAutoenablesItems_(False)
    ctl = Controller.alloc().initWithMenu_(menu)
    menu.setDelegate_(ctl)
    ctl.header = Header()
    head = NSMenuItem.alloc().init()
    head.setView_(ctl.header.view)
    menu.addItem_(head)
    menu.addItem_(NSMenuItem.separatorItem())

    def row(title, sym, sel):
        it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, sel, "")
        it.setTarget_(ctl)
        it.setImage_(glyph(sym))
        menu.addItem_(it)
        return it
    row("open drive", "folder", "openDrive:")
    ctl.primary = row("pause uploads", "pause.circle", "primary:")
    row("settings…", "gearshape", "settings:")
    row("import from telegram…", "square.and.arrow.down", "importFiles:")
    menu.addItem_(NSMenuItem.separatorItem())
    row("quit vaelo", "power", "quit:")

    ctl.item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
    ctl.item.setMenu_(menu)
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    icon = NSImage.alloc().initWithContentsOfFile_(str(base / "tgdrive" / "ui" / "img" / "menubarTemplate@2x.png"))
    if icon is not None:
        icon.setSize_((22, 16))
        icon.setTemplate_(True)
        ctl.item.button().setImage_(icon)
    else:
        ctl.item.button().setTitle_("vaelo")
    ctl.item.button().setImagePosition_(2)                                       # image left of the "!" badge
    ctl.refresh_(None)
    timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(2.0, ctl, "refresh:", None, True)
    NSRunLoop.mainRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)       # also ticks while the menu is open
    if snapshot_dir:                                                             # dev: draw the status block for sample states
        from AppKit import NSBitmapImageRep, NSPNGFileType
        samples = {"idle": View("green", "connected", "everything is uploaded"),
                   "uploading": View("green", "connected", "uploading 2 files · 42%", progress=0.42),
                   "paused": View("amber", "uploads paused", "3 files waiting", action="resume"),
                   "loggedout": View("red", "logged out", "log in again to reconnect", action="login", badge=True),
                   "error": View("red", "problem", "a very long message from the drive that must not run off the menu edge", action="start", badge=True),
                   "off": View("gray", "drive is off", "start it to use your files", action="start")}
        for name, v in samples.items():
            ctl.header.update(v)
            view = ctl.header.view
            if os.environ.get('TGDRIVE_MENU_DEBUG'):
                for lab in (ctl.header.title, ctl.header.detail):
                    print(name, repr(lab.stringValue()), lab.frame(), lab.textColor(), lab.isHidden(), file=sys.stderr)
            view.setFrameOrigin_((0, 0))
            rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
            view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
            rep.representationUsingType_properties_(NSPNGFileType, None).writeToFile_atomically_(f"{snapshot_dir}/header-{name}.png", True)
        return 0
    if selftest:                                                                 # tests: everything built, don't loop
        return 0
    app.run()
    return 0
