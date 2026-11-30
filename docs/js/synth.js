// Truth table -> minimal sum-of-products (port of logicsim/synth.py).
//
// Bit order: input column 0 is the most significant bit, matching the row
// order of Circuit.truthTable.
//
// Implicants are arrays [value, mask]: mask bits are "don't care" positions.
//
// Faithfulness note: Python's minimize() breaks ties by the iteration order
// of CPython sets of tuples. To build exactly the same circuits as the
// desktop app, this module emulates CPython's set hash table (PySet below),
// so iteration order - and therefore every tie-break - matches.

export const MAX_SYNTH_INPUTS = 8;          // an AND gate has at most 8 inputs
export const ONE = new Set(["1", "h", "high", "true", "t", "on"]);
export const ZERO = new Set(["0", "l", "low", "false", "f", "off", ""]);
export const DONT_CARE = new Set(["x", "-", "?", "*"]);

export function _bits(n, value, i) {
  return (value >> (n - 1 - i)) & 1;
}

function popcount(x) {
  let c = 0;
  while (x) { c += x & 1; x >>>= 1; }
  return c;
}

/**
 * Read a truth table whose first row is the header.
 * Columns < splitCol are inputs, the rest are outputs.
 * Returns [inputNames, outputNames, ones, dontCares] where ones/dontCares are
 * one Set of minterms per output (insertion order = Python's add order).
 * Throws Error with a user-readable message on bad input.
 */
export function parseTable(cells, splitCol) {
  if (!cells || cells.length < 1) throw new Error("The table is empty.");
  const header = cells[0].map((c) => String(c).trim());
  const nCols = header.length;
  const n = splitCol;
  if (n < 1) throw new Error("The table needs at least one input column.");
  if (n > MAX_SYNTH_INPUTS) throw new Error(`At most ${MAX_SYNTH_INPUTS} inputs are supported.`);
  if (nCols - n < 1) throw new Error("The table needs at least one output column.");
  const inNames = [];
  for (let i = 0; i < n; i++) inNames.push(header[i] || _defaultIn(i));
  const nOut = nCols - n;
  const outNames = [];
  for (let j = 0; j < nOut; j++) outNames.push(header[n + j] || _defaultOut(j, nOut));
  const ones = [], dcs = [];
  for (let j = 0; j < nOut; j++) { ones.push(new Set()); dcs.push(new Set()); }
  const seen = new Map();
  const orig = (r, c) => { const row = cells[r - 1]; return row && c < row.length ? row[c] : ""; };
  for (let r = 2; r <= cells.length; r++) {
    const raw = cells[r - 1];
    const row = raw.map((c) => String(c).trim().toLowerCase());
    while (row.length < nCols) row.push("");
    if (row.every((c) => c === "")) continue;
    let patterns = [0];
    for (let i = 0; i < n; i++) {
      const c = row[i];
      const bit = 1 << (n - 1 - i);
      if (c === "1" || c === "h" || c === "true" || c === "t") {
        patterns = patterns.map((p) => p | bit);
      } else if (c === "0" || c === "l" || c === "false" || c === "f") {
        // nothing
      } else if (DONT_CARE.has(c)) {
        patterns = patterns.concat(patterns.map((p) => p | bit));
      } else {
        throw new Error(`Row ${r}: input '${orig(r, i)}' must be 0, 1 or x.`);
      }
    }
    const outs = [];
    for (let j = 0; j < nOut; j++) {
      const c = row[n + j];
      if (ONE.has(c)) outs.push(1);
      else if (ZERO.has(c)) outs.push(0);
      else if (DONT_CARE.has(c)) outs.push(null);
      else throw new Error(`Row ${r}: output '${orig(r, n + j)}' must be 0, 1 or x.`);
    }
    const key = outs.map((v) => (v === null ? "x" : String(v))).join(",");
    for (const m of patterns) {
      if (seen.has(m) && seen.get(m) !== key) {
        throw new Error(`Row ${r} contradicts an earlier row for the same inputs.`);
      }
      seen.set(m, key);
      outs.forEach((v, j) => {
        if (v === 1) ones[j].add(m);
        else if (v === null) dcs[j].add(m);
      });
    }
  }
  return [inNames, outNames, ones, dcs];
}

