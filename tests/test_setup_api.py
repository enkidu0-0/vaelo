import asyncio
import json
import os
import sys
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from tgdrive import backup, crypto, keystore, paths, setup_app
from tgdrive import telegram as tg
from tgdrive.meta import Meta

SVC = "TGDrive-test-setup-" + uuid.uuid4().hex[:8]
PHONE_CALLS = []


class FakeSession:
    def save(self): return "SESSION-STRING"


class FakeClient:
    def __init__(self): self.session, self.disconnected = FakeSession(), False
    def disconnect(self):                                   # like Telethon: returns an awaitable object, not a coroutine function
        self.disconnected = True
        fut = asyncio.get_event_loop().create_future(); fut.set_result(None); return fut


class FakeService:
    def __init__(self, client_holder=None): self.calls, self.fail = [], None
    def install(self):
        self.calls.append("install")
        if self.fail: raise setup_app.service.ServiceError(self.fail)
    def remove(self): self.calls.append("remove")
    def install_menubar(self): self.calls.append("menubar")


@pytest.fixture
def api(tmp_path, monkeypatch):
    for name in ("APP_SUPPORT", "STAGING_DIR", "LOCAL_DIR", "LOG_DIR", "CACHE_DIR", "MOUNT_POINT"):
        monkeypatch.setattr(paths, name, tmp_path / name.lower())
    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "app_support" / "drive.db")
    monkeypatch.setattr(paths, "STATUS_PATH", tmp_path / "status.json")
    (tmp_path / "app_support").mkdir()
    client = FakeClient()
    async def factory(): return client
    fake_installer = SimpleNamespace(start=lambda: True, progress=lambda: {"phase": "idle"})
    a = setup_app.SetupApi(svc=SVC, client_factory=factory, installer=fake_installer, svc_mod=FakeService())
    a._fake_client = client
    yield a
    for k in (*keystore.REQUIRED, "account_id", "account_name"):
        keystore.delete(k, SVC)


def write_status(state="mounted", message=""):
    paths.STATUS_PATH.write_text(json.dumps({"state": state, "message": message, "updated": time.time()}))


def patch_tg(monkeypatch, **fns):
    for name, fn in fns.items():
        monkeypatch.setattr(tg, name, fn)


def test_the_page_can_only_call_methods_and_all_of_them_exist(api):
    public = [n for n in dir(api) if not n.startswith("_")]
    assert all(callable(getattr(api, n)) for n in public), "state must hide behind _s (pywebview exposes public attributes)"
    ui = Path(setup_app.__file__).parent / "ui"
    used = set(re.findall(r"API\.(\w+)", (ui / "app.js").read_text(encoding="utf-8")))
    mock = set(re.findall(r"^\s+(?:async )?(\w+)\(", (ui / "mock-api.js").read_text(encoding="utf-8"), re.M)) - {"get", "sleep"}
    assert used <= set(public), f"page calls methods the backend lacks: {used - set(public)}"
    assert mock >= used, f"mock lacks methods the page uses: {used - mock}"


def test_send_code_validates_the_number_before_touching_telegram(api, monkeypatch):
    async def boom(*a): raise AssertionError("must not be called")
    patch_tg(monkeypatch, send_code=boom)
    for bad in ("", "12", "abc", "+12", "9876543210"):
        r = api.send_code(bad)
        assert r["ok"] is False and "international format" in r["error"]


def test_send_code_normalises_and_reports_telegram_errors(api, monkeypatch):
    async def ok(client, phone): PHONE_CALLS.append(phone); return "HASH1"
    patch_tg(monkeypatch, send_code=ok)
    assert api.send_code("+91 98765-43210") == {"ok": True} and PHONE_CALLS[-1] == "+919876543210"
    async def flood(client, phone): raise tg.LoginError("telegram says: too many attempts. wait 5 minutes and try again.")
    patch_tg(monkeypatch, send_code=flood)
    r = api.send_code("+919876543210"); assert r == {"ok": False, "error": "telegram says: too many attempts. wait 5 minutes and try again."}


