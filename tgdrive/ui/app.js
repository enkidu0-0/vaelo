/* Setup window controller. One file, no framework. Talks to Python through window.pywebview.api
   (see tgdrive/setup_app.py); in a plain browser it talks to MockAPI (mock-api.js). */
window.__errs = []; window.addEventListener("error", (e) => window.__errs.push(String(e.message) + " @" + e.lineno)); window.addEventListener("unhandledrejection", (e) => window.__errs.push("promise: " + String(e.reason)));
const $ = (s, r = document) => r.querySelector(s);
const I = {
  undo: '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12a8 8 0 1 0 2.3-5.6"/><path d="M4 4v4h4"/></svg>',
  copy: '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="8" width="12" height="12" rx="2.5"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/></svg>',
  clock: '<svg class="ink" width="66" height="66" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>',
  lock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="11" width="14" height="9" rx="2.5"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/><circle cx="12" cy="15.5" r="1" fill="currentColor"/></svg>',
  face: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="4.5"/><path d="M9.5 8.5v2.5M15 8.5v2.5M8 15c2.4 2.4 5.6 2.4 8 0M12 7v6"/></svg>',
  layers: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4 3 8.5 12 13l9-4.5L12 4Z"/><path d="m3 12.5 9 4.5 9-4.5"/><path d="m3 16.5 9 4.5 9-4.5"/></svg>',
  info: '<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" fill="currentColor"/><rect x="11" y="10.5" width="2" height="6.5" rx="1" style="fill:var(--bg)"/><circle cx="12" cy="7.6" r="1.3" style="fill:var(--bg)"/></svg>',
  infoBlue: '<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" fill="#0a7aff"/><rect x="11" y="10.5" width="2" height="6.5" rx="1" fill="#fff"/><circle cx="12" cy="7.6" r="1.3" fill="#fff"/></svg>',
  eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>',
  eyeOff: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3l18 18M10.6 5.1A10 10 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-3.2 4M6.5 6.6A16 16 0 0 0 2 12s3.6 7 10 7c1.7 0 3.2-.4 4.5-1M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>',
  plus: '<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M14 5v18M5 14h18"/></svg>',
  restore: '<svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 14a9 9 0 1 0 3-6.7M5 5v5h5"/><path d="M14 9v5l3 2"/></svg>',
  chev: '<svg class="chev" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 2 5 5-5 5"/></svg>',
  down: '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m2 4 4 4 4-4"/></svg>',
  tick: '<svg viewBox="0 0 14 14" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="m2.5 7.5 3 3 6-7"/></svg>',
  person: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M4.5 20c.8-4 3.8-6 7.5-6s6.7 2 7.5 6"/></svg>',
  stack: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4 3 8.5 12 13l9-4.5L12 4Z"/><path d="m3 12.5 9 4.5 9-4.5"/><path d="m3 16.5 9 4.5 9-4.5"/></svg>',
  shield: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="11" width="14" height="9" rx="2.5"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>',
  trash: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M9 7V4.5h6V7M6.5 7l1 13h9l1-13M10 11v6M14 11v6"/></svg>',
  about: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="12" cy="12" r="9.5"/><path d="M12 11v6M12 7.5v.01"/></svg>',
  // art drawn in code (no third-party logos): helper box with gear + download badge, lock tile, key
  helper: '<svg width="108" height="96" viewBox="0 0 108 96" fill="none"><rect x="14" y="10" width="80" height="76" rx="20" fill="#f1f1f3" stroke="#d9d9de" stroke-width="2"/><g transform="translate(54 46)" stroke="#111" stroke-width="3.2" stroke-linecap="round"><circle r="12" fill="#fff"/><circle r="4.5" fill="#111" stroke="none"/><path d="M0-12v-6M0 12v6M-12 0h-6M12 0h6M-8.5-8.5l-4.2-4.2M8.5 8.5l4.2 4.2M8.5-8.5l4.2-4.2M-8.5 8.5l-4.2 4.2"/></g><circle cx="86" cy="76" r="14" fill="#0a7aff" stroke="#fff" stroke-width="3"/><path d="M86 69v10m-4.5-4 4.5 4.5 4.5-4.5" stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  lockTile: '<svg width="76" height="76" viewBox="0 0 76 76" fill="none"><rect x="4" y="4" width="68" height="68" rx="18" fill="#1b1b1d"/><rect x="22" y="35" width="32" height="24" rx="6" fill="#fff"/><path d="M28 35v-6a10 10 0 0 1 20 0v6" stroke="#fff" stroke-width="5" stroke-linecap="round" fill="none"/><circle cx="38" cy="46" r="3" fill="#1b1b1d"/><rect x="36.8" y="46" width="2.4" height="8" rx="1.2" fill="#1b1b1d"/></svg>',
  key: '<svg width="96" height="84" viewBox="0 0 96 84" fill="none"><g transform="rotate(-38 48 42)"><circle cx="68" cy="34" r="17" fill="#111"/><circle cx="73" cy="29" r="5" fill="#fff"/><rect x="14" y="30" width="48" height="9" rx="3" fill="#111"/><rect x="18" y="39" width="7" height="12" rx="2" fill="#111"/><rect x="30" y="39" width="7" height="9" rx="2" fill="#111"/><rect x="42" y="39" width="7" height="14" rx="2" fill="#111"/></g></svg>',
};
Object.assign(I, {
  import: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5M5 19.5h14"/></svg>',
  openLock: '<svg class="ink" width="66" height="66" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="11" width="14" height="9" rx="2.5"/><path d="M8 11V8a4 4 0 0 1 7.7-1.5"/></svg>',
  done: '<svg class="ink" width="44" height="44" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" fill="var(--green)"/><path d="m7.5 12.5 3 3 6-6.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
});
const STEPS = { welcome: 0, install: 1, phone: 2, code: 2, password: 2, choose: 3, restoreKey: 3, recovery: 3, building: 4, allset: 4 };
const API = new Proxy({}, { get: (_, k) => async (...a) => {
  try { const t = window.pywebview ? window.pywebview.api : MockAPI; return await t[k](...a); }
  catch (e) { console.error(k, e); return { ok: false, error: "something went wrong. please try again." }; } } });
const S = { phone: "", key: "", mode: "new", existing: [], current: null, flow: 0 };
const fmtSize = (b) => (b >= 1e9 ? (b / 1e9).toFixed(1) + " gb" : b >= 1e6 ? (b / 1e6).toFixed(1) + " mb" : b >= 1e3 ? Math.round(b / 1e3) + " kb" : b + " b");
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

