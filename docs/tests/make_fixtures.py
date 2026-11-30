"""Generate docs/tests/fixtures.json from the Python reference implementation.

Run from the repo root:  python3 docs/tests/make_fixtures.py

Scenarios are data-driven op lists; docs/tests/test.js replays the same ops
with the JS port (docs/js/model.js, docs/js/synth.js) and compares the
recorded results and a state snapshot after every op.
"""
import json
import os
import random
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from logicsim import synth  # noqa: E402
from logicsim.model import Circuit, Kind  # noqa: E402

OUT = os.path.join(ROOT, "docs", "tests", "fixtures.json")


# --------------------------------------------------------------------------
# op interpreter (mirrored in test.js)
# --------------------------------------------------------------------------
def run_op(c, op):
    """Apply one op; returns (circuit, result). result must be JSON-able."""
    name, args = op[0], op[1:]
    ann = lambda i: c.annotations[i]  # noqa: E731
    if name == "add":
        return c, c.add(Kind(args[0]), args[1], args[2], args[3]).id
    if name == "remove":
        c.remove(args[0]); return c, None
    if name == "connect":
        w = c.connect(args[0], args[1], args[2], args[3], args[4])
        return c, None if w is None else c.wires.index(w)
    if name == "disconnect":
        c.disconnect(c.wires[args[0]]); return c, None
    if name == "set_input_count":
        c.set_input_count(args[0], args[1]); return c, None
    if name == "set_label":
        c.set_label(args[0], args[1]); return c, None
    if name == "set_source":
        c.set_source(args[0], args[1]); return c, None
    if name == "toggle":
        c.toggle(args[0]); return c, None
    if name == "move":                 # what the UI does after dragging a part
        comp = c.components[args[0]]
        comp.x, comp.y = args[1], args[2]
        c.refresh_truth_tables(); return c, None
    if name == "insert_waypoint":
        c.insert_waypoint(c.wires[args[0]], args[1], tuple(args[2])); return c, None
    if name == "move_waypoint":
        c.move_waypoint(c.wires[args[0]], args[1], tuple(args[2])); return c, None
    if name == "remove_waypoint":
        c.remove_waypoint(c.wires[args[0]], args[1]); return c, None
    if name == "add_frame":
        return c, c.add_frame(*args).id
    if name == "add_text":
        return c, c.add_text(*args).id
    if name == "add_table":
        return c, c.add_table(*args).id
    if name == "add_truth_table":
        return c, c.add_truth_table(*args).id
    if name == "remove_annotation":
        c.remove_annotation(args[0]); return c, None
    if name == "add_synth_table":
        return c, c.add_synth_table(*args).id
    if name == "resize_synth_table":
        c.resize_synth_table(ann(args[0]), args[1], args[2]); return c, None
    if name == "detach_synth":
        c.detach_synth(ann(args[0])); return c, None
    if name == "build_from_table":
        return c, c.build_from_table(ann(args[0]))
    if name == "set_cell":
        ann(args[0]).set_cell(args[1], args[2], args[3]); return c, None
    if name == "fill":                 # args: ann id, list of output-cell lists per data row
        a = ann(args[0])
        for r, outs in enumerate(args[1], start=1):
            for j, v in enumerate(outs):
                a.set_cell(r, a.split_col + j, v)
        return c, None
    if name == "set_header":
        a = ann(args[0]); a.cells[0][args[1]] = args[2]; return c, None
    if name == "add_row":
        ann(args[0]).add_row(args[1]); return c, None
    if name == "remove_row":
        ann(args[0]).remove_row(args[1]); return c, None
    if name == "add_col":
        ann(args[0]).add_col(args[1]); return c, None
    if name == "remove_col":
        ann(args[0]).remove_col(args[1]); return c, None
    if name == "set_col_width":
        ann(args[0]).set_col_width(args[1], args[2]); return c, None
    if name == "resize":
        ann(args[0]).resize(args[1], args[2]); return c, None
    if name == "cell_at":
        r = ann(args[0]).cell_at(args[1], args[2])
        return c, None if r is None else list(r)
    if name == "cell_rect":
        return c, list(ann(args[0]).cell_rect(args[1], args[2]))
    if name == "contains":
        a = c.annotations.get(args[0]) or c.components[args[0]]
        return c, a.contains(args[1], args[2])
    if name == "move_frame":
        c.move_frame(ann(args[0]), args[1], args[2]); return c, None
    if name == "move_gen_frame":       # move the frame built for a design table
        c.move_frame(c.annotations[ann(args[0]).generated[-1]], args[1], args[2]); return c, None
    if name == "toggle_gen":           # toggle the k-th item built for a design table
        c.toggle(ann(args[0]).generated[args[1]]); return c, None
    if name == "items_in_frame":
        comps, anns, points = c.items_in_frame(ann(args[0]))
        return c, [[x.id for x in comps], [x.id for x in anns],
                   [[c.wires.index(w), i] for w, i in points]]
    if name == "wires_of":
        return c, [c.wires.index(w) for w in c.wires_of(args[0])]
    if name == "clear":
        c.clear(); return c, None
    if name == "roundtrip":
        return Circuit.from_json(c.to_json()), None
    if name == "load":
        return Circuit.from_json(args[0]), None
    raise ValueError(f"unknown op {name}")


