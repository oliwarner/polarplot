#!/bin/sh
# Build polarplot-<version>-linux-<arch>.tar.gz (arch as uname -m: x86_64, aarch64), for Linux
# distributions other than Debian's family, from the tree in /opt/polarplot (built first by
# packaging/build-tree.sh if it isn't there at this version):
#
#     sudo packaging/build-tarball.sh 0.1.0 [OUTDIR]
#
# It unpacks to polarplot-<version>/: the tree, plus install.sh and INSTALL.md.
set -eu
VERSION=$1
OUT=$(realpath -m "${2:-dist}")
ROOT=$(cd "$(dirname "$0")/.." && pwd)
P=/opt/polarplot
[ "$(cat "$P/VERSION" 2>/dev/null)" = "$VERSION" ] || "$ROOT/packaging/build-tree.sh" "$VERSION"
ARCH=$(uname -m)
STAGE=$(mktemp -d)
DIR="polarplot-$VERSION"

cp -a "$P" "$STAGE/$DIR"
install -m 755 "$ROOT/packaging/install.sh" "$STAGE/$DIR/install.sh"
install -m 644 "$ROOT/packaging/INSTALL.md" "$STAGE/$DIR/INSTALL.md"
mkdir -p "$OUT"
NAME="polarplot-$VERSION-linux-$ARCH.tar.gz"
tar -C "$STAGE" --owner=0 --group=0 --numeric-owner -czf "$OUT/$NAME" "$DIR"
rm -rf "$STAGE"
ls -l "$OUT/$NAME"
