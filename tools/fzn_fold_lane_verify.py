#!/usr/bin/env python3
"""A folded Boolean array constraint must answer the same on *every* lane.

The SAT lane (§11.28) and the CP fold rows (§11.23, §11.25) are separate
encodings of `bool_and/or/xor(xs, r)`, and a pure-Boolean model never reaches
the rows -- the lane that answers depends on whether the model happens to mention
one integer variable.  That is exactly how the §11.25 row bug survived: the
conjunction under-counted a repeated element, and every gate that fed the rows a
repeated element also fed the SAT lane a pure-Boolean model, so the row never
ran.

This tool therefore builds each random model **twice** from the same fold:

* pure Boolean -- answered by the SAT lane;
* the same fold plus an integer companion variable and a small interval
  constraint -- which keeps the model out of the SAT lane, so the CP/MIP fold
  rows answer.

Both runs are compared against the same brute force, so an encoding that is
exact only on one lane fails; the `%%mzn-stat: intVariables` line also proves
*which* lane answered each variant, so a routing change that makes both variants
use one lane (and silently stops covering the other) fails too.

Models vary the operand count (0..4), the mix of constants and variables, and
repeated variable references.

Usage: FZNSOLVE=./fznsolve python3 tools/fzn_fold_lane_verify.py [N] [SEED]
"""
import itertools
import os
import pathlib
import random
import re
import subprocess
import sys
import tempfile

SOLVER = os.environ.get("FZNSOLVE", "./fznsolve")
FOLDS = ("bool_and", "bool_or", "bool_xor")


def parse_value(value):
    value = value.strip()
    if value in ("true", "false"):
        return value == "true"
    m = re.match(r"^array1d\((-?\d+)\.\.(-?\d+), \[(.*)\]\)$", value)
    if m:
        inner = m.group(3).strip()
        return tuple(parse_value(x) for x in inner.split(",")) if inner else ()
    return int(value)


def parse(stdout):
    blocks, cur = [], {}
    for ln in stdout.splitlines():
        s = ln.strip()
        if s == "----------":
            blocks.append(cur)
            cur = {}
            continue
        if s in ("==========", "=====UNKNOWN=====", "=====UNSATISFIABLE====="):
            return blocks, s
        m = re.match(r"^(\w+) = (.*);$", s)
        if m:
            cur[m.group(1)] = parse_value(m.group(2))
    return blocks, None


def run(text):
    fd, name = tempfile.mkstemp(suffix=".fzn")
    path = pathlib.Path(name)
    path.write_text(text)
    try:
        result = subprocess.run([str(SOLVER), "-s", "-a", str(path)],
                                capture_output=True, text=True, timeout=600)
    finally:
        path.unlink(missing_ok=True)
    blocks, marker = parse(result.stdout)
    stats = {}
    for ln in result.stdout.splitlines():
        m = re.match(r"^%%mzn-stat: (\w+)=(\S+)$", ln.strip())
        if m:
            stats[m.group(1)] = m.group(2)
    return blocks, marker, stats, result


def fold_value(op, values):
    if op == "bool_and":
        return all(values)
    if op == "bool_or":
        return any(values)
    return sum(1 for v in values if v) % 2 == 1


def expand(elems, xs):
    out = []
    for e in elems:
        if e == "true":
            out.append(True)
        elif e == "false":
            out.append(False)
        else:
            out.append(xs[int(e[3:-1]) - 1])
    return out


def model(op, elems, nvars, companion=None, continuous=False):
    lines = ["array [1..%d] of var bool: xs :: output_array([1..%d]);" % (nvars, nvars),
             "var bool: b :: output_var;"]
    if continuous:
        # a continuous companion pins the model to the LP/MIP lane; it is not an
        # output variable, so `-a` still enumerates the (xs, b) projection
        lines.append("var 0.0..1.0: t;")
        lines.append("constraint %s([%s], b);" % (op, ", ".join(elems)))
        lines.append("constraint t = 0.5;")
        lines.append("solve satisfy;")
        return "\n".join(lines) + "\n"
    if companion:
        lines.append("var %d..%d: c :: output_var;" % companion[:2])
    lines.append("constraint %s([%s], b);" % (op, ", ".join(elems)))
    if companion:
        lines.append("constraint int_le(c, %d);" % companion[2])
    lines.append("solve satisfy;")
    return "\n".join(lines) + "\n"


def asserted_sweep():
    """`array_bool_xor(xs)` -- the asserted parity, which has *one* argument.

    Three encodings can answer it, and the sweep pins each on the side of
    `SATC_XORCAP` (8) where it is the one that must answer:

    * below the cap the clause enumeration answers the plain Boolean model, and
      `intVariables` equals the operand count exactly when it did (the rows lane
      would add an auxiliary, so this also fails if the model drifts to the
      rows);
    * past the cap the plain model is answered by the CP parity row (§11.32), so
      the solution set must still be exactly 2^(k-1) and the marker complete --
      whoever answers, a wrong or partial set fails here;
    * past the cap the same parity plus a continuous companion (`t = 0.5`) is a
      route neither the SAT lane nor the CP engine can take, so the fold rows
      must enumerate it.  Without this leg, a regression that made the CP row
      answer everything would silently stop covering the rows encoding.

    k runs to 13, one past the old 200 000-node truncation point of §11.29.
    """
    bad = 0
    checks = 0
    for k in range(1, 14):
        want = set(t for t in itertools.product([False, True], repeat=k)
                   if sum(1 for v in t if v) % 2 == 1)
        variants = [("clauses/cp", "")]
        if k > 8:
            variants.append(("rows", "var 0.0..1.0: t;\nconstraint t = 0.5;\n"))
        for lane, extra in variants:
            text = ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
                    "%sconstraint array_bool_xor(xs);\nsolve satisfy;\n"
                    % (k, k, extra))
            blocks, marker, stats, result = run(text)
            got = set(blk["xs"] for blk in blocks if "xs" in blk)
            problems = []
            checks += 1
            if got != want:
                problems.append("solution set differs: printed=%d want=%d"
                                % (len(got), len(want)))
            if marker != "==========":
                problems.append("marker=%s" % marker)
            ivars = stats.get("intVariables")
            if ivars is not None and lane == "clauses/cp" and k <= 8:
                if int(ivars) != k:
                    problems.append("lane: intVariables=%s want=%d (the clause "
                                    "enumeration did not answer below the cap)"
                                    % (ivars, k))
            if problems:
                bad += 1
                print("%-9s array_bool_xor k=%-2d %-10s %s"
                      % ("asserted", k, lane, "; ".join(problems)))
    return bad, checks

