import inspect
import os
import sys

import pytest

if sys.platform != "win32":
    os.environ.setdefault("FUSE_LIBRARY_PATH", "/usr/local/lib/libfuse-t.dylib")   # mfusepy reads this at import (on Windows it finds WinFsp itself)

MAC_ONLY_MODULES = {"test_fpserver", "test_nativedrive"}                       # Finder extension socket + File Provider helper
MAC_ONLY_WORDS = ("launchctl", "AppKit", "getuid", "AF_UNIX", "/usr/bin/open", "plistlib", "mount_listed", "pyobjc", "macos_keychain", "AppTranslocation", "service.install", "service.start", "service.remove")


def pytest_collection_modifyitems(config, items):
    """On Windows, skip the tests that exercise macOS-only code (launchd, Finder extension, AppKit) and say why."""
    if sys.platform != "win32":
        return
    skip = pytest.mark.skip(reason="macOS-only code path")
    for item in items:
        if item.module.__name__.rsplit(".", 1)[-1] in MAC_ONLY_MODULES:
            item.add_marker(skip)
            continue
        try:
            src = inspect.getsource(item.function)
        except (OSError, TypeError):
            continue
        if any(w in src for w in MAC_ONLY_WORDS):
            item.add_marker(skip)
