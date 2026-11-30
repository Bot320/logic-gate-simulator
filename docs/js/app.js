// Logic Gate Simulator - browser UI (port of logicsim/app.py MainWindow).
// Header bar, palette, canvas, status bar, theme, settings, autosave, files.
import * as symbols from "./symbols.js";
import { Circuit, Kind } from "./model.js";
import { makeDemoCircuit } from "./ui_geometry.js";
import { CircuitCanvas, DEFAULT_GRID_STEP, GRID_STEPS } from "./ui_canvas.js";
import { el, icon, Popover, row, segmented, toggleSwitch } from "./ui_widgets.js";

export const APP_TITLE = "Logic Gate Simulator";

const PALETTE = [
  [Kind.SWITCH, "Switch"],
  [Kind.BUTTON, "Push Button"],
  [Kind.LED, "LED"],
  [Kind.AND, "AND"],
  [Kind.OR, "OR"],
  [Kind.NOT, "NOT"],
  [Kind.NAND, "NAND"],
  [Kind.NOR, "NOR"],
  [Kind.XOR, "XOR"],
  [Kind.XNOR, "XNOR"],
  [Kind.BUFFER, "BUFFER"],
];
const ANNOTATION_TOOLS = [
  ["FRAME", "Comment Box"],
  ["TEXT", "Text"],
  ["TABLE", "Table"],
  ["TRUTH_TABLE", "Truth Table"],
  ["DESIGN_TABLE", "Design Table"],
];

const SETTINGS_KEY = "logicsim.settings";
const AUTOSAVE_KEY = "logicsim.autosave";
const DEFAULT_SETTINGS = { style: "US", grid_step: DEFAULT_GRID_STEP, snap: true, show_grid: true };
const ICON_W = 64, ICON_H = 40;
const NARROW = "(max-width: 760px)";

const HELP = [
  ["Controls", [
    ["Add", "click a palette entry (or drag it onto the canvas)"],
    ["Move", "drag a component (snaps to the grid)"],
    ["Wire", "drag from an output pin to an input pin"],
    ["Re-route", "drag a wire off the input pin it ends at"],
    ["Switch", "click to toggle"],
    ["Push button", "press and hold"],
    ["Select", "click a component, wire or note"],
    ["Delete", "Delete / Backspace, or right-click → Delete"],
    ["Inputs", "right-click a gate to set 2–8 inputs"],
    ["Label", "right-click a component → Label…"],
    ["Cancel wire", "Escape"],
  ]],
  ["Wire points", "Double-click a wire to add a point, drag it to route the wire, double-click it to remove it."],
  ["Comment box", "Drag the title bar to move it with its contents, drag the corner grip to resize, double-click the title to edit text and colour."],
  ["Text", "Double-click to edit, the corner grip resizes."],
  ["Table", "Double-click a cell to edit (Enter: down, Tab: right, Esc: close); right-click for rows, columns and widths."],
  ["Truth table", "Updates live from switches/buttons (inputs) and LEDs (outputs)."],
  ["Design table", "Truth table → circuit: add it from the palette and pick the number of inputs and outputs; click an output cell to cycle 0 → 1 → x (don’t care) and the circuit (switches, gates, LEDs) is rebuilt next to the table at once. Double-click a cell to type (header names become the switch/LED labels). Right-click: inputs/outputs, rebuild, detach (keep the circuit, stop updating) or delete. The row of the current switch state is highlighted; a red border means the table is invalid."],
  ["Grid", "Everything snaps to the grid (1, 2 or 4 units, grid menu in the header); hold Alt while dragging for 1-unit steps."],
  ["Navigate", [
    ["Pan", "drag empty space, middle-drag, or scroll"],
    ["Zoom", "Ctrl + scroll, or pinch"],
    ["Touch", "long-press for the context menu"],
  ]],
  ["Files", [
    ["Ctrl+N", "new"],
    ["Ctrl+O", "open a .json circuit"],
    ["Ctrl+S", "save (download .json)"],
  ]],
];

