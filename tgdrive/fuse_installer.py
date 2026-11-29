"""Install the FUSE-T drive component from inside the app - no Terminal, no manual download.

Downloads the pinned official release from the author's GitHub (we do not redistribute it), verifies the SHA-256
and Apple's signature + notarization, then installs it through ONE native macOS password dialog. We never see the
password. Every user-visible message is plain, lowercase and says what to do next.
"""
import hashlib
import logging
import os
import platform
import re
import subprocess
import threading
import urllib.request
from pathlib import Path

log = logging.getLogger("fuse_installer")

VERSION = "1.2.9"
URL = f"https://github.com/macos-fuse-t/fuse-t/releases/download/{VERSION}/fuse-t-macos-installer-{VERSION}.pkg"
SHA256 = "a1b893740ded8ea034f1acc522ded1144f4a567a1f416daef8c1441cf2662f7f"
SIZE = 25_715_679
TEAM_ID = "6DY7Z4SVDZ"                        # Developer ID Installer: alex fishman
LIB = "/usr/local/lib/libfuse-t.dylib"
PROMPT = "vaelo needs to install its drive component."


class InstallError(Exception):
    """message is safe to show the user."""


def is_installed(lib: str = LIB) -> bool:
    return os.path.exists(lib)


def check_platform() -> None:
    ver = platform.mac_ver()[0]
    try:
        major = int(ver.split(".")[0])
    except ValueError:
        raise InstallError("vaelo only works on a mac.")
    if major < 13:
        raise InstallError(f"vaelo needs macOS 13 or newer (this mac has {ver}). update macOS and try again.")
    if platform.machine() != "arm64":
        raise InstallError("this version of vaelo runs on macs with apple silicon (m1 or newer).")


class FuseInstaller:
    def __init__(self, cache_dir, *, url=URL, sha256=SHA256, size=SIZE, lib=LIB, team=TEAM_ID,
                 opener=urllib.request.urlopen, run=subprocess.run, skip_platform=False, dry_run=False):
        self.cache_dir = Path(cache_dir)
        self.url, self.sha256, self.size, self.lib, self.team = url, sha256, size, lib, team
        self._open, self._run_cmd, self.skip_platform, self.dry_run = opener, run, skip_platform, dry_run
        self._mu = threading.Lock()
        self._thread = None
        self._state = dict(phase="idle", done=0.0, total=size / 1e6, message="")

    # ---------- state for the UI ----------
    def progress(self) -> dict:
        with self._mu:
            return dict(self._state)

    def _set(self, **kw) -> None:
        with self._mu:
            self._state.update(kw)

    def start(self) -> bool:
        with self._mu:
            if self._thread and self._thread.is_alive():
                return False
            self._state = dict(phase="downloading", done=0.0, total=self.size / 1e6, message="")
            self._thread = threading.Thread(target=self._main, daemon=True, name="fuse-installer")
        self._thread.start()
        return True

    def _main(self) -> None:
        try:
            if not self.skip_platform:
                check_platform()
            pkg = self._download()
            self._set(phase="verifying", done=self.size / 1e6)
            self._verify_hash(pkg)
            self._verify_signature(pkg)
            if self.dry_run:
                self._set(phase="done", message="dry run: verified, not installed")
                return
            self._set(phase="installing")
            self._install(pkg)
            if not is_installed(self.lib):
                raise InstallError("the install finished but the component isn't there. please try again.")
            self._set(phase="done")
        except InstallError as e:
            log.warning("fuse-t install failed: %s", e)
            self._set(phase="error", message=str(e))
        except Exception as e:
            log.exception("fuse-t install crashed")
            self._set(phase="error", message=f"something went wrong ({type(e).__name__}). please try again.")

    # ---------- steps ----------
    def _download(self) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        final = self.cache_dir / f"fuse-t-{VERSION}.pkg"
        if final.exists():
            try:
                if self._sha(final) == self.sha256:
                    return final                              # already downloaded and intact
            except OSError:
                pass
            final.unlink(missing_ok=True)
        part = final.with_suffix(".pkg.part")
        try:
            with self._open(self.url, timeout=30) as r, open(part, "wb") as f:
                total = int(r.headers.get("Content-Length") or self.size)
                self._set(total=total / 1e6)
                got = 0
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    self._set(done=got / 1e6)
        except OSError as e:                                  # includes URLError, timeouts
            part.unlink(missing_ok=True)
            raise InstallError("couldn't download the component. check your internet connection and try again.") from e
        os.replace(part, final)
        return final

    @staticmethod
    def _sha(path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()

    def _verify_hash(self, pkg: Path) -> None:
        if self._sha(pkg) != self.sha256:
            pkg.unlink(missing_ok=True)
            raise InstallError("the download didn't pass its safety check, so it was deleted. please try again.")

    def _verify_signature(self, pkg: Path) -> None:
        r = self._run_cmd(["pkgutil", "--check-signature", str(pkg)], capture_output=True, text=True, timeout=60)
        out = (r.stdout or "") + (r.stderr or "")
        ok = (r.returncode == 0 and f"({self.team})" in out and "Notarization: trusted" in out
              and "signed by a developer certificate issued by Apple" in out)
        if not ok:
            pkg.unlink(missing_ok=True)
            raise InstallError("the component isn't signed by its author, so vaelo won't install it. please try again later.")

    def _install(self, pkg: Path) -> None:
        # ONE native macOS password dialog (Touch ID works). The path comes from our own cache folder, and
        # AppleScript's `quoted form of` makes it safe for the shell.
        script = (f'do shell script "/usr/sbin/installer -pkg " & quoted form of {_applescript_str(str(pkg))} & " -target /" '
                  f'with administrator privileges with prompt {_applescript_str(PROMPT)}')
        r = self._run_cmd(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            err = (r.stderr or "") + (r.stdout or "")
            if "-128" in err or "User canceled" in err:
                raise InstallError("you closed the password window. press try again when you're ready.")
            log.error("installer failed: %s", err.strip()[:300])
            raise InstallError("the install didn't finish. press try again.")


def _applescript_str(s: str) -> str:
    return '"' + re.sub(r'(["\\])', r"\\\1", s) + '"'
