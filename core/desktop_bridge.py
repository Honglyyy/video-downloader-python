"""Cross-platform Desktop Settings, Downloads & OS File Integration (Linux & Windows)."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .image_service import sanitize_filename

IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")
IS_MACOS = sys.platform == "darwin"


def get_config_dir() -> Path:
    if IS_WINDOWS:
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        cfg = base / "MediaDrop"
    elif IS_MACOS:
        cfg = Path.home() / "Library" / "Application Support" / "MediaDrop"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
        cfg = base / "mediadrop"
    cfg.mkdir(parents=True, exist_ok=True)
    return cfg


def get_default_download_dir() -> Path:
    downloads = Path.home() / "Downloads"
    if not downloads.exists():
        downloads = Path.home()
    target = downloads / "MediaDrop"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _settings_path() -> Path:
    return get_config_dir() / "settings.json"


def load_desktop_settings() -> dict[str, Any]:
    path = _settings_path()
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}

    dl_dir_raw = str(data.get("download_dir") or "").strip()
    dl_dir = Path(dl_dir_raw).expanduser() if dl_dir_raw else get_default_download_dir()
    try:
        dl_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        dl_dir = get_default_download_dir()

    return {
        "os": platform.system(),
        "download_dir": str(dl_dir),
        "cookies_browser": str(data.get("cookies_browser") or "").strip().lower(),
    }


def save_desktop_settings(**updates: Any) -> dict[str, Any]:
    current = load_desktop_settings()
    if "download_dir" in updates and updates["download_dir"]:
        target = Path(str(updates["download_dir"]).strip()).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        if not target.is_dir():
            raise ValueError(f"Path is not a directory: {target}")
        current["download_dir"] = str(target)
    if "cookies_browser" in updates:
        current["cookies_browser"] = str(updates["cookies_browser"] or "").strip().lower()

    _settings_path().write_text(
        json.dumps(
            {
                "download_dir": current["download_dir"],
                "cookies_browser": current["cookies_browser"],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return current


def unique_destination(dest_dir: Path, filename: str) -> Path:
    """Return a collision-safe Path inside dest_dir (e.g. clip.mp4 -> clip (2).mp4)."""
    ext = Path(filename).suffix.lower()
    stem = sanitize_filename(filename, fallback="download")
    candidate = dest_dir / f"{stem}{ext}"
    counter = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem} ({counter}){ext}"
        counter += 1
    return candidate


def save_file_to_downloads(src_path: str, filename: str, dest_folder: str | None = None) -> dict[str, Any]:
    """Copy a completed download file into the configured Downloads directory."""
    if not src_path or not os.path.isfile(src_path):
        raise ValueError("Source file does not exist.")
    folder = dest_folder or load_desktop_settings()["download_dir"]
    dest_dir = Path(folder)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = unique_destination(dest_dir, filename)
    shutil.copy2(src_path, dest)
    return {
        "saved_path": str(dest),
        "filename": dest.name,
        "folder": str(dest_dir),
        "file_size": dest.stat().st_size,
    }


def save_bytes_to_downloads(data: bytes, filename: str, dest_folder: str | None = None) -> dict[str, Any]:
    """Write converted image or ZIP bytes directly into the configured Downloads directory."""
    folder = dest_folder or load_desktop_settings()["download_dir"]
    dest_dir = Path(folder)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = unique_destination(dest_dir, filename)
    dest.write_bytes(data)
    return {
        "saved_path": str(dest),
        "filename": dest.name,
        "folder": str(dest_dir),
        "file_size": len(data),
    }


def open_in_os(target_path: str, reveal_folder: bool = False) -> None:
    """Open a file or reveal its folder in the native OS file manager (Linux/Windows/macOS)."""
    raw = (target_path or "").strip() or load_desktop_settings()["download_dir"]
    target = Path(raw).expanduser().resolve()
    if not target.exists():
        raise ValueError(f"Path does not exist: {target}")

    if IS_WINDOWS:
        if reveal_folder and target.is_file():
            subprocess.Popen(["explorer", "/select,", str(target)])
        else:
            open_target = target.parent if (reveal_folder and target.is_file()) else target
            os.startfile(str(open_target))  # type: ignore[attr-defined]
        return

    if IS_MACOS:
        if reveal_folder and target.is_file():
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["open", str(target)])
        return

    open_target = target.parent if (reveal_folder and target.is_file()) else target
    opener = shutil.which("xdg-open")
    if not opener:
        raise RuntimeError("Could not find 'xdg-open' to open the folder/file.")
    subprocess.Popen(
        [opener, str(open_target)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