/* ---------- pages: each returns {html, init} ---------- */
const PAGES = {
  welcome: () => ({ html: `
    <div class="art icon"><img src="img/app-icon.png" alt=""></div>
    <h1>your files. your telegram.<br>your mac.</h1>
    <p class="sub" style="max-width:370px">a private drive in finder, stored in your own telegram account and encrypted before it leaves your mac.</p>
    <div class="feat"><div>${I.lock}encrypted on your mac</div><div>${I.face}appears in finder like a normal drive</div><div>${I.layers}no extra storage to buy</div></div>
    <div class="spacer"></div><div class="cta"><button class="btn" id="go">get started</button></div>`,
    init: (p) => { $("#go", p).onclick = async () => { const st = await API.state(); go(st.fuse_installed ? "phone" : "install"); }; } }),

  install: () => ({ html: `
    <div class="art">${I.helper}</div>
    <h1>one small helper first.</h1>
    <p class="sub">vaelo needs a tiny system component to show a drive in finder. it's free, signed by apple, and installs in seconds.</p>
    <div class="body">
      <div class="bar"><div class="track"><div class="fill" id="fill"></div></div><b id="pct">0%</b></div>
      <div class="bar-label" id="label">one-time download · 25 mb</div>
      <div class="note">${I.info}<span>your mac will ask for your password once. that's macOS asking, not us.</span></div>
      <div class="err" id="err"></div>
    </div>
    <div class="spacer"></div><div class="cta"><button class="btn small" id="install">install</button></div>`,
    init: (p) => {
      const btn = $("#install", p), set = (pct, label, busy) => { $("#fill", p).style.width = pct + "%"; $("#pct", p).textContent = Math.round(pct) + "%"; $("#label", p).textContent = label; btn.disabled = !!busy; };
      const run = async () => {
        $("#err", p).textContent = ""; btn.disabled = true; btn.textContent = "install";
        const r = await API.fuse_install(); if (!r.ok) { $("#err", p).textContent = r.error || "couldn't start the install."; btn.disabled = false; return; }
        for (;;) {
          await new Promise((r) => setTimeout(r, 300));
          if (S.current !== "install") return;
          const s = await API.fuse_progress();
          if (s.phase === "downloading") set((100 * s.done) / s.total, `downloading... ${s.done.toFixed(0)} of ${s.total.toFixed(0)} mb`, true);
          else if (s.phase === "verifying") set(100, "checking the download...", true);
          else if (s.phase === "installing") set(100, "waiting for your mac password...", true);
          else if (s.phase === "done") { set(100, "all set", true); await new Promise((r) => setTimeout(r, 500)); return go("phone"); }
          else if (s.phase === "error") { set(0, "one-time download · 25 mb", false); btn.textContent = "try again"; $("#err", p).textContent = s.message || "something went wrong."; return; }
        }
      };
      btn.onclick = run;
    } }),

  phone: () => ({ html: `
    <div class="art small"><img src="img/app-icon.png" alt=""></div>
    <h1>log in with telegram.</h1>
    <p class="sub">enter the phone number of your telegram account. telegram will send you a code.</p>
    <div class="body"><div class="phone"><div class="cc"><span>+</span><input id="cc" value="91" inputmode="numeric" maxlength="4" aria-label="country code"></div><input id="num" type="tel" placeholder="phone number" autocomplete="off"></div>
      <div class="err" id="err"></div></div>
    <div class="spacer"></div>
    <div class="cta" style="gap:14px"><button class="btn" id="send">send code</button><div class="hint" style="margin:0">${I.lock}<span>your number goes only to telegram.</span></div></div>`,
    init: (p) => {
      const num = $("#num", p), send = $("#send", p); setTimeout(() => num.focus(), 250);
      const go1 = async () => {
        const digits = num.value.replace(/[^\d]/g, ""); if (digits.length < 6) { $("#err", p).textContent = "enter your phone number."; return; }
        send.disabled = true; send.innerHTML = '<span class="spinner"></span>sending code...'; $("#err", p).textContent = "";
        const cc = $("#cc", p).value.replace(/\D/g, "");
        if (!cc) { $("#err", p).textContent = "enter your country code, e.g. 91 for india."; send.disabled = false; send.textContent = "send code"; return; }
        const raw = num.value.trim();
        S.phone = raw.startsWith("+") ? "+" + digits : "+" + cc + digits.replace(new RegExp("^" + cc + "(?=\\d{10}$)"), "");
        const r = await API.send_code(S.phone); send.disabled = false; send.textContent = "send code";
        if (r.ok) go("code"); else $("#err", p).textContent = r.error;
      };
      send.onclick = go1; num.onkeydown = (e) => { if (e.key === "Enter") go1(); };
    } }),

  code: () => ({ html: `
    <div class="art ill"><img src="img/ill-3-code.png" alt="" style="height:96px"></div>
    <div class="hand" style="top:30px;right:34px;width:130px">check the<br>'telegram' chat</div>
    <svg class="hand-arrow" style="top:70px;right:112px" width="46" height="34" viewBox="0 0 46 34" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M36 3C37 17 25 26 6 28M6 28l8-7M6 28l9 5"/></svg>
    <h1 style="margin-top:2px">enter the code.</h1>
    <p class="sub">we sent it to your telegram app.</p>
    <div class="body"><div class="codebox" id="cb"><i></i><i></i><i></i><i></i><i></i><input id="code" inputmode="numeric" maxlength="5" autocomplete="one-time-code"></div>
      <div class="err" id="err"></div>
      <div style="margin-top:18px;font-size:16px;color:var(--ink)">didn't get it? <button class="link" id="resend">resend</button> &nbsp;·&nbsp; <button class="link" id="back">wrong number?</button></div></div>`,
    init: (p) => {
      const inp = $("#code", p), boxes = [...p.querySelectorAll(".codebox i")]; let busy = false;
      const paint = () => { boxes.forEach((b, i) => { b.textContent = inp.value[i] || ""; b.classList.toggle("cur", i === Math.min(inp.value.length, 4)); }); };
      setTimeout(() => inp.focus(), 250); paint();
      p.addEventListener("click", () => inp.focus());
      inp.oninput = async () => {
        inp.value = inp.value.replace(/\D/g, "").slice(0, 5); $("#cb", p).classList.remove("bad"); $("#err", p).textContent = ""; paint();
        if (inp.value.length === 5 && !busy) {
          busy = true; const r = await API.sign_in_code(inp.value); busy = false;
          if (!r.ok) { $("#cb", p).classList.add("bad"); $("#err", p).textContent = r.error; inp.value = ""; paint(); }
          else if (r.next === "password") go("password"); else await afterLogin();
        }
      };
      $("#back", p).onclick = () => go("phone");
      $("#resend", p).onclick = async (e) => { e.target.textContent = "sending..."; const r = await API.send_code(S.phone); e.target.textContent = r.ok ? "sent. check telegram" : "resend"; if (!r.ok) $("#err", p).textContent = r.error; };
    } }),

  password: () => ({ html: `
    <div class="art">${I.lockTile}</div>
    <h1>one more lock.</h1>
    <p class="sub">your account has two-step verification. enter that password.</p>
    <div class="body"><div class="pw"><input id="pw" type="password" placeholder="password" autocomplete="off"><button id="eye" type="button" aria-label="show password">${I.eye}</button></div><div class="err" id="err"></div></div>
    <div class="spacer"></div>
    <div class="cta" style="gap:14px"><button class="btn" id="cont">continue</button><div class="hint" style="margin:0">${I.lock}<span>vaelo never stores this password.</span></div><button class="link" id="back" style="font-size:14px">use a different number</button></div>`,
    init: (p) => {
      const pw = $("#pw", p), cont = $("#cont", p); setTimeout(() => pw.focus(), 250);
      $("#eye", p).onclick = (e) => { const show = pw.type === "password"; pw.type = show ? "text" : "password"; $("#eye", p).innerHTML = show ? I.eyeOff : I.eye; };
      const submit = async () => {
        if (!pw.value) { $("#err", p).textContent = "enter your two-step verification password."; return; } cont.disabled = true; cont.innerHTML = '<span class="spinner"></span>checking...'; $("#err", p).textContent = "";
        const r = await API.sign_in_password(pw.value); pw.value = ""; cont.disabled = false; cont.textContent = "continue";
        if (r.ok) await afterLogin(); else $("#err", p).textContent = r.error;
      };
      cont.onclick = submit; pw.onkeydown = (e) => { if (e.key === "Enter") submit(); };
      $("#back", p).onclick = () => go("phone");
    } }),

  choose: () => ({ html: `
    <h1 style="margin-top:34px">start fresh or come back?</h1>
    <div class="body" style="margin-top:22px"><div class="cards">
      <div class="card sel" data-m="new"><div class="ic">${I.plus}</div><div class="t"><b>new drive</b><span>set up a new private drive</span></div><div class="radio"></div></div>
      <div class="card" data-m="restore"><div class="ic">${I.restore}</div><div class="t"><b>restore my drive</b><span>found an existing vaelo drive in this account${S.existing[0] ? " · " + esc(S.existing[0].date) : ""}</span></div><div class="radio"></div></div>
    </div></div>
    <div class="spacer"></div><div class="cta"><button class="btn" id="cont">continue</button></div>`,
    init: (p) => {
      const cards = [...p.querySelectorAll(".card")];
      cards.forEach((c) => (c.onclick = () => { S.mode = c.dataset.m; cards.forEach((x) => x.classList.toggle("sel", x === c)); }));
      S.mode = "new";
      $("#cont", p).onclick = async () => { if (S.mode === "restore") return go("restoreKey"); await newDrive(); };
    } }),

  restoreKey: () => ({ html: `
    <div class="art">${I.key}</div>
    <h1>enter your recovery key.</h1>
    <p class="sub">the key you saved when you first set up vaelo. it's 13 groups of 4 letters and numbers.</p>
    <div class="body"><div class="pw" style="width:100%"><input id="rk" placeholder="K7QF-2M9X-4DLP-…" autocomplete="off" spellcheck="false" style="font-family:var(--mono);font-size:15px;text-transform:uppercase"></div><div class="err" id="err"></div>
      <div style="margin-top:14px;font-size:15px;color:var(--ink)">don't have it? <button class="link" id="fresh">start a new drive instead</button> &nbsp;·&nbsp; <button class="link" id="back">back</button></div></div>
    ${document.documentElement.dataset.os === "windows" ? `<div class="note" style="margin-top:14px">${I.info}<span>one computer per drive for now. still logged in on a mac? log out there first, or the drive can be damaged.</span></div>` : ""}
    <div class="spacer"></div><div class="cta"><button class="btn" id="cont">restore my drive</button></div>`,
    init: (p) => {
      const rk = $("#rk", p), cont = $("#cont", p); setTimeout(() => rk.focus(), 250);
      const submit = async () => { cont.disabled = true; cont.innerHTML = '<span class="spinner"></span>checking...'; $("#err", p).textContent = "";
        const r = await API.restore(rk.value); cont.disabled = false; cont.textContent = "restore my drive"; if (r.ok) go("building"); else $("#err", p).textContent = r.error; };
      cont.onclick = submit; rk.onkeydown = (e) => { if (e.key === "Enter") submit(); };
      $("#back", p).onclick = () => go("choose");
      $("#fresh", p).onclick = async () => { await newDrive(); };       // dead-end fix found in the first real test
    } }),

  recovery: () => ({ html: `
    <div class="art">${I.key}</div>
    <div class="hand" style="top:30px;right:30px;width:110px">lose this =<br>lose files</div>
    <svg class="hand-arrow" style="top:92px;right:22px" width="40" height="80" viewBox="0 0 40 92" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M30 3C40 30 36 52 8 72M8 72l3-11M8 72l11-4"/></svg>
    <h1 style="margin-top:-4px">save your recovery key.</h1>
    <p class="sub" style="max-width:400px">this is the only way to get your files back on a new mac. we can't recover it for you.</p>
    <div class="body" style="margin-top:12px"><div class="keycard" id="key"></div>
      <div class="row2" style="margin-top:10px"><button class="btn gray" id="copy" style="width:128px">copy</button><button class="btn gray" id="save" style="width:176px">save as file...</button></div>
      <div class="check" id="chk"><i>${I.tick}</i><span>i saved it somewhere safe</span></div><div class="err" id="err" style="margin-top:4px"></div></div>
    <div class="spacer"></div><div class="cta"><button class="btn" id="cont" disabled>continue</button>${S.existing.length ? '<button class="link" id="back" style="font-size:14px">back</button>' : ""}</div>`,
    init: (p) => {
      if ($("#back", p)) $("#back", p).onclick = () => go("choose");
      const rows = []; const g = S.key.split("-"); for (let i = 0; i < g.length; i += 5) rows.push(g.slice(i, i + 5).join("-"));
      $("#key", p).innerHTML = rows.map(esc).join("<br>");
      $("#copy", p).onclick = async (e) => { await API.copy_text(S.key); e.target.textContent = "copied"; setTimeout(() => (e.target.textContent = "copy"), 1600); };
      $("#save", p).onclick = async (e) => { const r = await API.save_recovery(S.key); if (r.ok) { e.target.textContent = "saved"; setTimeout(() => (e.target.textContent = "save as file..."), 1800); } else if (r.error) $("#err", p).textContent = r.error; };
      $("#chk", p).onclick = () => { const on = $("#chk", p).classList.toggle("on"); $("#cont", p).disabled = !on; };
      $("#cont", p).onclick = () => go("building");
    } }),

  building: () => ({ html: `
    <div class="art ill"><img src="img/ill-1-hero.png" alt="" style="height:100px"></div>
    <h1>building your drive...</h1>
    <div class="body" style="margin-top:22px"><div class="steps" id="steps">
      <div class="pending"><span class="st"></span>private group created</div>
      <div class="pending"><span class="st"></span>encryption key stored in keychain</div>
      <div class="pending"><span class="st"></span>starting vaelo in the background</div></div>
      <div class="note blue" style="margin-top:22px">${I.infoBlue}<span>macOS may show a 'background item added' notice. that's normal.</span></div>
      <div class="err" id="err"></div></div>`,
    init: async (p) => {
      const rows = [...p.querySelectorAll("#steps div")];
      const r = await API.finish_setup(S.mode === "restore" ? { restore: true } : { new: true, key: S.key });
      const fail = (msg) => { $("#err", p).textContent = msg || "setup failed."; if ($("#retry", p)) return;
        const b = document.createElement("button"); b.className = "btn small"; b.id = "retry"; b.textContent = "try again"; b.style.marginTop = "14px"; b.onclick = () => go("building");
        const bk = document.createElement("button"); bk.className = "link"; bk.textContent = "back"; bk.style.cssText = "margin-top:10px;font-size:14px"; bk.onclick = () => go(S.existing.length ? "choose" : "phone");
        $(".body", p).append(b, bk); };
      if (!r.ok) return fail(r.error);
      for (;;) {
        await new Promise((x) => setTimeout(x, 350)); if (S.current !== "building") return;
        const s = await API.setup_progress(); s.steps.forEach((st, i) => (rows[i].className = st));
        if (s.error) return fail(s.error);
        if (s.done) { await new Promise((x) => setTimeout(x, 700)); return go("allset"); }
      }
    } }),

  allset: () => ({ html: `
    <div class="art ill" style="margin-top:6px"><img src="img/ill-5-success.png" alt="" style="height:118px"></div>
    <h1>you're all set.</h1>
    <p class="sub">your drive is ready in finder.</p>
    <div class="spacer"></div>
    <div class="cta"><div class="row2"><button class="btn" id="open" style="min-width:150px">open my drive</button><button class="btn gray" id="tour" style="height:41px;font-size:17px">show me around</button></div></div>`,
    init: (p) => { $("#open", p).onclick = () => API.open_drive(); $("#tour", p).onclick = () => go("tour"); } }),

  trash: () => ({ cls: "left", html: `
    <h1 style="margin-top:2px">trash</h1>
    <div class="scroll"><div class="list" id="tlist"></div><div class="sub" id="tempty" style="display:none;text-align:left;margin-top:14px;max-width:none">the trash is empty.</div></div>
    <div class="err" id="terr" style="margin:6px 0 0;text-align:left"></div>
    <div class="cta" style="margin:10px 0 20px;flex-direction:row;justify-content:space-between;align-items:center">
      <button class="link" id="tback" style="font-size:15px">back</button>
      <button class="pill red" id="tempty-btn" style="padding:10px 18px;font-size:14px">free up space...</button></div>`,
    init: async (p) => {
      const list = $("#tlist", p), err = $("#terr", p), btn = $("#tempty-btn", p);
      const draw = async () => {
        const r = await API.trash_list(); const items = r.items || []; list.innerHTML = "";
        $("#tempty", p).style.display = items.length ? "none" : "block"; list.style.display = items.length ? "" : "none"; btn.disabled = !items.length; btn.style.opacity = items.length ? 1 : .35;
        items.forEach((t) => { const row = document.createElement("div"); row.className = "r";
          row.innerHTML = `<div class="t" style="min-width:0"><span style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(t.name)}</span><small>${t.folder ? "folder" : fmtSize(t.size)} · deleted ${esc(t.when)}</small></div><button class="pill">restore</button>`;
          row.querySelector("button").onclick = async (e) => { e.target.disabled = true; const x = await API.trash_restore(t.id); if (x.ok) { err.textContent = "restored. it can take up to a minute to show in finder."; err.style.color = "var(--ink-2)"; draw(); } else { err.style.color = ""; err.textContent = x.error; e.target.disabled = false; } };
          list.appendChild(row); });
      };
      $("#tback", p).onclick = () => go("settings");
      btn.onclick = async () => {
        err.style.color = ""; err.textContent = "";
        if (!confirm("delete everything in the trash from telegram for good? this can't be undone.")) return;
        btn.disabled = true; btn.textContent = "deleting...";
        const r = await API.trash_empty(); if (!r.ok) { err.textContent = r.error; btn.textContent = "free up space..."; btn.disabled = false; return; }
        for (let i = 0; i < 400; i++) { await new Promise((x) => setTimeout(x, 700)); if (S.current !== "trash") return;
          const s = await API.trash_empty_result(r.id);
          if (s.done) { btn.textContent = "free up space..."; if (s.ok) { err.style.color = "var(--ink-2)"; err.textContent = `freed ${fmtSize(s.bytes)} (${s.files} file${s.files === 1 ? "" : "s"}).`; } else err.textContent = s.error; draw(); return; } }
        btn.textContent = "free up space..."; btn.disabled = false; err.textContent = "it's taking long. check back in a minute.";
      };
      draw();
    } }),

  tour: () => ({ html: `
    <h1 style="margin-top:30px">a quick look around.</h1>
    <div class="feat" style="width:380px;margin-top:26px;gap:22px">
      <div>${I.face}<span>your drive is in finder, under locations. drop files in and they upload by themselves.</span></div>
      <div>${I.lock}<span>everything is encrypted on your mac first. telegram only ever sees scrambled files.</span></div>
      <div>${I.layers}<span>the cloud icon in your menu bar shows progress, and lets you pause uploads or open settings.</span></div>
    </div>
    <div class="spacer"></div><div class="cta"><button class="btn" id="open" style="min-width:150px">open my drive</button><button class="link" id="fin" style="font-size:14px">done</button></div>`,
    init: (p) => { $("#open", p).onclick = () => API.open_drive(); $("#fin", p).onclick = () => API.close(); } }),

  loggedout: () => ({ html: `
    <div class="art ill" style="margin-top:12px"><img src="img/ill-6-problem.png" alt="" style="height:104px"></div>
    <h1>telegram ended this session.</h1>
    <p class="sub">your files are safe. log in again to reconnect your drive.</p>
    <div class="spacer"></div><div class="cta"><button class="btn" id="again">log in again</button></div>`,
    init: (p) => { $("#again", p).onclick = () => go("phone"); } }),

  settings: () => ({ cls: "left", html: `
    <h1 style="margin-top:2px">settings</h1>
    <div class="scroll"><div class="list">
      <div class="r">${I.person}<div class="t">account<small id="acct">…</small></div></div>
      <div class="r">${I.stack}<div class="t">storage<small id="cachetxt">cache size: …</small><input type="range" id="slider" min="1" max="20" value="5"></div><button class="pill" id="clear">clear cache</button></div>
      <div class="r">${I.import}<div class="t">import from telegram<small>bring in files you already keep in your chats. optional.</small></div><button class="pill" id="impbtn">choose…</button></div>
      <div class="r">${I.stack}<div class="t">mac space<small>free up space on this mac once a file is safely in telegram (it downloads again when you open it)</small></div><button class="pill" id="freesp">on</button></div>
      <div class="r">${I.layers}<div class="t">upload speed<small>leave room on your internet for calls and browsing while files upload</small></div><button class="pill" id="uplim">full speed</button></div>
      <div class="r">${I.shield}<div class="t">backup<small id="bktxt">…</small></div><button class="pill" id="verify">verify</button></div>
      <div class="r">${I.trash}<div class="t">trash<small id="trashtxt">…</small></div><button class="pill" id="trashbtn">open</button></div>
      <div class="r">${I.layers}<div class="t">desktop shortcut<small>opens your drive, with the vaelo logo</small></div><button class="pill" id="short">add to desktop</button></div>
      <div class="r">${I.shield}<div class="t">security<small id="rk" style="cursor:pointer;text-decoration:underline">show recovery key</small></div><button class="pill red" id="logout">log out...</button></div>
      <div class="r">${I.about}<div class="t">about<small id="abouttxt">vaelo · your files are encrypted on your mac before they reach telegram.</small></div></div>
    </div></div>
    <div class="cta" style="margin:14px 0 20px"><button class="btn gray" id="done" style="height:38px">done</button></div>`,
    init: async (p) => {
      const s = await API.settings(); $("#acct", p).textContent = s.account; $("#cachetxt", p).textContent = `cache size: ${s.cache_gb} gb of ${s.cache_limit_gb} gb`; $("#slider", p).value = s.cache_limit_gb;
      $("#trashtxt", p).textContent = s.trash_files ? `${s.trash_files} file${s.trash_files === 1 ? "" : "s"} · ${fmtSize(s.trash_bytes)} · kept in telegram until you free the space` : "empty";
      $("#trashbtn", p).onclick = () => go("trash");
      $("#impbtn", p).onclick = () => { S.impFrom = "settings"; go("import"); };
      const ago = (sec) => sec == null ? "never" : sec < 90 ? "just now" : sec < 5400 ? `${Math.round(sec / 60)} min ago` : sec < 172800 ? `${Math.round(sec / 3600)} h ago` : `${Math.round(sec / 86400)} days ago`;
      $("#bktxt", p).textContent = `last backup: ${ago(s.last_backup_ago_s)} · check that your drive could be restored on a new mac`;
      let fsOn = s.free_space_after_upload; $("#freesp", p).textContent = fsOn ? "on" : "off";
      $("#freesp", p).onclick = async (e) => { fsOn = !fsOn; await API.set_free_space(fsOn); e.target.textContent = fsOn ? "on" : "off"; };
      const lims = s.upload_limit_choices || [0, 0.5, 1, 2, 4], limTxt = (v) => v ? `${v} mb/s` : "full speed";
      let lim = s.upload_limit_mbs || 0; $("#uplim", p).textContent = limTxt(lim);
      $("#uplim", p).onclick = async (e) => {           // each click: next speed (full speed -> 0.5 -> 1 -> 2 -> 4 -> full speed)
        const i = lims.indexOf(lim); lim = lims[(i + 1) % lims.length];
        const r = await API.set_upload_limit(lim); e.target.textContent = r.ok ? limTxt(lim) : "try again";
      };
      $("#verify", p).onclick = async (e) => {
        const b = e.target, t = $("#bktxt", p); b.disabled = true; b.textContent = "checking…";
        const r = await API.verify_backup();
        if (!r.ok) { t.textContent = r.error; b.disabled = false; b.textContent = "verify"; return; }
        for (let i = 0; i < 400; i++) {                     // up to ~10 minutes
          await new Promise((ok) => setTimeout(ok, 1500));
          const x = await API.verify_backup_result(r.id);
          if (!x.done) { t.textContent = `${x.step || "checking"}…`; continue; }
          t.textContent = x.ok ? `✓ restorable: backup opens with your key, ${x.files_in_backup} files listed, ${x.sample_ok} of ${x.sampled} test files read back from telegram`
                               : `✗ ${x.error}`;
          b.disabled = false; b.textContent = "verify"; return;
        }
        t.textContent = "still checking. look again in a minute."; b.disabled = false; b.textContent = "verify";
      };
      $("#slider", p).oninput = (e) => { $("#cachetxt", p).textContent = `cache size: ${s.cache_gb} gb of ${e.target.value} gb`; };
      $("#slider", p).onchange = (e) => API.set_cache_limit(+e.target.value);
      $("#clear", p).onclick = async (e) => { const r = await API.clear_cache(); e.target.textContent = r.ok ? "cleared" : "clear cache"; setTimeout(() => (e.target.textContent = "clear cache"), 1600); };
      $("#logout", p).onclick = async () => { if (confirm("log out of telegram? your files stay safe in telegram. you'll need your recovery key on a new mac.")) { await API.logout(); go("welcome"); } };
      $("#short", p).onclick = async (e) => { const r = await API.add_shortcut(); e.target.textContent = r.ok ? "added" : "try again"; if (!r.ok && r.error) alert(r.error); setTimeout(() => (e.target.textContent = "add to desktop"), 2200); };
      $("#rk", p).onclick = async (e) => { const r = await API.reveal_recovery(); if (r.ok) { e.target.style.cssText = "user-select:text;-webkit-user-select:text;font-family:var(--mono);font-size:11px;text-decoration:none;word-break:break-all;display:block"; e.target.textContent = r.key; } };
      $("#done", p).onclick = () => API.close();
    } }),

  /* ---------- previous versions: Finder right-click -> this window, on one file ---------- */
  versions: () => ({ cls: "left vpage", html: `
    <h1 style="margin-top:2px">previous versions</h1>
    <div class="fname" id="vfile"></div>
    <div class="scroll"><div class="list" id="vlist"></div>
      <div class="note" id="vnote" style="margin-top:12px">restoring never loses anything: the current version moves into this list. versions are kept for at least 30 days.</div></div>
    <div class="err" id="verr" style="margin:6px 0 0;text-align:left"></div>
    <div class="cta" style="margin:8px 0 20px;flex-direction:row;justify-content:space-between"><button class="link" id="vdone" style="font-size:15px">done</button></div>`,
    init: async (p) => {
      const list = $("#vlist", p), err = $("#verr", p);
      $("#vdone", p).onclick = () => API.close();
      if (S.flash) { err.style.color = "var(--ink-2)"; err.textContent = S.flash; S.flash = ""; }
      const r = await API.versions_list();
      if (!r.ok) { err.style.color = ""; err.textContent = r.error; $("#vnote", p).style.display = "none"; return; }
      if (!r.versions.length) { S.vfile = r; return go("vnone"); }
      S.vfile = r;
      $("#vfile", p).innerHTML = `${docIcon(r.name)}<div style="min-width:0"><b class="ell">${esc(r.name)}</b><small>in ${esc(r.folder)} · ${fmtSize(r.size)}</small></div>`;
      list.innerHTML = `<div class="r"><div class="t">now<small>${esc(r.now)} · ${fmtSize(r.size)}</small></div><span class="tag">${r.busy ? "uploading" : "current"}</span></div>`;
      r.versions.forEach((v) => {
        const row = document.createElement("div"); row.className = "r";
        const info = `<div class="t" style="min-width:0">${esc(v.when)}<small class="ell">${v.size == null ? "size unknown" : fmtSize(v.size)}${v.old_name ? " · was called " + esc(v.old_name) : ""}</small></div>`;
        const acts = `<div class="acts"><button class="pill" data-op="open">open</button><button class="pill dark" data-op="restore">restore</button></div>`;
        row.innerHTML = info + acts; list.appendChild(row);
        row.querySelector('[data-op="restore"]').onclick = () => { S.ver = v; go("vrestore"); };
        row.querySelector('[data-op="open"]').onclick = async () => {
          err.textContent = ""; p.querySelectorAll(".acts button").forEach((b) => (b.disabled = true));
          const box = row.querySelector(".acts"), prog = document.createElement("div");
          prog.className = "mini"; prog.innerHTML = `<span>getting it from telegram…</span><div class="track"><i style="width:0"></i></div>`;
          box.style.display = "none"; row.appendChild(prog);
          const x = await runVersion("open", v.id, (sent, total) => {
            const pc = total ? Math.floor(100 * sent / total) : 0;
            prog.querySelector("span").textContent = `getting it from telegram… ${pc}%`; prog.querySelector("i").style.width = pc + "%";
          });
          prog.remove(); box.style.display = ""; p.querySelectorAll(".acts button").forEach((b) => (b.disabled = false));
          err.style.color = x.ok ? "var(--ink-2)" : ""; err.textContent = x.ok ? "opened a read-only copy." : x.error;
        };
      });
    } }),

  vrestore: () => ({ html: `
    <h1 id="rtitle"></h1>
    <div class="sub" id="rsub"></div>
    <div class="body"><div class="cards">
      <div class="card sel" data-op="restore">${I.undo}<div class="t"><b>replace the current one</b><span id="rrep"></span></div><span class="radio"></span></div>
      <div class="card" data-op="copy">${I.copy}<div class="t"><b>save as a copy</b><span id="rcopy"></span></div><span class="radio"></span></div>
    </div></div>
    <div class="err" id="rerr"></div>
    <div class="cta" style="margin-top:6px"><button class="btn" id="rgo">restore</button><button class="link" id="rcancel" style="font-size:15px">cancel</button></div>`,
    init: (p) => {
      const f = S.vfile, v = S.ver, err = $("#rerr", p), btn = $("#rgo", p);
      const stem = f.name.includes(".") && !f.name.startsWith(".") ? f.name.slice(0, f.name.lastIndexOf(".")) : f.name;
      const ext = f.name.slice(stem.length);
      $("#rtitle", p).textContent = `restore ${v.when}?`;
      $("#rsub", p).textContent = `${f.name} · ${v.size == null ? "size unknown" : fmtSize(v.size)}`;
      $("#rrep", p).innerHTML = `${esc(f.name)} goes back to this version.<br>the current one stays in the list.`;
      $("#rcopy", p).innerHTML = `adds “${esc(stem)} (${esc(v.stamp || v.when)})${esc(ext)}”<br>next to it. nothing else changes.`;
      let op = "restore";
      p.querySelectorAll(".card").forEach((c) => (c.onclick = () => { if (btn.disabled) return; op = c.dataset.op; p.querySelectorAll(".card").forEach((d) => d.classList.toggle("sel", d === c)); }));
      $("#rcancel", p).onclick = () => { if (!btn.disabled) go("versions"); };
      btn.onclick = async () => {
        err.textContent = ""; btn.disabled = true; btn.innerHTML = `<span class="spinner"></span>${op === "copy" ? "getting it from telegram…" : "restoring…"}`;
        const x = await runVersion(op, v.id, (sent, total) => { btn.innerHTML = `<span class="spinner"></span>getting it from telegram… ${total ? Math.floor(100 * sent / total) : 0}%`; });
        if (!x.ok) { err.textContent = x.error; btn.disabled = false; btn.textContent = "restore"; return; }
        S.flash = op === "copy" ? `saved “${x.name}” next to it. it can take a moment to show in finder.` : "restored. finder shows it in a moment.";
        go("versions");
      };
    } }),

  /* ---------- import from telegram (optional): pick chats -> one warning -> progress -> summary ---------- */
  import: () => ({ cls: "left vpage", html: `
    <h1 style="margin:2px 0 12px">import from telegram</h1>
    <div class="chips" id="chips"></div>
    <div class="scroll"><div class="list picklist" id="ilist"><div class="r"><span class="spinner"></span><div class="t">looking at your chats…</div></div></div></div>
    <div class="err" id="ierr" style="margin:6px 0 0"></div>
    <div class="cta" style="margin:8px 0 14px;gap:10px"><button class="btn" id="igo" disabled>pick at least one</button><button class="link" id="icancel" style="font-size:15px">cancel</button></div>`,
    init: async (p) => {
      const list = $("#ilist", p), err = $("#ierr", p), btn = $("#igo", p), m = S.imp;
      $("#icancel", p).onclick = () => importLeave();
      const st = await API.import_state();
      if (st.running) return go("iprogress");
      if (st.status) return go("idone");
      if (!m.sources) {
        const r = await askImport(() => API.import_sources());
        if (!r.ok) { list.parentElement.style.display = "none"; err.textContent = r.error; btn.style.display = "none"; return; }
        m.sources = r.sources;
      }
      const shown = (s) => (s.kind === "self" ? "saved messages" : s.name);
      const sub = (s) => (s.protected ? "this chat doesn't allow copying" : s.kind === "self" ? "your own notes and uploads" : s.kind);
      const refresh = () => {
        let total = 0, waiting = false;
        m.sources.forEach((s, i) => {
          const row = list.children[i], on = m.picked.has(s.key), c = m.counts[s.key], out = row.querySelector(".count");
          row.querySelector(".check").classList.toggle("on", on);
          if (!on) { out.textContent = ""; return; }
          if (c === undefined) { waiting = true; out.innerHTML = `<span class="spinner"></span>counting`; return; }
          if (c === null) { out.textContent = "couldn't count"; return; }
          const n = countOf(c, m.type); total += n; out.textContent = `${n.toLocaleString("en")} file${n === 1 ? "" : "s"}`;
        });
        m.total = total;
        btn.disabled = !m.picked.size || waiting || !total;
        btn.textContent = !m.picked.size ? "pick at least one" : waiting ? "counting…" : total ? "continue" : "nothing to import";
      };
      const count = (s) => {                                  // one question at a time: the drive reads one request file
        S.iq = S.iq.then(async () => {
          if (!m.picked.has(s.key) || m.counts[s.key]) return;
          const r = await askImport(() => API.import_counts(s.key));
          m.counts[s.key] = r.ok ? r.counts : null;
          if (!r.ok && p.isConnected) err.textContent = r.error;
          if (p.isConnected && S.current === "import") refresh();
        });
      };
      list.innerHTML = "";
      m.sources.forEach((s) => {
        const row = document.createElement("div"); row.className = "r" + (s.protected ? " off" : " pick");
        row.innerHTML = `<span class="check"><i>${I.tick}</i></span><div class="t" style="min-width:0"><span class="ell">${esc(shown(s))}</span><small>${esc(sub(s))}</small></div><span class="count"></span>`;
        if (!s.protected) row.onclick = () => {
          if (m.picked.has(s.key)) m.picked.delete(s.key);
          else { m.picked.add(s.key); if (!m.counts[s.key]) { delete m.counts[s.key]; count(s); } }
          err.textContent = ""; refresh();
        };
        list.appendChild(row);
      });
      const chips = $("#chips", p);
      ["everything", "photos", "videos", "documents", "audio"].forEach((t) => {
        const b = document.createElement("button"); b.className = "pill" + (m.type === t ? " dark" : ""); b.textContent = t;
        b.onclick = () => { m.type = t; chips.querySelectorAll(".pill").forEach((x) => x.classList.toggle("dark", x === b)); refresh(); };
        chips.appendChild(b);
      });
      m.sources.filter((s) => m.picked.has(s.key) && m.counts[s.key] === undefined).forEach(count);
      btn.onclick = () => go("iconfirm");
      refresh();
    } }),

  iconfirm: () => ({ html: `
    <div class="art small">${I.openLock}</div>
    <h1>these stay<br>unencrypted.</h1>
    <p class="sub" style="max-width:380px">they're already readable in telegram, and importing doesn't change that. files you add to vaelo yourself are always encrypted.</p>
    <div class="body"><div class="note">${I.import}<span>telegram copies them into vaelo's own group. nothing is downloaded, and your chats aren't touched.</span></div></div>
    <div class="err" id="cerr"></div>
    <div class="cta" style="margin-top:6px"><button class="btn" id="cgo"></button><button class="link" id="cback" style="font-size:15px">back</button></div>`,
    init: (p) => {
      const m = S.imp, btn = $("#cgo", p);
      btn.textContent = `import ${m.total.toLocaleString("en")} file${m.total === 1 ? "" : "s"}`;
      $("#cback", p).onclick = () => go("import");
      btn.onclick = async () => {
        btn.disabled = true;
        const picked = m.sources.filter((s) => m.picked.has(s.key)).map((s) => ({ key: s.key, name: s.name }));
        const r = await API.import_start(picked, m.type === "everything" ? ["photos", "videos", "documents", "audio"] : [m.type]);
        if (!r.ok) { $("#cerr", p).textContent = r.error; btn.disabled = false; return; }
        go("iprogress");
      };
    } }),

  iprogress: () => ({ html: `
    <h1>importing.</h1>
    <p class="sub ell" id="pfrom" style="max-width:100%">&nbsp;</p>
    <div class="body"><div class="bar"><div class="track"><div class="fill" id="pfill"></div></div><b id="ppct">0%</b></div>
      <div class="bar-label" id="plabel">getting started…</div>
      <div class="note blue" id="pnote" style="display:none"></div></div>
    <div class="spacer"></div>
    <div class="cta"><button class="btn gray" id="pstop">stop</button><div class="hint">you can close this window, it keeps going.</div><div class="hint" style="margin-top:-8px">stopping keeps what's already imported.</div></div>`,
    init: async (p) => {
      $("#pstop", p).onclick = async (e) => { e.target.disabled = true; e.target.textContent = "stopping…"; await API.import_stop(); };
      while (p.isConnected && S.current === "iprogress") {
        const r = await API.import_state(), st = r.status;
        if (!r.running) return go(st ? "idone" : "import");
        if (st) {
          const seen = st.imported + st.skipped + st.failed, total = Math.max(st.total, seen), pc = total ? Math.floor(100 * seen / total) : 0;
          $("#pfrom", p).textContent = `from ${nameList(st.names)}`;
          $("#pfill", p).style.width = pc + "%"; $("#ppct", p).textContent = pc + "%";
          $("#plabel", p).textContent = total ? `${seen.toLocaleString("en")} of ${total.toLocaleString("en")} files` : "getting started…";
        }
        const msg = !r.drive ? "the drive isn't running. the import carries on when you start it."
          : st && st.state === "waiting" ? (st.why === "slow" ? `telegram asked to slow down. continuing in ${st.wait_s} s.` : "no connection. trying again…") : "";
        $("#pnote", p).textContent = msg; $("#pnote", p).style.display = msg ? "" : "none";
        await new Promise((ok) => setTimeout(ok, 1000));
      }
    } }),

  idone: () => ({ html: `
    <div class="art small" style="margin-bottom:8px" id="dart">${I.done}</div>
    <h1 id="dtitle">done.</h1>
    <p class="sub" id="dsub"></p>
    <div class="body"><div class="list" id="dlist" style="width:100%"></div></div>
    <div class="err" id="derr" style="color:var(--ink-2)"></div>
    <div class="cta" style="margin-top:4px;gap:10px"><button class="btn" id="dshow">show in finder</button><button class="link" id="ddone" style="font-size:15px">done</button></div>`,
    init: async (p) => {
      const r = await API.import_state(), st = r.status;
      if (!st) return go("import");
      if (st.state === "stopped") { $("#dtitle", p).textContent = "stopped."; $("#dart", p).style.display = "none"; }
      $("#dsub", p).innerHTML = st.imported ? "your files are in the drive, in a folder called<br>“from telegram (not encrypted)”." : "nothing new was imported.";
      const row = (name, small, n) => `<div class="r"><div class="t">${name}<small>${small}</small></div><span class="count">${n.toLocaleString("en")}</span></div>`;
      $("#dlist", p).innerHTML = row("imported", fmtSize(st.bytes), st.imported)
        + (st.skipped ? row("already there", "imported before, left as they are", st.skipped) : "")
        + (st.failed ? row("couldn't copy", "telegram wouldn't copy these", st.failed) : "");
      if (st.problems && st.problems.length) $("#derr", p).textContent = `couldn't read: ${nameList(st.problems)}`;
      const leave = async () => { await API.import_dismiss(); S.imp = newImport(); importLeave(); };
      $("#ddone", p).onclick = leave;
      if (!st.imported && !st.skipped) $("#dshow", p).style.display = "none";
      $("#dshow", p).onclick = async () => { await API.import_show(); await API.import_dismiss(); API.close(); };
    } }),

  vnone: () => ({ html: `
    <div class="art small">${I.clock}</div>
    <h1>no older versions.</h1>
    <div class="sub" id="nsub"></div>
    <div class="spacer"></div>
    <div class="cta"><button class="btn small" id="ndone">done</button></div>`,
    init: (p) => {
      const f = S.vfile || {};
      $("#nsub", p).textContent = `vaelo keeps the old copy each time ${f.name || "a file"} changes, for at least 30 days. changes made before ${f.since || "today"} weren't kept.`;
      $("#ndone", p).onclick = () => API.close();
    } }),
};


