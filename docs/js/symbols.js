// Canvas 2D renderer for logic-gate symbols, wires, annotations and palette
// icons. Port of logicsim/symbols.py (pycairo + Pango).
//
// All drawing happens in *grid units*: for drawComponent the caller has
// already applied ctx.scale(ppu, ppu) and ctx.translate(comp.x, comp.y) so the
// component box is [0, w] x [0, h] (const [w, h] = comp.size). Every public
// function wraps its work in ctx.save()/ctx.restore() and starts/ends with an
// empty path.
//
// Two symbol styles are supported:
//   "US" - ANSI/IEEE 91 distinctive shapes.
//   "EU" - IEC 60617 rectangular symbols.
//
// Colours are [r, g, b] arrays of floats in 0..1 (as in the Python code).

import {
  Kind,
  MULTI_INPUT_KINDS,
  INVERTED_KINDS,
  SOURCE_KINDS,
  GATE_WIDTH,
  TABLE_ROW_H,
  FRAME_COLORS,
} from "./model.js";

export const STYLES = Object.freeze(["US", "EU"]);

// --------------------------------------------------------------------------
// themes
// --------------------------------------------------------------------------
/** Build a theme object (mirrors the Python Theme dataclass, camelCase). */
export function Theme({
  fg, body, grid, background, wireOff,
  glow = [1.0, 0.85, 0.2],
  selected = [0.2, 0.55, 1.0],
  wireOn = [0.95, 0.72, 0.05],
}) {
  return { fg, body, grid, background, wireOff, glow, selected, wireOn };
}

export const LIGHT_THEME = Theme({
  fg: [0.13, 0.14, 0.17],
  body: [1.0, 1.0, 1.0],
  grid: [0.86, 0.87, 0.90],
  background: [0.97, 0.97, 0.98],
  wireOff: [0.35, 0.37, 0.42],
  glow: [1.0, 0.82, 0.15],
  selected: [0.2, 0.5, 0.95],
  wireOn: [0.90, 0.62, 0.0],
});

export const DARK_THEME = Theme({
  fg: [0.88, 0.89, 0.92],
  body: [0.20, 0.21, 0.25],
  grid: [0.22, 0.23, 0.27],
  background: [0.13, 0.14, 0.16],
  wireOff: [0.50, 0.52, 0.58],
  glow: [1.0, 0.85, 0.2],
  selected: [0.35, 0.62, 1.0],
  wireOn: [1.0, 0.84, 0.25],
});

/** CSS colour string for an [r, g, b] float colour with optional alpha. */
export function rgba(color, alpha = 1) {
  const c = (v) => Math.round(Math.max(0, Math.min(1, v)) * 255);
  return `rgba(${c(color[0])}, ${c(color[1])}, ${c(color[2])}, ${alpha})`;
}

export const LINE_WIDTH = 0.12;
const BUBBLE_R = 0.3;
const BODY_X0 = 1.0, BODY_X1 = 5.0;
const CORE_MAX_H = 8.0;   // US shapes taller than this get straight extension lines
const MARGIN = 0.15;      // vertical gap between body and box edge
const FONT_SIZE = 1.1;

export const FONT_FAMILY = "sans-serif";
const PK = 64.0;          // text is laid out at 64x so tiny font sizes stay crisp

const SINGLE_INPUT_GATES = [Kind.NOT, Kind.BUFFER];

// --------------------------------------------------------------------------
// small helpers
// --------------------------------------------------------------------------
function has(set, k) {
  if (!set) return false;
  if (typeof set.has === "function") return set.has(k);
  if (Array.isArray(set)) return set.includes(k);
  return Object.prototype.hasOwnProperty.call(set, k);
}

function mix(a, b, t) {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
}

function isDark(theme) {
  const [r, g, b] = theme.background;
  return 0.299 * r + 0.587 * g + 0.114 * b < 0.5;
}

/** Cairo-style single source: sets both fill and stroke style. */
function src(ctx, color, alpha = 1) {
  const s = rgba(color, alpha);
  ctx.fillStyle = s;
  ctx.strokeStyle = s;
}

function srcPattern(ctx, pattern) {
  ctx.fillStyle = pattern;
  ctx.strokeStyle = pattern;
}

// cairo's fill()/stroke()/clip() consume the path; canvas keeps it.
function fill(ctx) { ctx.fill(); ctx.beginPath(); }
function stroke(ctx) { ctx.stroke(); ctx.beginPath(); }
function clip(ctx) { ctx.clip(); ctx.beginPath(); }

function rectPath(ctx, x, y, w, h) {
  ctx.rect(x, y, w, h);
}

function circle(ctx, cx, cy, r) {
  // new sub-path (like cairo.new_sub_path + arc)
  ctx.moveTo(cx + r, cy);
  ctx.arc(cx, cy, r, 0, 2 * Math.PI);
}

function roundedRect(ctx, x, y, w, h, r) {
  r = Math.min(r, w / 2, h / 2);
  ctx.moveTo(x + w - r, y);
  ctx.arc(x + w - r, y + r, r, -Math.PI / 2, 0);
  ctx.arc(x + w - r, y + h - r, r, 0, Math.PI / 2);
  ctx.arc(x + r, y + h - r, r, Math.PI / 2, Math.PI);
  ctx.arc(x + r, y + r, r, Math.PI, 3 * Math.PI / 2);
  ctx.closePath();
}

function radial(ctx, x0, y0, r0, x1, y1, r1, stops) {
  const g = ctx.createRadialGradient(x0, y0, r0, x1, y1, r1);
  for (const [off, col, a = 1] of stops) g.addColorStop(off, rgba(col, a));
  return g;
}

function fontString(size, bold = false, italic = false) {
  return `${italic ? "italic " : ""}${bold ? "bold " : ""}${size}px ${FONT_FAMILY}`;
}

/** Ink extents like cairo.text_extents: [xBearing, yBearing, width, height]. */
function inkExtents(ctx, text) {
  const m = ctx.measureText(text);
  const left = m.actualBoundingBoxLeft ?? 0;
  const right = m.actualBoundingBoxRight ?? m.width;
  const asc = m.actualBoundingBoxAscent ?? 0;
  const desc = m.actualBoundingBoxDescent ?? 0;
  return [-left, -asc, left + right, asc + desc];
}

function textCentered(ctx, text, cx, cy, size = FONT_SIZE, bold = true) {
  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(1 / PK, 1 / PK);
  ctx.font = fontString(size * PK, bold);
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  const [xb, yb, tw, th] = inkExtents(ctx, text);
  ctx.fillText(text, -(xb + tw / 2), -(yb + th / 2));
  ctx.restore();
}

/** Centred gate label; a leading "≥" is drawn as vector strokes (as in the
 *  Python version, so both renderers look alike). */
