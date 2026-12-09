#!/bin/sh
# Build polarplot_<version>_<arch>.deb for this machine's architecture, from the tree in /opt/polarplot
# (built first by packaging/build-tree.sh if it isn't there at this version):
#
#     sudo packaging/build-deb.sh 0.1.0 [OUTDIR]
#
# Works the same on Debian 12+, Ubuntu 22.04+ and Raspberry Pi OS (64-bit). Needs dpkg-deb.
set -eu
VERSION=$1
OUT=$(realpath -m "${2:-dist}")
ROOT=$(cd "$(dirname "$0")/.." && pwd)
P=/opt/polarplot
[ "$(cat "$P/VERSION" 2>/dev/null)" = "$VERSION" ] || "$ROOT/packaging/build-tree.sh" "$VERSION"
ARCH=$(dpkg --print-architecture)
STAGE=$(mktemp -d)
PKG="$STAGE/polarplot_${VERSION}_${ARCH}"

mkdir -p "$PKG/opt" "$PKG/usr/bin" "$PKG/usr/lib/systemd/user" "$PKG/usr/share/doc/polarplot" "$PKG/DEBIAN"
cp -a "$P" "$PKG/opt/"
ln -s ../../opt/polarplot/bin/polarplot "$PKG/usr/bin/polarplot"
install -m 644 "$ROOT/packaging/polarplot-hub.service" "$PKG/usr/lib/systemd/user/"
cp "$P/COPYRIGHT" "$PKG/usr/share/doc/polarplot/copyright"

SIZE=$(du -sk --exclude=DEBIAN "$PKG" | cut -f1)
sed -e "s/@VERSION@/$VERSION/" -e "s/@ARCH@/$ARCH/" -e "s/@SIZE@/$SIZE/" \
  "$ROOT/packaging/debian/control" > "$PKG/DEBIAN/control"
install -m 755 "$ROOT/packaging/debian/postinst" "$ROOT/packaging/debian/postrm" "$PKG/DEBIAN/"

mkdir -p "$OUT"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$OUT/polarplot_${VERSION}_${ARCH}.deb"
rm -rf "$STAGE"
ls -l "$OUT/polarplot_${VERSION}_${ARCH}.deb"
