"""Hub settings: ~/.config/polarplot/hub.json, with environment overrides for testing."""
import copy
import json
import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("POLARPLOT_CONFIG", Path.home() / ".config" / "polarplot"))
DATA_DIR = Path(os.environ.get("POLARPLOT_DATA", Path.home() / ".local" / "share" / "polarplot"))
CONFIG_FILE = CONFIG_DIR / "hub.json"
FIRMWARE_DIR = Path(__file__).resolve().parents[1] / "firmware"

PAPERS = {"A4 portrait": (210, 297), "A4 landscape": (297, 210), "A3 portrait": (297, 420),
          "A3 landscape": (420, 297), "A2 portrait": (420, 594), "A2 landscape": (594, 420), "A5 portrait": (148, 210), "A5 landscape": (210, 148),
          "Letter portrait": (216, 279), "Custom": None}

# Pen presets: the built-in kinds of pen, with sane defaults, and the user's own (brands and models,
# kept in settings "pen_presets", which can also change a built-in). Every preset is an ink profile:
#   width     the nib's line on paper, mm
#   bleed     how much wider the ink spreads at the reference speed, mm (more when slower: pen_line_width)
#   speed     its own drawing speed, mm/s ("" = the global speed)
#   dot       the blot left where the pen lands, mm (shown in the preview)
#   gap       the least clear paper to leave between neighbouring lines, mm (spacing is widened to keep it)
#   cross     whether its lines may cross (wet ink redissolves: no cross-hatching)
#   one_way   draw rows all in one direction (nibs that lay ink differently pushing and pulling)
#   dry       seconds the ink takes to dry: rows next to each other are drawn apart (alternate rows first)
#   color     its usual colour (a new pen of this kind starts in it), "" = none
#   papers    the paper types it suits ([] = any); printing it on another gets a warning
#   wet       a wet-tipped pen (felt tip, gel, marker): its ink can lift and bleed into other pens' lines
#   solvent   solvent-based ink (alcohol, paint markers): dissolves and smears whatever's under it, so it
#             goes down before other pens, not over them
#   lift      extra pen lift for this pen, servo us past the up position (holders that need more clearance)
PEN_FIELDS = {"label": "", "base": "", "color": "", "width": 0.4, "bleed": 0.0, "speed": "", "dot": 0.0, "gap": 0.0,
              "cross": True, "one_way": False, "dry": 0.0, "papers": [], "wet": False, "solvent": False, "lift": 0.0}

# Paper types, chosen when a job is printed. Pens are measured (test card) on 80 gsm printer paper; the
# others change that: bleed (and the landing blot) x bleed, drying time x dry. glossy: ink sits on top
# (wet pens bead and smear); rough: a texture that eats fine nibs and breaks thin lines.
MEDIA = {
    "printer": {"label": "Printer paper (80 gsm)", "bleed": 1.0, "dry": 1.0},
    "cartridge": {"label": "Cartridge / drawing paper", "bleed": 0.8, "dry": 1.1},
    "card": {"label": "Card", "bleed": 0.7, "dry": 1.3},
    "glossy": {"label": "Glossy / coated", "bleed": 0.3, "dry": 4.0, "glossy": True},
    "cardboard": {"label": "Cardboard", "bleed": 1.6, "dry": 0.8, "rough": True},
    "canvas": {"label": "Canvas (primed)", "bleed": 0.6, "dry": 2.0, "rough": True},
    "cotton": {"label": "Cotton / watercolour paper", "bleed": 1.4, "dry": 1.5, "rough": True},
    "tracing": {"label": "Tracing paper / vellum", "bleed": 0.4, "dry": 3.0, "glossy": True},
}
DEFAULT_MEDIA = "printer"
PEN_TYPES = {
    "biro": {"label": "Biro (ballpoint)", "width": 0.3, "bleed": 0.0, "dot": 0.0, "gap": 0.0, "cross": True,
             "one_way": False, "dry": 0.0, "papers": ["printer", "cartridge", "card", "cardboard", "cotton", "tracing"]},
    "fineliner": {"label": "Fineliner", "width": 0.4, "bleed": 0.05, "dot": 0.1, "gap": 0.0, "cross": True,
                  "one_way": False, "dry": 0.0, "papers": ["printer", "cartridge", "card", "cardboard", "cotton", "tracing"]},
    "gel": {"label": "Gel pen", "width": 0.5, "bleed": 0.1, "dot": 0.2, "gap": 0.1, "cross": True,
            "one_way": False, "dry": 3.0, "papers": ["printer", "cartridge", "card", "cotton"], "wet": True},
    "felt": {"label": "Felt tip", "width": 1.0, "bleed": 0.25, "dot": 0.4, "gap": 0.2, "cross": True,
             "one_way": False, "dry": 2.0, "papers": ["printer", "cartridge", "card", "cardboard", "canvas", "cotton"], "wet": True},
    "alcohol": {"label": "Alcohol marker", "width": 2.0, "bleed": 0.6, "dot": 0.8, "gap": 0.4, "cross": False,
                "one_way": True, "dry": 5.0, "papers": ["printer", "cartridge", "card", "tracing"], "wet": True, "solvent": True},
    "paint": {"label": "Paint marker", "width": 2.0, "bleed": 0.3, "dot": 1.0, "gap": 0.3, "cross": False,
              "one_way": True, "dry": 10.0, "papers": [], "wet": True, "solvent": True},
}


