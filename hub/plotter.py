"""Connection to the plotter firmware (server.py on the ESP32, TCP port 2323).

Every line sent gets exactly one reply line ("ok ..." or "error: ..."). G-code replies are held
back while the plotter's 40-line queue is full, so a command can block for a while. That's why
there are separate connections: one only polls STATUS (so the status never freezes), one for
manual commands, and the spooler opens its own for streaming jobs.
"""
import asyncio
import json
import logging

log = logging.getLogger("hub.plotter")


class NotConnected(Exception):
    pass


class LineConn:
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer
        self.lock = asyncio.Lock()

    @classmethod
    async def open(cls, host, port, timeout=5.0):
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        return cls(r, w)

    async def send(self, line):
        self.w.write((line.strip() + "\n").encode())
        await self.w.drain()

    async def recv(self, timeout=None):
        data = await asyncio.wait_for(self.r.readline(), timeout) if timeout else await self.r.readline()
        if not data:
            raise ConnectionError("plotter closed the connection")
        return data.decode(errors="replace").strip()

    async def ask(self, line, timeout=60.0):
        async with self.lock:
            await self.send(line)
            return await self.recv(timeout)

    async def close(self):
        try:
            self.w.close()
            await self.w.wait_closed()
        except Exception:  # noqa
            pass


class PlotterLink:
    POLL_S = 0.25

    def __init__(self, settings, on_change):
        self.settings = settings
        self.on_change = on_change            # async callback(link) when status/connection changes
        self.connected = False
        self.status = None                    # last STATUS dict from the firmware
        self.error = ""
        self._cmd = None
        self._task = None
        self._wake = asyncio.Event()

    @property
    def addr(self):
        p = self.settings["plotter"]
        return p["host"], int(p["port"])

    def start(self):
        self._task = asyncio.create_task(self._run())

    def reconnect(self):
        """Settings changed (e.g. a new address): drop the connections and start over."""
        self._wake.set()

    async def _set(self, connected, status=None, error=""):
        changed = (connected != self.connected or error != self.error or
                   (status is not None and status != self.status))
        self.connected, self.error = connected, error
        if status is not None:
            self.status = status
        if changed:
            await self.on_change(self)

    async def _run(self):
        backoff = 1.0
        while True:
            host, port = self.addr
            poll = None
            try:
                poll = await LineConn.open(host, port)
                self._cmd = await LineConn.open(host, port)
                backoff = 1.0
                log.info("connected to plotter %s:%s", host, port)
                status_err = None
                self._wake.clear()
                while not self._wake.is_set():
                    reply = await poll.ask("STATUS", timeout=15.0)   # the plotter can stall for seconds (flash writes, Wi-Fi)
                    if reply.startswith("ok "):
                        await self._set(True, json.loads(reply[3:]))
                        status_err = None
                    else:
                        # It answered, so the link is fine: an error here is a firmware bug, and dropping the
                        # connection over it would only loop (and lock out the commands that could fix it).
                        if reply != status_err:
                            log.warning("STATUS failed (still connected): %s", reply)
                        status_err = reply
                        await self._set(True)
                    try:
                        await asyncio.wait_for(self._wake.wait(), self.POLL_S)
                    except asyncio.TimeoutError:
                        pass
            except Exception as e:  # noqa
                msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
                if self.connected:
                    log.warning("plotter connection lost: %s", msg)
                await self._set(False, error=msg)
            finally:
                for c in (poll, self._cmd):
                    if c:
                        await c.close()
                self._cmd = None
            if self._wake.is_set():
                self._wake.clear()
                continue
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10.0)

    async def command(self, line, timeout=60.0):
        """Send one line on the command connection, return the reply."""
        if not self.connected or self._cmd is None:
            raise NotConnected("the plotter is not connected")
        return await self._cmd.ask(line, timeout)

    async def open_stream(self):
        host, port = self.addr
        return await LineConn.open(host, port)

    def motors(self):
        if self.status and self.status.get("motors"):
            return self.status["motors"]
        return self.settings["motors_fallback"]
