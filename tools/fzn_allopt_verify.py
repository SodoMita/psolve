#!/usr/bin/env python3
"""`-a` under an objective: enumerate exactly the OPTIMAL solutions.

MiniZinc's `-a` means "all solutions"; for an optimization model that is every
optimal solution (MINIZINC_ANALYSIS §11.10).  The bridge answers it in two
phases -- prove z*, then re-solve with the objective pinned as a row and
enumerate -- so the enumeration has to survive every encoding that introduces
auxiliary columns: element selectors, reification indicators, table supports,
set-domain membership columns, bool2int links and scheduling literals.  A
duplicate or a missing optimum in any of those is invisible to a
satisfaction-only gate.

Each case below is a small model with its own brute-force model written in
Python; the tool compares the printed projections against the brute-forced
optimal ones and requires the `==========` marker.  `tools/fzn_output_check.py`
covers the same property on randomly generated models; this one pins the
encodings by hand.

Usage: FZNSOLVE=./fznsolve python3 tools/fzn_allopt_verify.py
"""
import itertools
import os
import pathlib
import re
import subprocess
import sys

SOLVER = os.environ.get("FZNSOLVE", "./fznsolve")

CASES = []


def case(name, fzn, doms, cons, obj, proj, marker="=========="):
    CASES.append((name, fzn, doms, cons, obj, proj, marker))


def parse_value(value):
    """Scalar int/bool/set, or a 1-D array of them."""
    value = value.strip()
    if value.startswith("{"):                      # a set value, e.g. {1, 2}
        inner = value[1:-1].strip()
        return frozenset(int(x) for x in inner.split(",")) if inner else frozenset()
    if value in ("true", "false"):
        return value == "true"
    mm = re.match(r"^array1d\(([-\d]+)\.\.([-\d]+), \[(.*)\]\)$", value)
    if mm:
        inner = mm.group(3).strip()
        if not inner:
            return ()
        parts, depth, cur = [], 0, ""
        for ch in inner:                           # split on top-level commas only
            if ch in "[{(":
                depth += 1
            elif ch in "]})":
                depth -= 1
            if ch == "," and depth == 0:
                parts.append(cur)
                cur = ""
            else:
                cur += ch
        if cur.strip():
            parts.append(cur)
        return tuple(parse_value(x) for x in parts)
    return int(value)


def parse(stdout):
    """Printed blocks plus the terminal marker."""
    blocks, cur = [], {}
    for ln in stdout.splitlines():
        s = ln.strip()
        if s == "----------":
            blocks.append(cur)
            cur = {}
            continue
        if s in ("==========", "=====UNSATISFIABLE=====", "=====UNKNOWN====="):
            return blocks, s
        m = re.match(r"^(\w+) = (.*);$", s)
        if not m:
            continue
        name, value = m.group(1), m.group(2)
        cur[name] = parse_value(value)
    return blocks, None


def run(text):
    path = pathlib.Path("/tmp/fzn_allopt_probe.fzn")
    path.write_text(text)
    result = subprocess.run([str(SOLVER), "-a", str(path)], capture_output=True,
                            text=True, timeout=300)
    if result.returncode != 0:
        return None, "rc=%d %s" % (result.returncode, result.stderr.strip()[:300])
    blocks, marker = parse(result.stdout)
    return blocks, marker, result.stdout


# ---------------------------------------------------------------- cases
create = case

create(
    "element_dup",
    """array [1..3] of int: c = [5,5,1];
var 1..3: i :: output_var;
var 0..9: v :: output_var;
constraint array_int_element(i, c, v);
solve maximize v;
""",
    {"i": [1, 2, 3], "v": [0, 1, 5, 9]},
    ["v == [5,5,1][i-1]"],
    lambda s: s["v"],
    lambda s: (s["i"], s["v"]),
)

create(
    "reif_le",
    """var 0..5: x :: output_var;
var bool: g :: output_var;
constraint int_le_reif(x, 2, g);
solve maximize g;
""",
    {"x": list(range(6)), "g": [False, True]},
    ["g == (x <= 2)"],
    lambda s: 1 if s["g"] else 0,
    lambda s: (s["x"], s["g"]),
)

create(
    "bool2int",
    """var bool: p :: output_var;
var 0..1: k :: output_var;
var 0..3: z :: output_var;
constraint bool2int(p, k);
constraint int_le(z, k);
solve maximize z;
""",
    {"p": [False, True], "k": [0, 1], "z": [0, 1, 2, 3]},
    ["k == (1 if p else 0)", "z <= k"],
    lambda s: s["z"],
    lambda s: (s["p"], s["k"], s["z"]),
)

