<script>
  // Make a job, or edit one. Image jobs are generated on the hub and previewed on the board. A job
  // says what paper it's for (size, thickness) and where it sits on that paper; where the paper is
  // stuck on the board is settled when it's started (Queue). Speeds are global (Settings), unless a
  // pen sets its own.
  //
  // It goes in steps, so each one shows only what it's about:
  //   1. Picture: choose it (and cut out its subject)
  //   2. Size and position: the paper, and where the drawing sits on it (the only step where it can be
  //      dragged on the board)
  //   3. Drawing: the pens and their styles
  //   4. Print: the saved job, onto the board (PrintPanel)
  // A footer stays at the bottom of the pane through all of them: what the hub is doing, Back/Next,
  // Save and Cancel. A saved job opens on Print.
  //
  // Work is autosaved on the hub (autosave.js) a moment after every change, so a refresh loses nothing;
  // a refresh in the same tab opens the editor again where it was.
  import { untrack, tick } from "svelte";
  import { live, ui, act, setPreview, fmtTime, toast } from "./live.svelte.js";
  import { api } from "./api.js";
  import { MODES } from "./geom.js";
  import { Saver, newKey, getAutosave, rememberEditor, forgetEditor } from "./autosave.js";
  import DrawLayer from "./DrawLayer.svelte";
  import PrintPanel from "./PrintPanel.svelte";

  // At the top of the Jobs tab. Until a picture is loaded (or a job is opened) it's just the drop
  // area, and leaves the board alone; then it's the whole editor (onActive(true): the job list hides)
  // until it's closed. editJob: a saved job to open (on startStep); resumeKey: unsaved work to carry on.
  let { onClose, onPrinted, onOpen, onActive, onBlank, editJob = null, startStep = null, resumeKey = null } = $props();

  const DEFAULTS = {
    mode: "hatch", width: 150, height: 200, margin: 0, pen: 1.5, levels: 4, layers: 3, spacing: "",
    blur: 1.5, simplify: 1, min_len: 3, amplitude: "", contrast: true, invert: false,
    anchor: "left", rotate: 0, colors: 1, inks: null, match_pens: false, stretch: false, trim: true, cutout: false,
    // placement on the paper, like CSS background-size / -position: size_mode original | fit | cover |
    // stretch | custom; align_x left | centre | right | custom; align_y top | centre | bottom | custom
    size_mode: "fit", align_x: "centre", align_y: "centre", place_margin: 10, lock: true, crop: null,
  };
  const DARK = "#232629";
  const MAX_COLOURS = 8;
  // An ink is one pen's pass, with its own style. Its lines come from the whole picture ("all"), one
  // of the picture's colours after splitting it (0..n-1), or colours picked by hand ("pick").
  // color null = the picture's colour; "" in a number = automatic.
  // A pen's kind (type) gives its nib width and bleed; feed "" = the global drawing speed.
  const STYLE = { type: "fineliner", width: 0.4, bleed: 0.05, feed: "", mode: "hatch", spacing: "", layers: 3, levels: 4,
    amplitude: "", blur: 1.5, simplify: 1, min_len: 3, threshold: "", angle: "" };
  const STYLE_KEYS = Object.keys(STYLE);
  const styleOf = (ink) => Object.fromEntries(STYLE_KEYS.map((k) => [k, ink?.[k] ?? STYLE[k]]));
  // a new pen is like the given one; the first pen of a new job is the last pen used (the hub remembers
  // it), but never its name: names say what a pen draws in that job
  const newInk = (source, like = null) => {
    const last = live.settings?.last_pen;
    const base = like ?? last ?? STYLE;
    return { source, color: like ? null : last?.color ?? null, name: "", picks: [], tol: 25,
      skip_picked: true, ...styleOf(base) };
  };
  const defaultInks = () => [newInk("all")];
  // colours to pick from: the subject's alone while it's cut out
  const pickColours = $derived((p.cutout && image?.subjectColours) || image?.colours || []);
  const penTypes = $derived(live.penTypes ?? {});
  function setType(ink, t) {
    ink.type = t;
    const k = penTypes[t];
    if (k) {
      ink.width = k.width;
      ink.bleed = k.bleed;
      if (k.color) ink.color = k.color; // its usual colour
    }
  }
  // older jobs: an ink's "" meant "the job's setting"; give every ink its own, so it draws as before
  function ownStyle(ink, job) {
    const own = { ...ink };
    const jobVal = { mode: job.mode, width: job.pen, layers: job.layers, levels: job.levels, blur: job.blur,
      simplify: job.simplify, min_len: job.min_len, amplitude: job.amplitude, threshold: job.threshold ?? "" };
    const ownWidth = !(ink.width === "" || ink.width == null);
    for (const [k, v] of Object.entries(jobVal)) if (own[k] === "" || own[k] == null) own[k] = v ?? STYLE[k];
    if ((own.spacing === "" || own.spacing == null) && !ownWidth) own.spacing = job.spacing ?? "";
    own.type ??= ""; // older pens weren't of a kind: keep their width, no bleed
    own.bleed ??= 0;
    own.feed ??= "";
    for (const k of STYLE_KEYS) own[k] ??= STYLE[k];
    own.picks ??= [];
    own.tol ??= 25;
    own.skip_picked ??= true;
    return migrateInk(own);
  }
  // "colours I pick" is now part of "the parts in its colour": the same pen, with colours picked
  function migrateInk(ink) {
    if (ink.source !== "pick") return ink;
    return { ...ink, source: "match", color: ink.color ?? ink.picks?.[0] ?? null };
  }
  let job = $state(untrack(() => editJob)); // the saved job this is (null until a new one is first saved)
  let image = $state(null); // {id, w, h, name}
  let name = $state("");
  let p = $state({ ...DEFAULTS });
  let gen = $state(null); // last generation: {preview_id, preview}
  let busy = $state(false);
  let flipY = $state(false);
  let dragOver = $state(false);
  const gcodeEdit = $derived(["gcode", "part"].includes(job?.source?.type)); // as it is: paper, placement and pens only
  const active = $derived(!!image || !!job);
  $effect(() => onActive?.(active));
  // the paper before anything is loaded (the default); it goes on the board when the picture arrives
  let draft = $state({ ...live.settings.paper, thickness: 0 });
  const P = $derived(active ? ui.paper : draft);

  const uses = {
    layers: ["hatch", "both"], levels: ["contour", "both"], simplify: ["contour", "both", "centreline"],
    spacing: ["hatch", "both", "halftone", "fuzz", "radial", "neat", "contour_fill", "scrub", "oneline", "oneline_lifts"],
    min_len: ["hatch", "both", "contour", "fuzz", "radial", "centreline"],
    amplitude: ["fuzz", "radial"], anchor: ["radial"], threshold: ["centreline"], angle: ["hatch", "both", "halftone", "neat", "scrub"],
    edge: ["neat", "contour_fill", "scrub"], thin: ["neat", "contour_fill"], join: ["scrub"],
  };
  const show = (k) => !uses[k] || uses[k].includes(ink?.mode);
  const spacingLabel = $derived(["oneline", "oneline_lifts"].includes(ink?.mode) ? "Line spacing in the dark" : ink?.mode === "halftone" ? "Dot spacing" : ["fuzz", "radial", "neat", "scrub"].includes(ink?.mode) ? "Row spacing"
    : ink?.mode === "contour_fill" ? "Ring spacing" : "Hatch spacing");

  // ---- set up: a new job starts on the default paper; an edited one loads everything it had
  let ready = $state(false);
  $effect(() => {
    untrack(init); // once: later settings updates must not reset what you're editing
  });
  $effect(() => {
    if (!active) return;
    // only while sizing and placing it (and not while drawing on it: then a drag draws)
    ui.draggable = step === "size" && !drawOn;
    return () => (ui.draggable = false);
  });

  // ---- lines, shapes and lettering drawn on top of the picture (p.drawing: {shapes, pen}, in the
  // picture's own mm, so they move with it). DrawLayer edits them on the board while drawOn.
  const DRAW_PEN = { type: "fineliner", width: 0.4, bleed: 0.05, feed: "", color: "#232629", name: "" };
  let drawOn = $state(false);
  let drawPen = $state({ ...DRAW_PEN });
  const drawnCount = $derived(p.drawing?.shapes?.length ?? 0);
  function startDrawing() {
    drawPen = { ...DRAW_PEN, ...($state.snapshot(p.drawing?.pen) ?? {}) };
    drawOn = true;
  }
  $effect(() => {
    const d = ui.draw;
    if (!drawOn || !d || d.dragging) return;
    const next = JSON.stringify({ shapes: d.shapes, pen: drawPen });
    untrack(() => {
      if (JSON.stringify(p.drawing ?? null) !== next) p.drawing = JSON.parse(next);
    });
  });
  // ---- the steps
  const STEP_LABEL = { image: "Picture", size: "Size and position", drawing: "Drawing", print: "Print" };
  let step = $state("image");
  const steps = $derived(gcodeEdit ? ["size", ...(gcodePens.length > 1 ? ["drawing"] : []), "print"] : ["image", "size", "drawing", "print"]);
  const stepAt = $derived(steps.indexOf(step));
  const prevStep = $derived(steps[stepAt - 1] ?? null);
  const nextStep = $derived(steps[stepAt + 1] ?? null);
  // Print needs the job saved as it is: going there saves it first
  const canPrintStep = $derived(job && !dirty ? true : canSave);
  const reachable = (s) => s === "image" || s === "size" ? !!(image || gcodeEdit) : s === "drawing" ? !!(image || gcodeEdit) : canPrintStep;
  let stepBusy = $state(false);
  async function goTo(s) {
    if (s === step || stepBusy) return;
    if (s === "print") {
      if (!job || dirty) {
        stepBusy = true;
        const r = await save(false);
        stepBusy = false;
        if (!r) return;
      }
      drawOn = false;
      solo = false;
      step = "print";
      return;
    }
    if (step === "print") await backFromPrint();
    if (s !== "drawing") drawOn = false;
    step = s;
  }
  // Print shows the saved job on the board (and may have moved its paper or changed its paper type):
  // take that back into the editor
  async function backFromPrint() {
    const fresh = job && (await api.get(`/api/jobs/${job.id}`).catch(() => null));
    if (fresh) job = fresh;
    ui.jobId = null;
    if (job) ui.paper = { ...ui.paper, ...job.paper };
    if (!gcodeEdit) setPreview(gen?.preview ?? null, gen?.preview_id ?? "");
    settle();
  }

  // ---- what's been changed since it was last saved, and autosaving it
  // The work, as a string to compare: what follows from other settings (a fitted size, an aligned
  // position, a cover crop) is left out, so it working itself out again isn't a change.
  const workSig = $derived.by(() => {
    if (!ready) return "";
    const q = $state.snapshot(p);
    if (q.size_mode !== "custom") delete q.width, delete q.height;
    delete q.crop;
    delete q.stretch;
    const pp = ui.paper;
    const custom = gcodeEdit || p.align_x === "custom" || p.align_y === "custom";
    return JSON.stringify({ name, q: gcodeEdit ? null : q, image: image?.id ?? null, offset: custom ? ui.offset : null,
      paper: pp ? [pp.preset, pp.w, pp.h, pp.thickness ?? 0, pp.media ?? ""] : null, pens: gcodeEdit ? $state.snapshot(gcodePens) : null });
  });
  let baseline = $state(null); // workSig as last saved (or opened)
  const dirty = $derived(ready && (!job ? !!image : baseline !== null && workSig !== baseline));
  // once what follows from loading has worked itself out (placing it), that's the saved state
  async function settle() {
    await tick();
    await tick();
    baseline = workSig;
  }
  let key = $state(null); // where it's autosaved: "new-…", or the job's id
  let saver = null;
  let written = $state(false); // there's an autosave on the hub for this work
  let autosavedAt = $state(0);
  let offer = $state(null); // a saved job opened with unsaved changes from before: {saved, state}
  let restored = $state(0); // when the unsaved changes being shown were made (they were restored)
  function useKey(k) {
    key = k;
    if (!saver) {
      saver = new Saver(k);
      saver.onSaved = (t) => ((autosavedAt = t), (written = true));
    }
    saver.key = k;
  }
  function workState() {
    return { kind: gcodeEdit ? "gcode" : "image", name, step, cur, p: $state.snapshot(p), image: $state.snapshot(image),
      offset: $state.snapshot(ui.offset), paper: $state.snapshot(ui.paper), gcodePens: $state.snapshot(gcodePens) };
  }
  $effect(() => {
    void workSig;
    if (!ready || offer || !saver || step === "print") return;
    untrack(() => {
      if (dirty) saver.schedule({ job_id: job?.id ?? null, name, image_id: image?.id ?? null, state: workState() });
      else if (written) {
        saver.discard(); // changed back to how it was saved: nothing to keep
        written = false;
        autosavedAt = 0;
      }
    });
  });
  // this tab remembers what's open, so a refresh opens it again
  $effect(() => {
    if (ready && active && key) rememberEditor({ key, job_id: job?.id ?? null, step });
  });
  const flush = () => saver?.flush(true);
  function applyState(st) {
    if (!st) return;
    name = st.name ?? name;
    if (st.kind === "gcode") {
      if (st.gcodePens?.length) gcodePens = st.gcodePens;
      setPreview(ui.preview, ui.previewKey, st.offset, st.paper);
    } else {
      p = { ...DEFAULTS, ...st.p };
      if (p.inks) p.inks = p.inks.map(migrateInk);
      image = st.image;
      ui.jobId = null;
      setPreview(null, "", st.offset, st.paper);
    }
    cur = st.cur ?? 0;
    // Print is for the saved job: unsaved changes go back to the step before it
    const s = st.step === "print" ? (steps.includes("drawing") ? "drawing" : "size") : st.step;
    if (steps.includes(s)) step = s;
  }
  // carry on with the unsaved changes the job was opened with, or throw them away
  async function takeOffer(keep) {
    const o = offer;
    offer = null;
    if (keep) {
      applyState(o.state);
      restored = o.saved;
      written = true;
    } else {
      await saver.discard();
      written = false;
    }
  }
  // back to the job as it was last saved
  async function revert() {
    if (!confirm(`Undo every change since “${job.name}” was last saved?`)) return;
    await saver.discard();
    written = false;
    autosavedAt = 0;
    restored = 0;
    ready = false;
    await loadJob(job);
    ready = true;
    settle();
  }

  async function init() {
    if (resumeKey) {
      // unsaved work: a new job, or changes to a saved one
      const a = await getAutosave(resumeKey);
      if (a?.job_id) job = await api.get(`/api/jobs/${a.job_id}`).catch(() => null);
      if (!a || (a.job_id && !job)) {
        toast("That unsaved work has gone", "error");
        forgetEditor();
        return onClose?.(null);
      }
      useKey(resumeKey);
      written = true;
      if (job) await loadJob(job);
      else {
        p.inks = defaultInks();
        settle(); // a new job: anything in it is unsaved
      }
      ready = true;
      if (job) await settle(); // the saved job is the baseline; the restored work is the change
      applyState(a.state);
      restored = a.saved;
      return;
    }
    if (!job) {
      p.inks = defaultInks();
      useKey(newKey());
      ready = true;
      return;
    }
    useKey(job.id);
    await loadJob(job);
    if (startStep && steps.includes(startStep)) step = startStep;
    else step = steps[0];
    ready = true;
    settle();
    const a = await getAutosave(job.id);
    if (a) {
      offer = a;
      written = true;
      if (step === "print") step = steps.includes("drawing") ? "drawing" : "size";
    }
  }
  // the editor set up from a saved job
  async function loadJob(editJob) {
    ui.jobId = null;
    name = editJob.name;
    if (gcodeEdit) {
      const pv = await api.get(`/api/jobs/${editJob.id}/preview`);
      gcodePens = pv.pens.map((q) => ({ ...q }));
      setPreview(pv, `job-${editJob.id}`, editJob.offset, editJob.paper);
    } else {
      const src = editJob.source;
      p = { ...DEFAULTS, trim: false, ...src.params }; // jobs from before Trim existed weren't trimmed
      let offset = editJob.offset;
      const m = +p.margin || 0;
      if (m > 0 && p.width > 2 * m && p.height > 2 * m) {
        // older jobs had an "inner margin" inside the drawing's box: fold it into the box, so the
        // drawing stays exactly where it was and there is only one margin to think about
        p.width = Math.round((p.width - 2 * m) * 10) / 10;
        p.height = Math.round((p.height - 2 * m) * 10) / 10;
        offset = { x: offset.x + m, y: offset.y + m };
      }
      p.margin = 0;
      delete p.feed; // speeds are global now (a pen can still set its own)
      delete p.travel;
      const job = { ...p };
      const inks = p.inks?.length ? p.inks : p.colors > 1 ? [...Array(p.colors).keys()].map((k) => ({ source: k })) : [{ source: "all" }];
      p.inks = inks.map((i) => ownStyle({ color: null, name: "", ...i }, job));
      const info = await api.get(`/api/images/${src.image_id}/info`).catch(() => null);
      const dims = info ? [info.w, info.h] : await imageSize(`/api/images/${src.image_id}`);
      // everything the hub knows about the picture (a PDF page: its own lines, their colours, where it came from)
      image = { ...(info ?? {}), id: src.image_id, w: dims[0], h: dims[1], name: editJob.name, colours: info?.colours ?? [] };
      if (!src.params.size_mode) {
        // a job from before placement modes: keep it exactly where and how big it was
        Object.assign(p, { size_mode: "custom", align_x: "custom", align_y: "custom", place_margin: info?.source?.kind === "pdf" ? 0 : 10 });
      }
      setPreview(null, "", offset, editJob.paper);
    }
  }
  const imageSize = (url) =>
    new Promise((res) => {
      const im = new Image();
      im.onload = () => res([im.naturalWidth, im.naturalHeight]);
      im.onerror = () => res([p.width, p.height]);
      im.src = url;
    });

  // ---- sources
  async function uploadImage(file) {
    const fd = new FormData();
    fd.append("file", file, file.name || "pasted.png");
    const r = await act(() => api.form("/api/images", fd));
    if (r) useImage(r);
  }
  function useImage(r) {
    if (!active) {
      ui.jobId = null; // the board shows this job now, on the chosen paper
      setPreview(null, "", undefined, { ...draft });
    }
    image = r;
    if (!name) name = (r.name || "image").replace(/\.[^.]+$/, "");
    fit();
  }

  // ---- PDFs: choose a page; it's edited as a picture, and a pen can draw its own exact lines
  let pdf = $state(null); // {pdf_id, name, pages: [{n, w, h, images}]} while a page is being chosen
  let pdfBusy = $state(false);
  async function uploadPdf(file) {
    const fd = new FormData();
    fd.append("file", file, file.name || "document.pdf");
    pdfBusy = true;
    const r = await act(() => api.form("/api/pdf", fd));
    pdfBusy = false;
    if (!r) return;
    if (r.pages.length === 1) return loadPage(r, r.pages[0]);
    pdf = r;
  }
  // a paper preset the page's size matches, else a custom sheet that size
  function paperFor(w, h) {
    const hit = Object.entries(live.papers).find(([, v]) => v && Math.abs(v[0] - w) < 2 && Math.abs(v[1] - h) < 2);
    return hit ? { preset: hit[0], w: hit[1][0], h: hit[1][1] } : { preset: "Custom", w: Math.round(w), h: Math.round(h) };
  }
  async function loadPage(doc, page) {
    pdfBusy = true;
    const r = await act(() => api.post(`/api/pdf/${doc.pdf_id}/page/${page.n}`));
    pdfBusy = false;
    if (!r) return;
    pdf = null;
    const fresh = !image && !job; // a new job: set it up for the page; an existing one keeps its pens and paper
    const base = (doc.name || "document").replace(/\.(pdf|svgz?)$/i, "");
    const title = doc.pages.length > 1 ? `${base} (page ${page.n})` : base;
    const info = { ...r, name: title, source: { kind: "pdf", page: page.n, pages: doc.pages.length, name: doc.name, kept: true } };
    if (!fresh) {
      image = info;
      fit();
      return;
    }
    // the page on paper its own size, 1:1: no trimming, no margin
    if (!active) draft = { ...draft, ...paperFor(page.w, page.h), thickness: 0 };
    Object.assign(p, { size_mode: "original", align_x: "centre", align_y: "centre", place_margin: 0, trim: false });
    name = title;
    // a page that's all lines (no photos): draw its own lines; otherwise start from the picture
    if (r.vector && !page.images) p.inks = [{ ...newInk("vector"), color: null }];
    useImage(info);
  }
  // a job from a PDF: choose another page of the same PDF (the job keeps the PDF)
  async function changePage() {
    pdfBusy = true;
    const r = await act(() => api.post(`/api/images/${image.id}/pdf`));
    pdfBusy = false;
    if (r) pdf = r;
  }
  async function uploadGcode(file) {
    const fd = new FormData();
    fd.append("file", file, file.name);
    fd.append("name", file.name.replace(/\.[^.]+$/, ""));
    fd.append("flip_y", flipY ? "true" : "false");
    let job = await act(() => api.form("/api/jobs/upload", fd), "G-code added as a draft");
    if (job) {
      await saver?.discard();
      job = (await act(() => api.patch(`/api/jobs/${job.id}`, { paper: { ...P } }))) || job;
      onOpen?.(job, "size"); // on to its paper and position
    }
  }
  function pick(files) {
    const f = files?.[0];
    if (!f) return;
    if (/\.(gcode|nc|ngc|txt|tap|gc)$/i.test(f.name)) uploadGcode(f);
    else if (/\.(pdf|svgz?)$/i.test(f.name) || ["application/pdf", "image/svg+xml"].includes(f.type)) uploadPdf(f);
    else uploadImage(f);
  }
  function onPaste(e) {
    if (e.target.closest?.("input, textarea") || gcodeEdit || (active && step !== "image")) return;
    const item = [...(e.clipboardData?.items || [])].find((i) => i.type.startsWith("image/"));
    if (item) {
      e.preventDefault();
      uploadImage(item.getAsFile());
    }
  }

  // ---- paper
  function preset(nm) {
    const size = live.papers[nm];
    // a standard sheet lies flat on the board; only a custom surface (a box canvas) has a thickness
    const next = { ...P, preset: nm, ...(size ? { w: size[0], h: size[1], thickness: 0 } : {}) };
    if (active) ui.paper = next;
    else draft = next;
  }
  // Cancel throws away what hasn't been saved (after asking); with nothing unsaved it just closes
  async function cancel() {
    if (dirty && !confirm(job ? `Throw away your changes to “${job.name}”?\n\nIt goes back to how it was last saved.` : "Throw away this new job?\n\nNothing of it is kept.")) return;
    if (dirty || written) await saver?.discard();
    close();
  }
  function close() {
    forgetEditor();
    setPreview(null);
    onClose?.(job);
  }

  // ---- size and placement: worked out from the size mode, alignment and margin whenever any of them
  // (or the paper, the turn, the trim) changes; Custom keeps what's typed or dragged
  // alignment toggles, per axis: [value, label, [guide line, boxes]] (off = custom: wherever it's put)
  const ALIGN_X = [
    ["left", "Align left", ["M3.5 3v14", "M6 5h9v4H6zM6 11h6v4H6z"]],
    ["centre", "Centre across", ["M10 3v14", "M4 5h12v4H4zM6 11h8v4H6z"]],
    ["right", "Align right", ["M16.5 3v14", "M5 5h9v4H5zM8 11h6v4H8z"]],
  ];
  const ALIGN_Y = [
    ["top", "Align top", ["M3 3.5h14", "M5 6h4v9H5zM11 6h4v6h-4z"]],
    ["centre", "Centre down", ["M3 10h14", "M5 4h4v12H5zM11 6h4v8h-4z"]],
    ["bottom", "Align bottom", ["M3 16.5h14", "M5 5h4v9H5zM11 8h4v6h-4z"]],
  ];
  const SIZES = [["original", "Original size"], ["fit", "Fit"], ["cover", "Cover"], ["stretch", "Stretch"], ["custom", "Custom"]];
  const hasRealSize = $derived(!!image?.page); // a PDF page knows its size in mm; a photo doesn't
  // what to call the document a vector picture came from: SVGs go through the same route as PDFs
  const docKind = $derived(/\.svgz?$/i.test(image?.source?.name || "") ? "SVG" : "PDF");
  // the picture's own shape (px) after trimming and turning
  function shape() {
    const t = p.trim && ((p.cutout && image?.subjectTrim) || image?.trim);
    const w = image ? (t ? t[2] - t[0] : image.w) : 1,
      h = image ? (t ? t[3] - t[1] : image.h) : 1;
    return (p.rotate || 0) % 180 ? [h, w] : [w, h];
  }
  const r1 = (v) => Math.round(v * 10) / 10;
  let placed = null; // the offset place() last set, to tell a drag on the board from it
  function place() {
    const paper = ui.paper;
    if (!paper) return;
    const m = Math.max(0, +p.place_margin || 0);
    const bw = Math.max(paper.w - 2 * m, 5),
      bh = Math.max(paper.h - 2 * m, 5);
    let w, h;
    if (gcodeEdit) {
      if (!ui.preview) return;
      const b = ui.preview.bbox;
      [w, h] = [b[2] - b[0], b[3] - b[1]];
    } else {
      if (!image) return;
      const [iw, ih] = shape();
      const ar = iw / ih;
      let mode = p.size_mode === "original" && !hasRealSize ? "fit" : p.size_mode;
      p.crop = null;
      p.stretch = false;
      if (mode === "original") {
        const k = image.page.w / image.w; // mm per px of the render
        [w, h] = [iw * k, ih * k];
      } else if (mode === "cover") {
        // fill the box, keeping the shape; the part outside is cropped off, as the alignment says
        const sc = Math.max(bw / iw, bh / ih);
        const fx = Math.min(1, bw / (iw * sc)),
          fy = Math.min(1, bh / (ih * sc));
        const ax = { left: 0, right: 1 }[p.align_x] ?? 0.5,
          ay = { top: 0, bottom: 1 }[p.align_y] ?? 0.5;
        const x0 = (1 - fx) * ax,
          y0 = (1 - fy) * ay;
        if (fx < 0.999 || fy < 0.999) p.crop = [x0, y0, x0 + fx, y0 + fy].map((v) => Math.round(v * 10000) / 10000);
        [w, h] = [bw, bh];
      } else if (mode === "stretch") {
        p.stretch = true;
        [w, h] = [bw, bh];
      } else if (mode === "fit") {
        [w, h] = bw / bh > ar ? [bh * ar, bh] : [bw, bw / ar];
      } else {
        [w, h] = [+p.width || bw, +p.height || bh];
      }
      p.width = r1(w);
      p.height = r1(h);
      [w, h] = [p.width, p.height];
    }
    // where: against the margin on a side, in the middle, or (custom) where it was put
    const b0 = gcodeEdit ? ui.preview.bbox : [0, 0];
    const at = (mode, size, room) => (mode === "left" || mode === "top" ? m : mode === "right" || mode === "bottom" ? room - m - size : (room - size) / 2);
    const x = p.align_x === "custom" ? ui.offset.x : r1(at(p.align_x, w, paper.w) - b0[0]);
    const y = p.align_y === "custom" ? ui.offset.y : r1(at(p.align_y, h, paper.h) - b0[1]);
    ui.offset = { x, y };
    placed = { x, y };
  }
  // keep it placed as things change (not while typing a custom size: that's what Custom is for)
  $effect(() => {
    void [ui.paper?.w, ui.paper?.h, p.place_margin, p.size_mode, p.align_x, p.align_y, p.rotate, p.trim, p.cutout, image?.id, image?.subjectTrim, ready,
      gcodeEdit && ui.preview?.bbox?.join()];
    if (ready && (image || gcodeEdit)) untrack(place);
  });
  // dragged on the board: that's a custom position now
  $effect(() => {
    const o = ui.offset;
    if (!placed || !ready || !(image || gcodeEdit)) return;
    untrack(() => {
      if (Math.abs(o.x - placed.x) > 0.05 && p.align_x !== "custom") p.align_x = "custom";
      if (Math.abs(o.y - placed.y) > 0.05 && p.align_y !== "custom") p.align_y = "custom";
    });
  });
  // custom size: change one side, the other follows (unless the shape isn't locked)
  function setSize(side, v) {
    v = Math.max(1, +v || 1);
    const [iw, ih] = shape();
    if (side === "w") {
      p.width = r1(v);
      if (p.lock) p.height = r1(v * ih / iw);
    } else {
      p.height = r1(v);
      if (p.lock) p.width = r1(v * iw / ih);
    }
    untrack(place);
  }
  const fit = () => untrack(place);

  // quarter turns, clockwise
  function rotate(by) {
    p.rotate = (((p.rotate || 0) + by) % 360 + 360) % 360;
  }

  // ---- pens
  const palette = $derived(gen?.palette ?? []);
  const inkColourOf = (ink) =>
    ink.color ?? (ink.source === "pick" || ink.source === "match" ? ink.picks?.[0] ?? DARK : ink.source === "vector" ? ink.picks?.[0] ?? DARK
      : ink.source === "all" ? DARK : palette[ink.source] ?? "#999999");
  const inkTitle = (ink, i) => ink.name?.trim() || `Pen ${i + 1}`;
  // the tabs: one per pen, in drawing order
  let cur = $state(0);
  const ink = $derived(p.inks?.[Math.min(cur, (p.inks?.length ?? 1) - 1)]);
  $effect(() => {
    if (p.inks && cur >= p.inks.length) cur = Math.max(0, p.inks.length - 1);
  });
  // Pens that draw "a colour of the picture": the picture is split into as many colours as there
  // are such pens, and they take them in tab order (the split puts light colours first).
  function syncColours() {
    let k = 0;
    for (const i of p.inks) if (typeof i.source === "number") i.source = k++;
    p.colors = Math.max(1, Math.min(MAX_COLOURS, k));
  }
  const colourPens = $derived(p.inks?.filter((i) => typeof i.source === "number").length ?? 0);
  function addInk() {
    p.inks = [...p.inks, newInk("all", ink)];
    cur = p.inks.length - 1;
  }
  // drawing order: move a pen to another place in the list (tabs are in drawing order)
  function moveInkTo(from, to) {
    if (from === to || from < 0 || to < 0 || from >= p.inks.length || to >= p.inks.length) return;
    const a = [...p.inks];
    const [it] = a.splice(from, 1);
    a.splice(to, 0, it);
    p.inks = a;
    cur = to;
    syncColours();
  }
  const moveInk = (by) => moveInkTo(cur, cur + by);
  // tabs can be dragged into a new order
  let dragFrom = $state(null),
    dragOverAt = $state(null);
  function tabDrop(e, i) {
    e.preventDefault();
    if (dragFrom != null) moveInkTo(dragFrom, i);
    dragFrom = dragOverAt = null;
  }

  // pens drawn over other pens' ink that can't take it (the hub checks each preview): which tab is which pen
  const orderCautions = $derived(gen?.cautions ?? []);
  function inkOfPen(tool) {
    const pv = ui.preview;
    const r = pv?.inks?.find(([i, a, b]) => typeof i === "number" && b > a && pv.strokes[a]?.[3] === tool);
    return r ? r[0] : -1;
  }
  function drawFirst(c) {
    const later = inkOfPen(c.later),
      earlier = inkOfPen(c.earlier);
    if (later >= 0 && earlier >= 0 && later > earlier) moveInkTo(later, earlier);
  }
  function removeInk() {
    if (p.inks.length < 2) return;
    p.inks = p.inks.filter((_, k) => k !== cur);
    cur = Math.max(0, cur - 1);
    syncColours();
  }
  function setSource(v) {
    if (colourPens >= MAX_COLOURS && v === "colour" && typeof ink.source !== "number") return;
    ink.source = v === "colour" ? 999 : v;
    syncColours();
  }
  const hasPicks = $derived(p.inks?.some((i) => (i.source === "pick" || i.source === "match") && i.picks?.length));
  const matchPens = $derived(p.inks?.filter((i) => i.source === "match" && !i.picks?.length).length ?? 0);
  let showPicks = $state(false); // a "match" pen's fine-tuning: only some colours
  $effect(() => {
    void cur;
    untrack(() => (showPicks = !!ink?.picks?.length));
  });
  // Pens for the picture's colours, from the pens you have: the picture's main colours, each given
  // the nearest of your pens with a colour (else the colour itself, on the current kind of pen)
  let setupN = $state(3);
  const colourGap = (a, b) => {
    const [x, y] = [rgb(a), rgb(b)];
    const r = (x[0] + y[0]) / 2; // "redmean": a cheap distance that's closer to how colours look
    return Math.sqrt((2 + r / 256) * (x[0] - y[0]) ** 2 + 4 * (x[1] - y[1]) ** 2 + (2 + (255 - r) / 256) * (x[2] - y[2]) ** 2);
  };
  function setupPens() {
    const n = Math.max(1, Math.min(MAX_COLOURS, +setupN || 1));
    const light = (h) => rgb(h).reduce((a, v, k) => a + v * [0.3, 0.59, 0.11][k], 0);
    // the picture's n main colours, lightest first: lighter inks go down first
    const colours = pickColours.map((c) => c.color).slice(0, n).sort((a, b) => light(b) - light(a));
    if (!colours.length) return;
    const owned = Object.entries(penTypes).filter(([, t]) => t.color);
    const used = new Set();
    const base = ink ?? null;
    p.inks = colours.map((c) => {
      const free = owned.filter(([k]) => !used.has(k));
      const best = free.sort((a, b) => colourGap(a[1].color, c) - colourGap(b[1].color, c))[0];
      const pen = { ...newInk("match", base), color: c };
      if (best) {
        used.add(best[0]);
        setType(pen, best[0]);
        pen.color = best[1].color;
      }
      return pen;
    });
    cur = 0;
    syncColours();
  }
  // colours picked by hand: from the picture's main colours, or by clicking on the picture
  function togglePick(hex) {
    hex = hex.toLowerCase();
    ink.picks = ink.picks.includes(hex) ? ink.picks.filter((h) => h !== hex) : [...ink.picks, hex];
  }
  // picking a colour off the picture, with a loupe: the pixels under the pointer at 10x, the one that
  // would be picked outlined. Mouse: hover and click. Finger: press, slide, lift to pick (the loupe sits
  // above the finger so it can be seen; lifting off the picture picks nothing).
  const LOUPE_N = 15, LOUPE_K = 10; // 15 px across, each 10 px: 150 px
  let sampler = null; // the picture in a canvas, to read colours from
  let sampleImg = $state();
  let loupeCanvas = $state();
  let loupe = $state(null); // {x, y: picture px, left, top: in the picture's box, hex}
  let picking = false; // a finger (or pen) is down
  function ensureSampler(img) {
    if (sampler && sampler.src === img.src) return;
    const c = document.createElement("canvas");
    c.width = img.naturalWidth;
    c.height = img.naturalHeight;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);
    sampler = { src: img.src, canvas: c, ctx };
  }
  function pixelAt(img, e) {
    const r = img.getBoundingClientRect();
    // the picture is shown with object-fit: contain; find where it actually sits
    const s = Math.min(r.width / img.naturalWidth, r.height / img.naturalHeight);
    const x = Math.floor((e.clientX - r.left - (r.width - img.naturalWidth * s) / 2) / s);
    const y = Math.floor((e.clientY - r.top - (r.height - img.naturalHeight * s) / 2) / s);
    return x < 0 || y < 0 || x >= img.naturalWidth || y >= img.naturalHeight ? null : { x, y };
  }
  function showLoupe(e) {
    const img = sampleImg;
    if (!img?.naturalWidth) return;
    ensureSampler(img);
    const px = pixelAt(img, e);
    if (!px) return (loupe = null);
    const box = img.parentElement.getBoundingClientRect();
    const size = LOUPE_N * LOUPE_K;
    const finger = e.pointerType !== "mouse";
    let left = e.clientX - box.left - size / 2;
    left = Math.max(-box.left + 4, Math.min(left, window.innerWidth - box.left - size - 4)); // stay on screen
    const top = finger ? e.clientY - box.top - size - 60 : e.clientY - box.top + 18;
    const d = sampler.ctx.getImageData(px.x, px.y, 1, 1).data;
    const hex = "#" + [d[0], d[1], d[2]].map((v) => v.toString(16).padStart(2, "0")).join("");
    loupe = { ...px, left, top, hex };
  }
  $effect(() => {
    const l = loupe, cv = loupeCanvas;
    if (!l || !cv || !sampler) return;
    const size = LOUPE_N * LOUPE_K, dpr = window.devicePixelRatio || 1;
    cv.width = size * dpr;
    cv.height = size * dpr;
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.imageSmoothingEnabled = false;
    ctx.fillStyle = "#e8eaec";
    ctx.fillRect(0, 0, size, size);
    const h = (LOUPE_N - 1) / 2;
    // only the part of the patch that's on the picture (drawImage won't take a source off its edge everywhere)
    const sx = Math.max(0, l.x - h), sy = Math.max(0, l.y - h);
    const ex = Math.min(sampler.canvas.width, l.x + h + 1), ey = Math.min(sampler.canvas.height, l.y + h + 1);
    ctx.drawImage(sampler.canvas, sx, sy, ex - sx, ey - sy, (sx - (l.x - h)) * LOUPE_K, (sy - (l.y - h)) * LOUPE_K,
      (ex - sx) * LOUPE_K, (ey - sy) * LOUPE_K);
    ctx.strokeStyle = "rgba(0,0,0,0.08)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let k = 1; k < LOUPE_N; k++) {
      ctx.moveTo(k * LOUPE_K + 0.5, 0);
      ctx.lineTo(k * LOUPE_K + 0.5, size);
      ctx.moveTo(0, k * LOUPE_K + 0.5);
      ctx.lineTo(size, k * LOUPE_K + 0.5);
    }
    ctx.stroke();
    // the pixel that would be picked: a black and white box, visible on anything
    const c0 = h * LOUPE_K;
    ctx.strokeStyle = "#000";
    ctx.lineWidth = 3;
    ctx.strokeRect(c0 - 1, c0 - 1, LOUPE_K + 2, LOUPE_K + 2);
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 1;
    ctx.strokeRect(c0 - 1, c0 - 1, LOUPE_K + 2, LOUPE_K + 2);
  });
  // a PDF page: its exact fill colours (picking one takes exactly the areas filled with it)
  const pdfFills = $derived(image?.fill_colours ?? []);
  const onlyFills = $derived(pdfFills.length > 0 && ink?.picks?.length > 0 && ink.picks.every((h) => pdfFills.includes(h)));
  const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  function nearestFill(h) {
    const a = rgb(h);
    let best = pdfFills[0], bd = Infinity;
    for (const c of pdfFills) {
      const b = rgb(c), d = (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2;
      if (d < bd) (bd = d), (best = c);
    }
    return best;
  }
  function swapPick(from, to) {
    ink.picks = [...new Set(ink.picks.map((h) => (h === from ? to : h)))];
  }
  function pickHex(hex) {
    // on a PDF page, a pixel that's all but one of its colours is that colour
    if (pdfFills.length) {
      const n = nearestFill(hex), a = rgb(hex), b = rgb(n);
      if ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2 < 30 ** 2) hex = n;
    }
    if (!ink.picks.includes(hex)) ink.picks = [...ink.picks, hex];
  }
  function sampleDown(e) {
    if (e.pointerType === "mouse") return;
    e.preventDefault(); // a finger here picks, it doesn't scroll
    picking = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    showLoupe(e);
  }
  function sampleMove(e) {
    if (e.pointerType === "mouse" || picking) showLoupe(e);
  }
  function sampleUp(e) {
    if (e.pointerType === "mouse" ? e.button === 0 : picking) {
      const img = sampleImg;
      if (img && pixelAt(img, e) && loupe) pickHex(loupe.hex);
    }
    picking = false;
    if (e.pointerType !== "mouse") loupe = null;
  }

  // ---- a pen kept to an area: drawn as a box on the board (Board.svelte, while ui.areaPick is active)
  $effect(() => {
    const r = ui.areaPick?.for === "ink" ? ui.areaPick.rect : null; // (a box can be for something else: a test part)
    if (!r || !ink) return;
    untrack(() => {
      ink.area = { x: r.x, y: r.y, w: r.w, h: r.h, outside: !!ink.area?.outside };
      ui.areaPick = null;
    });
  });
  // the current pen's area, shown on the board
  $effect(() => {
    ui.areaShow = ink?.area ?? null;
  });
  $effect(() => () => ((ui.areaShow = null), ui.areaPick?.for === "ink" && (ui.areaPick = null)));

  // ---- one pen on its own: the board shows only its strokes
  let solo = $state(false);
  $effect(() => {
    ui.solo = solo && p.inks?.length > 1 ? Math.min(cur, p.inks.length - 1) : null;
  });
  $effect(() => () => (ui.solo = null));
  // what each pen draws, from the last generation: strokes, length, time, measured stroke width
  const inkStats = $derived.by(() => {
    const pv = ui.preview,
      out = {};
    if (!pv?.inks) return out;
    for (const [i, a, b, strokeMm] of pv.inks) {
      let len = 0,
        t = 0;
      for (let k = a; k < b; k++) {
        const s = pv.strokes[k],
          pts = s[2];
        t += s[1] - s[0];
        for (let j = 2; j < pts.length; j += 2) len += Math.hypot(pts[j] - pts[j - 2], pts[j + 1] - pts[j - 1]);
      }
      out[i] = { strokes: b - a, len, t, strokeMm };
    }
    return out;
  });
  const pensUsed = $derived(ui.preview?.pens?.length ?? 1);
  const changes = $derived(ui.preview?.changes?.length ? ui.preview.changes.length - 1 : 0);

  // G-code jobs: their pens (from M6 T<n> lines) can be given colours, widths and names
  let gcodePens = $state([]);
  $effect(() => {
    if (gcodeEdit && ui.preview && gcodePens.length) ui.preview.pens = gcodePens.map((q) => ({ ...q, width: +q.width || 0.5 }));
  });

  // ---- cut the subject out: the hub runs a model over the picture (the first time, it downloads it).
  // What Trim keeps is then the subject, so the drawing is sized and placed by that.
  let cutting = $state(false);
  $effect(() => {
    if (!p.cutout || !image?.id || image.subjectTrim) return;
    const id = image.id;
    cutting = true;
    api.get(`/api/images/${id}/subject`)
      .then((r) => { if (image?.id === id) Object.assign(image, { subjectTrim: r.trim, subjectColours: r.colours }); })
      .catch((e) => { p.cutout = false; act(() => Promise.reject(e)); })
      .finally(() => (cutting = false));
  });

  // ---- generation (debounced: any change to the parameters regenerates)
  let timer;
  $effect(() => {
    const radial = p.inks?.some((i) => i.mode === "radial");
    // (the paper type changes how ink spreads, so it changes the drawing)
    const key = JSON.stringify(p) + (ui.paper?.media ?? "") + (radial ? JSON.stringify(ui.offset) + JSON.stringify(ui.paper) : "");
    if (!image || !ready || step === "print") return;
    void key;
    clearTimeout(timer);
    timer = setTimeout(generate, 450);
    return () => clearTimeout(timer);
  });
  let genSeq = 0;
  async function generate() {
    if (!image) return;
    const seq = ++genSeq;
    busy = true;
    const sent = $state.snapshot(p.drawing?.shapes ?? []);
    const r = await act(() => api.post("/api/generate", { image_id: image.id, params: { ...p }, offset: ui.offset, paper: ui.paper }));
    if (seq !== genSeq) return;
    busy = false;
    if (!r) return;
    gen = r;
    if (ui.draw && r.drawing) Object.assign(ui.draw, { boxes: r.drawing.boxes, hints: r.drawing.hints, sent });
    setPreview(r.preview, r.preview_id);
  }

  // live check while the drawing moves: does it fit its paper? (where the paper goes on the board,
  // and whether the plotter can reach it there, is checked when the job is started)
  const problems = $derived.by(() => {
    const pv = ui.preview;
    const paper = ui.paper;
    if (!pv || !paper) return [];
    const b = pv.bbox;
    if (ui.offset.x + b[0] < -0.5 || ui.offset.y + b[1] < -0.5 || ui.offset.x + b[2] > paper.w + 0.5 || ui.offset.y + b[3] > paper.h + 0.5)
      return ["The drawing goes past the edge of the paper."];
    return [];
  });

  // Save it as a job (a new one, or over the job it is), and stay in the editor
  async function save(say = true) {
    if (!canSave) return null;
    const body = { name: name || "image", offset: ui.offset, paper: ui.paper, ...(gcodeEdit ? { pens: gcodePens } : {}) };
    let r;
    if (gcodeEdit) {
      r = await act(() => api.patch(`/api/jobs/${job.id}`, body), say ? "Saved" : "");
    } else if (job) {
      r = await act(() => api.put(`/api/jobs/${job.id}/program`, { ...body, preview_id: gen.preview_id }), say ? "Saved" : "");
    } else {
      r = await act(() => api.post("/api/jobs", { ...body, preview_id: gen.preview_id }), say ? "Saved as a draft" : "");
    }
    if (!r) return null;
    const old = key;
    job = r;
    useKey(r.id);
    await saver.discard(old); // saved: the autosave has done its job
    written = false;
    autosavedAt = 0;
    restored = 0;
    baseline = workSig;
    return r;
  }
  const canSave = $derived(gcodeEdit ? !!ui.preview : !!gen && !busy && !cutting);
  let printAction = $state(null); // Print's one big button (PrintPanel), shown in the footer
  async function runPrint() {
    const a = printAction;
    if (a?.run && !a.disabled) await a.run();
  }
  function started() {
    forgetEditor();
    onPrinted?.(job);
  }
  const ago = (t) => {
    const s = Math.max(0, Date.now() / 1000 - t);
    return s < 90 ? "a moment ago" : s < 3600 ? `${Math.round(s / 60)} minutes ago` : s < 86400 * 1.5 ? `${Math.round(s / 3600)} hours ago` : `${Math.round(s / 86400)} days ago`;
  };
  // the footer's height (a phone leaves room for it), and each step starts at its top
  let ctaH = $state(0);
  let bodyEl = $state();
  $effect(() => {
    void step;
    if (bodyEl) bodyEl.scrollTop = 0;
    if (matchMedia("(max-width: 800px)").matches && active) untrack(() => window.scrollTo({ top: 0 }));
  });
  const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
