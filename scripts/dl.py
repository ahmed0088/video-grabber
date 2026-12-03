#!/usr/bin/env python3
"""Parse a job request (issue body) and run yt-dlp safely. No shell is used."""
import os, re, subprocess, sys, json, glob

body = os.environ.get("ISSUE_BODY", "")
outdir = sys.argv[1] if len(sys.argv) > 1 else "out"
opts = {}
for line in body.splitlines():
    m = re.match(r"^\s*(url|mode|quality|thumb|subs)\s*:\s*(\S.*?)\s*$", line, re.I)
    if m and m.group(1).lower() not in opts:
        opts[m.group(1).lower()] = m.group(2)

url = opts.get("url", "")
if not re.match(r"^https?://[^\s]+$", url):
    print("ERROR: invalid or missing url"); sys.exit(2)
mode = opts.get("mode", "video").lower()
if mode not in ("video", "mp3", "m4a"): mode = "video"
q = opts.get("quality", "best").lower()
if q not in ("best", "2160", "1440", "1080", "720", "480", "360"): q = "best"
thumb = opts.get("thumb", "no").lower() == "yes"
subs = opts.get("subs", "no").lower() == "yes"

os.makedirs(outdir, exist_ok=True)
cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "--restrict-filenames",
       "--trim-filenames", "90", "--retries", "5", "--max-filesize", "1900M",
       "-o", os.path.join(outdir, "%(title).70s [%(id)s].%(ext)s")]
if mode == "video":
    h = "" if q == "best" else f"[height<={q}]"
    cmd += ["-f", f"bv*{h}+ba/b{h}/b", "-S", "vcodec:h264,acodec:aac",
            "--merge-output-format", "mp4"]
elif mode == "mp3":
    cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
else:
    cmd += ["-x", "--audio-format", "m4a", "--audio-quality", "0"]
if thumb: cmd += ["--write-thumbnail", "--convert-thumbnails", "jpg"]
if subs: cmd += ["--write-subs", "--write-auto-subs", "--sub-langs", "en.*,ar.*", "--convert-subs", "srt"]
cmd += ["--", url]
print("running yt-dlp for mode", mode, "quality", q)
r = subprocess.run(cmd)
files = [f for f in glob.glob(os.path.join(outdir, "*")) if os.path.isfile(f)]
if r.returncode != 0 or not files:
    print("ERROR: yt-dlp failed", r.returncode); sys.exit(1)
print(json.dumps([os.path.basename(f) for f in files]))