export function _defaultIn(i) {
  return i < 8 ? "ABCDEFGH"[i] : `I${i + 1}`;
}

export function _defaultOut(j, nOut) {
  return nOut === 1 ? "Y" : `Y${j + 1}`;
}

// --------------------------------------------------------------------------
// CPython set emulation (Objects/setobject.c), keys: small non-negative ints
// or arrays of such ints (tuples). Only used to reproduce iteration order.
// --------------------------------------------------------------------------
const M64 = (1n << 64n) - 1n;
const XXPRIME_1 = 11400714785074694791n;
const XXPRIME_2 = 14029467366897019727n;
const XXPRIME_5 = 2870177450012600261n;
const LINEAR_PROBES = 9;
const PERTURB_SHIFT = 5n;
const PySet_MINSIZE = 8;

function pyHash(key) {          // unsigned 64-bit BigInt
  if (typeof key === "number") return BigInt(key) & M64;   // small ints hash to themselves
  let acc = XXPRIME_5;
  for (const item of key) {
    const lane = pyHash(item);
    acc = (acc + lane * XXPRIME_2) & M64;
    acc = ((acc << 31n) | (acc >> 33n)) & M64;
    acc = (acc * XXPRIME_1) & M64;
  }
  acc = (acc + (BigInt(key.length) ^ (XXPRIME_5 ^ 3527539n))) & M64;
  if (acc === M64) return 1546275796n;
  return acc;
}

const keyStr = (k) => (typeof k === "number" ? String(k) : k.join(","));
const DUMMY = { dummy: true };

export class PySet {
  constructor() {
    this.mask = PySet_MINSIZE - 1;
    this.table = new Array(PySet_MINSIZE).fill(null);
    this.fill = 0;
    this.used = 0;
  }

  static fromIterable(it) {     // set(list) / a set built by successive .add()
    const s = new PySet();
    for (const k of it) s.add(k);
    return s;
  }

  static fromSet(other) {       // set(other_set) / other.copy()
    const s = new PySet();
    s._merge(other);
    return s;
  }

  get size() { return this.used; }

  *[Symbol.iterator]() {
    for (const e of this.table) if (e !== null && e !== DUMMY) yield e.key;
  }

  _entries() {
    return this.table.filter((e) => e !== null && e !== DUMMY);
  }

  _find(key, hash, ks) {         // index of active entry or -1
    const mask = this.mask;
    let i = Number(hash & BigInt(mask));
    let perturb = hash;
    for (;;) {
      let probes = i + LINEAR_PROBES <= mask ? LINEAR_PROBES : 0;
      let j = i;
      do {
        const e = this.table[j];
        if (e === null) return -1;
        if (e !== DUMMY && e.hash === hash && e.ks === ks) return j;
        j++;
      } while (probes--);
      perturb >>= PERTURB_SHIFT;
      i = Number((BigInt(i) * 5n + 1n + perturb) & BigInt(mask));
    }
  }

  has(key) {
    return this._find(key, pyHash(key), keyStr(key)) >= 0;
  }

  add(key) {
    this._addEntry({ key, hash: pyHash(key), ks: keyStr(key) });
  }

  _addEntry(entry) {
    const mask = this.mask;
    let i = Number(entry.hash & BigInt(mask));
    let perturb = entry.hash;
    let freeslot = -1;
    for (;;) {
      let probes = i + LINEAR_PROBES <= mask ? LINEAR_PROBES : 0;
      let j = i;
      do {
        const e = this.table[j];
        if (e === null) {
          if (freeslot >= 0) {
            this.used++;
            this.table[freeslot] = entry;
            return;
          }
          this.fill++;
          this.used++;
          this.table[j] = entry;
          if (this.fill * 5 < mask * 3) return;
          this._resize(this.used > 50000 ? this.used * 2 : this.used * 4);
          return;
        }
        if (e === DUMMY) {
          if (freeslot < 0) freeslot = j;
        } else if (e.hash === entry.hash && e.ks === entry.ks) {
          return;   // already present
        }
        j++;
      } while (probes--);
      perturb >>= PERTURB_SHIFT;
      i = Number((BigInt(i) * 5n + 1n + perturb) & BigInt(mask));
    }
  }

