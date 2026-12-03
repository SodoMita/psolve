#!/usr/bin/env python3
"""A truncated search must say so, in the right place and with the right reason.

Two ways this can rot, both found while probing the parity work (docs §11.30):

* `-a` enumeration that stops early used to print **no verdict line at all** when
  it had already printed models: the stream just ended on a `----------`, so a
  driver saw a partial set with nothing saying it was partial (`==========` was
  correctly absent, but so was `=====UNKNOWN=====`), while a run that printed
  *nothing* did print UNKNOWN.  The marker is now emitted whenever the
  enumeration is incomplete, on every lane;
* the reason on stderr was wrong for the SAT lane: its `-a` budget path set
  status 2 ("no lane"), so the CLI fell through to the generic "no lane could
  certify a verdict for this model (an unsupported form, or values outside the
  exact range)" -- a *false* diagnosis for a model the lane had just answered
  five times over.  Status 4 ("a search limit truncated the search") is what
  makes the CLI name the limit, and the unverifiable-witness path now says so
  itself instead of borrowing the generic line.

Every case below therefore checks three things on the same run: the verdict
marker on stdout, the *absence* of the completion marker, and that stderr names
a limit rather than an unsupported form.

Usage: FZNSOLVE=./fznsolve python3 tools/fzn_truncation_verify.py
"""
import os
import pathlib
import random
import subprocess
import sys
import tempfile

SOLVER = os.environ.get("FZNSOLVE", "./fznsolve")
UNKNOWN = "=====UNKNOWN====="
COMPLETE = "=========="
BLOCK = "----------"

CASES = []


def case(name, fzn, args, blocks, want_unknown=True):
    """`blocks`: exact count, or a (lo, hi) range."""
    CASES.append((name, fzn, args, blocks, want_unknown))


def run(fzn, args):
    path = pathlib.Path(tempfile.mkstemp(suffix=".fzn")[1])
    path.write_text(fzn)
    try:
        return subprocess.run([str(SOLVER), *args, str(path)],
                              capture_output=True, text=True, timeout=600)
    finally:
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------- models
def parity(k, bval="true"):
    return ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
            "var bool: b :: output_var;\n"
            "constraint bool_xor(xs, b);\n"
            "constraint b = %s;\n"
            "solve satisfy;\n" % (k, k, bval))


def parity_mixed(k):
    """The same parity with an integer companion, so the CP lane answers."""
    return ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
            "var 0..1: c :: output_var;\n"
            "constraint bool_xor(xs, true);\n"
            "constraint c = 1;\n"
            "solve satisfy;\n" % (k, k))


def queens(n):
    lines = ["array [1..%d] of var 1..%d: q :: output_array([1..%d]);" % (n, n, n),
             "constraint all_different_int(q);"]
    for i in range(1, n + 1):
        for j in range(i + 1, n + 1):
            lines.append("constraint int_lin_ne([1, -1], [q[%d], q[%d]], %d);"
                         % (i, j, i - j))
            lines.append("constraint int_lin_ne([1, -1], [q[%d], q[%d]], %d);"
                         % (i, j, j - i))
    lines.append("solve satisfy;")
    return "\n".join(lines) + "\n"


def pigeonhole(pigeons, holes):
    """PHP as pure `bool_clause`: unsatisfiable, and hard for a small budget."""
    lines = ["array [1..%d] of var bool: x :: output_array([1..%d]);"
             % (pigeons * holes, pigeons * holes)]
    def idx(p, h):
        return p * holes + h + 1
    for p in range(pigeons):
        lines.append("constraint bool_clause([%s], []);"
                     % ", ".join("x[%d]" % idx(p, h) for h in range(holes)))
    for h in range(holes):
        for a in range(pigeons):
            for b in range(a + 1, pigeons):
                lines.append("constraint bool_clause([], [x[%d], x[%d]]);"
                             % (idx(a, h), idx(b, h)))
    lines.append("solve satisfy;")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- cases
# The SAT lane's `-a` budget: five models, then the conflict budget stops it.
case("sat_all_nodecap", parity(20), ("-a", "-n", "5"), 5)
# ... and the deadline, which fires after an unpredictable number of models
# (the limit is generous enough that a slow machine still prints some).
case("sat_all_timecap", parity(20), ("-a", "-t", "200"), (1, 10 ** 6))
# The CP lane's `-a` budget, stopped *after* it printed models: the same missing
# marker, so the pin is the same (8-queens has 92 models; -n 500 gets part way).
case("cp_all_nodecap", queens(8), ("-a", "-n", "500"), (1, 91))
# The CP lane now *takes* a mixed parity model (it used to decline it: §11.32),
# so a node cap truncates a stream that has already printed models -- the same
# invariant as queens above, and the reason this used to expect zero blocks.
case("cp_all_mixed_parity", parity_mixed(7), ("-a", "-n", "200"), (1, 64))
def card_objective(n=10, total=5):
    """Many optima under an objective: `sum(x) = 5` maximising `x[1]` puts every
    assignment with `x[1] = 1` on the optimal set (C(n-1, total-1) of them), so a
    node cap stops the *second* phase -- the optimum is proven, the enumeration
    is not.  That stream must also end with a verdict line, or a driver treats a
    partial set of optima as all of them."""
    lines = ["array [1..%d] of var 0..1: x :: output_array([1..%d]);" % (n, n)]
    lines.append("constraint int_lin_eq([%s], [%s], %d);"
                 % (", ".join(["1"] * n),
                    ", ".join("x[%d]" % (i + 1) for i in range(n)), total))
    lines.append("solve maximize x[1];")
    return "\n".join(lines) + "\n"


