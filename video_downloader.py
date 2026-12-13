"""
Video Downloader Portable
GUI (tkinter) per scaricare video da diversi siti.
Motore: yt-dlp (+ scraper dedicati per i siti non supportati nativamente).

Portabile: impostazioni, download, ffmpeg e aggiornamenti del motore
vengono tenuti nella stessa cartella dell'eseguibile.
"""
import hashlib
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import zipfile
from importlib.machinery import PathFinder
from urllib.parse import urlparse

APP_NAME = "Video Downloader Portable"
APP_VERSION = "1.0.0"

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

ENGINE_DIR = os.path.join(APP_DIR, "engine")          # motore yt-dlp aggiornato
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
DEFAULT_OUT = os.path.join(APP_DIR, "Downloads")


# --------------------------------------------------------------------------
# Motore aggiornabile: se esiste engine/yt_dlp lo si usa al posto di quello
# incorporato nell'eseguibile (permette di aggiornare senza ricompilare).
# --------------------------------------------------------------------------
class _EngineFinder:
    @staticmethod
    def find_spec(name, path=None, target=None):
        if name == "yt_dlp":
            return PathFinder.find_spec(name, [ENGINE_DIR], target)
        if name.startswith("yt_dlp."):
            return PathFinder.find_spec(name, path, target)
        return None


if os.path.isfile(os.path.join(ENGINE_DIR, "yt_dlp", "__init__.py")):
    sys.meta_path.insert(0, _EngineFinder)

import yt_dlp  # noqa: E402
from yt_dlp.extractor import gen_extractor_classes  # noqa: E402
from yt_dlp.extractor.common import InfoExtractor  # noqa: E402
from yt_dlp.utils import DownloadCancelled, DownloadError, ExtractorError, unescapeHTML  # noqa: E402

import tkinter as tk  # noqa: E402
from tkinter import filedialog, messagebox, ttk  # noqa: E402


# --------------------------------------------------------------------------
# Scraper per siti senza estrattore nativo
# --------------------------------------------------------------------------
MEDIA_RE = re.compile(r"""https?://[^\s"'<>\\]+?\.(?:mp4|m3u8|webm)(?:\?[^\s"'<>\\]*)?""", re.I)
BAD_MEDIA_RE = re.compile(r"preview|/pv/|\.mp4-|thumb|trailer|teaser|sprite|_small|/ads?/|banner|promo", re.I)
PRIORITY_PATTERNS = [
    r'"contentUrl"\s*:\s*"([^"]+)"',
    r'<meta[^>]+property=["\']og:video(?::url|:secure_url)?["\'][^>]+content=["\']([^"\']+)',
    r'<video[^>]+src=["\']([^"\']+)',
    r'<source[^>]+src=["\']([^"\']+)',
    r'"(?:ssrSrc|content_url|video_url|videoUrl|file|src|hls|mp4)"\s*:\s*"([^"]+?\.(?:mp4|m3u8)[^"]*)"',
    r"""video_(?:alt_)?url\d*\s*[:=]\s*['"]([^'"]+)""",
]
AGEGATE_RE = re.compile(r"age verification|verify your age|agegate|age-gate|verifica (?:dell')?et", re.I)
AGEGATE_MSG = ("Il sito mostra la verifica dell'età obbligatoria (richiede un account verificato). "
               "Accedi al sito con il tuo account nel browser, poi scegli quel browser in "
               "'Cookie da browser' (Firefox è il più affidabile) oppure metti un cookies.txt accanto al programma.")


def error_hint(msg):
    """Suggerimento leggibile per gli errori più comuni."""
    m = msg.lower()
    if "verifica dell'età" in m or "age" in m and "verif" in m:
        return ""
    if "unable to extract" in m or "403" in m or "forbidden" in m or "login" in m or "cloudflare" in m:
        return ("Suggerimento: il sito può richiedere verifica dell'età/login o avere una protezione anti-bot. "
                "Accedi nel browser e usa 'Cookie da browser' (o cookies.txt). "
                "Se il sito è cambiato, prova 'Aggiorna motore'.")
    if "could not copy" in m and "cookie" in m or "failed to decrypt" in m or "dpapi" in m:
        return ("Suggerimento: non riesco a leggere i cookie di quel browser (chiudilo e riprova, "
                "oppure usa Firefox o un file cookies.txt).")
    return ""


HEIGHT_RE = re.compile(r"(?<!\d)(2160|1440|1080|720|540|480|360|240)p?(?!\d)")