def snapshot(c):
    t = c.truth_table()
    return {
        "json": c.to_json(),
        "unstable": c.unstable,
        "next_id": c._next_id,
        "comps": [[x.id, x.state, list(x.outputs), x.powered, c.display_label(x),
                   list(x.size), [list(x.abs_input_pin(i)) for i in range(x.input_count)],
                   list(x.abs_output_pin()) if x.output_count else None]
                  for x in c.components.values()],
        "anns": [[a.id, a.active_row, a.synth_info, a.synth_ok, list(a.size),
                  list(a.gen_origin) if a.gen_origin else None]
                 for a in c.annotations.values()],
        "wires": [[w.src, w.dst, c.wire_value(w)] for w in c.wires],
        "truth": {"input_names": t.input_names, "output_names": t.output_names,
                  "rows": [[list(i), list(o)] for i, o in t.rows], "truncated": t.truncated},
    }


def scenario(name, ops):
    c = Circuit()
    steps = []
    for op in ops:
        c, res = run_op(c, op)
        steps.append({"result": res, "snap": snapshot(c)})
    return {"name": name, "ops": ops, "steps": steps}


# --------------------------------------------------------------------------
# hand-written scenarios
# --------------------------------------------------------------------------
def gate_ops(kind, n):
    ops = [["add", "SWITCH", 0, 2 * i, 2] for i in range(n)]
    ops += [["add", kind, 6, 0, n], ["add", "LED", 14, 0, 2]]
    g, led = n + 1, n + 2
    ops += [["connect", i + 1, 0, g, i, None] for i in range(n)]
    ops += [["connect", g, 0, led, 0, None]]
    return ops


SCENARIOS = []
for kind in ["AND", "OR", "NAND", "NOR", "XOR", "XNOR"]:
    ops = gate_ops(kind, 3) + [["toggle", 1], ["toggle", 2], ["toggle", 3], ["add_truth_table", 20, 0],
                               ["set_source", 1, False], ["set_input_count", 4, 2], ["roundtrip"]]
    SCENARIOS.append((f"gate {kind}", ops))

SCENARIOS.append(("not/buffer", [
    ["add", "SWITCH", 0, 0, 2], ["add", "NOT", 6, 0, 2], ["add", "BUFFER", 6, 4, 2],
    ["add", "LED", 14, 0, 2], ["add", "LED", 14, 4, 2],
    ["connect", 1, 0, 2, 0, None], ["connect", 1, 0, 3, 0, [[5, 1], [5, 5]]],
    ["connect", 2, 0, 4, 0, None], ["connect", 3, 0, 5, 0, None],
    ["toggle", 1], ["add_truth_table", 30, 0], ["set_label", 4, "  Inv "], ["toggle", 1],
    ["move", 4, 14, 10], ["roundtrip"],
]))

