"""GTK4 user interface for the logic gate simulator.

Layout: header bar (file actions, US/EU symbol style switcher, help),
a palette on the left (components and annotations), the circuit canvas
filling the rest and a status bar at the bottom.  All circuit geometry lives
in grid units (see ``model.py``); the canvas maps grid units to pixels with
``ppu`` (pixels per unit) and a pan ``offset`` (pixel position of grid origin).
"""
from __future__ import annotations

import json
import math
import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

try:
    gi.require_version("Adw", "1")
    from gi.repository import Adw  # noqa: E402
except (ValueError, ImportError):
    Adw = None

from . import symbols  # noqa: E402
from . import synth  # noqa: E402
from .model import (  # noqa: E402
    FRAME_COLORS, MAX_INPUTS, MIN_INPUTS, MULTI_INPUT_KINDS, SOURCE_KINDS,
    Annotation, AnnotationKind, Circuit, Component, Kind, Wire,
)

APP_ID = "de.local.LogicGateSimulator"
APP_TITLE = "Logic Gate Simulator"

DEFAULT_PPU = 16.0
MIN_PPU, MAX_PPU = 6.0, 48.0
PIN_HIT_RADIUS = 0.6      # grid units
WAYPOINT_HIT_RADIUS = 0.5  # grid units
CLICK_SLOP = 4.0          # pixels the pointer may move and still count as a click
ANIM_FRAME_S = 0.033      # wire pulse animation: redraw at most ~30 times a second

PALETTE = [
    (Kind.SWITCH, "Switch"),
    (Kind.BUTTON, "Push Button"),
    (Kind.LED, "LED"),
    (Kind.AND, "AND"),
    (Kind.OR, "OR"),
    (Kind.NOT, "NOT"),
    (Kind.NAND, "NAND"),
    (Kind.NOR, "NOR"),
    (Kind.XOR, "XOR"),
    (Kind.XNOR, "XNOR"),
    (Kind.BUFFER, "BUFFER"),
]
ANNOTATION_TOOLS = [
    ("FRAME", "Comment Box"),
    ("TEXT", "Text"),
    ("TABLE", "Table"),
    ("TRUTH_TABLE", "Truth Table"),
    ("DESIGN_TABLE", "Design Table"),
]
MAX_SYNTH_OUTPUTS = 8
_IN_ONE = ("1", "h", "true", "t")      # design table input cells, as synth.parse_table
_IN_ZERO = ("0", "l", "false", "f")
DEFAULT_SYNTH_SIZE = (2, 1)   # inputs, outputs of a new design table
ANNOTATION_TOOL_NAMES = {name for name, _ in ANNOTATION_TOOLS}
IO_KINDS = {Kind.SWITCH, Kind.BUTTON, Kind.LED}
FONT_SIZE_RANGE = (0.6, 4.0)
GRID_STEPS = (1, 2, 4)    # selectable snap/grid sizes in grid units
DEFAULT_GRID_STEP = 1
SETTINGS_DIR_NAME = "logic-gate-simulator"

HELP_MARKUP = """<b>Controls</b>

<b>Add</b>  click a palette entry (or drag it onto the canvas)
<b>Move</b>  drag a component (snaps to the grid)
<b>Wire</b>  drag from an output pin to an input pin
<b>Re-route</b>  drag a wire off the input pin it ends at
<b>Switch</b>  click to toggle
<b>Push button</b>  press and hold
<b>Select</b>  click a component, wire or note
<b>Delete</b>  Delete / Backspace, or right-click → Delete
<b>Inputs</b>  right-click a gate to set 2–8 inputs
<b>Label</b>  right-click a component → Label…
<b>Cancel wire</b>  Escape

<b>Wire points</b>
  double-click a wire to add a point, drag it to
  route the wire, double-click it to remove it

<b>Comment box</b>
  drag the title bar to move it with its contents,
  drag the corner grip to resize,
  double-click the title to edit text and colour

<b>Text</b>  double-click to edit, corner grip resizes
<b>Table</b>  double-click a cell to edit (Enter: down,
  Tab: right, Esc: close); right-click for rows,
  columns and widths
<b>Truth table</b>  updates live from switches/buttons
  (inputs) and LEDs (outputs)

<b>Design table</b>  truth table → circuit
  add it from the palette and pick the number of
  inputs and outputs; click an output cell to cycle
  0 → 1 → x (don't care) and the circuit (switches,
  gates, LEDs) is rebuilt next to the table at once.
  Double-click a cell to type (header names become
  the switch/LED labels). Right-click: inputs/outputs,
  rebuild, detach (keep the circuit, stop updating)
  or delete. The row of the current switch state is
  highlighted; a red border means the table is invalid.

<b>Grid</b>  everything snaps to the grid (1, 2 or 4 units,
  grid menu in the header); hold Alt while dragging
  for 1-unit steps

<b>Pan</b>  drag empty space, middle-drag, or scroll
<b>Zoom</b>  Ctrl + scroll (or pinch)

<b>Files</b>  Ctrl+N new, Ctrl+O open, Ctrl+S save,
Ctrl+Shift+S save as"""


# --------------------------------------------------------------------------
# geometry helpers (pure functions, no GTK)
# --------------------------------------------------------------------------
def _mid(a, b):
    if isinstance(a, int) and isinstance(b, int):
        return (a + b) // 2
    return (a + b) / 2


def comp_box(comp: Component) -> tuple[int, int, int, int]:
    w, h = comp.size
    return comp.x, comp.y, w, h


def ann_box(ann: Annotation) -> tuple[int, int, int, int]:
    w, h = ann.size
    return ann.x, ann.y, w, h


def _lane_clear(lane, xa, xb, obstacles) -> bool:
    lo, hi = min(xa, xb), max(xa, xb)
    for bx, by, bw, bh in obstacles:
        if by - 0.5 <= lane <= by + bh + 0.5 and bx < hi and lo < bx + bw:
            return False
    return True


def route_wire(src, dst, src_box=None, dst_box=None, obstacles=()) -> list[tuple[float, float]]:
    """Orthogonal (Manhattan) route from an output pin ``src`` to an input
    pin ``dst``.  Boxes are (x, y, w, h) of the components involved and are
    used to keep backwards wires from cutting through the parts; the
    horizontal lane of a backwards wire also avoids ``obstacles`` boxes."""
    sx, sy = src
    dx, dy = dst
    if dx > sx:
        if sy == dy:
            pts = [(sx, sy), (dx, dy)]
        else:
            mx = _mid(sx, dx)
            pts = [(sx, sy), (mx, sy), (mx, dy), (dx, dy)]
    else:
        # Destination lies left of the source: leave to the right, run along
        # a horizontal lane that avoids both components, enter from the left.
        x1, x2 = sx + 1, dx - 1
        s_top, s_bot = (src_box[1], src_box[1] + src_box[3]) if src_box else (sy, sy)
        d_top, d_bot = (dst_box[1], dst_box[1] + dst_box[3]) if dst_box else (dy, dy)
        if d_top >= s_bot + 2:
            lane = _mid(s_bot, d_top)
        elif s_top >= d_bot + 2:
            lane = _mid(d_bot, s_top)
        else:
            lane = max(s_bot, d_bot) + 1
        blockers = list(obstacles) + [b for b in (src_box, dst_box) if b]
        if not _lane_clear(lane, x1, x2, blockers):
            # search outward for the nearest free horizontal lane
            for delta in range(1, 60):
                cand = [lane + delta, lane - delta]
                found = next((c for c in cand if _lane_clear(c, x1, x2, blockers)), None)
                if found is not None:
                    lane = found
                    break
        pts = [(sx, sy), (x1, sy), (x1, lane), (x2, lane), (x2, dy), (dx, dy)]
    out = [pts[0]]
    for p in pts[1:]:
        if p != out[-1]:
            out.append(p)
    if len(out) == 1:
        out.append(out[0])
    return out


def route_via(src, dst, waypoints=(), src_box=None, dst_box=None, obstacles=()):
    """Route an output pin ``src`` through the user's ``waypoints`` (in order)
    to the input pin ``dst``.  Returns ``(points, legs)`` where ``legs[i]`` is
    the leg of segment ``points[i] -> points[i+1]``: leg k runs from the
    k-th point of [src, *waypoints, dst] to the next, so a waypoint inserted
    into leg k goes to ``waypoints`` index k.

    The wire leaves the source horizontally (stepping one unit out first if
    the first point lies behind it), runs horizontal-then-vertical between
    waypoints and approaches the destination horizontally from the left
    (the last leg uses ``route_wire``).  Without waypoints this is exactly
    ``route_wire``."""
    if not waypoints:
        pts = route_wire(src, dst, src_box, dst_box, obstacles)
        return pts, [0] * (len(pts) - 1)
    pts = [tuple(src)]
    legs: list[int] = []

    def add(p, leg):
        if p != pts[-1]:
            pts.append(p)
            legs.append(leg)

    sx, sy = src
    wx, wy = waypoints[0]
    if wx > sx:
        add((wx, sy), 0)
    else:
        add((sx + 1, sy), 0)
        add((sx + 1, wy), 0)
    add((wx, wy), 0)
    for k in range(1, len(waypoints)):
        (ax, ay), (bx, by) = waypoints[k - 1], waypoints[k]
        add((bx, ay), k)
        add((bx, by), k)
    last = route_wire(tuple(waypoints[-1]), dst, None, dst_box, obstacles)
    for p in last[1:]:
        add(p, len(waypoints))
    if len(pts) == 1:
        pts.append(pts[0])
        legs.append(0)
    return pts, legs


def _seg_distance(px, py, ax, ay, bx, by) -> float:
    vx, vy = bx - ax, by - ay
    length2 = vx * vx + vy * vy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / length2))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def _boxes_overlap(a, b, mx, my) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return (ax < bx + bw + mx and bx < ax + aw + mx and
            ay < by + bh + my and by < ay + ah + my)


def snap_value(v: float, step: int) -> int:
    """Round ``v`` to the nearest multiple of ``step`` (an int)."""
    step = max(1, int(step))
    return int(round(v / step)) * step


def make_demo_circuit() -> Circuit:
    c = Circuit()
    # pins line up so every wire is straight
    s1 = c.add(Kind.SWITCH, 4, 4)
    s2 = c.add(Kind.SWITCH, 4, 6)
    gate = c.add(Kind.AND, 14, 4)
    led1 = c.add(Kind.LED, 24, 5)
    c.connect(s1.id, 0, gate.id, 0)
    c.connect(s2.id, 0, gate.id, 1)
    c.connect(gate.id, 0, led1.id, 0)
    btn = c.add(Kind.BUTTON, 4, 16)
    inv = c.add(Kind.NOT, 14, 16)
    led2 = c.add(Kind.LED, 24, 16)
    c.connect(btn.id, 0, inv.id, 0)
    c.connect(inv.id, 0, led2.id, 0)
    c.add_frame(0, 0, 32, 10, "AND demo\nThe lamp lights only while both switches are on.",
                "blue")
    c.add_truth_table(36, 0)
    return c