class ScraperBaseIE(InfoExtractor):
    """Cerca i link video direttamente nell'HTML della pagina."""

    IE_NAME = "HTML5Scraper"
    IE_DESC = "Scraper generico HTML5"
    _VALID_URL = r"https?://(?P<id>.+)"

    def _make_id(self, url):
        vid = self._match_id(url)
        vid = re.sub(r"\W+", "_", vid).strip("_")
        return vid[-80:] or "video"

    def _real_extract(self, url):
        video_id = self._make_id(url)
        try:
            page = self._download_webpage(url, video_id, headers={"Referer": url})
        except ExtractorError as e:
            msg = str(e)
            if "403" in msg or "503" in msg:
                raise ExtractorError(
                    "Il sito ha bloccato la richiesta (protezione anti-bot / Cloudflare). "
                    "Apri il sito nel tuo browser, poi scegli quel browser in 'Cookie da browser' e riprova.",
                    expected=True)
            raise

        if AGEGATE_RE.search(page[:20000]):
            raise ExtractorError(AGEGATE_MSG, expected=True)

        text = page.replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&")

        urls = []
        for pat in PRIORITY_PATTERNS:
            for m in re.finditer(pat, text, re.I):
                u = unescapeHTML(m.group(1)).strip()
                if u.startswith("//"):
                    u = "https:" + u
                if u.startswith("http") and re.search(r"\.(mp4|m3u8|webm)", u, re.I) and not BAD_MEDIA_RE.search(u):
                    urls.append(u)
        if not urls:
            urls = [u for u in MEDIA_RE.findall(text) if not BAD_MEDIA_RE.search(u)]
        urls = list(dict.fromkeys(urls))
        if not urls:
            raise ExtractorError("Nessun video trovato nella pagina.", expected=True)

        headers = {"Referer": url}
        formats = []
        for i, u in enumerate(urls):
            if ".m3u8" in u.lower():
                formats.extend(self._extract_m3u8_formats(
                    u, video_id, "mp4", m3u8_id=f"hls{i}", fatal=False, headers=headers))
            else:
                hm = HEIGHT_RE.search(u)
                height = int(hm.group(1)) if hm else None
                ext = "webm" if ".webm" in u.lower() else "mp4"
                formats.append({
                    "url": u,
                    "format_id": f"{ext}-{height or i}",
                    "height": height,
                    "ext": ext,
                    "http_headers": headers,
                })
        if not formats:
            raise ExtractorError("Nessun formato scaricabile trovato.", expected=True)

        title = (self._og_search_title(page, default=None)
                 or self._html_extract_title(page, default=None)
                 or video_id)
        return {
            "id": video_id,
            "title": unescapeHTML(title).strip(),
            "thumbnail": self._og_search_thumbnail(page, default=None),
            "formats": formats,
            "http_headers": headers,
            "age_limit": 18,
        }


class FaplaneIE(ScraperBaseIE):
    IE_NAME = "Faplane"
    IE_DESC = "faplane.com"
    _VALID_URL = r"https?://(?:www\.)?faplane\.com/(?:video|embed)/(?P<id>[^/?#]+)"


class AShemaleTubeIE(ScraperBaseIE):
    IE_NAME = "AShemaleTube"
    IE_DESC = "ashemaletube.com"
    _VALID_URL = r"https?://(?:www\.)?ashemaletube\.com/videos?/(?P<id>\d+)"

    def _real_extract(self, url):
        video_id = self._match_id(url)
        page = self._download_webpage(url, video_id, headers={"Referer": url})
        if AGEGATE_RE.search(page[:20000]):
            raise ExtractorError(AGEGATE_MSG, expected=True)
        sources = self._search_json(r"sources\s*:", page, "sources", video_id, default={})
        if not sources:
            return super()._real_extract(url)  # struttura cambiata: prova lo scraper generico
        headers = {"Referer": url}
        formats = []
        for key, src in sources.items():
            if not isinstance(src, str) or not src.startswith("http"):
                continue
            if key.lower().startswith("hls") or ".m3u8" in src:
                formats.extend(self._extract_m3u8_formats(
                    src, video_id, "mp4", m3u8_id="hls", fatal=False, headers=headers))
            else:
                hm = HEIGHT_RE.search(key) or HEIGHT_RE.search(src)
                formats.append({"url": src, "format_id": key, "ext": "mp4", "http_headers": headers,
                                "height": int(hm.group(1)) if hm else None})
        if not formats:
            raise ExtractorError("Nessun formato scaricabile trovato.", expected=True)
        title = (self._og_search_title(page, default=None)
                 or self._html_extract_title(page, default=None) or video_id)
        return {
            "id": video_id,
            "title": unescapeHTML(title).strip(),
            "thumbnail": self._og_search_thumbnail(page, default=None),
            "formats": formats,
            "http_headers": headers,
            "age_limit": 18,
        }


