#!/usr/bin/env python3
"""Partially-constant verifier for the predicate batch in src/fzn.c.

The cp-sat gate (tools/fzn_cpsat_verify.py) always passes *variables* to a
predicate, so it never reaches the branches that fold a constant argument --
the paths that decide a constraint on the spot and either drop the row or make
the model infeasible.  Those branches are where an encoder quietly answers SAT
to a model whose own semantics is false, and nothing in the suite looked there.

This gate takes the same generated instances and, for each sample, *pins a
random subset of the variables* into constant declarations.  It then requires

    fznsolve -a on the pinned model  ==  brute force over the free domains
                                        using the generator's own check()

both as a verdict and as a solution set.  The degenerate samples (everything
pinned, nothing pinned) are the constant-only and the all-variable cases, so one
gate covers the whole range between the two existing ones.

Found this way (all three answered SAT to a model whose semantics is false):

  * `float_dom(5.0, [0.0, 1.0])` -- the "infeasible" row it wrote shifted to a
    satisfiable one;
  * `ortools_network_flow*` with a balance on a node no arc touches -- its row
    was never emitted;
  * `ortools_network_flow*` with constant flows -- the balance row was dropped
    because the row had no variables left (`R.n == 0`), even though its constant
    net flow was non-zero.

Usage: fzn_const_verify.py [N] [seed] [samples-per-instance]
Env: FZNSOLVE overridable.
"""
import itertools
import os
import random
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fzn_cpsat_verify as gate  # noqa: E402

FZ = os.environ.get("FZNSOLVE", gate.FZ)

ARRAY_DECL = re.compile(
    r"^array\[1\.\.(\d+)\] of var (-?\d+)\.\.(-?\d+): (\w+)"
    r"( :: output_array\(\[1\.\.\d+\]\))?;$", re.M)
SCALAR_DECL = re.compile(
    r"^var (-?\d+)\.\.(-?\d+): (\w+) :: output_var;$", re.M)


def run(text, *options):
    fd, path = tempfile.mkstemp(suffix=".fzn")
    try:
        os.write(fd, text.encode())
        os.close(fd)
        p = subprocess.run([FZ, *options, path], capture_output=True, text=True,
                           timeout=60)
        return p.stdout
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        os.unlink(path)


def pin(text, name, value):
    """Rewrite the declaration of `name` as a constant holding `value`."""
    if isinstance(value, list):
        vals = ",".join(str(v) for v in value)
        hit = []

        def repl(m):
            if m.group(4) != name:
                return m.group(0)
            hit.append(1)
            return f"array[1..{len(value)}] of int: {name} = [{vals}];"
        new = ARRAY_DECL.sub(repl, text)
        return new if hit else None

    hit = []

    def repl_s(m):
        if m.group(3) != name:
            return m.group(0)
        hit.append(1)
        return f"int: {name} = {value};"
    new = SCALAR_DECL.sub(repl_s, text)
    return new if hit else None


