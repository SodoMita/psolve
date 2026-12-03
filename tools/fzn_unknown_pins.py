#!/usr/bin/env python3
"""Honest-verdict pins for FlatZinc features this bridge does NOT implement.

Why this exists: "unhandled" is only honest if it is *stable*.  Two ways it can
rot silently, and both were real defects found by the 2026-11-29 gap audit:

  * a recogniser that matches a name it does not understand -- the CP heuristic
    in `csp_try_alldiff` matched `all_different` as a *substring*, so
    `fzn_all_different_set` (a set constraint) was read as an integer
    all_different and the model was answered SAT with a fabricated witness;
  * a prefix catch-all -- `strncmp(p,"ortools_array_",…) && strstr(p,"_element")`
    swallowed `ortools_array_var_set_element` and encoded it as an integer
    element over `var set of int` arguments.

A correct implementation answers these `=====UNKNOWN=====`, prints no solution
block, and never exits without a verdict (the reader used to reject
`var set of 1..4: S` outright and exit 1 with *no* status line at all, which a
MiniZinc driver cannot distinguish from a crash).

Every case below is therefore also a parser test: a model that cannot be
represented must still produce a verdict line.

Usage: fzn_unknown_pins.py [-v]        (FZNSOLVE=/path/to/fznsolve to override)
"""
import os
import subprocess
import sys
import tempfile

FZ = os.environ.get("FZNSOLVE", "./fznsolve")
UNKNOWN = "=====UNKNOWN====="
COMPLETE = "=========="
UNSAT = "=====UNSATISFIABLE====="
BLOCK = "----------"


def run_fzn(text, *options, timeout=90):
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


# ---------------------------------------------------------------------------
# Cases: (label, FlatZinc text, expected verdict)
#   "UNKNOWN" -- unsupported feature, must be declined honestly
#   "SAT"     -- supported feature, control that the harness can tell them apart
#   "UNSAT"   -- supported model with no solution (no block, UNSATISFIABLE line)
# ---------------------------------------------------------------------------
def _set_decl(cons):
    return ("var set of 1..4: S :: output_var;\n"
            f"constraint {cons};\n"
            "solve satisfy;\n")


def _int_pair(cons):
    return ("var 1..3: a :: output_var;\n"
            "var 1..3: b :: output_var;\n"
            f"constraint {cons};\n"
            "solve satisfy;\n")


def _float_pair(cons):
    return ("var 0.5..0.9: x :: output_var;\n"
            "var 0.0..1.0: y :: output_var;\n"
            f"constraint {cons};\n"
            "solve satisfy;\n")


