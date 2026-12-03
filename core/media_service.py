"""yt-dlp + FFmpeg powered MP4 Video & MP3 Audio Downloader service.

Supports 1,000+ platforms via yt-dlp including YouTube, Facebook, Instagram,
X (Twitter), TikTok, Vimeo, Reddit, Twitch, SoundCloud, Dailymotion, and more.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yt_dlp
from yt_dlp.utils import DownloadError, download_range_func

from .desktop_bridge import save_file_to_downloads
from .image_service import find_ffmpeg, sanitize_filename

ProgressCallback = Callable[[float, str, str, str], None]  # (percent, stage_text, speed, eta)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
JOB_TTL_SECONDS = int(os.environ.get("JOB_TTL_SECONDS", "1800"))  # 30 minutes
MAX_CONCURRENT_JOBS = int(os.environ.get("MAX_CONCURRENT_JOBS", "4"))

ALLOWED_MP3_BITRATES = {"320", "256", "192", "128", "96"}
ALLOWED_VIDEO_QUALITIES = {"best", "2160", "1440", "1080", "720", "480", "360", "240"}
ALLOWED_BROWSERS = {"firefox", "chrome", "chromium", "brave", "edge", "opera", "vivaldi", "safari"}


@dataclass
class DownloadJob:
    job_id: str
    mode: str  # "video" or "audio"
    url: str
    status: str = "queued"  # queued | inspecting | downloading | processing | completed | error
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    downloaded_bytes: int = 0
    total_bytes: int = 0
    stage_text: str = "Queued..."
    title: str = ""
    platform: str = ""
    thumbnail: str = ""
    filename: str = ""
    file_path: str = ""
    file_size: int = 0
    mime_type: str = "application/octet-stream"
    error: str = ""
    created_at: float = field(default_factory=time.time)
    completed_at: float | None = None
    work_dir: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "mode": self.mode,
            "url": self.url,
            "status": self.status,
            "progress": round(self.progress, 1),
            "speed": self.speed,
            "eta": self.eta,
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "stage_text": self.stage_text,
            "title": self.title,
            "platform": self.platform,
            "thumbnail": self.thumbnail,
            "filename": self.filename,
            "file_size": self.file_size,
            "mime_type": self.mime_type,
            "error": self.error,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
        }


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "").strip()


def _format_bytes(num: float | int | None) -> str:
    if not num or num <= 0:
        return ""
    units = ["B", "KB", "MB", "GB"]
    val = float(num)
    for u in units:
        if val < 1024 or u == units[-1]:
            return f"{val:.1f} {u}"
        val /= 1024.0
    return f"{val:.1f} GB"


def _format_speed(bps: float | None) -> str:
    if not bps or bps <= 0:
        return ""
    return f"{_format_bytes(bps)}/s"


def _format_eta(seconds: float | int | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    s = int(seconds)
    mins, secs = divmod(s, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _format_duration(seconds: float | int | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    s = int(round(seconds))
    mins, secs = divmod(s, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def parse_timestamp(value: str | int | float | None) -> float | None:
    """Parse optional trim time like '90', '01:30', or '00:01:30' into seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError("Timestamp cannot be negative.")
        return float(value)
    raw = str(value).strip()
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) > 3:
        raise ValueError(f"Invalid timestamp format: '{raw}'. Use SS, MM:SS, or HH:MM:SS.")
    try:
        nums = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp format: '{raw}'. Use SS, MM:SS, or HH:MM:SS.") from exc
    if any(n < 0 for n in nums):
        raise ValueError("Timestamp cannot be negative.")
    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


def validate_media_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Please enter a valid video or audio URL.")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must start with http:// or https://")
    if not parsed.hostname:
        raise ValueError("URL is missing a domain/hostname.")
    return raw