/* import from telegram */
const newImport = () => ({ sources: null, counts: {}, picked: new Set(), type: "everything", total: 0 });
S.imp = newImport(); S.iq = Promise.resolve(); S.impFrom = "menu";
const countOf = (c, type) => (type === "everything" ? Object.values(c).reduce((a, b) => a + b, 0) : c[type] || 0);
const nameList = (n) => (n.length <= 1 ? n.join("") : n.length <= 3 ? `${n.slice(0, -1).join(", ")} and ${n[n.length - 1]}` : `${n[0]}, ${n[1]} and ${n.length - 2} more`);
const importLeave = () => (S.impFrom === "settings" ? go("settings") : API.close());
async function askImport(start) {
  const r = await start(); if (!r.ok) return r;
  for (let i = 0; i < 700; i++) {                       // up to ~3.5 minutes (an account with very many chats)
    await new Promise((ok) => setTimeout(ok, 300));
    const x = await API.import_result(r.id);
    if (x.done) return x;
  }
  return { ok: false, error: "telegram didn't answer. close this window and try again." };
}

/* previous versions: run one action in the drive and wait for it (progress while a version downloads) */
async function runVersion(op, id, onProgress) {
  const r = await API.versions_do(op, id); if (!r.ok) return r;
  for (let i = 0; i < 14400; i++) {                     // up to ~2 hours (a big version over a slow line)
    await new Promise((ok) => setTimeout(ok, 500));
    const x = await API.versions_result(r.id);
    if (x.done) return x;
    if (x.total && onProgress) onProgress(x.sent, x.total);
  }
  return { ok: false, error: "it's taking long. check back in a minute." };
}
const docIcon = (name) => { const e = name.includes(".") ? name.split(".").pop().slice(0, 4).toUpperCase() : ""; return `<span class="doc"><i>${esc(e)}</i></span>`; };

