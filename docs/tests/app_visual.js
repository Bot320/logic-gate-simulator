// Opens one UI state of the app for screenshot review (see app_visual.html).
import { createApp, memoryStorage } from "../js/app.js";
import { Kind } from "../js/model.js";

const q = new URLSearchParams(location.search);
const show = q.get("show") || "";
const app = createApp(document.getElementById("host"),
  { storage: memoryStorage(), theme: q.get("theme") || "light", setTitle: false, download: () => {} });
const cv = app.canvas;
const c = cv.circuit;
const comps = [...c.components.values()];
const find = (k) => comps.find((x) => x.kind === k);
const ctxAt = (gx, gy) => cv.contextMenuAt(...cv.toScreen(gx, gy));

// a powered wire + switch on, for a livelier picture
const sw = find(Kind.SWITCH);
c.toggle(sw.id);
c.toggle(comps.filter((x) => x.kind === Kind.SWITCH)[1].id);
cv.changed();

if (show === "help") app.root.querySelector('[aria-label="Help"]').click();
else if (show === "grid") app.root.querySelector('[aria-label="Grid"]').click();
else if (show === "gatemenu") { const g = find(Kind.AND); ctxAt(g.x + 3, g.y + 2); }
else if (show === "wiremenu") { ctxAt(10, 5); }
else if (show === "menu") {
  const t = [...c.annotations.values()].find((a) => a.auto);
  ctxAt(t.x + 2, t.y + 3);
} else if (show === "design" || show === "designmenu" || show === "toast") {
  app.newCircuit();
  const ann = cv.placeDesignTable(2, 1);
  for (const [r, v] of [[2, "1"], [3, "1"], [4, "x"]]) ann.setCell(r, 2, v);
  cv.rebuildSynth(ann);
  if (show === "designmenu") ctxAt(ann.x + 7, ann.y + 5);
  if (show === "design") cv.requestDesignTable();
} else if (show === "cell") {
  const t = c.addTable(4, 24, 3, 3);
  cv.changed();
  cv.openCellEditor(t, 1, 1);
} else if (show === "text") {
  const t = cv.addAnnotation("TEXT", [10, 26]);
  cv.openTextEditor(t);
} else if (show === "frame") {
  const f = [...c.annotations.values()].find((a) => a.kind === "FRAME");
  cv.openFrameEditor(f);
} else if (show === "label") {
  cv.openLabelEditor(find(Kind.AND));
} else if (show === "drawer") {
  app.setSidebar(true);
}
