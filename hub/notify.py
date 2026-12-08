"""Telling people when the plotter needs them: a pen change, a job finished or interrupted.

Every open web page gets a "notify" message (it chimes, vibrates and shows a notification where the
browser allows it). Browsers only allow notifications from https or localhost pages, so for a phone
in your pocket there's also a push URL (Settings -> Notifications): the message is POSTed there as
plain text with a Title header, which is what ntfy (https://ntfy.sh, or your own ntfy server)
expects. Any other service that takes a plain POST works too.
"""
import asyncio
import base64
import logging
import time
import urllib.request

log = logging.getLogger("hub.notify")


def _header(text):
    """HTTP headers are latin-1: send anything else as an RFC 2047 encoded word (ntfy decodes it)."""
    try:
        text.encode("ascii")
        return text
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode() + "?="


def post(url, title, text, tags="", priority="default"):
    req = urllib.request.Request(url, data=text.encode(), method="POST", headers={
        "Title": _header(title), "Tags": tags, "Priority": priority, "Content-Type": "text/plain; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status


class Notifier:
    TAGS = {"pen_change": ("lower_left_fountain_pen", "high"), "job_end": ("white_check_mark", "default"),
            "job_problem": ("warning", "high"), "test": ("bell", "default")}

    def __init__(self, hub):
        self.hub = hub

    async def send(self, kind, title, text, data=None):
        """kind: pen_change | job_end | job_problem | test. `data` goes to the web pages only."""
        await self.hub.broadcast({"type": "notify", "kind": kind, "title": title, "text": text,
                                  "t": time.time(), "data": data or {}})
        cfg = self.hub.settings["notify"]
        url = (cfg.get("url") or "").strip()
        wanted = kind == "test" or cfg.get("job_end" if kind == "job_problem" else kind, True)
        if not url or not wanted:
            return None
        tags, priority = self.TAGS.get(kind, ("", "default"))
        try:
            await asyncio.get_running_loop().run_in_executor(None, post, url, title, text, tags, priority)
            return None
        except Exception as e:  # noqa
            log.warning("couldn't send a notification to %s: %s", url, e)
            return str(e)
