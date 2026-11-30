// Circuit model and simulation engine (port of logicsim/model.py).
//
// Coordinate contract shared by the renderer and the UI:
//
// * All geometry is in *grid units*. The UI multiplies by its pixel-per-unit scale.
// * A component occupies the box [x, x+w] x [y, y+h] where (x, y) is its
//   integer top-left grid position and [w, h] comes from `Component.size`.
// * Pin positions are given *relative to the component's top-left corner* by
//   `Component.inputPinPos(i)` / `Component.outputPinPos(i)` and always land
//   on integer grid points, so wires snap neatly.
// * Gate layout (w=6): input stubs run x=0..1, the body spans x=1..5,
//   the output stub runs x=5..6 (inverted gates put their bubble at the start
//   of that stub).
// * SWITCH/BUTTON (w=4, h=2): body x=0..3, output stub x=3..4 at y=1.
// * LED (w=4, h=2): input stub x=0..1 at y=1, lamp body x=1..4.
// * Wires may carry `waypoints`: absolute integer grid points [x, y] the wire
//   is routed through, in order, between the source pin and the destination pin.
// * Annotations (comment frames, text boxes, tables) live in
//   `Circuit.annotations` and occupy [x, x+w] x [y, y+h] (`Annotation.size`).
//   Draw order: frames, wires, components, text boxes and tables on top.
//
// Naming: every Python name is kept, converted to camelCase; @property ->
// getter; tuples -> arrays. The JSON file format (Circuit.toJson/fromJson) is
// identical to the Python version, byte for byte (snake_case keys).

import * as synth from "./synth.js";

export const Kind = Object.freeze({
  AND: "AND",
  OR: "OR",
  NOT: "NOT",
  NAND: "NAND",
  NOR: "NOR",
  XOR: "XOR",
  XNOR: "XNOR",
  BUFFER: "BUFFER",
  SWITCH: "SWITCH",   // toggle switch: click flips its output
  BUTTON: "BUTTON",   // momentary push button: high only while held
  LED: "LED",         // lamp: lights up when its input is high
});

export const MULTI_INPUT_KINDS = new Set([Kind.AND, Kind.OR, Kind.NAND, Kind.NOR, Kind.XOR, Kind.XNOR]);
export const SINGLE_INPUT_GATES = new Set([Kind.NOT, Kind.BUFFER]);
export const GATE_KINDS = new Set([...MULTI_INPUT_KINDS, ...SINGLE_INPUT_GATES]);
export const SOURCE_KINDS = new Set([Kind.SWITCH, Kind.BUTTON]);
export const INVERTED_KINDS = new Set([Kind.NOT, Kind.NAND, Kind.NOR, Kind.XNOR]);
export const MIN_INPUTS = 2, MAX_INPUTS = 8;

export const GATE_WIDTH = 6;
export const MAX_TRUTH_TABLE_INPUTS = 10;   // 1024 rows

// ---- small helpers mimicking Python conversions -----------------------------
function checkKind(kind) {
  if (!Object.prototype.hasOwnProperty.call(Kind, kind) || Kind[kind] !== kind) {
    throw new Error(`'${kind}' is not a valid Kind`);
  }
  return kind;
}

function checkAnnotationKind(kind) {
  if (!Object.prototype.hasOwnProperty.call(AnnotationKind, kind) || AnnotationKind[kind] !== kind) {
    throw new Error(`'${kind}' is not a valid AnnotationKind`);
  }
  return kind;
}

function pyInt(v) {                 // int(v)
  const n = Math.trunc(Number(typeof v === "boolean" ? +v : v));
  if (!Number.isFinite(n)) throw new Error(`invalid literal for int(): ${JSON.stringify(v)}`);
  return n;
}

function pyBool(v) {                // bool(v)
  if (Array.isArray(v)) return v.length > 0;
  if (v !== null && typeof v === "object") return Object.keys(v).length > 0;
  return Boolean(v);
}

function pyStr(v) {                 // str(v)
  if (v === null || v === undefined) return "None";
  if (v === true) return "True";
  if (v === false) return "False";
  return String(v);
}

const get = (d, key, dflt) => (Object.prototype.hasOwnProperty.call(d, key) ? d[key] : dflt);

export function evaluate(kind, inputs) {
  // Pure logic function for a gate kind.
  if (kind === Kind.AND) return inputs.every(Boolean);
  if (kind === Kind.OR) return inputs.some(Boolean);
  if (kind === Kind.NAND) return !inputs.every(Boolean);
  if (kind === Kind.NOR) return !inputs.some(Boolean);
  const ones = inputs.filter(Boolean).length;
  if (kind === Kind.XOR) return ones % 2 === 1;
  if (kind === Kind.XNOR) return ones % 2 === 0;
  if (kind === Kind.NOT) return !inputs[0];
  if (kind === Kind.BUFFER) return Boolean(inputs[0]);
  throw new Error(`Kind.${kind} is not a gate`);
}

export class Component {
  constructor(id, kind, x = 0, y = 0, nInputs = 2, state = false, outputs = null, label = "") {
    this.id = id;
    this.kind = checkKind(kind);
    this.x = x;
    this.y = y;
    this.nInputs = nInputs;      // only meaningful for MULTI_INPUT_KINDS
    this.state = state;          // SWITCH/BUTTON: user-set value; LED: lit
    this.outputs = outputs ? [...outputs] : [];
    this.label = label;          // user label; empty = use Circuit.displayLabel default
    if (MULTI_INPUT_KINDS.has(this.kind)) {
      this.nInputs = Math.max(MIN_INPUTS, Math.min(MAX_INPUTS, this.nInputs));
    }
    if (!this.outputs.length) this.outputs = new Array(this.outputCount).fill(false);
  }

