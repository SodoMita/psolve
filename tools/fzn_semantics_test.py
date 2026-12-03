#!/usr/bin/env python3
"""Focused FlatZinc regression tests with no MiniZinc/Gecode dependency.

Covers exact integer strict/reified relations, the continuous linear float
subset, declaration/index handling, and honest UNKNOWN statuses for forms that
cannot be represented by a closed LP.
"""

from __future__ import annotations

import itertools
import os
import pathlib
import random
import re
import subprocess
import time
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
# FZNSOLVE env override: used to prove these regressions discriminate against
# a known-buggy binary (e.g. FZNSOLVE=/tmp/fzn_remote python3 tools/fzn_semantics_test.py)
SOLVER = pathlib.Path(os.environ.get("FZNSOLVE", str(ROOT / "fznsolve")))


def run_model(source: str, *options: str) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
        f.write(source)
        path = pathlib.Path(f.name)
    try:
        result = subprocess.run(
            [str(SOLVER), *options, str(path)], text=True, capture_output=True, timeout=10
        )
    finally:
        path.unlink(missing_ok=True)
    if result.returncode != 0:
        raise AssertionError(
            f"fznsolve exited {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result.stdout


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def test_integer_strict() -> None:
    out = run_model(
        """
        var 0..3: x :: output_var;
        constraint int_lt(x, 3);
        constraint int_gt(x, 0);
        solve maximize x;
        """
    )
    require("x = 2;" in out, f"strict scalar relation was relaxed:\n{out}")

    out = run_model(
        """
        var 0..3: x :: output_var;
        constraint int_lin_lt([1], [x], 3);
        solve maximize x;
        """
    )
    require("x = 2;" in out, f"strict linear relation was relaxed:\n{out}")

    out = run_model(
        """
        var 0..10: x :: output_var;
        constraint int_times(2, 3, x);
        solve satisfy;
        """
    )
    require("x = 6;" in out, f"constant multiplication was not enforced:\n{out}")


def test_array_extrema() -> None:
    out = run_model(
        """
        var 0..5: a;
        var 0..5: b;
        var 0..10: mx :: output_var;
        var 0..10: mn :: output_var;
        array [1..2] of var int: x = [a,b];
        constraint int_eq(a,2);
        constraint int_eq(b,3);
        constraint array_int_maximum(mx,x);
        constraint array_int_minimum(mn,x);
        solve satisfy;
        """
    )
    require("mx = 3;" in out and "mn = 2;" in out,
            f"array extrema selector encoding failed:\n{out}")

    out = run_model(
        """
        var 0..5: a;
        var 0..5: b;
        var 0..10: mx :: output_var;
        array [1..2] of var int: x = [a,b];
        constraint int_ge(a,2);
        constraint int_ge(b,3);
        constraint array_int_maximum(mx,x);
        solve minimize mx;
        """
    )
    require("mx = 3;" in out and "objective=3" in out,
            f"objective-tightened array maximum failed:\n{out}")


def test_integer_reification_truth_table() -> None:
    predicates = {
        "int_eq_reif": lambda a, b: a == b,
        "int_ne_reif": lambda a, b: a != b,
        "int_le_reif": lambda a, b: a <= b,
        "int_lt_reif": lambda a, b: a < b,
        "int_ge_reif": lambda a, b: a >= b,
        "int_gt_reif": lambda a, b: a > b,
    }
    for predicate, relation in predicates.items():
        for a in range(3):
            for b in range(3):
                for wanted in (False, True):
                    out = run_model(
                        f"""
                        var 0..2: x;
                        var 0..2: y;
                        var bool: r;
                        constraint {predicate}(x, y, r);
                        constraint int_eq(x, {a});
                        constraint int_eq(y, {b});
                        constraint bool_eq(r, {'true' if wanted else 'false'});
                        solve satisfy;
                        """
                    )
                    solved = "----------" in out
                    expected = relation(a, b) == wanted
                    require(
                        solved == expected,
                        f"{predicate}({a}, {b}, {wanted}) expected {expected}, got:\n{out}",
                    )

    # Exercise the linear-form constant path in the big-M encoding as well.
    out = run_model(
        """
        var 0..2: x;
        var 0..2: y;
        var bool: r;
        constraint int_gt_reif(x + 1, y, r);
        constraint int_eq(x, 0);
        constraint int_eq(y, 0);
        constraint bool_eq(r, true);
        solve satisfy;
        """
    )
    require("----------" in out, f"reification lost linear constants:\n{out}")

    out = run_model(
        """
        var bool: a :: output_var;
        var bool: b :: output_var;
        var bool: r :: output_var;
        constraint bool_eq_reif(a, b, r);
        constraint bool_eq(a, true);
        constraint bool_eq(b, false);
        solve satisfy;
        """
    )
    require("r = false;" in out, f"bool equality reification failed:\n{out}")

    out = run_model(
        """
        var 0..5: x;
        var 0..5: y;
        constraint int_ne(x, 3);
        constraint int_ne(y, 3);
        solve maximize x + y;
        """
    )
    require("----------" in out, f"int_ne scalar failed:\n{out}")

    out = run_model(
        """
        var 0..5: x;
        var bool: r :: output_var;
        constraint int_lin_le_reif([1], [x], 2, r);
        constraint int_eq(x, 4);
        solve satisfy;
        """
    )
    require("r = false;" in out, f"int_lin_le_reif failed:\n{out}")


def test_float_linear_subset() -> None:
    out = run_model(
        """
        array [1..2] of var -5.0..5.0: x :: output_array([1..2]);
        constraint float_lin_eq([1.5, -1.0], x, 0.0);
        constraint float_lin_ge([1.0, 0.0], x, 1.0);
        solve minimize x[2] + 2.5;
        """
    )
    require("x = array1d(1..2, [1, 1.5]);" in out, f"wrong float solution/output:\n{out}")
    require("%%mzn-stat: objective=4" in out, f"objective constant was lost:\n{out}")

    out = run_model(
        """
        var -5.0..5.0: x :: output_var;
        var -5.0..5.0: y :: output_var;
        var -5.0..5.0: z :: output_var;
        constraint float_div(x, 2.0, y);
        constraint float_neg(y, z);
        constraint float_eq(x, 3.0);
        solve satisfy;
        """
    )
    require("x = 3;" in out and "y = 1.5;" in out and "z = -1.5;" in out,
            f"float arithmetic linearization failed:\n{out}")

    out = run_model(
        """
        var float: x :: 0.25..1.75 :: output_var;
        constraint float_eq(x, 1+0.5);
        solve satisfy;
        """
    )
    require("x = 1.5;" in out, f"decimal annotation domain was parsed incorrectly:\n{out}")


def test_table_and_constant_aliases() -> None:
    out = run_model(
        """
        predicate gecode_table_int(array [int] of var int: x, array [int] of int: t);
        array [1..6] of int: tuples = [1,2,2,3,3,1];
        var 2..3: x1 :: output_var;
        var 1..3: x2 :: output_var;
        array [1..2] of var int: x :: output_array([1..2]) = [x1,x2];
        constraint gecode_table_int(x, tuples);
        solve maximize x2;
        """
    )
    require("x = array1d(1..2, [2, 3]);" in out and "objective=3" in out,
            f"table encoding did not select an exact optimum tuple:\n{out}")

    # MiniZinc constant propagation can turn a var-array view into literals.
    # [1,3] combines values that occur in the table but is not a table row.
    out = run_model(
        """
        predicate gecode_table_int(array [int] of var int: x, array [int] of int: t);
        array [1..6] of int: tuples = [1,2,2,3,3,1];
        array [1..2] of var int: x :: output_array([1..2]) = [1,3];
        constraint gecode_table_int(x, tuples);
        solve satisfy;
        """
    )
    require("=====UNSATISFIABLE=====" in out,
            f"table was weakened to independent column membership:\n{out}")

    out = run_model(
        """
        predicate gecode_table_int(array [int] of var int: x, array [int] of int: t);
        array [1..6] of int: tuples = [1,2,2,3,3,1];
        array [1..2] of var int: x :: output_array([1..2]) = [1,2];
        constraint gecode_table_int(x, tuples);
        solve satisfy;
        """
    )
    require("x = array1d(1..2, [1, 2]);" in out and "----------" in out,
            f"constant var-array alias/output failed:\n{out}")

    out = run_model(
        """
        array [1..4] of int: tuples = [1,2,2,1];
        array [1..2] of var int: x :: output_array([1..2]) = [2,1];
        constraint fzn_table_int(x, tuples);
        solve satisfy;
        """
    )
    require("----------" in out, f"standard fzn_table_int variant failed:\n{out}")


def test_circuit() -> None:
    out = run_model(
        """
        predicate gecode_circuit(int: offset, array [int] of var int: x);
        array [1..4] of var int: s :: output_array([1..4]) = [2,3,4,1];
        constraint gecode_circuit(1, s);
        solve satisfy;
        """
    )
    require("s = array1d(1..4, [2, 3, 4, 1]);" in out and "----------" in out,
            f"valid Hamiltonian circuit was rejected:\n{out}")

    # Two 2-cycles satisfy assignment/all-different but are not one circuit.
    out = run_model(
        """
        predicate gecode_circuit(int: offset, array [int] of var int: x);
        array [1..4] of var int: s :: output_array([1..4]) = [2,1,4,3];
        constraint gecode_circuit(1, s);
        solve satisfy;
        """
    )
    require("=====UNSATISFIABLE=====" in out,
            f"circuit encoding allowed disconnected subtours:\n{out}")

    out = run_model(
        """
        predicate gecode_circuit(int: offset, array [int] of var int: x);
        array [1..4] of var int: s :: output_array([1..4]) = [1,2,3,0];
        constraint gecode_circuit(0, s);
        solve satisfy;
        """
    )
    require("s = array1d(1..4, [1, 2, 3, 0]);" in out and "----------" in out,
            f"offset-zero circuit was not handled:\n{out}")

    out = run_model(
        """
        array [1..3] of var int: s :: output_array([1..3]) = [2,3,1];
        constraint fzn_circuit(s);
        solve satisfy;
        """
    )
    require("----------" in out, f"standard fzn_circuit variant failed:\n{out}")


def test_set_membership_constants() -> None:
    """set_in / set_in_reif with constant (or affine) LHS must fold exactly.

    Regression: the reified encodings built the difference form with
    `d.constant = -v` instead of `-= v`, silently dropping the LHS constant,
    so e.g. set_in_reif(7, {3,7,9}, r) bound r = false.  The non-reified
    constant path was UNHANDLED (UNKNOWN) although decidable at compile time.
    """
    sets = [
        ("{3, 7, 9}", {3, 7, 9}),
        ("2..6", set(range(2, 7))),
        ("{0, 5}", {0, 5}),
        ("{}", set()),
        ("1..0", set()),      # empty range
    ]
    cs = [-1, 0, 1, 2, 3, 4, 5, 6, 7, 9]
    for stext, members in sets:
        for c in cs:
            member = c in members
            out = run_model(f"constraint set_in({c}, {stext});\nsolve satisfy;")
            solved = "----------" in out
            unsat = "UNSATISFIABLE" in out
            require(solved == member and unsat == (not member),
                    f"set_in({c}, {stext}) member={member}:\\n{out}")
            # reified truth table, exact both ways via bool_eq
            for wanted in (False, True):
                out = run_model(
                    f"""
                    var bool: r;
                    constraint set_in_reif({c}, {stext}, r);
                    constraint bool_eq(r, {'true' if wanted else 'false'});
                    solve satisfy;
                    """
                )
                solved = "----------" in out
                require(solved == (member == wanted),
                        f"set_in_reif({c}, {stext}, r={wanted}) "
                        f"member={member}:\\n{out}")
    # affine LHS must accumulate the constant, not overwrite it
    out = run_model(
        """
        var 0..10: x;
        var bool: r;
        constraint int_eq(x, 4);
        constraint set_in_reif(x + 3, {7}, r);
        constraint bool_eq(r, true);
        solve satisfy;
        """
    )
    require("----------" in out, f"affine set_in_reif(x+3 in {{7}}) should hold:\\n{out}")


def test_constant_arguments() -> None:
    """Par (constant) and affine arguments in scalar/bool global handlers.

    Regressions: bool_clause skipped par literals ([true] was UNSAT); its
    reified encoding inverted negated-literal signs and divided by zero on
    all-par clauses; array_bool_and/or left r unconstrained; subcircuit
    dropped par values AND had an anchor-less MTZ that made every real
    circuit infeasible; int_min/int_max/int_abs rejected constants and
    silently dropped affine constant terms.
    """
    # bool_clause over par literals: OR(pos) or OR(not neg)
    for pos in ([], ["true"], ["false"]):
        for neg in ([], ["true"], ["false"]):
            sat = any(v == "true" for v in pos) or any(v == "false" for v in neg)
            body = f"constraint bool_clause([{', '.join(pos)}], [{', '.join(neg)}]);\nsolve satisfy;\n"
            out = run_model(body)
            require(("----------" in out) == sat,
                    f"bool_clause({pos}, {neg}) sat={sat}:\\n{out}")
    # bool_clause_reif truth table incl. a negated variable literal
    for a in (False, True):
        for b in (False, True):
            clause = a or (not b)
            for want in (False, True):
                out = run_model(
                    f"""
                    var bool: x;
                    var bool: y;
                    var bool: r;
                    constraint bool_clause_reif([x], [y], r);
                    constraint bool_eq(x, {'true' if a else 'false'});
                    constraint bool_eq(y, {'true' if b else 'false'});
                    constraint bool_eq(r, {'true' if want else 'false'});
                    solve satisfy;
                    """
                )
                require(("----------" in out) == (clause == want),
                        f"bool_clause_reif([{a}],[neg {b}], r={want}):\\n{out}")
    # all-par reified clauses pin r exactly (previously NaN / UNKNOWN)
    for pos, neg, truth in ((["true"], [], True), (["false"], ["true"], False),
                            ([], [], False), (["false"], ["false"], True)):
        out = run_model(
            f"""
            var bool: r :: output_var;
            constraint bool_clause_reif([{', '.join(pos)}], [{', '.join(neg)}], r);
            solve satisfy;
            """
        )
        require(f"r = {'true' if truth else 'false'};" in out,
                f"bool_clause_reif([{pos}],[{neg}]) -> {truth}:\\n{out}")
    # array_bool_and/or with par literals
    for pred, arr, truth in (
        ("array_bool_and", ["true", "true"], True),
        ("array_bool_and", ["true", "false"], False),
        ("array_bool_and", [], True),
        ("array_bool_or", ["false", "false"], False),
        ("array_bool_or", ["false", "true"], True),
        ("array_bool_or", [], False),
    ):
        out = run_model(
            f"""
            var bool: r :: output_var;
            constraint {pred}([{', '.join(arr)}], r);
            solve satisfy;
            """
        )
        require(f"r = {'true' if truth else 'false'};" in out,
                f"{pred}({arr}, r) -> {truth}:\\n{out}")
    # int_min/max/abs with constant and affine arguments
    out = run_model("var int: m :: output_var;\nconstraint int_min(4, 7, m);\nsolve satisfy;\n")
    require("m = 4;" in out, f"int_min const:\\n{out}")
    out = run_model("var int: m :: output_var;\nconstraint int_max(4, 7, m);\nsolve satisfy;\n")
    require("m = 7;" in out, f"int_max const:\\n{out}")
    out = run_model("var 0..10: y :: output_var;\nconstraint int_abs(-3, y);\nsolve satisfy;\n")
    require("y = 3;" in out, f"int_abs const:\\n{out}")
    out = run_model("var int: x :: output_var;\nconstraint int_negate(4, x);\nsolve satisfy;\n")
    require("x = -4;" in out, f"int_negate const:\\n{out}")
    out = run_model(
        """
        var 0..4: x;
        var 0..9: m :: output_var;
        constraint int_eq(x, 1);
        constraint int_min(x + 1, 5, m);
        solve satisfy;
        """
    )
    require("m = 2;" in out, f"int_min affine (min(2,5)):\\n{out}")
    out = run_model("constraint int_min(3, 7, 5);\nsolve satisfy;\n")
    require("UNSATISFIABLE" in out, f"int_min wrong const result must be UNSAT:\\n{out}")
    # among with par elements / empty value set
    out = run_model("constraint fzn_among(2, [1, 2, 1], {1});\nsolve satisfy;\n")
    require("----------" in out, f"among par hit:\\n{out}")
    out = run_model("constraint fzn_among(3, [1, 2, 1], {1});\nsolve satisfy;\n")
    require("UNSATISFIABLE" in out, f"among par miss:\\n{out}")
    out = run_model("constraint fzn_among(1, [1, 2], {});\nsolve satisfy;\n")
    require("UNSATISFIABLE" in out, f"among empty set forces n=0:\\n{out}")
    # subcircuit on par arrays.  `subcircuit` allows SEVERAL disjoint circuits
    # (MiniZinc: "the path can be decomposed into multiple circuits, and each
    # vertex is either on one of the circuits or is a fixed point"), so
    # [2, 1, 4, 3] -- the two 2-cycles 1<->2 and 3<->4 -- is satisfiable.  The
    # old expectation here said UNSAT, which is the same single-circuit reading
    # that made the CP and MIP encodings drop such solutions; the sibling
    # enumeration pin below (six mappings for n=3) always contradicted it.
    for arr, sat in (("[2, 3, 1]", True), ("[1, 2, 3]", True),
                     ("[2, 1, 3]", True), ("[2, 1, 4, 3]", True),
                     ("[2, 3, 1, 4]", True), ("[1, 1, 3, 4]", False)):
        out = run_model(f"constraint fzn_subcircuit({arr});\nsolve satisfy;\n")
        require(("----------" in out) == sat, f"fzn_subcircuit({arr}) sat={sat}:\\n{out}")
    # subcircuit enumeration: n=3 has exactly 1 (identity) + 3 (2-cycles) +
    # 2 (3-cycles) = 6 distinct successor mappings
    res = run_model(
        """
        array [1..3] of var 1..3: xs :: output_array([1..3]);
        constraint fzn_subcircuit(xs);
        solve satisfy;
        """,
        "-a",
    )
    blocks = [b for b in res.split("----------") if "xs =" in b]
    vals = {re.search(r"\[([^\]]*)\]", b).group(1).replace(" ", "") for b in blocks}
    require(len(vals) == 6, f"subcircuit n=3 must enumerate 6 mappings, got {len(vals)}:\\n{res}")
    require("==========" in res, f"subcircuit -a completion marker:\\n{res}")
    # n=4: every permutation of four nodes is a legal subcircuit, so 24 -- the
    # single-circuit reading stopped at 21 (it lost the two-double-cycle cases)
    res = run_model(
        """
        array [1..4] of var 1..4: xs :: output_array([1..4]);
        constraint fzn_subcircuit(xs);
        solve satisfy;
        """,
        "-a",
    )
    blocks = [b for b in res.split("----------") if "xs =" in b]
    vals = {re.search(r"\[([^\]]*)\]", b).group(1).replace(" ", "") for b in blocks}
    require(len(vals) == 24,
            f"subcircuit n=4 must enumerate 24 permutations, got {len(vals)}:\\n{res}")
    require("2,1,4,3" in vals, f"two disjoint 2-cycles missing from -a: {sorted(vals)}")


def test_constant_float_relations_are_decided() -> None:
    """A float relation whose arguments are constants is a truth value.

    `float_lt` / `float_gt` / `float_ne`, the `float_lin_*` forms and `floor` /
    `ceil` used to take the whole model to UNKNOWN when every argument was a
    constant: the encoders decline those names because a *variable* argument is
    an open half-space (or a per-value disjunction) that needs an epsilon.  A
    constant argument needs no row at all, so the comparison is decided exactly
    on the doubles the model states -- `float_lt(0.25, 0.5)` and
    `floor(0.75, i)` are not open questions.  Reified forms pin b the same way;
    a variable argument still declines.
    """
    cases = [
        ("float_lt(0.25, 0.5)", True),
        ("float_lt(0.5, 0.5)", False),
        ("float_gt(0.75, 0.5)", True),
        ("float_gt(0.25, 0.5)", False),
        ("float_ne(0.25, 0.5)", True),
        ("float_ne(0.5, 0.5)", False),
        # one ulp apart is still strictly different: exact, not tolerant
        ("float_ne(0.5, 0.5000000000000001)", True),
        ("float_lin_lt([1.0], [0.25], 0.5)", True),
        ("float_lin_lt([1.0], [0.75], 0.5)", False),
        ("float_lin_ne([1.0], [0.5], 0.5)", False),
    ]
    for call, truth in cases:
        out = run_model("var 0.0..1.0: x :: output_var;\n"
                        f"constraint {call};\nsolve satisfy;\n")
        require(("=====UNSATISFIABLE=====" in out) == (not truth)
                and "=====UNKNOWN=====" not in out,
                f"{call} should be {'SAT' if truth else 'UNSAT'}, not declined:"
                f"\n{out}")
        # the reified form must pin b in both directions
        base = call.split("(")[0]
        inner = call[len(base) + 1:-1]
        out = run_model("var bool: b :: output_var;\n"
                        f"constraint {base}_reif({inner}, b);\n"
                        "constraint b = false;\nsolve satisfy;\n")
        require(("=====UNSATISFIABLE=====" in out) == truth
                and "=====UNKNOWN=====" not in out,
                f"{base}_reif(..., b) with b = false should be "
                f"{'UNSAT' if truth else 'SAT'}, not declined:\n{out}")
    # floor/ceil of a constant pin the integer argument
    for call, want in (("floor(0.75, i)", "i = 0;"), ("ceil(0.25, i)", "i = 1;"),
                       ("floor(-0.25, i)", None)):
        out = run_model("var 0..2: i :: output_var;\n"
                        f"constraint {call};\nsolve satisfy;\n")
        if want is None:      # floor(-0.25) = -1, outside 0..2
            require("=====UNSATISFIABLE=====" in out, f"{call}: {out}")
        else:
            require(want in out and "UNSATISFIABLE" not in out, f"{call}: {out}")
    # a variable argument still declines: no epsilon is invented
    for call in ("float_lt(x, 0.5)", "float_gt(x, 0.5)", "float_ne(x, 0.5)",
                 "floor(x, i)", "ceil(x, i)", "float_lin_lt([1.0], [x], 0.5)"):
        rc, out, err = run_model_full("var 0.0..1.0: x :: output_var;\n"
                                      "var 0..2: i :: output_var;\n"
                                      f"constraint {call};\nsolve satisfy;\n")
        require("=====UNKNOWN=====" in out and call.split("(")[0] in err,
                f"{call} with a variable argument must decline: {out} {err!r}")


def test_constant_arguments_are_decided() -> None:
    """A predicate whose arguments are constants must be decided, not dropped.

    Three encoders used to answer SAT to a model whose own semantics is false,
    each because a row that had become constant was written in a way that
    shifted to a satisfiable one or was skipped entirely:

    * float_dom(5.0, [0.0, 1.0]) -- the "infeasible" row came out satisfiable;
    * ortools_network_flow with a balance on a node no arc touches -- the row
      for that node was never emitted;
    * ortools_network_flow with constant flows -- the balance row had no
      variables left and was skipped, though its constant net flow was non-zero.

    Found by tools/fzn_const_verify.py, which pins a random subset of every
    generated instance's variables; nothing else in the suite reached these
    branches, because the differential gates always pass variables.
    """
    # float_dom: a constant outside every interval is infeasible.
    out = run_model("""var 0.0..1.0: x :: output_var;
constraint float_dom(5.0, [0.0, 1.0]);
solve satisfy;
""")
    require("=====UNSATISFIABLE=====" in out and "x =" not in out,
            f"float_dom(5.0, [0.0, 1.0]) must be UNSATISFIABLE:\n{out}")
    out = run_model("""var 0.0..1.0: x :: output_var;
constraint float_dom(0.5, [0.0, 1.0]);
solve satisfy;
""")
    require("x =" in out and "UNSATISFIABLE" not in out,
            f"float_dom(0.5, [0.0, 1.0]) must be satisfiable:\n{out}")
    # ... and a constant in the second interval of a union is still inside.
    out = run_model("""var 0.0..1.0: x :: output_var;
constraint float_dom(x, [0.0, 0.25, 0.75, 1.0]);
constraint x = 0.5;
solve satisfy;
""")
    require("=====UNSATISFIABLE=====" in out,
            f"x = 0.5 is not in [0,0.25] u [0.75,1]:\n{out}")

    # network flow: node 3 carries balance 2 but no arc touches it.
    out = run_model("""array[1..4] of int: arc = [3,4,4,3];
array[1..4] of int: bal = [-1,1,2,-2];
array[1..2] of var 0..3: f :: output_array([1..2]);
constraint ortools_network_flow(arc, bal, 1, f);
solve satisfy;
""")
    require("=====UNSATISFIABLE=====" in out and "f =" not in out,
            f"an unbalanced node with no arc must be UNSATISFIABLE:\n{out}")
    # ... the same network with a balance only on the two nodes the arcs touch
    # is satisfiable, so the row is not simply "always unsat".
    out = run_model("""array[1..4] of int: arc = [3,4,4,3];
array[1..4] of int: bal = [0,0,2,-2];
array[1..2] of var 0..3: f :: output_array([1..2]);
constraint ortools_network_flow(arc, bal, 1, f);
solve satisfy;
""")
    require("f =" in out and "UNSATISFIABLE" not in out,
            f"a balanced network must be satisfiable:\n{out}")

    # constant flows that do not balance: net(1) = 1+2+1-3 = 1, and both
    # balances are 0.
    out = run_model("""array[1..8] of int: arc = [1,2,2,1,1,2,1,2];
array[1..2] of int: bal = [0,0];
array[1..4] of int: f = [1,3,2,1];
constraint ortools_network_flow(arc, bal, 1, f);
solve satisfy;
""")
    require("=====UNSATISFIABLE=====" in out,
            f"constant flows that do not balance must be UNSATISFIABLE:\n{out}")
    out = run_model("""array[1..8] of int: arc = [1,2,2,1,1,2,1,2];
array[1..2] of int: bal = [0,0];
array[1..4] of int: f = [1,3,2,0];
constraint ortools_network_flow(arc, bal, 1, f);
solve satisfy;
""")
    require("----------" in out and "UNSATISFIABLE" not in out,
            f"constant flows that do balance must be satisfiable:\n{out}")


def test_declaration_indices_and_honest_unknown() -> None:
    out = run_model(
        """
        var int: x :: 1..3 :: output_var;
        solve minimize x;
        """
    )
    require("x = 1;" in out, f"integer annotation domain was parsed incorrectly:\n{out}")

    out = run_model(
        """
        int: n = 3;
        array [0..n] of var 0..5: x :: output_array([0..3]);
        constraint int_lin_eq([1,1,1,1], x, 6);
        solve maximize x[0];
        """
    )
    require("x = array1d(0..3," in out and "----------" in out,
            f"array extent/index parsing failed:\n{out}")

    out = run_model(
        """
        var 0.0..1.0: x :: output_var;
        constraint float_lt(x, 0.5);
        solve maximize x;
        """
    )
    require("=====UNKNOWN=====" in out,
            f"strict continuous relation must not be relaxed to <=:\n{out}")

    out = run_model(
        """
        var float: x :: output_var;
        solve maximize x;
        """
    )
    require("=====UNKNOWN=====" in out,
            f"synthetic +/-1e9 bound was reported as an optimum:\n{out}")


def test_set_array_elements() -> None:
    """`set_card(s[i], k)` -- one element of a declared set array.

    The set-argument reader accepted a bare name (a whole set or an array of
    sets) or a literal, so a subscripted element fell through to the literal
    parser and the *whole model* answered UNKNOWN:

        array [1..2] of var set of 1..3: s;
        constraint set_card(s[1], 2); constraint set_in(1, s[1]);
        before: =====UNKNOWN=====
        after:  s = array1d(1..2, [{1, 2}, {}]);

    MiniZinc writes per-element set constraints this way.  A constant subscript
    resolves to that element's membership columns; a variable index would need
    an element-over-sets encoding and still declines, as does an out-of-range
    subscript.
    """
    out = run_model("array [1..2] of var set of 1..3: s :: output_array([1..2]);\n"
                    "constraint set_card(s[1], 2);\n"
                    "constraint set_in(1, s[1]);\nconstraint set_in(2, s[1]);\n"
                    "constraint set_card(s[2], 0);\nsolve satisfy;\n")
    require("s = array1d(1..2, [{1, 2}, {}]);" in out,
            f"a set-array element was not read: {out}")
    # the other elements stay free, so -a must enumerate all of them
    out = run_model("array [1..2] of var set of 1..2: s :: output_array([1..2]);\n"
                    "constraint set_card(s[1], 1);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 8, f"set-array enumeration: {out.count('----------')} blocks")
    require("==========" in out, f"the set enumeration is marked incomplete: {out}")
    # a parameter set array with a constant subscript
    out = run_model("array [1..2] of set of 1..3: P = [{1,2}, {3}];\n"
                    "var 0..3: k :: output_var;\n"
                    "constraint set_card(P[2], k);\nsolve satisfy;\n")
    require("k = 1;" in out, f"a parameter set element was misread: {out}")
    # the union of two elements is the union of their memberships
    out = run_model("array [1..2] of var set of 1..3: s :: output_array([1..2]);\n"
                    "var set of 1..3: u :: output_var;\n"
                    "constraint set_union(s[1], s[2], u);\n"
                    "constraint set_in(1, s[1]);\nconstraint set_in(2, s[2]);\n"
                    "constraint set_card(s, 2);\nsolve satisfy;\n")
    require("u = {1, 2};" in out, f"set_union over elements: {out}")
    rc, out, err = run_model_full("array [1..2] of var set of 1..3: s :: output_array([1..2]);\n"
                                  "constraint set_card(s[3], 2);\nsolve satisfy;\n")
    require(rc == 0 and "=====UNKNOWN=====" in out and "set_card" in err,
            f"an out-of-range set subscript was not declined by name: {out} {err!r}")


def test_empty_domain_is_unsatisfiable() -> None:
    """An empty declaration domain is a verdict, not a parse error.

    `var 5..1: x` used to abort the read, so fznsolve exited 1 with no verdict
    line at all -- indistinguishable, to a MiniZinc driver, from a crash, and
    wrong in the other direction too: the model *does* have an answer, namely
    that no assignment exists.  Every shape of the declaration (scalar, array,
    parameter, float, and under an objective) must answer UNSATISFIABLE with no
    model block and say why.
    """
    cases = {
        "scalar": "var 5..1: x :: output_var;\nsolve satisfy;\n",
        "scalar beside a satisfiable one":
            "var 5..1: x :: output_var;\nvar 0..2: y :: output_var;\nsolve satisfy;\n",
        "array": "array [1..3] of var 5..1: x :: output_array([1..3]);\nsolve satisfy;\n",
        "parameter": "array [1..2] of 5..1: p = [1, 2];\nvar 0..2: y :: output_var;\n"
                     "constraint int_eq(y, p[1]);\nsolve satisfy;\n",
        "float": "var 1.0..0.0: f :: output_var;\nsolve satisfy;\n",
        "negative range": "var 0..-1: x :: output_var;\nsolve satisfy;\n",
        "under an objective": "var 5..1: x :: output_var;\nsolve maximize x;\n",
    }
    for label, source in cases.items():
        for options in ((), ("-a",)):
            rc, out, err = run_model_full(source, *options)
            require(rc == 0, f"{label}: exited {rc} instead of answering\n{err}")
            require("=====UNSATISFIABLE=====" in out,
                    f"{label} {options}: no UNSATISFIABLE verdict:\n{out}")
            require("----------" not in out, f"{label}: printed a model:\n{out}")
            require("empty domain" in err, f"{label}: not explained on stderr: {err!r}")
    # the control: a domain with one value left is satisfiable, and is not
    # swallowed by the new early answer.
    out = run_model("var 2..2: x :: output_var;\nsolve satisfy;\n")
    require("----------" in out, f"a one-value domain must still be solved:\n{out}")


def _int_blocks(out: str):
    """frozenset of {name: int} for every printed integer block."""
    got = set()
    for blk in out.split("----------"):
        d = {}
        for line in blk.splitlines():
            m = re.match(r"^([A-Za-z_]\w*) = (-?\d+);$", line.strip())
            if m:
                d[m.group(1)] = int(m.group(2))
        if d:
            got.add(frozenset(d.items()))
    return got


def test_parameter_matrix_element() -> None:
    """A 2-D *parameter* matrix as an element array.

    `array_{int,bool,float}_element2d_nonshifted` were routed only for the
    `array_var_*` spellings, so `m[i, j]` over a parameter table -- the shape
    MiniZinc emits for a cost matrix -- declined, although the encoder already
    folds a fully constant cell array into one row.  The literal form is the
    FlatZinc `array2d(l1,u1,l2,u2,[..])`; the `l1..u1` form is only what the
    *printer* writes.
    """
    m2 = "array [1..2,1..2] of int: m = array2d(1,2,1,2,[1,2,3,4]);\n"
    out = run_model(m2 + "var 1..2: i :: output_var;\nvar 1..2: j :: output_var;\n"
                    "var 1..4: y :: output_var;\n"
                    "constraint array_int_element2d_nonshifted(i, j, m, y);\n"
                    "solve satisfy;\n", "-a")
    require(out.count("----------") == 4
            and frozenset({("i", 2), ("j", 2), ("y", 4)}) in _int_blocks(out),
            f"parameter matrix element:\n{out}")
    # the inline literal, and a second index set that does not start at 1
    out = run_model("var 3..4: i :: output_var;\nvar 5..6: j :: output_var;\n"
                    "var 7..10: y :: output_var;\n"
                    "constraint array_int_element2d_nonshifted("
                    "i, j, array2d(3,4,5,6,[7,8,9,10]), y);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 4
            and frozenset({("i", 3), ("j", 5), ("y", 7)}) in _int_blocks(out)
            and frozenset({("i", 4), ("j", 6), ("y", 10)}) in _int_blocks(out),
            f"inline array2d literal with shifted index sets:\n{out}")
    # a constant value pins the pair, and a wrong constant is infeasible
    out = run_model(m2 + "var 1..2: i :: output_var;\nvar 1..2: j :: output_var;\n"
                    "constraint array_int_element2d_nonshifted(i, j, m, 3);\n"
                    "solve satisfy;\n", "-a")
    require(out.count("----------") == 1
            and frozenset({("i", 2), ("j", 1)}) in _int_blocks(out),
            f"constant result of a parameter matrix element:\n{out}")
    rc, out, err = run_model_full(
        m2 + "constraint array_int_element2d_nonshifted(2, 1, m, 4);\nsolve satisfy;\n")
    require(rc == 0 and "UNSATISFIABLE" in out,
            f"m[2,1] = 3, so a constant 4 is infeasible:\n{out} {err}")
    # bool and float parameter matrices
    out = run_model("array [1..2,1..2] of bool: m = array2d(1,2,1,2,[true,false,true,true]);\n"
                    "var 1..2: i :: output_var;\nvar 1..2: j :: output_var;\n"
                    "var bool: y :: output_var;\n"
                    "constraint i = 1;\nconstraint j = 1;\n"
                    "constraint array_bool_element2d_nonshifted(i, j, m, y);\n"
                    "solve satisfy;\n")
    require("y = true;" in out, f"bool parameter matrix element:\n{out}")
    out = run_model("array [1..2,1..2] of float: m = array2d(1,2,1,2,[1.5,2.5,3.5,4.5]);\n"
                    "var 1..2: i :: output_var;\nvar 1..2: j :: output_var;\n"
                    "var 1.0..5.0: y :: output_var;\n"
                    "constraint i = 2;\nconstraint j = 2;\n"
                    "constraint array_float_element2d_nonshifted(i, j, m, y);\n"
                    "solve satisfy;\n")
    require("y = 4.5;" in out, f"float parameter matrix element:\n{out}")
    # the whole (i, j, y) set against the table, over random shapes
    rng = random.Random(20261127)
    for _ in range(5):
        l1 = rng.choice([1, 1, 2])
        n1 = rng.randint(1, 2)
        l2 = rng.choice([1, 3])
        n2 = rng.randint(1, 2)
        h1, h2 = l1 + n1 - 1, l2 + n2 - 1
        vals = [rng.randint(-3, 9) for _ in range(n1 * n2)]
        body = (f"array [{l1}..{h1},{l2}..{h2}] of int: m = "
                f"array2d({l1},{h1},{l2},{h2},[{', '.join(map(str, vals))}]);\n"
                f"var {l1}..{h1}: i :: output_var;\nvar {l2}..{h2}: j :: output_var;\n"
                "var -3..9: y :: output_var;\n"
                "constraint array_int_element2d_nonshifted(i, j, m, y);\n"
                "solve satisfy;\n")
        out = run_model(body, "-a")
        expected = {frozenset({("i", i), ("j", j), ("y", vals[(i - l1) * n2 + (j - l2)])})
                    for i in range(l1, h1 + 1) for j in range(l2, h2 + 1)}
        require(_int_blocks(out) == expected and "==========" in out,
                f"parameter matrix element solution set:\n{body}{out}")


def test_canonical_bool_folds() -> None:
    """`bool_and`/`bool_or`/`bool_xor` in their canonical (array) form.

    The FlatZinc library declares these with an *array* argument and a result --
    `bool_and(x[], r)` -- while only the deprecated `array_bool_*` spellings
    reached an encoder, so a model written the canonical way answered UNKNOWN for
    every shape, all-constant ones included.  The rows were already there; what
    was missing was the name, and the 3-argument binary form returned "not mine"
    for a 2-argument call before the array form could be reached.
    """
    truth = [("bool_and", "[true, true]", True), ("bool_and", "[true, false]", False),
             ("bool_or", "[false, false]", False), ("bool_or", "[true, false]", True),
             ("bool_xor", "[true, true]", False), ("bool_xor", "[true, false]", True),
             ("bool_and", "[]", True), ("bool_or", "[]", False), ("bool_xor", "[]", False)]
    for name, arr, want in truth:
        out = run_model("var bool: b :: output_var;\n"
                        f"constraint {name}({arr}, b);\nsolve satisfy;\n")
        require(f"b = {'true' if want else 'false'};" in out,
                f"{name}({arr}, b) is {want}:\n{out}")
    # a constant that decides the fold, next to a variable
    out = run_model("var bool: v :: output_var;\nvar bool: b :: output_var;\n"
                    "constraint bool_or([true, v], b);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 2 and out.count("b = true;") == 2,
            f"bool_or([true, v], b) must not constrain v:\n{out}")
    out = run_model("var bool: v :: output_var;\nvar bool: b :: output_var;\n"
                    "constraint bool_and([false, v], b);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 2 and out.count("b = false;") == 2,
            f"bool_and([false, v], b) must not constrain v:\n{out}")
    # parity: two constants cancel, so b = v
    out = run_model("var bool: v :: output_var;\nvar bool: b :: output_var;\n"
                    "constraint bool_xor([true, true, v], b);\nsolve satisfy;\n", "-a")
    blocks = _bool_blocks(out)
    require(out.count("----------") == 2
            and frozenset({("v", False), ("b", False)}) in blocks
            and frozenset({("v", True), ("b", True)}) in blocks,
            f"bool_xor([true, true, v], b) is b = v:\n{out}")
    # the whole solution set, mixed constants and variables, all three folds
    rng = random.Random(20261126)
    folds = {"and": lambda vs: all(vs), "or": lambda vs: any(vs),
             "xor": lambda vs: sum(1 for v in vs if v) % 2 == 1}
    for name, fn in folds.items():
        for _ in range(6):
            n = rng.randint(0, 3)
            kinds = [rng.choice(["const", "var", "var"]) for _ in range(n)]
            names = [f"v{i}" for i in range(n)]
            decl = "".join(f"var bool: {names[i]} :: output_var;\n"
                           for i in range(n) if kinds[i] == "var")
            elems = [rng.choice(["true", "false"]) if kinds[i] == "const" else names[i]
                     for i in range(n)]
            body = (decl + "var bool: b :: output_var;\n"
                    f"constraint bool_{name}([{', '.join(elems)}], b);\nsolve satisfy;\n")
            out = run_model(body, "-a")
            vs = [names[i] for i in range(n) if kinds[i] == "var"]
            expected = set()
            for assign in itertools.product([False, True], repeat=len(vs)):
                env = dict(zip(vs, assign))
                vals = [(elems[i] == "true") if kinds[i] == "const" else env[names[i]]
                        for i in range(n)]
                d = dict(env)
                d["b"] = fn(vals)
                expected.add(frozenset(d.items()))
            require(_bool_blocks(out) == expected and "==========" in out,
                    f"bool_{name} solution set:\n{body}{out}")
    # a repeated element: `bool_and([x, x], r)` is `r = x`.  The sum row used to
    # subtract one per *entry* of the (coefficient-merged) linear form, so with
    # x = 1 it forced nothing and r came back free; the pure-Boolean model was
    # answered by the SAT lane, whose clause encoding is exact, which is why the
    # shape had gone unnoticed.  `tools/fzn_bool_diff.py` sweeps it now.
    for op, expect in (("bool_and", "r = true;"), ("bool_or", "r = true;"),
                       ("bool_xor", "r = false;")):
        out = run_model("var bool: x :: output_var;\nvar bool: r :: output_var;\n"
                        "constraint x = true;\n"
                        f"constraint {op}([x, x], r);\nsolve satisfy;\n", "-a")
        require(out.count("----------") == 1 and expect in out,
                f"{op}([x, x], r) with x = true has one solution {expect}:\n{out}")
    out = run_model("var bool: x :: output_var;\nvar bool: r :: output_var;\n"
                    "constraint bool_and([x, true, x], r);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 2 and "r = false;" in out and "r = true;" in out,
            f"bool_and([x, true, x], r) is r = x:\n{out}")
    # the binary 3-argument form still encodes
    out = run_model("var bool: b :: output_var;\n"
                    "constraint bool_and(true, false, b);\nsolve satisfy;\n")
    require("b = false;" in out, f"binary bool_and still works:\n{out}")


def _bool_blocks(out: str):
    """({name: bool}, ...) for every printed block."""
    got = set()
    for blk in out.split("----------"):
        d = {}
        for line in blk.splitlines():
            m = re.match(r"^([A-Za-z_]\w*) = (true|false);$", line.strip())
            if m:
                d[m.group(1)] = m.group(2) == "true"
        if d:
            got.add(frozenset(d.items()))
    return got


def test_partition_universe_is_the_union() -> None:
    """`fzn_partition_set(S, U)` with U a variable, and an array U that is not one.

    The rows are sum_i m_i(v) = m_U(v) per value: with a 0/1 right-hand side that
    is disjointness *and* the union at once, so a variable universe needs no new
    reasoning -- it was simply refused ("a variable universe is not modelled").
    U as an *array* has no reading at all: the encoder used to take element 0 and
    answer `fzn_partition_set(s, [{1,2},{1}])` with SAT, dropping the second
    universe; it must decline instead.
    """
    out = run_model("var set of 1..2: A :: output_var;\n"
                    "var set of 1..2: B :: output_var;\n"
                    "var set of 1..2: U :: output_var;\n"
                    "constraint set_eq(A, 1..1);\n"
                    "constraint set_eq(B, 2..2);\n"
                    "constraint fzn_partition_set([A, B], U);\n"
                    "solve satisfy;\n", "-a")
    require("U = {1, 2};" in out and out.count("----------") == 1
            and "==========" in out,
            f"variable universe of a partition:\n{out}")
    out = run_model("var set of 1..2: A :: output_var;\n"
                    "var set of 1..2: B :: output_var;\n"
                    "var set of 1..2: U :: output_var;\n"
                    "constraint fzn_partition_set([A, B], U);\n"
                    "solve satisfy;\n", "-a")
    # A, B disjoint and U = A | B: 3 * 3 pairs, less the overlapping ones
    require(out.count("----------") == 9, f"partition solution count:\n{out}")
    rc, out, err = run_model_full(
        "array [1..2] of var set of 1..2: s :: output_array([1..2]);\n"
        "constraint set_eq(s[1], 1..1);\n"
        "constraint set_eq(s[2], 2..2);\n"
        "constraint fzn_partition_set(s, [{1, 2}, {1}]);\n"
        "solve satisfy;\n")
    require(rc == 0 and "UNKNOWN" in out and "fzn_partition_set" in err,
            f"an array as the partition universe must decline:\n{rc} {out} {err}")


def _reif_blocks(out: str):
    """(x tuple, b) for every block of an `x = array1d(.., [..]); b = ..;` model."""
    blocks = set()
    for blk in out.split("----------"):
        m = re.search(r"x = array1d\(1\.\.\d+, \[([^\]]*)\]\);", blk)
        b = re.search(r"^b = (true|false);$", blk, re.M)
        if m and b:
            blocks.add((tuple(int(v) for v in m.group(1).split(",")), b.group(1) == "true"))
    return blocks


def test_reified_count_and_among() -> None:
    """`count_*_reif` and `among_reif`: b <-> (count rel n).

    Both families declined entirely, so a model whose only constraint reified a
    count answered UNKNOWN.  The encoding reuses the machinery that already
    exists: exact 0/1 selectors for `x_i = v` (or `x_i in S`), the integer sum
    of those selectors, and `add_int_reif` for the relation on the sum -- the
    same big-M reification `int_lin_*_reif` uses.  Checked against brute force
    over the whole solution set, not just a witness.
    """
    cmp = {"eq": lambda c, k: c == k, "ne": lambda c, k: c != k,
           "lt": lambda c, k: c < k, "le": lambda c, k: c <= k,
           "ge": lambda c, k: c >= k, "gt": lambda c, k: c > k}
    base_of = {"eq": "eq", "ne": "ne", "neq": "ne", "le": "le", "leq": "le",
               "lt": "lt", "ge": "ge", "geq": "ge", "gt": "gt"}
    # constants first: the truth value is a number
    for op, k, want in (("eq", 2, True), ("eq", 3, False), ("neq", 1, True),
                        ("neq", 2, False), ("lt", 3, True), ("lt", 2, False),
                        ("leq", 2, True), ("gt", 1, True), ("geq", 3, False)):
        out = run_model("var bool: b :: output_var;\n"
                        f"constraint count_{op}_reif([1, 1, 2], 1, {k}, b);\n"
                        "solve satisfy;\n")
        require(f"b = {'true' if want else 'false'};" in out,
                f"count_{op}_reif([1,1,2], 1, {k}) is {want}:\n{out}")
    # the other spelling of le/ge must behave the same
    for name, k, want in (("le", 2, True), ("ge", 2, True), ("le", 1, False)):
        out = run_model("var bool: b :: output_var;\n"
                        f"constraint count_{name}_reif([1, 1, 2], 1, {k}, b);\n"
                        "solve satisfy;\n")
        require(f"b = {'true' if want else 'false'};" in out,
                f"count_{name}_reif([1,1,2], 1, {k}) is {want}:\n{out}")
    out = run_model("var bool: b :: output_var;\n"
                    "constraint among_reif([1, 2, 3], {1, 3}, 2, b);\n"
                    "solve satisfy;\n")
    require("b = true;" in out, f"among_reif over constants: {out}")

    # variables: the whole solution set against brute force
    rng = random.Random(20261125)
    for op in ("eq", "ne", "neq", "le", "leq", "lt", "ge", "geq", "gt"):
        base = base_of[op]
        n = rng.randint(1, 3)
        hi = rng.choice([2, 2, 3])
        v = rng.randint(1, hi)
        k = rng.randint(0, n)
        body = ("array [1..%d] of var 1..%d: x :: output_array([1..%d]);\n"
                "var bool: b :: output_var;\n"
                "constraint count_%s_reif(x, %d, %d, b);\nsolve satisfy;\n"
                % (n, hi, n, op, v, k))
        out = run_model(body, "-a")
        expected = {(xs, cmp[base](sum(1 for q in xs if q == v), k))
                    for xs in itertools.product(range(1, hi + 1), repeat=n)}
        require(_reif_blocks(out) == expected and "==========" in out,
                f"count_{op}_reif(x, {v}, {k}) solution set:\n{body}{out}")
    for _ in range(6):
        n = rng.randint(1, 3)
        hi = rng.choice([2, 3])
        S = sorted(rng.sample(range(1, hi + 1), rng.randint(1, hi)))
        k = rng.randint(0, n)
        body = ("array [1..%d] of var 1..%d: x :: output_array([1..%d]);\n"
                "var bool: b :: output_var;\n"
                "constraint among_reif(x, {%s}, %d, b);\nsolve satisfy;\n"
                % (n, hi, n, ", ".join(map(str, S)), k))
        out = run_model(body, "-a")
        expected = {(xs, sum(1 for q in xs if q in S) == k)
                    for xs in itertools.product(range(1, hi + 1), repeat=n)}
        require(_reif_blocks(out) == expected and "==========" in out,
                f"among_reif(x, {S}, {k}) solution set:\n{body}{out}")


def test_set_card_of_an_array_is_a_sum() -> None:
    """`set_card` over an array counts every element, not the first one.

    FlatZinc's `set_card` takes a single set, so an array argument is
    hand-written; counting element 0 alone (what the encoder did) answered

        array [1..2] of var set of 1..2: s;  set_in(1, s[1]); set_in(1, s[2]);
        constraint set_card(s, k);
        before: s = [{1}, {1}];  k = 1;        # the true cardinality sum is 2
        after:  s = [{1}, {1}];  k = 2;

    and it maximised three 2-element universes at 2 instead of 6.  The only
    sensible reading of an array argument is MiniZinc's `sum(card(s[i]))`.
    """
    out = run_model("array [1..2] of var set of 1..2: s :: output_array([1..2]);\n"
                    "var 0..4: k :: output_var;\n"
                    "constraint set_card(s, k);\n"
                    "constraint set_in(1, s[1]);\nconstraint set_in(1, s[2]);\n"
                    "solve satisfy;\n")
    require("k = 2;" in out, f"set_card over an array counted one element: {out}")
    # the first element empty, the second full: the sum is 2, not 0
    out = run_model("array [1..2] of var set of 1..2: s :: output_array([1..2]);\n"
                    "var 0..4: k :: output_var;\n"
                    "constraint set_card(s, k);\n"
                    "constraint set_card(s[1], 0);\n"
                    "constraint set_card(s[2], 2);\nsolve satisfy;\n")
    require("k = 2;" in out, f"elementary cardinalities do not add up: {out}")
    # a maximised array: every cell can be full
    out = run_model("array [1..3] of var set of 1..2: s :: output_array([1..3]);\n"
                    "var 0..6: k :: output_var;\n"
                    "constraint set_card(s, k);\nsolve maximize k;\n")
    require("k = 6;" in out and "objective=6" in out,
            f"a maximised cardinality sum stopped short: {out}")
    # set_card_reif: the same integer expression, reified
    out = run_model("array [1..2] of var set of 1..2: s :: output_array([1..2]);\n"
                    "var bool: b :: output_var;\n"
                    "constraint set_in(1, s[1]);\nconstraint set_in(2, s[2]);\n"
                    "constraint set_card_reif(s, 2, b);\nsolve satisfy;\n")
    require("s = array1d(1..2, [{1}, {2}]);" in out and "b = true;" in out,
            f"set_card_reif over an array: {out}")
    # ... and its two directions over the whole enumeration
    out = run_model("array [1..2] of var set of 1..2: s :: output_array([1..2]);\n"
                    "var bool: b :: output_var;\n"
                    "constraint set_in(1, s[1]);\nconstraint set_in(2, s[2]);\n"
                    "constraint set_card_reif(s, 2, b);\nsolve satisfy;\n", "-a")
    require(out.count("b = true;") == 1 and out.count("b = false;") == 3
            and "==========" in out,
            f"set_card_reif enumeration: {out.count('b = true;')} true, "
            f"{out.count('b = false;')} false\n{out}")
    rc, out, err = run_model_full("var set of 1..3: S :: output_var;\n"
                                  "var bool: b :: output_var;\n"
                                  "constraint set_card_reif(S, 2, b);\n"
                                  "constraint b = false;\n"
                                  "constraint set_card(S, 2);\nsolve satisfy;\n")
    require("=====UNSATISFIABLE=====" in out,
            f"b = false with |S| = 2 must be UNSATISFIABLE: {out}")


def test_two_dimensional_arrays() -> None:
    """A 2-D var declaration owns n*n2 variables, row-major.

    The reader added only the first dimension's extent to the variable count,
    so `array [1..2, 1..2] of var 1..3: a` got two columns: the second row of
    every `gecode_int_element2d` encoding indexed past the end of the solution
    vector and a *satisfiable* model was answered UNSATISFIABLE --

        array [1..2,1..2] of var 1..3: a;
        constraint gecode_int_element2d(2,2,a,1..2,1..2,3);
        constraint gecode_int_element2d(2,1,a,1..2,1..2,2);
        before: =====UNSATISFIABLE=====
        after:  a = array2d(1..2, 1..2, [1, 1, 2, 3]);

    The printer also described the array as array1d with one extent, and the
    unallocated cells printed the internal ±1e9 bound.  The answer is row-major
    `array2d(l1..u1, l2..u2, [..])`, matching how MiniZinc writes it.
    """
    out = run_model("array [1..2, 1..2] of var 1..3: a :: output_array([1..2, 1..2]);\n"
                    "constraint gecode_int_element2d(2, 2, a, 1..2, 1..2, 3);\n"
                    "constraint gecode_int_element2d(2, 1, a, 1..2, 1..2, 2);\n"
                    "solve satisfy;\n")
    require("a = array2d(1..2, 1..2, [1, 1, 2, 3]);" in out,
            f"a 2-D element model was answered {out!r}")
    require("UNSATISFIABLE" not in out, f"a satisfiable 2-D model was refuted: {out}")
    require("1000000000" not in out, f"an unallocated cell printed its bound: {out}")
    # every cell is free: 2^4 points, all of them, with the completion marker
    out = run_model("array [1..2, 1..2] of var 1..2: a :: output_array([1..2, 1..2]);\n"
                    "solve satisfy;\n", "-a")
    require(out.count("----------") == 16, f"2-D enumeration: {out.count('----------')} blocks")
    require("==========" in out, f"2-D enumeration is marked incomplete: {out}")
    # a declared index offset is preserved, and a view prints its shape
    out = run_model("var 1..3: X0;\nvar 1..3: X1;\nvar 1..3: X2;\nvar 1..3: X3;\n"
                    "array [2..3, 5..6] of var 1..3: a :: output_array([2..3, 5..6]) = "
                    "array2d(2,3,5,6,[X0, X1, X2, X3]);\n"
                    "constraint X2 = 3;\nsolve satisfy;\n")
    require("a = array2d(2..3, 5..6, [1, 1, 3, 1]);" in out,
            f"a 2-D view lost its index sets: {out}")
    # `a[i, j]` -- the subscript shape MiniZinc writes for a 2-D declaration.
    # It used to be unreadable, so the whole model answered UNKNOWN.
    out = run_model("array [1..2, 1..2] of var 1..3: a :: output_array([1..2, 1..2]);\n"
                    "constraint a[1, 1] = 2;\nconstraint a[2, 2] = 3;\nsolve satisfy;\n")
    require("a = array2d(1..2, 1..2, [2, 1, 1, 3]);" in out,
            f"a[1, 1] was not read: {out}")
    out = run_model("array [2..3, 5..6] of var 1..3: a :: output_array([2..3, 5..6]);\n"
                    "constraint a[2, 6] = 2;\nconstraint a[3, 5] = 3;\nsolve satisfy;\n")
    require("a = array2d(2..3, 5..6, [1, 2, 3, 1]);" in out,
            f"an offset 2-D subscript was mis-indexed: {out}")
    out = run_model("array [1..2, 1..2] of var 1..3: a :: output_array([1..2, 1..2]);\n"
                    "constraint int_lin_eq([1, 1], [a[1,1], a[2,2]], 5);\n"
                    "constraint a[1, 1] = 2;\nsolve satisfy;\n")
    require("a = array2d(1..2, 1..2, [2, 1, 1, 3]);" in out,
            f"a linear row over 2-D subscripts: {out}")
    out = run_model("array [1..2, 1..2] of int: p = array2d(1,2,1,2,[1,2,3,4]);\n"
                    "var 1..4: x :: output_var;\n"
                    "constraint x = p[2, 1];\nsolve satisfy;\n")
    require("x = 3;" in out, f"a 2-D parameter subscript: {out}")
    rc, out, err = run_model_full("array [1..2, 1..2] of var 1..3: a :: output_array([1..2, 1..2]);\n"
                                  "constraint a[1, 3] = 2;\nsolve satisfy;\n")
    require(rc == 0 and "=====UNKNOWN=====" in out and '"a[1, 3] = 2"' in err,
            f"an out-of-range 2-D subscript was not declined by name: {out} {err!r}")
    # a 2-D parameter array still reads row-major
    out = run_model("array [1..2, 1..2] of int: p = array2d(1,2,1,2,[1,2,3,4]);\n"
                    "var 1..4: x :: output_var;\n"
                    "constraint gecode_int_element2d(2, 1, p, 1..2, 1..2, x);\n"
                    "solve satisfy;\n")
    require("x = 3;" in out, f"a 2-D parameter element changed: {out}")


def _parse_2d_blocks(out: str) -> list[tuple[int, ...]]:
    """Every `a = array2d(l1..u1, l2..u2, [..]);` block, as a cell tuple."""
    pat = re.compile(r"^a = array2d\((-?\d+)\.\.(-?\d+), (-?\d+)\.\.(-?\d+), "
                     r"\[([^\]]*)\]\);$", re.M)
    got = []
    for l1, u1, l2, u2, cells in pat.findall(out):
        got.append((int(l1), int(u1), int(l2), int(u2),
                    tuple(int(v) for v in cells.replace(" ", "").split(",") if v)))
    return got


def test_two_dimensional_enumeration_differential() -> None:
    """Random 2-D models: `-a` must print exactly the cells the model admits.

    The 2-D shape was covered by hand-picked models only.  Two bugs lived in
    that gap: the CP lane pinned (and keyed its `-a` dedupe) on the first
    extent, so cells off the first row printed their calloc value -- `0` for a
    `var 1..3` declaration -- while the run still said SAT, and the dedupe
    buffer was sized for one row.  A randomised differential over declarations,
    index offsets and linear rows keeps both honest: the printed projection set
    must equal the brute-forced one, cell for cell.
    """
    rng = random.Random(20261125)
    for case in range(40):
        l1 = rng.choice([1, 1, 2, 0])
        u1 = l1 + rng.choice([1, 1, 2])
        l2 = rng.choice([1, 1, 3])
        u2 = l2 + rng.choice([1, 1])
        lo, hi = 1, rng.choice([2, 2, 3])
        cells = [(i, j) for i in range(l1, u1 + 1) for j in range(l2, u2 + 1)]
        cons = []
        for _ in range(rng.randint(1, 3)):
            k = rng.randint(1, min(3, len(cells)))
            sel = rng.sample(cells, k)
            coef = [rng.choice([-1, 1, 1, 2]) for _ in sel]
            op = rng.choice(["int_lin_eq", "int_lin_le", "int_lin_ne"])
            rhs = rng.randint(-2, 2 * hi * 2)
            cons.append((op, coef, sel, rhs))

        def holds(vec):
            v = dict(zip(cells, vec))
            for op, coef, sel, rhs in cons:
                tot = sum(c * v[c2] for c, c2 in zip(coef, sel))
                if op == "int_lin_eq" and tot != rhs:
                    return False
                if op == "int_lin_le" and tot > rhs:
                    return False
                if op == "int_lin_ne" and tot == rhs:
                    return False
            return True

        expected = {vec for vec in itertools.product(range(lo, hi + 1), repeat=len(cells))
                    if holds(vec)}
        body = (f"array [{l1}..{u1}, {l2}..{u2}] of var {lo}..{hi}: a "
                f":: output_array([{l1}..{u1}, {l2}..{u2}]);\n")
        for op, coef, sel, rhs in cons:
            terms = ", ".join(f"a[{i}, {j}]" for i, j in sel)
            body += (f"constraint {op}([{', '.join(map(str, coef))}], "
                     f"[{terms}], {rhs});\n")
        body += "solve satisfy;\n"
        out = run_model(body, "-a")
        if not expected:
            require("=====UNSATISFIABLE=====" in out and "array2d" not in out,
                    f"2-D case {case} is infeasible but was answered:\n{body}{out}")
            continue
        blocks = _parse_2d_blocks(out)
        got = {t for (*_, t) in blocks}
        require(all((a_, b_, c_, d_) == (l1, u1, l2, u2) for a_, b_, c_, d_, _ in blocks),
                f"2-D case {case}: a block lost its index sets:\n{body}{out[:400]}")
        require(got == expected,
                f"2-D case {case}: printed {len(got)} of {len(expected)} cell tuples\n"
                f"{body}missing={sorted(expected - got)[:3]} extra={sorted(got - expected)[:3]}")
        require("==========\n" in out,
                f"2-D case {case}: the enumeration is marked incomplete:\n{body}")
        require(out.count("----------") == len(expected),
                f"2-D case {case}: {out.count('----------')} blocks for "
                f"{len(expected)} tuples (duplicates?):\n{body}")

    # A 2-D *view* over four scalars prints 81 distinct blocks, and a view whose
    # cells repeat scalars prints the 9 projections, not 81 (the -a dedupe has to
    # key on every cell of the declaration, not on the first extent).
    out = run_model("var 1..3: X0;\nvar 1..3: X1;\nvar 1..3: X2;\nvar 1..3: X3;\n"
                    "array [2..3, 5..6] of var 1..3: a :: output_array([2..3, 5..6])"
                    " = array2d(2,3,5,6,[X0, X1, X2, X3]);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 81 and "==========" in out,
            f"a free 2-D view: {out.count('----------')} blocks (expect 81)")
    out = run_model("var 1..3: X0;\nvar 1..3: X1;\n"
                    "array [1..2, 1..2] of var 1..3: a :: output_array([1..2, 1..2])"
                    " = array2d(1,2,1,2,[X0, X1, X0, X1]);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 9 and "==========" in out,
            f"a 2-D view with repeated cells: {out.count('----------')} blocks (expect 9)")


def test_unknown_always_explains() -> None:
    """Every UNKNOWN must carry a one-line reason on stderr.

    An unexplained decline cannot be told apart from a hard model, and a silent
    one is how "we do not support this" reads as "there is no answer".  A model
    no lane can certify (a product of 1.5e9 by 1.5e9 exceeds the exact range)
    used to answer UNKNOWN with an empty stderr.
    """
    source = ("var 1000000000..2000000000: x :: output_var;\n"
              "var 1000000000..2000000000: y :: output_var;\n"
              "var int: z :: output_var;\n"
              "constraint int_times(x, y, z);\n"
              "constraint x = 1500000000;\nconstraint y = 1500000000;\n"
              "solve satisfy;\n")
    rc, out, err = run_model_full(source)
    require(rc == 0 and "=====UNKNOWN=====" in out, f"a huge product was answered: {out}")
    require(err.strip() != "", f"the decline printed nothing on stderr: {out!r}")
    require("no verdict" in err, f"the decline was not reported as such: {err!r}")
    require("z = " not in out, f"a model no lane can certify printed a model: {out}")
    # The declared-domain check that guards the printed answer must not turn a
    # refutation into UNKNOWN, and must not swallow a valid enumeration: a `-a`
    # run with no solutions means UNSATISFIABLE, not "no complete enumeration".
    out = run_model("var 1..3: x :: output_var;\nconstraint x > 5;\nsolve satisfy;\n", "-a")
    require("=====UNSATISFIABLE=====" in out, f"an infeasible -a run: {out}")
    out = run_model("array [1..2] of var 1..2: a :: output_array([1..2]);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 4 and "==========" in out,
            f"a valid -a enumeration was cut short: {out}")
    # ... and the specific paths keep their specific reason, exactly once.
    rc, out, err = run_model_full("var bool: b :: output_var;\nconstraint not b;\nsolve satisfy;\n")
    require(err.count("no verdict") == 1, f"the decline was reported twice: {err!r}")


def test_empty_array_declaration() -> None:
    """`array [1..0]` is an empty array, not a one-element array.

    The extent parser required `hi >= lo`, so `[1..0]` fell through and the
    declaration was reset to one element: the answer invented a decision
    variable the model does not have and printed `array1d(1..1, [1])` for a
    declaration of size zero.  MiniZinc emits exactly this shape for an empty
    index set.  The printed answer must carry the empty extent (and the
    declaration must not vanish from the line-up either, which is what happened
    once n = 0 was kept).

    And two declarations of one name have no defensible answer at all: the
    constraint engine bound to the first while the printer printed both, so one
    run printed `x = 2; x = 1;`.
    """
    out = run_model("array [1..0] of var 1..3: a :: output_array([1..0]);\nsolve satisfy;\n")
    require("a = array1d(1..0, []);" in out, f"an empty array was resized: {out}")
    require("1..1" not in out, f"an empty array kept a phantom element: {out}")
    out = run_model("array [1..0] of var 1..3: a :: output_array([1..0]);\n"
                    "array [1..2] of var 1..3: b :: output_array([1..2]);\n"
                    "constraint b[1] = 3;\nsolve satisfy;\n")
    require("a = array1d(1..0, []);" in out and "b = array1d(1..2, [3, 1]);" in out,
            f"an empty array dropped out of the answer: {out}")
    out = run_model("array [1..0] of var 1..3: a :: output_array([1..0]);\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 1 and "==========" in out,
            f"an empty array enumerated more than one point: {out}")
    out = run_model("array [1..0] of var 1..3: a :: output_array([1..0]);\n"
                    "constraint all_different_int(a);\nsolve satisfy;\n")
    require("a = array1d(1..0, []);" in out, f"all_different over no variables: {out}")
    out = run_model("array [1..3] of var 1..3: a :: output_array([1..3]);\n"
                    "constraint a[1] = 2;\nsolve satisfy;\n")
    require("a = array1d(1..3, [2, 1, 1]);" in out, f"a three-element array changed: {out}")
    rc, out, err = run_model_full("array [1..0] of var 1..3: a :: output_array([1..0]);\n"
                                  "constraint a[1] = 2;\nsolve satisfy;\n")
    require(rc == 0 and "=====UNKNOWN=====" in out, f"a[1] of an empty array was answered: {out}")
    require('"a[1] = 2"' in err, f"the out-of-range subscript was not named: {err!r}")
    rc, out, err = run_model_full("var 1..3: x :: output_var;\nvar 1..9: x :: output_var;\n"
                                  "constraint x = 2;\nsolve satisfy;\n")
    require(rc == 0 and "=====UNKNOWN=====" in out, f"a duplicate declaration was answered: {out}")
    require('"x" is declared more than once' in err, f"the duplicate was not named: {err!r}")
    require("x = " not in out, f"one name was printed with two values: {out}")


def test_all_solutions_and_extended_constraints() -> None:
    # 1. -a satisfaction: enumerate all solutions
    with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
        f.write(
            """
            var 1..3: x :: output_var;
            solve satisfy;
            """
        )
        path = pathlib.Path(f.name)
    try:
        res = subprocess.run([str(SOLVER), "-a", str(path)], text=True, capture_output=True, timeout=10)
        require("x = 1;" in res.stdout and "x = 2;" in res.stdout and "x = 3;" in res.stdout,
                f"-a satisfaction missed solutions:\n{res.stdout}")
        require("==========" in res.stdout, f"-a satisfaction missing completion marker:\n{res.stdout}")
    finally:
        path.unlink(missing_ok=True)

    # 1b. -a distinctness + exact solution count: x < y on a 3x3 lattice
    #     has exactly 3 solutions ((1,2),(1,3),(2,3)); blocks must be distinct.
    with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
        f.write(
            """
            var 1..3: x :: output_var;
            var 1..3: y :: output_var;
            constraint int_lt(x, y);
            solve satisfy;
            """
        )
        path = pathlib.Path(f.name)
    try:
        res = subprocess.run([str(SOLVER), "-a", str(path)], text=True, capture_output=True, timeout=10)
        seen = set()
        blocks = [b for b in res.stdout.split("----------") if "x =" in b]
        for b in blocks:
            xm = re.search(r"x = (\d+);", b)
            ym = re.search(r"y = (\d+);", b)
            require(xm and ym, f"-a malformed block:\\n{b}")
            pair = (int(xm.group(1)), int(ym.group(1)))
            require(pair[0] < pair[1], f"-a violated x<y: {pair}")
            require(pair not in seen, f"-a duplicate solution {pair}")
            seen.add(pair)
        require(len(seen) == 3, f"-a must find exactly 3 solutions, found {len(seen)}:\\n{res.stdout}")
        require("==========" in res.stdout, f"-a missing completion marker:\\n{res.stdout}")
    finally:
        path.unlink(missing_ok=True)

    # Auxiliary selector assignments are not distinct FlatZinc solutions.
    out = run_model(
        """
        array [1..2] of int: tuples = [1, 1];
        var 1..1: x :: output_var;
        array [1..1] of var int: xs = [x];
        constraint fzn_table_int(xs, tuples);
        solve satisfy;
        """,
        "-a",
    )
    require(out.count("x = 1;") == 1,
            f"-a printed duplicate visible solutions for auxiliary selectors:\n{out}")

    # A continuous satisfaction space cannot be completely enumerated.
    out = run_model(
        """
        var 0.0..1.0: x :: output_var;
        solve satisfy;
        """,
        "-a",
    )
    require("=====UNKNOWN=====" in out and "==========" not in out,
            f"-a falsely claimed completion of an infinite float domain:\n{out}")

    # 2. array_var_int_element with variables in the array
    out = run_model(
        """
        var 10..10: v1;
        var 20..20: v2;
        var 30..30: v3;
        array [1..3] of var int: arr = [v1, v2, v3];
        var 1..3: idx :: output_var;
        var 0..50: val :: output_var;
        constraint array_var_int_element(idx, arr, val);
        constraint int_eq(idx, 2);
        solve satisfy;
        """
    )
    require("idx = 2;" in out and "val = 20;" in out,
            f"array_var_int_element with variables failed:\n{out}")

    out = run_model(
        """
        var 1..1: idx :: output_var;
        var 0..0: a;
        var 1000000..1000000: b;
        array [1..2] of var int: arr = [a, b];
        constraint array_var_int_element(idx, arr, 0);
        solve satisfy;
        """
    )
    require("idx = 1;" in out,
            f"element's unselected far value was restricted by an undersized big-M:\n{out}")

    # 3. array_bool_element
    out = run_model(
        """
        var 1..3: idx :: output_var;
        var bool: val :: output_var;
        array [1..3] of bool: arr = [false, true, false];
        constraint array_bool_element(idx, arr, val);
        constraint bool_eq(val, true);
        solve satisfy;
        """
    )
    require("idx = 2;" in out and "val = true;" in out,
            f"array_bool_element failed:\n{out}")

    # 4. array_float_element and array_float_maximum
    out = run_model(
        """
        var 1..3: idx :: output_var;
        var float: val :: output_var;
        array [1..3] of float: arr = [1.5, 3.5, 2.0];
        constraint array_float_element(idx, arr, val);
        solve maximize val;
        """
    )
    require("idx = 2;" in out and "val = 3.5;" in out,
            f"array_float_element failed:\n{out}")

    out = run_model(
        """
        var float: mx :: output_var;
        var 0.0..5.0: a;
        var 0.0..5.0: b;
        array [1..2] of var float: arr = [a, b];
        constraint float_eq(a, 2.5);
        constraint float_eq(b, 4.25);
        constraint array_float_maximum(mx, arr);
        solve satisfy;
        """
    )
    require("mx = 4.25;" in out, f"array_float_maximum failed:\n{out}")

    # 5. int_div and int_mod
    out = run_model(
        """
        var 0..20: a :: output_var;
        var 0..20: q :: output_var;
        var 0..20: r :: output_var;
        constraint int_eq(a, 14);
        constraint int_div(a, 4, q);
        constraint int_mod(a, 4, r);
        solve satisfy;
        """
    )
    require("q = 3;" in out and "r = 2;" in out,
            f"int_div / int_mod failed:\n{out}")

    out = run_model(
        """
        var -5..-5: a;
        var -10..10: q :: output_var;
        var -10..10: r :: output_var;
        constraint int_div(a, 2, q);
        constraint int_mod(a, 2, r);
        solve satisfy;
        """
    )
    require("q = -2;" in out and "r = -1;" in out,
            f"negative int_div / int_mod violated truncation semantics:\n{out}")

    out = run_model(
        """
        var 5..5: a;
        var -10..10: q :: output_var;
        var -10..10: r :: output_var;
        constraint int_div(a, -2, q);
        constraint int_mod(a, -2, r);
        solve satisfy;
        """
    )
    require("q = -2;" in out and "r = 1;" in out,
            f"negative-divisor int_div / int_mod semantics failed:\n{out}")

    # 6. int_pow
    out = run_model(
        """
        var 1..100: z :: output_var;
        var 1..10: x;
        constraint int_eq(x, 5);
        constraint int_pow(x, 2, z);
        solve satisfy;
        """
    )
    require("z = 25;" in out, f"int_pow failed:\n{out}")

    # 7. set_in_reif and int_in
    out = run_model(
        """
        var 1..10: x :: output_var;
        var bool: r1 :: output_var;
        var bool: r2 :: output_var;
        constraint int_eq(x, 5);
        constraint set_in_reif(x, 3..7, r1);
        constraint set_in_reif(x, {1, 2, 8}, r2);
        solve satisfy;
        """
    )
    require("r1 = true;" in out and "r2 = false;" in out,
            f"set_in_reif failed:\n{out}")

    # 8. count_leq, count_geq, count_ne
    out = run_model(
        """
        array [1..4] of var 1..3: x :: output_array([1..4]);
        var 0..4: c1 :: output_var;
        constraint int_eq(x[1], 2);
        constraint int_eq(x[2], 2);
        constraint int_eq(x[3], 1);
        constraint int_eq(x[4], 3);
        constraint int_eq(c1, 2);
        constraint fzn_count_eq(x, 2, c1);
        solve satisfy;
        """
    )
    require("----------" in out, f"count constraint failed:\n{out}")

    out = run_model(
        """
        array [1..2] of var 0..2: x :: output_array([1..2]);
        var 2..2: value :: output_var;
        var 2..2: count;
        constraint int_eq(x[1], 2);
        constraint int_eq(x[2], 2);
        constraint fzn_count_eq(x, value, count);
        solve satisfy;
        """
    )
    require("value = 2;" in out and "array1d(1..2, [2, 2])" in out,
            f"count ignored its variable value argument:\n{out}")

    # 9. table_bool
    out = run_model(
        """
        array [1..4] of bool: tuples = [true, false, false, true];
        var bool: b1 :: output_var;
        var bool: b2 :: output_var;
        array [1..2] of var bool: x :: output_array([1..2]) = [b1, b2];
        constraint fzn_table_bool(x, tuples);
        constraint bool_eq(b1, true);
        solve satisfy;
        """
    )
    require("b1 = true;" in out and "b2 = false;" in out,
            f"table_bool failed:\n{out}")


def test_cp_minmax_constant_operands() -> None:
    """int_min/int_max with constant operands through the CP engine.

    Regression: the CP minmax propagator called cp_dmin(cp,-1) on a constant
    first operand (heap underflow) and intersected m with the wrong operand
    bounds, fabricating UNSATISFIABLE for satisfiable models such as
    int_min(5, x, m).  Every case below was UNSAT/crash on the buggy binary.
    """
    # const-first, m free, plain satisfy must be SAT (was fabricated UNSAT).
    out = run_model(
        """
        var 1..10: x :: output_var;
        var 1..10: m :: output_var;
        constraint int_min(5, x, m);
        solve satisfy;
        """
    )
    require("=====UNSATISFIABLE=====" not in out and "=====UNKNOWN=====" not in out,
            f"int_min(5,x,m) must not be UNSAT/UNKNOWN:\n{out}")
    # exact propagation checks, const first and second, min and max
    cases = [
        ("int_min(5, x, m)",  "int_eq(x, 9)", "m = 5;"),
        ("int_min(5, x, m)",  "int_eq(x, 3)", "m = 3;"),
        ("int_min(x, 5, m)",  "int_eq(x, 9)", "m = 5;"),
        ("int_max(3, x, m)",  "int_eq(x, 2)", "m = 3;"),
        ("int_max(3, x, m)",  "int_eq(x, 7)", "m = 7;"),
        ("int_max(x, 3, m)",  "int_eq(x, 7)", "m = 7;"),
        ("int_max(2, 5, m)",  None,           "m = 5;"),
        ("int_min(2, 5, m)",  None,           "m = 2;"),
        # m pinned above/below forces operand fixing through minmax
        ("int_max(3, x, m)",  "int_eq(m, 8)", "x = 8;"),
        ("int_min(2, x, m)",  "int_eq(m, 1)", "x = 1;"),
    ]
    for cons, extra, expect in cases:
        body = (
            "var 1..10: x :: output_var;\n"
            "var 1..10: m :: output_var;\n"
            f"constraint {cons};\n"
            + (f"constraint {extra};\n" if extra else "")
            + "solve satisfy;\n"
        )
        out = run_model(body)
        require(expect in out, f"{cons} with {extra}: expected {expect}:\n{out}")
    # genuinely infeasible must remain UNSAT (m out of min's reach)
    out = run_model(
        """
        var 1..10: x :: output_var;
        var 1..10: m :: output_var;
        constraint int_min(5, x, m);
        constraint int_eq(m, 7);
        solve satisfy;
        """
    )
    require("=====UNSATISFIABLE=====" in out,
            f"int_min(5,x,7) is genuinely infeasible but was not reported:\n{out}")
    # MIP bridge path (float var forces fallback): constant operands must
    # materialize, not be dropped.
    out = run_model(
        """
        var 1..10: x :: output_var;
        var 1..10: m :: output_var;
        var 0.0..1.0: f;
        constraint float_eq(f, 0.5);
        constraint int_max(3, x, m);
        constraint int_eq(x, 7);
        solve satisfy;
        """
    )
    require("m = 7;" in out, f"MIP-path int_max(3,x,m) wrong:\n{out}")

    # ---- merge-transcription regression: the m term of the int_min ----
    # ---- disjunction row "m <= b" was dropped (became "-b <= 0")      ----
    # A hand-typed conflict resolution in e412777 lost lin_term(&d2,mm,1.0)
    # from the min branch's second row.  Bridge semantics silently changed to
    # forcing the second operand b >= 0: wrong optima whenever the min's
    # second operand may be negative, fabricated UNSAT for int_min(x, -5, m).
    # The satisfy path masked it (int_min is CP-motivating; the CP propagator
    # is separate and was correct); the wrong answer only surfaces when the
    # MIP bridge encoding carries the model.  Found by a cross-path
    # differential (300 random models, CP-opt binary vs pre-opt MIP binary,
    # 4 mismatches, all this class).  Earlier positive-domain tests missed it
    # because b >= 0 is implied there.  Every case below FAILS on a binary
    # with the dropped term.

    # (1) negative constant second operand: b forced >= 0 makes the row
    #     infeasible (constant -5 -> +5 <= 0) -> fabricated UNSAT on the
    #     bridge path; a float var forces the MIP bridge for satisfy.
    out = run_model(
        """
        var -10..10: x :: output_var;
        var -10..10: m :: output_var;
        var 0.0..1.0: f;
        constraint float_eq(f, 0.5);
        constraint int_min(x, -5, m);
        constraint int_eq(x, 3);
        solve satisfy;
        """
    )
    require("m = -5;" in out,
            f"MIP-path int_min(x,-5,m) must pin m=-5 (dropped mm term fabricates UNSAT):\n{out}")

    # (2) the original optimization repro: true optimum obj = -2 (x0 = -1,
    #     x1 = min(-1,x0) = -1); the buggy bridge forces x0 >= 0 and prints
    #     obj = -1 with a fabricated 'proven optimal' marker.
    out = run_model(
        """
        var -1..4: x0 :: output_var;
        var -4..1: x1 :: output_var;
        var -60..60: obj :: output_var;
        constraint int_min(-1, x0, x1);
        constraint int_lin_eq([1, 1, -1], [x0, x1, obj], 0);
        solve minimize obj;
        """
    )
    require("obj = -2;" in out,
            f"int_min optimization must reach obj=-2 (dropped mm term stops at -1):\n{out}")
    require("==========" in out,
            f"int_min optimization must be proven optimal:\n{out}")

    # (3) var-var min where the optimum needs a negative second operand:
    #     m = min(x,y); with y pinned negative the buggy row is infeasible.
    out = run_model(
        """
        var -4..4: x :: output_var;
        var -4..4: y :: output_var;
        var -4..4: m :: output_var;
        var 0.0..1.0: f;
        constraint float_eq(f, 0.5);
        constraint int_min(x, y, m);
        constraint int_eq(y, -3);
        constraint int_eq(x, 2);
        solve satisfy;
        """
    )
    require("m = -3;" in out,
            f"int_min(x,y,m) with y=-3 must give m=-3 (dropped mm term fabricates UNSAT):\n{out}")

    # (4) control: int_max with a negative constant was never broken (the max
    #     branch kept both terms); must keep passing.
    out = run_model(
        """
        var -5..-1: x :: output_var;
        var -5..5: m :: output_var;
        var 0.0..1.0: f;
        constraint float_eq(f, 0.5);
        constraint int_max(x, -2, m);
        solve satisfy;
        """
    )
    require("m = -2;" in out, f"MIP-path int_max(x,-2,m) must give m=-2:\n{out}")


def test_fractional_lattice_relations() -> None:
    """Fractional constants inside integer relations / reifications.

    The encodings used to hardcode a +/-1 lattice step around 0.  On a
    fractional lattice (d in g*Z+f) that fabricated UNSAT/wrong reifications
    (int_le_reif(x,0.6,r) with x=1 forced r=true) and the CP parser llround'ed
    coefficients (int_lin_eq([0.6],[x],1) became x=1).  Every answer below is
    checked against exact float semantics.
    """
    # CP must decline, MIP proves 0.6x = 1 has no integer solution.
    out = run_model(
        """
        var 0..2: x :: output_var;
        constraint int_lin_eq([0.6], [x], 1);
        solve satisfy;
        """
    )
    require("=====UNSATISFIABLE=====" in out,
            f"0.6*x == 1 over integers is UNSAT:\n{out}")

    # Full scalar-reif truth table against float semantics.
    rels = {
        "int_eq_reif": lambda a, b: a == b,
        "int_ne_reif": lambda a, b: a != b,
        "int_le_reif": lambda a, b: a <= b,
        "int_lt_reif": lambda a, b: a < b,
        "int_ge_reif": lambda a, b: a >= b,
        "int_gt_reif": lambda a, b: a > b,
    }
    for xval in (0, 1, 2):
        for name, fn in rels.items():
            expect_r = "true" if fn(xval, 0.6) else "false"
            out = run_model(
                f"""
                var 0..2: x :: output_var;
                var bool: r :: output_var;
                constraint {name}(x, 0.6, r);
                constraint int_eq(x, {xval});
                solve satisfy;
                """
            )
            require(f"r = {expect_r};" in out,
                    f"{name}(x={xval}, 0.6): expected r = {expect_r}:\n{out}")

    # eq/ne on a fractional lattice collapse to constants.
    out = run_model(
        """
        var 0..2: x :: output_var;
        var bool: r :: output_var;
        constraint int_eq_reif(x, 0.6, r);
        constraint bool_eq(r, true);
        solve satisfy;
        """
    )
    require("=====UNSATISFIABLE=====" in out,
            f"x == 0.6 is identically false for integer x; r=true must be UNSAT:\n{out}")
    out = run_model(
        """
        var 0..2: x :: output_var;
        var bool: r :: output_var;
        constraint int_ne_reif(x, 0.6, r);
        solve satisfy;
        """
    )
    require("r = true;" in out,
            f"x != 0.6 is identically true for integer x:\n{out}")

    # Plain int_ne with a fractional bound must not exclude valid integers.
    out = run_model(
        """
        var 0..2: x :: output_var;
        constraint int_ne(x, 0.6);
        constraint int_eq(x, 0);
        solve satisfy;
        """
    )
    require("x = 0;" in out, f"int_ne(x,0.6) must allow x=0:\n{out}")

    # variable on the right-hand side: 0.6 <= x  <=>  x >= 1 for integer x
    rels2 = {
        "int_le_reif": lambda a, b: a <= b,
        "int_lt_reif": lambda a, b: a < b,
        "int_ge_reif": lambda a, b: a >= b,
        "int_gt_reif": lambda a, b: a > b,
    }
    for xval in (0, 1):
        for name, fn in rels2.items():
            expect_r = "true" if fn(0.6, xval) else "false"
            out = run_model(
                f"""
                var 0..1: x :: output_var;
                var bool: r :: output_var;
                constraint {name}(0.6, x, r);
                constraint int_eq(x, {xval});
                solve satisfy;
                """
            )
            require(f"r = {expect_r};" in out,
                    f"{name}(0.6, x={xval}): expected r = {expect_r}:\n{out}")

    # Plain strict relations with fractional bounds must use the exact
    # lattice neighbor (ceil/floor of rhs), not rhs-1 / rhs+1.
    out = run_model(
        """
        var 0..2: x :: output_var;
        constraint int_lin_lt([1], [x], 0.6);
        solve maximize x;
        """
    )
    require("x = 0;" in out, f"int_lin_lt(x,0.6): max x must be 0 (was fabricated UNSAT):\n{out}")
    out = run_model(
        """
        var 0..2: x :: output_var;
        constraint int_lt(x, 0.6);
        solve maximize x;
        """
    )
    require("x = 0;" in out, f"int_lt(x,0.6): max x must be 0:\n{out}")
    out = run_model(
        """
        var 0..3: x :: output_var;
        constraint int_gt(x, 0.6);
        solve minimize x;
        """
    )
    require("x = 1;" in out, f"int_gt(x,0.6): min x must be 1:\n{out}")
    out = run_model(
        """
        var 0..5: x :: output_var;
        constraint int_lin_gt([1], [x], 2.5);
        solve minimize x;
        """
    )
    require("x = 3;" in out, f"int_lin_gt(x,2.5): min x must be 3:\n{out}")
    out = run_model(
        """
        var 0..5: x :: output_var;
        constraint int_lin_lt([1], [x], 2.5);
        solve maximize x;
        """
    )
    require("x = 2;" in out, f"int_lin_lt(x,2.5): max x must be 2:\n{out}")

    # Half-reification with fractional bound: r=true implies x < 0.6 (x<=0).
    out = run_model(
        """
        var 0..2: x :: output_var;
        var bool: r :: output_var;
        constraint int_lt_imp(x, 0.6, r);
        constraint bool_eq(r, true);
        solve maximize x;
        """
    )
    require("x = 0;" in out, f"int_lt_imp(x,0.6,true) must cap x at 0:\n{out}")

    # Non-integral lattice (0.6*x) in a reified relation: no exact unit step
    # exists -> honest UNKNOWN, never a rounded answer.
    out = run_model(
        """
        var 0..2: x :: output_var;
        var bool: r :: output_var;
        constraint int_lin_eq_reif([0.6], [x], 1, r);
        solve satisfy;
        """
    )
    require("=====UNKNOWN=====" in out,
            f"non-integral reif lattice must decline honestly:\n{out}")


def test_cp_gecode_offset() -> None:
    """gecode_*_element offset handling (const offsets work; the offset guard
    was inverted -- it declined plain constants and accepted variable offsets
    by dropping the variable part)."""
    out = run_model(
        """
        var 1..3: i :: output_var;
        var 0..9: v :: output_var;
        constraint gecode_int_element(i, 1, [5, 6, 9], v);
        constraint int_eq(v, 6);
        solve satisfy;
        """
    )
    require("i = 2;" in out and "v = 6;" in out,
            f"gecode_int_element with const offset failed:\n{out}")
    # variable offset is ill-formed: must not produce a wrong answer
    out = run_model(
        """
        var 2..2: y;
        var 2..3: i :: output_var;
        var 0..9: v :: output_var;
        constraint gecode_int_element(i, y, [5, 6], v);
        solve satisfy;
        """
    )
    # honest outcomes only: UNKNOWN (declined) or a correct SAT witness
    if "=====UNSATISFIABLE=====" in out:
        raise AssertionError(f"variable-offset element fabricated UNSAT:\n{out}")
    if "=====UNKNOWN=====" not in out:
        m_i = re.search(r"i = (\d+);", out)
        m_v = re.search(r"v = (\d+);", out)
        require(m_i and m_v, f"variable-offset element malformed output:\n{out}")
        iv, vv = int(m_i.group(1)), int(m_v.group(1))
        require([5, 6][iv - 2] == vv,
                f"variable-offset element wrong witness i={iv} v={vv}:\n{out}")


def test_parameter_values_come_from_the_initialiser() -> None:
    """A parameter has the value the file gives it, or the file is not answerable.

    The scalar branch kept `calloc`'s zero whenever the initialiser did not parse
    and kept only the *constant part* whenever it mentioned a variable, so
    ``int: p = [1, 2];``, ``float: f = [1.0];`` and ``int: p = q;`` (q a variable)
    each defined p = 0 and answered from it; a parameter with no initialiser at all
    left `d->par` unallocated and every read of the name invented 0 as well.  An
    integer parameter whose initialiser is fractional was silently rounded.  These
    are the same fabrication §11.39 removed for arrays: the bridge cannot answer a
    model whose parameter the file does not define, so it declines to read it.
    """
    reject = [
        ("no initialiser", "int: p;\nvar 0..9: k :: output_var;\nconstraint int_eq(k, p);\nsolve satisfy;\n"),
        ("array initialiser", "int: p = [1, 2];\nvar 0..9: k :: output_var;\n"
                              "constraint int_eq(k, p);\nsolve satisfy;\n"),
        ("float initialiser on int", "float: f = [1.0];\nvar 0.0..9.0: y :: output_var;\n"
                                     "constraint float_eq(y, f);\nsolve satisfy;\n"),
        ("defined by a variable", "var 1..5: q :: output_var;\nint: p = q;\n"
                                  "var 0..9: k :: output_var;\nconstraint int_eq(k, p);\nsolve satisfy;\n"),
        ("fractional int parameter", "int: p = 3.7;\nvar 0..9: k :: output_var;\n"
                                     "constraint int_eq(k, p);\nsolve satisfy;\n"),
        ("fractional int array", "array [1..2] of int: p = [1.5, 2.5];\n"
                                 "var 0..9: k :: output_var;\nconstraint int_eq(k, p[1]);\nsolve satisfy;\n"),
        ("array without initialiser", "array [1..2] of int: p;\nvar 0..9: k :: output_var;\n"
                                      "constraint int_eq(k, p[1]);\nsolve satisfy;\n"),
    ]
    for name, src in reject:
        rc, out, err = run_model_full(src, "-s", "-a")
        require(rc == 1, f"{name}: expected a read error, got rc={rc}\nstdout:\n{out}")
        require("=====" not in out and "----------" not in out,
                f"{name}: a rejected model must not print a verdict or a model\n{out}")
        require("cannot read" in err, f"{name}: the rejection must say so on stderr, got {err!r}")

    accept = [
        ("integer literal", "int: p = 8;\n", "k = 8;"),
        ("negative literal", "int: p = -3;\n", "k = -3;"),
        ("folded expression", "int: p = 7 + 1;\n", "k = 8;"),
        ("defined by another parameter", "int: q = 5;\nint: p = q;\n", "k = 5;"),
    ]
    for name, decl, want in accept:
        out = run_model(decl + "var -9..9: k :: output_var;\nconstraint int_eq(k, p);\nsolve satisfy;\n",
                        "-s", "-a")
        require(want in out, f"{name}: parameter initialiser lost, want {want}\n{out}")
    out = run_model("float: f = 2;\nvar 0.0..9.0: y :: output_var;\n"
                    "constraint float_eq(y, f);\nsolve satisfy;\n", "-s")
    require("y = 2;" in out, f"an integer literal on a float parameter failed:\n{out}")
    out = run_model("float: f = 1.5;\nvar 0.0..9.0: y :: output_var;\n"
                    "constraint float_eq(y, f);\nsolve satisfy;\n", "-s")
    require("y = 1.5;" in out, f"a float parameter failed:\n{out}")


def test_parameter_array_initialisers() -> None:
    """A parameter array's values and length come from the initialiser, parsed.

    The reader counted the commas in an initialiser and kept whatever the parser
    produced *if* the count happened to agree; otherwise the cells stayed at
    ``calloc`` zeros and the model was answered with them.  Both spellings a
    driver emits missed the count: ``p = array1d(1..3, [7, 8, 9])`` (the
    wrapper's own comma) and ``q = p`` (a whole-array alias, no comma at all).
    That produced fabricated answers -- ``c = 0;`` three times, or a confident
    ``=====UNSATISFIABLE=====`` when the values were constrained away from zero --
    and counting also let the text override the declaration, so
    ``array [1..4] of int: p = [7, 8, 9];`` quietly became a three-element array
    and ``array [1..2] of int: p = [7, 8, 9];`` dropped the 9.
    """
    def pairs(out: str) -> set:
        got = set()
        for blk in out.split("----------"):
            m_i = re.search(r"^i = (-?\d+);$", blk, re.M)
            m_c = re.search(r"^c = (-?\d+);$", blk, re.M)
            if m_i and m_c:
                got.add((int(m_i.group(1)), int(m_c.group(1))))
        return got

    EL = """{decl}
var {r}: i :: output_var;
var 0..99: c :: output_var;
constraint array_int_element{ns}(i, p, c);
solve satisfy;
"""
    # value legs: every spelling of "these three numbers" has to agree
    value_legs = [
        ("[1..3]", "array [1..3] of int: p = [7, 8, 9];", "", "1..3", 1),
        ("array1d(1..3)", "array [1..3] of int: p = array1d(1..3, [7, 8, 9]);", "", "1..3", 1),
        ("array1d(0..2)", "array [1..3] of int: p = array1d(0..2, [7, 8, 9]);", "", "1..3", 1),
        ("whole-array alias", "array [1..3] of int: p = [7, 8, 9];\n"
                              "array [1..3] of int: q = p;", "", "1..3", 1),
        ("implicit extent", "array [int] of int: p = [7, 8, 9];", "", "1..3", 1),
        ("2-based + nonshifted", "array [2..4] of int: p = [7, 8, 9];", "_nonshifted", "2..4", 2),
        ("2-based array1d + nonshifted",
         "array [2..4] of int: p = array1d(2..4, [7, 8, 9]);", "_nonshifted", "2..4", 2),
    ]
    for name, decl, ns, span, lo in value_legs:
        # `q = p` names the alias q, so the constraint has to follow the declaration
        src = EL.format(decl=decl, r=span, ns=ns)
        if name == "whole-array alias":
            src = src.replace("array_int_element(i, p, c)", "array_int_element(i, q, c)")
        want = {(lo + k, 7 + k) for k in range(3)}
        got = pairs(run_model(src, "-s", "-a"))
        require(got == want,
                f"parameter array via {name} gave {sorted(got)}, want {sorted(want)}")

    # a declared extent the literal does not match is a read error, not a resize
    reject_legs = [
        ("short literal", "array [1..4] of int: p = [7, 8, 9];\n" + EL.format(decl="", r="1..3", ns="")),
        ("long literal", "array [1..2] of int: p = [7, 8, 9];\n" + EL.format(decl="", r="1..3", ns="")),
        ("non-constant initialiser", "var 1..3: a;\narray [1..2] of int: p = [a, a];\n"
                                     + EL.format(decl="", r="1..3", ns="")),
        ("2-D extent mismatch", "array [1..2, 1..2] of int: m = array2d(1,2,1,3,[1,2,3,4,5,6]);\n"
                                "var 1..2: i :: output_var;\nvar 1..2: j :: output_var;\n"
                                "var 0..9: v :: output_var;\n"
                                "constraint array_int_element2d_nonshifted(i, j, m, v);\nsolve satisfy;\n"),
    ]
    for name, src in reject_legs:
        rc, out, err = run_model_full(src, "-s", "-a")
        require(rc == 1, f"{name}: expected a read error, got rc={rc}\nstdout:\n{out}")
        require("=====" not in out and "----------" not in out,
                f"{name}: a rejected model must not print a verdict or a model\n{out}")
        require("cannot read" in err, f"{name}: the rejection must say so on stderr, got {err!r}")

    # an empty parameter array is a value, not an error
    out = run_model("""array [1..0] of int: p = [];
var 0..1: k :: output_var;
constraint int_eq(k, 1);
solve satisfy;
""", "-s", "-a")
    require("k = 1;" in out, f"an empty parameter array must still be read:\n{out}")
    # and a float parameter array keeps its values through the wrapper
    out = run_model("""array [1..2] of float: p = array1d(1..2, [1.5, 2.5]);
var 0.0..9.0: y :: output_var;
constraint float_eq(y, p[1]);
solve satisfy;
""", "-s")
    require("y = 1.5;" in out, f"float parameter array via array1d failed:\n{out}")


def test_indexed_array_literals() -> None:
    """`array1d(<index set>, [..])` is an array argument, not a call to nothing.

    Every array-argument predicate goes through one parser, and none of them
    accepted the wrapper: `array1d(1..3, [1,2,3])` reached the expression parser
    as an unknown function, so `int_lin_eq`, `bool_clause`, `int_lin_le`,
    `all_different_int`, `array_int_maximum`, `array_bool_and` and the whole
    element family all declined a model that is ordinary FlatZinc (it is how a
    non-1-based array literal is written, and what a driver emits when it inlines
    one).  The element forms also need the wrapper's index set, not a constant.
    """
    CASES = [
        ("int_lin_eq", "var 0..9: s :: output_var;\n"
                       "constraint int_lin_eq([1,1,1], {A}, 6);\nconstraint int_eq(s, 6);\nsolve satisfy;",
         "[1,2,3]"),
        ("int_lin_le", "var 0..9: s :: output_var;\n"
                       "constraint int_lin_le([1,1,1], {A}, 6);\nconstraint int_eq(s, 0);\nsolve satisfy;",
         "[1,2,3]"),
        ("int_lin_ne", "var 0..9: s :: output_var;\n"
                       "constraint int_lin_ne([1,1,1], {A}, 7);\nconstraint int_eq(s, 0);\nsolve satisfy;",
         "[1,2,3]"),
        ("bool_clause", "var bool: b :: output_var;\n"
                        "constraint bool_clause({A}, [b]);\nsolve satisfy;",
         "[false,false,false]"),
        ("array_bool_and", "var bool: r :: output_var;\n"
                           "constraint array_bool_and({A}, r);\n"
                           "constraint bool_eq(r, true);\nsolve satisfy;",
         "[true,true]"),
        ("all_different_int", "var 1..3: a :: output_var;\n"
                              "constraint all_different_int({A});\nsolve satisfy;", "[1,2,a]"),
        ("array_int_maximum", "var 1..9: m :: output_var;\n"
                              "constraint array_int_maximum(m, {A});\nconstraint int_eq(m, 3);\nsolve satisfy;",
         "[1,3,2]"),
    ]
    def stream(out: str) -> str:
        """The solution/verdict lines only: statistics are not part of the answer."""
        return "".join(l + "\n" for l in out.splitlines() if not l.startswith("%%"))

    for name, tmpl, lit in CASES:
        n = len([t for t in lit.strip("[]").split(",")])
        want = stream(run_model(tmpl.format(A=lit), "-s", "-a"))
        got = stream(run_model(tmpl.format(A="array1d(1..%d, %s)" % (n, lit)), "-s", "-a"))
        require("----------" in want, f"{name}: the plain literal control produced no model")
        require(got == want,
                f"{name}: array1d(1..{n}, {lit}) disagrees with {lit}\nplain:\n{want}\narray1d:\n{got}")
        # a non-1-based index set changes nothing for a positional predicate
        got0 = stream(run_model(tmpl.format(A="array1d(0..%d, %s)" % (n - 1, lit)), "-s", "-a"))
        require(got0 == want,
                f"{name}: array1d(0..{n-1}, {lit}) disagrees with the 1-based literal\n{got0}")

    # the element family reads the wrapper's index set
    EL = """var {r}: i :: output_var;
var 7..9: c :: output_var;
constraint {p}(i, array1d({r}, [7, 8, 9]), c);
solve satisfy;
"""
    for span in ("1..3", "0..2", "2..4"):
        lo = int(span.split("..")[0])
        out = run_model(EL.format(r=span, p="array_int_element_nonshifted"), "-s", "-a")
        want = {(str(lo + k), str(7 + k)) for k in range(3)}
        got = set()
        for blk in out.split("----------"):
            m_i = re.search(r"^i = (-?\d+);$", blk, re.M)
            m_c = re.search(r"^c = (-?\d+);$", blk, re.M)
            if m_i and m_c:
                got.add((m_i.group(1), m_c.group(1)))
        require(got == want,
                f"array_int_element_nonshifted over array1d({span}, [7,8,9]) gave {sorted(got)}, "
                f"want {sorted(want)}")
    out = run_model(EL.format(r="1..3", p="array_int_element"), "-s", "-a")
    require(re.findall(r"^c = 7;$", out, re.M) and "c = 9;" in out,
            f"array_int_element over array1d(1..3, ..) failed:\n{out}")
    # a plain form over a wrapper that is not 1-based declines instead of shifting
    rc, out, err = run_model_full(EL.format(r="2..4", p="array_int_element"), "-s", "-a")
    require("=====UNKNOWN=====" in out and "array_int_element" in err,
            f"array_int_element over array1d(2..4, ..) must decline; stdout={out!r} stderr={err!r}")
    # an enumerated index set is not an index set FlatZinc allows: decline, never guess
    rc, out, err = run_model_full(
        """var 1..3: i :: output_var;
var 7..9: c :: output_var;
constraint array_int_element_nonshifted(i, array1d({1,3}, [7, 8]), c);
solve satisfy;
""", "-s", "-a")
    require("=====UNKNOWN=====" in out and "array_int_element" in err,
            f"array1d with an enumerated index set must decline; stdout={out!r} stderr={err!r}")


def test_element_uses_the_declared_index_set() -> None:
    """``array_*_element`` subscripts with the array's own index set.

    Every lane hardcoded the offset -- 1 for the plain forms, 0 for
    ``_nonshifted`` -- and never looked at the array argument's declaration, so
    any declared index set other than 1..n was silently *shifted*: with
    ``array [1..3] of var 1..3: x`` fixed to [2,3,1],
    ``array_var_int_element_nonshifted(i, x, c)`` answered i=1 -> c=3 and lost
    i=3 altogether, and over ``array [2..4]`` the plain form answered
    (2,3),(3,1) where the truth is (2,2),(3,3),(4,1).  One model has to mean one
    thing: the subscript is ``i - index_lo(array)``, and a plain form whose
    array is not 1-based (the contract MiniZinc guarantees) declines instead of
    answering a shifted model.
    """
    INT_EL = """array [{r}] of var 1..3: x :: output_array([{r}]);
var {r}: i :: output_var;
var 1..3: c :: output_var;
constraint {p}(i, x, c);
constraint int_eq(x[{lo}], 2);
constraint int_eq(x[{mid}], 3);
constraint int_eq(x[{hi}], 1);
solve satisfy;
"""
    PARAM_EL = """array [{r}] of int: p = [7, 8, 9];
var {r}: i :: output_var;
var 7..9: c :: output_var;
constraint {p}(i, p, c);
solve satisfy;
"""
    BOOL_EL = """array [{r}] of var bool: b :: output_array([{r}]);
var {r}: i :: output_var;
var bool: c :: output_var;
constraint {p}(i, b, c);
constraint bool_eq(b[{lo}], true);
constraint bool_eq(b[{hi}], false);
solve satisfy;
"""

    def pairs(out: str) -> set:
        got = set()
        for blk in out.split("----------"):
            m_i = re.search(r"^i = (-?\d+);$", blk, re.M)
            m_c = re.search(r"^c = (-?\d+|true|false);$", blk, re.M)
            if m_i and m_c:
                got.add((int(m_i.group(1)), m_c.group(1)))
        return got

    spans = ("1..3", "0..2", "2..4", "7..9")
    for span in spans:
        lo = int(span.split("..")[0])
        src = INT_EL.format(r=span, p="array_var_int_element_nonshifted",
                            lo=lo, mid=lo + 1, hi=lo + 2)
        want = {(lo, "2"), (lo + 1, "3"), (lo + 2, "1")}
        got = pairs(run_model(src, "-s", "-a"))
        require(got == want,
                f"array_var_int_element_nonshifted over array [{span}] gave {sorted(got)}, "
                f"want {sorted(want)}")
        # the plain form is the same element over a 1-based array
        src = INT_EL.format(r=span, p="array_var_int_element", lo=lo, mid=lo + 1, hi=lo + 2)
        rc, out, err = run_model_full(src, "-s", "-a")
        got = pairs(out)
        if lo == 1:
            require(got == want,
                    f"array_var_int_element over array [1..3] gave {sorted(got)}, want {sorted(want)}")
        else:
            require(got == set() and "=====UNKNOWN=====" in out,
                    f"array_var_int_element over array [{span}] must decline, not shift; got {sorted(got)}")
            require("array_var_int_element" in err,
                    f"declined element must name the constraint on stderr, stderr={err!r}")

    for span in spans:
        lo = int(span.split("..")[0])
        src = PARAM_EL.format(r=span, p="array_int_element_nonshifted")
        want = {(lo, "7"), (lo + 1, "8"), (lo + 2, "9")}
        got = pairs(run_model(src, "-s", "-a"))
        require(got == want,
                f"array_int_element_nonshifted over array [{span}] gave {sorted(got)}, "
                f"want {sorted(want)}")
    src = PARAM_EL.format(r="2..4", p="array_int_element")
    rc, rc_out, err = run_model_full(src, "-s", "-a")
    require("=====UNKNOWN=====" in rc_out and "array_int_element" in err,
            f"array_int_element over array [2..4] must decline; stdout={rc_out!r} stderr={err!r}")

    for span in ("1..2", "0..1", "2..3"):
        lo, hi = (int(t) for t in span.split(".."))
        for pred in ("array_var_bool_element", "array_var_bool_element_nonshifted"):
            src = BOOL_EL.format(r=span, p=pred, lo=lo, hi=hi)
            rc, out, err = run_model_full(src, "-s", "-a")
            got = pairs(out)
            if pred.endswith("_nonshifted") or lo == 1:
                want = {(lo, "true"), (hi, "false")}
                require(got == want,
                        f"{pred} over array [{span}] gave {sorted(got)}, want {sorted(want)}")
            else:
                require(got == set() and "=====UNKNOWN=====" in out,
                        f"{pred} over array [{span}] must decline, not shift; got {sorted(got)}")

    # an inline literal is 1..n for both spellings
    LIT = """var 1..3: i :: output_var;
var 7..9: c :: output_var;
constraint {p}(i, [7, 8, 9], c);
solve satisfy;
"""
    for pred in ("array_int_element", "array_int_element_nonshifted"):
        got = pairs(run_model(LIT.format(p=pred), "-s", "-a"))
        want = {(1, "7"), (2, "8"), (3, "9")}
        require(got == want,
                f"{pred} over the literal [7,8,9] gave {sorted(got)}, want {sorted(want)}")


def test_cp_variable_element_differential() -> None:
    """Randomized array_var_int_element instances vs brute force.

    Exercises the CP variable-entry propagator (res/entry intersection,
    support-based index restriction); SAT witnesses are validated and
    UNSAT/UNKNOWN verdicts are compared against exhaustive enumeration.
    """
    rng = random.Random(20260812)
    for trial in range(120):
        n = rng.randint(2, 4)
        # entry i: constant or a variable with a tiny domain
        decls = []
        entries = []
        var_domains = {}
        for i in range(n):
            if rng.random() < 0.5:
                entries.append(f"e{i}")
                lo, hi = sorted((rng.randint(-3, 3), rng.randint(-3, 3)))
                decls.append(f"var {lo}..{hi}: e{i} :: output_var;")
                var_domains[f"e{i}"] = list(range(lo, hi + 1))
            else:
                entries.append(str(rng.randint(-3, 3)))
        ilo, ihi = 1, n
        vlo, vhi = sorted((rng.randint(-3, 0), rng.randint(0, 3)))
        parts = decls + [
            f"array [1..{n}] of var int: arr = [{', '.join(entries)}];",
            f"var {ilo}..{ihi}: idx :: output_var;",
            f"var {vlo}..{vhi}: val :: output_var;",
            "constraint array_var_int_element(idx, arr, val);",
        ]
        # sometimes pin val or idx to create infeasible instances
        pin_val = rng.random() < 0.4
        if pin_val:
            parts.append(f"constraint int_eq(val, {rng.randint(vlo, vhi)});")
        parts.append("solve satisfy;")
        model = "\n".join(parts)

        # brute force
        names = list(var_domains)
        doms = [var_domains[k] for k in names]
        feasible = False
        for combo in itertools.product(*doms):
            env = dict(zip(names, combo))
            arrvals = [env[e] if e in env else int(e) for e in entries]
            for idx in range(1, n + 1):
                val = arrvals[idx - 1]
                if not (vlo <= val <= vhi):
                    continue
                if pin_val:
                    pinned = int(parts[-2].split("int_eq(val, ")[1].split(")")[0])
                    if val != pinned:
                        continue
                feasible = True
                break
            if feasible:
                break

        out = run_model(model)
        if feasible:
            require("=====UNSATISFIABLE=====" not in out,
                    f"feasible element instance reported UNSAT (trial {trial}):\n{model}\n{out}")
            require("=====UNKNOWN=====" not in out,
                    f"feasible element instance reported UNKNOWN (trial {trial}):\n{model}\n{out}")
            m_i = re.search(r"idx = (-?\d+);", out)
            m_v = re.search(r"val = (-?\d+);", out)
            require(m_i and m_v, f"missing witness (trial {trial}):\n{out}")
            iv, vv = int(m_i.group(1)), int(m_v.group(1))
            env = {}
            for e in entries:
                if e.startswith("e"):
                    mm = re.search(rf"{e} = (-?\d+);", out)
                    require(mm, f"entry var {e} missing from output (trial {trial}):\n{out}")
                    env[e] = int(mm.group(1))
            arrvals = [env[e] if e in env else int(e) for e in entries]
            require(1 <= iv <= n and arrvals[iv - 1] == vv,
                    f"element witness violates val=arr[idx] (trial {trial}): idx={iv} val={vv} arr={arrvals}\n{model}\n{out}")
        else:
            require("=====UNSATISFIABLE=====" in out,
                    f"infeasible element instance not proven UNSAT (trial {trial}):\n{model}\n{out}")


def test_cp_allsolutions_reif_clause() -> None:
    """-a enumeration through the CP engine with reif/bool_clause records:
    distinctness, exact counts vs brute force, and the completion marker."""
    out = run_model(
        """
        var 1..3: x :: output_var;
        var 1..3: y :: output_var;
        var bool: r :: output_var;
        constraint int_le_reif(x, y, r);
        solve satisfy;
        """,
        "-a",
    )
    blocks = [b for b in out.split("----------") if "x =" in b]
    seen = set()
    for b in blocks:
        xm = re.search(r"x = (-?\d+);", b)
        ym = re.search(r"y = (-?\d+);", b)
        rm = re.search(r"r = (true|false);", b)
        require(xm and ym and rm, f"malformed -a block:\n{b}")
        tup = (int(xm.group(1)), int(ym.group(1)), rm.group(1))
        expect = "true" if tup[0] <= tup[1] else "false"
        require(tup[2] == expect, f"-a reif wrong: x={tup[0]} y={tup[1]} r={tup[2]}:\n{out}")
        require(tup not in seen, f"-a duplicate solution {tup}")
        seen.add(tup)
    # r is fully determined by (x,y) through the reif, so the model has
    # exactly 9 solutions: the complete 3x3 grid, each with its forced r.
    require(len(seen) == 9, f"expected 9 distinct (x,y,r) tuples on the 3x3 lattice, got {len(seen)}:\n{out}")
    grid = {(t[0], t[1]) for t in seen}
    require(grid == {(x, y) for x in (1, 2, 3) for y in (1, 2, 3)},
            f"-a reif enumeration is not the complete grid: {sorted(grid)}")
    require("==========" in out, f"-a reif enumeration missing completion:\n{out}")

    out = run_model(
        """
        var bool: a :: output_var;
        var bool: b :: output_var;
        var bool: c :: output_var;
        constraint bool_clause([a], [b, c]);
        solve satisfy;
        """,
        "-a",
    )
    blocks = [b for b in out.split("----------") if "a =" in b]
    seen = set()
    for b in blocks:
        am = re.search(r"a = (true|false);", b)
        bm = re.search(r"b = (true|false);", b)
        cm = re.search(r"c = (true|false);", b)
        require(am and bm and cm, f"malformed clause block:\n{b}")
        tup = (am.group(1), bm.group(1), cm.group(1))
        ok = (tup[0] == "true") or (tup[1] == "false") or (tup[2] == "false")
        require(ok, f"clause violated in -a solution {tup}:\n{out}")
        require(tup not in seen, f"duplicate clause solution {tup}")
        seen.add(tup)
    require(len(seen) == 7, f"bool_clause([a],[b,c]) has exactly 7 satisfying tuples, got {len(seen)}:\n{out}")
    require("==========" in out, f"-a clause enumeration missing completion:\n{out}")


def test_scalar_products() -> None:
    """A coefficient written as `3*x`.

    FlatZinc's expression grammar has products and third-party or hand-written
    models use them, but the lexer did not even recognize `*`: the whole file
    failed to read, `fznsolve` exited 1, printed no verdict and said nothing.
    A constant times a linear form is linear and must be solved; a product of
    two non-constants is nonlinear and must be declined with UNKNOWN (never a
    silent read failure).
    """
    out = run_model(
        """
        array [1..3] of var 1..3: q :: output_array([1..3]);
        constraint int_eq(2*q[1], 4);
        constraint int_le(3*q[2], q[3] + 5);
        solve satisfy;
        """
    )
    require("q = array1d(1..3, [2," in out, f"coefficient was not solved:\n{out}")
    out = run_model(
        """
        array [1..3] of var 1..3: q :: output_array([1..3]);
        constraint int_eq(q[1], 2*q[2]);
        solve satisfy;
        """
    )
    require("q = array1d(1..3, [2, 1," in out, f"right-hand coefficient lost:\n{out}")
    # an objective may carry products too
    out = run_model(
        """
        var 0..5: x :: output_var;
        var 0..5: y :: output_var;
        constraint int_le(x, y);
        solve maximize 3*x + 2*y;
        """
    )
    require("x = 5;" in out and "y = 5;" in out, f"objective product lost:\n{out}")
    # nonlinear: honest UNKNOWN, and the process still succeeds
    out = run_model(
        """
        array [1..2] of var 1..3: q :: output_array([1..2]);
        constraint int_eq(q[1]*q[2], 4);
        solve satisfy;
        """
    )
    require("=====UNKNOWN=====" in out,
            f"nonlinear product was not declined honestly:\n{out}")


def test_unreadable_model_is_not_silent() -> None:
    """A model the reader cannot parse must say so.

    fz_read() used to return -1 and fznsolve exited 1 with *no* output at all:
    an unreadable model was indistinguishable from a crash, and with -a from a
    model with no solutions.  That is how the lexer's missing `*` survived:
    `int_eq(2*x, 4)` produced silence, not an error.
    """
    with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
        f.write("var 1..3: x :: output_var;\nconstraint int_eq(x@, 3);\nsolve satisfy;\n")
        path = pathlib.Path(f.name)
    try:
        result = subprocess.run(
            [str(SOLVER), str(path)], text=True, capture_output=True, timeout=10
        )
    finally:
        path.unlink(missing_ok=True)
    require(result.returncode != 0, "unreadable model reported success")
    require(result.stdout.strip() == "", f"unreadable model printed a verdict:\n{result.stdout}")
    require("cannot read" in result.stderr, f"no diagnostic naming the file:\n{result.stderr!r}")
    require("unexpected character '@'" in result.stderr,
            f"the reader did not name the offending character:\n{result.stderr!r}")

    # Junk between a declaration's domain and its `;` used to be skipped item by
    # item: `var 1..2..3: z` kept the domain 1..2, dropped `..3`, and answered a
    # model whose domain the file never declared.
    for label, source in (
        ("junk after the domain", "var 1..2..3: z :: output_var;\nsolve satisfy;\n"),
        ("missing semicolon at EOF", "var 1..3: z :: output_var\n"),
    ):
        rc, out, err = run_model_full(source)
        require(rc != 0, f"{label}: reported success")
        require(out.strip() == "", f"{label}: printed a verdict:\n{out}")
        require("cannot read" in err, f"{label}: no diagnostic:\n{err!r}")

    # A file with nothing in it (or only comments) is not a model: answering it
    # with a satisfied `----------` claims a solution to nothing at all.
    for source in ("", "% only a comment\n", "   \n\n"):
        rc, out, err = run_model_full(source)
        require(rc == 0 and "=====UNKNOWN=====" in out,
                f"an empty model was {out!r}")
        require("no solve item" in err, f"an empty model was not explained: {err!r}")
        require("----------" not in out, f"an empty model printed a solution: {out}")
    # a solve item alone is a legitimate (empty) satisfaction model
    require("----------" in run_model("solve satisfy;\n"),
            "an empty satisfaction model must still be solved")


def run_model_full(source: str, *options: str):
    """(returncode, stdout, stderr) -- for the decline cases run_model() hides."""
    with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
        f.write(source)
        path = pathlib.Path(f.name)
    try:
        result = subprocess.run(
            [str(SOLVER), *options, str(path)], text=True, capture_output=True, timeout=10
        )
        return result.returncode, result.stdout, result.stderr
    finally:
        path.unlink(missing_ok=True)


def test_bare_relation_constraint_items() -> None:
    """`constraint x = 4;` says x = 4, not "call a predicate named x".

    The reader required an IDENT right after `constraint` and used it as the
    predicate name, so `constraint x = 4;` became a call to a predicate named
    `x` (UNKNOWN, and with nothing on stderr), while an item that started with
    anything else -- `constraint 2 * x = 8;`, which MiniZinc writes for a
    multiple of a variable -- fell off the end of the branch and was *silently
    dropped*.  That model was then answered as if unconstrained:

        var 1..5: x :: output_var; constraint 2 * x = 8; solve satisfy;
        before: x = 1;          (the constraint is simply gone)
        after:  x = 4;

    A relation item is now rewritten into the predicate form the rest of the
    reader understands, and a boolean formula the reader cannot represent
    declines with the item quoted instead of losing it.
    """
    require("x = 4;" in run_model("var 1..5: x :: output_var;\nconstraint x = 4;\nsolve satisfy;\n"),
            "`constraint x = 4;` was not read as an equality")
    # The unsound one: a dropped constraint used to print x = 1.
    out = run_model("var 1..5: x :: output_var;\nconstraint 2 * x = 8;\nsolve satisfy;\n")
    require("x = 4;" in out, f"`constraint 2 * x = 8;` was dropped: {out}")
    out = run_model("var 1..5: x :: output_var;\nconstraint x = 2 + 2;\nsolve satisfy;\n")
    require("x = 4;" in out, f"arithmetic rhs lost: {out}")
    out = run_model("var 1..5: x :: output_var;\nconstraint (x = 4);\nsolve satisfy;\n")
    require("x = 4;" in out, f"parenthesised relation lost: {out}")
    out = run_model("var 1.0..5.0: x :: output_var;\nconstraint x = 2.5;\nsolve satisfy;\n")
    require("x = 2.5;" in out, f"float relation lost: {out}")
    out = run_model("array [1..2] of var 1..5: a :: output_array([1..2]);\n"
                    "constraint a[1] = 4;\nconstraint a[2] = 2;\nsolve satisfy;\n")
    require("[4, 2]" in out, f"subscripted relation lost: {out}")
    require("b = true;" in run_model("var bool: b :: output_var;\nconstraint b = true;\nsolve satisfy;\n"),
            "`constraint b = true;` was not read")
    require("b = true;" in run_model("var bool: b :: output_var;\nconstraint b;\nsolve satisfy;\n"),
            "a bare boolean variable is not `b = true`")
    # Every relation operator, not just `=`: `<`/`>` used to be a lexer error.
    for source, expect in (
        ("var 1..5: x :: output_var;\nconstraint x < 4;\nsolve satisfy;\n", "x = 1;"),
        ("var 4..5: x :: output_var;\nconstraint x <= 4;\nsolve satisfy;\n", "x = 4;"),
        ("var 1..5: x :: output_var;\nconstraint x > 3;\nsolve satisfy;\n", "x = 4;"),
        ("var 1..5: x :: output_var;\nconstraint x >= 3;\nsolve satisfy;\n", "x = 3;"),
        ("var 1..5: x :: output_var;\nconstraint x == 4;\nsolve satisfy;\n", "x = 4;"),
        ("var 3..3: x :: output_var;\nconstraint x != 3;\nsolve satisfy;\n",
         "=====UNSATISFIABLE====="),
        ("var bool: b :: output_var;\nconstraint b < true;\nsolve satisfy;\n", "b = false;"),
    ):
        out = run_model(source)
        require(expect in out, f"{source!r} gave {out!r}, wanted {expect!r}")
    out = run_model("array [1..3] of var 1..5: a :: output_array([1..3]);\n"
                    "constraint a[1] < a[2];\nconstraint a[2] < a[3];\nsolve satisfy;\n")
    require("[1, 2, 3]" in out, f"a chain of relations lost: {out}")
    # Both relations of a two-variable model, enumerated: the set must be complete.
    out = run_model("array [1..2] of var 1..2: a :: output_array([1..2]);\n"
                    "constraint a[1] = a[2];\nsolve satisfy;\n", "-a")
    require(out.count("----------") == 2, f"relation enumeration: {out}")
    require("==========" in out, f"relation enumeration is marked incomplete: {out}")
    # The rewrite must be *equivalent* to the predicate form, not merely
    # accepted: 30 seeded models are written twice -- once as bare relations
    # (parenthesised, or with a coefficient product) and once as the predicate
    # the reader should produce -- and the two runs must agree exactly.
    rng = random.Random(20261125)
    ops = {"=": "int_eq", "!=": "int_ne", "<": "int_lt", "<=": "int_le",
           ">": "int_gt", ">=": "int_ge"}
    for _ in range(30):
        n = rng.randint(1, 3)
        names = ["x%d" % k for k in range(n)]
        decls = ["var 1..4: %s :: output_var;" % nm for nm in names]
        rel, pred = [], []
        for _ in range(rng.randint(1, 3)):
            a = rng.choice(names + ["1", "2", "3", "4"])
            b = rng.choice(names + ["1", "2", "3", "4"])
            op = rng.choice(list(ops))
            if rng.random() < 0.3 and a[0] == "x":
                lhs = "%d * %s" % (rng.randint(1, 2), a)
                expr = "(%s)" % lhs if rng.random() < 0.5 else lhs
                pred.append("constraint %s(%s, %s);" % (ops[op], lhs, b))
            else:
                expr = a
                pred.append("constraint %s(%s, %s);" % (ops[op], a, b))
            form = "%s %s %s" % (expr, op, b)
            if rng.random() < 0.4:
                form = "(%s)" % form
            rel.append("constraint %s;" % form)
        rel_text = "\n".join(decls + rel + ["solve satisfy;"]) + "\n"
        pred_text = "\n".join(decls + pred + ["solve satisfy;"]) + "\n"
        _, out_rel, _ = run_model_full(rel_text)
        _, out_pred, _ = run_model_full(pred_text)
        require(out_rel == out_pred,
                f"a relation item was not rewritten faithfully:\n{rel_text}"
                f"relation form: {out_rel!r}\npredicate form: {out_pred!r}")
    # No representable form: decline with the item quoted, print no model.
    rc, out, err = run_model_full("var bool: b :: output_var;\nconstraint not b;\nsolve satisfy;\n")
    require(rc == 0 and "=====UNKNOWN=====" in out, f"`not b` was answered: {out}")
    require("b = " not in out, f"`not b` printed a model: {out}")
    require("not a form this reader represents" in err and '"not b"' in err,
            f"the unrepresentable item was not named: {err!r}")
    rc, out, err = run_model_full("var bool: b :: output_var;\nconstraint b -> b;\nsolve satisfy;\n")
    require(rc == 0 and "=====UNKNOWN=====" in out, f"an implication was answered: {out}")
    require('"b -> b"' in err, f"the implication was not quoted: {err!r}")
    rc, out, err = run_model_full("var 1..5: x :: output_var;\n"
                                  "constraint {1, 2} = {1, 2};\nconstraint x = 3;\nsolve satisfy;\n")
    require(rc == 0 and "=====UNKNOWN=====" in out, f"a set equality was answered: {out}")
    require('"{1, 2} = {1, 2}"' in err,
            f"the unencodable item was not quoted as written: {err!r}")


def test_zero_duration_cumulative() -> None:
    """A task with duration 0 occupies no time point.

    Its requirement may then exceed the capacity without making the model
    infeasible.  The CP timetable rule returned "inconsistent" on `use > cap`
    without excluding d == 0 tasks, so it fabricated UNSAT and dropped every
    solution of such a model under -a (the MIP encoder, the pairwise rule and
    the brute-force oracle all ignore d == 0).
    """
    out = run_model(
        """
        array [1..3] of var 0..4: s :: output_array([1..3]);
        constraint fzn_cumulative(s, [0, 1, 2], [2, 1, 1], 1);
        solve satisfy;
        """
    )
    require("s = array1d(1..3, [" in out, f"d=0 task with r>cap fabricated UNSAT:\n{out}")
    # the whole solution set, checked against the oracle: only tasks 2 and 3 can
    # conflict (cap 1), so 80 assignments for b=1 and 125 for b=2
    out = run_model(
        """
        array [1..3] of var 0..4: s :: output_array([1..3]);
        var 1..2: b :: output_var;
        constraint fzn_cumulative(s, [0, 1, 2], [2, 1, 1], b);
        solve satisfy;
        """,
        "-a",
    )
    require(out.count("----------") == 205,
            f"-a printed {out.count('----------')} of 205 solutions:\n{out[:400]}")


def test_six_arg_regular() -> None:
    """`ortools_regular(x, Q, S, d, q0, F)`: the six-argument DFA form.

    The five-argument transition-table handler also claimed this name, failed on
    the shape and returned "unhandled", which stopped the handler chain -- so
    even a trivially satisfiable DFA answered UNKNOWN.
    """
    out = run_model(
        """
        array [1..2] of var 1..1: x :: output_array([1..2]);
        constraint ortools_regular(x, 3, 1, [2, 3, 0], 1, {3});
        solve satisfy;
        """
    )
    require("x = array1d(1..2, [1, 1]);" in out, f"6-arg DFA not solved:\n{out}")
    # symbols 1..2, states 1..3; accept only after two 1s (then anything)
    out = run_model(
        """
        array [1..3] of var 1..2: x :: output_array([1..3]);
        constraint ortools_regular(x, 3, 2, [2, 0, 3, 0, 3, 3], 1, {3});
        solve satisfy;
        """,
        "-a",
    )
    require(out.count("----------") == 2, f"6-arg DFA enumeration: {out}")
    require("[1, 1, 1]" in out and "[1, 1, 2]" in out, f"wrong DFA models:\n{out}")


def test_solve_annotations() -> None:
    """`solve :: int_search(...) minimize ...;` keeps its objective."""
    # The annotated solve item used to fall through the parser (it required an
    # identifier right after `solve`), so the OBJECTIVE was dropped and the
    # model was answered as a satisfaction problem: maximize x printed x = 0
    # with no optimality claim.  Annotations are advisory, but the objective is
    # not.
    out = run_model(
        """
        var 0..5: x :: output_var;
        solve :: int_search([x], first_fail, indomain_min, complete) maximize x;
        """
    )
    require("x = 5;" in out, f"annotated maximize lost its objective:\n{out}")
    require("==========" in out, f"annotated optimum not claimed:\n{out}")
    out = run_model(
        """
        var 0..5: x :: output_var;
        solve :: int_search([x], input_order, indomain_max, complete) minimize x + 3;
        """
    )
    require("x = 0;" in out, f"annotated minimize lost its objective:\n{out}")
    out = run_model(
        """
        var 0.0..5.0: x :: output_var;
        var 0..3: k :: output_var;
        constraint int_le(k, 2);
        solve :: int_search([k], input_order, indomain_min, complete) maximize x + 1.5;
        """
    )
    require("x = 5;" in out, f"annotated float objective (MIP lane) lost:\n{out}")
    # chained annotations, and a bool_search over the bool lane
    out = run_model(
        """
        var 0..5: x :: output_var;
        solve :: int_search([x], first_fail, indomain_min, complete) :: restart_luby(50) maximize x;
        """
    )
    require("x = 5;" in out, f"chained annotations lost the objective:\n{out}")
    out = run_model(
        """
        var bool: b :: output_var;
        solve :: bool_search([b], input_order, indomain_max, complete) maximize b;
        """
    )
    require("b = true;" in out, f"annotated bool maximize:\n{out}")
    # An objective the reader cannot turn into a linear form must NOT fall back
    # to `satisfy`: `solve minimize x*x` used to print an arbitrary `x = 1`
    # with no optimality claim and no warning -- a witness presented as if it
    # answered the model.
    for bad in ("x*x", "zz", "x div 2"):
        with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
            f.write(f"var 1..5: x :: output_var;\nsolve minimize {bad};\n")
            path = pathlib.Path(f.name)
        try:
            result = subprocess.run([str(SOLVER), str(path)], text=True,
                                    capture_output=True, timeout=10)
        finally:
            path.unlink(missing_ok=True)
        require(result.returncode == 0, f"unreadable objective {bad!r}: {result.stderr}")
        require("=====UNKNOWN=====" in result.stdout,
                f"unreadable objective {bad!r} was answered anyway: {result.stdout}")
        require("objective is not a linear expression" in result.stderr,
                f"unreadable objective {bad!r} was not reported: {result.stderr!r}")
    # ... while representable objectives over the same shapes still solve
    out = run_model(
        """
        array [1..3] of var 0..9: q :: output_array([1..3]);
        constraint int_le(q[1], 4);
        solve maximize q[1];
        """
    )
    require("q = array1d(1..3, [4, 0, 0]);" in out, f"indexed objective lost: {out}")
    out = run_model("var 1..5: x :: output_var;\nsolve minimize 5;\n")
    require("==========" in out and "objective=5" in out,
            f"constant objective lost: {out}")
    # -a under an objective enumerates EVERY optimal solution (MiniZinc's
    # contract), by proving z* first and then enumerating with the objective
    # pinned.  It used to print the last improving node and nothing else.
    def run_all(text: str):
        with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
            f.write(text)
            path = pathlib.Path(f.name)
        try:
            return subprocess.run([str(SOLVER), "-a", str(path)], text=True,
                                  capture_output=True, timeout=20)
        finally:
            path.unlink(missing_ok=True)

    res = run_all("array [1..4] of var 1..4: q :: output_array([1..4]);\n"
                  "constraint all_different_int(q);\n"
                  "solve maximize q[1] + q[2];\n")
    require(res.stdout.count("----------") == 4,
            f"all-optima enumeration (all_different): {res.stdout}")
    require("==========" in res.stdout, f"no completion marker: {res.stdout}")
    res = run_all("var 0..3: x :: output_var;\nvar 0..3: y :: output_var;\n"
                  "constraint int_eq(x + y, 3);\nsolve maximize x + y;\n")
    pairs = sorted((int(a), int(b)) for a, b in
                   __import__("re").findall(r"x = (\d+);\s*y = (\d+);", res.stdout))
    require(pairs == [(0, 3), (1, 2), (2, 1), (3, 0)],
            f"all-optima enumeration (x+y=3): {res.stdout}")
    # a unique optimum stays a single block; a constant objective enumerates all
    res = run_all("var 0..3: x :: output_var;\nvar 0..3: y :: output_var;\n"
                  "constraint int_le(x, 2);\nconstraint int_le(y, 1);\n"
                  "solve minimize x + y;\n")
    require(res.stdout.count("----------") == 1, f"unique optimum: {res.stdout}")
    res = run_all("var 0..3: x :: output_var;\nsolve maximize 5;\n")
    require(res.stdout.count("----------") == 4,
            f"constant objective enumerates every solution: {res.stdout}")
    # infeasible enumeration and an infinite optimal set both decline honestly
    res = run_all("var 0..3: x :: output_var;\nconstraint int_gt(x, 5);\n"
                  "solve maximize x;\n")
    require("=====UNSATISFIABLE=====" in res.stdout, f"infeasible -a: {res.stdout}")
    res = run_all("var 0..3: x :: output_var;\nvar 0.0..1.0: f :: output_var;\n"
                  "constraint int_le(x, 1);\nconstraint float_le(f, 0.5);\n"
                  "solve maximize x + f;\n")
    require("=====UNKNOWN=====" in res.stdout and "\n x = " not in res.stdout,
            f"continuous optima must decline: {res.stdout}")
    require("infinitely many optima" in res.stderr,
            f"continuous optima decline is silent: {res.stderr!r}")
    # ... and the ignored strategy is reported rather than swallowed
    with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
        f.write("array [1..3] of var 1..3: q :: output_array([1..3]);\n"
                "constraint all_different_int(q);\n"
                "solve :: dom_w_deg satisfy;\n")
        path = pathlib.Path(f.name)
    try:
        result = subprocess.run([str(SOLVER), str(path)], text=True,
                                capture_output=True, timeout=10)
    finally:
        path.unlink(missing_ok=True)
    require(result.returncode == 0, f"annotated satisfy failed: {result.stderr}")
    require("q = array1d(1..3, [" in result.stdout, f"annotated satisfy: {result.stdout}")
    require("search annotation not applied" in result.stderr,
            f"the unapplied strategy was not reported: {result.stderr!r}")
    require("dom_w_deg" in result.stderr,
            f"the notice does not name the annotation: {result.stderr!r}")

    # The two choices this engine has an exact counterpart for ARE applied, and
    # they change which solution is found first (never which solutions exist).
    def first_solution(text: str):
        with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
            f.write(text)
            path = pathlib.Path(f.name)
        try:
            r = subprocess.run([str(SOLVER), str(path)], text=True,
                               capture_output=True, timeout=20)
        finally:
            path.unlink(missing_ok=True)
        return r

    table = ("array [1..2] of var 1..3: q :: output_array([1..2]);\n"
             "constraint table_int(q, [1,1, 1,2, 2,1, 3,3]);\n"
             "solve{solve} satisfy;\n")
    plain = first_solution(table.format(solve=""))
    hi = first_solution(table.format(
        solve=" :: int_search(q, input_order, indomain_max, complete)"))
    lo = first_solution(table.format(
        solve=" :: int_search(q, input_order, indomain_min, complete)"))
    require("q = array1d(1..2, [1, 1]);" in plain.stdout,
            f"unannotated default order: {plain.stdout}")
    require("q = array1d(1..2, [3, 3]);" in hi.stdout,
            f"indomain_max was not applied: {hi.stdout}")
    require("q = array1d(1..2, [1, 1]);" in lo.stdout,
            f"indomain_min was not applied: {lo.stdout}")
    require("not applied" not in hi.stderr and "not applied" not in lo.stderr,
            f"an applied annotation was reported as unapplied: {hi.stderr!r}")
    # a network of non-linear constraints reaches the same search
    nonlin = ("var 1..6: a :: output_var;\nvar 1..6: b :: output_var;\n"
              "var 1..40: c :: output_var;\nconstraint int_times(a, b, c);\n"
              "constraint int_eq(c, 12);\nsolve{solve} satisfy;\n")
    require("a = 2;" in first_solution(nonlin.format(solve="")).stdout,
            "int_times default order changed")
    require("a = 6;" in first_solution(nonlin.format(
        solve=" :: int_search([a, b], input_order, indomain_max, complete)")).stdout,
        "annotated int_times search was not applied")
    # `seq_search([complete, ...])`: the first element is the whole order, so it
    # is applied exactly; an unsupported first element is still reported.
    for inner, want in (("indomain_max", "[3, 3]"), ("indomain_min", "[1, 1]")):
        r = first_solution(table.format(
            solve=" :: seq_search([int_search(q, input_order, %s, complete)])" % inner))
        require("q = array1d(1..2, %s);" % want in r.stdout,
                f"seq_search first element ({inner}) not applied: {r.stdout}")
        require("not applied" not in r.stderr,
                f"an applied seq_search was reported as unapplied: {r.stderr!r}")
    r = first_solution(table.format(
        solve=" :: seq_search([int_search(q, dom_w_deg, indomain_min, complete)])"))
    require("not applied" in r.stderr,
            f"an unsupported seq_search element was accepted silently: {r.stderr!r}")
    # A hint must never change the enumerated SET -- only its order.  n-queens
    # has a known solution count, so this checks enumeration completeness and
    # hint invariance at once (8 -> 92, 9 -> 352).
    def queens(n: int, ann: str = "") -> str:
        lines = ["array [1..%d] of var 1..%d: q :: output_array([1..%d]);" % (n, n, n),
                 "constraint all_different_int(q);"]
        for i in range(1, n + 1):
            for j in range(i + 1, n + 1):
                lines.append("constraint int_lin_ne([1, -1], [q[%d], q[%d]], %d);"
                             % (i, j, i - j))
                lines.append("constraint int_lin_ne([1, -1], [q[%d], q[%d]], %d);"
                             % (i, j, j - i))
        lines.append("solve%s satisfy;" % ann)
        return "\n".join(lines) + "\n"

    for n, want in ((8, 92), (9, 352)):
        plain = first_solution(queens(n))
        require(plain.stdout.count("----------") == 1,
                f"plain {n}-queens printed {plain.stdout.count('----------')} blocks")
        res = run_all(queens(n))
        require(res.stdout.count("----------") == want and "==========" in res.stdout,
                f"-a {n}-queens: {res.stdout.count('----------')} blocks, want {want}")
        hinted = run_all(queens(n, " :: int_search(q, input_order, indomain_max, complete)"))
        require(hinted.stdout.count("----------") == want,
                f"a hint changed the {n}-queens solution set: "
                f"{hinted.stdout.count('----------')} blocks, want {want}")
        key = lambda out: sorted(ln for ln in out.splitlines() if ln.startswith("q = "))
        require(key(res.stdout) == key(hinted.stdout),
                f"a hint changed WHICH {n}-queens solutions are enumerated")
        require(res.stdout.splitlines()[0] != hinted.stdout.splitlines()[0],
                f"the hint did not reorder the {n}-queens enumeration")

    # `-t` must reach the non-LP lanes: a pigeonhole instance that outruns the
    # deadline has to stop and say UNKNOWN.  Before the SAT lane polled
    # psolve_stop() the flag did nothing there and the process ran until
    # something outside killed it.
    def pigeonhole(pigeons: int, holes: int) -> str:
        lines = ["var bool: x%d_%d :: output_var;" % (i, j)
                 for i in range(1, pigeons + 1) for j in range(1, holes + 1)]
        lines += ["constraint bool_clause([%s], []);"
                  % ", ".join("x%d_%d" % (i, j) for j in range(1, holes + 1))
                  for i in range(1, pigeons + 1)]
        for j in range(1, holes + 1):
            for i in range(1, pigeons + 1):
                for k in range(i + 1, pigeons + 1):
                    lines.append("constraint bool_clause([], [x%d_%d, x%d_%d]);"
                                 % (i, j, k, j))
        lines.append("solve satisfy;")
        return "\n".join(lines) + "\n"

    def budget_run(text: str, *flags: str):
        with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
            f.write(text)
            path = pathlib.Path(f.name)
        try:
            started = time.time()
            r = subprocess.run([str(SOLVER), *flags, str(path)], text=True,
                               capture_output=True, timeout=120)
            return r, time.time() - started
        finally:
            path.unlink(missing_ok=True)

    hard = pigeonhole(11, 10)          # minutes without a budget
    r, elapsed = budget_run(hard, "-t", "200")
    require(r.returncode == 0, f"php -t 200: {r.stderr}")
    require("=====UNKNOWN=====" in r.stdout,
            f"the deadline did not stop the SAT lane: {r.stdout}")
    require("search truncated" in r.stderr,
            f"the deadline stop was not reported: {r.stderr!r}")
    require(elapsed < 60, f"the deadline took {elapsed:.1f}s to fire")
    # -n bounds the SAT lane as well (it used to be ignored there entirely)
    r, elapsed = budget_run(hard, "-n", "100")
    require("=====UNKNOWN=====" in r.stdout and "node limit 100" in r.stderr,
            f"-n did not bound the SAT lane: {r.stdout} {r.stderr!r}")
    require(elapsed < 60, f"the -n budget took {elapsed:.1f}s to fire")
    # ... and the CP lane: a search-heavy n-queens variant under -n 10
    heavy = ["array [1..20] of var 1..20: q :: output_array([1..20]);",
             "constraint all_different_int(q);"]
    for i in range(1, 21):
        for j in range(i + 1, 21):
            heavy.append("constraint int_lin_ne([1, -1], [q[%d], q[%d]], %d);"
                         % (i, j, i - j))
            heavy.append("constraint int_lin_ne([1, 1], [q[%d], q[%d]], %d);"
                         % (i, j, i + j))
    heavy.append("solve satisfy;")
    r, elapsed = budget_run("\n".join(heavy) + "\n", "-n", "10")
    require("=====UNKNOWN=====" in r.stdout and "node limit 10" in r.stderr,
            f"-n did not bound the CP lane: {r.stdout} {r.stderr!r}")
    # a truncated enumeration must not close with ==========
    r = run_all(queens(8))
    require(r.stdout.count("----------") == 92, f"-a 8-queens: {r.stdout.count('----------')}")
    r, _ = budget_run(queens(8), "-a", "-n", "50")
    require(r.stdout.count("----------") < 92, f"-a -n 50 enumerated everything: {r.stdout}")
    require("==========" not in r.stdout,
            f"a truncated enumeration printed the completion marker: {r.stdout}")
    require("search truncated" in r.stderr,
            f"a truncated enumeration was silent: {r.stderr!r}")

    # A strategy this engine cannot express is reported, not silently accepted;
    # so is a variable list it cannot map (a subscripted name).
    for ann in ("dom_w_deg", "occurrence"):
        r = first_solution(table.format(
            solve=" :: int_search(q, %s, indomain_min, complete)" % ann))
        require("q = array1d(1..2, [" in r.stdout, f"{ann}: {r.stdout}")
        require("not applied" in r.stderr, f"{ann} was not reported: {r.stderr!r}")
    r = first_solution(table.format(
        solve=" :: int_search([q[1], q[2]], input_order, indomain_max, complete)"))
    require("q = array1d(1..2, [" in r.stdout, f"subscripted list: {r.stdout}")
    require("not applied" in r.stderr,
            f"a subscripted variable list was accepted silently: {r.stderr!r}")
    # A truncated search prints UNKNOWN like every other honest decline; the CLI
    # has to say which limit did it, or the MIP lane's default node cap (200000)
    # is invisible and the user has no idea that -n lifts it.
    with tempfile.NamedTemporaryFile("w", suffix=".fzn", delete=False) as f:
        f.write("var 0..50: x :: output_var;\nvar 0..50: y :: output_var;\n"
                "var 0.0..0.5: f :: output_var;\n"
                "constraint int_lin_le([3, 7], [x, y], 200);\n"
                "solve maximize 5*x + 4*y + f;\n")
        path = pathlib.Path(f.name)
    try:
        result = subprocess.run([str(SOLVER), "-n", "1", str(path)], text=True,
                                capture_output=True, timeout=10)
    finally:
        path.unlink(missing_ok=True)
    require("=====UNKNOWN=====" in result.stdout, f"node-capped run: {result.stdout}")
    require("search truncated" in result.stderr and "node limit 1" in result.stderr,
            f"the truncation was not reported: {result.stderr!r}")


def main() -> int:
    if not SOLVER.exists():
        print(f"missing solver binary: {SOLVER}", file=sys.stderr)
        return 2
    try:
        test_integer_strict()
        test_array_extrema()
        test_integer_reification_truth_table()
        test_float_linear_subset()
        test_table_and_constant_aliases()
        test_circuit()
        test_set_membership_constants()
        test_constant_arguments()
        test_constant_arguments_are_decided()
        test_constant_float_relations_are_decided()
        test_declaration_indices_and_honest_unknown()
        test_empty_array_declaration()
        test_set_array_elements()
        test_set_card_of_an_array_is_a_sum()
        test_reified_count_and_among()
        test_partition_universe_is_the_union()
        test_canonical_bool_folds()
        test_parameter_matrix_element()
        test_two_dimensional_arrays()
        test_two_dimensional_enumeration_differential()
        test_unknown_always_explains()
        test_all_solutions_and_extended_constraints()
        test_cp_minmax_constant_operands()
        test_fractional_lattice_relations()
        test_cp_gecode_offset()
        test_parameter_values_come_from_the_initialiser()
        test_parameter_array_initialisers()
        test_indexed_array_literals()
        test_element_uses_the_declared_index_set()
        test_cp_variable_element_differential()
        test_cp_allsolutions_reif_clause()
        test_scalar_products()
        test_unreadable_model_is_not_silent()
        test_empty_domain_is_unsatisfiable()
        test_bare_relation_constraint_items()
        test_zero_duration_cumulative()
        test_six_arg_regular()
        test_solve_annotations()
    except AssertionError as exc:
        print(f"FlatZinc semantics test FAILED: {exc}", file=sys.stderr)
        return 1
    print("FlatZinc semantics: strict/reified int + extrema + float + table/circuit subset PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