function label(ctx, text, cx, cy, size = FONT_SIZE) {
  if (!text.startsWith("≥")) {
    textCentered(ctx, text, cx, cy, size);
    return;
  }
  const rest = text.slice(1);
  ctx.save();
  ctx.font = fontString(size * PK, true);
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  let [xb, yb, tw, th] = inkExtents(ctx, rest);
  xb /= PK; yb /= PK; tw /= PK; th /= PK;
  const gw = 0.5 * size, gh = th, gap = 0.12 * size;
  const total = gw + gap + tw;
  const left = cx - total / 2;
  const top = cy - gh / 2;
  ctx.save();
  ctx.lineWidth = 0.11 * size;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.beginPath();
  ctx.moveTo(left, top);
  ctx.lineTo(left + gw, top + gh * 0.33);
  ctx.lineTo(left, top + gh * 0.66);
  ctx.moveTo(left, top + gh);
  ctx.lineTo(left + gw, top + gh);
  stroke(ctx);
  ctx.restore();
  ctx.translate(left + gw + gap - xb, cy - (yb + th / 2));
  ctx.scale(1 / PK, 1 / PK);
  ctx.fillText(rest, 0, 0);
  ctx.restore();
}

function stub(ctx, x0, y0, x1, y1, on, theme, lw) {
  if (x1 - x0 <= 1e-6 && Math.abs(y1 - y0) <= 1e-6) return;
  ctx.lineCap = "round";
  if (on) {
    src(ctx, theme.glow, 0.3);
    ctx.lineWidth = lw * 3.5;
    ctx.beginPath();
    ctx.moveTo(x0, y0);
    ctx.lineTo(x1, y1);
    stroke(ctx);
    src(ctx, theme.wireOn);
  } else {
    src(ctx, theme.fg);
  }
  ctx.lineWidth = lw;
  ctx.beginPath();
  ctx.moveTo(x0, y0);
  ctx.lineTo(x1, y1);
  stroke(ctx);
}

function glowStroke(ctx, pathFn, theme) {
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  for (const [width, alpha] of [[1.0, 0.07], [0.7, 0.08], [0.45, 0.10], [0.25, 0.12]]) {
    pathFn(ctx);
    src(ctx, theme.glow, alpha);
    ctx.lineWidth = width;
    stroke(ctx);
  }
}

function fillAndStroke(ctx, pathFn, fillCol, theme, lw) {
  pathFn(ctx);
  src(ctx, fillCol);
  ctx.fill();
  src(ctx, theme.fg);
  ctx.lineWidth = lw;
  ctx.lineJoin = "round";
  stroke(ctx);
}

function bodyFill(theme, powered) {
  if (!powered) return theme.body;
  if (isDark(theme)) return mix(theme.body, mix(theme.glow, [1.0, 0.6, 0.1], 0.4), 0.26);
  return mix(theme.body, theme.glow, 0.28);
}

function inputCount(comp) {
  if (has(MULTI_INPUT_KINDS, comp.kind)) return comp.nInputs;
  if (SINGLE_INPUT_GATES.includes(comp.kind) || comp.kind === Kind.LED) return 1;
  return 0;
}

// --------------------------------------------------------------------------
// gate geometry
// --------------------------------------------------------------------------
function core(h) {
  const hc = Math.min(h, CORE_MAX_H);
  const top = (h - hc) / 2;
  return [top + MARGIN, top + hc - MARGIN];
}

const OR_BACK_DEPTH = 0.7;

function orBackX(bx, top, bot, y) {
  if (y <= top || y >= bot) return bx;
  const t = (y - top) / (bot - top);
  return bx + 4 * OR_BACK_DEPTH * t * (1 - t);
}

function usGatePaths(kind, h) {
  const [top, bot] = core(h);
  const mid = h / 2;
  const x0 = BODY_X0, x1 = BODY_X1;

  if (kind === Kind.NOT || kind === Kind.BUFFER) {
    const bx = 1.5;
    const body = (ctx) => {
      ctx.beginPath();
      ctx.moveTo(bx, top);
      ctx.lineTo(x1, mid);
      ctx.lineTo(bx, bot);
      ctx.closePath();
    };
    return [body, null, () => bx];
  }

  if (kind === Kind.AND || kind === Kind.NAND) {
    const rx = 2.2;
    const ry = (bot - top) / 2;
    const body = (ctx) => {
      ctx.beginPath();
      ctx.moveTo(x0, top);
      ctx.lineTo(x1 - rx, top);
      ctx.ellipse(x1 - rx, mid, rx, ry, 0, -Math.PI / 2, Math.PI / 2);
      ctx.lineTo(x0, bot);
      ctx.closePath();
    };
    return [body, null, () => x0];
  }

  // OR family
  const xor = kind === Kind.XOR || kind === Kind.XNOR;
  const bx = xor ? x0 + 0.5 : x0;
  const L = x1 - bx;
  const H = bot - top;
  const body = (ctx) => {
    ctx.beginPath();
    ctx.moveTo(bx, top);
    ctx.bezierCurveTo(bx + L * 0.55, top, bx + L * 0.85, top + H * 0.18, x1, mid);
    ctx.bezierCurveTo(bx + L * 0.85, bot - H * 0.18, bx + L * 0.55, bot, bx, bot);
    ctx.quadraticCurveTo(bx + 2 * OR_BACK_DEPTH, mid, bx, top);
    ctx.closePath();
  };
  let extra = null;
  if (xor) {
    extra = (ctx) => {
      ctx.beginPath();
      ctx.moveTo(x0, bot);
      ctx.quadraticCurveTo(x0 + 2 * OR_BACK_DEPTH, mid, x0, top);
    };
  }
  return [body, extra, (y) => orBackX(x0, top, bot, y)];
}

const EU_LABELS = {
  AND: "&", NAND: "&",
  OR: "≥1", NOR: "≥1",
  XOR: "=1", XNOR: "=1",
  NOT: "1", BUFFER: "1",
};