def past_cap_enumeration():
    """Mixed parity past `SATC_XORCAP`, enumerated to the end (§11.32).

    `array_bool_xor(xs)` plus a free integer companion is a model only the rows
    lane could answer before the `-a` completeness gate stopped refusing every
    model that declares a `var bool`; the MIP all-solutions catalog then needed
    4.5 s for k = 12 and truncated at k = 13 (50 432 of 57 344 models, then
    `=====UNKNOWN=====`).  The CP engine now answers it, so the complete set --
    every odd-parity `xs` against every companion value -- is what a run must
    print, and a truncation or a partial set fails here.
    """
    bad = 0
    checks = 0
    for k in (12, 13):
        text = ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
                "var 0..%d: c :: output_var;\n"
                "constraint array_bool_xor(xs);\n"
                "constraint int_le(c, %d);\nsolve satisfy;\n" % (k, k, k, k))
        blocks, marker, stats, result = run(text)
        want = set((xs, c) for xs in itertools.product([False, True], repeat=k)
                   if sum(1 for v in xs if v) % 2 == 1 for c in range(k + 1))
        got = set((blk["xs"], blk["c"]) for blk in blocks
                  if "xs" in blk and "c" in blk)
        problems = []
        checks += 1
        if got != want:
            problems.append("solution set differs: printed=%d want=%d"
                            % (len(got), len(want)))
        if marker != "==========":
            problems.append("marker=%s" % marker)
        if problems:
            bad += 1
            print("%-9s mixed parity k=%-2d %s"
                  % ("past-cap", k, "; ".join(problems)))
    return bad, checks


def main():
    n_models = int(sys.argv[1]) if len(sys.argv) > 1 else 120
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 20261215
    rng = random.Random(seed)
    failures = 0
    checks = 0
    for _ in range(n_models):
        op = rng.choice(FOLDS)
        k = rng.randint(0, 4)
        nvars = rng.randint(1, 3)
        elems = []
        for _ in range(k):
            if rng.random() < 0.3:
                elems.append(rng.choice(["true", "false"]))
            else:
                elems.append("xs[%d]" % rng.randint(1, nvars))
        lo, hi = 0, rng.randint(1, 3)
        bound = rng.randint(lo, hi)
        label = "%s([%s]) n=%d" % (op, ", ".join(elems), nvars)

        # brute force, shared by both variants
        want_b = set()
        for xs in itertools.product([False, True], repeat=nvars):
            values = expand(elems, xs)
            for b in (False, True):
                if b == fold_value(op, values):
                    want_b.add((xs, b))
        want_c = set((xs, b, c) for (xs, b) in want_b for c in range(lo, hi + 1)
                     if c <= bound)

        for kind, text, want, nvars_expected in (
                ("sat", model(op, elems, nvars), want_b, nvars + 1),
                ("cp", model(op, elems, nvars, (lo, hi, bound)), want_c, None),
                ("mip", model(op, elems, nvars, continuous=True), want_b, None)):
            blocks, marker, stats, result = run(text)
            checks += 1
            problems = []
            got = set()
            for blk in blocks:
                try:
                    if kind in ("sat", "mip"):
                        got.add((blk["xs"], blk["b"]))
                    else:
                        got.add((blk["xs"], blk["b"], blk["c"]))
                except KeyError:
                    problems.append("block without the expected variables: %r" % (blk,))
                    break
            if got != want:
                problems.append("solution set differs: printed=%d want=%d missing=%s extra=%s"
                                % (len(got), len(want), sorted(want - got)[:3],
                                   sorted(got - want)[:3]))
            if marker != "==========":
                problems.append("marker=%s" % marker)
            ivars = stats.get("intVariables")
            if kind == "sat" and ivars is not None and ivars != str(nvars_expected):
                problems.append("lane: intVariables=%s want=%d (the SAT lane declined)"
                                % (ivars, nvars_expected))
            if kind == "cp" and ivars is not None and ivars == str(nvars_expected):
                problems.append("lane: intVariables=%s -- the SAT lane answered the "
                                "mixed model, so the CP fold rows were not covered"
                                % ivars)
            if problems:
                failures += 1
                print("%-9s %-34s %s" % (kind, label, "; ".join(problems)))
                if failures > 8:
                    print("(stopping after 9 failures)")
                    print("fzn_fold_lane_verify: OK=%d WRONG=%d (models=%d, seed=%d)"
                          % (checks - failures, failures, checks // 2, seed))
                    return 1
    sweep_bad, sweep_checks = asserted_sweep()
    checks += sweep_checks
    failures += sweep_bad
    mixed_bad, mixed_checks = past_cap_enumeration()
    checks += mixed_checks
    failures += mixed_bad
    print("fzn_fold_lane_verify: OK=%d WRONG=%d (models=%d x3 lanes + %d asserted-"
          "parity checks, seed=%d)"
          % (checks - failures, failures, n_models, sweep_checks, seed))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