/* ---------- navigation ---------- */
async function go(name) {
  const host = $("#pages"), win = $("#win");
  host.querySelectorAll(".page").forEach((old) => { old.classList.remove("on"); setTimeout(() => old.remove(), 260); });   // every old page, also one whose fade-in never ran
  S.current = name;
  const { html, init, cls } = PAGES[name]();
  const p = document.createElement("section"); p.className = "page" + (cls ? " " + cls : ""); p.id = "p-" + name; p.innerHTML = html; host.appendChild(p);
  const step = STEPS[name]; win.classList.toggle("hide-dots", step === undefined);
  [...$("#dots").children].forEach((d, i) => d.classList.toggle("on", i === step));
  requestAnimationFrame(() => requestAnimationFrame(() => p.classList.add("on")));
  if (init) init(p);
}
async function afterLogin() {
  const r = await API.after_login(); S.existing = r.existing || [];
  if (S.existing.length) return go("choose");
  await newDrive();
}
async function newDrive() { const r = await API.new_drive_prepare(); S.key = r.key; go("recovery"); }


/* On Windows the same pages say pc / explorer / credential manager instead of mac / finder / keychain. One table of the pages' OWN
   sentences, applied to the text they draw (and to text they draw later). Whole sentences only, never single words: a file or chat
   called "mac notes.txt" must stay exactly as it is. */
