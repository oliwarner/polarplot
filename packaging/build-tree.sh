#!/bin/sh
# Build the installed tree in /opt/polarplot, which the .deb and the .tar.gz both package:
#
#     sudo packaging/build-tree.sh 0.1.0
#
# Everything goes in it, with its own Python (uv's standalone build) and libraries, so it doesn't depend
# on the system's Python. The venv is built in place at /opt/polarplot; the tarball's install.sh moves
# it elsewhere (packaging/install.sh). This wipes and reuses /opt/polarplot on the build machine: run
# it in CI or a throwaway container.
# Needs: uv, curl, git, jq. Network: PyPI, python-build-standalone, micropython.org.
set -eu
VERSION=$1
ROOT=$(cd "$(dirname "$0")/.." && pwd)
P=/opt/polarplot
PYTHON=3.12
CACHE=$(mktemp -d)
export UV_PYTHON_INSTALL_DIR="$P/python" UV_PYTHON_PREFERENCE=only-managed UV_CACHE_DIR="$CACHE"
export UV_PROJECT_ENVIRONMENT="$P/venv" UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1

echo "== polarplot $VERSION tree in $P"
rm -rf "$P"
mkdir -p "$P/bin"

# the project's own files, as committed (never local secrets: fw_key.py and wifi_secrets.py are ignored)
cd "$ROOT"
git -c safe.directory="$ROOT" ls-files -z hub firmware tools img2gcode.py plotmodel.py send.py pyproject.toml uv.lock LICENSE README.md | xargs -0 cp --parents -t "$P"
echo "$VERSION" > "$P/VERSION"
echo "$P" > "$P/.prefix"       # where it was built for: install.sh rewrites paths from this
touch "$P/.packaged"           # hub.firmware.key_dir: keep keys in the user's data folder, never in here
install -m 755 "$ROOT/packaging/polarplot" "$P/bin/polarplot"
install -m 644 "$ROOT/packaging/polarplot-hub.service" "$P/polarplot-hub.service"

# Python and the hub's libraries, exactly as uv.lock has them, plus esptool and mpremote for the setup
cd "$P"
uv python install "$PYTHON"
uv sync --frozen --no-dev --group flash --python "$PYTHON"
"$P/venv/bin/python" -m compileall -q hub tools img2gcode.py plotmodel.py send.py
"$P/venv/bin/python" -c "import cv2, fastapi, uharfbuzz, esptool, mpremote; print('imports ok')"
# symlinks inside the tree point within it by relative paths, so the tree still works once moved
for link in "$P"/python/* "$P"/venv/bin/python; do
  [ -L "$link" ] && ln -sfnr "$(readlink -f "$link")" "$link"
done

# MicroPython for the ESP32-C3, checked against firmware/micropython.json (MIT licence, shipped with it)
MP_FILE=$(jq -r .file firmware/micropython.json)
MP_URL=$(jq -r .url firmware/micropython.json)
MP_SHA=$(jq -r .sha256 firmware/micropython.json)
MP_VER=$(jq -r .version firmware/micropython.json)
mkdir -p firmware/micropython
if [ "${SKIP_MICROPYTHON:-}" = 1 ]; then       # a local test build: setup will download it when needed
  echo "SKIP_MICROPYTHON=1: not including MicroPython"
else
  curl -fsSL --retry 4 -o "firmware/micropython/$MP_FILE" "$MP_URL"
  GOT=$(sha256sum "firmware/micropython/$MP_FILE" | cut -d' ' -f1)
  if [ "$GOT" != "$MP_SHA" ]; then
    echo "MicroPython checksum: firmware/micropython.json says $MP_SHA, the download is $GOT" >&2
    exit 1
  fi
  curl -fsSL --retry 4 -o firmware/micropython/LICENSE \
    "https://raw.githubusercontent.com/micropython/micropython/v$MP_VER/LICENSE"
fi

{
  echo "Polar Plot $VERSION: https://github.com/oliwarner/polarplot"
  echo "Copyright Oli Warner and contributors. GPL-3.0-or-later: LICENSE"
  echo
  echo "Also included, under their own licences:"
  echo "  MicroPython $MP_VER for the ESP32-C3 (MIT): firmware/micropython/LICENSE"
  echo "    source: https://github.com/micropython/micropython/tree/v$MP_VER"
  echo "  The fonts in hub/fonts (see the licence files there)"
  echo "  Python $PYTHON (PSF licence) in python/, and the Python libraries in venv/, each under the"
  echo "    licence in its *.dist-info folder"
} > "$P/COPYRIGHT"
rm -rf "$CACHE"
