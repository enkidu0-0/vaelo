"""Telegram login and storage-group helpers. Plain async functions.

Rules: never log or store the phone code or the 2FA password - pass them straight to Telethon.
A StringSession stores ONLY the login, not the access hash of groups, so we always save group_id AND
group_hash and build the peer ourselves (never rely on get_entity in a fresh process).
"""
from telethon import TelegramClient
from telethon.errors import (FloodWaitError, PasswordHashInvalidError, PhoneCodeExpiredError,
                             PhoneCodeInvalidError, PhoneNumberInvalidError, SessionPasswordNeededError)
from telethon.sessions import StringSession
from telethon.tl.functions.channels import (CreateChannelRequest, EditPhotoRequest, EditTitleRequest,
                                            GetFullChannelRequest)
from telethon.tl.types import InputChatUploadedPhoto
from telethon.tl.types import InputPeerChannel

import sys
from pathlib import Path

from . import config, paths

# In the group's "about" so we can find it again on a new Mac. Dev mode uses a different marker so test groups never
# collide with a real drive.
MARKER = "vaelo-storage-TEST" if paths.DEV else "vaelo-storage-v1"
LEGACY_MARKERS = ("tgdrive-storage-TEST",) if paths.DEV else ("tgdrive-storage-v1",)   # groups made before the rename
TITLE = "Vaelo Storage"
LEGACY_TITLES = ("TGDrive Storage",)


class LoginError(Exception):
    """Carries a message that is safe to show the user."""


def make_client(session_str: str = "") -> TelegramClient:
    api_id, api_hash = config.api_credentials()
    return TelegramClient(StringSession(session_str), api_id, api_hash,
                          device_model="Vaelo", app_version="0.1", receive_updates=False)


def friendly(e: Exception) -> str:
    if isinstance(e, PhoneNumberInvalidError):
        return "that phone number isn't valid. use the international format, e.g. +91 98765 43210."
    if isinstance(e, PhoneCodeInvalidError):
        return "that code is wrong. check the telegram app and try again."
    if isinstance(e, PhoneCodeExpiredError):
        return "that code expired. go back and ask for a new one."
    if isinstance(e, PasswordHashInvalidError):
        return "wrong password. this is your telegram two-step verification password."
    if isinstance(e, FloodWaitError):
        return f"telegram says: too many attempts. wait {e.seconds // 60 + 1} minutes and try again."
    return f"telegram error ({type(e).__name__}). please try again."


async def send_code(client: TelegramClient, phone: str) -> str:
    """Returns phone_code_hash. The code arrives in the user's Telegram app."""
    await client.connect()
    try:
        return (await client.send_code_request(phone)).phone_code_hash
    except Exception as e:
        raise LoginError(friendly(e)) from e


async def sign_in_code(client: TelegramClient, phone: str, code: str, phone_code_hash: str) -> str:
    """'ok' or 'need_password'."""
    try:
        await client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        return "ok"
    except SessionPasswordNeededError:
        return "need_password"
    except Exception as e:
        raise LoginError(friendly(e)) from e


async def sign_in_password(client: TelegramClient, password: str) -> str:
    try:
        await client.sign_in(password=password)
        return "ok"
    except Exception as e:
        raise LoginError(friendly(e)) from e


async def account_info(client: TelegramClient) -> dict:
    me = await client.get_me()
    return {"id": me.id, "premium": bool(getattr(me, "premium", False)), "name": me.first_name or ""}


async def create_group(client: TelegramClient, marker: str = MARKER, title: str = TITLE) -> tuple[int, int]:
    """Create the private supergroup. Returns (channel_id, access_hash) - SAVE BOTH."""
    r = await client(CreateChannelRequest(title=title, about=f"{marker} - encrypted files, please don't post here",
                                          megagroup=True))
    ch = r.chats[0]
    await brand_group(client, peer(ch.id, ch.access_hash), title=None)       # logo only; the title is already right
    return ch.id, ch.access_hash


def _avatar_path() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))     # packaged app vs source tree
    return base / "tgdrive" / "ui" / "img" / "group-avatar.png"


async def brand_group(client: TelegramClient, p: InputPeerChannel, title: str | None = TITLE) -> None:
    """Give the storage group the Vaelo logo (and, if title is given, the Vaelo name). Cosmetic: never raises, so a
    failed logo can never break setup. Telegram shows a small "name/photo changed" line inside the group - harmless."""
    try:
        if title:
            await client(EditTitleRequest(channel=p, title=title))
        f = await client.upload_file(str(_avatar_path()))
        await client(EditPhotoRequest(channel=p, photo=InputChatUploadedPhoto(file=f)))
    except Exception:
        pass


async def find_groups(client: TelegramClient, marker: str | None = None) -> list[tuple]:
    """Groups this user CREATED, titled 'Vaelo Storage...' (or the pre-rename 'TGDrive Storage...'), whose about
    contains our marker. Filter cheaply first; GetFullChannelRequest only on the few candidates (avoids FloodWait on
    big accounts). With no marker, the current and the legacy markers are both accepted.
    0 -> new drive; 1 -> offer restore; 2+ -> newest first (name + date)."""
    markers = (marker,) if marker else (MARKER, *LEGACY_MARKERS)
    titles = (TITLE, *LEGACY_TITLES)
    found = []
    async for d in client.iter_dialogs():
        e = d.entity
        if not (getattr(e, "megagroup", False) and getattr(e, "creator", False)
                and (d.name or "").startswith(titles)):
            continue
        full = await client(GetFullChannelRequest(e))
        about = full.full_chat.about or ""
        if any(m in about for m in markers):
            found.append((e.id, e.access_hash, d.name, d.date))
    return found


def peer(group_id: int, group_hash: int) -> InputPeerChannel:
    return InputPeerChannel(channel_id=int(group_id), access_hash=int(group_hash))
