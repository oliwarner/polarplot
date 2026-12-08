#!/usr/bin/env python3
"""Run by ippeveprinter for each printed document: hand it to the hub, which makes jobs of it.
Standard library only. ippeveprinter passes the job's settings as IPP_* environment variables.
Lines starting ERROR:/INFO: on stderr show up on the device that printed."""
import json
import os
import sys
import urllib.error
import urllib.request
import uuid


def main():
    if len(sys.argv) < 2:
        print("ERROR: no document", file=sys.stderr)
        return 1
    path = sys.argv[1]
    hub = os.environ.get("POLARPLOT_HUB", "http://127.0.0.1:8080")
    fields = {
        "content_type": os.environ.get("CONTENT_TYPE", ""),
        "name": os.environ.get("IPP_JOB_NAME", "") or os.environ.get("IPP_DOCUMENT_NAME", ""),
        "media": os.environ.get("IPP_MEDIA", ""),
        "media_col": os.environ.get("IPP_MEDIA_COL", ""),
        "orientation": os.environ.get("IPP_ORIENTATION_REQUESTED", ""),
        "quality": os.environ.get("IPP_PRINT_QUALITY", ""),
        "optimize": os.environ.get("IPP_PRINT_CONTENT_OPTIMIZE", ""),
        "user": os.environ.get("IPP_JOB_ORIGINATING_USER_NAME", ""),
    }
    boundary = uuid.uuid4().hex
    body = bytearray()
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="document"\r\n'
             f"Content-Type: {fields['content_type'] or 'application/octet-stream'}\r\n\r\n").encode()
    with open(path, "rb") as f:
        body += f.read()
    body += f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{hub}/api/print", data=bytes(body), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    print("INFO: sending to Polar Plot", file=sys.stderr)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            jobs = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("detail", "")
        except ValueError:
            msg = ""
        print(f"ERROR: {msg or e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"ERROR: the Polar Plot hub isn't answering ({e})", file=sys.stderr)
        return 1
    print(f"INFO: {len(jobs)} draft job(s) added to Polar Plot", file=sys.stderr)
    print(f"ATTR: job-impressions={len(jobs)} job-impressions-completed={len(jobs)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