# Hand-written constant-only models with the verdict MiniZinc's semantics gives
# them.  The generators above cannot reach these shapes on their own: a balance
# on a node no arc touches, a zero balance with a non-zero constant flow, or a
# float constant outside every interval each need a particular draw, which is
# why the three encoders below were answered SAT for years without a red gate.
CONST_CASES = [
    ("float_dom_out", "constraint float_dom(5.0, [0.0, 1.0]);",
     "UNSAT", "a constant outside every interval"),
    ("float_dom_in", "constraint float_dom(0.5, [0.0, 1.0]);",
     "SAT", "a constant inside the interval"),
    ("float_dom_gap", "constraint float_dom(0.5, [0.0, 0.25, 0.75, 1.0]);",
     "UNSAT", "a constant in the gap of a union"),
    ("nf_untouched_node",
     "array[1..4] of int: arc = [3,4,4,3];\n"
     "array[1..4] of int: bal = [-1,1,2,-2];\n"
     "array[1..2] of int: f = [2,0];\n"
     "constraint ortools_network_flow(arc, bal, 1, f);",
     "UNSAT", "node 3 has balance 2 and no arc touches it"),
    ("nf_real_nodes",
     "array[1..4] of int: arc = [3,4,4,3];\n"
     "array[1..4] of int: bal = [0,0,2,-2];\n"
     "array[1..2] of int: f = [2,0];\n"
     "constraint ortools_network_flow(arc, bal, 1, f);",
     "SAT", "the same flows once every balance sits on a real node"),
    ("nf_const_unbalanced",
     "array[1..2] of int: arc = [1,2];\n"
     "array[1..2] of int: bal = [0,0];\n"
     "array[1..1] of int: f = [1];\n"
     "constraint ortools_network_flow(arc, bal, 1, f);",
     "UNSAT", "a constant flow of 1 leaves node 1 with net 1 != 0"),
    ("nf_const_balanced",
     "array[1..2] of int: arc = [1,2];\n"
     "array[1..2] of int: bal = [0,0];\n"
     "array[1..1] of int: f = [0];\n"
     "constraint ortools_network_flow(arc, bal, 1, f);",
     "SAT", "the zero flow balances a zero balance"),
    ("nf_cost_const_unbalanced",
     "array[1..2] of int: arc = [1,2];\n"
     "array[1..2] of int: bal = [1,-1];\n"
     "array[1..1] of int: f = [0];\n"
     "array[1..1] of int: w = [3];\n"
     "constraint ortools_network_flow_cost(arc, bal, 1, f, w, 0);",
     "UNSAT", "node 1 needs balance 1 but the only arc carries 0"),
    ("lin_const_violated", "constraint int_lin_eq([1, 2], [1, 1], 5);",
     "UNSAT", "1 + 2*1 = 3, not 5"),
    ("alldiff_dup", "constraint all_different_int([1, 2, 1]);",
     "UNSAT", "a repeated constant"),
    ("table_absent",
     "array[1..2] of int: t = [1,2,2,3];\n"
     "constraint table_int([1, 1], t);",
     "UNSAT", "(1,1) is not a row of the table"),
    ("elem_oob",
     "array[1..2] of int: a = [5, 6];\n"
     "constraint array_int_element(0, a, 5);",
     "UNSAT", "index 0 is outside 1..2"),
    ("set_in_out", "constraint set_in(4, {1, 2});",
     "UNSAT", "4 is not in the set"),
    ("circuit_two_cycles",
     "array[1..4] of int: x = [2,1,4,3];\n"
     "constraint ortools_circuit(x, 1);",
     "UNSAT", "two 2-cycles instead of one tour"),
    ("circuit_one_cycle",
     "array[1..4] of int: x = [2,3,4,1];\n"
     "constraint ortools_circuit(x, 1);",
     "SAT", "one 4-cycle"),
    ("regular_rejected",
     "array[1..2] of int: x = [1,1];\n"
     "array[1..4] of int: d = [1,2,2,2];\n"
     "constraint ortools_regular(x, 2, 2, d, 1, {2});",
     "UNSAT", "1 -1-> 1 -1-> 1, and 1 is not accepting"),
    ("regular_accepted",
     "array[1..2] of int: x = [1,2];\n"
     "array[1..4] of int: d = [1,2,2,2];\n"
     "constraint ortools_regular(x, 2, 2, d, 1, {1, 2});",
     "SAT", "1 -1-> 1 -2-> 2, and 2 is accepting"),
    ("cumulative_over",
     "array[1..2] of int: s = [0, 0];\n"
     "array[1..2] of int: d = [2, 2];\n"
     "array[1..2] of int: r = [3, 3];\n"
     "constraint fzn_cumulative(s, d, r, 5);",
     "UNSAT", "two tasks of resource 3 overlap a capacity of 5"),
    ("diffn_overlap",
     "array[1..2] of int: x = [0, 0];\n"
     "array[1..2] of int: y = [0, 0];\n"
     "array[1..2] of int: dx = [2, 2];\n"
     "array[1..2] of int: dy = [2, 2];\n"
     "constraint fzn_diffn(x, y, dx, dy);",
     "UNSAT", "two identical rectangles"),
    ("float_lt_true", "constraint float_lt(0.25, 0.5);",
     "SAT", "0.25 < 0.5"),
    ("float_lt_false", "constraint float_lt(0.5, 0.5);",
     "UNSAT", "0.5 < 0.5 is false"),
    ("float_gt_false", "constraint float_gt(0.25, 0.5);",
     "UNSAT", "0.25 > 0.5 is false"),
    ("float_ne_ulp", "constraint float_ne(0.5, 0.5000000000000001);",
     "SAT", "one ulp apart is still different"),
    ("float_lt_reif_true", "constraint float_lt_reif(0.25, 0.5, true);",
     "SAT", "the reified truth value is true"),
    ("float_lt_reif_false", "constraint float_lt_reif(0.25, 0.5, false);",
     "UNSAT", "0.25 < 0.5 does not reify to false"),
    ("floor_const", "var 0..2: i :: output_var;\nconstraint floor(0.75, i);",
     "SAT", "floor(0.75) = 0 is inside 0..2"),
    ("floor_out_of_range", "var 0..2: i :: output_var;\nconstraint floor(-0.25, i);",
     "UNSAT", "floor(-0.25) = -1 is outside 0..2"),
    ("ceil_const", "var 0..2: i :: output_var;\nconstraint ceil(0.25, i);",
     "SAT", "ceil(0.25) = 1 is inside 0..2"),
    ("elem2d_par_const_ok",
     "array [1..2,1..2] of int: m = array2d(1,2,1,2,[1,2,3,4]);\n"
     "constraint array_int_element2d_nonshifted(2, 1, m, 3);",
     "SAT", "m[2,1] is 3, and both indices are fixed"),
    ("elem2d_par_const_bad",
     "array [1..2,1..2] of int: m = array2d(1,2,1,2,[1,2,3,4]);\n"
     "constraint array_int_element2d_nonshifted(2, 1, m, 4);",
     "UNSAT", "m[2,1] is 3, so a constant 4 is infeasible"),
    ("elem2d_par_index_only",
     "array [2..3,5..6] of int: m = array2d(2,3,5,6,[7,8,9,10]);\n"
     "var 7..10: y :: output_var;\n"
     "constraint array_int_element2d_nonshifted(3, 6, m, y);",
     "SAT", "shifted index sets: m[3,6] is 10"),
    ("bool_and_array_true", "constraint bool_and([true, true, true], true);",
     "SAT", "the canonical fold over a constant array"),
    ("bool_and_array_false", "constraint bool_and([true, false], true);",
     "UNSAT", "a false element decides the conjunction"),
    ("bool_or_array_false", "constraint bool_or([false, false], false);",
     "SAT", "no element is true"),
    ("bool_or_array_bad", "constraint bool_or([true, false], false);",
     "UNSAT", "one true element decides the disjunction"),
    ("bool_xor_array_even", "constraint bool_xor([true, true], true);",
     "UNSAT", "an even number of trues is not odd parity"),
    ("bool_xor_array_odd", "constraint bool_xor([true, false], true);",
     "SAT", "one true element is odd parity"),
    ("bool_xor_array_even_three", "constraint bool_xor([true, false, true], true);",
     "UNSAT", "two trues in three elements is even parity"),
    ("bool_xor_array_empty", "constraint bool_xor([], false);",
     "SAT", "the parity of nothing is false"),
    ("bool_and_array_empty", "constraint bool_and([], true);",
     "SAT", "the empty conjunction is true"),
    ("count_eq_reif_true", "constraint count_eq_reif([1, 1, 2], 1, 2, true);",
     "SAT", "two of the three constants are 1"),
    ("count_eq_reif_false", "constraint count_eq_reif([1, 1, 2], 1, 3, true);",
     "UNSAT", "the count is 2, so the relation is false and b cannot be true"),
    ("count_eq_reif_false_ok", "constraint count_eq_reif([1, 1, 2], 1, 3, false);",
     "SAT", "the count is 2, so the relation is false and b = false is right"),
    ("count_gt_reif_false", "constraint count_gt_reif([1, 2, 2], 2, 2, true);",
     "UNSAT", "two 2s is not > 2, so b cannot be true"),
    ("count_ne_reif_true", "constraint count_ne_reif([1, 1, 3], 1, 1, true);",
     "SAT", "the count 2 is different from 1"),
    ("among_reif_true", "constraint among_reif([1, 3, 4], {1, 3}, 2, true);",
     "SAT", "two of the three are in the set"),
    ("among_reif_false", "constraint among_reif([1, 3, 4], {1, 3}, 2, false);",
     "UNSAT", "the count is 2, so b must be true"),
    ("set_card_reif_true",
     "var set of 1..3: S :: output_var;\nconstraint set_eq(S, 1..2);\n"
     "constraint set_card_reif(S, 2, true);", "SAT", "|{1,2}| = 2"),
    ("set_card_reif_false",
     "var set of 1..3: S :: output_var;\nconstraint set_eq(S, 1..2);\n"
     "constraint set_card_reif(S, 2, false);", "UNSAT", "|{1,2}| is 2, not other"),
    ("bool_clause_true", "constraint bool_clause([true], []);",
     "SAT", "a true positive literal"),
    ("bool_clause_false", "constraint bool_clause([false], [true]);",
     "UNSAT", "false or not-true"),
]


