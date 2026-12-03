#!/usr/bin/env python3
"""Differential gate for repeated variables in array arguments.

Every other generator builds its arrays out of *distinct* variables, so a handler
that treats an array as a set -- subtracting one per entry of a linear form
instead of the entry's coefficient, or counting a position once -- passes them
all.  `array_bool_and([x, x], r)` with x = 1 left r free for exactly that reason
(docs/MINIZINC_ANALYSIS.md 11.25): the sum carries 2x, and the row subtracted one.

Each family below therefore repeats at least one variable inside the array it
hands to a predicate whose encoding is a sum or a comparison chain, enumerates
the free variables in Python, and compares the *whole* solution set printed by
`-a` -- not just a witness or a verdict.

Usage: fzn_dup_verify.py [SEED] [-v]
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
# plumbing
# ---------------------------------------------------------------------------
def run_fzn(text, timeout=120):
    fd, path = tempfile.mkstemp(suffix=".fzn")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        try:
            return subprocess.run([FZ, "-a", path], capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def canon_scalar(val):
    val = val.strip()
    if val.startswith("{"):
        inner = val[1:-1].strip()
        return ("set", frozenset(int(x) for x in inner.split(","))) if inner \
            else ("set", frozenset())
    if val in ("true", "false"):
        return ("bool", val == "true")
    try:
        return ("int", int(val))
    except ValueError:
        return ("raw", val)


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


def parse_blocks(out):
    verdict = "UNSAT" if UNSAT in out else ("UNKNOWN" if UNKNOWN in out else "SAT")
    blocks, cur = [], {}
    for line in out.splitlines():
        line = line.strip()
        if line == BLOCK:
            if cur:
                blocks.append(cur)
            cur = {}
            continue
        m = re.match(r"^([A-Za-z_]\w*) = (.*);$", line)
        if not m:
            continue
        name, val = m.group(1), m.group(2)
        ma = re.match(r"^array1d\(-?\d+\.\.-?\d+, \[(.*)\]\)$", val)
        if ma:
            inner = ma.group(1).strip()
            cur[name] = ("array", tuple(canon_scalar(p) for p in split_top(inner))
                         if inner else ())
            continue
        cur[name] = canon_scalar(val)
    if cur:
        blocks.append(cur)
    return blocks, verdict


def canon_block(block):
    return frozenset(block.items())


# ---------------------------------------------------------------------------
# families: each returns (fzn_text, expected_blocks)
# ---------------------------------------------------------------------------
def gen_count(rng):
    """count_* over an array that repeats a variable: positions count twice."""
    lo, hi = 1, rng.choice([2, 3])
    v = rng.randint(lo, hi)
    rel = rng.choice(["eq", "leq", "geq", "lt", "gt", "ne"])
    n = rng.randint(0, 3)
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var {lo}..{hi}: y :: output_var;\n"
            f"constraint count_{rel}([x, x, y], {v}, {n});\nsolve satisfy;\n")
    cmp = {"eq": lambda c: c == n, "leq": lambda c: c <= n, "geq": lambda c: c >= n,
           "lt": lambda c: c < n, "gt": lambda c: c > n, "ne": lambda c: c != n}[rel]
    exp = set()
    for xv in range(lo, hi + 1):
        for yv in range(lo, hi + 1):
            arr = [xv, xv, yv]
            if cmp(2 * (xv == v) + (yv == v)):
                exp.add(canon_block({"x": ("int", xv), "y": ("int", yv)}))
    return text, exp


def gen_among(rng):
    """fzn_among(n, [x, x, y], S): two positions of the same variable."""
    lo, hi = 1, rng.choice([2, 3])
    S = sorted(rng.sample(range(lo, hi + 1), rng.randint(1, hi - lo + 1)))
    slist = "{" + ", ".join(map(str, S)) + "}"
    n = rng.randint(0, 3)
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var {lo}..{hi}: y :: output_var;\n"
            f"constraint fzn_among({n}, [x, x, y], {slist});\nsolve satisfy;\n")
    exp = set()
    for xv in range(lo, hi + 1):
        for yv in range(lo, hi + 1):
            if 2 * (xv in S) + (yv in S) == n:
                exp.add(canon_block({"x": ("int", xv), "y": ("int", yv)}))
    return text, exp


def gen_minmax(rng):
    """array_int_minimum/maximum over a repeated variable."""
    lo, hi = 1, rng.choice([2, 3])
    which = rng.choice(["minimum", "maximum"])
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var {lo}..{hi}: y :: output_var;\n"
            f"var {lo}..{hi}: m :: output_var;\n"
            f"constraint array_int_{which}(m, [x, x, y]);\nsolve satisfy;\n")
    pick = min if which == "minimum" else max
    exp = set()
    for xv in range(lo, hi + 1):
        for yv in range(lo, hi + 1):
            exp.add(canon_block({"x": ("int", xv), "y": ("int", yv),
                                 "m": ("int", pick([xv, xv, yv]))}))
    return text, exp


def gen_sort(rng):
    """fzn_sort over a repeated variable: the output array keeps the multiplicity."""
    lo, hi = 1, rng.choice([2, 3])
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var {lo}..{hi}: y :: output_var;\n"
            "array [1..3] of var %d..%d: s :: output_array([1..3]);\n"
            "constraint fzn_sort([x, x, y], s);\nsolve satisfy;\n" % (lo, hi))
    exp = set()
    for xv in range(lo, hi + 1):
        for yv in range(lo, hi + 1):
            s = tuple(("int", v) for v in sorted([xv, xv, yv]))
            exp.add(canon_block({"x": ("int", xv), "y": ("int", yv), "s": ("array", s)}))
    return text, exp


def gen_nvalue(rng):
    """nvalue over a repeated variable."""
    lo, hi = 1, rng.choice([2, 3])
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var {lo}..{hi}: y :: output_var;\n"
            f"var 1..3: n :: output_var;\n"
            "constraint nvalue(n, [x, x, y]);\nsolve satisfy;\n")
    exp = set()
    for xv in range(lo, hi + 1):
        for yv in range(lo, hi + 1):
            exp.add(canon_block({"x": ("int", xv), "y": ("int", yv),
                                 "n": ("int", len({xv, yv}))}))
    return text, exp


def gen_chains(rng):
    """all_equal / increasing / strictly_increasing over a repeated variable."""
    lo, hi = 1, rng.choice([2, 3])
    which = rng.choice(["all_equal", "increasing", "strictly_increasing"])
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var {lo}..{hi}: y :: output_var;\n"
            f"constraint {which}([x, x, y]);\nsolve satisfy;\n")
    exp = set()
    for xv in range(lo, hi + 1):
        for yv in range(lo, hi + 1):
            arr = [xv, xv, yv]
            ok = {"all_equal": len(set(arr)) == 1,
                  "increasing": all(a <= b for a, b in zip(arr, arr[1:])),
                  "strictly_increasing": all(a < b for a, b in zip(arr, arr[1:]))}[which]
            if ok:
                exp.add(canon_block({"x": ("int", xv), "y": ("int", yv)}))
    return text, exp


def gen_gcc(rng):
    """global_cardinality with a repeated variable: it is counted twice."""
    lo, hi = 1, 2
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var {lo}..{hi}: y :: output_var;\n"
            "array [1..2] of var 0..3: c :: output_array([1..2]);\n"
            f"constraint global_cardinality([x, x, y], [{lo}, {hi}], c);\n"
            "solve satisfy;\n")
    exp = set()
    for xv in range(lo, hi + 1):
        for yv in range(lo, hi + 1):
            counts = tuple(("int", 2 * (xv == v) + (yv == v)) for v in (lo, hi))
            exp.add(canon_block({"x": ("int", xv), "y": ("int", yv), "c": ("array", counts)}))
    return text, exp


def gen_precede(rng):
    """fzn_value_precede_int over a repeated variable."""
    lo, hi = 1, 3
    s, t = rng.sample(range(lo, hi + 1), 2)
    text = (f"var {lo}..{hi}: x :: output_var;\n"
            f"var {lo}..{hi}: y :: output_var;\n"
            f"constraint fzn_value_precede_int({s}, {t}, [x, x, y]);\nsolve satisfy;\n")

    def ok(arr):
        if t not in arr:
            return True
        j = arr.index(t)
        return s in arr[:j]

    exp = set()
    for xv in range(lo, hi + 1):
        for yv in range(lo, hi + 1):
            if ok([xv, xv, yv]):
                exp.add(canon_block({"x": ("int", xv), "y": ("int", yv)}))
    return text, exp


def gen_set_card_dup(rng):
    """set_card over an array that names the same set twice: k = 2|s|."""
    hi = rng.choice([2, 3])
    text = (f"var set of 1..{hi}: S :: output_var;\n"
            "var 0..6: k :: output_var;\n"
            "constraint set_card([S, S], k);\nsolve satisfy;\n")
    exp = set()
    for r in range(hi + 1):
        for c in itertools.combinations(range(1, hi + 1), r):
            exp.add(canon_block({"S": ("set", frozenset(c)), "k": ("int", 2 * r)}))
    return text, exp


def gen_all_disjoint_dup(rng):
    """fzn_all_disjoint([S, S]): a set disjoint from itself is empty."""
    hi = rng.choice([2, 3])
    text = (f"var set of 1..{hi}: S :: output_var;\n"
            "constraint fzn_all_disjoint([S, S]);\nsolve satisfy;\n")
    return text, {canon_block({"S": ("set", frozenset())})}


def gen_int_lin_dup(rng):
    """int_lin_le with the same variable twice: the coefficients add."""
    coef = [rng.randint(1, 3), rng.randint(1, 3)]
    rhs = rng.randint(0, 4)
    text = ("var 0..2: x :: output_var;\n"
            f"constraint int_lin_le([{coef[0]}, {coef[1]}], [x, x], {rhs});\n"
            "solve satisfy;\n")
    exp = set()
    for xv in range(0, 3):
        if (coef[0] + coef[1]) * xv <= rhs:
            exp.add(canon_block({"x": ("int", xv)}))
    return text, exp


GENS = [gen_count, gen_among, gen_minmax, gen_sort, gen_nvalue, gen_chains,
        gen_gcc, gen_precede, gen_set_card_dup, gen_all_disjoint_dup,
        gen_int_lin_dup]


def main():
    argv = [a for a in sys.argv[1:] if not a.startswith("-")]
    verbose = "-v" in sys.argv
    seed = int(argv[0]) if argv else 20261201
    rng = random.Random(seed)
    ok = wrong = 0
    for gen in GENS:
        for t in range(4):
            try:
                text, exp = gen(rng)
            except Exception as exc:                  # generator bug, not a solver bug
                print(f"[{gen.__name__}#{t}] generator error: {exc} -> WRONG")
                wrong += 1
                continue
            proc = run_fzn(text)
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
            if verdict == "UNKNOWN":
                print(f"[{gen.__name__}#{t}] declined (UNKNOWN) -> WRONG")
                print(text)
                wrong += 1
                continue
            if got != exp or len(blocks) != len(exp):
                print(f"[{gen.__name__}#{t}] solution set mismatch: got {len(got)}, "
                      f"want {len(exp)}; missing={list(exp - got)[:3]}; "
                      f"extra={list(got - exp)[:3]}")
                if verbose:
                    print(text)
                wrong += 1
                continue
            if ("=====UNSATISFIABLE=====" in proc.stdout) != (not exp):
                print(f"[{gen.__name__}#{t}] verdict disagrees with the solution set")
                wrong += 1
                continue
            ok += 1
            if verbose:
                print(f"[{gen.__name__}#{t}] ok ({len(exp)} solutions)")
    print(f"fzn_dup_verify: OK={ok} WRONG={wrong} (seed {seed}, "
          f"{len(GENS)} generators)")
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
