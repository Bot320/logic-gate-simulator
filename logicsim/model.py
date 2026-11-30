"""Circuit model and simulation engine (no GTK dependency).

Coordinate contract shared by the renderer (symbols.py) and the UI (app.py):

* All geometry is in *grid units*. The UI multiplies by its pixel-per-unit scale.
* A component occupies the box [x, x+w] x [y, y+h] where (x, y) is its
  integer top-left grid position and (w, h) comes from ``Component.size``.
* Pin positions are given *relative to the component's top-left corner* by
  ``Component.input_pin_pos(i)`` / ``Component.output_pin_pos(i)`` and always
  land on integer grid points, so wires snap neatly.
* Gate layout (w=6): input stubs run x=0..1, the body spans x=1..5,
  the output stub runs x=5..6 (inverted gates put their bubble at the start
  of that stub).
* SWITCH/BUTTON (w=4, h=2): body x=0..3, output stub x=3..4 at y=1.
* LED (w=4, h=2): input stub x=0..1 at y=1, lamp body x=1..4.
* Wires may carry ``waypoints``: absolute integer grid points the wire is
  routed through, in order, between the source pin and the destination pin.
* Annotations (comment frames, text boxes, tables) live in
  ``Circuit.annotations`` and occupy [x, x+w] x [y, y+h] (``Annotation.size``).
  Draw order: frames, wires, components, text boxes and tables on top.
"""
from __future__ import annotations

import json
import string
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable


class Kind(str, Enum):
    AND = "AND"
    OR = "OR"
    NOT = "NOT"
    NAND = "NAND"
    NOR = "NOR"
    XOR = "XOR"
    XNOR = "XNOR"
    BUFFER = "BUFFER"
    SWITCH = "SWITCH"   # toggle switch: click flips its output
    BUTTON = "BUTTON"   # momentary push button: high only while held
    LED = "LED"         # lamp: lights up when its input is high


MULTI_INPUT_KINDS = {Kind.AND, Kind.OR, Kind.NAND, Kind.NOR, Kind.XOR, Kind.XNOR}
SINGLE_INPUT_GATES = {Kind.NOT, Kind.BUFFER}
GATE_KINDS = MULTI_INPUT_KINDS | SINGLE_INPUT_GATES
SOURCE_KINDS = {Kind.SWITCH, Kind.BUTTON}
INVERTED_KINDS = {Kind.NOT, Kind.NAND, Kind.NOR, Kind.XNOR}
MIN_INPUTS, MAX_INPUTS = 2, 8

GATE_WIDTH = 6
MAX_TRUTH_TABLE_INPUTS = 10   # 1024 rows


def evaluate(kind: Kind, inputs: list[bool]) -> bool:
    """Pure logic function for a gate kind."""
    if kind == Kind.AND:
        return all(inputs)
    if kind == Kind.OR:
        return any(inputs)
    if kind == Kind.NAND:
        return not all(inputs)
    if kind == Kind.NOR:
        return not any(inputs)
    if kind == Kind.XOR:
        return sum(inputs) % 2 == 1
    if kind == Kind.XNOR:
        return sum(inputs) % 2 == 0
    if kind == Kind.NOT:
        return not inputs[0]
    if kind == Kind.BUFFER:
        return inputs[0]
    raise ValueError(f"{kind} is not a gate")


