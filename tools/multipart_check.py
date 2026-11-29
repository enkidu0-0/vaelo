"""DEV - multi-part files against REAL Telegram. Run in a fresh process.

Uses the TGDrive-dev session, a TEMPORARY private group (deleted at the end) and tiny 4 MiB parts
(TGDRIVE_PART_CHUNKS=8) so a 20 MB file becomes 5 parts in a minute instead of a 2 GB upload:
1. upload a 20 MB random file through the real Uploader multi-part path
2. read it back in full and at 25 random ranges (incl. part boundaries) through the real ChunkCache; compare
3. edit-free resume check: kill the uploader after 2 parts, start a new one, it must upload only the rest
4. delete the temporary group (and with it every test message)
Prints MULTIPART REAL CHECK PASSED at the very end only if every check passed.
"""
import asyncio
import hashlib
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path

os.environ["TGDRIVE_PART_CHUNKS"] = "8"                                  # before tgdrive.config is imported
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import _env; _env.load()                                   # TGDRIVE_API_ID/HASH from the environment or ./.env

from telethon.tl.functions.channels import CreateChannelRequest, DeleteChannelRequest   # noqa: E402

from tgdrive import config, crypto, keystore, telegram as tg              # noqa: E402
from tgdrive.bridge import Bridge                                          # noqa: E402
from tgdrive.cache import ChunkCache                                       # noqa: E402
from tgdrive.config import CHUNK_PLAIN                                     # noqa: E402
from tgdrive.meta import Meta, ROOT_ID                                     # noqa: E402
from tgdrive.uploader import Uploader, WriteTracker                        # noqa: E402

assert config.PART_CHUNKS == 8, "part size override did not apply"
SESSION = keystore.get("session", "TGDrive-dev")
if not SESSION:
    sys.exit("no TGDrive-dev session in the Keychain (run tools/dev_login.py first)")


async def _make_group():
    c = tg.make_client(SESSION)
    await c.connect()
    r = await c(CreateChannelRequest(title="Vaelo multipart check (temporary)", about="test - deleted automatically",
                                     megagroup=True))
    ch = r.chats[0]
    await c.disconnect()
    return ch.id, ch.access_hash


async def _delete_group(gid, ghash):
    c = tg.make_client(SESSION)
    await c.connect()
    await c(DeleteChannelRequest(tg.peer(gid, ghash)))
    await c.disconnect()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="vaelo-multipart-"))
    gid, ghash = asyncio.run(_make_group())
    print("temporary group created")
    bridge = None
    try:
        bridge = Bridge(SESSION, gid, ghash)
        master = crypto.new_key()
        meta, tracker = Meta(tmp / "d.db"), WriteTracker()
        (tmp / "staging").mkdir()
        data = random.Random(11).randbytes(40 * CHUNK_PLAIN + 777)          # ~21 MB -> 41 chunks -> 6 parts
        src = tmp / "staging" / "1.stage"
        src.write_bytes(data)
        node = meta.create(ROOT_ID, "big.bin", False, size=len(data), state="staged", staging=str(src))
        nid = node["id"]

        # --- upload, but stop after 2 parts to prove resume ---
        up = Uploader(meta, bridge, master, tracker, tmp / "staging", quiet=0.0)
        real = bridge.upload_range
        count = {"n": 0}

        def stop_after_two(*a, **k):
            count["n"] += 1
            if count["n"] == 3:
                raise ConnectionError("simulated network drop after 2 parts")
            return real(*a, **k)
        bridge.upload_range = stop_after_two
        up.run_once()
        row = meta.inflight_get(nid)
        assert row and len(row["parts"]) == 2, f"expected 2 parts in flight, got {row and row['parts']}"
        print("interrupted after 2 parts as planned")
        bridge.upload_range = real
        up2 = Uploader(meta, bridge, master, tracker, tmp / "staging", quiet=0.0)
        up2.cleanup_temp()
        while up2.run_once():
            pass
        parts = meta.parts_of(nid)
        n = meta.get(nid)
        assert n["state"] == "uploaded", n["state"]
        assert [p["msg_id"] for p in parts][:2] == [p[0] for p in row["parts"]], "resume re-uploaded finished parts"
        assert len(parts) == 6 and [p["n_chunks"] for p in parts] == [8, 8, 8, 8, 8, 1], [p["n_chunks"] for p in parts]
        print(f"uploaded in {len(parts)} parts; resume reused the first 2")

        # --- read back through the real cache ---
        cache = ChunkCache(tmp / "cache", bridge, 10**10, parts_lookup=meta.parts_of)
        key = crypto.unwrap(master, n["key_wrapped"], n["file_uid"])
        out, off = bytearray(), 0
        while off < len(data):
            piece = cache.read(n, key, off, 3 * 1024 * 1024)
            out += piece
            off += len(piece)
        assert hashlib.sha256(out).digest() == hashlib.sha256(data).digest(), "full read differs"
        print("full read-back identical (sha256)")
        shutil.rmtree(tmp / "cache")
        cache = ChunkCache(tmp / "cache2", bridge, 10**10, prefetch=0, parts_lookup=meta.parts_of)
        rng = random.Random(5)
        ranges = [(8 * CHUNK_PLAIN - 5, 20), (16 * CHUNK_PLAIN - 1, CHUNK_PLAIN + 2), (len(data) - 3, 10)]
        ranges += [(rng.randrange(len(data)), rng.randrange(1, 2_000_000)) for _ in range(22)]
        for o, ln in ranges:
            assert cache.read(n, key, o, ln) == data[o:o + ln], f"range {o}+{ln} differs"
        print(f"{len(ranges)} random ranges identical, including part boundaries")
        cache.close()
        meta.close()
    finally:
        if bridge is not None:
            bridge.close()
        asyncio.run(_delete_group(gid, ghash))
        print("temporary group deleted")
        shutil.rmtree(tmp, ignore_errors=True)
    print("MULTIPART REAL CHECK PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