create(
    "table",
    """array [1..2] of var 0..2: q :: output_array([1..2]);
constraint table_int(q, [0,0, 0,1, 1,0]);
solve maximize q[1] + q[2];
""",
    {"q1": [0, 1, 2], "q2": [0, 1, 2]},
    ["(q1,q2) in [(0,0),(0,1),(1,0)]"],
    lambda s: s["q1"] + s["q2"],
    lambda s: (s["q1"], s["q2"]),
)

create(
    "set_card",
    """var set of 1..3: S;
var 0..3: n :: output_var;
constraint set_card(S, n);
solve maximize n;
""",
    {"n": [0, 1, 2, 3]},
    [],
    lambda s: s["n"],
    lambda s: (s["n"],),
)

create(
    "alldiff_ties",
    """array [1..3] of var 1..3: q :: output_array([1..3]);
constraint all_different_int(q);
solve maximize q[1] + q[2];
""",
    {"q1": [1, 2, 3], "q2": [1, 2, 3], "q3": [1, 2, 3]},
    ["len({q1,q2,q3}) == 3"],
    lambda s: s["q1"] + s["q2"],
    lambda s: (s["q1"], s["q2"], s["q3"]),
)

create(
    "var_element",
    """array [1..3] of var 0..1: a :: output_array([1..3]);
var 1..3: i :: output_var;
var 0..1: v :: output_var;
constraint array_var_int_element(i, a, v);
solve maximize v + a[1];
""",
    {"a1": [0, 1], "a2": [0, 1], "a3": [0, 1], "i": [1, 2, 3], "v": [0, 1]},
    ["v == [a1,a2,a3][i-1]"],
    lambda s: s["v"] + s["a1"],
    lambda s: (s["a1"], s["a2"], s["a3"], s["i"], s["v"]),
)

create(
    "cumulative_ties",
    """var 0..3: s1 :: output_var;
var 0..3: s2 :: output_var;
constraint cumulative([s1, s2], [2, 2], [1, 1], 1);
solve maximize s1 + s2;
""",
    {"s1": [0, 1, 2, 3], "s2": [0, 1, 2, 3]},
    ["s1 + 2 <= s2 or s2 + 2 <= s1"],
    lambda s: s["s1"] + s["s2"],
    lambda s: (s["s1"], s["s2"]),
)

create(
    "disjunctive_ties",
    """var 0..4: s1 :: output_var;
var 0..4: s2 :: output_var;
constraint disjunctive_strict([s1, s2], [2, 2]);
solve maximize s1 + s2;
""",
    {"s1": [0, 1, 2, 3, 4], "s2": [0, 1, 2, 3, 4]},
    ["s1 + 2 <= s2 or s2 + 2 <= s1"],
    lambda s: s["s1"] + s["s2"],
    lambda s: (s["s1"], s["s2"]),
)

create(
    "lin_ties",
    """var 0..4: x :: output_var;
var 0..4: y :: output_var;
constraint int_lin_le([2, 1], [x, y], 6);
solve maximize 2*x + y;
""",
    {"x": [0, 1, 2, 3, 4], "y": [0, 1, 2, 3, 4]},
    ["2*x + y <= 6"],
    lambda s: 2 * s["x"] + s["y"],
    lambda s: (s["x"], s["y"]),
)

SUBSETS2 = [frozenset(), frozenset({1}), frozenset({2}), frozenset({1, 2})]

# The array reading of set_card under an objective: the sum is what is maximised,
# so taking element 0 alone returns 2 instead of 4 (docs 11.20).
create(
    "set_card_array",
    """var set of 1..2: A :: output_var;
var set of 1..2: B :: output_var;
var 0..4: k :: output_var;
constraint set_card([A, B], k);
solve maximize k;
""",
    {"A": SUBSETS2, "B": SUBSETS2, "k": list(range(5))},
    ["k == len(A) + len(B)"],
    lambda s: s["k"],
    lambda s: (s["A"], s["B"], s["k"]),
)

# A reified count under an objective: the optimum is a whole family, so this
# checks the all-optimal enumeration, not just z*.
create(
    "set_card_reif_ties",
    """var set of 1..2: A :: output_var;
var set of 1..2: B :: output_var;
var bool: b :: output_var;
constraint set_card_reif([A, B], 2, b);
solve maximize b;
""",
    {"A": SUBSETS2, "B": SUBSETS2, "b": [False, True]},
    ["b == (len(A) + len(B) == 2)"],
    lambda s: 1 if s["b"] else 0,
    lambda s: (s["A"], s["B"], s["b"]),
)

