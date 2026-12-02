#!/usr/bin/env python3
"""Brute-force semantic gate for the set constraint layer (src/fz_set.inc).

Each generator builds a FlatZinc model over small set universes, enumerates the
predicate's true solutions *in Python* (all subsets of the universe, filtered by
the predicate's MiniZinc semantics), runs `fznsolve -a`, and compares the
solution sets exactly -- not just the verdict.  A swapped argument, an inverted
row, a missing selector or a dropped auxiliary therefore fails the gate.

Model shape rules:
  * every set variable is declared `var set of <lo>..<hi>` and marked
    `:: output_var` (or `:: output_array`), so its value appears in the block;
  * integer/bool outputs are printed as well, so a reified predicate is
    compared on the triple (arguments, result);
  * the solver's block order is irrelevant: blocks are canonicalized and
    compared as sets.

Usage: fzn_set_verify.py [N] [SEED] [-v]
"""
import itertools
import os
import random
import re
import subprocess
import sys
import tempfile

FZ = os.environ.get("FZNSOLVE", os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "fznsolve"))

BLOCK = "----------"
UNSAT = "=====UNSATISFIABLE====="
UNKNOWN = "=====UNKNOWN====="


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def subsets(lo, hi):
    vals = list(range(lo, hi + 1))
    out = []
    for r in range(len(vals) + 1):
        for c in itertools.combinations(vals, r):
            out.append(frozenset(c))
    return out


def fzn_setlit(fs):
    if not fs:
        return "{}"
    return "{" + ",".join(str(v) for v in sorted(fs)) + "}"


def run_fzn(text, *options, timeout=120):
    fd, path = tempfile.mkstemp(suffix=".fzn")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        try:
            return subprocess.run([FZ, *options, path], capture_output=True,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def parse_blocks(out):
    """Returns (list_of_blocks, verdict) where each block maps name -> value."""
    verdict = "UNSAT" if UNSAT in out else ("UNKNOWN" if UNKNOWN in out else "SAT")
    blocks = []
    cur = {}
    for line in out.splitlines():
        line = line.strip()
        if line == BLOCK[0:10] or line == BLOCK:
            if cur:
                blocks.append(cur)
            cur = {}
            continue
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*) = (.*);$", line)
        if not m:
            continue
        name, val = m.group(1), m.group(2)
        ma = re.match(r"^array1d\((-?\d+)\.\.(-?\d+), \[(.*)\]\)$", val)
        if ma:
            inner = ma.group(3).strip()
            cur[name] = ("array", tuple(canon_scalar(p) for p in split_top(inner)) if inner else ())
            continue
        cur[name] = canon_scalar(val)
    if cur:
        blocks.append(cur)
    return blocks, verdict


def split_top(text):
    parts, depth, cur = [], 0, ""
    for ch in text:
        if ch in "[{(":
            depth += 1
        elif ch in "]})":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def canon_scalar(val):
    val = val.strip()
    if val.startswith("{") and val.endswith("}"):
        inner = val[1:-1].strip()
        if not inner:
            return ("set", frozenset())
        return ("set", frozenset(int(x) for x in inner.split(",")))
    if val == "true":
        return ("bool", True)
    if val == "false":
        return ("bool", False)
    try:
        return ("int", int(val))
    except ValueError:
        return ("raw", val)


def canon_block(block):
    return tuple(sorted(block.items()))


# ---------------------------------------------------------------------------
# generators: each returns (fzn_text, expected_solution_set)
# ---------------------------------------------------------------------------
def gen_card(rng):
    lo, hi = 1, rng.choice([2, 3])
    k = rng.randint(0, hi - lo + 1)
    text = (f"var set of {lo}..{hi}: S :: output_var;\n"
            f"constraint set_card(S, {k});\nsolve satisfy;\n")
    exp = set()
    for S in subsets(lo, hi):
        if len(S) == k:
            exp.add(canon_block({"S": ("set", S)}))
    return text, exp