def test_code_and_password_steps(api, monkeypatch):
    seen = {}
    async def sic(client, phone, code, h): seen.update(phone=phone, code=code, h=h); return {"11111": "need_password"}.get(code, "ok")
    async def bad(client, pw): raise tg.LoginError("wrong password. this is your telegram two-step verification password.")
    async def sc(client, phone): return "HASH9"
    patch_tg(monkeypatch, send_code=sc, sign_in_code=sic, sign_in_password=bad)
    api.send_code("+919876543210")
    assert api.sign_in_code("22222") == {"ok": True, "next": "ok"} and seen == {"phone": "+919876543210", "code": "22222", "h": "HASH9"}
    assert api.sign_in_code("11111") == {"ok": True, "next": "password"}
    assert api.sign_in_password("nope")["error"].startswith("wrong password")
    async def wrong(client, phone, code, h): raise tg.LoginError("that code is wrong. check the telegram app and try again.")
    patch_tg(monkeypatch, sign_in_code=wrong)
    assert api.sign_in_code("00000")["ok"] is False


def test_after_login_lists_existing_drives_with_dates(api, monkeypatch):
    async def info(c): return {"id": 7, "premium": False, "name": "Enkidu"}
    async def groups(c, marker): return [(1, 2, "TGDrive Storage", datetime(2026, 11, 2))]
    patch_tg(monkeypatch, account_info=info, find_groups=groups)
    assert api.after_login() == {"existing": [{"name": "TGDrive Storage", "date": "2 nov 2026"}]}
    async def none(c, marker): return []
    patch_tg(monkeypatch, find_groups=none); assert api.after_login() == {"existing": []}


def test_new_drive_prepare_gives_a_valid_recovery_key(api):
    key = api.new_drive_prepare()["key"]
    assert crypto.from_recovery(key) == api._s.master and key.count("-") == 12


def _restore_setup(api, monkeypatch, *, msg=True, db=b"SQLite format 3\x00" + b"x" * 100, tamper=False):
    master = crypto.new_key()
    async def groups(c, marker): return [(11, 22, "TGDrive Storage", datetime(2026, 11, 2))]
    async def info(c): return {"id": 7, "premium": False, "name": "Enkidu"}
    async def latest(c, peer): return SimpleNamespace(id=5) if msg else None
    async def dec(c, peer, m, message, dest):
        if tamper or m != master: raise crypto.InvalidTag()
        Path(dest).write_bytes(db)
    patch_tg(monkeypatch, find_groups=groups, account_info=info)
    monkeypatch.setattr(backup, "find_latest", latest); monkeypatch.setattr(backup, "download_and_decrypt", dec)
    api.after_login()
    return master


def test_restore_paths(api, monkeypatch):
    master = _restore_setup(api, monkeypatch)
    assert api.restore("garbage")["error"] == setup_app.BAD_KEY
    assert api.restore(crypto.to_recovery(crypto.new_key()))["error"] == setup_app.BAD_KEY       # valid format, wrong key
    assert api.restore(crypto.to_recovery(master).lower().replace("-", " ")) == {"ok": True}      # typed in lower case with spaces
    assert api._s.mode == "restore" and api._s.group == (11, 22) and Path(api._s.restored_db).read_bytes().startswith(b"SQLite format 3")


def test_restore_no_backup_and_not_a_database(api, monkeypatch):
    master = _restore_setup(api, monkeypatch, msg=False)
    assert "couldn't find a saved copy" in api.restore(crypto.to_recovery(master))["error"]
    master = _restore_setup(api, monkeypatch, db=b"not a database at all, just text")
    assert api.restore(crypto.to_recovery(master))["error"] == setup_app.BAD_KEY
    assert api._s.mode == "new"                                                               # nothing was accepted


def finish(api, timeout=10):
    assert api.finish_setup() == {"ok": True}
    t = time.time()
    while time.time() - t < timeout:
        p = api.setup_progress()
        if p["done"] or p["error"]:
            return p
        time.sleep(0.02)
    raise AssertionError("did not finish")


