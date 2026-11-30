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


if __name__ == "__main__":
    unittest.main()
