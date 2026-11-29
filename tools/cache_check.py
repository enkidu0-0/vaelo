"""DEV - real Telegram + ChunkCache: sequential 256 KiB reads like a video player, with and without prefetch."""
import os, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import _env; _env.load()                                   # TGDRIVE_API_ID/HASH from the environment or ./.env
from tgdrive import crypto, keystore
from tgdrive.bridge import Bridge
from tgdrive.cache import ChunkCache
SVC = "TGDrive-dev"
b = Bridge(keystore.get("session", SVC), int(keystore.get("group_id", SVC)), int(keystore.get("group_hash", SVC)))
tmp = Path(tempfile.mkdtemp(prefix="tgdrive-cc-")); made = []; ok = True
try:
    data = os.urandom(20_000_000); key, uid = crypto.new_key(), crypto.new_uid()
    (tmp / "p").write_bytes(data); crypto.encrypt_file(tmp / "p", tmp / "e", key, uid)
    t = time.time(); mid = b.upload(tmp / "e", uid, (tmp / "e").stat().st_size); made.append(mid)
    print(f"uploaded 20 MB in {time.time()-t:.1f}s")
    node = dict(msg_id=mid, file_uid=uid, size=len(data))
    VARIANTS = [("prefetch 8 / 4 workers", 8, 4), ("prefetch 16 / 8 workers", 16, 8), ("prefetch 24 / 12 workers", 24, 12)] if os.environ.get("TUNE") else [("no prefetch", 0, 4), ("prefetch 8", 8, 4)]
    for label, prefetch, workers in VARIANTS:
        c = ChunkCache(tmp / f"cache-{label[:9]}-{prefetch}-{workers}", b, 10**9, prefetch=prefetch, workers=workers)
        t = time.time(); got = bytearray(); off = 0
        while off < len(data):
            part = c.read(node, key, off, 256 * 1024); got += part; off += len(part)
        dt = time.time() - t
        good = bytes(got) == data; ok &= good
        print(f"{label:24s}: read 20 MB sequentially in {dt:5.1f}s = {len(data)/1e6/dt:4.2f} MB/s  correct={good}  cache={c.size()/1e6:.1f} MB")
        c.close()
    # random seek then continue (what scrubbing a video does)
    c = ChunkCache(tmp / "cache-seek", b, 10**9, prefetch=8)
    t = time.time(); x = c.read(node, key, 12_345_678, 256 * 1024); first = time.time() - t
    ok &= x == data[12_345_678:12_345_678 + 256 * 1024]
    print(f"seek to 12.3 MB: first 256 KiB after {first*1000:.0f} ms (correct={x == data[12_345_678:12_345_678+256*1024]})")
finally:
    b.delete(made); print("cleaned up; all gone:", all(b.get_message(i) is None for i in made)); b.close()
print("RESULT:", "PASS" if ok else "FAIL")
