import itertools
import unittest

from logicsim.model import Circuit, Kind, MULTI_INPUT_KINDS, evaluate

TRUTH = {
    Kind.AND: lambda a, b: a and b,
    Kind.OR: lambda a, b: a or b,
    Kind.NAND: lambda a, b: not (a and b),
    Kind.NOR: lambda a, b: not (a or b),
    Kind.XOR: lambda a, b: a != b,
    Kind.XNOR: lambda a, b: a == b,
}


def build(kind, n=2):
    c = Circuit()
    sw = [c.add(Kind.SWITCH, 0, 2 * i) for i in range(n)]
    g = c.add(kind, 6, 0, n_inputs=n)
    led = c.add(Kind.LED, 14, 0)
    for i, s in enumerate(sw):
        c.connect(s.id, 0, g.id, i)
    c.connect(g.id, 0, led.id, 0)
    return c, sw, g, led


class TruthTables(unittest.TestCase):
    def test_two_input_gates(self):
        for kind, fn in TRUTH.items():
            c, sw, g, led = build(kind)
            for a, b in itertools.product([False, True], repeat=2):
                c.set_source(sw[0].id, a)
                c.set_source(sw[1].id, b)
                self.assertEqual(led.state, fn(a, b), f"{kind} {a} {b}")
                self.assertEqual(g.powered, fn(a, b))

    def test_not_and_buffer(self):
        for kind, fn in ((Kind.NOT, lambda a: not a), (Kind.BUFFER, lambda a: a)):
            c = Circuit()
            s, g, led = c.add(Kind.SWITCH), c.add(kind), c.add(Kind.LED)
            c.connect(s.id, 0, g.id, 0)
            c.connect(g.id, 0, led.id, 0)
            for a in (False, True):
                c.set_source(s.id, a)
                self.assertEqual(led.state, fn(a))

    def test_multi_input_xor_is_parity(self):
        self.assertTrue(evaluate(Kind.XOR, [True, True, True]))
        self.assertFalse(evaluate(Kind.XOR, [True, True, False, False]))

    def test_four_input_and(self):
        c, sw, g, led = build(Kind.AND, 4)
        for s in sw[:3]:
            c.set_source(s.id, True)
        self.assertFalse(led.state)
        c.set_source(sw[3].id, True)
        self.assertTrue(led.state)


class Editing(unittest.TestCase):
    def test_input_accepts_single_driver(self):
        c = Circuit()
        a, b, led = c.add(Kind.SWITCH), c.add(Kind.SWITCH), c.add(Kind.LED)
        c.connect(a.id, 0, led.id, 0)
        c.connect(b.id, 0, led.id, 0)
        self.assertEqual(len(c.wires), 1)
        self.assertEqual(c.wires[0].src, b.id)

    def test_invalid_connections(self):
        c = Circuit()
        a, led = c.add(Kind.SWITCH), c.add(Kind.LED)
        self.assertIsNone(c.connect(led.id, 0, a.id, 0))   # LED has no output
        self.assertIsNone(c.connect(a.id, 0, a.id, 0))     # self loop
        self.assertIsNone(c.connect(a.id, 0, led.id, 1))   # pin out of range

    def test_remove_drops_wires(self):
        c, sw, g, led = build(Kind.AND)
        c.remove(g.id)
        self.assertEqual(c.wires, [])

    def test_shrinking_inputs_drops_wires(self):
        c, sw, g, led = build(Kind.OR, 4)
        c.set_input_count(g.id, 2)
        self.assertEqual(sum(1 for w in c.wires if w.dst == g.id), 2)

    def test_pins_inside_box(self):
        c = Circuit()
        for kind in Kind:
            comp = c.add(kind, n_inputs=3)
            w, h = comp.size
            for i in range(comp.input_count):
                x, y = comp.input_pin_pos(i)
                self.assertTrue(x == 0 and 0 < y < h)
            if comp.output_count:
                self.assertEqual(comp.output_pin_pos()[0], w)


class Feedback(unittest.TestCase):
    def test_sr_latch_holds_state(self):
        c = Circuit()
        s, r = c.add(Kind.BUTTON), c.add(Kind.BUTTON)
        n1, n2 = c.add(Kind.NOR), c.add(Kind.NOR)
        q = c.add(Kind.LED)
        c.connect(r.id, 0, n1.id, 0)
        c.connect(n2.id, 0, n1.id, 1)
        c.connect(s.id, 0, n2.id, 0)
        c.connect(n1.id, 0, n2.id, 1)
        c.connect(n1.id, 0, q.id, 0)
        c.set_source(s.id, True); c.set_source(s.id, False)
        self.assertTrue(q.state)
        c.set_source(r.id, True); c.set_source(r.id, False)
        self.assertFalse(q.state)
        self.assertFalse(c.unstable)

    def test_ring_oscillator_flagged(self):
        c = Circuit()
        n = c.add(Kind.NOT)
        b = c.add(Kind.BUFFER)
        c.connect(n.id, 0, b.id, 0)
        c.connect(b.id, 0, n.id, 0)
        self.assertTrue(c.unstable)