@dataclass
class Component:
    id: int
    kind: Kind
    x: int = 0
    y: int = 0
    n_inputs: int = 2          # only meaningful for MULTI_INPUT_KINDS
    state: bool = False        # SWITCH/BUTTON: user-set value; LED: lit
    outputs: list[bool] = field(default_factory=list)
    label: str = ""            # user label; empty = use Circuit.display_label default

    def __post_init__(self) -> None:
        self.kind = Kind(self.kind)
        if self.kind in MULTI_INPUT_KINDS:
            self.n_inputs = max(MIN_INPUTS, min(MAX_INPUTS, self.n_inputs))
        if not self.outputs:
            self.outputs = [False] * self.output_count

    # ---- pin counts -------------------------------------------------------
    @property
    def input_count(self) -> int:
        if self.kind in MULTI_INPUT_KINDS:
            return self.n_inputs
        if self.kind in SINGLE_INPUT_GATES or self.kind == Kind.LED:
            return 1
        return 0

    @property
    def output_count(self) -> int:
        return 0 if self.kind == Kind.LED else 1

    # ---- geometry (grid units, relative to top-left) ---------------------
    @property
    def size(self) -> tuple[int, int]:
        if self.kind in MULTI_INPUT_KINDS:
            return GATE_WIDTH, 2 * self.n_inputs
        if self.kind in SINGLE_INPUT_GATES:
            return GATE_WIDTH, 2
        return 4, 2   # SWITCH, BUTTON, LED

    def input_pin_pos(self, i: int) -> tuple[int, int]:
        if self.kind in MULTI_INPUT_KINDS:
            return 0, 2 * i + 1
        return 0, 1

    def output_pin_pos(self, i: int = 0) -> tuple[int, int]:
        w, h = self.size
        return w, h // 2

    def abs_input_pin(self, i: int) -> tuple[int, int]:
        px, py = self.input_pin_pos(i)
        return self.x + px, self.y + py

    def abs_output_pin(self, i: int = 0) -> tuple[int, int]:
        px, py = self.output_pin_pos(i)
        return self.x + px, self.y + py

    def contains(self, gx: float, gy: float) -> bool:
        w, h = self.size
        return self.x <= gx <= self.x + w and self.y <= gy <= self.y + h

    @property
    def powered(self) -> bool:
        """True if this component should glow (output high / LED lit)."""
        if self.kind == Kind.LED:
            return self.state
        return any(self.outputs)

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind.value, "x": self.x, "y": self.y,
                "n_inputs": self.n_inputs, "label": self.label,
                "state": self.state if self.kind == Kind.SWITCH else False}


@dataclass(eq=False)
class Wire:
    """A connection from an output to an input. Compared by identity, so a
    wire stays the same object while its waypoints are edited."""
    src: int        # component id (driver)
    src_pin: int    # output index
    dst: int        # component id (receiver)
    dst_pin: int    # input index
    waypoints: list[tuple[int, int]] = field(default_factory=list)  # absolute grid points

    def to_dict(self) -> dict:
        return {"src": self.src, "src_pin": self.src_pin,
                "dst": self.dst, "dst_pin": self.dst_pin,
                "waypoints": [list(p) for p in self.waypoints]}


# --------------------------------------------------------------------------
# annotations: comment frames, text boxes and tables
# --------------------------------------------------------------------------
class AnnotationKind(str, Enum):
    FRAME = "FRAME"   # comment box: coloured rectangle with a title/comment, groups items
    TEXT = "TEXT"     # free text box
    TABLE = "TABLE"   # grid of editable cells; auto=True makes it a live truth table


FRAME_COLORS = ("yellow", "blue", "green", "red", "purple", "gray")
TABLE_ROW_H = 2           # grid units per table row
DEFAULT_COL_W = 3         # grid units per table column
MIN_FRAME_W, MIN_FRAME_H = 6, 4
MIN_TEXT_W, MIN_TEXT_H = 3, 2