CASES = [
    # ---- optional variables: not representable, and not a read error ------
    # `var opt` used to abort the read (exit 1, no verdict line), which a MiniZinc
    # driver cannot tell from a crash; the model now declines with a reason.  The
    # absent value has no integer encoding in any lane here, so no verdict is
    # defensible -- unlike an empty domain, which *is* a verdict (UNSATISFIABLE,
    # pinned in tools/fzn_semantics_test.py).
    ("opt_var", "var opt 0..3: x :: output_var;\nsolve satisfy;\n", "UNKNOWN"),
    ("opt_var_in_array",
     "array [1..2] of var opt 0..3: x :: output_array([1..2]);\nsolve satisfy;\n",
     "UNKNOWN"),
    ("opt_parameter", "opt int: p = 3;\nvar 0..3: x :: output_var;\nsolve satisfy;\n",
     "UNKNOWN"),
    # ---- set variables: supported (see tools/fzn_set_verify.py) ----------
    ("set_var_card", _set_decl("set_card(S, 2)"), "SAT"),
    ("set_var_in", _set_decl("set_in(1, S)"), "SAT"),
    ("set_array_decl",
     "array [1..2] of var set of 1..4: S :: output_array([1..2]);\n"
     "constraint fzn_all_disjoint(S);\nsolve satisfy;\n", "SAT"),
    ("set_var_card_unsat", _set_decl("set_card(S, 9)"), "UNSAT"),
    # ---- set predicates called with the wrong argument types still decline
    # (an int where a set belongs must never be read as a membership bit) --
    ("fzn_all_different_set", _int_pair("fzn_all_different_set([a, b])"), "UNKNOWN"),
    ("fzn_all_equal_set", _int_pair("fzn_all_equal_set([a, b])"), "UNKNOWN"),
    ("fzn_all_disjoint", _int_pair("fzn_all_disjoint([a, b])"), "UNKNOWN"),
    ("fzn_disjoint", _int_pair("fzn_disjoint(a, b)"), "UNKNOWN"),
    ("fzn_partition_set", _int_pair("fzn_partition_set([a, b], 1..3)"), "UNKNOWN"),
    ("int_set_channel", _int_pair("int_set_channel([a], [b])"), "UNKNOWN"),
    ("element_set", _int_pair("element_set(a, [1, 2], b)"), "UNKNOWN"),
    ("array_set_element", _int_pair("array_set_element(a, [1, 2], b)"), "UNKNOWN"),
    ("array_var_set_element", _int_pair("array_var_set_element(a, [1, 2], b)"), "UNKNOWN"),
    ("array_var_set_element_nonshifted",
     _int_pair("array_var_set_element_nonshifted(a, [1, 2], b)"), "UNKNOWN"),
    ("ortools_array_var_set_element",
     _int_pair("ortools_array_var_set_element(a, 1..2, [1, 2], b)"), "UNKNOWN"),
    # ---- 2-D element (docs/MINIZINC_ANALYSIS.md §10.6): the integer form is
    # implemented through one selector per cell, the set form is not -- a 2-D
    # array of sets is refused at declaration time, so it must stay UNKNOWN.
    ("array_var_int_element2d_nonshifted",
     "var 0..1: i :: output_var;\nvar 2..3: j :: output_var;\n"
     "var 0..2: v :: output_var;\n"
     "constraint array_var_int_element2d_nonshifted(i, j, "
     "array2d(0,1,2,3,[1, 2, 0, 1]), v);\nsolve satisfy;\n", "SAT"),
    ("array_var_set_element2d_nonshifted",
     "array [1..2, 1..2] of var set of 1..2: S :: output_array([1..2, 1..2]);\n"
     "var 1..2: i :: output_var;\nvar 1..2: j :: output_var;\n"
     "var set of 1..2: T :: output_var;\n"
     "constraint array_var_set_element2d_nonshifted(i, j, S, T);\n"
     "solve satisfy;\n", "UNKNOWN"),
    # float_dom is exact but continuous, so it cannot be pinned here: `-a`
    # over a real variable has infinitely many solutions and must decline.
    # It is covered by tools/fzn_builtin_audit.py (implemented) instead.
    # ---- float functions a linear row cannot state exactly ----------------
    ("float_sin", _float_pair("float_sin(x, y)"), "UNKNOWN"),
    ("float_exp", _float_pair("float_exp(x, y)"), "UNKNOWN"),
    ("float_ln", _float_pair("float_ln(x, y)"), "UNKNOWN"),
    ("float_pow",
     "var 0.5..0.9: x :: output_var;\nvar 2.0..2.0: p :: output_var;\n"
     "var 0.0..1.0: y :: output_var;\nconstraint float_pow(x, p, y);\n"
     "solve satisfy;\n", "UNKNOWN"),
    ("float_floor",
     "var 0.5..0.9: x :: output_var;\nvar 0..1: y :: output_var;\n"
     "constraint float_floor(x, y);\nsolve satisfy;\n", "UNKNOWN"),
    ("float_ceil",
     "var 0.5..0.9: x :: output_var;\nvar 0..1: y :: output_var;\n"
     "constraint float_ceil(x, y);\nsolve satisfy;\n", "UNKNOWN"),
    ("float_round",
     "var 0.5..0.9: x :: output_var;\nvar 0..1: y :: output_var;\n"
     "constraint float_round(x, y);\nsolve satisfy;\n", "UNKNOWN"),
    ("float2int",
     "var 0.5..0.9: x :: output_var;\nvar 0..1: y :: output_var;\n"
     "constraint float2int(x, y);\nsolve satisfy;\n", "UNKNOWN"),
    # the strict half of a reified float comparison cannot be a MIP row
    ("float_lt_reif",
     "var 0.0..1.0: x :: output_var;\nvar 0.0..1.0: y :: output_var;\n"
     "var bool: b :: output_var;\nconstraint float_lt_reif(x, y, b);\n"
     "solve satisfy;\n", "UNKNOWN"),
    ("float_ne",
     "var 0.0..1.0: x :: output_var;\nvar 0.0..1.0: y :: output_var;\n"
     "constraint float_ne(x, y);\nsolve satisfy;\n", "UNKNOWN"),
    # ---- version-dependent integer division semantics --------------------
    ("mzn_div", _int_pair("mzn_div(a, b, 1)"), "UNKNOWN"),
    ("mzn_mod", _int_pair("mzn_mod(a, b, 1)"), "UNKNOWN"),
    ("mzn_max", _int_pair("mzn_max(a, b, 1)"), "UNKNOWN"),
    ("mzn_min", _int_pair("mzn_min(a, b, 1)"), "UNKNOWN"),
    # ---- controls: the same harness must see a *supported* answer --------
    ("ctl_all_different_int", _int_pair("fzn_all_different_int([a, b])"), "SAT"),
    ("ctl_set_in_par", "var 1..3: x :: output_var;\n"
                       "constraint set_in(x, 1..2);\nsolve satisfy;\n", "SAT"),
    ("ctl_diffn_k",
     "var 0..1: a0 :: output_var;\nvar 0..1: a1 :: output_var;\n"
     "var 0..1: b0 :: output_var;\nvar 0..1: b1 :: output_var;\n"
     "constraint fzn_diffn_k(array2d(1,2,1,2,[a0,a1,b0,b1]),"
     " array2d(1,2,1,2,[1,1,1,1]));\nsolve satisfy;\n", "SAT"),
    # ---- products: a constant factor is linear and solved (see
    # tools/fzn_semantics_test.py); a product of two variables is nonlinear and
    # has to be declined honestly.  The lexer used to reject `*` outright, so
    # this model failed the whole read -- exit 1, no verdict, no message.
    # ---- integer data the reader cannot hold: every number is a double, so a
    # literal beyond 2^53 has already been rounded before any lane sees it.  The
    # double MIP lane used to answer the model below with the ROUNDED witness
    # (x = 9007199254740992, which violates the row it printed a checkmark for).
    # No lane can be right about this data, so the honest answer is UNKNOWN.
    ("inexact_int_above_2_53",
     "var 9007199254740992..9007199254740993: x :: output_var;\n"
     "var 1..1: y :: output_var;\n"
     "constraint int_lin_eq([9007199254740993, -1], [y, x], 0);\n"
     "solve satisfy;\n", "UNKNOWN"),
    ("nonlinear_product",
     "array [1..2] of var 1..3: q :: output_array([1..2]);\n"
     "constraint int_eq(q[1]*q[2], 4);\nsolve satisfy;\n", "UNKNOWN"),
    # ---- a canonical parity inside a *mixed* model (docs §11.29) -----------
    # An all-Boolean model answers this on the SAT lane in 0.1 s (11.28); the
    # integer companion keeps this one out of that lane.  The CP engine enumerates
    # its 8192 parity models since §11.32, so `-n 2000` stops it part way: the pin
    # is that the partial stream ends in UNKNOWN (no `==========`, and stderr
    # naming the limit) instead of being rounded up into a complete verdict.
    ("parity_mixed_14_nodecap",
     "array [1..14] of var bool: xs :: output_array([1..14]);\n"
     "var 0..1: k :: output_var;\n"
     "constraint bool_xor(xs, true);\n"
     "constraint k = 1;\n"
     "solve satisfy;\n",
     "UNKNOWN", {"opts": ("-n", "2000"), "modes": ("all",)}),
]