  // ---- pin counts -------------------------------------------------------
  get inputCount() {
    if (MULTI_INPUT_KINDS.has(this.kind)) return this.nInputs;
    if (SINGLE_INPUT_GATES.has(this.kind) || this.kind === Kind.LED) return 1;
    return 0;
  }

  get outputCount() {
    return this.kind === Kind.LED ? 0 : 1;
  }

  // ---- geometry (grid units, relative to top-left) ---------------------
  get size() {
    if (MULTI_INPUT_KINDS.has(this.kind)) return [GATE_WIDTH, 2 * this.nInputs];
    if (SINGLE_INPUT_GATES.has(this.kind)) return [GATE_WIDTH, 2];
    return [4, 2];   // SWITCH, BUTTON, LED
  }

  inputPinPos(i) {
    if (MULTI_INPUT_KINDS.has(this.kind)) return [0, 2 * i + 1];
    return [0, 1];
  }

  outputPinPos(i = 0) {
    const [w, h] = this.size;
    return [w, Math.floor(h / 2)];
  }

  absInputPin(i) {
    const [px, py] = this.inputPinPos(i);
    return [this.x + px, this.y + py];
  }

  absOutputPin(i = 0) {
    const [px, py] = this.outputPinPos(i);
    return [this.x + px, this.y + py];
  }

  contains(gx, gy) {
    const [w, h] = this.size;
    return this.x <= gx && gx <= this.x + w && this.y <= gy && gy <= this.y + h;
  }

  /** True if this component should glow (output high / LED lit). */
  get powered() {
    if (this.kind === Kind.LED) return this.state;
    return this.outputs.some(Boolean);
  }

  toDict() {
    return {
      id: this.id, kind: this.kind, x: this.x, y: this.y,
      n_inputs: this.nInputs, label: this.label,
      state: this.kind === Kind.SWITCH ? this.state : false,
    };
  }
}

/** A connection from an output to an input. Compared by identity, so a wire
 *  stays the same object while its waypoints are edited. */
export class Wire {
  constructor(src, srcPin, dst, dstPin, waypoints = []) {
    this.src = src;          // component id (driver)
    this.srcPin = srcPin;    // output index
    this.dst = dst;          // component id (receiver)
    this.dstPin = dstPin;    // input index
    this.waypoints = waypoints;   // absolute grid points [x, y]
  }

  toDict() {
    return {
      src: this.src, src_pin: this.srcPin, dst: this.dst, dst_pin: this.dstPin,
      waypoints: this.waypoints.map((p) => [...p]),
    };
  }
}

// --------------------------------------------------------------------------
// annotations: comment frames, text boxes and tables
// --------------------------------------------------------------------------
export const AnnotationKind = Object.freeze({
  FRAME: "FRAME",   // comment box: coloured rectangle with a title/comment, groups items
  TEXT: "TEXT",     // free text box
  TABLE: "TABLE",   // grid of editable cells; auto=true makes it a live truth table
});

export const FRAME_COLORS = Object.freeze(["yellow", "blue", "green", "red", "purple", "gray"]);
export const TABLE_ROW_H = 2;        // grid units per table row
export const DEFAULT_COL_W = 3;      // grid units per table column
export const MIN_FRAME_W = 6, MIN_FRAME_H = 4;
export const MIN_TEXT_W = 3, MIN_TEXT_H = 2;

export class Annotation {
  /** Positional arguments follow the Python dataclass field order. */
  constructor(id, kind, x = 0, y = 0, w = 16, h = 10, text = "", color = "yellow",
              fontSize = 1.0, cells = null, colWidths = null, header = true, auto = false,
              splitCol = 0, activeRow = -1, synth = false, generated = null,
              genOrigin = null, synthInfo = "", synthOk = true) {
    this.id = id;
    this.kind = checkAnnotationKind(kind);
    this.x = x;
    this.y = y;
    this.w = w;                  // FRAME/TEXT only; TABLE size derives from its cells
    this.h = h;
    this.text = text;            // FRAME: comment (first line = title); TEXT: body
    this.color = color;          // FRAME: one of FRAME_COLORS
    this.fontSize = fontSize;    // TEXT: in grid units
    this.cells = cells || [];    // TABLE: rows of strings
    this.colWidths = colWidths || [];   // TABLE: grid units per column
    this.header = header;        // TABLE: first row drawn as a header
    this.auto = auto;            // TABLE: live truth table, regenerated from the circuit
    this.splitCol = splitCol;    // TABLE: columns < splitCol are inputs
    this.activeRow = activeRow;  // TABLE (auto): row matching the current input state, -1 = none
    this.synth = synth;          // TABLE: design table - the circuit is built from it
    this.generated = generated || [];   // ids of items built from this table
    this.genOrigin = genOrigin;  // [x, y] top-left of the built circuit, or null
    this.synthInfo = synthInfo;  // transient: expressions of the last build, or the error message
    this.synthOk = synthOk;      // transient: false if the last build failed
    if (!FRAME_COLORS.includes(this.color)) this.color = FRAME_COLORS[0];
    if (this.kind === AnnotationKind.TABLE) {
      if (!this.cells.length) this.cells = [["", "", ""], ["", "", ""], ["", "", ""]];
      this._fixWidths();
    }
  }

