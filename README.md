# MediaDrop — Universal Video (MP4), Audio (MP3) & Any-Format Image Downloader

MediaDrop is a full-stack media downloader & converter built with **Python (`yt-dlp`, `FFmpeg`, `Pillow`, `aiohttp`)** and a zero-build **HTML + Tailwind CSS + JavaScript** frontend ready to drag-and-drop onto **Netlify Drop**.

## Features

- **MP4 Video Downloader (`yt-dlp` + FFmpeg)**
  - Supports **1,000+ platforms** including YouTube, Instagram, X (Twitter), Facebook, TikTok, Reddit, Vimeo, Twitch, and Dailymotion.
  - Inspects metadata, thumbnails, and exact available resolutions (`Best`, `4K 2160p`, `1440p`, `1080p`, `720p`, `480p`, `360p`).
  - Universal H.264/AAC MP4 preference for instant playback across iOS, macOS, Windows, Android & TVs.
  - Real-time download progress bar (percent, speed, ETA) and optional clip trimming (`Start` / `End`).
- **MP3 Audio Downloader**
  - Extract clean MP3 audio from any video or audio URL at `320`, `256`, `192`, `128`, or `96 kbps`.
  - Automatically embeds album cover artwork & ID3 metadata tags (`title`, `artist`, `date`).
  - Optional clip trimming (`MM:SS` or `HH:MM:SS`).
- **Universal Image Downloader & Any-Format Converter**
  - **Download from URL**: Paste any direct image URL **or** any YouTube/Instagram/X/Facebook/webpage link to scrape & pick images from an interactive gallery.
  - **Upload Local Files**: Drag & drop local files (single or multi-file).
  - **Convert into 18 formats**: `PNG`, `JPG`, `WebP`, `AVIF`, `GIF`, `JXL`, `JP2`, `QOI`, `TIFF`, `BMP`, `TGA`, `PPM`, `DDS`, `EPS`, `ICO`, `ICNS`, `PDF`, and `SVG`.
  - Batch-download multiple selected images as a converted `.zip` archive.
  - Resize (with aspect ratio lock), quality control, transparency fill color, and EXIF metadata stripping.
  - **Works Offline on Netlify Drop**: Local image conversion (`PNG`, `JPG`, `WebP`, `BMP`, `ICO`, `SVG`) runs 100% client-side in the browser even when no Python backend is connected!

---

## Project Structure

```text
video-downloader/
├── api/
│   └── index.py             # Vercel Python Serverless ASGI entrypoint (chunked streaming)
├── vercel.json              # Vercel static output + /api/* serverless routing
├── requirements.txt         # Root Python deps installed automatically by Vercel
├── netlify-drop/            # Frontend (served by Vercel CDN OR drag-and-drop onto Netlify Drop)
│   ├── index.html           # Main HTML + Tailwind UI
│   ├── app.js               # Frontend logic + Vercel streaming mode + offline image converter
│   ├── styles.css           # Custom styling & animations
│   ├── config.js            # Optional default Python backend API URL
│   ├── _redirects           # Netlify SPA & optional /api/* proxy rules
│   ├── _headers             # Netlify cache & security headers
│   └── favicon.svg
├── backend/                 # Python yt-dlp + FFmpeg + Pillow services & local server
│   ├── server.py            # Async aiohttp REST API + CORS + local frontend host
│   ├── media_service.py     # yt-dlp MP4 & MP3 download engine (jobs + stateless serverless)
│   ├── image_service.py     # Universal image extractor & 18-format converter
│   ├── requirements.txt
│   ├── Dockerfile
│   └── Procfile
├── render.yaml              # One-click Render Docker backend deployment
├── run.sh                   # One-command local launcher
└── tests/
    └── test_backend.py      # Automated backend + Vercel ASGI test suite
```

---

## Quick Start (Local)

Make sure `python3`, `ffmpeg`, and the Python packages (`aiohttp`, `httpx`, `Pillow`, `yt-dlp`) are installed, then run:

```bash
chmod +x run.sh
./run.sh
```

Open **http://localhost:8000** in your browser. Everything (MP4, MP3, Image Downloader & 18-format Converter) works immediately with zero configuration!

---

## Deploying as a Single Serverless Project on Vercel

MediaDrop includes a complete **Vercel Python Serverless** setup (`api/index.py`, `vercel.json`, and root `requirements.txt` with `imageio-ffmpeg` bundled):

