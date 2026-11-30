// Scripted smoke test of the browser UI: builds the app into #host and drives
// it with synthetic pointer / keyboard events.  Runs synchronously so the
// result is ready before the load event (headless screenshots).
import { createApp, memoryStorage } from "../js/app.js";
import { Kind, Circuit } from "../js/model.js";

const logEl = document.getElementById("log");
const banner = document.getElementById("banner");
const results = [];

function log(msg, cls = "") {
  const line = document.createElement("div");
  line.textContent = msg;
  if (cls) line.className = cls;
  logEl.append(line);
}

function check(name, cond, detail = "") {
  results.push({ name, ok: !!cond });
  log(`${cond ? "✔" : "✘"} ${name}${!cond && detail ? `  — ${detail}` : ""}`, cond ? "ok" : "bad");
  return !!cond;
}

const theme = new URLSearchParams(location.search).get("theme") || "light";
const storage = memoryStorage();
const downloads = [];
const app = createApp(document.getElementById("host"), { storage, theme, setTitle: false,
  download: (name, json) => downloads.push({ name, json }) });
const cv = app.canvas;
const canvasEl = cv.canvas;

// ---- event helpers ----------------------------------------------------------
let pid = 10;
function ptr(type, target, x, y, opts = {}) {
  const ev = new PointerEvent(type, {
    bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y,
    button: opts.button ?? 0, buttons: type === "pointerup" ? 0 : (opts.buttons ?? 1),
    pointerId: opts.pointerId ?? pid, pointerType: opts.pointerType ?? "mouse", isPrimary: true,
    altKey: !!opts.altKey, ctrlKey: !!opts.ctrlKey,
  });
  target.dispatchEvent(ev);
  return ev;
}

/** Client coordinates of a grid point (pans the view first if it is off-screen). */
function client(gx, gy) {
  let [sx, sy] = cv.toScreen(gx, gy);
  if (sx < 20 || sy < 20 || sx > cv.cssW - 20 || sy > cv.cssH - 20) {
    cv.offset = [cv.cssW / 2 - gx * cv.ppu, cv.cssH / 2 - gy * cv.ppu];
    [sx, sy] = cv.toScreen(gx, gy);
  }
  const r = canvasEl.getBoundingClientRect();
  return [r.left + sx, r.top + sy];
}

function fresh() { cv._lastPress = null; pid += 1; }   // no accidental double-clicks

function click(gx, gy, opts = {}) {
  fresh();
  const [x, y] = client(gx, gy);
  ptr("pointerdown", canvasEl, x, y, opts);
  ptr("pointerup", canvasEl, x, y, opts);
}

function dblclick(gx, gy) {
  fresh();
  const [x, y] = client(gx, gy);
  for (let i = 0; i < 2; i++) {
    ptr("pointerdown", canvasEl, x, y);
    ptr("pointerup", canvasEl, x, y);
  }
  cv._lastPress = null;
}

function drag(g0, g1, steps = 5, opts = {}) {
  fresh();
  const [x0, y0] = client(...g0);
  const [x1, y1] = client(...g1);
  ptr("pointerdown", canvasEl, x0, y0, opts);
  for (let i = 1; i <= steps; i++) {
    ptr("pointermove", canvasEl, x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps, opts);
  }
  ptr("pointerup", canvasEl, x1, y1, opts);
}

function key(k, opts = {}) {
  const ev = new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...opts });
  (opts.target || document.activeElement || document.body).dispatchEvent(ev);
  return ev;
}

const comps = () => [...cv.circuit.components.values()];
const ofKind = (k) => comps().filter((c) => c.kind === k);
const center = (item) => [item.x + item.size[0] / 2, item.y + item.size[1] / 2];
const popover = () => app.root.querySelector(".popover:not([hidden])");
const menuButton = (label) => [...(popover()?.querySelectorAll("button") || [])]
  .find((b) => b.textContent.trim() === label);