  _fixWidths() {
    const cols = this.cols;
    this.colWidths = [...this.colWidths, ...new Array(cols).fill(DEFAULT_COL_W)].slice(0, cols);
  }

  get rows() {
    return this.cells.length;
  }

  get cols() {
    let m = 0;
    for (const r of this.cells) m = Math.max(m, r.length);
    return m;
  }

  get size() {
    if (this.kind === AnnotationKind.TABLE) {
      return [this.colWidths.reduce((a, b) => a + b, 0), TABLE_ROW_H * this.rows];
    }
    return [this.w, this.h];
  }

  contains(gx, gy) {
    const [w, h] = this.size;
    return this.x <= gx && gx <= this.x + w && this.y <= gy && gy <= this.y + h;
  }

  /** FRAME/TEXT only (tables grow by rows/columns). */
  resize(w, h) {
    const [mw, mh] = this.kind === AnnotationKind.FRAME ? [MIN_FRAME_W, MIN_FRAME_H] : [MIN_TEXT_W, MIN_TEXT_H];
    this.w = Math.max(mw, pyInt(w));
    this.h = Math.max(mh, pyInt(h));
  }

  // ---- table helpers ---------------------------------------------------
  /** [row, col] of the cell under an absolute grid point, or null. */
  cellAt(gx, gy) {
    if (this.kind !== AnnotationKind.TABLE || !this.contains(gx, gy)) return null;
    const row = Math.min(this.rows - 1, Math.floor((gy - this.y) / TABLE_ROW_H));
    let x = this.x;
    for (let col = 0; col < this.colWidths.length; col++) {
      const cw = this.colWidths[col];
      if (gx <= x + cw) return [row, col];
      x += cw;
    }
    return [row, this.cols - 1];
  }

  /** Absolute [x, y, w, h] of a cell. */
  cellRect(row, col) {
    const before = this.colWidths.slice(0, col).reduce((a, b) => a + b, 0);
    return [this.x + before, this.y + row * TABLE_ROW_H, this.colWidths[col], TABLE_ROW_H];
  }

  setCell(row, col, text) {
    this.cells[row][col] = text;
    this.auto = false;   // editing a truth table turns it into a plain table
  }

  addRow(index = null) {
    index = index === null || index === undefined ? this.rows : index;
    this.cells.splice(index, 0, new Array(this.cols).fill(""));
    this.auto = false;
  }

  removeRow(index) {
    if (this.rows > 1) {
      this.cells.splice(index, 1);
      this.auto = false;
    }
  }

  addCol(index = null) {
    index = index === null || index === undefined ? this.cols : index;
    for (const r of this.cells) r.splice(index, 0, "");
    this.colWidths.splice(index, 0, DEFAULT_COL_W);
    this.auto = false;
  }

  removeCol(index) {
    if (this.cols > 1) {
      for (const r of this.cells) r.splice(index, 1);
      this.colWidths.splice(index, 1);
      this.auto = false;
    }
  }

  setColWidth(col, width) {
    this.colWidths[col] = Math.max(1, pyInt(width));
  }

  toDict() {
    const d = { id: this.id, kind: this.kind, x: this.x, y: this.y };
    if (this.kind === AnnotationKind.TABLE) {
      Object.assign(d, {
        cells: this.cells, col_widths: this.colWidths, header: this.header,
        auto: this.auto, split_col: this.splitCol,
      });
      if (this.synth) {
        Object.assign(d, {
          synth: true, generated: this.generated,
          gen_origin: this.genOrigin ? [...this.genOrigin] : null,
        });
      }
    } else {
      Object.assign(d, { w: this.w, h: this.h, text: this.text });
      if (this.kind === AnnotationKind.FRAME) d.color = this.color;
      else d.font_size = new PyFloat(this.fontSize);
    }
    return d;
  }

  static fromDict(d) {
    return new Annotation(
      pyInt(d.id), checkAnnotationKind(d.kind), pyInt(get(d, "x", 0)), pyInt(get(d, "y", 0)),
      pyInt(get(d, "w", 16)), pyInt(get(d, "h", 10)), pyStr(get(d, "text", "")),
      pyStr(get(d, "color", "yellow")), Number(get(d, "font_size", 1.0)),
      get(d, "cells", []).map((row) => row.map(pyStr)),
      get(d, "col_widths", []).map(pyInt), pyBool(get(d, "header", true)),
      pyBool(get(d, "auto", false)), pyInt(get(d, "split_col", 0)),
      -1, pyBool(get(d, "synth", false)),
      get(d, "generated", []).map(pyInt),
      pyBool(get(d, "gen_origin", null)) ? [...d.gen_origin] : null,
    );
  }
}

/**
 * TruthTable shape (plain object):
 *   { inputs: Component[], outputs: Component[], inputNames: string[],
 *     outputNames: string[], rows: [bool[], (bool|null)[]][], truncated: bool }
 * rows: [input values, output values]; null = oscillates.
 */
export function TruthTable(inputs, outputs, inputNames, outputNames, rows, truncated = false) {
  return { inputs, outputs, inputNames, outputNames, rows, truncated };
}

// ---- Python-compatible json.dumps(..., indent=2) ---------------------------
class PyFloat {                 // marks a value that Python stores as a float
  constructor(v) { this.v = Number(v); }
}