SCENARIOS.append(("invalid connections & editing", [
    ["add", "SWITCH", 0, 0, 2], ["add", "SWITCH", 0, 4, 2], ["add", "LED", 10, 0, 2],
    ["connect", 1, 0, 3, 0, None], ["connect", 2, 0, 3, 0, None],
    ["connect", 3, 0, 1, 0, None], ["connect", 1, 0, 1, 0, None], ["connect", 1, 0, 3, 1, None],
    ["connect", 99, 0, 3, 0, None], ["add", "AND", 5, 8, 12], ["add", "OR", 5, 20, 1],
    ["connect", 1, 0, 4, 7, None], ["connect", 2, 0, 4, 3, None], ["set_input_count", 4, 4],
    ["set_input_count", 1, 5], ["wires_of", 4], ["disconnect", 0], ["remove", 4],
    ["add", "BUTTON", 0, 30, 2], ["set_source", 6, True], ["set_source", 3, True],
    ["clear"], ["add", "SWITCH", 0, 0, 2],
]))

SCENARIOS.append(("sr latch", [
    ["add", "BUTTON", 0, 0, 2], ["add", "BUTTON", 0, 6, 2], ["add", "NOR", 8, 0, 2],
    ["add", "NOR", 8, 6, 2], ["add", "LED", 18, 0, 2],
    ["connect", 2, 0, 3, 0, None], ["connect", 4, 0, 3, 1, None], ["connect", 1, 0, 4, 0, None],
    ["connect", 3, 0, 4, 1, None], ["connect", 3, 0, 5, 0, None],
    ["set_source", 1, True], ["set_source", 1, False], ["set_source", 2, True],
    ["set_source", 2, False], ["add_truth_table", 30, 0], ["set_source", 1, True],
]))

SCENARIOS.append(("ring oscillator", [
    ["add", "NOT", 0, 0, 2], ["add", "BUFFER", 10, 0, 2], ["add", "LED", 20, 0, 2],
    ["connect", 1, 0, 2, 0, None], ["connect", 2, 0, 1, 0, None], ["connect", 2, 0, 3, 0, None],
    ["add", "SWITCH", 0, 10, 2], ["add_truth_table", 30, 0], ["roundtrip"],
]))

SCENARIOS.append(("annotations & tables", [
    ["add_frame", 0, 0, 20, 10, "Title\nbody ·ü \"q\" \\ \t", "blue"],
    ["add", "AND", 2, 2, 2], ["add", "AND", 30, 2, 2], ["add", "LED", 25, 2, 2],
    ["connect", 2, 0, 4, 0, [[10, 5], [22, 5]]], ["add_text", 1, 7, "Text", 8, 2],
    ["items_in_frame", 1], ["move_frame", 1, 5, 3], ["items_in_frame", 1],
    ["add_table", 40, 0, 2, 2], ["add_col", 6, None], ["add_row", 6, None],
    ["cell_at", 6, 44, 3], ["cell_at", 6, 40, 0], ["cell_at", 6, 49, 6], ["cell_at", 6, 50, 6],
    ["cell_rect", 6, 2, 1], ["remove_col", 6, 0], ["set_col_width", 6, 1, 7.9],
    ["set_cell", 6, 0, 0, "hdr"], ["add_row", 6, 0], ["remove_row", 6, 1], ["add_col", 6, 1],
    ["set_col_width", 6, 0, -3], ["cell_at", 6, 47.5, 5.5],
    ["resize", 1, 2, 1], ["resize", 5, 1, 1], ["resize", 5, 9.7, 3.2],
    ["add_frame", 0, 30, 10, 10, "c", "magenta"], ["contains", 7, 10, 40], ["contains", 7, 10.5, 40],
    ["contains", 2, 8, 6], ["remove_annotation", 5],
    ["insert_waypoint", 0, 0, [1, 2]], ["insert_waypoint", 0, 3, [7.6, 8.2]],
    ["move_waypoint", 0, 1, [-3, -4]], ["remove_waypoint", 0, 2],
    ["add_table", 0, 0, 0, 0], ["remove_row", 8, 0], ["remove_col", 8, 0],
    ["add_text", -5, -7, "Ünïcødé 😀 text", 2, 1], ["roundtrip"],
]))