class FapHouseIE(ScraperBaseIE):
    """FapHouse è a pagamento: senza abbonamento è pubblico solo il trailer, che è ciò che scarichiamo."""
    IE_NAME = "FapHouse"
    IE_DESC = "faphouse.com (solo trailer pubblico)"
    _VALID_URL = r"https?://(?:[a-z]{2}\.)?faphouse\.com/videos/(?P<id>[^/?#]+)"

    def _real_extract(self, url):
        video_id = self._match_id(url)
        page = self._download_webpage(url, video_id, headers={"Referer": url})
        block = self._search_regex(r'(<video[^>]+id="video-trailer".*?</video>)', page, "trailer",
                                   default=None, flags=re.S)
        if not block:
            raise ExtractorError("Nessun trailer pubblico in questa pagina "
                                 "(il video completo di FapHouse è riservato agli abbonati).", expected=True)
        urls = re.findall(r'(?:src|data-fallback|data-av1-fallback)="(https?://[^"]+\.mp4[^"]*)"', block)
        headers = {"Referer": url}
        formats = []
        for u in dict.fromkeys(unescapeHTML(x) for x in urls):
            av1 = ".av1." in u
            hm = HEIGHT_RE.search(u.rsplit("/", 1)[-1])
            formats.append({
                "url": u,
                "format_id": f"trailer-{'av1' if av1 else 'h264'}",
                "ext": "mp4",
                "height": int(hm.group(1)) if hm else None,
                "vcodec": "av01" if av1 else "avc1",
                "quality": 0 if av1 else 1,  # H.264 preferito: si apre ovunque
                "http_headers": headers,
            })
        if not formats:
            raise ExtractorError("Trailer non trovato.", expected=True)
        title = (self._og_search_title(page, default=None)
                 or self._html_extract_title(page, default=None) or video_id)
        return {
            "id": video_id,
            "title": unescapeHTML(title).strip()[:120] + " (trailer)",
            "thumbnail": self._og_search_thumbnail(page, default=None),
            "formats": formats,
            "http_headers": headers,
            "age_limit": 18,
        }


CUSTOM_IES = [FaplaneIE, AShemaleTubeIE, FapHouseIE]

# Siti principali mostrati nella finestra "Siti supportati"
FEATURED_SITES = [
    ("xhamster.com", "yt-dlp nativo"),
    ("eporner.com", "yt-dlp nativo"),
    ("faplane.com", "scraper dedicato"),
    ("ashemaletube.com", "scraper dedicato"),
    ("faphouse.com", "scraper dedicato (solo trailer pubblico)"),
    ("pornhub.com", "yt-dlp nativo"),
    ("xvideos.com", "yt-dlp nativo"),
    ("xnxx.com", "yt-dlp nativo"),
    ("spankbang.com", "yt-dlp nativo"),
    ("redtube.com", "yt-dlp nativo"),
    ("youporn.com", "yt-dlp nativo"),
    ("tube8.com", "yt-dlp nativo"),
    ("beeg.com", "yt-dlp nativo"),
    ("tnaflix.com", "yt-dlp nativo"),
    ("drtuber.com", "yt-dlp nativo"),
    ("sunporno.com", "yt-dlp nativo"),
    ("txxx.com", "yt-dlp nativo"),
    ("thisvid.com", "yt-dlp nativo"),
    ("youjizz.com", "yt-dlp nativo"),
    ("porntube.com", "yt-dlp nativo"),
    ("motherless / altri", "scraper generico HTML5"),
    ("YouTube, Vimeo, X/Twitter, Reddit, ...", "yt-dlp nativo (oltre 1800 siti)"),
]


_NATIVE_IES = None


def detect_site(url):
    """Ritorna (nome_estrattore, modalità) per il link."""
    global _NATIVE_IES
    url = url.strip()
    if not re.match(r"https?://", url, re.I):
        return None
    for ie in CUSTOM_IES:
        if ie.suitable(url):
            return ie.IE_NAME, "scraper dedicato"
    if _NATIVE_IES is None:
        _NATIVE_IES = [ie for ie in gen_extractor_classes() if ie.ie_key() != "Generic"]
    for ie in _NATIVE_IES:
        try:
            if ie.suitable(url):
                return ie.IE_NAME, "yt-dlp nativo"
        except Exception:
            pass
    host = urlparse(url).netloc.lower().removeprefix("www.")
    return host or "sconosciuto", "generico (yt-dlp + scraper HTML5)"


