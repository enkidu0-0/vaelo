import subprocess
import uuid

import pytest

from tgdrive import keystore

TEST_SERVICE = "TGDrive-test-" + uuid.uuid4().hex[:8]


@pytest.fixture(autouse=True)
def cleanup():
    yield
    for k in (*keystore.REQUIRED, "account_id", "x"):
        keystore.delete(k, TEST_SERVICE)


def test_put_get_delete():
    assert keystore.get("x", TEST_SERVICE) is None
    keystore.put("x", "hello", TEST_SERVICE)
    assert keystore.get("x", TEST_SERVICE) == "hello"
    keystore.delete("x", TEST_SERVICE)
    assert keystore.get("x", TEST_SERVICE) is None
    keystore.delete("x", TEST_SERVICE)          # deleting a missing item must not raise


def test_visible_to_macos_keychain():
    keystore.put("x", "v", TEST_SERVICE)
    r = subprocess.run(["security", "find-generic-password", "-s", TEST_SERVICE, "-a", "x"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_is_set_up_needs_all_items():
    assert not keystore.is_set_up(TEST_SERVICE)
    for k in keystore.REQUIRED[:-1]:
        keystore.put(k, "1", TEST_SERVICE)
    assert not keystore.is_set_up(TEST_SERVICE)
    keystore.put(keystore.REQUIRED[-1], "1", TEST_SERVICE)
    assert keystore.is_set_up(TEST_SERVICE)


def test_dev_file_store_roundtrip_and_permissions(tmp_path, monkeypatch):
    import os
    import sys
    from tgdrive import keystore
    monkeypatch.setattr(keystore, "USE_FILE", True)
    monkeypatch.setattr(keystore, "FILE", tmp_path / "dev-secrets.json")
    assert keystore.get("session", "svc") is None
    keystore.put("session", "abc", "svc")
    keystore.put("master_key", "00ff", "svc")
    assert keystore.get("session", "svc") == "abc" and keystore.get("session", "other") is None
    if sys.platform != "win32":                      # Windows has no Unix permission bits
        assert oct(os.stat(tmp_path / "dev-secrets.json").st_mode & 0o777) == "0o600"
    keystore.delete("session", "svc")
    keystore.delete("session", "svc")                    # deleting twice is fine
    assert keystore.get("session", "svc") is None and keystore.get("master_key", "svc") == "00ff"
