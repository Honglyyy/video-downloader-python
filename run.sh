#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-8000}"

echo "========================================="
echo "  MediaDrop — Universal Media Downloader"
echo "========================================="
echo "  App & API:  http://localhost:${PORT}"
echo "  Health:     http://localhost:${PORT}/api/health"
echo "  Frontend:   ./netlify-drop (Netlify Drop ready)"
echo "========================================="

exec python3 -m backend.server
