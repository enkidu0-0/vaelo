"""Import from Telegram: bring files that already sit in your chats into the drive, without downloading them.

Telegram copies each file into our own storage group (a forward with the author dropped), so deleting the drive file never
touches the chat it came from, and deleting the chat message never breaks the drive file. These files were readable in
Telegram before and stay that way: they are NOT encrypted (no file key). Optional - nothing runs unless the window asks.

The window can't talk to Telegram (one process per session = the daemon), so as with the versions window it uses files:
  request -> result   list the chats, count the files in one chat
  job                 what to import. Stays until finished or stopped, so a restart carries on where it was
  status              how far the job got (read by the window)
  cancel              exists = stop after the current batch
"""
import json
import logging
import os
import re
import threading
import time

from telethon.errors import ChatForwardsRestrictedError, FloodWaitError, RPCError
from telethon.tl.functions.messages import GetSearchCountersRequest
from telethon.tl.types import (Channel, Chat, InputMessagesFilterDocument, InputMessagesFilterGif, InputMessagesFilterMusic,
                               InputMessagesFilterPhotos, InputMessagesFilterRoundVideo, InputMessagesFilterVideo,
                               InputMessagesFilterVoice, InputPeerChannel, InputPeerChat, InputPeerSelf, InputPeerUser, User)

from . import telegram as tg
from .bridge import AuthLost

log = logging.getLogger("importer")
ROOT_NAME = "From Telegram (not encrypted)"
BATCH = 100                                     # Telegram's limit for one search page and one forward
NET_RETRY_S = 15
FILTERS = {"photos": InputMessagesFilterPhotos, "video": InputMessagesFilterVideo, "round": InputMessagesFilterRoundVideo,
           "gif": InputMessagesFilterGif, "document": InputMessagesFilterDocument, "music": InputMessagesFilterMusic,
           "voice": InputMessagesFilterVoice}
TYPES = {"photos": ("photos",), "videos": ("video", "round", "gif"), "documents": ("document",), "audio": ("music", "voice")}


# ---------- names ----------
def safe_name(name: str, fallback: str) -> str:
    """A chat or file name that Finder can show: no / or :, not hidden, not longer than a file name may be."""
    name = re.sub(r"[/:\\\x00-\x1f\x7f]+", "-", name or "").strip().lstrip(".").strip()
    if not name:
        return fallback
    stem, ext = os.path.splitext(name)
    if len(ext.encode()) > 20:
        stem, ext = name, ""
    while len((stem + ext).encode()) > 200:
        stem = stem[:-1]
    return stem + ext


def chat_id(key: str) -> int:
    """One number per source, for remembering what was imported from where."""
    kind, _, rest = key.partition(":")
    if kind == "self":
        return 0
    num = int(rest.split(":")[0])
    return num if kind == "u" else -num if kind == "g" else -(10 ** 12 + num)


def file_name(m) -> str:
    """The name a message's file gets. Photos, voice notes and the like have none, so they are named by their date."""
    f = m.file
    when = time.strftime("%Y-%m-%d %H.%M", time.localtime(m.date.timestamp()))
    if m.photo:
        return f"Photo {when}.jpg"
    if f.name:
        return f.name
    ext = f.ext or ""
    if m.voice:
        return f"Voice {when}{ext or '.ogg'}"
    if m.video_note:
        return f"Video message {when}.mp4"
    if m.gif:
        return f"GIF {when}.mp4"
    if m.video:
        return f"Video {when}{ext or '.mp4'}"
    if m.audio:
        title = " - ".join(x for x in (f.performer, f.title) if x)
        return (title or f"Audio {when}") + (ext or ".mp3")
    return f"File {when}{ext}"


# ---------- Telegram ----------
def peer_of(key: str):
    kind, _, rest = key.partition(":")
    if kind == "self":
        return InputPeerSelf()
    nums = [int(x) for x in rest.split(":")]
    if kind == "u":
        return InputPeerUser(*nums)
    if kind == "g":
        return InputPeerChat(*nums)
    return InputPeerChannel(*nums)