function step(name, fn) {
  try { fn(); } catch (err) {
    console.error(err);
    check(`${name} (threw)`, false, String(err && err.stack ? err.stack.split("\n")[0] : err));
  }
}

// ---- tests --------------------------------------------------------------------
step("demo circuit", () => {
  const c = cv.circuit;
  check("first visit shows the demo circuit (7 parts, 5 wires, 2 notes)",
    c.components.size === 7 && c.wires.length === 5 && c.annotations.size === 2,
    `${c.components.size}/${c.wires.length}/${c.annotations.size}`);
  check("status bar shows counts", /7 components · 5 wires · 2 notes/.test(app.root.querySelector(".statusbar").textContent));
  check("palette icons drawn", app.root.querySelectorAll("canvas.palette-icon").length === 16);
});

step("new circuit", () => {
  app.newCircuit();
  check("New clears the circuit", cv.circuit.components.size === 0 && cv.circuit.annotations.size === 0);
});

let sw, led, btn, led2, gate;
step("add parts", () => {
  app.root.querySelector('.palette-item[data-value="SWITCH"]').click();
  sw = ofKind(Kind.SWITCH)[0];
  check("palette click adds a Switch", !!sw);

  // drag the LED from the palette onto the canvas
  const pb = app.root.querySelector('.palette-item[data-value="LED"]');
  const br = pb.getBoundingClientRect();
  const [tx, ty] = client(30, 10);
  pid += 1;
  ptr("pointerdown", pb, br.left + 20, br.top + 15);
  ptr("pointermove", pb, br.left + 60, br.top + 20);
  ptr("pointermove", pb, tx, ty);
  ptr("pointerup", pb, tx, ty);
  pb.click();   // the click after a drag must not add a second LED
  led = ofKind(Kind.LED)[0];
  check("palette drag-and-drop adds an LED where dropped",
    ofKind(Kind.LED).length === 1 && Math.abs(center(led)[0] - 30) <= 2 && Math.abs(center(led)[1] - 10) <= 2,
    led ? `at ${led.x},${led.y}` : "no LED");
  check("no drag ghost left behind", !document.querySelector(".drag-ghost"));

  // place parts deterministically for the wiring tests
  sw.x = 4; sw.y = 4;
  led.x = 20; led.y = 4;
  cv.changed();
});

step("wiring", () => {
  drag(sw.absOutputPin(0), led.absInputPin(0));
  check("dragging output → input creates a wire", cv.circuit.wires.length === 1 &&
    cv.circuit.wires[0].src === sw.id && cv.circuit.wires[0].dst === led.id);
  check("LED is off while the switch is off", !led.state);
  click(...center(sw));
  check("clicking the switch toggles it on", sw.state === true);
  check("the LED lights up", led.state === true);
  check("wire glow animation runs while powered", cv._animRunning === true);
});

step("move component", () => {
  const x0 = led.x;
  drag(center(led), [center(led)[0] + 4, center(led)[1]]);
  check("dragging a component moves it (snapped)", led.x === x0 + 4 && Number.isInteger(led.x), `x=${led.x}`);
  check("still connected after the move", cv.circuit.wires.length === 1 && led.state === true);
});

step("push button", () => {
  btn = cv.addComponent(Kind.BUTTON, [4, 12]);
  led2 = cv.addComponent(Kind.LED, [20, 12]);
  drag(btn.absOutputPin(0), led2.absInputPin(0));
  fresh();
  const [x, y] = client(...center(btn));
  ptr("pointerdown", canvasEl, x, y);
  check("holding the push button lights its LED", btn.state === true && led2.state === true);
  ptr("pointerup", canvasEl, x, y);
  check("releasing it turns the LED off", btn.state === false && led2.state === false);
});

