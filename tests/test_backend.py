"""End-to-end automated tests for MediaDrop backend (yt-dlp MP4/MP3 + 18-format Image Converter)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile

from aiohttp import FormData, web
from aiohttp.test_utils import AioHTTPTestCase, TestServer
from PIL import Image

from api.index import app as vercel_asgi_app
from backend.image_service import convert_image_bytes, get_supported_formats, validate_public_url
from backend.server import create_app


def _make_sample_png(size: tuple[int, int] = (96, 64), rgba: bool = True) -> bytes:
    mode = "RGBA" if rgba else "RGB"
    color = (66, 133, 244, 180) if rgba else (66, 133, 244)
    img = Image.new(mode, size, color)
    # Draw a distinct corner block for visual variety
    for x in range(16):
        for y in range(16):
            img.putpixel((x, y), (255, 100, 50, 255) if rgba else (255, 100, 50))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_sample_svg() -> bytes:
    return (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80" viewBox="0 0 80 80">'
        b'<rect width="80" height="80" fill="#6366f1"/>'
        b'<circle cx="40" cy="40" r="24" fill="#10b981"/>'
        b"</svg>"
    )


def _make_animated_gif() -> bytes:
    f1 = Image.new("RGBA", (32, 32), (255, 0, 0, 255))
    f2 = Image.new("RGBA", (32, 32), (0, 255, 0, 255))
    buf = io.BytesIO()
    f1.save(buf, format="GIF", save_all=True, append_images=[f2], duration=100, loop=0)
    return buf.getvalue()


def _generate_synthetic_video(path: str) -> None:
    """Create a tiny valid 2-second video+audio file using FFmpeg for real yt-dlp tests."""
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=2:size=320x240:rate=24",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:v",
        "mpeg4",
        "-c:a",
        "aac",
        "-shortest",
        path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Failed generating synthetic test video: {res.stderr}")


class TestImageUnitConversions(unittest.TestCase):
    def test_ssrf_guard_blocks_private_and_non_http(self) -> None:
        old = os.environ.pop("ALLOW_PRIVATE_URLS", None)
        try:
            for bad in [
                "file:///etc/passwd",
                "javascript:alert(1)",
                "http://127.0.0.1:8000/secret",
                "http://localhost/admin",
                "http://169.254.169.254/latest/meta-data/",
                "http://10.0.0.1/internal",
            ]:
                with self.assertRaises(ValueError, msg=f"Should reject {bad}"):
                    validate_public_url(bad)
        finally:
            if old is not None:
                os.environ["ALLOW_PRIVATE_URLS"] = old

    def test_convert_to_every_supported_format(self) -> None:
        src = _make_sample_png((96, 64), rgba=True)
        formats = get_supported_formats()
        self.assertGreaterEqual(len(formats), 15)

        for spec in formats:
            fid = spec["id"]
            out_bytes, info = convert_image_bytes(
                src,
                target_format=fid,
                quality=85,
                width=48,
                keep_aspect=True,
                bg_color="#112233",
                strip_metadata=True,
            )
            self.assertGreater(len(out_bytes), 20, f"Empty output for {fid}")
            self.assertEqual(info["target_format"], fid)
            self.assertEqual(info["width"], 48)
            self.assertEqual(info["height"], 32)

    def test_svg_input_to_png_and_jpg(self) -> None:
        svg = _make_sample_svg()
        png_bytes, info = convert_image_bytes(svg, target_format="png", width=64, height=64)
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        self.assertEqual((info["width"], info["height"]), (64, 64))

        jpg_bytes, _ = convert_image_bytes(svg, target_format="jpg", quality=90)
        self.assertTrue(jpg_bytes.startswith(b"\xff\xd8\xff"))

    def test_avif_roundtrip_conversion(self) -> None:
        supported_ids = {f["id"] for f in get_supported_formats()}
        if "avif" not in supported_ids:
            self.skipTest("AVIF encoder not available")
        src = _make_sample_png((63, 45), rgba=False)
        avif_bytes, _ = convert_image_bytes(src, target_format="avif", quality=80)
        self.assertGreater(len(avif_bytes), 50)
        png_back, info = convert_image_bytes(avif_bytes, target_format="png")
        self.assertTrue(png_back.startswith(b"\x89PNG"))
        self.assertEqual((info["width"], info["height"]), (63, 45))

    def test_animated_gif_to_webp(self) -> None:
        gif_bytes = _make_animated_gif()
        webp_bytes, info = convert_image_bytes(gif_bytes, target_format="webp", quality=85)
        self.assertTrue(webp_bytes[:4] == b"RIFF" and webp_bytes[8:12] == b"WEBP")
        self.assertTrue(info.get("animated"))


class TestMediaDropAPI(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        return create_app()

    async def asyncSetUp(self) -> None:
        os.environ["ALLOW_PRIVATE_URLS"] = "1"
        await super().asyncSetUp()

        self._tmp_dir = tempfile.TemporaryDirectory(prefix="mediadrop_fixture_")
        self._sample_mp4 = os.path.join(self._tmp_dir.name, "clip.mp4")
        _generate_synthetic_video(self._sample_mp4)
        self._sample_png = _make_sample_png((120, 80), rgba=True)
        self._sample_svg = _make_sample_svg()

        # Spin up a local HTTP fixture server to serve real media & web pages to yt-dlp & image extractor
        fixture_app = web.Application()

        async def serve_mp4(request: web.Request) -> web.StreamResponse:
            return web.FileResponse(self._sample_mp4, headers={"Content-Type": "video/mp4"})

        async def serve_png(request: web.Request) -> web.Response:
            return web.Response(body=self._sample_png, content_type="image/png")

        async def serve_svg(request: web.Request) -> web.Response:
            return web.Response(body=self._sample_svg, content_type="image/svg+xml")

        async def serve_page(request: web.Request) -> web.Response:
            html = (
                "<!doctype html><html><head>"
                "<title>Fixture Gallery Page</title>"
                '<meta property="og:image" content="/photo.png" />'
                "</head><body>"
                '<img src="/photo.png" alt="Hero Photo" />'
                '<img src="/logo.svg" alt="Vector Logo" />'
                "</body></html>"
            )
            return web.Response(text=html, content_type="text/html")

        fixture_app.router.add_get("/video/demo_clip.mp4", serve_mp4)
        fixture_app.router.add_get("/photo.png", serve_png)
        fixture_app.router.add_get("/logo.svg", serve_svg)
        fixture_app.router.add_get("/gallery", serve_page)

        self.fixture_server = TestServer(fixture_app)
        await self.fixture_server.start_server()
        self.fixture_base = str(self.fixture_server.make_url("")).rstrip("/")

    async def asyncTearDown(self) -> None:
        await self.fixture_server.close()
        self._tmp_dir.cleanup()
        await super().asyncTearDown()
        os.environ.pop("ALLOW_PRIVATE_URLS", None)

    async def test_health_and_cors_preflight(self) -> None:
        resp = await self.client.get("/api/health")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")
        data = await resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertTrue(data["engine"]["ffmpeg_available"])
        self.assertGreaterEqual(data["image_format_count"], 15)

        opt = await self.client.options(
            "/api/inspect",
            headers={"Access-Control-Request-Private-Network": "true"},
        )
        self.assertEqual(opt.status, 204)
        self.assertEqual(opt.headers.get("Access-Control-Allow-Private-Network"), "true")

    async def test_static_netlify_drop_frontend_served(self) -> None:
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        html = await resp.text()
        self.assertIn("MediaDrop", html)
        self.assertIn("app.js", html)

        js_resp = await self.client.get("/app.js")
        self.assertEqual(js_resp.status, 200)

    async def test_image_extract_proxy_download_upload_and_batch(self) -> None:
        # 1. Extract from webpage
        ext_resp = await self.client.post("/api/images/extract", json={"url": f"{self.fixture_base}/gallery"})
        self.assertEqual(ext_resp.status, 200)
        ext_data = await ext_resp.json()
        self.assertFalse(ext_data["is_direct"])
        self.assertEqual(len(ext_data["images"]), 2)

        # 2. Extract direct image
        dir_resp = await self.client.post("/api/images/extract", json={"url": f"{self.fixture_base}/photo.png"})
        self.assertEqual(dir_resp.status, 200)
        dir_data = await dir_resp.json()
        self.assertTrue(dir_data["is_direct"])
        self.assertEqual(dir_data["images"][0]["width"], 120)

        # 3. Proxy preview
        prx = await self.client.get("/api/images/proxy", params={"url": f"{self.fixture_base}/photo.png"})
        self.assertEqual(prx.status, 200)
        self.assertEqual(prx.content_type, "image/png")

        # 4. Download & convert URL -> WebP + resize
        dl = await self.client.post(
            "/api/images/download",
            json={
                "url": f"{self.fixture_base}/photo.png",
                "format": "webp",
                "quality": 85,
                "width": 60,
                "keep_aspect": True,
            },
        )
        self.assertEqual(dl.status, 200)
        self.assertEqual(dl.content_type, "image/webp")
        out = await dl.read()
        self.assertTrue(out[:4] == b"RIFF" and out[8:12] == b"WEBP")
        info = json.loads(dl.headers["X-Image-Info"])
        self.assertEqual((info["width"], info["height"]), (60, 40))

        # 5. Multipart upload convert -> ICO
        form = FormData()
        form.add_field("file", self._sample_png, filename="avatar.png", content_type="image/png")
        form.add_field("format", "ico")
        up = await self.client.post("/api/images/convert", data=form)
        self.assertEqual(up.status, 200)
        self.assertEqual(up.content_type, "image/x-icon")
        ico_bytes = await up.read()
        self.assertTrue(ico_bytes.startswith(b"\x00\x00\x01\x00"))

        # 6. Batch convert multiple URLs -> ZIP
        batch = await self.client.post(
            "/api/images/batch",
            json={
                "urls": [f"{self.fixture_base}/photo.png", f"{self.fixture_base}/logo.svg"],
                "format": "jpg",
                "quality": 88,
            },
        )
        self.assertEqual(batch.status, 200)
        self.assertEqual(batch.content_type, "application/zip")
        self.assertEqual(batch.headers.get("X-Batch-Count"), "2")
        zip_bytes = await batch.read()
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 2)
            self.assertTrue(all(n.endswith(".jpg") for n in names))

    async def test_ytdlp_inspect_mp4_video_and_mp3_audio_downloads(self) -> None:
        video_url = f"{self.fixture_base}/video/demo_clip.mp4"

        # 1. Inspect via yt-dlp
        insp = await self.client.post("/api/inspect", json={"url": video_url})
        self.assertEqual(insp.status, 200)
        insp_data = await insp.json()
        self.assertIn("video_qualities", insp_data)
        self.assertIn("audio_bitrates", insp_data)

        # 2. Download MP4 Video via yt-dlp job
        v_start = await self.client.post(
            "/api/download/video",
            json={"url": video_url, "quality": "best", "compat_h264": True},
        )
        self.assertEqual(v_start.status, 202)
        v_job_id = (await v_start.json())["job"]["job_id"]
        v_done = await self._wait_for_job(v_job_id)
        self.assertEqual(v_done["status"], "completed", v_done.get("error"))
        self.assertTrue(v_done["filename"].endswith(".mp4"))

        v_file = await self.client.get(f"/api/jobs/{v_job_id}/file")
        self.assertEqual(v_file.status, 200)
        mp4_bytes = await v_file.read()
        self.assertGreater(len(mp4_bytes), 1000)
        self.assertIn(b"ftyp", mp4_bytes[:64])

        # 3. Download MP3 Audio via yt-dlp + FFmpeg job
        a_start = await self.client.post(
            "/api/download/audio",
            json={
                "url": video_url,
                "bitrate": "192",
                "embed_thumbnail": False,
                "embed_metadata": True,
            },
        )
        self.assertEqual(a_start.status, 202)
        a_job_id = (await a_start.json())["job"]["job_id"]
        a_done = await self._wait_for_job(a_job_id)
        self.assertEqual(a_done["status"], "completed", a_done.get("error"))
        self.assertTrue(a_done["filename"].endswith(".mp3"))

        a_file = await self.client.get(f"/api/jobs/{a_job_id}/file")
        self.assertEqual(a_file.status, 200)
        self.assertEqual(a_file.content_type, "audio/mpeg")
        mp3_bytes = await a_file.read()
        self.assertGreater(len(mp3_bytes), 1000)
        # Valid MP3 begins with ID3 tag or MPEG frame sync (0xFF 0xFB/0xF3/0xF2)
        self.assertTrue(mp3_bytes.startswith(b"ID3") or mp3_bytes[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"))

    async def _wait_for_job(self, job_id: str, timeout: float = 30.0) -> dict:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            resp = await self.client.get(f"/api/jobs/{job_id}")
            self.assertEqual(resp.status, 200)
            job = (await resp.json())["job"]
            if job["status"] in ("completed", "error"):
                return job
            await asyncio.sleep(0.15)
        self.fail(f"Job {job_id} timed out after {timeout}s")


async def _call_asgi(
    method: str,
    path: str,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
    query_string: str = "",
) -> tuple[int, dict[str, str], bytes, int]:
    """Invoke the Vercel ASGI app directly and return (status, headers, body, body_chunks)."""
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "query_string": query_string.encode("latin-1"),
        "headers": raw_headers,
    }
    sent_body = False

    async def receive() -> dict:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    status = 500
    resp_headers: dict[str, str] = {}
    chunks: list[bytes] = []

    async def send(message: dict) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
            for k, v in message.get("headers", []):
                resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            if chunk:
                chunks.append(chunk)

    await vercel_asgi_app(scope, receive, send)
    return status, resp_headers, b"".join(chunks), len(chunks)


class TestVercelServerlessASGI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        os.environ["ALLOW_PRIVATE_URLS"] = "1"
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="mediadrop_vercel_fixture_")
        self._sample_mp4 = os.path.join(self._tmp_dir.name, "clip.mp4")
        _generate_synthetic_video(self._sample_mp4)
        self._sample_png = _make_sample_png((100, 60), rgba=True)

        fixture_app = web.Application()

        async def _serve_mp4(_r: web.Request) -> web.StreamResponse:
            return web.FileResponse(self._sample_mp4, headers={"Content-Type": "video/mp4"})

        async def _serve_png(_r: web.Request) -> web.Response:
            return web.Response(body=self._sample_png, content_type="image/png")

        fixture_app.router.add_get("/video/sample.mp4", _serve_mp4)
        fixture_app.router.add_get("/pic.png", _serve_png)
        self.fixture_server = TestServer(fixture_app)
        await self.fixture_server.start_server()
        self.fixture_base = str(self.fixture_server.make_url("")).rstrip("/")

    async def asyncTearDown(self) -> None:
        await self.fixture_server.close()
        self._tmp_dir.cleanup()
        os.environ.pop("ALLOW_PRIVATE_URLS", None)

    async def test_vercel_health_and_options(self) -> None:
        status, headers, body, _ = await _call_asgi("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), "*")
        data = json.loads(body)
        self.assertTrue(data["serverless"])
        self.assertFalse(data["allow_browser_cookies"])
        self.assertTrue(data["engine"]["ffmpeg_available"])

        opt_status, opt_hdrs, _, _ = await _call_asgi("OPTIONS", "/api/stream/video")
        self.assertEqual(opt_status, 204)
        self.assertIn("POST", opt_hdrs.get("access-control-allow-methods", ""))

    async def test_vercel_stream_mp4_and_mp3(self) -> None:
        video_url = f"{self.fixture_base}/video/sample.mp4"

        # Inspect
        st, _, raw, _ = await _call_asgi(
            "POST",
            "/api/inspect",
            body=json.dumps({"url": video_url}).encode(),
            headers={"content-type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertIn("video_qualities", json.loads(raw))

        # Stream MP4 directly (single stateless serverless request)
        st_v, hdr_v, mp4_bytes, _ = await _call_asgi(
            "POST",
            "/api/stream/video",
            body=json.dumps({"url": video_url, "quality": "best"}).encode(),
            headers={"content-type": "application/json"},
        )
        self.assertEqual(st_v, 200, mp4_bytes[:200])
        self.assertEqual(hdr_v.get("content-type"), "video/mp4")
        self.assertIn(b"ftyp", mp4_bytes[:64])

        # Stream MP3 directly
        st_a, hdr_a, mp3_bytes, _ = await _call_asgi(
            "POST",
            "/api/stream/audio",
            body=json.dumps({"url": video_url, "bitrate": "192", "embed_thumbnail": False}).encode(),
            headers={"content-type": "application/json"},
        )
        self.assertEqual(st_a, 200, mp3_bytes[:200])
        self.assertEqual(hdr_a.get("content-type"), "audio/mpeg")
        self.assertTrue(mp3_bytes.startswith(b"ID3") or mp3_bytes[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"))

        # Reject local browser cookies on serverless
        st_bad, _, err_body, _ = await _call_asgi(
            "POST",
            "/api/inspect",
            body=json.dumps({"url": video_url, "cookies_from_browser": "chrome"}).encode(),
            headers={"content-type": "application/json"},
        )
        self.assertEqual(st_bad, 400)
        self.assertIn("cookies.txt", json.loads(err_body)["error"])

    async def test_vercel_image_download_and_multipart_upload(self) -> None:
        # URL -> WebP
        st, hdrs, out, _ = await _call_asgi(
            "POST",
            "/api/images/download",
            body=json.dumps({"url": f"{self.fixture_base}/pic.png", "format": "webp", "width": 50}).encode(),
            headers={"content-type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("content-type"), "image/webp")
        self.assertTrue(out[:4] == b"RIFF" and out[8:12] == b"WEBP")

        # Multipart upload -> JPG
        boundary = "----MediaDropTestBoundary7MA4YWxkTrZu0gW"
        mp_body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="format"\r\n\r\njpg\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="quality"\r\n\r\n85\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="test.png"\r\n'
            f"Content-Type: image/png\r\n\r\n"
        ).encode("utf-8") + self._sample_png + f"\r\n--{boundary}--\r\n".encode("utf-8")

        st_u, hdr_u, jpg_bytes, _ = await _call_asgi(
            "POST",
            "/api/images/convert",
            body=mp_body,
            headers={"content-type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(st_u, 200, jpg_bytes[:200])
        self.assertEqual(hdr_u.get("content-type"), "image/jpeg")
        self.assertTrue(jpg_bytes.startswith(b"\xff\xd8\xff"))


if __name__ == "__main__":
    unittest.main()
