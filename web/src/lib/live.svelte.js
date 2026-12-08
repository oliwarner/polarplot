// Everything the hub tells us, kept live over the WebSocket, plus what the page is showing.
import { api } from "./api.js";

export const live = $state({
  wsUp: false,
  connected: false,
  error: "",
  address: "",
  plotter: null, // last STATUS from the firmware
  spool: { phase: "idle" },
  penOk: true, // false after the plotter restarted, until the pen position is checked
  firmware: null, // {plotter, local, boot, update: {stage, pct, error}, announce}
  printer: null, // the network printer: {state, error, name, port}
  motors: [[21.5, 32], [578.5, 32]],
  settings: null,
  papers: {},
  calibration: null, // the 9-point calibration's state (Settings)
  media: {}, // paper types: {key: {label, bleed, dry, glossy?, rough?}}
  penTypes: {}, // kinds of pen: {key: {label, width, bleed}}
  jobsRev: 0, // bumped whenever the job list changes
  log: [],
  toast: null,
});

// What the board view shows: a preview (from New job or a selected job), where it sits, the time.
export const ui = $state({
  tab: "queue",
  view: "board", // board | paper | drawing
  preview: null, // {strokes, travels, line_t, total, bbox, ...}
  previewKey: "", // changes whenever `preview` is replaced (cache key for the drawing layers)
  offset: { x: 0, y: 0 }, // drawing origin relative to the paper's top-left
  paper: null, // the paper being shown/edited ({preset, w, h, x, y} board mm); null = the default paper
  draggable: false, // the drawing can be dragged around the paper
  t: 0,
  showTravel: true,
  jobId: null, // selected job in the queue
  areaPick: null, // {for: "ink" | "part", active} while a box is being drawn on the board; then {for, rect}
  areaShow: null, // the current pen's area (drawing mm), outlined on the board
  draw: null, // a drawing being edited (Draw.svelte): {tool, shapes, sel, boxes, ...}; the board edits it
  solo: null, // New job: show only this ink's strokes (an index into the job's inks; see preview.inks)
});

// what the board's drawing toolbar can ask the open drawing to do (set by Draw.svelte)
export const drawActions = {};

let toastTimer;
export function toast(text, kind = "info") {
  live.toast = { text, kind };
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (live.toast = null), kind === "error" ? 6000 : 3000);
}

// Run an API call; show errors (and optionally a success message) as a toast.
export async function act(fn, okText) {
  try {
    const r = await fn();
    if (okText) toast(okText);
    return r;
  } catch (e) {
    toast(e.message, "error");
    return undefined;
  }
}

function applyStatus(m) {
  live.connected = m.connected;
  live.error = m.error;
  live.plotter = m.plotter;
  live.spool = m.spool;
  live.motors = m.motors;
  live.address = m.address;
  live.penOk = m.pen_ok !== false;
  live.penLost = m.pen_lost ?? null; // why it's in doubt: "restart" or "release"
  if (m.firmware) live.firmware = m.firmware;
  if (m.printer) live.printer = m.printer;
}

// ---- notifications from the hub (pen changes, jobs ending): chime, buzz, show, and mark the tab
let audio = null;
if (typeof window !== "undefined") {
  // browsers only let a page make sound after you've touched it: get the audio ready on the first touch
  const unlock = () => {
    try {
      audio ??= new AudioContext();
      audio.resume();
    } catch {}
  };
  window.addEventListener("pointerdown", unlock, { once: true, capture: true });
  window.addEventListener("keydown", unlock, { once: true, capture: true });
}
function chime(urgent) {
  try {
    if (!audio || audio.state !== "running") return;
    const notes = urgent ? [784, 988, 784, 988] : [659, 880];
    notes.forEach((f, i) => {
      const t = audio.currentTime + i * 0.18;
      const o = audio.createOscillator(),
        g = audio.createGain();
      o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(0.25, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
      o.connect(g).connect(audio.destination);
      o.start(t);
      o.stop(t + 0.17);
    });
  } catch {}
}
let baseTitle = typeof document !== "undefined" ? document.title : "";
function flagTitle(text) {
  if (typeof document === "undefined" || !document.hidden) return;
  document.title = `● ${text}`;
  const back = () => {
    if (!document.hidden) {
      document.title = baseTitle;
      document.removeEventListener("visibilitychange", back);
    }
  };
  document.addEventListener("visibilitychange", back);
}
function notifyHere(m) {
  const urgent = m.kind === "pen_change" || m.kind === "job_problem";
  chime(urgent);
  try {
    navigator.vibrate?.(urgent ? [250, 120, 250, 120, 250] : [200]);
  } catch {}
  flagTitle(m.title);
  if (typeof Notification !== "undefined" && Notification.permission === "granted" && document.hidden) {
    try {
      new Notification(m.title, { body: m.text, tag: m.kind, icon: "/logo.svg", requireInteraction: urgent });
    } catch {}
  }
  if (m.kind !== "pen_change") toast(m.title + (m.text ? `: ${m.text}` : ""), m.kind === "job_problem" ? "error" : "info");
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => (live.wsUp = true);
  ws.onclose = () => {
    live.wsUp = false;
    live.connected = false;
    setTimeout(connectWs, 1500);
  };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "status") applyStatus(m);
    else if (m.type === "jobs") live.jobsRev++;
    else if (m.type === "settings") live.settings = m.settings;
    else if (m.type === "log") live.log = [...live.log.slice(-99), m];
    else if (m.type === "firmware" && live.firmware) live.firmware.update = m;
    else if (m.type === "notify") notifyHere(m);
    else if (m.type === "calibration") live.calibration = m.calibration;
    else if (m.type === "pens") live.penTypes = m.pens;
  };
}

export async function boot() {
  const s = await api.get("/api/state");
  live.settings = s.settings;
  live.papers = s.papers;
  live.penTypes = s.pen_types ?? {};
  live.media = s.media ?? {};
  applyStatus(s);
  connectWs();
}

export function setPreview(preview, key, offset, paper) {
  if (paper !== undefined) ui.paper = paper ? { ...paper } : null;
  if (preview && !ui.preview && ui.view === "board") ui.view = "paper"; // a drawing is small on the whole board
  ui.preview = preview;
  ui.previewKey = preview ? key : "";
  if (offset) ui.offset = { x: offset.x, y: offset.y };
  ui.t = preview ? preview.total : 0;
}

// Put a job on the board: its drawing, paper and placement. Returns the job (with its problems).
let showSeq = 0;
export async function showJob(id) {
  const seq = ++showSeq;
  const [d, pv] = await Promise.all([api.get(`/api/jobs/${id}`), api.get(`/api/jobs/${id}/preview`)]);
  if (seq !== showSeq) return null; // a newer request won
  ui.jobId = id;
  setPreview(pv, id, d.offset, d.paper);
  ui.t = progressTime(pv, d.state === "done" ? d.stats.lines : d.progress.lines_done);
  return d;
}

// preview time at which `lines` lines of the job have been drawn
export function progressTime(pv, lines) {
  if (!pv || !lines) return 0;
  return pv.line_t[Math.min(lines, pv.line_t.length) - 1];
}

// the paper the board is showing: the job's own, or the default one
export function currentPaper() {
  return ui.paper ?? live.settings?.paper ?? null;
}

export function fmtTime(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  const h = Math.floor(sec / 3600),
    m = Math.floor((sec % 3600) / 60),
    s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}