def gen_card_array(rng):
    """`set_card` of an *array* of sets: the sum over every element.

    MiniZinc's `sum(card(s[i]))` is the reading; the encoder used to take
    |s[1]| and answer `k = 1` for `[{1}, {1}]`, which no reading of the model
    allows.  `gen_card` above uses a scalar set and could not see that."""
    lo, hi = 1, rng.choice([2, 3])
    n = rng.choice([2, 3])
    k = rng.randint(0, n * (hi - lo + 1))
    reified = rng.random() < 0.5
    decl = (f"array [1..{n}] of var set of {lo}..{hi}: s :: output_array([1..{n}]);\n")
    if reified:
        text = decl + (f"var bool: b :: output_var;\n"
                       f"constraint set_card_reif(s, {k}, b);\nsolve satisfy;\n")
    else:
        text = decl + f"constraint set_card(s, {k});\nsolve satisfy;\n"
    exp = set()
    for combo in itertools.product(subsets(lo, hi), repeat=n):
        total = sum(len(x) for x in combo)
        d = {"s": ("array", tuple(("set", x) for x in combo))}
        if reified:
            d["b"] = ("bool", total == k)
        elif total != k:
            continue
        exp.add(canon_block(d))
    return text, exp


def gen_partition_var(rng):
    """`fzn_partition_set` with the universe as a *variable*.

    One row per value: sum_i m_i(v) = m_U(v).  A 0/1 right-hand side already
    implies disjointness, so the predicate is exactly those rows -- and the
    variable universe used to be refused outright."""
    lo, hi = 1, rng.choice([2, 3])
    n = rng.choice([2, 3])
    names = [chr(ord("A") + i) for i in range(n)]
    decl = "".join(f"var set of {lo}..{hi}: {nm} :: output_var;\n" for nm in names)
    decl += f"var set of {lo}..{hi}: U :: output_var;\n"
    text = decl + (f"constraint fzn_partition_set([{', '.join(names)}], U);\n"
                   "solve satisfy;\n")
    exp = set()
    for combo in itertools.product(subsets(lo, hi), repeat=n):
        if sum(len(x) for x in combo) != len(frozenset().union(*combo)):
            continue
        d = {nm: ("set", x) for nm, x in zip(names, combo)}
        d["U"] = ("set", frozenset().union(*combo))
        exp.add(canon_block(d))
    return text, exp


def gen_in(rng):
    lo, hi = 1, rng.choice([2, 3])
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var set of {lo}..{hi}: S :: output_var;\n"
            "constraint set_in(x, S);\nsolve satisfy;\n")
    exp = set()
    for S in subsets(lo, hi):
        for x in range(lo, hi + 1):
            if x in S:
                exp.add(canon_block({"x": ("int", x), "S": ("set", S)}))
    return text, exp


def gen_in_reif(rng):
    lo, hi = 1, 2
    x = rng.randint(lo, hi)
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var set of {lo}..{hi}: S :: output_var;\n"
            "var bool: b :: output_var;\n"
            f"constraint set_in_reif(x, S, b);\nsolve satisfy;\n")
    exp = set()
    for S in subsets(lo, hi):
        for xv in range(lo, hi + 1):
            b = xv in S
            exp.add(canon_block({"x": ("int", xv), "S": ("set", S), "b": ("bool", b)}))
    return text, exp


REL = {"set_eq": lambda A, B: A == B,
       "set_ne": lambda A, B: A != B,
       "set_le": lambda A, B: A <= B,
       "set_lt": lambda A, B: A < B,
       "set_subset": lambda A, B: A <= B,
       "set_superset": lambda A, B: A >= B}


def gen_relation(rng):
    name = rng.choice(list(REL))
    lo, hi = 1, rng.choice([2, 3])
    text = (f"var set of {lo}..{hi}: A :: output_var;\n"
            f"var set of {lo}..{hi}: B :: output_var;\n"
            f"constraint {name}(A, B);\nsolve satisfy;\n")
    fn = REL[name]
    exp = set()
    for A in subsets(lo, hi):
        for B in subsets(lo, hi):
            if fn(A, B):
                exp.add(canon_block({"A": ("set", A), "B": ("set", B)}))
    return text, exp