step("waypoints", () => {
  const wire = cv.circuit.wires.find((w) => w.dst === led.id);
  const a = sw.absOutputPin(0), b = led.absInputPin(0);
  const m = [Math.round((a[0] + b[0]) / 2), a[1]];
  dblclick(...m);
  check("double-click on a wire adds a waypoint", wire.waypoints.length === 1, JSON.stringify(wire.waypoints));
  const wp = wire.waypoints[0].slice();
  drag(wp, [wp[0], wp[1] + 3]);
  check("dragging a waypoint re-routes the wire", wire.waypoints[0][1] === wp[1] + 3,
    JSON.stringify(wire.waypoints));
  check("wire stays powered via the waypoint", led.state === true);
  dblclick(...wire.waypoints[0]);
  check("double-click on a waypoint removes it", wire.waypoints.length === 0);
});

step("gate + context menu", () => {
  gate = cv.addComponent(Kind.AND, [10, 20]);
  fresh();
  const [x, y] = client(...center(gate));
  canvasEl.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 2 }));
  check("right-click opens a context menu", !!popover() && !!menuButton("Delete component"));
  const plus = popover().querySelector('.stepper-btn[aria-label="increase"]');
  plus.click();
  check("menu Inputs stepper sets the gate to 3 inputs", gate.nInputs === 3 && gate.inputCount === 3);
  menuButton("Label…").click();
  const entry = popover() && popover().querySelector("input.pop-entry");
  check("Label… opens the label editor", !!entry);
  entry.value = "G1";
  entry.dispatchEvent(new Event("input", { bubbles: true }));
  key("Enter", { target: entry });
  check("label is applied and editor closed", gate.label === "G1" && !popover());
});

step("selection + delete key", () => {
  click(...center(gate));
  check("clicking selects the gate", cv.selection && cv.selection.type === "comp" && cv.selection.id === gate.id);
  canvasEl.focus();
  key("Delete", { target: canvasEl });
  check("Delete removes the selection", !cv.circuit.components.has(gate.id));
});

step("escape cancels wire drag", () => {
  fresh();
  const [x, y] = client(...btn.absOutputPin(0));
  ptr("pointerdown", canvasEl, x, y);
  ptr("pointermove", canvasEl, x + 60, y + 30);
  check("rubber-band wire is active", !!cv.wireDrag);
  key("Escape", { target: canvasEl });
  ptr("pointerup", canvasEl, x + 60, y + 30);
  check("Escape cancels it", !cv.wireDrag && cv.circuit.wires.length === 2);
});

step("re-route by dragging off an input", () => {
  const before = cv.circuit.wires.length;
  drag(led2.absInputPin(0), [led2.absInputPin(0)[0] - 3, led2.absInputPin(0)[1] + 6]);
  check("dragging a wire off its input disconnects it", cv.circuit.wires.length === before - 1);
});

step("zoom + pan", () => {
  const p0 = cv.ppu;
  const r = canvasEl.getBoundingClientRect();
  canvasEl.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, deltaY: -100, ctrlKey: true,
    clientX: r.left + 200, clientY: r.top + 200 }));
  check("Ctrl+wheel zooms in", cv.ppu > p0, `${p0} → ${cv.ppu}`);
  const o0 = cv.offset.slice();
  canvasEl.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, deltaY: 50, deltaX: 0,
    clientX: r.left + 200, clientY: r.top + 200 }));
  check("wheel pans", cv.offset[1] === o0[1] - 50);
  cv.zoomTo(16);
});