# --------------------------------------------------------------------------
# scene: view state, rendering and hit testing (no widget required)
# --------------------------------------------------------------------------
class SceneView:
    """Mixin holding everything needed to render and hit-test a circuit.
    Kept free of GTK widget calls so ``draw_scene`` can render offscreen."""

    def init_scene(self, circuit: Circuit) -> None:
        self.circuit = circuit
        self.symbol_style = symbols.STYLES[0]
        self.theme = symbols.LIGHT_THEME
        self.ppu = DEFAULT_PPU
        self.offset = [DEFAULT_PPU, DEFAULT_PPU]
        # ("comp", id) | ("wire", Wire) | ("ann", id) | ("waypoint", Wire, index) | None
        self.selection = None
        self.hover_pin = None      # (gx, gy) of an output pin under the pointer
        self.hover_wire = None     # wire under the pointer (shows its waypoint handles)
        self.wire_drag = None      # active rubber-band wire, see start_wire_drag
        self.editing_cell = None   # (annotation id, row, col) while a table cell is edited
        self.anim_time = None      # animation clock (s) for wire pulses; None = static
        self.grid_step = DEFAULT_GRID_STEP   # snap/grid size in grid units
        self.snap_enabled = True   # False: 1-unit steps
        self.show_grid = True
        self.snap_bypass = False   # True while Alt is held during a drag

    # ---- coordinates ------------------------------------------------------
    def to_grid(self, px: float, py: float) -> tuple[float, float]:
        return (px - self.offset[0]) / self.ppu, (py - self.offset[1]) / self.ppu

    def to_screen(self, gx: float, gy: float) -> tuple[float, float]:
        return gx * self.ppu + self.offset[0], gy * self.ppu + self.offset[1]

    # ---- snapping ---------------------------------------------------------
    def snap_step(self) -> int:
        if not self.snap_enabled or self.snap_bypass:
            return 1
        return self.grid_step

    def snap(self, v: float) -> int:
        return snap_value(v, self.snap_step())

    def snap_point(self, gx: float, gy: float, wire: Wire | None = None) -> tuple[int, int]:
        """Snap a point to the grid; for wire waypoints, the rows/columns of
        the wire's own pins also attract (so legs can stay straight)."""
        x, y = self.snap(gx), self.snap(gy)
        if wire is not None and self.snap_step() > 1:
            src = self.circuit.components.get(wire.src)
            dst = self.circuit.components.get(wire.dst)
            pins = []
            if src is not None:
                pins.append(src.abs_output_pin(wire.src_pin))
            if dst is not None:
                pins.append(dst.abs_input_pin(wire.dst_pin))
            for px, py in pins:
                if abs(gy - py) < abs(gy - y):
                    y = py
                if abs(gx - px) < abs(gx - x):
                    x = px
        return x, y

    # ---- selection helpers -----------------------------------------------
    def selected_wire(self) -> Wire | None:
        sel = self.selection
        if sel is not None and sel[0] in ("wire", "waypoint"):
            return sel[1]
        return None

    def active_wires(self) -> list[Wire]:
        """Wires whose waypoint handles are shown (selected or hovered)."""
        return [w for w in (self.selected_wire(), self.hover_wire) if w is not None]

    # ---- hit testing ------------------------------------------------------
    def component_at(self, gx, gy) -> Component | None:
        for comp in reversed(list(self.circuit.components.values())):
            if comp.contains(gx, gy):
                return comp
        return None

    def pin_at(self, gx, gy, direction: str, exclude: int | None = None):
        """Nearest pin within the hit radius: returns (comp, index, (px, py))."""
        best, best_d = None, PIN_HIT_RADIUS
        for comp in self.circuit.components.values():
            if comp.id == exclude:
                continue
            if direction == "out":
                pins = [(i, comp.abs_output_pin(i)) for i in range(comp.output_count)]
            else:
                pins = [(i, comp.abs_input_pin(i)) for i in range(comp.input_count)]
            for i, (px, py) in pins:
                d = math.hypot(gx - px, gy - py)
                if d <= best_d:
                    best, best_d = (comp, i, (px, py)), d
        return best

    def wire_route(self, wire: Wire):
        """(points, legs) of a wire, see ``route_via``."""
        src = self.circuit.components[wire.src]
        dst = self.circuit.components[wire.dst]
        s_pt, d_pt = src.abs_output_pin(wire.src_pin), dst.abs_input_pin(wire.dst_pin)
        start_x = wire.waypoints[-1][0] if wire.waypoints else s_pt[0]
        obstacles = ()
        if d_pt[0] <= start_x:   # only backwards wires search for a free lane
            obstacles = [comp_box(c) for c in self.circuit.components.values()
                         if c.id not in (src.id, dst.id)]
        return route_via(s_pt, d_pt, wire.waypoints, comp_box(src), comp_box(dst), obstacles)

    def wire_points(self, wire: Wire):
        return self.wire_route(wire)[0]

    def wire_hit(self, gx, gy):
        """(wire, leg) of the wire segment nearest to the point, or None."""
        tol = max(0.35, 5.0 / self.ppu)
        best, best_d = None, tol
        for wire in self.circuit.wires:
            pts, legs = self.wire_route(wire)
            for i, ((ax, ay), (bx, by)) in enumerate(zip(pts, pts[1:])):
                d = _seg_distance(gx, gy, ax, ay, bx, by)
                if d <= best_d:
                    best, best_d = (wire, legs[i]), d
        return best

    def wire_at(self, gx, gy) -> Wire | None:
        hit = self.wire_hit(gx, gy)
        return hit[0] if hit else None

    def wire_into(self, comp_id: int, pin: int) -> Wire | None:
        for w in self.circuit.wires:
            if w.dst == comp_id and w.dst_pin == pin:
                return w
        return None

    def waypoint_at(self, gx, gy, wires=None):
        """(wire, index) of the nearest waypoint within the hit radius."""
        best, best_d = None, WAYPOINT_HIT_RADIUS
        for wire in (self.circuit.wires if wires is None else wires):
            if wire not in self.circuit.wires:
                continue
            for i, (px, py) in enumerate(wire.waypoints):
                d = math.hypot(gx - px, gy - py)
                if d <= best_d:
                    best, best_d = (wire, i), d
        return best

    def note_at(self, gx, gy):
        """Topmost text box or table under the point: (ann, part) with part
        "resize" (text box grip) or "body"."""
        for ann in reversed(list(self.circuit.annotations.values())):
            if ann.kind == AnnotationKind.FRAME or not ann.contains(gx, gy):
                continue
            if ann.kind == AnnotationKind.TEXT and self._on_grip(ann, gx, gy):
                return ann, "resize"
            return ann, "body"
        return None

    def frame_at(self, gx, gy):
        """Topmost comment frame under the point: (ann, part) with part
        "title", "resize" or "body"."""
        for ann in reversed(list(self.circuit.annotations.values())):
            if ann.kind != AnnotationKind.FRAME or not ann.contains(gx, gy):
                continue
            if self._on_grip(ann, gx, gy):
                return ann, "resize"
            if gy <= ann.y + symbols.FRAME_TITLE_H:
                return ann, "title"
            return ann, "body"
        return None

    def synth_output_cell(self, gx, gy):
        """(ann, row, col) if the point is on an output value cell of a design
        table (the cells a click cycles 0 → 1 → x), else None."""
        note = self.note_at(gx, gy)
        if note is None or not note[0].synth:
            return None
        ann = note[0]
        cell = ann.cell_at(gx, gy)
        if cell is None or cell[0] < 1 or cell[1] < ann.split_col:
            return None
        return ann, cell[0], cell[1]

    def synth_active_row(self, ann: Annotation) -> int:
        """Row of a design table matching the current state of the switches
        built from it (in input order), or -1."""
        comps = self.circuit.components
        switches = [comps[i] for i in ann.generated
                    if i in comps and comps[i].kind == Kind.SWITCH]
        n = ann.split_col
        if not ann.synth or n < 1 or len(switches) != n:
            return -1
        state = [bool(sw.state) for sw in switches]
        for r in range(1, ann.rows):
            cells = [(ann.cells[r][i] if i < len(ann.cells[r]) else "").strip().lower()
                     for i in range(n)]
            if all(c == "" for c in cells):
                continue
            if all(c in synth.DONT_CARE or c in (_IN_ONE if v else _IN_ZERO)
                   for c, v in zip(cells, state)):
                return r
        return -1

    @staticmethod
    def _on_grip(ann: Annotation, gx, gy) -> bool:
        w, h = ann.size
        s = symbols.RESIZE_HANDLE
        return ann.x + w - s - 0.15 <= gx <= ann.x + w + 0.15 and \
            ann.y + h - s - 0.15 <= gy <= ann.y + h + 0.15

    def find_free_spot(self, kind, view_w: float, view_h: float,
                       exclude_ann: int | None = None,
                       near: tuple[float, float] | None = None,
                       beyond_view: bool = False) -> tuple[int, int]:
        """Grid position near the centre of the visible area where a new item
        does not overlap existing ones. ``kind`` is a component ``Kind`` or an
        explicit (w, h) size (used for annotations). ``near`` (grid point)
        replaces the view centre as the preferred centre. With ``beyond_view``
        a full view falls back to a spot right of everything (else: centre)."""
        is_ann = isinstance(kind, tuple)
        w, h = kind if is_ann else Component(0, kind).size
        gx0, gy0 = self.to_grid(0, 0)
        gx1, gy1 = self.to_grid(view_w, view_h)
        cx, cy = near if near is not None else ((gx0 + gx1) / 2, (gy0 + gy1) / 2)
        cx, cy = cx - w / 2, cy - h / 2
        boxes = [comp_box(c) for c in self.circuit.components.values()]
        boxes += [ann_box(a) for a in self.circuit.annotations.values()
                  if a.id != exclude_ann and (is_ann or a.kind != AnnotationKind.FRAME)]
        step = self.snap_step()
        x_lo, y_lo = snap_value(math.ceil(gx0) + step, step), snap_value(math.ceil(gy0) + step, step)
        xs = range(x_lo, max(x_lo + 1, math.floor(gx1) - w), step)
        ys = range(y_lo, max(y_lo + 1, math.floor(gy1) - h), step)
        candidates = sorted(((x, y) for x in xs for y in ys),
                            key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
        for x, y in candidates:
            if not any(_boxes_overlap((x, y, w, h), b, 2, 1) for b in boxes):
                return x, y
        if beyond_view and boxes:
            right = max(b[0] + b[2] for b in boxes)
            return snap_value(right + 4 + step, step), self.snap(cy)
        return self.snap(cx), self.snap(cy)

    # ---- rendering --------------------------------------------------------
    def draw_scene(self, cr, width: float, height: float) -> None:
        theme = self.theme
        cr.save()
        cr.set_source_rgb(*theme.background)
        cr.paint()
        if self.show_grid:
            self._draw_grid(cr, width, height)

        cr.translate(self.offset[0], self.offset[1])
        cr.scale(self.ppu, self.ppu)
        circuit = self.circuit
        sel = self.selection
        anns = list(circuit.annotations.values())

        for ann in anns:
            if ann.kind == AnnotationKind.FRAME:
                cr.save()
                cr.translate(ann.x, ann.y)
                symbols.draw_frame(cr, ann, theme, selected=(sel == ("ann", ann.id)))
                cr.restore()

        wires = [w for w in circuit.wires
                 if w.src in circuit.components and w.dst in circuit.components]
        sel_wire = self.selected_wire()
        for wire in wires:
            symbols.draw_wire(cr, self.wire_points(wire), circuit.wire_value(wire), theme,
                              selected=(wire is sel_wire), time_s=self.anim_time)

        active = self.active_wires()
        for wire in wires:
            powered = circuit.wire_value(wire)
            is_active = any(wire is a for a in active)
            for (px, py) in wire.waypoints:
                symbols.draw_waypoint(cr, px, py, theme, powered=powered, active=is_active)

        for comp in circuit.components.values():
            cr.save()
            cr.translate(comp.x, comp.y)
            symbols.draw_component(
                cr, comp, self.symbol_style, theme, circuit.input_values(comp),
                selected=(sel == ("comp", comp.id)),
                pressed=(comp.kind == Kind.BUTTON and comp.state))
            cr.restore()

        for comp in circuit.components.values():
            text = circuit.display_label(comp)
            if text:
                cr.save()
                cr.translate(comp.x, comp.y)
                symbols.draw_label(cr, comp, text, theme)
                cr.restore()

        editing = self.editing_cell
        for ann in anns:
            if ann.kind == AnnotationKind.FRAME:
                continue
            cr.save()
            cr.translate(ann.x, ann.y)
            selected = sel == ("ann", ann.id)
            if ann.kind == AnnotationKind.TEXT:
                symbols.draw_textbox(cr, ann, theme, selected=selected)
            else:
                cell = editing[1:] if editing is not None and editing[0] == ann.id else None
                active = self.synth_active_row(ann) if ann.synth else None
                symbols.draw_table(cr, ann, theme, selected=selected, editing_cell=cell,
                                   active_row=active)
            cr.restore()

        drag = self.wire_drag
        if drag is not None:
            src = circuit.components.get(drag["src"])
            if src is not None:
                start = src.abs_output_pin(drag["pin"])
                target = drag["target"]
                detached = drag.get("detached")
                via = detached.waypoints if detached is not None else ()
                if target is not None:
                    dcomp, dpin, end = target
                    pts, _ = route_via(start, end, via, comp_box(src), comp_box(dcomp))
                else:
                    end = drag["pos"]
                    pts, _ = route_via(start, end, via, comp_box(src), None)
                symbols.draw_wire(cr, pts, bool(src.outputs[drag["pin"]]), theme, selected=True)
                for (px, py) in via:
                    symbols.draw_waypoint(cr, px, py, theme, active=True)
                symbols.draw_pin_highlight(cr, start[0], start[1], theme)
                if target is not None:
                    symbols.draw_pin_highlight(cr, end[0], end[1], theme)
        elif self.hover_pin is not None:
            symbols.draw_pin_highlight(cr, self.hover_pin[0], self.hover_pin[1], theme)
        cr.restore()

    def _draw_grid(self, cr, width, height) -> None:
        """Faint lines every ``grid_step`` units and slightly stronger major
        lines every 4 steps; the minor lines thin out when zoomed far out."""
        theme = self.theme
        minor = max(1, self.grid_step)
        while self.ppu * minor < 7:
            minor *= 2
        major = 4 * max(1, self.grid_step)
        while self.ppu * major < 28:
            major *= 2
        if major % minor:
            major = minor * 4
        bg, gc = theme.background, theme.grid
        # grid colours derived from theme.grid, pulled towards the background
        minor_rgb = tuple(b + (g - b) * 0.5 for b, g in zip(bg, gc))
        major_rgb = tuple(b + (g - b) * 1.0 for b, g in zip(bg, gc))
        major_rgb = tuple(min(1.0, max(0.0, c)) for c in major_rgb)
        gx0, gy0 = self.to_grid(0, 0)
        gx1, gy1 = self.to_grid(width, height)
        cr.save()
        cr.set_line_width(1.0)
        for step, rgb, only_major in ((minor, minor_rgb, False), (major, major_rgb, True)):
            cr.set_source_rgb(*rgb)
            gx = math.floor(gx0 / step) * step
            while gx <= gx1:
                if only_major or gx % major:
                    px = round(gx * self.ppu + self.offset[0]) + 0.5
                    cr.move_to(px, 0)
                    cr.line_to(px, height)
                gx += step
            gy = math.floor(gy0 / step) * step
            while gy <= gy1:
                if only_major or gy % major:
                    py = round(gy * self.ppu + self.offset[1]) + 0.5
                    cr.move_to(0, py)
                    cr.line_to(width, py)
                gy += step
            cr.stroke()
        cr.restore()


# --------------------------------------------------------------------------
# small widget helpers
# --------------------------------------------------------------------------
def _margins(widget, m: int = 6) -> None:
    for side in ("top", "bottom", "start", "end"):
        getattr(widget, f"set_margin_{side}")(m)


def _is_text_input(widget) -> bool:
    """True if ``widget`` (a focus widget) is something you type into."""
    return isinstance(widget, (Gtk.Editable, Gtk.TextView))


# --------------------------------------------------------------------------
# canvas widget
# --------------------------------------------------------------------------
class CircuitCanvas(Gtk.DrawingArea, SceneView):
    def __init__(self, circuit: Circuit):
        Gtk.DrawingArea.__init__(self)
        self.init_scene(circuit)
        self.on_changed = None         # callback(), set by the window
        self.on_synth_built = None     # callback(ann) after a design table (re)build
        self._last_cycle = None        # (ann id, row, col, old text) of the last click-cycle
        # None | "pan" | "move" | "wire" | "waypoint" | "ann_move" | "frame_move" | "resize"
        self._mode = None
        self._press = (0.0, 0.0)
        self._moved = False
        self._pan_start = (0.0, 0.0)
        self._move_id = None
        self._move_start = (0, 0)
        self._drag_ann = None          # annotation id moved/resized by the pointer
        self._frame_contents = None    # items_in_frame() captured at drag start
        self._drag_wp = None           # (wire, index) of a dragged waypoint
        self._button_down = None       # id of a BUTTON held by the pointer
        self._pointer = None
        self._last_press = None        # (time, x, y) for double-click detection
        self._cell_edit = None         # state of the table cell editor
        self._zoom_start_ppu = DEFAULT_PPU

        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_focusable(True)
        self.set_can_focus(True)
        self.set_draw_func(self._draw)
        self._anim_start = GLib.get_monotonic_time()
        self._anim_tick = None         # tick callback id while any wire is powered
        self._anim_last = 0.0

        drag = Gtk.GestureDrag()
        drag.set_button(0)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        drag.connect("cancel", self._on_drag_cancel)
        self.add_controller(drag)

        rclick = Gtk.GestureClick()
        rclick.set_button(Gdk.BUTTON_SECONDARY)
        rclick.connect("pressed", self._on_right_click)
        self.add_controller(rclick)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.add_controller(motion)

        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.BOTH_AXES)
        scroll.connect("scroll", self._on_scroll)
        self.add_controller(scroll)

        zoom = Gtk.GestureZoom()
        zoom.connect("begin", lambda *_: setattr(self, "_zoom_start_ppu", self.ppu))
        zoom.connect("scale-changed", self._on_pinch)
        self.add_controller(zoom)

        drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)

        self._popover = Gtk.Popover()
        self._popover.set_parent(self)
        self._popover.set_position(Gtk.PositionType.BOTTOM)
        self._popover.connect("closed", self._on_popover_closed)

    # ---- widget plumbing --------------------------------------------------
    def do_size_allocate(self, width, height, baseline):
        Gtk.DrawingArea.do_size_allocate(self, width, height, baseline)
        if self._popover is not None:
            self._popover.present()

    def release_popover(self) -> None:
        if self._popover is not None:
            self._finish_cell_edit(commit=True)
            self._popover.unparent()
            self._popover = None

    def popover_open(self) -> bool:
        return self._popover is not None and self._popover.get_visible()

    def changed(self, resimulate: bool = False) -> None:
        if resimulate:
            self.circuit.simulate()
        self.queue_draw()
        self.update_animation()
        if self.on_changed:
            self.on_changed()

    # ---- wire pulse animation ---------------------------------------------
    def _clock(self) -> float:
        return (GLib.get_monotonic_time() - self._anim_start) / 1e6

    def _draw(self, _area, cr, width, height):
        self.anim_time = self._clock()
        self.draw_scene(cr, width, height)

    def any_wire_powered(self) -> bool:
        c = self.circuit
        return any(w.src in c.components and w.dst in c.components and c.wire_value(w)
                   for w in c.wires)

    def update_animation(self) -> None:
        """Run the redraw tick only while some wire is powered."""
        want = self.any_wire_powered()
        if want and self._anim_tick is None:
            self._anim_tick = self.add_tick_callback(self._on_anim_tick)
        elif not want and self._anim_tick is not None:
            self.remove_tick_callback(self._anim_tick)
            self._anim_tick = None

    def _on_anim_tick(self, _widget, _frame_clock):
        if not self.any_wire_powered():
            self._anim_tick = None
            self.queue_draw()
            return GLib.SOURCE_REMOVE
        now = self._clock()
        if now - self._anim_last >= ANIM_FRAME_S:
            self._anim_last = now
            self.queue_draw()
        return GLib.SOURCE_CONTINUE

    # ---- public API used by the window -----------------------------------
    def set_circuit(self, circuit: Circuit) -> None:
        self.close_popover()
        self.circuit = circuit
        self.selection = None
        self.wire_drag = None
        self.hover_pin = None
        self.hover_wire = None
        self.editing_cell = None
        self._mode = None
        self._button_down = None
        circuit.refresh_truth_tables()
        self.reset_view()
        self.changed()

    def reset_view(self) -> None:
        self.ppu = DEFAULT_PPU
        boxes = [comp_box(c) for c in self.circuit.components.values()]
        boxes += [ann_box(a) for a in self.circuit.annotations.values()]
        if boxes:
            min_x = min(b[0] for b in boxes)
            min_y = min(b[1] for b in boxes)
            self.offset = [(1 - min_x) * self.ppu, (1 - min_y) * self.ppu]
        else:
            self.offset = [DEFAULT_PPU, DEFAULT_PPU]

    def set_symbol_style(self, style: str) -> None:
        self.symbol_style = style
        self.queue_draw()

    def set_theme(self, theme) -> None:
        self.theme = theme
        self.queue_draw()

    def set_grid(self, step: int | None = None, snap: bool | None = None,
                 show: bool | None = None) -> None:
        if step is not None and step in GRID_STEPS:
            self.grid_step = step
        if snap is not None:
            self.snap_enabled = bool(snap)
        if show is not None:
            self.show_grid = bool(show)
        self.queue_draw()

    def _view_size(self) -> tuple[int, int]:
        w, h = self.get_width(), self.get_height()
        if w <= 1 or h <= 1:
            w, h = 800, 600
        return w, h

    def add_component(self, kind: Kind, at: tuple[int, int] | None = None) -> Component:
        if at is None:
            at = self.find_free_spot(kind, *self._view_size())
        comp = self.circuit.add(kind, at[0], at[1])
        self.circuit.refresh_truth_tables()   # input/output order depends on position
        self.selection = ("comp", comp.id)
        self.changed()
        return comp

    def add_annotation(self, tool: str, center: tuple[float, float] | None = None) -> Annotation:
        """Add a palette annotation ("FRAME", "TEXT", "TABLE", "TRUTH_TABLE")
        at a free spot near the view centre, or centred on ``center`` (grid)."""
        c = self.circuit
        if tool == "FRAME":
            ann = c.add_frame(0, 0)
        elif tool == "TEXT":
            ann = c.add_text(0, 0)
        elif tool == "TABLE":
            ann = c.add_table(0, 0, 3, 3)
        elif tool == "TRUTH_TABLE":
            ann = c.add_truth_table(0, 0)
        elif tool == "DESIGN_TABLE":
            return self.place_design_table(*DEFAULT_SYNTH_SIZE, center=center)
        else:
            raise ValueError(tool)
        w, h = ann.size
        if center is None:
            ann.x, ann.y = self.find_free_spot((w, h), *self._view_size(), exclude_ann=ann.id)
        else:
            ann.x, ann.y = self.snap(center[0] - w / 2), self.snap(center[1] - h / 2)
        self.selection = ("ann", ann.id)
        self.changed()
        return ann

    # ---- design tables (truth table -> circuit) ---------------------------
    def place_design_table(self, n_inputs: int, n_outputs: int,
                           center: tuple[float, float] | None = None) -> Annotation:
        """Add a design table and build its circuit, at a free spot with room
        for the circuit on its right, near the view centre or ``center``
        (grid units, e.g. the drop point)."""
        scratch = Circuit()   # measure table + built circuit without touching ours
        probe = scratch.add_synth_table(0, 0, n_inputs, n_outputs)
        boxes = [comp_box(c) for c in scratch.components.values()]
        boxes += [ann_box(a) for a in scratch.annotations.values()]
        x0 = min(b[0] for b in boxes)
        y0 = min(b[1] for b in boxes)
        w = max(b[0] + b[2] for b in boxes) - x0
        h = max(b[1] + b[3] for b in boxes) - y0
        # leave some slack: the circuit widens/grows as outputs are filled in
        w += 4 + min(2 ** probe.split_col, 16)
        h += 3
        # (a drop point is only a preference: the built circuit must not land on
        # top of existing parts)
        vw, vh = self._view_size()
        x, y = self.find_free_spot((w, h), vw, vh, near=center, beyond_view=True)
        ann = self.circuit.add_synth_table(x - x0, y - y0, n_inputs, n_outputs)
        sx0, sy0 = self.to_screen(ann.x, ann.y)
        sx1, sy1 = self.to_screen(ann.x + ann.size[0], ann.y + ann.size[1])
        if sx0 < 0 or sy0 < 0 or sx1 > vw or sy1 > vh:   # placed off-screen: show it
            self.offset = [self.offset[0] - sx0 + 2 * self.ppu,
                           self.offset[1] - sy0 + 2 * self.ppu]
        self.selection = ("ann", ann.id)
        self.changed()
        if self.on_synth_built:
            self.on_synth_built(ann)
        return ann

    def rebuild_synth(self, ann: Annotation) -> bool:
        """Rebuild the circuit of a design table, redraw and notify."""
        if not ann.synth or ann.id not in self.circuit.annotations:
            return False
        ok = self.circuit.build_from_table(ann)
        self.changed()
        if self.on_synth_built:
            self.on_synth_built(ann)
        return ok

    def cycle_output_cell(self, ann: Annotation, row: int, col: int) -> str:
        """Click on a design table output cell: 0 → 1 → x → 0, then rebuild."""
        old = ann.cells[row][col]
        cur = old.strip().lower()
        if cur in synth.ONE:
            new = "x"
        elif cur in synth.DONT_CARE:
            new = "0"
        else:
            new = "1"
        ann.set_cell(row, col, new)
        self._last_cycle = (ann.id, row, col, old)
        self.rebuild_synth(ann)
        return new

    def request_design_table(self, center: tuple[float, float] | None = None) -> None:
        """Popover asking for the number of inputs/outputs of a new design
        table; ``center`` (grid units) is where it was dropped, if anywhere."""
        self.close_popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        _margins(box, 10)
        title = Gtk.Label(label="New design table", xalign=0)
        title.add_css_class("heading")
        box.append(title)
        hint = Gtk.Label(label="Fill in the outputs and the circuit is\nbuilt next to the table.",
                         xalign=0)
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        box.append(hint)
        grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        spins = []
        for i, (label, hi, value) in enumerate(
                (("Inputs", synth.MAX_SYNTH_INPUTS, DEFAULT_SYNTH_SIZE[0]),
                 ("Outputs", MAX_SYNTH_OUTPUTS, DEFAULT_SYNTH_SIZE[1]))):
            grid.attach(Gtk.Label(label=label, xalign=0, hexpand=True), 0, i, 1, 1)
            spin = Gtk.SpinButton.new_with_range(1, hi, 1)
            spin.set_value(value)
            grid.attach(spin, 1, i, 1, 1)
            spins.append(spin)
        box.append(grid)
        create = Gtk.Button(label="Create")
        create.add_css_class("suggested-action")
        box.append(create)

        def on_create(*_a):
            n_in, n_out = (int(sp.get_value()) for sp in spins)
            self.close_popover()
            self.place_design_table(n_in, n_out, center)
        create.connect("clicked", on_create)
        for spin in spins:
            spin.connect("activate", on_create)
        self._design_request = {"spins": spins, "create": on_create}   # for tests
        rect = Gdk.Rectangle()
        if center is not None:
            px, py = self.to_screen(*center)
        else:
            vw, vh = self._view_size()
            px, py = vw / 2, vh / 3
        rect.x, rect.y, rect.width, rect.height = int(px), int(py), 1, 1
        self._show_popover(box, rect)
        spins[0].grab_focus()

    def delete_selection(self) -> bool:
        sel = self.selection
        if sel is None:
            return False
        kind = sel[0]
        if kind == "comp":
            self.circuit.remove(sel[1])
            self.selection = None
        elif kind == "wire":
            self.circuit.disconnect(sel[1])
            self.selection = None
        elif kind == "ann":
            if self.editing_cell is not None and self.editing_cell[0] == sel[1]:
                self.close_popover()
            self.circuit.remove_annotation(sel[1])
            self.selection = None
        elif kind == "waypoint":
            wire, index = sel[1], sel[2]
            if wire in self.circuit.wires and 0 <= index < len(wire.waypoints):
                self.circuit.remove_waypoint(wire, index)
                self.selection = ("wire", wire)
            else:
                self.selection = None
        self.hover_pin = None
        self.changed()
        return True

    def cancel_wire_drag(self) -> bool:
        if self.wire_drag is None:
            return False
        detached = self.wire_drag.get("detached")
        if detached is not None:
            self.circuit.connect(detached.src, detached.src_pin, detached.dst, detached.dst_pin,
                                 detached.waypoints)
        self.wire_drag = None
        self._mode = None
        self.changed()
        return True

    def escape(self) -> bool:
        if self.cancel_wire_drag():
            return True
        if self.selection is not None:
            self.selection = None
            self.changed()
            return True
        return False

    # ---- waypoints ----------------------------------------------------------
    def insert_waypoint_at(self, wire: Wire, leg: int, gx: float, gy: float):
        """Insert a waypoint at the grid point nearest to (gx, gy) into ``leg``."""
        p = self.snap_point(gx, gy, wire)
        if p in wire.waypoints:
            return None
        leg = max(0, min(leg, len(wire.waypoints)))
        self.circuit.insert_waypoint(wire, leg, p)
        self.selection = ("waypoint", wire, leg)
        self.changed()
        return leg

    def remove_waypoint(self, wire: Wire, index: int) -> None:
        if 0 <= index < len(wire.waypoints):
            self.circuit.remove_waypoint(wire, index)
        self.selection = ("wire", wire)
        self.changed()

    def clear_waypoints(self, wire: Wire) -> None:
        wire.waypoints.clear()
        self.selection = ("wire", wire)
        self.changed()

    # ---- double click -----------------------------------------------------
    def _is_double_click(self, t: int, x: float, y: float) -> bool:
        settings = Gtk.Settings.get_default()
        max_t = settings.get_property("gtk-double-click-time") if settings else 400
        max_d = settings.get_property("gtk-double-click-distance") if settings else 5
        last, self._last_press = self._last_press, (t, x, y)
        if last is None:
            return False
        if 0 <= t - last[0] <= max_t and math.hypot(x - last[1], y - last[2]) <= max(max_d, 6):
            self._last_press = None   # a third click starts a new sequence
            return True
        return False

    def handle_double_click(self, gx: float, gy: float) -> bool:
        """Double-click actions; returns True if something handled it."""
        hit = self.waypoint_at(gx, gy, self.active_wires()) or self.waypoint_at(gx, gy)
        if hit is not None:
            self.remove_waypoint(*hit)
            return True
        note = self.note_at(gx, gy)
        if note is not None:
            ann = note[0]
            self.selection = ("ann", ann.id)
            if ann.kind == AnnotationKind.TABLE:
                cell = ann.cell_at(gx, gy)
                last = self._last_cycle
                if ann.synth and cell is not None and last is not None \
                        and last[:3] == (ann.id, *cell):
                    # the first click of this double-click cycled the cell: undo it
                    ann.set_cell(cell[0], cell[1], last[3])
                    self.rebuild_synth(ann)
                if cell is not None:
                    self.open_cell_editor(ann, *cell)
            else:
                self.open_text_editor(ann)
            self.changed()
            return True
        if self.pin_at(gx, gy, "out") or self.pin_at(gx, gy, "in"):
            return False
        comp = self.component_at(gx, gy)
        if comp is not None:
            if comp.kind in SOURCE_KINDS:
                return False     # clicks toggle/press these
            self.open_label_editor(comp)
            return True
        whit = self.wire_hit(gx, gy)
        if whit is not None:
            self.insert_waypoint_at(whit[0], whit[1], gx, gy)
            return True
        frame = self.frame_at(gx, gy)
        if frame is not None and frame[1] == "title":
            self.selection = ("ann", frame[0].id)
            self.changed()
            self.open_frame_editor(frame[0])
            return True
        return False

    # ---- dragging ---------------------------------------------------------
    def _start_wire_drag(self, comp_id, pin, gx, gy, detached=None) -> None:
        self.wire_drag = {"src": comp_id, "pin": pin, "pos": (gx, gy),
                          "target": None, "detached": detached}
        self.hover_pin = None
        self._mode = "wire"

    def _start_ann_drag(self, ann: Annotation, mode: str) -> None:
        self.selection = ("ann", ann.id)
        self._mode = mode
        self._drag_ann = ann.id
        if mode == "resize":
            self._move_start = ann.size
        else:
            self._move_start = (ann.x, ann.y)
        if mode == "frame_move":
            self._frame_contents = self.circuit.items_in_frame(ann)
        if ann.kind != AnnotationKind.FRAME:
            # bring text boxes and tables to the front (draw order = dict order)
            self.circuit.annotations[ann.id] = self.circuit.annotations.pop(ann.id)
        self.changed()

    def _on_drag_begin(self, gesture, x, y):
        button = gesture.get_current_button()
        self.grab_focus()
        self._press = (x, y)
        self._moved = False
        self._mode = None
        if button == Gdk.BUTTON_MIDDLE:
            self._mode = "pan"
            self._pan_start = tuple(self.offset)
            self.set_cursor_from_name("grabbing")
            return
        if button != Gdk.BUTTON_PRIMARY:
            return
        self.press_at(x, y, gesture.get_current_event_time())

    def press_at(self, x: float, y: float, time: int | None = None) -> None:
        """Primary-button press at pixel (x, y): decide what the drag does."""
        self._press = (x, y)
        self._moved = False
        self._mode = None
        gx, gy = self.to_grid(x, y)
        if time is not None and self._is_double_click(time, x, y):
            handled = self.handle_double_click(gx, gy)
            self._last_cycle = None
            if handled:
                return
        self._last_cycle = None

        hit = self.waypoint_at(gx, gy, self.active_wires())
        if hit is not None:
            self._start_waypoint_drag(*hit)
            return

        hit = self.pin_at(gx, gy, "out")
        if hit is not None:
            comp, pin, _ = hit
            self._start_wire_drag(comp.id, pin, gx, gy)
            self.queue_draw()
            return

        hit = self.pin_at(gx, gy, "in")
        if hit is not None:
            comp, pin, _ = hit
            existing = self.wire_into(comp.id, pin)
            if existing is not None:
                self.circuit.disconnect(existing)
                if self.selected_wire() is existing:
                    self.selection = None
                self._start_wire_drag(existing.src, existing.src_pin, gx, gy, detached=existing)
                self.changed()
                return

        note = self.note_at(gx, gy)
        if note is not None:
            ann, part = note
            self._start_ann_drag(ann, "resize" if part == "resize" else "ann_move")
            return

        comp = self.component_at(gx, gy)
        if comp is not None:
            self.selection = ("comp", comp.id)
            # bring to front (draw order = dict order)
            self.circuit.components[comp.id] = self.circuit.components.pop(comp.id)
            self._mode = "move"
            self._move_id = comp.id
            self._move_start = (comp.x, comp.y)
            if comp.kind == Kind.BUTTON:
                self._button_down = comp.id
                self.circuit.set_source(comp.id, True)
            self.changed()
            return

        hit = self.waypoint_at(gx, gy)
        if hit is not None:
            self._start_waypoint_drag(*hit)
            return

        wire = self.wire_at(gx, gy)
        if wire is not None:
            self.selection = ("wire", wire)
            self.changed()
            return

        frame = self.frame_at(gx, gy)
        if frame is not None and frame[1] != "body":
            ann, part = frame
            self._start_ann_drag(ann, "resize" if part == "resize" else "frame_move")
            return

        if self.selection is not None:
            self.selection = None
            self.changed()
        self._mode = "pan"
        self._pan_start = tuple(self.offset)
        self.set_cursor_from_name("grabbing")

    def _start_waypoint_drag(self, wire: Wire, index: int) -> None:
        self.selection = ("waypoint", wire, index)
        self._drag_wp = (wire, index)
        self._mode = "waypoint"
        self.changed()

    def _release_button(self) -> None:
        if self._button_down is not None:
            if self._button_down in self.circuit.components:
                self.circuit.set_source(self._button_down, False)
            self._button_down = None
            self.changed()

    def _on_drag_update(self, gesture, dx, dy):
        state = gesture.get_current_event_state()
        self.drag_to(dx, dy, bool(state & Gdk.ModifierType.ALT_MASK))

    def drag_to(self, dx: float, dy: float, alt: bool = False) -> None:
        """Pointer moved by (dx, dy) pixels since the press; ``alt`` bypasses
        grid snapping (1-unit steps)."""
        self.snap_bypass = alt
        if not self._moved and math.hypot(dx, dy) > CLICK_SLOP:
            self._moved = True
            if self._mode == "move":
                self._release_button()   # dragging a push button moves it instead
        x, y = self._press[0] + dx, self._press[1] + dy
        self._pointer = (x, y)
        mode = self._mode
        if mode == "pan":
            self.offset = [self._pan_start[0] + dx, self._pan_start[1] + dy]
            self.queue_draw()
        elif mode == "move" and self._moved:
            comp = self.circuit.components.get(self._move_id)
            if comp is None:
                return
            nx = self.snap(self._move_start[0] + dx / self.ppu)
            ny = self.snap(self._move_start[1] + dy / self.ppu)
            if (nx, ny) != (comp.x, comp.y):
                comp.x, comp.y = nx, ny
                self.queue_draw()
        elif mode == "wire" and self.wire_drag is not None:
            gx, gy = self.to_grid(x, y)
            self.wire_drag["pos"] = (gx, gy)
            self.wire_drag["target"] = self.pin_at(gx, gy, "in", exclude=self.wire_drag["src"])
            self.queue_draw()
        elif mode == "waypoint" and self._moved and self._drag_wp is not None:
            wire, index = self._drag_wp
            if wire not in self.circuit.wires or index >= len(wire.waypoints):
                return
            gx, gy = self.to_grid(x, y)
            p = self.snap_point(gx, gy, wire)
            if p != wire.waypoints[index]:
                self.circuit.move_waypoint(wire, index, p)
                self.queue_draw()
        elif mode in ("ann_move", "frame_move", "resize") and self._moved:
            ann = self.circuit.annotations.get(self._drag_ann)
            if ann is None:
                return
            nx = self.snap(self._move_start[0] + dx / self.ppu)
            ny = self.snap(self._move_start[1] + dy / self.ppu)
            if mode == "resize":
                step = self.snap_step()
                nx, ny = max(step, nx), max(step, ny)
                if (nx, ny) != ann.size:
                    ann.resize(nx, ny)
                    self.queue_draw()
            elif mode == "frame_move":
                ddx, ddy = nx - ann.x, ny - ann.y
                if ddx or ddy:
                    self.circuit.move_frame(ann, ddx, ddy, self._frame_contents)
                    self.queue_draw()
            elif (nx, ny) != (ann.x, ann.y):
                ann.x, ann.y = nx, ny
                self.queue_draw()
            if self.editing_cell is not None and self.editing_cell[0] == ann.id:
                self._point_popover_at_cell()

    def _on_drag_end(self, gesture, dx, dy):
        self.release()

    def release(self) -> None:
        """Primary/middle button released: finish whatever the drag did."""
        mode = self._mode
        self._mode = None
        self.snap_bypass = False
        self.set_cursor_from_name(None)
        if mode == "move" and not self._moved:
            comp = self.circuit.components.get(self._move_id)
            if comp is not None and comp.kind == Kind.SWITCH:
                self.circuit.toggle(comp.id)
        if mode == "move" and self._moved:
            self.circuit.refresh_truth_tables()   # input/output order is by position
        if mode == "ann_move" and not self._moved:
            hit = self.synth_output_cell(*self.to_grid(*self._press))
            if hit is not None and hit[0].id == self._drag_ann:
                self.cycle_output_cell(*hit)
        self._release_button()
        self._frame_contents = None
        self._drag_wp = None
        if mode == "wire" and self.wire_drag is not None:
            drag, self.wire_drag = self.wire_drag, None
            target = drag["target"]
            detached = drag["detached"]
            via = detached.waypoints if detached is not None else None
            if target is not None:
                dcomp, dpin, _ = target
                wire = self.circuit.connect(drag["src"], drag["pin"], dcomp.id, dpin, via)
                if wire is not None:
                    self.selection = None
            elif not self._moved and detached is not None:
                # a mere click on a connected input pin: keep the wire
                d = detached
                self.circuit.connect(d.src, d.src_pin, d.dst, d.dst_pin, via)
        self.changed()

    def _on_drag_cancel(self, gesture, sequence):
        self._release_button()
        if self._mode == "wire":
            self.cancel_wire_drag()
        self._mode = None
        self._frame_contents = None
        self._drag_wp = None
        self.set_cursor_from_name(None)

    # ---- pointer hover ----------------------------------------------------
    def _on_motion(self, ctrl, x, y):
        self._pointer = (x, y)
        if self._mode is not None:
            return
        gx, gy = self.to_grid(x, y)
        wp = self.waypoint_at(gx, gy, self.active_wires()) or self.waypoint_at(gx, gy)
        hover_wire = wp[0] if wp else self.wire_at(gx, gy)
        hit = self.pin_at(gx, gy, "out")
        new_hover = hit[2] if hit else None
        if new_hover != self.hover_pin or hover_wire is not self.hover_wire:
            self.hover_pin = new_hover
            self.hover_wire = hover_wire
            self.queue_draw()
        self.set_cursor_from_name(self._cursor_for(gx, gy, hit, wp))

    def _cursor_for(self, gx, gy, out_pin, wp):
        if wp is not None and any(wp[0] is w for w in self.active_wires()):
            return "move"
        if out_pin is not None:
            return "crosshair"
        hit = self.pin_at(gx, gy, "in")
        if hit is not None and self.wire_into(hit[0].id, hit[1]) is not None:
            return "crosshair"
        note = self.note_at(gx, gy)
        if note is not None:
            if self.synth_output_cell(gx, gy) is not None:
                return "pointer"
            return "se-resize" if note[1] == "resize" else "grab"
        comp = self.component_at(gx, gy)
        if comp is not None:
            return "pointer" if comp.kind in (Kind.SWITCH, Kind.BUTTON) else "grab"
        if wp is not None:
            return "move"
        if self.wire_at(gx, gy) is not None:
            return None
        frame = self.frame_at(gx, gy)
        if frame is not None and frame[1] != "body":
            return "se-resize" if frame[1] == "resize" else "grab"
        return None

    def _on_leave(self, ctrl):
        self._pointer = None
        if self.hover_pin is not None or self.hover_wire is not None:
            self.hover_pin = None
            self.hover_wire = None
            self.queue_draw()

    # ---- zoom / scroll ----------------------------------------------------
    def zoom_to(self, ppu: float, anchor: tuple[float, float] | None = None) -> None:
        ppu = max(MIN_PPU, min(MAX_PPU, ppu))
        if anchor is None:
            anchor = (self.get_width() / 2, self.get_height() / 2)
        ax, ay = anchor
        f = ppu / self.ppu
        self.offset = [ax - (ax - self.offset[0]) * f, ay - (ay - self.offset[1]) * f]
        self.ppu = ppu
        self._point_popover_at_cell()
        self.queue_draw()

    def _on_scroll(self, ctrl, dx, dy):
        state = ctrl.get_current_event_state()
        wheel = True
        try:
            wheel = ctrl.get_unit() == Gdk.ScrollUnit.WHEEL
        except AttributeError:
            pass
        if state & Gdk.ModifierType.CONTROL_MASK:
            factor = 1.15 ** (-dy) if wheel else 1.01 ** (-dy)
            self.zoom_to(self.ppu * factor, self._pointer)
            return True
        if wheel:
            dx, dy = dx * 40, dy * 40
            if state & Gdk.ModifierType.SHIFT_MASK and dx == 0:
                dx, dy = dy, 0
        self.offset = [self.offset[0] - dx, self.offset[1] - dy]
        self._point_popover_at_cell()
        self.queue_draw()
        return True

    def _on_pinch(self, gesture, scale):
        ok, cx, cy = gesture.get_bounding_box_center()
        self.zoom_to(self._zoom_start_ppu * scale, (cx, cy) if ok else None)

    # ---- palette drag and drop -------------------------------------------
    def _on_drop(self, target, value, x, y):
        gx, gy = self.to_grid(x, y)
        if value == "DESIGN_TABLE":
            self.request_design_table((gx, gy))
            return True
        if value in ANNOTATION_TOOL_NAMES:
            self.add_annotation(value, (gx, gy))
            return True
        try:
            kind = Kind(value)
        except ValueError:
            return False
        w, h = Component(0, kind).size
        self.add_component(kind, (self.snap(gx - w / 2), self.snap(gy - h / 2)))
        return True

    # ---- popovers ---------------------------------------------------------
    def _rect_px(self, gx, gy, gw, gh) -> Gdk.Rectangle:
        x0, y0 = self.to_screen(gx, gy)
        rect = Gdk.Rectangle()
        rect.x, rect.y = int(x0), int(y0)
        rect.width, rect.height = max(1, int(gw * self.ppu)), max(1, int(gh * self.ppu))
        return rect

    def close_popover(self) -> None:
        if self.popover_open():
            self._popover.popdown()
        self._finish_cell_edit(commit=True)

    def _show_popover(self, child, rect: Gdk.Rectangle,
                      position=Gtk.PositionType.BOTTOM) -> None:
        if self._popover is None:
            return
        self._popover.set_child(child)
        self._popover.set_position(position)
        self._popover.set_pointing_to(rect)
        self._popover.popup()

    def _on_popover_closed(self, popover):
        if popover.get_visible():   # re-opened with new content meanwhile
            return
        self._finish_cell_edit(commit=True)
        self.grab_focus()

    @staticmethod
    def _menu_box() -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        _margins(box)
        return box

    def _menu_item(self, box: Gtk.Box, label: str, callback, destructive=False,
                   close=True) -> Gtk.Button:
        btn = Gtk.Button()
        lbl = Gtk.Label(label=label, xalign=0)
        btn.set_child(lbl)
        btn.add_css_class("destructive-action" if destructive else "flat")
        if destructive:
            btn.set_margin_top(4)

        def clicked(_btn):
            if close:
                self.close_popover()
            callback()
        btn.connect("clicked", clicked)
        box.append(btn)
        return btn

    def _text_view(self, text: str, width=260, height=110) -> tuple[Gtk.ScrolledWindow, Gtk.TextView]:
        view = Gtk.TextView()
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_top_margin(4)
        view.set_bottom_margin(4)
        view.set_left_margin(4)
        view.set_right_margin(4)
        view.get_buffer().set_text(text)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_size_request(width, height)
        sw.set_child(view)
        sw.add_css_class("frame")
        return sw, view

    def open_frame_editor(self, ann: Annotation) -> None:
        """Popover editing a comment box: text (first line = title) and colour."""
        self.close_popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        _margins(box, 8)
        hint = Gtk.Label(label="First line is the title", xalign=0)
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        box.append(hint)
        sw, view = self._text_view(ann.text)
        buf = view.get_buffer()

        def on_text(b):
            ann.text = b.get_text(b.get_start_iter(), b.get_end_iter(), False)
            self.changed()
        buf.connect("changed", on_text)
        box.append(sw)

        colors = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        first = None
        for name in FRAME_COLORS:
            swatch = Gtk.DrawingArea()
            swatch.set_content_width(18)
            swatch.set_content_height(18)

            def draw(_a, cr, w, h, name=name):
                cr.arc(w / 2, h / 2, min(w, h) / 2 - 1, 0, 2 * math.pi)
                cr.set_source_rgb(*symbols.frame_color(name, self.theme))
                cr.fill()
            swatch.set_draw_func(draw)
            tb = Gtk.ToggleButton(child=swatch, tooltip_text=name.capitalize())
            tb.add_css_class("flat")
            if first is None:
                first = tb
            else:
                tb.set_group(first)
            tb.set_active(ann.color == name)

            def on_toggle(button, name=name):
                if button.get_active():
                    ann.color = name
                    self.changed()
            tb.connect("toggled", on_toggle)
            colors.append(tb)
        box.append(colors)
        self._show_popover(box, self._rect_px(ann.x, ann.y, ann.size[0], symbols.FRAME_TITLE_H))
        view.grab_focus()

    def open_text_editor(self, ann: Annotation) -> None:
        """Popover editing a text box: text and font size, applied live."""
        self.close_popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        _margins(box, 8)
        sw, view = self._text_view(ann.text)
        buf = view.get_buffer()

        def on_text(b):
            ann.text = b.get_text(b.get_start_iter(), b.get_end_iter(), False)
            self.changed()
        buf.connect("changed", on_text)
        box.append(sw)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.append(Gtk.Label(label="Font size", hexpand=True, xalign=0))
        spin = Gtk.SpinButton.new_with_range(*FONT_SIZE_RANGE, 0.1)
        spin.set_digits(1)
        spin.set_value(max(FONT_SIZE_RANGE[0], min(FONT_SIZE_RANGE[1], ann.font_size)))

        def on_size(sp):
            ann.font_size = round(sp.get_value(), 2)
            self.changed()
        spin.connect("value-changed", on_size)
        row.append(spin)
        box.append(row)
        self._show_popover(box, self._rect_px(*ann_box(ann)))
        view.grab_focus()

    def open_label_editor(self, comp: Component) -> None:
        """Popover with an entry for a component's label."""
        self.close_popover()
        self.selection = ("comp", comp.id)
        self.changed()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        _margins(box, 8)
        box.append(Gtk.Label(label="Label", xalign=0))
        entry = Gtk.Entry()
        entry.set_text(comp.label)
        saved, comp.label = comp.label, ""
        entry.set_placeholder_text(self.circuit.display_label(comp) or "(none)")
        comp.label = saved
        entry.set_width_chars(14)
        cid = comp.id

        def on_change(e):
            if cid in self.circuit.components:
                self.circuit.set_label(cid, e.get_text())
                self.changed()
        entry.connect("changed", on_change)
        entry.connect("activate", lambda _e: self.close_popover())
        box.append(entry)
        self._show_popover(box, self._rect_px(*comp_box(comp)))
        entry.grab_focus()

    # ---- table cell editor ----------------------------------------------
    def open_cell_editor(self, ann: Annotation, row: int, col: int) -> None:
        self.close_popover()
        entry = Gtk.Entry()
        entry.set_width_chars(max(8, min(30, ann.col_widths[col] * 2)))
        entry.connect("activate", lambda _e: self.cell_step(1, 0))
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_cell_key)
        entry.add_controller(keys)
        self._cell_edit = {"ann": ann.id, "row": row, "col": col, "entry": entry}
        self.editing_cell = (ann.id, row, col)
        entry.set_text(ann.cells[row][col])
        self._show_popover(entry, self._rect_px(*ann.cell_rect(row, col)))
        entry.grab_focus()
        self.queue_draw()

    def _point_popover_at_cell(self) -> None:
        st = self._cell_edit
        if st is None or self._popover is None:
            return
        ann = self.circuit.annotations.get(st["ann"])
        if ann is None or st["row"] >= ann.rows or st["col"] >= ann.cols:
            return
        self._popover.set_pointing_to(self._rect_px(*ann.cell_rect(st["row"], st["col"])))

    def _commit_cell(self) -> None:
        st = self._cell_edit
        if st is None:
            return
        ann = self.circuit.annotations.get(st["ann"])
        if ann is None or st["row"] >= ann.rows or st["col"] >= ann.cols:
            return
        text = st["entry"].get_text()
        if text != ann.cells[st["row"]][st["col"]]:   # untouched truth tables stay live
            ann.set_cell(st["row"], st["col"], text)
            if ann.synth:
                self.rebuild_synth(ann)
            else:
                self.changed()

    def _finish_cell_edit(self, commit: bool) -> None:
        if self._cell_edit is None:
            return
        if commit:
            self._commit_cell()
        self._cell_edit = None
        self.editing_cell = None
        self.queue_draw()

    def cell_step(self, drow: int, dcol: int) -> None:
        """Commit the edited cell and move the editor (Enter: down, Tab: right)."""
        st = self._cell_edit
        if st is None:
            return
        self._commit_cell()
        ann = self.circuit.annotations.get(st["ann"])
        if ann is None:
            self.close_popover()
            return
        row, col = st["row"], st["col"]
        if dcol:
            col += dcol
            if col >= ann.cols:
                col, row = 0, row + 1
            elif col < 0:
                col, row = ann.cols - 1, row - 1
            row %= ann.rows
        else:
            row += drow
            if not 0 <= row < ann.rows:
                self.close_popover()
                return
        st["row"], st["col"] = row, col
        self.editing_cell = (ann.id, row, col)
        entry = st["entry"]
        entry.set_text(ann.cells[row][col])
        entry.set_width_chars(max(8, min(30, ann.col_widths[col] * 2)))
        self._point_popover_at_cell()
        entry.grab_focus()
        entry.select_region(0, -1)
        self.queue_draw()

    def _on_cell_key(self, ctrl, keyval, keycode, state):
        if keyval in (Gdk.KEY_Tab, Gdk.KEY_KP_Tab):
            self.cell_step(0, 1)
            return True
        if keyval == Gdk.KEY_ISO_Left_Tab:
            self.cell_step(0, -1)
            return True
        if keyval == Gdk.KEY_Escape:
            self._finish_cell_edit(commit=False)
            self.close_popover()
            return True
        return False

    # ---- context menu -----------------------------------------------------
    def _on_right_click(self, gesture, n_press, x, y):
        if self._mode is not None:
            return
        self.context_menu_at(x, y)

    def context_menu_at(self, x: float, y: float) -> bool:
        gx, gy = self.to_grid(x, y)
        point = Gdk.Rectangle()
        point.x, point.y, point.width, point.height = int(x), int(y), 1, 1
        box = self._menu_box()

        wp = self.waypoint_at(gx, gy, self.active_wires()) or self.waypoint_at(gx, gy)
        note = None if wp else self.note_at(gx, gy)
        comp = None if (wp or note) else self.component_at(gx, gy)
        whit = None if (wp or note or comp) else self.wire_hit(gx, gy)
        frame = None if (wp or note or comp or whit) else self.frame_at(gx, gy)

        if wp is not None:
            wire, index = wp
            self.selection = ("waypoint", wire, index)
            self._menu_item(box, "Remove point", lambda: self.remove_waypoint(wire, index))
            self._menu_item(box, "Clear points", lambda: self.clear_waypoints(wire))
            self._menu_item(box, "Delete wire", self._delete_wire_cb(wire), destructive=True)
        elif note is not None:
            ann = note[0]
            self.selection = ("ann", ann.id)
            if ann.kind == AnnotationKind.TABLE:
                self._table_menu(box, ann, ann.cell_at(gx, gy) or (0, 0))
            else:
                self._menu_item(box, "Edit text…", lambda: self.open_text_editor(ann))
                self._menu_item(box, "Delete text", self._delete_ann_cb(ann), destructive=True)
        elif comp is not None:
            self.selection = ("comp", comp.id)
            self._component_menu(box, comp)
        elif whit is not None:
            wire, leg = whit
            self.selection = ("wire", wire)
            self._menu_item(box, "Add point here",
                            lambda: self.insert_waypoint_at(wire, leg, gx, gy))
            if wire.waypoints:
                self._menu_item(box, "Clear points", lambda: self.clear_waypoints(wire))
            self._menu_item(box, "Delete wire", self._delete_wire_cb(wire), destructive=True)
        elif frame is not None:
            ann = frame[0]
            self.selection = ("ann", ann.id)
            self._menu_item(box, "Edit comment…", lambda: self.open_frame_editor(ann))
            self._menu_item(box, "Delete comment box", self._delete_ann_cb(ann),
                            destructive=True)
        else:
            return False
        self.changed()
        self._show_popover(box, point)
        return True

    def _delete_wire_cb(self, wire: Wire):
        def cb():
            self.circuit.disconnect(wire)
            self.selection = None
            self.changed()
        return cb

    def _delete_ann_cb(self, ann: Annotation):
        def cb():
            self.circuit.remove_annotation(ann.id)
            self.selection = None
            self.changed()
        return cb

    def _component_menu(self, box: Gtk.Box, comp: Component) -> None:
        if comp.kind in MULTI_INPUT_KINDS:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            _margins(row, 4)
            row.append(Gtk.Label(label="Inputs", hexpand=True, xalign=0))
            spin = Gtk.SpinButton.new_with_range(MIN_INPUTS, MAX_INPUTS, 1)
            spin.set_value(comp.n_inputs)
            cid = comp.id

            def on_count(sp, cid=cid):
                if cid in self.circuit.components:
                    self.circuit.set_input_count(cid, int(sp.get_value()))
                    self.changed()
            spin.connect("value-changed", on_count)
            row.append(spin)
            box.append(row)
        self._menu_item(box, "Label…", lambda: self.open_label_editor(comp))

        def delete():
            self.circuit.remove(comp.id)
            self.selection = None
            self.changed()
        self._menu_item(box, "Delete component", delete, destructive=True)

    def _table_menu(self, box: Gtk.Box, ann: Annotation, cell: tuple[int, int]) -> None:
        row, col = cell

        def op(fn):
            def cb():
                fn()
                self.changed()
            return cb

        if ann.auto:
            self._menu_item(box, "Refresh", op(self.circuit.refresh_truth_tables))
            box.append(Gtk.Separator())
        if ann.synth:
            self._synth_menu(box, ann)
        self._menu_item(box, "Edit cell…", lambda: self.open_cell_editor(ann, row, col))
        if not ann.synth:   # a design table's rows/columns follow its inputs/outputs
            box.append(Gtk.Separator())
            self._menu_item(box, "Insert row above", op(lambda: ann.add_row(row)))
            self._menu_item(box, "Insert row below", op(lambda: ann.add_row(row + 1)))
            if ann.rows > 1:
                self._menu_item(box, "Delete row", op(lambda: ann.remove_row(row)))
            box.append(Gtk.Separator())
            self._menu_item(box, "Insert column left", op(lambda: ann.add_col(col)))
            self._menu_item(box, "Insert column right", op(lambda: ann.add_col(col + 1)))
            if ann.cols > 1:
                self._menu_item(box, "Delete column", op(lambda: ann.remove_col(col)))

        width_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        _margins(width_row, 4)
        width_lbl = Gtk.Label(hexpand=True, xalign=0)

        def show_width():
            if col < ann.cols:
                width_lbl.set_text(f"Column width  {ann.col_widths[col]}")
        show_width()
        width_row.append(width_lbl)
        for text, delta in (("−", -1), ("+", 1)):
            b = Gtk.Button(label=text)
            b.add_css_class("flat")

            def on_width(_b, delta=delta):
                if col < ann.cols:
                    ann.set_col_width(col, ann.col_widths[col] + delta)
                    show_width()
                    self.changed()
            b.connect("clicked", on_width)
            width_row.append(b)
        box.append(width_row)

        header = Gtk.CheckButton(label="Header row", active=ann.header)
        _margins(header, 4)

        def on_header(cb):
            ann.header = cb.get_active()
            self.changed()
        header.connect("toggled", on_header)
        box.append(header)
        if ann.synth:
            self._menu_item(box, "Delete table and circuit",
                            lambda: self.delete_design_table(ann, keep_circuit=False),
                            destructive=True)
            self._menu_item(box, "Delete table only",
                            lambda: self.delete_design_table(ann, keep_circuit=True),
                            destructive=True)
        else:
            self._menu_item(box, "Delete table", self._delete_ann_cb(ann), destructive=True)

    def _synth_menu(self, box: Gtk.Box, ann: Annotation) -> None:
        """Design table part of the table menu: size, rebuild, detach."""
        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        _margins(grid, 4)
        spins = []
        n_out = ann.cols - ann.split_col
        for i, (label, hi, value) in enumerate(
                (("Inputs", synth.MAX_SYNTH_INPUTS, ann.split_col),
                 ("Outputs", MAX_SYNTH_OUTPUTS, n_out))):
            grid.attach(Gtk.Label(label=label, xalign=0, hexpand=True), 0, i, 1, 1)
            spin = Gtk.SpinButton.new_with_range(1, hi, 1)
            spin.set_value(max(1, value))
            grid.attach(spin, 1, i, 1, 1)
            spins.append(spin)

        def on_count(_sp):
            n_i, n_o = (int(sp.get_value()) for sp in spins)
            if ann.id in self.circuit.annotations and ann.synth and \
                    (n_i, n_o) != (ann.split_col, ann.cols - ann.split_col):
                self.resize_design_table(ann, n_i, n_o)
        for spin in spins:
            spin.connect("value-changed", on_count)
        box.append(grid)
        self._menu_item(box, "Rebuild circuit", lambda: self.rebuild_synth(ann))
        self._menu_item(box, "Detach circuit (stop updating)",
                        lambda: self.detach_design_table(ann))
        box.append(Gtk.Separator())

    def resize_design_table(self, ann: Annotation, n_inputs: int, n_outputs: int) -> None:
        self.circuit.resize_synth_table(ann, n_inputs, n_outputs)   # rebuilds
        self.changed()
        if self.on_synth_built:
            self.on_synth_built(ann)

    def detach_design_table(self, ann: Annotation) -> None:
        self.circuit.detach_synth(ann)
        self.changed()

    def delete_design_table(self, ann: Annotation, keep_circuit: bool) -> None:
        if self.editing_cell is not None and self.editing_cell[0] == ann.id:
            self.close_popover()
        if keep_circuit:
            self.circuit.detach_synth(ann)
        else:
            self.circuit.remove_generated(ann)
        self.circuit.remove_annotation(ann.id)
        self.circuit.topology_changed()
        self.selection = None
        self.changed()