# --------------------------------------------------------------------------
# Utility
# --------------------------------------------------------------------------
def find_ffmpeg():
    for c in (os.path.join(APP_DIR, "ffmpeg.exe"),
              os.path.join(APP_DIR, "ffmpeg", "ffmpeg.exe"),
              os.path.join(APP_DIR, "ffmpeg", "bin", "ffmpeg.exe"),
              os.path.join(APP_DIR, "ffmpeg")):
        if os.path.isfile(c):
            return c
    return shutil.which("ffmpeg")


def fmt_bytes(n):
    if not n:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def fmt_eta(s):
    if s is None:
        return "-"
    s = int(s)
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def load_settings():
    d = {"outdir": DEFAULT_OUT, "quality": "Migliore", "cookies": "Nessuno"}
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            d.update(json.load(f))
    except Exception:
        pass
    return d


def save_settings(d):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2)
    except Exception:
        pass


QUALITIES = {"Migliore": None, "2160p": 2160, "1440p": 1440, "1080p": 1080, "720p": 720, "480p": 480, "360p": 360}
COOKIE_BROWSERS = ["Nessuno", "chrome", "edge", "firefox", "brave", "opera", "vivaldi", "chromium"]


# --------------------------------------------------------------------------
# Download (thread separato)
# --------------------------------------------------------------------------
class Job:
    _next = 1

    def __init__(self, url):
        self.id = Job._next
        Job._next += 1
        self.url = url
        info = detect_site(url) or ("?", "?")
        self.site, self.mode = info
        self.title = url
        self.status = "In coda"
        self.removed = False


class _Logger:
    def __init__(self, emit, job):
        self.emit, self.job = emit, job

    def debug(self, msg):
        if not msg.startswith("[debug]") and not msg.startswith("[download]"):
            self.emit("log", f"#{self.job.id} {msg}")

    def info(self, msg):
        self.debug(msg)

    def warning(self, msg):
        self.emit("log", f"#{self.job.id} AVVISO: {msg}")

    def error(self, msg):
        self.emit("log", f"#{self.job.id} ERRORE: {msg}")


def build_ydl(job, settings, emit, cancel_ev):
    ffmpeg = find_ffmpeg()
    h = QUALITIES.get(settings.get("quality"))
    hf = f"[height<={h}]" if h else ""
    if ffmpeg:
        fmt = f"bv*{hf}+ba/b{hf}/bv*+ba/b"
    else:
        fmt = f"b{hf}/b"  # senza ffmpeg: solo formati già completi di audio

    def hook(d):
        if cancel_ev.is_set():
            raise DownloadCancelled("Annullato dall'utente")
        info = d.get("info_dict") or {}
        if info.get("title") and job.title != info["title"]:
            job.title = info["title"]
            emit("title", job.id, job.title)
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            pct = None
            if total:
                pct = done * 100.0 / total
            elif d.get("fragment_count"):
                pct = (d.get("fragment_index") or 0) * 100.0 / d["fragment_count"]
            emit("progress", job.id, pct, d.get("speed"), d.get("eta"), done, total)
        elif d["status"] == "finished":
            emit("status", job.id, "Elaborazione...")

    def pphook(d):
        if d["status"] == "started":
            emit("status", job.id, f"Post-processo ({d.get('postprocessor')})...")

    opts = {
        "outtmpl": os.path.join(settings["outdir"], "%(title).150B [%(id).40B].%(ext)s"),
        "format": fmt,
        "merge_output_format": "mp4",
        "progress_hooks": [hook],
        "postprocessor_hooks": [pphook],
        "logger": _Logger(emit, job),
        "noprogress": True,
        "noplaylist": True,
        "windowsfilenames": True,
        "retries": 10,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": 4,
        "continuedl": True,
        "age_limit": None,
    }
    if ffmpeg:
        opts["ffmpeg_location"] = ffmpeg
    if settings.get("cookies") and settings["cookies"] != "Nessuno":
        opts["cookiesfrombrowser"] = (settings["cookies"],)
    cookie_txt = os.path.join(APP_DIR, "cookies.txt")
    if os.path.isfile(cookie_txt):
        opts["cookiefile"] = cookie_txt

    ydl = yt_dlp.YoutubeDL(opts, auto_init=False)
    for ie in CUSTOM_IES:
        ydl.add_info_extractor(ie())
    ydl.add_default_info_extractors()
    ydl.add_info_extractor(ScraperBaseIE())
    return ydl