function pyFloatRepr(v) {
  if (Number.isNaN(v)) return "NaN";
  if (v === Infinity) return "Infinity";
  if (v === -Infinity) return "-Infinity";
  if (Number.isInteger(v) && Math.abs(v) < 1e16) return v.toFixed(1);
  let s = String(v);            // shortest repr, same digits as Python
  const m = /^(-?)(\d(?:\.\d+)?)e([+-])(\d+)$/.exec(s);
  if (m) s = `${m[1]}${m[2]}e${m[3]}${m[4].padStart(2, "0")}`;
  else if (/^-?\d+$/.test(s)) s += ".0";
  return s;
}

function pyStrRepr(s) {
  let out = '"';
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    const code = s.charCodeAt(i);
    if (c === '"') out += '\\"';
    else if (c === "\\") out += "\\\\";
    else if (c === "\n") out += "\\n";
    else if (c === "\r") out += "\\r";
    else if (c === "\t") out += "\\t";
    else if (c === "\b") out += "\\b";
    else if (c === "\f") out += "\\f";
    else if (code < 0x20 || code > 0x7e) out += "\\u" + code.toString(16).padStart(4, "0");
    else out += c;
  }
  return out + '"';
}

function pyDumps(v, indent = "") {
  const inner = indent + "  ";
  if (v === null || v === undefined) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (v instanceof PyFloat) return pyFloatRepr(v.v);
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : pyFloatRepr(v);
  if (typeof v === "string") return pyStrRepr(v);
  if (Array.isArray(v)) {
    if (!v.length) return "[]";
    return "[\n" + v.map((x) => inner + pyDumps(x, inner)).join(",\n") + "\n" + indent + "]";
  }
  const keys = Object.keys(v);
  if (!keys.length) return "{}";
  return "{\n" + keys.map((k) => inner + pyStrRepr(k) + ": " + pyDumps(v[k], inner)).join(",\n") +
    "\n" + indent + "}";
}

export class Circuit {
  /** Components, wires and annotations. Editing methods re-simulate automatically. */
  constructor() {
    this.components = new Map();    // id -> Component (insertion order)
    this.wires = [];
    this.annotations = new Map();   // id -> Annotation (insertion order)
    this._nextId = 1;
    this.unstable = false;          // true if the last simulate() hit an oscillation
  }

  _newId() {
    const nid = this._nextId;
    this._nextId += 1;
    return nid;
  }

  // ---- editing ----------------------------------------------------------
  add(kind, x = 0, y = 0, nInputs = 2) {
    const comp = new Component(this._newId(), checkKind(kind), x, y, nInputs);
    this.components.set(comp.id, comp);
    this.topologyChanged();
    return comp;
  }

  remove(compId) {
    this.components.delete(compId);
    this.wires = this.wires.filter((w) => w.src !== compId && w.dst !== compId);
    this.topologyChanged();
  }

  /** Wire an output to an input. An input accepts one driver, so any existing
   *  wire into (dst, dstPin) is replaced. Returns null if invalid. */
  connect(src, srcPin, dst, dstPin, waypoints = null) {
    const s = this.components.get(src), d = this.components.get(dst);
    if (s === undefined || d === undefined || src === dst) return null;
    if (!(srcPin >= 0 && srcPin < s.outputCount && dstPin >= 0 && dstPin < d.inputCount)) return null;
    this.wires = this.wires.filter((w) => !(w.dst === dst && w.dstPin === dstPin));
    const wire = new Wire(src, srcPin, dst, dstPin, (waypoints || []).map((p) => [...p]));
    this.wires.push(wire);
    this.topologyChanged();
    return wire;
  }

  disconnect(wire) {
    const i = this.wires.indexOf(wire);
    if (i >= 0) {
      this.wires.splice(i, 1);
      this.topologyChanged();
    }
  }

  setInputCount(compId, n) {
    const comp = this.components.get(compId);
    if (comp === undefined) throw new Error(`KeyError: ${compId}`);
    if (!MULTI_INPUT_KINDS.has(comp.kind)) return;
    comp.nInputs = Math.max(MIN_INPUTS, Math.min(MAX_INPUTS, n));
    this.wires = this.wires.filter((w) => !(w.dst === compId && w.dstPin >= comp.nInputs));
    this.topologyChanged();
  }

  setLabel(compId, label) {
    this.components.get(compId).label = label.trim();
    this.refreshTruthTables();
  }

  /** Set a SWITCH/BUTTON's value (BUTTON: true while pressed). */
  setSource(compId, value) {
    const comp = this.components.get(compId);
    if (SOURCE_KINDS.has(comp.kind)) {
      comp.state = value;
      this.simulate();
    }
  }

  toggle(compId) {
    this.setSource(compId, !this.components.get(compId).state);
  }

  clear() {
    this.components.clear();
    this.wires.length = 0;
    this.annotations.clear();
    this._nextId = 1;
    this.unstable = false;
  }

  // ---- wire waypoints ---------------------------------------------------
  /** Insert a waypoint before wire.waypoints[index] (index may equal length). */
  static insertWaypoint(wire, index, point) {
    wire.waypoints.splice(index, 0, [pyInt(point[0]), pyInt(point[1])]);
  }

  static moveWaypoint(wire, index, point) {
    wire.waypoints[index] = [pyInt(point[0]), pyInt(point[1])];
  }

  static removeWaypoint(wire, index) {
    wire.waypoints.splice(index, 1);
  }