  static _insertClean(table, mask, entry) {
    let i = Number(entry.hash & BigInt(mask));
    let perturb = entry.hash;
    for (;;) {
      if (table[i] === null) { table[i] = entry; return; }
      if (i + LINEAR_PROBES <= mask) {
        for (let j = 1; j <= LINEAR_PROBES; j++) {
          if (table[i + j] === null) { table[i + j] = entry; return; }
        }
      }
      perturb >>= PERTURB_SHIFT;
      i = Number((BigInt(i) * 5n + 1n + perturb) & BigInt(mask));
    }
  }

  _resize(minused) {
    let newsize = PySet_MINSIZE;
    while (newsize <= minused) newsize *= 2;
    const old = this.table;
    this.table = new Array(newsize).fill(null);
    this.mask = newsize - 1;
    this.fill = this.used;
    for (const e of old) {
      if (e !== null && e !== DUMMY) PySet._insertClean(this.table, this.mask, e);
    }
  }

  discard(key) {
    const idx = this._find(key, pyHash(key), keyStr(key));
    if (idx < 0) return false;
    this.table[idx] = DUMMY;
    this.used--;
    return true;
  }

  _merge(other) {               // set_merge
    if (other === this || other.used === 0) return;
    if ((this.fill + other.used) * 5 >= this.mask * 3) {
      this._resize((this.used + other.used) * 2);
    }
    if (this.fill === 0 && this.mask === other.mask && other.fill === other.used) {
      for (let i = 0; i <= other.mask; i++) {
        const e = other.table[i];
        if (e !== null) this.table[i] = e;
      }
      this.fill = other.fill;
      this.used = other.used;
      return;
    }
    if (this.fill === 0) {
      this.fill = other.used;
      this.used = other.used;
      for (const e of other.table) {
        if (e !== null && e !== DUMMY) PySet._insertClean(this.table, this.mask, e);
      }
      return;
    }
    for (const e of other.table) {
      if (e !== null && e !== DUMMY) this._addEntry(e);
    }
  }

  union(other) {                // a | b
    const r = PySet.fromSet(this);
    if (other !== this) r._merge(other);
    return r;
  }

  ior(other) {                  // a |= b
    this._merge(other);
    return this;
  }

  difference(other) {           // a - b
    if ((this.used >> 2) > other.used) {
      const r = PySet.fromSet(this);
      let src = other;
      if ((other.used >> 3) > r.used) src = r.intersection(other);
      for (const e of src._entries()) {
        const idx = r._find(e.key, e.hash, e.ks);
        if (idx >= 0) { r.table[idx] = DUMMY; r.used--; }
      }
      if (r.fill - r.used > Math.floor(r.mask / 4)) {
        r._resize(r.used > 50000 ? r.used * 2 : r.used * 4);
      }
      return r;
    }
    const r = new PySet();
    for (const e of this._entries()) {
      if (other._find(e.key, e.hash, e.ks) < 0) r._addEntry(e);
    }
    return r;
  }

  intersection(other) {         // only for completeness of difference()
    let a = this, b = other;
    if (a.used > b.used) { a = other; b = this; }
    const r = new PySet();
    for (const e of a._entries()) if (b._find(e.key, e.hash, e.ks) >= 0) r._addEntry(e);
    return r;
  }
}

function toPySet(x) {
  if (x instanceof PySet) return x;
  return PySet.fromIterable(x || []);
}

const covers = (imp, m) => (m & ~imp[1]) === imp[0];
const impEq = (a, b) => a[0] === b[0] && a[1] === b[1];

/**
 * Quine-McCluskey with a greedy cover. Returns implicants [value, mask];
 * an empty array means constant 0, [[0, allOnesMask]] means constant 1.
 * `ones`/`dontCares`: Set, array or other iterable of minterms (iteration
 * order is taken as the order the Python set was built in).
 */