def run_job(job, settings, emit, cancel_ev):
    os.makedirs(settings["outdir"], exist_ok=True)
    emit("status", job.id, "Analisi pagina...")
    with build_ydl(job, settings, emit, cancel_ev) as ydl:
        try:
            ydl.extract_info(job.url, download=True)
        except DownloadCancelled:
            raise
        except DownloadError:
            if cancel_ev.is_set() or job.mode != "generico (yt-dlp + scraper HTML5)":
                raise
            emit("log", f"#{job.id} yt-dlp generico fallito, provo lo scraper HTML5...")
            emit("status", job.id, "Scraper HTML5...")
            ydl.extract_info(job.url, download=True, ie_key="HTML5Scraper")


class Worker(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.q = queue.Queue()
        self.cancel_ev = threading.Event()
        self.current = None

    def run(self):
        while True:
            job = self.q.get()
            if job.removed:
                continue
            self.current = job
            self.cancel_ev.clear()
            emit = self.app.emit
            try:
                run_job(job, dict(self.app.settings), emit, self.cancel_ev)
                emit("done", job.id, "Completato")
            except DownloadCancelled:
                emit("done", job.id, "Annullato")
            except Exception as e:
                msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
                emit("log", f"#{job.id} {msg}")
                hint = error_hint(msg)
                if hint:
                    emit("log", f"#{job.id} {hint}")
                if not isinstance(e, (DownloadError, ExtractorError)):
                    emit("log", traceback.format_exc())
                emit("done", job.id, "Errore")
            finally:
                self.current = None


# --------------------------------------------------------------------------
# Aggiornamento motore yt-dlp (da PyPI, verificato con sha256)
# --------------------------------------------------------------------------
def update_engine(emit):
    try:
        emit("log", "Controllo ultima versione di yt-dlp su PyPI...")
        req = urllib.request.Request("https://pypi.org/pypi/yt-dlp/json", headers={"User-Agent": APP_NAME})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
        latest = data["info"]["version"]
        current = yt_dlp.version.__version__
        if latest == current:
            emit("engine", f"Il motore è già aggiornato (yt-dlp {current}).")
            return
        wheel = next(u for u in data["urls"] if u["packagetype"] == "bdist_wheel")
        emit("log", f"Scarico yt-dlp {latest}...")
        req = urllib.request.Request(wheel["url"], headers={"User-Agent": APP_NAME})
        with urllib.request.urlopen(req, timeout=120) as r:
            blob = r.read()
        if hashlib.sha256(blob).hexdigest() != wheel["digests"]["sha256"]:
            raise RuntimeError("Checksum non valido, aggiornamento annullato.")
        tmp = ENGINE_DIR + ".new"
        shutil.rmtree(tmp, ignore_errors=True)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            for m in z.namelist():
                if m.startswith("yt_dlp/"):
                    z.extract(m, tmp)
        shutil.rmtree(ENGINE_DIR, ignore_errors=True)
        os.replace(tmp, ENGINE_DIR)
        emit("engine", f"yt-dlp aggiornato da {current} a {latest}.\nRiavvia il programma per usarlo.")
    except Exception as e:
        emit("engine", f"Aggiornamento non riuscito: {e}")


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} {APP_VERSION}")
        self.geometry("1000x680")
        self.minsize(820, 560)
        self.settings = load_settings()
        self.events = queue.Queue()
        self.jobs = {}
        self._detect_after = None

        self._style()
        self._build()
        self.worker = Worker(self)
        self.worker.start()
        self.after(100, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # --- aspetto -----------------------------------------------------------
    def _style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        bg, fg, acc = "#1e1f24", "#e6e6e6", "#e8505b"
        self.configure(bg=bg)
        st.configure(".", background=bg, foreground=fg, fieldbackground="#2a2c33", font=("Segoe UI", 10))
        st.configure("TLabel", background=bg, foreground=fg)
        st.configure("Muted.TLabel", foreground="#9aa0aa")
        st.configure("Detect.TLabel", foreground="#7fd1a0", font=("Segoe UI", 10, "bold"))
        st.configure("Title.TLabel", font=("Segoe UI", 15, "bold"))
        st.configure("TButton", background="#33363f", foreground=fg, borderwidth=0, padding=(10, 5))
        st.map("TButton", background=[("active", "#444854")])
        st.configure("Accent.TButton", background=acc, foreground="white", font=("Segoe UI", 10, "bold"))
        st.map("Accent.TButton", background=[("active", "#f06470")])
        st.configure("TEntry", foreground=fg, insertcolor=fg)
        st.configure("TCombobox", foreground=fg, background="#33363f", arrowcolor=fg)
        st.map("TCombobox", fieldbackground=[("readonly", "#2a2c33")], foreground=[("readonly", fg)])
        st.configure("Treeview", background="#25272d", fieldbackground="#25272d", foreground=fg, rowheight=24)
        st.configure("Treeview.Heading", background="#33363f", foreground=fg, relief="flat")
        st.map("Treeview", background=[("selected", "#3d5a80")])
        st.configure("Horizontal.TProgressbar", troughcolor="#2a2c33", background=acc, thickness=18)
        self.option_add("*TCombobox*Listbox.background", "#2a2c33")
        self.option_add("*TCombobox*Listbox.foreground", fg)

    def _build(self):
        pad = {"padx": 12, "pady": 4}
        ttk.Label(self, text="Video Downloader", style="Title.TLabel").pack(anchor="w", padx=12, pady=(10, 0))
        ttk.Label(self, text="Incolla uno o più link (uno per riga). Il sito viene riconosciuto automaticamente.",
                  style="Muted.TLabel").pack(anchor="w", **pad)

        top = ttk.Frame(self)
        top.pack(fill="x", **pad)
        self.url_text = tk.Text(top, height=3, bg="#2a2c33", fg="#e6e6e6", insertbackground="#e6e6e6",
                                relief="flat", font=("Segoe UI", 10), wrap="none")
        self.url_text.pack(side="left", fill="x", expand=True)
        self.url_text.bind("<<Modified>>", self._on_url_change)
        btns = ttk.Frame(top)
        btns.pack(side="left", padx=(8, 0), fill="y")
        ttk.Button(btns, text="Incolla", command=self._paste).pack(fill="x")
        ttk.Button(btns, text="Scarica", style="Accent.TButton", command=self._add_jobs).pack(fill="x", pady=(6, 0))

        self.detect_var = tk.StringVar(value="Sito rilevato: -")
        ttk.Label(self, textvariable=self.detect_var, style="Detect.TLabel").pack(anchor="w", **pad)

        opt = ttk.Frame(self)
        opt.pack(fill="x", **pad)
        ttk.Label(opt, text="Cartella:").pack(side="left")
        self.out_var = tk.StringVar(value=self.settings["outdir"])
        ttk.Entry(opt, textvariable=self.out_var).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(opt, text="Sfoglia", command=self._browse).pack(side="left")
        ttk.Button(opt, text="Apri", command=self._open_folder).pack(side="left", padx=(6, 0))

        opt2 = ttk.Frame(self)
        opt2.pack(fill="x", **pad)
        ttk.Label(opt2, text="Qualità:").pack(side="left")
        self.q_var = tk.StringVar(value=self.settings["quality"])
        ttk.Combobox(opt2, textvariable=self.q_var, values=list(QUALITIES), state="readonly",
                     width=10).pack(side="left", padx=6)
        ttk.Label(opt2, text="Cookie da browser:").pack(side="left", padx=(16, 0))
        self.c_var = tk.StringVar(value=self.settings["cookies"])
        ttk.Combobox(opt2, textvariable=self.c_var, values=COOKIE_BROWSERS, state="readonly",
                     width=10).pack(side="left", padx=6)
        ttk.Button(opt2, text="Siti supportati", command=self._show_sites).pack(side="right")
        ttk.Button(opt2, text="Aggiorna motore", command=self._update_engine).pack(side="right", padx=6)

        # Coda
        cols = ("site", "title", "status", "progress", "size", "speed", "eta")
        heads = ("Sito", "Titolo", "Stato", "%", "Dimensione", "Velocità", "ETA")
        widths = (110, 360, 140, 60, 100, 100, 70)
        tf = ttk.Frame(self)
        tf.pack(fill="both", expand=True, **pad)
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w" if c in ("title", "site", "status") else "center",
                             stretch=(c == "title"))
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.tag_configure("ok", foreground="#7fd1a0")
        self.tree.tag_configure("err", foreground="#ff7b7b")

        act = ttk.Frame(self)
        act.pack(fill="x", **pad)
        ttk.Button(act, text="Annulla corrente", command=self._cancel).pack(side="left")
        ttk.Button(act, text="Rimuovi selezionati", command=self._remove).pack(side="left", padx=6)
        ttk.Button(act, text="Pulisci completati", command=self._clear_done).pack(side="left")
        ttk.Button(act, text="Riprova selezionati", command=self._retry).pack(side="left", padx=6)

        # Barra di stato del download
        pf = ttk.Frame(self)
        pf.pack(fill="x", **pad)
        self.pbar = ttk.Progressbar(pf, mode="determinate", maximum=100)
        self.pbar.pack(fill="x")
        self.prog_var = tk.StringVar(value="Pronto.")
        ttk.Label(pf, textvariable=self.prog_var, style="Muted.TLabel").pack(anchor="w", pady=(4, 0))

        # Log
        self.log = tk.Text(self, height=6, bg="#16171b", fg="#b8bcc4", relief="flat",
                           font=("Consolas", 9), state="disabled", wrap="word")
        self.log.pack(fill="x", padx=12, pady=(4, 4))

        ff = find_ffmpeg()
        engine = "aggiornato" if os.path.isdir(ENGINE_DIR) else "incorporato"
        status = (f"yt-dlp {yt_dlp.version.__version__} ({engine})   |   "
                  f"ffmpeg: {'trovato' if ff else 'NON trovato (metti ffmpeg.exe accanto al programma per qualità massima)'}")
        ttk.Label(self, text=status, style="Muted.TLabel").pack(anchor="w", padx=12, pady=(0, 8))

    # --- eventi dal worker ---------------------------------------------------
    def emit(self, *ev):
        self.events.put(ev)

    def _poll(self):
        try:
            while True:
                self._handle(*self.events.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _handle(self, kind, *a):
        if kind == "log":
            self._log(a[0])
        elif kind == "engine":
            self._log(a[0])
            messagebox.showinfo("Aggiorna motore", a[0])
        elif kind == "title":
            jid, title = a
            if self.tree.exists(str(jid)):
                self.tree.set(str(jid), "title", title)
        elif kind == "status":
            jid, s = a
            self._set(jid, status=s)
            self.prog_var.set(f"#{jid}: {s}")
        elif kind == "progress":
            jid, pct, speed, eta, done, total = a
            p = f"{pct:.1f}%" if pct is not None else "-"
            self._set(jid, status="Download...", progress=p, size=fmt_bytes(total or done),
                      speed=(fmt_bytes(speed) + "/s") if speed else "-", eta=fmt_eta(eta))
            if pct is None:
                if str(self.pbar["mode"]) != "indeterminate":
                    self.pbar.configure(mode="indeterminate")
                    self.pbar.start(15)
            else:
                if str(self.pbar["mode"]) != "determinate":
                    self.pbar.stop()
                    self.pbar.configure(mode="determinate")
                self.pbar["value"] = pct
            title = self.jobs[jid].title if jid in self.jobs else ""
            self.prog_var.set(f"#{jid} {title[:70]}  —  {p}  —  {fmt_bytes(done)} / {fmt_bytes(total)}"
                              f"  —  {(fmt_bytes(speed) + '/s') if speed else '-'}  —  ETA {fmt_eta(eta)}")
        elif kind == "done":
            jid, s = a
            tag = "ok" if s == "Completato" else "err"
            extra = {"progress": "100%", "speed": "-", "eta": "-"} if s == "Completato" else {"speed": "-", "eta": "-"}
            self._set(jid, status=s, tag=tag, **extra)
            if jid in self.jobs:
                self.jobs[jid].status = s
            self.pbar.stop()
            self.pbar.configure(mode="determinate")
            self.pbar["value"] = 100 if s == "Completato" else 0
            self.prog_var.set(f"#{jid}: {s}.  In coda: {self._pending_count()}")

    def _set(self, jid, tag=None, **vals):
        iid = str(jid)
        if not self.tree.exists(iid):
            return
        for k, v in vals.items():
            self.tree.set(iid, k, v)
        if tag:
            self.tree.item(iid, tags=(tag,))

    def _log(self, msg):
        self.log.configure(state="normal")
        self.log.insert("end", msg.rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _pending_count(self):
        return sum(1 for j in self.jobs.values() if j.status == "In coda")

    # --- azioni --------------------------------------------------------------
    def _urls(self):
        raw = self.url_text.get("1.0", "end")
        return [u.strip() for u in re.split(r"[\s]+", raw) if re.match(r"https?://", u.strip(), re.I)]

    def _on_url_change(self, _e=None):
        self.url_text.edit_modified(False)
        if self._detect_after:
            self.after_cancel(self._detect_after)
        self._detect_after = self.after(400, self._detect)

    def _detect(self):
        urls = self._urls()
        if not urls:
            self.detect_var.set("Sito rilevato: -")
            return

        def work():
            res = [detect_site(u) for u in urls[:20]]
            parts = [f"{n} ({m})" for n, m in res if n]
            more = f"  (+{len(urls) - 20})" if len(urls) > 20 else ""
            self.after(0, lambda: self.detect_var.set("Sito rilevato: " + ",  ".join(parts) + more))

        threading.Thread(target=work, daemon=True).start()

    def _paste(self):
        try:
            clip = self.clipboard_get()
        except tk.TclError:
            return
        cur = self.url_text.get("1.0", "end").strip()
        self.url_text.insert("end", ("\n" if cur else "") + clip.strip())

    def _sync_settings(self):
        self.settings.update(outdir=self.out_var.get().strip() or DEFAULT_OUT,
                             quality=self.q_var.get(), cookies=self.c_var.get())
        save_settings(self.settings)

    def _add_jobs(self):
        urls = self._urls()
        if not urls:
            messagebox.showwarning(APP_NAME, "Inserisci almeno un link valido (http/https).")
            return
        self._sync_settings()
        for u in urls:
            self._enqueue(Job(u))
        self.url_text.delete("1.0", "end")
        self.prog_var.set(f"Aggiunti {len(urls)} link alla coda.")

    def _enqueue(self, job):
        self.jobs[job.id] = job
        self.tree.insert("", "end", iid=str(job.id),
                         values=(job.site, job.url, "In coda", "0%", "-", "-", "-"))
        self.worker.q.put(job)

    def _cancel(self):
        if self.worker.current:
            self.worker.cancel_ev.set()
            self.prog_var.set("Annullamento in corso...")

    def _remove(self):
        for iid in self.tree.selection():
            job = self.jobs.get(int(iid))
            if job is None:
                continue
            if self.worker.current is job:
                self.worker.cancel_ev.set()
            job.removed = True
            self.tree.delete(iid)
            self.jobs.pop(job.id, None)

    def _clear_done(self):
        for jid, job in list(self.jobs.items()):
            if job.status in ("Completato", "Annullato", "Errore"):
                self.tree.delete(str(jid))
                self.jobs.pop(jid)

    def _retry(self):
        self._sync_settings()
        for iid in self.tree.selection():
            job = self.jobs.get(int(iid))
            if job and job.status in ("Annullato", "Errore"):
                self.tree.delete(iid)
                self.jobs.pop(job.id)
                self._enqueue(Job(job.url))

    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.out_var.get() or APP_DIR)
        if d:
            self.out_var.set(d)
            self._sync_settings()

    def _open_folder(self):
        d = self.out_var.get().strip() or DEFAULT_OUT
        os.makedirs(d, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(d)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", d])
        else:
            subprocess.Popen(["xdg-open", d])

    def _show_sites(self):
        w = tk.Toplevel(self)
        w.title("Siti supportati")
        w.configure(bg="#1e1f24")
        w.geometry("560x560")
        tv = ttk.Treeview(w, columns=("site", "mode"), show="headings")
        tv.heading("site", text="Sito")
        tv.heading("mode", text="Modalità")
        tv.column("site", width=260)
        tv.column("mode", width=260)
        for s, m in FEATURED_SITES:
            tv.insert("", "end", values=(s, m))
        tv.pack(fill="both", expand=True, padx=10, pady=10)
        ttk.Label(w, text="Qualunque altro sito viene comunque provato con l'estrattore\n"
                          "generico di yt-dlp e poi con lo scraper HTML5.",
                  style="Muted.TLabel").pack(padx=10, pady=(0, 10))

    def _update_engine(self):
        if messagebox.askyesno("Aggiorna motore",
                               "Scaricare l'ultima versione di yt-dlp da PyPI nella cartella 'engine'?\n"
                               "I siti cambiano spesso: aggiornare risolve molti errori."):
            threading.Thread(target=update_engine, args=(self.emit,), daemon=True).start()

    def _on_close(self):
        self._sync_settings()
        if self.worker.current and not messagebox.askyesno(APP_NAME, "C'è un download in corso. Uscire comunque?"):
            return
        self.worker.cancel_ev.set()
        self.destroy()


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
