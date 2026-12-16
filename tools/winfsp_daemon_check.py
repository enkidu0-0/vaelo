"""Windows check (run by CI): the REAL background drive process (daemon.run) with a fake Telegram, started and stopped the way
the tray and the uninstaller do it. Proves on Windows: the process lock, the drive letter, the stop-request file, the clean
shutdown (exit 0, status 'stopped', the letter freed) and that service_win sees all of it.

    python tools/winfsp_daemon_check.py

Everything lives in a temporary %LOCALAPPDATA%; the real data of whoever runs this is never touched."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if len(sys.argv) < 2 or sys.argv[1] != "daemon":
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="vaelo-daemon-check-")
os.environ["TGDRIVE_DEV"] = "1"                                  # separate folders, drive letter W:
sys.path.insert(0, str(ROOT))


class FakeBridge:
    """Stands in for the Telegram connection: accepts everything, remembers nothing."""
    class _Rate:
        rate = 0
    upload_limit = _Rate()
    client = group = None

    def __init__(self, *a, **k):
        pass

    def upload_named(self, *a, **k):
        return 1

    def __getattr__(self, name):
        return lambda *a, **k: None


def run_daemon() -> int:
    from tgdrive import bridge, keystore
    values = {"session": "x", "master_key": "11" * 32, "group_id": "1", "group_hash": "2"}
    keystore.get = lambda name, service=None: values.get(name)
    keystore.is_set_up = lambda service=None: True
    bridge.Bridge = FakeBridge
    from tgdrive import daemon
    return daemon.run()


DAEMON_LOG = []                                                   # filled by controller(), shown when a step fails


def check(ok: bool, what: str) -> None:
    print(("ok    " if ok else "FAIL  ") + what, flush=True)
    if not ok:
        for path in DAEMON_LOG:
            print("--- end of the drive process's output ---\n" + Path(path).read_text(errors="replace")[-2500:], flush=True)
        raise SystemExit(1)


def controller() -> int:
    from tgdrive import paths, service_win
    paths.ensure_dirs()
    letter = str(paths.MOUNT_POINT)
    check(not service_win.daemon_running(), "no drive process before we start one")
    log = open(Path(os.environ["LOCALAPPDATA"]) / "daemon-check.log", "wb")
    DAEMON_LOG.append(log.name)
    proc = subprocess.Popen([sys.executable, __file__, "daemon"], env=os.environ, stdout=log, stderr=log)
    state = None
    for _ in range(120):
        try:
            import json
            state = json.loads(paths.STATUS_PATH.read_text()).get("state")
        except (OSError, ValueError):
            pass
        if state == "mounted" or proc.poll() is not None:
            break
        time.sleep(0.5)
    check(state == "mounted", f"the drive process reaches 'mounted' (state: {state})")
    check(os.path.exists(letter), f"the drive letter {letter} exists")
    check(service_win.daemon_running(), "service_win sees the drive process (process lock)")
    Path(letter, "hello.txt").write_text("hi")
    check(Path(letter, "hello.txt").read_text() == "hi", "a file can be written and read through the drive")
    t = time.time()
    service_win.stop(wait=60)
    print(f"      stop took {time.time() - t:.1f} s", flush=True)
    try:
        code = proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        code = None
    check(code == 0, f"the drive process exits cleanly (exit code {code})")
    check(json_state(paths) == "stopped", f"status says 'stopped' (is {json_state(paths)})")
    time.sleep(1)
    check(not os.path.exists(letter), "the drive letter is gone")
    check(not service_win.daemon_running(), "service_win sees no drive process")
    check(not paths.STOP_REQUEST.exists(), "the stop request file was cleaned up")
    print("RESULT: all steps held")
    return 0


def json_state(paths):
    import json
    try:
        return json.loads(paths.STATUS_PATH.read_text()).get("state")
    except (OSError, ValueError):
        return None


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "daemon":
        sys.exit(run_daemon())
    sys.exit(controller())