case("opt_all_partial", card_objective(), ("-a", "-n", "500"), (1, 125))
# Single-solve truncation on both lanes: no model, UNKNOWN, and the limit named.
case("sat_single_nodecap", pigeonhole(6, 5), ("-n", "5"), 0)
case("cp_single_nodecap", queens(20), ("-n", "10"), 0)


def _fuzz_model(kind, rng):
    """One model from a family with a different answering lane and a different
    shape of verdict (many models, few models, UNSAT, many optima)."""
    if kind == "parity":
        n = rng.randint(3, 8)
        return ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
                "var bool: b :: output_var;\nconstraint bool_xor(xs, b);\n"
                "constraint b = %s;\nsolve satisfy;\n"
                % (n, n, rng.choice(["true", "false"])))
    if kind == "mixed":
        n = rng.randint(3, 7)
        return ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
                "var 0..1: c :: output_var;\nconstraint bool_xor(xs, true);\n"
                "constraint c = 1;\nsolve satisfy;\n" % (n, n))
    if kind == "queens":
        n = rng.randint(5, 8)
        lines = ["array [1..%d] of var 1..%d: q :: output_array([1..%d]);"
                 % (n, n, n), "constraint all_different_int(q);"]
        for i in range(1, n + 1):
            for j in range(i + 1, n + 1):
                lines.append("constraint int_lin_ne([1, -1], [q[%d], q[%d]], %d);"
                             % (i, j, i - j))
                lines.append("constraint int_lin_ne([1, -1], [q[%d], q[%d]], %d);"
                             % (i, j, j - i))
        lines.append("solve satisfy;")
        return "\n".join(lines) + "\n"
    if kind == "knapsack":
        n = rng.randint(6, 10)
        w = [rng.randint(1, 6) for _ in range(n)]
        v = [rng.randint(1, 9) for _ in range(n)]
        return ("array [1..%d] of var 0..1: x :: output_array([1..%d]);\n" % (n, n)
                + "constraint int_lin_le([%s], [%s], %d);\n"
                % (",".join(map(str, w)),
                   ", ".join("x[%d]" % (i + 1) for i in range(n)), sum(w) // 2)
                + "solve maximize %s;\n"
                % (" + ".join("%d*x[%d]" % (v[i], i + 1) for i in range(n))))
    if kind == "sets":
        m = rng.randint(2, 4)
        return ("var set of 1..%d: S :: output_var;\nvar 0..%d: k :: output_var;\n"
                "constraint set_card(S, k);\nsolve maximize k;\n" % (m, m))
    if kind == "pigeonhole":
        p, h = rng.randint(3, 5), rng.randint(2, 3)
        if h >= p:
            p = h + 1
        return pigeonhole(p, h)
    raise AssertionError(kind)


MARKERS = ("==========", "=====UNKNOWN=====", "=====UNSATISFIABLE=====")


def fuzz_markers(runs=48, seed=20261215):
    """Every `-a` run ends with exactly one verdict line, and it is the last one.

    This is the invariant 11.30 broke: a partial stream printed no verdict at
    all.  It is checked across five lanes/families and both limit kinds, so a new
    early-exit path in any of them has to answer for it.
    """
    rng = random.Random(seed)
    kinds = ["parity", "mixed", "queens", "knapsack", "sets", "pigeonhole"]
    bad = 0
    for _ in range(runs):
        text = _fuzz_model(rng.choice(kinds), rng)
        if rng.random() < 0.4:
            args = ["-a"]
        elif rng.random() < 0.5:
            args = ["-a", "-n", str(rng.randint(1, 300))]
        else:
            args = ["-a", "-t", str(rng.randint(1, 40))]
        r = run(text, tuple(args))
        marks = [m for m in MARKERS if m in r.stdout]
        tail = r.stdout.rstrip().splitlines()[-1] if r.stdout.strip() else ""
        if len(marks) != 1 or tail != marks[0]:
            bad += 1
            print("fuzz[%s %s] markers=%s tail=%r" % (args, len(marks), marks, tail))
    return bad


def main():
    failures = 0
    for name, fzn, args, blocks_want, want_unknown in CASES:
        r = run(fzn, args)
        problems = []
        if r.returncode != 0:
            problems.append("exit %d (%s)" % (r.returncode,
                                              r.stderr.strip().splitlines()[-1:] or ""))
        got = r.stdout.count(BLOCK)
        if isinstance(blocks_want, tuple):
            if not (blocks_want[0] <= got <= blocks_want[1]):
                problems.append("blocks=%d want %s" % (got, blocks_want))
        elif got != blocks_want:
            problems.append("blocks=%d want=%d" % (got, blocks_want))
        if want_unknown and UNKNOWN not in r.stdout:
            problems.append("no %s after a truncated stream" % UNKNOWN)
        if COMPLETE in r.stdout:
            problems.append("printed the completion marker %s" % COMPLETE)
        if "search truncated" not in r.stderr:
            problems.append("stderr does not name the limit: %r" %
                            r.stderr.strip()[:120])
        if "no lane could certify" in r.stderr:
            problems.append("stderr gives the generic 'no lane' diagnosis: %r" %
                            r.stderr.strip()[:120])
        if problems:
            failures += 1
            print("%-22s WRONG %s" % (name, "; ".join(problems)))
    fuzz_bad = fuzz_markers()
    if fuzz_bad:
        failures += fuzz_bad
    print("fzn_truncation_verify: OK=%d WRONG=%d (cases=%d + 48 fuzzed -a runs)"
          % (len(CASES) + 48 - failures, failures, len(CASES)))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