const WIN_WORDS = [
  [/^(\s*)your mac\.(\s*)$/, "$1your pc.$2"],
  [/a private drive in finder, stored in your own telegram account and encrypted before it leaves your mac\./, "a private drive in explorer, stored in your own telegram account and encrypted before it leaves your pc."],
  [/^(\s*)encrypted on your mac(\s*)$/, "$1encrypted on your pc$2"],
  [/^(\s*)appears in finder like a normal drive(\s*)$/, "$1appears in explorer like a normal drive$2"],
  [/to show a drive in finder\. it's free, signed by apple, and installs in seconds\./, "to show a drive in explorer. it's free and installs in seconds."],
  [/your mac will ask for your password once\. that's macOS asking, not us\./, "windows will ask for permission once."],
  [/waiting for your mac password\.\.\./, "waiting for windows to ask permission..."],
  [/get your files back on a new mac\. we can't recover it for you\./, "get your files back on a new computer. we can't recover it for you."],
  [/^(\s*)encryption key stored in keychain(\s*)$/, "$1encryption key stored in windows credential manager$2"],
  [/macOS may show a 'background item added' notice\. that's normal\./, "vaelo keeps running in the tray, next to the clock."],
  [/^(\s*)your drive is ready in finder\.(\s*)$/, "$1your drive is ready in explorer.$2"],
  [/it can take up to a minute to show in finder\./, "it can take up to a minute to show in explorer."],
  [/it can take a moment to show in finder\./, "it can take a moment to show in explorer."],
  [/^(\s*)restored\. finder shows it in a moment\.(\s*)$/, "$1restored. explorer shows it in a moment.$2"],
  [/your drive is in finder, under locations\. drop files in/, "your drive is in explorer, under this pc. drop files in"],
  [/everything is encrypted on your mac first\./, "everything is encrypted on your pc first."],
  [/^(\s*)mac space(\s*)$/, "$1pc space$2"],
  [/free up space on this mac once a file/, "free up space on this pc once a file"],
  [/your files are encrypted on your mac before they reach telegram\./, "your files are encrypted on your pc before they reach telegram."],
  [/check that your drive could be restored on a new mac/, "check that your drive could be restored on a new computer"],
  [/you'll need your recovery key on a new mac\./, "you'll need your recovery key on a new computer."],
  [/^(\s*)show in finder(\s*)$/, "$1show in explorer$2"],
];
function winWords(root) {
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    let t = n.nodeValue; for (const [re, to] of WIN_WORDS) t = t.replace(re, to);
    if (t !== n.nodeValue) n.nodeValue = t;
  }
}
function enableWinWords() {
  document.documentElement.dataset.os = "windows";
  winWords(document.body);
  new MutationObserver((ms) => ms.forEach((m) => m.addedNodes.forEach((a) => winWords(a.nodeType === 3 ? a.parentNode : a)))).observe(document.body, { childList: true, subtree: true });
}

async function start() {
  if (["dark", "light"].includes(Q.get("theme"))) document.documentElement.dataset.theme = Q.get("theme");   // preview/test override; the real app follows macOS
  if (Q.get("preview")) document.body.classList.add("preview");
  let st = await API.state();
  if (st.os === "windows" || Q.get("os") === "windows") enableWinWords();
  for (let i = 0; i < 40 && window.pywebview && !st.page; i++) { await new Promise((r) => setTimeout(r, 150)); st = await API.state(); }   // bridge not filled in yet: wait, don't fall back to "welcome"
  S.existing = Q.get("mock") === "existing" ? [{ name: "TGDrive Storage", date: "12 nov 2026" }] : [];
  if (Q.get("page") === "recovery" || st.page === "recovery") { const r = await API.new_drive_prepare(); S.key = r.key; }
  if (!window.pywebview && st.page === "vrestore") { S.vfile = await API.versions_list(); S.ver = S.vfile.versions[0]; }   // browser preview only
  go(PAGES[st.page] ? st.page : "welcome");
}
/* In the real app Python opens index.html?app=1 and we wait for the bridge. The "pywebviewready" event can fire BEFORE
   this script runs, so also check for the bridge directly and keep polling for a few seconds. In a plain browser
   (no ?app=1) we boot at once against the mock. */
let booted = false;
const boot = () => { if (!booted) { booted = true; start(); } };
const bridged = () => !!(window.pywebview && window.pywebview.api && typeof window.pywebview.api.state === "function");
window.addEventListener("pywebviewready", boot);
if (!Q.get("app") || bridged()) boot();
else { const t0 = Date.now(); const poll = setInterval(() => { if (bridged() || Date.now() - t0 > 15000) { clearInterval(poll); boot(); } }, 50); }