  // instance aliases (Python allows calling static methods on instances)
  insertWaypoint(wire, index, point) { Circuit.insertWaypoint(wire, index, point); }
  moveWaypoint(wire, index, point) { Circuit.moveWaypoint(wire, index, point); }
  removeWaypoint(wire, index) { Circuit.removeWaypoint(wire, index); }

  // ---- annotations ------------------------------------------------------
  addFrame(x, y, w = 16, h = 10, text = "Comment", color = "yellow") {
    const a = new Annotation(this._newId(), AnnotationKind.FRAME, x, y, w, h, text, color);
    this.annotations.set(a.id, a);
    return a;
  }

  addText(x, y, text = "Text", w = 8, h = 2) {
    const a = new Annotation(this._newId(), AnnotationKind.TEXT, x, y, w, h, text);
    this.annotations.set(a.id, a);
    return a;
  }

  addTable(x, y, rows = 3, cols = 3) {
    const cells = [];
    for (let r = 0; r < Math.max(1, rows); r++) cells.push(new Array(Math.max(1, cols)).fill(""));
    const a = new Annotation(this._newId(), AnnotationKind.TABLE, x, y, 16, 10, "", "yellow", 1.0, cells);
    this.annotations.set(a.id, a);
    return a;
  }

  /** A live truth table: regenerated whenever the circuit's wiring,
   *  inputs/outputs or their labels/positions change. */
  addTruthTable(x, y) {
    const a = new Annotation(this._newId(), AnnotationKind.TABLE, x, y, 16, 10, "", "yellow", 1.0,
      [[""]], null, true, true);
    this.annotations.set(a.id, a);
    Circuit._fillTruthTable(a, this.truthTable());
    this._updateActiveRows();
    return a;
  }

  removeAnnotation(annId) {
    this.annotations.delete(annId);
  }

  // ---- design from truth table ------------------------------------------
  /** A design table: all input combinations pre-filled, outputs 0. Fill in
   *  the outputs and the circuit is built next to it (buildFromTable). */
  addSynthTable(x, y, nInputs = 2, nOutputs = 1) {
    nInputs = Math.max(1, Math.min(synth.MAX_SYNTH_INPUTS, nInputs));
    nOutputs = Math.max(1, Math.min(8, nOutputs));
    const a = new Annotation(this._newId(), AnnotationKind.TABLE, x, y, 16, 10, "", "yellow", 1.0,
      synth.blankTable(nInputs, nOutputs), null, true, false, nInputs, -1, true);
    this.annotations.set(a.id, a);
    this.buildFromTable(a);
    return a;
  }

  /** Change the number of inputs/outputs of a design table, keeping header
   *  names and (if the input count is unchanged) output values. */
  resizeSynthTable(ann, nInputs, nOutputs) {
    nInputs = Math.max(1, Math.min(synth.MAX_SYNTH_INPUTS, nInputs));
    nOutputs = Math.max(1, Math.min(8, nOutputs));
    const oldN = ann.splitCol, old = ann.cells;
    const nw = synth.blankTable(nInputs, nOutputs);
    for (let i = 0; i < Math.min(nInputs, oldN); i++) nw[0][i] = old[0][i];
    for (let j = 0; j < nOutputs; j++) {
      if (oldN + j < old[0].length) nw[0][nInputs + j] = old[0][oldN + j];
    }
    if (nInputs === oldN) {
      const oldRows = new Map();
      for (const r of old.slice(1)) oldRows.set(JSON.stringify(r.slice(0, oldN)), r.slice(oldN));
      for (const r of nw.slice(1)) {
        const prev = oldRows.get(JSON.stringify(r.slice(0, nInputs))) || [];
        for (let j = 0; j < Math.min(nOutputs, prev.length); j++) r[nInputs + j] = prev[j];
      }
    }
    ann.cells = nw;
    ann.splitCol = nInputs;
    ann.colWidths = new Array(ann.cols).fill(DEFAULT_COL_W);
    this.buildFromTable(ann);
  }

  /** Stop rebuilding: the table becomes a plain table and the built circuit
   *  stays as normal, editable parts. */
  detachSynth(ann) {
    ann.synth = false;
    ann.generated = [];
    ann.synthInfo = "";
  }

  removeGenerated(ann) {
    const ids = new Set(ann.generated);
    for (const itemId of ids) {
      this.components.delete(itemId);
      this.annotations.delete(itemId);
    }
    this.wires = this.wires.filter((w) => !ids.has(w.src) && !ids.has(w.dst));
    ann.generated = [];
  }

