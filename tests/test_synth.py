import itertools
import random
import unittest

from logicsim import synth
from logicsim.model import Circuit, Kind


def check_circuit(test, circuit, ann):
    """The built circuit must reproduce every specified (non don't-care) row."""
    in_names, out_names, ones, dcs = synth.parse_table(ann.cells, ann.split_col)
    n = len(in_names)
    gen = set(ann.generated)
    switches = {c.label: c for c in circuit.components.values()
                if c.id in gen and c.kind == Kind.SWITCH}
    leds = {c.label: c for c in circuit.components.values()
            if c.id in gen and c.kind == Kind.LED}
    test.assertEqual(sorted(switches), sorted(in_names))
    test.assertEqual(sorted(leds), sorted(out_names))
    for m in range(2 ** n):
        for i, name in enumerate(in_names):
            circuit.set_source(switches[name].id, bool(m >> (n - 1 - i) & 1))
        test.assertFalse(circuit.unstable)
        for j, name in enumerate(out_names):
            if m in dcs[j]:
                continue
            test.assertEqual(leds[name].state, m in ones[j], f"minterm {m} output {name}")


def fill(ann, fn):
    n = ann.split_col
    for r, row in enumerate(ann.cells[1:], start=1):
        bits = [int(v) for v in row[:n]]
        for j, v in enumerate(fn(*bits)):
            ann.set_cell(r, n + j, v)


class Minimize(unittest.TestCase):
    def test_known_functions(self):
        self.assertEqual(synth.minimize(2, set()), [])
        self.assertEqual(synth.minimize(2, {0, 1, 2, 3}), [(0, 3)])
        self.assertEqual(synth.expression(2, ["A", "B"], synth.minimize(2, {3})), "A·B")
        self.assertEqual(synth.expression(2, ["A", "B"], synth.minimize(2, {1, 2})), "A'·B + A·B'")
        # majority function: 3 two-literal terms
        maj = synth.minimize(3, {3, 5, 6, 7})
        self.assertEqual(len(maj), 3)
        self.assertTrue(all(len(synth.literals(3, t)) == 2 for t in maj))

    def test_dont_cares_simplify(self):
        # BCD "> 4" style: ones {5,6,7}, dc {}, vs with dc 8..15 on 4 vars
        self.assertEqual(synth.expression(4, list("ABCD"),
                         synth.minimize(4, {8, 9}, set(range(10, 16)))), "A")

    def test_random_functions_are_exact(self):
        rng = random.Random(7)
        for n in range(1, 6):
            for _ in range(30):
                ones = {m for m in range(2 ** n) if rng.random() < 0.5}
                dcs = {m for m in range(2 ** n) if m not in ones and rng.random() < 0.2}
                imps = synth.minimize(n, ones, dcs)
                for m in range(2 ** n):
                    covered = any((m & ~mask) == val for val, mask in imps)
                    if m in ones:
                        self.assertTrue(covered)
                    elif m not in dcs:
                        self.assertFalse(covered)


class Parse(unittest.TestCase):
    def test_parse_with_wildcards_and_blanks(self):
        cells = [["A", "B", "Q"], ["1", "x", "1"], ["0", "0", ""], ["0", "1", "x"]]
        ins, outs, ones, dcs = synth.parse_table(cells, 2)
        self.assertEqual((ins, outs), (["A", "B"], ["Q"]))
        self.assertEqual(ones[0], {2, 3})
        self.assertEqual(dcs[0], {1})

    def test_errors(self):
        with self.assertRaises(ValueError):
            synth.parse_table([["A", "Y"], ["2", "1"]], 1)
        with self.assertRaises(ValueError):
            synth.parse_table([["A", "Y"], ["1", "1"], ["1", "0"]], 1)   # contradiction
        with self.assertRaises(ValueError):
            synth.parse_table([["A", "B"]], 2)                          # no outputs


class Build(unittest.TestCase):
    def test_xor_table(self):
        c = Circuit()
        t = c.add_synth_table(0, 0, 2, 1)
        fill(t, lambda a, b: [str(a ^ b)])
        self.assertTrue(c.build_from_table(t), t.synth_info)
        self.assertIn("Y = ", t.synth_info)
        check_circuit(self, c, t)

    def test_full_adder_two_outputs(self):
        c = Circuit()
        t = c.add_synth_table(0, 0, 3, 2)
        t.cells[0][3:] = ["S", "Cout"]
        fill(t, lambda a, b, ci: [str(a ^ b ^ ci), str(int(a + b + ci >= 2))])
        self.assertTrue(c.build_from_table(t))
        check_circuit(self, c, t)

    def test_constants_and_single_literals(self):
        c = Circuit()
        t = c.add_synth_table(0, 0, 2, 4)
        fill(t, lambda a, b: ["1", "0", str(1 - a), str(b)])
        self.assertTrue(c.build_from_table(t))
        check_circuit(self, c, t)

    def test_wide_or_parity_of_four(self):
        c = Circuit()
        t = c.add_synth_table(0, 0, 4, 1)
        fill(t, lambda *bits: [str(sum(bits) % 2)])
        self.assertTrue(c.build_from_table(t))
        check_circuit(self, c, t)

    def test_random_tables(self):
        rng = random.Random(3)
        for n in (2, 3, 4, 5):
            c = Circuit()
            t = c.add_synth_table(0, 0, n, 2)
            fill(t, lambda *bits: [rng.choice("01x"), rng.choice("01")])
            self.assertTrue(c.build_from_table(t))
            check_circuit(self, c, t)

    def test_rebuild_replaces_and_follows_moves(self):
        c = Circuit()
        t = c.add_synth_table(0, 0, 2, 1)
        fill(t, lambda a, b: [str(a & b)])
        c.build_from_table(t)
        frame = c.annotations[t.generated[-1]]
        c.move_frame(frame, 10, 5)
        first = c.components[t.generated[0]]
        pos = (first.x, first.y)
        fill(t, lambda a, b: [str(a | b)])
        c.build_from_table(t)
        self.assertEqual((c.components[t.generated[0]].x, c.components[t.generated[0]].y), pos)
        self.assertEqual(len([a for a in c.annotations.values() if a.kind.value == "FRAME"]), 1)
        self.assertEqual(sum(1 for x in c.components.values() if x.kind == Kind.SWITCH), 2)
        check_circuit(self, c, t)

    def test_invalid_table_keeps_previous_circuit(self):
        c = Circuit()
        t = c.add_synth_table(0, 0, 2, 1)
        before = list(t.generated)
        t.set_cell(1, 2, "banana")
        self.assertFalse(c.build_from_table(t))
        self.assertFalse(t.synth_ok)
        self.assertEqual(t.generated, before)

    def test_resize_and_persist(self):
        c = Circuit()
        t = c.add_synth_table(0, 0, 2, 1)
        fill(t, lambda a, b: [str(a & b)])
        c.resize_synth_table(t, 2, 2)
        self.assertEqual(t.cells[4][2], "1")
        c.resize_synth_table(t, 3, 1)
        self.assertEqual(t.rows, 9)
        c2 = Circuit.from_json(c.to_json())
        t2 = c2.annotations[t.id]
        self.assertTrue(t2.synth)
        self.assertEqual(t2.generated, t.generated)
        c.detach_synth(t)
        self.assertEqual(t.generated, [])


if __name__ == "__main__":
    unittest.main()
