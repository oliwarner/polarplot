"""Job store: one folder per job under <data>/jobs/<id>/ (job.json, program.gcode, source image,
thumb.png). Every job is a draft until you print it; nothing starts by itself. Archived jobs are just
hidden out of the way (`archived`), whatever their state."""
import json
import shutil
import time
import uuid
from pathlib import Path

from hub.config import migrate_speeds

STATES = ("draft", "printing", "paused", "done", "stopped", "interrupted", "failed")
RESUMABLE = ("stopped", "interrupted", "failed")


class Job(dict):
    """A job is a plain dict (so it serialises as-is) with a few helpers."""

    @property
    def id(self):
        return self["id"]


class JobStore:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / "jobs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs = {}
        for d in self.root.iterdir():
            f = d / "job.json"
            if f.exists():
                try:
                    job = Job(json.loads(f.read_text()))
                    self.jobs[job["id"]] = job
                except ValueError:
                    pass
        for job in self.jobs.values():
            if migrate_speeds(job):            # pens' speeds from mm/min to mm/s (the same real speed)
                self.save(job, touch=False)
            if job["state"] == "queued":       # from before there was no queue: back to a draft
                job["state"] = "draft"
                job.pop("order", None)
                self.save(job, touch=False)
            # a job that was printing when the hub stopped is now interrupted, never silently resumed
            if job["state"] in ("printing", "paused"):
                job["state"] = "interrupted"
                self.add_log(job, "the hub restarted while this job was printing")
                self.save(job)

    def dir(self, job_id):
        return self.root / job_id

    def save(self, job, touch=True):
        if touch or "updated" not in job:
            job["updated"] = time.time()
        d = self.dir(job["id"])
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "job.json.tmp"
        tmp.write_text(json.dumps(job, indent=1))
        tmp.replace(d / "job.json")

    def create(self, name, source, program, size, offset, paper, extra=None):
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        job = Job(id=jid, name=name or "untitled", created=time.time(), state="draft", archived=False,
                  source=source, size=size, offset=offset, paper=dict(paper), stats=self.stats(program),
                  warnings=program.warnings, progress=dict(lines_done=0, started=None, finished=None),
                  log=[])
        if extra:
            job.update(extra)
        d = self.dir(jid)
        d.mkdir(parents=True)
        (d / "program.gcode").write_text("\n".join(program.lines) + "\n")
        self.jobs[jid] = job
        self.save(job)
        return job

    @staticmethod
    def stats(program):
        return dict(lines=len(program.lines), draw_len=round(program.draw_len), travel_len=round(program.travel_len),
                    est_s=round(program.total, 1), bbox=[round(v, 2) for v in program.bbox()])

    def replace_program(self, job, program):
        """New G-code for an existing job (it was edited): progress starts again from the top."""
        (self.dir(job["id"]) / "program.gcode").write_text("\n".join(program.lines) + "\n")
        job["stats"] = self.stats(program)
        job["warnings"] = program.warnings
        job["progress"] = dict(lines_done=0, started=None, finished=None)
        self.save(job)

    def get(self, job_id):
        return self.jobs.get(job_id)

    def program_text(self, job):
        return (self.dir(job["id"]) / "program.gcode").read_text()

    def delete(self, job):
        self.jobs.pop(job["id"], None)
        shutil.rmtree(self.dir(job["id"]), ignore_errors=True)

    def listing(self):
        """What's printing first, then the rest by when it last changed, newest first."""
        active = [j for j in self.jobs.values() if j["state"] in ("printing", "paused")]
        rest = sorted((j for j in self.jobs.values() if j["state"] not in ("printing", "paused")),
                      key=lambda j: j.get("updated") or j["created"], reverse=True)
        return active + rest

    @staticmethod
    def add_log(job, text):
        job.setdefault("log", []).append([round(time.time()), text])
        job["log"] = job["log"][-50:]