def test_finish_new_drive_creates_group_saves_keychain_then_starts_the_service(api, monkeypatch):
    order = []
    async def create(c, marker): order.append("create_group"); return (101, 202)
    async def info(c): return {"id": 7, "premium": False, "name": "Enkidu"}
    patch_tg(monkeypatch, create_group=create, account_info=info)
    api._s.info = {"id": 7, "premium": False, "name": "Enkidu"}
    key = api.new_drive_prepare()["key"]
    paths.DB_PATH.write_bytes(b"old drive index")                                                # a previous drive's index
    class Svc(FakeService):
        def install(s): order.append("disconnected=%s" % api._fake_client.disconnected); write_status("mounted"); super().install()
    api._service = Svc()
    p = finish(api)
    assert p == {"steps": ["done", "done", "done"], "done": True, "error": ""}
    assert order == ["create_group", "disconnected=True"]                                          # golden rule: disconnect BEFORE the daemon starts
    assert keystore.get("group_id", SVC) == "101" and keystore.get("group_hash", SVC) == "202" and keystore.get("session", SVC) == "SESSION-STRING"
    assert crypto.to_recovery(bytes.fromhex(keystore.get("master_key", SVC))) == key and keystore.get("account_name", SVC) == "Enkidu"
    assert not paths.DB_PATH.exists() and list(paths.DB_PATH.parent.glob("drive.db.old-*"))        # old index set aside, not reused
    assert keystore.is_set_up(SVC)


def test_finish_restore_installs_the_decrypted_database_and_makes_no_new_group(api, monkeypatch):
    master = _restore_setup(api, monkeypatch)
    async def create(c, marker): raise AssertionError("restore must not create a group")
    patch_tg(monkeypatch, create_group=create)
    assert api.restore(crypto.to_recovery(master)) == {"ok": True}
    class Svc(FakeService):
        def install(s): write_status("mounted"); super().install()
    api._service = Svc()
    assert finish(api)["done"] and paths.DB_PATH.read_bytes().startswith(b"SQLite format 3")
    assert keystore.get("group_id", SVC) == "11"


def test_finish_reports_service_and_startup_problems(api, monkeypatch):
    async def create(c, marker): return (1, 2)
    patch_tg(monkeypatch, create_group=create)
    api.new_drive_prepare()
    api._service.fail = "move vaelo to your applications folder first, then open it again."
    assert finish(api)["error"] == api._service.fail
    api._service.fail = None; monkeypatch.setattr(api, "_wait_mounted", lambda: (_ for _ in ()).throw(setup_app.service.ServiceError("the drive didn't start in time. open vaelo again to retry.")))
    p = finish(api); assert "didn't start in time" in p["error"] and not p["done"]


def test_wait_mounted_reads_the_daemon_status_file(api):
    write_status("logged_out", "telegram ended this session. open vaelo and log in again.")
    with pytest.raises(setup_app.service.ServiceError, match="telegram ended"): api._wait_mounted(timeout=2)
    paths.STATUS_PATH.write_text(json.dumps({"state": "mounted", "updated": time.time() - 100}))   # stale file = not running
    with pytest.raises(setup_app.service.ServiceError, match="didn't start in time"): api._wait_mounted(timeout=1)
    write_status("mounted"); api._wait_mounted(timeout=2)


def test_finish_refuses_without_a_key(api):
    assert api.finish_setup()["ok"] is False


def test_logout_refuses_while_uploads_are_pending_then_clears_everything(api, monkeypatch):
    ended = []
    class Bye:
        async def connect(self): ended.append("connect")
        async def log_out(self): ended.append("log_out")
    monkeypatch.setattr(tg, "make_client", lambda session="": Bye())
    for k in keystore.REQUIRED: keystore.put(k, "x", SVC)
    m = Meta(paths.DB_PATH); m.create(1, "f", False, size=5, state="staged", staging="/tmp/x"); m.close()
    assert "still uploading" in api.logout()["error"] and keystore.is_set_up(SVC)
    m = Meta(paths.DB_PATH); m.delete_row(m.lookup("/f")["id"]); m.close()
    assert api.logout() == {"ok": True} and not keystore.is_set_up(SVC) and "remove" in api._service.calls
    assert ended == ["connect", "log_out"]                                                        # the session is ended on Telegram's side too


