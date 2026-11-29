"""DEV ONLY - Phase 4 check. Run this in YOUR OWN terminal; type the phone number, code and password here.

It logs in once, creates a TEST storage group (marker tgdrive-storage-TEST, so it never collides with a real
drive), and saves session + group id/hash to the macOS Keychain under the service name "TGDrive-dev".
Later phases reuse that session so you don't have to log in again (repeated logins can cause long FloodWaits).

Nothing you type is printed back or written to a file. The API id/hash come from the environment or ./.env (see tools/_env.py).
"""
import asyncio
import getpass
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def read_env(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


import _env; _env.load()                                       # TGDRIVE_API_ID/HASH from the environment or ./.env

from tgdrive import keystore, telegram as tg                      # noqa: E402

SVC = "TGDrive-dev"
TEST_MARKER = "tgdrive-storage-TEST"


async def main():
    existing = keystore.get("session", SVC)
    client = tg.make_client(existing or "")
    await client.connect()
    if existing and await client.is_user_authorized():
        print("Already logged in with the saved dev session - skipping the login.")
    else:
        phone = input("Telegram phone number (international format, e.g. +91...): ").strip()
        h = await tg.send_code(client, phone)
        print("A code was sent to your Telegram app.")
        for _ in range(3):
            code = input("Code: ").strip()
            try:
                res = await tg.sign_in_code(client, phone, code, h)
                break
            except tg.LoginError as e:
                print(e)
        else:
            sys.exit("Too many wrong codes.")
        if res == "need_password":
            for _ in range(3):
                try:
                    await tg.sign_in_password(client, getpass.getpass("2FA password (hidden): "))
                    break
                except tg.LoginError as e:
                    print(e)
            else:
                sys.exit("Too many wrong passwords.")
        keystore.put("session", client.session.save(), SVC)
    info = await tg.account_info(client)
    keystore.put("account_id", str(info["id"]), SVC)
    print(f"Logged in as {info['name']!r}  premium={info['premium']}")

    groups = await tg.find_groups(client, TEST_MARKER)
    if groups:
        gid, ghash = groups[0][0], groups[0][1]
        print(f"Test group already exists: {groups[0][2]!r}")
    else:
        gid, ghash = await tg.create_group(client, TEST_MARKER, "TGDrive Storage (test)")
        print("Created the test group 'TGDrive Storage (test)'.")
    keystore.put("group_id", str(gid), SVC)
    keystore.put("group_hash", str(ghash), SVC)
    again = await tg.find_groups(client, TEST_MARKER)
    print(f"find_groups -> {len(again)} group(s): {[g[2] for g in again]}")
    await client.disconnect()
    print("Saved to Keychain (service TGDrive-dev). Done. Tell Claude 'done'.")


asyncio.run(main())
