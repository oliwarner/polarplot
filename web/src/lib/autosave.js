// The job editor's unsaved work, kept on the hub (hub/autosave.py) a moment after each change, so a
// refresh, a closed tab or a phone that went to sleep loses nothing. A new job's work is kept under
// "new-<random>"; changes to a saved job under the job's id. The hub throws autosaves away after a
// week, and as soon as their job is saved.
import { api } from "./api.js";

export const newKey = () => "new-" + Math.random().toString(16).slice(2, 10) + Date.now().toString(16).slice(-4);

// This tab's open editor ({key, job_id, step}), so a refresh opens it again where it was. Per tab
// (sessionStorage), so two tabs don't fight over it.
const SESSION = "polarplot.editor";
export function rememberEditor(info) {
  try {
    sessionStorage.setItem(SESSION, JSON.stringify(info));
  } catch {}
}
export function forgetEditor() {
  try {
    sessionStorage.removeItem(SESSION);
  } catch {}
}
export function rememberedEditor() {
  try {
    return JSON.parse(sessionStorage.getItem(SESSION) || "null");
  } catch {
    return null;
  }
}

export const getAutosave = (key) => api.get(`/api/autosave/${key}`).catch(() => null);
export const listAutosaves = () => api.get("/api/autosave").catch(() => []);
export const dropAutosave = (key) => api.del(`/api/autosave/${key}`).catch(() => {});

// Writes one piece of work's autosave, a little after the last change. Writes and deletes go one at a
// time, in order, so a late write can't bring back an autosave that was just thrown away.
export class Saver {
  constructor(key, delay = 800) {
    this.key = key;
    this.delay = delay;
    this.pending = null; // {body} waiting for the timer
    this.timer = null;
    this.chain = Promise.resolve();
    this.onSaved = null; // (time) after each write
  }
  schedule(body) {
    this.pending = body;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.flush(), this.delay);
  }
  // write what's waiting now; keepalive lets it finish while the page is closing
  flush(keepalive = false) {
    clearTimeout(this.timer);
    const body = this.pending;
    if (!body) return this.chain;
    this.pending = null;
    const key = this.key;
    this.chain = this.chain.then(() =>
      fetch(`/api/autosave/${key}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), keepalive })
        .then((r) => r.ok && this.onSaved?.(Date.now()))
        .catch(() => {}),
    );
    return this.chain;
  }
  // nothing to keep (saved, reverted or cancelled): forget what's waiting and delete what's on the hub
  discard(key = this.key) {
    clearTimeout(this.timer);
    this.pending = null;
    this.chain = this.chain.then(() => dropAutosave(key));
    return this.chain;
  }
}