class TelegramSources:
    """The four things the importer asks of Telegram, as plain blocking calls (tests use a fake with the same methods)."""

    def __init__(self, bridge):
        self.bridge = bridge

    def sources(self) -> list[dict]:
        async def go():
            out = [{"key": "self", "name": "saved messages", "kind": "self", "protected": False}]
            own = self.bridge.group.channel_id
            async for d in self.bridge.client.iter_dialogs():
                e = d.entity
                protected = bool(getattr(e, "noforwards", False))
                if isinstance(e, User):
                    if e.is_self or e.deleted:
                        continue
                    key, kind = f"u:{e.id}:{e.access_hash}", "bot" if e.bot else "chat"
                elif isinstance(e, Chat):
                    if e.left or e.deactivated:
                        continue
                    key, kind = f"g:{e.id}", "group"
                elif isinstance(e, Channel):
                    if e.left or e.id == own or (e.creator and (d.name or "").startswith((tg.TITLE, *tg.LEGACY_TITLES))):
                        continue                            # never our own storage
                    key, kind = f"c:{e.id}:{e.access_hash}", "group" if e.megagroup else "channel"
                else:
                    continue                                # a chat we were thrown out of
                out.append({"key": key, "name": d.name or "unnamed", "kind": kind, "protected": protected})
            return out
        return self.bridge.run(go(), 180)

    def counts(self, key: str) -> dict:
        """How many files of each type a chat holds. One request, no downloading."""
        async def go():
            res = await self.bridge.client(GetSearchCountersRequest(peer=peer_of(key), filters=[f() for f in FILTERS.values()]))
            by_class = {type(c.filter): c.count for c in res}
            return {t: sum(by_class.get(FILTERS[x], 0) for x in names) for t, names in TYPES.items()}
        return self.bridge.run(go(), 60)

    def page(self, key: str, filter_name: str, after: int) -> list[dict]:
        """Up to BATCH messages with a file, newer than message `after`, oldest first."""
        async def go():
            msgs = await self.bridge.client.get_messages(peer_of(key), limit=BATCH, offset_id=after, reverse=True,
                                                         filter=FILTERS[filter_name]())
            return [{"id": m.id, "name": file_name(m) if m.file else "", "size": (m.file.size or 0) if m.file else 0,
                     "date": m.date.timestamp(), "protected": bool(getattr(m, "noforwards", False))} for m in msgs]
        return self.bridge.run(go(), 90)

    def forward(self, key: str, ids: list[int]) -> list:
        """Copy messages into our group. One entry per id: {msg_id, size}, or None where Telegram wouldn't copy it."""
        async def send(batch):
            res = await self.bridge.client.forward_messages(self.bridge.group, batch, from_peer=peer_of(key),
                                                            drop_author=True, silent=True)
            return [{"msg_id": r.id, "size": r.file.size} if r is not None and r.file else None for r in res]

        async def go():
            try:
                return await send(ids)
            except ChatForwardsRestrictedError:
                return [None] * len(ids)
            except FloodWaitError:
                raise
            except RPCError:
                if len(ids) == 1:
                    return [None]
                out = []                                    # one bad message must not cost the other 99
                for i in ids:
                    try:
                        out += await send([i])
                    except FloodWaitError:
                        raise
                    except RPCError:
                        out.append(None)
                return out
        return self.bridge.run(go(), 180)


# ---------- the worker ----------
class _Stopped(Exception):      # the user pressed stop
    pass


class _Shutdown(Exception):     # the drive is closing (or logged out): keep the job for next time
    pass


class _SourceGone(Exception):   # Telegram refuses this chat: go on with the others
    pass