def gen_relation_reif(rng):
    name = rng.choice(list(REL)) + "_reif"
    base = REL[name[:-5]]
    lo, hi = 1, 2
    text = (f"var set of {lo}..{hi}: A :: output_var;\n"
            f"var set of {lo}..{hi}: B :: output_var;\n"
            "var bool: b :: output_var;\n"
            f"constraint {name}(A, B, b);\nsolve satisfy;\n")
    exp = set()
    for A in subsets(lo, hi):
        for B in subsets(lo, hi):
            exp.add(canon_block({"A": ("set", A), "B": ("set", B),
                                 "b": ("bool", base(A, B))}))
    return text, exp


OPS = {"set_union": lambda A, B: A | B,
       "set_intersect": lambda A, B: A & B,
       "set_diff": lambda A, B: A - B,
       "set_symdiff": lambda A, B: A ^ B}


def gen_op(rng):
    name = rng.choice(list(OPS))
    lo, hi = 1, rng.choice([2, 3])
    text = (f"var set of {lo}..{hi}: A :: output_var;\n"
            f"var set of {lo}..{hi}: B :: output_var;\n"
            f"var set of {lo}..{hi}: C :: output_var;\n"
            f"constraint {name}(A, B, C);\nsolve satisfy;\n")
    fn = OPS[name]
    exp = set()
    for A in subsets(lo, hi):
        for B in subsets(lo, hi):
            exp.add(canon_block({"A": ("set", A), "B": ("set", B),
                                 "C": ("set", fn(A, B))}))
    return text, exp


def gen_all_disjoint(rng):
    lo, hi = 1, 2
    text = (f"var set of {lo}..{hi}: A :: output_var;\n"
            f"var set of {lo}..{hi}: B :: output_var;\n"
            f"var set of {lo}..{hi}: C :: output_var;\n"
            "constraint fzn_all_disjoint([A, B, C]);\nsolve satisfy;\n")
    exp = set()
    for A in subsets(lo, hi):
        for B in subsets(lo, hi):
            for C in subsets(lo, hi):
                if not (A & B) and not (A & C) and not (B & C):
                    exp.add(canon_block({"A": ("set", A), "B": ("set", B), "C": ("set", C)}))
    return text, exp


def gen_all_equal(rng):
    lo, hi = 1, 2
    text = (f"var set of {lo}..{hi}: A :: output_var;\n"
            f"var set of {lo}..{hi}: B :: output_var;\n"
            "constraint fzn_all_equal_set([A, B]);\nsolve satisfy;\n")
    exp = set()
    for A in subsets(lo, hi):
        for B in subsets(lo, hi):
            if A == B:
                exp.add(canon_block({"A": ("set", A), "B": ("set", B)}))
    return text, exp


def gen_all_different(rng):
    lo, hi = 1, 2
    text = (f"var set of {lo}..{hi}: A :: output_var;\n"
            f"var set of {lo}..{hi}: B :: output_var;\n"
            "constraint fzn_all_different_set([A, B]);\nsolve satisfy;\n")
    exp = set()
    for A in subsets(lo, hi):
        for B in subsets(lo, hi):
            if A != B:
                exp.add(canon_block({"A": ("set", A), "B": ("set", B)}))
    return text, exp


def gen_partition(rng):
    lo, hi = 1, rng.choice([2, 3])
    text = (f"var set of {lo}..{hi}: A :: output_var;\n"
            f"var set of {lo}..{hi}: B :: output_var;\n"
            f"constraint fzn_partition_set([A, B], {lo}..{hi});\nsolve satisfy;\n")
    exp = set()
    univ = set(range(lo, hi + 1))
    for A in subsets(lo, hi):
        for B in subsets(lo, hi):
            if (A | B) == univ and not (A & B):
                exp.add(canon_block({"A": ("set", A), "B": ("set", B)}))
    return text, exp


def gen_channel(rng):
    lo, hi = 1, 2
    text = (f"array [1..2] of var {lo}..{hi}: x :: output_array([1..2]);\n"
            f"array [1..2] of var set of {lo}..{hi}: S :: output_array([1..2]);\n"
            "constraint int_set_channel(x, S);\nsolve satisfy;\n")
    exp = set()
    sets = subsets(lo, hi)
    for S0 in sets:
        for S1 in sets:
            for x0 in range(lo, hi + 1):
                if x0 not in S0:
                    continue
                for x1 in range(lo, hi + 1):
                    if x1 not in S1:
                        continue
                    exp.add(canon_block({
                        "x": ("array", (("int", x0), ("int", x1))),
                        "S": ("array", (("set", S0), ("set", S1)))}))
    return text, exp


