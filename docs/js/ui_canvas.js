// Circuit canvas: view state, rendering, hit testing and pointer interaction.
// Port of SceneView + CircuitCanvas from logicsim/app.py.  All circuit
// geometry is in grid units; `ppu` (pixels per unit) and `offset` (pixel
// position of the grid origin, CSS pixels) map it to the screen.
import * as symbols from "./symbols.js";
import * as synth from "./synth.js";
import {
  AnnotationKind, Circuit, FRAME_COLORS, Kind, MAX_INPUTS, MIN_INPUTS,
  MULTI_INPUT_KINDS, SOURCE_KINDS,
} from "./model.js";
import {
  boxesOverlap, itemBox, ptEq, routeVia, segDistance, snapValue,
} from "./ui_geometry.js";
import { el, Menu, Popover, row, stepper } from "./ui_widgets.js";

export const DEFAULT_PPU = 16;
export const MIN_PPU = 6, MAX_PPU = 48;
const PIN_HIT_RADIUS = 0.6;       // grid units
const WAYPOINT_HIT_RADIUS = 0.5;  // grid units
const CLICK_SLOP = 4;             // px the pointer may move and still count as a click
const ANIM_FRAME_MS = 33;         // wire pulse animation: at most ~30 redraws a second
const DOUBLE_CLICK_MS = 400;
const LONG_PRESS_MS = 550;
export const GRID_STEPS = [1, 2, 4];
export const DEFAULT_GRID_STEP = 1;
export const MAX_SYNTH_OUTPUTS = 8;
export const DEFAULT_SYNTH_SIZE = [2, 1];
const FONT_SIZE_RANGE = [0.6, 4.0];
const IN_ONE = ["1", "h", "true", "t"];     // design table input cells, as synth.parse_table
const IN_ZERO = ["0", "l", "false", "f"];
export const ANNOTATION_TOOL_NAMES = new Set(["FRAME", "TEXT", "TABLE", "TRUTH_TABLE", "DESIGN_TABLE"]);

const MAX_SYNTH_INPUTS = synth.MAX_SYNTH_INPUTS ?? 8;

/** Membership test that works for Set, Array, or plain-object "sets". */
function has(coll, v) {
  if (!coll) return false;
  if (coll instanceof Set || coll instanceof Map) return coll.has(v);
  if (Array.isArray(coll)) return coll.includes(v);
  if (typeof coll === "object") return Object.prototype.hasOwnProperty.call(coll, v);
  return false;
}

/** CSS colour from an [r, g, b] (0..1) triple, or pass a CSS string through. */
export function css(c, alpha = 1) {
  if (typeof c === "string") return c;
  const [r, g, b] = c.map((v) => Math.round(Math.max(0, Math.min(1, v)) * 255));
  return alpha === 1 ? `rgb(${r},${g},${b})` : `rgba(${r},${g},${b},${alpha})`;
}

function inBox(item, gx, gy) {
  const [w, h] = item.size;
  return item.x <= gx && gx <= item.x + w && item.y <= gy && gy <= item.y + h;
}

const sizeOfKind = (() => {
  const cache = new Map();
  return (kind) => {
    if (!cache.has(kind)) cache.set(kind, new Circuit().add(kind, 0, 0).size.slice());
    return cache.get(kind);
  };
})();

const isKind = (v) => Object.values(Kind).includes(v);

/** Move a Map entry to the end (draw order = insertion order). */
function toFront(map, id) {
  const v = map.get(id);
  if (v === undefined) return;
  map.delete(id);
  map.set(id, v);
}

export class CircuitCanvas {
  constructor(wrap, circuit, { onChanged = null, onSynthBuilt = null } = {}) {
    this.wrap = wrap;
    this.onChanged = onChanged;
    this.onSynthBuilt = onSynthBuilt;

    this.canvas = el("canvas", { class: "circuit", tabindex: "0", "aria-label": "Circuit canvas" });
    this.ctx = this.canvas.getContext("2d");
    this.cellInput = el("input", { type: "text", class: "cell-editor", hidden: true,
      autocomplete: "off", spellcheck: "false", "aria-label": "Table cell" });
    wrap.append(this.canvas, this.cellInput);
    this.popover = new Popover(wrap, { onClosed: () => this.canvas.focus({ preventScroll: true }) });

    // scene state (SceneView.init_scene)
    this.circuit = circuit;
    this.symbolStyle = symbols.STYLES[0];
    this.theme = symbols.LIGHT_THEME;
    this.ppu = DEFAULT_PPU;
    this.offset = [DEFAULT_PPU, DEFAULT_PPU];
    // {type:"comp",id} | {type:"wire",wire} | {type:"ann",id} | {type:"waypoint",wire,index} | null
    this.selection = null;
    this.hoverPin = null;
    this.hoverWire = null;
    this.wireDrag = null;
    this.editingCell = null;     // [annId, row, col]
    this.animTime = 0;
    this.gridStep = DEFAULT_GRID_STEP;
    this.snapEnabled = true;
    this.showGrid = true;
    this.snapBypass = false;

    // interaction state (CircuitCanvas)
    this._lastCycle = null;      // [annId, row, col, oldText]
    this._mode = null;           // null|"pan"|"move"|"wire"|"waypoint"|"ann_move"|"frame_move"|"resize"
    this._press = [0, 0];
    this._moved = false;
    this._panStart = [0, 0];
    this._moveId = null;
    this._moveStart = [0, 0];
    this._dragAnn = null;
    this._frameContents = null;
    this._dragWp = null;
    this._buttonDown = null;
    this._pointer = null;
    this._lastPress = null;
    this._cellEdit = null;
    this._pointers = new Map();
    this._activePointer = null;
    this._pinch = null;
    this._longPress = null;
    this._suppressCtx = -Infinity;   // time of a touch long-press menu (ignore the native one)
    this._touch = false;

    this._animStart = performance.now();
    this._animRunning = false;
    this._animLast = 0;
    this._drawQueued = false;
    this.cssW = 800;
    this.cssH = 600;
    this.dpr = 1;

    this._bindEvents();
  }

  // ---- coordinates --------------------------------------------------------
  toGrid(px, py) { return [(px - this.offset[0]) / this.ppu, (py - this.offset[1]) / this.ppu]; }
  toScreen(gx, gy) { return [gx * this.ppu + this.offset[0], gy * this.ppu + this.offset[1]]; }

  // ---- snapping -----------------------------------------------------------
  snapStep() { return !this.snapEnabled || this.snapBypass ? 1 : this.gridStep; }
  snap(v) { return snapValue(v, this.snapStep()); }

  snapPoint(gx, gy, wire = null) {
    let x = this.snap(gx), y = this.snap(gy);
    if (wire && this.snapStep() > 1) {
      const src = this.circuit.components.get(wire.src);
      const dst = this.circuit.components.get(wire.dst);
      const pins = [];
      if (src) pins.push(src.absOutputPin(wire.srcPin));
      if (dst) pins.push(dst.absInputPin(wire.dstPin));
      for (const [px, py] of pins) {
        if (Math.abs(gy - py) < Math.abs(gy - y)) y = py;
        if (Math.abs(gx - px) < Math.abs(gx - x)) x = px;
      }
    }
    return [x, y];
  }

  // ---- selection helpers ----------------------------------------------------
  isSelected(type, idOrWire) {
    const s = this.selection;
    if (!s || s.type !== type) return false;
    return type === "wire" ? s.wire === idOrWire : s.id === idOrWire;
  }

  selectedWire() {
    const s = this.selection;
    return s && (s.type === "wire" || s.type === "waypoint") ? s.wire : null;
  }

  activeWires() { return [this.selectedWire(), this.hoverWire].filter(Boolean); }

  // ---- hit testing ------------------------------------------------------------
  hitScale() { return this._touch ? 1.7 : 1; }

  componentAt(gx, gy) {
    const comps = [...this.circuit.components.values()];
    for (let i = comps.length - 1; i >= 0; i--) if (inBox(comps[i], gx, gy)) return comps[i];
    return null;
  }

