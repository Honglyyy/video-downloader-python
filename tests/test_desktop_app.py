"""Automated unit & integration tests for MediaDrop Pure Python Desktop App."""

from __future__ import annotations

import asyncio
import http.server
import io
import os
import subprocess
import tempfile
import threading
import unittest
import zipfile

from PIL import Image

from core.desktop_bridge import load_desktop_settings, save_bytes_to_downloads, save_desktop_settings
from core.image_service import (
    batch_convert_urls_to_zip,
    convert_image_bytes,
    extract_images_from_url,
    find_ffmpeg,
    get_supported_formats,
    validate_public_url,
)
from core.media_service import MediaService, get_engine_info


def _make_sample_png(size: tuple[int, int] = (96, 64), rgba: bool = True) -> bytes:
    mode = "RGBA" if rgba else "RGB"
    color = (66, 133, 244, 180) if rgba else (66, 133, 244)
    img = Image.new(mode, size, color)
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
    ffmpeg_exe = find_ffmpeg() or "ffmpeg"
    cmd = [
        ffmpeg_exe,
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


class TestImageCore(unittest.TestCase):
    def test_ssrf_guard_blocks_private_and_non_http(self) -> None:
        old = os.environ.pop("ALLOW_PRIVATE_URLS", None)
        try:
            for bad in [
                "file:///etc/passwd",
                "javascript:alert(1)",
                "http://127.0.0.1:8000/secret",
                "http://localhost/admin",
                "http://169.254.169.254/latest/meta-data/",
            ]:
                with self.assertRaises(ValueError):
                    validate_public_url(bad)
        finally:
            if old is not None:
                os.environ["ALLOW_PRIVATE_URLS"] = old

    def test_convert_to_all_supported_formats(self) -> None:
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
            self.assertEqual((info["width"], info["height"]), (48, 32))

    def test_svg_avif_and_animated_gif(self) -> None:
        svg_png, info = convert_image_bytes(_make_sample_svg(), target_format="png", width=64, height=64)
        self.assertTrue(svg_png.startswith(b"\x89PNG"))
        self.assertEqual((info["width"], info["height"]), (64, 64))

        supported = {f["id"] for f in get_supported_formats()}
        if "avif" in supported:
            av, _ = convert_image_bytes(_make_sample_png((63, 45), rgba=False), target_format="avif", quality=80)
            png_back, b_info = convert_image_bytes(av, target_format="png")
            self.assertTrue(png_back.startswith(b"\x89PNG"))
            self.assertEqual((b_info["width"], b_info["height"]), (63, 45))

        webp_anim, anim_info = convert_image_bytes(_make_animated_gif(), target_format="webp", quality=85)
        self.assertTrue(webp_anim[:4] == b"RIFF" and webp_anim[8:12] == b"WEBP")
        self.assertTrue(anim_info.get("animated"))


class TestDesktopMediaAndSettings(unittest.TestCase):
    def setUp(self) -> None:
        self._old_xdg = os.environ.get("XDG_CONFIG_HOME")
        self._tmp = tempfile.TemporaryDirectory(prefix="mediadrop_core_test_")
        os.environ["XDG_CONFIG_HOME"] = os.path.join(self._tmp.name, "cfg")
        os.environ["ALLOW_PRIVATE_URLS"] = "1"

        self._fixture_dir = os.path.join(self._tmp.name, "fixtures")
        os.makedirs(self._fixture_dir, exist_ok=True)
        _generate_synthetic_video(os.path.join(self._fixture_dir, "demo.mp4"))
        with open(os.path.join(self._fixture_dir, "photo.png"), "wb") as f:
            f.write(_make_sample_png((120, 80), rgba=True))
        with open(os.path.join(self._fixture_dir, "logo.svg"), "wb") as f:
            f.write(_make_sample_svg())
        with open(os.path.join(self._fixture_dir, "gallery.html"), "w", encoding="utf-8") as f:
            f.write(
                '<!doctype html><html><head><title>Fixture</title>'
                '<meta property="og:image" content="/photo.png" /></head>'
                '<body><img src="/photo.png"/><img src="/logo.svg"/></body></html>'
            )

        fixture_dir = self._fixture_dir

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=fixture_dir, **kwargs)

            def log_message(self, format: str, *args) -> None:
                pass

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self._port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        self.base_url = f"http://127.0.0.1:{self._port}"
        self.media = MediaService()

    def tearDown(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._tmp.cleanup()
        os.environ.pop("ALLOW_PRIVATE_URLS", None)
        if self._old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._old_xdg

    def test_settings_and_collision_safe_saves(self) -> None:
        custom_dir = os.path.join(self._tmp.name, "downloads")
        saved_cfg = save_desktop_settings(download_dir=custom_dir, cookies_browser="brave")
        self.assertEqual(saved_cfg["cookies_browser"], "brave")
        reloaded = load_desktop_settings()
        self.assertEqual(reloaded["download_dir"], os.path.realpath(custom_dir))
        self.assertEqual(reloaded["cookies_browser"], "brave")

        r1 = save_bytes_to_downloads(b"abc", "shot.png", dest_folder=custom_dir)
        r2 = save_bytes_to_downloads(b"def", "shot.png", dest_folder=custom_dir)
        self.assertNotEqual(r1["saved_path"], r2["saved_path"])
        self.assertIn("(2)", r2["filename"])

    def test_image_extract_and_batch_zip(self) -> None:
        extracted = asyncio.run(extract_images_from_url(f"{self.base_url}/gallery.html"))
        self.assertEqual(len(extracted["images"]), 2)

        zip_bytes, count, _ = asyncio.run(
            batch_convert_urls_to_zip(
                [f"{self.base_url}/photo.png", f"{self.base_url}/logo.svg"],
                target_format="webp",
            )
        )
        self.assertEqual(count, 2)
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 2)
            self.assertTrue(all(n.endswith(".webp") for n in names))

    def test_direct_mp4_and_mp3_downloads_with_progress(self) -> None:
        engine = get_engine_info()
        self.assertTrue(engine["ffmpeg_available"])

        video_url = f"{self.base_url}/demo.mp4"
        dest_dir = os.path.join(self._tmp.name, "out")
        os.makedirs(dest_dir, exist_ok=True)

        info = self.media.inspect_sync(video_url)
        self.assertIn("video_qualities", info)

        v_progress: list[float] = []
        v_saved = self.media.download_video_direct(
            video_url,
            dest_dir=dest_dir,
            quality="best",
            on_progress=lambda pct, *_: v_progress.append(pct),
        )
        self.assertTrue(os.path.isfile(v_saved["saved_path"]))
        self.assertTrue(v_saved["filename"].endswith(".mp4"))
        self.assertIn(100.0, v_progress)
        with open(v_saved["saved_path"], "rb") as f:
            self.assertIn(b"ftyp", f.read(64))

        a_progress: list[float] = []
        a_saved = self.media.download_audio_direct(
            video_url,
            dest_dir=dest_dir,
            bitrate="192",
            embed_thumbnail=False,
            on_progress=lambda pct, *_: a_progress.append(pct),
        )
        self.assertTrue(os.path.isfile(a_saved["saved_path"]))
        self.assertTrue(a_saved["filename"].endswith(".mp3"))
        self.assertIn(100.0, a_progress)
        with open(a_saved["saved_path"], "rb") as f:
            head = f.read(4)
            self.assertTrue(head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"))


if __name__ == "__main__":
    unittest.main()