def run_const_cases():
    """The hand-written constant table above: verdict must match the semantics."""
    ok = wrong = undecided = 0
    for name, body, expected, why in CONST_CASES:
        text = body + "\nsolve satisfy;\n"
        st = gate.status_of(run(text))
        if st == "UNKNOWN":
            print(f"[{name}] declined: {why}")
            undecided += 1
        elif (st == "SAT") != (expected == "SAT"):
            print(f"[{name}] WRONG: fznsolve says {st}, semantics says {expected} "
                  f"({why})")
            wrong += 1
        else:
            ok += 1
    print(f"fzn_const_verify table: OK={ok} WRONG={wrong} UNKNOWN={undecided} "
          f"({len(CONST_CASES)} constant-only models)")
    return ok, wrong, undecided


def check_pinned(inst, label, pinned_vals):
    """Run `inst` with `pinned_vals` folded into declarations.

    Returns ("ok"|"wrong"|"unknown", message).  The oracle is brute force over
    the domains of the variables that are still free, using the generator's own
    check(), so both the verdict and the printed solution set are compared.
    """
    text = inst.text
    pinned = {}
    for nm in sorted(pinned_vals):
        new = pin(text, nm, pinned_vals[nm])
        if new is None:
            return "skip", ""
        text, pinned[nm] = new, pinned_vals[nm]
    free = [nm for nm in inst.names if nm not in pinned]
    expected = set()
    for combo in itertools.product(*[inst.domains[nm] for nm in free]):
        asg = dict(pinned)
        asg.update(dict(zip(free, combo)))
        if inst.check(asg):
            expected.add(inst.key(asg))
    out = run(text, "-a")
    st = gate.status_of(out)
    if st == "UNKNOWN":
        return "unknown", f"[{label}] pinned model stayed UNKNOWN " \
                          f"({len(expected)} solutions expected)"
    got = set()
    for blk in gate.parse_blocks(out):
        asg = dict(pinned)
        asg.update(blk)
        got.add(inst.key(asg))
    exp_sat = len(expected) > 0
    if (st == "SAT") != exp_sat:
        return "wrong", (f"[{label}] WRONG verdict: fznsolve says {st}, brute force "
                         f"says {'SAT' if exp_sat else 'UNSAT'} "
                         f"(pinned {sorted(pinned)})")
    if st == "SAT" and free and got != expected:
        return "wrong", (f"[{label}] WRONG set: got {len(got)} expected "
                         f"{len(expected)} (pinned {sorted(pinned)})")
    return "ok", ""