@dataclass(eq=False)
class Annotation:
    id: int
    kind: AnnotationKind
    x: int = 0
    y: int = 0
    w: int = 16          # FRAME/TEXT only; TABLE size derives from its cells
    h: int = 10
    text: str = ""       # FRAME: comment (first line = title); TEXT: body
    color: str = "yellow"   # FRAME: one of FRAME_COLORS
    font_size: float = 1.0  # TEXT: in grid units
    cells: list[list[str]] = field(default_factory=list)   # TABLE: rows of strings
    col_widths: list[int] = field(default_factory=list)    # TABLE: grid units per column
    header: bool = True     # TABLE: first row drawn as a header
    auto: bool = False      # TABLE: live truth table, regenerated from the circuit
    split_col: int = 0      # TABLE: columns < split_col are inputs (double line before it)
    active_row: int = -1    # TABLE (auto): row matching the current input state, -1 = none
    synth: bool = False     # TABLE: design table - the circuit is built from it (build_from_table)
    generated: list[int] = field(default_factory=list)   # ids of items built from this table
    gen_origin: tuple[int, int] | None = None            # top-left of the built circuit
    synth_info: str = ""    # transient: expressions of the last build, or the error message
    synth_ok: bool = True   # transient: False if the last build failed (synth_info says why)

    def __post_init__(self) -> None:
        self.kind = AnnotationKind(self.kind)
        if self.color not in FRAME_COLORS:
            self.color = FRAME_COLORS[0]
        if self.kind == AnnotationKind.TABLE:
            if not self.cells:
                self.cells = [["" for _ in range(3)] for _ in range(3)]
            self._fix_widths()

    def _fix_widths(self) -> None:
        cols = self.cols
        self.col_widths = (list(self.col_widths) + [DEFAULT_COL_W] * cols)[:cols]

    @property
    def rows(self) -> int:
        return len(self.cells)

    @property
    def cols(self) -> int:
        return max((len(r) for r in self.cells), default=0)

    @property
    def size(self) -> tuple[int, int]:
        if self.kind == AnnotationKind.TABLE:
            return sum(self.col_widths), TABLE_ROW_H * self.rows
        return self.w, self.h

    def contains(self, gx: float, gy: float) -> bool:
        w, h = self.size
        return self.x <= gx <= self.x + w and self.y <= gy <= self.y + h

    def resize(self, w: int, h: int) -> None:
        """FRAME/TEXT only (tables grow by rows/columns)."""
        mw, mh = (MIN_FRAME_W, MIN_FRAME_H) if self.kind == AnnotationKind.FRAME else (MIN_TEXT_W, MIN_TEXT_H)
        self.w, self.h = max(mw, int(w)), max(mh, int(h))

    # ---- table helpers ---------------------------------------------------
    def cell_at(self, gx: float, gy: float) -> tuple[int, int] | None:
        """(row, col) of the cell under an absolute grid point, or None."""
        if self.kind != AnnotationKind.TABLE or not self.contains(gx, gy):
            return None
        row = min(self.rows - 1, int((gy - self.y) // TABLE_ROW_H))
        x = self.x
        for col, cw in enumerate(self.col_widths):
            if gx <= x + cw:
                return row, col
            x += cw
        return row, self.cols - 1

    def cell_rect(self, row: int, col: int) -> tuple[int, int, int, int]:
        """Absolute (x, y, w, h) of a cell."""
        return (self.x + sum(self.col_widths[:col]), self.y + row * TABLE_ROW_H,
                self.col_widths[col], TABLE_ROW_H)

    def set_cell(self, row: int, col: int, text: str) -> None:
        self.cells[row][col] = text
        self.auto = False   # editing a truth table turns it into a plain table

    def add_row(self, index: int | None = None) -> None:
        index = self.rows if index is None else index
        self.cells.insert(index, [""] * self.cols)
        self.auto = False

    def remove_row(self, index: int) -> None:
        if self.rows > 1:
            del self.cells[index]
            self.auto = False

    def add_col(self, index: int | None = None) -> None:
        index = self.cols if index is None else index
        for r in self.cells:
            r.insert(index, "")
        self.col_widths.insert(index, DEFAULT_COL_W)
        self.auto = False

    def remove_col(self, index: int) -> None:
        if self.cols > 1:
            for r in self.cells:
                del r[index]
            del self.col_widths[index]
            self.auto = False

    def set_col_width(self, col: int, width: int) -> None:
        self.col_widths[col] = max(1, int(width))

    def to_dict(self) -> dict:
        d = {"id": self.id, "kind": self.kind.value, "x": self.x, "y": self.y}
        if self.kind == AnnotationKind.TABLE:
            d.update(cells=self.cells, col_widths=self.col_widths, header=self.header,
                     auto=self.auto, split_col=self.split_col)
            if self.synth:
                d.update(synth=True, generated=self.generated,
                         gen_origin=list(self.gen_origin) if self.gen_origin else None)
        else:
            d.update(w=self.w, h=self.h, text=self.text)
            if self.kind == AnnotationKind.FRAME:
                d["color"] = self.color
            else:
                d["font_size"] = self.font_size
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Annotation":
        return cls(int(d["id"]), AnnotationKind(d["kind"]), int(d.get("x", 0)), int(d.get("y", 0)),
                   int(d.get("w", 16)), int(d.get("h", 10)), str(d.get("text", "")),
                   str(d.get("color", "yellow")), float(d.get("font_size", 1.0)),
                   [[str(c) for c in row] for row in d.get("cells", [])],
                   [int(w) for w in d.get("col_widths", [])], bool(d.get("header", True)),
                   bool(d.get("auto", False)), int(d.get("split_col", 0)),
                   synth=bool(d.get("synth", False)),
                   generated=[int(i) for i in d.get("generated", [])],
                   gen_origin=tuple(d["gen_origin"]) if d.get("gen_origin") else None)


@dataclass
class TruthTable:
    inputs: list[Component]    # sources in display order (top-to-bottom, left-to-right)
    outputs: list[Component]   # LEDs in display order
    input_names: list[str]
    output_names: list[str]
    rows: list[tuple[tuple[bool, ...], tuple[bool | None, ...]]]  # None = oscillates
    truncated: bool = False    # True if there were too many inputs to enumerate


class Circuit:
    """Components, wires and annotations. Editing methods re-simulate automatically."""

    MAX_ITERATIONS = 64

    def __init__(self) -> None:
        self.components: dict[int, Component] = {}
        self.wires: list[Wire] = []
        self.annotations: dict[int, Annotation] = {}
        self._next_id = 1
        self.unstable = False   # True if the last simulate() hit an oscillation

    def _new_id(self) -> int:
        nid = self._next_id
        self._next_id += 1
        return nid

    # ---- editing ----------------------------------------------------------
    def add(self, kind: Kind, x: int = 0, y: int = 0, n_inputs: int = 2) -> Component:
        comp = Component(self._new_id(), Kind(kind), x, y, n_inputs)
        self.components[comp.id] = comp
        self.topology_changed()
        return comp

    def remove(self, comp_id: int) -> None:
        self.components.pop(comp_id, None)
        self.wires = [w for w in self.wires if w.src != comp_id and w.dst != comp_id]
        self.topology_changed()

    def connect(self, src: int, src_pin: int, dst: int, dst_pin: int,
                waypoints: list[tuple[int, int]] | None = None) -> Wire | None:
        """Wire an output to an input. An input accepts one driver, so any
        existing wire into (dst, dst_pin) is replaced. Returns None if invalid."""
        s, d = self.components.get(src), self.components.get(dst)
        if s is None or d is None or src == dst:
            return None
        if not (0 <= src_pin < s.output_count and 0 <= dst_pin < d.input_count):
            return None
        self.wires = [w for w in self.wires if not (w.dst == dst and w.dst_pin == dst_pin)]
        wire = Wire(src, src_pin, dst, dst_pin, [tuple(p) for p in (waypoints or [])])
        self.wires.append(wire)
        self.topology_changed()
        return wire

    def disconnect(self, wire: Wire) -> None:
        if wire in self.wires:
            self.wires.remove(wire)
            self.topology_changed()

    def set_input_count(self, comp_id: int, n: int) -> None:
        comp = self.components[comp_id]
        if comp.kind not in MULTI_INPUT_KINDS:
            return
        comp.n_inputs = max(MIN_INPUTS, min(MAX_INPUTS, n))
        self.wires = [w for w in self.wires
                      if not (w.dst == comp_id and w.dst_pin >= comp.n_inputs)]
        self.topology_changed()

    def set_label(self, comp_id: int, label: str) -> None:
        self.components[comp_id].label = label.strip()
        self.refresh_truth_tables()

    def set_source(self, comp_id: int, value: bool) -> None:
        """Set a SWITCH/BUTTON's value (BUTTON: True while pressed)."""
        comp = self.components[comp_id]
        if comp.kind in SOURCE_KINDS:
            comp.state = value
            self.simulate()

    def toggle(self, comp_id: int) -> None:
        self.set_source(comp_id, not self.components[comp_id].state)

    def clear(self) -> None:
        self.components.clear()
        self.wires.clear()
        self.annotations.clear()
        self._next_id = 1
        self.unstable = False

    # ---- wire waypoints ---------------------------------------------------
    @staticmethod
    def insert_waypoint(wire: Wire, index: int, point: tuple[int, int]) -> None:
        """Insert a waypoint before ``wire.waypoints[index]`` (index may equal len)."""
        wire.waypoints.insert(index, (int(point[0]), int(point[1])))

    @staticmethod
    def move_waypoint(wire: Wire, index: int, point: tuple[int, int]) -> None:
        wire.waypoints[index] = (int(point[0]), int(point[1]))

    @staticmethod
    def remove_waypoint(wire: Wire, index: int) -> None:
        del wire.waypoints[index]

    # ---- annotations ------------------------------------------------------
    def add_frame(self, x: int, y: int, w: int = 16, h: int = 10,
                  text: str = "Comment", color: str = "yellow") -> Annotation:
        a = Annotation(self._new_id(), AnnotationKind.FRAME, x, y, w, h, text, color)
        self.annotations[a.id] = a
        return a

    def add_text(self, x: int, y: int, text: str = "Text", w: int = 8, h: int = 2) -> Annotation:
        a = Annotation(self._new_id(), AnnotationKind.TEXT, x, y, w, h, text)
        self.annotations[a.id] = a
        return a

    def add_table(self, x: int, y: int, rows: int = 3, cols: int = 3) -> Annotation:
        cells = [["" for _ in range(max(1, cols))] for _ in range(max(1, rows))]
        a = Annotation(self._new_id(), AnnotationKind.TABLE, x, y, cells=cells)
        self.annotations[a.id] = a
        return a

    def add_truth_table(self, x: int, y: int) -> Annotation:
        """A live truth table: regenerated whenever the circuit's wiring,
        inputs/outputs or their labels/positions change."""
        a = Annotation(self._new_id(), AnnotationKind.TABLE, x, y, cells=[[""]], auto=True)
        self.annotations[a.id] = a
        self._fill_truth_table(a, self.truth_table())
        self._update_active_rows()
        return a

    def remove_annotation(self, ann_id: int) -> None:
        self.annotations.pop(ann_id, None)

    # ---- design from truth table ------------------------------------------
    def add_synth_table(self, x: int, y: int, n_inputs: int = 2, n_outputs: int = 1) -> Annotation:
        """A design table: all input combinations pre-filled, outputs 0. Fill
        in the outputs and the circuit is built next to it (build_from_table)."""
        from .synth import MAX_SYNTH_INPUTS, blank_table
        n_inputs = max(1, min(MAX_SYNTH_INPUTS, n_inputs))
        n_outputs = max(1, min(8, n_outputs))
        a = Annotation(self._new_id(), AnnotationKind.TABLE, x, y,
                       cells=blank_table(n_inputs, n_outputs), split_col=n_inputs, synth=True)
        self.annotations[a.id] = a
        self.build_from_table(a)
        return a

    def resize_synth_table(self, ann: Annotation, n_inputs: int, n_outputs: int) -> None:
        """Change the number of inputs/outputs of a design table, keeping
        header names and (if the input count is unchanged) output values."""
        from .synth import MAX_SYNTH_INPUTS, blank_table
        n_inputs = max(1, min(MAX_SYNTH_INPUTS, n_inputs))
        n_outputs = max(1, min(8, n_outputs))
        old_n, old = ann.split_col, ann.cells
        new = blank_table(n_inputs, n_outputs)
        for i in range(min(n_inputs, old_n)):
            new[0][i] = old[0][i]
        for j in range(n_outputs):
            if old_n + j < len(old[0]):
                new[0][n_inputs + j] = old[0][old_n + j]
        if n_inputs == old_n:
            old_rows = {tuple(r[:old_n]): r[old_n:] for r in old[1:]}
            for r in new[1:]:
                prev = old_rows.get(tuple(r[:n_inputs]), [])
                for j in range(min(n_outputs, len(prev))):
                    r[n_inputs + j] = prev[j]
        ann.cells, ann.split_col = new, n_inputs
        ann.col_widths = [DEFAULT_COL_W] * ann.cols
        self.build_from_table(ann)

    def detach_synth(self, ann: Annotation) -> None:
        """Stop rebuilding: the table becomes a plain table and the built
        circuit stays as normal, editable parts."""
        ann.synth = False
        ann.generated = []
        ann.synth_info = ""

    def remove_generated(self, ann: Annotation) -> None:
        ids = set(ann.generated)
        for item_id in ids:
            self.components.pop(item_id, None)
            self.annotations.pop(item_id, None)
        self.wires = [w for w in self.wires if w.src not in ids and w.dst not in ids]
        ann.generated = []

    def build_from_table(self, ann: Annotation) -> bool:
        """(Re)build the minimal sum-of-products circuit for a design table.
        Previously built parts are replaced at their current position. Returns
        False (and sets ann.synth_info to the reason) if the table is invalid;
        the previous circuit is then left untouched."""
        from . import synth
        try:
            in_names, out_names, ones, dcs = synth.parse_table(ann.cells, ann.split_col)
        except ValueError as exc:
            ann.synth_ok, ann.synth_info = False, str(exc)
            return False
        n = len(in_names)
        # follow the built circuit if the user moved it (first item = first switch)
        first = next((self.components[i] for i in ann.generated if i in self.components), None)
        if first is not None and first.kind == Kind.SWITCH:
            ann.gen_origin = (first.x, first.y - 1)
        if ann.gen_origin is None:
            # frame title + expression lines sit above the circuit; align the frame with the table
            ann.gen_origin = (ann.x + ann.size[0] + 8,
                              ann.y + 4 + (len(out_names) * 13 + 9) // 10)
        self.remove_generated(ann)
        ox, oy = ann.gen_origin
        terms_per_out = [synth.minimize(n, ones[j], dcs[j]) for j in range(len(out_names))]
        gen: list[int] = []

        def add(kind, x, y, n_in=2, label=""):
            comp = Component(self._new_id(), kind, x, y, n_in, label=label)
            self.components[comp.id] = comp
            gen.append(comp.id)
            return comp

        def wire(src, dst, pin, points=()):
            self.wires.append(Wire(src.id, 0, dst.id, pin, [tuple(p) for p in points]))

        # inputs: a switch per variable plus an inverter when the complement is used.
        # Each literal gets its own vertical "rail" that feeds the AND gates.
        need_neg = {i for terms in terms_per_out for t in terms
                    for i, pos in synth.literals(n, t) if not pos}
        sources = {}      # (input, positive) -> (component, output row)
        rail_x = {}
        xr = ox + 15
        for i in range(n):
            row = oy + 2 + 4 * i
            sw = add(Kind.SWITCH, ox, row - 1, label=in_names[i])
            sources[(i, True)] = (sw, row)
            rail_x[(i, True)] = xr + 4 * i
            if i in need_neg:
                inv = add(Kind.NOT, ox + 6, row + 1)
                wire(sw, inv, 0, [(ox + 5, row), (ox + 5, row + 2)])
                sources[(i, False)] = (inv, row + 2)
                rail_x[(i, False)] = xr + 4 * i + 2
        x_and = xr + 4 * n + 2

        # product terms, shared between outputs
        all_terms = []
        for terms in terms_per_out:
            for t in terms:
                if t not in all_terms:
                    all_terms.append(t)
        term_sig = {}     # implicant -> (component, output row, waypoint prefix)
        y = oy
        for t in all_terms:
            lits = synth.literals(n, t)
            if not lits:                       # constant 1: inverter with open input
                one = add(Kind.NOT, x_and, y, label="1")
                term_sig[t] = (one, y + 1, [])
                y += 4
            elif len(lits) == 1:               # single literal: tap the rail directly
                src, srow = sources[lits[0]]
                rx = rail_x[lits[0]]
                term_sig[t] = (src, y + 1, [(rx, srow), (rx, y + 1)])
                y += 4
            else:
                gate = add(Kind.AND, x_and, y, len(lits))
                for pin, lit in enumerate(lits):
                    src, srow = sources[lit]
                    rx = rail_x[lit]
                    prow = gate.abs_input_pin(pin)[1]
                    wire(src, gate, pin, [(rx, srow), (rx, prow)])
                term_sig[t] = (gate, gate.abs_output_pin()[1], [])
                y += gate.size[1] + 2

        # one vertical channel per term between the AND column and the OR column
        ch0 = x_and + GATE_WIDTH + 2
        channel = {t: ch0 + k for k, t in enumerate(all_terms)}
        x_or = ch0 + len(all_terms) + 2

        def route_term(t, dst, pin):
            src, srow, prefix = term_sig[t]
            cx = channel[t]
            wire(src, dst, pin, prefix + [(cx, srow), (cx, dst.abs_input_pin(pin)[1])])

        y_out = oy
        exprs = []
        for j, terms in enumerate(terms_per_out):
            exprs.append(f"{out_names[j]} = {synth.expression(n, in_names, terms)}")
            if len(terms) <= 1:
                led = add(Kind.LED, x_or + 2 * GATE_WIDTH + 4, y_out, label=out_names[j])
                if terms:
                    route_term(terms[0], led, 0)
                y_out += 4
                continue
            groups = [terms[k:k + MAX_INPUTS] for k in range(0, len(terms), MAX_INPUTS)]
            if len(groups) == 1:
                final = add(Kind.OR, x_or, y_out, len(terms))
                for pin, t in enumerate(terms):
                    route_term(t, final, pin)
                bottom = final.y + final.size[1]
            else:                              # wide OR: two levels
                firsts, yy = [], y_out
                for g in groups:
                    gate = add(Kind.OR, x_or, yy, max(2, len(g)))
                    for pin, t in enumerate(g):
                        route_term(t, gate, pin)
                    firsts.append(gate)
                    yy += gate.size[1] + 2
                final = add(Kind.OR, x_or + GATE_WIDTH + 4, y_out, max(2, len(firsts)))
                for pin, g in enumerate(firsts):
                    wire(g, final, pin)
                bottom = max(yy - 2, final.y + final.size[1])
            fy = final.abs_output_pin()[1]
            led = add(Kind.LED, x_or + 2 * GATE_WIDTH + 4, fy - 1, label=out_names[j])
            wire(final, led, 0)
            y_out = bottom + 2

        # a comment frame around the built circuit, listing the expressions
        boxes = [(c.x, c.y, *c.size) for c in (self.components[i] for i in gen)]
        x0 = min(b[0] for b in boxes) - 4
        y0 = min(b[1] for b in boxes) - 4 - (len(exprs) * 13 + 9) // 10
        x1 = max(b[0] + b[2] for b in boxes) + 6
        y1 = max(b[1] + b[3] for b in boxes) + 2
        frame = Annotation(self._new_id(), AnnotationKind.FRAME, x0, y0, x1 - x0, y1 - y0,
                           "Built from truth table\n" + "\n".join(exprs), "green")
        self.annotations[frame.id] = frame
        gen.append(frame.id)
        ann.generated = gen
        ann.synth_ok, ann.synth_info = True, "\n".join(exprs)
        self.topology_changed()
        return True

    def items_in_frame(self, frame: Annotation):
        """Components, annotations (excluding the frame) and (wire, index)
        waypoints lying completely inside ``frame``."""
        fx, fy = frame.x, frame.y
        fw, fh = frame.size

        def inside(x, y, w=0, h=0):
            return fx <= x and fy <= y and x + w <= fx + fw and y + h <= fy + fh

        comps = [c for c in self.components.values() if inside(c.x, c.y, *c.size)]
        anns = [a for a in self.annotations.values()
                if a is not frame and inside(a.x, a.y, *a.size)]
        points = [(w, i) for w in self.wires for i, p in enumerate(w.waypoints) if inside(*p)]
        return comps, anns, points

    def move_frame(self, frame: Annotation, dx: int, dy: int, contents=None) -> None:
        """Move a frame together with everything inside it. Pass ``contents``
        (from items_in_frame at drag start) so a long drag keeps the same group."""
        comps, anns, points = contents if contents is not None else self.items_in_frame(frame)
        frame.x += dx
        frame.y += dy
        for c in comps:
            c.x += dx
            c.y += dy
        for a in anns:
            a.x += dx
            a.y += dy
        for w, i in points:
            x, y = w.waypoints[i]
            w.waypoints[i] = (x + dx, y + dy)
        self.refresh_truth_tables()

    # ---- queries ----------------------------------------------------------
    def wire_value(self, wire: Wire) -> bool:
        src = self.components.get(wire.src)
        return bool(src and src.outputs[wire.src_pin])

    def input_values(self, comp: Component) -> list[bool]:
        values = [False] * comp.input_count
        for w in self.wires:
            if w.dst == comp.id and w.dst_pin < len(values):
                values[w.dst_pin] = self.wire_value(w)
        return values

    def wires_of(self, comp_id: int) -> Iterable[Wire]:
        return [w for w in self.wires if w.src == comp_id or w.dst == comp_id]

    @staticmethod
    def _display_order(comps: Iterable[Component]) -> list[Component]:
        return sorted(comps, key=lambda c: (c.y, c.x, c.id))

    def ordered_inputs(self) -> list[Component]:
        return self._display_order(c for c in self.components.values() if c.kind in SOURCE_KINDS)

    def ordered_outputs(self) -> list[Component]:
        return self._display_order(c for c in self.components.values() if c.kind == Kind.LED)

    def display_label(self, comp: Component) -> str:
        """User label, or a default: inputs A, B, C… and outputs Y1, Y2…
        (by position, top to bottom); gates get no default label."""
        if comp.label:
            return comp.label
        if comp.kind in SOURCE_KINDS:
            idx = [c.id for c in self.ordered_inputs()].index(comp.id)
            letters = string.ascii_uppercase
            return letters[idx] if idx < 26 else f"I{idx + 1}"
        if comp.kind == Kind.LED:
            outs = self.ordered_outputs()
            return "Y" if len(outs) == 1 else f"Y{[c.id for c in outs].index(comp.id) + 1}"
        return ""

    # ---- simulation -------------------------------------------------------
    def _propagate(self) -> None:
        """Propagate signals until stable. Gates update synchronously each
        step, so feedback circuits (latches) settle and true oscillators
        (e.g. a NOT fed back into itself) are flagged via ``unstable``."""
        for comp in self.components.values():
            if comp.kind in SOURCE_KINDS:
                comp.outputs = [comp.state]
        self.unstable = True
        for _ in range(self.MAX_ITERATIONS):
            new = {cid: evaluate(c.kind, self.input_values(c))
                   for cid, c in self.components.items() if c.kind in GATE_KINDS}
            changed = False
            for cid, val in new.items():
                comp = self.components[cid]
                if comp.outputs[0] != val:
                    comp.outputs[0] = val
                    changed = True
            if not changed:
                self.unstable = False
                break
        for comp in self.components.values():
            if comp.kind == Kind.LED:
                comp.state = self.input_values(comp)[0]

    def simulate(self) -> None:
        self._propagate()
        self._update_active_rows()

    def topology_changed(self) -> None:
        """Re-simulate and regenerate live truth tables. The UI should also call
        ``refresh_truth_tables()`` after moving inputs/outputs (order changes)."""
        self.simulate()
        self.refresh_truth_tables()

    # ---- truth tables -----------------------------------------------------
    def truth_table(self, max_inputs: int = MAX_TRUTH_TABLE_INPUTS) -> TruthTable:
        """Enumerate all input combinations (switches and push buttons) and
        record every LED. Gate outputs are reset before each row so the result
        is deterministic; circuits with memory (latches) show their reset state.
        The circuit's live state is restored afterwards."""
        ins, outs = self.ordered_inputs(), self.ordered_outputs()
        table = TruthTable(ins, outs, [self.display_label(c) for c in ins],
                           [self.display_label(c) for c in outs], [],
                           truncated=len(ins) > max_inputs)
        if table.truncated:
            return table
        saved_states = {c.id: c.state for c in self.components.values()}
        saved_outputs = {c.id: list(c.outputs) for c in self.components.values()}
        saved_unstable = self.unstable
        n = len(ins)
        for combo in range(2 ** n):
            values = tuple(bool(combo >> (n - 1 - i) & 1) for i in range(n))
            for comp, v in zip(ins, values):
                comp.state = v
            for comp in self.components.values():
                if comp.kind in GATE_KINDS:
                    comp.outputs = [False]
            self._propagate()
            result = tuple(None if self.unstable else c.state for c in outs)
            table.rows.append((values, result))
        for comp in self.components.values():
            comp.state = saved_states[comp.id]
            comp.outputs = saved_outputs[comp.id]
        self.unstable = saved_unstable
        return table

    @staticmethod
    def _fill_truth_table(ann: Annotation, table: TruthTable) -> None:
        def fmt(v):
            return "?" if v is None else ("1" if v else "0")

        header = table.input_names + table.output_names
        if not header:
            ann.cells = [["no inputs/outputs"]]
            ann.col_widths = [10]
            ann.split_col = 0
            return
        if table.truncated:
            ann.cells = [header, [f"> {MAX_TRUTH_TABLE_INPUTS} inputs"] + [""] * (len(header) - 1)]
        else:
            ann.cells = [header] + [[fmt(v) for v in ins] + [fmt(v) for v in outs]
                                    for ins, outs in table.rows]
        ann.col_widths = [max(DEFAULT_COL_W, len(name) + 2) for name in header]
        ann.split_col = len(table.input_names)
        ann.header = True

    def refresh_truth_tables(self) -> None:
        autos = [a for a in self.annotations.values() if a.auto]
        if autos:
            table = self.truth_table()
            for a in autos:
                self._fill_truth_table(a, table)
        self._update_active_rows()

    def _update_active_rows(self) -> None:
        autos = [a for a in self.annotations.values() if a.auto]
        if not autos:
            return
        ins = self.ordered_inputs()
        row = 1 + sum(int(c.state) << (len(ins) - 1 - i) for i, c in enumerate(ins))
        for a in autos:
            a.active_row = row if 0 < row < a.rows and len(ins) <= MAX_TRUTH_TABLE_INPUTS else -1

    # ---- persistence ------------------------------------------------------
    def to_json(self) -> str:
        return json.dumps({
            "version": 2,
            "components": [c.to_dict() for c in self.components.values()],
            "wires": [w.to_dict() for w in self.wires],
            "annotations": [a.to_dict() for a in self.annotations.values()],
        }, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Circuit":
        data = json.loads(text)
        circuit = cls()
        for c in data.get("components", []):
            comp = Component(int(c["id"]), Kind(c["kind"]), int(c["x"]), int(c["y"]),
                             int(c.get("n_inputs", 2)), bool(c.get("state", False)),
                             label=str(c.get("label", "")))
            circuit.components[comp.id] = comp
        for d in data.get("annotations", []):
            ann = Annotation.from_dict(d)
            circuit.annotations[ann.id] = ann
        circuit._next_id = max([*circuit.components, *circuit.annotations], default=0) + 1
        for w in data.get("wires", []):
            wire = Wire(int(w["src"]), int(w["src_pin"]), int(w["dst"]), int(w["dst_pin"]),
                        [(int(p[0]), int(p[1])) for p in w.get("waypoints", [])])
            if wire.src in circuit.components and wire.dst in circuit.components:
                circuit.wires.append(wire)
        circuit.topology_changed()
        return circuit