def _resolve_env_cookiefile() -> str | None:
    """Resolve server-configured cookies from file path, base64 env var, or raw text env var."""
    env_cookies_file = os.environ.get("YTDLP_COOKIES_FILE", "").strip()
    if env_cookies_file and os.path.exists(env_cookies_file):
        return env_cookies_file

    raw_txt = ""
    b64_val = os.environ.get("YTDLP_COOKIES_B64", "").strip()
    if b64_val:
        try:
            raw_txt = base64.b64decode(b64_val).decode("utf-8", errors="replace").strip()
        except Exception:
            raw_txt = ""
    if not raw_txt:
        raw_txt = os.environ.get("YTDLP_COOKIES_TXT", "").strip()

    if raw_txt:
        target = os.path.join(tempfile.gettempdir(), "mediadrop_env_cookies.txt")
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(raw_txt + "\n")
        return target
    return None


def _find_js_runtimes() -> dict[str, dict[str, Any]]:
    """Locate available JS runtimes on PATH or bundled alongside frozen executable (e.g. deno.exe)."""
    search_dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        search_dirs.append(Path(sys.executable).resolve().parent)
        if hasattr(sys, "_MEIPASS"):
            search_dirs.append(Path(sys._MEIPASS))  # type: ignore[attr-defined]
    search_dirs.append(Path(__file__).resolve().parent.parent / "desktop" / "bin")

    runtimes: dict[str, dict[str, Any]] = {}
    ext = ".exe" if sys.platform.startswith("win") else ""
    for rt, exe in (("deno", "deno"), ("node", "node"), ("bun", "bun"), ("quickjs", "qjs")):
        bundled = next((str(d / f"{exe}{ext}") for d in search_dirs if (d / f"{exe}{ext}").is_file()), None)
        found = bundled or shutil.which(exe)
        if found:
            runtimes[rt] = {"path": found}
    return runtimes


def _base_ytdlp_opts(
    cookies_from_browser: str | None = None,
    cookiefile_path: str | None = None,
) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "nocolor": True,
        "socket_timeout": 25,
        "retries": 3,
        "fragment_retries": 3,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        },
    }

    # Per-request cookies take precedence over server-level env defaults
    if cookiefile_path and os.path.exists(cookiefile_path):
        opts["cookiefile"] = cookiefile_path
    elif cookies_from_browser:
        browser = cookies_from_browser.strip().lower()
        if browser not in ALLOWED_BROWSERS:
            raise ValueError(f"Unsupported browser for cookies: '{cookies_from_browser}'.")
        opts["cookiesfrombrowser"] = (browser,)
    else:
        resolved_env_file = _resolve_env_cookiefile()
        if resolved_env_file:
            opts["cookiefile"] = resolved_env_file
        else:
            env_cookies_browser = os.environ.get("YTDLP_COOKIES_FROM_BROWSER", "").strip().lower()
            if env_cookies_browser and env_cookies_browser in ALLOWED_BROWSERS:
                opts["cookiesfrombrowser"] = (env_cookies_browser,)

    # Auto-enable available JS runtime (bundled deno.exe, PATH deno/node/bun/qjs) for YouTube extraction
    js_runtimes = _find_js_runtimes()
    if js_runtimes:
        opts["js_runtimes"] = js_runtimes

    ffmpeg_path = find_ffmpeg()
    if ffmpeg_path:
        opts["ffmpeg_location"] = ffmpeg_path
    return opts


def _friendly_ytdlp_error(exc: Exception) -> str:
    msg = _strip_ansi(str(exc))
    low = msg.lower()
    if "not a bot" in low or "confirm you’re not a bot" in low or "confirm you're not a bot" in low:
        return (
            "YouTube requested account sign-in to verify this session. "
            "Select your signed-in browser (e.g. Brave, Firefox, Chrome) in the Cookies selector "
            "or load a cookies.txt file."
        )
    if (
        "sign in" in low
        or "login required" in low
        or "cookies" in low
        or "age-restricted" in low
        or "confirm your age" in low
    ):
        return (
            "This platform requires login/cookies to access this post (private, age-restricted, or login-walled). "
            "Select your signed-in browser in the Cookies selector or load a cookies.txt file."
        )
    if "private video" in low or "unavailable" in low:
        return "This video is private, removed, or unavailable."
    if "unsupported url" in low:
        return "This URL does not appear to contain a supported video/audio stream. Try the Image tab if it's a photo or webpage!"
    if "geo" in low or "country" in low:
        return "This media is geo-restricted in the server's region."
    if msg.startswith("ERROR:"):
        msg = msg[len("ERROR:"):].strip()
    return msg or "Download failed. Please verify the URL and try again."


