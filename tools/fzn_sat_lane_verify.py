#!/usr/bin/env python3
"""The Boolean SAT lane must carry the canonical array folds `bool_and/or/xor(xs, b)`.

FlatZinc's canonical spelling of a folded array constraint on a reified result is
the two-argument form `bool_xor(xs, b)` (FlatZinc 1.6, `bool_xor(array, var bool)`;
`array_bool_xor(xs)` is the asserted one).  The SAT lane recognised the encodable
`array_bool_*` names, so the canonical spelling has to be accepted there too.

Pre-fix (b58ebfd) it was not: the lane's *binary* handler matched the bare name
`bool_xor` before the array case was reached and set `fail=1`, which aborts the
whole CNF build, so every pure-Boolean canonical fold lost the SAT lane entirely.
Small models still answered through `fz_cp_try`, which made the regression
invisible to satisfaction-only gates -- but at 14 operands the CP search needs
more than its 200000-node budget and the bridge answers `=====UNKNOWN=====`
after ~45 s instead of enumerating the 2^13 parity solutions in 0.1 s.

Each case below brute-forces the model in Python and compares the printed block
set against it, so the gate also catches a wrong *encoding* of the fold (chain
variables, the k=0/k=1 degenerate folds) and not only a decline.  A case whose
solution set is large (the k=14 parity has 8192 blocks) pins the lane choice: no
CP lane gets through it inside a sane budget.

Usage: FZNSOLVE=./fznsolve python3 tools/fzn_sat_lane_verify.py
"""
import itertools
import os
import pathlib
import re
import subprocess
import sys

SOLVER = os.environ.get("FZNSOLVE", "./fznsolve")

CASES = []


def case(name, fzn, doms, pred, marker="==========", nvars=None,
         solve=("-s", "-a")):
    """`doms` is ordered: the printed block is compared as a tuple in that order.

    `nvars`, when given, is the number of variables the model itself declares:
    the SAT lane encodes exactly those, while the CP lane adds one auxiliary
    column per fold element, so `%%mzn-stat: intVariables` pins the lane that
    answered (and a decline to CP fails the case even where CP gets it right).
    """
    CASES.append((name, fzn, doms, pred, marker, nvars, solve))


def parse_value(value):
    """Scalar int/bool, or a 1-D array of them turned into a tuple."""
    value = value.strip()
    if value in ("true", "false"):
        return value == "true"
    mm = re.match(r"^array1d\(([-\d]+)\.\.([-\d]+), \[(.*)\]\)$", value)
    if mm:
        inner = mm.group(3).strip()
        if not inner:
            return ()
        return tuple(parse_value(x) for x in inner.split(","))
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
        cur[m.group(1)] = parse_value(m.group(2))
    return blocks, None