- **Frontend (`netlify-drop/`)** is served straight from Vercel's global Edge CDN (`outputDirectory: "netlify-drop"`).
- **Python Backend (`api/index.py`)** runs as a pure ASGI 3.0 serverless function with **chunked streaming** (bypassing Vercel's 4.5 MB buffered response cap) and automatic `/tmp` cleanup.
- **Auto-detected Serverless Mode**: The UI detects `"serverless": true` from `/api/health` and automatically uses single-request streaming endpoints (`/api/stream/video`, `/api/stream/audio`).

### Deploy Steps (GitHub → Vercel)
1. Push this `video-downloader/` folder to a GitHub repository.
2. Go to **[vercel.com/new](https://vercel.com/new)** and import your repository.
3. Keep the defaults (`Framework Preset: Other`, Root Directory: `./`) — `vercel.json` handles both the static frontend and Python `/api/*` routing automatically.
4. Click **Deploy**!

### Or Deploy via Vercel CLI
```bash
npm i -g vercel
vercel --prod
```

> **Notes for Vercel Serverless:**
> - **Inbound Upload Limit**: Local image uploads via `/api/images/convert` are subject to Vercel's inbound request body limit (4.5 MB by default); use URL conversion or local browser conversion for huge local files.
> - **Duration**: `vercel.json` sets `maxDuration: 60` seconds (compatible with Hobby & Pro; Pro/Fluid Compute can raise this further for very long videos).
> - **YouTube / Social Cookies**: On cloud/datacenter IPs, upload your Netscape `cookies.txt` via the **Platform Cookies / Auth** panel if YouTube/Instagram/X asks to verify sign-in.

---

## Deploying with Netlify Drop

> **Why two parts?** Netlify Drop hosts static frontend folders (`HTML`/`CSS`/`JS`) only — it cannot execute Python binaries like `yt-dlp` and `ffmpeg` directly. MediaDrop solves this cleanly by keeping the entire UI in `netlify-drop/` (drag-and-drop ready) and connecting it to your Python backend over HTTPS/CORS (while still running local image conversion offline in the browser!).

### Step 1: Host the Python Backend (pick one)

- **Option A — Render / Railway / Fly.io (Recommended, always online)**
  Deploy this repo using `backend/Dockerfile` (or `render.yaml` on Render). You will get an HTTPS URL like `https://mediadrop-backend.onrender.com`.
- **Option B — Your Own Computer (Instant via Cloudflare Tunnel)**
  Run `./run.sh` locally, then expose port `8000` over HTTPS:
  ```bash
  cloudflared tunnel --url http://localhost:8000
  ```
  Copy the generated `https://....trycloudflare.com` URL.

### Step 2: Configure the Frontend (optional before dropping)

Either:
- **Edit `netlify-drop/config.js`** and set `API_BASE_URL: "https://your-backend-url"`, **OR**
- **Uncomment the proxy line in `netlify-drop/_redirects`**:
  ```text
  /api/*  https://your-backend-url/api/:splat  200
  ```
- **Or skip editing completely** — you can drop `netlify-drop/` as-is and click the **Backend Offline · Setup** pill in the top-right navbar to enter and save your backend URL directly in the browser!

### Step 3: Drag & Drop onto Netlify Drop

1. Visit **https://app.netlify.com/drop**
2. Drag the **`netlify-drop/`** folder straight onto the drop zone.
3. Your live site is published in seconds!

---

## Optional Environment Variables (Backend)

| Variable | Default | Purpose |
|---|---|---|
| `HOST` | `0.0.0.0` | Bind host |
| `PORT` | `8000` | Listen port |
| `CORS_ALLOW_ORIGINS` | `*` | Allowed frontend origins (comma-separated or `*`) |
| `YTDLP_COOKIES_FILE` | *(unset)* | Path to Netscape `cookies.txt` for age-restricted or login-gated Instagram/Facebook/X posts |
| `YTDLP_COOKIES_FROM_BROWSER` | *(unset)* | Browser name (e.g. `chrome`, `firefox`) to borrow local cookies when running on your own machine |
| `JOB_TTL_SECONDS` | `1800` | Auto-cleanup age for finished download temp files |
| `MAX_IMAGE_BYTES` | `52428800` | Max image upload/download size (50 MB) |

---

## Running Automated Tests

```bash
python3 -m unittest discover -s tests -v
```
# video-downloader-python
