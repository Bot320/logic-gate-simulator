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
"""
from __future__ import annotations

import json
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
                "n_inputs": self.n_inputs,
                "state": self.state if self.kind == Kind.SWITCH else False}


@dataclass(frozen=True)
class Wire:
    src: int        # component id (driver)
    src_pin: int    # output index
    dst: int        # component id (receiver)
    dst_pin: int    # input index

    def to_dict(self) -> dict:
        return {"src": self.src, "src_pin": self.src_pin,
                "dst": self.dst, "dst_pin": self.dst_pin}


class Circuit:
    """A set of components and wires. Editing methods re-simulate automatically."""

    MAX_ITERATIONS = 64

    def __init__(self) -> None:
        self.components: dict[int, Component] = {}
        self.wires: list[Wire] = []
        self._next_id = 1
        self.unstable = False   # True if the last simulate() hit an oscillation

    # ---- editing ----------------------------------------------------------
    def add(self, kind: Kind, x: int = 0, y: int = 0, n_inputs: int = 2) -> Component:
        comp = Component(self._next_id, Kind(kind), x, y, n_inputs)
        self.components[comp.id] = comp
        self._next_id += 1
        self.simulate()
        return comp

    def remove(self, comp_id: int) -> None:
        self.components.pop(comp_id, None)
        self.wires = [w for w in self.wires if w.src != comp_id and w.dst != comp_id]
        self.simulate()

    def connect(self, src: int, src_pin: int, dst: int, dst_pin: int) -> Wire | None:
        """Wire an output to an input. An input accepts one driver, so any
        existing wire into (dst, dst_pin) is replaced. Returns None if invalid."""
        s, d = self.components.get(src), self.components.get(dst)
        if s is None or d is None or src == dst:
            return None
        if not (0 <= src_pin < s.output_count and 0 <= dst_pin < d.input_count):
            return None
        self.wires = [w for w in self.wires if not (w.dst == dst and w.dst_pin == dst_pin)]
        wire = Wire(src, src_pin, dst, dst_pin)
        self.wires.append(wire)
        self.simulate()
        return wire

    def disconnect(self, wire: Wire) -> None:
        if wire in self.wires:
            self.wires.remove(wire)
            self.simulate()

    def set_input_count(self, comp_id: int, n: int) -> None:
        comp = self.components[comp_id]
        if comp.kind not in MULTI_INPUT_KINDS:
            return
        comp.n_inputs = max(MIN_INPUTS, min(MAX_INPUTS, n))
        self.wires = [w for w in self.wires
                      if not (w.dst == comp_id and w.dst_pin >= comp.n_inputs)]
        self.simulate()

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
        self._next_id = 1
        self.unstable = False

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

    # ---- simulation -------------------------------------------------------
    def simulate(self) -> None:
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

    # ---- persistence ------------------------------------------------------
    def to_json(self) -> str:
        return json.dumps({
            "version": 1,
            "components": [c.to_dict() for c in self.components.values()],
            "wires": [w.to_dict() for w in self.wires],
        }, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Circuit":
        data = json.loads(text)
        circuit = cls()
        for c in data.get("components", []):
            comp = Component(int(c["id"]), Kind(c["kind"]), int(c["x"]), int(c["y"]),
                             int(c.get("n_inputs", 2)), bool(c.get("state", False)))
            circuit.components[comp.id] = comp
        circuit._next_id = max(circuit.components, default=0) + 1
        for w in data.get("wires", []):
            wire = Wire(int(w["src"]), int(w["src_pin"]), int(w["dst"]), int(w["dst_pin"]))
            if wire.src in circuit.components and wire.dst in circuit.components:
                circuit.wires.append(wire)
        circuit.simulate()
        return circuit
