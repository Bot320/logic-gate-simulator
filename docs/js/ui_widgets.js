// Tiny DOM helpers and an anchored popover (the web counterpart of the
// Gtk.Popover / libadwaita widgets used by logicsim/app.py).

/** el("div", {class: "x", onclick: fn}, child, "text", ...) */
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (k === "class") node.className = v;
    else if (k === "style" && typeof v === "object") {
      for (const [prop, val] of Object.entries(v)) node.style.setProperty(prop, val);
    }
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k in node && typeof v !== "string") node[k] = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

export const SVG_NS = "http://www.w3.org/2000/svg";

/** Inline symbolic icon from a path list (24x24 viewbox, stroked). */
export function icon(name) {
  const paths = ICONS[name] || [];
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  for (const d of paths) {
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d);
    svg.append(p);
  }
  return svg;
}

const ICONS = {
  grid: ["M4 4h16v16H4z", "M9.33 4v16", "M14.67 4v16", "M4 9.33h16", "M4 14.67h16"],
  help: ["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z", "M9.5 9.2a2.6 2.6 0 0 1 5 .9c0 1.8-2.5 2.3-2.5 3.9",
    "M12 17.2v.1"],
  menu: ["M4 7h16", "M4 12h16", "M4 17h16"],
  new: ["M6 3h8l4 4v14H6z", "M14 3v4h4", "M12 11v6", "M9 14h6"],
  open: ["M3 7V5.5A1.5 1.5 0 0 1 4.5 4H9l2 2h8.5A1.5 1.5 0 0 1 21 7.5V8", "M3 8h18l-2 11H5z"],
  save: ["M12 4v11", "M7.5 10.5 12 15l4.5-4.5", "M5 19h14"],
  close: ["M6 6l12 12", "M18 6 6 18"],
};

/** Labelled numeric stepper ("SpinButton"): returns {node, input, get, set}. */
export function stepper({ min, max, step = 1, digits = 0, value, onChange, onEnter, label }) {
  const clamp = (v) => Math.max(min, Math.min(max, v));
  const fmt = (v) => v.toFixed(digits);
  const input = el("input", {
    type: "text", inputmode: digits ? "decimal" : "numeric", class: "stepper-value",
    value: fmt(clamp(value)), "aria-label": label || "value", autocomplete: "off",
  });
  let current = clamp(value);
  const set = (v, notify = true) => {
    v = clamp(Math.round(v / step) * step);
    v = Number(v.toFixed(digits));
    input.value = fmt(v);
    if (v !== current) {
      current = v;
      if (notify && onChange) onChange(v);
    }
  };
  const commitText = () => {
    const v = parseFloat(input.value.replace(",", "."));
    if (Number.isFinite(v)) set(v); else input.value = fmt(current);
  };
  input.addEventListener("change", commitText);
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowUp") { e.preventDefault(); set(current + step); }
    else if (e.key === "ArrowDown") { e.preventDefault(); set(current - step); }
    else if (e.key === "Enter") { e.preventDefault(); commitText(); if (onEnter) onEnter(current); }
  });
  const minus = el("button", { type: "button", class: "stepper-btn", "aria-label": "decrease",
    onclick: () => set(current - step) }, "−");
  const plus = el("button", { type: "button", class: "stepper-btn", "aria-label": "increase",
    onclick: () => set(current + step) }, "+");
  const node = el("div", { class: "stepper" }, minus, input, plus);
  return { node, input, get: () => current, set };
}

/** Row "label ......... widget". */
export function row(label, widget, cls = "") {
  return el("div", { class: `pop-row ${cls}` }, el("span", { class: "pop-row-label" }, label), widget);
}

/** On/off switch (Gtk.Switch look). */
export function toggleSwitch(checked, onChange, label) {
  const input = el("input", { type: "checkbox", role: "switch", class: "switch", "aria-label": label });
  input.checked = !!checked;
  input.addEventListener("change", () => onChange(input.checked));
  return input;
}

