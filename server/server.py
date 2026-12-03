#!/usr/bin/env python3
"""Video Grabber backend. Stdlib only + yt-dlp + ffmpeg. No shell is ever used."""
import os, re, json, time, uuid, shutil, threading, subprocess, ipaddress, socket, glob
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

PORT = int(os.environ.get("PORT", "10000"))
TMP = os.environ.get("VG_TMP", "/tmp/vg")
MAXMB = int(os.environ.get("VG_MAXMB", "450"))
TTL = 15 * 60
JOBS = {}
LOCK = threading.Lock()
SLOTS = threading.Semaphore(2)
RATE = {}
ORIGINS = [o for o in os.environ.get("VG_ORIGINS", "https://ahmed0088.github.io,http://localhost,http://127.0.0.1").split(",") if o]
os.makedirs(TMP, exist_ok=True)

def origin_ok(o):
    return bool(o) and any(o == a or o.startswith(a + ":") for a in ORIGINS)

def safe_url(u):
    if not re.match(r"^https?://[^\s]+$", u or "") or len(u) > 2000:
        return False
    host = urlparse(u).hostname or ""
    try:
        for fam, _, _, _, sa in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(sa[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
    except Exception:
        return False
    return True

def rate_ok(ip, limit=20, per=600):
    now = time.time()
    with LOCK:
        hits = [t for t in RATE.get(ip, []) if now - t < per]
        if len(hits) >= limit:
            RATE[ip] = hits
            return False
        hits.append(now)
        RATE[ip] = hits
    return True

def fmt_args(mode, q):
    if mode == "mp3":
        return ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
    if mode == "m4a":
        return ["-x", "--audio-format", "m4a", "--audio-quality", "0"]
    h = q if q.isdigit() else None
    if h:
        f = "bv*[height<=%s][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=%s]+ba/b[height<=%s]/b" % (h, h, h)
    else:
        f = "bv*[vcodec^=avc1]+ba[ext=m4a]/bv*+ba/b"
    return ["-f", f, "--merge-output-format", "mp4", "-S", "res,vcodec:h264"] if not h else ["-f", f, "--merge-output-format", "mp4"]

import unicodedata
def clean_name(title, url=""):
    t = re.sub(r"https?://\S+", " ", title or "")
    t = re.sub(r"[#@]\S+", " ", t)
    t = re.sub(r"\b\d{6,}\b", " ", t).replace("_", " ")
    t = "".join(c if (unicodedata.category(c)[0] in "LNM" or c in " -_'") else " " for c in t)
    t = re.sub(r"\s+", " ", t).strip(" -_'")
    if len(t) > 50:
        cut = t[:50]
        t = (cut.rsplit(" ", 1)[0] if " " in cut else cut).strip(" -_'")
    if not t:
        host = (urlparse(url).hostname or "video").lower().replace("www.", "").split(".")[0]
        t = host.capitalize() + " video"
    return t

def tidy_files(d, files, url):
    main = next((f for f in files if f.endswith((".mp4", ".mp3", ".m4a"))), files[0])
    stem = os.path.basename(main).rsplit(".", 1)[0]
    base = clean_name(stem, url)
    out = []
    for f in files:
        n = os.path.basename(f)
        new = base + n[len(stem):] if n.startswith(stem) else base + "." + n.rsplit(".", 1)[-1]
        dst = os.path.join(d, new)
        if dst != f:
            if os.path.exists(dst): dst = os.path.join(d, "%s (2)%s" % (base, new[len(base):]))
            os.rename(f, dst)
        out.append(dst)
    return out

def run_job(jid, url, mode, q, thumb, subs):
    job = JOBS[jid]
    d = os.path.join(TMP, jid)
    os.makedirs(d, exist_ok=True)
    try:
        with SLOTS:
            job["state"] = "working"
            cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "--no-progress",
                   "--max-filesize", "%dM" % MAXMB, "--socket-timeout", "20", "--retries", "3",
                   "-o", os.path.join(d, "%(title).200B.%(ext)s")]
            cmd += fmt_args(mode, q)
            if thumb:
                cmd += ["--write-thumbnail", "--convert-thumbnails", "jpg"]
            if subs:
                cmd += ["--write-subs", "--write-auto-subs", "--sub-langs", "en.*,ar.*", "--convert-subs", "srt"]
            cmd += ["--", url]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        files = sorted(f for f in glob.glob(os.path.join(d, "*")) if os.path.isfile(f) and not f.endswith((".part", ".ytdl")))
        if p.returncode != 0 or not files:
            err = (p.stderr or "").strip().splitlines()[-1:] or ["failed"]
            job.update(state="failed", error=err[0][:300])
            return
        files = tidy_files(d, files, url)
        # main file first
        files.sort(key=lambda f: (0 if f.endswith((".mp4", ".mp3", ".m4a")) else 1, f))
        job["files"] = [{"name": os.path.basename(f), "size": os.path.getsize(f)} for f in files]
        job["state"] = "done"
    except subprocess.TimeoutExpired:
        job.update(state="failed", error="Timed out")
    except Exception as e:
        job.update(state="failed", error=str(e)[:200])

def cleaner():
    while True:
        time.sleep(60)
        now = time.time()
        with LOCK:
            old = [k for k, v in JOBS.items() if now - v["t"] > TTL]
            for k in old:
                JOBS.pop(k, None)
        for k in old:
            shutil.rmtree(os.path.join(TMP, k), ignore_errors=True)

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def cors(self):
        o = self.headers.get("Origin", "")
        if origin_ok(o):
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
    def js(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)
    def do_OPTIONS(self):
        self.send_response(204); self.cors(); self.send_header("Content-Length", "0"); self.end_headers()
    def ip(self):
        return (self.headers.get("X-Forwarded-For", "") or self.client_address[0]).split(",")[0].strip()
    def do_GET(self):
        u = urlparse(self.path); qs = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in ("/", "/health", "/api/health"):
            return self.js(200, {"ok": True, "service": "video-grabber"})
        if u.path == "/api/info":
            url = qs.get("url", "")
            if not rate_ok(self.ip()) or not safe_url(url):
                return self.js(400, {"error": "Invalid or blocked link"})
            try:
                p = subprocess.run(["yt-dlp", "-J", "--no-playlist", "--no-warnings", "--socket-timeout", "15", "--", url],
                                   capture_output=True, text=True, timeout=40)
                if p.returncode != 0:
                    return self.js(422, {"error": ((p.stderr or "").strip().splitlines() or ["Cannot read this link"])[-1][:250]})
                d = json.loads(p.stdout)
                return self.js(200, {"title": d.get("title"), "thumbnail": d.get("thumbnail"), "duration": d.get("duration"),
                                     "uploader": d.get("uploader"), "site": d.get("extractor_key")})
            except Exception as e:
                return self.js(500, {"error": str(e)[:200]})
        m = re.match(r"^/api/status/([a-f0-9]{12})$", u.path)
        if m:
            j = JOBS.get(m.group(1))
            if not j: return self.js(404, {"error": "Expired"})
            out = {"state": j["state"]}
            if j["state"] == "failed": out["error"] = j.get("error", "failed")
            if j["state"] == "done": out["files"] = j["files"]
            return self.js(200, out)
        m = re.match(r"^/api/file/([a-f0-9]{12})/(\d+)$", u.path)
        if m:
            j = JOBS.get(m.group(1))
            if not j or j["state"] != "done": return self.js(404, {"error": "Expired"})
            i = int(m.group(2))
            if i >= len(j["files"]): return self.js(404, {"error": "No such file"})
            name = j["files"][i]["name"]
            path = os.path.join(TMP, m.group(1), name)
            if not os.path.isfile(path): return self.js(404, {"error": "Expired"})
            ctype = {"mp4": "video/mp4", "mp3": "audio/mpeg", "m4a": "audio/mp4", "jpg": "image/jpeg", "srt": "text/plain"}.get(name.rsplit(".", 1)[-1], "application/octet-stream")
            size = os.path.getsize(path)
            self.send_response(200); self.cors()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (re.sub(r'[^A-Za-z0-9._ \[\]-]', "_", name), quote(name)))
            self.end_headers()
            with open(path, "rb") as f:
                while True:
                    b = f.read(262144)
                    if not b: break
                    self.wfile.write(b)
            return
        self.js(404, {"error": "Not found"})
    def do_POST(self):
        u = urlparse(self.path)
        if u.path != "/api/prepare":
            return self.js(404, {"error": "Not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n > 4096: raise ValueError
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self.js(400, {"error": "Bad request"})
        url = str(body.get("url", "")).strip()
        mode = body.get("mode", "video"); mode = mode if mode in ("video", "mp3", "m4a") else "video"
        q = str(body.get("quality", "best")); q = q if q in ("best", "2160", "1440", "1080", "720", "480", "360") else "best"
        if not origin_ok(self.headers.get("Origin", "")):
            return self.js(403, {"error": "Not allowed"})
        if not rate_ok(self.ip()) or not safe_url(url):
            return self.js(400, {"error": "Invalid link or too many requests, wait a few minutes"})
        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = {"state": "queued", "t": time.time()}
        threading.Thread(target=run_job, args=(jid, url, mode, q, bool(body.get("thumb")), bool(body.get("subs"))), daemon=True).start()
        self.js(200, {"id": jid})

if __name__ == "__main__":
    threading.Thread(target=cleaner, daemon=True).start()
    print("listening", PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