# count over an array that repeats a variable (docs 11.25/11.26), maximised.
create(
    "count_dup",
    """var 1..2: x :: output_var;
var 1..2: y :: output_var;
var 0..3: n :: output_var;
constraint count_eq([x, x, y], 1, n);
solve maximize n;
""",
    {"x": [1, 2], "y": [1, 2], "n": list(range(4))},
    ["n == 2 * (x == 1) + (y == 1)"],
    lambda s: s["n"],
    lambda s: (s["x"], s["y"], s["n"]),
)

# the canonical parity fold (docs 11.23) under an objective: two optima.
# The canonical parity fold in a *mixed* model (an integer companion variable
# keeps it out of the SAT lane, docs/MINIZINC_ANALYSIS.md 11.28/11.29) with six
# optima: the optimum is every assignment with one false operand, so a two-phase
# enumeration that duplicates or drops an optimum fails on the count alone.
create(
    "bool_xor_opt6",
    """array [1..6] of var bool: q :: output_array([1..6]);
var 1..2: k :: output_var;
constraint bool_xor(q, true);
constraint k = 1;
solve maximize q[1] + q[2] + q[3] + q[4] + q[5] + q[6] + k;
""",
    {"q1": [False, True], "q2": [False, True], "q3": [False, True],
     "q4": [False, True], "q5": [False, True], "q6": [False, True],
     "k": [1, 2]},
    ["(q1 + q2 + q3 + q4 + q5 + q6) % 2 == 1", "k == 1"],
    lambda s: s["q1"] + s["q2"] + s["q3"] + s["q4"] + s["q5"] + s["q6"] + s["k"],
    lambda s: (s["q1"], s["q2"], s["q3"], s["q4"], s["q5"], s["q6"], s["k"]),
)

create(
    "bool_xor_ties",
    """var bool: x :: output_var;
var bool: y :: output_var;
var bool: b :: output_var;
constraint bool_xor([x, y], b);
solve maximize b;
""",
    {"x": [False, True], "y": [False, True], "b": [False, True]},
    ["b == (x != y)"],
    lambda s: 1 if s["b"] else 0,
    lambda s: (s["x"], s["y"], s["b"]),
)

# a 2-D parameter matrix as an element array (docs 11.24), with the objective on
# the read cell.
create(
    "param_matrix_element",
    """array [1..2,1..2] of int: m = array2d(1,2,1,2,[1,2,3,4]);
var 1..2: i :: output_var;
var 1..2: j :: output_var;
var 1..4: y :: output_var;
constraint array_int_element2d_nonshifted(i, j, m, y);
solve maximize y;
""",
    {"i": [1, 2], "j": [1, 2], "y": [1, 2, 3, 4]},
    ["y == [[1, 2], [3, 4]][i - 1][j - 1]"],
    lambda s: s["y"],
    lambda s: (s["i"], s["j"], s["y"]),
)

create(
    "unsat",
    """var 0..3: x :: output_var;
constraint int_gt(x, 5);
solve maximize x;
""",
    {"x": [0, 1, 2, 3]},
    ["x > 5"],
    lambda s: s["x"],
    lambda s: (s["x"],),
    marker="=====UNSATISFIABLE=====",
)


def brute(doms, cons, obj, proj):
    names = list(doms)
    best, sols = None, set()
    for combo in itertools.product(*[doms[n] for n in names]):
        s = dict(zip(names, combo))
        if not all(eval(c, {}, dict(s)) for c in cons):
            continue
        value = obj(s)
        if best is None or value > best:
            best, sols = value, {proj(s)}
        elif value == best:
            sols.add(proj(s))
    return best, sols


def main() -> int:
    solver = pathlib.Path(SOLVER)
    if not solver.exists():
        print("missing solver binary: %s" % solver)
        return 2
    failures = 0
    for name, fzn, doms, cons, obj, proj, marker in CASES:
        result = run(fzn)
        if result[0] is None:
            print("%-16s RUN-FAIL %s" % (name, result[1]))
            failures += 1
            continue
        blocks, seen_marker, stdout = result
        _, want = brute(doms, cons, obj, proj)
        got = set()
        for block in blocks:
            env = dict(block)
            for key, value in list(env.items()):
                if isinstance(value, tuple):        # array1d output
                    for pos, item in enumerate(value):
                        env["q%d" % (pos + 1)] = item
                        env["a%d" % (pos + 1)] = item
            try:
                got.add(proj(env))
            except KeyError as exc:
                got.add(("PARSE", str(exc)))
                break
        ok = got == want and seen_marker == marker
        if not ok:
            failures += 1
            print("%-16s WRONG printed=%d want=%d missing=%s extra=%s marker=%s"
                  % (name, len(blocks), len(want), want - got, got - want,
                     seen_marker))
            print(stdout)
    print("fzn_allopt_verify: OK=%d WRONG=%d (cases=%d)"
          % (len(CASES) - failures, failures, len(CASES)))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