  /** (Re)build the minimal sum-of-products circuit for a design table.
   *  Previously built parts are replaced at their current position. Returns
   *  false (and sets ann.synthInfo to the reason) if the table is invalid;
   *  the previous circuit is then left untouched. */
  buildFromTable(ann) {
    let inNames, outNames, ones, dcs;
    try {
      [inNames, outNames, ones, dcs] = synth.parseTable(ann.cells, ann.splitCol);
    } catch (exc) {
      ann.synthOk = false;
      ann.synthInfo = exc.message;
      return false;
    }
    const n = inNames.length;
    // follow the built circuit if the user moved it (first item = first switch)
    let first = null;
    for (const i of ann.generated) {
      if (this.components.has(i)) { first = this.components.get(i); break; }
    }
    if (first !== null && first.kind === Kind.SWITCH) ann.genOrigin = [first.x, first.y - 1];
    if (ann.genOrigin === null || ann.genOrigin === undefined) {
      // frame title + expression lines sit above the circuit; align the frame with the table
      ann.genOrigin = [ann.x + ann.size[0] + 8,
        ann.y + 4 + Math.floor((outNames.length * 13 + 9) / 10)];
    }
    this.removeGenerated(ann);
    const [ox, oy] = ann.genOrigin;
    const termsPerOut = outNames.map((_, j) => synth.minimize(n, ones[j], dcs[j]));
    const gen = [];

    const add = (kind, x, y, nIn = 2, label = "") => {
      const comp = new Component(this._newId(), kind, x, y, nIn, false, null, label);
      this.components.set(comp.id, comp);
      gen.push(comp.id);
      return comp;
    };
    const wire = (src, dst, pin, points = []) => {
      this.wires.push(new Wire(src.id, 0, dst.id, pin, points.map((p) => [...p])));
    };
    const litKey = (lit) => `${lit[0]},${lit[1]}`;
    const impKey = (t) => `${t[0]},${t[1]}`;

    // inputs: a switch per variable plus an inverter when the complement is used.
    // Each literal gets its own vertical "rail" that feeds the AND gates.
    const needNeg = new Set();
    for (const terms of termsPerOut) {
      for (const t of terms) for (const [i, pos] of synth.literals(n, t)) if (!pos) needNeg.add(i);
    }
    const sources = new Map();   // "input,positive" -> [component, output row]
    const railX = new Map();
    const xr = ox + 15;
    for (let i = 0; i < n; i++) {
      const row = oy + 2 + 4 * i;
      const sw = add(Kind.SWITCH, ox, row - 1, 2, inNames[i]);
      sources.set(litKey([i, true]), [sw, row]);
      railX.set(litKey([i, true]), xr + 4 * i);
      if (needNeg.has(i)) {
        const inv = add(Kind.NOT, ox + 6, row + 1);
        wire(sw, inv, 0, [[ox + 5, row], [ox + 5, row + 2]]);
        sources.set(litKey([i, false]), [inv, row + 2]);
        railX.set(litKey([i, false]), xr + 4 * i + 2);
      }
    }
    const xAnd = xr + 4 * n + 2;

    // product terms, shared between outputs
    const allTerms = [];
    for (const terms of termsPerOut) {
      for (const t of terms) if (!allTerms.some((u) => impKey(u) === impKey(t))) allTerms.push(t);
    }
    const termSig = new Map();   // implicant -> [component, output row, waypoint prefix]
    let y = oy;
    for (const t of allTerms) {
      const lits = synth.literals(n, t);
      if (!lits.length) {                      // constant 1: inverter with open input
        const one = add(Kind.NOT, xAnd, y, 2, "1");
        termSig.set(impKey(t), [one, y + 1, []]);
        y += 4;
      } else if (lits.length === 1) {          // single literal: tap the rail directly
        const [src, srow] = sources.get(litKey(lits[0]));
        const rx = railX.get(litKey(lits[0]));
        termSig.set(impKey(t), [src, y + 1, [[rx, srow], [rx, y + 1]]]);
        y += 4;
      } else {
        const gate = add(Kind.AND, xAnd, y, lits.length);
        lits.forEach((lit, pin) => {
          const [src, srow] = sources.get(litKey(lit));
          const rx = railX.get(litKey(lit));
          const prow = gate.absInputPin(pin)[1];
          wire(src, gate, pin, [[rx, srow], [rx, prow]]);
        });
        termSig.set(impKey(t), [gate, gate.absOutputPin()[1], []]);
        y += gate.size[1] + 2;
      }
    }

    // one vertical channel per term between the AND column and the OR column
    const ch0 = xAnd + GATE_WIDTH + 2;
    const channel = new Map();
    allTerms.forEach((t, k) => channel.set(impKey(t), ch0 + k));
    const xOr = ch0 + allTerms.length + 2;

    const routeTerm = (t, dst, pin) => {
      const [src, srow, prefix] = termSig.get(impKey(t));
      const cx = channel.get(impKey(t));
      wire(src, dst, pin, [...prefix, [cx, srow], [cx, dst.absInputPin(pin)[1]]]);
    };

    let yOut = oy;
    const exprs = [];
    termsPerOut.forEach((terms, j) => {
      exprs.push(`${outNames[j]} = ${synth.expression(n, inNames, terms)}`);
      if (terms.length <= 1) {
        const led = add(Kind.LED, xOr + 2 * GATE_WIDTH + 4, yOut, 2, outNames[j]);
        if (terms.length) routeTerm(terms[0], led, 0);
        yOut += 4;
        return;
      }
      const groups = [];
      for (let k = 0; k < terms.length; k += MAX_INPUTS) groups.push(terms.slice(k, k + MAX_INPUTS));
      let final, bottom;
      if (groups.length === 1) {
        final = add(Kind.OR, xOr, yOut, terms.length);
        terms.forEach((t, pin) => routeTerm(t, final, pin));
        bottom = final.y + final.size[1];
      } else {                                  // wide OR: two levels
        const firsts = [];
        let yy = yOut;
        for (const g of groups) {
          const gate = add(Kind.OR, xOr, yy, Math.max(2, g.length));
          g.forEach((t, pin) => routeTerm(t, gate, pin));
          firsts.push(gate);
          yy += gate.size[1] + 2;
        }
        final = add(Kind.OR, xOr + GATE_WIDTH + 4, yOut, Math.max(2, firsts.length));
        firsts.forEach((g, pin) => wire(g, final, pin));
        bottom = Math.max(yy - 2, final.y + final.size[1]);
      }
      const fy = final.absOutputPin()[1];
      const led = add(Kind.LED, xOr + 2 * GATE_WIDTH + 4, fy - 1, 2, outNames[j]);
      wire(final, led, 0);
      yOut = bottom + 2;
    });

    // a comment frame around the built circuit, listing the expressions
    const boxes = gen.map((i) => { const c = this.components.get(i); return [c.x, c.y, ...c.size]; });
    const x0 = Math.min(...boxes.map((b) => b[0])) - 4;
    const y0 = Math.min(...boxes.map((b) => b[1])) - 4 - Math.floor((exprs.length * 13 + 9) / 10);
    const x1 = Math.max(...boxes.map((b) => b[0] + b[2])) + 6;
    const y1 = Math.max(...boxes.map((b) => b[1] + b[3])) + 2;
    const frame = new Annotation(this._newId(), AnnotationKind.FRAME, x0, y0, x1 - x0, y1 - y0,
      "Built from truth table\n" + exprs.join("\n"), "green");
    this.annotations.set(frame.id, frame);
    gen.push(frame.id);
    ann.generated = gen;
    ann.synthOk = true;
    ann.synthInfo = exprs.join("\n");
    this.topologyChanged();
    return true;
  }