def test_settings_cache_and_reveal_recovery(api, monkeypatch):
    monkeypatch.setattr(setup_app.settings.paths, "APP_SUPPORT", paths.APP_SUPPORT)
    paths.CACHE_DIR.mkdir(parents=True); (paths.CACHE_DIR / "a").write_bytes(b"x" * 1_000_000)
    keystore.put("account_name", "Enkidu", SVC); master = crypto.new_key(); keystore.put("master_key", master.hex(), SVC)
    s = api.settings(); assert s["account"] == "enkidu".capitalize() and s["cache_limit_gb"] == 5 and s["cache_gb"] == 0.0
    api.set_cache_limit(12); assert api.settings()["cache_limit_gb"] == 12
    assert api.clear_cache()["ok"] and not any(paths.CACHE_DIR.rglob("a"))
    assert crypto.from_recovery(api.reveal_recovery()["key"]) == master


def test_save_recovery_writes_a_private_file(api, tmp_path, monkeypatch):
    target = tmp_path / "key.txt"
    api._win = SimpleNamespace(create_file_dialog=lambda kind, save_filename="": str(target))
    monkeypatch.setitem(__import__("sys").modules, "webview", SimpleNamespace(SAVE_DIALOG=1, FileDialog=None))
    r = api.save_recovery("K7QF-2MQX"); assert r["ok"] and "K7QF-2MQX" in target.read_text() 
    assert sys.platform == "win32" or oct(target.stat().st_mode)[-3:] == "600"
    api._win = SimpleNamespace(create_file_dialog=lambda kind, save_filename="": None)
    assert api.save_recovery("K7QF") == {"ok": False}                                             # user cancelled the dialog


def test_trash_list_restore_and_free_up_space_request(api, monkeypatch, tmp_path):
    from tgdrive.meta import ROOT_ID
    monkeypatch.setattr(paths, "PURGE_REQUEST", tmp_path / "app_support" / "purge.request.json")
    monkeypatch.setattr(paths, "PURGE_RESULT", tmp_path / "app_support" / "purge.result.json")
    assert api.trash_list() == {"ok": True, "items": []} and api.settings()["trash_files"] == 0
    m = Meta(paths.DB_PATH)
    a = m.create(ROOT_ID, "a.txt", False, size=2_000_000, state="uploaded", msg_id=7)["id"]
    m.create(ROOT_ID, "keep.txt", False, size=1, state="uploaded", msg_id=8)
    m.trash(a); m.close()
    s = api.settings(); assert (s["trash_files"], s["trash_bytes"]) == (1, 2_000_000)
    items = api.trash_list()["items"]; assert [(i["name"], i["size"]) for i in items] == [("a.txt", 2_000_000)]
    # asking to free the space needs a running drive: it is the only process that may talk to telegram
    write_status("stopped")
    assert api.trash_empty()["ok"] is False and not paths.PURGE_REQUEST.exists()
    write_status("mounted")
    r = api.trash_empty(); assert r["ok"] and json.loads(paths.PURGE_REQUEST.read_text()) == {"id": r["id"]}
    assert api.trash_empty_result(r["id"]) == {"ok": True, "done": False}                     # daemon hasn't answered yet
    paths.PURGE_RESULT.write_text(json.dumps({"id": "someone-else", "ok": True}))
    assert api.trash_empty_result(r["id"])["done"] is False                                    # a stale result is ignored
    paths.PURGE_RESULT.write_text(json.dumps({"id": r["id"], "ok": True, "files": 1, "bytes": 2_000_000, "error": ""}))
    assert api.trash_empty_result(r["id"]) == {"ok": True, "done": True, "files": 1, "bytes": 2_000_000, "error": ""}
    assert api.trash_restore(items[0]["id"])["ok"] and api.trash_list()["items"] == []
    assert api.trash_restore(items[0]["id"])["ok"] is False                                    # already restored


