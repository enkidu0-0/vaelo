"""Delete trashed files from Telegram for good ("free up space"). Never automatic: it only runs when the user asked in the
settings window and confirmed. The settings window cannot talk to Telegram itself (one process per session = the daemon),
so it drops a request file and this thread, inside the daemon, does the work and writes a result file."""
import json
import logging
import os
import threading
import time

log = logging.getLogger("purger")
BATCH = 100
OLD_VERSION_AGE = 30 * 86400            # replaced versions of edited files, kept 30 days like the trash


class Purger(threading.Thread):
    def __init__(self, meta, bridge, cache, request_path, result_path, poll: float = 2.0):
        super().__init__(daemon=True, name="purger")
        self.meta, self.bridge, self.cache = meta, bridge, cache
        self.request_path, self.result_path, self.poll = str(request_path), str(result_path), poll
        self._stop_ev = threading.Event()

    def stop(self) -> None:
        self._stop_ev.set()

    def run(self) -> None:
        while not self._stop_ev.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("purge loop error")
            self._stop_ev.wait(self.poll)

    def tick(self) -> bool:
        """Handle one pending request. Returns True if there was one."""
        try:
            with open(self.request_path) as f:
                req = json.load(f)
        except FileNotFoundError:
            return False
        except ValueError:
            req = {}
        try:
            os.unlink(self.request_path)
        except FileNotFoundError:
            pass
        result = self.purge(req)
        tmp = self.result_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(result, f)
        os.replace(tmp, self.result_path)
        return True

    def purge(self, req: dict) -> dict:
        rid = req.get("id", "")
        try:
            items = self.meta.trash_list()
            if req.get("ids") is not None:
                want = {int(i) for i in req["ids"]}
                items = [i for i in items if i["id"] in want]
            files = freed = 0
            msg_ids, staged = [], []
            plan = []                                         # (top-level node id, its rows)
            for it in items:
                rows = self.meta.subtree_rows(it["id"])
                plan.append((it["id"], rows))
                for r in rows:
                    if r["is_dir"]:
                        continue
                    files += 1
                    freed += r["size"] or 0
                    msg_ids.extend(self.meta.msg_ids_of(r["id"]))   # every part of a big file
                    inflight = self.meta.inflight_get(r["id"])        # a half-uploaded big file
                    if inflight:
                        msg_ids.extend(p[0] for p in inflight["parts"])
                        staged.append(inflight["enc_path"])
                    if r["staging"]:
                        staged.append(r["staging"])
            old = self.meta.old_versions_older_than(OLD_VERSION_AGE) if req.get("ids") is None else []
            everything = msg_ids + old
            for i in range(0, len(everything), BATCH):       # Telegram first: if it fails, the rows stay and can be retried
                self.bridge.delete(everything[i:i + BATCH])
            for m in everything:
                self.cache.drop(m)
            for s in staged:
                try:
                    os.unlink(s)
                except OSError:
                    pass
            for node_id, _rows in plan:
                self.meta.hard_delete(node_id)
            for m in old:
                self.meta.forget_old_version(m)
            if old:
                self.meta.forget_versions_without_messages()
            log.info("purged %s files (%.1f MB) and %s old versions", files, freed / 1e6, len(old))
            return {"id": rid, "ok": True, "files": files, "bytes": freed, "old_versions": len(old), "error": ""}
        except Exception as e:
            log.exception("purge failed")
            return {"id": rid, "ok": False, "files": 0, "bytes": 0, "old_versions": 0,
                    "error": f"couldn't delete from telegram right now ({type(e).__name__}). nothing was lost; try again later."}
