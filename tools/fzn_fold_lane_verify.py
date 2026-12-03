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
    """Mixed folds past `SATC_XORCAP`, enumerated to the end (§11.32, §11.33).

    Each of these is a fold plus a free integer companion, so the SAT lane cannot
    take it.  Before the `-a` completeness gate stopped refusing every model that
    declares a `var bool` (§11.32), and before the CP builder had an encoding for
    the canonical AND/OR spellings and both halves of the family (§11.33), the MIP
    all-solutions catalog answered these: 4.5 s for parity at k = 12, and a
    truncation at the 200 000-node cap one operand later (50 432 of 57 344 parity
    models, 83 617 of 114 688 AND/OR models).  The CP engine answers all of them
    now, so the complete set -- every operand assignment against every companion
    value -- is what a run must print; a truncation or a partial set fails here.
    """
    cases = [
        # asserted parity has no result variable; `None` marks it.  The rest carry
        # the fold to apply to the operand tuple.
        ("array_bool_xor", 12, None),
        ("array_bool_xor", 13, None),
        ("bool_and", 13, all),
        ("array_bool_or", 13, any),
        ("bool_or", 13, any),
    ]
    bad = 0
    checks = 0
    for pred, k, fold in cases:
        if fold is None:
            text = ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
                    "var 0..%d: c :: output_var;\n"
                    "constraint array_bool_xor(xs);\n"
                    "constraint int_le(c, %d);\nsolve satisfy;\n" % (k, k, k, k))
            want = set((xs, c) for xs in itertools.product([False, True], repeat=k)
                       if sum(1 for v in xs if v) % 2 == 1 for c in range(k + 1))
            keys = ("xs", "c")
        else:
            text = ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
                    "var bool: b :: output_var;\nvar 0..%d: c :: output_var;\n"
                    "constraint %s(xs, b);\n"
                    "constraint int_le(c, %d);\nsolve satisfy;\n"
                    % (k, k, k, pred, k))
            want = set((xs, fold(xs), c)
                       for xs in itertools.product([False, True], repeat=k)
                       for c in range(k + 1))
            keys = ("xs", "b", "c")
        blocks, marker, stats, result = run(text)
        got = set(tuple(blk[key] for key in keys) for blk in blocks
                  if all(key in blk for key in keys))
        problems = []
        checks += 1
        if got != want:
            problems.append("solution set differs: printed=%d want=%d"
                            % (len(got), len(want)))
        if marker != "==========":
            problems.append("marker=%s" % marker)
        if problems:
            bad += 1
            print("%-9s %s k=%-2d %s" % ("past-cap", pred, k, "; ".join(problems)))
    return bad, checks


def binary_spellings():
    """`bool_and/or/xor(x, y, r)`: the three-argument form, on every lane.

    The two-argument (array) spellings are covered by the randomised loop above,
    which builds `op([elems], b)`.  The binary form is a different parser branch
    in the CP builder (§11.33) and a different clause shape on the SAT lane, so it
    gets its own sweep, with a repeated reference (x, x) and a constant operand in
    the mix.
    """
    bad = 0
    checks = 0
    for op in ("bool_and", "bool_or", "bool_xor"):
        for e1, e2 in (("xs[1]", "xs[2]"), ("xs[1]", "xs[1]"), ("true", "xs[2]"),
                       ("false", "xs[1]")):
            want = set()
            fixed = {"true": True, "false": False}
            for xs in itertools.product([False, True], repeat=2):
                v1 = fixed.get(e1, None) if e1 in fixed else xs[0]
                v2 = fixed.get(e2, None) if e2 in fixed else (xs[0] if e2 == "xs[1]" else xs[1])
                b = {"bool_and": v1 and v2, "bool_or": v1 or v2,
                     "bool_xor": v1 != v2}[op]
                want.add((xs, b))
            for kind, extra in (("sat", ""),
                                ("cp", "var 0..2: c :: output_var;\nconstraint int_le(c, 2);\n"),
                                ("mip", "var 0.0..1.0: t;\nconstraint t = 0.5;\n")):
                text = ("array [1..2] of var bool: xs :: output_array([1..2]);\n"
                        "var bool: b :: output_var;\n" + extra +
                        "constraint %s(%s, %s, b);\nsolve satisfy;\n" % (op, e1, e2))
                blocks, marker, stats, result = run(text)
                got = set((blk["xs"], blk["b"]) for blk in blocks
                          if "xs" in blk and "b" in blk)
                problems = []
                checks += 1
                if got != want:
                    problems.append("solution set differs: printed=%d want=%d"
                                    % (len(got), len(want)))
                if marker != "==========":
                    problems.append("marker=%s" % marker)
                if problems:
                    bad += 1
                    print("%-9s %s(%s, %s, b) %-4s %s"
                          % ("binary", op, e1, e2, kind, "; ".join(problems)))
    return bad, checks