def gen_element_var(rng):
    lo, hi = 1, 2
    text = (f"var 1..2: i :: output_var;\n"
            f"array [1..2] of var set of {lo}..{hi}: S :: output_array([1..2]);\n"
            f"var set of {lo}..{hi}: y :: output_var;\n"
            "constraint array_var_set_element(i, S, y);\nsolve satisfy;\n")
    exp = set()
    sets = subsets(lo, hi)
    for S0 in sets:
        for S1 in sets:
            for i in (1, 2):
                y = S0 if i == 1 else S1
                exp.add(canon_block({
                    "i": ("int", i),
                    "S": ("array", (("set", S0), ("set", S1))),
                    "y": ("set", y)}))
    return text, exp


def gen_element_par(rng):
    lo, hi = 1, 3
    a, b = frozenset({1}), frozenset({2, 3})
    text = (f"array [1..2] of set of {lo}..{hi}: P = [{fzn_setlit(a)}, {fzn_setlit(b)}];\n"
            "var 1..2: i :: output_var;\n"
            f"var set of {lo}..{hi}: y :: output_var;\n"
            "constraint array_set_element(i, P, y);\nsolve satisfy;\n")
    exp = set()
    for i in (1, 2):
        exp.add(canon_block({"i": ("int", i), "y": ("set", a if i == 1 else b)}))
    return text, exp


def gen_mixed_universe(rng):
    """S over 1..2 and T over 2..3 must still relate value by value."""
    name = rng.choice(list(OPS))
    text = ("var set of 1..2: A :: output_var;\n"
            "var set of 2..3: B :: output_var;\n"
            "var set of 1..3: C :: output_var;\n"
            f"constraint {name}(A, B, C);\nsolve satisfy;\n")
    fn = OPS[name]
    exp = set()
    for A in subsets(1, 2):
        for B in subsets(2, 3):
            exp.add(canon_block({"A": ("set", A), "B": ("set", B), "C": ("set", fn(A, B))}))
    return text, exp


def gen_set_disjoint(rng):
    lo, hi = 1, 2
    text = (f"var set of {lo}..{hi}: A :: output_var;\n"
            f"var set of {lo}..{hi}: B :: output_var;\n"
            "constraint fzn_disjoint(A, B);\nsolve satisfy;\n")
    exp = set()
    for A in subsets(lo, hi):
        for B in subsets(lo, hi):
            if not (A & B):
                exp.add(canon_block({"A": ("set", A), "B": ("set", B)}))
    return text, exp


def gen_element2d(rng):
    """array_var_int_element2d_nonshifted: the indices carry the declared,
    non-1-based index sets, so a wrong base or a transposed layout shows up."""
    l1, n1 = rng.choice([(0, 2), (2, 2), (1, 3)])
    l2, n2 = rng.choice([(0, 2), (2, 2), (3, 2)])
    cells = [rng.randint(0, 2) for _ in range(n1 * n2)]
    u1, u2 = l1 + n1 - 1, l2 + n2 - 1
    text = (f"array [{l1}..{u1}, {l2}..{u2}] of int: T = "
            f"array2d({l1},{u1},{l2},{u2},[{', '.join(str(c) for c in cells)}]);\n"
            f"var {l1}..{u1}: i :: output_var;\n"
            f"var {l2}..{u2}: j :: output_var;\n"
            "var 0..2: v :: output_var;\n"
            "constraint array_var_int_element2d_nonshifted(i, j, T, v);\nsolve satisfy;\n")
    exp = set()
    for a in range(n1):
        for b in range(n2):
            exp.add(canon_block({"i": ("int", l1 + a), "j": ("int", l2 + b),
                                 "v": ("int", cells[a * n2 + b])}))
    return text, exp


