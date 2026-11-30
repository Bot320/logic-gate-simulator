"""Pure pycairo renderer for logic-gate symbols, wires and palette icons.

No GTK dependency. All drawing happens in *grid units*: for
``draw_component`` the caller has already applied ``cr.scale(ppu)`` and
``cr.translate(comp.x, comp.y)`` so the component box is [0, w] x [0, h]
(``w, h = comp.size``). Every public function leaves the cairo state
(and current path) unchanged.

Two symbol styles are supported:

* ``"US"`` - ANSI/IEEE 91 distinctive shapes.
* ``"EU"`` - IEC 60617 rectangular symbols.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

from .model import (  # noqa: E402
    Annotation,
    Component,
    FRAME_COLORS,
    INVERTED_KINDS,
    Kind,
    MULTI_INPUT_KINDS,
    SOURCE_KINDS,
    TABLE_ROW_H,
)

STYLES = ("US", "EU")

RGB = tuple[float, float, float]


@dataclass
class Theme:
    fg: RGB                 # outline / text colour
    body: RGB               # gate fill when unpowered
    grid: RGB
    background: RGB
    wire_off: RGB
    glow: RGB = (1.0, 0.85, 0.2)          # faint yellow
    selected: RGB = (0.2, 0.55, 1.0)
    wire_on: RGB = (0.95, 0.72, 0.05)     # core colour of a powered wire/stub


LIGHT_THEME = Theme(
    fg=(0.13, 0.14, 0.17),
    body=(1.0, 1.0, 1.0),
    grid=(0.86, 0.87, 0.90),
    background=(0.97, 0.97, 0.98),
    wire_off=(0.35, 0.37, 0.42),
    glow=(1.0, 0.82, 0.15),
    selected=(0.2, 0.5, 0.95),
    wire_on=(0.90, 0.62, 0.0),
)

DARK_THEME = Theme(
    fg=(0.88, 0.89, 0.92),
    body=(0.20, 0.21, 0.25),
    grid=(0.22, 0.23, 0.27),
    background=(0.13, 0.14, 0.16),
    wire_off=(0.50, 0.52, 0.58),
    glow=(1.0, 0.85, 0.2),
    selected=(0.35, 0.62, 1.0),
    wire_on=(1.0, 0.84, 0.25),
)

LINE_WIDTH = 0.12
BUBBLE_R = 0.3
BODY_X0, BODY_X1 = 1.0, 5.0
CORE_MAX_H = 8.0        # US shapes taller than this get straight extension lines
MARGIN = 0.15           # vertical gap between body and box edge
FONT_SIZE = 1.1


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def _mix(a: RGB, b: RGB, t: float) -> RGB:
    return (a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def _is_dark(theme: Theme) -> bool:
    r, g, b = theme.background
    return 0.299 * r + 0.587 * g + 0.114 * b < 0.5


def _ellipse_arc(cr, cx, cy, rx, ry, a0, a1):
    """Append an elliptical arc (angles in radians) to the current path."""
    cr.save()
    cr.translate(cx, cy)
    cr.scale(rx, ry)
    cr.arc(0.0, 0.0, 1.0, a0, a1)
    cr.restore()


def _quad_to(cr, x0, y0, cx, cy, x1, y1):
    """Quadratic bezier from (x0, y0) (current point) to (x1, y1)."""
    cr.curve_to(x0 + 2 / 3 * (cx - x0), y0 + 2 / 3 * (cy - y0),
                x1 + 2 / 3 * (cx - x1), y1 + 2 / 3 * (cy - y1),
                x1, y1)


def _rounded_rect(cr, x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _text_centered(cr, text, cx, cy, size=FONT_SIZE, bold=True):
    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL,
                        cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
    cr.set_font_size(size)
    xb, yb, tw, th, _, _ = cr.text_extents(text)
    cr.move_to(cx - (xb + tw / 2), cy - (yb + th / 2))
    cr.show_text(text)
    cr.new_path()


def _label(cr, text, cx, cy, size=FONT_SIZE):
    """Centred gate label. A leading '\u2265' is drawn as vector strokes,
    because cairo's toy font API has no glyph fallback and many default
    Sans fonts (e.g. Noto Sans) lack U+2265."""
    if not text.startswith("\u2265"):
        _text_centered(cr, text, cx, cy, size)
        return
    rest = text[1:]
    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    cr.set_font_size(size)
    xb, yb, tw, th, _, _ = cr.text_extents(rest)
    gw, gh, gap = 0.5 * size, th, 0.12 * size
    total = gw + gap + tw
    left = cx - total / 2
    top = cy - gh / 2
    cr.save()
    cr.set_line_width(0.11 * size)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.new_path()
    cr.move_to(left, top)
    cr.line_to(left + gw, top + gh * 0.33)
    cr.line_to(left, top + gh * 0.66)
    cr.move_to(left, top + gh)
    cr.line_to(left + gw, top + gh)
    cr.stroke()
    cr.restore()
    cr.move_to(left + gw + gap - xb, cy - (yb + th / 2))
    cr.show_text(rest)
    cr.new_path()


def _stub(cr, x0, y0, x1, y1, on, theme, lw):
    """Pin stub line; yellow with a soft halo when the signal is high."""
    if x1 - x0 <= 1e-6 and abs(y1 - y0) <= 1e-6:
        return
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    if on:
        cr.set_source_rgba(*theme.glow, 0.3)
        cr.set_line_width(lw * 3.5)
        cr.move_to(x0, y0)
        cr.line_to(x1, y1)
        cr.stroke()
        cr.set_source_rgb(*theme.wire_on)
    else:
        cr.set_source_rgb(*theme.fg)
    cr.set_line_width(lw)
    cr.move_to(x0, y0)
    cr.line_to(x1, y1)
    cr.stroke()


def _glow_stroke(cr, path_fn, theme):
    """Faint soft yellow glow: stacked translucent strokes of the outline."""
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for width, alpha in ((1.0, 0.07), (0.7, 0.08), (0.45, 0.10), (0.25, 0.12)):
        path_fn(cr)
        cr.set_source_rgba(*theme.glow, alpha)
        cr.set_line_width(width)
        cr.stroke()


def _fill_and_stroke(cr, path_fn, fill, theme, lw):
    path_fn(cr)
    cr.set_source_rgb(*fill)
    cr.fill_preserve()
    cr.set_source_rgb(*theme.fg)
    cr.set_line_width(lw)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.stroke()


def _body_fill(theme: Theme, powered: bool) -> RGB:
    if not powered:
        return theme.body
    if _is_dark(theme):   # warm amber tint; plain yellow over grey reads olive
        return _mix(theme.body, _mix(theme.glow, (1.0, 0.6, 0.1), 0.4), 0.26)
    return _mix(theme.body, theme.glow, 0.28)


# --------------------------------------------------------------------------
# gate geometry
# --------------------------------------------------------------------------
def _core(h: float) -> tuple[float, float]:
    """Vertical extent (top, bottom) of the distinctive US shape."""
    hc = min(h, CORE_MAX_H)
    top = (h - hc) / 2
    return top + MARGIN, top + hc - MARGIN


OR_BACK_DEPTH = 0.7     # how far the concave OR back bulges to the right


def _or_back_x(bx: float, top: float, bot: float, y: float) -> float:
    """x of the concave OR back curve (quadratic bezier) at height y."""
    if y <= top or y >= bot:
        return bx
    t = (y - top) / (bot - top)
    return bx + 4 * OR_BACK_DEPTH * t * (1 - t)


def _us_gate_paths(kind: Kind, h: float):
    """Return (body_path_fn, extra_path_fn | None, back_x_fn) for a US gate."""
    top, bot = _core(h)
    mid = h / 2
    x0, x1 = BODY_X0, BODY_X1

    if kind in (Kind.NOT, Kind.BUFFER):
        bx = 1.5

        def body(cr):
            cr.new_path()
            cr.move_to(bx, top)
            cr.line_to(x1, mid)
            cr.line_to(bx, bot)
            cr.close_path()
        return body, None, lambda y: bx

    if kind in (Kind.AND, Kind.NAND):
        rx = 2.2
        ry = (bot - top) / 2

        def body(cr):
            cr.new_path()
            cr.move_to(x0, top)
            cr.line_to(x1 - rx, top)
            _ellipse_arc(cr, x1 - rx, mid, rx, ry, -math.pi / 2, math.pi / 2)
            cr.line_to(x0, bot)
            cr.close_path()
        return body, None, lambda y: x0

    # OR family
    xor = kind in (Kind.XOR, Kind.XNOR)
    bx = x0 + 0.5 if xor else x0
    L = x1 - bx
    H = bot - top

    def body(cr):
        cr.new_path()
        cr.move_to(bx, top)
        cr.curve_to(bx + L * 0.55, top,
                    bx + L * 0.85, top + H * 0.18,
                    x1, mid)
        cr.curve_to(bx + L * 0.85, bot - H * 0.18,
                    bx + L * 0.55, bot,
                    bx, bot)
        _quad_to(cr, bx, bot, bx + 2 * OR_BACK_DEPTH, mid, bx, top)
        cr.close_path()

    extra = None
    if xor:
        def extra(cr):
            cr.new_path()
            cr.move_to(x0, bot)
            _quad_to(cr, x0, bot, x0 + 2 * OR_BACK_DEPTH, mid, x0, top)

    back_left = x0

    def back_x(y):
        return _or_back_x(back_left, top, bot, y)
    return body, extra, back_x


def _draw_gate(cr, comp: Component, style: str, theme: Theme,
               input_values: list[bool], lw: float) -> None:
    kind = comp.kind
    w, h = comp.size
    powered = comp.powered
    inverted = kind in INVERTED_KINDS
    out_y = comp.output_pin_pos(0)[1]
    fill = _body_fill(theme, powered)
    n_in = comp.input_count

    def bubble(cr):
        cr.new_path()
        cr.arc(BODY_X1 + BUBBLE_R, out_y, BUBBLE_R, 0, 2 * math.pi)
        cr.close_path()

    if style == "EU":
        ry0, ry1 = (0.3, h - 0.3) if n_in > 1 else (MARGIN, h - MARGIN)

        def body(cr):
            cr.new_path()
            cr.rectangle(BODY_X0, ry0, BODY_X1 - BODY_X0, ry1 - ry0)
        extra = None
        ext_lines = None

        def back_x(y):
            return BODY_X0
    else:
        body, extra, back_x = _us_gate_paths(kind, h)
        top, bot = _core(h)
        ext_lines = None
        if kind in MULTI_INPUT_KINDS and h > CORE_MAX_H:
            ext_top, ext_bot = 0.5, h - 0.5

            def ext_lines(cr):
                cr.new_path()
                cr.move_to(BODY_X0, ext_top)
                cr.line_to(BODY_X0, top)
                cr.move_to(BODY_X0, bot)
                cr.line_to(BODY_X0, ext_bot)

    # ---- glow behind everything ---------------------------------------
    if powered:
        def all_outline(cr):
            body(cr)
            if inverted:
                cr.new_sub_path()
                cr.arc(BODY_X1 + BUBBLE_R, out_y, BUBBLE_R, 0, 2 * math.pi)
        _glow_stroke(cr, all_outline, theme)
        if extra:
            _glow_stroke(cr, extra, theme)
        if ext_lines:
            _glow_stroke(cr, ext_lines, theme)

    # ---- input stubs ---------------------------------------------------
    for i in range(n_in):
        px, py = comp.input_pin_pos(i)
        on = i < len(input_values) and bool(input_values[i])
        _stub(cr, px, py, back_x(py), py, on, theme, lw)

    # ---- output stub ---------------------------------------------------
    ox, oy = comp.output_pin_pos(0)
    start = BODY_X1 + (2 * BUBBLE_R if inverted else 0.0)
    _stub(cr, start, oy, ox, oy, powered, theme, lw)

    # ---- body ----------------------------------------------------------
    _fill_and_stroke(cr, body, fill, theme, lw)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    if extra:
        extra(cr)
        cr.set_source_rgb(*theme.fg)
        cr.set_line_width(lw)
        cr.stroke()
    if ext_lines:
        ext_lines(cr)
        cr.set_source_rgb(*theme.fg)
        cr.set_line_width(lw)
        cr.stroke()
    if inverted:
        _fill_and_stroke(cr, bubble, fill, theme, lw)

    # ---- EU label ------------------------------------------------------
    if style == "EU":
        label = {
            Kind.AND: "&", Kind.NAND: "&",
            Kind.OR: "≥1", Kind.NOR: "≥1",
            Kind.XOR: "=1", Kind.XNOR: "=1",
            Kind.NOT: "1", Kind.BUFFER: "1",
        }[kind]
        cx = (BODY_X0 + BODY_X1) / 2
        cy = h / 2 if h <= 4 else 0.3 + 1.2
        cr.set_source_rgb(*theme.fg)
        _label(cr, label, cx, cy)


# --------------------------------------------------------------------------
# sources and lamp
# --------------------------------------------------------------------------
def _source_box(cr, theme, powered, lw):
    def box(cr):
        cr.new_path()
        _rounded_rect(cr, 0.2, 0.15, 2.8, 1.7, 0.3)
    if powered:
        _glow_stroke(cr, box, theme)
    _fill_and_stroke(cr, box, _body_fill(theme, powered), theme, lw)


def _draw_switch(cr, comp, style, theme, lw):
    on = bool(comp.state)
    powered = comp.powered
    _stub(cr, 3.0, 1.0, 4.0, 1.0, powered, theme, lw)
    _source_box(cr, theme, powered, lw)

    # toggle track
    tx, ty, tw, th = 0.55, 0.62, 1.7, 0.76
    track_col = theme.wire_on if on else _mix(theme.body, theme.fg, 0.25)
    cr.new_path()
    _rounded_rect(cr, tx, ty, tw, th, th / 2)
    cr.set_source_rgb(*track_col)
    cr.fill_preserve()
    cr.set_source_rgb(*theme.fg)
    cr.set_line_width(lw * 0.8)
    cr.stroke()

    # knob
    kr = th / 2 + 0.08
    kx = tx + tw - th / 2 if on else tx + th / 2
    cr.new_path()
    cr.arc(kx, 1.0, kr, 0, 2 * math.pi)
    cr.set_source_rgb(*_mix(theme.body, (1, 1, 1), 0.6))
    cr.fill_preserve()
    cr.set_source_rgb(*theme.fg)
    cr.set_line_width(lw * 0.8)
    cr.stroke()

    # state digit on the free side of the track
    cr.set_source_rgb(*theme.fg)
    digit_x = tx + th / 2 + 0.05 if on else tx + tw - th / 2 - 0.05
    _text_centered(cr, "1" if on else "0", digit_x, 1.0, size=0.6)


def _draw_button(cr, comp, style, theme, pressed, lw):
    down = pressed or bool(comp.state)
    powered = comp.powered
    _stub(cr, 3.0, 1.0, 4.0, 1.0, powered, theme, lw)
    _source_box(cr, theme, powered, lw)

    cx, cy = 1.6, 1.0
    # recessed collar
    cr.new_path()
    cr.arc(cx, cy, 0.68, 0, 2 * math.pi)
    cr.set_source_rgb(*_mix(theme.body, theme.fg, 0.35))
    cr.fill_preserve()
    cr.set_source_rgb(*theme.fg)
    cr.set_line_width(lw * 0.8)
    cr.stroke()

    # cap: raised (offset up, highlighted) or depressed (smaller, shaded)
    if down:
        r, off = 0.48, 0.05
        c_in = _mix(theme.wire_on, (0, 0, 0), 0.15)
        c_out = _mix(theme.wire_on, (0, 0, 0), 0.35)
    else:
        r, off = 0.56, -0.07
        base = (0.85, 0.25, 0.22)
        c_in = _mix(base, (1, 1, 1), 0.35)
        c_out = _mix(base, (0, 0, 0), 0.2)
    grad = cairo.RadialGradient(cx - 0.15, cy + off - 0.18, 0.05, cx, cy + off, r)
    if down:   # inverted shading reads as pushed in
        grad.add_color_stop_rgb(0, *c_out)
        grad.add_color_stop_rgb(1, *c_in)
    else:
        grad.add_color_stop_rgb(0, *c_in)
        grad.add_color_stop_rgb(1, *c_out)
    cr.new_path()
    cr.arc(cx, cy + off, r, 0, 2 * math.pi)
    cr.set_source(grad)
    cr.fill_preserve()
    cr.set_source_rgb(*theme.fg)
    cr.set_line_width(lw * 0.8)
    cr.stroke()


def _draw_led(cr, comp, style, theme, input_values, lw):
    lit = bool(comp.state)
    cx, cy, r = 2.5, 1.0, 0.85
    in_on = bool(input_values[0]) if input_values else lit

    if lit:   # halo
        halo = cairo.RadialGradient(cx, cy, r * 0.6, cx, cy, r * 2.4)
        halo.add_color_stop_rgba(0, *theme.glow, 0.55)
        halo.add_color_stop_rgba(0.5, *theme.glow, 0.18)
        halo.add_color_stop_rgba(1, *theme.glow, 0.0)
        cr.new_path()
        cr.arc(cx, cy, r * 2.4, 0, 2 * math.pi)
        cr.set_source(halo)
        cr.fill()

    _stub(cr, 0.0, 1.0, cx - r, 1.0, in_on, theme, lw)

    cr.new_path()
    cr.arc(cx, cy, r, 0, 2 * math.pi)
    if lit:
        g = cairo.RadialGradient(cx - 0.2, cy - 0.25, 0.05, cx, cy, r)
        g.add_color_stop_rgb(0, 1.0, 1.0, 0.9)
        g.add_color_stop_rgb(0.45, 1.0, 0.93, 0.35)
        g.add_color_stop_rgb(1, *_mix(theme.glow, (1.0, 0.6, 0.0), 0.5))
        cr.set_source(g)
    else:
        dark = _is_dark(theme)
        base = (0.30, 0.31, 0.34) if dark else (0.62, 0.63, 0.66)
        g = cairo.RadialGradient(cx - 0.2, cy - 0.25, 0.05, cx, cy, r)
        g.add_color_stop_rgb(0, *_mix(base, (1, 1, 1), 0.3))
        g.add_color_stop_rgb(1, *base)
        cr.set_source(g)
    cr.fill_preserve()
    cr.set_source_rgb(*theme.fg)
    cr.set_line_width(lw)
    cr.stroke()

    if style == "EU":   # IEC lamp: circle with a diagonal cross
        d = r * math.sqrt(0.5)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(cx - d, cy - d)
        cr.line_to(cx + d, cy + d)
        cr.move_to(cx - d, cy + d)
        cr.line_to(cx + d, cy - d)
        cr.set_source_rgb(*theme.fg)
        cr.set_line_width(lw * 0.9)
        cr.stroke()
    elif lit:   # small specular highlight for the US bulb
        cr.new_path()
        cr.arc(cx - 0.28, cy - 0.3, 0.16, 0, 2 * math.pi)
        cr.set_source_rgba(1, 1, 1, 0.7)
        cr.fill()


# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------
def _draw_selection(cr, w, h, theme):
    m = 0.3
    cr.new_path()
    _rounded_rect(cr, -m, -m, w + 2 * m, h + 2 * m, 0.3)
    cr.set_source_rgba(*theme.selected, 0.08)
    cr.fill_preserve()
    cr.set_source_rgb(*theme.selected)
    cr.set_line_width(0.08)
    cr.set_dash([0.35, 0.2])
    cr.stroke()
    cr.set_dash([])


def _draw_component(cr, comp, style, theme, input_values, selected, pressed, lw):
    cr.save()
    cr.new_path()
    try:
        kind = comp.kind
        if kind == Kind.SWITCH:
            _draw_switch(cr, comp, style, theme, lw)
        elif kind == Kind.BUTTON:
            _draw_button(cr, comp, style, theme, pressed, lw)
        elif kind == Kind.LED:
            _draw_led(cr, comp, style, theme, input_values, lw)
        else:
            _draw_gate(cr, comp, style, theme, input_values, lw)
        if selected:
            _draw_selection(cr, *comp.size, theme)
    finally:
        cr.new_path()
        cr.restore()


def draw_component(cr, comp: Component, style: str, theme: Theme,
                   input_values: list[bool], selected: bool = False,
                   pressed: bool = False) -> None:
    """Draw ``comp`` in local grid units with its box at [0, w] x [0, h]."""
    _draw_component(cr, comp, style, theme, list(input_values or []),
                    selected, pressed, LINE_WIDTH)


PULSE_SPACING = 8.0   # grid units between travelling pulses on a powered wire
PULSE_SPEED = 2.5     # grid units per second (slow)
PULSE_RADIUS = 0.7    # grid units
PULSE_ALPHA = 0.55    # kept subtle on purpose


def _point_along(points, dist):
    """Point at arc length ``dist`` along a polyline (None if past the end)."""
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        seg = math.hypot(bx - ax, by - ay)
        if dist <= seg:
            t = 0.0 if seg == 0 else dist / seg
            return ax + (bx - ax) * t, ay + (by - ay) * t
        dist -= seg
    return None


def draw_wire_pulses(cr, points, theme: Theme, time_s: float) -> None:
    """Soft glowing pulses travelling along a powered wire from its source
    (first point) towards its destination (last point), e.g. a lamp."""
    if len(points) < 2:
        return
    total = sum(math.hypot(bx - ax, by - ay) for (ax, ay), (bx, by) in zip(points, points[1:]))
    if total <= 0:
        return
    cr.save()
    d = (time_s * PULSE_SPEED) % PULSE_SPACING
    while d <= total:
        pt = _point_along(points, d)
        if pt is not None:
            # fade in/out near the wire ends so pulses don't pop
            edge = min(d, total - d)
            fade = max(0.0, min(1.0, edge / 1.0))
            x, y = pt
            grad = cairo.RadialGradient(x, y, 0, x, y, PULSE_RADIUS)
            grad.add_color_stop_rgba(0.0, *theme.glow, PULSE_ALPHA * fade)
            grad.add_color_stop_rgba(0.45, *theme.glow, PULSE_ALPHA * 0.5 * fade)
            grad.add_color_stop_rgba(1.0, *theme.glow, 0.0)
            cr.set_source(grad)
            cr.new_path()
            cr.arc(x, y, PULSE_RADIUS, 0, 2 * math.pi)
            cr.fill()
        d += PULSE_SPACING
    cr.new_path()
    cr.restore()


def draw_wire(cr, points: list[tuple[float, float]], powered: bool,
              theme: Theme, selected: bool = False, time_s: float | None = None) -> None:
    """Draw a polyline wire in the current (grid-unit) user space. If the wire
    is powered and ``time_s`` (animation clock in seconds) is given, slow soft
    pulses travel along it from source to destination."""
    if len(points) < 2:
        return
    cr.save()

    def path():
        cr.new_path()
        cr.move_to(*points[0])
        for p in points[1:]:
            cr.line_to(*p)

    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    if selected:
        path()
        cr.set_source_rgba(*theme.selected, 0.45)
        cr.set_line_width(0.55)
        cr.stroke()
    if powered:
        path()
        cr.set_source_rgba(*theme.glow, 0.25)
        cr.set_line_width(0.5)
        cr.stroke()
        path()
        cr.set_source_rgba(*theme.glow, 0.25)
        cr.set_line_width(0.3)
        cr.stroke()
        path()
        cr.set_source_rgb(*theme.wire_on)
        cr.set_line_width(0.14)
        cr.stroke()
        if time_s is not None:
            draw_wire_pulses(cr, points, theme, time_s)
    else:
        path()
        cr.set_source_rgb(*theme.wire_off)
        cr.set_line_width(LINE_WIDTH)
        cr.stroke()
    # end dots so joints/pins read clearly
    col = theme.wire_on if powered else theme.wire_off
    cr.set_source_rgb(*col)
    for p in (points[0], points[-1]):
        cr.new_path()
        cr.arc(p[0], p[1], 0.13, 0, 2 * math.pi)
        cr.fill()
    cr.new_path()
    cr.restore()


def draw_pin_highlight(cr, x: float, y: float, theme: Theme) -> None:
    """Hover ring for a pin while wiring."""
    cr.save()
    cr.new_path()
    cr.arc(x, y, 0.45, 0, 2 * math.pi)
    cr.set_source_rgba(*theme.selected, 0.25)
    cr.fill_preserve()
    cr.set_source_rgb(*theme.selected)
    cr.set_line_width(0.1)
    cr.stroke()
    cr.arc(x, y, 0.14, 0, 2 * math.pi)
    cr.fill()
    cr.restore()


def draw_palette_icon(cr, kind, style: str, theme: Theme,
                      width: float, height: float) -> None:
    """Small icon of ``kind`` fitted (centred) into a width x height pixel box
    whose top-left is the current origin. ``kind`` is a gate ``Kind`` or one
    of the annotation tool names "FRAME", "TEXT", "TABLE", "TRUTH_TABLE",
    "DESIGN_TABLE"."""
    name = getattr(kind, "value", kind)
    if name in ANNOTATION_ICON_KINDS:
        _draw_annotation_icon(cr, name, theme, width, height)
        return
    comp = Component(0, Kind(kind), 0, 0, 2)
    w, h = comp.size
    pad = 0.08
    scale = min(width * (1 - 2 * pad) / w, height * (1 - 2 * pad) / h)
    if scale <= 0:
        return
    cr.save()
    cr.translate((width - w * scale) / 2, (height - h * scale) / 2)
    cr.scale(scale, scale)
    # keep strokes at least ~1.3 px wide at small sizes
    lw = max(LINE_WIDTH, 1.3 / scale)
    _draw_component(cr, comp, style, theme, [False] * comp.input_count,
                    False, False, lw)
    cr.restore()


# --------------------------------------------------------------------------
# annotations: comment frames, text boxes, tables; wire waypoints; labels
# --------------------------------------------------------------------------
FRAME_TITLE_H = 2.0      # grid units: height of a comment frame's title bar (drag handle)
RESIZE_HANDLE = 1.0      # grid units: size of the square resize grip (bottom-right corner)
ANNOTATION_ICON_KINDS = ("FRAME", "TEXT", "TABLE", "TRUTH_TABLE", "DESIGN_TABLE")

FONT_FAMILY = "Sans"
_PK = 64.0               # Pango is laid out at 64x so hinting/rounding stays negligible

_FRAME_RGB = {
    "yellow": (0.96, 0.74, 0.10),
    "blue": (0.26, 0.56, 0.96),
    "green": (0.22, 0.70, 0.40),
    "red": (0.92, 0.32, 0.30),
    "purple": (0.62, 0.42, 0.90),
    "gray": (0.56, 0.58, 0.63),
}


def frame_color(name: str, theme) -> RGB:
    """Accent colour of a comment frame (one of FRAME_COLORS)."""
    rgb = _FRAME_RGB.get(name, _FRAME_RGB[FRAME_COLORS[0]])
    if _is_dark(theme):   # a touch brighter so it reads on dark backgrounds
        return _mix(rgb, (1.0, 1.0, 1.0), 0.12)
    return _mix(rgb, (0.0, 0.0, 0.0), 0.08)


def _font_options() -> cairo.FontOptions:
    fo = cairo.FontOptions()
    fo.set_hint_metrics(cairo.HINT_METRICS_OFF)
    fo.set_hint_style(cairo.HINT_STYLE_NONE)
    fo.set_antialias(cairo.ANTIALIAS_GRAY)
    return fo


_FONT_OPTIONS = _font_options()


def _make_layout(cr, text, size, bold=False, width=None, max_lines=0,
                 align=Pango.Alignment.LEFT, ellipsize=False, max_height=None, italic=False):
    """Pango layout for ``text`` in a context already scaled by 1/_PK."""
    layout = PangoCairo.create_layout(cr)
    PangoCairo.context_set_font_options(layout.get_context(), _FONT_OPTIONS)
    layout.context_changed()
    desc = Pango.FontDescription.from_string(FONT_FAMILY)
    desc.set_absolute_size(size * _PK * Pango.SCALE)
    desc.set_weight(Pango.Weight.BOLD if bold else Pango.Weight.NORMAL)
    if italic:
        desc.set_style(Pango.Style.ITALIC)
    layout.set_font_description(desc)
    if width is not None:
        layout.set_width(max(1, int(width * _PK * Pango.SCALE)))
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        layout.set_ellipsize(Pango.EllipsizeMode.END)
    if max_lines:
        layout.set_height(-max_lines)
    elif max_height is not None:   # drop lines that do not fit, ellipsize the last one
        layout.set_ellipsize(Pango.EllipsizeMode.END)
        layout.set_height(max(1, int(max_height * _PK * Pango.SCALE)))
    layout.set_alignment(align)
    layout.set_text(text, -1)
    return layout


def _text(cr, text, x, y, size, *, bold=False, width=None, max_lines=0,
          align="left", ellipsize=False, anchor_x=0.0, anchor_y=0.0, max_height=None,
          italic=False):
    """Draw ``text`` with Pango in grid units using the current source.

    (x, y) is the anchor point; ``anchor_x``/``anchor_y`` in [0, 1] pick which
    point of the text's logical box lands there (0 = left/top, 0.5 = centre,
    1 = right/bottom). With ``width`` the text wraps (or ellipsizes) and is
    aligned inside that width. Returns the logical (w, h) in grid units."""
    if not text:
        return 0.0, 0.0
    pal = {"left": Pango.Alignment.LEFT, "center": Pango.Alignment.CENTER,
           "right": Pango.Alignment.RIGHT}[align]
    cr.save()
    cr.translate(x, y)
    cr.scale(1 / _PK, 1 / _PK)
    layout = _make_layout(cr, text, size, bold, width, max_lines, pal, ellipsize,
                          max_height, italic)
    _ink, logical = layout.get_extents()
    lw = (width * _PK) if width is not None else logical.width / Pango.SCALE
    lh = logical.height / Pango.SCALE
    lx = 0.0 if width is not None else logical.x / Pango.SCALE
    cr.move_to(-lx - anchor_x * lw, -anchor_y * lh)
    PangoCairo.show_layout(cr, layout)
    cr.new_path()
    cr.restore()
    return lw / _PK, lh / _PK


def _resize_grip(cr, w, h, color):
    """Three diagonal lines filling the RESIZE_HANDLE square at (w, h)."""
    s = RESIZE_HANDLE
    cr.save()
    cr.set_source_rgb(*color)
    cr.set_line_width(0.09)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for f in (0.25, 0.5, 0.75):
        d = s * f
        cr.move_to(w - d - 0.12, h - 0.12)
        cr.line_to(w - 0.12, h - d - 0.12)
    cr.stroke()
    cr.restore()


def draw_frame(cr, ann: Annotation, theme: Theme, selected: bool = False) -> None:
    """Comment frame in local units: box [0, w] x [0, h]."""
    w, h = ann.size
    col = frame_color(ann.color, theme)
    dark = _is_dark(theme)
    r = 0.45
    lines = (ann.text or "").split("\n")
    title, body = lines[0], "\n".join(lines[1:]).strip("\n")
    cr.save()
    cr.new_path()
    # translucent body
    _rounded_rect(cr, 0, 0, w, h, r)
    cr.set_source_rgba(*col, 0.14 if dark else 0.10)
    cr.fill()
    # title bar (rounded top corners only)
    th = min(FRAME_TITLE_H, h)
    cr.save()
    cr.rectangle(0, 0, w, th)
    cr.clip()
    _rounded_rect(cr, 0, 0, w, h, r)
    cr.set_source_rgba(*col, 0.32 if dark else 0.30)
    cr.fill()
    cr.restore()
    cr.move_to(0, th)
    cr.line_to(w, th)
    cr.set_source_rgba(*col, 0.55)
    cr.set_line_width(0.05)
    cr.stroke()
    # border
    _rounded_rect(cr, 0.04, 0.04, w - 0.08, h - 0.08, r)
    cr.set_source_rgb(*(theme.selected if selected else col))
    cr.set_line_width(0.12 if selected else 0.08)
    cr.stroke()
    # title
    pad = 0.5
    if title:
        cr.save()
        cr.rectangle(0, 0, w, th)
        cr.clip()
        cr.set_source_rgb(*theme.fg)
        _text(cr, title, pad, th / 2, 1.0, bold=True, width=max(0.5, w - 2 * pad),
              max_lines=1, ellipsize=True, anchor_y=0.5)
        cr.restore()
    # comment body
    if body and h > th:
        cr.save()
        cr.rectangle(0.1, th, w - 0.2, h - th - 0.1)
        cr.clip()
        cr.set_source_rgba(*theme.fg, 0.85)
        _text(cr, body, pad, th + 0.4, 0.8, width=max(0.5, w - 2 * pad),
              max_height=max(0.8, h - th - 0.6))
        cr.restore()
    if selected:
        _resize_grip(cr, w, h, theme.selected)
    cr.new_path()
    cr.restore()


def draw_textbox(cr, ann: Annotation, theme: Theme, selected: bool = False) -> None:
    """Free text box in local units: box [0, w] x [0, h]."""
    w, h = ann.size
    pad = 0.2
    cr.save()
    cr.new_path()
    if selected:
        cr.rectangle(0, 0, w, h)
        cr.set_source_rgba(*theme.selected, 0.06)
        cr.fill_preserve()
        cr.set_source_rgb(*theme.selected)
        cr.set_line_width(0.07)
        cr.set_dash([0.35, 0.2])
        cr.stroke()
        cr.set_dash([])
    cr.save()
    cr.rectangle(0, 0, w, h)
    cr.clip()
    size = max(0.3, float(ann.font_size or 1.0))
    if ann.text:
        cr.set_source_rgb(*theme.fg)
        _text(cr, ann.text, pad, pad, size, width=max(0.5, w - 2 * pad),
              max_height=max(size, h - 2 * pad))
    else:
        cr.set_source_rgba(*theme.fg, 0.35)
        _text(cr, "Text", pad, pad, size, width=max(0.5, w - 2 * pad))
    cr.restore()
    if selected:
        _resize_grip(cr, w, h, theme.selected)
    cr.new_path()
    cr.restore()


ERROR_RGB = (0.86, 0.20, 0.20)
DONT_CARE_CELLS = ("x", "X", "-", "?", "*")


def _gate_glyph(cr, x, y, w, h, color, lw):
    """Tiny AND gate (D shape with an input pair and an output stub) in the
    box (x, y, w, h); used to mark design tables."""
    r = h / 2
    bx0 = x + w * 0.22
    bx1 = max(bx0, x + w * 0.84 - r)
    cr.save()
    cr.set_source_rgb(*color)
    cr.set_line_width(lw)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.move_to(bx0, y)
    cr.line_to(bx1, y)
    cr.arc(bx1, y + r, r, -math.pi / 2, math.pi / 2)
    cr.line_to(bx0, y + h)
    cr.close_path()
    cr.stroke()
    for fy in (0.3, 0.7):
        cr.move_to(x, y + h * fy)
        cr.line_to(bx0, y + h * fy)
    cr.move_to(bx1 + r, y + r)
    cr.line_to(x + w, y + r)
    cr.stroke()
    cr.restore()


def draw_table(cr, ann: Annotation, theme: Theme, selected: bool = False,
               editing_cell=None, active_row=None) -> None:
    """Table in local units: box [0, w] x [0, h]; rows TABLE_ROW_H tall.

    ``active_row`` highlights that row (the current input state); by default
    live truth tables use their own ``ann.active_row``. Design tables
    (``ann.synth``) get coloured output cells, a gate marker in the header
    and, if their last build failed, a red border and the error below."""
    w, h = ann.size
    synth = getattr(ann, "synth", False)
    synth_error = synth and not getattr(ann, "synth_ok", True)
    if active_row is None:
        active_row = ann.active_row if ann.auto else -1
    rows, cols = ann.rows, ann.cols
    widths = list(ann.col_widths)
    xs = [0.0]
    for cw in widths:
        xs.append(xs[-1] + cw)
    dark = _is_dark(theme)
    line_col = _mix(theme.body, theme.fg, 0.30)
    strong_col = _mix(theme.body, theme.fg, 0.55)
    header = ann.header and rows > 0
    cr.save()
    cr.new_path()
    # background
    cr.rectangle(0, 0, w, h)
    cr.set_source_rgb(*theme.body)
    cr.fill()
    if header:
        cr.rectangle(0, 0, w, TABLE_ROW_H)
        cr.set_source_rgb(*_mix(theme.body, theme.fg, 0.12 if dark else 0.08))
        cr.fill()
    if synth and 0 < ann.split_col < cols and rows > 1:   # tinted, clickable output cells
        y_top = TABLE_ROW_H if header else 0.0
        cr.rectangle(xs[ann.split_col], y_top, w - xs[ann.split_col], h - y_top)
        cr.set_source_rgba(*frame_color("green", theme), 0.10 if dark else 0.07)
        cr.fill()
    # live input-state row
    if 0 <= active_row < rows and not (header and active_row == 0):
        y0 = active_row * TABLE_ROW_H
        cr.rectangle(0, y0, w, TABLE_ROW_H)
        cr.set_source_rgba(*theme.glow, 0.30)
        cr.fill()
        cr.rectangle(0.04, y0 + 0.04, 0.22, TABLE_ROW_H - 0.08)
        cr.set_source_rgb(*theme.wire_on)
        cr.fill()
    # grid lines
    cr.set_source_rgb(*line_col)
    cr.set_line_width(0.05)
    for r in range(1, rows):
        cr.move_to(0, r * TABLE_ROW_H)
        cr.line_to(w, r * TABLE_ROW_H)
    for c in range(1, cols):
        if c == ann.split_col:
            continue
        cr.move_to(xs[c], 0)
        cr.line_to(xs[c], h)
    cr.stroke()
    if header and rows > 1:   # firmer line under the header
        cr.move_to(0, TABLE_ROW_H)
        cr.line_to(w, TABLE_ROW_H)
        cr.set_source_rgb(*strong_col)
        cr.set_line_width(0.08)
        cr.stroke()
    if 0 < ann.split_col < cols:   # double line between inputs and outputs
        sx = xs[ann.split_col]
        cr.set_source_rgb(*strong_col)
        cr.set_line_width(0.06)
        for dx in (-0.09, 0.09):
            cr.move_to(sx + dx, 0)
            cr.line_to(sx + dx, h)
        cr.stroke()
    # cells
    size = 0.9
    inset = 0.2
    for r, row in enumerate(ann.cells):
        is_head = header and r == 0
        for c in range(cols):
            text = row[c] if c < len(row) else ""
            if not text:
                continue
            x0, cw = xs[c], widths[c]
            y0 = r * TABLE_ROW_H
            bold = is_head
            italic = False
            value_cell = not is_head and (ann.auto or (synth and c >= ann.split_col))
            if value_cell and text.strip() == "1":
                cr.set_source_rgb(*(theme.wire_on if dark
                                    else _mix(theme.wire_on, (0, 0, 0), 0.08)))
                bold = True
            elif value_cell and text.strip() in DONT_CARE_CELLS:
                cr.set_source_rgb(*_mix(theme.fg, theme.body, 0.40))
                italic = synth
            elif value_cell and text.strip() == "0":
                cr.set_source_rgb(*_mix(theme.fg, theme.body, 0.30))
            else:
                cr.set_source_rgb(*theme.fg)
            cr.save()
            cr.rectangle(x0, y0, cw, TABLE_ROW_H)
            cr.clip()
            _text(cr, text, x0 + inset, y0 + TABLE_ROW_H / 2, size, bold=bold,
                  width=max(0.2, cw - 2 * inset), max_lines=1, ellipsize=True,
                  align="center", anchor_y=0.5, italic=italic)
            cr.restore()
    # "design" marker (tiny gate) just above the top-right corner, clear of
    # the header text
    if synth:
        _gate_glyph(cr, w - 1.0, -0.72, 0.9, 0.55, frame_color("green", theme), 0.09)
    # "live" marker (circular arrow) in the header's top-right corner
    if ann.auto and header and cols:
        cr.save()
        cr.set_source_rgba(*theme.selected, 0.9)
        cr.set_line_width(0.08)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cx, cy, rr = w - 0.42, 0.42, 0.22
        a_end = math.radians(-60)
        cr.arc(cx, cy, rr, 0.0, a_end)   # ~300 degree sweep ending top-right
        cr.stroke()
        ax, ay = cx + rr * math.cos(a_end), cy + rr * math.sin(a_end)
        cr.move_to(ax - 0.14, ay - 0.06)
        cr.line_to(ax + 0.02, ay + 0.02)
        cr.line_to(ax + 0.04, ay - 0.16)
        cr.stroke()
        cr.restore()
    # editing cell
    if editing_cell is not None:
        er, ec = editing_cell
        if 0 <= er < rows and 0 <= ec < cols:
            cr.rectangle(xs[ec] + 0.06, er * TABLE_ROW_H + 0.06,
                         widths[ec] - 0.12, TABLE_ROW_H - 0.12)
            cr.set_source_rgb(*theme.selected)
            cr.set_line_width(0.12)
            cr.stroke()
    # outer border
    cr.rectangle(0.04, 0.04, w - 0.08, h - 0.08)
    if synth_error:
        cr.set_source_rgb(*ERROR_RGB)
        cr.set_line_width(0.16)
    else:
        cr.set_source_rgb(*(theme.selected if selected else _mix(theme.body, theme.fg, 0.6)))
        cr.set_line_width(0.12 if selected else 0.08)
    cr.stroke()
    if synth_error and ann.synth_info:   # error message just below the table
        cr.set_source_rgb(*(_mix(ERROR_RGB, (1, 1, 1), 0.2) if dark else ERROR_RGB))
        _text(cr, "\u26a0 " + ann.synth_info, 0.1, h + 0.3, 0.8, bold=True,
              width=max(w, 14.0), max_lines=3, ellipsize=True)
    cr.new_path()
    cr.restore()


def draw_waypoint(cr, x: float, y: float, theme: Theme, powered: bool = False,
                  active: bool = False) -> None:
    """Handle at a wire bend; (x, y) in absolute grid units."""
    col = theme.wire_on if powered else theme.wire_off
    cr.save()
    cr.new_path()
    if active:
        s = 0.5
        cr.rectangle(x - s / 2, y - s / 2, s, s)
        cr.set_source_rgb(*theme.background)
        cr.fill_preserve()
        cr.set_source_rgb(*theme.selected)
        cr.set_line_width(0.08)
        cr.stroke()
        cr.arc(x, y, 0.1, 0, 2 * math.pi)
        cr.set_source_rgb(*col)
        cr.fill()
    else:
        cr.arc(x, y, 0.18, 0, 2 * math.pi)
        cr.set_source_rgb(*col)
        cr.fill()
    cr.new_path()
    cr.restore()


def draw_label(cr, comp: Component, text: str, theme: Theme) -> None:
    """Component label in the component's local units (box [0, w] x [0, h])."""
    if not text:
        return
    w, h = comp.size
    size = 0.9
    cr.save()
    cr.new_path()
    cr.set_source_rgb(*_mix(theme.fg, theme.background, 0.15))
    if comp.kind in SOURCE_KINDS:
        _text(cr, text, -0.3, h / 2, size, bold=True, anchor_x=1.0, anchor_y=0.5)
    elif comp.kind == Kind.LED:
        _text(cr, text, w + 0.3, h / 2, size, bold=True, anchor_x=0.0, anchor_y=0.5)
    else:
        _text(cr, text, w / 2, -0.15, size, anchor_x=0.5, anchor_y=1.0)
    cr.restore()


