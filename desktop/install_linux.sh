#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"

mkdir -p "$APPS_DIR" "$ICONS_DIR"
cp "$PROJECT_DIR/desktop/icon.svg" "$ICONS_DIR/mediadrop.svg"
chmod +x "$PROJECT_DIR/desktop_app.py" "$PROJECT_DIR/desktop/launch_linux.sh"

cat > "$APPS_DIR/mediadrop.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=MediaDrop
Comment=Download MP4 videos, MP3 audio & convert images into any format
Exec=$PROJECT_DIR/desktop/launch_linux.sh
Path=$PROJECT_DIR
Icon=mediadrop
Terminal=false
Categories=AudioVideo;Network;Utility;
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" || true
fi

echo "Installed MediaDrop desktop launcher to: $APPS_DIR/mediadrop.desktop"
echo "You can now launch MediaDrop from your Linux applications menu!"
