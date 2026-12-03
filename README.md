# Video Grabber

Ad-free video downloader for TikTok, Instagram, Facebook, X, Reddit and 1000+ other sites (powered by yt-dlp).

Web page: https://ahmed0088.github.io/video-grabber/

GitHub Pages is static, so the actual download runs in GitHub Actions: the page opens a pre-filled issue, a workflow runs yt-dlp, publishes the file as a temporary release (deleted after 3 days) and the page shows the download button. Only the repo owner can start jobs.

Limits: private/login-only videos, and sites that block GitHub servers (YouTube often does), can fail.
