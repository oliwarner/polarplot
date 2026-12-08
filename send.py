#!/usr/bin/env python3
"""Send a G-code file to the Polar Plot hub as a job (standard library only).

  python3 send.py drawing.gcode                     add it as a draft
  python3 send.py drawing.gcode --queue             add it to the end of the queue
  python3 send.py drawing.gcode --flip-y            for files whose Y axis points up (Inkscape etc.)
  python3 send.py drawing.gcode --hub otherpc:8080  hub somewhere else (default localhost:8080)

The hub normalises the file (arcs, Z pen moves, units), places it on the paper and queues it.
Starting it is always done by hand in the web client: http://<hub>:8080/
"""
import argparse
import json
import sys
import urllib.request
import uuid
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--hub", default="localhost:8080")
    ap.add_argument("--name")
    ap.add_argument("--queue", action="store_true")
    ap.add_argument("--flip-y", action="store_true")
    a = ap.parse_args()

    path = Path(a.file)
    boundary = uuid.uuid4().hex
    fields = {"name": a.name or path.stem, "queue": str(a.queue).lower(), "flip_y": str(a.flip_y).lower()}
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
             f"Content-Type: text/plain\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"http://{a.hub}/api/jobs/upload", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        job = json.load(urllib.request.urlopen(req, timeout=60))
    except urllib.error.HTTPError as e:
        sys.exit(f"hub refused it: {json.load(e).get('detail', e)}")
    except OSError as e:
        sys.exit(f"can't reach the hub at {a.hub}: {e}")
    s = job["stats"]
    print(f"{job['name']}: {job['state']} · {s['lines']} lines · {s['draw_len'] / 1000:.1f} m of line · "
          f"about {s['est_s'] / 60:.1f} min")
    for w in job.get("warnings", []):
        print("  note:", w)
    print(f"Start it from the Queue tab: http://{a.hub}/")


if __name__ == "__main__":
    main()