def get_engine_info() -> dict[str, Any]:
    ffmpeg_path = find_ffmpeg()
    magick_path = shutil.which("magick")
    js_runtimes = _find_js_runtimes()
    js_runtime = next(iter(js_runtimes.keys()), None)
    ffmpeg_ver = ""
    if ffmpeg_path:
        import subprocess
        try:
            r = subprocess.run([ffmpeg_path, "-version"], capture_output=True, text=True, timeout=4)
            first_line = (r.stdout or "").splitlines()[0] if r.stdout else ""
            ffmpeg_ver = first_line.replace("ffmpeg version ", "").split(" ")[0]
        except Exception:
            ffmpeg_ver = "installed"
    return {
        "yt_dlp_version": yt_dlp.version.__version__,
        "ffmpeg_available": bool(ffmpeg_path),
        "ffmpeg_version": ffmpeg_ver,
        "imagemagick_available": bool(magick_path),
        "js_runtime": js_runtime,
        "cookies_configured": bool(
            os.environ.get("YTDLP_COOKIES_FILE")
            or os.environ.get("YTDLP_COOKIES_FROM_BROWSER")
            or os.environ.get("YTDLP_COOKIES_B64")
            or os.environ.get("YTDLP_COOKIES_TXT")
        ),
    }


def _write_temp_cookiefile(cookies_txt: str, directory: str) -> str:
    path = os.path.join(directory, "session_cookies.txt")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(cookies_txt)
    return path


def _inspect_url_sync(
    url: str,
    cookies_from_browser: str | None = None,
    cookies_txt: str | None = None,
) -> dict[str, Any]:
    temp_dir = tempfile.mkdtemp(prefix="mediadrop_insp_") if cookies_txt else None
    cookiefile_path = _write_temp_cookiefile(cookies_txt, temp_dir) if (cookies_txt and temp_dir) else None
    try:
        opts = _base_ytdlp_opts(
            cookies_from_browser=cookies_from_browser,
            cookiefile_path=cookiefile_path,
        )
        opts["skip_download"] = True
        return _run_inspect_with_opts(url, opts)
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)


