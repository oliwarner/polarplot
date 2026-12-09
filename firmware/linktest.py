# linktest.py - checks, over USB, that the board joins your Wi-Fi and that it and the hub's computer can
# reach each other both ways, before the firmware is installed. tools/setup_plotter.py runs it. It reads
# wifi_secrets.py from the folder mpremote mounts, so the password only travels over the USB cable.
# Never copied to the board.
import socket
import time

import wifi_secrets

TCP_PORT = 2323                 # the G-code server's port: the hub will connect to this


def wifi(timeout_s=30):
    import network
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    try:
        wlan.config(hostname=getattr(wifi_secrets, "HOSTNAME", "plotter"))
    except Exception:
        pass
    if not wlan.isconnected():
        wlan.connect(wifi_secrets.SSID, wifi_secrets.PASSWORD)
        t = time.ticks_add(time.ticks_ms(), timeout_s * 1000)
        while not wlan.isconnected() and time.ticks_diff(t, time.ticks_ms()) > 0:
            time.sleep_ms(250)
    if not wlan.isconnected():
        # 201 no access point of that name, 202 wrong password, 203/204 handshake or association failed
        print("LINK: wifi failed %d" % wlan.status())
        return None
    ip = wlan.ifconfig()[0]
    print("LINK: ip %s" % ip)
    return ip


def run(hub_ip, udp_port, token, wait_s=25):
    """Join Wi-Fi, send `token` to the hub's computer over UDP (as the boot announcement will), and
    answer one TCP connection on the server's port (as the hub will make)."""
    if not wifi():
        return
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    addr = socket.getaddrinfo(hub_ip, udp_port)[0][-1]
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", TCP_PORT))
    srv.listen(1)
    srv.settimeout(0.5)
    t = time.ticks_add(time.ticks_ms(), wait_s * 1000)
    try:
        while time.ticks_diff(t, time.ticks_ms()) > 0:
            try:
                u.sendto(("polarplot-setup " + token).encode(), addr)
            except OSError:
                pass
            try:
                c, _ = srv.accept()
            except OSError:
                continue
            c.settimeout(5)
            line = c.readline()
            if line.strip() == token.encode():
                c.write(b"ok\n")
                print("LINK: tcp ok")
            c.close()
            return
        print("LINK: no tcp")
    finally:
        srv.close()
        u.close()