  /** Components, annotations (excluding the frame) and [wire, index] waypoints
   *  lying completely inside `frame`. Returns [comps, anns, points]. */
  itemsInFrame(frame) {
    const fx = frame.x, fy = frame.y;
    const [fw, fh] = frame.size;
    const inside = (x, y, w = 0, h = 0) => fx <= x && fy <= y && x + w <= fx + fw && y + h <= fy + fh;
    const comps = [...this.components.values()].filter((c) => inside(c.x, c.y, ...c.size));
    const anns = [...this.annotations.values()].filter((a) => a !== frame && inside(a.x, a.y, ...a.size));
    const points = [];
    for (const w of this.wires) {
      w.waypoints.forEach((p, i) => { if (inside(p[0], p[1])) points.push([w, i]); });
    }
    return [comps, anns, points];
  }

  /** Move a frame together with everything inside it. Pass `contents` (from
   *  itemsInFrame at drag start) so a long drag keeps the same group. */
  moveFrame(frame, dx, dy, contents = null) {
    const [comps, anns, points] = contents !== null && contents !== undefined ? contents : this.itemsInFrame(frame);
    frame.x += dx;
    frame.y += dy;
    for (const c of comps) { c.x += dx; c.y += dy; }
    for (const a of anns) { a.x += dx; a.y += dy; }
    for (const [w, i] of points) {
      const [x, y] = w.waypoints[i];
      w.waypoints[i] = [x + dx, y + dy];
    }
    this.refreshTruthTables();
  }

  // ---- queries ----------------------------------------------------------
  wireValue(wire) {
    const src = this.components.get(wire.src);
    return Boolean(src && src.outputs[wire.srcPin]);
  }

  inputValues(comp) {
    const values = new Array(comp.inputCount).fill(false);
    for (const w of this.wires) {
      if (w.dst === comp.id && w.dstPin < values.length) values[w.dstPin] = this.wireValue(w);
    }
    return values;
  }

  wiresOf(compId) {
    return this.wires.filter((w) => w.src === compId || w.dst === compId);
  }

  static _displayOrder(comps) {
    return [...comps].sort((a, b) => (a.y - b.y) || (a.x - b.x) || (a.id - b.id));
  }

  orderedInputs() {
    return Circuit._displayOrder([...this.components.values()].filter((c) => SOURCE_KINDS.has(c.kind)));
  }

  orderedOutputs() {
    return Circuit._displayOrder([...this.components.values()].filter((c) => c.kind === Kind.LED));
  }

  /** User label, or a default: inputs A, B, C... and outputs Y1, Y2...
   *  (by position, top to bottom); gates get no default label. */
  displayLabel(comp) {
    if (comp.label) return comp.label;
    if (SOURCE_KINDS.has(comp.kind)) {
      const idx = this.orderedInputs().map((c) => c.id).indexOf(comp.id);
      return idx < 26 ? "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[idx] : `I${idx + 1}`;
    }
    if (comp.kind === Kind.LED) {
      const outs = this.orderedOutputs();
      return outs.length === 1 ? "Y" : `Y${outs.map((c) => c.id).indexOf(comp.id) + 1}`;
    }
    return "";
  }

  // ---- simulation -------------------------------------------------------
  /** Propagate signals until stable. Gates update synchronously each step, so
   *  feedback circuits (latches) settle and true oscillators are flagged via
   *  `unstable`. */
  _propagate() {
    for (const comp of this.components.values()) {
      if (SOURCE_KINDS.has(comp.kind)) comp.outputs = [comp.state];
    }
    this.unstable = true;
    for (let it = 0; it < this.constructor.MAX_ITERATIONS; it++) {
      const nw = [];
      for (const c of this.components.values()) {
        if (GATE_KINDS.has(c.kind)) nw.push([c, evaluate(c.kind, this.inputValues(c))]);
      }
      let changed = false;
      for (const [comp, val] of nw) {
        if (comp.outputs[0] !== val) {
          comp.outputs[0] = val;
          changed = true;
        }
      }
      if (!changed) {
        this.unstable = false;
        break;
      }
    }
    for (const comp of this.components.values()) {
      if (comp.kind === Kind.LED) comp.state = this.inputValues(comp)[0];
    }
  }