/** localStorage that never throws (private mode, blocked storage, ...). */
function safeStorage() {
  const mem = new Map();
  let ls = null;
  try { ls = window.localStorage; ls.getItem("x"); } catch (_) { ls = null; }
  return {
    getItem(k) { try { return ls ? ls.getItem(k) : (mem.has(k) ? mem.get(k) : null); } catch (_) { return null; } },
    setItem(k, v) { try { if (ls) ls.setItem(k, v); else mem.set(k, v); } catch (_) { /* quota */ } },
    removeItem(k) { try { if (ls) ls.removeItem(k); else mem.delete(k); } catch (_) { /* ignore */ } },
  };
}

export function memoryStorage() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k) };
}

function loadSettings(storage) {
  const s = { ...DEFAULT_SETTINGS };
  let data;
  try { data = JSON.parse(storage.getItem(SETTINGS_KEY) || "null"); } catch (_) { return s; }
  if (!data || typeof data !== "object") return s;
  if (symbols.STYLES.includes(data.style)) s.style = data.style;
  if (GRID_STEPS.includes(data.grid_step)) s.grid_step = data.grid_step;
  for (const k of ["snap", "show_grid"]) if (typeof data[k] === "boolean") s[k] = data[k];
  return s;
}

/**
 * Build the whole app inside `root`.
 * options: storage (getItem/setItem), theme ("light"|"dark"|null = follow system),
 *          setTitle (bool, default true), autosave (bool, default true)
 */
