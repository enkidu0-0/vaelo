"""Encrypted backup of the folder database to the storage group (used by setup "restore").

The database (file names!) is encrypted with the MASTER key using the same chunk format as files, with its own random
uid (the uid is not secret, so it rides in the caption: "#tgdrive-db v1 <uid hex>"). A wrong recovery key therefore
fails to decrypt -> InvalidTag -> "that key doesn't open this drive". All functions are async and take a Telethon
client + peer, so both the daemon bridge and the setup window can use them.
"""
import os
import tempfile
from pathlib import Path

from telethon.tl.types import DocumentAttributeFilename

from . import crypto

HEADER = "#tgdrive-db v1"


class NoBackup(Exception):
    pass


async def upload(client, peer, master: bytes, db_snapshot) -> int:
    """Encrypt a consistent snapshot of drive.db (use Meta.backup_to) and send it to the group. Returns message id."""
    uid = crypto.new_uid()
    fd, tmp = tempfile.mkstemp(suffix=".dbenc")
    os.close(fd)
    try:
        crypto.encrypt_file(db_snapshot, tmp, master, uid)
        m = await client.send_file(peer, tmp, force_document=True, caption=f"{HEADER} {uid.hex()}",
                                   attributes=[DocumentAttributeFilename(f"db-{uid.hex()}.bin")])
        return m.id
    finally:
        os.unlink(tmp)


async def find_latest(client, peer):
    """Newest backup message in the group, or None. (A bot can't search history; a user account can.)"""
    async for m in client.iter_messages(peer, search="#tgdrive-db", limit=50):
        if m.file and (m.message or "").startswith(HEADER):
            return m
    return None


async def download_and_decrypt(client, peer, master: bytes, msg, dest) -> None:
    """Decrypt a backup message into `dest`. Raises crypto.InvalidTag if the key is wrong or the data was tampered."""
    parts = (msg.message or "").split()
    if len(parts) < 3:
        raise NoBackup("backup message has no id")
    uid = bytes.fromhex(parts[2])
    fd, tmp = tempfile.mkstemp(suffix=".dbenc")
    os.close(fd)
    try:
        await client.download_media(msg, file=tmp)
        crypto.decrypt_file(tmp, str(dest), master, uid)
    finally:
        os.unlink(tmp)


async def prune(client, peer, keep: int = 5) -> int:
    """Delete all but the newest `keep` backup messages (the only automatic Telegram deletion allowed besides purge)."""
    old = []
    async for m in client.iter_messages(peer, search="#tgdrive-db", limit=200):
        if m.file and (m.message or "").startswith(HEADER):
            old.append(m.id)
    doomed = old[keep:]
    if doomed:
        await client.delete_messages(peer, doomed)
    return len(doomed)