function drawGate(ctx, comp, style, theme, inputValues, lw) {
  const kind = comp.kind;
  const [, h] = comp.size;
  const powered = comp.powered;
  const inverted = has(INVERTED_KINDS, kind);
  const outY = comp.outputPinPos(0)[1];
  const fillCol = bodyFill(theme, powered);
  const nIn = inputCount(comp);

  const bubble = (c) => {
    c.beginPath();
    c.arc(BODY_X1 + BUBBLE_R, outY, BUBBLE_R, 0, 2 * Math.PI);
    c.closePath();
  };

  let body, extra = null, extLines = null, backX;
  if (style === "EU") {
    const [ry0, ry1] = nIn > 1 ? [0.3, h - 0.3] : [MARGIN, h - MARGIN];
    body = (c) => {
      c.beginPath();
      c.rect(BODY_X0, ry0, BODY_X1 - BODY_X0, ry1 - ry0);
    };
    backX = () => BODY_X0;
  } else {
    [body, extra, backX] = usGatePaths(kind, h);
    const [top, bot] = core(h);
    if (has(MULTI_INPUT_KINDS, kind) && h > CORE_MAX_H) {
      const extTop = 0.5, extBot = h - 0.5;
      extLines = (c) => {
        c.beginPath();
        c.moveTo(BODY_X0, extTop);
        c.lineTo(BODY_X0, top);
        c.moveTo(BODY_X0, bot);
        c.lineTo(BODY_X0, extBot);
      };
    }
  }

  // ---- glow behind everything ---------------------------------------
  if (powered) {
    const allOutline = (c) => {
      body(c);
      if (inverted) circle(c, BODY_X1 + BUBBLE_R, outY, BUBBLE_R);
    };
    glowStroke(ctx, allOutline, theme);
    if (extra) glowStroke(ctx, extra, theme);
    if (extLines) glowStroke(ctx, extLines, theme);
  }

  // ---- input stubs ---------------------------------------------------
  for (let i = 0; i < nIn; i++) {
    const [px, py] = comp.inputPinPos(i);
    const on = i < inputValues.length && Boolean(inputValues[i]);
    stub(ctx, px, py, backX(py), py, on, theme, lw);
  }

  // ---- output stub ---------------------------------------------------
  const [ox, oy] = comp.outputPinPos(0);
  const start = BODY_X1 + (inverted ? 2 * BUBBLE_R : 0.0);
  stub(ctx, start, oy, ox, oy, powered, theme, lw);

  // ---- body ----------------------------------------------------------
  fillAndStroke(ctx, body, fillCol, theme, lw);
  ctx.lineCap = "round";
  if (extra) {
    extra(ctx);
    src(ctx, theme.fg);
    ctx.lineWidth = lw;
    stroke(ctx);
  }
  if (extLines) {
    extLines(ctx);
    src(ctx, theme.fg);
    ctx.lineWidth = lw;
    stroke(ctx);
  }
  if (inverted) fillAndStroke(ctx, bubble, fillCol, theme, lw);

  // ---- EU label ------------------------------------------------------
  if (style === "EU") {
    const cx = (BODY_X0 + BODY_X1) / 2;
    const cy = h <= 4 ? h / 2 : 0.3 + 1.2;
    src(ctx, theme.fg);
    label(ctx, EU_LABELS[kind], cx, cy);
  }
}

// --------------------------------------------------------------------------
// sources and lamp
// --------------------------------------------------------------------------
function sourceBox(ctx, theme, powered, lw) {
  const box = (c) => {
    c.beginPath();
    roundedRect(c, 0.2, 0.15, 2.8, 1.7, 0.3);
  };
  if (powered) glowStroke(ctx, box, theme);
  fillAndStroke(ctx, box, bodyFill(theme, powered), theme, lw);
}

function drawSwitch(ctx, comp, style, theme, lw) {
  const on = Boolean(comp.state);
  const powered = comp.powered;
  stub(ctx, 3.0, 1.0, 4.0, 1.0, powered, theme, lw);
  sourceBox(ctx, theme, powered, lw);

  // toggle track
  const tx = 0.55, ty = 0.62, tw = 1.7, th = 0.76;
  const trackCol = on ? theme.wireOn : mix(theme.body, theme.fg, 0.25);
  ctx.beginPath();
  roundedRect(ctx, tx, ty, tw, th, th / 2);
  src(ctx, trackCol);
  ctx.fill();
  src(ctx, theme.fg);
  ctx.lineWidth = lw * 0.8;
  stroke(ctx);

  // knob
  const kr = th / 2 + 0.08;
  const kx = on ? tx + tw - th / 2 : tx + th / 2;
  ctx.beginPath();
  ctx.arc(kx, 1.0, kr, 0, 2 * Math.PI);
  src(ctx, mix(theme.body, [1, 1, 1], 0.6));
  ctx.fill();
  src(ctx, theme.fg);
  ctx.lineWidth = lw * 0.8;
  stroke(ctx);

  // state digit on the free side of the track
  src(ctx, theme.fg);
  const digitX = on ? tx + th / 2 + 0.05 : tx + tw - th / 2 - 0.05;
  textCentered(ctx, on ? "1" : "0", digitX, 1.0, 0.6);
}

function drawButton(ctx, comp, style, theme, pressed, lw) {
  const down = pressed || Boolean(comp.state);
  const powered = comp.powered;
  stub(ctx, 3.0, 1.0, 4.0, 1.0, powered, theme, lw);
  sourceBox(ctx, theme, powered, lw);

  const cx = 1.6, cy = 1.0;
  // recessed collar
  ctx.beginPath();
  ctx.arc(cx, cy, 0.68, 0, 2 * Math.PI);
  src(ctx, mix(theme.body, theme.fg, 0.35));
  ctx.fill();
  src(ctx, theme.fg);
  ctx.lineWidth = lw * 0.8;
  stroke(ctx);

  // cap: raised (offset up, highlighted) or depressed (smaller, shaded)
  let r, off, cIn, cOut;
  if (down) {
    r = 0.48; off = 0.05;
    cIn = mix(theme.wireOn, [0, 0, 0], 0.15);
    cOut = mix(theme.wireOn, [0, 0, 0], 0.35);
  } else {
    r = 0.56; off = -0.07;
    const base = [0.85, 0.25, 0.22];
    cIn = mix(base, [1, 1, 1], 0.35);
    cOut = mix(base, [0, 0, 0], 0.2);
  }
  const stops = down ? [[0, cOut], [1, cIn]] : [[0, cIn], [1, cOut]];
  const grad = radial(ctx, cx - 0.15, cy + off - 0.18, 0.05, cx, cy + off, r, stops);
  ctx.beginPath();
  ctx.arc(cx, cy + off, r, 0, 2 * Math.PI);
  srcPattern(ctx, grad);
  ctx.fill();
  src(ctx, theme.fg);
  ctx.lineWidth = lw * 0.8;
  stroke(ctx);
}

function drawLed(ctx, comp, style, theme, inputValues, lw) {
  const lit = Boolean(comp.state);
  const cx = 2.5, cy = 1.0, r = 0.85;
  const inOn = inputValues.length ? Boolean(inputValues[0]) : lit;

  if (lit) {   // halo
    const halo = radial(ctx, cx, cy, r * 0.6, cx, cy, r * 2.4, [
      [0, theme.glow, 0.55], [0.5, theme.glow, 0.18], [1, theme.glow, 0.0],
    ]);
    ctx.beginPath();
    ctx.arc(cx, cy, r * 2.4, 0, 2 * Math.PI);
    srcPattern(ctx, halo);
    fill(ctx);
  }

  stub(ctx, 0.0, 1.0, cx - r, 1.0, inOn, theme, lw);

  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, 2 * Math.PI);
  if (lit) {
    srcPattern(ctx, radial(ctx, cx - 0.2, cy - 0.25, 0.05, cx, cy, r, [
      [0, [1.0, 1.0, 0.9]], [0.45, [1.0, 0.93, 0.35]],
      [1, mix(theme.glow, [1.0, 0.6, 0.0], 0.5)],
    ]));
  } else {
    const base = isDark(theme) ? [0.30, 0.31, 0.34] : [0.62, 0.63, 0.66];
    srcPattern(ctx, radial(ctx, cx - 0.2, cy - 0.25, 0.05, cx, cy, r, [
      [0, mix(base, [1, 1, 1], 0.3)], [1, base],
    ]));
  }
  ctx.fill();
  src(ctx, theme.fg);
  ctx.lineWidth = lw;
  stroke(ctx);

  if (style === "EU") {   // IEC lamp: circle with a diagonal cross
    const d = r * Math.sqrt(0.5);
    ctx.lineCap = "round";
    ctx.moveTo(cx - d, cy - d);
    ctx.lineTo(cx + d, cy + d);
    ctx.moveTo(cx - d, cy + d);
    ctx.lineTo(cx + d, cy - d);
    src(ctx, theme.fg);
    ctx.lineWidth = lw * 0.9;
    stroke(ctx);
  } else if (lit) {   // small specular highlight for the US bulb
    ctx.beginPath();
    ctx.arc(cx - 0.28, cy - 0.3, 0.16, 0, 2 * Math.PI);
    src(ctx, [1, 1, 1], 0.7);
    fill(ctx);
  }
}

