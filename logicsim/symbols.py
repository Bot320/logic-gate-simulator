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

from .model import (
    Component,
    INVERTED_KINDS,
    Kind,
    MULTI_INPUT_KINDS,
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


def draw_wire(cr, points: list[tuple[float, float]], powered: bool,
              theme: Theme, selected: bool = False) -> None:
    """Draw a polyline wire in the current (grid-unit) user space."""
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
    whose top-left is the current origin."""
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
