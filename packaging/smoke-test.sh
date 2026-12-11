#!/bin/sh
# Install a built .deb on a clean Debian/Ubuntu (a container in CI) and check the hub starts and serves
# its web app, and that the setup tool and its flashing tools run. As root: apt installs the package.
#     packaging/smoke-test.sh dist/polarplot_0.1.0_amd64.deb
set -eux
DEB=$(realpath "$1")
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends "$DEB" curl ca-certificates

expected=$(dpkg-deb -f "$DEB" Version)
test "$(polarplot version)" = "$expected"
command -v ippeveprinter
polarplot >/dev/null
/opt/polarplot/venv/bin/python -m esptool version
/opt/polarplot/venv/bin/python -m mpremote version
polarplot setup --help >/dev/null
/opt/polarplot/venv/bin/mpy-cross --version

# run the hub as an ordinary user, as it would be: its keys must land in that user's data folder
useradd -m plotuser
HUB_PID=$(su plotuser -c 'polarplot hub > /tmp/hub.log 2>&1 & echo $!')
ok=
for i in $(seq 60); do
  if curl -fsS http://localhost:8080/api/state >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
cat /tmp/hub.log
[ -n "$ok" ] || { echo "the hub didn't answer on :8080" >&2; exit 1; }
curl -fsS http://localhost:8080/openapi.json > /tmp/openapi.json
/opt/polarplot/venv/bin/python -c 'import json, sys; assert json.load(open("/tmp/openapi.json"))["info"]["version"] == sys.argv[1]' "$expected"
curl -fsS http://localhost:8080/ | grep -qi "<html" || { echo "no web app at /" >&2; exit 1; }
test -f /home/plotuser/.local/share/polarplot/firmware/fw_key.py || { echo "no key in the user's data folder" >&2; exit 1; }
test ! -e /opt/polarplot/firmware/fw_key.py || { echo "a key was written into /opt" >&2; exit 1; }
su plotuser -c 'polarplot key' | grep -q "/home/plotuser/.local/share/polarplot/firmware/fw_key.py"
kill "$HUB_PID" 2>/dev/null || true      # (minimal images have no pkill)
sleep 1

apt-get remove -y -qq polarplot >/dev/null
test ! -e /opt/polarplot || { echo "/opt/polarplot left behind:"; find /opt/polarplot | head; exit 1; }
echo "smoke test passed"
