"""Windows check (run by CI): the tray icon program starts, stays up, and closes when asked the way logout / uninstall ask it.

    python tools/windows_tray_check.py

Uses a temporary %LOCALAPPDATA%. It does add the start-at-login entry of the user running it, and removes it again."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="vaelo-tray-check-")
os.environ["TGDRIVE_DEV"] = "1"
sys.path.insert(0, str(ROOT))


def check(ok: bool, what: str, log=None) -> None:
    print(("ok    " if ok else "FAIL  ") + what, flush=True)
    if not ok:
        if log:
            print(Path(log).read_text(errors="replace")[-2500:], flush=True)
        raise SystemExit(1)


def main() -> int:
    from tgdrive import paths, service_win
    paths.ensure_dirs()
    log = Path(os.environ["LOCALAPPDATA"]) / "tray.log"
    proc = subprocess.Popen([sys.executable, "-c", "import sys; from tgdrive import tray_win; sys.exit(tray_win.run())"],
                            cwd=ROOT, stdout=open(log, "wb"), stderr=subprocess.STDOUT)
    try:
        time.sleep(10)
        check(proc.poll() is None, f"the tray program is still running after 10 s (exit {proc.poll()})", log)
        check(service_win.tray_running(), "it holds the one-icon-at-a-time lock", log)
        service_win.remove_menubar()                              # what logout and uninstall do
        try:
            code = proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            code = None
        check(code == 0, f"it closes when asked (exit {code})", log)
        check("Traceback" not in log.read_text(errors="replace"), "no errors while it ran", log)
        check(not service_win.tray_running(), "the lock is free again")
    finally:
        if proc.poll() is None:
            proc.kill()
        service_win._run_key(None)
    print("RESULT: all steps held")
    return 0


if __name__ == "__main__":
    sys.exit(main())