  /** Nearest pin within the hit radius: {comp, index, pos:[x,y]} or null. */
  pinAt(gx, gy, direction, exclude = null) {
    let best = null, bestD = PIN_HIT_RADIUS * this.hitScale();
    for (const comp of this.circuit.components.values()) {
      if (comp.id === exclude) continue;
      const n = direction === "out" ? comp.outputCount : comp.inputCount;
      for (let i = 0; i < n; i++) {
        const p = direction === "out" ? comp.absOutputPin(i) : comp.absInputPin(i);
        const d = Math.hypot(gx - p[0], gy - p[1]);
        if (d <= bestD) { best = { comp, index: i, pos: p }; bestD = d; }
      }
    }
    return best;
  }

  wireRoute(wire) {
    const comps = this.circuit.components;
    const src = comps.get(wire.src), dst = comps.get(wire.dst);
    const sPt = src.absOutputPin(wire.srcPin), dPt = dst.absInputPin(wire.dstPin);
    const wps = wire.waypoints || [];
    const startX = wps.length ? wps[wps.length - 1][0] : sPt[0];
    let obstacles = [];
    if (dPt[0] <= startX) {
      obstacles = [...comps.values()].filter((c) => c.id !== src.id && c.id !== dst.id).map(itemBox);
    }
    return routeVia(sPt, dPt, wps, itemBox(src), itemBox(dst), obstacles);
  }

  wirePoints(wire) { return this.wireRoute(wire).points; }

  liveWires() {
    const comps = this.circuit.components;
    return this.circuit.wires.filter((w) => comps.has(w.src) && comps.has(w.dst));
  }

  /** {wire, leg} of the wire segment nearest to the point, or null. */
  wireHit(gx, gy) {
    const tol = Math.max(0.35, 5.0 / this.ppu) * this.hitScale();
    let best = null, bestD = tol;
    for (const wire of this.liveWires()) {
      const { points, legs } = this.wireRoute(wire);
      for (let i = 0; i + 1 < points.length; i++) {
        const [ax, ay] = points[i], [bx, by] = points[i + 1];
        const d = segDistance(gx, gy, ax, ay, bx, by);
        if (d <= bestD) { best = { wire, leg: legs[i] }; bestD = d; }
      }
    }
    return best;
  }

  wireAt(gx, gy) { const h = this.wireHit(gx, gy); return h ? h.wire : null; }

  wireInto(compId, pin) {
    return this.circuit.wires.find((w) => w.dst === compId && w.dstPin === pin) || null;
  }

  /** {wire, index} of the nearest waypoint within the hit radius. */
  waypointAt(gx, gy, wires = null) {
    let best = null, bestD = WAYPOINT_HIT_RADIUS * this.hitScale();
    for (const wire of wires || this.circuit.wires) {
      if (!this.circuit.wires.includes(wire)) continue;
      (wire.waypoints || []).forEach(([px, py], i) => {
        const d = Math.hypot(gx - px, gy - py);
        if (d <= bestD) { best = { wire, index: i }; bestD = d; }
      });
    }
    return best;
  }

  /** Topmost text box or table: {ann, part: "resize"|"body"} or null. */
  noteAt(gx, gy) {
    const anns = [...this.circuit.annotations.values()];
    for (let i = anns.length - 1; i >= 0; i--) {
      const ann = anns[i];
      if (ann.kind === AnnotationKind.FRAME || !inBox(ann, gx, gy)) continue;
      if (ann.kind === AnnotationKind.TEXT && this._onGrip(ann, gx, gy)) return { ann, part: "resize" };
      return { ann, part: "body" };
    }
    return null;
  }

  /** Topmost comment frame: {ann, part: "title"|"resize"|"body"} or null. */
  frameAt(gx, gy) {
    const anns = [...this.circuit.annotations.values()];
    for (let i = anns.length - 1; i >= 0; i--) {
      const ann = anns[i];
      if (ann.kind !== AnnotationKind.FRAME || !inBox(ann, gx, gy)) continue;
      if (this._onGrip(ann, gx, gy)) return { ann, part: "resize" };
      if (gy <= ann.y + symbols.FRAME_TITLE_H) return { ann, part: "title" };
      return { ann, part: "body" };
    }
    return null;
  }

  /** {ann, row, col} if the point is on an output value cell of a design table. */
  synthOutputCell(gx, gy) {
    const note = this.noteAt(gx, gy);
    if (!note || !note.ann.synth) return null;
    const ann = note.ann;
    const cell = ann.cellAt(gx, gy);
    if (!cell || cell[0] < 1 || cell[1] < ann.splitCol) return null;
    return { ann, row: cell[0], col: cell[1] };
  }

  /** Row of a design table matching the current state of its switches, or -1. */
  synthActiveRow(ann) {
    const comps = this.circuit.components;
    const switches = (ann.generated || []).map((i) => comps.get(i))
      .filter((c) => c && c.kind === Kind.SWITCH);
    const n = ann.splitCol;
    if (!ann.synth || n < 1 || switches.length !== n) return -1;
    const state = switches.map((sw) => !!sw.state);
    for (let r = 1; r < ann.rows; r++) {
      const cells = [];
      for (let i = 0; i < n; i++) cells.push(String(ann.cells[r][i] ?? "").trim().toLowerCase());
      if (cells.every((c) => c === "")) continue;
      if (cells.every((c, i) => has(synth.DONT_CARE, c) || (state[i] ? IN_ONE : IN_ZERO).includes(c))) return r;
    }
    return -1;
  }

  _onGrip(ann, gx, gy) {
    const [w, h] = ann.size;
    const s = symbols.RESIZE_HANDLE * (this._touch ? 1.5 : 1);
    return ann.x + w - s - 0.15 <= gx && gx <= ann.x + w + 0.15 &&
      ann.y + h - s - 0.15 <= gy && gy <= ann.y + h + 0.15;
  }

  /** Free grid spot near the view centre; `kind` is a Kind or a [w, h] size. */
  findFreeSpot(kind, viewW, viewH, excludeAnn = null) {
    const isAnn = Array.isArray(kind);
    const [w, h] = isAnn ? kind : sizeOfKind(kind);
    const [gx0, gy0] = this.toGrid(0, 0);
    const [gx1, gy1] = this.toGrid(viewW, viewH);
    const cx = (gx0 + gx1) / 2 - w / 2, cy = (gy0 + gy1) / 2 - h / 2;
    const boxes = [...this.circuit.components.values()].map(itemBox);
    for (const a of this.circuit.annotations.values()) {
      if (a.id !== excludeAnn && (isAnn || a.kind !== AnnotationKind.FRAME)) boxes.push(itemBox(a));
    }
    const step = this.snapStep();
    const xLo = snapValue(Math.ceil(gx0) + step, step), yLo = snapValue(Math.ceil(gy0) + step, step);
    const xHi = Math.max(xLo + 1, Math.floor(gx1) - w), yHi = Math.max(yLo + 1, Math.floor(gy1) - h);
    const cands = [];
    for (let x = xLo; x < xHi; x += step) for (let y = yLo; y < yHi; y += step) cands.push([x, y]);
    cands.sort((a, b) => ((a[0] - cx) ** 2 + (a[1] - cy) ** 2) - ((b[0] - cx) ** 2 + (b[1] - cy) ** 2));
    for (const [x, y] of cands) {
      if (!boxes.some((b) => boxesOverlap([x, y, w, h], b, 2, 1))) return [x, y];
    }
    return [this.snap(cx), this.snap(cy)];
  }