# --------------------------------------------------------------------------
# view settings (persisted outside circuit files)
# --------------------------------------------------------------------------
DEFAULT_SETTINGS = {"style": "US", "grid_step": DEFAULT_GRID_STEP, "snap": True,
                    "show_grid": True}


def settings_path() -> str:
    return os.path.join(GLib.get_user_config_dir(), SETTINGS_DIR_NAME, "settings.json")


def load_settings() -> dict:
    """View settings with defaults for anything missing or invalid."""
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(settings_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return settings
    if not isinstance(data, dict):
        return settings
    if data.get("style") in symbols.STYLES:
        settings["style"] = data["style"]
    if data.get("grid_step") in GRID_STEPS:
        settings["grid_step"] = data["grid_step"]
    for key in ("snap", "show_grid"):
        if isinstance(data.get(key), bool):
            settings[key] = data[key]
    return settings


def save_settings(settings: dict) -> None:
    path = settings_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(settings, fh, indent=2)
        os.replace(tmp, path)
    except OSError as exc:
        print(f"could not save settings: {exc}", file=sys.stderr)


# --------------------------------------------------------------------------
# main window
# --------------------------------------------------------------------------
class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_TITLE)
        self.set_default_size(1180, 760)
        self.current_file: Gio.File | None = None
        self._icons: list[Gtk.DrawingArea] = []

        self.canvas = CircuitCanvas(make_demo_circuit())
        self.canvas.on_changed = self._update_status
        self.canvas.on_synth_built = self._on_synth_built
        self._toast = None
        self._settings = load_settings()
        self.canvas.set_grid(self._settings["grid_step"], self._settings["snap"],
                             self._settings["show_grid"])

        self._build_header()
        self._build_actions(app)

        self.status = Gtk.Label(xalign=0)
        self.status.add_css_class("dim-label")
        status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        status_bar.set_margin_start(10)
        status_bar.set_margin_end(10)
        status_bar.set_margin_top(4)
        status_bar.set_margin_bottom(4)
        status_bar.append(self.status)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.append(self._build_palette())
        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        if Adw is not None:   # build results pop up as toasts over the canvas
            self.toasts = Adw.ToastOverlay()
            self.toasts.set_child(self.canvas)
            self.toasts.set_hexpand(True)
            self.toasts.set_vexpand(True)
            body.append(self.toasts)
        else:
            self.toasts = None
            body.append(self.canvas)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(body)
        root.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        root.append(status_bar)
        self.set_child(root)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        self.connect("close-request", self._on_close)
        self._setup_theme()
        self._update_status()

    # ---- header -----------------------------------------------------------
    def _build_header(self) -> None:
        header = Gtk.HeaderBar()

        for label, action, tip in (("New", "win.new", "New circuit (Ctrl+N)"),
                                   ("Open", "win.open", "Open circuit (Ctrl+O)"),
                                   ("Save", "win.save", "Save circuit (Ctrl+S)")):
            btn = Gtk.Button(label=label, action_name=action, tooltip_text=tip)
            header.pack_start(btn)

        switcher = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        switcher.add_css_class("linked")
        self.style_buttons = {}
        first = None
        for style, label in (("US", "US (ANSI)"), ("EU", "EU (IEC)")):
            tb = Gtk.ToggleButton(label=label,
                                  tooltip_text=f"Draw gates with {label} symbols")
            if first is None:
                first = tb
            else:
                tb.set_group(first)
            tb.connect("toggled", self._on_style_toggled, style)
            switcher.append(tb)
            self.style_buttons[style] = tb
        self.style_buttons[self._settings["style"]].set_active(True)
        header.set_title_widget(switcher)

        help_btn = Gtk.MenuButton(icon_name="help-about-symbolic", tooltip_text="Controls")
        pop = Gtk.Popover()
        lbl = Gtk.Label(xalign=0)
        lbl.set_markup(HELP_MARKUP)
        for side in ("top", "bottom", "start", "end"):
            getattr(lbl, f"set_margin_{side}")(10)
        pop.set_child(lbl)
        help_btn.set_popover(pop)
        header.pack_end(help_btn)
        header.pack_end(self._build_grid_menu())

        self.set_titlebar(header)

    def _build_grid_menu(self) -> Gtk.Widget:
        btn = Gtk.MenuButton(icon_name="view-grid-symbolic", tooltip_text="Grid")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        _margins(box, 10)
        cv = self.canvas

        def switch_row(label, active, apply):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.append(Gtk.Label(label=label, hexpand=True, xalign=0))
            sw = Gtk.Switch(active=active, valign=Gtk.Align.CENTER)

            def on_active(s, _pspec):
                apply(s.get_active())
                self._save_settings()
            sw.connect("notify::active", on_active)
            row.append(sw)
            box.append(row)
            return sw

        self.snap_switch = switch_row("Snap to grid", cv.snap_enabled,
                                      lambda v: cv.set_grid(snap=v))
        self.grid_switch = switch_row("Show grid", cv.show_grid,
                                      lambda v: cv.set_grid(show=v))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.append(Gtk.Label(label="Grid size", hexpand=True, xalign=0))
        sizes = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        sizes.add_css_class("linked")
        self.grid_buttons = {}
        first = None
        for step in GRID_STEPS:
            tb = Gtk.ToggleButton(label=str(step), tooltip_text=f"{step} unit grid")
            if first is None:
                first = tb
            else:
                tb.set_group(first)
            tb.set_active(step == cv.grid_step)

            def on_toggled(b, step=step):
                if b.get_active():
                    cv.set_grid(step=step)
                    self._save_settings()
            tb.connect("toggled", on_toggled)
            sizes.append(tb)
            self.grid_buttons[step] = tb
        row.append(sizes)
        box.append(row)
        pop = Gtk.Popover()
        pop.set_child(box)
        btn.set_popover(pop)
        return btn

    def _save_settings(self) -> None:
        cv = self.canvas
        self._settings.update(style=cv.symbol_style, grid_step=cv.grid_step,
                              snap=cv.snap_enabled, show_grid=cv.show_grid)
        save_settings(self._settings)

    def _build_actions(self, app) -> None:
        for name, cb, accels in (("new", self._on_new, ["<Control>n"]),
                                 ("open", self._on_open, ["<Control>o"]),
                                 ("save", self._on_save, ["<Control>s"]),
                                 ("save-as", self._on_save_as, ["<Control><Shift>s"])):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
            app.set_accels_for_action(f"win.{name}", accels)

    # ---- palette ----------------------------------------------------------
    def _build_palette(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(8)

        def heading(text):
            lbl = Gtk.Label(label=text, xalign=0)
            lbl.add_css_class("heading")
            lbl.add_css_class("dim-label")
            lbl.set_margin_top(6)
            lbl.set_margin_bottom(2)
            box.append(lbl)

        heading("Inputs & Outputs")
        for i, (kind, label) in enumerate(PALETTE):
            if i == 3:
                heading("Gates")
            box.append(self._palette_button(kind, label))
        heading("Annotations")
        for tool, label in ANNOTATION_TOOLS:
            box.append(self._palette_button(tool, label))

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(box)
        scroller.set_size_request(190, -1)
        return scroller

    def _palette_button(self, kind, label: str) -> Gtk.Widget:
        """Palette entry; ``kind`` is a component ``Kind`` or an annotation
        tool name from ANNOTATION_TOOLS."""
        icon = Gtk.DrawingArea()
        icon.set_content_width(64)
        icon.set_content_height(40)
        icon.set_draw_func(self._draw_icon, kind)
        self._icons.append(icon)

        inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        inner.append(icon)
        inner.append(Gtk.Label(label=label, xalign=0))

        btn = Gtk.Button(child=inner, tooltip_text=f"Add {label} (click or drag onto canvas)")
        btn.add_css_class("flat")
        value = getattr(kind, "value", kind)
        if value == "DESIGN_TABLE":
            btn.connect("clicked", lambda _b: self.canvas.request_design_table())
        elif value in ANNOTATION_TOOL_NAMES:
            btn.connect("clicked", lambda _b, t=value: self.canvas.add_annotation(t))
        else:
            btn.connect("clicked", lambda _b, k=kind: self.canvas.add_component(k))

        source = Gtk.DragSource(actions=Gdk.DragAction.COPY)
        source.connect("prepare", lambda *_a, v=value: Gdk.ContentProvider.new_for_value(v))
        source.connect("drag-begin",
                       lambda src, _drag, ic=icon: src.set_icon(Gtk.WidgetPaintable.new(ic), 32, 20))
        btn.add_controller(source)
        return btn

    def _draw_icon(self, area, cr, width, height, kind):
        symbols.draw_palette_icon(cr, kind, self.canvas.symbol_style, self.canvas.theme,
                                  width, height)

    def _redraw_icons(self) -> None:
        for icon in self._icons:
            icon.queue_draw()

    # ---- style / theme ----------------------------------------------------
    def _on_style_toggled(self, button, style):
        if button.get_active():
            self.canvas.set_symbol_style(style)
            self._redraw_icons()
            if hasattr(self, "_settings") and self._settings.get("style") != style:
                self._save_settings()

    def _setup_theme(self) -> None:
        if Adw is not None:
            Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self._apply_theme())
        else:
            settings = Gtk.Settings.get_default()
            for prop in ("gtk-application-prefer-dark-theme", "gtk-interface-color-scheme",
                         "gtk-theme-name"):
                if settings.find_property(prop) is not None:
                    settings.connect(f"notify::{prop}", lambda *_: self._apply_theme())
        self._apply_theme()

    @staticmethod
    def prefers_dark() -> bool:
        if Adw is not None:
            return Adw.StyleManager.get_default().get_dark()
        settings = Gtk.Settings.get_default()
        if settings is None:
            return False
        if settings.find_property("gtk-interface-color-scheme") is not None:
            scheme = settings.get_property("gtk-interface-color-scheme")
            dark = getattr(getattr(Gtk, "InterfaceColorScheme", None), "DARK", None)
            if dark is not None and scheme == dark:
                return True
        if settings.get_property("gtk-application-prefer-dark-theme"):
            return True
        name = (settings.get_property("gtk-theme-name") or "").lower()
        return name.endswith("-dark") or name.endswith(":dark")

    def _apply_theme(self) -> None:
        self.canvas.set_theme(symbols.DARK_THEME if self.prefers_dark() else symbols.LIGHT_THEME)
        self._redraw_icons()

    # ---- status -----------------------------------------------------------
    def _update_status(self) -> None:
        c = self.canvas.circuit
        n, m, k = len(c.components), len(c.wires), len(c.annotations)
        text = (f"{n} component{'s' if n != 1 else ''} · {m} wire{'s' if m != 1 else ''}"
                f" · {k} note{'s' if k != 1 else ''}")
        if c.unstable:
            text += "   ⚠ oscillating"
        sel = self.canvas.selection
        ann = c.annotations.get(sel[1]) if sel is not None and sel[0] == "ann" else None
        if ann is not None and ann.synth and ann.synth_info:
            info = "; ".join(ann.synth_info.splitlines())
            text += f"   ·   {'Design' if ann.synth_ok else '⚠ Design table'}: {info}"
        self.status.set_text(text)
        name = self.current_file.get_basename() if self.current_file else None
        self.set_title(f"{name} — {APP_TITLE}" if name else APP_TITLE)

    def _on_synth_built(self, ann: Annotation) -> None:
        """After a design table (re)build: show the expressions or the error."""
        info = "; ".join(ann.synth_info.splitlines())
        msg = f"Built: {info}" if ann.synth_ok else f"Table not built: {info}"
        self._update_status()
        if self.toasts is None or not info:
            return
        if self._toast is not None:
            self._toast.dismiss()
        toast = Adw.Toast.new(GLib.markup_escape_text(msg))
        toast.set_timeout(4)
        toast.set_priority(Adw.ToastPriority.HIGH)
        self._toast = toast
        self.toasts.add_toast(toast)

    # ---- keys -------------------------------------------------------------
    def _on_key(self, ctrl, keyval, keycode, state):
        # never steal keys from text entries or open popovers (typing, Escape)
        if _is_text_input(self.get_focus()) or self.canvas.popover_open():
            return False
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete, Gdk.KEY_BackSpace):
            return self.canvas.delete_selection()
        if keyval == Gdk.KEY_Escape:
            return self.canvas.escape()
        return False

    def _on_close(self, *_):
        self.canvas.release_popover()
        return False

    # ---- files ------------------------------------------------------------
    def _file_dialog(self, title: str) -> Gtk.FileDialog:
        dialog = Gtk.FileDialog(title=title, modal=True)
        json_filter = Gtk.FileFilter()
        json_filter.set_name("Circuits (*.json)")
        json_filter.add_pattern("*.json")
        all_filter = Gtk.FileFilter()
        all_filter.set_name("All files")
        all_filter.add_pattern("*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(json_filter)
        filters.append(all_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(json_filter)
        return dialog

    def _error(self, message: str, detail: str) -> None:
        dlg = Gtk.AlertDialog()
        dlg.set_message(message)
        dlg.set_detail(detail)
        dlg.show(self)

    def _on_new(self, *_):
        self.current_file = None
        self.canvas.set_circuit(Circuit())

    def _on_open(self, *_):
        self._file_dialog("Open Circuit").open(self, None, self._on_open_done)

    def _on_open_done(self, dialog, result):
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return   # cancelled
        if gfile is not None:
            self.load_file(gfile)

    def load_file(self, gfile: Gio.File) -> None:
        try:
            _ok, data, _etag = gfile.load_contents(None)
            circuit = Circuit.from_json(bytes(data).decode("utf-8"))
        except (GLib.Error, ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
            self._error("Could not open circuit", f"{gfile.get_parse_name()}\n\n{exc}")
            return
        self.current_file = gfile
        self.canvas.set_circuit(circuit)

    def _on_save(self, *_):
        if self.current_file is not None:
            self._write(self.current_file)
        else:
            self._on_save_as()

    def _on_save_as(self, *_):
        dialog = self._file_dialog("Save Circuit")
        if self.current_file is not None:
            dialog.set_initial_file(self.current_file)
        else:
            dialog.set_initial_name("circuit.json")
        dialog.save(self, None, self._on_save_done)

    def _on_save_done(self, dialog, result):
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        if gfile is not None:
            self._write(gfile)

    def _write(self, gfile: Gio.File) -> None:
        try:
            gfile.replace_contents(self.canvas.circuit.to_json().encode("utf-8"), None, False,
                                   Gio.FileCreateFlags.REPLACE_DESTINATION, None)
        except GLib.Error as exc:
            self._error("Could not save circuit", f"{gfile.get_parse_name()}\n\n{exc.message}")
            return
        self.current_file = gfile
        self._update_status()


# --------------------------------------------------------------------------
# application
# --------------------------------------------------------------------------
_BaseApp = Adw.Application if Adw is not None else Gtk.Application


class LogicSimApp(_BaseApp):
    def __init__(self):
        flags = getattr(Gio.ApplicationFlags, "DEFAULT_FLAGS", Gio.ApplicationFlags.FLAGS_NONE)
        super().__init__(application_id=APP_ID, flags=flags | Gio.ApplicationFlags.HANDLES_OPEN)

    def _window(self) -> MainWindow:
        win = self.get_active_window()
        if win is None:
            win = MainWindow(self)
        return win

    def do_activate(self):
        self._window().present()

    def do_open(self, files, n_files, hint):
        win = self._window()
        if files:
            win.load_file(files[0])
        win.present()


def main(argv: list[str] | None = None) -> int:
    return LogicSimApp().run(sys.argv if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
