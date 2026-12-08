# fwsafe.py - the safety net for over-the-air firmware updates, plus the boot counter.
# Installed over USB with boot.py and main.py; an OTA update never replaces these three.
#
# An update stages new files, keeps the old ones as <name>.bak, writes fw_pending.json and restarts.
# On the next boots:
#   - boot.py counts the attempt. A third attempt means the new firmware has failed twice: roll back.
#   - boot.py also arms a timer: if the server hasn't confirmed itself within CONFIRM_S, roll back.
#   - main.py rolls back at once if the new server crashes.
#   - server.py calls confirm() once it is up and listening, which ends the trial.
import json
import os

PENDING = "fw_pending.json"
BOOTS = "boots.json"
LAST = "fw_last.json"
CONFIRM_S = 90
_timer = None


def _exists(p):
    try:
        os.stat(p)
        return True
    except OSError:
        return False


def _read(p, default):
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(p, d):
    with open(p + ".tmp", "w") as f:
        json.dump(d, f)
    if _exists(p):
        os.remove(p)
    os.rename(p + ".tmp", p)


def pending():
    return _read(PENDING, None)


def start_trial(files):
    """Called by the server after it has swapped new files in: the next boots are on trial."""
    _write(PENDING, {"files": list(files), "tries": 0})


def rollback(reason=""):
    p = pending() or {"files": []}
    for name in p.get("files", []):
        if _exists(name + ".bak"):
            if _exists(name):
                os.remove(name)
            os.rename(name + ".bak", name)
    if _exists(PENDING):
        os.remove(PENDING)
    _write(LAST, {"result": "rolled back", "reason": reason})
    print("fwsafe: ROLLED BACK:", reason)


def confirm():
    """The new firmware is up and serving: keep it."""
    p = pending()
    if p is not None:
        os.remove(PENDING)
        _write(LAST, {"result": "ok", "files": p.get("files", [])})


def last_result():
    return _read(LAST, None)


def boot_count():
    return _read(BOOTS, {"n": 0})["n"]


def boot():
    """From boot.py, on every power-up."""
    b = _read(BOOTS, {"n": 0})
    b["n"] += 1
    _write(BOOTS, b)
    p = pending()
    if p is not None:
        p["tries"] = p.get("tries", 0) + 1
        _write(PENDING, p)
        if p["tries"] > 2:
            rollback("the new firmware failed to start twice")
        else:
            _arm_timer()
    return b["n"]


def _arm_timer():
    global _timer
    try:
        from machine import Timer, reset

        def check(_t):
            if pending() is not None:
                rollback("the new firmware did not come up within %d s" % CONFIRM_S)
                reset()

        _timer = Timer(0)
        _timer.init(mode=Timer.ONE_SHOT, period=CONFIRM_S * 1000, callback=check)
    except Exception as e:  # noqa
        print("fwsafe: no timer:", e)
