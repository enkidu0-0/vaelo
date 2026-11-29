"""macOS Keychain access. Named keystore (NOT secrets.py: that would hide Python's own `secrets` module).

Items (service "Vaelo"): session, master_key (hex), group_id, group_hash, account_id.
Tests use a different SERVICE so they never touch real data.
"""
import json
import logging
import os
import sys

import keyring
import keyring.errors

from . import paths
from .config import KEYCHAIN_SERVICE

SERVICE = KEYCHAIN_SERVICE
REQUIRED = ("session", "master_key", "group_id", "group_hash")


# DEV BUILDS OF THE .app ONLY: keep the secrets in a private file instead of the Keychain. Every rebuild of an unsigned dev
# app looks like a new program to macOS, which then asks for the Mac password again. Released apps (signed) and every
# non-packaged run (tests, dev scripts) use the real Keychain.
USE_FILE = paths.DEV and bool(getattr(sys, "frozen", False))
FILE = paths.APP_SUPPORT / "dev-secrets.json"


def _file_read() -> dict:
    try:
        return json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {}


def _file_write(d: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(tmp, FILE)


log = logging.getLogger("keystore")
blocked = False          # True after macOS refused access (e.g. the user clicked "deny", or no dialog could be shown)


def get(name: str, service: str | None = None):
    """The stored value, or None. A refusal from macOS is logged and reported as 'not there' instead of crashing the
    app (the setup window then says what to do); `blocked` tells callers it was a refusal, not an empty Keychain."""
    global blocked
    if USE_FILE:
        return _file_read().get(f"{service or SERVICE}/{name}")
    try:
        return keyring.get_password(service or SERVICE, name)
    except keyring.errors.KeyringError as e:
        blocked = True
        log.warning("keychain access refused for %s: %s", name, e)
        return None


def put(name: str, value: str, service: str | None = None) -> None:
    if USE_FILE:
        d = _file_read()
        d[f"{service or SERVICE}/{name}"] = value
        return _file_write(d)
    keyring.set_password(service or SERVICE, name, value)


def delete(name: str, service: str | None = None) -> None:
    if USE_FILE:
        d = _file_read()
        if d.pop(f"{service or SERVICE}/{name}", None) is not None:
            _file_write(d)
        return
    try:
        keyring.delete_password(service or SERVICE, name)
    except keyring.errors.PasswordDeleteError:
        pass


def is_set_up(service: str | None = None) -> bool:
    return all(get(k, service) for k in REQUIRED)