def _write(path: str, data: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


class Importer(threading.Thread):
    def __init__(self, meta, source, request_path, result_path, job_path, status_path, cancel_path, poll: float = 0.5):
        super().__init__(daemon=True, name="importer")
        self.meta, self.source, self.poll = meta, source, poll
        self.request_path, self.result_path = str(request_path), str(result_path)
        self.job_path, self.status_path, self.cancel_path = str(job_path), str(status_path), str(cancel_path)
        self._stop_ev = threading.Event()
        self._st: dict = {}

    def stop(self) -> None:
        self._stop_ev.set()

    def run(self) -> None:
        while not self._stop_ev.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("import loop error")
                self._stop_ev.wait(NET_RETRY_S)
            self._stop_ev.wait(self.poll)

    def tick(self) -> None:
        self._answer()
        if os.path.exists(self.job_path):
            self.run_job()

    # ---------- questions from the window ----------
    def _answer(self) -> None:
        try:
            with open(self.request_path) as f:
                req = json.load(f)
        except FileNotFoundError:
            return
        except ValueError:
            req = {}
        _remove(self.request_path)
        try:
            if req.get("op") == "sources":
                res = {"ok": True, "sources": self.source.sources()}
            elif req.get("op") == "counts":
                res = {"ok": True, "counts": self.source.counts(req["source"])}
            else:
                res = {"ok": False, "error": "that didn't work. close this window and try again."}
        except FloodWaitError as e:
            res = {"ok": False, "error": f"telegram asked to slow down. try again in {e.seconds + 1} s."}
        except Exception as e:
            log.exception("import request failed")
            res = {"ok": False, "error": f"couldn't ask telegram ({type(e).__name__}). check your connection."}
        _write(self.result_path, dict(res, id=req.get("id", "")))

    # ---------- the job ----------
    def run_job(self) -> None:
        try:
            with open(self.job_path) as f:
                job = json.load(f)
            jid, sources = job["id"], job["sources"]
            types = [t for t in job["types"] if t in TYPES]
        except (OSError, ValueError, KeyError, TypeError):
            log.error("unreadable import job, dropped")
            _remove(self.job_path)
            return
        # counted from nothing on every run: after a restart, files this job already brought in count as imported again
        self._st = dict(job=jid, state="running", names=[s["name"] for s in sources], total=0, imported=0, skipped=0,
                        failed=0, bytes=0, problems=[], why="", wait_until=0)
        self._save()
        try:
            for s in sources:                                # the total first, for the progress bar
                try:
                    c = self._call(lambda: self.source.counts(s["key"]))
                    self._st["total"] += sum(c.get(t, 0) for t in types)
                except _SourceGone:
                    pass
            for s in sources:
                try:
                    for t in types:
                        for filter_name in TYPES[t]:
                            self._import_filter(jid, s, filter_name)
                except _SourceGone:
                    self._st["problems"].append(s["name"])
            self._st["state"] = "done"
        except _Stopped:
            self._st["state"] = "stopped"
        except _Shutdown:
            return
        self._save()
        _remove(self.job_path)
        _remove(self.cancel_path)
        log.info("import %s: %s files (%.1f MB), %s already there, %s not copied", self._st["state"], self._st["imported"],
                 self._st["bytes"] / 1e6, self._st["skipped"], self._st["failed"])

    def _import_filter(self, jid: str, source: dict, filter_name: str) -> None:
        key, chat, after = source["key"], chat_id(source["key"]), 0
        while True:
            page = self._call(lambda: self.source.page(key, filter_name, after))
            if not page or page[-1]["id"] <= after:
                return
            after = page[-1]["id"]
            todo = []
            for m in page:
                by = self.meta.imported_job(chat, m["id"])
                if by == jid:
                    self._st["imported"] += 1
                    self._st["bytes"] += m["size"]
                elif by is not None:
                    self._st["skipped"] += 1
                elif m["protected"] or not m["size"]:
                    self._st["failed"] += 1
                else:
                    todo.append(m)
            if todo:
                copies = self._call(lambda: self.source.forward(key, [m["id"] for m in todo]))
                folders: dict = {}                           # names taken per folder, read fresh for every batch
                for m, copy in zip(todo, copies):
                    if copy is None:
                        self._st["failed"] += 1
                        continue
                    self._add(folders, jid, source, chat, m, copy)
                    self._st["imported"] += 1
                    self._st["bytes"] += copy["size"]
            self._save()

    def _add(self, folders: dict, jid: str, source: dict, chat: int, m: dict, copy: dict) -> None:
        """From Telegram (not encrypted) / chat / year / name"""
        chat_name = "Saved Messages" if source["key"] == "self" else safe_name(source["name"], "Unnamed chat")
        folder = self._folder(folders, 1, ROOT_NAME)
        folder = self._folder(folders, folder, chat_name)
        folder = self._folder(folders, folder, str(time.localtime(m["date"]).tm_year))
        name = safe_name(m["name"], f"File {m['id']}")
        stem, ext = os.path.splitext(name)
        taken, i = self._names(folders, folder), 1
        while True:
            cand = name if i == 1 else f"{stem} {i}{ext}"    # holiday.mp4, holiday 2.mp4
            if cand.lower() not in taken:                    # Finder treats A.jpg and a.jpg as the same name
                taken[cand.lower()] = (None, 0)
                try:
                    self.meta.add_import(folder, cand, copy["size"], m["date"], copy["msg_id"], chat, m["id"], jid)
                    return
                except FileExistsError:
                    pass
            i += 1

    def _names(self, folders: dict, parent: int) -> dict:
        if parent not in folders:
            folders[parent] = {c["name"].lower(): (c["id"], c["is_dir"]) for c in self.meta.children(parent)}
        return folders[parent]

    def _folder(self, folders: dict, parent: int, name: str) -> int:
        taken, i = self._names(folders, parent), 1
        while True:
            cand = name if i == 1 else f"{name} {i}"
            hit = taken.get(cand.lower())
            if hit is None:
                try:
                    node = self.meta.create(parent, cand, True)
                except FileExistsError:
                    node = next(c for c in self.meta.children(parent) if c["name"] == cand)
                taken[cand.lower()] = hit = (node["id"], node["is_dir"])
            if hit[1]:
                return hit[0]
            i += 1                                           # a file sits where the folder should go

    # ---------- waiting, stopping ----------
    def _check(self) -> None:
        if self._stop_ev.is_set():
            raise _Shutdown()
        if os.path.exists(self.cancel_path):
            raise _Stopped()

    def _call(self, fn):
        """One Telegram call that survives 'slow down' and a dropped connection."""
        while True:
            self._check()
            try:
                out = fn()
            except FloodWaitError as e:
                log.warning("flood wait %ss during import", e.seconds)
                self._pause(e.seconds + 1, "slow")
            except AuthLost:
                raise _Shutdown() from None
            except (ConnectionError, TimeoutError, OSError) as e:
                log.warning("import waiting for the connection (%s)", type(e).__name__)
                self._pause(NET_RETRY_S, "offline")
            except RPCError as e:
                log.warning("telegram refused during import: %s", type(e).__name__)
                raise _SourceGone() from None
            else:
                if self._st["state"] == "waiting":
                    self._st.update(state="running", why="", wait_until=0)
                    self._save()
                return out

    def _pause(self, seconds: float, why: str) -> None:
        self._st.update(state="waiting", why=why, wait_until=time.time() + seconds)
        self._save()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._check()
            self._stop_ev.wait(min(0.5, max(0.01, end - time.monotonic())))

    def _save(self) -> None:
        _write(self.status_path, self._st)
