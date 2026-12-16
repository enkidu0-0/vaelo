"""Windows check (run by CI, and by hand on a PC with WinFsp): mount the real drive code on a letter with a FAKE Telegram,
then use it through ordinary Windows file calls, like Explorer and any app would.

    python tools/winfsp_smoke.py [letter]        (default T)

Prints one line per step and exits 0 only if every step held."""
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mfusepy import FUSE                                           # noqa: E402

from tests.fake import FakeTelegram                                # noqa: E402
from tgdrive import config, crypto                                 # noqa: E402
from tgdrive.cache import ChunkCache                               # noqa: E402
from tgdrive.fs import TgDrive                                     # noqa: E402
from tgdrive.meta import Meta                                      # noqa: E402
from tgdrive.uploader import Uploader, WriteTracker                # noqa: E402

LETTER = (sys.argv[1] if len(sys.argv) > 1 else "T").upper()[0]
DRIVE = f"{LETTER}:\\"
failed = []


def step(name, fn):
    try:
        fn()
        print(f"ok    {name}", flush=True)
    except Exception:
        failed.append(name)
        print(f"FAIL  {name}\n{traceback.format_exc()}", flush=True)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="vaelo-smoke-"))
    (tmp / "staging").mkdir(); (tmp / "local").mkdir()
    master, meta, tg, tracker = crypto.new_key(), Meta(tmp / "d.db"), FakeTelegram(), WriteTracker()
    cache = ChunkCache(tmp / "cache", tg, 10**9, prefetch=0)
    fs = TgDrive(meta, cache, master, tmp / "staging", tmp / "local", tracker)
    up = Uploader(meta, tg, master, tracker, tmp / "staging", quiet=0.0)
    up.start()
    threading.Thread(target=lambda: FUSE(fs, DRIVE.rstrip("\\"), foreground=True, nothreads=False, volname="Vaelo smoke",
                                         uid=-1, gid=-1), daemon=True).start()
    for _ in range(60):
        if os.path.exists(DRIVE):
            break
        time.sleep(0.5)
    else:
        print(f"FAIL  the drive {DRIVE} never appeared (is WinFsp installed?)")
        return 1
    print(f"ok    drive {DRIVE} is mounted", flush=True)
    data = os.urandom(3 * config.CHUNK_PLAIN + 12345)                # spans four 512 KiB chunks, odd size

    def listing():
        assert os.listdir(DRIVE) == [] or all(not n.startswith("$") for n in os.listdir(DRIVE)), os.listdir(DRIVE)

    def mkdir_and_write():
        os.makedirs(f"{DRIVE}Docs\\Sub", exist_ok=True)
        with open(f"{DRIVE}Docs\\Sub\\big.bin", "wb") as f:
            f.write(data)
        assert os.path.getsize(f"{DRIVE}Docs\\Sub\\big.bin") == len(data)

    def read_back_before_upload():
        assert Path(f"{DRIVE}Docs\\Sub\\big.bin").read_bytes() == data

    def uploads_and_reads_from_telegram_copy():
        for _ in range(120):
            row = meta.lookup("/Docs/Sub/big.bin")
            if row and row["state"] == "uploaded":
                break
            time.sleep(0.5)
        else:
            raise AssertionError("never uploaded")
        assert Path(f"{DRIVE}Docs\\Sub\\big.bin").read_bytes() == data, "bytes differ after the upload"
        with open(f"{DRIVE}Docs\\Sub\\big.bin", "rb") as f:        # a seek into the middle (a video player does this)
            f.seek(config.CHUNK_PLAIN + 777)
            assert f.read(5000) == data[config.CHUNK_PLAIN + 777:config.CHUNK_PLAIN + 5777]
        assert all(b != data[:64] for b in (v[:64] for v in tg.blobs.values())), "plain bytes reached telegram"

    def rename_and_delete():
        os.rename(f"{DRIVE}Docs\\Sub\\big.bin", f"{DRIVE}Docs\\renamed.bin")
        assert os.path.exists(f"{DRIVE}Docs\\renamed.bin") and not os.path.exists(f"{DRIVE}Docs\\Sub\\big.bin")
        os.remove(f"{DRIVE}Docs\\renamed.bin")
        assert not os.path.exists(f"{DRIVE}Docs\\renamed.bin")

    def junk_stays_local():
        Path(f"{DRIVE}Thumbs.db").write_bytes(b"x")
        time.sleep(2)
        assert (meta.lookup("/Thumbs.db") or {}).get("state") == "local"

    def unicode_name():
        p = f"{DRIVE}Docs\\été 日本語.txt"
        Path(p).write_text("héllo", encoding="utf-8")
        assert "été 日本語.txt" in os.listdir(f"{DRIVE}Docs") and Path(p).read_text(encoding="utf-8") == "héllo"

    for n, f in (("empty listing", listing), ("make folders and write a 1.5 MB file", mkdir_and_write),
                 ("read it back before it is uploaded", read_back_before_upload),
                 ("it uploads, reads back from the (fake) telegram copy, seeks, and telegram only holds ciphertext",
                  uploads_and_reads_from_telegram_copy),
                 ("rename and delete", rename_and_delete), ("Thumbs.db stays on this PC", junk_stays_local),
                 ("non-ASCII names", unicode_name)):
        step(n, f)
    print("RESULT:", "all steps held" if not failed else f"{len(failed)} failed: {failed}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)                                                  # leaving FUSE() mounted: ending the process frees the letter