export function createApp(root, options = {}) {
  const storage = options.storage || safeStorage();
  const setDocTitle = options.setTitle !== false;
  const autosave = options.autosave !== false;
  const settings = loadSettings(storage);
  let currentName = null;
  let toastTimer = null;

  // ---- layout ------------------------------------------------------------------
  root.classList.add("lgs-app");
  root.replaceChildren();
  const wrap = el("main", { class: "canvas-wrap" });
  const toast = el("div", { class: "toast", role: "status", "aria-live": "polite", hidden: true });
  const status = el("div", { class: "status-text" });
  const statusBar = el("footer", { class: "statusbar" }, status);
  const fileInput = el("input", { type: "file", accept: ".json,application/json", hidden: true });
  const sidebar = el("aside", { class: "sidebar", "aria-label": "Parts palette" });
  const scrim = el("div", { class: "scrim", hidden: true });

  // restore the autosaved circuit, or the demo on the first visit
  let circuit = null, savedView = null;
  if (autosave) {
    try {
      const saved = JSON.parse(storage.getItem(AUTOSAVE_KEY) || "null");
      if (saved && typeof saved.json === "string") {
        circuit = Circuit.fromJson(saved.json);
        currentName = typeof saved.name === "string" ? saved.name : null;
        savedView = saved.view || null;
      }
    } catch (err) {
      console.warn("could not restore the autosaved circuit", err);
      circuit = null;
    }
  }
  if (!circuit) circuit = options.circuit || makeDemoCircuit();

  const canvas = new CircuitCanvas(wrap, circuit, {
    onChanged: () => { updateStatus(); scheduleAutosave(); },
    onSynthBuilt: (ann) => onSynthBuilt(ann),
  });
  canvas.setGrid({ step: settings.grid_step, snap: settings.snap, show: settings.show_grid });
  canvas.symbolStyle = settings.style;
  wrap.append(toast);

  // ---- header bar --------------------------------------------------------------------
  const headerPop = new Popover(root);
  const hbButton = (label, ic, title, onclick, cls = "") => el("button",
    { type: "button", class: `btn ${cls}`, title, "aria-label": label, onclick },
    icon(ic), el("span", { class: "btn-label" }, label));

  const sidebarBtn = el("button", { type: "button", class: "btn icon-only sidebar-toggle",
    title: "Show parts", "aria-label": "Show parts", "aria-expanded": "false",
    onclick: () => setSidebar(!root.classList.contains("sidebar-open")) }, icon("menu"));
  const style = segmented([
    { value: "US", label: ["US", el("span", { class: "seg-extra" }, " (ANSI)")], title: "Draw gates with US (ANSI) symbols" },
    { value: "EU", label: ["EU", el("span", { class: "seg-extra" }, " (IEC)")], title: "Draw gates with EU (IEC) symbols" },
  ], settings.style, (v) => {
    canvas.setSymbolStyle(v);
    redrawIcons();
    saveSettings();
  }, "style-switch");

  const gridBtn = el("button", { type: "button", class: "btn icon-only", title: "Grid", "aria-label": "Grid",
    "aria-haspopup": "dialog", onclick: () => togglePopover(gridBtn, buildGridMenu) }, icon("grid"));
  const helpBtn = el("button", { type: "button", class: "btn icon-only", title: "Controls", "aria-label": "Help",
    "aria-haspopup": "dialog", onclick: () => togglePopover(helpBtn, buildHelp) }, icon("help"));

  const header = el("header", { class: "headerbar" },
    el("div", { class: "hb-start" }, sidebarBtn,
      hbButton("New", "new", "New circuit (Ctrl+N)", () => newCircuit()),
      hbButton("Open", "open", "Open circuit (Ctrl+O)", () => openDialog()),
      hbButton("Save", "save", "Save circuit (Ctrl+S)", () => save())),
    el("div", { class: "hb-title" }, style.node),
    el("div", { class: "hb-end" }, gridBtn, helpBtn));

  function togglePopover(anchor, build) {
    if (headerPop.isOpen() && headerPop.anchor === anchor) { headerPop.close(); return; }
    const a = anchor.getBoundingClientRect(), r = root.getBoundingClientRect();
    headerPop.anchor = anchor;
    headerPop.show(build(), { x: a.left - r.left, y: a.top - r.top, w: a.width, h: a.height },
      { ignore: anchor, cls: "header-popover", focus: anchor });
    const prevClose = headerPop.onClosed;
    headerPop.onClosed = () => { headerPop.anchor = null; headerPop.onClosed = prevClose; };
  }

  function buildGridMenu() {
    const steps = segmented(GRID_STEPS.map((s) => ({ value: s, label: String(s), title: `${s} unit grid` })),
      canvas.gridStep, (v) => { canvas.setGrid({ step: v }); saveSettings(); }, "grid-steps");
    return el("div", { class: "pop-form grid-menu" },
      row("Snap to grid", toggleSwitch(canvas.snapEnabled, (v) => { canvas.setGrid({ snap: v }); saveSettings(); }, "Snap to grid")),
      row("Show grid", toggleSwitch(canvas.showGrid, (v) => { canvas.setGrid({ show: v }); saveSettings(); }, "Show grid")),
      row("Grid size", steps.node));
  }

  function buildHelp() {
    const box = el("div", { class: "help" });
    for (const [title, body] of HELP) {
      box.append(el("h3", {}, title));
      if (Array.isArray(body)) {
        box.append(el("dl", {}, body.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)])));
      } else box.append(el("p", {}, body));
    }
    box.append(el("div", { class: "help-footer" },
      el("strong", {}, APP_TITLE), el("span", {}, "Runs entirely in your browser. No tracking, nothing is uploaded — your circuit is kept in this browser’s local storage.")));
    return box;
  }

  // ---- palette --------------------------------------------------------------------------
  const icons = [];
  function heading(text) { return el("h2", { class: "palette-heading" }, text); }

  function paletteButton(value, label) {
    const cv = el("canvas", { class: "palette-icon", width: ICON_W, height: ICON_H, "aria-hidden": "true" });
    cv.dataset.kind = value;
    icons.push(cv);
    const btn = el("button", { type: "button", class: "palette-item", title: `Add ${label} (click or drag onto canvas)`,
      dataset: { value } }, cv, el("span", {}, label));
    let drag = null;
    btn.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      drag = { id: e.pointerId, x: e.clientX, y: e.clientY, ghost: null };
    });
    btn.addEventListener("pointermove", (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      if (!drag.ghost && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) > 6) {
        try { btn.setPointerCapture(e.pointerId); } catch (_) { /* synthetic */ }
        const g = el("canvas", { class: "drag-ghost", width: cv.width, height: cv.height });
        g.getContext("2d").drawImage(cv, 0, 0);
        g.style.width = `${ICON_W}px`;
        g.style.height = `${ICON_H}px`;
        document.body.append(g);
        drag.ghost = g;
        if (root.classList.contains("narrow")) setSidebar(false);
      }
      if (drag.ghost) {
        drag.ghost.style.transform = `translate(${e.clientX - ICON_W / 2}px, ${e.clientY - ICON_H / 2}px)`;
        const over = wrap.contains(document.elementFromPoint(e.clientX, e.clientY));
        drag.ghost.classList.toggle("over", over);
      }
    });
    const end = (e, cancelled) => {
      if (!drag || e.pointerId !== drag.id) return;
      const d = drag;
      drag = null;
      if (!d.ghost) return;
      d.ghost.remove();
      btn.dataset.dragged = "1";
      setTimeout(() => { delete btn.dataset.dragged; }, 0);
      if (cancelled) return;
      const target = document.elementFromPoint(e.clientX, e.clientY);
      if (target && wrap.contains(target)) {
        canvas.dropAt(value, e.clientX, e.clientY);
        canvas.canvas.focus({ preventScroll: true });
      }
    };
    btn.addEventListener("pointerup", (e) => end(e, false));
    btn.addEventListener("pointercancel", (e) => end(e, true));
    btn.addEventListener("click", () => {
      if (btn.dataset.dragged) return;
      activate(value);
    });
    btn.addEventListener("dragstart", (e) => e.preventDefault());
    return btn;
  }

  function activate(value) {
    if (root.classList.contains("narrow")) setSidebar(false);
    if (value === "DESIGN_TABLE") canvas.requestDesignTable();
    else if (ANNOTATION_TOOLS.some(([t]) => t === value)) canvas.addAnnotation(value);
    else canvas.addComponent(value);
  }

  const paletteList = el("div", { class: "palette" });
  paletteList.append(heading("Inputs & Outputs"));
  PALETTE.forEach(([kind, label], i) => {
    if (i === 3) paletteList.append(heading("Gates"));
    paletteList.append(paletteButton(kind, label));
  });
  paletteList.append(heading("Annotations"));
  for (const [tool, label] of ANNOTATION_TOOLS) paletteList.append(paletteButton(tool, label));
  sidebar.append(paletteList);

  function redrawIcons() {
    const dpr = window.devicePixelRatio || 1;
    for (const cv of icons) {
      const w = Math.round(ICON_W * dpr), h = Math.round(ICON_H * dpr);
      if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
      cv.style.width = `${ICON_W}px`;
      cv.style.height = `${ICON_H}px`;
      const ctx = cv.getContext("2d");
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, w, h);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      try {
        symbols.drawPaletteIcon(ctx, cv.dataset.kind, canvas.symbolStyle, canvas.theme, ICON_W, ICON_H);
      } catch (err) { console.error("palette icon", cv.dataset.kind, err); }
    }
  }

  function setSidebar(open) {
    root.classList.toggle("sidebar-open", open);
    scrim.hidden = !open || !root.classList.contains("narrow");
    sidebarBtn.setAttribute("aria-expanded", String(open));
  }
  scrim.addEventListener("pointerdown", () => setSidebar(false));
  const narrowMq = window.matchMedia(NARROW);
  const applyNarrow = () => {
    root.classList.toggle("narrow", narrowMq.matches);
    setSidebar(false);
  };
  narrowMq.addEventListener("change", applyNarrow);

  root.append(header, el("div", { class: "body" }, sidebar, scrim, wrap), statusBar, fileInput);
  applyNarrow();

  // ---- theme --------------------------------------------------------------------------------
  const forced = options.theme || new URLSearchParams(location.search).get("theme");
  const darkMq = window.matchMedia("(prefers-color-scheme: dark)");
  function applyTheme() {
    const dark = forced === "dark" || (forced !== "light" && darkMq.matches);
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#2e2e32" : "#ebebed");
    canvas.setTheme(dark ? symbols.DARK_THEME : symbols.LIGHT_THEME);
    redrawIcons();
  }
  darkMq.addEventListener("change", applyTheme);
  let iconDpr = window.devicePixelRatio || 1;
  window.addEventListener("resize", () => {   // page zoom / moving to another screen
    if ((window.devicePixelRatio || 1) !== iconDpr) { iconDpr = window.devicePixelRatio || 1; redrawIcons(); }
  });

  // ---- settings / autosave ---------------------------------------------------------------------
  function saveSettings() {
    Object.assign(settings, { style: canvas.symbolStyle, grid_step: canvas.gridStep,
      snap: canvas.snapEnabled, show_grid: canvas.showGrid });
    storage.setItem(SETTINGS_KEY, JSON.stringify(settings));
  }

  let autosaveTimer = null;
  function writeAutosave() {
    autosaveTimer = null;
    if (!autosave) return;
    try {
      storage.setItem(AUTOSAVE_KEY, JSON.stringify({ json: canvas.circuit.toJson(), name: currentName,
        view: { ppu: canvas.ppu, offset: canvas.offset } }));
    } catch (err) { console.warn("autosave failed", err); }
  }
  function scheduleAutosave() {
    if (!autosave || autosaveTimer) return;
    autosaveTimer = setTimeout(writeAutosave, 400);
  }
  window.addEventListener("pagehide", writeAutosave);
  document.addEventListener("visibilitychange", () => { if (document.hidden) writeAutosave(); });

  // ---- status / toast ----------------------------------------------------------------------------
  function plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; }

  function updateStatus() {
    const c = canvas.circuit;
    let text = `${plural(c.components.size, "component")} · ${plural(c.wires.length, "wire")} · ${plural(c.annotations.size, "note")}`;
    status.replaceChildren(text);
    if (c.unstable) status.append(el("span", { class: "warn" }, "⚠ oscillating"));
    const sel = canvas.selection;
    const ann = sel && sel.type === "ann" ? c.annotations.get(sel.id) : null;
    if (ann && ann.synth && ann.synthInfo) {
      const info = ann.synthInfo.split("\n").join("; ");
      status.append(el("span", { class: ann.synthOk ? "info" : "warn" },
        `${ann.synthOk ? "Design" : "⚠ Design table"}: ${info}`));
    }
    if (setDocTitle) document.title = currentName ? `${currentName} — ${APP_TITLE}` : APP_TITLE;
  }

  function showToast(msg, kind = "") {
    toast.textContent = msg;
    toast.className = `toast ${kind}`;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.hidden = true; }, 4000);
  }

  function onSynthBuilt(ann) {
    const info = (ann.synthInfo || "").split("\n").join("; ");
    updateStatus();
    if (!info) return;
    showToast(ann.synthOk ? `Built: ${info}` : `Table not built: ${info}`, ann.synthOk ? "" : "error");
  }

  // ---- files ------------------------------------------------------------------------------------
  function newCircuit() {
    currentName = null;
    canvas.setCircuit(new Circuit());
    writeAutosave();
  }

  function openDialog() {
    fileInput.value = "";
    fileInput.click();
  }

  function loadText(text, name = null) {
    let c;
    try {
      c = Circuit.fromJson(text);
    } catch (err) {
      showToast(`Could not open ${name || "circuit"}: ${err.message || err}`, "error");
      return false;
    }
    currentName = name;
    canvas.setCircuit(c);
    writeAutosave();
    return true;
  }

  fileInput.addEventListener("change", async () => {
    const file = fileInput.files && fileInput.files[0];
    if (!file) return;
    try {
      loadText(await file.text(), file.name);
    } catch (err) {
      showToast(`Could not open ${file.name}: ${err.message || err}`, "error");
    }
  });

  function save() {
    const json = canvas.circuit.toJson();
    const name = currentName || "circuit.json";
    if (options.download) options.download(name, json);
    else {
      const blob = new Blob([json], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = el("a", { href: url, download: name, hidden: true });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
    currentName = name;
    updateStatus();
    writeAutosave();
    return json;
  }

  // drop a .json file anywhere on the canvas to open it
  wrap.addEventListener("dragover", (e) => {
    if (e.dataTransfer && [...e.dataTransfer.types].includes("Files")) e.preventDefault();
  });
  wrap.addEventListener("drop", async (e) => {
    const file = e.dataTransfer && e.dataTransfer.files[0];
    if (!file) return;
    e.preventDefault();
    loadText(await file.text(), file.name);
  });

  // ---- keys -----------------------------------------------------------------------------------
  function isTextInput(node) {
    return node && (node.tagName === "TEXTAREA" || node.isContentEditable ||
      (node.tagName === "INPUT" && !["checkbox", "radio", "button", "file"].includes(node.type)));
  }

  function onKey(e) {
    if (!root.isConnected) return;
    const mod = e.ctrlKey || e.metaKey;
    const key = e.key.toLowerCase();
    if (mod && !e.altKey && ["n", "o", "s"].includes(key)) {
      e.preventDefault();
      headerPop.close();
      canvas.closePopover();
      if (key === "n") newCircuit();
      else if (key === "o") openDialog();
      else save();
      return;
    }
    if (isTextInput(document.activeElement) || canvas.popoverOpen()) return;
    if (e.key === "Escape" && headerPop.isOpen()) { headerPop.close(); return; }
    if (e.key === "Escape" && root.classList.contains("sidebar-open") && root.classList.contains("narrow")) {
      setSidebar(false);
      return;
    }
    if (e.key === "Delete" || e.key === "Backspace") {
      if (canvas.deleteSelection()) e.preventDefault();
    } else if (e.key === "Escape") {
      if (canvas.escape()) e.preventDefault();
    }
  }
  document.addEventListener("keydown", onKey);

  // ---- start ------------------------------------------------------------------------------------
  applyTheme();
  canvas.resize();
  if (savedView && Number.isFinite(savedView.ppu) && Array.isArray(savedView.offset)) {
    canvas.setCircuit(canvas.circuit, { resetView: false });
    canvas.ppu = Math.max(6, Math.min(48, savedView.ppu));
    canvas.offset = savedView.offset.map(Number);
  } else {
    canvas.setCircuit(canvas.circuit);
  }
  updateStatus();

  return {
    root, canvas, storage, newCircuit, loadText, save, showToast, setSidebar, applyTheme,
    get currentName() { return currentName; },
    flushAutosave: writeAutosave,
    destroy() { document.removeEventListener("keydown", onKey); },
  };
}

// Autostart when loaded by index.html (<div id="app" data-autostart>).
const autoRoot = typeof document !== "undefined" ? document.querySelector("#app[data-autostart]") : null;
if (autoRoot) {
  try {
    window.logicsim = createApp(autoRoot);
  } catch (err) {
    console.error(err);
    autoRoot.textContent = `Logic Gate Simulator failed to start: ${err && err.message ? err.message : err}`;
    autoRoot.classList.add("failed");
  }
}
