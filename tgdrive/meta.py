"""Folder tree in SQLite. Telegram holds only bytes; names/folders/keys live here.

Never keep the tree in memory: every call reads SQLite, so CLI commands (trash restore, ...) show up at once.
One connection, check_same_thread=False, a lock around every public method. WAL + busy_timeout so the daemon
and the CLI can both open the file.
"""
import errno
import json
import sqlite3
import threading
import time
from pathlib import Path

TRIG_UPD = """CREATE TRIGGER IF NOT EXISTS nodes_upd AFTER UPDATE ON nodes BEGIN
  INSERT OR REPLACE INTO changes(node_id, seq) VALUES (NEW.id, (SELECT COALESCE(MAX(seq), 0) + 1 FROM changes)); END;"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
  id INTEGER PRIMARY KEY,
  parent_id INTEGER,
  name TEXT NOT NULL,
  is_dir INTEGER NOT NULL,
  size INTEGER NOT NULL DEFAULT 0,
  mtime REAL NOT NULL,
  ctime REAL NOT NULL,
  state TEXT NOT NULL DEFAULT 'uploaded',
  generation INTEGER NOT NULL DEFAULT 0,
  msg_id INTEGER,
  file_uid BLOB,
  key_wrapped BLOB,
  staging TEXT,
  mime TEXT,
  deleted_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS live_names ON nodes(parent_id, name) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS by_parent ON nodes(parent_id);
CREATE TABLE IF NOT EXISTS old_versions (msg_id INTEGER PRIMARY KEY, replaced_at REAL NOT NULL);
-- what each replaced version WAS (PREVIOUS_VERSIONS plan, step 1): enough to read it back later. size/mtime are NULL for a
-- version uploaded before this table existed and changed before the database was upgraded (the size is then in Telegram).
-- parts_json = [[msg_id, first_chunk, n_chunks], ...] for a multi-part file, [] for one message (msg_id).
CREATE TABLE IF NOT EXISTS versions (id INTEGER PRIMARY KEY, node_id INTEGER NOT NULL, path TEXT NOT NULL, size INTEGER,
  mtime REAL, msg_id INTEGER NOT NULL, file_uid BLOB NOT NULL, key_wrapped BLOB NOT NULL, parts_json TEXT NOT NULL,
  replaced_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS versions_by_node ON versions(node_id);
-- "Import from Telegram": which chat message each imported file came from, so importing again skips it. An imported file is
-- NOT encrypted: its node has a msg_id but no file_uid/key_wrapped. A version row of such a file holds b'' for both.
CREATE TABLE IF NOT EXISTS imports (src_chat INTEGER NOT NULL, src_msg INTEGER NOT NULL, node_id INTEGER NOT NULL,
  job TEXT NOT NULL, PRIMARY KEY (src_chat, src_msg));
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS parts (node_id INTEGER NOT NULL, idx INTEGER NOT NULL, msg_id INTEGER NOT NULL,
  first_chunk INTEGER NOT NULL, n_chunks INTEGER NOT NULL, PRIMARY KEY (node_id, idx));
-- change feed for the native Finder drive: the newest change number per node (insert / update / delete), kept by triggers
CREATE TABLE IF NOT EXISTS changes (node_id INTEGER PRIMARY KEY, seq INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS changes_by_seq ON changes(seq);
CREATE TRIGGER IF NOT EXISTS nodes_ins AFTER INSERT ON nodes BEGIN
  INSERT OR REPLACE INTO changes(node_id, seq) VALUES (NEW.id, (SELECT COALESCE(MAX(seq), 0) + 1 FROM changes)); END;
{TRIG_UPD}
CREATE TRIGGER IF NOT EXISTS nodes_del AFTER DELETE ON nodes BEGIN
  INSERT OR REPLACE INTO changes(node_id, seq) VALUES (OLD.id, (SELECT COALESCE(MAX(seq), 0) + 1 FROM changes)); END;
CREATE TABLE IF NOT EXISTS inflight (node_id INTEGER PRIMARY KEY, generation INTEGER NOT NULL, file_uid BLOB NOT NULL,
  key_wrapped BLOB NOT NULL, enc_path TEXT NOT NULL, enc_size INTEGER NOT NULL, parts_json TEXT NOT NULL);
""".replace("{TRIG_UPD}", TRIG_UPD)
# up_size/up_mtime = size and date of the version that is in Telegram now (size/mtime change as soon as a file is written to)
UPDATABLE = {"name", "size", "mtime", "ctime", "state", "msg_id", "file_uid", "key_wrapped", "staging", "mime",
             "up_size", "up_mtime"}