def _run_inspect_with_opts(url: str, opts: dict[str, Any]) -> dict[str, Any]:

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if not info:
            raise ValueError("Could not extract media metadata from this URL.")

        # If yt-dlp returned a playlist/carousel wrapper, inspect the first playable entry
        if info.get("_type") == "playlist" and info.get("entries"):
            entries = [e for e in info["entries"] if isinstance(e, dict)]
            if entries:
                first = entries[0]
                if not first.get("formats") and first.get("url"):
                    info = ydl.extract_info(first["url"], download=False) or first
                else:
                    info = first

        formats = info.get("formats") or []

        # Estimate best audio size for combined video+audio estimate
        best_audio_size = 0
        best_audio_abr = 0
        for f in formats:
            if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none"):
                sz = f.get("filesize") or f.get("filesize_approx") or 0
                if sz > best_audio_size:
                    best_audio_size = sz
                abr = f.get("abr") or 0
                if abr > best_audio_abr:
                    best_audio_abr = abr

        # Group video resolutions cleanly
        by_height: dict[int, dict[str, Any]] = {}
        for f in formats:
            height = f.get("height")
            vcodec = f.get("vcodec")
            if not height or vcodec == "none":
                continue
            # Snap to standard buckets only if exact standard or keep actual height
            sz = f.get("filesize") or f.get("filesize_approx") or 0
            needs_audio = f.get("acodec") in (None, "none")
            est_size = (sz + best_audio_size) if (sz and needs_audio) else sz
            fps = f.get("fps")
            is_h264 = str(vcodec or "").lower().startswith(("avc", "h264"))
            existing = by_height.get(height)
            # Prefer entries with known filesize or H.264
            if existing is None or (is_h264 and not existing.get("is_h264")) or (est_size > existing.get("filesize", 0)):
                by_height[height] = {
                    "height": int(height),
                    "fps": int(round(fps)) if fps else None,
                    "filesize": int(est_size) if est_size else 0,
                    "filesize_label": _format_bytes(est_size),
                    "is_h264": is_h264,
                }

        standard_heights = [2160, 1440, 1080, 720, 480, 360, 240]
        video_qualities: list[dict[str, Any]] = [
            {
                "id": "best",
                "label": "Best Available",
                "badge": "AUTO",
                "filesize_label": "",
            }
        ]

        seen_bucket: set[int] = set()
        for h in sorted(by_height.keys(), reverse=True):
            # Map non-standard heights (like 1088 or 718) to nearest standard tier if close
            tier = h
            for std in standard_heights:
                if abs(h - std) <= 24:
                    tier = std
                    break
            if tier in seen_bucket or str(tier) not in ALLOWED_VIDEO_QUALITIES:
                continue
            seen_bucket.add(tier)
            item = by_height[h]
            badge = "4K" if tier >= 2160 else ("2K" if tier >= 1440 else ("HD" if tier >= 720 else "SD"))
            fps_tag = f" {item['fps']}fps" if item.get("fps") and item["fps"] >= 48 else ""
            video_qualities.append({
                "id": str(tier),
                "label": f"{tier}p{fps_tag}",
                "badge": badge,
                "filesize_label": item["filesize_label"],
            })

        # If the platform didn't advertise format heights, still offer standard options
        if len(video_qualities) == 1:
            for tier, badge in [(1080, "HD"), (720, "HD"), (480, "SD")]:
                video_qualities.append({
                    "id": str(tier),
                    "label": f"Up to {tier}p",
                    "badge": badge,
                    "filesize_label": "",
                })

        # Collect top thumbnail URLs
        thumb_urls: list[str] = []
        if info.get("thumbnail"):
            thumb_urls.append(info["thumbnail"])
        for t in sorted(
            [x for x in (info.get("thumbnails") or []) if isinstance(x, dict) and x.get("url")],
            key=lambda x: (x.get("width") or 0) * (x.get("height") or 0),
            reverse=True,
        ):
            if t["url"] not in thumb_urls:
                thumb_urls.append(t["url"])
            if len(thumb_urls) >= 5:
                break

        duration = info.get("duration")
        return {
            "url": info.get("webpage_url") or url,
            "title": info.get("title") or "Untitled Media",
            "uploader": info.get("uploader") or info.get("channel") or info.get("creator") or "",
            "platform": info.get("extractor_key") or info.get("extractor") or "Web",
            "duration": duration,
            "duration_string": info.get("duration_string") or _format_duration(duration),
            "thumbnail": thumb_urls[0] if thumb_urls else "",
            "thumbnails": thumb_urls,
            "view_count": info.get("view_count"),
            "upload_date": info.get("upload_date") or "",
            "is_live": bool(info.get("is_live")),
            "source_audio_kbps": int(round(best_audio_abr)) if best_audio_abr else None,
            "video_qualities": video_qualities,
            "audio_bitrates": [
                {"id": "320", "label": "320 kbps", "badge": "STUDIO"},
                {"id": "256", "label": "256 kbps", "badge": "HIGH"},
                {"id": "192", "label": "192 kbps", "badge": "RECOMMENDED"},
                {"id": "128", "label": "128 kbps", "badge": "STANDARD"},
                {"id": "96", "label": "96 kbps", "badge": "COMPACT"},
            ],
        }