def pen_presets(settings):
    """Every pen preset: the built-ins (as changed by the user, if they were) and the user's own.
    -> {key: profile + {"builtin": bool, "changed": bool}}."""
    own = (settings.data if hasattr(settings, "data") else settings).get("pen_presets") or {}
    out = {}
    for k, v in PEN_TYPES.items():
        out[k] = {**PEN_FIELDS, **v, "base": k, **(own.get(k) or {}), "builtin": True, "changed": k in own}
    for k, v in own.items():
        if k not in PEN_TYPES:
            base = PEN_TYPES.get(v.get("base") or "", {})
            out[k] = {**PEN_FIELDS, **base, **v, "builtin": False, "changed": False}
    return out


BLEED_REF_SPEED = 30.0         # mm/s: the speed the bleed figures are for
MIN_SPEED = 1.0                # mm/s: the slowest drawing speed a pen or setting may ask for


def pen_line_width(width, bleed, speed):
    """The line a pen actually leaves: its nib plus the ink's spread at this speed (mm/s)."""
    if not bleed:
        return float(width)
    k = (BLEED_REF_SPEED / max(float(speed), MIN_SPEED)) ** 0.5
    return float(width) + float(bleed) * min(2.0, max(0.5, k))


def gcode_f(speed):
    """A speed in mm/s -> G-code's F, which is mm/min. Everything the hub keeps and shows is in mm/s;
    only the G-code sent to the plotter (and G-code files) speak mm/min."""
    return int(round(float(speed) * 60))


# ------------------------------------------------------------------ speeds were once kept in mm/min
# Settings "feeds" {draw, travel}, a pen's "feed", and an image job's params "feed" and "travel" were
# all mm/min. They're now "speeds", "speed" and "speed"/"travel_speed", in mm/s. These turn old ones into
# new ones (same real speed) wherever they're kept: settings, jobs, autosaves.

def _per_s(v):
    if v in (None, ""):
        return ""
    try:
        return round(float(v) / 60.0, 2)
    except (TypeError, ValueError):
        return ""


def migrate_speeds(obj):
    """Turn every old mm/min "feed" in obj (and the "travel" next to it, in a job's params) into mm/s,
    in place, however deep. -> whether anything changed."""
    changed = False
    if isinstance(obj, dict):
        if "feed" in obj and not isinstance(obj["feed"], (dict, list)):
            f = obj.pop("feed")
            if "speed" not in obj:
                obj["speed"] = _per_s(f)
            if "travel" in obj and isinstance(obj["travel"], (int, float)) and not isinstance(obj["travel"], bool):
                t = obj.pop("travel")
                obj.setdefault("travel_speed", _per_s(t))
            changed = True
        for v in obj.values():
            changed = migrate_speeds(v) or changed
    elif isinstance(obj, list):
        for v in obj:
            changed = migrate_speeds(v) or changed
    return changed


