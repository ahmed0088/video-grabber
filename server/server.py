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
        f = "bv*[vcodec^=avc1]+ba[ext=m4a]/bv*[height<=1280]+ba/bv*+ba/b"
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
    if len([c for c in t if c.isalpha()]) > 3 and t == t.upper():
        t = re.sub(r"(^|[\s(-])([a-z])", lambda m: m.group(1) + m.group(2).upper(), t.lower())
        t = re.sub(r"\bi\b", "I", t)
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

def run_stream(cmd, job, lo, hi, parse, timeout=900):
    """Run cmd, feed stdout lines to parse(line)->0..100 float|None, map into job["pct"] between lo and hi. Returns (rc, stderr_tail)."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    errs = []
    def drain():
        for l in p.stderr: errs.append(l)
    t = threading.Thread(target=drain, daemon=True); t.start()
    timed_out = threading.Event()
    def expire():
        if p.poll() is None:
            timed_out.set()
            p.kill()
    watchdog = threading.Timer(timeout, expire)
    watchdog.daemon = True
    watchdog.start()
    try:
        for line in p.stdout:
            v = parse(line)
            if v is not None:
                job["pct"] = max(job.get("pct", 0), round(lo + (hi - lo) * max(0.0, min(100.0, v)) / 100.0, 1))
        p.wait(timeout=30)
    finally:
        watchdog.cancel()
        if p.poll() is None: p.kill()
        p.wait()
    if timed_out.is_set(): raise subprocess.TimeoutExpired(cmd, timeout)
    t.join(timeout=2)
    return p.returncode, "".join(errs).strip()

def parse_ytdlp(line):
    m = re.search(r"^dlp:\s*([0-9.]+)%", line.strip())
    return float(m.group(1)) if m else None

def media_duration(path):
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], capture_output=True, text=True, timeout=30)
        return float(p.stdout.strip())
    except Exception:
        return 0.0

import urllib.request, zipfile
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

def friendly_error(raw):
    r = (raw or "").lower()
    if "unsupported url" in r: return "This link type isn't supported. Try the video or photo link copied from the app's Share button."
    if "private" in r or "login" in r or "sign in" in r or "age" in r and "restrict" in r: return "This post is private or needs a login, so it can't be saved."
    if "429" in r or "too many" in r or "rate" in r and "limit" in r: return "The site is limiting requests right now. Wait a few minutes and try again."
    if "403" in r or "blocked" in r or "bot" in r or "unexpected response" in r or "confirm you" in r: return "The site blocked this request (common with YouTube and Instagram). Try again later or try another link."
    if "404" in r or "not found" in r or "removed" in r or "unavailable" in r or "deleted" in r: return "This post was not found. It may have been deleted."
    if "timed out" in r or "timeout" in r: return "The server took too long. Try again."
    if "larger than max-filesize" in r or "too large" in r: return "This file is too large for the free server."
    if "no video" in r or "no usable" in r: return "No video was found at this link."
    return "Could not save this link. Check it and try again."

def resolve_url(u):
    if re.search(r"//(vt|vm|www)\.tiktok\.com/(t/)?[A-Za-z0-9]+/?(\?|$)", u) and "/video/" not in u and "/photo/" not in u:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA})
            return urllib.request.urlopen(req, timeout=20).geturl()
        except Exception:
            return u
    return u

def tiktok_photo_item(url):
    m = re.search(r"tiktok\.com/(@[^/]+)/(?:photo|video)/(\d+)", url)
    if not m: return None
    page = "https://www.tiktok.com/%s/video/%s" % (m.group(1), m.group(2))
    last = None
    for _ in range(3):
        try:
            req = urllib.request.Request(page, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
            h = urllib.request.urlopen(req, timeout=30).read().decode("utf8", "ignore")
            mm = re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', h, re.S)
            d = json.loads(mm.group(1))
            it = d["__DEFAULT_SCOPE__"]["webapp.video-detail"]["itemInfo"]["itemStruct"]
            if it.get("imagePost"): return it
            return None
        except Exception as e:
            last = e; time.sleep(1.5)
    raise RuntimeError("photo page unavailable")

def fetch_to(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.tiktok.com/"})
    with urllib.request.urlopen(req, timeout=40) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)

def run_photo_job(jid, it, mode, url):
    job = JOBS[jid]; d = os.path.join(TMP, jid); os.makedirs(d, exist_ok=True)
    imgs = [(i["imageURL"]["urlList"] or [None])[0] for i in it["imagePost"]["images"]]
    imgs = [x for x in imgs if x][:35]
    job["state"] = "working"; job["stage"] = "photos"; job["pct"] = 2
    paths = []
    for i, u in enumerate(imgs):
        p = os.path.join(d, "raw%02d" % i)
        fetch_to(u, p)
        j = os.path.join(d, "p%02d.jpg" % (i + 1))
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", p, "-frames:v", "1", "-q:v", "2", j], check=True, timeout=60)
        os.remove(p); paths.append(j)
        job["pct"] = 2 + 38 * (i + 1) / len(imgs)
    audio = None
    mu = (it.get("music") or {}).get("playUrl")
    if mu:
        try:
            audio = os.path.join(d, "sound.m4a"); fetch_to(mu, audio)
            if os.path.getsize(audio) < 1000: audio = None
        except Exception:
            audio = None
    job["pct"] = 45
    base = clean_name(it.get("desc") or "", url)
    if base.lower().endswith(" video"): base = "TikTok photos"
    files = []
    if mode in ("mp3", "m4a"):
        if not audio: raise RuntimeError("no sound")
        out = os.path.join(d, base + "." + mode)
        c = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", audio, "-vn"] + (["-c:a", "libmp3lame", "-q:a", "2"] if mode == "mp3" else ["-c:a", "aac", "-b:a", "192k"]) + [out]
        subprocess.run(c, check=True, timeout=120); files.append(out)
    else:
        dur = 0.0
        if audio: dur = media_duration(audio)
        n = len(paths)
        per = max(2.5, min(5.0, (dur / n) if dur else 3.5))
        total = per * n
        lst = os.path.join(d, "list.txt")
        with open(lst, "w") as f:
            for p in paths: f.write("file '%s'\nduration %.2f\n" % (p, per))
            f.write("file '%s'\n" % paths[-1])
        out = os.path.join(d, base + ".mp4")
        vf = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=25,format=yuv420p"
        c = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "concat", "-safe", "0", "-i", lst]
        if audio: c += ["-stream_loop", "-1", "-i", audio]
        c += ["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart", "-t", "%.2f" % total]
        if audio: c += ["-c:a", "aac", "-b:a", "160k", "-af", "afade=t=out:st=%.2f:d=1" % max(0, total - 1), "-map", "0:v", "-map", "1:a"]
        subprocess.run(c + [out], check=True, timeout=600); files.append(out)
        job["pct"] = 90
        z = os.path.join(d, base + ".zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:
            for i, p in enumerate(paths): zf.write(p, "%s %02d.jpg" % (base, i + 1))
        files.append(z)
    job["files"] = [{"name": os.path.basename(f), "size": os.path.getsize(f)} for f in files]
    job["state"] = "done"

def run_job(jid, url, mode, q, thumb, subs):
    try:
        url = resolve_url(url)
        if "tiktok.com" in url:
            it = tiktok_photo_item(url) if ("/photo/" in url or "/video/" in url) else None
            if it:
                return run_photo_job(jid, it, mode, url)
    except Exception as e:
        JOBS[jid].update(state="failed", error=friendly_error(str(e)))
        return
    return run_job_ytdlp(jid, url, mode, q, thumb, subs)

def probe_streams(path):
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,pix_fmt,height", "-of", "json", path],
                           capture_output=True, text=True, timeout=30)
        return json.loads(p.stdout or "{}").get("streams", [])
    except Exception:
        return []

def fix_playable(d, files, url, job):
    """Instagram (and YouTube) often serve VP9/AV1 video, or video with no audio. iPhones then play only the sound
    (or nothing). Make every video file H.264 + AAC so it plays and saves to the gallery everywhere."""
    out = []
    for f in files:
        if not f.lower().endswith((".mp4", ".webm", ".mkv", ".mov")):
            out.append(f); continue
        tmp = None
        try:
            st = probe_streams(f)
            v = next((s for s in st if s.get("codec_type") == "video"), None)
            a = next((s for s in st if s.get("codec_type") == "audio"), None)
            if not v:
                job["unconverted"] = True
                out.append(f); continue
            aud = None
            if not a:
                # video came without sound: fetch the separate audio stream and add it
                try:
                    ad = os.path.join(d, "_aud"); os.makedirs(ad, exist_ok=True)
                    subprocess.run(["yt-dlp", "--no-playlist", "--no-warnings", "--socket-timeout", "20", "-f", "ba/bestaudio",
                                    "-o", os.path.join(ad, "a.%(ext)s"), "--", url], capture_output=True, text=True, timeout=120)
                    got = [x for x in glob.glob(os.path.join(ad, "a.*")) if not x.endswith((".part", ".ytdl"))]
                    aud = got[0] if got else None
                except Exception:
                    aud = None
            need_v = v.get("codec_name") != "h264" or v.get("pix_fmt") not in (None, "yuv420p")
            if not need_v and not aud:
                out.append(f); continue
            job["stage"] = "convert"; job["pct"] = max(70, job.get("pct", 0))
            tmp = f.rsplit(".", 1)[0] + ".fix.mp4"
            cmd = ["nice", "-n", "10", "ffmpeg", "-y", "-v", "error", "-i", f]
            if aud: cmd += ["-i", aud]
            cmd += ["-map", "0:v:0"]
            if aud: cmd += ["-map", "1:a:0"]
            elif a: cmd += ["-map", "0:a:0"]
            if need_v:
                cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-threads", "1", "-pix_fmt", "yuv420p",
                        "-vf", "scale=-2:'min(1280,ih)'"]
            else:
                cmd += ["-c:v", "copy"]
            if aud or a: cmd += ["-c:a", "aac", "-b:a", "128k"]
            cmd += ["-shortest", "-movflags", "+faststart", tmp]
            span = media_duration(f) or 1
            def fix_pf(line, _span=span):
                m = re.match(r"out_time_(?:us|ms)=(\d+)", line.strip())
                return (int(m.group(1)) / 1e6 / _span * 100.0) if m else None
            cmd = cmd[:4] + ["-progress", "pipe:1", "-nostats"] + cmd[4:]
            rc, _serr = run_stream(cmd, job, 70, 99, fix_pf, 540)
            if rc == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 1000:
                dst = f.rsplit(".", 1)[0] + ".mp4"
                os.replace(tmp, dst)
                if f != dst: os.remove(f)
                out.append(dst)
            else:
                if os.path.isfile(tmp): os.remove(tmp)
                job["unconverted"] = True   # serving the original: do not let the phone promise iPhone playback
                out.append(f)
        except Exception:
            if tmp and os.path.isfile(tmp): os.remove(tmp)
            job["unconverted"] = True
            out.append(f)
    shutil.rmtree(os.path.join(d, "_aud"), ignore_errors=True)
    return out

def run_job_ytdlp(jid, url, mode, q, thumb, subs):
    job = JOBS[jid]
    d = os.path.join(TMP, jid)
    os.makedirs(d, exist_ok=True)
    try:
        with SLOTS:
            job["state"] = "working"; job["stage"] = "download"
            cmd = ["yt-dlp", "--no-playlist", "--no-warnings",
                   "--max-filesize", "%dM" % MAXMB, "--socket-timeout", "20", "--retries", "3",
                   "-o", os.path.join(d, "%(title).200B.%(ext)s")]
            cmd += fmt_args(mode, q)
            if thumb:
                cmd += ["--write-thumbnail", "--convert-thumbnails", "jpg"]
            if subs:
                cmd += ["--write-subs", "--write-auto-subs", "--sub-langs", "en.*,ar.*", "--convert-subs", "srt"]
            cmd += ["--newline", "--progress", "--progress-template", "dlp:%(progress._percent_str)s", "--", url]
            rc, serr = run_stream(cmd, job, 0, 70, parse_ytdlp, 600)
            class _P: pass
            p = _P(); p.returncode = rc; p.stderr = serr
        files = sorted(f for f in glob.glob(os.path.join(d, "*")) if os.path.isfile(f) and not f.endswith((".part", ".ytdl")))
        if p.returncode != 0 or not files:
            err = (p.stderr or "").strip().splitlines()[-1:] or ["failed"]
            job.update(state="failed", error=friendly_error(err[0]))
            return
        if mode == "video":
            files = fix_playable(d, files, url, job)
        files = tidy_files(d, files, url)
        # main file first
        files.sort(key=lambda f: (0 if f.endswith((".mp4", ".mp3", ".m4a")) else 1, f))
        job["files"] = [{"name": os.path.basename(f), "size": os.path.getsize(f)} for f in files]
        job["state"] = "done"; job["stage"] = "ready"
    except subprocess.TimeoutExpired:
        job.update(state="failed", error=friendly_error("timed out"))
    except Exception as e:
        job.update(state="failed", error=friendly_error(str(e)))

MAXUP = int(os.environ.get("VG_MAXUP_MB", "250")) * 1048576
AUDIO_EXT = (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac", ".weba")
OPS = ("cut", "convert", "audio", "gif", "compress", "mute")
FORMATS = ("mp4", "webm", "mp3", "m4a", "wav", "gif")

def num(v, default=None):
    try:
        x = float(v)
        return x if 0 <= x < 86400 else default
    except Exception:
        return default

def has_video(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=30)
    return "video" in p.stdout

def ffmpeg_cmd(src, out, op, fmt, start, end, vid):
    c = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    if op == "cut":
        if start: c += ["-ss", "%.3f" % start]
        if end: c += ["-to", "%.3f" % end]
    c += ["-i", src]
    if op in ("cut", "convert", "compress", "mute") and fmt in ("mp4", "webm") and vid:
        vf = ["-vf", "scale='min(1280,iw)':-2"] if op == "compress" else []
        crf = "30" if op == "compress" else "23"
        if fmt == "webm":
            c += vf + ["-c:v", "libvpx-vp9", "-crf", crf, "-b:v", "0", "-deadline", "realtime", "-cpu-used", "8"]
            c += ["-an"] if op == "mute" else ["-c:a", "libopus"]
        else:
            c += vf + ["-c:v", "libx264", "-preset", "veryfast", "-crf", crf, "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
            c += ["-an"] if op == "mute" else ["-c:a", "aac", "-b:a", "160k"]
    elif fmt == "gif":
        c += ["-vf", "fps=12,scale=480:-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse", "-loop", "0"]
    elif fmt == "mp3":
        c += ["-vn", "-c:a", "libmp3lame", "-q:a", "2"]
    elif fmt == "m4a":
        c += ["-vn", "-c:a", "aac", "-b:a", "192k"]
    elif fmt == "wav":
        c += ["-vn", "-c:a", "pcm_s16le"]
    return c + [out]

def run_proc(jid, src_kind, src, op, fmt, start, end, name_hint):
    job = JOBS[jid]
    d = os.path.join(TMP, jid)
    os.makedirs(os.path.join(d, "_in"), exist_ok=True)
    try:
        with SLOTS:
            job["state"] = "working"
            if src_kind == "url":
                dcmd = ["yt-dlp", "--no-playlist", "--no-warnings", "--max-filesize", "%dM" % MAXMB,
                        "--socket-timeout", "20", "--retries", "3", "-f", "bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
                        "--merge-output-format", "mp4", "-o", os.path.join(d, "_in", "%(title).200B.%(ext)s"),
                        "--newline", "--progress", "--progress-template", "dlp:%(progress._percent_str)s", "--", src]
                rc, serr = run_stream(dcmd, job, 0, 50, parse_ytdlp, 600)
                fs = [f for f in glob.glob(os.path.join(d, "_in", "*")) if not f.endswith((".part", ".ytdl"))]
                if rc != 0 or not fs:
                    job.update(state="failed", error=(serr.splitlines() or ["Download failed"])[-1][:300]); return
                src = fs[0]; name_hint = os.path.basename(src).rsplit(".", 1)[0]
            vid = has_video(src)
            if op == "audio":
                fmt = fmt if fmt in ("mp3", "m4a", "wav") else "mp3"
            elif op == "gif":
                fmt = "gif"
            elif not fmt:
                fmt = "mp4" if vid else "m4a"
            if not vid and fmt in ("mp4", "webm", "gif"):
                if fmt == "gif":
                    job.update(state="failed", error="This file has no video"); return
                fmt = "m4a"
            suffix = {"cut": " (cut)", "audio": "", "gif": "", "compress": " (small)", "mute": " (muted)", "convert": ""}[op]
            base = clean_name(name_hint, "") + suffix
            out = os.path.join(d, "%s.%s" % (base, fmt))
            total = media_duration(src)
            span = ((end if end else total) - (start or 0)) if op in ("cut", "gif", "audio") else total
            if not span or span <= 0: span = total or 1
            base_pct = 50 if src_kind == "url" else 0
            def pf(line):
                m = re.match(r"out_time_(?:us|ms)=(\d+)", line.strip())
                return (int(m.group(1)) / 1e6 / span * 100.0) if m else None
            cmd = ffmpeg_cmd(src, out, op, fmt, start, end, vid)
            cmd = cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
            rc, serr = run_stream(cmd, job, base_pct, 100, pf, 900)
            class _P: pass
            p = _P(); p.returncode = rc; p.stderr = serr
        if p.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) == 0:
            err = (p.stderr or "").strip().splitlines()[-1:] or ["Processing failed"]
            job.update(state="failed", error=friendly_error(err[0])); return
        job["files"] = [{"name": os.path.basename(out), "size": os.path.getsize(out)}]
        job["state"] = "done"
    except subprocess.TimeoutExpired:
        job.update(state="failed", error=friendly_error("timed out"))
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

# --- HotelOps cloud-run proxy: holds the GitHub start key (env GH_START_KEY) so no device has to ---
GH_KEY = os.environ.get("GH_START_KEY", "").strip()
GH_REPO = "ahmed0088/Depature-Tool"
GH_FLOWS = set(f for f in os.environ.get("GH_WORKFLOWS", "neorcha.yml,accor-loop.yml,enroll.yml,ingauge-audit.yml,manual-sales.yml,opera-cloud.yml,opera-scan.yml,outlook-probe.yml,outlook-reader.yml,outlook-actions.yml").split(",") if f) | {"outlook-actions.yml"}
GH_DISP = []
# Only these HotelOps (Firebase) logins may use the proxy. Empty list = proxy refuses everything.
GH_ALLOWED = set(e.strip().lower() for e in os.environ.get("GH_ALLOWED_EMAILS", "").split(",") if e.strip())
FB_VERIFY = os.environ.get("GH_VERIFY_URL", "https://identitytoolkit.googleapis.com/v1/accounts:lookup?key=" + os.environ.get("FIREBASE_API_KEY", "AIzaSyC0EEgikhcpPKqIe4B4qeL4lbPRbxrHJjc"))
GH_USERS = {}

def verify_user(tok):
    """Ask Google to check the HotelOps login token. Returns the lowercase email, or '' if not valid."""
    import hashlib
    if not tok or len(tok) > 4000: return ""
    h = hashlib.sha256(tok.encode()).hexdigest()
    now = time.time()
    with LOCK:
        hit = GH_USERS.get(h)
        if hit and now - hit[1] < 300: return hit[0]
    try:
        req = urllib.request.Request(FB_VERIFY, data=json.dumps({"idToken": tok}).encode(), method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as rr:
            u = (json.loads(rr.read()).get("users") or [{}])[0]
    except Exception:
        return ""
    em = str(u.get("email") or "").strip().lower()
    if not em or u.get("disabled"): return ""
    with LOCK:
        if len(GH_USERS) > 200: GH_USERS.clear()
        GH_USERS[h] = (em, now)
    return em

def gh_call(method, path, body=None):
    req = urllib.request.Request(os.environ.get("GH_API_BASE", "https://api.github.com") + "/repos/" + GH_REPO + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + GH_KEY,
                 "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json", "User-Agent": "hotelops-proxy"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


# ── HotelOps Ops Brain: Gemini proxy (key stays on this server) ──
GEMINI_KEY = os.environ.get("GEMINI_KEY", "")
GEMINI_MODELS = [m.strip() for m in os.environ.get("GEMINI_MODELS", "gemini-3-flash-preview,gemini-flash-latest,gemini-flash-lite-latest").split(",") if m.strip()]

# Privacy boundary: live hotel data never leaves for an external AI. Only these
# context lines may reach Gemini; everything else a client sends is dropped here.
# Widened Dec 8 by the owner's explicit choice: HIS OWN work-mail metadata (sender, subject,
# preview) may be sent in the question for the Outlook mail assistant. Guest/hotel data stays blocked.
_CTX_ALLOW = (
    re.compile(r"^Open page: [A-Za-z0-9][A-Za-z0-9 _-]{0,38}$"),
    re.compile(r"^Now: [0-9A-Za-z :,+()/-]{1,40}$"),
    re.compile(r"^Role: (owner|manager|supervisor|agent|staff)$"),
    re.compile(r"^App version: v[0-9]{1,5}$"),
)
def clean_ctx(ctx):
    """Keep only allow-listed, non-sensitive context lines; drop the rest."""
    out = []
    for line in str(ctx or "").split("\n"):
        line = line.strip()[:80]
        if any(p.match(line) for p in _CTX_ALLOW):
            out.append(line)
        if len(out) >= 4:
            break
    return "\n".join(out)[:200]

# Old app versions sent batches of guest names to sort by nationality. Never forward those.
_BATCH_NAMES = re.compile(r"^\s*guest names\s*:", re.I)

def gemini_ask(system, q, ctx, img=None):
    """One question to Gemini. Returns (model, text) or raises."""
    parts = [{"text": (("CONTEXT (HotelOps app state, allow-listed):\n" + ctx + "\n\n") if ctx else "") + "QUESTION: " + q}]
    if img:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": img}})
    body = {"system_instruction": {"parts": [{"text": system}]},
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 2000}}
    last = "no answer"
    for m in GEMINI_MODELS:
        req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/" + m + ":generateContent",
            data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                j = json.loads(r.read())
            txt = "".join(p.get("text", "") for p in (((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
            if txt.strip():
                return m, txt.strip()
            last = "empty answer"
        except urllib.error.HTTPError as e:
            last = "gemini " + str(e.code)
            if e.code in (400, 401, 403):
                break   # key or request problem: the next model will fail the same way
        except Exception:
            last = "gemini unreachable"
    raise RuntimeError(last)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def cors(self):
        o = self.headers.get("Origin", "")
        if origin_ok(o):
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-HO-Token")
    def js(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)
    def gh_guard(self, limit):
        if not origin_ok(self.headers.get("Origin", "")):
            self.js(403, {"error": "Not allowed"}); return False
        if not GH_KEY or not GH_ALLOWED:
            self.js(503, {"error": "not configured"}); return False
        if not rate_ok("ghauth:" + self.ip(), 60, 600):
            self.js(429, {"error": "Too many requests, wait a few minutes"}); return False
        who = verify_user(self.headers.get("X-HO-Token", ""))
        if not who or who not in GH_ALLOWED:
            self.js(401, {"error": "Sign in to HotelOps with the owner login"}); return False
        if not rate_ok("gh:" + who, limit, 600):
            self.js(429, {"error": "Too many requests, wait a few minutes"}); return False
        return True

    def brain_ask(self):
        if not origin_ok(self.headers.get("Origin", "")):
            return self.js(403, {"error": "Not allowed"})
        if not GEMINI_KEY:
            return self.js(503, {"error": "not configured"})
        if not rate_ok("brainip:" + self.ip(), 30, 600):
            return self.js(429, {"error": "Too many requests, wait a few minutes"})
        who = verify_user(self.headers.get("X-HO-Token", ""))
        if not who:
            return self.js(401, {"error": "Sign in to HotelOps first"})
        if not rate_ok("brain:" + who, 40, 600):
            return self.js(429, {"error": "Too many requests, wait a few minutes"})
        try:
            raw = json.loads(getattr(self, "_raw", b"") or b"{}")
            q = str(raw.get("q") or "").strip()[:6000]
            ctx = clean_ctx(raw.get("ctx"))
            system = str(raw.get("system") or "")[:4000]
            if _BATCH_NAMES.match(q):
                return self.js(400, {"error": "Guest names stay in the app - the assistant cannot sort them"})
            if not q:
                raise ValueError
        except Exception:
            return self.js(400, {"error": "Bad request"})
        try:
            model, txt = gemini_ask(system, q, ctx)
            return self.js(200, {"model": model, "text": txt})
        except Exception as e:
            return self.js(502, {"error": str(e)[:150]})

    def gh_api(self, method, u, qs):
        rest = u.path[len("/gh/api/"):]
        m = re.match(r"^(?:workflows/([A-Za-z0-9_.-]+\.yml)(/dispatches|/runs)?|runs/(\d{1,15}))$", rest)
        if not m: return self.js(404, {"error": "Not found"})
        wf, sub, rid = m.group(1), m.group(2), m.group(3)
        if wf and wf not in GH_FLOWS: return self.js(400, {"error": "Unknown workflow"})
        if (sub == "/dispatches") != (method == "POST"): return self.js(405, {"error": "Method not allowed"})
        if not self.gh_guard(10 if method == "POST" else 700): return
        path = "/actions/" + rest
        body = None
        if method == "POST":
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if n > 20000: raise ValueError
                raw = json.loads(getattr(self, "_raw", b"") or b"{}")
                inputs = raw.get("inputs") or {}
                if not isinstance(inputs, dict) or len(inputs) > 25 or any(not isinstance(k, str) or not re.match(r"^[A-Za-z0-9_]{1,40}$", k) or not isinstance(v, str) or len(v) > 8000 for k, v in inputs.items()):
                    raise ValueError
            except Exception:
                return self.js(400, {"error": "Bad request"})
            now = time.time()
            with LOCK:
                GH_DISP[:] = [t for t in GH_DISP if now - t < 3600]
                if len(GH_DISP) >= 30:
                    return self.js(429, {"error": "Too many cloud runs this hour"})
                GH_DISP.append(now)
            body = {"ref": "main", "inputs": inputs}
        else:
            q = []
            for k in ("per_page", "page", "event", "status"):
                v = qs.get(k)
                if v and re.match(r"^[a-z_0-9]{1,20}$", v):
                    q.append(k + "=" + (str(min(int(v), 30)) if k in ("per_page", "page") and v.isdigit() else v))
            if q: path += "?" + "&".join(q)
        st, j = gh_call(method, path, body)
        if st == 204:
            self.send_response(204); self.cors(); self.send_header("Content-Length", "0"); self.end_headers(); return
        if st == 0: return self.js(502, {"message": "GitHub unreachable"})
        return self.js(st, j if j is not None else {"message": "GitHub answered " + str(st)})
    def gh_get(self, u, qs):
        if u.path.startswith("/gh/api/"): return self.gh_api("GET", u, qs)
        wf = qs.get("workflow", "neorcha.yml")
        if u.path == "/gh/status":
            if not origin_ok(self.headers.get("Origin", "")):
                return self.js(403, {"error": "Not allowed"})
            return self.js(200, {"configured": bool(GH_KEY and GH_ALLOWED)})
        return self.js(404, {"error": "Not found"})
    def gh_post(self, u):
        # read the body first so a refused request never leaves bytes on a kept-alive connection
        try: n = int(self.headers.get("Content-Length", "0"))
        except Exception: n = 0
        if 0 < n <= 20000: self._raw = self.rfile.read(n)
        else:
            self._raw = b""
            if n > 20000: self.close_connection = True
        if u.path.startswith("/gh/api/"): return self.gh_api("POST", u, {})
        return self.js(404, {"error": "Not found"})

    def do_OPTIONS(self):
        self.send_response(204); self.cors(); self.send_header("Content-Length", "0"); self.end_headers()
    def ip(self):
        return (self.headers.get("X-Forwarded-For", "") or self.client_address[0]).split(",")[0].strip()
    def do_GET(self):
        u = urlparse(self.path); qs = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path.startswith("/gh/"): return self.gh_get(u, qs)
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
                    return self.js(422, {"error": friendly_error(((p.stderr or "").strip().splitlines() or [""])[-1])})
                d = json.loads(p.stdout)
                return self.js(200, {"title": d.get("title"), "thumbnail": d.get("thumbnail"), "duration": d.get("duration"),
                                     "uploader": d.get("uploader"), "site": d.get("extractor_key")})
            except Exception as e:
                return self.js(500, {"error": str(e)[:200]})
        m = re.match(r"^/api/status/([a-f0-9]{12})$", u.path)
        if m:
            j = JOBS.get(m.group(1))
            if not j: return self.js(404, {"state": "failed", "error": "This job is no longer available. Tap Try again."})
            if j["state"] == "done" and j.get("unconverted") and qs.get("original") != "1":
                return self.js(200, {"state": "failed", "error": "Could not prepare this file for iPhone. Update the app to save the original format."})
            out = {"state": j["state"]}
            out["pct"] = j.get("pct", 0)
            out["stage"] = j.get("stage", "")
            if j["state"] == "failed": out["error"] = j.get("error", "failed")
            if j["state"] == "done":
                out["files"] = j["files"]
                if j.get("unconverted"): out["note"] = "original-format"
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
            ctype = {"mp4": "video/mp4", "mp3": "audio/mpeg", "m4a": "audio/mp4", "jpg": "image/jpeg", "srt": "text/plain", "zip": "application/zip"}.get(name.rsplit(".", 1)[-1], "application/octet-stream")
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
        if u.path.startswith("/gh/"): return self.gh_post(u)
        if u.path == "/brain/ask":
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except Exception:
                n = 0
            if 0 < n <= 3600000:
                self._raw = self.rfile.read(n)
            else:
                self._raw = b""
                if n > 3600000:
                    self.close_connection = True
            return self.brain_ask()
        if u.path == "/api/upload":
            return self.upload(parse_qs(u.query))
        if u.path == "/api/process":
            return self.process()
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

    def upload(self, qs):
        if not origin_ok(self.headers.get("Origin", "")):
            return self.js(403, {"error": "Not allowed"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except Exception:
            n = 0
        if n <= 0 or n > MAXUP:
            return self.js(413, {"error": "File too big (max %d MB)" % (MAXUP // 1048576)})
        if not rate_ok(self.ip(), 12, 600):
            return self.js(429, {"error": "Too many requests, wait a few minutes"})
        name = os.path.basename((qs.get("name") or ["file"])[0])[:120]
        ext = os.path.splitext(name)[1].lower()
        ext = ext if re.match(r"^\.[a-z0-9]{1,5}$", ext) else ".bin"
        uid = uuid.uuid4().hex[:12]
        d = os.path.join(TMP, uid); os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "in" + ext)
        got = 0
        with open(path, "wb") as f:
            while got < n:
                b = self.rfile.read(min(262144, n - got))
                if not b: break
                f.write(b); got += len(b)
        if got != n:
            shutil.rmtree(d, ignore_errors=True)
            return self.js(400, {"error": "Upload interrupted"})
        JOBS[uid] = {"state": "upload", "t": time.time(), "path": path, "name": os.path.splitext(name)[0]}
        self.js(200, {"id": uid})
    def process(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n > 4096: raise ValueError
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self.js(400, {"error": "Bad request"})
        if not origin_ok(self.headers.get("Origin", "")):
            return self.js(403, {"error": "Not allowed"})
        op = body.get("op"); fmt = body.get("format") or None
        if op not in OPS or (fmt and fmt not in FORMATS):
            return self.js(400, {"error": "Bad options"})
        start = num(body.get("start"), 0) or 0; end = num(body.get("end"))
        if end is not None and end <= start:
            return self.js(400, {"error": "End must be after start"})
        if op == "cut" and not start and not end:
            return self.js(400, {"error": "Set a start or an end time"})
        if not rate_ok(self.ip()):
            return self.js(429, {"error": "Too many requests, wait a few minutes"})
        up = str(body.get("upload", ""))
        if up:
            j = JOBS.get(up)
            if not re.match(r"^[a-f0-9]{12}$", up) or not j or j.get("state") != "upload":
                return self.js(404, {"error": "Upload expired, pick the file again"})
            kind, src, hint = "file", j["path"], j.get("name", "video")
        else:
            url = str(body.get("url", "")).strip()
            if not safe_url(url):
                return self.js(400, {"error": "Invalid link"})
            kind, src, hint = "url", url, "video"
        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = {"state": "queued", "t": time.time()}
        threading.Thread(target=run_proc, args=(jid, kind, src, op, fmt, start, end, hint), daemon=True).start()
        self.js(200, {"id": jid})

if __name__ == "__main__":
    threading.Thread(target=cleaner, daemon=True).start()
    print("listening", PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
