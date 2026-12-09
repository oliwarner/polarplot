# Installing Polar Plot from the tarball

This is the same as the .deb, for Linux distributions that don't use .debs (Fedora, Arch, openSUSE and
others). It needs glibc 2.28 or later (any distribution from 2019 on) and nothing else: it brings its own Python.

```sh
tar xzf polarplot-*-linux-*.tar.gz
cd polarplot-*/
./install.sh                    # for you: ~/.local/opt/polarplot, and ~/.local/bin/polarplot
sudo ./install.sh --system      # or for everyone: /opt/polarplot, and /usr/local/bin/polarplot
```

Then, as the user who'll run the plotter:

```sh
polarplot service      # run the hub now and at every boot: http://localhost:8080/
polarplot setup        # set up the plotter, plugged in over USB
```

`polarplot` on its own lists everything it does. For the USB port, join the group that owns it
(`dialout`, or `uucp` on Arch) and log in again.

Optional extras, from your distribution: `ippeveprinter` (CUPS, for the network printer),
`pdftocairo` (Poppler, for PDFs), `rsvg-convert` (librsvg, for SVG files) and Avahi (so the printer
and `plotter.local` show up by themselves).

**Upgrading:** unpack the new tarball and run its `install.sh` the same way, then
`systemctl --user restart polarplot-hub`. **Removing:** `systemctl --user disable --now polarplot-hub`,
then delete the install folder, the `polarplot` link, and `~/.config/systemd/user/polarplot-hub.service`.
Your settings and jobs are in `~/.config/polarplot` and `~/.local/share/polarplot`.

More: https://github.com/oliwarner/polarplot/blob/main/docs/hub-setup.md
