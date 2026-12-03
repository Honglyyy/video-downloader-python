"""Universal Image Downloader & Any-Format Converter service.

Supports:
- Downloading direct image URLs (with SSRF protection and size limits)
- Extracting candidate images from any web page or social media URL
  (OpenGraph, Twitter cards, JSON-LD, <img>/<picture> srcset, and yt-dlp thumbnails)
- Converting images from almost any input format (PNG, JPEG, WebP, GIF, BMP, TIFF,
  ICO, SVG, AVIF, JXL, TGA, QOI, PSD, etc.) into 17+ target formats via Pillow,
  FFmpeg (AVIF), and ImageMagick (JXL/SVG decode).
- Batch conversion into a ZIP archive.
"""

from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import urllib.parse
import warnings
import zipfile
from dataclasses import dataclass, asdict
from html.parser import HTMLParser
from typing import Any

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = int(os.environ.get("MAX_IMAGE_BYTES", str(50 * 1024 * 1024)))  # 50 MB
MAX_HTML_BYTES = 4 * 1024 * 1024  # 4 MB
HTTP_TIMEOUT = 20.0
MAX_REDIRECTS = 6

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class FormatSpec:
    id: str
    label: str
    ext: str
    mime: str
    category: str
    lossy: bool
    supports_alpha: bool
    engine: str
    description: str


# Ordered catalog of target formats
ALL_FORMATS: list[FormatSpec] = [
    # Popular
    FormatSpec("png", "PNG", "png", "image/png", "Popular", False, True, "pillow", "Lossless with full transparency"),
    FormatSpec("jpg", "JPG / JPEG", "jpg", "image/jpeg", "Popular", True, False, "pillow", "Universal compressed photo format"),
    FormatSpec("webp", "WebP", "webp", "image/webp", "Popular", True, True, "pillow", "Modern web format with smaller file sizes"),
    FormatSpec("avif", "AVIF", "avif", "image/avif", "Modern Web", True, False, "ffmpeg", "Next-gen AV1 image compression"),
    FormatSpec("gif", "GIF", "gif", "image/gif", "Popular", False, True, "pillow", "Classic web & animation format"),
    # Modern / Next-Gen
    FormatSpec("jxl", "JPEG XL (JXL)", "jxl", "image/jxl", "Modern Web", True, True, "magick", "Ultra-efficient next-gen photography format"),
    FormatSpec("jp2", "JPEG 2000", "jp2", "image/jp2", "Modern Web", True, True, "pillow", "Wavelet compression for archival & medical"),
    FormatSpec("qoi", "QOI", "qoi", "image/qoi", "Modern Web", False, True, "pillow", "Quite OK fast lossless image format"),
    # Print, Desktop & Lossless
    FormatSpec("tiff", "TIFF", "tiff", "image/tiff", "Print & Design", False, True, "pillow", "Lossless print & publishing standard"),
    FormatSpec("bmp", "BMP", "bmp", "image/bmp", "Print & Design", False, False, "pillow", "Uncompressed Windows bitmap"),
    FormatSpec("tga", "TGA (Targa)", "tga", "image/x-tga", "Print & Design", False, True, "pillow", "Raster format for graphics & game engines"),
    FormatSpec("ppm", "PPM", "ppm", "image/x-portable-pixmap", "Print & Design", False, False, "pillow", "Portable Pixmap raw raster"),
    FormatSpec("dds", "DDS", "dds", "image/vnd-ms.dds", "Print & Design", False, True, "pillow", "DirectDraw Surface texture format"),
    FormatSpec("eps", "EPS", "eps", "application/postscript", "Print & Design", False, False, "pillow", "Encapsulated PostScript for print"),
    # Icons & Documents
    FormatSpec("ico", "ICO (Favicon)", "ico", "image/x-icon", "Icons & Docs", False, True, "pillow", "Windows & browser favicon (up to 256×256)"),
    FormatSpec("icns", "ICNS (macOS)", "icns", "image/icns", "Icons & Docs", False, True, "pillow", "Apple macOS application icon"),
    FormatSpec("pdf", "PDF", "pdf", "application/pdf", "Icons & Docs", False, False, "pillow", "Portable Document Format page"),
    FormatSpec("svg", "SVG", "svg", "image/svg+xml", "Icons & Docs", False, True, "svg", "Scalable Vector Graphics container"),
]