  simulate() {
    this._propagate();
    this._updateActiveRows();
  }

  /** Re-simulate and regenerate live truth tables. The UI should also call
   *  refreshTruthTables() after moving inputs/outputs (order changes). */
  topologyChanged() {
    this.simulate();
    this.refreshTruthTables();
  }

  // ---- truth tables -----------------------------------------------------
  /** Enumerate all input combinations (switches and push buttons) and record
   *  every LED. Gate outputs are reset before each row so the result is
   *  deterministic; circuits with memory (latches) show their reset state.
   *  The circuit's live state is restored afterwards. */
  truthTable(maxInputs = MAX_TRUTH_TABLE_INPUTS) {
    const ins = this.orderedInputs(), outs = this.orderedOutputs();
    const table = TruthTable(ins, outs, ins.map((c) => this.displayLabel(c)),
      outs.map((c) => this.displayLabel(c)), [], ins.length > maxInputs);
    if (table.truncated) return table;
    const savedStates = new Map(), savedOutputs = new Map();
    for (const c of this.components.values()) {
      savedStates.set(c.id, c.state);
      savedOutputs.set(c.id, [...c.outputs]);
    }
    const savedUnstable = this.unstable;
    const n = ins.length;
    for (let combo = 0; combo < 2 ** n; combo++) {
      const values = [];
      for (let i = 0; i < n; i++) values.push(Boolean((combo >> (n - 1 - i)) & 1));
      ins.forEach((comp, k) => { comp.state = values[k]; });
      for (const comp of this.components.values()) {
        if (GATE_KINDS.has(comp.kind)) comp.outputs = [false];
      }
      this._propagate();
      const result = outs.map((c) => (this.unstable ? null : c.state));
      table.rows.push([values, result]);
    }
    for (const comp of this.components.values()) {
      comp.state = savedStates.get(comp.id);
      comp.outputs = savedOutputs.get(comp.id);
    }
    this.unstable = savedUnstable;
    return table;
  }

  static _fillTruthTable(ann, table) {
    const fmt = (v) => (v === null ? "?" : (v ? "1" : "0"));
    const header = [...table.inputNames, ...table.outputNames];
    if (!header.length) {
      ann.cells = [["no inputs/outputs"]];
      ann.colWidths = [10];
      ann.splitCol = 0;
      return;
    }
    if (table.truncated) {
      ann.cells = [header, [`> ${MAX_TRUTH_TABLE_INPUTS} inputs`, ...new Array(header.length - 1).fill("")]];
    } else {
      ann.cells = [header, ...table.rows.map(([ins, outs]) => [...ins.map(fmt), ...outs.map(fmt)])];
    }
    ann.colWidths = header.map((name) => Math.max(DEFAULT_COL_W, name.length + 2));
    ann.splitCol = table.inputNames.length;
    ann.header = true;
  }

  refreshTruthTables() {
    const autos = [...this.annotations.values()].filter((a) => a.auto);
    if (autos.length) {
      const table = this.truthTable();
      for (const a of autos) Circuit._fillTruthTable(a, table);
    }
    this._updateActiveRows();
  }

  _updateActiveRows() {
    const autos = [...this.annotations.values()].filter((a) => a.auto);
    if (!autos.length) return;
    const ins = this.orderedInputs();
    let row = 1;
    ins.forEach((c, i) => { row += (c.state ? 1 : 0) * 2 ** (ins.length - 1 - i); });
    for (const a of autos) {
      a.activeRow = row > 0 && row < a.rows && ins.length <= MAX_TRUTH_TABLE_INPUTS ? row : -1;
    }
  }

  // ---- persistence ------------------------------------------------------
  /** Same text as Python's json.dumps(..., indent=2). */
  toJson() {
    return pyDumps({
      version: 2,
      components: [...this.components.values()].map((c) => c.toDict()),
      wires: this.wires.map((w) => w.toDict()),
      annotations: [...this.annotations.values()].map((a) => a.toDict()),
    });
  }

  static fromJson(text) {
    const data = JSON.parse(text);
    const circuit = new this();
    for (const c of get(data, "components", [])) {
      const comp = new Component(pyInt(c.id), checkKind(c.kind), pyInt(c.x), pyInt(c.y),
        pyInt(get(c, "n_inputs", 2)), pyBool(get(c, "state", false)), null,
        pyStr(get(c, "label", "")));
      circuit.components.set(comp.id, comp);
    }
    for (const d of get(data, "annotations", [])) {
      const ann = Annotation.fromDict(d);
      circuit.annotations.set(ann.id, ann);
    }
    const ids = [...circuit.components.keys(), ...circuit.annotations.keys()];
    circuit._nextId = (ids.length ? Math.max(...ids) : 0) + 1;
    for (const w of get(data, "wires", [])) {
      const wire = new Wire(pyInt(w.src), pyInt(w.src_pin), pyInt(w.dst), pyInt(w.dst_pin),
        get(w, "waypoints", []).map((p) => [pyInt(p[0]), pyInt(p[1])]));
      if (circuit.components.has(wire.src) && circuit.components.has(wire.dst)) circuit.wires.push(wire);
    }
    circuit.topologyChanged();
    return circuit;
  }
}
Circuit.MAX_ITERATIONS = 64;
