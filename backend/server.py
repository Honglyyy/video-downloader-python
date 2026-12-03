"""MediaDrop Async Python API Server (aiohttp).

Serves:
- REST API for yt-dlp MP4 video & MP3 audio downloads
- REST API for universal image extraction, downloading & any-format conversion
- Full CORS + Private-Network-Access headers for Netlify Drop frontends
- Local static hosting of ../netlify-drop for zero-config local usage
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.parse
from pathlib import Path
from typing import Any

from aiohttp import web

from .image_service import (
    MAX_IMAGE_BYTES,
    batch_convert_urls_to_zip,
    convert_image_bytes,
    extract_images_from_url,
    fetch_url_bytes,
    get_supported_formats,
    normalize_format,
    sanitize_filename,
)
from .media_service import MediaService, get_engine_info

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "netlify-drop"
MEDIA_KEY = web.AppKey("media", MediaService)


def _build_content_disposition(filename: str) -> str:
    """Build RFC 6266 / RFC 5987 Content-Disposition header supporting Unicode names."""
    ascii_name = filename.encode("ascii", "ignore").decode("ascii").replace('"', "'").strip()
    if not ascii_name or ascii_name.startswith("."):
        ext = os.path.splitext(filename)[1]
        ascii_name = f"download{ext}"
    utf8_quoted = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_quoted}"


def _parse_optional_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        n = int(str(val).strip())
        return n if n > 0 else None
    except ValueError:
        return None


def _parse_bool(val: Any, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _cors_headers(request: web.Request) -> dict[str, str]:
    allowed = os.environ.get("CORS_ALLOW_ORIGINS", "*").strip()
    origin = request.headers.get("Origin", "")
    if allowed == "*":
        allow_origin = "*"
    else:
        allow_list = [o.strip() for o in allowed.split(",") if o.strip()]
        allow_origin = origin if origin in allow_list else (allow_list[0] if allow_list else "*")

    headers = {
        "Access-Control-Allow-Origin": allow_origin,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Requested-With",
        "Access-Control-Expose-Headers": "Content-Disposition, Content-Length, X-File-Name, X-Image-Info, X-Batch-Count",
        "Access-Control-Max-Age": "86400",
    }
    # Allow Chromium HTTPS pages (e.g. Netlify Drop) to talk to a local backend if permitted
    if request.headers.get("Access-Control-Request-Private-Network") == "true":
        headers["Access-Control-Allow-Private-Network"] = "true"
    return headers


@web.middleware
async def cors_and_error_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    if request.method == "OPTIONS":
        return web.Response(status=204, headers=_cors_headers(request))

    try:
        response = await handler(request)
    except web.HTTPException as exc:
        # Preserve HTTP exceptions with CORS headers
        for k, v in _cors_headers(request).items():
            exc.headers[k] = v
        raise
    except ValueError as exc:
        response = web.json_response({"error": str(exc)}, status=400)
    except Exception as exc:
        response = web.json_response({"error": f"Server error: {exc}"}, status=500)

    for k, v in _cors_headers(request).items():
        response.headers[k] = v
    return response


def _is_browser_cookies_allowed(request: web.Request) -> bool:
    if os.environ.get("ALLOW_BROWSER_COOKIES", "").strip() == "1":
        return True
    remote = (request.remote or "").strip()
    return remote in ("127.0.0.1", "::1", "localhost")


def _extract_auth_cookies(request: web.Request, data: dict[str, Any]) -> tuple[str | None, str | None]:
    cookies_txt = str(data.get("cookies_txt") or "").strip() or None
    if cookies_txt and len(cookies_txt) > 512 * 1024:
        raise ValueError("cookies.txt content is too large (max 512 KB).")

    browser = str(data.get("cookies_from_browser") or "").strip().lower() or None
    if browser and not _is_browser_cookies_allowed(request):
        raise ValueError(
            "Local browser cookies are only available when running the backend on your own computer. "
            "Upload a cookies.txt file instead for remote cloud backends."
        )
    return browser, cookies_txt


# ---------------------------------------------------------------------------
# Route Handlers
# ---------------------------------------------------------------------------

async def handle_health(request: web.Request) -> web.Response:
    engine = await asyncio.to_thread(get_engine_info)
    formats = await asyncio.to_thread(get_supported_formats)
    return web.json_response({
        "status": "ok",
        "service": "MediaDrop API",
        "serverless": False,
        "engine": engine,
        "allow_browser_cookies": _is_browser_cookies_allowed(request),
        "image_format_count": len(formats),
        "image_formats": formats,
    })


async def handle_inspect(request: web.Request) -> web.Response:
    data = await _read_json(request)
    url = str(data.get("url") or "").strip()
    browser, cookies_txt = _extract_auth_cookies(request, data)
    media: MediaService = request.app[MEDIA_KEY]
    info = await media.inspect(url, cookies_from_browser=browser, cookies_txt=cookies_txt)
    return web.json_response(info)


async def handle_download_video(request: web.Request) -> web.Response:
    data = await _read_json(request)
    url = str(data.get("url") or "").strip()
    quality = str(data.get("quality") or "best").strip()
    compat_h264 = _parse_bool(data.get("compat_h264"), default=True)
    start_time = data.get("start_time")
    end_time = data.get("end_time")
    browser, cookies_txt = _extract_auth_cookies(request, data)

    media: MediaService = request.app[MEDIA_KEY]
    job = media.create_video_job(
        url=url,
        quality=quality,
        compat_h264=compat_h264,
        start_time=start_time,
        end_time=end_time,
        cookies_from_browser=browser,
        cookies_txt=cookies_txt,
    )
    return web.json_response({"job": job.to_public_dict()}, status=202)


async def handle_download_audio(request: web.Request) -> web.Response:
    data = await _read_json(request)
    url = str(data.get("url") or "").strip()
    bitrate = str(data.get("bitrate") or "192").strip()
    embed_thumbnail = _parse_bool(data.get("embed_thumbnail"), default=True)
    embed_metadata = _parse_bool(data.get("embed_metadata"), default=True)
    start_time = data.get("start_time")
    end_time = data.get("end_time")
    browser, cookies_txt = _extract_auth_cookies(request, data)

    media: MediaService = request.app[MEDIA_KEY]
    job = media.create_audio_job(
        url=url,
        bitrate=bitrate,
        embed_thumbnail=embed_thumbnail,
        embed_metadata=embed_metadata,
        start_time=start_time,
        end_time=end_time,
        cookies_from_browser=browser,
        cookies_txt=cookies_txt,
    )
    return web.json_response({"job": job.to_public_dict()}, status=202)


async def handle_job_status(request: web.Request) -> web.Response:
    job_id = request.match_info["job_id"]
    media: MediaService = request.app[MEDIA_KEY]
    job = media.get_job(job_id)
    if not job:
        return web.json_response({"error": "Download job not found or expired."}, status=404)
    return web.json_response({"job": job.to_public_dict()})


async def handle_job_file(request: web.Request) -> web.StreamResponse:
    job_id = request.match_info["job_id"]
    media: MediaService = request.app[MEDIA_KEY]
    job = media.get_job(job_id)
    if not job:
        return web.json_response({"error": "Download job not found or expired."}, status=404)
    if job.status != "completed" or not job.file_path or not os.path.isfile(job.file_path):
        return web.json_response({"error": "File is not ready yet."}, status=409)

    headers = {
        "Content-Type": job.mime_type,
        "Content-Disposition": _build_content_disposition(job.filename),
        "X-File-Name": urllib.parse.quote(job.filename, safe=""),
        "Cache-Control": "no-store",
    }
    return web.FileResponse(path=job.file_path, headers=headers)


async def handle_image_formats(request: web.Request) -> web.Response:
    formats = await asyncio.to_thread(get_supported_formats)
    return web.json_response({"formats": formats})


async def handle_images_extract(request: web.Request) -> web.Response:
    data = await _read_json(request)
    url = str(data.get("url") or "").strip()
    result = await extract_images_from_url(url)
    return web.json_response(result)


async def handle_image_proxy(request: web.Request) -> web.Response:
    url = (request.query.get("url") or "").strip()
    if not url:
        return web.json_response({"error": "Missing url query parameter."}, status=400)
    raw, content_type, _ = await fetch_url_bytes(url, max_bytes=15 * 1024 * 1024)
    if not content_type.startswith("image/"):
        # Infer image content type or reject non-images
        if raw.lstrip().lower().startswith((b"<svg", b"<?xml")):
            content_type = "image/svg+xml"
        elif raw.startswith(b"\x89PNG"):
            content_type = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            content_type = "image/jpeg"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            content_type = "image/webp"
        elif raw.startswith((b"GIF87a", b"GIF89a")):
            content_type = "image/gif"
        else:
            return web.json_response({"error": "URL did not return an image."}, status=400)

    return web.Response(
        body=raw,
        content_type=content_type,
        headers={
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def handle_image_download(request: web.Request) -> web.Response:
    data = await _read_json(request)
    url = str(data.get("url") or "").strip()
    target_fmt = str(data.get("format") or "png").strip()
    quality = int(data.get("quality") or 92)
    width = _parse_optional_int(data.get("width"))
    height = _parse_optional_int(data.get("height"))
    keep_aspect = _parse_bool(data.get("keep_aspect"), default=True)
    bg_color = str(data.get("bg_color") or "#ffffff")
    strip_metadata = _parse_bool(data.get("strip_metadata"), default=True)
    custom_name = str(data.get("filename") or "").strip()

    spec = normalize_format(target_fmt)
    raw, _, final_url = await fetch_url_bytes(url, max_bytes=MAX_IMAGE_BYTES)
    out_bytes, info = await asyncio.to_thread(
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

    url_stem = os.path.basename(urllib.parse.urlparse(final_url).path)
    stem = sanitize_filename(custom_name or url_stem, fallback="image")
    filename = f"{stem}.{spec.ext}"

    return web.Response(
        body=out_bytes,
        headers={
            "Content-Type": spec.mime,
            "Content-Disposition": _build_content_disposition(filename),
            "X-File-Name": urllib.parse.quote(filename, safe=""),
            "X-Image-Info": json.dumps(info),
            "Cache-Control": "no-store",
        },
    )


async def handle_image_convert_upload(request: web.Request) -> web.Response:
    reader = await request.multipart()
    file_bytes: bytes | None = None
    orig_filename = "converted"
    fields: dict[str, str] = {}

    while True:
        part = await reader.next()
        if part is None:
            break
        if part.name == "file":
            orig_filename = part.filename or orig_filename
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = await part.read_chunk(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    raise ValueError(f"Uploaded file exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MB limit.")
                chunks.append(chunk)
            file_bytes = b"".join(chunks)
        elif part.name:
            fields[part.name] = (await part.text()).strip()

    if not file_bytes:
        raise ValueError("No image file was uploaded.")

    target_fmt = fields.get("format", "png")
    quality = int(fields.get("quality", "92") or "92")
    width = _parse_optional_int(fields.get("width"))
    height = _parse_optional_int(fields.get("height"))
    keep_aspect = _parse_bool(fields.get("keep_aspect"), default=True)
    bg_color = fields.get("bg_color", "#ffffff")
    strip_metadata = _parse_bool(fields.get("strip_metadata"), default=True)

    spec = normalize_format(target_fmt)
    out_bytes, info = await asyncio.to_thread(
        convert_image_bytes,
        file_bytes,
        spec.id,
        quality,
        width,
        height,
        keep_aspect,
        bg_color,
        strip_metadata,
    )

    stem = sanitize_filename(orig_filename, fallback="converted")
    filename = f"{stem}.{spec.ext}"

    return web.Response(
        body=out_bytes,
        headers={
            "Content-Type": spec.mime,
            "Content-Disposition": _build_content_disposition(filename),
            "X-File-Name": urllib.parse.quote(filename, safe=""),
            "X-Image-Info": json.dumps(info),
            "Cache-Control": "no-store",
        },
    )


async def handle_image_batch(request: web.Request) -> web.Response:
    data = await _read_json(request)
    urls = data.get("urls") or []
    if not isinstance(urls, list) or not urls:
        raise ValueError("Please select at least one image URL to convert.")

    target_fmt = str(data.get("format") or "png")
    quality = int(data.get("quality") or 92)
    width = _parse_optional_int(data.get("width"))
    height = _parse_optional_int(data.get("height"))
    keep_aspect = _parse_bool(data.get("keep_aspect"), default=True)
    bg_color = str(data.get("bg_color") or "#ffffff")
    strip_metadata = _parse_bool(data.get("strip_metadata"), default=True)

    zip_bytes, count, _ = await batch_convert_urls_to_zip(
        urls=[str(u) for u in urls],
        target_format=target_fmt,
        quality=quality,
        width=width,
        height=height,
        keep_aspect=keep_aspect,
        bg_color=bg_color,
        strip_metadata=strip_metadata,
    )
    spec = normalize_format(target_fmt)
    filename = f"mediadrop_images_{spec.ext}.zip"
    return web.Response(
        body=zip_bytes,
        headers={
            "Content-Type": "application/zip",
            "Content-Disposition": _build_content_disposition(filename),
            "X-File-Name": urllib.parse.quote(filename, safe=""),
            "X-Batch-Count": str(count),
            "Cache-Control": "no-store",
        },
    )


async def handle_index(request: web.Request) -> web.StreamResponse:
    index_path = FRONTEND_DIR / "index.html"
    if index_path.is_file():
        return web.FileResponse(index_path)
    return web.json_response({
        "service": "MediaDrop API",
        "docs": "Frontend folder not found; deploy netlify-drop/ to Netlify Drop and point it to this API URL.",
    })


async def _read_json(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception as exc:
        raise ValueError("Request body must be valid JSON.") from exc
    if not isinstance(body, dict):
        raise ValueError("Request JSON must be an object.")
    return body


def create_app() -> web.Application:
    app = web.Application(
        middlewares=[cors_and_error_middleware],
        client_max_size=MAX_IMAGE_BYTES + 2 * 1024 * 1024,
    )
    media = MediaService()
    app[MEDIA_KEY] = media

    async def on_startup(a: web.Application) -> None:
        a[MEDIA_KEY].start_reaper()

    async def on_cleanup(a: web.Application) -> None:
        await a[MEDIA_KEY].shutdown()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    # API Routes
    app.router.add_get("/api/health", handle_health)
    app.router.add_post("/api/inspect", handle_inspect)
    app.router.add_post("/api/download/video", handle_download_video)
    app.router.add_post("/api/download/audio", handle_download_audio)
    app.router.add_get("/api/jobs/{job_id}", handle_job_status)
    app.router.add_get("/api/jobs/{job_id}/file", handle_job_file)

    app.router.add_get("/api/images/formats", handle_image_formats)
    app.router.add_post("/api/images/extract", handle_images_extract)
    app.router.add_get("/api/images/proxy", handle_image_proxy)
    app.router.add_post("/api/images/download", handle_image_download)
    app.router.add_post("/api/images/convert", handle_image_convert_upload)
    app.router.add_post("/api/images/batch", handle_image_batch)

    # Serve Netlify Drop static frontend locally if present
    app.router.add_get("/", handle_index)
    if FRONTEND_DIR.is_dir():
        app.router.add_static("/", FRONTEND_DIR, show_index=False)

    return app


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    app = create_app()
    print(f"MediaDrop backend listening on http://{host}:{port}")
    if FRONTEND_DIR.is_dir():
        print(f"Serving local frontend from {FRONTEND_DIR}")
    web.run_app(app, host=host, port=port, print=None)


if __name__ == "__main__":
    main()
