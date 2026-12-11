#!/bin/sh
# Install a built tarball on a clean, non-Debian Linux (Fedora, Arch... a container in CI) and check the
# hub starts and serves its web app, both installed for one user and system-wide. As root.
#     packaging/smoke-test-tarball.sh dist/polarplot-0.1.0-linux-x86_64.tar.gz
set -eux
TGZ=$(realpath "$1")
# only what the test itself needs (curl, useradd, su): Polar Plot needs nothing from the system
need=
for c in curl useradd su tar gzip; do command -v $c >/dev/null || need=1; done
if [ -n "$need" ]; then
  if command -v dnf >/dev/null; then dnf install -y -q curl shadow-utils util-linux tar gzip >/dev/null
  elif command -v pacman >/dev/null; then pacman -Sy --noconfirm --needed curl shadow util-linux tar gzip >/dev/null
  elif command -v zypper >/dev/null; then zypper -n -q install curl shadow util-linux tar gzip >/dev/null
  elif command -v apt-get >/dev/null; then apt-get update -qq && apt-get install -y -qq curl >/dev/null
  fi
fi

check_hub() {   # user: the hub, run as that user, serves and keeps its key in that user's home
  user=$1
  pid=$(su "$user" -c 'export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"; polarplot hub > /tmp/hub-$USER.log 2>&1 & echo $!')
  ok=
  for i in $(seq 60); do
    if curl -fsS http://localhost:8080/api/state >/dev/null 2>&1; then ok=1; break; fi
    sleep 1
  done
  cat "/tmp/hub-$user.log"
  [ -n "$ok" ] || { echo "the hub didn't answer on :8080" >&2; exit 1; }
  curl -fsS http://localhost:8080/ | grep -qi "<html" || { echo "no web app at /" >&2; exit 1; }
  test -f "/home/$user/.local/share/polarplot/firmware/fw_key.py" || { echo "no key in $user's data folder" >&2; exit 1; }
  kill "$pid" 2>/dev/null || true
  sleep 2
}

mkdir -p /tmp/unpack && tar -C /tmp/unpack -xzf "$TGZ"
SRC=$(echo /tmp/unpack/polarplot-*)

echo "== for one user"
useradd -m plotuser
cp -a "$SRC" /home/plotuser/pp && chown -R plotuser /home/plotuser/pp
su plotuser -c '/home/plotuser/pp/install.sh'
test -L /home/plotuser/.local/bin/polarplot
grep -q "^home = /home/plotuser/.local/opt/polarplot/" /home/plotuser/.local/opt/polarplot/venv/pyvenv.cfg
su plotuser -c '/home/plotuser/.local/opt/polarplot/venv/bin/mpy-cross --version'
su plotuser -c '/home/plotuser/.local/opt/polarplot/venv/bin/python -m esptool version' >/dev/null
su plotuser -c '/home/plotuser/.local/bin/polarplot setup --help' >/dev/null
# polarplot service writes a unit that runs this copy (systemd isn't running here: stand-ins for it)
mkdir -p /tmp/stub && printf '#!/bin/sh\nexit 0\n' > /tmp/stub/systemctl && cp /tmp/stub/systemctl /tmp/stub/loginctl
chmod +x /tmp/stub/*
su plotuser -c 'PATH=/tmp/stub:$PATH /home/plotuser/.local/bin/polarplot service'
grep -q '^ExecStart="/home/plotuser/.local/opt/polarplot/bin/polarplot" hub' /home/plotuser/.config/systemd/user/polarplot-hub.service
check_hub plotuser
# again over the top (an upgrade)
out=$(su plotuser -c '/home/plotuser/pp/install.sh')
echo "$out" | grep -q Replacing

echo "== for everyone"
"$SRC/install.sh" --system
test -L /usr/local/bin/polarplot
useradd -m otheruser
check_hub otheruser
test ! -e /opt/polarplot/firmware/fw_key.py || { echo "a key was written into /opt" >&2; exit 1; }
echo "tarball smoke test passed"
