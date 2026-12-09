"""Autosaves: the job editor's unsaved work, kept on the hub so a refresh (or a phone that went to
sleep) loses nothing, and work started at the computer can be carried on at the wall.

One file per piece of work under <data>/autosave/<key>.json. The key is "new-<random>" for a job
that hasn't been saved yet, or the job's id for changes to an existing job (so there's at most one
set of unsaved changes per job). The web app owns what's inside (`state`); the hub only keeps it and
throws it away when it no longer means anything:

- after KEEP_DAYS untouched (unsaved work you've walked away from for a week isn't coming back),
- when its job has been deleted, or saved since (the saved version is newer than the changes),
- past MAX_NEW unsaved new jobs, the oldest first.
"""
import json
import re
import time
from pathlib import Path

from hub.config import migrate_speeds

KEEP_DAYS = 7
MAX_NEW = 10
MAX_BYTES = 2_000_000
KEY = re.compile(r"^[A-Za-z0-9-]{1,64}$")


class Autosaves:
    def __init__(self, data_dir, store):
        self.root = Path(data_dir) / "autosave"
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = store

    def _path(self, key):
        if not KEY.match(key or ""):
            raise ValueError("bad autosave key")
        return self.root / f"{key}.json"

    def _read(self, p):
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return None

    def _stale(self, a, now):
        if not a or now - a.get("saved", 0) > KEEP_DAYS * 86400:
            return True
        jid = a.get("job_id")
        if jid:
            job = self.store.get(jid)
            # gone, or saved after these changes were made (by this editor or another): the job wins
            if not job or (job.get("updated") or 0) > a.get("saved", 0) + 1:
                return True
        return False

    def listing(self):
        """Every autosave that still means something, newest first, without its contents."""
        now = time.time()
        out = []
        for p in self.root.glob("*.json"):
            a = self._read(p)
            if self._stale(a, now):
                p.unlink(missing_ok=True)
                continue
            out.append({"key": p.stem, "job_id": a.get("job_id"), "name": a.get("name") or "",
                        "image_id": a.get("image_id"), "saved": a.get("saved")})
        out.sort(key=lambda a: a["saved"] or 0, reverse=True)
        news = [a for a in out if not a["job_id"]]
        for a in news[MAX_NEW:]:
            self._path(a["key"]).unlink(missing_ok=True)
        drop = {a["key"] for a in news[MAX_NEW:]}
        return [a for a in out if a["key"] not in drop]

    def get(self, key):
        p = self._path(key)
        a = self._read(p) if p.exists() else None
        if a is not None and self._stale(a, time.time()):
            p.unlink(missing_ok=True)
            return None
        if a is not None and migrate_speeds(a.get("state")):     # made when speeds were mm/min
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(a))
            tmp.replace(p)
        return a

    def put(self, key, body):
        jid = body.get("job_id") or None
        if jid and not self.store.get(jid):
            raise KeyError("no such job")
        if jid and key != jid:
            raise ValueError("changes to a job are kept under its id")
        a = {"key": key, "job_id": jid, "name": str(body.get("name") or "")[:120],
             "image_id": body.get("image_id") if isinstance(body.get("image_id"), str) else None,
             "saved": time.time(), "state": body.get("state")}
        text = json.dumps(a)
        if len(text) > MAX_BYTES:
            raise ValueError("too big to autosave")
        p = self._path(key)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(p)
        return {k: v for k, v in a.items() if k != "state"}

    def delete(self, key):
        self._path(key).unlink(missing_ok=True)
