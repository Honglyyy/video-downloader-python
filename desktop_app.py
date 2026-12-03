#!/usr/bin/env python3
"""MediaDrop — Pure Python Cross-Platform Desktop Application (Linux & Windows).

Native wxPython GUI powered by Python yt-dlp, FFmpeg, and Pillow:
  - MP4 Video Downloader (YouTube, Instagram, X, Facebook, TikTok & 1,000+ platforms)
  - MP3 Audio Downloader (320/256/192/128/96 kbps with cover art & ID3 metadata)
  - Universal Image Downloader & 18-Format Converter (URL scraper + local files)
  - Zero web server, zero HTML/CSS/JS — 100% pure Python native desktop app.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import os
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Any

# Support both source execution and PyInstaller frozen bundles
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    ROOT_DIR = Path(sys._MEIPASS)  # type: ignore[attr-defined]
else:
    ROOT_DIR = Path(__file__).resolve().parent

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import wx
import wx.lib.scrolledpanel as scrolled
from PIL import Image, ImageDraw

from core.desktop_bridge import (
    load_desktop_settings,
    open_in_os,
    save_bytes_to_downloads,
    save_desktop_settings,
)
from core.image_service import (
    batch_convert_urls_to_zip,
    convert_image_bytes,
    extract_images_from_url,
    fetch_url_bytes,
    get_supported_formats,
    open_any_image,
    sanitize_filename,
)
from core.media_service import MediaService, get_engine_info

APP_NAME = "MediaDrop"
APP_TITLE = "MediaDrop — Video (MP4), Audio (MP3) & Any-Format Image Downloader"

DEFAULT_VIDEO_QUALITIES = [
    ("best", "Best Available (Auto)"),
    ("2160", "2160p (4K)"),
    ("1440", "1440p (2K)"),
    ("1080", "1080p (HD)"),
    ("720", "720p (HD)"),
    ("480", "480p (SD)"),
    ("360", "360p (SD)"),
]

AUDIO_BITRATES = [
    ("320", "320 kbps — Studio Quality"),
    ("256", "256 kbps — High Quality"),
    ("192", "192 kbps — Recommended"),
    ("128", "128 kbps — Standard"),
    ("96", "96 kbps — Compact"),
]

BROWSER_CHOICES = [
    ("", "None (Public / No Cookies)"),
    ("brave", "Brave"),
    ("firefox", "Firefox"),
    ("chrome", "Google Chrome"),
    ("chromium", "Chromium"),
    ("edge", "Microsoft Edge"),
    ("opera", "Opera"),
    ("vivaldi", "Vivaldi"),
]


def format_bytes(num: int | float | None) -> str:
    if not num or num <= 0:
        return ""
    val = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.0f} {unit}" if (val >= 100 or unit == "B") else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} GB"


def pil_to_wx_bitmap(pil_img: Image.Image, max_size: tuple[int, int]) -> wx.Bitmap:
    """Convert any PIL Image into a crisp aspect-fit wx.Bitmap."""
    copy = pil_img.convert("RGBA")
    copy.thumbnail(max_size, Image.Resampling.LANCZOS)
    w, h = copy.size
    return wx.Bitmap.FromBufferRGBA(w, h, copy.tobytes())


def make_app_icon() -> wx.Icon:
    """Generate a crisp vector-style MediaDrop app icon in memory (Linux & Windows)."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([2, 2, 62, 62], radius=14, fill=(17, 26, 46, 255), outline=(99, 102, 241, 255), width=3)
    draw.line([(32, 14), (32, 40)], fill=(255, 255, 255, 255), width=5)
    draw.line([(21, 30), (32, 41), (43, 30)], fill=(6, 182, 212, 255), width=5)
    draw.line([(16, 50), (48, 50)], fill=(16, 185, 129, 255), width=5)
    bmp = wx.Bitmap.FromBufferRGBA(64, 64, img.tobytes())
    icon = wx.Icon()
    icon.CopyFromBitmap(bmp)
    return icon


def read_clipboard_text() -> str:
    text = ""
    if wx.TheClipboard.Open():
        try:
            if wx.TheClipboard.IsSupported(wx.DataFormat(wx.DF_UNICODETEXT)):
                data = wx.TextDataObject()
                if wx.TheClipboard.GetData(data):
                    text = data.GetText().strip()
        finally:
            wx.TheClipboard.Close()
    return text