class MediaService:
    """Manages yt-dlp inspection, async download jobs, progress, and temp cleanup."""

    def __init__(self) -> None:
        self.root_dir = tempfile.mkdtemp(prefix="mediadrop_jobs_")
        self.jobs: dict[str, DownloadJob] = {}
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_JOBS)
        self._reaper_task: asyncio.Task[None] | None = None

    def start_reaper(self) -> None:
        if self._reaper_task is None or self._reaper_task.done():
            self._reaper_task = asyncio.create_task(self._reaper_loop())

    async def shutdown(self) -> None:
        if self._reaper_task and not self._reaper_task.done():
            self._reaper_task.cancel()
            try:
                await self._reaper_task
            except asyncio.CancelledError:
                pass
        shutil.rmtree(self.root_dir, ignore_errors=True)

    async def _reaper_loop(self) -> None:
        while True:
            await asyncio.sleep(120)
            self.cleanup_expired_jobs()

    def cleanup_expired_jobs(self, max_age: int = JOB_TTL_SECONDS) -> int:
        now = time.time()
        removed = 0
        for jid in list(self.jobs.keys()):
            job = self.jobs[jid]
            ref_time = job.completed_at or job.created_at
            if job.status in ("completed", "error") and (now - ref_time) > max_age:
                self._delete_job_files(job)
                self.jobs.pop(jid, None)
                removed += 1
        return removed

    def _delete_job_files(self, job: DownloadJob) -> None:
        if job.work_dir and os.path.exists(job.work_dir):
            shutil.rmtree(job.work_dir, ignore_errors=True)

    def get_job(self, job_id: str) -> DownloadJob | None:
        return self.jobs.get(job_id)

    async def inspect(
        self,
        url: str,
        cookies_from_browser: str | None = None,
        cookies_txt: str | None = None,
    ) -> dict[str, Any]:
        validated = validate_media_url(url)
        try:
            return await asyncio.to_thread(_inspect_url_sync, validated, cookies_from_browser, cookies_txt)
        except DownloadError as exc:
            raise ValueError(_friendly_ytdlp_error(exc)) from exc
        except Exception as exc:
            raise ValueError(_friendly_ytdlp_error(exc)) from exc

    def create_video_job(
        self,
        url: str,
        quality: str = "best",
        compat_h264: bool = True,
        start_time: str | None = None,
        end_time: str | None = None,
        cookies_from_browser: str | None = None,
        cookies_txt: str | None = None,
    ) -> DownloadJob:
        validated = validate_media_url(url)
        q = str(quality or "best").strip().lower()
        if q not in ALLOWED_VIDEO_QUALITIES:
            q = "best"

        start_sec = parse_timestamp(start_time)
        end_sec = parse_timestamp(end_time)
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            raise ValueError("Clip end time must be greater than start time.")

        job = self._init_job("video", validated, "video/mp4")
        asyncio.create_task(
            self._run_job(
                job,
                self._download_video_sync,
                job,
                q,
                bool(compat_h264),
                start_sec,
                end_sec,
                cookies_from_browser,
                cookies_txt,
            )
        )
        return job

    def create_audio_job(
        self,
        url: str,
        bitrate: str = "192",
        embed_thumbnail: bool = True,
        embed_metadata: bool = True,
        start_time: str | None = None,
        end_time: str | None = None,
        cookies_from_browser: str | None = None,
        cookies_txt: str | None = None,
    ) -> DownloadJob:
        validated = validate_media_url(url)
        br = str(bitrate or "192").strip()
        if br not in ALLOWED_MP3_BITRATES:
            br = "192"

        start_sec = parse_timestamp(start_time)
        end_sec = parse_timestamp(end_time)
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            raise ValueError("Clip end time must be greater than start time.")

        job = self._init_job("audio", validated, "audio/mpeg")
        asyncio.create_task(
            self._run_job(
                job,
                self._download_audio_sync,
                job,
                br,
                bool(embed_thumbnail),
                bool(embed_metadata),
                start_sec,
                end_sec,
                cookies_from_browser,
                cookies_txt,
            )
        )
        return job

    def _init_job(self, mode: str, url: str, mime_type: str) -> DownloadJob:
        job_id = uuid.uuid4().hex[:16]
        work_dir = os.path.join(self.root_dir, job_id)
        os.makedirs(work_dir, exist_ok=True)
        job = DownloadJob(
            job_id=job_id,
            mode=mode,
            url=url,
            mime_type=mime_type,
            work_dir=work_dir,
        )
        self.jobs[job_id] = job
        return job

    async def _run_job(self, job: DownloadJob, fn: Any, *args: Any) -> None:
        async with self._semaphore:
            try:
                job.status = "inspecting"
                job.stage_text = "Connecting to media source..."
                await asyncio.to_thread(fn, *args)
                job.status = "completed"
                job.progress = 100.0
                job.stage_text = "Ready to download!"
                job.completed_at = time.time()
            except Exception as exc:
                job.status = "error"
                job.error = _friendly_ytdlp_error(exc)
                job.stage_text = "Failed"
                job.completed_at = time.time()
                self._delete_job_files(job)

    def _attach_hooks(
        self,
        opts: dict[str, Any],
        job: DownloadJob,
        ext_label: str,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        def _emit() -> None:
            if on_progress:
                try:
                    on_progress(job.progress, job.stage_text, job.speed, job.eta)
                except Exception:
                    pass

        def progress_hook(d: dict[str, Any]) -> None:
            status = d.get("status")
            if status == "downloading":
                job.status = "downloading"
                dl = d.get("downloaded_bytes") or 0
                tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                job.downloaded_bytes = int(dl)
                job.total_bytes = int(tot)
                job.speed = _format_speed(d.get("speed"))
                job.eta = _format_eta(d.get("eta"))
                if tot > 0:
                    # Cap raw download progress at 90% to leave room for FFmpeg merge/convert
                    pct = min(90.0, (dl / tot) * 90.0)
                    job.progress = max(job.progress, pct)
                else:
                    pct_str = _strip_ansi(d.get("_percent_str", "")).replace("%", "").strip()
                    try:
                        job.progress = max(job.progress, min(90.0, float(pct_str) * 0.9))
                    except ValueError:
                        pass
                job.stage_text = f"Downloading stream ({_format_bytes(dl)}" + (
                    f" / {_format_bytes(tot)})" if tot else ")"
                )
                _emit()
            elif status == "finished":
                job.status = "processing"
                job.progress = max(job.progress, 92.0)
                job.speed = ""
                job.eta = ""
                job.stage_text = f"Processing & converting to {ext_label} with FFmpeg..."
                _emit()

        def postprocessor_hook(d: dict[str, Any]) -> None:
            pp_status = d.get("status")
            pp_name = d.get("postprocessor") or "FFmpeg"
            if pp_status == "started":
                job.status = "processing"
                job.progress = max(job.progress, 94.0)
                job.stage_text = f"Finalizing {ext_label} ({pp_name})..."
                _emit()
            elif pp_status == "finished":
                job.progress = max(job.progress, 98.0)
                _emit()

        opts["progress_hooks"] = [progress_hook]
        opts["postprocessor_hooks"] = [postprocessor_hook]

    def _apply_trim_range(self, opts: dict[str, Any], start_sec: float | None, end_sec: float | None) -> None:
        if start_sec is not None or end_sec is not None:
            s = start_sec if start_sec is not None else 0.0
            e = end_sec if end_sec is not None else float("inf")
            opts["download_ranges"] = download_range_func(None, [(s, e)])
            opts["force_keyframes_at_cuts"] = True

    def _locate_output_file(self, info: dict[str, Any], work_dir: str, preferred_ext: str) -> str:
        # 1. Check yt-dlp requested_downloads metadata
        req = info.get("requested_downloads") or []
        for entry in req:
            fp = entry.get("filepath")
            if fp and os.path.isfile(fp) and fp.lower().endswith(f".{preferred_ext}"):
                return fp

        # 2. Scan work_dir for matching extension
        candidates: list[str] = []
        for fname in os.listdir(work_dir):
            full = os.path.join(work_dir, fname)
            if not os.path.isfile(full):
                continue
            low = fname.lower()
            if low.endswith((".part", ".ytdl", ".temp", ".webp", ".jpg", ".jpeg", ".png", ".json", ".txt")):
                continue
            if low.endswith(f".{preferred_ext}"):
                candidates.append(full)
        if candidates:
            candidates.sort(key=lambda p: os.path.getsize(p), reverse=True)
            return candidates[0]

        # 3. Fallback to any non-temp media file produced
        fallback: list[str] = []
        for fname in os.listdir(work_dir):
            full = os.path.join(work_dir, fname)
            if os.path.isfile(full) and not fname.lower().endswith((".part", ".ytdl", ".webp", ".jpg", ".png", ".txt")):
                fallback.append(full)
        if fallback:
            fallback.sort(key=lambda p: os.path.getsize(p), reverse=True)
            return fallback[0]

        raise RuntimeError(f"Download completed but no .{preferred_ext} output file was found.")

    def _download_video_sync(
        self,
        job: DownloadJob,
        quality: str,
        compat_h264: bool,
        start_sec: float | None,
        end_sec: float | None,
        cookies_from_browser: str | None = None,
        cookies_txt: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        cookiefile_path = _write_temp_cookiefile(cookies_txt, job.work_dir) if cookies_txt else None
        opts = _base_ytdlp_opts(
            cookies_from_browser=cookies_from_browser,
            cookiefile_path=cookiefile_path,
        )
        opts["outtmpl"] = os.path.join(job.work_dir, "media.%(ext)s")
        opts["merge_output_format"] = "mp4"

        if quality == "best":
            if compat_h264:
                fmt = (
                    "bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[acodec^=mp4a]/"
                    "bestvideo[vcodec^=avc][ext=mp4]+bestaudio[ext=m4a]/"
                    "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                    "bestvideo+bestaudio/best[ext=mp4]/best"
                )
            else:
                fmt = "bestvideo+bestaudio/best"
        else:
            h = int(quality)
            if compat_h264:
                fmt = (
                    f"bestvideo[height<={h}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                    f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/"
                    f"bestvideo[height<={h}]+bestaudio/"
                    f"best[height<={h}][ext=mp4]/best[height<={h}]/best"
                )
            else:
                fmt = f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best"

        opts["format"] = fmt
        opts["postprocessors"] = [
            {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"},
            {"key": "FFmpegMetadata", "add_metadata": True},
        ]
        self._apply_trim_range(opts, start_sec, end_sec)
        self._attach_hooks(opts, job, "MP4", on_progress=on_progress)

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(job.url, download=True)
            if not info:
                raise RuntimeError("Could not download video from this URL.")
            if info.get("_type") == "playlist" and info.get("entries"):
                entries = [e for e in info["entries"] if isinstance(e, dict)]
                if entries:
                    info = entries[0]

            job.title = info.get("title") or "video"
            job.platform = info.get("extractor_key") or "Web"
            job.thumbnail = info.get("thumbnail") or ""

            out_path = self._locate_output_file(info, job.work_dir, "mp4")
            job.file_path = out_path
            job.file_size = os.path.getsize(out_path)
            stem = sanitize_filename(job.title, fallback="video")
            ext = os.path.splitext(out_path)[1].lstrip(".").lower() or "mp4"
            job.filename = f"{stem}.{ext}"
            job.mime_type = "video/mp4" if ext == "mp4" else "application/octet-stream"
        if cookiefile_path and os.path.exists(cookiefile_path):
            os.remove(cookiefile_path)

    def _download_audio_sync(
        self,
        job: DownloadJob,
        bitrate: str,
        embed_thumbnail: bool,
        embed_metadata: bool,
        start_sec: float | None,
        end_sec: float | None,
        cookies_from_browser: str | None = None,
        cookies_txt: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        cookiefile_path = _write_temp_cookiefile(cookies_txt, job.work_dir) if cookies_txt else None
        opts = _base_ytdlp_opts(
            cookies_from_browser=cookies_from_browser,
            cookiefile_path=cookiefile_path,
        )
        opts["outtmpl"] = os.path.join(job.work_dir, "audio.%(ext)s")
        opts["format"] = "bestaudio/best"

        postprocessors: list[dict[str, Any]] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": bitrate,
            }
        ]
        if embed_metadata:
            postprocessors.append({"key": "FFmpegMetadata", "add_metadata": True})
        if embed_thumbnail:
            opts["writethumbnail"] = True
            postprocessors.append({"key": "EmbedThumbnail"})

        opts["postprocessors"] = postprocessors
        self._apply_trim_range(opts, start_sec, end_sec)
        self._attach_hooks(opts, job, "MP3", on_progress=on_progress)

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(job.url, download=True)
            if not info:
                raise RuntimeError("Could not extract audio from this URL.")
            if info.get("_type") == "playlist" and info.get("entries"):
                entries = [e for e in info["entries"] if isinstance(e, dict)]
                if entries:
                    info = entries[0]

            job.title = info.get("title") or "audio"
            job.platform = info.get("extractor_key") or "Web"
            job.thumbnail = info.get("thumbnail") or ""

            out_path = self._locate_output_file(info, job.work_dir, "mp3")
            job.file_path = out_path
            job.file_size = os.path.getsize(out_path)
            stem = sanitize_filename(job.title, fallback="audio")
            job.filename = f"{stem}.mp3"
            job.mime_type = "audio/mpeg"
        if cookiefile_path and os.path.exists(cookiefile_path):
            os.remove(cookiefile_path)

    # ------------------------------------------------------------------
    # Direct Synchronous Methods for Native Desktop GUI Worker Threads
    # ------------------------------------------------------------------
    def inspect_sync(
        self,
        url: str,
        cookies_from_browser: str | None = None,
        cookies_txt: str | None = None,
    ) -> dict[str, Any]:
        validated = validate_media_url(url)
        try:
            return _inspect_url_sync(validated, cookies_from_browser, cookies_txt)
        except DownloadError as exc:
            raise ValueError(_friendly_ytdlp_error(exc)) from exc
        except Exception as exc:
            raise ValueError(_friendly_ytdlp_error(exc)) from exc

    def download_video_direct(
        self,
        url: str,
        dest_dir: str,
        quality: str = "best",
        compat_h264: bool = True,
        start_time: str | None = None,
        end_time: str | None = None,
        cookies_from_browser: str | None = None,
        cookies_txt: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        validated = validate_media_url(url)
        q = str(quality or "best").strip().lower()
        if q not in ALLOWED_VIDEO_QUALITIES:
            q = "best"
        start_sec = parse_timestamp(start_time)
        end_sec = parse_timestamp(end_time)
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            raise ValueError("Clip end time must be greater than start time.")

        work_dir = tempfile.mkdtemp(prefix="mediadrop_dl_")
        job = DownloadJob(job_id=uuid.uuid4().hex[:16], mode="video", url=validated, mime_type="video/mp4", work_dir=work_dir)
        try:
            if on_progress:
                on_progress(2.0, "Connecting to platform...", "", "")
            self._download_video_sync(
                job,
                q,
                bool(compat_h264),
                start_sec,
                end_sec,
                cookies_from_browser,
                cookies_txt,
                on_progress=on_progress,
            )
            saved = save_file_to_downloads(job.file_path, job.filename, dest_folder=dest_dir)
            if on_progress:
                on_progress(100.0, f"Saved: {saved['filename']}", "", "")
            return {**saved, "title": job.title, "platform": job.platform}
        except DownloadError as exc:
            raise ValueError(_friendly_ytdlp_error(exc)) from exc
        except Exception as exc:
            raise ValueError(_friendly_ytdlp_error(exc)) from exc
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def download_audio_direct(
        self,
        url: str,
        dest_dir: str,
        bitrate: str = "192",
        embed_thumbnail: bool = True,
        embed_metadata: bool = True,
        start_time: str | None = None,
        end_time: str | None = None,
        cookies_from_browser: str | None = None,
        cookies_txt: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        validated = validate_media_url(url)
        br = str(bitrate or "192").strip()
        if br not in ALLOWED_MP3_BITRATES:
            br = "192"
        start_sec = parse_timestamp(start_time)
        end_sec = parse_timestamp(end_time)
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            raise ValueError("Clip end time must be greater than start time.")

        work_dir = tempfile.mkdtemp(prefix="mediadrop_dl_")
        job = DownloadJob(job_id=uuid.uuid4().hex[:16], mode="audio", url=validated, mime_type="audio/mpeg", work_dir=work_dir)
        try:
            if on_progress:
                on_progress(2.0, "Connecting to platform...", "", "")
            self._download_audio_sync(
                job,
                br,
                bool(embed_thumbnail),
                bool(embed_metadata),
                start_sec,
                end_sec,
                cookies_from_browser,
                cookies_txt,
                on_progress=on_progress,
            )
            saved = save_file_to_downloads(job.file_path, job.filename, dest_folder=dest_dir)
            if on_progress:
                on_progress(100.0, f"Saved: {saved['filename']}", "", "")
            return {**saved, "title": job.title, "platform": job.platform}
        except DownloadError as exc:
            raise ValueError(_friendly_ytdlp_error(exc)) from exc
        except Exception as exc:
            raise ValueError(_friendly_ytdlp_error(exc)) from exc
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

