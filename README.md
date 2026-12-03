# MediaDrop — Pure Python Desktop Video, Audio & Image Downloader (Linux & Windows)

MediaDrop is a native cross-platform Python desktop application built with **wxPython**, **yt-dlp**, **FFmpeg**, and **Pillow** — zero web server, zero browser UI, works cleanly on both **Linux** and **Windows**.

## Features

- **MP4 Video Downloader (`yt-dlp` + FFmpeg)**
  - Downloads MP4 videos from **YouTube, Instagram, X (Twitter), Facebook, TikTok, Reddit, Vimeo, Twitch**, and 1,000+ platforms.
  - Fetches metadata, thumbnail preview, and exact available resolutions (`Best`, `4K 2160p`, `1440p`, `1080p`, `720p`, `480p`, `360p`).
  - Universal H.264/AAC MP4 preference, optional clip trimming (`Start` / `End`), and real-time download progress (`%`, speed, ETA).
- **MP3 Audio Downloader**
  - Extracts clean MP3 audio from any video or music URL at `320`, `256`, `192`, `128`, or `96 kbps`.
  - Automatically embeds album cover artwork & ID3 tags, with optional clip trimming.
- **Universal Image Downloader & Any-Format Converter**
  - **From URL**: Paste any direct image URL **or** any YouTube/Instagram/X/Facebook/webpage link to extract selectable images with live thumbnail preview.
  - **From Local Files**: Pick one or multiple local images from disk.
  - **18 Output Formats**: `PNG`, `JPG`, `WebP`, `AVIF`, `GIF`, `JXL`, `JP2`, `QOI`, `TIFF`, `BMP`, `TGA`, `PPM`, `DDS`, `EPS`, `ICO`, `ICNS`, `PDF`, and `SVG`.
  - Quality slider, resize (with aspect-ratio lock), alpha fill color picker, EXIF stripping, and optional `.ZIP` bundling.
- **Native Desktop Integration**
  - Saves directly to `~/Downloads/MediaDrop` (Linux) or `%USERPROFILE%\Downloads\MediaDrop` (Windows), with native **Browse...**, **Open File**, and **Show in Folder** controls.
  - Optional local browser cookie selection (`Brave`, `Firefox`, `Chrome`, `Edge`, etc.) or `cookies.txt` loader when a platform requires sign-in.

---

## Project Structure

```text
video-downloader/
├── desktop_app.py              # Native wxPython desktop GUI entrypoint
├── requirements.txt            # Python desktop dependencies
├── core/
│   ├── __init__.py
│   ├── media_service.py        # yt-dlp + FFmpeg MP4/MP3 engine
│   ├── image_service.py        # Universal image scraper & 18-format converter
│   └── desktop_bridge.py       # Cross-platform settings, Downloads folder & OS opener
├── desktop/
│   ├── icon.svg                # Application icon
│   ├── launch_linux.sh         # Linux launcher script
│   ├── install_linux.sh        # Installs MediaDrop into Linux Applications menu
│   ├── launch_windows.bat      # Windows launcher (auto-installs .venv on first run)
│   ├── launch_windows.vbs      # Silent Windows double-click launcher (no console window)
│   └── build_executable.py     # PyInstaller standalone .exe / Linux binary builder
└── tests/
    └── test_desktop_app.py     # Automated core + wxPython GUI smoke tests
```

---

## Running on Linux

```bash
python3 desktop_app.py
```

To add **MediaDrop** to your Linux desktop application menu:
```bash
./desktop/install_linux.sh
```

*(Dependencies on Fedora/Ubuntu/Arch: `python3`, `wxPython`, `yt-dlp`, `Pillow`, `httpx`, `ffmpeg` — or `pip install -r requirements.txt`.)*

---

## Running on Windows 10 / 11

1. Install [Python 3.10+](https://www.python.org/downloads/) (check **"Add Python to PATH"**).
2. Double-click **`desktop\launch_windows.vbs`** (no console window) or **`desktop\launch_windows.bat`**.
   - On first run it automatically creates `.venv`, installs `requirements.txt` (including **`imageio-ffmpeg`** so `ffmpeg.exe` works out of the box), and launches MediaDrop!

---

## Building a Single Windows Setup Installer (`MediaDrop-Setup.exe`)

`MediaDrop-Setup.exe` is a single self-contained Windows Setup wizard (built with **PyInstaller + Inno Setup 6**) that installs MediaDrop along with **Python, wxPython, yt-dlp, FFmpeg, Pillow, httpx, and Deno** and automatically creates **Desktop + Start Menu shortcuts** and an **Uninstaller** — no manual Python installation needed on the target Windows PC!

### Option A: Automatic Build via GitHub Actions (No Windows PC Required!)
1. Push this repo to GitHub (`git push`).
2. Open your GitHub repo → **Actions** tab → click the latest **Build Windows Installer (MediaDrop-Setup.exe)** run.
3. Under **Artifacts**, download **`MediaDrop-Windows-Setup-Installer`** (`MediaDrop-Setup.exe`).
4. Send **`MediaDrop-Setup.exe`** to any Windows 10/11 PC — double-clicking it installs the app, all dependencies, and Desktop/Start Menu shortcuts automatically!

*(Bonus: pushing a version tag like `git tag v1.0.0 && git push origin v1.0.0` automatically creates a GitHub Release with direct download links for `MediaDrop-Setup.exe` and `MediaDrop-Windows-Portable.zip`.)*

### Option B: Build Locally on a Windows PC
```cmd
pip install pyinstaller -r requirements.txt
choco install innosetup -y
python desktop\build_executable.py --installer
```
Output: `dist\MediaDrop-Setup.exe` (installer) and `dist\MediaDrop\MediaDrop.exe` (portable).

### Build Standalone Linux Binary
```bash
pip install pyinstaller -r requirements.txt
python3 desktop/build_executable.py
```

---

## Running Automated Tests

```bash
python3 -m unittest discover -s tests -v
python3 desktop_app.py --smoke-test
```