// --------------------------------------------------------------------------
// public API: components, wires, pins, palette
// --------------------------------------------------------------------------
function drawSelection(ctx, w, h, theme) {
  const m = 0.3;
  ctx.beginPath();
  roundedRect(ctx, -m, -m, w + 2 * m, h + 2 * m, 0.3);
  src(ctx, theme.selected, 0.08);
  ctx.fill();
  src(ctx, theme.selected);
  ctx.lineWidth = 0.08;
  ctx.setLineDash([0.35, 0.2]);
  stroke(ctx);
  ctx.setLineDash([]);
}

function drawComponentImpl(ctx, comp, style, theme, inputValues, selected, pressed, lw) {
  ctx.save();
  ctx.beginPath();
  try {
    const kind = comp.kind;
    if (kind === Kind.SWITCH) drawSwitch(ctx, comp, style, theme, lw);
    else if (kind === Kind.BUTTON) drawButton(ctx, comp, style, theme, pressed, lw);
    else if (kind === Kind.LED) drawLed(ctx, comp, style, theme, inputValues, lw);
    else drawGate(ctx, comp, style, theme, inputValues, lw);
    if (selected) {
      const [w, h] = comp.size;
      drawSelection(ctx, w, h, theme);
    }
  } finally {
    ctx.beginPath();
    ctx.restore();
  }
}

/** Draw `comp` in local grid units with its box at [0, w] x [0, h]. */
export function drawComponent(ctx, comp, style, theme, inputValues, selected = false,
                              pressed = false) {
  drawComponentImpl(ctx, comp, style, theme, Array.from(inputValues || []),
                    selected, pressed, LINE_WIDTH);
}

export const PULSE_SPACING = 8.0;  // grid units between travelling pulses on a powered wire
export const PULSE_SPEED = 2.5;    // grid units per second (slow)
export const PULSE_RADIUS = 0.7;   // grid units
export const PULSE_ALPHA = 0.55;   // kept subtle on purpose

function pointAlong(points, dist) {
  for (let i = 0; i + 1 < points.length; i++) {
    const [ax, ay] = points[i], [bx, by] = points[i + 1];
    const seg = Math.hypot(bx - ax, by - ay);
    if (dist <= seg) {
      const t = seg === 0 ? 0.0 : dist / seg;
      return [ax + (bx - ax) * t, ay + (by - ay) * t];
    }
    dist -= seg;
  }
  return null;
}

function pyMod(a, n) {
  return ((a % n) + n) % n;
}

/** Soft glowing pulses travelling along a powered wire from its source
 *  (first point) towards its destination (last point). */
export function drawWirePulses(ctx, points, theme, timeS) {
  if (points.length < 2) return;
  let total = 0;
  for (let i = 0; i + 1 < points.length; i++) {
    total += Math.hypot(points[i + 1][0] - points[i][0], points[i + 1][1] - points[i][1]);
  }
  if (total <= 0) return;
  ctx.save();
  ctx.beginPath();
  let d = pyMod(timeS * PULSE_SPEED, PULSE_SPACING);
  while (d <= total) {
    const pt = pointAlong(points, d);
    if (pt !== null) {
      const edge = Math.min(d, total - d);
      const fade = Math.max(0.0, Math.min(1.0, edge / 1.0));
      const [x, y] = pt;
      srcPattern(ctx, radial(ctx, x, y, 0, x, y, PULSE_RADIUS, [
        [0.0, theme.glow, PULSE_ALPHA * fade],
        [0.45, theme.glow, PULSE_ALPHA * 0.5 * fade],
        [1.0, theme.glow, 0.0],
      ]));
      ctx.beginPath();
      ctx.arc(x, y, PULSE_RADIUS, 0, 2 * Math.PI);
      fill(ctx);
    }
    d += PULSE_SPACING;
  }
  ctx.beginPath();
  ctx.restore();
}

/** Polyline wire in the current (grid-unit) user space. If powered and
 *  `timeS` (animation clock, seconds) is given, slow pulses travel along it. */
export function drawWire(ctx, points, powered, theme, selected = false, timeS = null) {
  if (!points || points.length < 2) return;
  ctx.save();
  const path = () => {
    ctx.beginPath();
    ctx.moveTo(points[0][0], points[0][1]);
    for (let i = 1; i < points.length; i++) ctx.lineTo(points[i][0], points[i][1]);
  };
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  if (selected) {
    path();
    src(ctx, theme.selected, 0.45);
    ctx.lineWidth = 0.55;
    stroke(ctx);
  }
  if (powered) {
    path();
    src(ctx, theme.glow, 0.25);
    ctx.lineWidth = 0.5;
    stroke(ctx);
    path();
    src(ctx, theme.glow, 0.25);
    ctx.lineWidth = 0.3;
    stroke(ctx);
    path();
    src(ctx, theme.wireOn);
    ctx.lineWidth = 0.14;
    stroke(ctx);
    if (timeS !== null && timeS !== undefined) drawWirePulses(ctx, points, theme, timeS);
  } else {
    path();
    src(ctx, theme.wireOff);
    ctx.lineWidth = LINE_WIDTH;
    stroke(ctx);
  }
  // end dots so joints/pins read clearly
  src(ctx, powered ? theme.wireOn : theme.wireOff);
  for (const p of [points[0], points[points.length - 1]]) {
    ctx.beginPath();
    ctx.arc(p[0], p[1], 0.13, 0, 2 * Math.PI);
    fill(ctx);
  }
  ctx.beginPath();
  ctx.restore();
}

/** Hover ring for a pin while wiring. */
export function drawPinHighlight(ctx, x, y, theme) {
  ctx.save();
  ctx.beginPath();
  ctx.arc(x, y, 0.45, 0, 2 * Math.PI);
  src(ctx, theme.selected, 0.25);
  ctx.fill();
  src(ctx, theme.selected);
  ctx.lineWidth = 0.1;
  stroke(ctx);
  ctx.arc(x, y, 0.14, 0, 2 * Math.PI);
  fill(ctx);
  ctx.restore();
}

/** Minimal stand-in Component (2 inputs, unpowered) for palette icons. */
function iconComp(kind) {
  const multi = has(MULTI_INPUT_KINDS, kind);
  const single = SINGLE_INPUT_GATES.includes(kind);
  const nInputs = 2;
  const size = multi ? [GATE_WIDTH, 2 * nInputs] : single ? [GATE_WIDTH, 2] : [4, 2];
  return {
    kind, x: 0, y: 0, nInputs, state: false, outputs: [false], label: "",
    size, powered: false,
    inputPinPos: (i) => (multi ? [0, 2 * i + 1] : [0, 1]),
    outputPinPos: () => [size[0], Math.floor(size[1] / 2)],
  };
}