/** Linked toggle buttons; returns {node, set(value)}. */
export function segmented(options, value, onChange, cls = "") {
  const buttons = new Map();
  const node = el("div", { class: `segmented ${cls}`, role: "radiogroup" });
  const set = (v) => {
    for (const [val, b] of buttons) {
      b.classList.toggle("active", val === v);
      b.setAttribute("aria-checked", String(val === v));
    }
  };
  for (const { value: v, label, title } of options) {
    const b = el("button", { type: "button", role: "radio", title,
      onclick: () => { set(v); onChange(v); } }, label);
    buttons.set(v, b);
    node.append(b);
  }
  set(value);
  return { node, set };
}

/**
 * A popover anchored at a rectangle inside `host` (which must be
 * position:relative).  Only one is open per Popover instance.
 */
export class Popover {
  constructor(host, { onClosed } = {}) {
    this.host = host;
    this.onClosed = onClosed || null;
    this.node = el("div", { class: "popover", role: "dialog", hidden: true });
    this.node.addEventListener("pointerdown", (e) => e.stopPropagation());
    this.node.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); this.close(); }
    });
    host.append(this.node);
    this.rect = null;
    this._outside = (e) => {
      if (!this.isOpen()) return;
      if (this.node.contains(e.target)) return;
      if (this.ignore && this.ignore.contains && this.ignore.contains(e.target)) return;
      this.close();
      Popover.consumedAt = e.timeStamp;   // like GTK autohide: this press only closes
    };
    document.addEventListener("pointerdown", this._outside, true);
  }

  isOpen() { return !this.node.hidden; }

  /** rect: {x, y, w, h} in host pixel coordinates. */
  show(content, rect, { focus = null, ignore = null, cls = "" } = {}) {
    if (this.isOpen()) this.close();
    this.node.replaceChildren(content);
    this.node.className = `popover ${cls}`;
    this.node.hidden = false;
    this.ignore = ignore;
    this.place(rect);
    const target = focus || this.node.querySelector("textarea, input:not([type=checkbox]), button");
    if (target) setTimeout(() => { target.focus({ preventScroll: true }); if (target.select) target.select(); }, 0);
  }

  place(rect) {
    this.rect = rect;
    if (!this.isOpen()) return;
    const hw = this.host.clientWidth, hh = this.host.clientHeight;
    const gap = 8, margin = 6;
    this.node.style.maxHeight = "";
    const pw = this.node.offsetWidth;
    let ph = this.node.offsetHeight;
    const spaceBelow = hh - (rect.y + rect.h + gap) - margin;
    const spaceAbove = rect.y - gap - margin;
    // below if it fits (or below is roomier), else above; scroll if it fits neither
    const below = ph <= spaceBelow || spaceBelow >= spaceAbove;
    const room = Math.max(80, below ? spaceBelow : spaceAbove);
    if (ph > room) { this.node.style.maxHeight = `${room}px`; ph = room; }
    let x = rect.x + rect.w / 2 - pw / 2;
    let y = below ? rect.y + rect.h + gap : rect.y - gap - ph;
    x = Math.max(margin, Math.min(hw - pw - margin, x));
    y = Math.max(margin, Math.min(Math.max(margin, hh - ph - margin), y));
    this.node.style.left = `${Math.round(x)}px`;
    this.node.style.top = `${Math.round(y)}px`;
    this.node.dataset.side = below ? "below" : "above";
  }

  close() {
    if (!this.isOpen()) return;
    this.node.hidden = true;
    this.node.replaceChildren();
    if (this.onClosed) this.onClosed();
  }
}

/** Menu builder for context menus. */
export class Menu {
  constructor(closeFn) {
    this.node = el("div", { class: "menu", role: "menu" });
    this.closeFn = closeFn;
  }
  item(label, callback, { destructive = false, close = true } = {}) {
    const b = el("button", { type: "button", role: "menuitem",
      class: destructive ? "menu-item destructive" : "menu-item",
      onclick: () => { if (close) this.closeFn(); callback(); } }, label);
    this.node.append(b);
    return b;
  }
  separator() { this.node.append(el("div", { class: "menu-sep", role: "separator" })); }
  append(node) { this.node.append(node); return node; }
}
