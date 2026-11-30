// Visual test gallery for ../js/symbols.js. Renders the shared spec in
// symbols_gallery.js twice: light theme on top, dark theme below. The same
// spec is rendered by a pycairo reference script for side-by-side comparison.
import {
  LIGHT_THEME, DARK_THEME, rgba, drawComponent, drawLabel, drawWire, drawWaypoint,
  drawPinHighlight, drawFrame, drawTextbox, drawTable, drawPaletteIcon,
} from "../js/symbols.js";
import { Component, Annotation } from "../js/model.js";
import { GALLERY } from "./symbols_gallery.js";

// Real model classes (positional args follow the Python dataclass order).
function makeComp(d) {
  return new Component(0, d.kind, d.x, d.y, d.n, d.state, d.outputs, d.label);
}

function makeAnn(d, kind) {
  return new Annotation(0, kind, d.x, d.y, d.w ?? 16, d.h ?? 10, d.text ?? "",
                        d.color ?? "yellow", d.fontSize ?? 1.0, d.cells ?? null,
                        d.colWidths ?? null, d.header ?? true, d.auto ?? false,
                        d.splitCol ?? 0, d.activeRow ?? -1, d.synth ?? false, null, null,
                        d.synthInfo ?? "", d.synthOk ?? true);
}

function render(ctx, theme, ppu) {
  const W = GALLERY.width;
  ctx.fillStyle = rgba(theme.background);
  ctx.fillRect(0, 0, W, GALLERY.panelH * ppu);
  for (const it of GALLERY.items) {
    ctx.save();
    if (it.type === "icon") {
      ctx.translate(it.x * ppu, it.y * ppu);
      drawPaletteIcon(ctx, it.kind, it.style, theme, it.w, it.h);
      ctx.restore();
      continue;
    }
    ctx.scale(ppu, ppu);
    switch (it.type) {
      case "comp": {
        const c = makeComp(it);
        ctx.translate(c.x, c.y);
        drawComponent(ctx, c, it.style, theme, it.inputs, it.selected, it.pressed);
        drawLabel(ctx, c, it.label, theme);
        break;
      }
      case "wire":
        drawWire(ctx, it.points, it.powered, theme, it.selected, it.time);
        break;
      case "waypoint":
        drawWaypoint(ctx, it.x, it.y, theme, it.powered, it.active);
        break;
      case "pin":
        drawPinHighlight(ctx, it.x, it.y, theme);
        break;
      case "frame": {
        const a = makeAnn(it, "FRAME");
        ctx.translate(a.x, a.y);
        drawFrame(ctx, a, theme, it.selected);
        break;
      }
      case "text": {
        const a = makeAnn(it, "TEXT");
        ctx.translate(a.x, a.y);
        drawTextbox(ctx, a, theme, it.selected);
        break;
      }
      case "table": {
        const a = makeAnn(it, "TABLE");
        ctx.translate(a.x, a.y);
        drawTable(ctx, a, theme, it.selected, it.editing);
        break;
      }
      default:
        break;
    }
    ctx.restore();
  }
}

const canvas = document.getElementById("c");
canvas.width = GALLERY.width;
canvas.height = GALLERY.height;
const ctx = canvas.getContext("2d");
const ph = GALLERY.panelH * GALLERY.ppu;
render(ctx, LIGHT_THEME, GALLERY.ppu);
ctx.save();
ctx.translate(0, ph);
render(ctx, DARK_THEME, GALLERY.ppu);
ctx.restore();
document.title = "Symbols Preview";