export function minimize(n, ones, dontCares = []) {
  const onesIn = toPySet(ones);
  const dcIn = toPySet(dontCares);
  // ones = set(ones) - set(dont_cares)
  const dcSet = PySet.fromSet(dcIn);
  const onesSet = PySet.fromSet(onesIn).difference(dcSet);
  if (onesSet.size === 0) return [];
  const full = (1 << n) - 1;
  let terms = new PySet();
  for (const m of onesSet.union(PySet.fromSet(dcIn))) terms.add([m, 0]);
  if (onesSet.union(PySet.fromSet(dcIn)).size === (1 << n)) return [[0, full]];
  const primes = new PySet();
  while (terms.size) {
    const used = new PySet();
    const nxt = new PySet();
    const groups = new Map();      // "mask,cnt" -> {mask, cnt, list}
    for (const t of terms) {
      const k = `${t[1]},${popcount(t[0])}`;
      if (!groups.has(k)) groups.set(k, { mask: t[1], cnt: popcount(t[0]), list: [] });
      groups.get(k).list.push(t);
    }
    for (const { mask, cnt, list: group } of groups.values()) {
      const o = groups.get(`${mask},${cnt + 1}`);
      const other = o ? o.list : [];
      for (const a of group) {
        for (const b of other) {
          const diff = a[0] ^ b[0];
          if ((diff & (diff - 1)) === 0) {   // exactly one differing bit
            nxt.add([a[0] & ~diff, mask | diff]);
            used.add(a);
            used.add(b);
          }
        }
      }
    }
    primes.ior(terms.difference(used));
    terms = nxt;
  }

  const primeList = [...primes];
  const remaining = new Set(onesSet);
  let chosen = [];
  // essential prime implicants first
  const sortedOnes = [...onesSet].sort((a, b) => a - b);
  for (const m of sortedOnes) {
    const cands = primeList.filter((p) => covers(p, m));
    if (cands.length === 1 && !chosen.some((q) => impEq(q, cands[0]))) chosen.push(cands[0]);
  }
  for (const p of chosen) for (const m of [...remaining]) if (covers(p, m)) remaining.delete(m);
  // greedy: most coverage, then fewest literals
  while (remaining.size) {
    let best = null, bestKey = null;
    for (const p of primeList) {
      let cov = 0;
      for (const m of remaining) if (covers(p, m)) cov++;
      const key = [cov, popcount(p[1])];
      if (best === null || key[0] > bestKey[0] || (key[0] === bestKey[0] && key[1] > bestKey[1])) {
        best = p;
        bestKey = key;
      }
    }
    chosen.push(best);
    for (const m of [...remaining]) if (covers(best, m)) remaining.delete(m);
  }
  // drop redundant implicants
  for (const p of [...chosen]) {
    const rest = chosen.filter((q) => !impEq(q, p));
    if ([...onesSet].every((m) => rest.some((q) => covers(q, m)))) chosen = rest;
  }
  return chosen
    .map((p) => [p[0], p[1]])
    .sort((a, b) => (popcount(a[1]) - popcount(b[1])) || (a[0] - b[0]));
}

/** [input index, positive?] for every variable the implicant depends on. */
export function literals(n, imp) {
  const [value, mask] = imp;
  const out = [];
  for (let i = 0; i < n; i++) {
    const bit = 1 << (n - 1 - i);
    if (!(mask & bit)) out.push([i, Boolean(value & bit)]);
  }
  return out;
}

/** Human readable sum of products, e.g. "A·B' + C". */
export function expression(n, names, imps) {
  if (!imps.length) return "0";
  const parts = [];
  for (const imp of imps) {
    const lits = literals(n, imp);
    if (!lits.length) return "1";
    parts.push(lits.map(([i, pos]) => names[i] + (pos ? "" : "'")).join("·"));
  }
  return parts.join(" + ");
}

export function blankTable(nInputs, nOutputs) {
  const header = [];
  for (let i = 0; i < nInputs; i++) header.push(_defaultIn(i));
  for (let j = 0; j < nOutputs; j++) header.push(_defaultOut(j, nOutputs));
  const rows = [header];
  for (let m = 0; m < 2 ** nInputs; m++) {
    const r = [];
    for (let i = 0; i < nInputs; i++) r.push(String(_bits(nInputs, m, i)));
    for (let j = 0; j < nOutputs; j++) r.push("0");
    rows.push(r);
  }
  return rows;
}