def run(text, solve=("-s", "-a")):
    path = pathlib.Path("/tmp/fzn_sat_lane_probe.fzn")
    path.write_text(text)
    try:
        result = subprocess.run([str(SOLVER), *solve, str(path)],
                                capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return None, "timeout after 600 s (the CP lane is doing the work?)", ""
    if result.returncode != 0:
        return None, "rc=%d %s" % (result.returncode, result.stderr.strip()[:300]), ""
    blocks, marker = parse(result.stdout)
    stats = {}
    for ln in result.stdout.splitlines():
        m = re.match(r"^%%mzn-stat: (\w+)=(\S+)$", ln.strip())
        if m:
            stats[m.group(1)] = m.group(2)
    return blocks, marker, stats


def expected(doms, pred):
    names = list(doms)
    out = set()
    for combo in itertools.product(*(doms[n] for n in names)):
        env = dict(zip(names, combo))
        if pred(env):
            out.add(combo)
    return out, names


def model(declared, cons):
    """Declarations plus constraints plus `solve satisfy`."""
    return declared + "".join(cons) + "solve satisfy;\n"


# ---------------------------------------------------------------- cases
# k-operand parity folds, canonical two-argument spelling, result pinned by `b`.
# k=10..12 are the sizes the CP fallback could still finish; k=13/14 are not.
for k in (10, 11, 12, 13, 14):
    names = ["xs%d" % (i + 1) for i in range(k)] + ["b"]
    doms = dict((n, [False, True]) for n in names)
    case(
        "parity_xor_%d" % k,
        model(
            "array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
            "var bool: b :: output_var;\n" % (k, k),
            ["constraint bool_xor(xs, b);\n", "constraint b = true;\n"],
        ),
        doms,
        lambda env, k=k: sum(env["xs%d" % (i + 1)] for i in range(k)) % 2 == 1
        and env["b"],
        nvars=k + 1,
    )

# The free-result form: every parity-consistent (xs, b) pair, so both polarities.
case(
    "xor_free_4",
    model(
        "array [1..4] of var bool: xs :: output_array([1..4]);\n"
        "var bool: b :: output_var;\n",
        ["constraint bool_xor(xs, b);\n"],
    ),
    dict((n, [False, True]) for n in ["xs1", "xs2", "xs3", "xs4", "b"]),
    lambda env: (sum(env["xs%d" % (i + 1)] for i in range(4)) % 2 == 1) == env["b"],
    nvars=5,
)

# Conjunction and disjunction folds: `b` pinned true and pinned false, which is
# where a fold that forgets its polarity (or its k=1 degenerate case) goes wrong.
for op, is_and, pinned in (("bool_and", True, True), ("bool_and", True, False),
                            ("bool_or", False, False), ("bool_or", False, True)):
    if is_and:                                  # b <-> conjunction of the operands
        pred = lambda env, pinned=pinned: env["b"] == pinned and env["b"] == all(
            env["xs%d" % (i + 1)] for i in range(3))
    else:                                       # b <-> disjunction of the operands
        pred = lambda env, pinned=pinned: env["b"] == pinned and env["b"] == any(
            env["xs%d" % (i + 1)] for i in range(3))
    case(
        "%s_3_pin_%s" % ("and" if is_and else "or", "true" if pinned else "false"),
        model(
            "array [1..3] of var bool: xs :: output_array([1..3]);\n"
            "var bool: b :: output_var;\n",
            ["constraint %s(xs, b);\n" % op,
             "constraint b = %s;\n" % ("true" if pinned else "false")],
        ),
        dict((n, [False, True]) for n in ["xs1", "xs2", "xs3", "b"]),
        pred,
    )

# Degenerate folds: the empty and the single-operand array.  Both collapse to a
# link between `b` and a constant / the one operand, and an encoding that chains
# through a fresh variable must still get the polarity right.
case(
    "xor_empty",
    "array [1..0] of var bool: xs :: output_array([1..0]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_xor(xs, b);\n",
    {"b": [False, True]},
    lambda env: not env["b"],                   # parity of nothing is false
)

case(
    "xor_empty_pin_true",
    "array [1..0] of var bool: xs :: output_array([1..0]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_xor(xs, b);\n"
    "constraint b = true;\n",
    {"b": [False, True]},
    lambda env: False,
    marker="=====UNSATISFIABLE=====",
)

# The same degeneracy for the conjunction/disjunction folds, where the empty
# array means `true` / `false` respectively -- the opposite of the parity fold.
case(
    "and_empty",
    "array [1..0] of var bool: xs :: output_array([1..0]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_and(xs, b);\n",
    {"b": [False, True]},
    lambda env: env["b"],
)

case(
    "or_empty",
    "array [1..0] of var bool: xs :: output_array([1..0]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_or(xs, b);\n",
    {"b": [False, True]},
    lambda env: not env["b"],
)

case(
    "and_single",
    "array [1..1] of var bool: xs :: output_array([1..1]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_and(xs, b);\n",
    {"xs1": [False, True], "b": [False, True]},
    lambda env: env["b"] == env["xs1"],
)

case(
    "or_single_pin_true",
    "array [1..1] of var bool: xs :: output_array([1..1]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_or(xs, b);\n"
    "constraint b = true;\n",
    {"xs1": [False, True], "b": [False, True]},
    lambda env: env["b"] and env["xs1"],
)

# Repeated operands and constant *elements* inside the parity array: the chain
# feeds the same literal twice (or a constant) into `satc_conn2`, where a wrong
# polarity or a swapped operand shows up as a wrong solution set.
case(
    "xor_repeat_pair",
    "array [1..2] of var bool: xs :: output_array([1..2]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_xor([xs[1], xs[1]], b);\n",
    dict((n, [False, True]) for n in ["xs1", "xs2", "b"]),
    lambda env: env["b"] == (env["xs1"] != env["xs1"]),
    nvars=3,
)

case(
    "xor_repeat_then_var",
    "array [1..2] of var bool: xs :: output_array([1..2]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_xor([xs[1], xs[1], xs[2]], b);\n",
    dict((n, [False, True]) for n in ["xs1", "xs2", "b"]),
    lambda env: env["b"] == ((env["xs1"] != env["xs1"]) != env["xs2"]),
    nvars=3,
)

case(
    "xor_constant_elements",
    "array [1..2] of var bool: xs :: output_array([1..2]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_xor([true, false, true, xs[1], xs[2]], b);\n",
    dict((n, [False, True]) for n in ["xs1", "xs2", "b"]),
    lambda env: env["b"] == (env["xs1"] != env["xs2"]),  # true,false,true cancel
    nvars=3,
)

case(
    "and_repeat_then_var",
    "array [1..2] of var bool: xs :: output_array([1..2]);\n"
    "var bool: b :: output_var;\n"
    "constraint bool_and([xs[1], xs[1], xs[2]], b);\n",
    dict((n, [False, True]) for n in ["xs1", "xs2", "b"]),
    lambda env: env["b"] == (env["xs1"] and env["xs1"] and env["xs2"]),
)

# A *constant* result takes the other side of the same clause helper (`satc_rel2`
# with a constant operand, not the reified indicator path), so it is pinned here
# for both the array and the binary form.
case(
    "xor_const_true",
    "array [1..3] of var bool: xs :: output_array([1..3]);\n"
    "constraint bool_xor(xs, true);\n",
    dict((n, [False, True]) for n in ["xs1", "xs2", "xs3"]),
    lambda env: sum(env["xs%d" % (i + 1)] for i in range(3)) % 2 == 1,
    nvars=3,
)

case(
    "and_const_false",
    "array [1..3] of var bool: xs :: output_array([1..3]);\n"
    "constraint bool_and(xs, false);\n",
    dict((n, [False, True]) for n in ["xs1", "xs2", "xs3"]),
    lambda env: not all(env["xs%d" % (i + 1)] for i in range(3)),
)

case(
    "or_const_true",
    "array [1..3] of var bool: xs :: output_array([1..3]);\n"
    "constraint bool_or(xs, true);\n",
    dict((n, [False, True]) for n in ["xs1", "xs2", "xs3"]),
    lambda env: any(env["xs%d" % (i + 1)] for i in range(3)),
)

case(
    "xor_binary_const",
    "var bool: x :: output_var;\nvar bool: y :: output_var;\n"
    "constraint bool_xor(x, y, true);\n",
    {"x": [False, True], "y": [False, True]},
    lambda env: env["x"] != env["y"],
    nvars=2,
)

# A non-Boolean variable in the model sends it down the CP lane; the same
# canonical fold must stay correct there (this is the lane that used to answer
# the small parities, so it must not regress when the SAT lane takes over).
case(
    "parity_xor_6_with_int",
    model(
        "array [1..6] of var bool: xs :: output_array([1..6]);\n"
        "var bool: b :: output_var;\n"
        "var 0..2: v :: output_var;\n",
        ["constraint bool_xor(xs, b);\n", "constraint b = true;\n",
         "constraint v != 1;\n"],
    ),
    dict([(n, [False, True]) for n in ["xs1", "xs2", "xs3", "xs4", "xs5", "xs6", "b"]]
         + [("v", [0, 1, 2])]),
    lambda env: sum(env["xs%d" % (i + 1)] for i in range(6)) % 2 == 1
    and env["b"] and env["v"] != 1,
)


PINS = []


def pin(name, fzn, blocks, marker, nvars, solve=("-s",)):
    """A model too large to brute-force: pin the block count, the marker and the
    lane (`intVariables`), not the individual assignments."""
    PINS.append((name, fzn, blocks, marker, nvars, solve))


def _pinned_parity(k, trues, bval):
    """`bool_xor(xs, b)` over k operands with `trues` of them pinned true."""
    lines = ["array [1..%d] of var bool: xs :: output_array([1..%d]);" % (k, k),
             "var bool: b :: output_var;",
             "constraint bool_xor(xs, b);"]
    lines += ["constraint xs[%d] = true;" % (i + 1) for i in range(trues)]
    if trues < k:
        lines.append("constraint xs[%d] = false;" % (trues + 1))
    lines += ["constraint b = %s;" % bval, "solve satisfy;", ""]
    return "\n".join(lines)


# Beyond SATC_MAXLIT (256) the lane used to hand the parity to the CP fold, where
# a node costs ~50 ms: `-a` then needed minutes to reach the node cap and the run
# looked hung.  The chain is streamed from the parsed array now, so its length is
# bounded by the CNF (one variable per operand) instead of the clause buffer.
# (single-solve output ends with the block separator; the `==========` marker
# belongs to `-a`, so the marker is not asserted here)
pin("parity_xor_300_sat", _pinned_parity(300, 299, "true"), 1, None, 301)
pin("parity_xor_300_unsat", _pinned_parity(300, 300, "true"), 0,
    "=====UNSATISFIABLE=====", 301)
pin("parity_xor_1000_sat", _pinned_parity(1000, 999, "true"), 1, None, 1001)


def main():
    failures = 0
    for name, fzn, want_blocks, marker, nvars, solve in PINS:
        blocks, got_marker, stats = run(fzn, solve)
        if blocks is None:
            print("%-20s FAIL %s" % (name, got_marker))
            failures += 1
            continue
        problems = []
        if len(blocks) != want_blocks:
            problems.append("blocks=%d want=%d" % (len(blocks), want_blocks))
        if marker is not None and got_marker != marker:
            problems.append("marker=%s want=%s" % (got_marker, marker))
        if stats.get("intVariables") != str(nvars):
            problems.append("intVariables=%s want=%d (the SAT lane declined to CP)"
                            % (stats.get("intVariables"), nvars))
        if problems:
            failures += 1
            print("%-20s WRONG %s" % (name, "; ".join(problems)))
    for name, fzn, doms, pred, marker, nvars, solve in CASES:
        blocks, got_marker, stats = run(fzn, solve)
        if isinstance(got_marker, str) and blocks is None:
            print("%-20s FAIL %s" % (name, got_marker))
            failures += 1
            continue
        if nvars is not None and stats.get("intVariables") != str(nvars):
            failures += 1
            print("%-20s LANE intVariables=%s want=%d (the SAT lane declined to CP)"
                  % (name, stats.get("intVariables"), nvars))
            continue
        want, names = expected(doms, pred)
        got = set()
        broken = False
        for block in blocks:
            env = {}
            for key, value in block.items():
                if isinstance(value, tuple):
                    for pos, item in enumerate(value):
                        env["%s%d" % (key, pos + 1)] = item
                else:
                    env[key] = value
            try:
                got.add(tuple(env[n] for n in names))
            except KeyError as exc:
                print("%-20s PARSE missing variable %s in block %r"
                      % (name, exc, block))
                broken = True
                break
            except TypeError:
                print("%-20s PARSE non-scalar value in block %r" % (name, block))
                broken = True
                break
        if broken:
            failures += 1
            continue
        if got != want or got_marker != marker:
            failures += 1
            print("%-20s WRONG printed=%d want=%d missing=%d extra=%d marker=%s"
                  % (name, len(blocks), len(want), len(want - got), len(got - want),
                     got_marker))
    total = len(CASES) + len(PINS)
    print("fzn_sat_lane_verify: OK=%d WRONG=%d (cases=%d, %d brute-forced + %d pins)"
          % (total - failures, failures, total, len(CASES), len(PINS)))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