export const ANNOTATION_ICON_KINDS = Object.freeze(
  ["FRAME", "TEXT", "TABLE", "TRUTH_TABLE", "DESIGN_TABLE"]);

/** Small icon of `kind` fitted (centred) into a width x height box whose
 *  top-left is the current origin (normally pixels). `kind` is a gate Kind or
 *  one of ANNOTATION_ICON_KINDS. */
export function drawPaletteIcon(ctx, kind, style, theme, width, height) {
  if (ANNOTATION_ICON_KINDS.includes(kind)) {
    drawAnnotationIcon(ctx, kind, theme, width, height);
    return;
  }
  const comp = iconComp(kind);
  const [w, h] = comp.size;
  const pad = 0.08;
  const scale = Math.min(width * (1 - 2 * pad) / w, height * (1 - 2 * pad) / h);
  if (scale <= 0) return;
  ctx.save();
  ctx.translate((width - w * scale) / 2, (height - h * scale) / 2);
  ctx.scale(scale, scale);
  const lw = Math.max(LINE_WIDTH, 1.3 / scale);  // keep strokes >= ~1.3 px
  drawComponentImpl(ctx, comp, style, theme, new Array(inputCount(comp)).fill(false),
                    false, false, lw);
  ctx.restore();
}

// --------------------------------------------------------------------------
// text layout (mimics the Pango behaviour of the Python renderer)
// --------------------------------------------------------------------------
export const FRAME_TITLE_H = 2.0;  // grid units: height of a frame's title bar (drag handle)
export const RESIZE_HANDLE = 1.0;  // grid units: size of the square resize grip

const FRAME_RGB = {
  yellow: [0.96, 0.74, 0.10],
  blue: [0.26, 0.56, 0.96],
  green: [0.22, 0.70, 0.40],
  red: [0.92, 0.32, 0.30],
  purple: [0.62, 0.42, 0.90],
  gray: [0.56, 0.58, 0.63],
};

/** Accent colour of a comment frame (one of FRAME_COLORS). */
export function frameColor(name, theme) {
  const rgb = FRAME_RGB[name] || FRAME_RGB[FRAME_COLORS[0]];
  if (isDark(theme)) return mix(rgb, [1.0, 1.0, 1.0], 0.12);
  return mix(rgb, [0.0, 0.0, 0.0], 0.08);
}

const ELLIPSIS = "…";

function fontMetrics(ctx, sizePx) {
  const m = ctx.measureText("Mg");
  let asc = m.fontBoundingBoxAscent, desc = m.fontBoundingBoxDescent;
  if (!(asc > 0) || !(desc >= 0)) { asc = 1.069 * sizePx; desc = 0.293 * sizePx; }
  return [asc, desc];
}

/** Break one paragraph into lines no wider than `maxW` (word, then char). */
function wrapParagraph(ctx, para, maxW) {
  const meas = (s) => ctx.measureText(s).width;
  const tokens = para.match(/\S+\s*|\s+/g) || [""];
  const lines = [];
  let line = "";
  for (let tok of tokens) {
    if (meas((line + tok).trimEnd()) <= maxW) {
      line += tok;
      continue;
    }
    if (line.trim()) {
      lines.push(line.trimEnd());
      line = "";
    }
    // token alone too wide: break by characters
    while (meas(tok.trimEnd()) > maxW && tok.trimEnd().length > 1) {
      const chars = Array.from(tok);
      let n = 1;
      while (n < chars.length && meas(chars.slice(0, n + 1).join("")) <= maxW) n++;
      lines.push(chars.slice(0, n).join(""));
      tok = chars.slice(n).join("");
    }
    line = tok;
  }
  lines.push(line.trimEnd());
  return lines;
}

function ellipsizeEnd(ctx, text, maxW) {
  const meas = (s) => ctx.measureText(s).width;
  if (meas(text) <= maxW) return text;
  const chars = Array.from(text);
  let lo = 0, hi = chars.length;
  while (lo < hi) {   // longest prefix that fits with the ellipsis
    const mid = (lo + hi + 1) >> 1;
    if (meas(chars.slice(0, mid).join("").trimEnd() + ELLIPSIS) <= maxW) lo = mid;
    else hi = mid - 1;
  }
  return chars.slice(0, lo).join("").trimEnd() + ELLIPSIS;
}

/**
 * Draw `text` in grid units with the current fillStyle (port of _text).
 * (x, y) is the anchor; anchorX/anchorY in [0, 1] pick which point of the
 * text's logical box lands there. With `width` the text wraps (WORD_CHAR) and
 * is aligned inside that width; maxLines / maxHeight limit the line count and
 * ellipsize the last kept line. Returns [w, h] in grid units.
 */
function drawText(ctx, text, x, y, size, {
  bold = false, width = null, maxLines = 0, align = "left", ellipsize = false,
  anchorX = 0.0, anchorY = 0.0, maxHeight = null, italic = false,
} = {}) {
  if (!text) return [0.0, 0.0];
  ctx.save();
  ctx.translate(x, y);
  ctx.scale(1 / PK, 1 / PK);
  const px = size * PK;
  ctx.font = fontString(px, bold, italic);
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  const [asc, desc] = fontMetrics(ctx, px);
  const lineH = asc + desc;
  const paras = String(text).split("\n");
  let lines;
  if (width === null || width === undefined) {
    lines = paras;
  } else {
    const W = width * PK;
    const wrapped = [];   // [lineText, paragraphIndex, startOfRestInParagraph]
    paras.forEach((p, pi) => {
      for (const l of wrapParagraph(ctx, p, W)) wrapped.push([l, pi]);
    });
    let limit = wrapped.length;
    let doEllipsis = false;
    if (maxLines > 0) {
      if (wrapped.length > maxLines) { limit = maxLines; doEllipsis = ellipsize; }
    } else if (maxHeight !== null && maxHeight !== undefined) {
      const fit = Math.max(1, Math.floor((maxHeight * PK + 1e-6) / lineH));
      if (wrapped.length > fit) { limit = fit; doEllipsis = true; }
    }
    lines = wrapped.slice(0, limit).map((e) => e[0]);
    if (doEllipsis && limit > 0) {
      // Like Pango: the rest of the last kept line's *paragraph* goes on that
      // line and is ellipsized; later paragraphs are simply dropped.
      const para = wrapped[limit - 1][1];
      const restLines = wrapped.slice(limit - 1).filter((e) => e[1] === para);
      if (restLines.length > 1) {
        const rest = restLines.map((e) => e[0]).join(" ");
        lines[limit - 1] = ellipsizeEnd(ctx, rest, W);
        if (!lines[limit - 1].endsWith(ELLIPSIS)) lines[limit - 1] += ELLIPSIS;
      }
    } else if (ellipsize && maxLines === 0 && maxHeight == null) {
      // Pango default height -1: first line of each paragraph is ellipsized
      lines = paras.map((p) => ellipsizeEnd(ctx, p, W));
    }
  }
  const widths = lines.map((l) => ctx.measureText(l).width);
  const lw = (width !== null && width !== undefined) ? width * PK : Math.max(0, ...widths);
  const lh = lines.length * lineH;
  const ox = -anchorX * lw, oy = -anchorY * lh;
  lines.forEach((l, i) => {
    let dx = 0;
    if (align === "center") dx = (lw - widths[i]) / 2;
    else if (align === "right") dx = lw - widths[i];
    ctx.fillText(l, ox + dx, oy + i * lineH + asc);
  });
  ctx.restore();
  return [lw / PK, lh / PK];
}

