import hashlib
import io
import subprocess
import time
from types import SimpleNamespace

import pytest

from tgdrive import fuse_installer as fi

DATA = b"fake pkg bytes" * 5000
SHA = hashlib.sha256(DATA).hexdigest()


class FakeResp(io.BytesIO):
    def __init__(self, data, headers=None):
        super().__init__(data); self.headers = headers if headers is not None else {"Content-Length": str(len(data))}
    def __enter__(self): return self
    def __exit__(self, *a): return False


def run_ok(sig_ok=True, install_rc=0, install_err=""):
    calls = []
    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "pkgutil":
            out = ("Package \"x\":\n   Status: signed by a developer certificate issued by Apple for distribution\n"
                   "   Notarization: trusted by the Apple notary service\n   1. Developer ID Installer: alex fishman (6DY7Z4SVDZ)\n") if sig_ok else "   Status: no signature\n"
            return SimpleNamespace(returncode=0 if sig_ok else 1, stdout=out, stderr="")
        return SimpleNamespace(returncode=install_rc, stdout="", stderr=install_err)
    return run, calls


def make(tmp_path, data=DATA, sha=SHA, run=None, opener=None, lib=None, dry=False):
    run = run or run_ok()[0]
    inst = fi.FuseInstaller(tmp_path / "cache", url="https://example.invalid/x.pkg", sha256=sha, size=len(data),
                            lib=str(lib or tmp_path / "libfuse-t.dylib"), run=run, skip_platform=True, dry_run=dry,
                            opener=opener or (lambda url, timeout=0: FakeResp(data)))
    return inst


def wait(inst, secs=10):
    inst.start()
    t = time.time()
    while time.time() - t < secs:
        p = inst.progress()
        if p["phase"] in ("done", "error"):
            return p
        time.sleep(0.02)
    raise AssertionError("timed out: %s" % inst.progress())


def test_pinned_constants_match_what_we_verified_by_hand():
    assert fi.VERSION == "1.2.9" and fi.SIZE == 25_715_679 and fi.TEAM_ID == "6DY7Z4SVDZ"
    assert fi.SHA256 == "a1b893740ded8ea034f1acc522ded1144f4a567a1f416daef8c1441cf2662f7f"
    assert fi.URL.startswith("https://github.com/macos-fuse-t/fuse-t/releases/download/1.2.9/")


def test_happy_path_downloads_verifies_installs(tmp_path):
    lib = tmp_path / "libfuse-t.dylib"
    run, calls = run_ok()
    def run_and_create(cmd, **kw):
        r = run(cmd, **kw)
        if cmd[0] == "osascript": lib.write_text("x")             # the real installer would create the library
        return r
    p = wait(make(tmp_path, run=run_and_create, lib=lib))
    assert p["phase"] == "done" and p["message"] == ""
    assert [c[0] for c in calls] == ["pkgutil", "osascript"]
    script = calls[1][2]
    assert "/usr/sbin/installer -pkg" in script and "with administrator privileges" in script and "quoted form of" in script


def test_progress_reports_megabytes(tmp_path):
    seen = []
    inst = make(tmp_path, dry=True)
    inst.start()
    while inst.progress()["phase"] not in ("done", "error"):
        seen.append(inst.progress()["done"]); time.sleep(0.001)
    assert inst.progress()["done"] == pytest.approx(len(DATA) / 1e6)


def test_hash_mismatch_deletes_the_file_and_refuses(tmp_path):
    p = wait(make(tmp_path, sha="0" * 64))
    assert p["phase"] == "error" and "safety check" in p["message"]
    assert not list((tmp_path / "cache").glob("*.pkg"))


def test_bad_signature_is_refused_and_nothing_is_installed(tmp_path):
    run, calls = run_ok(sig_ok=False)
    p = wait(make(tmp_path, run=run))
    assert p["phase"] == "error" and "signed" in p["message"]
    assert [c[0] for c in calls] == ["pkgutil"]                       # never reached the admin dialog


def test_signature_from_a_different_team_is_refused(tmp_path):
    def run(cmd, **kw):
        return SimpleNamespace(returncode=0, stderr="", stdout="Status: signed by a developer certificate issued by Apple for distribution\nNotarization: trusted\n(ABCDE12345)")
    assert wait(make(tmp_path, run=run))["phase"] == "error"


def test_user_cancelling_the_password_dialog_is_friendly(tmp_path):
    run, _ = run_ok(install_rc=1, install_err="execution error: User canceled. (-128)")
    p = wait(make(tmp_path, run=run))
    assert p["phase"] == "error" and "closed the password window" in p["message"]


def test_installer_failure_and_missing_library(tmp_path):
    run, _ = run_ok(install_rc=1, install_err="installer: some failure")
    assert "didn't finish" in wait(make(tmp_path, run=run))["message"]
    p = wait(make(tmp_path / "b", run=run_ok()[0]))                    # installer 'succeeds' but no library appears
    assert p["phase"] == "error" and "isn't there" in p["message"]


def test_network_failure_is_friendly_and_leaves_no_partial_file(tmp_path):
    def boom(url, timeout=0): raise OSError("no route")
    p = wait(make(tmp_path, opener=boom))
    assert p["phase"] == "error" and "internet connection" in p["message"]
    class Breaking(FakeResp):
        def read(self, n=-1):
            if self.tell() > 100_000: raise OSError("connection reset")
            return super().read(n)
    p = wait(make(tmp_path / "c", opener=lambda url, timeout=0: Breaking(DATA)))
    assert p["phase"] == "error" and not list((tmp_path / "c" / "cache").glob("*.part"))


def test_an_intact_earlier_download_is_reused(tmp_path):
    (tmp_path / "cache").mkdir(); (tmp_path / "cache" / f"fuse-t-{fi.VERSION}.pkg").write_bytes(DATA)
    def no_network(url, timeout=0): raise AssertionError("should not download again")
    assert wait(make(tmp_path, opener=no_network, dry=True))["phase"] == "done"


def test_start_twice_does_not_run_two_installs(tmp_path):
    slow = lambda url, timeout=0: (time.sleep(0.3), FakeResp(DATA))[1]
    inst = make(tmp_path, opener=slow, dry=True)
    assert inst.start() is True and inst.start() is False
    wait(inst)


def test_platform_checks(monkeypatch):
    monkeypatch.setattr(fi.platform, "mac_ver", lambda: ("12.7", ("", "", ""), "")); monkeypatch.setattr(fi.platform, "machine", lambda: "arm64")
    with pytest.raises(fi.InstallError, match="macOS 13"): fi.check_platform()
    monkeypatch.setattr(fi.platform, "mac_ver", lambda: ("15.8.1", ("", "", ""), "")); monkeypatch.setattr(fi.platform, "machine", lambda: "x86_64")
    with pytest.raises(fi.InstallError, match="apple silicon"): fi.check_platform()
    monkeypatch.setattr(fi.platform, "machine", lambda: "arm64"); fi.check_platform()


def test_applescript_string_escaping():
    assert fi._applescript_str('a"b\\c') == '"a\\"b\\\\c"'