FORMAT_BY_ID: dict[str, FormatSpec] = {f.id: f for f in ALL_FORMATS}
FORMAT_ALIASES: dict[str, str] = {
    "jpeg": "jpg",
    "tif": "tiff",
    "jpe": "jpg",
    "icon": "ico",
}

PILLOW_FORMAT_NAMES: dict[str, str] = {
    "png": "PNG",
    "jpg": "JPEG",
    "webp": "WEBP",
    "gif": "GIF",
    "bmp": "BMP",
    "tiff": "TIFF",
    "ico": "ICO",
    "icns": "ICNS",
    "pdf": "PDF",
    "tga": "TGA",
    "qoi": "QOI",
    "jp2": "JPEG2000",
    "ppm": "PPM",
    "eps": "EPS",
    "dds": "DDS",
}


def find_ffmpeg() -> str | None:
    """Locate ffmpeg on PATH, falling back to bundled imageio-ffmpeg (for Vercel Serverless)."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return None


def _has_ffmpeg_avif() -> bool:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return False
    try:
        res = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return "libaom-av1" in res.stdout or "libsvtav1" in res.stdout
    except Exception:
        return False


def _has_magick_jxl() -> bool:
    magick = shutil.which("magick")
    if not magick:
        return False
    try:
        res = subprocess.run(
            [magick, "-list", "format"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return bool(re.search(r"^\s*JXL\*?\s+JXL\s+rw", res.stdout, re.MULTILINE))
    except Exception:
        return False


_AVAILABLE_CACHE: list[FormatSpec] | None = None


def get_supported_formats() -> list[dict[str, Any]]:
    """Return all image output formats supported on this host."""
    global _AVAILABLE_CACHE
    if _AVAILABLE_CACHE is None:
        Image.init()
        pillow_save = set(Image.SAVE.keys())
        has_avif = _has_ffmpeg_avif()
        has_jxl = _has_magick_jxl()
        supported: list[FormatSpec] = []
        for spec in ALL_FORMATS:
            if spec.engine == "pillow":
                if PILLOW_FORMAT_NAMES.get(spec.id) in pillow_save:
                    supported.append(spec)
            elif spec.engine == "ffmpeg" and spec.id == "avif":
                if has_avif:
                    supported.append(spec)
            elif spec.engine == "magick" and spec.id == "jxl":
                if has_jxl:
                    supported.append(spec)
            elif spec.engine == "svg":
                supported.append(spec)
        _AVAILABLE_CACHE = supported
    return [asdict(s) for s in _AVAILABLE_CACHE]


def normalize_format(fmt: str) -> FormatSpec:
    key = (fmt or "").strip().lower().lstrip(".")
    key = FORMAT_ALIASES.get(key, key)
    if key not in FORMAT_BY_ID:
        raise ValueError(f"Unsupported image format: '{fmt}'")
    supported_ids = {f["id"] for f in get_supported_formats()}
    if key not in supported_ids:
        raise ValueError(f"Format '{key}' is not enabled on this server.")
    return FORMAT_BY_ID[key]


def sanitize_filename(name: str, fallback: str = "image") -> str:
    """Strip path traversal, invalid characters, and cap filename length."""
    base = os.path.basename(name or "").strip()
    # Remove extension if present
    base = re.sub(r"\.[a-zA-Z0-9]{1,6}$", "", base)
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base)
    base = re.sub(r"\s+", " ", base).strip(" ._")
    if not base:
        base = fallback
    return base[:100]


def validate_public_url(url: str) -> str:
    """Validate URL scheme and block private/loopback/link-local targets (SSRF guard)."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Please provide a valid URL.")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// URLs are allowed.")
    if not parsed.hostname:
        raise ValueError("URL is missing a hostname.")

    allow_private = os.environ.get("ALLOW_PRIVATE_URLS", "0") == "1"
    if not allow_private:
        host = parsed.hostname.lower()
        if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
            raise ValueError("Access to local/private network addresses is blocked.")
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"Could not resolve host '{host}': {exc}") from exc

        for info in infos:
            ip_str = info[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                raise ValueError("Access to private or internal IP addresses is blocked.")
    return raw


async def fetch_url_bytes(
    url: str,
    max_bytes: int = MAX_IMAGE_BYTES,
    referer: str | None = None,
) -> tuple[bytes, str, str]:
    """Fetch a URL safely (validating each redirect hop) and return (bytes, content_type, final_url)."""
    current_url = validate_public_url(url)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            async with client.stream("GET", current_url, headers=headers) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise ValueError("Redirect response missing Location header.")
                    next_url = urllib.parse.urljoin(current_url, location)
                    current_url = validate_public_url(next_url)
                    continue

                if resp.status_code >= 400:
                    raise ValueError(f"Remote server returned HTTP {resp.status_code}.")

                content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                cl_header = resp.headers.get("content-length")
                if cl_header and cl_header.isdigit() and int(cl_header) > max_bytes:
                    raise ValueError(f"Remote file exceeds the {max_bytes // (1024 * 1024)} MB size limit.")

                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Remote file exceeds the {max_bytes // (1024 * 1024)} MB size limit.")
                    chunks.append(chunk)
                return b"".join(chunks), content_type, current_url

    raise ValueError("Too many redirects while fetching URL.")


def _parse_hex_color(color_str: str | None) -> tuple[int, int, int]:
    raw = (color_str or "#ffffff").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    if len(raw) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", raw):
        return (255, 255, 255)
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def _is_svg_bytes(data: bytes) -> bool:
    head = data[:2048].lstrip()
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:].lstrip()
    lower = head.lower()
    return b"<svg" in lower and (lower.startswith(b"<?xml") or lower.startswith(b"<svg") or lower.startswith(b"<!doctype svg"))


def _decode_with_external_tools(data: bytes) -> Image.Image:
    """Fallback image decoder using ImageMagick or FFmpeg for SVG, AVIF, JXL, HEIC, PSD, etc."""
    # Try ImageMagick first (handles SVG via RSVG, JXL, PSD, HEIC, etc.)
    magick = shutil.which("magick")
    if magick:
        with tempfile.TemporaryDirectory(prefix="mediadrop_dec_") as td:
            in_ext = ".svg" if _is_svg_bytes(data) else ".img"
            in_path = os.path.join(td, f"input{in_ext}")
            out_path = os.path.join(td, "decoded.png")
            with open(in_path, "wb") as f:
                f.write(data)
            cmd = [magick]
            if in_ext == ".svg":
                cmd.extend(["-background", "none", "-density", "192"])
            cmd.extend([f"{in_path}[0]", out_path])
            res = subprocess.run(cmd, capture_output=True, timeout=25)
            if res.returncode == 0 and os.path.exists(out_path):
                img = Image.open(out_path)
                img.load()
                return img

    # Try FFmpeg second (handles AVIF, animated WebP, video stills, etc.)
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        with tempfile.TemporaryDirectory(prefix="mediadrop_ffdec_") as td:
            in_path = os.path.join(td, "input.bin")
            out_path = os.path.join(td, "decoded.png")
            with open(in_path, "wb") as f:
                f.write(data)
            res = subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", in_path, "-frames:v", "1", out_path],
                capture_output=True,
                timeout=25,
            )
            if res.returncode == 0 and os.path.exists(out_path):
                img = Image.open(out_path)
                img.load()
                return img

    raise ValueError("Unable to decode this image file. The source format may be unsupported or corrupted.")