function resizeGrip(ctx, w, h, color) {
  const s = RESIZE_HANDLE;
  ctx.save();
  src(ctx, color);
  ctx.lineWidth = 0.09;
  ctx.lineCap = "round";
  ctx.beginPath();
  for (const f of [0.25, 0.5, 0.75]) {
    const d = s * f;
    ctx.moveTo(w - d - 0.12, h - 0.12);
    ctx.lineTo(w - 0.12, h - d - 0.12);
  }
  stroke(ctx);
  ctx.restore();
}

// --------------------------------------------------------------------------
// annotations: comment frames, text boxes, tables; wire waypoints; labels
// --------------------------------------------------------------------------
/** Comment frame in local units: box [0, w] x [0, h]. */
export function drawFrame(ctx, ann, theme, selected = false) {
  const [w, h] = ann.size;
  const col = frameColor(ann.color, theme);
  const dark = isDark(theme);
  const r = 0.45;
  const lines = (ann.text || "").split("\n");
  const title = lines[0];
  const body = lines.slice(1).join("\n").replace(/^\n+|\n+$/g, "");
  ctx.save();
  ctx.beginPath();
  // translucent body
  roundedRect(ctx, 0, 0, w, h, r);
  src(ctx, col, dark ? 0.14 : 0.10);
  fill(ctx);
  // title bar (rounded top corners only)
  const th = Math.min(FRAME_TITLE_H, h);
  ctx.save();
  ctx.rect(0, 0, w, th);
  clip(ctx);
  roundedRect(ctx, 0, 0, w, h, r);
  src(ctx, col, dark ? 0.32 : 0.30);
  fill(ctx);
  ctx.restore();
  ctx.moveTo(0, th);
  ctx.lineTo(w, th);
  src(ctx, col, 0.55);
  ctx.lineWidth = 0.05;
  stroke(ctx);
  // border
  roundedRect(ctx, 0.04, 0.04, w - 0.08, h - 0.08, r);
  src(ctx, selected ? theme.selected : col);
  ctx.lineWidth = selected ? 0.12 : 0.08;
  stroke(ctx);
  // title
  const pad = 0.5;
  if (title) {
    ctx.save();
    ctx.rect(0, 0, w, th);
    clip(ctx);
    src(ctx, theme.fg);
    drawText(ctx, title, pad, th / 2, 1.0, {
      bold: true, width: Math.max(0.5, w - 2 * pad), maxLines: 1, ellipsize: true, anchorY: 0.5,
    });
    ctx.restore();
  }
  // comment body
  if (body && h > th) {
    ctx.save();
    ctx.rect(0.1, th, w - 0.2, h - th - 0.1);
    clip(ctx);
    src(ctx, theme.fg, 0.85);
    drawText(ctx, body, pad, th + 0.4, 0.8, {
      width: Math.max(0.5, w - 2 * pad), maxHeight: Math.max(0.8, h - th - 0.6),
    });
    ctx.restore();
  }
  if (selected) resizeGrip(ctx, w, h, theme.selected);
  ctx.beginPath();
  ctx.restore();
}

/** Free text box in local units: box [0, w] x [0, h]. */
export function drawTextbox(ctx, ann, theme, selected = false) {
  const [w, h] = ann.size;
  const pad = 0.2;
  ctx.save();
  ctx.beginPath();
  if (selected) {
    ctx.rect(0, 0, w, h);
    src(ctx, theme.selected, 0.06);
    ctx.fill();
    src(ctx, theme.selected);
    ctx.lineWidth = 0.07;
    ctx.setLineDash([0.35, 0.2]);
    stroke(ctx);
    ctx.setLineDash([]);
  }
  ctx.save();
  ctx.rect(0, 0, w, h);
  clip(ctx);
  const size = Math.max(0.3, Number(ann.fontSize || 1.0));
  if (ann.text) {
    src(ctx, theme.fg);
    drawText(ctx, ann.text, pad, pad, size, {
      width: Math.max(0.5, w - 2 * pad), maxHeight: Math.max(size, h - 2 * pad),
    });
  } else {
    src(ctx, theme.fg, 0.35);
    drawText(ctx, "Text", pad, pad, size, { width: Math.max(0.5, w - 2 * pad) });
  }
  ctx.restore();
  if (selected) resizeGrip(ctx, w, h, theme.selected);
  ctx.beginPath();
  ctx.restore();
}

const ERROR_RGB = [0.86, 0.20, 0.20];
const DONT_CARE_CELLS = ["x", "X", "-", "?", "*"];

/** Tiny AND gate (D shape with an input pair and an output stub) in the box
 *  (x, y, w, h); used to mark design tables. */
function gateGlyph(ctx, x, y, w, h, color, lw) {
  const r = h / 2;
  const bx0 = x + w * 0.22;
  const bx1 = Math.max(bx0, x + w * 0.84 - r);
  ctx.save();
  src(ctx, color);
  ctx.lineWidth = lw;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.beginPath();
  ctx.moveTo(bx0, y);
  ctx.lineTo(bx1, y);
  ctx.arc(bx1, y + r, r, -Math.PI / 2, Math.PI / 2);
  ctx.lineTo(bx0, y + h);
  ctx.closePath();
  stroke(ctx);
  for (const fy of [0.3, 0.7]) {
    ctx.moveTo(x, y + h * fy);
    ctx.lineTo(bx0, y + h * fy);
  }
  ctx.moveTo(bx1 + r, y + r);
  ctx.lineTo(x + w, y + r);
  stroke(ctx);
  ctx.restore();
}

/**
 * Table in local units: box [0, w] x [0, h]; rows TABLE_ROW_H tall.
 *   editingCell: [row, col] or null - outlined cell being edited.
 *   activeRow:   row to highlight (the current input state); null (default)
 *                = live truth tables use their own ann.activeRow.
 * Design tables (ann.synth) get coloured output cells, a gate marker in the
 * header and, if their last build failed (ann.synthOk false), a red border
 * and the error (ann.synthInfo) below.
 */