</script>

<svelte:window onpaste={onPaste} onbeforeunload={flush} />
<svelte:document onvisibilitychange={() => document.hidden && flush()} />

<div class="newjob" class:open={active} style="--cta-h: {ctaH}px">
<div class="body" bind:this={bodyEl}>

{#if active}
  <header class="wiz">
    <input class="name" bind:value={name} placeholder="Job name" aria-label="Job name" />
    <ol class="steps" aria-label="Steps">
      {#each steps as s, i (s)}
        <li>
          <button class:on={s === step} class:past={i < stepAt} aria-current={s === step ? "step" : undefined}
            disabled={stepBusy || (s !== step && !reachable(s))} onclick={() => goTo(s)}>
            <span class="n">{i < stepAt ? "✓" : i + 1}</span><span class="lbl">{gcodeEdit && s === "drawing" ? "Pens" : STEP_LABEL[s]}</span>
          </button>
        </li>
      {/each}
    </ol>
  </header>
  {#if offer}
    <div class="offer" role="alert">
      <p class="small">You changed this job {ago(offer.saved)} and didn't save it. Carry on with those changes?</p>
      <div class="row">
        <button class="primary" onclick={() => takeOffer(true)}>Carry on with them</button>
        <button onclick={() => takeOffer(false)}>Discard them</button>
      </div>
    </div>
  {:else if restored && job}
    <p class="note small">These are your unsaved changes from {ago(restored)}.</p>
  {/if}
  {#if job && !["draft", "printing", "paused"].includes(job.state) && step !== "print"}
    <p class="editing">This job has been printed ({job.state}). Saving changes turns it back into a draft.
      {#if ["stopped", "interrupted", "failed"].includes(job.state)}Its resume point will be discarded.{/if}</p>
  {/if}
{/if}

<!-- 1. Picture -->
{#if !gcodeEdit && (!active || step === "image")}
  <section
    class="drop"
    class:over={dragOver}
    aria-label="Drop an image or G-code file"
    ondragover={(e) => (e.preventDefault(), (dragOver = true))}
    ondragleave={() => (dragOver = false)}
    ondrop={(e) => (e.preventDefault(), (dragOver = false), pick(e.dataTransfer.files))}
  >
    {#if image}
      <img class="big" src="/api/images/{image.id}" alt="" style="transform: rotate({p.rotate || 0}deg)" />
      <div class="grow">
        <div class="small">
          {#if image.source?.kind === "pdf"}Page {image.source.page} of {image.source.pages}{image.source.name ? ` of ${image.source.name}` : ""}
            {#if image.source.pages > 1 && image.source.kept}<button class="link" disabled={pdfBusy} onclick={changePage}>another page…</button>{/if}
          {:else}{image.w} × {image.h} px{/if}
        </div>
        <div class="muted small">Drop another file here to use that instead.</div>
      </div>
    {:else}
      <div class="grow">
        <strong>Drop an image, a PDF, an SVG or a G-code file here</strong>
        <div class="muted small">{pdfBusy ? "Reading the document…" : "or paste an image (Ctrl+V), or choose a file:"}</div>
      </div>
    {/if}
    {#if !image && !job}<button title="draw lines, shapes and text on an empty page" onclick={() => onBlank?.($state.snapshot(draft))}>Blank page</button>{/if}
    <label class="btn">{image ? "Another…" : "Choose…"}<input type="file" accept={job || image ? "image/*,.svg,.pdf,application/pdf" : "image/*,.svg,.pdf,application/pdf,.gcode,.nc,.ngc,.txt,.tap,.gc"} hidden onchange={(e) => pick(e.target.files)} /></label>
  </section>
  {#if pdf}
    <section class="pages">
      <div class="row"><strong class="small grow">{pdf.name}: which page?</strong><button onclick={() => (pdf = null)}>Cancel</button></div>
      <div class="pagegrid">
        {#each pdf.pages as pg (pg.n)}
          <button class="page" class:current={pdf.current === pg.n} disabled={pdfBusy} onclick={() => loadPage(pdf, pg)} title="{Math.round(pg.w)} × {Math.round(pg.h)} mm{pg.images ? ', has pictures' : ''}">
            <img src="/api/pdf/{pdf.pdf_id}/thumb/{pg.n}" alt="page {pg.n}" loading="lazy" />
            <span class="small">{pg.n}</span>
          </button>
        {/each}
      </div>
    </section>
  {/if}
  {#if !active}<label class="small muted"><input type="checkbox" bind:checked={flipY} /> G-code files: Y axis points up (flip them)</label>{/if}
  {#if image}
    <section>
      <label class="check" title="find what the photo is of and leave everything else out (the background becomes blank paper)">
        <input type="checkbox" bind:checked={p.cutout} disabled={cutting} />
        <span><strong>Cut out the subject</strong><br /><span class="muted small">Leave the background out: only what the photo
          is of is drawn, on blank paper. The first time, the hub downloads the 176 MB model it uses.</span></span>
      </label>
    </section>
  {/if}
{/if}

<!-- 2. Size and position -->
{#if active && step === "size"}
  <section>
    <h3>Paper</h3>
    <div class="grid2">
      <label for="pp">Paper</label>
      <select id="pp" value={P.preset} onchange={(e) => preset(e.target.value)}>
        {#each Object.keys(live.papers) as nm}<option value={nm}>{nm}</option>{/each}
      </select>
      {#if P.preset === "Custom"}
        <label for="pw">Width × height</label>
        <div class="row"><input id="pw" type="number" bind:value={P.w} /><input type="number" aria-label="paper height" bind:value={P.h} /></div>
        <label for="pt" title="how far the drawing surface stands off the board: 0 for paper, the depth for a box canvas">Thickness (mm)</label>
        <input id="pt" type="number" step="1" min="0" value={P.thickness ?? 0}
          oninput={(e) => (P.thickness = Math.max(0, +e.target.value || 0))} />
      {/if}
    </div>
  </section>

  <section>
    <h3>{gcodeEdit ? "Position" : "Size and position"}</h3>
    <div class="grid2">
      {#if !gcodeEdit}
        <label for="sz">Size</label>
        <select id="sz" bind:value={p.size_mode}>
          {#each SIZES as [k, label]}
            {#if k !== "original" || hasRealSize}<option value={k}>{label}</option>{/if}
          {/each}
        </select>
        {#if p.size_mode === "custom"}
          <label for="w">Width × height (mm)</label>
          <div class="row">
            <input id="w" type="number" step="1" min="1" value={p.width} onchange={(e) => setSize("w", e.target.value)} />
            <input type="number" step="1" min="1" aria-label="height (mm)" value={p.height} onchange={(e) => setSize("h", e.target.value)} />
            <label class="small" title="keep the picture's shape"><input type="checkbox" bind:checked={p.lock} /> keep shape</label>
          </div>
        {/if}
      {/if}
      <span class="lbl">Position</span>
      <div class="row aligns">
        {#each [["x", ALIGN_X], ["y", ALIGN_Y]] as [axis, opts]}
          <div class="seg" role="group" aria-label={axis === "x" ? "align across" : "align down"}>
            {#each opts as [k, label, d]}
              {@const on = p[`align_${axis}`] === k}
              <button class:on aria-pressed={on} title="{label}{on ? ' (press again to place it yourself)' : ''}" aria-label={label}
                onclick={() => (p[`align_${axis}`] = on ? "custom" : k)}>
                <svg viewBox="0 0 20 20" aria-hidden="true"><path class="bar" d={d[0]} /><path class="box" d={d[1]} /></svg>
              </button>
            {/each}
          </div>
        {/each}
      </div>
      {#if p.align_x === "custom" || p.align_y === "custom"}
        <label for="ox">x, y on the paper (mm)</label>
        <div class="row">
          <input id="ox" type="number" step="0.5" disabled={p.align_x !== "custom"} bind:value={ui.offset.x} />
          <input type="number" step="0.5" aria-label="y on the paper (mm)" disabled={p.align_y !== "custom"} bind:value={ui.offset.y} />
        </div>
      {/if}
      {#if p.size_mode !== "original" && p.size_mode !== "custom" || p.align_x !== "custom" && p.align_x !== "centre" || p.align_y !== "custom" && p.align_y !== "centre"}
        <label for="fm" title="the gap kept from the paper's edges">Margin (mm)</label>
        <input id="fm" type="number" step="1" min="0" bind:value={p.place_margin} />
      {/if}
    </div>
    {#if !gcodeEdit}
      <div class="row">
        <button title="turn 90° anticlockwise" aria-label="turn anticlockwise" onclick={() => rotate(-90)}>⟲</button>
        <button title="turn 90° clockwise" aria-label="turn clockwise" onclick={() => rotate(90)}>⟳</button>
        <label class="small" title="leave out the blank border around the picture, so the drawing itself is sized and placed">
          <input type="checkbox" bind:checked={p.trim} /> Trim blank border
        </label>
      </div>
      {#if p.size_mode === "cover"}<p class="muted small">Cover fills the space and crops what doesn't fit; the position says which part shows.</p>{/if}
    {/if}
    <p class="muted small">Drag it on the board to put it anywhere (that makes the position custom).</p>
  </section>
{/if}

<!-- 3. Drawing -->
{#if active && step === "drawing"}
  {#if image}
    <section>
      <h3>Picture</h3>
      <div class="row wrap">
        <label class="small"><input type="checkbox" bind:checked={p.contrast} /> Boost contrast</label>
        <label class="small"><input type="checkbox" bind:checked={p.invert} /> Invert</label>
        {#if colourPens}
          <label class="small" title="pens that draw a colour of the picture: find those colours by the pens' own colours"><input type="checkbox" bind:checked={p.match_pens} /> Match colours to the pens' colours</label>
        {/if}
      </div>
    </section>

    <section class="pens-ed">
      <h3>Pens</h3>
      {#if image && pickColours.length > 1}
        <div class="row wrap setup">
          <span class="small">Draw it in</span>
          <input type="number" min="1" max={MAX_COLOURS} bind:value={setupN} aria-label="how many colours" />
          <span class="small">colours, with my pens</span>
          <button onclick={setupPens} title="one pen per main colour of the picture, each your pen nearest that colour (replaces the pens below)">Set up pens</button>
        </div>
      {/if}
      <div class="tabs" role="tablist" aria-label="Pens, in drawing order">
        {#each p.inks as k, i (k)}
          <button role="tab" aria-selected={i === cur} class:on={i === cur} class:dropat={dragOverAt === i && dragFrom !== i} onclick={() => (cur = i)}
            draggable="true" ondragstart={(e) => ((dragFrom = i), (e.dataTransfer.effectAllowed = "move"), e.dataTransfer.setData("text/plain", String(i)))}
            ondragover={(e) => (e.preventDefault(), (dragOverAt = i))} ondragleave={() => dragOverAt === i && (dragOverAt = null)}
            ondrop={(e) => tabDrop(e, i)} ondragend={() => (dragFrom = dragOverAt = null)}
            title={`${inkTitle(k, i)}: drawn ${i === 0 ? "first" : i === p.inks.length - 1 ? "last" : `${i + 1}${["st", "nd", "rd"][i] ?? "th"}`}`}>
            <span class="sw" style="background:{inkColourOf(k)}"></span>{inkTitle(k, i)}
          </button>
        {/each}
        <button class="add" title="add a pen" aria-label="add a pen" onclick={addInk}>+</button>
      </div>
      {#if ink}
        {@const st = inkStats[cur]}
        <div class="panel" role="tabpanel">
          <div class="row">
            <input type="color" title="pen colour" value={inkColourOf(ink)} oninput={(e) => (ink.color = e.target.value)} />
            <input class="grow" placeholder={`${inkTitle(ink, cur)}: name it (e.g. red marker)`} bind:value={ink.name} />
            <button class="order" title="draw this pen earlier (or drag its tab)" disabled={cur === 0} onclick={() => moveInk(-1)}>← earlier</button>
            <button class="order" title="draw this pen later (or drag its tab)" disabled={cur === p.inks.length - 1} onclick={() => moveInk(1)}>later →</button>
            <button class="icon" title="remove this pen" disabled={p.inks.length < 2} onclick={removeInk}>✕</button>
          </div>

          <div class="grid2">
            <label for="src">Draws</label>
            <select id="src" value={typeof ink.source === "number" ? "colour" : ink.source} onchange={(e) => setSource(e.target.value)}>
              <option value="all">the whole picture</option>
              <option value="match">the parts in its colour</option>
              {#if typeof ink.source === "number"}<option value="colour">a colour of the picture (older jobs)</option>{/if}
              {#if image?.vector}<option value="vector">the {docKind}'s own lines</option>{/if}
            </select>
          </div>
          {#if ink.source === "all" && hasPicks}
            <label class="small"><input type="checkbox" bind:checked={ink.skip_picked} /> Leave out colours other pens pick</label>
          {:else if typeof ink.source === "number"}
            <p class="muted small"><span class="sw" style="background:{palette[ink.source] ?? '#ccc'}"></span>the picture is split
              into {colourPens} colour{colourPens === 1 ? "" : "s"}, one for each pen set to this; this pen gets colour
              {ink.source + 1}{#if ink.color}<button class="link" title="use the picture's colour for the pen" onclick={() => (ink.color = null)}>↺ picture's colour</button>{/if}</p>
          {:else if ink.source === "vector"}
            <p class="muted small">Exactly the lines in the {docKind} ({image.vector}), where the picture is: text comes out as outlined
              letters. For single-line text, use a pen on the whole picture in Handwriting style instead.</p>
            {#if image.line_colours?.length > 1}
              <div class="palette" aria-label="the {docKind}'s line colours">
                {#each image.line_colours as c}
                  <button class="swatch" class:on={ink.picks.includes(c)} style="background:{c}" title="only lines in {c}" aria-label="only lines in {c}"
                    onclick={() => togglePick(c)}></button>
                {/each}
                <span class="muted small">{ink.picks.length ? "only these colours" : "all colours (pick some to draw only those)"}</span>
              </div>
            {/if}
            <div class="grid2">
              <label for="inf" title="fill the {docKind}'s filled shapes (in these colours) as well as drawing round them, like a 3D printer's infill">Infill</label>
              <div class="row">
                <select id="inf" value={ink.infill?.pattern ?? "none"}
                  onchange={(e) => (ink.infill = e.target.value === "none" ? null : { pct: 100, ...(ink.infill ?? {}), pattern: e.target.value })}>
                  <option value="none">none: outlines only</option>
                  <option value="lines">lines, back and forth</option>
                  <option value="grid">grid (crossed)</option>
                  <option value="concentric">following the shape</option>
                  <option value="waves">waves</option>
                  <option value="zigzag">zigzag</option>
                  <option value="dots">dots</option>
                </select>
                {#if ink.infill}
                  <input type="number" min="5" max="100" step="5" aria-label="infill density (%)" title="100%: solid, rows touching; 50%: rows twice as far apart"
                    value={ink.infill.pct ?? 100} oninput={(e) => (ink.infill = { ...ink.infill, pct: Math.max(5, Math.min(100, +e.target.value || 100)) })} />
                  <span class="muted small">%</span>
                {/if}
              </div>
            </div>
            {#if ink.infill}<p class="muted small">Filled shapes are filled in inside the outline, finely, a shape at a time
              ({ink.infill.pct ?? 100}% of solid{ink.infill.pattern === "grid" ? ": half the rows each way" : ""}).
              {(ink.infill.pct ?? 100) >= 100 ? "Solid: anything the pattern leaves bare (a narrow tip, a corner) gets a line through it too, even if that spills a hair over the edge." : "Lighter than solid: just the pattern, inside the outline."}</p>{/if}
          {:else if ink.source === "match"}
            <p class="muted small"><span class="sw" style="background:{inkColourOf(ink)}"></span>The parts of the picture
              closest to this pen's colour (the colour box above).{#if matchPens > 1}{" "}The {matchPens} pens set to this share the
              picture out between them, each taking what's nearest its colour.{/if}</p>
            <label class="small"><input type="checkbox" checked={showPicks}
              onchange={(e) => { showPicks = e.target.checked; if (!showPicks) ink.picks = []; }} /> Only certain colours (pick them)</label>
          {/if}
          {#if ink.source === "pick" || (ink.source === "match" && showPicks)}
            <div class="pick">
              <div class="chosen">
                {#each ink.picks as h (h)}
                  <button class="chip" title="remove {h}" onclick={() => togglePick(h)}><span class="sw" style="background:{h}"></span>{h} ✕</button>
                  {#if pdfFills.length && !pdfFills.includes(h)}
                    {@const n = nearestFill(h)}
                    <button class="link small" title="{h} isn't one of the {docKind}'s colours: swap it for the nearest that is" onclick={() => swapPick(h, n)}>
                      → <span class="sw" style="background:{n}"></span>{n}</button>
                  {/if}
                {:else}
                  <span class="muted small">Nothing picked yet: click the picture, or a colour below.</span>
                {/each}
              </div>
              {#if pdfFills.length}
                <div class="palette" aria-label="the {docKind}'s colours">
                  {#each pdfFills as c}
                    <button class="swatch" class:on={ink.picks.includes(c)} style="background:{c}" title="{c}: exactly the areas filled with it"
                      aria-label="pick {c}" onclick={() => togglePick(c)}></button>
                  {/each}
                  <span class="muted small">the {docKind}'s own colours: each takes exactly the areas filled with it</span>
                </div>
              {:else if pickColours.length}
                <div class="palette" aria-label="the picture's main colours">
                  {#each pickColours as c}
                    <button class="swatch" class:on={ink.picks.includes(c.color)} style="background:{c.color}"
                      title="{c.color} · {Math.round(c.share * 100)}% of the ink" aria-label="pick {c.color}" onclick={() => togglePick(c.color)}></button>
                  {/each}
                </div>
              {/if}
              <div class="samplebox">
                <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
                <img class="sample" bind:this={sampleImg} src={p.cutout && image.subjectTrim ? `/api/images/${image.id}/subject.png` : `/api/images/${image.id}`} alt="Colours to pick from" draggable="false"
                  onpointerdown={sampleDown} onpointermove={sampleMove} onpointerup={sampleUp}
                  onpointercancel={() => ((picking = false), (loupe = null))} onpointerleave={(e) => e.pointerType === "mouse" && (loupe = null)} />
                {#if loupe}
                  <div class="loupe" style="left:{loupe.left}px;top:{loupe.top}px" aria-hidden="true">
                    <canvas bind:this={loupeCanvas} style="width:{LOUPE_N * LOUPE_K}px;height:{LOUPE_N * LOUPE_K}px"></canvas>
                    <div class="hex"><span class="sw" style="background:{loupe.hex}"></span>{loupe.hex}</div>
                  </div>
                {/if}
              </div>
              <p class="muted small">{matchMedia?.("(pointer: coarse)")?.matches ? "Press on the picture and slide: lift your finger to pick the colour in the box." : "Point at the picture to magnify it; click to pick the colour in the box."}</p>
              {#if !onlyFills}
                <label class="small" title="for colours that are tints of each other (a light and a dark blue)"><input type="checkbox"
                  checked={!!ink.exact} onchange={(e) => (ink.exact = e.target.checked)} /> Exact colour (not its lighter tints)</label>
                <div class="row">
                  <label for="tol" class="small">{ink.exact ? "Within" : "Takes in shades within"}</label>
                  <input id="tol" class="grow" type="range" min={ink.exact ? 0 : 5} max="60" step="1" bind:value={ink.tol} />
                  <span class="small muted">{ink.tol}</span>
                </div>
              {/if}
              <p class="muted small">{onlyFills ? `Exactly the ${docKind}'s areas in these colours.` : ink.exact ? "Only these colours, near enough." : "Each picked colour takes in its lighter tints too."}
                Pens that draw the whole picture leave picked colours out.</p>
            </div>
          {/if}

          <div class="grid2 penkind">
            <label for="ptype">Pen</label>
            <div class="row">
              <select id="ptype" value={ink.type || ""} onchange={(e) => setType(ink, e.target.value)}>
                <optgroup label="Kinds of pen">{#each Object.entries(penTypes).filter(([, t]) => t.builtin) as [k, t]}<option value={k}>{t.label}</option>{/each}</optgroup>
                {#if Object.values(penTypes).some((t) => !t.builtin)}<optgroup label="Your pens">{#each Object.entries(penTypes).filter(([, t]) => !t.builtin) as [k, t]}<option value={k}>{t.label}</option>{/each}</optgroup>{/if}
                <option value="">Other</option>
              </select>
              {#if penTypes[ink.type]}{@const pt = penTypes[ink.type]}<span class="muted small">{pt.width} mm{+pt.bleed ? `, bleeds ${pt.bleed}` : ""}{pt.feed ? `, ${pt.feed} mm/min` : ""}{pt.one_way ? ", one way" : ""}{pt.cross === false ? ", no crossing" : ""}</span>{/if}
            </div>
            {#if !ink.type}
              <label for="pen">Nib width (mm)</label><input id="pen" type="number" step="0.05" min="0.05" bind:value={ink.width} />
              <label for="bleed" title="how much wider the ink spreads on paper at the normal speed; more when it moves slower">Bleed (mm)</label>
              <input id="bleed" type="number" step="0.05" min="0" bind:value={ink.bleed} />
              <label for="pfeed" title="leave empty to use the drawing speed in Settings">Speed (mm/min)</label>
              <input id="pfeed" type="number" step="100" min="100" placeholder={String(live.settings?.feeds?.draw ?? 1800)} bind:value={ink.feed} />
            {/if}
            {#if ink.source !== "vector"}
              <label for="mode">Style</label>
              <select id="mode" bind:value={ink.mode}>
                {#each MODES as [m, label]}<option value={m}>{label}</option>{/each}
              </select>
            {/if}
          </div>
          {#if ink.source !== "vector" && ink.mode === "oneline"}
            <p class="muted small">The whole picture as one line that never lifts off the paper: it winds tightly where
              it's dark and loosely where it's light. Works best on a photo with one clear subject (try Cut out the subject).</p>
          {:else if ink.source !== "vector" && ink.mode === "oneline_lifts"}
            <p class="muted small">Like One line, but the pen lifts instead of drawing a long line across blank paper, so
              separate parts (a player and the ball) are each one line of their own.</p>
          {/if}
          {#if ink.source !== "vector" && ink.mode === "centreline"}
            <p class="muted small">One line down the middle of every stroke, the way it was written: nothing is filled in
              or outlined. Choose a pen about as wide as the writing (nib plus bleed){#if st?.strokeMm}: <strong>its strokes are about
              {st.strokeMm.toFixed(1)} mm wide</strong> at this size{/if}.</p>
          {/if}
          <div class="grid2" class:hidden={ink.source === "vector"}>
            {#if show("layers")}<label for="lay">Hatch layers</label><input id="lay" type="number" min="1" max="4" bind:value={ink.layers} />{/if}
            {#if show("levels")}<label for="lev">Contour levels</label><input id="lev" type="number" min="1" max="12" bind:value={ink.levels} />{/if}
            {#if show("spacing")}<label for="sp">{spacingLabel}</label><input id="sp" type="number" step="0.1" placeholder="auto" bind:value={ink.spacing} />{/if}
            {#if show("angle")}<label for="ang">Angle (°)</label><input id="ang" type="number" step="5" placeholder="auto" bind:value={ink.angle} />{/if}
            {#if show("amplitude")}<label for="amp">Wiggle</label><input id="amp" type="number" step="0.1" placeholder="auto" bind:value={ink.amplitude} />{/if}
            {#if show("anchor")}<label for="anc">Leg held fixed</label><select id="anc" bind:value={p.anchor}><option value="left">left</option><option value="right">right</option></select>{/if}
            {#if show("threshold")}<label for="thr">Ink darker than (%)</label><input id="thr" type="number" step="5" min="1" max="99" placeholder="auto" bind:value={ink.threshold} />{/if}
            <label for="blur">Smoothing (px)</label><input id="blur" type="number" step="0.5" min="0" bind:value={ink.blur} />
            {#if show("simplify")}<label for="simp">Simplify (px)</label><input id="simp" type="number" step="0.5" min="0" bind:value={ink.simplify} />{/if}
            {#if show("edge")}
              <label for="edge" title="where the colour stops">Edge</label>
              <div class="row">
                <select id="edge" value={ink.edge_mode || "auto"} onchange={(e) => (ink.edge_mode = e.target.value)}>
                  <option value="auto">{ink.mode === "scrub" ? "over the line (usual)" : "inside the line (usual)"}</option>
                  <option value="inside">inside the line</option>
                  <option value="on">on the line</option>
                  <option value="over">over the line by…</option>
                </select>
                {#if ink.edge_mode === "over"}<input type="number" step="0.5" min="0" placeholder="1" bind:value={ink.edge_mm} /><span class="small muted">mm</span>{/if}
              </div>
            {/if}
            {#if show("join")}
              <label for="join" title="patches (letters, shapes) closer than this are scrubbed as one: one scribble across the gap, not each over the other">Join patches within (mm)</label>
              <input id="join" type="number" step="0.5" min="0" placeholder={String(Math.max(3, Math.round(2 * (penTypes[ink.type]?.width ?? ink.width ?? 1) * 10) / 10))} bind:value={ink.join} />
            {/if}
            {#if show("thin")}
              <label for="thin" title="the parts too narrow for this pen to colour inside">Thin parts</label>
              <select id="thin" value={ink.thin || "line"} onchange={(e) => (ink.thin = e.target.value)}>
                <option value="line">one line down the middle</option>
                <option value="skip">leave out</option>
              </select>
            {/if}
            {#if show("min_len")}<label for="ml">{ink.mode === "centreline" ? "Ignore specks under (mm)" : "Drop strokes under (mm)"}</label><input id="ml" type="number" step="1" min="0" bind:value={ink.min_len} />{/if}
          </div>

          <div class="row wrap area">
            <span class="small">Only in an area</span>
            {#if ink.area}
              <select value={ink.area.outside ? "out" : "in"} onchange={(e) => (ink.area = { ...ink.area, outside: e.target.value === "out" })} aria-label="inside or outside the area">
                <option value="in">inside it</option><option value="out">outside it</option>
              </select>
              <button onclick={() => (ui.areaPick = { for: "ink", active: true })}>Draw again</button>
              <button onclick={() => (ink.area = null)}>Clear</button>
            {:else}
              <button title="drag a box on the board: this pen only draws in it (or outside it)" onclick={() => (ui.areaPick = { for: "ink", active: true })}>Draw it on the board</button>
            {/if}
            {#if ui.areaPick?.active && ui.areaPick.for === "ink"}<span class="muted small">drag a box on the board…</span>{/if}
          </div>
          <div class="row wrap solo">
            {#if p.inks.length > 1}
              <label class="small"><input type="checkbox" bind:checked={solo} /> Show only this pen on the board</label>
            {/if}
            {#if st}
              <span class="muted small">{st.strokes ? `${st.strokes} pen landing${st.strokes === 1 ? "" : "s"} · ${(st.len / 1000).toFixed(1)} m · about ${fmtTime(st.t)} drawing` : "draws nothing"}</span>
            {/if}
          </div>
        </div>
      {/if}
      <p class="muted small">Tabs are in drawing order (light colours first usually looks best). The plotter stops at every
        change of pen and tells you which one to put in.</p>
    </section>
  {/if}
  {#if image}
    <section>
      <h3>Drawing on top</h3>
      {#if drawOn}
        <DrawLayer shapes={$state.snapshot(p.drawing?.shapes ?? [])} bind:pen={drawPen} />
        <div class="row"><button class="primary" onclick={() => (drawOn = false)}>Done drawing</button>
          <span class="muted small">then you can drag the picture again</span></div>
      {:else}
        <div class="row">
          <button onclick={startDrawing}>{drawnCount ? "Edit the drawing" : "Draw on it"}</button>
          {#if drawnCount}<button onclick={() => (p.drawing = null)}>Remove it</button>{/if}
          <span class="muted small">{drawnCount ? `${drawnCount} shape${drawnCount === 1 ? "" : "s"}, drawn last with their own pen` : "lines, shapes and lettering over the picture"}</span>
        </div>
      {/if}
    </section>
  {/if}

  {#if gcodeEdit && gcodePens.length > 1}
    <section>
      <h3>Pens</h3>
      <p class="muted small">This G-code changes pen {gcodePens.length - 1} time{gcodePens.length > 2 ? "s" : ""} (M6 T…). Say what each pen is:</p>
      <ol class="inks">
        {#each gcodePens as pen, i}
          <li class="row">
            <input type="color" bind:value={pen.color} />
            <input class="grow" placeholder={`Pen ${i + 1}: name it`} bind:value={pen.name} />
            <input type="number" step="0.1" min="0.1" bind:value={pen.width} title="pen width (mm)" /><span class="muted small">mm</span>
          </li>
        {/each}
      </ol>
    </section>
  {/if}
  {#if pensUsed > 1 && ui.preview}
    <div class="pens">
      {#each ui.preview.pens as pen, i}
        <span class="pen" title={pen.name || `pen ${i + 1}`}><span class="sw" style="background:{pen.color}"></span>{pen.name || `pen ${i + 1}`} · {pen.width} mm</span>
      {/each}
    </div>
  {/if}
  {#each orderCautions as c}
    <p class="caution small">⚠ {c.text}
      {#if c.fix === "first" && inkOfPen(c.later) > inkOfPen(c.earlier) && inkOfPen(c.earlier) >= 0}
        <button class="link" onclick={() => drawFirst(c)}>Swap the order</button>{/if}</p>
  {/each}
{/if}

<!-- 4. Print -->
{#if active && step === "print" && job}
  <section>
    <PrintPanel jobId={job.id} button={false} bind:action={printAction} onJob={(n) => ((job = n), useKey(n.id))} onStarted={started} />
  </section>
{/if}

<!-- the footer: what it's doing, and where to go next -->
</div>
{#if active}
  <footer class="cta" bind:offsetHeight={ctaH}>
    <div class="status small" aria-live="polite">
      {#if cutting}<span class="spin" aria-hidden="true"></span> Cutting out the subject… (the first time, the hub downloads its model)
      {:else if busy || stepBusy}<span class="spin" aria-hidden="true"></span> {stepBusy ? "Saving…" : "Generating…"}
      {:else if ui.preview}
        <span class="muted">{ui.preview.strokes.length} strokes · {(ui.preview.draw_len / 1000).toFixed(1)} m of line ·
          about {fmtTime(ui.preview.total)}{#if pensUsed > 1} · {pensUsed} pens, {changes} change{changes === 1 ? "" : "s"}{/if}</span>
      {:else if !gcodeEdit}<span class="muted">Getting the drawing ready…</span>{/if}
    </div>
    {#if step !== "print"}{#each problems as pr}<p class="warn small">{pr}</p>{/each}{/if}
    {#if step === "print" && printAction?.note}<p class="muted small">{printAction.note}</p>{/if}
    <div class="btns">
      {#if prevStep}<button onclick={() => goTo(prevStep)} disabled={stepBusy}>← Back</button>{/if}
      <span class="grow"></span>
      <button onclick={cancel} title={dirty ? "throw away what isn't saved" : "back to the jobs"}>{dirty ? "Cancel" : "Close"}</button>
      {#if step !== "print"}
        <button disabled={!dirty || !canSave || stepBusy} onclick={() => save()}>Save</button>
        {#if nextStep}
          <button class="primary" disabled={stepBusy || !reachable(nextStep)} onclick={() => goTo(nextStep)}>
            {nextStep === "print" && (!job || dirty) ? "Save, then print →" : `${STEP_LABEL[nextStep]} →`}</button>
        {/if}
      {:else if printAction}
        <button class="primary" disabled={printAction.disabled || !printAction.run} onclick={runPrint}>{printAction.label}</button>
      {/if}
    </div>
    {#if !offer && (dirty || written)}
      <p class="saved muted small">
        {#if !job}Not saved as a job yet{:else}Unsaved changes{/if}{autosavedAt ? ` · kept safe at ${clock(autosavedAt)}` : ""}
        {#if job && (written || autosavedAt)}· <button class="link" onclick={revert}>go back to the saved job</button>{/if}
      </p>
    {/if}
  </footer>
{/if}
</div>

<style>
  .editing {
    background: var(--accent-soft);
    border: 1px solid var(--accent);
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 13px;
  }
  .drop {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 12px;
    align-items: center;
    border: 2px dashed var(--line);
    border-radius: 8px;
    padding: 12px;
  }
  .drop.over {
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .drop img {
    width: 56px;
    height: 56px;
    object-fit: contain;
    background: white;
    border-radius: 4px;
    transition: transform 0.2s;
  }
  .grid2 .row input,
  .grid2 > input {
    width: 84px;
  }
  .name {
    width: 100%;
    font-weight: 600;
  }
  .inks {
    list-style: none;
    padding: 0;
    margin: 8px 0;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .inks li {
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 6px;
  }
  .inks input[type="number"] {
    width: 64px;
  }
  .inks .grow {
    min-width: 0;
  }
  input[type="color"] {
    width: 34px;
    height: 30px;
    padding: 1px;
    border-radius: 4px;
    flex: none;
  }
  .icon {
    padding: 4px 8px;
    flex: none;
  }
  .link {
    border: none;
    background: none;
    padding: 0 2px;
    color: var(--accent);
    cursor: pointer;
  }
  .sw {
    display: inline-block;
    width: 12px;
    height: 12px;
    border-radius: 3px;
    border: 1px solid rgba(0, 0, 0, 0.2);
    vertical-align: -2px;
    margin-right: 4px;
  }
  .pens {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    font-size: 12px;
    margin-bottom: 8px;
  }
  .lbl {
    align-self: center;
  }
  .aligns {
    gap: 8px;
  }
  .seg {
    display: inline-flex;
    gap: 1px;
    padding: 2px;
    border: 1px solid var(--line);
    border-radius: 6px;
    background: white;
  }
  .seg button {
    width: 30px;
    height: 28px;
    padding: 4px;
    border: 0;
    border-radius: 4px;
    background: none;
    display: grid;
    place-items: center;
    color: var(--muted);
  }
  .seg button:hover {
    background: var(--accent-soft);
    color: var(--text);
  }
  .seg button.on {
    background: var(--accent);
    color: white;
  }
  .seg svg {
    width: 20px;
    height: 20px;
  }
  .seg .bar {
    fill: none;
    stroke: currentColor;
    stroke-width: 1.6;
    stroke-linecap: round;
  }
  .seg .box {
    fill: currentColor;
    opacity: 0.75;
  }
  .tabs button.dropat {
    box-shadow: inset 3px 0 0 var(--accent);
  }
  .tabs button[draggable="true"] {
    cursor: grab;
  }
  .order {
    padding: 4px 8px;
    font-size: 12px;
    flex: none;
  }
  .caution {
    color: var(--warn);
    background: #fff4e5;
    border-radius: 4px;
    padding: 3px 6px;
    margin: 4px 0;
  }
  .hidden {
    display: none;
  }
  .pagegrid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(78px, 1fr));
    gap: 6px;
    max-height: 340px;
    overflow: auto;
    margin: 6px 0;
  }
  .page {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 2px;
    padding: 4px;
  }
  .page.current {
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .page img {
    width: 100%;
    height: 90px;
    object-fit: contain;
    background: white;
    box-shadow: 0 0 0 1px var(--line);
  }
  .tabs {
    display: flex;
    flex-wrap: wrap;
    gap: 2px;
    border-bottom: 1px solid var(--line);
  }
  .tabs button {
    border-radius: 6px 6px 0 0;
    border-bottom: none;
    margin-bottom: -1px;
    background: var(--bg);
    max-width: 160px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tabs button.on {
    background: var(--panel);
    border-color: var(--line);
    border-bottom: 1px solid var(--panel);
    font-weight: 600;
  }
  .tabs .add {
    font-weight: 600;
    padding: 5px 10px;
  }
  .panel {
    border: 1px solid var(--line);
    border-top: none;
    border-radius: 0 0 6px 6px;
    padding: 8px;
    background: var(--panel);
    margin-bottom: 6px;
  }
  .panel .grid2 > #src,
  .panel .grid2 > #mode,
  .penkind select {
    max-width: none;
  }
  .penkind {
    margin-top: 8px;
  }
  .pick {
    border-left: 3px solid var(--accent-soft);
    padding-left: 8px;
    margin: 6px 0;
  }
  .chosen {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    margin-bottom: 6px;
  }
  .chip {
    padding: 2px 6px;
    font-size: 12px;
    font-family: ui-monospace, monospace;
  }
  .setup input {
    width: 3.5em;
  }
  .palette {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    margin-bottom: 6px;
  }
  .swatch {
    width: 26px;
    height: 26px;
    padding: 0;
    border: 1px solid rgba(0, 0, 0, 0.25);
  }
  .swatch.on {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }
  .samplebox {
    position: relative;
  }
  .loupe {
    position: absolute;
    z-index: 20;
    pointer-events: none;
    background: white;
    border-radius: 8px;
    padding: 4px;
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.35);
  }
  .loupe canvas {
    display: block;
    border-radius: 5px;
  }
  .loupe .hex {
    font: 12px ui-monospace, monospace;
    text-align: center;
    padding-top: 3px;
  }
  .sample {
    touch-action: none;
    user-select: none;
    -webkit-user-select: none;
    display: block;
    width: 100%;
    max-height: 220px;
    object-fit: contain;
    background: white;
    border: 1px solid var(--line);
    border-radius: 4px;
    cursor: crosshair;
  }
  .solo {
    margin-top: 6px;
  }
  /* ---- the steps and the footer */
  .wiz {
    display: flex;
    flex-direction: column;
    gap: 8px;
    margin-bottom: 4px;
  }
  .steps {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    gap: 4px;
  }
  .steps li {
    flex: 1;
    display: flex;
    min-width: 0;
  }
  .steps button {
    width: 100%;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 2px;
    padding: 4px 2px 5px;
    border: 0;
    border-bottom: 3px solid var(--line);
    border-radius: 0;
    background: none;
    color: var(--muted);
    font-size: 12px;
    line-height: 1.2;
  }
  .steps button:disabled {
    opacity: 0.5;
  }
  .steps .n {
    width: 20px;
    height: 20px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: var(--line);
    color: var(--text);
    font-weight: 700;
    font-size: 11px;
  }
  .steps .lbl {
    max-width: 100%;
    text-align: center;
  }
  .steps button.past {
    border-bottom-color: var(--accent-soft);
    color: var(--text);
  }
  .steps button.past .n {
    background: var(--accent-soft);
    color: var(--accent);
  }
  .steps button.on {
    border-bottom-color: var(--accent);
    color: var(--text);
    font-weight: 600;
  }
  .steps button.on .n {
    background: var(--accent);
    color: white;
  }
  .offer,
  .note {
    background: #fdf0d5;
    border: 1px solid #e9c46a;
    border-radius: 6px;
    padding: 4px 8px 6px;
    margin: 6px 0;
  }
  .offer p {
    margin: 2px 0 6px;
  }
  /* the editor fills the pane, so the footer sits at its bottom on a short step, and stays there
     (sticky) on a long one that scrolls; on a phone the page scrolls, and it sticks to the screen */
  /* The editor fills the pane (App gives it the whole pane while it's open): the steps scroll in .body
     and the footer sits under them, always in view. On a phone the page scrolls instead, so the
     footer is fixed to the bottom of the screen and the body leaves room for it. */
  .newjob.open {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
  }
  .newjob.open > .body {
    flex: 1;
    min-height: 0;
    overflow: auto;
    padding: 10px 12px 16px;
  }
  .cta {
    flex: none;
    z-index: 4;
    padding: 8px 12px 12px;
    background: var(--panel);
    border-top: 1px solid var(--line);
    box-shadow: 0 -6px 12px -8px rgba(0, 0, 0, 0.18);
  }
  @media (max-width: 800px) {
    .newjob.open > .body {
      overflow: visible;
      padding-bottom: calc(var(--cta-h) + 16px);
    }
    .cta {
      position: fixed;
      left: 0;
      right: 0;
      bottom: 0;
      z-index: 6;
      padding-bottom: calc(12px + env(safe-area-inset-bottom, 0px));
    }
  }
  .cta .status {
    min-height: 18px;
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .cta .warn,
  .cta p {
    margin: 4px 0 0;
  }
  .btns {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
    align-items: center;
  }
  .cta .saved {
    margin-top: 6px;
  }
  .spin {
    width: 12px;
    height: 12px;
    border: 2px solid var(--accent-soft);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin 0.8s linear infinite;
    flex: none;
  }
  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
  .drop img.big {
    width: 96px;
    height: 96px;
  }
  .check {
    display: flex;
    gap: 8px;
    align-items: flex-start;
  }
  .check input {
    /* the long text beside it would otherwise squash it (inputs get min-width: 0 in app.css) */
    flex: none;
    padding: 0;
    margin-top: 3px;
  }
</style>
