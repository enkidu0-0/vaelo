"""DEV - upload speed with N concurrent parts. Run in a fresh process. Deletes everything it uploads."""
import asyncio, os, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import _env; _env.load()                                   # TGDRIVE_API_ID/HASH from the environment or ./.env
from tgdrive import crypto, keystore
from tgdrive.bridge import Bridge
SVC = "TGDrive-dev"
b = Bridge(keystore.get("session", SVC), int(keystore.get("group_id", SVC)), int(keystore.get("group_hash", SVC)))
tmp = Path(tempfile.mkdtemp(prefix="tgdrive-up-")); made = []
try:
    for workers, mb in [(0, 10), (0, 30), (0, 30)]:
        data = os.urandom(mb * 1_000_000); key, uid = crypto.new_key(), crypto.new_uid()
        src, enc = tmp / "p", tmp / "e"; src.write_bytes(data); crypto.encrypt_file(src, enc, key, uid)
        size = enc.stat().st_size
        t = time.time()
        async def go():
            h = await b._upload_parts(enc, "x.bin", None)
            m = await b.client.send_file(b.group, h, force_document=True, caption="")
            return m.id
        mid = b.run(go(), 900); made.append(mid); dt = time.time() - t
        # verify what arrived by reading the last chunk back and decrypting it
        n = crypto.chunk_count(len(data)); blob = b.read_enc_chunk(mid, n - 1)
        okk = blob == enc.read_bytes()[crypto.enc_range(n - 1)[0]:]
        print(f"default uploader: {size/1e6:5.1f} MB in {dt:5.1f}s = {size/1e6/dt:5.2f} MB/s   last-chunk-verified={okk}", flush=True)
finally:
    b.delete(made); print("cleaned up", len(made), "messages; all gone:", all(b.get_message(i) is None for i in made)); b.close()
