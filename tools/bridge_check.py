"""DEV - Phase 6 check against real Telegram (uses the TGDrive-dev session; run in a FRESH process).

1. upload an encrypted 5 MB file; read chunks 0, 3 and the last one; decrypt; compare with the original
2. try uploading a 0-byte file and report what Telegram answers
3. upload a 30 MB encrypted file; measure read speed: sequential vs 4 / 8 / 16 parallel workers
4. delete every message this script created
"""
import concurrent.futures as cf
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import _env; _env.load()                                   # TGDRIVE_API_ID/HASH from the environment or ./.env

from tgdrive import crypto, keystore                                   # noqa: E402
from tgdrive.bridge import Bridge                                      # noqa: E402
from tgdrive.config import CHUNK_ENC, CHUNK_PLAIN                      # noqa: E402

SVC = "TGDrive-dev"
created: list[int] = []
tmp = Path(tempfile.mkdtemp(prefix="tgdrive-check-"))


def upload(b, data: bytes, label: str):
    key, uid = crypto.new_key(), crypto.new_uid()
    src, enc = tmp / f"{label}.plain", tmp / f"{label}.enc"
    src.write_bytes(data)
    crypto.encrypt_file(src, enc, key, uid)
    t = time.time()
    msg_id = b.upload(enc, uid, enc.stat().st_size)
    dt = time.time() - t
    created.append(msg_id)
    print(f"  uploaded {label}: {len(data)/1e6:.1f} MB plain / {enc.stat().st_size/1e6:.1f} MB encrypted "
          f"in {dt:.1f}s = {enc.stat().st_size/1e6/dt:.2f} MB/s  (msg {msg_id})")
    return msg_id, key, uid, enc.read_bytes()


def main():
    b = Bridge(keystore.get("session", SVC), int(keystore.get("group_id", SVC)), int(keystore.get("group_hash", SVC)))
    ok = True
    try:
        print("1) 5 MB round trip")
        data = os.urandom(5_000_000)
        msg_id, key, uid, enc = upload(b, data, "small")
        n = crypto.chunk_count(len(data))
        for idx in (0, 3, n - 1):
            blob = b.read_enc_chunk(msg_id, idx)
            s, e = crypto.enc_range(idx)
            same_enc = blob == enc[s:e]
            plain = crypto.decrypt_chunk(key, uid, idx, blob, last=(idx == n - 1))
            same_plain = plain == data[idx * CHUNK_PLAIN: idx * CHUNK_PLAIN + len(plain)]
            print(f"  chunk {idx}/{n-1}: {len(blob)} bytes, encrypted-bytes-equal={same_enc}, plaintext-equal={same_plain}")
            ok &= same_enc and same_plain
        m = b.get_message(msg_id)
        print(f"  Telegram sees: file name {m.file.name!r}, caption {m.message!r}, size {m.file.size}")
        ok &= m.file.name == uid.hex() + ".bin" and m.message == ""

        print("2) zero-byte upload")
        z = tmp / "zero.bin"; z.write_bytes(b"")
        try:
            mid = b.upload(z, crypto.new_uid(), 0)
            created.append(mid)
            print("  Telegram ACCEPTED a 0-byte file (msg %s) - zero-byte rule still stays: never upload them" % mid)
        except Exception as e:
            print(f"  refused as expected: {type(e).__name__}: {str(e)[:100]}")

        print("3) speed (30 MB encrypted file; 15 chunks = 7.5 MB per measurement, different range each time)")
        big = os.urandom(30_000_000)
        msg_id, key, uid, enc = upload(b, big, "big")
        n = crypto.chunk_count(len(big))
        ranges = {"sequential": (1, range(0, 15)), "4 workers": (4, range(15, 30)),
                  "8 workers": (8, range(30, 45)), "16 workers": (16, range(45, 59))}
        for label, (workers, rng) in ranges.items():
            rng = [i for i in rng if i < n]
            t = time.time()
            if workers == 1:
                blobs = [b.read_enc_chunk(msg_id, i) for i in rng]
            else:
                with cf.ThreadPoolExecutor(workers) as ex:
                    blobs = list(ex.map(lambda i: b.read_enc_chunk(msg_id, i), rng))
            dt = time.time() - t
            tot = sum(map(len, blobs))
            good = all(blobs[k] == enc[crypto.enc_range(i)[0]:crypto.enc_range(i)[1]] for k, i in enumerate(rng))
            ok &= good
            print(f"  {label:11s}: {tot/1e6:.1f} MB in {dt:.1f}s = {tot/1e6/dt:.2f} MB/s  bytes-equal={good}")
    finally:
        print("4) cleanup: deleting", len(created), "test message(s)")
        b.delete(created)
        left = [b.get_message(i) for i in created]
        print("  all gone:", all(m is None for m in left))
        b.close()
    print("RESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


main()