def open_any_image(data: bytes) -> tuple[Image.Image, str]:
    """Open almost any image bytes using Pillow with ImageMagick/FFmpeg fallback."""
    if not data:
        raise ValueError("Image data is empty.")

    if _is_svg_bytes(data):
        img = _decode_with_external_tools(data)
        return img, "SVG"

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            img = Image.open(io.BytesIO(data))
            orig_fmt = (img.format or "UNKNOWN").upper()
            img.load()
        return img, orig_fmt
    except (UnidentifiedImageError, OSError):
        img = _decode_with_external_tools(data)
        return img, "EXTERNAL"


def _flatten_alpha(img: Image.Image, bg_rgb: tuple[int, int, int]) -> Image.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, bg_rgb)
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _resize_image(
    img: Image.Image,
    width: int | None,
    height: int | None,
    keep_aspect: bool = True,
) -> Image.Image:
    if not width and not height:
        return img
    orig_w, orig_h = img.size
    if orig_w <= 0 or orig_h <= 0:
        return img

    w = max(1, min(int(width), 16000)) if width else None
    h = max(1, min(int(height), 16000)) if height else None

    if keep_aspect:
        if w and h:
            ratio = min(w / orig_w, h / orig_h)
            target_w = max(1, round(orig_w * ratio))
            target_h = max(1, round(orig_h * ratio))
        elif w:
            ratio = w / orig_w
            target_w = w
            target_h = max(1, round(orig_h * ratio))
        else:
            assert h is not None
            ratio = h / orig_h
            target_w = max(1, round(orig_w * ratio))
            target_h = h
    else:
        target_w = w or orig_w
        target_h = h or orig_h

    if (target_w, target_h) == (orig_w, orig_h):
        return img
    return img.resize((target_w, target_h), Image.Resampling.LANCZOS)


