"""MediaDrop Vercel Serverless API Entrypoint (Pure ASGI 3.0 with Streaming).

Deploys directly to Vercel as `/api/index.py` with zero extra web-framework dependencies:
- Native ASGI chunked streaming (bypasses Vercel's 4.5 MB buffered response limit)
- Stateless single-invocation MP4 & MP3 downloads (/api/stream/video, /api/stream/audio)
- Full universal image extraction, proxy, upload conversion & batch ZIP
- Automatic /tmp cleanup after every download
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import urllib.parse
from email.parser import BytesParser
from email.policy import default as email_default_policy
from pathlib import Path
from typing import Any, Callable, Awaitable

# Ensure repo root is importable on Vercel regardless of cwd
ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from backend.image_service import (
    MAX_IMAGE_BYTES,
    batch_convert_urls_to_zip,
    convert_image_bytes,
    extract_images_from_url,
    fetch_url_bytes,
    get_supported_formats,
    normalize_format,
    sanitize_filename,
)
from backend.media_service import MediaService, get_engine_info

CHUNK_SIZE = 64 * 1024
_MEDIA = MediaService()

Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


def _build_content_disposition(filename: str) -> str:
    ascii_name = filename.encode("ascii", "ignore").decode("ascii").replace('"', "'").strip()
    if not ascii_name or ascii_name.startswith("."):
        ext = os.path.splitext(filename)[1]
        ascii_name = f"download{ext}"
    utf8_quoted = urllib.parse.quote(filename, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_quoted}'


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


def _get_headers_map(scope: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in scope.get("headers") or []:
        out[k.decode("latin-1").lower()] = v.decode("latin-1")
    return out


def _cors_headers_list(req_headers: dict[str, str]) -> list[tuple[bytes, bytes]]:
    allowed = os.environ.get("CORS_ALLOW_ORIGINS", "*").strip()
    origin = req_headers.get("origin", "")
    if allowed == "*":
        allow_origin = "*"
    else:
        allow_list = [o.strip() for o in allowed.split(",") if o.strip()]
        allow_origin = origin if origin in allow_list else (allow_list[0] if allow_list else "*")

    hdrs = [
        (b"access-control-allow-origin", allow_origin.encode("latin-1")),
        (b"access-control-allow-methods", b"GET, POST, OPTIONS"),
        (b"access-control-allow-headers", b"Content-Type, Authorization, X-Requested-With"),
        (
            b"access-control-expose-headers",
            b"Content-Disposition, Content-Length, X-File-Name, X-Image-Info, X-Batch-Count, X-Media-Platform",
        ),
        (b"access-control-max-age", b"86400"),
    ]
    if req_headers.get("access-control-request-private-network") == "true":
        hdrs.append((b"access-control-allow-private-network", b"true"))
    return hdrs


async def _read_body(receive: Receive, max_bytes: int = MAX_IMAGE_BYTES + 2 * 1024 * 1024) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        event = await receive()
        if event.get("type") == "http.disconnect":
            break
        chunk = event.get("body", b"")
        if chunk:
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Request body exceeds {max_bytes // (1024 * 1024)} MB limit.")
            chunks.append(chunk)
        if not event.get("more_body", False):
            break
    return b"".join(chunks)


async def _read_json(receive: Receive) -> dict[str, Any]:
    raw = await _read_body(receive, max_bytes=2 * 1024 * 1024)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Request body must be valid JSON.") from exc
    if not isinstance(data, dict):
        raise ValueError("Request JSON must be an object.")
    return data


def _parse_multipart(content_type: str, body: bytes) -> tuple[bytes | None, str, dict[str, str]]:
    """Parse multipart/form-data cleanly using Python stdlib email parser."""
    if "multipart/form-data" not in content_type.lower():
        raise ValueError("Content-Type must be multipart/form-data.")
    header_block = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    msg = BytesParser(policy=email_default_policy).parsebytes(header_block + body)
    if not msg.is_multipart():
        raise ValueError("Invalid multipart/form-data payload.")

    file_bytes: bytes | None = None
    filename = "converted"
    fields: dict[str, str] = {}

    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        if name == "file":
            part_filename = part.get_filename()
            if part_filename:
                filename = part_filename
            payload = part.get_payload(decode=True)
            if payload is not None:
                if len(payload) > MAX_IMAGE_BYTES:
                    raise ValueError(f"Uploaded file exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MB limit.")
                file_bytes = payload
        else:
            payload = part.get_payload(decode=True) or b""
            fields[name] = payload.decode("utf-8", errors="replace").strip()

    return file_bytes, filename, fields


async def _send_json(
    send: Send,
    payload: dict[str, Any],
    req_headers: dict[str, str],
    status: int = 200,
) -> None:
    body = json.dumps(payload).encode("utf-8")
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("latin-1")),
        (b"cache-control", b"no-store"),
        *_cors_headers_list(req_headers),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body, "more_body": False})


async def _send_streamed_bytes(
    send: Send,
    data: bytes,
    content_type: str,
    req_headers: dict[str, str],
    extra_headers: list[tuple[bytes, bytes]] | None = None,
    status: int = 200,
) -> None:
    headers = [
        (b"content-type", content_type.encode("latin-1")),
        (b"content-length", str(len(data)).encode("latin-1")),
        *(extra_headers or []),
        *_cors_headers_list(req_headers),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    if not data:
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        return
    offset = 0
    total = len(data)
    while offset < total:
        end = min(offset + CHUNK_SIZE, total)
        await send({
            "type": "http.response.body",
            "body": data[offset:end],
            "more_body": end < total,
        })
        offset = end


async def _send_streamed_file(
    send: Send,
    file_path: str,
    content_type: str,
    req_headers: dict[str, str],
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    file_size = os.path.getsize(file_path)
    headers = [
        (b"content-type", content_type.encode("latin-1")),
        (b"content-length", str(file_size).encode("latin-1")),
        *(extra_headers or []),
        *_cors_headers_list(req_headers),
    ]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                break
            await send({"type": "http.response.body", "body": chunk, "more_body": True})


def _extract_cookies_txt(data: dict[str, Any]) -> str | None:
    cookies_txt = str(data.get("cookies_txt") or "").strip() or None
    if cookies_txt and len(cookies_txt) > 512 * 1024:
        raise ValueError("cookies.txt content is too large (max 512 KB).")
    if str(data.get("cookies_from_browser") or "").strip():
        raise ValueError(
            "Local browser cookies are only available when running locally. "
            "Upload a Netscape cookies.txt file for Vercel Serverless."
        )
    return cookies_txt


async def app(scope: dict[str, Any], receive: Receive, send: Send) -> None:
    """ASGI 3.0 entrypoint for Vercel Python Serverless Runtime."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
        return

    if scope["type"] != "http":
        return

    method = (scope.get("method") or "GET").upper()
    path = (scope.get("path") or "/").rstrip("/") or "/"
    query_str = (scope.get("query_string") or b"").decode("latin-1")
    query = urllib.parse.parse_qs(query_str)
    req_headers = _get_headers_map(scope)

    if method == "OPTIONS":
        await send({
            "type": "http.response.start",
            "status": 204,
            "headers": _cors_headers_list(req_headers),
        })
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        return

    try:
        # ------------------------------------------------------------------
        # Health Check
        # ------------------------------------------------------------------
        if method == "GET" and path in ("/api/health", "/api", "/api/index", "/api/index.py"):
            engine = await asyncio.to_thread(get_engine_info)
            formats = await asyncio.to_thread(get_supported_formats)
            await _send_json(
                send,
                {
                    "status": "ok",
                    "service": "MediaDrop Vercel Serverless API",
                    "serverless": True,
                    "allow_browser_cookies": False,
                    "engine": engine,
                    "image_format_count": len(formats),
                    "image_formats": formats,
                },
                req_headers,
            )
            return

        # ------------------------------------------------------------------
        # Media Inspection (yt-dlp)
        # ------------------------------------------------------------------
        if method == "POST" and path == "/api/inspect":
            data = await _read_json(receive)
            url = str(data.get("url") or "").strip()
            cookies_txt = _extract_cookies_txt(data)
            info = await _MEDIA.inspect(url, cookies_txt=cookies_txt)
            await _send_json(send, info, req_headers)
            return

        # ------------------------------------------------------------------
        # Stateless Streaming MP4 Download (Vercel Serverless)
        # ------------------------------------------------------------------
        if method == "POST" and path in ("/api/stream/video", "/api/download/video"):
            data = await _read_json(receive)
            url = str(data.get("url") or "").strip()
            quality = str(data.get("quality") or "best").strip()
            compat_h264 = _parse_bool(data.get("compat_h264"), default=True)
            start_time = data.get("start_time")
            end_time = data.get("end_time")
            cookies_txt = _extract_cookies_txt(data)

            job = await _MEDIA.download_video_stateless(
                url=url,
                quality=quality,
                compat_h264=compat_h264,
                start_time=start_time,
                end_time=end_time,
                cookies_txt=cookies_txt,
            )
            try:
                await _send_streamed_file(
                    send,
                    job.file_path,
                    job.mime_type,
                    req_headers,
                    extra_headers=[
                        (b"content-disposition", _build_content_disposition(job.filename).encode("latin-1")),
                        (b"x-file-name", urllib.parse.quote(job.filename, safe="").encode("latin-1")),
                        (b"x-media-platform", (job.platform or "Web").encode("latin-1", "ignore")),
                        (b"cache-control", b"no-store"),
                    ],
                )
            finally:
                shutil.rmtree(job.work_dir, ignore_errors=True)
            return

        # ------------------------------------------------------------------
        # Stateless Streaming MP3 Audio Download (Vercel Serverless)
        # ------------------------------------------------------------------
        if method == "POST" and path in ("/api/stream/audio", "/api/download/audio"):
            data = await _read_json(receive)
            url = str(data.get("url") or "").strip()
            bitrate = str(data.get("bitrate") or "192").strip()
            embed_thumbnail = _parse_bool(data.get("embed_thumbnail"), default=True)
            embed_metadata = _parse_bool(data.get("embed_metadata"), default=True)
            start_time = data.get("start_time")
            end_time = data.get("end_time")
            cookies_txt = _extract_cookies_txt(data)

            job = await _MEDIA.download_audio_stateless(
                url=url,
                bitrate=bitrate,
                embed_thumbnail=embed_thumbnail,
                embed_metadata=embed_metadata,
                start_time=start_time,
                end_time=end_time,
                cookies_txt=cookies_txt,
            )
            try:
                await _send_streamed_file(
                    send,
                    job.file_path,
                    job.mime_type,
                    req_headers,
                    extra_headers=[
                        (b"content-disposition", _build_content_disposition(job.filename).encode("latin-1")),
                        (b"x-file-name", urllib.parse.quote(job.filename, safe="").encode("latin-1")),
                        (b"x-media-platform", (job.platform or "Web").encode("latin-1", "ignore")),
                        (b"cache-control", b"no-store"),
                    ],
                )
            finally:
                shutil.rmtree(job.work_dir, ignore_errors=True)
            return

        # ------------------------------------------------------------------
        # Image Endpoints
        # ------------------------------------------------------------------
        if method == "GET" and path == "/api/images/formats":
            formats = await asyncio.to_thread(get_supported_formats)
            await _send_json(send, {"formats": formats}, req_headers)
            return

        if method == "POST" and path == "/api/images/extract":
            data = await _read_json(receive)
            url = str(data.get("url") or "").strip()
            result = await extract_images_from_url(url)
            await _send_json(send, result, req_headers)
            return

        if method == "GET" and path == "/api/images/proxy":
            url = (query.get("url", [""])[0] or "").strip()
            if not url:
                raise ValueError("Missing url query parameter.")
            raw, content_type, _ = await fetch_url_bytes(url, max_bytes=15 * 1024 * 1024)
            if not content_type.startswith("image/"):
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
                    raise ValueError("URL did not return an image.")
            await _send_streamed_bytes(
                send,
                raw,
                content_type,
                req_headers,
                extra_headers=[
                    (b"cache-control", b"public, max-age=300"),
                    (b"x-content-type-options", b"nosniff"),
                ],
            )
            return

        if method == "POST" and path == "/api/images/download":
            data = await _read_json(receive)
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

            await _send_streamed_bytes(
                send,
                out_bytes,
                spec.mime,
                req_headers,
                extra_headers=[
                    (b"content-disposition", _build_content_disposition(filename).encode("latin-1")),
                    (b"x-file-name", urllib.parse.quote(filename, safe="").encode("latin-1")),
                    (b"x-image-info", json.dumps(info).encode("utf-8")),
                    (b"cache-control", b"no-store"),
                ],
            )
            return

        if method == "POST" and path == "/api/images/convert":
            content_type = req_headers.get("content-type", "")
            raw_body = await _read_body(receive)
            file_bytes, orig_filename, fields = _parse_multipart(content_type, raw_body)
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

            await _send_streamed_bytes(
                send,
                out_bytes,
                spec.mime,
                req_headers,
                extra_headers=[
                    (b"content-disposition", _build_content_disposition(filename).encode("latin-1")),
                    (b"x-file-name", urllib.parse.quote(filename, safe="").encode("latin-1")),
                    (b"x-image-info", json.dumps(info).encode("utf-8")),
                    (b"cache-control", b"no-store"),
                ],
            )
            return

        if method == "POST" and path == "/api/images/batch":
            data = await _read_json(receive)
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

            await _send_streamed_bytes(
                send,
                zip_bytes,
                "application/zip",
                req_headers,
                extra_headers=[
                    (b"content-disposition", _build_content_disposition(filename).encode("latin-1")),
                    (b"x-file-name", urllib.parse.quote(filename, safe="").encode("latin-1")),
                    (b"x-batch-count", str(count).encode("latin-1")),
                    (b"cache-control", b"no-store"),
                ],
            )
            return

        await _send_json(send, {"error": f"Route not found: {method} {path}"}, req_headers, status=404)

    except ValueError as exc:
        await _send_json(send, {"error": str(exc)}, req_headers, status=400)
    except Exception as exc:
        await _send_json(send, {"error": f"Server error: {exc}"}, req_headers, status=500)
