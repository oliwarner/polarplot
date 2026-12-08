# wifi_secrets.py - your Wi-Fi details. Copy this file to wifi_secrets.py, fill it in, then copy it
# to the board:   mpremote cp wifi_secrets.py :wifi_secrets.py
SSID = ""
PASSWORD = ""
HOSTNAME = "plotter"     # the board's name on the network (plotter.local where mDNS works)
HUB = ""                 # optional: IP of the computer running the hub, so a fresh board can announce
                         # itself before the hub has ever connected (needed across subnets)