def migrate_settings(data):
    """Old settings (as read from hub.json, before the defaults are merged in) -> mm/s, in place."""
    changed = False
    feeds = data.pop("feeds", None)
    if isinstance(feeds, dict):
        speeds = data.setdefault("speeds", {})
        for k in ("draw", "travel"):
            if k in feeds and k not in speeds and _per_s(feeds[k]) != "":
                speeds[k] = _per_s(feeds[k])
        changed = True
    for k in ("pen_presets", "last_pen"):
        if data.get(k):
            changed = migrate_speeds(data[k]) or changed
    return changed

DEFAULTS = {
    "plotter": {"host": "plotter.local", "port": 2323},   # or its IP address
    "http": {"host": "0.0.0.0", "port": 8080},
    "board": {"w": 600.0, "h": 1200.0},
    # the paper currently stuck on the board (board mm, origin = board top-left)
    "paper": {"preset": "A4 portrait", "w": 210.0, "h": 297.0, "x": 150.0, "y": 150.0},
    "speeds": {"draw": 30.0, "travel": 60.0},   # mm/s: drawing and pen-up travel (a pen may set its own draw speed)
    # the pen of the last image job made: new jobs start with it (its type, colour, width, style...)
    "last_pen": None,
    "pen_presets": {},              # the user's pens (and changes to the built-in ones): see pen_presets()
    "jog": {"speed": 25.0, "move": 40.0},     # mm/s: jogging, and Go to / Move here
    "speed_limit": None,            # mm/s: the fastest the calibration speed test drew cleanly (None = not tested)
    # the resting cradle (a cup the gondola sits in): the firmware keeps its position; park after each job?
    # enabled: there is a cradle (until then the Control tab doesn't offer it and jobs never park)
    "cradle": {"enabled": False, "auto_park": False, "slack": 5.0, "pen_change": True},
    # a mark on the board to bring a lost gondola back to (Control tab, Free move): {"x", "y"} board mm,
    # or None. "It's at the target" then sets the pen position there, with nothing to type
    "target": None,
    # who to tell when the plotter needs someone: a push URL (e.g. an ntfy topic) and what to send
    "notify": {"url": "", "pen_change": True, "job_end": True},
    "motors_fallback": [[21.5, 32.0], [578.5, 32.0]],   # used until the plotter reports its own
    # over-the-air firmware: the plotter's files (firmware/ in this project). The update key isn't a
    # setting: it's in fw_key.py, made on the hub's first run (hub/firmware.py ensure_key, key_dir)
    "firmware": {"dir": str(FIRMWARE_DIR)},
    "announce_port": 2324,          # the plotter broadcasts "I'm here" on this UDP port
    "follow_announce": True,        # switch to the address the plotter announces if it changes
    # the network printer (IPP Everywhere / AirPrint): printed pages become jobs, never start by themselves
    "printer": {"enabled": True, "name": "Polar Plot", "port": 8631, "style": "auto",
                "margin": 10.0},
}


def _merge(base, upd):
    for k, v in upd.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


class Settings:
    def __init__(self, path=CONFIG_FILE):
        self.path = Path(path)
        self.data = copy.deepcopy(DEFAULTS)
        migrated = False
        try:
            saved = json.loads(self.path.read_text())
            migrated = migrate_settings(saved)
            _merge(self.data, saved)
        except (OSError, ValueError):
            pass
        if not (Path(self.data["firmware"]["dir"]) / "server.py").exists():   # a stale path (project moved)
            self.data["firmware"]["dir"] = str(FIRMWARE_DIR)
        env = os.environ.get("POLARPLOT_PLOTTER")          # host[:port]
        if env:
            host, _, port = env.partition(":")
            self.data["plotter"]["host"] = host
            if port:
                self.data["plotter"]["port"] = int(port)
        if os.environ.get("POLARPLOT_HTTP_PORT"):
            self.data["http"]["port"] = int(os.environ["POLARPLOT_HTTP_PORT"])
        if migrated:
            self.save()

    def __getitem__(self, k):
        return self.data[k]

    def update(self, upd):
        _merge(self.data, upd)
        preset = self.data["paper"].get("preset")
        if PAPERS.get(preset) and "w" not in upd.get("paper", {}):
            self.data["paper"]["w"], self.data["paper"]["h"] = PAPERS[preset]
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1))
        tmp.replace(self.path)
