#!/bin/sh
# Install the hub as a systemd user service that starts at boot, logged in or not.
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
UNIT="$HOME/.config/systemd/user/polarplot-hub.service"
mkdir -p "$(dirname "$UNIT")"
[ -x "$ROOT/.venv/bin/python" ] || (cd "$ROOT" && uv sync)
sed "s#@ROOT@#$ROOT#g" "$ROOT/systemd/polarplot-hub.service" > "$UNIT"
systemctl --user daemon-reload
systemctl --user enable --now polarplot-hub
loginctl enable-linger "$USER" 2>/dev/null || echo "note: run 'sudo loginctl enable-linger $USER' to start the hub without logging in"
echo "Polar Plot hub installed: http://localhost:8080/"
