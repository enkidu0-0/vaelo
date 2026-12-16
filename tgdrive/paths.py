"""Every folder and file location in one place. Importing this module creates nothing; call ensure_dirs()."""
import os
from pathlib import Path

HOME = Path.home()
def _dev() -> bool:
    if os.environ.get("TGDRIVE_DEV") == "1":
        return True
    try:                                                   # a dev build of the .app bakes this flag in (tools/build_app.py)
        from . import _build_flags
        return bool(_build_flags.DEV)
    except ImportError:
        return False


DEV = _dev()      # dev mode: separate folders, mount point and Keychain service
# What users can see is Vaelo. Dev builds keep their old data folder names so existing dev data keeps working.
_DATA = "TGDrive-dev" if DEV else "Vaelo"
_MOUNT = "Vaelo-dev" if DEV else "Vaelo"
APP_SUPPORT = HOME / "Library" / "Application Support" / _DATA
DB_PATH = APP_SUPPORT / "drive.db"
STAGING_DIR = APP_SUPPORT / "staging"
LOCAL_DIR = APP_SUPPORT / "local"          # .DS_Store, ._* junk that is never uploaded
STATUS_PATH = APP_SUPPORT / "status.json"
LOG_DIR = HOME / "Library" / "Logs" / _DATA
CACHE_DIR = HOME / "Library" / "Caches" / _DATA / "chunks"
MOUNT_POINT = HOME / _MOUNT
LAUNCH_AGENT = HOME / "Library" / "LaunchAgents" / ("app.vaelo.daemon.dev.plist" if DEV else "app.vaelo.daemon.plist")
PAUSE_PATH = APP_SUPPORT / "uploads.paused"       # exists = uploads are paused (the menu-bar app creates/removes it)
RETRY_REQUEST = APP_SUPPORT / "uploads.retry"       # menu bar "try again now" -> the uploader forgets its failures
PURGE_REQUEST = APP_SUPPORT / "purge.request.json"   # the settings window asks the daemon (the only Telegram process) to delete
PURGE_RESULT = APP_SUPPORT / "purge.result.json"
VERIFY_REQUEST = APP_SUPPORT / "verify.request.json"   # settings "verify backup" -> the daemon
VERIFY_RESULT = APP_SUPPORT / "verify.result.json"
VERSIONS_REQUEST = APP_SUPPORT / "versions.request.json"   # previous-versions window -> the daemon (open / restore / save a copy)
VERSIONS_RESULT = APP_SUPPORT / "versions.result.json"
VERSIONS_OPEN_DIR = HOME / "Library" / "Caches" / _DATA / "versions"   # read-only copies of earlier versions, opened to look at
IMPORT_REQUEST = APP_SUPPORT / "import.request.json"   # import window -> the daemon: list chats / count one chat
IMPORT_RESULT = APP_SUPPORT / "import.result.json"
IMPORT_JOB = APP_SUPPORT / "import.job.json"             # what to import; stays until finished, so a restart carries on
IMPORT_STATUS = APP_SUPPORT / "import.status.json"
IMPORT_CANCEL = APP_SUPPORT / "import.cancel"
MENUBAR_LOCK = APP_SUPPORT / "menubar.lock"     # one menu-bar app at a time
MENUBAR_AGENT = HOME / "Library" / "LaunchAgents" / ("app.vaelo.menubar.dev.plist" if DEV else "app.vaelo.menubar.plist")
# Native Finder drive (File Provider extension): the extension reaches the engine through this socket. It lives in the app's own
# support folder; the extension's sandbox is told it may connect to exactly this path (spike/fileprovider/ext.entitlements).
FP_SOCKET = APP_SUPPORT / "fp.sock"
LOCK_PATH = APP_SUPPORT / "telegram.lock"       # whoever talks to Telegram holds this (one process per session)


def ensure_dirs() -> None:
    for d in (APP_SUPPORT, STAGING_DIR, LOCAL_DIR, LOG_DIR, CACHE_DIR, MOUNT_POINT):
        d.mkdir(parents=True, exist_ok=True)
    for d in (APP_SUPPORT, STAGING_DIR, LOCAL_DIR):   # file names and staged plaintext are private
        os.chmod(d, 0o700)