def gen_in_reif_par(rng):
    """set_in_reif over a *parameter* set with x ranging outside the set's
    span on both sides: b must be false there, not infeasible."""
    lo, hi = 1, 2
    vals = sorted(rng.sample(range(lo, hi + 1), rng.randint(1, hi - lo + 1)))
    xlo, xhi = 0, 4
    text = (f"var {xlo}..{xhi}: x :: output_var;\n"
            "var bool: b :: output_var;\n"
            f"constraint set_in_reif(x, {{{', '.join(map(str, vals))}}}, b);\n"
            "solve satisfy;\n")
    exp = set()
    for xv in range(xlo, xhi + 1):
        exp.add(canon_block({"x": ("int", xv), "b": ("bool", xv in vals)}))
    return text, exp


def gen_in_reif_const(rng):
    """Constant x against a parameter set: the reification folds to a pin."""
    vals = sorted(rng.sample(range(1, 5), rng.randint(1, 3)))
    xv = rng.randint(-1, 6)
    text = ("var bool: b :: output_var;\n"
            f"constraint set_in_reif({xv}, {{{', '.join(map(str, vals))}}}, b);\n"
            "solve satisfy;\n")
    exp = {canon_block({"b": ("bool", xv in vals)})}
    return text, exp


def gen_unsat(rng):
    """Contradictory constants: the gate must see UNSAT, not a weak answer."""
    text = ("var set of 1..2: S :: output_var;\n"
            "constraint set_card(S, 1);\n"
            "constraint set_eq(S, 1..2);\nsolve satisfy;\n")
    return text, set()


GENS = [gen_card, gen_card_array, gen_partition_var, gen_in, gen_in_reif,
        gen_relation, gen_relation_reif, gen_op,
        gen_all_disjoint, gen_all_equal, gen_all_different, gen_partition,
        gen_channel, gen_element_var, gen_element_par, gen_mixed_universe,
        gen_set_disjoint, gen_element2d, gen_in_reif_par, gen_in_reif_const,
        gen_unsat]


def main():
    argv = [a for a in sys.argv[1:] if not a.startswith("-")]
    verbose = "-v" in sys.argv
    N = int(argv[0]) if argv else 6
    seed = int(argv[1]) if len(argv) > 1 else 20261130
    rng = random.Random(seed)
    ok = wrong = 0
    for gen in GENS:
        for t in range(N):
            try:
                text, exp = gen(rng)
            except Exception as exc:                     # generator bug, not a solver bug
                print(f"[{gen.__name__}#{t}] generator error: {exc} -> WRONG")
                wrong += 1
                continue
            proc = run_fzn(text, "-a")
            if proc is None:
                print(f"[{gen.__name__}#{t}] timeout -> WRONG")
                wrong += 1
                continue
            if proc.returncode != 0:
                print(f"[{gen.__name__}#{t}] exit {proc.returncode} -> WRONG")
                wrong += 1
                continue
            blocks, verdict = parse_blocks(proc.stdout)
            got = set(canon_block(b) for b in blocks)
            if len(got) != len(blocks):
                print(f"[{gen.__name__}#{t}] duplicate blocks printed -> WRONG")
                wrong += 1
                continue
            if verdict == "UNKNOWN":
                print(f"[{gen.__name__}#{t}] declined (UNKNOWN) -> WRONG")
                print(text)
                wrong += 1
                continue
            if got != exp:
                missing = list(exp - got)[:3]
                extra = list(got - exp)[:3]
                print(f"[{gen.__name__}#{t}] solution set mismatch: "
                      f"got {len(got)}, want {len(exp)}; missing={missing}; extra={extra}")
                if verbose:
                    print(text)
                wrong += 1
                continue
            # single-run verdict must agree with the brute-force emptiness
            proc1 = run_fzn(text)
            if proc1 is None or proc1.returncode != 0:
                print(f"[{gen.__name__}#{t}] single-run failure -> WRONG")
                wrong += 1
                continue
            v1 = ("UNSAT" if UNSAT in proc1.stdout else
                  ("UNKNOWN" if UNKNOWN in proc1.stdout else "SAT"))
            if v1 != verdict:
                print(f"[{gen.__name__}#{t}] verdict differs single={v1} all={verdict} -> WRONG")
                wrong += 1
                continue
            ok += 1
            if verbose:
                print(f"[{gen.__name__}#{t}] ok ({len(exp)} solutions)")
    print(f"fzn_set_verify: OK={ok} WRONG={wrong} (seed {seed}, N={N}, "
          f"{len(GENS)} generators)")
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
