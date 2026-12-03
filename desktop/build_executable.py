#!/usr/bin/env python3
"""Build a standalone MediaDrop Desktop executable (Linux or Windows) and Windows Setup Installer.

Usage:
    pip install pyinstaller -r requirements.txt
    python desktop/build_executable.py              # Builds standalone app in dist/MediaDrop/
    python desktop/build_executable.py --installer  # (Windows) Also builds dist/MediaDrop-Setup.exe via Inno Setup 6
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
DESKTOP_DIR = PROJECT_DIR / "desktop"
sys.path.insert(0, str(DESKTOP_DIR))

from generate_icon import generate_icons


def find_iscc() -> str | None:
    found = shutil.which("ISCC") or shutil.which("iscc")
    if found:
        return found
    for candidate in (
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
        os.path.expandvars(r"%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"),
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


def build_pyinstaller() -> int:
    os.chdir(PROJECT_DIR)
    ico_path, _ = generate_icons()

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name",
        "MediaDrop",
        "--collect-all",
        "imageio_ffmpeg",
        "--collect-submodules",
        "yt_dlp",
    ]

    if sys.platform.startswith("win") and ico_path.is_file():
        cmd.extend(["--icon", str(ico_path)])

    # Bundle deno.exe (or deno) if placed in desktop/bin/ for full YouTube JS extraction
    sep = ";" if sys.platform.startswith("win") else ":"
    deno_name = "deno.exe" if sys.platform.startswith("win") else "deno"
    deno_bin = DESKTOP_DIR / "bin" / deno_name
    if deno_bin.is_file():
        print(f"Bundling JS runtime: {deno_bin}")
        cmd.extend(["--add-binary", f"{deno_bin}{sep}."])

    cmd.append(str(PROJECT_DIR / "desktop_app.py"))

    print("Running PyInstaller:")
    print(" ".join(cmd))
    res = subprocess.run(cmd)
    if res.returncode == 0:
        out_name = "MediaDrop.exe" if sys.platform.startswith("win") else "MediaDrop"
        print(f"\nPyInstaller build complete: {PROJECT_DIR / 'dist' / 'MediaDrop' / out_name}")
    return res.returncode


def build_windows_installer(version: str) -> int:
    if not sys.platform.startswith("win"):
        print("ERROR: Windows Setup Installer (.exe) must be compiled on Windows (or via GitHub Actions).", file=sys.stderr)
        return 1

    iscc = find_iscc()
    if not iscc:
        print(
            "ERROR: Inno Setup 6 (ISCC.exe) was not found.\n"
            "Install it from https://jrsoftware.org/isdl.php or via: choco install innosetup -y",
            file=sys.stderr,
        )
        return 1

    iss_path = DESKTOP_DIR / "installer.iss"
    cmd = [iscc, f"/DMyAppVersion={version}", str(iss_path)]
    print("\nCompiling Windows Setup Installer with Inno Setup:")
    print(" ".join(cmd))
    res = subprocess.run(cmd)
    if res.returncode == 0:
        setup_exe = PROJECT_DIR / "dist" / "MediaDrop-Setup.exe"
        print(f"\nWindows Installer ready: {setup_exe}")
    return res.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Build MediaDrop standalone app and Windows Setup installer")
    parser.add_argument("--installer", action="store_true", help="Also build MediaDrop-Setup.exe (Windows + Inno Setup 6)")
    parser.add_argument("--version", default="1.0.0", help="Installer version string (default: 1.0.0)")
    args = parser.parse_args()

    rc = build_pyinstaller()
    if rc != 0:
        return rc

    if args.installer:
        return build_windows_installer(args.version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