ROOT_ID = 1


class Meta:
    def __init__(self, path):
        self._lock = threading.RLock()            # NOT named `lock`: irrelevant here, but keep the habit
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.executescript(SCHEMA)
        self._upgrade()
        now = time.time()
        self._db.execute("INSERT OR IGNORE INTO kv (k, v) VALUES ('versions_since', ?)", (str(now),))  # first day versions were kept
        self._db.execute("INSERT OR IGNORE INTO nodes (id, parent_id, name, is_dir, mtime, ctime) "
                         "VALUES (1, NULL, '', 1, ?, ?)", (now, now))

    def _upgrade(self) -> None:
        """Databases from before previous versions were kept: add up_size/up_mtime. Files in Telegram and unchanged get their
        size and date. The update trigger is off meanwhile, so the native drive doesn't see every file as changed."""
        cols = {r["name"] for r in self._db.execute("PRAGMA table_info(nodes)")}
        if "up_size" in cols:
            return
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.execute("ALTER TABLE nodes ADD COLUMN up_size INTEGER")
            self._db.execute("ALTER TABLE nodes ADD COLUMN up_mtime REAL")
            self._db.execute("DROP TRIGGER IF EXISTS nodes_upd")
            self._db.execute("UPDATE nodes SET up_size=size, up_mtime=mtime WHERE state='uploaded' AND msg_id IS NOT NULL")
            self._db.execute(TRIG_UPD)
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    # ---------- helpers ----------
    def _one(self, sql, args=()):
        r = self._db.execute(sql, args).fetchone()
        return dict(r) if r else None

    def _all(self, sql, args=()):
        return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    @staticmethod
    def _split(path: str) -> list[str]:
        return [p for p in path.split("/") if p]

    # ---------- reading ----------
    def get(self, node_id: int):
        with self._lock:
            return self._one("SELECT * FROM nodes WHERE id=?", (node_id,))

    def lookup(self, path: str):
        """Live (not trashed) node for '/a/b/c', or None. '/' is the root."""
        with self._lock:
            cur = self._one("SELECT * FROM nodes WHERE id=?", (ROOT_ID,))
            for part in self._split(path):
                if not cur["is_dir"]:
                    return None
                cur = self._one("SELECT * FROM nodes WHERE parent_id=? AND name=? AND deleted_at IS NULL",
                                (cur["id"], part))
                if cur is None:
                    return None
            return cur

    def children(self, dir_id: int) -> list[dict]:
        with self._lock:
            return self._all("SELECT * FROM nodes WHERE parent_id=? AND deleted_at IS NULL ORDER BY name", (dir_id,))

    def trashed_children(self, dir_id: int, stamp: float) -> list[dict]:
        """What was trashed together with this (trashed) folder: its children with the same trash timestamp."""
        with self._lock:
            return self._all("SELECT * FROM nodes WHERE parent_id=? AND deleted_at=? ORDER BY name", (dir_id, stamp))

    def path_of(self, node_id: int) -> str:
        with self._lock:
            parts = []
            cur = self._one("SELECT * FROM nodes WHERE id=?", (node_id,))
            while cur and cur["parent_id"] is not None:
                parts.append(cur["name"])
                cur = self._one("SELECT * FROM nodes WHERE id=?", (cur["parent_id"],))
            return "/" + "/".join(reversed(parts))

    # ---------- creating / changing ----------
    def create(self, parent_id: int, name: str, is_dir: bool, **fields) -> dict:
        """New node. FileExistsError if a live node with that name exists; FileNotFoundError/NotADirectoryError
        if the parent is missing/trashed/not a folder."""
        if not name or "/" in name or name in (".", ".."):
            raise ValueError("bad name")
        bad = set(fields) - UPDATABLE
        if bad:
            raise ValueError(f"unknown fields {bad}")
        with self._lock:
            parent = self._one("SELECT * FROM nodes WHERE id=? AND deleted_at IS NULL", (parent_id,))
            if parent is None:
                raise FileNotFoundError("parent folder does not exist")
            if not parent["is_dir"]:
                raise NotADirectoryError("parent is not a folder")
            now = time.time()
            cols = {"parent_id": parent_id, "name": name, "is_dir": 1 if is_dir else 0,
                    "mtime": now, "ctime": now, **fields}
            try:
                cur = self._db.execute(
                    f"INSERT INTO nodes ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", list(cols.values()))
            except sqlite3.IntegrityError:
                raise FileExistsError(name) from None
            return self._one("SELECT * FROM nodes WHERE id=?", (cur.lastrowid,))

    def update(self, node_id: int, **fields) -> None:
        bad = set(fields) - UPDATABLE
        if bad:
            raise ValueError(f"unknown fields {bad}")
        if not fields:
            return
        with self._lock:
            sets = ",".join(f"{k}=?" for k in fields)
            self._db.execute(f"UPDATE nodes SET {sets} WHERE id=?", [*fields.values(), node_id])

    def touch_write(self, node_id: int, new_size: int) -> int:
        """Called on every write/truncate: size, mtime and generation+1 (upload race check). Returns generation."""
        with self._lock:
            self._db.execute("UPDATE nodes SET size=?, mtime=?, generation=generation+1 WHERE id=?",
                             (new_size, time.time(), node_id))
            return self._one("SELECT generation FROM nodes WHERE id=?", (node_id,))["generation"]

    def _descendants(self, node_id: int) -> list[int]:
        rows = self._db.execute(
            "WITH RECURSIVE d(id) AS (SELECT id FROM nodes WHERE parent_id=? UNION ALL "
            "SELECT n.id FROM nodes n JOIN d ON n.parent_id=d.id) SELECT id FROM d", (node_id,)).fetchall()
        return [r[0] for r in rows]

    def rename(self, node_id: int, new_parent_id: int, new_name: str) -> None:
        """Move/rename. A live node already at the target is trashed first (what `mv` over a file means), but a
        non-empty folder target raises ENOTEMPTY and moving a folder into itself raises EINVAL."""
        if not new_name or "/" in new_name:
            raise ValueError("bad name")
        with self._lock:
            node = self._one("SELECT * FROM nodes WHERE id=? AND deleted_at IS NULL", (node_id,))
            parent = self._one("SELECT * FROM nodes WHERE id=? AND deleted_at IS NULL AND is_dir=1", (new_parent_id,))
            if node is None or node["id"] == ROOT_ID:
                raise FileNotFoundError("source")
            if parent is None:
                raise FileNotFoundError("target folder")
            if node["is_dir"] and (new_parent_id == node_id or new_parent_id in self._descendants(node_id)):
                raise OSError(errno.EINVAL, "cannot move a folder into itself")
            clash = self._one("SELECT * FROM nodes WHERE parent_id=? AND name=? AND deleted_at IS NULL",
                              (new_parent_id, new_name))
            if clash and clash["id"] != node_id:
                if clash["is_dir"] and self.children(clash["id"]):
                    raise OSError(errno.ENOTEMPTY, "target folder is not empty")
                self._trash_locked(clash["id"])
            self._db.execute("UPDATE nodes SET parent_id=?, name=?, mtime=? WHERE id=?",
                             (new_parent_id, new_name, time.time(), node_id))

    # ---------- trash ----------
    def _trash_locked(self, node_id: int) -> None:
        now = time.time()                                    # ONE timestamp for the whole subtree (restore uses it)
        ids = [node_id, *self._descendants(node_id)]
        self._db.executemany("UPDATE nodes SET deleted_at=? WHERE id=? AND deleted_at IS NULL",
                             [(now, i) for i in ids])

    def trash(self, node_id: int) -> None:
        with self._lock:
            if node_id == ROOT_ID:
                raise PermissionError("cannot delete the root")
            self._trash_locked(node_id)

    def trash_list(self) -> list[dict]:
        """Top-level trashed items (a trashed folder is listed once, not all its children)."""
        with self._lock:
            return self._all(
                "SELECT n.* FROM nodes n LEFT JOIN nodes p ON p.id=n.parent_id "
                "WHERE n.deleted_at IS NOT NULL AND (p.deleted_at IS NULL OR p.deleted_at != n.deleted_at) "
                "ORDER BY n.deleted_at DESC")

    def restore(self, node_id: int) -> dict:
        """Bring a trashed item (and what was trashed with it) back. If the name is taken now, ' (restored)' is
        added; if the old parent is gone/trashed, it goes to the root."""
        with self._lock:
            node = self._one("SELECT * FROM nodes WHERE id=? AND deleted_at IS NOT NULL", (node_id,))
            if node is None:
                raise FileNotFoundError("not in the trash")
            stamp = node["deleted_at"]
            parent = self._one("SELECT * FROM nodes WHERE id=? AND deleted_at IS NULL", (node["parent_id"],))
            parent_id = parent["id"] if parent else ROOT_ID
            name = node["name"]
            while self._one("SELECT 1 FROM nodes WHERE parent_id=? AND name=? AND deleted_at IS NULL",
                            (parent_id, name)):
                stem, dot, ext = name.rpartition(".")
                name = (f"{stem} (restored).{ext}" if dot and stem else f"{name} (restored)")
            self._db.execute("UPDATE nodes SET parent_id=?, name=?, deleted_at=NULL WHERE id=?",
                             (parent_id, name, node_id))
            self._db.execute("UPDATE nodes SET deleted_at=NULL WHERE deleted_at=? AND id IN (%s)" %
                             ",".join("?" * max(1, len(self._descendants(node_id)))),
                             [stamp, *(self._descendants(node_id) or [-1])])
            return self._one("SELECT * FROM nodes WHERE id=?", (node_id,))

    def subtree_rows(self, node_id: int) -> list[dict]:
        """The node itself plus everything below it (trashed or not) - what a purge has to delete."""
        with self._lock:
            ids = [node_id, *self._descendants(node_id)]
            return [r for r in (self._one("SELECT * FROM nodes WHERE id=?", (i,)) for i in ids) if r]

    def trash_totals(self) -> tuple[int, int]:
        """(number of trashed FILES with content, their bytes; empty placeholders Finder leaves behind are not worth showing) - what the settings page shows."""
        with self._lock:
            r = self._one("SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS b FROM nodes WHERE deleted_at IS NOT NULL AND is_dir=0 AND size>0")
            return r["n"], r["b"]

    def purge_candidates(self, older_than_s: float) -> list[dict]:
        with self._lock:
            return self._all("SELECT * FROM nodes WHERE deleted_at IS NOT NULL AND deleted_at < ?",
                             (time.time() - older_than_s,))

    def hard_delete(self, node_id: int) -> None:
        """Remove a TRASHED node (and its trashed descendants) from the database for good."""
        with self._lock:
            node = self._one("SELECT * FROM nodes WHERE id=? AND deleted_at IS NOT NULL", (node_id,))
            if node is None:
                raise PermissionError("only trashed items can be deleted for good")
            ids = [node_id, *self._descendants(node_id)]
            self._db.executemany("DELETE FROM nodes WHERE id=? AND deleted_at IS NOT NULL", [(i,) for i in ids])
            self._db.executemany("DELETE FROM parts WHERE node_id=?", [(i,) for i in ids])
            self._db.executemany("DELETE FROM inflight WHERE node_id=?", [(i,) for i in ids])
            self._forget_rows_about(ids)

    def _forget_rows_about(self, ids) -> None:
        """SQLite can hand a deleted node's id to a new file: nothing that described the old one may survive it."""
        self._db.executemany("DELETE FROM versions WHERE node_id=?", [(i,) for i in ids])
        self._db.executemany("DELETE FROM imports WHERE node_id=?", [(i,) for i in ids])

    # ---------- files imported from other chats ----------
    def imported_job(self, src_chat: int, src_msg: int):
        """The import job that brought this message in, or None if it isn't in the drive (never imported, or deleted since)."""
        with self._lock:
            r = self._one("SELECT i.job FROM imports i JOIN nodes n ON n.id=i.node_id "
                          "WHERE i.src_chat=? AND i.src_msg=? AND n.deleted_at IS NULL", (src_chat, src_msg))
            return r["job"] if r else None

    def add_import(self, parent_id: int, name: str, size: int, when: float, msg_id: int, src_chat: int, src_msg: int,
                   job: str) -> dict:
        """A file that is already in our group as a plain (unencrypted) message. FileExistsError if the name is taken."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                node = self.create(parent_id, name, False, size=size, state="uploaded", msg_id=msg_id, mtime=when,
                                   ctime=when, up_size=size, up_mtime=when)
                self._db.execute("INSERT OR REPLACE INTO imports (src_chat, src_msg, node_id, job) VALUES (?,?,?,?)",
                                 (src_chat, src_msg, node["id"], job))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            return node

    # ---------- upload queue / versions / kv ----------
    def pending_uploads(self) -> list[dict]:
        with self._lock:
            return self._all("SELECT * FROM nodes WHERE is_dir=0 AND state IN ('staged','uploading') "
                             "AND size>0 AND deleted_at IS NULL ORDER BY id")

    def pending_empty(self) -> list[dict]:
        """Files that ended up with 0 bytes (touch, truncate to 0): never uploaded, just finalised."""
        with self._lock:
            return self._all("SELECT * FROM nodes WHERE is_dir=0 AND state='staged' AND size=0 AND deleted_at IS NULL")

    def requeue_uploading(self) -> None:
        with self._lock:
            self._db.execute("UPDATE nodes SET state='staged' WHERE state='uploading'")

    def commit_upload(self, node_id: int, expected_gen: int, msg_id: int, uid: bytes, key_wrapped: bytes):
        """Atomically mark a file uploaded - only if it was not written to meanwhile (generation unchanged).
        Returns (True, old_msg_id_or_None) or (False, None). The replaced message goes into old_versions."""
        with self._lock:
            n = self._one("SELECT * FROM nodes WHERE id=?", (node_id,))
            if n is None or n["generation"] != expected_gen:
                return False, None
            old = self._msg_ids_locked(n)
            self._save_version_locked(n)
            self._db.execute("UPDATE nodes SET state='uploaded', msg_id=?, file_uid=?, key_wrapped=?, staging=NULL, up_size=?, "
                             "up_mtime=? WHERE id=? AND generation=?",
                             (msg_id, uid, key_wrapped, n["size"], n["mtime"], node_id, expected_gen))
            self._db.execute("DELETE FROM parts WHERE node_id=?", (node_id,))
            for m in old:
                self.add_old_version(m)
            return True, n["msg_id"]

    def finalize_empty(self, node_id: int, expected_gen: int):
        with self._lock:
            n = self._one("SELECT * FROM nodes WHERE id=?", (node_id,))
            if n is None or n["generation"] != expected_gen or n["size"] != 0:
                return False, None
            old = self._msg_ids_locked(n)
            self._save_version_locked(n)
            self._db.execute("UPDATE nodes SET state='uploaded', msg_id=NULL, file_uid=NULL, key_wrapped=NULL, "
                             "staging=NULL, up_size=0, up_mtime=? WHERE id=?", (n["mtime"], node_id))
            self._db.execute("DELETE FROM parts WHERE node_id=?", (node_id,))
            for m in old:
                self.add_old_version(m)
            return True, n["msg_id"]

    def delete_row(self, node_id: int) -> None:
        """Remove a node outright (local-only junk like .DS_Store; never for real files - those go to the trash)."""
        with self._lock:
            self._db.execute("DELETE FROM nodes WHERE id=?", (node_id,))
            self._forget_rows_about([node_id])

    # ---------- multi-part files ----------
    def parts_of(self, node_id: int) -> list[dict]:
        """The parts of a multi-part file, in order. [] = a normal single-message file."""
        with self._lock:
            return self._all("SELECT * FROM parts WHERE node_id=? ORDER BY idx", (node_id,))

    def _msg_ids_locked(self, n) -> list[int]:
        rows = self._all("SELECT msg_id FROM parts WHERE node_id=? ORDER BY idx", (n["id"],))
        if rows:
            return [r["msg_id"] for r in rows]
        return [n["msg_id"]] if n["msg_id"] else []

    def msg_ids_of(self, node_id: int) -> list[int]:
        """Every Telegram message holding the CURRENT version of a file."""
        with self._lock:
            n = self._one("SELECT * FROM nodes WHERE id=?", (node_id,))
            return self._msg_ids_locked(n) if n else []

    def commit_upload_parts(self, node_id: int, expected_gen: int, parts: list, uid: bytes, key_wrapped: bytes):
        """Like commit_upload, for a file uploaded as several messages. parts = [(msg_id, first_chunk, n_chunks), ...].
        Returns (True, old_msg_ids) or (False, None) if the file was written to meanwhile."""
        with self._lock:
            n = self._one("SELECT * FROM nodes WHERE id=?", (node_id,))
            if n is None or n["generation"] != expected_gen or not parts:
                return False, None
            old = self._msg_ids_locked(n)
            self._save_version_locked(n)
            self._db.execute("UPDATE nodes SET state='uploaded', msg_id=?, file_uid=?, key_wrapped=?, staging=NULL, up_size=?, "
                             "up_mtime=? WHERE id=? AND generation=?",
                             (parts[0][0], uid, key_wrapped, n["size"], n["mtime"], node_id, expected_gen))
            self._db.execute("DELETE FROM parts WHERE node_id=?", (node_id,))
            self._db.executemany("INSERT INTO parts (node_id, idx, msg_id, first_chunk, n_chunks) VALUES (?,?,?,?,?)",
                                 [(node_id, i, m, f, c) for i, (m, f, c) in enumerate(parts)])
            self._db.execute("DELETE FROM inflight WHERE node_id=?", (node_id,))
            for m in old:
                self.add_old_version(m)
            return True, old

    # in-flight multi-part uploads (resume after a crash/restart)
    def inflight_get(self, node_id: int):
        with self._lock:
            r = self._one("SELECT * FROM inflight WHERE node_id=?", (node_id,))
        if r:
            r["parts"] = [tuple(p) for p in json.loads(r["parts_json"])]
        return r

    def inflight_all(self) -> list[dict]:
        with self._lock:
            rows = self._all("SELECT * FROM inflight")
        for r in rows:
            r["parts"] = [tuple(p) for p in json.loads(r["parts_json"])]
        return rows

    def inflight_put(self, node_id: int, generation: int, uid: bytes, key_wrapped: bytes, enc_path: str, enc_size: int):
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO inflight (node_id, generation, file_uid, key_wrapped, enc_path, "
                             "enc_size, parts_json) VALUES (?,?,?,?,?,?,'[]')",
                             (node_id, generation, uid, key_wrapped, str(enc_path), enc_size))

    def inflight_add_part(self, node_id: int, msg_id: int, first_chunk: int, n_chunks: int) -> None:
        with self._lock:
            r = self._one("SELECT parts_json FROM inflight WHERE node_id=?", (node_id,))
            if r is None:
                raise KeyError("no in-flight upload for this file")
            parts = json.loads(r["parts_json"]) + [[msg_id, first_chunk, n_chunks]]
            self._db.execute("UPDATE inflight SET parts_json=? WHERE node_id=?", (json.dumps(parts), node_id))

    def inflight_delete(self, node_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM inflight WHERE node_id=?", (node_id,))

    def _save_version_locked(self, n: dict) -> None:
        """Before a file's Telegram copy is replaced: remember what that copy was, so it can be read back (versions_of)."""
        if not n["msg_id"]:
            return                                           # nothing in Telegram yet (first upload, or an empty file)
        parts = [[r["msg_id"], r["first_chunk"], r["n_chunks"]]
                 for r in self._all("SELECT * FROM parts WHERE node_id=? ORDER BY idx", (n["id"],))]
        self._db.execute("INSERT INTO versions (node_id, path, size, mtime, msg_id, file_uid, key_wrapped, parts_json, "
                         "replaced_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (n["id"], self.path_of(n["id"]), n.get("up_size"), n.get("up_mtime"), n["msg_id"], n["file_uid"] or b"",
                          n["key_wrapped"] or b"", json.dumps(parts), time.time()))

    def has_versions(self, node_id: int) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM versions WHERE node_id=? LIMIT 1", (node_id,)).fetchone() is not None

    def versions_of(self, node_id: int) -> list[dict]:
        """Earlier versions of a file, newest first. Each is shaped like a node (size, msg_id, file_uid, key_wrapped) plus
        `parts` in parts_of() form and id=None, so ChunkCache.read can read it as it is."""
        with self._lock:
            rows = self._all("SELECT * FROM versions WHERE node_id=? ORDER BY replaced_at DESC, id DESC", (node_id,))
        for r in rows:
            r["version_id"], r["id"] = r["id"], None
            r["name"] = r["path"].rsplit("/", 1)[-1]
            r["parts"] = [dict(msg_id=m, first_chunk=f, n_chunks=c) for m, f, c in json.loads(r.pop("parts_json"))]
        return rows

    def version(self, version_id: int):
        """One earlier version (versions_of shape), or None."""
        with self._lock:
            r = self._one("SELECT node_id FROM versions WHERE id=?", (version_id,))
        if r is None:
            return None
        return next((v for v in self.versions_of(r["node_id"]) if v["version_id"] == version_id), None)

    def restore_version(self, node_id: int, version_id: int) -> str:
        """The file goes back to an earlier version without uploading anything: it points at that version's Telegram copy
        again, and the copy it had becomes a version itself (so nothing is lost). Returns "" or why it can't be done now:
        gone / busy (still uploading or being changed) / nosize."""
        with self._lock:
            n = self._one("SELECT * FROM nodes WHERE id=?", (node_id,))
            v = self._one("SELECT * FROM versions WHERE id=?", (version_id,))
            if n is None or v is None or v["node_id"] != node_id or n["deleted_at"] is not None:
                return "gone"
            if n["state"] != "uploaded":
                return "busy"
            if v["size"] is None:
                return "nosize"
            parts = json.loads(v["parts_json"])
            msgs = [p[0] for p in parts] or [v["msg_id"]]
            old = self._msg_ids_locked(n)
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._save_version_locked(n)
                for m in old:
                    self.add_old_version(m)
                now = time.time()
                self._db.execute("UPDATE nodes SET msg_id=?, file_uid=?, key_wrapped=?, size=?, mtime=?, up_size=?, up_mtime=?, "
                                 "generation=generation+1, staging=NULL WHERE id=?",
                                 (v["msg_id"], v["file_uid"] or None, v["key_wrapped"] or None, v["size"], now, v["size"], now,
                                  node_id))
                self._db.execute("DELETE FROM parts WHERE node_id=?", (node_id,))
                self._db.executemany("INSERT INTO parts (node_id, idx, msg_id, first_chunk, n_chunks) VALUES (?,?,?,?,?)",
                                     [(node_id, i, m, f, c) for i, (m, f, c) in enumerate(parts)])
                self._db.executemany("DELETE FROM old_versions WHERE msg_id=?", [(m,) for m in msgs])  # in use again: never purge
                self._db.execute("DELETE FROM versions WHERE id=?", (version_id,))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            return ""

    def forget_versions_without_messages(self) -> int:
        """After old messages were deleted from Telegram (purge): drop the versions that pointed at them."""
        with self._lock:
            kept = {r["msg_id"] for r in self._all("SELECT msg_id FROM old_versions")}
            gone = []
            for r in self._all("SELECT id, msg_id, parts_json FROM versions"):
                msgs = [p[0] for p in json.loads(r["parts_json"])] or [r["msg_id"]]
                if not all(m in kept for m in msgs):
                    gone.append((r["id"],))
            self._db.executemany("DELETE FROM versions WHERE id=?", gone)
            return len(gone)

    def add_old_version(self, msg_id: int) -> None:
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO old_versions (msg_id, replaced_at) VALUES (?,?)",
                             (msg_id, time.time()))

    def old_versions_older_than(self, older_than_s: float) -> list[int]:
        with self._lock:
            return [r["msg_id"] for r in self._all("SELECT msg_id FROM old_versions WHERE replaced_at < ?",
                                                   (time.time() - older_than_s,))]

    def forget_old_version(self, msg_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM old_versions WHERE msg_id=?", (msg_id,))

    def kv_get(self, k: str, default=None):
        with self._lock:
            r = self._one("SELECT v FROM kv WHERE k=?", (k,))
            return r["v"] if r else default

    def kv_set(self, k: str, v: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO kv (k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def backup_to(self, dest_path) -> None:
        """Consistent snapshot using SQLite's backup API (safe while the drive is running)."""
        with self._lock:
            out = sqlite3.connect(str(dest_path))
            try:
                self._db.backup(out)
            finally:
                out.close()

    def change_token(self) -> tuple:
        """Changes whenever the database is written - by this connection (total_changes) or by another process such as
        `cli trash restore` (data_version). Used to know whether a new backup is needed."""
        with self._lock:
            return (self._db.total_changes, self._db.execute("PRAGMA data_version").fetchone()[0])

    def touch_change(self, node_id: int) -> None:
        """Put a node in the change feed without changing it (its upload-problem badge appeared or went away)."""
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO changes(node_id, seq) VALUES (?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM changes))",
                             (node_id,))

    def change_seq(self) -> int:
        """The newest change number (the native drive's working-set anchor)."""
        with self._lock:
            return self._one("SELECT COALESCE(MAX(seq), 0) AS s FROM changes")["s"]

    def changes_since(self, seq: int, limit: int = 500) -> list[dict]:
        """[{node_id, seq, row-or-None}] for nodes changed after `seq`, oldest change first. row None = the node is gone for good."""
        with self._lock:
            out = []
            for c in self._all("SELECT node_id, seq FROM changes WHERE seq > ? ORDER BY seq LIMIT ?", (seq, limit)):
                out.append({"node_id": c["node_id"], "seq": c["seq"], "row": self._one("SELECT * FROM nodes WHERE id=?", (c["node_id"],))})
            return out

    def node_count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM nodes WHERE id != 1").fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._db.close()
