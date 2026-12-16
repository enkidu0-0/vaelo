/* Stand-in backend used ONLY when the page is opened in a normal browser (window.pywebview is undefined).
   Lets every screen and state be exercised without Telegram. Control it with URL params:
   ?preview=1 (draw window chrome + shadow) &page=<name> &mock=<scenario> */
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const Q = new URLSearchParams(location.search || location.hash.slice(1));   // "?a=1"; on Windows it arrives as "#a=1" (see setup_app.page_url)
const MockAPI = (() => {
  let fuse = { phase: "idle", done: 0, total: 25.7, message: "" }, timer = null, steps = null;
  let trash = [{ id: 1, name: "holiday/IMG_0042.jpg", size: 3400000, when: "19 nov 14:50", folder: false }, { id: 2, name: "old notes.txt", size: 2100, when: "18 nov 20:12", folder: false }];
  const key = "K7QF-2MQX-4DLP-APTC-W3ZV-QHNB-5JQE-RU6Y-XG2K-C7MD-LF4S-PPWA-T3VQ";
  return {
    async state() { return { fuse_installed: Q.get("mock") === "fuse-ok", logged_in: false, set_up: false, page: Q.get("page") || "welcome", node: 7 }; },
    async fuse_install() {
      fuse = { phase: "downloading", done: 0, total: 25.7, message: "" };
      clearInterval(timer);
      timer = setInterval(() => {
        if (fuse.phase === "downloading") { fuse.done = Math.min(fuse.total, fuse.done + 1.4); if (fuse.done >= fuse.total) fuse.phase = "verifying"; }
        else if (fuse.phase === "verifying") fuse.phase = "installing";
        else if (fuse.phase === "installing") { fuse.phase = Q.get("mock") === "install-error" ? "error" : "done"; fuse.message = "the download couldn't be checked. check your connection and try again."; clearInterval(timer); }
      }, 350);
      return { ok: true };
    },
    async fuse_progress() { return { ...fuse }; },
    async send_code(phone) { await sleep(500); return phone.replace(/\D/g, "").length < 8 ? { ok: false, error: "that phone number isn't valid. use the international format, e.g. +91 98765 43210." } : { ok: true }; },
    async sign_in_code(code) { await sleep(500); if (code === "00000") return { ok: false, error: "that code is wrong. check the telegram app and try again." }; return code === "11111" ? { ok: true, next: "password" } : { ok: true, next: "ok" }; },
    async sign_in_password(pw) { await sleep(500); return pw === "wrong" ? { ok: false, error: "wrong password. this is your telegram two-step verification password." } : { ok: true }; },
    async after_login() { return { existing: Q.get("mock") === "existing" ? [{ name: "TGDrive Storage", date: "12 nov 2026" }] : [] }; },
    async new_drive_prepare() { return { key }; },
    async copy_text(t) { try { await navigator.clipboard.writeText(t); } catch (e) {} return { ok: true }; },
    async save_recovery() { return { ok: true, path: "~/Desktop/vaelo-recovery-key.txt" }; },
    async restore(k) { await sleep(600); return k.replace(/[^A-Za-z2-7]/g, "").length < 52 ? { ok: false, error: "that key doesn't open this drive. check it and try again." } : { ok: true }; },
    async finish_setup() { steps = { t0: Date.now() }; return { ok: true }; },
    async setup_progress() {
      const e = (Date.now() - steps.t0) / 1000;
      const s = (i) => (e > (i + 1) * 1.4 ? "done" : e > i * 1.4 ? "doing" : "pending");
      const st = [s(0), s(1), s(2)];
      return { steps: st, done: st.every((x) => x === "done"), error: "" };
    },
    async open_drive() { return { ok: true }; },
    async close() { return { ok: true }; },
    async settings() { return { account: "enkidu", cache_gb: 1.2, cache_limit_gb: 5, trash_files: trash.length, trash_bytes: trash.reduce((a, t) => a + t.size, 0), last_backup_ago_s: 1500, free_space_after_upload: true, upload_limit_mbs: 0, upload_limit_choices: [0, 0.5, 1, 2, 4] }; },
    async set_free_space(on) { return { ok: true }; },
    async set_upload_limit(v) { return { ok: true }; },
    async verify_backup() { this._vt = Date.now(); return { ok: true, id: "v1" }; },
    async verify_backup_result(id) { const s = (Date.now() - this._vt) / 1000; return s < 4 ? { ok: true, done: false, step: "reading a few files back from telegram" } : { ok: true, done: true, files_in_backup: 128, files_here: 128, sampled: 5, sample_ok: 5 }; },
    async trash_list() { return { ok: true, items: trash.map((t) => ({ ...t })) }; },
    async trash_restore(id) { trash = trash.filter((t) => t.id !== id); return { ok: true }; },
    async trash_empty() { await sleep(300); return { ok: true, id: "r1" }; },
    async trash_empty_result() { const b = trash.reduce((a, t) => a + t.size, 0), n = trash.length; trash = []; await sleep(800); return { ok: true, done: true, files: n, bytes: b }; },
    async set_cache_limit(g) { return { ok: true }; },
    async clear_cache() { return { ok: true, freed: "1.2 gb" }; },
    async reveal_recovery() { return { ok: true, key }; },
    async add_shortcut() { await sleep(300); return { ok: true, path: "~/Desktop/Vaelo" }; },
    async logout() { return { ok: true }; },
    async import_state() {
      const k = Q.get("mock"), done = { state: "done", names: ["saved messages"], total: 1652, imported: 1610, skipped: 31, failed: 11, bytes: 4.2e9, problems: [] };
      if (k === "idone") return { ok: true, running: false, status: done, drive: true };
      if (k === "iwait") return { ok: true, running: true, drive: true, status: { ...done, state: "waiting", why: "slow", wait_s: 38, imported: 1024, skipped: 0, failed: 0, names: ["saved messages", "design team", "flat 4b"] } };
      if (this._job) { const n = Math.min(1652, Math.round((Date.now() - this._job) / 3)); return n < 1652 ? { ok: true, running: true, drive: true, status: { ...done, state: "running", imported: n, skipped: 0, failed: 0 } } : { ok: true, running: false, drive: true, status: done }; }
      return { ok: true, running: false, status: null, drive: true };
    },
    async import_sources() { this._ir = { sources: [{ key: "self", name: "saved messages", kind: "self" }, { key: "g:1", name: "Design Team", kind: "group" }, { key: "g:2", name: "Flat 4B", kind: "group" }, { key: "c:3:1", name: "Paid Course", kind: "channel", protected: true }, { key: "c:4:1", name: "Movie Club", kind: "channel" }, { key: "u:5:1", name: "Sam", kind: "chat" }, { key: "c:6:1", name: "Recipes", kind: "channel" }] }; return { ok: true, id: "s" }; },
    async import_counts(key) { this._ir = { counts: key === "self" ? { photos: 800, videos: 200, documents: 200, audio: 40 } : { photos: 300, videos: 12, documents: 100, audio: 0 } }; return { ok: true, id: "c" }; },
    async import_result() { await sleep(400); return { ok: true, done: true, ...this._ir }; },
    async import_start() { this._job = Date.now(); return { ok: true }; },
    async import_stop() { this._job = 0; return { ok: true }; },
    async import_dismiss() { this._job = 0; return { ok: true }; },
    async import_show() { return { ok: true }; },
    async versions_list() {
      const vs = Q.get("mock") === "noversions" ? [] : [{ id: 3, when: "today 14:32", stamp: "29 nov 14.32", size: 1900000, old_name: "" }, { id: 2, when: "yesterday 18:05", stamp: "28 nov 18.05", size: 1800000, old_name: "" }, { id: 1, when: "27 nov 09:12", stamp: "27 nov 09.12", size: 1200000, old_name: "draft.pdf" }];
      return { ok: true, name: "report.pdf", folder: "Documents", size: 2400000, busy: false, now: "today 19:12", versions: vs, since: "29 nov" };
    },
    async versions_do(op, id) { this._vo = { op, t: Date.now() }; return { ok: true, id: "x" + id }; },
    async versions_result() { const s = (Date.now() - this._vo.t) / 1000; if (this._vo.op !== "restore" && s < 2.5) return { ok: true, done: false, sent: s / 2.5 * 1.9e6, total: 1.9e6 }; return { ok: true, done: true, name: "report (29 nov 14.32).pdf" }; },
  };
})();