step("touch", () => {
  const p0 = cv.ppu;
  const r = canvasEl.getBoundingClientRect();
  const cx = r.left + 300, cy = r.top + 250;
  const t = { pointerType: "touch" };
  ptr("pointerdown", canvasEl, cx - 40, cy, { ...t, pointerId: 101 });
  ptr("pointerdown", canvasEl, cx + 40, cy, { ...t, pointerId: 102 });
  ptr("pointermove", canvasEl, cx - 80, cy, { ...t, pointerId: 101 });
  ptr("pointermove", canvasEl, cx + 80, cy, { ...t, pointerId: 102 });
  ptr("pointerup", canvasEl, cx - 80, cy, { ...t, pointerId: 101 });
  ptr("pointerup", canvasEl, cx + 80, cy, { ...t, pointerId: 102 });
  check("two-finger pinch zooms", Math.abs(cv.ppu - Math.min(48, p0 * 2)) < 0.01, `${p0} → ${cv.ppu}`);
  cv.zoomTo(16);
  const before = sw.state;
  click(...center(sw), { pointerType: "touch", pointerId: 103 });
  check("tap toggles a switch", sw.state === !before);
  canvasEl.dispatchEvent(new PointerEvent("pointermove", { clientX: r.left + 5, clientY: r.top + 5, pointerType: "mouse", pointerId: 1 }));
});

step("style switch", () => {
  const eu = [...app.root.querySelectorAll(".style-switch button")].find((b) => b.textContent.startsWith("EU"));
  eu.click();
  check("EU (IEC) style selected and saved", cv.symbolStyle === "EU" &&
    JSON.parse(storage.getItem("logicsim.settings")).style === "EU");
});

let table;
step("design table", () => {
  app.newCircuit();
  cv.offset = [16, 16];
  app.root.querySelector('.palette-item[data-value="DESIGN_TABLE"]').click();
  check("Design Table asks for inputs/outputs", !!popover() && !!popover().querySelector(".stepper"));
  [...popover().querySelectorAll("button")].find((b) => b.textContent === "Create").click();
  table = [...cv.circuit.annotations.values()].find((a) => a.synth);
  check("Create adds a design table", !!table && table.splitCol === 2 && table.rows === 5);
  check("its circuit is built (2 switches + LED)", ofKind(Kind.SWITCH).length === 2 && ofKind(Kind.LED).length === 1);
  // click the output cell of row A=1,B=1 (row 4, col 2)
  const [cx, cy, cw, ch] = table.cellRect(4, 2);
  click(cx + cw / 2, cy + ch / 2);
  check("clicking an output cell cycles 0 → 1", table.cells[4][2] === "1", table.cells[4][2]);
  check("the circuit is rebuilt with an AND gate", ofKind(Kind.AND).length === 1);
  const toast = app.root.querySelector(".toast");
  check("toast shows the expression", !toast.hidden && /^Built: /.test(toast.textContent), toast.textContent);
  const sws = table.generated.map((i) => cv.circuit.components.get(i)).filter((c) => c && c.kind === Kind.SWITCH);
  const out = table.generated.map((i) => cv.circuit.components.get(i)).find((c) => c && c.kind === Kind.LED);
  for (const s of sws) click(...center(s));
  check("switching both generated inputs on lights the output", out && out.state === true);
  check("the matching table row is highlighted", cv.synthActiveRow(table) === 4);
  click(cx + cw / 2, cy + ch / 2);
  check("second click cycles 1 → x", table.cells[4][2] === "x");
  click(cx + cw / 2, cy + ch / 2);
  check("third click cycles x → 0", table.cells[4][2] === "0");
  // right-click menu of the design table
  fresh();
  const [mx, my] = client(cx + cw / 2, cy + ch / 2);
  canvasEl.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: mx, clientY: my, button: 2 }));
  check("design table menu has Rebuild / Detach / delete options",
    !!menuButton("Rebuild circuit") && !!menuButton("Detach circuit (stop updating)") &&
    !!menuButton("Delete table and circuit") && !!menuButton("Delete table only"));
  const plus = popover().querySelectorAll('.stepper-btn[aria-label="increase"]')[1];
  plus.click();
  check("Outputs stepper resizes the table to 2 outputs", table.cols === 4 && ofKind(Kind.LED).length === 2);
  cv.closePopover();
});