SCENARIOS.append(("truth table labels", [
    ["add", "SWITCH", 0, 0, 2], ["add", "SWITCH", 0, 4, 2], ["add", "XOR", 6, 0, 2],
    ["add", "LED", 14, 0, 2], ["add", "LED", 14, 6, 2],
    ["connect", 1, 0, 3, 0, None], ["connect", 2, 0, 3, 1, None], ["connect", 3, 0, 4, 0, None],
    ["connect", 1, 0, 5, 0, None], ["add_truth_table", 30, 0], ["add_truth_table", 30, 20],
    ["set_label", 4, "Out"], ["set_label", 1, "LongInputName"], ["move", 2, 0, -5],
    ["toggle", 2], ["set_cell", 7, 1, 0, "x"], ["remove", 3], ["roundtrip"],
]))

SCENARIOS.append(("empty truth table", [["add_truth_table", 0, 0], ["add", "SWITCH", 0, 0, 2]]))


def wide_inputs_ops():
    ops = [["add", "SWITCH", 0, 2 * i, 2] for i in range(11)]
    ops += [["add", "LED", 10, 0, 2], ["connect", 11, 0, 12, 0, None], ["add_truth_table", 20, 0],
            ["toggle", 11], ["remove", 1], ["toggle", 2]]
    return ops


SCENARIOS.append(("too many inputs", wide_inputs_ops()))

# ---- design tables ----------------------------------------------------------
SCENARIOS.append(("synth xor", [
    ["add_synth_table", 0, 0, 2, 1], ["fill", 1, [["0"], ["1"], ["1"], ["0"]]],
    ["build_from_table", 1], ["roundtrip"],
]))
SCENARIOS.append(("synth full adder", [
    ["add_synth_table", 0, 0, 3, 2], ["set_header", 1, 3, "S"], ["set_header", 1, 4, "Cout"],
    ["fill", 1, [[str(a ^ b ^ ci), str(int(a + b + ci >= 2))]
                 for a in (0, 1) for b in (0, 1) for ci in (0, 1)]],
    ["build_from_table", 1],
]))
SCENARIOS.append(("synth constants", [
    ["add_synth_table", 0, 0, 2, 4],
    ["fill", 1, [["1", "0", str(1 - a), str(b)] for a in (0, 1) for b in (0, 1)]],
    ["build_from_table", 1],
]))
SCENARIOS.append(("synth parity4 wide OR", [
    ["add_synth_table", 0, 0, 4, 1],
    ["fill", 1, [[str(bin(m).count("1") % 2)] for m in range(16)]],
    ["build_from_table", 1],
]))
SCENARIOS.append(("synth parity5 two-level OR", [
    ["add_synth_table", 3, -2, 5, 1],
    ["fill", 1, [[str(bin(m).count("1") % 2)] for m in range(32)]],
    ["build_from_table", 1],
]))
SCENARIOS.append(("synth rebuild follows move", [
    ["add_synth_table", 0, 0, 2, 1], ["fill", 1, [["0"], ["0"], ["0"], ["1"]]],
    ["build_from_table", 1], ["move_gen_frame", 1, 10, 5],
    ["fill", 1, [["0"], ["1"], ["1"], ["1"]]], ["build_from_table", 1],
    ["set_cell", 1, 1, 2, "banana"], ["build_from_table", 1], ["set_cell", 1, 1, 0, "7"],
    ["build_from_table", 1], ["set_cell", 1, 1, 0, "0"], ["set_cell", 1, 2, 2, "x"],
    ["set_cell", 1, 1, 2, "1"], ["build_from_table", 1],
]))
SCENARIOS.append(("synth resize & persist", [
    ["add_synth_table", 0, 0, 2, 1], ["fill", 1, [["0"], ["0"], ["0"], ["1"]]],
    ["resize_synth_table", 1, 2, 2], ["resize_synth_table", 1, 3, 1], ["roundtrip"],
    ["resize_synth_table", 1, 0, 20], ["resize_synth_table", 1, 9, 1], ["detach_synth", 1],
    ["build_from_table", 1], ["roundtrip"],
]))
SCENARIOS.append(("synth wildcard rows", [
    ["add_synth_table", 0, 0, 3, 1], ["add_row", 1, None],
    ["set_cell", 1, 9, 0, "1"], ["set_cell", 1, 9, 1, "x"], ["set_cell", 1, 9, 2, "-"],
    ["set_cell", 1, 9, 3, "1"], ["build_from_table", 1],
    ["set_cell", 1, 1, 3, "?"], ["set_cell", 1, 2, 3, " ON "], ["build_from_table", 1],
]))


