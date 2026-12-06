"""DLTikTok — TikTok downloader backend (FastAPI + yt-dlp).

Flow:  POST /api/info {url}            -> video info + id
       POST /api/prepare {id, type}     -> server downloads file (mp4 / mp3), returns token
       GET  /api/file/{token}           -> sends the file, then deletes it
"""
import asyncio
import copy
import html as _html
import json
import os
import re
import secrets
import shutil
import time
import http.cookiejar
import urllib.parse
import urllib.request
from pathlib import Path

import yt_dlp
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

SITE_NAME = os.getenv("SITE_NAME", "DLTikTok")
SITE_URL = os.getenv("SITE_URL", "https://example.com").rstrip("/")
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "contact@example.com")
RATE_PER_MIN = int(os.getenv("RATE_PER_MIN", "12"))
MAX_PARALLEL = int(os.getenv("MAX_PARALLEL", "4"))
MAX_FILESIZE = int(os.getenv("MAX_FILESIZE_MB", "300")) * 1024 * 1024
# Instagram only gives sound to logged-in requests: it turns on when a cookies file is set
IG_COOKIES = os.getenv("IG_COOKIES_FILE", "")
IG_ENABLED = bool(IG_COOKIES) and Path(IG_COOKIES).exists()
FILE_TTL = 15 * 60  # seconds a prepared file / info stays valid

BASE = Path(__file__).parent
STATIC = BASE / "static"
TMP = Path(os.getenv("TMP_DIR", "/tmp/dltiktok"))
TMP.mkdir(parents=True, exist_ok=True)

TIKTOK_RE = re.compile(r"https?://(?:[a-z0-9-]+\.)*(?:tiktok\.com|instagram\.com|instagr\.am)/[^\s\"'<>]+", re.I)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

@app.middleware("http")
async def canonical_host(request: Request, call_next):
    # send visitors and Google from *.onrender.com to the real domain (keeps SEO on one site)
    host = (request.headers.get("host") or "").split(":")[0]
    path = request.url.path
    if (host.endswith(".onrender.com") and SITE_URL.startswith("https://") and request.method == "GET"
            and not path.startswith("/api/") and path not in ("/robots.txt", "/ads.txt")):
        q = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(SITE_URL + path + q, status_code=301)
    return await call_next(request)


_hits: dict[str, list[float]] = {}
_infos: dict[str, dict] = {}   # id -> {url, info, t}
_files: dict[str, dict] = {}   # token -> {path, name, t}
_sem = asyncio.Semaphore(MAX_PARALLEL)


# ---------- helpers ----------
def client_ip(req: Request) -> str:
    return (req.headers.get("cf-connecting-ip")
            or req.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or (req.client.host if req.client else "?"))


def rate_limit(req: Request):
    ip, now = client_ip(req), time.time()
    q = [t for t in _hits.get(ip, []) if now - t < 60]
    if len(q) >= RATE_PER_MIN:
        raise HTTPException(429, "Too many requests. Please wait a minute and try again.")
    q.append(now)
    _hits[ip] = q


def extract_url(text: str) -> str:
    m = TIKTOK_RE.search(text or "")
    if not m:
        raise HTTPException(400, "Please paste a valid TikTok or Instagram link.")
    return m.group(0).rstrip(".,)")


def is_ig(url: str) -> bool:
    return "instagram.com" in url or "instagr.am" in url


def safe_name(s: str, limit: int = 60) -> str:
    s = re.sub(r"[^\w\s-]", "", s or "", flags=re.UNICODE).strip()
    s = re.sub(r"\s+", "_", s)[:limit]
    return s or "tiktok"


BASE_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "socket_timeout": 20,
    "max_filesize": MAX_FILESIZE,
    "http_headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"},
}


def _get_info(url: str) -> dict:
    opts = dict(BASE_OPTS)
    if is_ig(url) and IG_ENABLED:
        opts["cookiefile"] = IG_COOKIES
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


# ---------- TikTok photo posts (slideshows) ----------
_UA = BASE_OPTS["http_headers"]["User-Agent"]


