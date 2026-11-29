"""DEV: how long until files copied into the NATIVE drive are in Telegram.

    python3 tools/upload_bench.py            # all cases; deletes its files from the drive afterwards
Cases: one 2 KB file (x3), 20 x 20 KB at once, one 3 MB file, and a 2 KB file copied while a 80 MB file uploads.
Reads the dev drive database read-only; the running dev app must be on. Line speed varies: compare runs made close together.
"""
import os
import sqlite3
import time
from pathlib import Path

S = Path.home() / "Library/Application Support/TGDrive-dev"
D = Path.home() / "Library/CloudStorage/VaeloDev-Vaelo"
db = sqlite3.connect(f"file:{S / 'drive.db'}?mode=ro", uri=True)
made: list[Path] = []


def state(name):
    r = db.execute("SELECT state FROM nodes WHERE name=? AND deleted_at IS NULL", (name,)).fetchone()
    return r[0] if r else None


def copy(name, size):
    p = D / name
    p.write_bytes(os.urandom(size))
    made.append(p)
    return name


def wait_uploaded(names, t0, limit=600):
    left = set(names)
    while left and time.time() - t0 < limit:
        left = {n for n in left if state(n) != "uploaded"}
        time.sleep(0.05)
    return time.time() - t0 if not left else float("nan")


def main(only_beside=False):
    tag = str(int(time.time()))
    try:
        run(tag, only_beside)
    finally:
        for p in made:
            try:
                p.unlink()
            except OSError:
                pass


def run(tag, only_beside):
    if only_beside:
        return beside(tag)
    for k in range(3):
        t0 = time.time()
        print(f"one 2 KB file:                 {wait_uploaded([copy(f'b-{tag}-one{k}.txt', 2000)], t0):6.1f} s", flush=True)
    t0 = time.time()
    names = [copy(f"b-{tag}-m{i}.txt", 20_000) for i in range(20)]
    print(f"20 x 20 KB at once:            {wait_uploaded(names, t0):6.1f} s", flush=True)
    t0 = time.time()
    print(f"one 3 MB file:                 {wait_uploaded([copy(f'b-{tag}-3mb.bin', 3_000_000)], t0):6.1f} s", flush=True)
    beside(tag)


def beside(tag):
    big = copy(f"b-{tag}-big.bin", 80_000_000)
    tb = time.time()
    while state(big) != "uploading" and time.time() - tb < 60:
        time.sleep(0.05)
    time.sleep(2)
    t0 = time.time()
    small = copy(f"b-{tag}-beside.txt", 2000)
    print(f"2 KB while 80 MB uploads:      {wait_uploaded([small], t0):6.1f} s", flush=True)
    print(f"80 MB file (from its copy):    {wait_uploaded([big], tb):6.1f} s", flush=True)


if __name__ == "__main__":
    import sys
    main(only_beside="beside" in sys.argv)
