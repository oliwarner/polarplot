# Setting up the hub

The hub is the plotter's always-on companion: it serves the web app, keeps the queue, turns pictures and PDFs into drawings, streams jobs to the plotter, sends it firmware updates, and pretends to be a network printer. It runs on any always-on Linux computer on the same network as the plotter: a desktop, a home server, or a Raspberry Pi 4 or 5 with a 64-bit OS (turning photos into drawings is slower there).

Set the hub up before the plotter: the plotter's first install copies the hub's firmware-update key across.

## 1. Install

### From the .deb (Debian 12+, Ubuntu 22.04+, Raspberry Pi OS 64-bit)

Download `polarplot_<version>_amd64.deb`, or `_arm64` for a Raspberry Pi, from [the latest release](https://github.com/oliwarner/polarplot/releases/latest), then:

```sh
sudo apt install ./polarplot_*.deb
sudo usermod -aG dialout $USER      # to use the plotter's USB port for its setup; then log out and in
```

Everything goes in `/opt/polarplot`, with its own Python and libraries, so the system's Python doesn't matter. It gives you one command, `polarplot`: `polarplot service` runs the hub as a service (step 3), `polarplot hub` runs it in the terminal (step 2), and `polarplot setup` sets up the plotter (step 5). Your settings and jobs are kept in your home folder, as below, so removing or upgrading the package leaves them alone. Skip to the optional packages.

### From the tarball (any other Linux: Fedora, Arch, openSUSE...)

Download `polarplot-<version>-linux-x86_64.tar.gz`, or `-aarch64` for a Raspberry Pi, from the same release. It's the same as the .deb and needs nothing from the system but glibc 2.28 or later:

```sh
tar xzf polarplot-*-linux-*.tar.gz && cd polarplot-*/
./install.sh                  # for you: ~/.local/opt/polarplot, command in ~/.local/bin
sudo ./install.sh --system    # or for everyone: /opt/polarplot, command in /usr/local/bin
```

Then use `polarplot` as for the .deb. `polarplot service` writes the user service for wherever you installed it. To upgrade, run a newer tarball's `install.sh` the same way. Its `INSTALL.md` says how to remove it.

### From a checkout

You need Git and [uv](https://docs.astral.sh/uv/getting-started/installation/), which fetches Python 3.11 or later by itself if the system's is older.

```sh
git clone https://github.com/oliwarner/polarplot.git
cd polarplot
uv sync
```

Optional system packages, for Debian, Ubuntu and Raspberry Pi OS:

```sh
sudo apt install cups-ipp-utils poppler-utils avahi-daemon librsvg2-bin
```

| Package | Gives you |
|---|---|
| `cups-ipp-utils` | The network printer (print from a phone or laptop) |
| `poppler-utils` | PDFs: uploaded, and printed to it |
| `avahi-daemon` | The printer showing up by itself in print dialogs, and `plotter.local` names |
| `librsvg2-bin` | SVG files |

Without them everything else works.

## 2. First start

```sh
uv run python -m hub      # from the .deb: polarplot hub
```

Open `http://localhost:8080/` (or `http://<hub-computer>:8080/` from another device). Run it from the project folder: the hub finds its firmware and helper scripts from there.

On this first start the hub makes the plotter's **firmware-update key**, `fw_key.py`, in `firmware/` in a checkout or `~/.local/share/polarplot/firmware/` from the .deb: a random string, unique to your copy of the project, readable only by your user, and never committed. The plotter gets the same file over USB when you set it up, and refuses any update that doesn't carry it. Don't share it, and don't delete it: without it the hub can't update the plotter, and you'd need the USB cable to put a new one on.

Stop it with Ctrl-C once you've seen it start.

## 3. Run it as a service

```sh
./systemd/install.sh      # from the .deb: polarplot service
```

This installs a systemd **user** service, `polarplot-hub`, that starts at boot whether or not you're logged in, and restarts the hub if it stops. If it says so, run `sudo loginctl enable-linger $USER` once.

| | |
|---|---|
| Status | `systemctl --user status polarplot-hub` |
| Log, live | `journalctl --user -u polarplot-hub -f` |
| Restart | `systemctl --user restart polarplot-hub` |
| Stop it starting at boot | `systemctl --user disable --now polarplot-hub` |

## 4. Network

The hub and the plotter must be able to reach each other on these ports. If the hub's computer has a firewall, open the incoming ones (with ufw: `sudo ufw allow 8080/tcp`, and so on).

| Port | Direction | What |
|---|---|---|
| **8080** TCP | in, from your devices | The web app and API |
| **2324** UDP | in, from the plotter | The plotter's "I'm here" announcement, so the hub finds it, and follows it if its address changes |
| 2323 TCP | out, to the plotter | G-code, control and firmware updates |
| 8631 TCP | in, from your devices | The network printer (IPP) |
| 5353 UDP | both ways | mDNS (avahi), for the printer and `.local` names |

Some routers keep Wi-Fi devices apart ("client isolation", or a guest network). Keep the plotter off those. If the plotter and the hub are on different subnets, the plotter can still find the hub when `HUB` is set in its `wifi_secrets.py` (the USB setup does that), and the printer needs your router's mDNS reflector.

**There's no login.** Anyone who can reach port 8080 can use the plotter. Keep it on your home network: for remote use, put it behind a VPN or an authenticating reverse proxy, never straight onto the internet.

## 5. Set up the plotter

With the hub installed, set the plotter up over USB from this same folder:

```sh
uv run --group flash tools/setup_plotter.py      # from the .deb: polarplot setup
```

See [firmware/README.md](../firmware/README.md#first-install-usb). It points the hub at the plotter when it's done.

If you set the plotter up from a different computer from the hub's, copy the hub's `fw_key.py` to the same place on that computer first, and give the setup `--hub-ip <hub's address>`.

## Where things are kept

| | |
|---|---|
| `~/.config/polarplot/hub.json` | Settings: the plotter's address, pens, speeds, printer. Edited from the Settings tab; the file is plain JSON |
| `~/.local/share/polarplot/` | Jobs, uploaded pictures, history, autosaves, and the subject cut-out model (176 MB, downloaded the first time it's used) |
| `firmware/fw_key.py` (project folder), or `~/.local/share/polarplot/firmware/fw_key.py` from the .deb | The firmware-update key, and the plotter's `wifi_secrets.py` beside it |

To back up the hub, copy those three. To move it to another computer, put them in the same places there.

The port and address the hub listens on are in `hub.json` under `"http"` (default `{"host": "0.0.0.0", "port": 8080}`). Restart the hub after changing them.

## Updating

From the .deb: install the new release's .deb the same way, then `systemctl --user restart polarplot-hub`. From a checkout:

```sh
cd polarplot
git pull
uv sync
systemctl --user restart polarplot-hub
```

Then open **Settings → Plotter firmware**: if the new version changed the firmware, it offers **Update firmware**, which sends it over Wi-Fi. The plotter rolls the update back by itself if it doesn't start.