def convert_image_bytes(
    data: bytes,
    target_format: str,
    quality: int = 92,
    width: int | None = None,
    height: int | None = None,
    keep_aspect: bool = True,
    bg_color: str = "#ffffff",
    strip_metadata: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Convert raw image bytes into any supported target format.

    Returns (output_bytes, info_dict).
    """
    spec = normalize_format(target_format)
    q = max(1, min(int(quality), 100))
    bg_rgb = _parse_hex_color(bg_color)

    # Fast pass-through if source is SVG and target is SVG with no resize
    if spec.id == "svg" and _is_svg_bytes(data) and not width and not height:
        return data, {
            "source_format": "SVG",
            "target_format": "svg",
            "mime_type": spec.mime,
            "ext": spec.ext,
            "width": None,
            "height": None,
            "size_bytes": len(data),
        }

    img, source_fmt = open_any_image(data)

    # Preserve EXIF if requested before transpose
    exif_bytes = img.info.get("exif") if not strip_metadata else None

    # Apply EXIF orientation for single-frame images
    is_animated = getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1
    if not is_animated:
        img = ImageOps.exif_transpose(img)

    # Animated GIF/WebP preservation when converting between animated-capable formats
    if is_animated and spec.id in ("gif", "webp"):
        frames: list[Image.Image] = []
        durations: list[int] = []
        for idx in range(getattr(img, "n_frames", 1)):
            img.seek(idx)
            frame = img.convert("RGBA")
            frame = _resize_image(frame, width, height, keep_aspect)
            frames.append(frame)
            durations.append(int(img.info.get("duration", 100)))
        buf = io.BytesIO()
        if spec.id == "gif":
            frames[0].save(
                buf,
                format="GIF",
                save_all=True,
                append_images=frames[1:],
                duration=durations,
                loop=img.info.get("loop", 0),
                optimize=True,
            )
        else:
            frames[0].save(
                buf,
                format="WEBP",
                save_all=True,
                append_images=frames[1:],
                duration=durations,
                loop=img.info.get("loop", 0),
                quality=q,
                lossless=(q == 100),
            )
        out_bytes = buf.getvalue()
        return out_bytes, {
            "source_format": source_fmt,
            "target_format": spec.id,
            "mime_type": spec.mime,
            "ext": spec.ext,
            "width": frames[0].width,
            "height": frames[0].height,
            "size_bytes": len(out_bytes),
            "animated": True,
        }

    # Standard single-frame conversion
    img = _resize_image(img, width, height, keep_aspect)
    out_w, out_h = img.size

    if spec.id == "svg":
        # Embed lossless PNG inside standards-compliant responsive SVG
        png_buf = io.BytesIO()
        (img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")).save(png_buf, format="PNG", optimize=True)
        b64 = base64.b64encode(png_buf.getvalue()).decode("ascii")
        svg_text = (
            f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {out_w} {out_h}" '
            f'width="{out_w}" height="{out_h}">\n'
            f'  <image href="data:image/png;base64,{b64}" width="{out_w}" height="{out_h}"/>\n'
            f"</svg>\n"
        )
        out_bytes = svg_text.encode("utf-8")

    elif spec.id == "avif":
        out_bytes = _encode_avif_ffmpeg(img, q, bg_rgb)

    elif spec.id == "jxl":
        out_bytes = _encode_jxl_magick(img, q)

    else:
        out_bytes = _encode_pillow(img, spec, q, bg_rgb, exif_bytes)

    return out_bytes, {
        "source_format": source_fmt,
        "target_format": spec.id,
        "mime_type": spec.mime,
        "ext": spec.ext,
        "width": out_w,
        "height": out_h,
        "size_bytes": len(out_bytes),
        "animated": False,
    }


def _encode_pillow(
    img: Image.Image,
    spec: FormatSpec,
    quality: int,
    bg_rgb: tuple[int, int, int],
    exif_bytes: bytes | None,
) -> bytes:
    pil_fmt = PILLOW_FORMAT_NAMES[spec.id]
    buf = io.BytesIO()
    save_kwargs: dict[str, Any] = {}

    if spec.id in ("jpg", "bmp", "pdf", "ppm", "eps"):
        out_img = _flatten_alpha(img, bg_rgb)
    elif spec.id == "ico":
        out_img = img.convert("RGBA")
        # ICO max dimension is 256x256
        if out_img.width > 256 or out_img.height > 256:
            out_img.thumbnail((256, 256), Image.Resampling.LANCZOS)
        max_dim = max(out_img.width, out_img.height)
        sizes = [(s, s) for s in (16, 32, 48, 64, 128, 256) if s <= max_dim]
        if not sizes:
            sizes = [(out_img.width, out_img.height)]
        save_kwargs["sizes"] = sizes
    elif spec.id == "icns":
        out_img = img.convert("RGBA")
        if out_img.width > 512 or out_img.height > 512:
            out_img.thumbnail((512, 512), Image.Resampling.LANCZOS)
    elif spec.id == "dds":
        out_img = img.convert("RGBA")
    elif spec.id == "gif":
        out_img = img.convert("RGBA")
    elif spec.id == "qoi":
        out_img = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
    elif spec.id == "jp2":
        out_img = img.convert("RGBA") if img.mode in ("RGBA", "LA") else img.convert("RGB")
    else:
        out_img = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")

    if spec.id == "jpg":
        save_kwargs.update({"quality": quality, "optimize": True, "progressive": True})
        if exif_bytes:
            save_kwargs["exif"] = exif_bytes
    elif spec.id == "png":
        save_kwargs.update({"optimize": True})
    elif spec.id == "webp":
        save_kwargs.update({"quality": quality, "method": 4, "lossless": (quality == 100)})
        if exif_bytes:
            save_kwargs["exif"] = exif_bytes
    elif spec.id == "tiff":
        save_kwargs.update({"compression": "tiff_lzw"})
    elif spec.id == "pdf":
        save_kwargs.update({"resolution": 100.0})
    elif spec.id == "jp2":
        if quality < 100:
            # Map quality 1..99 -> compression ratio roughly 40..2
            ratio = max(2, round((100 - quality) * 0.4 + 1))
            save_kwargs["quality_mode"] = "rates"
            save_kwargs["quality_layers"] = [ratio]

    out_img.save(buf, format=pil_fmt, **save_kwargs)
    return buf.getvalue()


def _encode_avif_ffmpeg(img: Image.Image, quality: int, bg_rgb: tuple[int, int, int]) -> bytes:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ValueError("FFmpeg is required for AVIF encoding.")
    rgb = _flatten_alpha(img, bg_rgb)
    # Map quality 1..100 -> CRF 60..0
    crf = max(0, min(63, round((100 - quality) * 0.6)))
    with tempfile.TemporaryDirectory(prefix="mediadrop_avif_") as td:
        in_path = os.path.join(td, "in.png")
        out_path = os.path.join(td, "out.avif")
        rgb.save(in_path, format="PNG")
        res = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                in_path,
                "-c:v",
                "libaom-av1",
                "-still-picture",
                "1",
                "-crf",
                str(crf),
                "-cpu-used",
                "6",
                "-pix_fmt",
                "yuv444p",
                out_path,
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if res.returncode != 0 or not os.path.exists(out_path):
            raise RuntimeError(f"AVIF encoding failed: {res.stderr.strip()}")
        with open(out_path, "rb") as f:
            return f.read()


def _encode_jxl_magick(img: Image.Image, quality: int) -> bytes:
    magick = shutil.which("magick")
    if not magick:
        raise ValueError("ImageMagick is required for JPEG XL encoding.")
    out_img = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
    with tempfile.TemporaryDirectory(prefix="mediadrop_jxl_") as td:
        in_path = os.path.join(td, "in.png")
        out_path = os.path.join(td, "out.jxl")
        out_img.save(in_path, format="PNG")
        res = subprocess.run(
            [magick, in_path, "-quality", str(quality), out_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode != 0 or not os.path.exists(out_path):
            raise RuntimeError(f"JXL encoding failed: {res.stderr.strip()}")
        with open(out_path, "rb") as f:
            return f.read()


# ---------------------------------------------------------------------------
# Webpage & Social Media Image Extractor
# ---------------------------------------------------------------------------

class _PageImageParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.title = ""
        self._in_title = False
        self._in_jsonld = False
        self._jsonld_buf: list[str] = []
        self.priority_images: list[dict[str, Any]] = []
        self.page_images: list[dict[str, Any]] = []

    def _resolve(self, raw_url: str | None) -> str | None:
        if not raw_url:
            return None
        cleaned = raw_url.strip()
        if not cleaned or cleaned.startswith(("data:", "javascript:", "blob:")):
            return None
        joined = urllib.parse.urljoin(self.base_url, cleaned)
        parsed = urllib.parse.urlparse(joined)
        if parsed.scheme not in ("http", "https"):
            return None
        return joined

    def _pick_best_srcset(self, srcset: str) -> str | None:
        best_url: str | None = None
        best_score = -1.0
        for part in srcset.split(","):
            tokens = part.strip().split()
            if not tokens:
                continue
            u = self._resolve(tokens[0])
            if not u:
                continue
            score = 1.0
            if len(tokens) > 1:
                desc = tokens[1].lower()
                m = re.match(r"^(\d+(?:\.\d+)?)(w|x)$", desc)
                if m:
                    val = float(m.group(1))
                    score = val if m.group(2) == "w" else val * 1000.0
            if score >= best_score:
                best_score = score
                best_url = u
        return best_url

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "title":
            self._in_title = True
        elif t == "script" and "ld+json" in attr_map.get("type", "").lower():
            self._in_jsonld = True
            self._jsonld_buf = []
        elif t == "meta":
            prop = (attr_map.get("property") or attr_map.get("name") or "").lower()
            content = attr_map.get("content", "")
            if prop in ("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src"):
                u = self._resolve(content)
                if u:
                    self.priority_images.append({"url": u, "label": prop, "source": "meta"})
        elif t == "link":
            rel = attr_map.get("rel", "").lower()
            href = attr_map.get("href", "")
            if any(k in rel for k in ("image_src", "apple-touch-icon", "icon")):
                u = self._resolve(href)
                if u:
                    bucket = self.priority_images if "image_src" in rel else self.page_images
                    bucket.append({"url": u, "label": rel, "source": "link"})
        elif t == "source":
            srcset = attr_map.get("srcset") or attr_map.get("data-srcset") or ""
            u = self._pick_best_srcset(srcset)
            if u:
                self.page_images.append({"url": u, "label": "picture source", "source": "html"})
        elif t == "img":
            srcset = attr_map.get("srcset") or attr_map.get("data-srcset") or ""
            u = self._pick_best_srcset(srcset) if srcset else None
            if not u:
                for key in ("data-original", "data-src", "data-lazy-src", "src"):
                    u = self._resolve(attr_map.get(key))
                    if u:
                        break
            if u:
                alt = attr_map.get("alt", "").strip()
                w = attr_map.get("width", "")
                h = attr_map.get("height", "")
                # Skip obvious 1x1 tracking pixels
                if w in ("0", "1") or h in ("0", "1"):
                    return
                self.page_images.append({
                    "url": u,
                    "label": alt[:80] if alt else "Page image",
                    "source": "html",
                    "width": int(w) if w.isdigit() else None,
                    "height": int(h) if h.isdigit() else None,
                })

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        elif t == "script" and self._in_jsonld:
            self._in_jsonld = False
            raw = "".join(self._jsonld_buf).strip()
            self._extract_jsonld(raw)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif self._in_jsonld:
            self._jsonld_buf.append(data)

    def _extract_jsonld(self, raw: str) -> None:
        try:
            obj = json.loads(raw)
        except Exception:
            return

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item)
            elif isinstance(node, dict):
                for key in ("image", "thumbnailUrl", "contentUrl", "logo"):
                    val = node.get(key)
                    if isinstance(val, str):
                        u = self._resolve(val)
                        if u:
                            self.priority_images.append({"url": u, "label": f"JSON-LD {key}", "source": "jsonld"})
                    elif isinstance(val, dict) and isinstance(val.get("url"), str):
                        u = self._resolve(val["url"])
                        if u:
                            self.priority_images.append({"url": u, "label": f"JSON-LD {key}", "source": "jsonld"})
                    elif isinstance(val, list):
                        for elem in val:
                            if isinstance(elem, str):
                                u = self._resolve(elem)
                                if u:
                                    self.priority_images.append({"url": u, "label": f"JSON-LD {key}", "source": "jsonld"})
                            elif isinstance(elem, dict) and isinstance(elem.get("url"), str):
                                u = self._resolve(elem["url"])
                                if u:
                                    self.priority_images.append({"url": u, "label": f"JSON-LD {key}", "source": "jsonld"})
                for v in node.values():
                    if isinstance(v, (dict, list)):
                        walk(v)

        walk(obj)


class _SilentLogger:
    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


def _extract_ytdlp_images_sync(url: str) -> tuple[str, list[dict[str, Any]]]:
    """Use yt-dlp to pull high-resolution thumbnails/images from YouTube, X, Instagram, etc."""
    import yt_dlp

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentLogger(),
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 12,
        "extract_flat": False,
    }
    cookies_file = os.environ.get("YTDLP_COOKIES_FILE")
    if cookies_file and os.path.exists(cookies_file):
        opts["cookiefile"] = cookies_file

    images: list[dict[str, Any]] = []
    title = ""
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if not info:
            return "", []
        title = info.get("title") or ""
        platform = info.get("extractor_key") or "Media"

        def collect_from_entry(entry: dict[str, Any], prefix: str = "") -> None:
            thumbs = entry.get("thumbnails") or []
            # Sort thumbnails highest resolution first
            sorted_thumbs = sorted(
                [t for t in thumbs if isinstance(t, dict) and t.get("url")],
                key=lambda t: (t.get("width") or 0) * (t.get("height") or 0),
                reverse=True,
            )
            seen_dims: set[tuple[Any, Any]] = set()
            for t in sorted_thumbs:
                dims = (t.get("width"), t.get("height"))
                # Avoid dozens of identical-size storyboard thumbnails
                if dims != (None, None) and dims in seen_dims and len(images) >= 6:
                    continue
                seen_dims.add(dims)
                dim_label = f"{dims[0]}×{dims[1]}" if dims[0] and dims[1] else "Thumbnail"
                images.append({
                    "url": t["url"],
                    "label": f"{prefix}{platform} ({dim_label})",
                    "source": "yt-dlp",
                    "width": dims[0],
                    "height": dims[1],
                })
                if len(images) >= 12:
                    break
            if entry.get("thumbnail"):
                images.insert(0, {
                    "url": entry["thumbnail"],
                    "label": f"{prefix}{platform} Cover",
                    "source": "yt-dlp",
                    "width": None,
                    "height": None,
                })

        collect_from_entry(info)
        for idx, entry in enumerate((info.get("entries") or [])[:10]):
            if isinstance(entry, dict):
                collect_from_entry(entry, prefix=f"#{idx + 1} ")

    return title, images


async def extract_images_from_url(url: str) -> dict[str, Any]:
    """Given any URL (direct image OR social media/webpage), return discovered images."""
    validated_url = validate_public_url(url)

    # First fetch URL headers/bytes to check if it's a direct image or HTML page
    raw_bytes = b""
    content_type = ""
    final_url = validated_url
    fetch_error: str | None = None

    try:
        raw_bytes, content_type, final_url = await fetch_url_bytes(validated_url, max_bytes=MAX_IMAGE_BYTES)
    except Exception as exc:
        fetch_error = str(exc)

    # Case 1: Direct image URL (including SVG)
    is_direct_image = (
        content_type.startswith("image/")
        or _is_svg_bytes(raw_bytes)
        or (
            not content_type.startswith("text/")
            and raw_bytes
            and _looks_like_image_magic(raw_bytes)
        )
    )

    if is_direct_image and raw_bytes:
        width = height = None
        detected_fmt = content_type.split("/")[-1].upper() if "/" in content_type else "IMAGE"
        try:
            img, fmt = await asyncio.to_thread(open_any_image, raw_bytes)
            width, height = img.size
            detected_fmt = fmt
        except Exception:
            pass

        path_name = os.path.basename(urllib.parse.urlparse(final_url).path) or "image"
        return {
            "url": final_url,
            "is_direct": True,
            "page_title": sanitize_filename(path_name, fallback="image"),
            "images": [
                {
                    "url": final_url,
                    "label": path_name,
                    "source": "direct",
                    "width": width,
                    "height": height,
                    "format": detected_fmt,
                    "size_bytes": len(raw_bytes),
                }
            ],
        }

    # Case 2: Webpage / Social media post — extract via HTML parser AND yt-dlp!
    candidates: list[dict[str, Any]] = []
    page_title = ""

    # Run yt-dlp thumbnail/media extraction in thread (great for YouTube, X, Instagram, TikTok, Facebook)
    ytdlp_task = asyncio.create_task(asyncio.to_thread(_safe_ytdlp_images, validated_url))

    if raw_bytes and len(raw_bytes) <= MAX_HTML_BYTES:
        try:
            html_text = raw_bytes.decode("utf-8", errors="replace")
            parser = _PageImageParser(final_url)
            parser.feed(html_text)
            page_title = parser.title.strip()
            candidates.extend(parser.priority_images)
            candidates.extend(parser.page_images)
        except Exception:
            pass

    yt_title, yt_images = await ytdlp_task
    if yt_title and not page_title:
        page_title = yt_title

    # Prefer yt-dlp high-res social images first, then OpenGraph/JSON-LD, then HTML images
    ordered = yt_images + candidates

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in ordered:
        u = item.get("url", "").strip()
        if not u or u in seen:
            continue
        seen.add(u)
        unique.append(item)
        if len(unique) >= 30:
            break

    if not unique:
        msg = "No downloadable images were found at this URL."
        if fetch_error:
            msg += f" ({fetch_error})"
        raise ValueError(msg)

    return {
        "url": final_url,
        "is_direct": False,
        "page_title": page_title or urllib.parse.urlparse(final_url).hostname or "images",
        "images": unique,
    }


def _safe_ytdlp_images(url: str) -> tuple[str, list[dict[str, Any]]]:
    try:
        return _extract_ytdlp_images_sync(url)
    except Exception:
        return "", []


def _looks_like_image_magic(data: bytes) -> bool:
    if len(data) < 12:
        return False
    return (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or data.startswith((b"GIF87a", b"GIF89a"))
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        or data.startswith((b"BM", b"II*\x00", b"MM\x00*", b"qoif"))
        or (data[4:8] == b"ftyp" and any(b in data[8:16] for b in (b"avif", b"avis", b"heic", b"mif1")))
        or data.startswith(b"\xff\x0a")  # JXL codestream
        or data.startswith(b"\x00\x00\x00\x0cJXL ")  # JXL container
    )


async def batch_convert_urls_to_zip(
    urls: list[str],
    target_format: str,
    quality: int = 92,
    width: int | None = None,
    height: int | None = None,
    keep_aspect: bool = True,
    bg_color: str = "#ffffff",
    strip_metadata: bool = True,
) -> tuple[bytes, int, list[str]]:
    """Download multiple image URLs, convert each to target_format, and bundle into a ZIP."""
    spec = normalize_format(target_format)
    zip_buf = io.BytesIO()
    converted_count = 0
    errors: list[str] = []

    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        used_names: set[str] = set()
        for idx, img_url in enumerate(urls[:25], start=1):
            try:
                raw, _, final_url = await fetch_url_bytes(img_url)
                out_bytes, _ = await asyncio.to_thread(
                    convert_image_bytes,
                    raw,
                    spec.id,
                    quality,
                    width,
                    height,
                    keep_aspect,
                    bg_color,
                    strip_metadata,
                )
                base_path = os.path.basename(urllib.parse.urlparse(final_url).path)
                stem = sanitize_filename(base_path, fallback=f"image_{idx:02d}")
                fname = f"{stem}.{spec.ext}"
                suffix = 2
                while fname in used_names:
                    fname = f"{stem}_{suffix}.{spec.ext}"
                    suffix += 1
                used_names.add(fname)
                zf.writestr(fname, out_bytes)
                converted_count += 1
            except Exception as exc:
                errors.append(f"Image #{idx}: {exc}")

    if converted_count == 0:
        raise ValueError("Could not convert any of the selected images. " + "; ".join(errors[:3]))

    return zip_buf.getvalue(), converted_count, errors