export function drawTable(ctx, ann, theme, selected = false, editingCell = null,
                          activeRow = null) {
  const [w, h] = ann.size;
  const synth = Boolean(ann.synth);
  const synthError = synth && ann.synthOk === false;
  if (activeRow === null || activeRow === undefined) {
    activeRow = ann.auto ? ann.activeRow : -1;
  }
  const rows = ann.rows, cols = ann.cols;
  const splitCol = ann.splitCol || 0;
  const widths = Array.from(ann.colWidths);
  const xs = [0.0];
  for (const cw of widths) xs.push(xs[xs.length - 1] + cw);
  const dark = isDark(theme);
  const lineCol = mix(theme.body, theme.fg, 0.30);
  const strongCol = mix(theme.body, theme.fg, 0.55);
  const header = Boolean(ann.header) && rows > 0;
  const RH = TABLE_ROW_H;
  ctx.save();
  ctx.beginPath();
  // background
  ctx.rect(0, 0, w, h);
  src(ctx, theme.body);
  fill(ctx);
  if (header) {
    ctx.rect(0, 0, w, RH);
    src(ctx, mix(theme.body, theme.fg, dark ? 0.12 : 0.08));
    fill(ctx);
  }
  if (synth && splitCol > 0 && splitCol < cols && rows > 1) {   // tinted output cells
    const yTop = header ? RH : 0.0;
    ctx.rect(xs[splitCol], yTop, w - xs[splitCol], h - yTop);
    src(ctx, frameColor("green", theme), dark ? 0.10 : 0.07);
    fill(ctx);
  }
  // live input-state row
  if (activeRow >= 0 && activeRow < rows && !(header && activeRow === 0)) {
    const y0 = activeRow * RH;
    ctx.rect(0, y0, w, RH);
    src(ctx, theme.glow, 0.30);
    fill(ctx);
    ctx.rect(0.04, y0 + 0.04, 0.22, RH - 0.08);
    src(ctx, theme.wireOn);
    fill(ctx);
  }
  // grid lines
  src(ctx, lineCol);
  ctx.lineWidth = 0.05;
  for (let r = 1; r < rows; r++) {
    ctx.moveTo(0, r * RH);
    ctx.lineTo(w, r * RH);
  }
  for (let c = 1; c < cols; c++) {
    if (c === splitCol) continue;
    ctx.moveTo(xs[c], 0);
    ctx.lineTo(xs[c], h);
  }
  stroke(ctx);
  if (header && rows > 1) {   // firmer line under the header
    ctx.moveTo(0, RH);
    ctx.lineTo(w, RH);
    src(ctx, strongCol);
    ctx.lineWidth = 0.08;
    stroke(ctx);
  }
  if (splitCol > 0 && splitCol < cols) {   // double line between inputs and outputs
    const sx = xs[splitCol];
    src(ctx, strongCol);
    ctx.lineWidth = 0.06;
    for (const dx of [-0.09, 0.09]) {
      ctx.moveTo(sx + dx, 0);
      ctx.lineTo(sx + dx, h);
    }
    stroke(ctx);
  }
  // cells
  const size = 0.9;
  const inset = 0.2;
  ann.cells.forEach((row, r) => {
    const isHead = header && r === 0;
    for (let c = 0; c < cols; c++) {
      const text = c < row.length ? row[c] : "";
      if (!text) continue;
      const x0 = xs[c], cw = widths[c];
      const y0 = r * RH;
      let bold = isHead;
      let italic = false;
      const valueCell = !isHead && (ann.auto || (synth && c >= splitCol));
      const t = text.trim();
      if (valueCell && t === "1") {
        src(ctx, dark ? theme.wireOn : mix(theme.wireOn, [0, 0, 0], 0.08));
        bold = true;
      } else if (valueCell && DONT_CARE_CELLS.includes(t)) {
        src(ctx, mix(theme.fg, theme.body, 0.40));
        italic = synth;
      } else if (valueCell && t === "0") {
        src(ctx, mix(theme.fg, theme.body, 0.30));
      } else {
        src(ctx, theme.fg);
      }
      ctx.save();
      ctx.rect(x0, y0, cw, RH);
      clip(ctx);
      drawText(ctx, text, x0 + inset, y0 + RH / 2, size, {
        bold, width: Math.max(0.2, cw - 2 * inset), maxLines: 1, ellipsize: true,
        align: "center", anchorY: 0.5, italic,
      });
      ctx.restore();
    }
  });
  // "design" marker (tiny gate) just above the top-right corner, clear of
  // the header text
  if (synth) {
    gateGlyph(ctx, w - 1.0, -0.72, 0.9, 0.55, frameColor("green", theme), 0.09);
  }
  // "live" marker (circular arrow) in the header's top-right corner
  if (ann.auto && header && cols) {
    ctx.save();
    src(ctx, theme.selected, 0.9);
    ctx.lineWidth = 0.08;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    const cx = w - 0.42, cy = 0.42, rr = 0.22;
    const aEnd = -60 * Math.PI / 180;
    ctx.beginPath();
    ctx.arc(cx, cy, rr, 0.0, aEnd + 2 * Math.PI);   // ~300 degree sweep ending top-right
    stroke(ctx);
    const ax = cx + rr * Math.cos(aEnd), ay = cy + rr * Math.sin(aEnd);
    ctx.moveTo(ax - 0.14, ay - 0.06);
    ctx.lineTo(ax + 0.02, ay + 0.02);
    ctx.lineTo(ax + 0.04, ay - 0.16);
    stroke(ctx);
    ctx.restore();
  }
  // editing cell
  if (editingCell !== null && editingCell !== undefined) {
    const [er, ec] = editingCell;
    if (er >= 0 && er < rows && ec >= 0 && ec < cols) {
      ctx.rect(xs[ec] + 0.06, er * RH + 0.06, widths[ec] - 0.12, RH - 0.12);
      src(ctx, theme.selected);
      ctx.lineWidth = 0.12;
      stroke(ctx);
    }
  }
  // outer border
  ctx.rect(0.04, 0.04, w - 0.08, h - 0.08);
  if (synthError) {
    src(ctx, ERROR_RGB);
    ctx.lineWidth = 0.16;
  } else {
    src(ctx, selected ? theme.selected : mix(theme.body, theme.fg, 0.6));
    ctx.lineWidth = selected ? 0.12 : 0.08;
  }
  stroke(ctx);
  if (synthError && ann.synthInfo) {   // error message just below the table
    src(ctx, dark ? mix(ERROR_RGB, [1, 1, 1], 0.2) : ERROR_RGB);
    drawText(ctx, "⚠ " + ann.synthInfo, 0.1, h + 0.3, 0.8, {
      bold: true, width: Math.max(w, 14.0), maxLines: 3, ellipsize: true,
    });
  }
  ctx.beginPath();
  ctx.restore();
}

/** Handle at a wire bend; (x, y) in absolute grid units. */
export function drawWaypoint(ctx, x, y, theme, powered = false, active = false) {
  const col = powered ? theme.wireOn : theme.wireOff;
  ctx.save();
  ctx.beginPath();
  if (active) {
    const s = 0.5;
    ctx.rect(x - s / 2, y - s / 2, s, s);
    src(ctx, theme.background);
    ctx.fill();
    src(ctx, theme.selected);
    ctx.lineWidth = 0.08;
    stroke(ctx);
    ctx.arc(x, y, 0.1, 0, 2 * Math.PI);
    src(ctx, col);
    fill(ctx);
  } else {
    ctx.arc(x, y, 0.18, 0, 2 * Math.PI);
    src(ctx, col);
    fill(ctx);
  }
  ctx.beginPath();
  ctx.restore();
}