class Persistence(unittest.TestCase):
    def test_round_trip(self):
        c, sw, g, led = build(Kind.XNOR, 3)
        c.set_source(sw[0].id, True)
        c2 = Circuit.from_json(c.to_json())
        self.assertEqual(len(c2.components), len(c.components))
        self.assertEqual(len(c2.wires), len(c.wires))
        self.assertEqual(c2.components[led.id].state, led.state)
        self.assertEqual(c2.add(Kind.LED).id, max(c.components) + 1)


class Annotations(unittest.TestCase):
    def test_truth_table_and(self):
        c, sw, g, led = build(Kind.AND)
        t = c.truth_table()
        self.assertEqual(t.input_names, ["A", "B"])
        self.assertEqual(t.output_names, ["Y"])
        self.assertEqual([r[1][0] for r in t.rows], [False, False, False, True])

    def test_truth_table_restores_state(self):
        c, sw, g, led = build(Kind.OR)
        c.set_source(sw[1].id, True)
        c.truth_table()
        self.assertTrue(sw[1].state)
        self.assertTrue(led.state)

    def test_live_truth_table_updates(self):
        c, sw, g, led = build(Kind.AND)
        tt = c.add_truth_table(20, 0)
        self.assertEqual(tt.cells[0], ["A", "B", "Y"])
        self.assertEqual(tt.cells[4], ["1", "1", "1"])
        self.assertEqual(tt.split_col, 2)
        c.set_label(led.id, "Out")
        self.assertEqual(tt.cells[0][2], "Out")
        c.set_input_count(g.id, 3)          # 3rd input unconnected -> AND always 0
        self.assertEqual(tt.cells[4], ["1", "1", "0"])
        c.set_source(sw[0].id, True)
        self.assertEqual(tt.active_row, 3)  # A=1, B=0

    def test_editing_truth_table_freezes_it(self):
        c, sw, g, led = build(Kind.XOR)
        tt = c.add_truth_table(20, 0)
        tt.set_cell(1, 0, "x")
        self.assertFalse(tt.auto)
        c.remove(g.id)
        self.assertEqual(tt.cells[1][0], "x")

    def test_table_rows_cols(self):
        c = Circuit()
        t = c.add_table(0, 0, rows=2, cols=2)
        t.add_col(); t.add_row()
        self.assertEqual((t.rows, t.cols), (3, 3))
        self.assertEqual(t.size, (9, 6))
        self.assertEqual(t.cell_at(4, 3), (1, 1))
        t.remove_col(0)
        self.assertEqual(t.size, (6, 6))

    def test_frame_moves_contents(self):
        c = Circuit()
        f = c.add_frame(0, 0, 20, 10)
        inside = c.add(Kind.AND, 2, 2)
        outside = c.add(Kind.AND, 30, 2)
        led = c.add(Kind.LED, 25, 2)
        w = c.connect(inside.id, 0, led.id, 0, waypoints=[(10, 5), (22, 5)])
        note = c.add_text(1, 7)
        c.move_frame(f, 5, 3)
        self.assertEqual((inside.x, inside.y), (7, 5))
        self.assertEqual((outside.x, outside.y), (30, 2))
        self.assertEqual((note.x, note.y), (6, 10))
        self.assertEqual(w.waypoints, [(15, 8), (22, 5)])

    def test_waypoints_and_persistence(self):
        c, sw, g, led = build(Kind.NAND)
        w = c.wires[-1]
        c.insert_waypoint(w, 0, (10, 10))
        c.insert_waypoint(w, 1, (12, 10))
        c.move_waypoint(w, 1, (13, 11))
        c.set_label(sw[0].id, "En")
        c.add_frame(0, 0, text="Title\nbody", color="blue")
        c.add_truth_table(30, 0)
        c2 = Circuit.from_json(c.to_json())
        w2 = [x for x in c2.wires if x.dst == led.id][0]
        self.assertEqual(w2.waypoints, [(10, 10), (13, 11)])
        self.assertEqual(c2.components[sw[0].id].label, "En")
        kinds = sorted(a.kind.value for a in c2.annotations.values())
        self.assertEqual(kinds, ["FRAME", "TABLE"])
        tt = [a for a in c2.annotations.values() if a.auto][0]
        self.assertEqual(tt.cells[0], ["En", "B", "Y"])
        ids = list(c2.components) + list(c2.annotations)
        self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