def _tt_photos(url: str) -> dict | None:
    """Read a TikTok photo post from its web page. Returns None if it is not one."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", _UA), ("Accept-Language", "en-US,en;q=0.9")]
    # TikTok no longer puts photo posts in the page, so ask tikwm (public API) first
    try:
        api = "https://www.tikwm.com/api/?url=" + urllib.parse.quote(url, safe="")
        j = json.loads(opener.open(api, timeout=20).read())
        d = j.get("data") or {}
        if j.get("code") == 0 and d.get("images"):
            return {"opener": opener, "images": d["images"], "music": d.get("music") or "",
                    "id": str(d.get("id") or ""), "author": (d.get("author") or {}).get("unique_id") or "",
                    "title": d.get("title") or "TikTok photos"}
        print(f"[tikwm] {url}: code={j.get('code')} msg={j.get('msg')}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[tikwm error] {url}: {e!r}", flush=True)
    page = opener.open(url, timeout=20).read().decode("utf-8", "replace")
    m = re.search(r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return None
    data = json.loads(m.group(1))
    item = (data.get("__DEFAULT_SCOPE__", {}).get("webapp.video-detail", {})
            .get("itemInfo", {}).get("itemStruct") or {})
    imgs = (item.get("imagePost") or {}).get("images") or []
    urls = []
    for im in imgs:
        lst = (im.get("imageURL") or {}).get("urlList") or []
        if lst:
            urls.append(next((u for u in lst if "jpeg" in u or ".jpg" in u), lst[0]))
    if not urls:
        return None
    music = item.get("music") or {}
    return {"opener": opener, "images": urls, "music": music.get("playUrl") or "",
            "id": str(item.get("id") or ""), "author": (item.get("author") or {}).get("uniqueId") or "",
            "title": item.get("desc") or "TikTok photos"}


def _fetch(opener, url: str) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"Referer": "https://www.tiktok.com/"})
    with opener.open(req, timeout=30) as r:
        return r.read(MAX_FILESIZE), r.headers.get("Content-Type", "")


def _download(url: str, kind: str, workdir: Path, info: dict | None = None) -> Path:
    opts = dict(BASE_OPTS)
    opts["outtmpl"] = str(workdir / "file.%(ext)s")
    if kind == "mp3":
        # Instagram's separate audio streams confuse ffprobe, so take the audio out of the full video
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio",
                                   "preferredcodec": "mp3", "preferredquality": "192"}]
    elif kind == "hd":
        # best quality, skipping the watermarked variant TikTok also offers
        opts["format"] = "best[format_note!*=watermark][vcodec!=none]/best[vcodec!=none]/best"
    else:
        # normal: smaller file (up to ~540p), no watermark
        opts["format"] = ("best[height<=576][format_note!*=watermark][vcodec!=none]/"
                          "worst[format_note!*=watermark][vcodec!=none]/best[vcodec!=none]/best")
    if info is not None and kind != "mp3":
        # Instagram keeps picture and sound in separate streams: download both and join them
        opts["format"] = ("bestvideo+bestaudio/best" if kind == "hd"
                          else "bestvideo[height<=720]+bestaudio/bestvideo+bestaudio/best")
        opts["merge_output_format"] = "mp4"
    with yt_dlp.YoutubeDL(opts) as ydl:
        if info is not None:
            # Instagram: reuse the data we already fetched (no second request to Instagram,
            # which often rate-limits servers) and only download the file from its CDN
            ydl.process_ie_result(copy.deepcopy(info), download=True)
        else:
            ydl.download([url])
    files = [p for p in workdir.iterdir() if p.is_file() and not p.name.endswith(".part")]
    if not files:
        raise RuntimeError("no file produced")
    return max(files, key=lambda p: p.stat().st_size)


def friendly_error(e: Exception) -> str:
    msg = str(e).lower()
    if "private" in msg or "login" in msg:
        return "This video is private or needs login, so it can't be downloaded."
    if "not available" in msg or "404" in msg or "unable to find" in msg or "unsupported url" in msg:
        return "Video not found. Check that the link is correct and the video still exists."
    if "no video" in msg or "photo" in msg or "slideshow" in msg:
        return "This post has no video (photos only). Paste a video or Reel link."
    if "429" in msg or "rate" in msg or "too many" in msg:
        return "Instagram/TikTok is busy right now. Please try again in a minute."
    if "audio codec" in msg:
        return "This video has no sound, so there is no MP3. Download it as MP4."
    if "file is larger" in msg:
        return "This video is too large to download."
    return "Couldn't fetch this video right now. Please try again in a moment."


# ---------- API ----------
class InfoReq(BaseModel):
    url: str


class PrepReq(BaseModel):
    id: str
    type: str = "mp4"


@app.post("/api/info")
async def api_info(body: InfoReq, req: Request):
    rate_limit(req)
    url = extract_url(body.url)
    if is_ig(url) and not IG_ENABLED:
        raise HTTPException(400, "Instagram downloads are coming soon. For now, please paste a TikTok link.")
    try:
        async with _sem:
            info = await asyncio.wait_for(asyncio.to_thread(_get_info, url), 40)
    except asyncio.TimeoutError:
        raise HTTPException(504, "TikTok is responding slowly. Please try again.")
    except Exception as e:  # noqa: BLE001
        info, err = None, e
    has_video = bool(info) and (any(f.get("vcodec") != "none" for f in info.get("formats") or [])
                                or (not info.get("formats") and info.get("vcodec") != "none"))
    if not has_video and not is_ig(url):
        try:
            ph = await asyncio.wait_for(asyncio.to_thread(_tt_photos, url), 30)
        except Exception as pe:  # noqa: BLE001
            print(f"[photos error] {url}: {pe!r}", flush=True)
            ph = None
        if ph:
            vid = secrets.token_urlsafe(10)
            _infos[vid] = {"url": url, "photos": ph, "t": time.time()}
            return {"id": vid, "type": "photos", "title": ph["title"][:150], "author": ph["author"],
                    "count": len(ph["images"]), "music": bool(ph["music"]),
                    "thumbnail": f"/api/photo/{vid}/0?inline=1"}
    if info is None:
        print(f"[info error] {url}: {err!r}", flush=True)
        raise HTTPException(422, friendly_error(err))
    vid = secrets.token_urlsafe(10)
    rec = {"url": info.get("webpage_url") or url, "info": info, "t": time.time()}
    _infos[vid] = rec
    # start fetching the normal MP4 right away, so the Download click is instant
    rec["pre"] = asyncio.create_task(_prefetch(rec["url"], info if is_ig(rec["url"]) else None))
    return {
        "id": vid,
        "title": (info.get("title") or info.get("description") or "TikTok video")[:150],
        "author": info.get("uploader") or info.get("creator") or "",
        "thumbnail": info.get("thumbnail") or "",
        "duration": info.get("duration") or 0,
    }


async def _prefetch(url: str, info: dict | None = None):
    workdir = TMP / ("pre_" + secrets.token_urlsafe(12))
    workdir.mkdir()
    try:
        async with _sem:
            return await asyncio.wait_for(asyncio.to_thread(_download, url, "mp4", workdir, info), 120)
    except Exception as e:  # noqa: BLE001
        print(f"[prefetch error] {url}: {e!r}", flush=True)
        shutil.rmtree(workdir, ignore_errors=True)
        return None


@app.post("/api/prepare")
async def api_prepare(body: PrepReq, req: Request):
    rate_limit(req)
    kind = body.type if body.type in ("mp3", "hd") else "mp4"
    rec = _infos.get(body.id)
    if not rec or time.time() - rec["t"] > FILE_TTL:
        raise HTTPException(410, "This link expired. Please paste the TikTok link again.")
    token = secrets.token_urlsafe(16)
    if "photos" in rec:
        return await _prepare_photo_mp3(rec, kind, token)
    pre, rec["pre"] = rec.get("pre"), None
    path = None
    if kind == "mp4" and pre is not None:
        path = await pre
    elif pre is not None and not pre.done():
        pre.add_done_callback(lambda t: t.result() and shutil.rmtree(t.result().parent, ignore_errors=True))
    elif pre is not None and pre.result():
        shutil.rmtree(pre.result().parent, ignore_errors=True)
    if path is not None:
        info = rec["info"]
        name = f"{SITE_NAME}_{safe_name(info.get('uploader') or '')}_{info.get('id', '')}.{path.suffix.lstrip('.')}"
        _files[token] = {"path": path, "name": name, "t": time.time()}
        return {"token": token, "name": name, "size": path.stat().st_size}
    workdir = TMP / token
    workdir.mkdir()
    try:
        async with _sem:
            ig_info = rec["info"] if is_ig(rec["url"]) else None
            path = await asyncio.wait_for(asyncio.to_thread(_download, rec["url"], kind, workdir, ig_info), 120)
    except Exception as e:  # noqa: BLE001
        print(f"[download error] {rec['url']} {kind}: {e!r}", flush=True)
        shutil.rmtree(workdir, ignore_errors=True)
        if isinstance(e, asyncio.TimeoutError):
            raise HTTPException(504, "Download took too long. Please try again.")
        raise HTTPException(422, friendly_error(e))
    info = rec["info"]
    tag = "_HD" if kind == "hd" else ""
    name = f"{SITE_NAME}_{safe_name(info.get('uploader') or '')}_{info.get('id', '')}{tag}.{path.suffix.lstrip('.')}"
    _files[token] = {"path": path, "name": name, "t": time.time()}
    return {"token": token, "name": name, "size": path.stat().st_size}


async def _prepare_photo_mp3(rec: dict, kind: str, token: str):
    ph = rec["photos"]
    if kind != "mp3" or not ph["music"]:
        raise HTTPException(400, "This post has photos only. Use the Save button under each photo.")
    workdir = TMP / token
    workdir.mkdir()
    try:
        data, ctype = await asyncio.wait_for(asyncio.to_thread(_fetch, ph["opener"], ph["music"]), 60)
        src = workdir / "music.src"
        src.write_bytes(data)
        path = workdir / "music.mp3"
        if "mpeg" in ctype or data[:3] == b"ID3":
            src.rename(path)
        else:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn", "-b:a", "192k", str(path))
            await asyncio.wait_for(proc.wait(), 60)
            if not path.exists():
                raise RuntimeError("ffmpeg failed")
    except Exception as e:  # noqa: BLE001
        print(f"[photo mp3 error] {rec['url']}: {e!r}", flush=True)
        shutil.rmtree(workdir, ignore_errors=True)
        raise HTTPException(422, "Could not get the sound of this post. Please try again.")
    name = f"{SITE_NAME}_{safe_name(ph['author'])}_{ph['id']}.mp3"
    _files[token] = {"path": path, "name": name, "t": time.time()}
    return {"token": token, "name": name, "size": path.stat().st_size}


@app.get("/api/photo/{vid}/{n}")
async def api_photo(vid: str, n: int, inline: int = 0):
    rec = _infos.get(vid)
    if not rec or "photos" not in rec or time.time() - rec["t"] > FILE_TTL:
        raise HTTPException(410, "This link expired. Please paste the TikTok link again.")
    ph = rec["photos"]
    if not 0 <= n < len(ph["images"]):
        raise HTTPException(404, "Photo not found.")
    cache = rec.setdefault("cache", {})
    if n not in cache:
        try:
            cache[n] = await asyncio.wait_for(asyncio.to_thread(_fetch, ph["opener"], ph["images"][n]), 30)
        except Exception as e:  # noqa: BLE001
            print(f"[photo error] {rec['url']} {n}: {e!r}", flush=True)
            raise HTTPException(502, "Could not load this photo. Please try again.")
    data, ctype = cache[n]
    ext = "png" if "png" in ctype else "webp" if "webp" in ctype else "jpg"
    media = ctype if ctype.startswith("image/") else "image/jpeg"
    name = f"{SITE_NAME}_{safe_name(ph['author'])}_{ph['id']}_{n + 1}.{ext}"
    disp = "inline" if inline else f'attachment; filename="{name}"'
    return Response(data, media_type=media, headers={"Content-Disposition": disp, "Cache-Control": "private, max-age=900"})


@app.post("/api/log", include_in_schema=False)
async def api_log(req: Request):
    body = (await req.body())[:500].decode("utf-8", "replace")
    print(f"[client] {body}", flush=True)
    return {"ok": True}


@app.get("/api/file/{token}")
async def api_file(token: str):
    rec = _files.get(token)
    if not rec or not rec["path"].exists():
        raise HTTPException(404, "File expired. Please download again.")
    media = "audio/mpeg" if rec["path"].suffix == ".mp3" else "video/mp4"
    # kept until the cleanup task removes it (max 15 min), so a second tap still works
    return FileResponse(rec["path"], media_type=media, filename=rec["name"])


# ---------- pages ----------
def render(page: str) -> HTMLResponse:
    return render_html((STATIC / page).read_text(encoding="utf-8"))


I18N_FILE = BASE / "i18n.json"
I18N = json.loads(I18N_FILE.read_text(encoding="utf-8")) if I18N_FILE.exists() else {"langs": {}, "pages": {}}
LANGS = I18N["langs"]
PAGES = I18N["pages"]


def lang_url(code: str) -> str:
    return f"{SITE_URL}/" if code == "en" else f"{SITE_URL}/{code}"


def render_home(code: str = "en", slug: str | None = None) -> HTMLResponse:
    t = dict(LANGS.get(code) or LANGS.get("en") or {})
    canon = lang_url(code)
    if slug:
        t.update({k: v for k, v in PAGES[slug].items() if k != "lang"})
        canon = f"{SITE_URL}/{slug}"
    t = {k: v.replace("{name}", SITE_NAME) for k, v in t.items()}
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for k, v in t.items():
        html = html.replace("{{t.%s}}" % k, v)
    html = re.sub(r"\{\{t\.\w+\}\}", "", html)  # optional texts a page doesn't use
    hreflang = "" if slug else "\n".join(
        f'<link rel="alternate" hreflang="{c}" href="{lang_url(c)}">' for c in LANGS
    ) + f'\n<link rel="alternate" hreflang="x-default" href="{SITE_URL}/">'
    options = "".join(
        f'<option value="{"/" if c == "en" else "/" + c}"{" selected" if c == code and not slug else ""}>{_html.escape(v["name"])}</option>'
        for c, v in LANGS.items()
    )
    strip = lambda x: re.sub(r"<[^>]+>", "", x)
    faq = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": strip(t[f"q{i}"]),
         "acceptedAnswer": {"@type": "Answer", "text": strip(t[f"a{i}"])}} for i in range(1, 5) if f"q{i}" in t]}
    js_t = {k: t[k] for k in ("paste", "clear", "eLink", "ePaste", "eNot", "photo", "photos") if k in t}
    html = (html.replace("{{LANG}}", code).replace("{{CANON}}", canon).replace("{{HREFLANG}}", hreflang)
            .replace("{{LANG_OPTIONS}}", options).replace("{{HOME}}", "/" if code == "en" else f"/{code}")
            .replace("{{FAQ_LD}}", json.dumps(faq, ensure_ascii=False))
            .replace("{{JS_T}}", json.dumps(js_t, ensure_ascii=False)))
    return render_html(html)


def render_html(html: str) -> HTMLResponse:
    html = html.replace("{{SITE_NAME}}", SITE_NAME).replace("{{SITE_URL}}", SITE_URL).replace("CONTACT_EMAIL", CONTACT_EMAIL)
    for asset in ("app.js", "style.css"):  # version stamp, so browsers never keep an old copy
        f = STATIC / asset
        if f.exists():
            html = html.replace(f'/static/{asset}"', f'/static/{asset}?v={int(f.stat().st_mtime)}"')
    ads = BASE / "ads"
    for slot in ("head", "banner"):
        f = ads / f"{slot}.html"
        html = html.replace(f"{{{{AD_{slot.upper()}}}}}", f.read_text(encoding="utf-8").strip() if f.exists() else "")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def home():
    return render_home("en")


FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
           '<rect width="96" height="96" rx="48" fill="#fe2c55"/>'
           '<path d="M48 22v38M32 46l16 16 16-16" stroke="#fff" stroke-width="9" fill="none" '
           'stroke-linecap="round" stroke-linejoin="round"/>'
           '<path d="M28 72h40" stroke="#25f4ee" stroke-width="8" stroke-linecap="round"/></svg>')


@app.get("/favicon.svg", include_in_schema=False)
@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return HTMLResponse(FAVICON, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


ADSENSE_PUB = os.getenv("ADSENSE_PUB", "pub-7342654022404349")


@app.api_route("/ads.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse, include_in_schema=False)
async def ads_txt():
    return f"google.com, {ADSENSE_PUB}, DIRECT, f08c47fec0942fa0\n"


@app.api_route("/robots.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse, include_in_schema=False)
async def robots():
    return f"User-agent: *\nAllow: /\nDisallow: /api/\nSitemap: {SITE_URL}/sitemap.xml\n"


@app.get("/sitemap.xml", include_in_schema=False)
async def sitemap():
    paths = [""] + [c for c in LANGS if c != "en"] + list(PAGES) + ["privacy", "terms", "dmca", "contact"]
    urls = "".join(f"<url><loc>{SITE_URL}/{p}</loc></url>" for p in paths)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    return HTMLResponse(xml, media_type="application/xml")


@app.get("/{page}", response_class=HTMLResponse)
async def legal(page: str):
    if page in ("privacy", "terms", "dmca", "contact"):
        return render(f"{page}.html")
    if page in LANGS and page != "en":
        return render_home(page)
    if page in PAGES:
        return render_home(PAGES[page].get("lang", "en"), page)
    raise HTTPException(404)


# ---------- cleanup ----------
async def _janitor():
    while True:
        now = time.time()
        for d in (_infos, _files):
            for k in [k for k, v in d.items() if now - v["t"] > FILE_TTL]:
                d.pop(k, None)
        for p in TMP.iterdir():
            if now - p.stat().st_mtime > FILE_TTL:
                shutil.rmtree(p, ignore_errors=True)
        for ip in [ip for ip, q in _hits.items() if not q or now - q[-1] > 120]:
            _hits.pop(ip, None)
        await asyncio.sleep(120)


@app.on_event("startup")
async def _start():
    asyncio.create_task(_janitor())