/** Component label in the component's local units (box [0, w] x [0, h]). */
export function drawLabel(ctx, comp, text, theme) {
  if (!text) return;
  const [w, h] = comp.size;
  const size = 0.9;
  ctx.save();
  ctx.beginPath();
  src(ctx, mix(theme.fg, theme.background, 0.15));
  if (has(SOURCE_KINDS, comp.kind)) {
    drawText(ctx, text, -0.3, h / 2, size, { bold: true, anchorX: 1.0, anchorY: 0.5 });
  } else if (comp.kind === Kind.LED) {
    drawText(ctx, text, w + 0.3, h / 2, size, { bold: true, anchorX: 0.0, anchorY: 0.5 });
  } else {
    drawText(ctx, text, w / 2, -0.15, size, { anchorX: 0.5, anchorY: 1.0 });
  }
  ctx.restore();
}

/** Palette icons for the annotation tools, drawn in a 10 x 8 design box. */
function drawAnnotationIcon(ctx, name, theme, width, height) {
  const bw = 10.0, bh = 8.0;
  const pad = 0.08;
  const scale = Math.min(width * (1 - 2 * pad) / bw, height * (1 - 2 * pad) / bh);
  if (scale <= 0) return;
  ctx.save();
  ctx.translate((width - bw * scale) / 2, (height - bh * scale) / 2);
  ctx.scale(scale, scale);
  const lw = Math.max(0.35, 1.3 / scale);
  ctx.beginPath();
  ctx.lineCap = "round";
  if (name === "FRAME") {
    const col = frameColor("yellow", theme);
    roundedRect(ctx, 0.5, 0.8, 9, 6.4, 0.8);
    src(ctx, col, 0.18);
    fill(ctx);
    ctx.save();
    ctx.rect(0.5, 0.8, 9, 2.0);
    clip(ctx);
    roundedRect(ctx, 0.5, 0.8, 9, 6.4, 0.8);
    src(ctx, col, 0.55);
    fill(ctx);
    ctx.restore();
    roundedRect(ctx, 0.5, 0.8, 9, 6.4, 0.8);
    src(ctx, col);
    ctx.lineWidth = lw;
    stroke(ctx);
    src(ctx, theme.fg);
    ctx.moveTo(1.6, 1.8);
    ctx.lineTo(5.0, 1.8);
    stroke(ctx);
    src(ctx, theme.fg, 0.45);
    for (const [yy, x1] of [[4.0, 7.8], [5.6, 6.0]]) {
      ctx.moveTo(1.6, yy);
      ctx.lineTo(x1, yy);
    }
    stroke(ctx);
  } else if (name === "TEXT") {
    src(ctx, theme.fg);
    drawText(ctx, "T", 3.2, 4.0, 7.0, { bold: true, anchorX: 0.5, anchorY: 0.5 });
    ctx.lineWidth = lw;
    src(ctx, theme.fg, 0.5);
    for (const [yy, x1] of [[2.4, 9.3], [4.2, 9.3], [6.0, 8.0]]) {
      ctx.moveTo(6.4, yy);
      ctx.lineTo(x1, yy);
    }
    stroke(ctx);
  } else if (name === "DESIGN_TABLE") {
    // small truth table -> arrow -> gate
    const x0 = 0.3, y0 = 1.0, tw = 4.6, th = 6.0;
    const nr = 4;
    const rh = th / nr, cw = tw / 2;
    ctx.rect(x0, y0, tw, th);
    src(ctx, theme.body);
    fill(ctx);
    ctx.rect(x0, y0, tw, rh);
    src(ctx, mix(theme.body, theme.fg, 0.18));
    fill(ctx);
    for (const r of [1, 3]) {
      ctx.rect(x0 + cw + cw * 0.3, y0 + r * rh + rh * 0.25, cw * 0.4, rh * 0.5);
    }
    src(ctx, theme.wireOn);
    fill(ctx);
    src(ctx, mix(theme.body, theme.fg, 0.45));
    ctx.lineWidth = lw * 0.7;
    for (let r = 1; r < nr; r++) {
      ctx.moveTo(x0, y0 + r * rh);
      ctx.lineTo(x0 + tw, y0 + r * rh);
    }
    ctx.moveTo(x0 + cw, y0);
    ctx.lineTo(x0 + cw, y0 + th);
    stroke(ctx);
    ctx.rect(x0, y0, tw, th);
    src(ctx, theme.fg);
    ctx.lineWidth = lw;
    stroke(ctx);
    src(ctx, frameColor("green", theme));   // arrow
    ctx.lineWidth = lw;
    ctx.lineJoin = "round";
    ctx.moveTo(5.3, 4.0);
    ctx.lineTo(6.5, 4.0);
    stroke(ctx);
    ctx.moveTo(6.0, 3.4);
    ctx.lineTo(6.6, 4.0);
    ctx.lineTo(6.0, 4.6);
    stroke(ctx);
    gateGlyph(ctx, 6.7, 2.6, 3.1, 2.8, theme.fg, lw);
  } else {
    const truth = name === "TRUTH_TABLE";
    const x0 = 0.5, y0 = 0.8, tw = 9.0, th = 6.4;
    const nr = 4, nc = 3;
    const rh = th / nr, cw = tw / nc;
    ctx.rect(x0, y0, tw, th);
    src(ctx, theme.body);
    fill(ctx);
    ctx.rect(x0, y0, tw, rh);
    src(ctx, mix(theme.body, theme.fg, 0.18));
    fill(ctx);
    if (truth) {   // highlighted active row + "1" cells
      ctx.rect(x0, y0 + 2 * rh, tw, rh);
      src(ctx, theme.glow, 0.45);
      fill(ctx);
      for (const [r, c] of [[2, 0], [2, 2], [3, 1]]) {
        ctx.rect(x0 + c * cw + cw * 0.3, y0 + r * rh + rh * 0.25, cw * 0.4, rh * 0.5);
      }
      src(ctx, theme.wireOn);
      fill(ctx);
    }
    src(ctx, mix(theme.body, theme.fg, 0.45));
    ctx.lineWidth = lw * 0.7;
    for (let r = 1; r < nr; r++) {
      ctx.moveTo(x0, y0 + r * rh);
      ctx.lineTo(x0 + tw, y0 + r * rh);
    }
    for (let c = 1; c < nc; c++) {
      if (truth && c === 2) continue;
      ctx.moveTo(x0 + c * cw, y0);
      ctx.lineTo(x0 + c * cw, y0 + th);
    }
    stroke(ctx);
    if (truth) {   // double line before the output column
      src(ctx, theme.fg);
      ctx.lineWidth = lw * 0.6;
      for (const dx of [-0.3, 0.3]) {
        ctx.moveTo(x0 + 2 * cw + dx, y0);
        ctx.lineTo(x0 + 2 * cw + dx, y0 + th);
      }
      stroke(ctx);
    }
    ctx.rect(x0, y0, tw, th);
    src(ctx, theme.fg);
    ctx.lineWidth = lw;
    stroke(ctx);
  }
  ctx.beginPath();
  ctx.restore();
}
