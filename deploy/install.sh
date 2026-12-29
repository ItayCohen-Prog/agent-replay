#!/bin/bash
# Install Session Viewer for the current user: Python env, embedding runtime + model,
# web UI build, systemd user services and a desktop launcher.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

uv sync --frozen 2>/dev/null || uv sync
VENV="$ROOT/.venv"
"$VENV/bin/session-viewer" setup

if [[ -f web/package.json ]]; then
  (cd web && npm ci --no-audit --no-fund && npm run build)
fi

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$UNIT_DIR"
for unit in session-viewer-collector.service session-viewer-collector.timer \
            session-viewer-collector-stop.service session-viewer-collector-stop.timer \
            session-viewer-web.service; do
  sed "s#@VENV@#$VENV#g" "deploy/$unit" > "$UNIT_DIR/$unit"
done
systemctl --user daemon-reload
# Earlier versions started the collector at login; now only the timer starts it.
systemctl --user disable --now session-viewer-collector.service 2>/dev/null || true
systemctl --user enable --now session-viewer-collector.timer session-viewer-collector-stop.timer session-viewer-web.service

# Keep user services running without an open login session.
loginctl show-user "$USER" -p Linger | grep -q yes || loginctl enable-linger "$USER" || true

if command -v omarchy-webapp-install >/dev/null && [[ -f deploy/session-viewer.png ]]; then
  omarchy-webapp-install "Session Viewer" "http://127.0.0.1:8765" "$ROOT/deploy/session-viewer.png" >/dev/null
fi
echo "Session Viewer is running at http://127.0.0.1:8765"
echo "New sessions are collected every night between 03:00 and 06:00. To collect now: $VENV/bin/session-viewer run"
