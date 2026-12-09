#!/bin/sh
# Install Polar Plot from this unpacked tarball.
#
#   ./install.sh                  for you only: ~/.local/opt/polarplot, command in ~/.local/bin
#   sudo ./install.sh --system    for everyone: /opt/polarplot, command in /usr/local/bin
#   ./install.sh --prefix DIR     somewhere else (DIR can be this folder: it's set up where it is)
#
# Running it again over an older install replaces it. Settings, jobs and the plotter's keys are kept
# in your home folder (~/.config/polarplot, ~/.local/share/polarplot), so they stay.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$(id -u)" = 0 ]; then BIN=/usr/local/bin; else BIN="$HOME/.local/bin"; fi
case "${1:-}" in
  --system) DEST=/opt/polarplot; BIN=/usr/local/bin ;;
  --prefix) DEST=$(realpath -m "${2:?--prefix needs a folder}") ;;
  "") DEST="$HOME/.local/opt/polarplot" ;;
  *) sed -n '2,9p' "$0"; exit 2 ;;
esac
OLD=$(cat "$HERE/.prefix")

if [ "$DEST" != "$HERE" ]; then
  if [ -e "$DEST" ]; then
    [ -f "$DEST/.packaged" ] || { echo "$DEST is there and isn't a Polar Plot install: not touching it." >&2; exit 1; }
    if [ "$DEST" = /opt/polarplot ] && command -v dpkg >/dev/null && dpkg -s polarplot >/dev/null 2>&1; then
      echo "The polarplot .deb is installed in /opt/polarplot: upgrade it with a new .deb instead." >&2; exit 1
    fi
    echo "Replacing Polar Plot $(cat "$DEST/VERSION" 2>/dev/null || echo '(unknown)') in $DEST"
    rm -rf "$DEST"
  fi
  mkdir -p "$(dirname "$DEST")"
  cp -a "$HERE" "$DEST"
  rm -f "$DEST/install.sh"
fi

# the tree was built for $OLD: point its venv and scripts at $DEST
if [ "$OLD" != "$DEST" ]; then
  sed -i "s|^home = $OLD/|home = $DEST/|" "$DEST/venv/pyvenv.cfg"
  for f in "$DEST"/venv/bin/*; do
    [ -f "$f" ] && [ ! -L "$f" ] && head -n1 "$f" | grep -q "^#!$OLD/" && sed -i "1s|^#!$OLD/|#!$DEST/|" "$f"
  done
  echo "$DEST" > "$DEST/.prefix"
fi
"$DEST/venv/bin/python" -c "import cv2, fastapi" || { echo "The install in $DEST doesn't run." >&2; exit 1; }

mkdir -p "$BIN"
ln -sfn "$DEST/bin/polarplot" "$BIN/polarplot"
echo "Polar Plot $(cat "$DEST/VERSION") installed in $DEST; the polarplot command is in $BIN."
case ":$PATH:" in *":$BIN:"*) ;; *) echo "Add $BIN to your PATH (or log out and in: many distributions add ~/.local/bin by themselves)." ;; esac
cat <<MSG

Next, as the user who'll run the plotter (not root):
  polarplot service    start the hub now and at every boot, then open http://localhost:8080/
  polarplot setup      set up the plotter, plugged in over USB

To use the USB port you may need to join the group that owns it (dialout on most distributions, uucp
on Arch): sudo usermod -aG dialout \$USER, then log out and back in.
MSG