def _draw_annotation_icon(cr, name, theme, width, height):
    """Palette icons for the annotation tools, drawn in a 10 x 8 design box."""
    bw, bh = 10.0, 8.0
    pad = 0.08
    scale = min(width * (1 - 2 * pad) / bw, height * (1 - 2 * pad) / bh)
    if scale <= 0:
        return
    cr.save()
    cr.translate((width - bw * scale) / 2, (height - bh * scale) / 2)
    cr.scale(scale, scale)
    lw = max(0.35, 1.3 / scale)
    cr.new_path()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    if name == "FRAME":
        col = frame_color("yellow", theme)
        _rounded_rect(cr, 0.5, 0.8, 9, 6.4, 0.8)
        cr.set_source_rgba(*col, 0.18)
        cr.fill()
        cr.save()
        cr.rectangle(0.5, 0.8, 9, 2.0)
        cr.clip()
        _rounded_rect(cr, 0.5, 0.8, 9, 6.4, 0.8)
        cr.set_source_rgba(*col, 0.55)
        cr.fill()
        cr.restore()
        _rounded_rect(cr, 0.5, 0.8, 9, 6.4, 0.8)
        cr.set_source_rgb(*col)
        cr.set_line_width(lw)
        cr.stroke()
        cr.set_source_rgb(*theme.fg)
        cr.move_to(1.6, 1.8)
        cr.line_to(5.0, 1.8)
        cr.stroke()
        cr.set_source_rgba(*theme.fg, 0.45)
        for yy, x1 in ((4.0, 7.8), (5.6, 6.0)):
            cr.move_to(1.6, yy)
            cr.line_to(x1, yy)
        cr.stroke()
    elif name == "TEXT":
        cr.set_source_rgb(*theme.fg)
        _text(cr, "T", 3.2, 4.0, 7.0, bold=True, anchor_x=0.5, anchor_y=0.5)
        cr.set_line_width(lw)
        cr.set_source_rgba(*theme.fg, 0.5)
        for yy, x1 in ((2.4, 9.3), (4.2, 9.3), (6.0, 8.0)):
            cr.move_to(6.4, yy)
            cr.line_to(x1, yy)
        cr.stroke()
    elif name == "DESIGN_TABLE":
        # small truth table -> arrow -> gate
        x0, y0, tw, th = 0.3, 1.0, 4.6, 6.0
        nr = 4
        rh, cw = th / nr, tw / 2
        cr.rectangle(x0, y0, tw, th)
        cr.set_source_rgb(*theme.body)
        cr.fill()
        cr.rectangle(x0, y0, tw, rh)
        cr.set_source_rgb(*_mix(theme.body, theme.fg, 0.18))
        cr.fill()
        for r in (1, 3):
            cr.rectangle(x0 + cw + cw * 0.3, y0 + r * rh + rh * 0.25, cw * 0.4, rh * 0.5)
        cr.set_source_rgb(*theme.wire_on)
        cr.fill()
        cr.set_source_rgb(*_mix(theme.body, theme.fg, 0.45))
        cr.set_line_width(lw * 0.7)
        for r in range(1, nr):
            cr.move_to(x0, y0 + r * rh)
            cr.line_to(x0 + tw, y0 + r * rh)
        cr.move_to(x0 + cw, y0)
        cr.line_to(x0 + cw, y0 + th)
        cr.stroke()
        cr.rectangle(x0, y0, tw, th)
        cr.set_source_rgb(*theme.fg)
        cr.set_line_width(lw)
        cr.stroke()
        green = frame_color("green", theme)
        cr.set_source_rgb(*green)   # arrow
        cr.set_line_width(lw)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.move_to(5.3, 4.0)
        cr.line_to(6.5, 4.0)
        cr.stroke()
        cr.move_to(6.0, 3.4)
        cr.line_to(6.6, 4.0)
        cr.line_to(6.0, 4.6)
        cr.stroke()
        _gate_glyph(cr, 6.7, 2.6, 3.1, 2.8, theme.fg, lw)
    else:
        truth = name == "TRUTH_TABLE"
        x0, y0, tw, th = 0.5, 0.8, 9.0, 6.4
        nr, nc = 4, 3
        rh, cw = th / nr, tw / nc
        cr.rectangle(x0, y0, tw, th)
        cr.set_source_rgb(*theme.body)
        cr.fill()
        cr.rectangle(x0, y0, tw, rh)
        cr.set_source_rgb(*_mix(theme.body, theme.fg, 0.18))
        cr.fill()
        if truth:   # highlighted active row + "1" cells
            cr.rectangle(x0, y0 + 2 * rh, tw, rh)
            cr.set_source_rgba(*theme.glow, 0.45)
            cr.fill()
            for (r, c) in ((2, 0), (2, 2), (3, 1)):
                cr.rectangle(x0 + c * cw + cw * 0.3, y0 + r * rh + rh * 0.25,
                             cw * 0.4, rh * 0.5)
            cr.set_source_rgb(*theme.wire_on)
            cr.fill()
        cr.set_source_rgb(*_mix(theme.body, theme.fg, 0.45))
        cr.set_line_width(lw * 0.7)
        for r in range(1, nr):
            cr.move_to(x0, y0 + r * rh)
            cr.line_to(x0 + tw, y0 + r * rh)
        for c in range(1, nc):
            if truth and c == 2:
                continue
            cr.move_to(x0 + c * cw, y0)
            cr.line_to(x0 + c * cw, y0 + th)
        cr.stroke()
        if truth:   # double line before the output column
            cr.set_source_rgb(*theme.fg)
            cr.set_line_width(lw * 0.6)
            for dx in (-0.3, 0.3):
                cr.move_to(x0 + 2 * cw + dx, y0)
                cr.line_to(x0 + 2 * cw + dx, y0 + th)
            cr.stroke()
        cr.rectangle(x0, y0, tw, th)
        cr.set_source_rgb(*theme.fg)
        cr.set_line_width(lw)
        cr.stroke()
    cr.new_path()
    cr.restore()