  // ---- rendering ------------------------------------------------------------
  drawScene(ctx, width, height) {
    const theme = this.theme;
    const circuit = this.circuit;
    ctx.save();
    ctx.fillStyle = css(theme.background);
    ctx.fillRect(0, 0, width, height);
    if (this.showGrid) this._drawGrid(ctx, width, height);

    ctx.translate(this.offset[0], this.offset[1]);
    ctx.scale(this.ppu, this.ppu);
    const anns = [...circuit.annotations.values()];

    for (const ann of anns) {
      if (ann.kind !== AnnotationKind.FRAME) continue;
      ctx.save();
      ctx.translate(ann.x, ann.y);
      symbols.drawFrame(ctx, ann, theme, this.isSelected("ann", ann.id));
      ctx.restore();
    }

    const wires = this.liveWires();
    const selWire = this.selectedWire();
    for (const wire of wires) {
      symbols.drawWire(ctx, this.wirePoints(wire), !!circuit.wireValue(wire), theme,
        wire === selWire, this.animTime);
    }
    const active = this.activeWires();
    for (const wire of wires) {
      const powered = !!circuit.wireValue(wire);
      const isActive = active.includes(wire);
      for (const [px, py] of wire.waypoints || []) {
        symbols.drawWaypoint(ctx, px, py, theme, powered, isActive);
      }
    }

    for (const comp of circuit.components.values()) {
      ctx.save();
      ctx.translate(comp.x, comp.y);
      symbols.drawComponent(ctx, comp, this.symbolStyle, theme, circuit.inputValues(comp),
        this.isSelected("comp", comp.id), comp.kind === Kind.BUTTON && !!comp.state);
      ctx.restore();
    }
    for (const comp of circuit.components.values()) {
      const text = circuit.displayLabel(comp);
      if (!text) continue;
      ctx.save();
      ctx.translate(comp.x, comp.y);
      symbols.drawLabel(ctx, comp, text, theme);
      ctx.restore();
    }

    const editing = this.editingCell;
    for (const ann of anns) {
      if (ann.kind === AnnotationKind.FRAME) continue;
      ctx.save();
      ctx.translate(ann.x, ann.y);
      const selected = this.isSelected("ann", ann.id);
      if (ann.kind === AnnotationKind.TEXT) {
        symbols.drawTextbox(ctx, ann, theme, selected);
      } else {
        const cell = editing && editing[0] === ann.id ? [editing[1], editing[2]] : null;
        const activeRow = ann.synth ? this.synthActiveRow(ann) : null;
        symbols.drawTable(ctx, ann, theme, selected, cell, activeRow);
      }
      ctx.restore();
    }

    const drag = this.wireDrag;
    if (drag) {
      const src = circuit.components.get(drag.src);
      if (src) {
        const start = src.absOutputPin(drag.pin);
        const via = drag.detached ? drag.detached.waypoints || [] : [];
        let pts, end = null;
        if (drag.target) {
          end = drag.target.pos;
          pts = routeVia(start, end, via, itemBox(src), itemBox(drag.target.comp)).points;
        } else {
          pts = routeVia(start, drag.pos, via, itemBox(src), null).points;
        }
        symbols.drawWire(ctx, pts, !!src.outputs[drag.pin], theme, true, null);
        for (const [px, py] of via) symbols.drawWaypoint(ctx, px, py, theme, false, true);
        symbols.drawPinHighlight(ctx, start[0], start[1], theme);
        if (end) symbols.drawPinHighlight(ctx, end[0], end[1], theme);
      }
    } else if (this.hoverPin) {
      symbols.drawPinHighlight(ctx, this.hoverPin[0], this.hoverPin[1], theme);
    }
    ctx.restore();
  }

  _drawGrid(ctx, width, height) {
    const theme = this.theme;
    let minor = Math.max(1, this.gridStep);
    while (this.ppu * minor < 7) minor *= 2;
    let major = 4 * Math.max(1, this.gridStep);
    while (this.ppu * major < 28) major *= 2;
    if (major % minor) major = minor * 4;
    const bg = theme.background, gc = theme.grid;
    const minorRgb = bg.map((b, i) => b + (gc[i] - b) * 0.5);
    const majorRgb = bg.map((b, i) => Math.min(1, Math.max(0, b + (gc[i] - b) * 1.0)));
    const [gx0, gy0] = this.toGrid(0, 0);
    const [gx1, gy1] = this.toGrid(width, height);
    // 1 device pixel wide, aligned to device pixels
    const d = this.dpr || 1;
    const lw = 1 / d;
    const align = (p) => (Math.round(p * d) + 0.5) / d;
    ctx.save();
    ctx.lineWidth = lw;
    for (const [step, rgb, onlyMajor] of [[minor, minorRgb, false], [major, majorRgb, true]]) {
      ctx.strokeStyle = css(rgb);
      ctx.beginPath();
      for (let gx = Math.floor(gx0 / step) * step; gx <= gx1; gx += step) {
        if (onlyMajor || ((gx % major) + major) % major) {
          const px = align(gx * this.ppu + this.offset[0]);
          ctx.moveTo(px, 0);
          ctx.lineTo(px, height);
        }
      }
      for (let gy = Math.floor(gy0 / step) * step; gy <= gy1; gy += step) {
        if (onlyMajor || ((gy % major) + major) % major) {
          const py = align(gy * this.ppu + this.offset[1]);
          ctx.moveTo(0, py);
          ctx.lineTo(width, py);
        }
      }
      ctx.stroke();
    }
    ctx.restore();
  }