class MediaDropFrame(wx.Frame):
    def __init__(self) -> None:
        super().__init__(None, title=APP_TITLE, size=(1040, 820))
        self.SetMinSize((820, 620))
        self.SetIcon(make_app_icon())

        # Core state
        self.media_service = MediaService()
        self.settings = load_desktop_settings()
        self.engine_info = get_engine_info()
        self.image_formats = get_supported_formats()

        self.cookies_txt: str | None = None
        self.cookies_filename: str = ""
        self.inspected_media: dict[str, Any] | None = None
        self.video_quality_items: list[tuple[str, str]] = list(DEFAULT_VIDEO_QUALITIES)

        self.last_video_path: str = ""
        self.last_audio_path: str = ""
        self.last_image_path: str = ""

        # Image tab state
        self.extracted_images: list[dict[str, Any]] = []
        self.local_image_paths: list[str] = []

        self._build_ui()
        self.Centre()

        self.Bind(wx.EVT_CLOSE, self._on_close)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root_panel = wx.Panel(self)
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        # 1. Header Banner
        main_sizer.Add(self._build_header(root_panel), 0, wx.EXPAND | wx.ALL, 12)

        # 2. Global Settings Bar (Download Folder + Optional Cookies)
        main_sizer.Add(self._build_global_bar(root_panel), 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        # 3. Main 3-Tab Notebook
        self.notebook = wx.Notebook(root_panel)
        self.video_tab = self._build_video_tab(self.notebook)
        self.audio_tab = self._build_audio_tab(self.notebook)
        self.image_tab = self._build_image_tab(self.notebook)

        self.notebook.AddPage(self.video_tab, "  MP4 Video  ")
        self.notebook.AddPage(self.audio_tab, "  MP3 Audio  ")
        self.notebook.AddPage(self.image_tab, "  Image Downloader & Converter  ")
        main_sizer.Add(self.notebook, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        root_panel.SetSizer(main_sizer)

        # Native Status Bar
        self.CreateStatusBar(2)
        self.SetStatusWidths([-3, -2])
        self.SetStatusText("Ready — Paste any video, audio, or image URL to begin.", 0)
        ffmpeg_tag = f"FFmpeg {self.engine_info['ffmpeg_version']}" if self.engine_info["ffmpeg_available"] else "FFmpeg Missing"
        self.SetStatusText(
            f"yt-dlp {self.engine_info['yt_dlp_version']}  |  {ffmpeg_tag}  |  {len(self.image_formats)} Image Formats",
            1,
        )

    def _build_header(self, parent: wx.Window) -> wx.Sizer:
        row = wx.BoxSizer(wx.HORIZONTAL)

        left = wx.BoxSizer(wx.VERTICAL)
        title = wx.StaticText(parent, label="MediaDrop")
        font = title.GetFont()
        font.SetPointSize(font.GetPointSize() + 7)
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(font)

        subtitle = wx.StaticText(
            parent,
            label="Universal MP4 Video & MP3 Audio Downloader (YouTube, Instagram, X, Facebook, 1,000+ sites) + Any-Format Image Converter",
        )
        sub_font = subtitle.GetFont()
        sub_font.SetPointSize(max(8, sub_font.GetPointSize() - 1))
        subtitle.SetFont(sub_font)
        left.Add(title, 0, wx.BOTTOM, 2)
        left.Add(subtitle, 0)

        row.Add(left, 1, wx.ALIGN_CENTER_VERTICAL)

        os_badge = wx.StaticText(parent, label=f"Native {self.settings['os']} Desktop App")
        badge_font = os_badge.GetFont()
        badge_font.SetWeight(wx.FONTWEIGHT_BOLD)
        os_badge.SetFont(badge_font)
        row.Add(os_badge, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 12)
        return row

    def _build_global_bar(self, parent: wx.Window) -> wx.StaticBoxSizer:
        box = wx.StaticBox(parent, label="Download Folder & Optional Platform Cookies")
        sizer = wx.StaticBoxSizer(box, wx.VERTICAL)

        # Row 1: Save Folder
        folder_row = wx.BoxSizer(wx.HORIZONTAL)
        folder_lbl = wx.StaticText(box, label="Save Folder:")
        folder_lbl.SetMinSize((95, -1))
        self.folder_txt = wx.TextCtrl(box, value=self.settings["download_dir"], style=wx.TE_READONLY)
        browse_btn = wx.Button(box, label="Browse...")
        open_dir_btn = wx.Button(box, label="Open Folder")

        browse_btn.Bind(wx.EVT_BUTTON, self._on_browse_folder)
        open_dir_btn.Bind(wx.EVT_BUTTON, lambda _e: self._safe_open(self.settings["download_dir"], False))

        folder_row.Add(folder_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        folder_row.Add(self.folder_txt, 1, wx.EXPAND | wx.RIGHT, 8)
        folder_row.Add(browse_btn, 0, wx.RIGHT, 6)
        folder_row.Add(open_dir_btn, 0)
        sizer.Add(folder_row, 0, wx.EXPAND | wx.ALL, 6)

        # Row 2: Optional Cookies (Browser session or cookies.txt)
        auth_row = wx.BoxSizer(wx.HORIZONTAL)
        auth_lbl = wx.StaticText(box, label="Cookies (Opt.):")
        auth_lbl.SetMinSize((95, -1))

        self.browser_choice = wx.Choice(box, choices=[lbl for _, lbl in BROWSER_CHOICES])
        saved_browser = self.settings.get("cookies_browser", "")
        sel_idx = next((i for i, (code, _) in enumerate(BROWSER_CHOICES) if code == saved_browser), 0)
        self.browser_choice.SetSelection(sel_idx)
        self.browser_choice.Bind(wx.EVT_CHOICE, self._on_browser_cookie_changed)

        self.load_cookies_btn = wx.Button(box, label="Load cookies.txt...")
        self.clear_cookies_btn = wx.Button(box, label="Clear")
        self.cookies_status_lbl = wx.StaticText(box, label="No cookies.txt loaded")

        self.load_cookies_btn.Bind(wx.EVT_BUTTON, self._on_load_cookies_file)
        self.clear_cookies_btn.Bind(wx.EVT_BUTTON, self._on_clear_cookies)

        auth_row.Add(auth_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        auth_row.Add(self.browser_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        auth_row.Add(self.load_cookies_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        auth_row.Add(self.clear_cookies_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        auth_row.Add(self.cookies_status_lbl, 1, wx.ALIGN_CENTER_VERTICAL)
        sizer.Add(auth_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        return sizer

    # ------------------------------------------------------------------
    # Tab 1: MP4 Video Downloader
    # ------------------------------------------------------------------
    def _build_video_tab(self, parent: wx.Window) -> wx.Panel:
        panel = scrolled.ScrolledPanel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)

        # URL Row
        url_row = wx.BoxSizer(wx.HORIZONTAL)
        url_row.Add(wx.StaticText(panel, label="Video URL:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.video_url_input = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
        self.video_url_input.SetHint("Paste YouTube, Instagram, X, Facebook, TikTok, Vimeo, or any video link...")
        self.video_url_input.Bind(wx.EVT_TEXT_ENTER, lambda _e: self._start_inspect("video"))
        self.video_url_input.Bind(wx.EVT_TEXT, self._on_video_url_changed)

        paste_btn = wx.Button(panel, label="Paste")
        paste_btn.Bind(wx.EVT_BUTTON, lambda _e: self._paste_into(self.video_url_input))
        self.video_inspect_btn = wx.Button(panel, label="Fetch Info")
        self.video_inspect_btn.Bind(wx.EVT_BUTTON, lambda _e: self._start_inspect("video"))

        url_row.Add(self.video_url_input, 1, wx.EXPAND | wx.RIGHT, 6)
        url_row.Add(paste_btn, 0, wx.RIGHT, 6)
        url_row.Add(self.video_inspect_btn, 0)
        sizer.Add(url_row, 0, wx.EXPAND | wx.ALL, 12)

        # Preview Card
        prev_box = wx.StaticBox(panel, label="Media Preview")
        prev_sizer = wx.StaticBoxSizer(prev_box, wx.HORIZONTAL)

        self.video_thumb_bmp = wx.StaticBitmap(prev_box, bitmap=self._placeholder_bitmap(200, 112, "No Preview"))
        prev_sizer.Add(self.video_thumb_bmp, 0, wx.ALL, 8)

        info_col = wx.BoxSizer(wx.VERTICAL)
        self.video_title_lbl = wx.StaticText(prev_box, label="Paste a link and click 'Fetch Info' (or download directly)")
        tf = self.video_title_lbl.GetFont()
        tf.SetWeight(wx.FONTWEIGHT_BOLD)
        self.video_title_lbl.SetFont(tf)

        self.video_meta_lbl = wx.StaticText(prev_box, label="Supports YouTube, Instagram, X/Twitter, Facebook, TikTok, Reddit, Vimeo & 1,000+ sites")
        self.grab_thumb_btn = wx.Button(prev_box, label="Send Thumbnail to Image Converter")
        self.grab_thumb_btn.Disable()
        self.grab_thumb_btn.Bind(wx.EVT_BUTTON, self._on_grab_thumbnail)

        info_col.Add(self.video_title_lbl, 0, wx.EXPAND | wx.BOTTOM, 6)
        info_col.Add(self.video_meta_lbl, 0, wx.EXPAND | wx.BOTTOM, 10)
        info_col.Add(self.grab_thumb_btn, 0)
        prev_sizer.Add(info_col, 1, wx.EXPAND | wx.ALL, 8)
        sizer.Add(prev_sizer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        # Options Box
        opt_box = wx.StaticBox(panel, label="MP4 Download Settings")
        opt_sizer = wx.StaticBoxSizer(opt_box, wx.VERTICAL)

        row1 = wx.BoxSizer(wx.HORIZONTAL)
        row1.Add(wx.StaticText(opt_box, label="Resolution:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.video_quality_choice = wx.Choice(opt_box, choices=[lbl for _, lbl in self.video_quality_items])
        self.video_quality_choice.SetSelection(0)
        self.video_h264_chk = wx.CheckBox(opt_box, label="Universal H.264 / AAC MP4 (best device compatibility)")
        self.video_h264_chk.SetValue(True)

        row1.Add(self.video_quality_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 18)
        row1.Add(self.video_h264_chk, 0, wx.ALIGN_CENTER_VERTICAL)
        opt_sizer.Add(row1, 0, wx.EXPAND | wx.ALL, 8)

        row2 = wx.BoxSizer(wx.HORIZONTAL)
        row2.Add(wx.StaticText(opt_box, label="Optional Trim:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.video_start_input = wx.TextCtrl(opt_box, size=(120, -1))
        self.video_start_input.SetHint("Start (00:10)")
        row2.Add(self.video_start_input, 0, wx.RIGHT, 8)
        row2.Add(wx.StaticText(opt_box, label="to"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.video_end_input = wx.TextCtrl(opt_box, size=(120, -1))
        self.video_end_input.SetHint("End (01:30)")
        row2.Add(self.video_end_input, 0, wx.RIGHT, 12)
        row2.Add(wx.StaticText(opt_box, label="(Leave blank for full video)"), 0, wx.ALIGN_CENTER_VERTICAL)
        opt_sizer.Add(row2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        sizer.Add(opt_sizer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        # Primary CTA
        self.video_download_btn = wx.Button(panel, label="Download MP4 Video", size=(-1, 42))
        bf = self.video_download_btn.GetFont()
        bf.SetPointSize(bf.GetPointSize() + 1)
        bf.SetWeight(wx.FONTWEIGHT_BOLD)
        self.video_download_btn.SetFont(bf)
        self.video_download_btn.Bind(wx.EVT_BUTTON, self._on_download_video)
        sizer.Add(self.video_download_btn, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        # Progress Section
        prog_box = wx.StaticBox(panel, label="Download Progress")
        prog_sizer = wx.StaticBoxSizer(prog_box, wx.VERTICAL)
        self.video_stage_lbl = wx.StaticText(prog_box, label="Idle")
        self.video_gauge = wx.Gauge(prog_box, range=100, style=wx.GA_HORIZONTAL | wx.GA_SMOOTH)

        bot_row = wx.BoxSizer(wx.HORIZONTAL)
        self.video_stats_lbl = wx.StaticText(prog_box, label="")
        self.video_open_file_btn = wx.Button(prog_box, label="Open Video")
        self.video_open_folder_btn = wx.Button(prog_box, label="Show in Folder")
        self.video_open_file_btn.Disable()
        self.video_open_folder_btn.Disable()
        self.video_open_file_btn.Bind(wx.EVT_BUTTON, lambda _e: self._safe_open(self.last_video_path, False))
        self.video_open_folder_btn.Bind(wx.EVT_BUTTON, lambda _e: self._safe_open(self.last_video_path, True))

        bot_row.Add(self.video_stats_lbl, 1, wx.ALIGN_CENTER_VERTICAL)
        bot_row.Add(self.video_open_file_btn, 0, wx.RIGHT, 6)
        bot_row.Add(self.video_open_folder_btn, 0)

        prog_sizer.Add(self.video_stage_lbl, 0, wx.EXPAND | wx.ALL, 6)
        prog_sizer.Add(self.video_gauge, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        prog_sizer.Add(bot_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        sizer.Add(prog_sizer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        panel.SetSizer(sizer)
        panel.SetupScrolling(scroll_x=False, scroll_y=True)
        return panel

    # ------------------------------------------------------------------
    # Tab 2: MP3 Audio Downloader
    # ------------------------------------------------------------------
    def _build_audio_tab(self, parent: wx.Window) -> wx.Panel:
        panel = scrolled.ScrolledPanel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)

        # URL Row
        url_row = wx.BoxSizer(wx.HORIZONTAL)
        url_row.Add(wx.StaticText(panel, label="Audio / Video URL:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.audio_url_input = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
        self.audio_url_input.SetHint("Paste any YouTube, SoundCloud, Instagram, X, Facebook, or video URL...")
        self.audio_url_input.Bind(wx.EVT_TEXT_ENTER, lambda _e: self._start_inspect("audio"))
        self.audio_url_input.Bind(wx.EVT_TEXT, self._on_audio_url_changed)

        paste_btn = wx.Button(panel, label="Paste")
        paste_btn.Bind(wx.EVT_BUTTON, lambda _e: self._paste_into(self.audio_url_input))
        self.audio_inspect_btn = wx.Button(panel, label="Fetch Info")
        self.audio_inspect_btn.Bind(wx.EVT_BUTTON, lambda _e: self._start_inspect("audio"))

        url_row.Add(self.audio_url_input, 1, wx.EXPAND | wx.RIGHT, 6)
        url_row.Add(paste_btn, 0, wx.RIGHT, 6)
        url_row.Add(self.audio_inspect_btn, 0)
        sizer.Add(url_row, 0, wx.EXPAND | wx.ALL, 12)

        # Track Info Preview
        info_box = wx.StaticBox(panel, label="Track Info")
        info_sizer = wx.StaticBoxSizer(info_box, wx.VERTICAL)
        self.audio_title_lbl = wx.StaticText(info_box, label="Extract high-quality MP3 audio from any video or music link")
        tf = self.audio_title_lbl.GetFont()
        tf.SetWeight(wx.FONTWEIGHT_BOLD)
        self.audio_title_lbl.SetFont(tf)
        self.audio_meta_lbl = wx.StaticText(info_box, label="Encoded with FFmpeg LAME MP3 + automatic ID3 tags & album art")
        info_sizer.Add(self.audio_title_lbl, 0, wx.EXPAND | wx.ALL, 6)
        info_sizer.Add(self.audio_meta_lbl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        sizer.Add(info_sizer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        # MP3 Options Box
        opt_box = wx.StaticBox(panel, label="MP3 Extraction Settings")
        opt_sizer = wx.StaticBoxSizer(opt_box, wx.VERTICAL)

        row1 = wx.BoxSizer(wx.HORIZONTAL)
        row1.Add(wx.StaticText(opt_box, label="MP3 Bitrate:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.audio_bitrate_choice = wx.Choice(opt_box, choices=[lbl for _, lbl in AUDIO_BITRATES])
        self.audio_bitrate_choice.SetSelection(2)  # 192 kbps default

        self.audio_thumb_chk = wx.CheckBox(opt_box, label="Embed Album Cover Art")
        self.audio_thumb_chk.SetValue(True)
        self.audio_meta_chk = wx.CheckBox(opt_box, label="Embed Title & Artist ID3 Tags")
        self.audio_meta_chk.SetValue(True)

        row1.Add(self.audio_bitrate_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 18)
        row1.Add(self.audio_thumb_chk, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 14)
        row1.Add(self.audio_meta_chk, 0, wx.ALIGN_CENTER_VERTICAL)
        opt_sizer.Add(row1, 0, wx.EXPAND | wx.ALL, 8)

        row2 = wx.BoxSizer(wx.HORIZONTAL)
        row2.Add(wx.StaticText(opt_box, label="Optional Trim:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.audio_start_input = wx.TextCtrl(opt_box, size=(120, -1))
        self.audio_start_input.SetHint("Start (00:30)")
        row2.Add(self.audio_start_input, 0, wx.RIGHT, 8)
        row2.Add(wx.StaticText(opt_box, label="to"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.audio_end_input = wx.TextCtrl(opt_box, size=(120, -1))
        self.audio_end_input.SetHint("End (02:15)")
        row2.Add(self.audio_end_input, 0, wx.RIGHT, 12)
        row2.Add(wx.StaticText(opt_box, label="(Leave blank for full audio track)"), 0, wx.ALIGN_CENTER_VERTICAL)
        opt_sizer.Add(row2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        sizer.Add(opt_sizer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        # Primary CTA
        self.audio_download_btn = wx.Button(panel, label="Extract & Download MP3", size=(-1, 42))
        bf = self.audio_download_btn.GetFont()
        bf.SetPointSize(bf.GetPointSize() + 1)
        bf.SetWeight(wx.FONTWEIGHT_BOLD)
        self.audio_download_btn.SetFont(bf)
        self.audio_download_btn.Bind(wx.EVT_BUTTON, self._on_download_audio)
        sizer.Add(self.audio_download_btn, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        # Progress Section
        prog_box = wx.StaticBox(panel, label="Extraction Progress")
        prog_sizer = wx.StaticBoxSizer(prog_box, wx.VERTICAL)
        self.audio_stage_lbl = wx.StaticText(prog_box, label="Idle")
        self.audio_gauge = wx.Gauge(prog_box, range=100, style=wx.GA_HORIZONTAL | wx.GA_SMOOTH)

        bot_row = wx.BoxSizer(wx.HORIZONTAL)
        self.audio_stats_lbl = wx.StaticText(prog_box, label="")
        self.audio_open_file_btn = wx.Button(prog_box, label="Play MP3")
        self.audio_open_folder_btn = wx.Button(prog_box, label="Show in Folder")
        self.audio_open_file_btn.Disable()
        self.audio_open_folder_btn.Disable()
        self.audio_open_file_btn.Bind(wx.EVT_BUTTON, lambda _e: self._safe_open(self.last_audio_path, False))
        self.audio_open_folder_btn.Bind(wx.EVT_BUTTON, lambda _e: self._safe_open(self.last_audio_path, True))

        bot_row.Add(self.audio_stats_lbl, 1, wx.ALIGN_CENTER_VERTICAL)
        bot_row.Add(self.audio_open_file_btn, 0, wx.RIGHT, 6)
        bot_row.Add(self.audio_open_folder_btn, 0)

        prog_sizer.Add(self.audio_stage_lbl, 0, wx.EXPAND | wx.ALL, 6)
        prog_sizer.Add(self.audio_gauge, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        prog_sizer.Add(bot_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        sizer.Add(prog_sizer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        panel.SetSizer(sizer)
        panel.SetupScrolling(scroll_x=False, scroll_y=True)
        return panel

    # ------------------------------------------------------------------
    # Tab 3: Universal Image Downloader & 18-Format Converter
    # ------------------------------------------------------------------
    def _build_image_tab(self, parent: wx.Window) -> wx.Panel:
        panel = scrolled.ScrolledPanel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)

        # Source Selector
        top_row = wx.BoxSizer(wx.HORIZONTAL)
        self.img_source_radio = wx.RadioBox(
            panel,
            label="Image Source",
            choices=["Download from URL (Image or Webpage/Social)", "Convert Local Image Files"],
            majorDimension=2,
            style=wx.RA_SPECIFY_COLS,
        )
        self.img_source_radio.Bind(wx.EVT_RADIOBOX, self._on_image_source_switched)
        top_row.Add(self.img_source_radio, 1, wx.EXPAND)
        sizer.Add(top_row, 0, wx.EXPAND | wx.ALL, 10)

        # Middle split: Source Picker (left) + Live Preview (right)
        mid_row = wx.BoxSizer(wx.HORIZONTAL)

        source_col = wx.BoxSizer(wx.VERTICAL)

        # URL Source Panel
        self.img_url_panel = wx.Panel(panel)
        url_col = wx.BoxSizer(wx.VERTICAL)
        u_row = wx.BoxSizer(wx.HORIZONTAL)
        self.img_url_input = wx.TextCtrl(self.img_url_panel, style=wx.TE_PROCESS_ENTER)
        self.img_url_input.SetHint("Paste image URL (.webp/.png/.jpg/.svg) OR YouTube/X/Instagram/article link")
        self.img_url_input.Bind(wx.EVT_TEXT_ENTER, lambda _e: self._on_fetch_images(None))
        img_paste_btn = wx.Button(self.img_url_panel, label="Paste")
        img_paste_btn.Bind(wx.EVT_BUTTON, lambda _e: self._paste_into(self.img_url_input))
        self.img_fetch_btn = wx.Button(self.img_url_panel, label="Fetch Images")
        self.img_fetch_btn.Bind(wx.EVT_BUTTON, self._on_fetch_images)

        u_row.Add(self.img_url_input, 1, wx.EXPAND | wx.RIGHT, 6)
        u_row.Add(img_paste_btn, 0, wx.RIGHT, 6)
        u_row.Add(self.img_fetch_btn, 0)
        url_col.Add(u_row, 0, wx.EXPAND | wx.BOTTOM, 6)

        self.img_checklist = wx.CheckListBox(self.img_url_panel, size=(-1, 130))
        self.img_checklist.Bind(wx.EVT_LISTBOX, self._on_extracted_image_selected)
        url_col.Add(self.img_checklist, 1, wx.EXPAND | wx.BOTTOM, 6)

        sel_row = wx.BoxSizer(wx.HORIZONTAL)
        sel_all_btn = wx.Button(self.img_url_panel, label="Select All")
        sel_none_btn = wx.Button(self.img_url_panel, label="Unselect All")
        self.img_zip_chk = wx.CheckBox(self.img_url_panel, label="Bundle multiple into .ZIP")
        sel_all_btn.Bind(wx.EVT_BUTTON, lambda _e: self._set_all_checked(True))
        sel_none_btn.Bind(wx.EVT_BUTTON, lambda _e: self._set_all_checked(False))
        sel_row.Add(sel_all_btn, 0, wx.RIGHT, 6)
        sel_row.Add(sel_none_btn, 0, wx.RIGHT, 12)
        sel_row.Add(self.img_zip_chk, 0, wx.ALIGN_CENTER_VERTICAL)
        url_col.Add(sel_row, 0)
        self.img_url_panel.SetSizer(url_col)

        # Local Files Source Panel
        self.img_local_panel = wx.Panel(panel)
        loc_col = wx.BoxSizer(wx.VERTICAL)
        l_row = wx.BoxSizer(wx.HORIZONTAL)
        add_files_btn = wx.Button(self.img_local_panel, label="Add Local Image Files...")
        clear_files_btn = wx.Button(self.img_local_panel, label="Clear Files")
        add_files_btn.Bind(wx.EVT_BUTTON, self._on_add_local_images)
        clear_files_btn.Bind(wx.EVT_BUTTON, self._on_clear_local_images)
        l_row.Add(add_files_btn, 0, wx.RIGHT, 6)
        l_row.Add(clear_files_btn, 0)
        loc_col.Add(l_row, 0, wx.BOTTOM, 6)

        self.local_files_list = wx.ListBox(self.img_local_panel, size=(-1, 155))
        self.local_files_list.Bind(wx.EVT_LISTBOX, self._on_local_image_selected)
        loc_col.Add(self.local_files_list, 1, wx.EXPAND)
        self.img_local_panel.SetSizer(loc_col)
        self.img_local_panel.Hide()

        source_col.Add(self.img_url_panel, 1, wx.EXPAND)
        source_col.Add(self.img_local_panel, 1, wx.EXPAND)
        mid_row.Add(source_col, 1, wx.EXPAND | wx.RIGHT, 10)

        # Right Preview Box
        prev_box = wx.StaticBox(panel, label="Image Preview")
        prev_sizer = wx.StaticBoxSizer(prev_box, wx.VERTICAL)
        self.img_preview_bmp = wx.StaticBitmap(prev_box, bitmap=self._placeholder_bitmap(210, 145, "Preview"))
        self.img_preview_info = wx.StaticText(prev_box, label="Select an image to preview")
        prev_sizer.Add(self.img_preview_bmp, 1, wx.ALIGN_CENTER | wx.ALL, 6)
        prev_sizer.Add(self.img_preview_info, 0, wx.ALIGN_CENTER | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        mid_row.Add(prev_sizer, 0, wx.EXPAND)

        sizer.Add(mid_row, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Conversion Settings Box
        conv_box = wx.StaticBox(panel, label="Universal Any-Format Conversion Settings")
        conv_sizer = wx.StaticBoxSizer(conv_box, wx.VERTICAL)

        c_row1 = wx.BoxSizer(wx.HORIZONTAL)
        c_row1.Add(wx.StaticText(conv_box, label="Target Format:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        fmt_labels = [f"[{f['category']}] {f['label']} (.{f['ext']})" for f in self.image_formats]
        self.img_format_choice = wx.Choice(conv_box, choices=fmt_labels)
        self.img_format_choice.SetSelection(0)
        self.img_format_choice.Bind(wx.EVT_CHOICE, self._on_format_changed)

        self.img_format_desc_lbl = wx.StaticText(
            conv_box,
            label=self.image_formats[0]["description"] if self.image_formats else "",
        )
        c_row1.Add(self.img_format_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        c_row1.Add(self.img_format_desc_lbl, 1, wx.ALIGN_CENTER_VERTICAL)
        conv_sizer.Add(c_row1, 0, wx.EXPAND | wx.ALL, 6)

        c_row2 = wx.BoxSizer(wx.HORIZONTAL)
        c_row2.Add(wx.StaticText(conv_box, label="Quality:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.img_quality_slider = wx.Slider(conv_box, value=92, minValue=1, maxValue=100, size=(150, -1))
        self.img_quality_val_lbl = wx.StaticText(conv_box, label="92%")
        self.img_quality_slider.Bind(
            wx.EVT_SLIDER,
            lambda _e: self.img_quality_val_lbl.SetLabel(f"{self.img_quality_slider.GetValue()}%"),
        )

        c_row2.Add(self.img_quality_slider, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        c_row2.Add(self.img_quality_val_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 16)

        c_row2.Add(wx.StaticText(conv_box, label="Resize (px):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.img_width_input = wx.TextCtrl(conv_box, size=(76, -1))
        self.img_width_input.SetHint("W")
        self.img_height_input = wx.TextCtrl(conv_box, size=(76, -1))
        self.img_height_input.SetHint("H")
        self.img_aspect_chk = wx.CheckBox(conv_box, label="Keep aspect")
        self.img_aspect_chk.SetValue(True)

        c_row2.Add(self.img_width_input, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        c_row2.Add(wx.StaticText(conv_box, label="×"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        c_row2.Add(self.img_height_input, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        c_row2.Add(self.img_aspect_chk, 0, wx.ALIGN_CENTER_VERTICAL)
        conv_sizer.Add(c_row2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        c_row3 = wx.BoxSizer(wx.HORIZONTAL)
        c_row3.Add(wx.StaticText(conv_box, label="Alpha Fill Color:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.img_bg_picker = wx.ColourPickerCtrl(conv_box, colour=wx.Colour(255, 255, 255))
        self.img_strip_meta_chk = wx.CheckBox(conv_box, label="Strip EXIF metadata (privacy)")
        self.img_strip_meta_chk.SetValue(True)

        c_row3.Add(self.img_bg_picker, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 18)
        c_row3.Add(self.img_strip_meta_chk, 0, wx.ALIGN_CENTER_VERTICAL)
        conv_sizer.Add(c_row3, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        sizer.Add(conv_sizer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Convert Action + Result Row
        act_row = wx.BoxSizer(wx.HORIZONTAL)
        self.img_convert_btn = wx.Button(panel, label="Download & Convert Image(s)", size=(-1, 40))
        bf = self.img_convert_btn.GetFont()
        bf.SetPointSize(bf.GetPointSize() + 1)
        bf.SetWeight(wx.FONTWEIGHT_BOLD)
        self.img_convert_btn.SetFont(bf)
        self.img_convert_btn.Bind(wx.EVT_BUTTON, self._on_convert_images)

        self.img_open_file_btn = wx.Button(panel, label="Open File", size=(-1, 40))
        self.img_open_folder_btn = wx.Button(panel, label="Show in Folder", size=(-1, 40))
        self.img_open_file_btn.Disable()
        self.img_open_folder_btn.Disable()
        self.img_open_file_btn.Bind(wx.EVT_BUTTON, lambda _e: self._safe_open(self.last_image_path, False))
        self.img_open_folder_btn.Bind(wx.EVT_BUTTON, lambda _e: self._safe_open(self.last_image_path, True))

        act_row.Add(self.img_convert_btn, 1, wx.EXPAND | wx.RIGHT, 8)
        act_row.Add(self.img_open_file_btn, 0, wx.RIGHT, 6)
        act_row.Add(self.img_open_folder_btn, 0)
        sizer.Add(act_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        self.img_result_lbl = wx.StaticText(panel, label="Ready — supports 18 formats (PNG, JPG, WebP, AVIF, JXL, GIF, TIFF, BMP, ICO, ICNS, PDF, SVG, QOI, TGA...)")
        sizer.Add(self.img_result_lbl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        panel.SetSizer(sizer)
        panel.SetupScrolling(scroll_x=False, scroll_y=True)
        return panel

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _placeholder_bitmap(self, w: int, h: int, text: str) -> wx.Bitmap:
        img = Image.new("RGBA", (w, h), (30, 41, 59, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([1, 1, w - 2, h - 2], outline=(71, 85, 105, 255), width=2)
        draw.text((w // 2 - len(text) * 3, h // 2 - 6), text, fill=(148, 163, 184, 255))
        return wx.Bitmap.FromBufferRGBA(w, h, img.tobytes())

    def _get_auth_kwargs(self) -> dict[str, Any]:
        if self.cookies_txt:
            return {"cookies_txt": self.cookies_txt, "cookies_from_browser": None}
        idx = self.browser_choice.GetSelection()
        browser = BROWSER_CHOICES[idx][0] if 0 <= idx < len(BROWSER_CHOICES) else ""
        return {"cookies_from_browser": browser or None, "cookies_txt": None}

    def _paste_into(self, ctrl: wx.TextCtrl) -> None:
        txt = read_clipboard_text()
        if txt:
            ctrl.SetValue(txt)
            ctrl.SetInsertionPointEnd()
        else:
            self.SetStatusText("Clipboard is empty.", 0)

    def _safe_open(self, path: str, reveal: bool) -> None:
        try:
            open_in_os(path, reveal_folder=reveal)
        except Exception as exc:
            wx.MessageBox(str(exc), "Could Not Open Path", wx.OK | wx.ICON_ERROR, self)

    def _run_bg(self, fn: Any) -> None:
        threading.Thread(target=fn, daemon=True).start()

    # ------------------------------------------------------------------
    # Global Bar Handlers
    # ------------------------------------------------------------------
    def _on_browse_folder(self, _event: wx.Event) -> None:
        with wx.DirDialog(
            self,
            "Choose MediaDrop Download Folder",
            defaultPath=self.settings["download_dir"],
            style=wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST,
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                chosen = dlg.GetPath()
                self.settings = save_desktop_settings(download_dir=chosen)
                self.folder_txt.SetValue(self.settings["download_dir"])
                self.SetStatusText(f"Download folder updated: {self.settings['download_dir']}", 0)

    def _on_browser_cookie_changed(self, _event: wx.Event) -> None:
        idx = self.browser_choice.GetSelection()
        code = BROWSER_CHOICES[idx][0] if 0 <= idx < len(BROWSER_CHOICES) else ""
        self.settings = save_desktop_settings(cookies_browser=code)
        if code:
            self.SetStatusText(f"Using {code} browser cookies for yt-dlp.", 0)
        else:
            self.SetStatusText("Using public (cookie-free) yt-dlp mode.", 0)

    def _on_load_cookies_file(self, _event: wx.Event) -> None:
        with wx.FileDialog(
            self,
            "Select Netscape cookies.txt file",
            wildcard="Cookies text files (*.txt)|*.txt|All files (*.*)|*.*",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                path = Path(dlg.GetPath())
                try:
                    content = path.read_text(encoding="utf-8", errors="replace").strip()
                    if not content:
                        raise ValueError("Selected cookies.txt file is empty.")
                    self.cookies_txt = content
                    self.cookies_filename = path.name
                    self.cookies_status_lbl.SetLabel(f"Loaded: {path.name}")
                    self.SetStatusText(f"Loaded cookies file: {path.name}", 0)
                except Exception as exc:
                    wx.MessageBox(str(exc), "Failed to Load Cookies", wx.OK | wx.ICON_ERROR, self)

    def _on_clear_cookies(self, _event: wx.Event) -> None:
        self.cookies_txt = None
        self.cookies_filename = ""
        self.browser_choice.SetSelection(0)
        self.settings = save_desktop_settings(cookies_browser="")
        self.cookies_status_lbl.SetLabel("No cookies.txt loaded")
        self.SetStatusText("Cleared cookies settings.", 0)

    # ------------------------------------------------------------------
    # Video / Audio Sync & Inspect
    # ------------------------------------------------------------------
    def _on_video_url_changed(self, _event: wx.Event) -> None:
        val = self.video_url_input.GetValue()
        if self.audio_url_input.GetValue() != val:
            self.audio_url_input.ChangeValue(val)

    def _on_audio_url_changed(self, _event: wx.Event) -> None:
        val = self.audio_url_input.GetValue()
        if self.video_url_input.GetValue() != val:
            self.video_url_input.ChangeValue(val)

    def _start_inspect(self, source_tab: str) -> None:
        url = (self.video_url_input.GetValue() if source_tab == "video" else self.audio_url_input.GetValue()).strip()
        if not url:
            wx.MessageBox("Please paste a valid video or audio URL first.", "Missing URL", wx.OK | wx.ICON_WARNING, self)
            return

        self.video_inspect_btn.Disable()
        self.audio_inspect_btn.Disable()
        self.SetStatusText("Inspecting media metadata via yt-dlp...", 0)
        auth = self._get_auth_kwargs()

        def worker() -> None:
            try:
                info = self.media_service.inspect_sync(url, **auth)
                thumb_img: Image.Image | None = None
                if info.get("thumbnail"):
                    try:
                        raw, _, _ = asyncio.run(fetch_url_bytes(info["thumbnail"], max_bytes=10 * 1024 * 1024))
                        thumb_img, _ = open_any_image(raw)
                    except Exception:
                        thumb_img = None
                wx.CallAfter(self._on_inspect_done, info, thumb_img, None)
            except Exception as exc:
                wx.CallAfter(self._on_inspect_done, None, None, str(exc))

        self._run_bg(worker)

    def _on_inspect_done(self, info: dict[str, Any] | None, thumb_img: Image.Image | None, error: str | None) -> None:
        self.video_inspect_btn.Enable()
        self.audio_inspect_btn.Enable()
        if error or not info:
            self.SetStatusText("Inspect failed.", 0)
            wx.MessageBox(error or "Could not inspect media URL.", "Inspect Failed", wx.OK | wx.ICON_ERROR, self)
            return

        self.inspected_media = info
        title = info.get("title") or "Untitled Media"
        meta_parts = [p for p in [
            info.get("platform"),
            f"by {info['uploader']}" if info.get("uploader") else "",
            info.get("duration_string"),
            f"{info['view_count']:,} views" if info.get("view_count") else "",
        ] if p]
        meta_line = "  ·  ".join(meta_parts)

        self.video_title_lbl.SetLabel(title)
        self.video_title_lbl.Wrap(560)
        self.video_meta_lbl.SetLabel(meta_line)
        self.audio_title_lbl.SetLabel(title)
        self.audio_meta_lbl.SetLabel(
            meta_line + (f"  ·  Source audio ~{info['source_audio_kbps']} kbps" if info.get("source_audio_kbps") else "")
        )

        if thumb_img is not None:
            self.video_thumb_bmp.SetBitmap(pil_to_wx_bitmap(thumb_img, (200, 112)))
        self.grab_thumb_btn.Enable(bool(info.get("thumbnail")))

        # Populate exact available MP4 qualities
        qualities = info.get("video_qualities") or []
        if qualities:
            self.video_quality_items = []
            for q in qualities:
                sz = f" (~{q['filesize_label']})" if q.get("filesize_label") else ""
                badge = f" [{q['badge']}]" if q.get("badge") else ""
                self.video_quality_items.append((q["id"], f"{q['label']}{badge}{sz}"))
            self.video_quality_choice.SetItems([lbl for _, lbl in self.video_quality_items])
            self.video_quality_choice.SetSelection(0)

        self.video_tab.Layout()
        self.SetStatusText(f"Loaded: {title} ({info.get('platform', 'Web')})", 0)

    def _on_grab_thumbnail(self, _event: wx.Event) -> None:
        thumb = (self.inspected_media or {}).get("thumbnail")
        if not thumb:
            return
        self.notebook.SetSelection(2)
        self.img_source_radio.SetSelection(0)
        self._on_image_source_switched(None)
        self.img_url_input.SetValue(thumb)
        self._on_fetch_images(None)

    # ------------------------------------------------------------------
    # Video MP4 Download
    # ------------------------------------------------------------------
    def _on_download_video(self, _event: wx.Event) -> None:
        url = self.video_url_input.GetValue().strip()
        if not url:
            wx.MessageBox("Please paste a video URL first.", "Missing URL", wx.OK | wx.ICON_WARNING, self)
            return

        q_idx = self.video_quality_choice.GetSelection()
        quality = self.video_quality_items[q_idx][0] if 0 <= q_idx < len(self.video_quality_items) else "best"
        compat_h264 = self.video_h264_chk.GetValue()
        start_t = self.video_start_input.GetValue().strip() or None
        end_t = self.video_end_input.GetValue().strip() or None
        dest_dir = self.settings["download_dir"]
        auth = self._get_auth_kwargs()

        self.video_download_btn.Disable()
        self.video_open_file_btn.Disable()
        self.video_open_folder_btn.Disable()
        self.video_gauge.SetValue(2)
        self.video_stage_lbl.SetLabel("Starting MP4 download...")
        self.video_stats_lbl.SetLabel("")
        self.SetStatusText("Downloading MP4 video...", 0)

        def on_progress(pct: float, stage: str, speed: str, eta: str) -> None:
            def ui_update() -> None:
                self.video_gauge.SetValue(max(0, min(100, int(round(pct)))))
                self.video_stage_lbl.SetLabel(stage)
                parts = [f"{pct:.0f}%"]
                if speed:
                    parts.append(f"Speed: {speed}")
                if eta:
                    parts.append(f"ETA: {eta}")
                self.video_stats_lbl.SetLabel("   |   ".join(parts))

            wx.CallAfter(ui_update)

        def worker() -> None:
            try:
                saved = self.media_service.download_video_direct(
                    url=url,
                    dest_dir=dest_dir,
                    quality=quality,
                    compat_h264=compat_h264,
                    start_time=start_t,
                    end_time=end_t,
                    on_progress=on_progress,
                    **auth,
                )
                wx.CallAfter(self._on_video_done, saved, None)
            except Exception as exc:
                wx.CallAfter(self._on_video_done, None, str(exc))

        self._run_bg(worker)

    def _on_video_done(self, saved: dict[str, Any] | None, error: str | None) -> None:
        self.video_download_btn.Enable()
        if error or not saved:
            self.video_stage_lbl.SetLabel(f"Error: {error}")
            self.video_stats_lbl.SetLabel("")
            self.SetStatusText("MP4 download failed.", 0)
            wx.MessageBox(error or "Download failed.", "MP4 Download Failed", wx.OK | wx.ICON_ERROR, self)
            return

        self.last_video_path = saved["saved_path"]
        self.video_gauge.SetValue(100)
        self.video_stage_lbl.SetLabel(f"Saved: {saved['saved_path']}")
        self.video_stats_lbl.SetLabel(f"Size: {format_bytes(saved['file_size'])}")
        self.video_open_file_btn.Enable()
        self.video_open_folder_btn.Enable()
        self.SetStatusText(f"MP4 saved: {saved['filename']}", 0)

    # ------------------------------------------------------------------
    # Audio MP3 Download
    # ------------------------------------------------------------------
    def _on_download_audio(self, _event: wx.Event) -> None:
        url = self.audio_url_input.GetValue().strip()
        if not url:
            wx.MessageBox("Please paste a video or audio URL first.", "Missing URL", wx.OK | wx.ICON_WARNING, self)
            return

        br_idx = self.audio_bitrate_choice.GetSelection()
        bitrate = AUDIO_BITRATES[br_idx][0] if 0 <= br_idx < len(AUDIO_BITRATES) else "192"
        embed_thumb = self.audio_thumb_chk.GetValue()
        embed_meta = self.audio_meta_chk.GetValue()
        start_t = self.audio_start_input.GetValue().strip() or None
        end_t = self.audio_end_input.GetValue().strip() or None
        dest_dir = self.settings["download_dir"]
        auth = self._get_auth_kwargs()

        self.audio_download_btn.Disable()
        self.audio_open_file_btn.Disable()
        self.audio_open_folder_btn.Disable()
        self.audio_gauge.SetValue(2)
        self.audio_stage_lbl.SetLabel("Starting MP3 extraction...")
        self.audio_stats_lbl.SetLabel("")
        self.SetStatusText("Extracting MP3 audio...", 0)

        def on_progress(pct: float, stage: str, speed: str, eta: str) -> None:
            def ui_update() -> None:
                self.audio_gauge.SetValue(max(0, min(100, int(round(pct)))))
                self.audio_stage_lbl.SetLabel(stage)
                parts = [f"{pct:.0f}%"]
                if speed:
                    parts.append(f"Speed: {speed}")
                if eta:
                    parts.append(f"ETA: {eta}")
                self.audio_stats_lbl.SetLabel("   |   ".join(parts))

            wx.CallAfter(ui_update)

        def worker() -> None:
            try:
                saved = self.media_service.download_audio_direct(
                    url=url,
                    dest_dir=dest_dir,
                    bitrate=bitrate,
                    embed_thumbnail=embed_thumb,
                    embed_metadata=embed_meta,
                    start_time=start_t,
                    end_time=end_t,
                    on_progress=on_progress,
                    **auth,
                )
                wx.CallAfter(self._on_audio_done, saved, None)
            except Exception as exc:
                wx.CallAfter(self._on_audio_done, None, str(exc))

        self._run_bg(worker)

    def _on_audio_done(self, saved: dict[str, Any] | None, error: str | None) -> None:
        self.audio_download_btn.Enable()
        if error or not saved:
            self.audio_stage_lbl.SetLabel(f"Error: {error}")
            self.audio_stats_lbl.SetLabel("")
            self.SetStatusText("MP3 extraction failed.", 0)
            wx.MessageBox(error or "Extraction failed.", "MP3 Extraction Failed", wx.OK | wx.ICON_ERROR, self)
            return

        self.last_audio_path = saved["saved_path"]
        self.audio_gauge.SetValue(100)
        self.audio_stage_lbl.SetLabel(f"Saved: {saved['saved_path']}")
        self.audio_stats_lbl.SetLabel(f"Size: {format_bytes(saved['file_size'])}")
        self.audio_open_file_btn.Enable()
        self.audio_open_folder_btn.Enable()
        self.SetStatusText(f"MP3 saved: {saved['filename']}", 0)

    # ------------------------------------------------------------------
    # Image Downloader & 18-Format Converter
    # ------------------------------------------------------------------
    def _on_image_source_switched(self, _event: wx.Event | None) -> None:
        is_url = self.img_source_radio.GetSelection() == 0
        self.img_url_panel.Show(is_url)
        self.img_local_panel.Show(not is_url)
        self.image_tab.Layout()

    def _on_format_changed(self, _event: wx.Event) -> None:
        idx = self.img_format_choice.GetSelection()
        if 0 <= idx < len(self.image_formats):
            spec = self.image_formats[idx]
            self.img_format_desc_lbl.SetLabel(spec["description"])
            self.img_quality_slider.Enable(bool(spec["lossy"]))

    def _set_all_checked(self, checked: bool) -> None:
        for i in range(self.img_checklist.GetCount()):
            self.img_checklist.Check(i, checked)

    def _on_fetch_images(self, _event: wx.Event | None) -> None:
        url = self.img_url_input.GetValue().strip()
        if not url:
            wx.MessageBox("Please paste an image URL or webpage link first.", "Missing URL", wx.OK | wx.ICON_WARNING, self)
            return

        self.img_fetch_btn.Disable()
        self.SetStatusText("Scanning URL for downloadable images...", 0)

        def worker() -> None:
            try:
                result = asyncio.run(extract_images_from_url(url))
                wx.CallAfter(self._on_fetch_images_done, result, None)
            except Exception as exc:
                wx.CallAfter(self._on_fetch_images_done, None, str(exc))

        self._run_bg(worker)

    def _on_fetch_images_done(self, result: dict[str, Any] | None, error: str | None) -> None:
        self.img_fetch_btn.Enable()
        if error or not result:
            self.SetStatusText("Image scan failed.", 0)
            wx.MessageBox(error or "No images found.", "Image Extraction Failed", wx.OK | wx.ICON_ERROR, self)
            return

        self.extracted_images = result.get("images") or []
        labels = []
        for idx, item in enumerate(self.extracted_images, start=1):
            dims = f" [{item['width']}×{item['height']}]" if item.get("width") and item.get("height") else ""
            src = item.get("source", "")
            labels.append(f"#{idx} ({src}){dims} — {item.get('label') or item['url']}")

        self.img_checklist.Set(labels)
        if self.extracted_images:
            self.img_checklist.Check(0, True)
            self.img_checklist.SetSelection(0)
            self._load_remote_preview(self.extracted_images[0]["url"])

        self.SetStatusText(f"Found {len(self.extracted_images)} image(s).", 0)

    def _on_extracted_image_selected(self, _event: wx.Event) -> None:
        idx = self.img_checklist.GetSelection()
        if 0 <= idx < len(self.extracted_images):
            self._load_remote_preview(self.extracted_images[idx]["url"])

    def _load_remote_preview(self, url: str) -> None:
        self.img_preview_info.SetLabel("Loading preview...")

        def worker() -> None:
            try:
                raw, _, _ = asyncio.run(fetch_url_bytes(url, max_bytes=15 * 1024 * 1024))
                pil_img, fmt = open_any_image(raw)
                wx.CallAfter(self._set_image_preview, pil_img, f"{fmt} · {pil_img.width}×{pil_img.height} · {format_bytes(len(raw))}")
            except Exception:
                wx.CallAfter(self._set_image_preview, None, "Preview unavailable (still downloadable)")

        self._run_bg(worker)

    def _on_add_local_images(self, _event: wx.Event) -> None:
        wildcard = (
            "Images (*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp;*.tiff;*.tif;*.avif;*.svg;*.ico;*.jxl;*.qoi;*.tga;*.psd)|"
            "*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp;*.tiff;*.tif;*.avif;*.svg;*.ico;*.jxl;*.qoi;*.tga;*.psd|"
            "All files (*.*)|*.*"
        )
        with wx.FileDialog(
            self,
            "Select Local Image Files to Convert",
            wildcard=wildcard,
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_MULTIPLE,
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                for p in dlg.GetPaths():
                    if p not in self.local_image_paths:
                        self.local_image_paths.append(p)
                self.local_files_list.Set([os.path.basename(p) for p in self.local_image_paths])
                if self.local_image_paths:
                    self.local_files_list.SetSelection(len(self.local_image_paths) - 1)
                    self._load_local_preview(self.local_image_paths[-1])

    def _on_clear_local_images(self, _event: wx.Event) -> None:
        self.local_image_paths.clear()
        self.local_files_list.Clear()
        self._set_image_preview(None, "Select an image to preview")

    def _on_local_image_selected(self, _event: wx.Event) -> None:
        idx = self.local_files_list.GetSelection()
        if 0 <= idx < len(self.local_image_paths):
            self._load_local_preview(self.local_image_paths[idx])

    def _load_local_preview(self, path: str) -> None:
        def worker() -> None:
            try:
                raw = Path(path).read_bytes()
                pil_img, fmt = open_any_image(raw)
                wx.CallAfter(self._set_image_preview, pil_img, f"{fmt} · {pil_img.width}×{pil_img.height} · {format_bytes(len(raw))}")
            except Exception as exc:
                wx.CallAfter(self._set_image_preview, None, f"Preview error: {exc}")

        self._run_bg(worker)

    def _set_image_preview(self, pil_img: Image.Image | None, caption: str) -> None:
        if pil_img is not None:
            self.img_preview_bmp.SetBitmap(pil_to_wx_bitmap(pil_img, (210, 145)))
        else:
            self.img_preview_bmp.SetBitmap(self._placeholder_bitmap(210, 145, "Preview"))
        self.img_preview_info.SetLabel(caption)
        self.image_tab.Layout()

    def _parse_dim(self, ctrl: wx.TextCtrl) -> int | None:
        raw = ctrl.GetValue().strip()
        if not raw:
            return None
        try:
            n = int(raw)
            if n <= 0:
                raise ValueError
            return n
        except ValueError as exc:
            raise ValueError(f"Resize dimension '{raw}' must be a positive whole number.") from exc

    def _on_convert_images(self, _event: wx.Event) -> None:
        idx = self.img_format_choice.GetSelection()
        spec = self.image_formats[idx]
        target_fmt = spec["id"]
        quality = self.img_quality_slider.GetValue()
        try:
            width = self._parse_dim(self.img_width_input)
            height = self._parse_dim(self.img_height_input)
        except ValueError as exc:
            wx.MessageBox(str(exc), "Invalid Resize Value", wx.OK | wx.ICON_WARNING, self)
            return

        keep_aspect = self.img_aspect_chk.GetValue()
        col: wx.Colour = self.img_bg_picker.GetColour()
        bg_color = f"#{col.Red():02x}{col.Green():02x}{col.Blue():02x}"
        strip_meta = self.img_strip_meta_chk.GetValue()
        dest_dir = self.settings["download_dir"]
        is_url_mode = self.img_source_radio.GetSelection() == 0

        if is_url_mode:
            checked = list(self.img_checklist.GetCheckedItems())
            urls = [self.extracted_images[i]["url"] for i in checked if i < len(self.extracted_images)]
            if not urls:
                direct = self.img_url_input.GetValue().strip()
                if not direct:
                    wx.MessageBox("Paste an image URL or click 'Fetch Images' first.", "No Image Selected", wx.OK | wx.ICON_WARNING, self)
                    return
                urls = [direct]
            as_zip = self.img_zip_chk.GetValue() and len(urls) > 1
        else:
            if not self.local_image_paths:
                wx.MessageBox("Add at least one local image file first.", "No Files Selected", wx.OK | wx.ICON_WARNING, self)
                return
            urls = []
            as_zip = False
            local_paths = list(self.local_image_paths)

        self.img_convert_btn.Disable()
        self.img_open_file_btn.Disable()
        self.img_open_folder_btn.Disable()
        self.img_result_lbl.SetLabel(f"Converting to {target_fmt.upper()}...")
        self.SetStatusText(f"Converting image(s) to {target_fmt.upper()}...", 0)

        def worker() -> None:
            try:
                if is_url_mode:
                    if as_zip:
                        zip_bytes, count, _ = asyncio.run(
                            batch_convert_urls_to_zip(
                                urls=urls,
                                target_format=target_fmt,
                                quality=quality,
                                width=width,
                                height=height,
                                keep_aspect=keep_aspect,
                                bg_color=bg_color,
                                strip_metadata=strip_meta,
                            )
                        )
                        saved = save_bytes_to_downloads(zip_bytes, f"mediadrop_images_{spec['ext']}.zip", dest_folder=dest_dir)
                        msg = f"Saved {count} converted images ({target_fmt.upper()} ZIP) to {saved['saved_path']}"
                        wx.CallAfter(self._on_convert_done, saved["saved_path"], msg, None)
                    else:
                        last_saved: dict[str, Any] | None = None
                        for img_url in urls:
                            raw, _, final_url = asyncio.run(fetch_url_bytes(img_url))
                            out_bytes, info = convert_image_bytes(
                                raw, target_fmt, quality, width, height, keep_aspect, bg_color, strip_meta
                            )
                            stem = sanitize_filename(os.path.basename(urllib.parse.urlparse(final_url).path), fallback="image")
                            last_saved = save_bytes_to_downloads(out_bytes, f"{stem}.{spec['ext']}", dest_folder=dest_dir)
                        assert last_saved is not None
                        if len(urls) == 1:
                            msg = f"Saved {last_saved['filename']} ({format_bytes(last_saved['file_size'])}) → {last_saved['saved_path']}"
                        else:
                            msg = f"Saved {len(urls)} {target_fmt.upper()} images into {dest_dir}"
                        wx.CallAfter(self._on_convert_done, last_saved["saved_path"], msg, None)
                else:
                    last_saved = None
                    for p in local_paths:
                        raw = Path(p).read_bytes()
                        out_bytes, _ = convert_image_bytes(
                            raw, target_fmt, quality, width, height, keep_aspect, bg_color, strip_meta
                        )
                        stem = sanitize_filename(os.path.basename(p), fallback="converted")
                        last_saved = save_bytes_to_downloads(out_bytes, f"{stem}.{spec['ext']}", dest_folder=dest_dir)
                    assert last_saved is not None
                    if len(local_paths) == 1:
                        msg = f"Converted & saved {last_saved['filename']} ({format_bytes(last_saved['file_size'])}) → {last_saved['saved_path']}"
                    else:
                        msg = f"Converted & saved {len(local_paths)} {target_fmt.upper()} images into {dest_dir}"
                    wx.CallAfter(self._on_convert_done, last_saved["saved_path"], msg, None)
            except Exception as exc:
                wx.CallAfter(self._on_convert_done, "", "", str(exc))

        self._run_bg(worker)

    def _on_convert_done(self, saved_path: str, summary: str, error: str | None) -> None:
        self.img_convert_btn.Enable()
        if error:
            self.img_result_lbl.SetLabel(f"Error: {error}")
            self.SetStatusText("Image conversion failed.", 0)
            wx.MessageBox(error, "Image Conversion Failed", wx.OK | wx.ICON_ERROR, self)
            return

        self.last_image_path = saved_path
        self.img_result_lbl.SetLabel(summary)
        self.img_open_file_btn.Enable()
        self.img_open_folder_btn.Enable()
        self.SetStatusText(summary, 0)

    def _on_close(self, event: wx.CloseEvent) -> None:
        import shutil

        shutil.rmtree(self.media_service.root_dir, ignore_errors=True)
        event.Skip()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MediaDrop Pure Python Desktop App (Linux & Windows)")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Initialize the full wxPython GUI, verify all tabs/engines, and exit cleanly.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    app = wx.App(False)
    frame = MediaDropFrame()
    frame.Show()

    if args.smoke_test:
        def _finish() -> None:
            print(
                f"OK: wxPython GUI smoke test passed "
                f"(tabs={frame.notebook.GetPageCount()}, "
                f"formats={len(frame.image_formats)}, "
                f"yt_dlp={frame.engine_info['yt_dlp_version']}, "
                f"ffmpeg={frame.engine_info['ffmpeg_available']})"
            )
            frame.Close()

        wx.CallLater(350, _finish)

    app.MainLoop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