def random_synth_scenarios():
    rng = random.Random(3)
    out = []
    for k, n in enumerate([2, 3, 3, 4, 4, 4, 5, 5, 6, 6, 7, 8]):
        n_out = rng.randint(1, 3)
        rows = [[rng.choice("01x") if rng.random() < 0.3 else rng.choice("01") for _ in range(n_out)]
                for _ in range(2 ** n)]
        ops = [["add_synth_table", rng.randint(-5, 5), rng.randint(-5, 5), n, n_out],
               ["fill", 1, rows], ["build_from_table", 1]]
        if k % 3 == 0:
            ops += [["toggle_gen", 1, 1], ["toggle_gen", 1, 0], ["roundtrip"]]
        out.append((f"random synth #{k} n={n} outs={n_out}", ops))
    return out


SCENARIOS.extend(random_synth_scenarios())


def random_circuit_scenarios():
    rng = random.Random(11)
    kinds = ["AND", "OR", "NOT", "NAND", "NOR", "XOR", "XNOR", "BUFFER", "SWITCH", "BUTTON", "LED"]
    out = []
    for k in range(12):
        ops = []
        n_ids = 0
        for _ in range(rng.randint(8, 18)):
            n_ids += 1
            ops.append(["add", rng.choice(kinds), rng.randint(0, 40), rng.randint(0, 40), rng.randint(1, 9)])
        for _ in range(rng.randint(10, 30)):
            r = rng.random()
            if r < 0.6:
                ops.append(["connect", rng.randint(1, n_ids), rng.randint(0, 1), rng.randint(1, n_ids),
                            rng.randint(0, 4), None])
            elif r < 0.8:
                ops.append(["toggle", rng.randint(1, n_ids)])
            elif r < 0.85:
                ops.append(["set_input_count", rng.randint(1, n_ids), rng.randint(0, 9)])
            elif r < 0.9:
                ops.append(["move", rng.randint(1, n_ids), rng.randint(0, 40), rng.randint(0, 40)])
            else:
                ops.append(["set_label", rng.randint(1, n_ids), rng.choice(["", "x", " Q ", "Clk"])])
        if k % 2 == 0:
            ops.append(["add_truth_table", 50, 0])
        # set_input_count/toggle/move/label on an id that may have been removed: avoid removes here
        ops += [["toggle", 1], ["roundtrip"]]
        out.append((f"random circuit #{k}", ops))
    return out


def safe(name, ops):
    """Drop ops that raise in Python (e.g. toggling a non-source is fine, but
    unknown ids raise KeyError) so the JS replay never needs error parity."""
    c, kept = Circuit(), []
    for op in ops:
        try:
            snap_c = Circuit.from_json(c.to_json())
            c, _ = run_op(c, op)
            kept.append(op)
        except (KeyError, IndexError):
            c = snap_c
    return name, kept


SCENARIOS.extend(safe(n, o) for n, o in random_circuit_scenarios())

LOAD_JSON = json.dumps({
    "version": 2,
    "components": [
        {"id": "3", "kind": "SWITCH", "x": 1.9, "y": "2", "state": 1, "label": 5},
        {"id": 7, "kind": "AND", "x": 8, "y": 0, "n_inputs": 30},
        {"id": 9, "kind": "LED", "x": 20, "y": 0, "state": True},
    ],
    "wires": [
        {"src": 3, "src_pin": 0, "dst": 7, "dst_pin": 0, "waypoints": [[5, "1"], [5.5, 2]]},
        {"src": 7, "src_pin": 0, "dst": 9, "dst_pin": 0},
        {"src": 3, "src_pin": 0, "dst": 42, "dst_pin": 0},
    ],
    "annotations": [
        {"id": 12, "kind": "TABLE", "cells": [["a", 1], [True, None, "x"]], "col_widths": [4.5],
         "auto": 0, "synth": 1, "generated": ["7"], "gen_origin": [3, 4]},
        {"id": 11, "kind": "FRAME", "color": "pink", "text": "hi"},
        {"id": 10, "kind": "TEXT", "font_size": 2.5, "w": "3"},
        {"id": 13, "kind": "TEXT", "font_size": 2},
    ],
})
SCENARIOS.append(("load odd json", [["load", LOAD_JSON], ["roundtrip"], ["add", "LED", 0, 0, 2]]))