  // ---- canvas plumbing --------------------------------------------------------
  resize() {
    const r = this.wrap.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(r.width)), h = Math.max(1, Math.round(r.height));
    if (w !== this.cssW || h !== this.cssH || dpr !== this.dpr || this.canvas.width === 300) {
      this.cssW = w; this.cssH = h; this.dpr = dpr;
      this.canvas.width = Math.round(w * dpr);
      this.canvas.height = Math.round(h * dpr);
      this.canvas.style.width = `${w}px`;
      this.canvas.style.height = `${h}px`;
    }
    this._repositionOverlays();
    this.draw();
  }

  queueDraw() {
    if (this._drawQueued) return;
    this._drawQueued = true;
    requestAnimationFrame(() => { this._drawQueued = false; this.draw(); });
  }

  draw() {
    this.animTime = (performance.now() - this._animStart) / 1000;
    const ctx = this.ctx;
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.lineCap = "butt";
    ctx.lineJoin = "miter";
    this.drawScene(ctx, this.cssW, this.cssH);
  }

  changed(resimulate = false) {
    if (resimulate && this.circuit.simulate) this.circuit.simulate();
    this.queueDraw();
    this.updateAnimation();
    if (this.onChanged) this.onChanged();
  }

  // ---- wire pulse animation ----------------------------------------------------
  anyWirePowered() {
    return this.liveWires().some((w) => this.circuit.wireValue(w));
  }

  updateAnimation() {
    if (this._animRunning || !this.anyWirePowered()) return;
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    this._animRunning = true;
    const tick = (now) => {
      if (!this.anyWirePowered() || !this.canvas.isConnected) {
        this._animRunning = false;
        this.queueDraw();
        return;
      }
      if (now - this._animLast >= ANIM_FRAME_MS && !document.hidden) {
        this._animLast = now;
        this.draw();
      }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  // ---- public API used by the app --------------------------------------------
  setCircuit(circuit, { resetView = true } = {}) {
    this.closePopover();
    this.circuit = circuit;
    this.selection = null;
    this.wireDrag = null;
    this.hoverPin = null;
    this.hoverWire = null;
    this.editingCell = null;
    this._mode = null;
    this._buttonDown = null;
    if (circuit.refreshTruthTables) circuit.refreshTruthTables();
    if (resetView) this.resetView();
    this.changed();
  }

  resetView() {
    this.ppu = DEFAULT_PPU;
    const boxes = [...this.circuit.components.values()].map(itemBox)
      .concat([...this.circuit.annotations.values()].map(itemBox));
    if (boxes.length) {
      const minX = Math.min(...boxes.map((b) => b[0]));
      const minY = Math.min(...boxes.map((b) => b[1]));
      this.offset = [(1 - minX) * this.ppu, (1 - minY) * this.ppu];
    } else {
      this.offset = [DEFAULT_PPU, DEFAULT_PPU];
    }
  }

  setSymbolStyle(style) { this.symbolStyle = style; this.queueDraw(); }
  setTheme(theme) { this.theme = theme; this.queueDraw(); }

  setGrid({ step, snap, show } = {}) {
    if (step !== undefined && GRID_STEPS.includes(step)) this.gridStep = step;
    if (snap !== undefined) this.snapEnabled = !!snap;
    if (show !== undefined) this.showGrid = !!show;
    this.queueDraw();
  }

  viewSize() {
    const w = this.cssW, h = this.cssH;
    return w <= 1 || h <= 1 ? [800, 600] : [w, h];
  }

  addComponent(kind, at = null) {
    if (!at) at = this.findFreeSpot(kind, ...this.viewSize());
    const comp = this.circuit.add(kind, at[0], at[1]);
    this.circuit.refreshTruthTables();
    this.selection = { type: "comp", id: comp.id };
    this.changed();
    return comp;
  }

  /** Palette annotation ("FRAME", "TEXT", "TABLE", "TRUTH_TABLE", "DESIGN_TABLE"). */
  addAnnotation(tool, center = null) {
    const c = this.circuit;
    let ann;
    if (tool === "FRAME") ann = c.addFrame(0, 0);
    else if (tool === "TEXT") ann = c.addText(0, 0);
    else if (tool === "TABLE") ann = c.addTable(0, 0, 3, 3);
    else if (tool === "TRUTH_TABLE") ann = c.addTruthTable(0, 0);
    else if (tool === "DESIGN_TABLE") return this.placeDesignTable(...DEFAULT_SYNTH_SIZE, center);
    else throw new Error(`unknown tool ${tool}`);
    const [w, h] = ann.size;
    if (!center) [ann.x, ann.y] = this.findFreeSpot([w, h], ...this.viewSize(), ann.id);
    else { ann.x = this.snap(center[0] - w / 2); ann.y = this.snap(center[1] - h / 2); }
    this.selection = { type: "ann", id: ann.id };
    this.changed();
    return ann;
  }

  // ---- design tables (truth table -> circuit) ---------------------------------
  placeDesignTable(nInputs, nOutputs, center = null) {
    const scratch = new Circuit();
    const probe = scratch.addSynthTable(0, 0, nInputs, nOutputs);
    const boxes = [...scratch.components.values()].map(itemBox)
      .concat([...scratch.annotations.values()].map(itemBox));
    const x0 = Math.min(...boxes.map((b) => b[0]));
    const y0 = Math.min(...boxes.map((b) => b[1]));
    let w = Math.max(...boxes.map((b) => b[0] + b[2])) - x0;
    let h = Math.max(...boxes.map((b) => b[1] + b[3])) - y0;
    w += 4 + Math.min(2 ** probe.splitCol, 16);
    h += 3;
    let x, y;
    if (!center) [x, y] = this.findFreeSpot([w, h], ...this.viewSize());
    else { x = this.snap(center[0] - w / 2); y = this.snap(center[1] - h / 2); }
    const ann = this.circuit.addSynthTable(x - x0, y - y0, nInputs, nOutputs);
    this.selection = { type: "ann", id: ann.id };
    this.changed();
    if (this.onSynthBuilt) this.onSynthBuilt(ann);
    return ann;
  }

  rebuildSynth(ann) {
    if (!ann.synth || !this.circuit.annotations.has(ann.id)) return false;
    const ok = this.circuit.buildFromTable(ann);
    this.changed();
    if (this.onSynthBuilt) this.onSynthBuilt(ann);
    return ok;
  }

  /** Click on a design table output cell: 0 → 1 → x → 0, then rebuild. */
  cycleOutputCell(ann, row, col) {
    const old = ann.cells[row][col];
    const cur = String(old).trim().toLowerCase();
    let next;
    if (has(synth.ONE, cur)) next = "x";
    else if (has(synth.DONT_CARE, cur)) next = "0";
    else next = "1";
    ann.setCell(row, col, next);
    this._lastCycle = [ann.id, row, col, old];
    this.rebuildSynth(ann);
    return next;
  }

  /** Popover asking for the number of inputs/outputs of a new design table. */
  requestDesignTable(center = null) {
    this.closePopover();
    const spins = [];
    const create = () => {
      const [nIn, nOut] = spins.map((s) => s.get());
      this.closePopover();
      this.placeDesignTable(nIn, nOut, center);
    };
    const grid = el("div", { class: "pop-grid" });
    for (const [label, hi, value] of [["Inputs", MAX_SYNTH_INPUTS, DEFAULT_SYNTH_SIZE[0]],
      ["Outputs", MAX_SYNTH_OUTPUTS, DEFAULT_SYNTH_SIZE[1]]]) {
      const s = stepper({ min: 1, max: hi, value, label, onEnter: create });
      spins.push(s);
      grid.append(row(label, s.node));
    }
    const box = el("div", { class: "pop-form" },
      el("div", { class: "pop-title" }, "New design table"),
      el("div", { class: "pop-hint" }, "Fill in the outputs and the circuit is built next to the table."),
      grid,
      el("button", { type: "button", class: "btn suggested", onclick: create }, "Create"));
    this._designRequest = { spins, create };   // for tests
    let px, py;
    if (center) [px, py] = this.toScreen(...center);
    else { const [vw, vh] = this.viewSize(); px = vw / 2; py = vh / 3; }
    this._showPopover(box, { x: px, y: py, w: 1, h: 1 }, spins[0].input);
  }

  resizeDesignTable(ann, nInputs, nOutputs) {
    this.circuit.resizeSynthTable(ann, nInputs, nOutputs);
    this.changed();
    if (this.onSynthBuilt) this.onSynthBuilt(ann);
  }

  detachDesignTable(ann) {
    this.circuit.detachSynth(ann);
    this.changed();
  }

  deleteDesignTable(ann, keepCircuit) {
    if (this.editingCell && this.editingCell[0] === ann.id) this.closePopover();
    if (keepCircuit) this.circuit.detachSynth(ann);
    else this.circuit.removeGenerated(ann);
    this.circuit.removeAnnotation(ann.id);
    if (this.circuit.topologyChanged) this.circuit.topologyChanged();
    this.selection = null;
    this.changed();
  }

  deleteSelection() {
    const sel = this.selection;
    if (!sel) return false;
    if (sel.type === "comp") {
      this.circuit.remove(sel.id);
      this.selection = null;
    } else if (sel.type === "wire") {
      this.circuit.disconnect(sel.wire);
      this.selection = null;
    } else if (sel.type === "ann") {
      if (this.editingCell && this.editingCell[0] === sel.id) this.closePopover();
      this.circuit.removeAnnotation(sel.id);
      this.selection = null;
    } else if (sel.type === "waypoint") {
      const { wire, index } = sel;
      if (this.circuit.wires.includes(wire) && index >= 0 && index < wire.waypoints.length) {
        this._wp("removeWaypoint", wire, index);
        this.selection = { type: "wire", wire };
      } else this.selection = null;
    }
    this.hoverPin = null;
    this.changed();
    return true;
  }

  cancelWireDrag() {
    if (!this.wireDrag) return false;
    const d = this.wireDrag.detached;
    if (d) this.circuit.connect(d.src, d.srcPin, d.dst, d.dstPin, d.waypoints);
    this.wireDrag = null;
    this._mode = null;
    this.changed();
    return true;
  }

  escape() {
    if (this.cancelWireDrag()) return true;
    if (this.selection) {
      this.selection = null;
      this.changed();
      return true;
    }
    return false;
  }

  // ---- waypoints -------------------------------------------------------------
  /** Waypoint helpers are static in model.py; call whichever the port provides. */
  _wp(name, ...args) {
    if (typeof Circuit[name] === "function") return Circuit[name](...args);
    if (typeof this.circuit[name] === "function") return this.circuit[name](...args);
    const [wire, index, point] = args;
    if (name === "insertWaypoint") wire.waypoints.splice(index, 0, [point[0], point[1]]);
    else if (name === "moveWaypoint") wire.waypoints[index] = [point[0], point[1]];
    else if (name === "removeWaypoint") wire.waypoints.splice(index, 1);
    return undefined;
  }

  insertWaypointAt(wire, leg, gx, gy) {
    const p = this.snapPoint(gx, gy, wire);
    if (wire.waypoints.some((q) => ptEq(q, p))) return null;
    leg = Math.max(0, Math.min(leg, wire.waypoints.length));
    this._wp("insertWaypoint", wire, leg, p);
    this.selection = { type: "waypoint", wire, index: leg };
    this.changed();
    return leg;
  }

  removeWaypoint(wire, index) {
    if (index >= 0 && index < wire.waypoints.length) this._wp("removeWaypoint", wire, index);
    this.selection = { type: "wire", wire };
    this.changed();
  }

  clearWaypoints(wire) {
    wire.waypoints.length = 0;
    this.selection = { type: "wire", wire };
    this.changed();
  }

  // ---- double click ------------------------------------------------------------
  _isDoubleClick(t, x, y) {
    const last = this._lastPress;
    this._lastPress = [t, x, y];
    if (!last) return false;
    const maxD = this._touch ? 16 : 6;
    if (t - last[0] >= 0 && t - last[0] <= DOUBLE_CLICK_MS && Math.hypot(x - last[1], y - last[2]) <= maxD) {
      this._lastPress = null;
      return true;
    }
    return false;
  }

  handleDoubleClick(gx, gy) {
    const hit = this.waypointAt(gx, gy, this.activeWires()) || this.waypointAt(gx, gy);
    if (hit) { this.removeWaypoint(hit.wire, hit.index); return true; }
    const note = this.noteAt(gx, gy);
    if (note) {
      const ann = note.ann;
      this.selection = { type: "ann", id: ann.id };
      if (ann.kind === AnnotationKind.TABLE) {
        const cell = ann.cellAt(gx, gy);
        const last = this._lastCycle;
        if (ann.synth && cell && last && last[0] === ann.id && last[1] === cell[0] && last[2] === cell[1]) {
          ann.setCell(cell[0], cell[1], last[3]);   // the first click cycled the cell: undo it
          this.rebuildSynth(ann);
        }
        if (cell) this.openCellEditor(ann, cell[0], cell[1]);
      } else {
        this.openTextEditor(ann);
      }
      this.changed();
      return true;
    }
    if (this.pinAt(gx, gy, "out") || this.pinAt(gx, gy, "in")) return false;
    const comp = this.componentAt(gx, gy);
    if (comp) {
      if (has(SOURCE_KINDS, comp.kind)) return false;
      this.openLabelEditor(comp);
      return true;
    }
    const whit = this.wireHit(gx, gy);
    if (whit) { this.insertWaypointAt(whit.wire, whit.leg, gx, gy); return true; }
    const frame = this.frameAt(gx, gy);
    if (frame && frame.part === "title") {
      this.selection = { type: "ann", id: frame.ann.id };
      this.changed();
      this.openFrameEditor(frame.ann);
      return true;
    }
    return false;
  }

  // ---- dragging -------------------------------------------------------------------
  _startWireDrag(compId, pin, gx, gy, detached = null) {
    this.wireDrag = { src: compId, pin, pos: [gx, gy], target: null, detached };
    this.hoverPin = null;
    this._mode = "wire";
  }

  _startAnnDrag(ann, mode) {
    this.selection = { type: "ann", id: ann.id };
    this._mode = mode;
    this._dragAnn = ann.id;
    this._moveStart = mode === "resize" ? ann.size.slice() : [ann.x, ann.y];
    if (mode === "frame_move") this._frameContents = this.circuit.itemsInFrame(ann);
    if (ann.kind !== AnnotationKind.FRAME) toFront(this.circuit.annotations, ann.id);
    this.changed();
  }

  _setCursor(name) { this.canvas.style.cursor = name || ""; }

  /** Primary press at pixel (x, y): decide what the drag does. */
  pressAt(x, y, time = null) {
    this._press = [x, y];
    this._moved = false;
    this._mode = null;
    const [gx, gy] = this.toGrid(x, y);
    if (time !== null && this._isDoubleClick(time, x, y)) {
      const handled = this.handleDoubleClick(gx, gy);
      this._lastCycle = null;
      if (handled) return;
    }
    this._lastCycle = null;

    let hit = this.waypointAt(gx, gy, this.activeWires());
    if (hit) { this._startWaypointDrag(hit.wire, hit.index); return; }

    const outPin = this.pinAt(gx, gy, "out");
    if (outPin) {
      this._startWireDrag(outPin.comp.id, outPin.index, gx, gy);
      this.queueDraw();
      return;
    }

    const inPin = this.pinAt(gx, gy, "in");
    if (inPin) {
      const existing = this.wireInto(inPin.comp.id, inPin.index);
      if (existing) {
        this.circuit.disconnect(existing);
        if (this.selectedWire() === existing) this.selection = null;
        this._startWireDrag(existing.src, existing.srcPin, gx, gy, existing);
        this.changed();
        return;
      }
    }

    const note = this.noteAt(gx, gy);
    if (note) {
      this._startAnnDrag(note.ann, note.part === "resize" ? "resize" : "ann_move");
      return;
    }

    const comp = this.componentAt(gx, gy);
    if (comp) {
      this.selection = { type: "comp", id: comp.id };
      toFront(this.circuit.components, comp.id);
      this._mode = "move";
      this._moveId = comp.id;
      this._moveStart = [comp.x, comp.y];
      if (comp.kind === Kind.BUTTON) {
        this._buttonDown = comp.id;
        this.circuit.setSource(comp.id, true);
      }
      this.changed();
      return;
    }

    hit = this.waypointAt(gx, gy);
    if (hit) { this._startWaypointDrag(hit.wire, hit.index); return; }

    const wire = this.wireAt(gx, gy);
    if (wire) {
      this.selection = { type: "wire", wire };
      this.changed();
      return;
    }

    const frame = this.frameAt(gx, gy);
    if (frame && frame.part !== "body") {
      this._startAnnDrag(frame.ann, frame.part === "resize" ? "resize" : "frame_move");
      return;
    }

    if (this.selection) {
      this.selection = null;
      this.changed();
    }
    this._mode = "pan";
    this._panStart = this.offset.slice();
    this._setCursor("grabbing");
  }

  _startWaypointDrag(wire, index) {
    this.selection = { type: "waypoint", wire, index };
    this._dragWp = [wire, index];
    this._mode = "waypoint";
    this.changed();
  }

  _releaseButton() {
    if (this._buttonDown !== null) {
      if (this.circuit.components.has(this._buttonDown)) this.circuit.setSource(this._buttonDown, false);
      this._buttonDown = null;
      this.changed();
    }
  }

  /** Pointer moved by (dx, dy) px since the press; `alt` bypasses grid snapping. */
  dragTo(dx, dy, alt = false) {
    this.snapBypass = alt;
    if (!this._moved && Math.hypot(dx, dy) > CLICK_SLOP * (this._touch ? 2 : 1)) {
      this._moved = true;
      if (this._mode === "move") this._releaseButton();
    }
    const x = this._press[0] + dx, y = this._press[1] + dy;
    this._pointer = [x, y];
    const mode = this._mode;
    if (mode === "pan") {
      this.offset = [this._panStart[0] + dx, this._panStart[1] + dy];
      this._repositionOverlays();
      this.queueDraw();
    } else if (mode === "move" && this._moved) {
      const comp = this.circuit.components.get(this._moveId);
      if (!comp) return;
      const nx = this.snap(this._moveStart[0] + dx / this.ppu);
      const ny = this.snap(this._moveStart[1] + dy / this.ppu);
      if (nx !== comp.x || ny !== comp.y) { comp.x = nx; comp.y = ny; this.queueDraw(); }
    } else if (mode === "wire" && this.wireDrag) {
      const [gx, gy] = this.toGrid(x, y);
      this.wireDrag.pos = [gx, gy];
      this.wireDrag.target = this.pinAt(gx, gy, "in", this.wireDrag.src);
      this.queueDraw();
    } else if (mode === "waypoint" && this._moved && this._dragWp) {
      const [wire, index] = this._dragWp;
      if (!this.circuit.wires.includes(wire) || index >= wire.waypoints.length) return;
      const [gx, gy] = this.toGrid(x, y);
      const p = this.snapPoint(gx, gy, wire);
      if (!ptEq(p, wire.waypoints[index])) { this._wp("moveWaypoint", wire, index, p); this.queueDraw(); }
    } else if ((mode === "ann_move" || mode === "frame_move" || mode === "resize") && this._moved) {
      const ann = this.circuit.annotations.get(this._dragAnn);
      if (!ann) return;
      let nx = this.snap(this._moveStart[0] + dx / this.ppu);
      let ny = this.snap(this._moveStart[1] + dy / this.ppu);
      if (mode === "resize") {
        const step = this.snapStep();
        nx = Math.max(step, nx); ny = Math.max(step, ny);
        const [w, h] = ann.size;
        if (nx !== w || ny !== h) { ann.resize(nx, ny); this.queueDraw(); }
      } else if (mode === "frame_move") {
        const ddx = nx - ann.x, ddy = ny - ann.y;
        if (ddx || ddy) { this.circuit.moveFrame(ann, ddx, ddy, this._frameContents); this.queueDraw(); }
      } else if (nx !== ann.x || ny !== ann.y) {
        ann.x = nx; ann.y = ny;
        this.queueDraw();
      }
      if (this.editingCell && this.editingCell[0] === ann.id) this._repositionOverlays();
    }
  }

  /** Primary/middle button released: finish whatever the drag did. */
  release() {
    const mode = this._mode;
    this._mode = null;
    this.snapBypass = false;
    this._setCursor(null);
    if (mode === "move" && !this._moved) {
      const comp = this.circuit.components.get(this._moveId);
      if (comp && comp.kind === Kind.SWITCH) this.circuit.toggle(comp.id);
    }
    if (mode === "move" && this._moved) this.circuit.refreshTruthTables();
    if (mode === "ann_move" && !this._moved) {
      const hit = this.synthOutputCell(...this.toGrid(...this._press));
      if (hit && hit.ann.id === this._dragAnn) this.cycleOutputCell(hit.ann, hit.row, hit.col);
    }
    this._releaseButton();
    this._frameContents = null;
    this._dragWp = null;
    if (mode === "wire" && this.wireDrag) {
      const drag = this.wireDrag;
      this.wireDrag = null;
      const { target, detached } = drag;
      const via = detached ? detached.waypoints : null;
      if (target) {
        const wire = this.circuit.connect(drag.src, drag.pin, target.comp.id, target.index, via);
        if (wire) this.selection = null;
      } else if (!this._moved && detached) {
        const d = detached;
        this.circuit.connect(d.src, d.srcPin, d.dst, d.dstPin, via);
      }
    }
    this.changed();
  }

  dragCancel() {
    this._releaseButton();
    if (this._mode === "wire") this.cancelWireDrag();
    this._mode = null;
    this._frameContents = null;
    this._dragWp = null;
    this._setCursor(null);
    this.queueDraw();
  }

  // ---- pointer hover ------------------------------------------------------------
  hover(x, y) {
    this._pointer = [x, y];
    if (this._mode !== null) return;
    const [gx, gy] = this.toGrid(x, y);
    const wp = this.waypointAt(gx, gy, this.activeWires()) || this.waypointAt(gx, gy);
    const hoverWire = wp ? wp.wire : this.wireAt(gx, gy);
    const hit = this.pinAt(gx, gy, "out");
    const newHover = hit ? hit.pos : null;
    const same = (a, b) => (a === b) || (a && b && ptEq(a, b));
    if (!same(newHover, this.hoverPin) || hoverWire !== this.hoverWire) {
      this.hoverPin = newHover;
      this.hoverWire = hoverWire;
      this.queueDraw();
    }
    this._setCursor(this._cursorFor(gx, gy, hit, wp));
  }

  _cursorFor(gx, gy, outPin, wp) {
    if (wp && this.activeWires().includes(wp.wire)) return "move";
    if (outPin) return "crosshair";
    const inPin = this.pinAt(gx, gy, "in");
    if (inPin && this.wireInto(inPin.comp.id, inPin.index)) return "crosshair";
    const note = this.noteAt(gx, gy);
    if (note) {
      if (this.synthOutputCell(gx, gy)) return "pointer";
      return note.part === "resize" ? "se-resize" : "grab";
    }
    const comp = this.componentAt(gx, gy);
    if (comp) return comp.kind === Kind.SWITCH || comp.kind === Kind.BUTTON ? "pointer" : "grab";
    if (wp) return "move";
    if (this.wireAt(gx, gy)) return null;
    const frame = this.frameAt(gx, gy);
    if (frame && frame.part !== "body") return frame.part === "resize" ? "se-resize" : "grab";
    return null;
  }

  leave() {
    this._pointer = null;
    if (this.hoverPin || this.hoverWire) {
      this.hoverPin = null;
      this.hoverWire = null;
      this.queueDraw();
    }
  }

  // ---- zoom / scroll ----------------------------------------------------------------
  zoomTo(ppu, anchor = null) {
    ppu = Math.max(MIN_PPU, Math.min(MAX_PPU, ppu));
    if (!anchor) anchor = [this.cssW / 2, this.cssH / 2];
    const [ax, ay] = anchor;
    const f = ppu / this.ppu;
    this.offset = [ax - (ax - this.offset[0]) * f, ay - (ay - this.offset[1]) * f];
    this.ppu = ppu;
    this._repositionOverlays();
    this.queueDraw();
  }

  _onWheel(e) {
    e.preventDefault();
    let dx = e.deltaX, dy = e.deltaY;
    if (e.deltaMode === 1) { dx *= 16; dy *= 16; } else if (e.deltaMode === 2) { dx *= 400; dy *= 400; }
    const p = this._local(e);
    if (e.ctrlKey || e.metaKey) {
      // mouse wheel notches (large, integral deltas) zoom by 1.15 per notch,
      // trackpad pinches (small deltas, ctrlKey synthesised) smoothly
      const notch = Math.abs(dy) >= 40 && Number.isInteger(e.deltaY);
      const factor = notch ? 1.15 ** (-Math.sign(dy) * Math.max(1, Math.round(Math.abs(dy) / 100))) : Math.exp(-dy * 0.01);
      this.zoomTo(this.ppu * factor, p);
      return;
    }
    if (e.shiftKey && dx === 0) { dx = dy; dy = 0; }
    this.offset = [this.offset[0] - dx, this.offset[1] - dy];
    this._repositionOverlays();
    this.queueDraw();
  }

  // ---- palette drop --------------------------------------------------------------
  /** Drop a palette value at client coordinates; returns true if handled. */
  dropAt(value, clientX, clientY) {
    const r = this.canvas.getBoundingClientRect();
    const [gx, gy] = this.toGrid(clientX - r.left, clientY - r.top);
    if (value === "DESIGN_TABLE") { this.requestDesignTable([gx, gy]); return true; }
    if (ANNOTATION_TOOL_NAMES.has(value)) { this.addAnnotation(value, [gx, gy]); return true; }
    if (!isKind(value)) return false;
    const [w, h] = sizeOfKind(value);
    this.addComponent(value, [this.snap(gx - w / 2), this.snap(gy - h / 2)]);
    return true;
  }

  // ---- events -----------------------------------------------------------------------
  _local(e) {
    const r = this.canvas.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  }

  _bindEvents() {
    const cv = this.canvas;
    cv.addEventListener("pointerdown", (e) => this._onPointerDown(e));
    cv.addEventListener("pointermove", (e) => this._onPointerMove(e));
    cv.addEventListener("pointerup", (e) => this._onPointerUp(e));
    cv.addEventListener("pointercancel", (e) => this._onPointerCancel(e));
    cv.addEventListener("lostpointercapture", (e) => {
      if (e.pointerId === this._activePointer) this._onPointerCancel(e);
    });
    cv.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") this.leave(); });
    cv.addEventListener("wheel", (e) => this._onWheel(e), { passive: false });
    cv.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      if (performance.now() - this._suppressCtx < 1000) return;
      if (this._mode !== null) return;
      this.contextMenuAt(...this._local(e));
    });
    cv.addEventListener("dblclick", (e) => e.preventDefault());
    // Safari trackpad pinch
    cv.addEventListener("gesturestart", (e) => { e.preventDefault(); this._gestureStart = this.ppu; });
    cv.addEventListener("gesturechange", (e) => {
      e.preventDefault();
      this.zoomTo((this._gestureStart || this.ppu) * e.scale, this._local(e));
    });

    const ci = this.cellInput;
    ci.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); this.cellStep(1, 0); }
      else if (e.key === "Tab") { e.preventDefault(); this.cellStep(0, e.shiftKey ? -1 : 1); }
      else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        this._finishCellEdit(false);
        this.canvas.focus({ preventScroll: true });
      }
    });
    ci.addEventListener("blur", () => { if (this._cellEdit && !this._cellStepping) this._finishCellEdit(true); });
    ci.addEventListener("pointerdown", (e) => e.stopPropagation());

    if (window.ResizeObserver) new ResizeObserver(() => this.resize()).observe(this.wrap);
    window.addEventListener("resize", () => this.resize());
  }

  _onPointerDown(e) {
    if (Popover.consumedAt === e.timeStamp) return;   // the press that closed a popover
    this._touch = e.pointerType === "touch" || e.pointerType === "pen";
    const p = this._local(e);
    this._pointers.set(e.pointerId, p);
    if (e.pointerType === "touch" && this._pointers.size === 2) {
      // second finger: switch to pinch-zoom
      if (this._activePointer !== null) {
        this.dragCancel();
        this._activePointer = null;
      }
      this._clearLongPress();
      const [a, b] = [...this._pointers.values()];
      this._pinch = { d0: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1,
        m0: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], ppu0: this.ppu, off0: this.offset.slice() };
      return;
    }
    if (this._pinch || this._pointers.size > 1) return;
    if (document.activeElement !== this.cellInput) this.canvas.focus({ preventScroll: true });
    if (e.button === 2) return;   // context menu event handles it
    try { this.canvas.setPointerCapture(e.pointerId); } catch (_) { /* synthetic events */ }
    this._activePointer = e.pointerId;
    this._downAt = p;
    if (e.button === 1) {
      e.preventDefault();
      this._press = p;
      this._moved = false;
      this._mode = "pan";
      this._panStart = this.offset.slice();
      this._setCursor("grabbing");
      return;
    }
    if (e.button !== 0) { this._activePointer = null; return; }
    this.pressAt(p[0], p[1], e.timeStamp);
    if (this._touch) {
      this._clearLongPress();
      this._longPress = setTimeout(() => {
        this._longPress = null;
        if (this._activePointer !== e.pointerId || this._moved) return;
        if (this._mode === "wire" && this.wireDrag && this.wireDrag.detached) { /* keep it */ }
        this.dragCancel();
        this._activePointer = null;
        this._suppressCtx = performance.now();
        this.contextMenuAt(p[0], p[1]);
      }, LONG_PRESS_MS);
    }
  }

  _clearLongPress() {
    if (this._longPress) { clearTimeout(this._longPress); this._longPress = null; }
  }

  _onPointerMove(e) {
    const p = this._local(e);
    if (this._pointers.has(e.pointerId)) this._pointers.set(e.pointerId, p);
    if (this._pinch) {
      if (this._pointers.size < 2) return;
      const [a, b] = [...this._pointers.values()];
      const pi = this._pinch;
      const d = Math.hypot(a[0] - b[0], a[1] - b[1]);
      const m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      const ppu = Math.max(MIN_PPU, Math.min(MAX_PPU, pi.ppu0 * d / pi.d0));
      const gx = (pi.m0[0] - pi.off0[0]) / pi.ppu0, gy = (pi.m0[1] - pi.off0[1]) / pi.ppu0;
      this.ppu = ppu;
      this.offset = [m[0] - gx * ppu, m[1] - gy * ppu];
      this._repositionOverlays();
      this.queueDraw();
      return;
    }
    if (e.pointerId === this._activePointer) {
      const dx = p[0] - this._press[0], dy = p[1] - this._press[1];
      if (Math.hypot(dx, dy) > CLICK_SLOP * 2) this._clearLongPress();
      this.dragTo(dx, dy, e.altKey);
    } else if (e.pointerType === "mouse" && this._activePointer === null) {
      this._touch = false;
      this.hover(p[0], p[1]);
    }
  }

  _onPointerUp(e) {
    this._pointers.delete(e.pointerId);
    this._clearLongPress();
    if (this._pinch) {
      if (this._pointers.size === 0) this._pinch = null;
      return;
    }
    if (e.pointerId !== this._activePointer) return;
    this._activePointer = null;
    const p = this._local(e);
    if (this._mode !== null) this.dragTo(p[0] - this._press[0], p[1] - this._press[1], e.altKey);
    this.release();
    if (e.pointerType === "mouse") this.hover(p[0], p[1]);
  }

  _onPointerCancel(e) {
    this._pointers.delete(e.pointerId);
    this._clearLongPress();
    if (this._pinch) { if (this._pointers.size === 0) this._pinch = null; return; }
    if (e.pointerId !== this._activePointer) return;
    this._activePointer = null;
    this.dragCancel();
  }

  // ---- popovers ---------------------------------------------------------------------
  _rectPx(gx, gy, gw, gh) {
    const [x0, y0] = this.toScreen(gx, gy);
    return { x: x0, y: y0, w: Math.max(1, gw * this.ppu), h: Math.max(1, gh * this.ppu) };
  }

  popoverOpen() { return this.popover.isOpen() || this._cellEdit !== null; }

  closePopover() {
    this.popover.close();
    this._finishCellEdit(true);
  }

  _showPopover(content, rect, focus = null, cls = "") {
    this._finishCellEdit(true);
    this.popover.show(content, rect, { focus, cls });
    this._popAnchor = null;
  }

  _repositionOverlays() {
    const st = this._cellEdit;
    if (st) {
      const ann = this.circuit.annotations.get(st.ann);
      if (ann && st.row < ann.rows && st.col < ann.cols) {
        const r = this._rectPx(...ann.cellRect(st.row, st.col));
        const s = this.cellInput.style;
        const w = Math.max(r.w, 72);
        s.left = `${Math.round(r.x)}px`;
        s.top = `${Math.round(r.y)}px`;
        s.width = `${Math.round(w)}px`;
        s.height = `${Math.round(Math.max(r.h, 26))}px`;
        s.fontSize = `${Math.max(12, Math.min(22, this.ppu * 0.95))}px`;
      }
    }
  }

  _textArea(text, onInput) {
    const ta = el("textarea", { class: "pop-text", rows: "4", spellcheck: "false" });
    ta.value = text;
    ta.addEventListener("input", () => onInput(ta.value));
    return ta;
  }

  /** Popover editing a comment box: text (first line = title) and colour. */
  openFrameEditor(ann) {
    this.closePopover();
    const ta = this._textArea(ann.text, (v) => { ann.text = v; this.changed(); });
    const colors = el("div", { class: "swatches", role: "radiogroup", "aria-label": "Colour" });
    const buttons = [];
    for (const name of FRAME_COLORS) {
      const b = el("button", { type: "button", class: "swatch", role: "radio",
        title: name[0].toUpperCase() + name.slice(1), "aria-label": name,
        style: { "--swatch": css(symbols.frameColor(name, this.theme)) },
        onclick: () => {
          ann.color = name;
          buttons.forEach((x) => x.setAttribute("aria-checked", String(x === b)));
          this.changed();
        } });
      b.setAttribute("aria-checked", String(ann.color === name));
      buttons.push(b);
      colors.append(b);
    }
    const box = el("div", { class: "pop-form" },
      el("div", { class: "pop-hint" }, "First line is the title"), ta, colors);
    this._showPopover(box, this._rectPx(ann.x, ann.y, ann.size[0], symbols.FRAME_TITLE_H), ta);
  }

  /** Popover editing a text box: text and font size, applied live. */
  openTextEditor(ann) {
    this.closePopover();
    const ta = this._textArea(ann.text, (v) => { ann.text = v; this.changed(); });
    const fs = stepper({ min: FONT_SIZE_RANGE[0], max: FONT_SIZE_RANGE[1], step: 0.1, digits: 1,
      value: Math.max(FONT_SIZE_RANGE[0], Math.min(FONT_SIZE_RANGE[1], ann.fontSize)), label: "Font size",
      onChange: (v) => { ann.fontSize = Math.round(v * 100) / 100; this.changed(); } });
    const box = el("div", { class: "pop-form" }, ta, row("Font size", fs.node));
    this._showPopover(box, this._rectPx(...itemBox(ann)), ta);
  }

  /** Popover with an entry for a component's label. */
  openLabelEditor(comp) {
    this.closePopover();
    this.selection = { type: "comp", id: comp.id };
    this.changed();
    const saved = comp.label;
    comp.label = "";
    const placeholder = this.circuit.displayLabel(comp) || "(none)";
    comp.label = saved;
    const cid = comp.id;
    const input = el("input", { type: "text", class: "pop-entry", placeholder, size: "14",
      autocomplete: "off", spellcheck: "false", "aria-label": "Label" });
    input.value = comp.label;
    input.addEventListener("input", () => {
      if (this.circuit.components.has(cid)) {
        this.circuit.setLabel(cid, input.value);
        this.changed();
      }
    });
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); this.closePopover(); } });
    const box = el("div", { class: "pop-form" }, el("div", { class: "pop-label" }, "Label"), input);
    this._showPopover(box, this._rectPx(...itemBox(comp)), input);
  }

  // ---- table cell editor -------------------------------------------------------------
  openCellEditor(ann, row_, col) {
    this.closePopover();
    this._cellEdit = { ann: ann.id, row: row_, col };
    this.editingCell = [ann.id, row_, col];
    const ci = this.cellInput;
    ci.value = ann.cells[row_][col];
    ci.hidden = false;
    this._repositionOverlays();
    ci.focus({ preventScroll: true });
    ci.select();
    this.queueDraw();
  }

  _commitCell() {
    const st = this._cellEdit;
    if (!st) return;
    const ann = this.circuit.annotations.get(st.ann);
    if (!ann || st.row >= ann.rows || st.col >= ann.cols) return;
    const text = this.cellInput.value;
    if (text !== ann.cells[st.row][st.col]) {   // untouched truth tables stay live
      ann.setCell(st.row, st.col, text);
      if (ann.synth) this.rebuildSynth(ann);
      else this.changed();
    }
  }

  _finishCellEdit(commit) {
    if (!this._cellEdit) return;
    if (commit) this._commitCell();
    this._cellEdit = null;
    this.editingCell = null;
    const hadFocus = document.activeElement === this.cellInput;
    this.cellInput.hidden = true;
    if (hadFocus) this.canvas.focus({ preventScroll: true });
    this.queueDraw();
  }

  /** Commit the edited cell and move the editor (Enter: down, Tab: right). */
  cellStep(drow, dcol) {
    const st = this._cellEdit;
    if (!st) return;
    this._commitCell();
    const ann = this.circuit.annotations.get(st.ann);
    if (!ann) { this.closePopover(); return; }
    let r = st.row, c = st.col;
    if (dcol) {
      c += dcol;
      if (c >= ann.cols) { c = 0; r += 1; } else if (c < 0) { c = ann.cols - 1; r -= 1; }
      r = ((r % ann.rows) + ann.rows) % ann.rows;
    } else {
      r += drow;
      if (r < 0 || r >= ann.rows) { this._finishCellEdit(false); return; }
    }
    st.row = r; st.col = c;
    this.editingCell = [ann.id, r, c];
    this.cellInput.value = ann.cells[r][c];
    this._repositionOverlays();
    this.cellInput.focus({ preventScroll: true });
    this.cellInput.select();
    this.queueDraw();
  }

  // ---- context menu -------------------------------------------------------------------
  contextMenuAt(x, y) {
    const [gx, gy] = this.toGrid(x, y);
    const point = { x, y, w: 1, h: 1 };
    const menu = new Menu(() => this.closePopover());

    const wp = this.waypointAt(gx, gy, this.activeWires()) || this.waypointAt(gx, gy);
    const note = wp ? null : this.noteAt(gx, gy);
    const comp = wp || note ? null : this.componentAt(gx, gy);
    const whit = wp || note || comp ? null : this.wireHit(gx, gy);
    const frame = wp || note || comp || whit ? null : this.frameAt(gx, gy);

    if (wp) {
      const { wire, index } = wp;
      this.selection = { type: "waypoint", wire, index };
      menu.item("Remove point", () => this.removeWaypoint(wire, index));
      menu.item("Clear points", () => this.clearWaypoints(wire));
      menu.item("Delete wire", this._deleteWireCb(wire), { destructive: true });
    } else if (note) {
      const ann = note.ann;
      this.selection = { type: "ann", id: ann.id };
      if (ann.kind === AnnotationKind.TABLE) this._tableMenu(menu, ann, ann.cellAt(gx, gy) || [0, 0]);
      else {
        menu.item("Edit text…", () => this.openTextEditor(ann));
        menu.item("Delete text", this._deleteAnnCb(ann), { destructive: true });
      }
    } else if (comp) {
      this.selection = { type: "comp", id: comp.id };
      this._componentMenu(menu, comp);
    } else if (whit) {
      const { wire, leg } = whit;
      this.selection = { type: "wire", wire };
      menu.item("Add point here", () => this.insertWaypointAt(wire, leg, gx, gy));
      if (wire.waypoints.length) menu.item("Clear points", () => this.clearWaypoints(wire));
      menu.item("Delete wire", this._deleteWireCb(wire), { destructive: true });
    } else if (frame) {
      const ann = frame.ann;
      this.selection = { type: "ann", id: ann.id };
      menu.item("Edit comment…", () => this.openFrameEditor(ann));
      menu.item("Delete comment box", this._deleteAnnCb(ann), { destructive: true });
    } else {
      return false;
    }
    this.changed();
    this._showPopover(menu.node, point, null, "menu-popover");
    return true;
  }

  _deleteWireCb(wire) {
    return () => { this.circuit.disconnect(wire); this.selection = null; this.changed(); };
  }

  _deleteAnnCb(ann) {
    return () => { this.circuit.removeAnnotation(ann.id); this.selection = null; this.changed(); };
  }

  _componentMenu(menu, comp) {
    if (has(MULTI_INPUT_KINDS, comp.kind)) {
      const cid = comp.id;
      const s = stepper({ min: MIN_INPUTS, max: MAX_INPUTS, value: comp.nInputs, label: "Inputs",
        onChange: (v) => {
          if (this.circuit.components.has(cid)) { this.circuit.setInputCount(cid, v); this.changed(); }
        } });
      menu.append(row("Inputs", s.node, "menu-row"));
    }
    menu.item("Label…", () => this.openLabelEditor(comp));
    menu.item("Delete component", () => {
      this.circuit.remove(comp.id);
      this.selection = null;
      this.changed();
    }, { destructive: true });
  }

  _tableMenu(menu, ann, cell) {
    const [r, c] = cell;
    const op = (fn) => () => { fn(); this.changed(); };
    if (ann.auto) {
      menu.item("Refresh", op(() => this.circuit.refreshTruthTables()));
      menu.separator();
    }
    if (ann.synth) this._synthMenu(menu, ann);
    menu.item("Edit cell…", () => this.openCellEditor(ann, r, c));
    if (!ann.synth) {
      menu.separator();
      menu.item("Insert row above", op(() => ann.addRow(r)));
      menu.item("Insert row below", op(() => ann.addRow(r + 1)));
      if (ann.rows > 1) menu.item("Delete row", op(() => ann.removeRow(r)));
      menu.separator();
      menu.item("Insert column left", op(() => ann.addCol(c)));
      menu.item("Insert column right", op(() => ann.addCol(c + 1)));
      if (ann.cols > 1) menu.item("Delete column", op(() => ann.removeCol(c)));
    }
    const widthLbl = el("span", { class: "pop-row-label" });
    const showWidth = () => { if (c < ann.cols) widthLbl.textContent = `Column width  ${ann.colWidths[c]}`; };
    showWidth();
    const widthBtn = (text, delta) => el("button", { type: "button", class: "stepper-btn flat",
      "aria-label": delta < 0 ? "narrower" : "wider",
      onclick: () => {
        if (c < ann.cols) { ann.setColWidth(c, ann.colWidths[c] + delta); showWidth(); this.changed(); }
      } }, text);
    menu.append(el("div", { class: "pop-row menu-row" }, widthLbl,
      el("div", { class: "stepper compact" }, widthBtn("−", -1), widthBtn("+", 1))));
    const cb = el("input", { type: "checkbox" });
    cb.checked = !!ann.header;
    cb.addEventListener("change", () => { ann.header = cb.checked; this.changed(); });
    menu.append(el("label", { class: "menu-check" }, cb, "Header row"));
    if (ann.synth) {
      menu.item("Delete table and circuit", () => this.deleteDesignTable(ann, false), { destructive: true });
      menu.item("Delete table only", () => this.deleteDesignTable(ann, true), { destructive: true });
    } else {
      menu.item("Delete table", this._deleteAnnCb(ann), { destructive: true });
    }
  }

  _synthMenu(menu, ann) {
    const spins = [];
    const nOut = ann.cols - ann.splitCol;
    const onCount = () => {
      const [nI, nO] = spins.map((s) => s.get());
      if (this.circuit.annotations.has(ann.id) && ann.synth &&
          (nI !== ann.splitCol || nO !== ann.cols - ann.splitCol)) {
        this.resizeDesignTable(ann, nI, nO);
      }
    };
    const grid = el("div", { class: "pop-grid menu-row" });
    for (const [label, hi, value] of [["Inputs", MAX_SYNTH_INPUTS, ann.splitCol],
      ["Outputs", MAX_SYNTH_OUTPUTS, nOut]]) {
      const s = stepper({ min: 1, max: hi, value: Math.max(1, value), label, onChange: onCount });
      spins.push(s);
      grid.append(row(label, s.node));
    }
    menu.append(grid);
    menu.item("Rebuild circuit", () => this.rebuildSynth(ann));
    menu.item("Detach circuit (stop updating)", () => this.detachDesignTable(ann));
    menu.separator();
  }
}
