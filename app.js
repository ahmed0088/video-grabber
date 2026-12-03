/* Video Grabber shared shell: bottom nav, account (Firebase), library sync, version + hard restart. */
(function () {
  "use strict";
  var APP_VERSION = "2.0.0";
  var ADMIN_EMAIL = "ahmedelsafty0022@gmail.com";
  var FB = { apiKey: "AIzaSyA6cr6KE0bpeOyW1CPTmE1ow3shqHOr7Ck", authDomain: "video-grabber-studio.firebaseapp.com", projectId: "video-grabber-studio", storageBucket: "video-grabber-studio.firebasestorage.app", messagingSenderId: "1198925194", appId: "1:1198925194:web:c791ad82d8708e7e2e5473" };
  var V = "https://www.gstatic.com/firebasejs/11.0.2/";
  var API = "https://video-grabber-api.onrender.com";
  var VG = (window.VG = { version: APP_VERSION, api: API, user: null, isAdmin: false, ready: null, listeners: [] });
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var fb = null; // {auth, db, m: {...}}

  /* ---------- utils ---------- */
  VG.toast = function (t) {
    var e = $("#vgToast"); if (!e) { e = document.createElement("div"); e.id = "vgToast"; document.body.appendChild(e); }
    e.textContent = t; e.className = "show"; clearTimeout(VG.toast.t); VG.toast.t = setTimeout(function () { e.className = ""; }, 2600);
  };
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  VG.esc = esc;
  VG.fmtSize = function (b) { return b > 1048576 ? (b / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(b / 1024)) + " KB"; };
  VG.ago = function (t) { var s = (Date.now() - t) / 1000; if (s < 60) return "just now"; if (s < 3600) return Math.floor(s / 60) + " min ago"; if (s < 86400) return Math.floor(s / 3600) + " h ago"; return Math.floor(s / 86400) + " d ago"; };

  /* ---------- share / save to Photos ---------- */
  // iOS only lets a web page put a video in Photos through the share sheet ("Save Video").
  // The file must be ready before the tap, so we prefetch it as a Blob.
  VG.prefetch = function (url, name, type) {
    var o = { blob: null, file: null, err: null, done: false };
    o.p = fetch(url).then(function (r) { if (!r.ok) throw new Error(r.status); return r.blob(); }).then(function (b) {
      o.blob = b; o.file = new File([b], name, { type: type || b.type || "application/octet-stream" }); o.done = true; return o;
    }).catch(function (e) { o.err = e; o.done = true; return o; });
    return o;
  };
  VG.shareFile = function (pf, name) {
    if (!pf || !pf.file) { VG.toast("Still preparing the file, try again in a second"); return; }
    var file = pf.file;
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      navigator.share({ files: [file] }).catch(function (e) { if (e && e.name !== "AbortError") VG.toast("Share sheet not available, use Save"); });
    } else { VG.saveBlob(pf.blob, name); VG.toast("Saved to downloads"); }
  };
  VG.saveBlob = function (blob, name) {
    var u = URL.createObjectURL(blob), a = document.createElement("a");
    a.href = u; a.download = name; document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(u); }, 60000);
  };

  /* ---------- local + cloud library ---------- */
  function lib() { try { return JSON.parse(localStorage.vg_lib || "[]"); } catch (e) { return []; } }
  function saveLib(a) { localStorage.vg_lib = JSON.stringify(a.slice(0, 150)); }
  VG.localLib = lib;
  VG.log = function (entry) {
    entry = Object.assign({ id: Math.random().toString(36).slice(2, 10), t: Date.now(), synced: false }, entry);
    var a = lib(); a.unshift(entry); saveLib(a);
    if (VG.user) cloudPut(entry);
    return entry;
  };
  function cloudPut(entry) {
    if (!fb || !VG.user) return Promise.resolve();
    var m = fb.m, d = { title: entry.title || "", url: entry.url || "", site: entry.site || "", kind: entry.kind || "download", format: entry.format || "", size: entry.size || 0, ts: entry.t || Date.now() };
    return m.setDoc(m.doc(fb.db, "users", VG.user.uid, "history", entry.id), d).then(function () {
      var a = lib(), x = a.find(function (z) { return z.id === entry.id; }); if (x) { x.synced = true; saveLib(a); }
    }).catch(function (e) { console.warn("sync", e); });
  }
  VG.removeEntry = function (id) {
    saveLib(lib().filter(function (z) { return z.id !== id; }));
    if (fb && VG.user) return fb.m.deleteDoc(fb.m.doc(fb.db, "users", VG.user.uid, "history", id)).catch(function () {});
    return Promise.resolve();
  };
  VG.clearLib = function () {
    saveLib([]);
    if (!fb || !VG.user) return Promise.resolve();
    var m = fb.m;
    return m.getDocs(m.collection(fb.db, "users", VG.user.uid, "history")).then(function (s) { return Promise.all(s.docs.map(function (d) { return m.deleteDoc(d.ref); })); });
  };
  VG.cloudHistory = function () {
    if (!fb || !VG.user) return Promise.resolve([]);
    var m = fb.m;
    return m.getDocs(m.query(m.collection(fb.db, "users", VG.user.uid, "history"), m.orderBy("ts", "desc"), m.limit(100))).then(function (s) {
      return s.docs.map(function (d) { var x = d.data(); return { id: d.id, t: x.ts, title: x.title, url: x.url, site: x.site, kind: x.kind, format: x.format, size: x.size, synced: true }; });
    });
  };
  function syncUp() {
    var pend = lib().filter(function (z) { return !z.synced; }).slice(0, 40);
    return Promise.all(pend.map(cloudPut));
  }

  /* ---------- Firebase ---------- */
  VG.ready = new Promise(function (res) { VG._res = res; });
  function loadFirebase() {
    if (fb) return Promise.resolve(fb);
    return Promise.all([import(V + "firebase-app.js"), import(V + "firebase-auth.js"), import(V + "firebase-firestore.js")]).then(function (mm) {
      var app = mm[0].initializeApp(FB), a = mm[1], f = mm[2];
      fb = { app: app, auth: a.getAuth(app), db: f.getFirestore(app), a: a, m: f };
      return fb;
    });
  }
  VG.fb = function () { return loadFirebase(); };
  function setUser(u) {
    VG.user = u; VG.isAdmin = !!(u && u.email === ADMIN_EMAIL && u.emailVerified);
    renderNav();
    if (u) {
      var m = fb.m, ref = m.doc(fb.db, "users", u.uid);
      m.getDoc(ref).then(function (s) {
        if (s.exists() && s.data().banned) { VG.toast("This account is blocked"); fb.a.signOut(fb.auth); return; }
        var base = { email: u.email || "", name: u.displayName || "", photo: u.photoURL || "", lastSeen: Date.now() };
        var p = s.exists() ? m.updateDoc(ref, base) : m.setDoc(ref, Object.assign({ banned: false, createdAt: Date.now() }, base));
        return p.then(syncUp);
      }).catch(function (e) { console.warn(e); });
    }
    VG.listeners.forEach(function (f) { try { f(u); } catch (e) {} });
  }
  VG.onUser = function (f) { VG.listeners.push(f); if (fb) f(VG.user); };
  function startAuth() {
    loadFirebase().then(function (x) {
      x.a.onAuthStateChanged(x.auth, function (u) { setUser(u); VG._res(u); });
    }).catch(function (e) { console.warn("firebase", e); VG._res(null); renderNav(); });
  }

  /* ---------- UI shell ---------- */
  var CSS = "#vgNav{position:fixed;left:0;right:0;bottom:0;z-index:50;display:flex;justify-content:space-around;padding:8px 8px calc(env(safe-area-inset-bottom) + 8px);background:rgba(10,11,18,.86);-webkit-backdrop-filter:blur(20px);backdrop-filter:blur(20px);border-top:1px solid rgba(255,255,255,.1)}" +
    "#vgNav a,#vgNav button{flex:1;max-width:120px;display:flex;flex-direction:column;align-items:center;gap:3px;color:#8f97b0;font:600 11px/1 -apple-system,system-ui,sans-serif;text-decoration:none;background:none;border:0;padding:6px 0;border-radius:12px;cursor:pointer}" +
    "#vgNav svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}" +
    "#vgNav .on{color:#fff}#vgNav .on svg{stroke:#a78bfa}#vgNav img{width:22px;height:22px;border-radius:50%}" +
    "body{padding-bottom:calc(86px + env(safe-area-inset-bottom))!important}" +
    "#vgToast{position:fixed;left:50%;bottom:calc(96px + env(safe-area-inset-bottom));transform:translate(-50%,20px);background:#1b1d2b;color:#fff;border:1px solid rgba(255,255,255,.14);padding:10px 16px;border-radius:14px;font:600 14px -apple-system,system-ui,sans-serif;opacity:0;pointer-events:none;transition:.25s;z-index:80;max-width:88vw;text-align:center}#vgToast.show{opacity:1;transform:translate(-50%,0)}" +
    "#vgSheet{position:fixed;inset:0;z-index:70;display:none;align-items:flex-end;justify-content:center;background:rgba(0,0,0,.55)}#vgSheet.open{display:flex}" +
    "#vgSheet .box{width:100%;max-width:520px;max-height:88vh;overflow:auto;background:#12131d;border:1px solid rgba(255,255,255,.12);border-radius:26px 26px 0 0;padding:20px 18px calc(22px + env(safe-area-inset-bottom));color:#f2f4fb;font:16px/1.45 -apple-system,system-ui,sans-serif;animation:vgUp .25s}" +
    "@keyframes vgUp{from{transform:translateY(40px);opacity:0}}" +
    "#vgSheet h3{margin:0 0 4px;font-size:22px;letter-spacing:-.4px}#vgSheet p.s{margin:0 0 16px;color:#8f97b0;font-size:14px}" +
    "#vgSheet input{width:100%;background:rgba(0,0,0,.4);border:1.5px solid rgba(255,255,255,.14);border-radius:14px;color:#fff;font:16px -apple-system,system-ui,sans-serif;padding:14px;margin:0 0 10px;outline:0}#vgSheet input:focus{border-color:#7c5cff}" +
    "#vgSheet .b{width:100%;display:flex;align-items:center;justify-content:center;gap:10px;border:0;border-radius:14px;padding:14px;font:700 16px -apple-system,system-ui,sans-serif;cursor:pointer;margin:0 0 10px;color:#fff;background:linear-gradient(135deg,#7c5cff,#22d3ee)}" +
    "#vgSheet .b.g{background:#fff;color:#1b1d2b}#vgSheet .b.o{background:rgba(255,255,255,.08);color:#f2f4fb;border:1px solid rgba(255,255,255,.14)}#vgSheet .b.r{background:rgba(251,113,133,.14);color:#fb7185;border:1px solid rgba(251,113,133,.35)}" +
    "#vgSheet .lk{background:none;border:0;color:#a78bfa;font:600 14px -apple-system,system-ui,sans-serif;cursor:pointer;padding:6px 2px}#vgSheet .row{display:flex;justify-content:space-between;align-items:center;padding:12px 0;border-top:1px solid rgba(255,255,255,.08);font-size:15px}#vgSheet .row span{color:#8f97b0}" +
    "#vgSheet .err{color:#fb7185;font-size:14px;min-height:20px;margin:0 0 6px}#vgSheet .x{float:right;background:rgba(255,255,255,.08);border:0;color:#fff;width:34px;height:34px;border-radius:50%;font-size:18px;cursor:pointer}" +
    "#vgSheet .or{text-align:center;color:#8f97b0;font-size:13px;margin:6px 0 12px}" +
    "#vgBan{position:sticky;top:0;z-index:40;background:linear-gradient(135deg,#7c5cff,#22d3ee);color:#fff;font:600 14px -apple-system,system-ui,sans-serif;padding:10px 14px;text-align:center}" +
    "#vgUpd{position:fixed;left:12px;right:12px;top:calc(env(safe-area-inset-top) + 10px);z-index:75;display:none;align-items:center;gap:10px;background:#1b1d2b;border:1px solid #7c5cff;border-radius:16px;padding:12px 14px;color:#fff;font:600 14px -apple-system,system-ui,sans-serif;box-shadow:0 10px 40px rgba(0,0,0,.5)}#vgUpd.show{display:flex}#vgUpd span{flex:1}#vgUpd button{background:linear-gradient(135deg,#7c5cff,#22d3ee);border:0;color:#fff;font:700 14px -apple-system,system-ui,sans-serif;padding:9px 14px;border-radius:11px;cursor:pointer}";
  var IC = {
    dl: '<svg viewBox="0 0 24 24"><path d="M12 3v12m0 0l-5-5m5 5l5-5M4 20h16"/></svg>',
    st: '<svg viewBox="0 0 24 24"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4L8.1 15.9M14.5 14.5L20 20M8.1 8.1L12 12"/></svg>',
    lb: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 9h18M8 14h8"/></svg>',
    me: '<svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-7 8-7s8 3 8 7"/></svg>'
  };
  var PAGES = [["./", "Download", "dl", "index.html"], ["studio.html", "Studio", "st", "studio.html"], ["library.html", "Library", "lb", "library.html"]];
  function curPage() { var p = location.pathname.split("/").pop() || "index.html"; return p; }
  function renderNav() {
    var n = $("#vgNav"); if (!n) { n = document.createElement("nav"); n.id = "vgNav"; document.body.appendChild(n); }
    var cp = curPage(), h = "";
    PAGES.forEach(function (p) { h += '<a href="' + p[0] + '" class="' + (cp === p[3] ? "on" : "") + '">' + IC[p[2]] + p[1] + "</a>"; });
    var u = VG.user, av = u && u.photoURL ? '<img src="' + esc(u.photoURL) + '" alt="">' : IC.me;
    h += '<button id="vgMe">' + av + (u ? "Account" : "Sign in") + "</button>";
    n.innerHTML = h; $("#vgMe").onclick = openSheet;
  }
  function sheet() {
    var s = $("#vgSheet"); if (!s) { s = document.createElement("div"); s.id = "vgSheet"; s.onclick = function (e) { if (e.target === s) closeSheet(); }; document.body.appendChild(s); }
    return s;
  }
  function closeSheet() { sheet().classList.remove("open"); }
  function openSheet() { sheet().classList.add("open"); VG.user ? profileView() : authView("in"); }
  VG.openAccount = openSheet;
  function box(html) { sheet().innerHTML = '<div class="box"><button class="x" id="vgX">\u00d7</button>' + html + "</div>"; $("#vgX").onclick = closeSheet; }
  function friendly(e) {
    var c = (e && e.code) || "";
    var map = { "auth/invalid-credential": "Wrong email or password.", "auth/wrong-password": "Wrong email or password.", "auth/user-not-found": "No account with this email.", "auth/email-already-in-use": "This email already has an account. Sign in instead.", "auth/weak-password": "Password needs at least 6 characters.", "auth/invalid-email": "That email does not look right.", "auth/too-many-requests": "Too many tries. Wait a minute.", "auth/network-request-failed": "No connection.", "auth/popup-closed-by-user": "Sign-in was cancelled.", "auth/cancelled-popup-request": "Sign-in was cancelled.", "auth/unauthorized-domain": "This site is not allowed for sign-in yet." };
    return map[c] || (e && e.message) || "Something went wrong.";
  }
  function authView(mode, msg) {
    var up = mode === "up", rs = mode === "reset";
    box("<h3>" + (rs ? "Reset password" : up ? "Create account" : "Sign in") + '</h3><p class="s">' + (rs ? "We email you a link to set a new password." : "Optional. Save your history on all your devices. The tools work without an account.") + "</p>" +
      (rs ? "" : '<button class="b g" id="vgG"><svg width="20" height="20" viewBox="0 0 48 48"><path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9.1 3.5l6.8-6.8C35.8 2.4 30.3 0 24 0 14.6 0 6.5 5.4 2.6 13.2l7.9 6.1C12.4 13.6 17.7 9.5 24 9.5z"/><path fill="#4285F4" d="M46.5 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.7c-.6 3-2.3 5.5-4.8 7.2l7.6 5.9c4.4-4.1 7-10.1 7-17.6z"/><path fill="#FBBC05" d="M10.5 28.7A14.5 14.5 0 0 1 9.5 24c0-1.6.3-3.2.8-4.7l-7.9-6.1A24 24 0 0 0 0 24c0 3.9.9 7.5 2.6 10.8l7.9-6.1z"/><path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.6-5.9c-2.1 1.4-4.9 2.3-8.3 2.3-6.3 0-11.6-4.1-13.5-9.8l-7.9 6.1C6.5 42.6 14.6 48 24 48z"/></svg>Continue with Google</button><div class="or">or use email</div>') +
      '<input id="vgE" type="email" autocomplete="email" placeholder="Email" inputmode="email">' + (rs ? "" : '<input id="vgP" type="password" autocomplete="' + (up ? "new-password" : "current-password") + '" placeholder="Password">') +
      '<div class="err" id="vgErr">' + esc(msg || "") + "</div>" +
      '<button class="b" id="vgGo">' + (rs ? "Send reset link" : up ? "Create account" : "Sign in") + "</button>" +
      '<div style="display:flex;justify-content:space-between">' + (rs ? '<button class="lk" id="vgL1">Back to sign in</button>' : (up ? '<button class="lk" id="vgL1">I have an account</button>' : '<button class="lk" id="vgL1">Create account</button><button class="lk" id="vgL2">Forgot password?</button>')) + "</div>" + versionRows());
    wireVersion();
    var err = function (t) { $("#vgErr").textContent = t; };
    $("#vgL1").onclick = function () { authView(rs ? "in" : up ? "in" : "up"); };
    if ($("#vgL2")) $("#vgL2").onclick = function () { authView("reset"); };
    if ($("#vgG")) $("#vgG").onclick = function () {
      loadFirebase().then(function (x) { return x.a.signInWithPopup(x.auth, new x.a.GoogleAuthProvider()); }).then(closeSheet).catch(function (e) { err(friendly(e)); });
    };
    $("#vgGo").onclick = function () {
      var em = $("#vgE").value.trim(), pw = rs ? "" : $("#vgP").value;
      if (!em) return err("Enter your email."); if (!rs && !pw) return err("Enter your password.");
      $("#vgGo").disabled = true; err("");
      loadFirebase().then(function (x) {
        if (rs) return x.a.sendPasswordResetEmail(x.auth, em).then(function () { authView("in", "Reset link sent. Check your inbox and spam."); });
        return (up ? x.a.createUserWithEmailAndPassword(x.auth, em, pw) : x.a.signInWithEmailAndPassword(x.auth, em, pw)).then(function () { closeSheet(); VG.toast(up ? "Account created" : "Signed in"); });
      }).catch(function (e) { err(friendly(e)); $("#vgGo").disabled = false; });
    };
  }
  function profileView() {
    var u = VG.user;
    box("<h3>" + esc(u.displayName || u.email || "Account") + '</h3><p class="s">' + esc(u.email || "") + "</p>" +
      '<a class="b o" href="library.html" style="text-decoration:none">My library</a>' + (VG.isAdmin ? '<a class="b o" href="admin.html" style="text-decoration:none">Admin panel</a>' : "") +
      '<button class="b o" id="vgOut">Sign out</button>' + versionRows());
    wireVersion();
    $("#vgOut").onclick = function () { fb.a.signOut(fb.auth).then(function () { closeSheet(); VG.toast("Signed out"); }); };
  }

  /* ---------- version, update check, hard restart ---------- */
  function versionRows() {
    return '<div class="row"><span>App version</span><b>' + APP_VERSION + '</b></div><div class="row"><span id="vgVS">Up to date</span><button class="lk" id="vgChk">Check for update</button></div>' +
      '<button class="b r" id="vgHard" style="margin-top:10px">Hard restart (clear cache and reload)</button>';
  }
  function wireVersion() {
    if ($("#vgChk")) $("#vgChk").onclick = function () { $("#vgVS").textContent = "Checking..."; checkUpdate(true); };
    if ($("#vgHard")) $("#vgHard").onclick = VG.hardRestart;
  }
  VG.hardRestart = function () {
    VG.toast("Restarting...");
    var tasks = [];
    if (navigator.serviceWorker && navigator.serviceWorker.getRegistrations) tasks.push(navigator.serviceWorker.getRegistrations().then(function (rs) { return Promise.all(rs.map(function (r) { return r.unregister(); })); }));
    if (window.caches) tasks.push(caches.keys().then(function (ks) { return Promise.all(ks.map(function (k) { return caches.delete(k); })); }));
    Promise.all(tasks).catch(function () {}).then(function () {
      var u = new URL(location.href); u.searchParams.set("r", Date.now()); location.replace(u.toString());
    });
  };
  function checkUpdate(manual) {
    return fetch("version.json?t=" + Date.now(), { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
      var vs = $("#vgVS");
      if (j.v && j.v !== APP_VERSION) {
        var b = $("#vgUpd"); if (!b) { b = document.createElement("div"); b.id = "vgUpd"; b.innerHTML = '<span></span><button>Update</button>'; document.body.appendChild(b); b.querySelector("button").onclick = VG.hardRestart; }
        b.querySelector("span").textContent = "New version " + j.v + " is ready"; b.classList.add("show");
        if (vs) vs.textContent = "New version " + j.v + " available";
      } else if (vs) vs.textContent = "You are on the latest version";
      if (manual && j.v === APP_VERSION) VG.toast("You are on the latest version");
    }).catch(function () { var vs = $("#vgVS"); if (vs) vs.textContent = "Could not check (offline?)"; });
  }

  /* ---------- announcement (set by admin) ---------- */
  function announce() {
    loadFirebase().then(function (x) { return x.m.getDoc(x.m.doc(x.db, "config", "app")); }).then(function (s) {
      if (!s.exists() || !s.data().message) return;
      var b = document.createElement("div"); b.id = "vgBan"; b.textContent = s.data().message; document.body.insertBefore(b, document.body.firstChild);
    }).catch(function () {});
  }

  /* ---------- boot ---------- */
  function boot() {
    var st = document.createElement("style"); st.textContent = CSS; document.head.appendChild(st);
    renderNav(); startAuth(); announce();
    checkUpdate(false);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) checkUpdate(false); });
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(function () {});
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();
