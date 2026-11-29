"""DEV - does uploading over SEVERAL TCP connections beat one? (extra senders share the login's auth key)"""
import asyncio, hashlib, os, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import _env; _env.load()                                   # TGDRIVE_API_ID/HASH from the environment or ./.env
from telethon.network import MTProtoSender
from telethon.tl.functions.upload import SaveBigFilePartRequest
from telethon.tl.types import InputFileBig
from tgdrive import crypto, keystore
from tgdrive.bridge import Bridge, PART
SVC = "TGDrive-dev"
b = Bridge(keystore.get("session", SVC), int(keystore.get("group_id", SVC)), int(keystore.get("group_hash", SVC)))


async def open_senders(n):
    c = b.client
    dc = await c._get_dc(c.session.dc_id)
    out = []
    for _ in range(n):
        s = MTProtoSender(c.session.auth_key, loggers=c._log)
        await s.connect(c._connection(dc.ip_address, dc.port, dc.id, loggers=c._log, proxy=c._proxy,
                                      local_addr=c._local_addr))
        out.append(s)
    return out


async def upload_multi(path, nconn, per_conn):
    size = os.path.getsize(path); parts = -(-size // PART)
    fid = int.from_bytes(os.urandom(8), "big", signed=True)
    senders = await open_senders(nconn)
    sem = asyncio.Semaphore(nconn * per_conn); tasks = []
    async def send(i, data, s):
        try:
            ok = await s.send(SaveBigFilePartRequest(fid, i, parts, data))
            if not ok: raise RuntimeError("part rejected")
        finally:
            sem.release()
    try:
        with open(path, "rb") as f:
            for i in range(parts):
                await sem.acquire()
                tasks.append(asyncio.ensure_future(send(i, f.read(PART), senders[i % nconn])))
        await asyncio.gather(*tasks)
    finally:
        for s in senders: await s.disconnect()
    return InputFileBig(fid, parts, "x.bin")

tmp = Path(tempfile.mkdtemp(prefix="tgdrive-mc-")); made = []
try:
    for nconn, per in [(1, 4), (4, 2), (8, 2), (16, 1)]:
        data = os.urandom(10_000_000); key, uid = crypto.new_key(), crypto.new_uid()
        src, enc = tmp / "p", tmp / "e"; src.write_bytes(data); crypto.encrypt_file(src, enc, key, uid)
        size = enc.stat().st_size
        async def go():
            t = time.time(); h = await upload_multi(enc, nconn, per); dt = time.time() - t
            m = await b.client.send_file(b.group, h, force_document=True, caption="")
            return m.id, dt
        try:
            mid, dt = b.run(go(), 600); made.append(mid)
            n = crypto.chunk_count(len(data)); blob = b.read_enc_chunk(mid, n - 1)
            okk = blob == enc.read_bytes()[crypto.enc_range(n - 1)[0]:]
            print(f"connections={nconn:2d} x{per} in flight: {size/1e6:.1f} MB in {dt:5.1f}s = {size/1e6/dt:5.2f} MB/s  verified={okk}", flush=True)
        except Exception as e:
            print(f"connections={nconn}: FAILED {type(e).__name__}: {str(e)[:150]}", flush=True)
finally:
    b.delete(made); print("cleaned up; all gone:", all(b.get_message(i) is None for i in made)); b.close()