step("table cell editor", () => {
  const [hx, hy, hw, hh] = table.cellRect(0, 0);
  dblclick(hx + hw / 2, hy + hh / 2);
  const input = app.root.querySelector(".cell-editor");
  check("double-click on a cell opens the in-place editor", !input.hidden && document.activeElement === input);
  input.value = "Q";
  key("Enter", { target: input });
  check("Enter commits and moves down", table.cells[0][0] === "Q" && cv.editingCell && cv.editingCell[1] === 1);
  key("Escape", { target: input });
  check("Escape closes the editor", input.hidden && !cv.editingCell);
  const sw0 = table.generated.map((i) => cv.circuit.components.get(i)).find((c) => c && c.kind === Kind.SWITCH);
  check("header name becomes the switch label", sw0 && sw0.label === "Q");
});

step("comment frame moves with contents", () => {
  const f = cv.addAnnotation("FRAME", [60, 60]);
  const part = cv.addComponent(Kind.NOT, [f.x + 4, f.y + 4]);
  const x0 = f.x, px0 = part.x;
  drag([f.x + 3, f.y + 1], [f.x + 9, f.y + 1]);
  check("dragging the title bar moves the frame and its contents",
    f.x === x0 + 6 && part.x === px0 + 6, `frame ${x0}→${f.x}, part ${px0}→${part.x}`);
});

step("save / load round trip", () => {
  const json = cv.circuit.toJson();
  const before = { n: cv.circuit.components.size, w: cv.circuit.wires.length, a: cv.circuit.annotations.size };
  app.flushAutosave();
  const saved = JSON.parse(storage.getItem("logicsim.autosave"));
  check("autosave stores the circuit", saved && saved.json === json);
  app.newCircuit();
  check("cleared", cv.circuit.components.size === 0);
  check("loadText restores the circuit", app.loadText(json, "test.json") &&
    cv.circuit.components.size === before.n && cv.circuit.wires.length === before.w &&
    cv.circuit.annotations.size === before.a);
  check("round trip is lossless", cv.circuit.toJson() === json);
  check("re-loaded design table is still live",
    [...cv.circuit.annotations.values()].some((a) => a.synth && a.generated.length > 0));
  check("bad JSON shows an error instead of throwing", app.loadText("{nope", "bad.json") === false &&
    /Could not open/.test(app.root.querySelector(".toast").textContent));
  // restore from autosave into a second app instance
  const host2 = document.createElement("div");
  host2.style.cssText = "position:absolute;left:-3000px;top:0;width:600px;height:400px";
  document.body.append(host2);
  const app2 = createApp(host2, { storage, theme, setTitle: false });
  check("a new page load restores the autosaved circuit", app2.canvas.circuit.toJson() === json);
  app2.destroy();
  host2.remove();
  check("Circuit.fromJson available", typeof Circuit.fromJson === "function");
});

step("keyboard shortcuts", () => {
  const ev = key("s", { ctrlKey: true, target: document.body });
  check("Ctrl+S is handled (preventDefault) and saves .json", ev.defaultPrevented &&
    downloads.length === 1 && downloads[0].name === "test.json" && downloads[0].json === cv.circuit.toJson());
});

// ---- result ------------------------------------------------------------------------
const failed = results.filter((r) => !r.ok).length;
banner.className = failed ? "fail" : "pass";
banner.innerHTML = "";
banner.append(failed ? "FAIL" : "PASS");
const small = document.createElement("small");
small.textContent = `${results.length - failed}/${results.length} checks passed · theme ${theme}`;
banner.append(small);
if (failed) {   // repeat the failures at the top of the log
  const head = document.createElement("div");
  head.className = "bad";
  head.textContent = `FAILED: ${results.filter((r) => !r.ok).map((r) => r.name).join(" | ")}\n\n`;
  logEl.prepend(head);
}
document.title = `${failed ? "FAIL" : "PASS"} — app smoke test`;
window.smokeResult = { failed, total: results.length, results };