def test_previous_versions_window(api, monkeypatch, tmp_path):
    from tgdrive.meta import Meta
    monkeypatch.setattr(paths, "VERSIONS_REQUEST", tmp_path / "v.req"); monkeypatch.setattr(paths, "VERSIONS_RESULT", tmp_path / "v.res")
    m = Meta(paths.DB_PATH)
    d = m.create(1, "Documents", True)["id"]
    nid = m.create(d, "report.pdf", False, size=10, state="uploaded", msg_id=5, file_uid=b"u" * 16, key_wrapped=b"k", up_size=10)["id"]
    m.update(nid, name="report-final.pdf")
    m.update(nid, state="staged"); m.commit_upload(nid, m.get(nid)["generation"], 6, b"v" * 16, b"k")
    m.close()
    assert api.versions_list()["ok"] is False                                      # opened without a file
    w = setup_app.SetupApi("versions:%d" % nid, svc=SVC, installer=SimpleNamespace(start=lambda: True, progress=lambda: {}),
                           svc_mod=FakeService())
    assert w.state()["page"] == "versions" and w.state()["node"] == nid
    r = w.versions_list()
    assert r["ok"] and r["name"] == "report-final.pdf" and r["folder"] == "Documents" and not r["busy"]
    (v,) = r["versions"]
    assert v["size"] == 10 and v["when"].startswith("today ") and v["old_name"] == "" and r["now"].startswith("today ")
    assert w.versions_do("restore", v["id"])["ok"] is False                       # drive not running
    write_status("mounted")
    x = w.versions_do("restore", v["id"])
    assert x["ok"] and json.loads(paths.VERSIONS_REQUEST.read_text()) == {"id": x["id"], "op": "restore", "node": nid, "version": v["id"]}
    assert w.versions_result(x["id"]) == {"ok": True, "done": False}
    paths.VERSIONS_RESULT.write_text(json.dumps({"id": x["id"], "done": False, "sent": 5, "total": 10}))
    assert w.versions_result(x["id"])["sent"] == 5
    paths.VERSIONS_RESULT.write_text(json.dumps({"id": x["id"], "done": True, "ok": True}))
    assert w.versions_result(x["id"])["done"] is True
    assert w.versions_do("delete", v["id"])["ok"] is False


def test_when_labels():
    now = time.time()
    when = setup_app.SetupApi._when
    assert when(now).startswith("today ") and when(now - 86400).startswith("yesterday ")
    assert when(time.mktime((2024, 3, 5, 9, 0, 0, 0, 0, -1))) == "5 mar 2024"


def test_import_needs_the_drive_and_keeps_one_job(tmp_path, monkeypatch):
    import json, time
    from tgdrive import paths
    for name in ("STATUS_PATH", "IMPORT_REQUEST", "IMPORT_RESULT", "IMPORT_JOB", "IMPORT_STATUS", "IMPORT_CANCEL"):
        monkeypatch.setattr(paths, name, tmp_path / name)
    api = setup_app.SetupApi("import", worker=object())
    src = [{"key": "self", "name": "saved messages"}]
    assert api.state()["page"] == "import"
    assert not api.import_sources()["ok"] and not api.import_start(src, ["photos"])["ok"]       # drive off
    paths.STATUS_PATH.write_text(json.dumps({"state": "mounted", "updated": time.time()}))
    assert not api.import_start([], ["photos"])["ok"] and not api.import_start(src, ["nonsense"])["ok"]
    assert api.import_start(src, ["photos"])["ok"] and not api.import_start(src, ["photos"])["ok"]
    job = json.loads(paths.IMPORT_JOB.read_text())
    assert job["sources"] == src and api.import_state() == {"ok": True, "running": True, "status": None, "drive": True}
    paths.IMPORT_STATUS.write_text(json.dumps({"job": "old", "state": "done"}))                # a previous job's summary
    assert api.import_state()["status"] is None
    paths.IMPORT_STATUS.write_text(json.dumps({"job": job["id"], "state": "done", "wait_until": 0}))
    st = api.import_state()
    assert not st["running"] and st["status"]["state"] == "done"
    paths.IMPORT_JOB.unlink()
    assert api.import_dismiss()["ok"] and api.import_state()["status"] is None
    api.import_start(src, ["photos"])
    assert api.import_stop()["ok"] and paths.IMPORT_CANCEL.exists()
