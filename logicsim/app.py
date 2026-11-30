"""GTK4 user interface for the logic gate simulator.

Layout: header bar (file actions, US/EU symbol style switcher, help),
a component palette on the left, the circuit canvas filling the rest and a
status bar at the bottom.  All circuit geometry lives in grid units (see
``model.py``); the canvas maps grid units to pixels with ``ppu`` (pixels per
unit) and a pan ``offset`` (pixel position of grid origin).
"""
from __future__ import annotations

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
from .model import (  # noqa: E402
    MAX_INPUTS, MIN_INPUTS, MULTI_INPUT_KINDS, Circuit, Component, Kind, Wire,
)

APP_ID = "de.local.LogicGateSimulator"
APP_TITLE = "Logic Gate Simulator"

DEFAULT_PPU = 16.0
MIN_PPU, MAX_PPU = 6.0, 48.0
PIN_HIT_RADIUS = 0.6      # grid units
CLICK_SLOP = 4.0          # pixels the pointer may move and still count as a click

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
IO_KINDS = {Kind.SWITCH, Kind.BUTTON, Kind.LED}

HELP_MARKUP = """<b>Controls</b>

<b>Add</b>  click a palette entry (or drag it onto the canvas)
<b>Move</b>  drag a component (snaps to the grid)
<b>Wire</b>  drag from an output pin to an input pin
<b>Re-route</b>  drag a wire off the input pin it ends at
<b>Switch</b>  click to toggle
<b>Push button</b>  press and hold
<b>Select</b>  click a component or wire
<b>Delete</b>  Delete / Backspace, or right-click → Delete
<b>Inputs</b>  right-click a gate to set 2–8 inputs
<b>Cancel wire</b>  Escape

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
        pts =[(sx, sy), (x1, sy), (x1, lane), (x2, lane), (x2, dy), (dx, dy)]
    out = [pts[0]]
    for p in pts[1:]:
        if p != out[-1]:
            out.append(p)
    if len(out) == 1:
        out.append(out[0])
    return out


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


def make_demo_circuit() -> Circuit:
    c = Circuit()
    s1 = c.add(Kind.SWITCH, 2, 2)
    s2 = c.add(Kind.SWITCH, 2, 6)
    gate = c.add(Kind.AND, 11, 3)
    led1 = c.add(Kind.LED, 21, 4)
    c.connect(s1.id, 0, gate.id, 0)
    c.connect(s2.id, 0, gate.id, 1)
    c.connect(gate.id, 0, led1.id, 0)
    btn = c.add(Kind.BUTTON, 2, 12)
    inv = c.add(Kind.NOT, 11, 12)
    led2 = c.add(Kind.LED, 21, 12)
    c.connect(btn.id, 0, inv.id, 0)
    c.connect(inv.id, 0, led2.id, 0)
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
        self.selection = None      # ("comp", id) | ("wire", Wire) | None
        self.hover_pin = None      # (gx, gy) of an output pin under the pointer
        self.wire_drag = None      # active rubber-band wire, see start_wire_drag

    # ---- coordinates ------------------------------------------------------
    def to_grid(self, px: float, py: float) -> tuple[float, float]:
        return (px - self.offset[0]) / self.ppu, (py - self.offset[1]) / self.ppu

    def to_screen(self, gx: float, gy: float) -> tuple[float, float]:
        return gx * self.ppu + self.offset[0], gy * self.ppu + self.offset[1]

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

    def wire_points(self, wire: Wire):
        src = self.circuit.components[wire.src]
        dst = self.circuit.components[wire.dst]
        s_pt, d_pt = src.abs_output_pin(wire.src_pin), dst.abs_input_pin(wire.dst_pin)
        obstacles = ()
        if d_pt[0] <= s_pt[0]:   # only backwards wires search for a free lane
            obstacles = [comp_box(c) for c in self.circuit.components.values()
                         if c.id not in (src.id, dst.id)]
        return route_wire(s_pt, d_pt, comp_box(src), comp_box(dst), obstacles)

    def wire_at(self, gx, gy) -> Wire | None:
        tol = max(0.35, 5.0 / self.ppu)
        best, best_d = None, tol
        for wire in self.circuit.wires:
            pts = self.wire_points(wire)
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                d = _seg_distance(gx, gy, ax, ay, bx, by)
                if d <= best_d:
                    best, best_d = wire, d
        return best

    def wire_into(self, comp_id: int, pin: int) -> Wire | None:
        for w in self.circuit.wires:
            if w.dst == comp_id and w.dst_pin == pin:
                return w
        return None

    def find_free_spot(self, kind: Kind, view_w: float, view_h: float) -> tuple[int, int]:
        """Grid position near the centre of the visible area where a new
        component of ``kind`` does not overlap existing ones."""
        w, h = Component(0, kind).size
        gx0, gy0 = self.to_grid(0, 0)
        gx1, gy1 = self.to_grid(view_w, view_h)
        cx, cy = (gx0 + gx1) / 2 - w / 2, (gy0 + gy1) / 2 - h / 2
        boxes = [comp_box(c) for c in self.circuit.components.values()]
        xs = range(math.ceil(gx0) + 1, max(math.ceil(gx0) + 2, math.floor(gx1) - w))
        ys = range(math.ceil(gy0) + 1, max(math.ceil(gy0) + 2, math.floor(gy1) - h))
        candidates = sorted(((x, y) for x in xs for y in ys),
                            key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
        for x, y in candidates:
            if not any(_boxes_overlap((x, y, w, h), b, 2, 1) for b in boxes):
                return x, y
        return round(cx), round(cy)

    # ---- rendering --------------------------------------------------------
    def draw_scene(self, cr, width: float, height: float) -> None:
        theme = self.theme
        cr.save()
        cr.set_source_rgb(*theme.background)
        cr.paint()
        self._draw_grid(cr, width, height)

        cr.translate(self.offset[0], self.offset[1])
        cr.scale(self.ppu, self.ppu)
        circuit = self.circuit

        sel = self.selection
        for wire in circuit.wires:
            if wire.src not in circuit.components or wire.dst not in circuit.components:
                continue
            symbols.draw_wire(cr, self.wire_points(wire), circuit.wire_value(wire), theme,
                              selected=(sel == ("wire", wire)))

        for comp in circuit.components.values():
            cr.save()
            cr.translate(comp.x, comp.y)
            symbols.draw_component(
                cr, comp, self.symbol_style, theme, circuit.input_values(comp),
                selected=(sel == ("comp", comp.id)),
                pressed=(comp.kind == Kind.BUTTON and comp.state))
            cr.restore()

        drag = self.wire_drag
        if drag is not None:
            src = circuit.components.get(drag["src"])
            if src is not None:
                start = src.abs_output_pin(drag["pin"])
                target = drag["target"]
                if target is not None:
                    dcomp, dpin, end = target
                    pts = route_wire(start, end, comp_box(src), comp_box(dcomp))
                else:
                    end = drag["pos"]
                    pts = route_wire(start, end, comp_box(src), None)
                symbols.draw_wire(cr, pts, bool(src.outputs[drag["pin"]]), theme, selected=True)
                symbols.draw_pin_highlight(cr, start[0], start[1], theme)
                if target is not None:
                    symbols.draw_pin_highlight(cr, end[0], end[1], theme)
        elif self.hover_pin is not None:
            symbols.draw_pin_highlight(cr, self.hover_pin[0], self.hover_pin[1], theme)
        cr.restore()

    def _draw_grid(self, cr, width, height) -> None:
        step = 1
        while self.ppu * step < 8:
            step *= 2
        gx0, gy0 = self.to_grid(0, 0)
        gx1, gy1 = self.to_grid(width, height)
        r = max(0.75, self.ppu * 0.06)
        cr.set_source_rgb(*self.theme.grid)
        x_start = math.floor(gx0 / step) * step
        y_start = math.floor(gy0 / step) * step
        gy = y_start
        while gy <= gy1:
            py = gy * self.ppu + self.offset[1]
            gx = x_start
            while gx <= gx1:
                px = gx * self.ppu + self.offset[0]
                cr.rectangle(px - r, py - r, 2 * r, 2 * r)
                gx += step
            gy += step
        cr.fill()


# --------------------------------------------------------------------------
# canvas widget
# --------------------------------------------------------------------------
class CircuitCanvas(Gtk.DrawingArea, SceneView):
    def __init__(self, circuit: Circuit):
        Gtk.DrawingArea.__init__(self)
        self.init_scene(circuit)
        self.on_changed = None         # callback(), set by the window
        self._mode = None              # None | "pan" | "move" | "wire"
        self._press = (0.0, 0.0)
        self._moved = False
        self._pan_start = (0.0, 0.0)
        self._move_id = None
        self._move_start = (0, 0)
        self._button_down = None       # id of a BUTTON held by the pointer
        self._pointer = None
        self._zoom_start_ppu = DEFAULT_PPU

        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_focusable(True)
        self.set_can_focus(True)
        self.set_draw_func(lambda _a, cr, w, h: self.draw_scene(cr, w, h))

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

    # ---- widget plumbing --------------------------------------------------
    def do_size_allocate(self, width, height, baseline):
        Gtk.DrawingArea.do_size_allocate(self, width, height, baseline)
        if self._popover is not None:
            self._popover.present()

    def release_popover(self) -> None:
        if self._popover is not None:
            self._popover.unparent()
            self._popover = None

    def changed(self, resimulate: bool = False) -> None:
        if resimulate:
            self.circuit.simulate()
        self.queue_draw()
        if self.on_changed:
            self.on_changed()

    # ---- public API used by the window -----------------------------------
    def set_circuit(self, circuit: Circuit) -> None:
        self.circuit = circuit
        self.selection = None
        self.wire_drag = None
        self.hover_pin = None
        self._mode = None
        self._button_down = None
        self.reset_view()
        self.changed()

    def reset_view(self) -> None:
        self.ppu = DEFAULT_PPU
        comps = list(self.circuit.components.values())
        if comps:
            min_x = min(c.x for c in comps)
            min_y = min(c.y for c in comps)
            self.offset = [(1 - min_x) * self.ppu, (1 - min_y) * self.ppu]
        else:
            self.offset = [DEFAULT_PPU, DEFAULT_PPU]

    def set_symbol_style(self, style: str) -> None:
        self.symbol_style = style
        self.queue_draw()

    def set_theme(self, theme) -> None:
        self.theme = theme
        self.queue_draw()

    def add_component(self, kind: Kind, at: tuple[int, int] | None = None) -> Component:
        if at is None:
            w, h = self.get_width(), self.get_height()
            if w <= 1 or h <= 1:
                w, h = 800, 600
            at = self.find_free_spot(kind, w, h)
        comp = self.circuit.add(kind, at[0], at[1])
        self.selection = ("comp", comp.id)
        self.changed()
        return comp

    def delete_selection(self) -> bool:
        sel = self.selection
        if sel is None:
            return False
        if sel[0] == "comp":
            self.circuit.remove(sel[1])
        else:
            self.circuit.disconnect(sel[1])
        self.selection = None
        self.hover_pin = None
        self.changed()
        return True

    def cancel_wire_drag(self) -> bool:
        if self.wire_drag is None:
            return False
        detached = self.wire_drag.get("detached")
        if detached is not None:
            self.circuit.connect(detached.src, detached.src_pin, detached.dst, detached.dst_pin)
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

    # ---- dragging ---------------------------------------------------------
    def _start_wire_drag(self, comp_id, pin, gx, gy, detached=None) -> None:
        self.wire_drag = {"src": comp_id, "pin": pin, "pos": (gx, gy),
                          "target": None, "detached": detached}
        self.hover_pin = None
        self._mode = "wire"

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
        gx, gy = self.to_grid(x, y)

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
                if self.selection == ("wire", existing):
                    self.selection = None
                self._start_wire_drag(existing.src, existing.src_pin, gx, gy, detached=existing)
                self.changed()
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

        wire = self.wire_at(gx, gy)
        if wire is not None:
            self.selection = ("wire", wire)
            self.changed()
            return

        if self.selection is not None:
            self.selection = None
            self.changed()
        self._mode = "pan"
        self._pan_start = tuple(self.offset)
        self.set_cursor_from_name("grabbing")

    def _release_button(self) -> None:
        if self._button_down is not None:
            if self._button_down in self.circuit.components:
                self.circuit.set_source(self._button_down, False)
            self._button_down = None
            self.changed()

    def _on_drag_update(self, gesture, dx, dy):
        if not self._moved and math.hypot(dx, dy) > CLICK_SLOP:
            self._moved = True
            if self._mode == "move":
                self._release_button()   # dragging a push button moves it instead
        x, y = self._press[0] + dx, self._press[1] + dy
        self._pointer = (x, y)
        if self._mode == "pan":
            self.offset = [self._pan_start[0] + dx, self._pan_start[1] + dy]
            self.queue_draw()
        elif self._mode == "move" and self._moved:
            comp = self.circuit.components.get(self._move_id)
            if comp is None:
                return
            nx = round(self._move_start[0] + dx / self.ppu)
            ny = round(self._move_start[1] + dy / self.ppu)
            if (nx, ny) != (comp.x, comp.y):
                comp.x, comp.y = nx, ny
                self.queue_draw()
        elif self._mode == "wire" and self.wire_drag is not None:
            gx, gy = self.to_grid(x, y)
            self.wire_drag["pos"] = (gx, gy)
            self.wire_drag["target"] = self.pin_at(gx, gy, "in", exclude=self.wire_drag["src"])
            self.queue_draw()

    def _on_drag_end(self, gesture, dx, dy):
        mode = self._mode
        self._mode = None
        self.set_cursor_from_name(None)
        if mode == "move" and not self._moved:
            comp = self.circuit.components.get(self._move_id)
            if comp is not None and comp.kind == Kind.SWITCH:
                self.circuit.toggle(comp.id)
        self._release_button()
        if mode == "wire" and self.wire_drag is not None:
            drag, self.wire_drag = self.wire_drag, None
            target = drag["target"]
            if target is not None:
                dcomp, dpin, _ = target
                wire = self.circuit.connect(drag["src"], drag["pin"], dcomp.id, dpin)
                if wire is not None:
                    self.selection = None
            elif not self._moved and drag["detached"] is not None:
                # a mere click on a connected input pin: keep the wire
                d = drag["detached"]
                self.circuit.connect(d.src, d.src_pin, d.dst, d.dst_pin)
        self.changed()

    def _on_drag_cancel(self, gesture, sequence):
        self._release_button()
        if self._mode == "wire":
            self.cancel_wire_drag()
        self._mode = None
        self.set_cursor_from_name(None)

    # ---- pointer hover ----------------------------------------------------
    def _on_motion(self, ctrl, x, y):
        self._pointer = (x, y)
        if self._mode is not None:
            return
        gx, gy = self.to_grid(x, y)
        hit = self.pin_at(gx, gy, "out")
        new_hover = hit[2] if hit else None
        if new_hover != self.hover_pin:
            self.hover_pin = new_hover
            self.queue_draw()
        if hit is not None:
            self.set_cursor_from_name("crosshair")
            return
        hit = self.pin_at(gx, gy, "in")
        if hit is not None and self.wire_into(hit[0].id, hit[1]) is not None:
            self.set_cursor_from_name("crosshair")
            return
        comp = self.component_at(gx, gy)
        if comp is not None:
            self.set_cursor_from_name("pointer" if comp.kind in (Kind.SWITCH, Kind.BUTTON)
                                      else "grab")
        else:
            self.set_cursor_from_name(None)

    def _on_leave(self, ctrl):
        self._pointer = None
        if self.hover_pin is not None:
            self.hover_pin = None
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
        self.queue_draw()
        return True

    def _on_pinch(self, gesture, scale):
        ok, cx, cy = gesture.get_bounding_box_center()
        self.zoom_to(self._zoom_start_ppu * scale, (cx, cy) if ok else None)

    # ---- palette drag and drop -------------------------------------------
    def _on_drop(self, target, value, x, y):
        try:
            kind = Kind(value)
        except ValueError:
            return False
        w, h = Component(0, kind).size
        gx, gy = self.to_grid(x, y)
        self.add_component(kind, (round(gx - w / 2), round(gy - h / 2)))
        return True

    # ---- context menu -----------------------------------------------------
    def _on_right_click(self, gesture, n_press, x, y):
        if self._mode is not None:
            return
        gx, gy = self.to_grid(x, y)
        comp = self.component_at(gx, gy)
        wire = None if comp else self.wire_at(gx, gy)
        if comp is None and wire is None:
            return
        self.selection = ("comp", comp.id) if comp else ("wire", wire)
        self.changed()

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(6)
        if comp is not None and comp.kind in MULTI_INPUT_KINDS:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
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
        label = "Delete component" if comp is not None else "Delete wire"
        delete = Gtk.Button(label=label)
        delete.add_css_class("destructive-action")

        def on_delete(_btn):
            self._popover.popdown()
            self.delete_selection()
        delete.connect("clicked", on_delete)
        box.append(delete)

        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self._popover.set_child(box)
        self._popover.set_pointing_to(rect)
        self._popover.popup()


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
        self.style_buttons["US"].set_active(True)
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

        self.set_titlebar(header)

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

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(box)
        scroller.set_size_request(190, -1)
        return scroller

    def _palette_button(self, kind: Kind, label: str) -> Gtk.Widget:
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
        btn.connect("clicked", lambda _b, k=kind: self.canvas.add_component(k))

        source = Gtk.DragSource(actions=Gdk.DragAction.COPY)
        source.connect("prepare", lambda *_a, k=kind: Gdk.ContentProvider.new_for_value(k.value))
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
        n, m = len(c.components), len(c.wires)
        text = f"{n} component{'s' if n != 1 else ''} · {m} wire{'s' if m != 1 else ''}"
        if c.unstable:
            text += "   ⚠ oscillating"
        self.status.set_text(text)
        name = self.current_file.get_basename() if self.current_file else None
        self.set_title(f"{name} — {APP_TITLE}" if name else APP_TITLE)

    # ---- keys -------------------------------------------------------------
    def _on_key(self, ctrl, keyval, keycode, state):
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
