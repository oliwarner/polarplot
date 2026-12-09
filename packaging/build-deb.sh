#!/bin/sh
# Build polarplot_<version>_<arch>.deb for this machine's architecture:
#
#     sudo packaging/build-deb.sh 0.1.0 [OUTDIR]
#
# Everything goes in /opt/polarplot, with its own Python (uv's standalone build) and libraries, so the
# package doesn't depend on the system's Python and works the same on Debian 12+, Ubuntu 22.04+ and
# Raspberry Pi OS (64-bit). The venv is built in place at /opt/polarplot (venvs can't be moved), so
# this wipes and reuses that folder on the build machine: run it in CI or a throwaway container.
# Needs: uv, dpkg-deb, curl, git. Network: PyPI, python-build-standalone, micropython.org.
set -eu
VERSION=$1
OUT=$(realpath -m "${2:-dist}")
ROOT=$(cd "$(dirname "$0")/.." && pwd)
P=/opt/polarplot
PYTHON=3.12
ARCH=$(dpkg --print-architecture)
STAGE=$(mktemp -d)
PKG="$STAGE/polarplot_${VERSION}_${ARCH}"
export UV_PYTHON_INSTALL_DIR="$P/python" UV_PYTHON_PREFERENCE=only-managed UV_CACHE_DIR="$STAGE/uv-cache"
export UV_PROJECT_ENVIRONMENT="$P/venv" UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1

echo "== polarplot $VERSION for $ARCH"
rm -rf "$P"
mkdir -p "$P"

# the project's own files, as committed (never local secrets: fw_key.py and wifi_secrets.py are ignored)
cd "$ROOT"
git -c safe.directory="$ROOT" ls-files -z hub firmware tools img2gcode.py plotmodel.py send.py pyproject.toml uv.lock LICENSE README.md | xargs -0 cp --parents -t "$P"
echo "$VERSION" > "$P/VERSION"
touch "$P/.packaged"           # hub.firmware.key_dir: keep keys in the user's data folder, never in /opt

# Python and the hub's libraries, exactly as uv.lock has them, plus esptool and mpremote for the setup
cd "$P"
uv python install "$PYTHON"
uv sync --frozen --no-dev --group flash --python "$PYTHON"
"$P/venv/bin/python" -m compileall -q hub tools img2gcode.py plotmodel.py send.py
"$P/venv/bin/python" -c "import cv2, fastapi, uharfbuzz, esptool, mpremote; print('imports ok')"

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

# the package tree: /opt/polarplot moves in whole
mkdir -p "$PKG/opt" "$PKG/usr/bin" "$PKG/usr/lib/systemd/user" "$PKG/usr/share/doc/polarplot" "$PKG/DEBIAN"
cp -a "$P" "$PKG/opt/"
rm -rf "$PKG$P/.venv"
install -m 755 "$ROOT/packaging/polarplot" "$PKG/usr/bin/polarplot"
install -m 644 "$ROOT/packaging/polarplot-hub.service" "$PKG/usr/lib/systemd/user/"
{
  echo "Polar Plot $VERSION: https://github.com/oliwarner/polarplot"
  echo "Copyright Oli Warner and contributors. GPL-3.0-or-later: /opt/polarplot/LICENSE"
  echo
  echo "Also included, under their own licences:"
  echo "  MicroPython $MP_VER for the ESP32-C3 (MIT): /opt/polarplot/firmware/micropython/LICENSE"
  echo "    source: https://github.com/micropython/micropython/tree/v$MP_VER"
  echo "  The EMS fonts in /opt/polarplot/hub/fonts (see the licence files there)"
  echo "  Python $PYTHON (PSF licence) and the Python libraries in /opt/polarplot/venv, each under the"
  echo "    licence in its *.dist-info folder"
} > "$PKG/usr/share/doc/polarplot/copyright"

SIZE=$(du -sk --exclude=DEBIAN "$PKG" | cut -f1)
sed -e "s/@VERSION@/$VERSION/" -e "s/@ARCH@/$ARCH/" -e "s/@SIZE@/$SIZE/" \
  "$ROOT/packaging/debian/control" > "$PKG/DEBIAN/control"
install -m 755 "$ROOT/packaging/debian/postinst" "$ROOT/packaging/debian/postrm" "$PKG/DEBIAN/"

mkdir -p "$OUT"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$OUT/polarplot_${VERSION}_${ARCH}.deb"
rm -rf "$STAGE"
ls -l "$OUT/polarplot_${VERSION}_${ARCH}.deb"