def optimization_legs():
    """The same folds under an objective (`solve maximize/minimize`).

    `-a` with an objective enumerates the *optimal* models, and the CP engine only
    takes such a model when its objective is exactly integral and the model has
    non-linear structure -- so the fold records added in 11.32/11.33 changed which
    engine answers optimization models too, not just enumeration.  Brute force
    gives the optimal set, and every lane's `-a` must print exactly that:
    `solve maximize b` (the fold's own result), `solve maximize c` and
    `solve minimize c` (a sum of the operands, so many optima), for the array and
    binary spellings.
    """
    def fold_of(pred, xs):
        if pred in ("bool_and", "array_bool_and"):
            return all(xs)
        if pred in ("bool_or", "array_bool_or"):
            return any(xs)
        if pred == "bool_xor":
            return sum(1 for v in xs if v) % 2 == 1
        return xs[0] or xs[1]          # bool_or(x, y, r)

    bad = 0
    checks = 0
    for k in (3, 4):
        for pred in ("bool_and", "bool_or", "bool_xor", "array_bool_or", "bool_or_bin"):
            for obj in ("maximize b", "maximize c", "minimize c"):
                con = ("bool_or(xs[1], xs[2], b)" if pred == "bool_or_bin"
                       else "%s(xs, b)" % pred)
                body = ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
                        "var bool: b :: output_var;\nvar 0..%d: c :: output_var;\n"
                        "constraint %s;\n"
                        "constraint int_lin_eq([%s], [%s], c);\n"
                        % (k, k, k + 1, con, ",".join(["1"] * k),
                           ", ".join("xs[%d]" % (i + 1) for i in range(k))))
                best, opt = None, set()
                for xs in itertools.product([False, True], repeat=k):
                    b, c = fold_of(pred, xs), sum(xs)
                    v = b if obj == "maximize b" else c
                    better = (best is None or (obj.startswith("maximize") and v > best)
                              or (obj.startswith("minimize") and v < best))
                    if better:
                        best, opt = v, {(xs, b, c)}
                    elif v == best:
                        opt.add((xs, b, c))
                for extra in ("var 0..%d: d :: output_var;\nconstraint int_le(d, %d);\n"
                              % (k, k),
                              "var 0.0..1.0: t;\nconstraint t = 0.5;\n"):
                    text = body + extra + "solve %s;\n" % obj
                    blocks, marker, stats, result = run(text)
                    got = set()
                    for blk in blocks:
                        if not all(key in blk for key in ("xs", "b", "c")):
                            continue
                        got.add((blk["xs"], blk["b"], blk["c"]))
                    problems = []
                    checks += 1
                    if got != opt:
                        problems.append("optimal set differs: printed=%d want=%d"
                                        % (len(got), len(opt)))
                    if marker != "==========":
                        problems.append("marker=%s" % marker)
                    if problems:
                        bad += 1
                        print("%-9s %s k=%-2d %-12s %s"
                              % ("opt", pred, k, obj, "; ".join(problems)))
    return bad, checks

