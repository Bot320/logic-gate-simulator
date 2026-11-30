"""Truth table → minimal sum-of-products (no GTK dependency).

Bit order: input column 0 is the most significant bit, matching the row
order of ``Circuit.truth_table``.
"""
from __future__ import annotations

from itertools import combinations

MAX_SYNTH_INPUTS = 8          # an AND gate has at most 8 inputs
ONE = {"1", "h", "high", "true", "t", "on"}
ZERO = {"0", "l", "low", "false", "f", "off", ""}
DONT_CARE = {"x", "-", "?", "*"}

Implicant = tuple[int, int]   # (value, mask): mask bits are "don't care" positions


def _bits(n: int, value: int, i: int) -> int:
    return (value >> (n - 1 - i)) & 1


def parse_table(cells: list[list[str]], split_col: int):
    """Read a truth table whose first row is the header.

    Columns ``< split_col`` are inputs, the rest are outputs. Input cells may
    be 0/1 or x/- (row applies to both values). Output cells: 1, 0 (or blank),
    x/- for don't care. Combinations not listed in the table are 0.

    Returns (input_names, output_names, ones, dont_cares) where ``ones`` and
    ``dont_cares`` are one set of minterms per output. Raises ValueError with a
    user-readable message on bad input.
    """
    if not cells or len(cells) < 1:
        raise ValueError("The table is empty.")
    header = [c.strip() for c in cells[0]]
    n_cols = len(header)
    n = split_col
    if n < 1:
        raise ValueError("The table needs at least one input column.")
    if n > MAX_SYNTH_INPUTS:
        raise ValueError(f"At most {MAX_SYNTH_INPUTS} inputs are supported.")
    if n_cols - n < 1:
        raise ValueError("The table needs at least one output column.")
    in_names = [header[i] or _default_in(i) for i in range(n)]
    n_out = n_cols - n
    out_names = [header[n + j] or (_default_out(j, n_out)) for j in range(n_out)]
    ones = [set() for _ in range(n_out)]
    dcs = [set() for _ in range(n_out)]
    seen: dict[int, tuple] = {}
    for r, row in enumerate(cells[1:], start=2):
        row = [c.strip().lower() for c in row] + [""] * (n_cols - len(row))
        if all(c == "" for c in row):
            continue
        patterns = [0]
        for i in range(n):
            c = row[i]
            bit = 1 << (n - 1 - i)
            if c in ("1", "h", "true", "t"):
                patterns = [p | bit for p in patterns]
            elif c in ("0", "l", "false", "f"):
                pass
            elif c in DONT_CARE:
                patterns = patterns + [p | bit for p in patterns]
            else:
                raise ValueError(f"Row {r}: input '{cells[r - 1][i]}' must be 0, 1 or x.")
        outs = []
        for j in range(n_out):
            c = row[n + j]
            if c in ONE:
                outs.append(1)
            elif c in ZERO:
                outs.append(0)
            elif c in DONT_CARE:
                outs.append(None)
            else:
                raise ValueError(f"Row {r}: output '{cells[r - 1][n + j]}' must be 0, 1 or x.")
        outs = tuple(outs)
        for m in patterns:
            if m in seen and seen[m] != outs:
                raise ValueError(f"Row {r} contradicts an earlier row for the same inputs.")
            seen[m] = outs
            for j, v in enumerate(outs):
                if v == 1:
                    ones[j].add(m)
                elif v is None:
                    dcs[j].add(m)
    return in_names, out_names, ones, dcs


def _default_in(i: int) -> str:
    return "ABCDEFGH"[i] if i < 8 else f"I{i + 1}"


def _default_out(j: int, n_out: int) -> str:
    return "Y" if n_out == 1 else f"Y{j + 1}"


def minimize(n: int, ones: set[int], dont_cares: set[int] = frozenset()) -> list[Implicant]:
    """Quine–McCluskey with a greedy cover. Returns implicants (value, mask);
    an empty list means constant 0, [(0, all_ones_mask)] means constant 1."""
    ones = set(ones) - set(dont_cares)
    if not ones:
        return []
    full = (1 << n) - 1
    terms = {(m, 0) for m in ones | set(dont_cares)}
    if len(ones | set(dont_cares)) == (1 << n):
        return [(0, full)]
    primes: set[Implicant] = set()
    while terms:
        used: set[Implicant] = set()
        nxt: set[Implicant] = set()
        groups: dict[tuple[int, int], list[Implicant]] = {}
        for t in terms:
            groups.setdefault((t[1], bin(t[0]).count("1")), []).append(t)
        for (mask, cnt), group in groups.items():
            other = groups.get((mask, cnt + 1), [])
            for a in group:
                for b in other:
                    diff = a[0] ^ b[0]
                    if diff & (diff - 1) == 0:   # exactly one differing bit
                        nxt.add((a[0] & ~diff, mask | diff))
                        used.add(a)
                        used.add(b)
        primes |= terms - used
        terms = nxt

    def covers(imp: Implicant, m: int) -> bool:
        return (m & ~imp[1]) == imp[0]

    remaining = set(ones)
    chosen: list[Implicant] = []
    # essential prime implicants first
    for m in sorted(ones):
        cands = [p for p in primes if covers(p, m)]
        if len(cands) == 1 and cands[0] not in chosen:
            chosen.append(cands[0])
    for p in chosen:
        remaining -= {m for m in remaining if covers(p, m)}
    # greedy: most coverage, then fewest literals
    while remaining:
        best = max(primes, key=lambda p: (sum(covers(p, m) for m in remaining),
                                          bin(p[1]).count("1")))
        chosen.append(best)
        remaining -= {m for m in remaining if covers(best, m)}
    # drop redundant implicants
    for p in list(chosen):
        rest = [q for q in chosen if q != p]
        if all(any(covers(q, m) for q in rest) for m in ones):
            chosen = rest
    return sorted(chosen, key=lambda p: (bin(p[1]).count("1"), p[0]))


def literals(n: int, imp: Implicant) -> list[tuple[int, bool]]:
    """(input index, positive?) for every variable the implicant depends on."""
    value, mask = imp
    out = []
    for i in range(n):
        bit = 1 << (n - 1 - i)
        if not mask & bit:
            out.append((i, bool(value & bit)))
    return out


def expression(n: int, names: list[str], imps: list[Implicant]) -> str:
    """Human readable sum of products, e.g. "A·B' + C"."""
    if not imps:
        return "0"
    parts = []
    for imp in imps:
        lits = literals(n, imp)
        if not lits:
            return "1"
        parts.append("·".join(names[i] + ("" if pos else "'") for i, pos in lits))
    return " + ".join(parts)


def blank_table(n_inputs: int, n_outputs: int) -> list[list[str]]:
    header = [_default_in(i) for i in range(n_inputs)] + \
             [_default_out(j, n_outputs) for j in range(n_outputs)]
    rows = [header]
    for m in range(2 ** n_inputs):
        rows.append([str(_bits(n_inputs, m, i)) for i in range(n_inputs)] + ["0"] * n_outputs)
    return rows