# --------------------------------------------------------------------------
# synth unit fixtures
# --------------------------------------------------------------------------
def synth_fixtures():
    rng = random.Random(1234)
    minimize_cases = []
    for n in range(1, 9):
        for _ in range(25 if n <= 6 else 10):
            p1, p2 = rng.random(), rng.random() * 0.4
            ones = [m for m in range(2 ** n) if rng.random() < p1]
            rng.shuffle(ones)
            dcs = [m for m in range(2 ** n) if m not in ones and rng.random() < p2]
            rng.shuffle(dcs)
            imps = synth.minimize(n, set(ones), set(dcs))
            minimize_cases.append({"n": n, "ones": ones, "dcs": dcs,
                                   "result": [list(i) for i in imps],
                                   "expr": synth.expression(n, [synth._default_in(i) for i in range(n)], imps)})
    # set-order probe: list(set(...)) of tuples, and differences
    set_orders = []
    for _ in range(40):
        k = rng.randint(0, 60)
        items = [(rng.randint(0, 255), rng.randint(0, 255)) for _ in range(k)]
        rem = [t for t in items if rng.random() < 0.5] + [(rng.randint(0, 9), 0) for _ in range(rng.randint(0, 3))]
        a, b = set(items), set(rem)
        set_orders.append({"items": [list(t) for t in items], "rem": [list(t) for t in rem],
                           "set": [list(t) for t in a], "diff": [list(t) for t in a - b],
                           "copy": [list(t) for t in set(a)], "union": [list(t) for t in a | b]})
    parse_cases = []
    tables = [
        ([["A", "B", "Q"], ["1", "x", "1"], ["0", "0", ""], ["0", "1", "x"]], 2),
        ([["A", "Y"], ["2", "1"]], 1),
        ([["A", "Y"], ["1", "1"], ["1", "0"]], 1),
        ([["A", "B"]], 2),
        ([], 1),
        ([["A", "Y"]], 0),
        ([["A"] * 9 + ["Y"]], 9),
        ([[" ", "", " "], [" T ", "F", "High"], ["-", "1", "Off"], ["", "", ""], ["0", "?", "*"]], 2),
        ([["A", "B", "Y"], ["1", "1", "maybe"]], 2),
        ([["A", "B", "Y"], ["x", "x", "1"], ["1", "1", "0"]], 2),
        ([["A", "B", "Y1", ""], ["1", "0", "1", "0"], ["0", "1", "x", "1"]], 2),
        ([["A", "Y"], ["1", "1", "junk"], ["", "", ""]], 1),
    ]
    for cells, split in tables:
        try:
            ins, outs, ones, dcs = synth.parse_table(cells, split)
            parse_cases.append({"cells": cells, "split": split, "ok": True, "ins": ins, "outs": outs,
                                "ones": [sorted(s) for s in ones], "dcs": [sorted(s) for s in dcs]})
        except ValueError as e:
            parse_cases.append({"cells": cells, "split": split, "ok": False, "error": str(e)})
    blank = [{"ni": ni, "no": no, "table": synth.blank_table(ni, no)} for ni, no in [(1, 1), (2, 1), (3, 2), (9, 2)]]
    return {"minimize": minimize_cases, "set_orders": set_orders, "parse": parse_cases, "blank": blank}


def main():
    data = {"scenarios": [scenario(n, o) for n, o in SCENARIOS], "synth": synth_fixtures()}
    with open(OUT, "w") as f:
        json.dump(data, f)
    print(f"wrote {OUT}: {len(data['scenarios'])} scenarios, "
          f"{sum(len(s['steps']) for s in data['scenarios'])} steps, {os.path.getsize(OUT)} bytes")


if __name__ == "__main__":
    main()
