"""Vaelo - an encrypted Finder drive on your own Telegram account."""
__version__ = "0.1.0"


import sys as _sys

if _sys.platform == "win32":
    # Windows refuses to replace a file that another program has open at that very moment (a window reading status.json,
    # a virus scanner, the search indexer). macOS just replaces it. So on Windows, try again for a moment before failing.
    import os as _os
    import time as _time

    _real_replace = _os.replace

    def _replace(src, dst, *a, **k):
        for i in range(40):
            try:
                return _real_replace(src, dst, *a, **k)
            except PermissionError:
                if i == 39:
                    raise
                _time.sleep(0.05)

    _os.replace = _replace

    _real_unlink = _os.unlink

    def _unlink(path, *a, **k):                         # same for deleting a file that something still has open for a moment
        for i in range(40):
            try:
                return _real_unlink(path, *a, **k)
            except PermissionError:
                if i == 39:
                    raise
                _time.sleep(0.05)

    _os.unlink = _os.remove = _unlink