def systematic_pins(inst, limit):
    """The first `limit` fully-pinned assignments, in a fixed order.

    Small instances have few assignments, so enumerating a prefix of them
    covers the constant case deterministically instead of by sampling; the
    prefix is taken from the domain product so it is reproducible across runs.
    """
    total = 1
    for nm in inst.names:
        total *= len(inst.domains[nm])
        if total > 100000:
            return []
    combos = list(itertools.product(*[inst.domains[nm] for nm in inst.names]))
    # Spread the picks over the whole product rather than taking a prefix: the
    # prefix is all-zero-ish, and a zero flow hides exactly the shape this gate
    # exists for (a row that becomes constant, e.g. balance 0 with a non-zero
    # net flow).  Both ends are always included.
    if limit >= total:
        picks = range(total)
    else:
        picks = sorted({int(round(i * (total - 1) / (limit - 1))) for i in range(limit)})
    return [dict(zip(inst.names, combos[i])) for i in picks]


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 20261125
    samples = int(sys.argv[3]) if len(sys.argv) > 3 else 4
    systematic = int(sys.argv[4]) if len(sys.argv) > 4 else 12
    rng = random.Random(seed)
    ok = wrong = unknown = skipped = 0
    for fam, gen in gate.GENERATORS.items():
        for k in range(n):
            inst = gen(rng)
            cases = []
            for s in range(samples):
                # pin each name with probability 1/2; s==0 pins everything,
                # s==1 pins nothing, so both endpoints are always exercised.
                if s == 0:
                    fixed = set(inst.names)
                elif s == 1:
                    fixed = set()
                else:
                    fixed = {nm for nm in inst.names if rng.random() < 0.5}
                cases.append((f"{k}/{s}",
                              {nm: rng.choice(inst.domains[nm]) for nm in sorted(fixed)}))
            # deterministic constant coverage on top of the samples
            for j, asg in enumerate(systematic_pins(inst, systematic)):
                cases.append((f"{k}/c{j}", asg))
            for label, pinned_vals in cases:
                status, msg = check_pinned(inst, f"{fam}.{label}", pinned_vals)
                if status == "ok":
                    ok += 1
                elif status == "unknown":
                    print(msg)
                    unknown += 1
                elif status == "wrong":
                    print(msg)
                    wrong += 1
                else:
                    skipped += 1
    t_ok, t_wrong, t_unknown = run_const_cases()
    ok += t_ok
    wrong += t_wrong
    unknown += t_unknown
    print(f"fzn_const_verify: OK={ok} WRONG={wrong} UNKNOWN={unknown} "
          f"SKIPPED={skipped} (seed {seed}, N={n}, samples={samples}, "
          f"systematic={systematic})")
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
