// Geometry helpers (pure functions, no DOM): wire routing, hit distances,
// snapping and the demo circuit.  Port of the helpers at the top of
// logicsim/app.py.  Points are [x, y] arrays in grid units.
import { Circuit, Kind } from "./model.js";

export function mid(a, b) {
  if (Number.isInteger(a) && Number.isInteger(b)) return Math.floor((a + b) / 2);
  return (a + b) / 2;
}

export const ptEq = (a, b) => a[0] === b[0] && a[1] === b[1];

/** [x, y, w, h] of a component or annotation. */
export function itemBox(item) {
  const [w, h] = item.size;
  return [item.x, item.y, w, h];
}

function laneClear(lane, xa, xb, obstacles) {
  const lo = Math.min(xa, xb), hi = Math.max(xa, xb);
  for (const [bx, by, bw, bh] of obstacles) {
    if (by - 0.5 <= lane && lane <= by + bh + 0.5 && bx < hi && lo < bx + bw) return false;
  }
  return true;
}

/** Orthogonal route from output pin `src` to input pin `dst` (see app.py route_wire). */
export function routeWire(src, dst, srcBox = null, dstBox = null, obstacles = []) {
  const [sx, sy] = src;
  const [dx, dy] = dst;
  let pts;
  if (dx > sx) {
    if (sy === dy) pts = [[sx, sy], [dx, dy]];
    else {
      const mx = mid(sx, dx);
      pts = [[sx, sy], [mx, sy], [mx, dy], [dx, dy]];
    }
  } else {
    const x1 = sx + 1, x2 = dx - 1;
    const [sTop, sBot] = srcBox ? [srcBox[1], srcBox[1] + srcBox[3]] : [sy, sy];
    const [dTop, dBot] = dstBox ? [dstBox[1], dstBox[1] + dstBox[3]] : [dy, dy];
    let lane;
    if (dTop >= sBot + 2) lane = mid(sBot, dTop);
    else if (sTop >= dBot + 2) lane = mid(dBot, sTop);
    else lane = Math.max(sBot, dBot) + 1;
    const blockers = [...obstacles, ...[srcBox, dstBox].filter(Boolean)];
    if (!laneClear(lane, x1, x2, blockers)) {
      for (let delta = 1; delta < 60; delta++) {
        const found = [lane + delta, lane - delta].find((c) => laneClear(c, x1, x2, blockers));
        if (found !== undefined) { lane = found; break; }
      }
    }
    pts = [[sx, sy], [x1, sy], [x1, lane], [x2, lane], [x2, dy], [dx, dy]];
  }
  const out = [pts[0]];
  for (const p of pts.slice(1)) if (!ptEq(p, out[out.length - 1])) out.push(p);
  if (out.length === 1) out.push(out[0]);
  return out;
}

/** Route through the wire's waypoints; returns {points, legs} (see app.py route_via). */
export function routeVia(src, dst, waypoints = [], srcBox = null, dstBox = null, obstacles = []) {
  if (!waypoints || waypoints.length === 0) {
    const pts = routeWire(src, dst, srcBox, dstBox, obstacles);
    return { points: pts, legs: new Array(pts.length - 1).fill(0) };
  }
  const pts = [[src[0], src[1]]];
  const legs = [];
  const add = (p, leg) => {
    if (!ptEq(p, pts[pts.length - 1])) { pts.push(p); legs.push(leg); }
  };
  const [sx, sy] = src;
  const [wx, wy] = waypoints[0];
  if (wx > sx) add([wx, sy], 0);
  else { add([sx + 1, sy], 0); add([sx + 1, wy], 0); }
  add([wx, wy], 0);
  for (let k = 1; k < waypoints.length; k++) {
    const [ax, ay] = waypoints[k - 1], [bx, by] = waypoints[k];
    add([bx, ay], k);
    add([bx, by], k);
  }
  const last = routeWire(waypoints[waypoints.length - 1], dst, null, dstBox, obstacles);
  for (const p of last.slice(1)) add(p, waypoints.length);
  if (pts.length === 1) { pts.push(pts[0]); legs.push(0); }
  return { points: pts, legs };
}

export function segDistance(px, py, ax, ay, bx, by) {
  const vx = bx - ax, vy = by - ay;
  const len2 = vx * vx + vy * vy;
  const t = len2 === 0 ? 0 : Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / len2));
  return Math.hypot(px - (ax + t * vx), py - (ay + t * vy));
}

export function boxesOverlap(a, b, mx, my) {
  const [ax, ay, aw, ah] = a, [bx, by, bw, bh] = b;
  return ax < bx + bw + mx && bx < ax + aw + mx && ay < by + bh + my && by < ay + ah + my;
}

/** Python-style round (half to even) so snapping matches the desktop app. */
export function pyRound(v) {
  const f = Math.floor(v), diff = v - f;
  if (diff > 0.5) return f + 1;
  if (diff < 0.5) return f;
  return f % 2 === 0 ? f : f + 1;
}

export function snapValue(v, step) {
  step = Math.max(1, Math.trunc(step));
  return pyRound(v / step) * step;
}

/** Same demo as make_demo_circuit() in app.py. */
export function makeDemoCircuit() {
  const c = new Circuit();
  const s1 = c.add(Kind.SWITCH, 4, 4);
  const s2 = c.add(Kind.SWITCH, 4, 6);
  const gate = c.add(Kind.AND, 14, 4);
  const led1 = c.add(Kind.LED, 24, 5);
  c.connect(s1.id, 0, gate.id, 0);
  c.connect(s2.id, 0, gate.id, 1);
  c.connect(gate.id, 0, led1.id, 0);
  const btn = c.add(Kind.BUTTON, 4, 16);
  const inv = c.add(Kind.NOT, 14, 16);
  const led2 = c.add(Kind.LED, 24, 16);
  c.connect(btn.id, 0, inv.id, 0);
  c.connect(inv.id, 0, led2.id, 0);
  c.addFrame(0, 0, 32, 10, "AND demo\nThe lamp lights only while both switches are on.", "blue");
  c.addTruthTable(36, 0);
  return c;
}