def classify(out, expect, mode="single", stderr=""):
    """Returns (ok, reason) for one run of `out` against the expected verdict.

    An UNKNOWN never travels with `==========` or `=====UNSATISFIABLE=====`: those
    claim a proof.  Blocks are different since §11.30 -- a `-a` enumeration stopped
    by a node/time limit prints the models it genuinely found and then UNKNOWN, and
    that is the honest partial stream (`tools/fzn_truncation_verify.py`).  So blocks
    next to UNKNOWN are accepted exactly when the run was an enumeration and stderr
    names the limit it hit; a model that could not be *encoded* must still print
    none, and a single-solve UNKNOWN must print none either.
    """
    blocks = out.count(BLOCK)
    has_unknown = UNKNOWN in out
    has_complete = COMPLETE in out
    has_unsat = UNSAT in out
    partial_ok = mode == "all" and has_unknown and "search truncated" in stderr
    if has_unknown and (has_complete or has_unsat):
        return False, "UNKNOWN printed together with a completion/UNSAT verdict"
    if blocks and has_unknown and not partial_ok:
        return False, "UNKNOWN printed together with a solution block"
    if expect == "SAT":
        if has_unknown or has_unsat:
            return False, "declined but the feature is supported"
        if blocks == 0:
            return False, "no solution block printed"
        return True, ""
    if expect == "UNSAT":
        if has_unknown:
            return False, "declined but the model is a supported UNSAT"
        if blocks:
            return False, f"printed {blocks} solution block(s) for an UNSAT model"
        if not has_unsat:
            return False, "no UNSATISFIABLE line printed"
        return True, ""
    if blocks and not partial_ok:
        return False, f"printed {blocks} solution block(s) for an unsupported feature"
    if has_complete or has_unsat:
        return False, "claimed a verdict other than UNKNOWN"
    if not has_unknown:
        return False, "printed no verdict at all"
    return True, ""


def main():
    verbose = "-v" in sys.argv[1:]
    ok = wrong = 0
    for entry in CASES:
        # A case may carry a 4th field restricting it: {"opts": ("-n", "2000"),
        # "modes": ("all",)}.  Used by the pins whose single-solve answer is
        # cheap while only the enumeration has to decline.
        label, text, expect = entry[0], entry[1], entry[2]
        spec = entry[3] if len(entry) > 3 else {}
        extra = spec.get("opts", ())
        for opts, mode in (((), "single"), (("-a",), "all")):
            if spec.get("modes") and mode not in spec["modes"]:
                continue
            proc = run_fzn(text, *opts, *extra)
            if proc is None:
                print(f"[{label}.{mode}] timeout -> WRONG")
                wrong += 1
                continue
            if proc.returncode != 0:
                tail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "(no stderr)"
                print(f"[{label}.{mode}] exit {proc.returncode} with no verdict "
                      f"({tail}) -> WRONG")
                wrong += 1
                continue
            good, why = classify(proc.stdout, expect, mode, proc.stderr)
            if good:
                ok += 1
                if verbose:
                    print(f"[{label}.{mode}] ok")
            else:
                print(f"[{label}.{mode}] {why} -> WRONG")
                if verbose:
                    print(proc.stdout)
                wrong += 1
    print(f"fzn_unknown_pins: OK={ok} WRONG={wrong} (cases={len(CASES)})")
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