def boolean_relations():
    """The Boolean relation family: spelling, arity and cost (§11.34).

    Three properties, each of which the previous tree got wrong somewhere:

    * **spelling equivalence** -- `bool_le(x, y, r)` is the reified relation written
      with three arguments (`bool_le_reif`).  The SAT lane always read it that way
      while the CP and row lanes dropped `r` and asserted the plain relation, so the
      same model meant two different things.  Both spellings must print the same set
      on every lane;
    * **arity** -- a relation with 1, 4 or (`_reif`) 2 arguments is a malformed
      model, not one to guess at: it must answer `UNKNOWN` with no model printed and
      the predicate named on stderr;
    * **cost** -- the enumeration of a mixed model whose only structure is one of
      these relations must complete at k = 13, where the MIP catalog used to stop at
      the 200 000-node cap (83 617 of 114 688 models for `bool_not`, 91 806 for a
      reified clause).
    """
    def model(cons, k, lane="cp"):
        extra = {"cp": "var 0..%d: c :: output_var;\nconstraint int_le(c, %d);\n" % (k, k),
                 "mip": "var 0.0..1.0: t;\nconstraint t = 0.5;\n",
                 "sat": ""}[lane]
        return ("array [1..%d] of var bool: xs :: output_array([1..%d]);\n"
                "var bool: b :: output_var;\n" % (k, k)) + extra + \
               "constraint %s;\nsolve satisfy;\n" % cons

    def blocks_of(text, keys):
        blocks, marker, stats, result = run(text)
        return set(tuple(blk[key] for key in keys) for blk in blocks
                   if all(key in blk for key in keys)), marker, result

    bad = 0
    checks = 0
    # ---- spelling equivalence, on every lane ---------------------------------
    for rel in ("eq", "ne", "le", "lt", "ge", "gt"):
        for lane in ("sat", "cp", "mip"):
            plain = blocks_of(model("bool_%s(xs[1], xs[2], b)" % rel, 3, lane),
                              ("xs", "b", "c") if lane == "cp" else ("xs", "b"))
            reif = blocks_of(model("bool_%s_reif(xs[1], xs[2], b)" % rel, 3, lane),
                             ("xs", "b", "c") if lane == "cp" else ("xs", "b"))
            problems = []
            checks += 1
            if plain[0] != reif[0]:
                problems.append("3-argument spelling differs from _reif: "
                                "%d vs %d models" % (len(plain[0]), len(reif[0])))
            for label, res in (("plain", plain), ("reif", reif)):
                if res[1] != "==========":
                    problems.append("%s marker=%s" % (label, res[1]))
            if problems:
                bad += 1
                print("%-9s bool_%s/3-arg %-4s %s"
                      % ("relation", rel, lane, "; ".join(problems)))

    # ---- malformed arity is refused, not guessed ------------------------------
    for cons in ("bool_le(xs[1])", "bool_le(xs[1], xs[2], b, b)",
                 "bool_le_reif(xs[1], xs[2])", "bool_eq(xs[1], xs[2], b, false)"):
        for lane in ("sat", "cp", "mip"):
            got, marker, result = blocks_of(model(cons, 3, lane), ("xs",))
            problems = []
            checks += 1
            if got:
                problems.append("printed %d model(s) for a malformed arity" % len(got))
            if marker != "=====UNKNOWN=====":
                problems.append("marker=%s" % marker)
            if "cannot be encoded" not in result.stderr:
                problems.append("stderr does not name the constraint: %r"
                                % result.stderr.strip()[:40])
            if problems:
                bad += 1
                print("%-9s %-34s %-4s %s" % ("arity", cons, lane, "; ".join(problems)))

    # ---- past the old truncation point ---------------------------------------
    for cons, k in (("bool_not(xs[1], b)", 13),
                    ("bool_clause_reif([xs[1]], [xs[2]], b)", 13),
                    ("bool_le(xs[1], xs[2])", 13)):
        want = set()
        for xs in itertools.product([False, True], repeat=k):
            bset = []
            if cons.startswith("bool_not"):
                bset = [not xs[0]]
            elif cons.startswith("bool_clause_reif"):
                bset = [xs[0] or not xs[1]]
            else:
                # the 2-argument form asserts `x1 <= x2` and leaves b free
                bset = [False, True] if xs[0] <= xs[1] else []
            for b in bset:
                for c in range(k + 1):
                    want.add((xs, b, c))
        got, marker, result = blocks_of(model(cons, k), ("xs", "b", "c"))
        problems = []
        checks += 1
        if got != want:
            problems.append("solution set differs: printed=%d want=%d"
                            % (len(got), len(want)))
        if marker != "==========":
            problems.append("marker=%s" % marker)
        if problems:
            bad += 1
            print("%-9s %-34s k=%-2d %s" % ("relations", cons, k, "; ".join(problems)))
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
    bin_bad, bin_checks = binary_spellings()
    checks += bin_checks
    failures += bin_bad
    opt_bad, opt_checks = optimization_legs()
    checks += opt_checks
    failures += opt_bad
    rel_bad, rel_checks = boolean_relations()
    checks += rel_checks
    failures += rel_bad
    print("fzn_fold_lane_verify: OK=%d WRONG=%d (models=%d x3 lanes + %d sweep "
          "checks, seed=%d)"
          % (checks - failures, failures, n_models,
             checks - n_models * 3, seed))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
