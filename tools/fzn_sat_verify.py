#!/usr/bin/env python3
"""Gate the pure-Boolean lane: `bool_clause` and connective models must be
decided exactly.

`fznsolve` routes pure Boolean models to the CDCL core (src/sat.c) by encoding
each constraint to CNF; this gate checks that routing against oracles that
share no code with it:

  * exhaustive truth tables for small instances (verdict *and* witness),
  * pigeonhole, unsatisfiable by counting, for sizes brute force cannot reach,
  * satisfiable pigeonhole, where every model must be a permutation,
  * random connectives (bool_eq/ne/le/lt/ge/gt and their _reif forms,
    bool_not/and/or/xor, array_bool_and/or/xor, bool_clause_reif, and the
    bool_lin_*/int_lin_* rows) mixed into one formula and evaluated against a
    truth table,
  * `-a` enumeration through the CDCL lane: the enumerated set must equal the
    brute-force set (or the combinatorial/pigeonhole oracle), each model must be
    printed exactly once, and the lane marker must show CDCL did the work, so
    the printed solution set cannot depend on which lane answered,
  * a cross-lane differential: the same model with a dummy non-Boolean
    declaration (which the CDCL lane declines) must enumerate the same solution
    set on the CP engine -- a reference lane that shares no encoding code with
    the bit under test.

    python3 tools/fzn_sat_verify.py [N] [SEED] [-v]

Exit code is 0 only when every case agrees.  A wrong verdict, a witness that
does not satisfy the model, or a missing/extra enumerated solution all count
as WRONG (a gate that only compares SAT/UNSAT would miss the last two).
"""

import itertools
import os
import random
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOLVER = os.path.join(HERE, "..", "fznsolve")


# ---------------------------------------------------------------- families
def rand_cnf(rng, nvars, ratio):
    ncl = max(1, int(nvars * ratio / 10))
    cl = []
    for _ in range(ncl):
        width = rng.choice([2, 3, 3, 3, 4])
        vs = rng.sample(range(1, nvars + 1), min(width, nvars))
        cl.append([v if rng.random() < 0.5 else -v for v in vs])
    return cl, nvars


def php(n):
    """PHP(n+1, n): n+1 pigeons into n holes."""
    p = [[i * n + j + 1 for j in range(n)] for i in range(n + 1)]
    cl = [list(r) for r in p]
    for j in range(n):
        for a in range(n + 1):
            for b in range(a + 1, n + 1):
                cl.append([-p[a][j], -p[b][j]])
    return cl, (n + 1) * n


def php_sat(n):
    p = [[i * n + j + 1 for j in range(n)] for i in range(n)]
    cl = [list(r) for r in p]
    for j in range(n):
        for a in range(n):
            for b in range(a + 1, n):
                cl.append([-p[a][j], -p[b][j]])
    return cl, n * n


# ---------------------------------------------------------------- plumbing
def write_model(cl, nvars, path, naux=0):
    """`cl` is a CNF over x[1..nvars]; `naux` extra Boolean variables y[1..naux]
    are declared but kept out of the output array, so each printed solution is a
    projection of several models (the `-a` driver must not print it twice)."""
    with open(path, "w") as f:
        f.write("array [1..%d] of var bool: x :: output_array([1..%d]);\n" % (nvars, nvars))
        if naux:
            f.write("array [1..%d] of var bool: y;\n" % naux)
        for c in cl:
            pos = [abs(l) for l in c if l > 0]
            neg = [abs(l) for l in c if l < 0]
            f.write("constraint bool_clause([%s], [%s]);\n"
                    % (", ".join("x[%d]" % v for v in pos),
                       ", ".join("x[%d]" % v for v in neg)))
        f.write("solve satisfy;\n")


def run(path, extra=()):
    """Run fznsolve.  PSOLVE_SAT_TRACE makes the bridge report which lane
    answered, so the gate can insist the CDCL lane really produced the verdict
    instead of quietly falling through to CP/LP (which would make every
    encoding bug invisible: the fallback lanes still answer, just slower)."""
    env = dict(os.environ, PSOLVE_SAT_TRACE="1")
    r = subprocess.run([SOLVER, *extra, path], capture_output=True, text=True,
                       timeout=300, env=env)
    run.cdcl = "sat-cdcl" in r.stderr
    out = r.stdout
    if "UNSATISFIABLE" in out:
        return "UNSAT", []
    if "=====UNKNOWN=====" in out:
        return "UNKNOWN", []
    sols = []
    for line in out.splitlines():
        m = re.match(r"x = array1d\((\d+)\.\.(\d+), \[(.*)\]\);", line.strip())
        if m:
            vals = re.findall(r"true|false", m.group(3))
            sols.append(tuple(1 if v == "true" else 0 for v in vals))
    if not sols:
        return "NO-OUTPUT", []
    return "SAT", sols


def satisfies(cl, model):
    for c in cl:
        ok = False
        for l in c:
            v = model[abs(l) - 1]
            if (l > 0) == (v == 1):
                ok = True
                break
        if not ok:
            return False
    return True


def brute_force_models(cl, nvars, cap=20000):
    """All models over the variables (bounded by cap for enumeration tests)."""
    models = []
    for bits in itertools.product((0, 1), repeat=nvars):
        if satisfies(cl, bits):
            models.append(bits)
            if len(models) > cap:
                return None
    return models


# ---------------------------------------------------------------- cases
def case_verdict(cl, nvars, tmp, name, expect=None, verbose=False):
    path = os.path.join(tmp, name + ".fzn")
    write_model(cl, nvars, path)
    verdict, sols = run(path)
    if expect is not None:
        want = expect                       # combinatorial oracle, no search
    elif nvars <= 20:
        want = "SAT" if brute_force_models(cl, nvars) else "UNSAT"
    else:
        raise SystemExit("case_verdict: %s needs an explicit oracle (nvars=%d)" % (name, nvars))
    bad = None
    if verdict != want:
        bad = "verdict %s != %s" % (verdict, want)
        if verdict == "UNKNOWN":
            bad += " (model: %s)" % " ".join(lines[:3])
    elif verdict == "SAT":
        for m in sols:
            if len(m) != nvars:
                bad = "witness length %d != %d" % (len(m), nvars)
                break
            if not satisfies(cl, m):
                bad = "witness does not satisfy the model"
                break
    if not bad and not run.cdcl:
        bad = "the CDCL lane declined (the verdict came from a fallback lane)"
    if verbose:
        print("  [%s] %s (want %s)%s" % (name, verdict, want, "" if not bad else " -> " + bad))
    return bad


def case_enumeration(cl, nvars, tmp, name, verbose=False, expect=None, naux=0):
    """-a must enumerate exactly the model set, through the CDCL lane, without
    repeats.  Three independent failures are checked: the lane (`sat-cdcl` must
    appear -- otherwise a fallback lane answered and the encoder bugs are
    invisible), the set (brute force, or `expect` for sizes brute force cannot
    reach), and the print count (a model must not be reported twice; with aux
    variables `naux > 0` several models project onto one printed solution, so
    there the printed count is the *projected* count and only the set is
    pinned)."""
    if expect is None and nvars > 10:
        return None
    path = os.path.join(tmp, name + ".fzn")
    write_model(cl, nvars, path, naux=naux)
    verdict, sols = run(path, extra=("-a",))
    want = set(expect if expect is not None else brute_force_models(cl, nvars))
    got = set(sols)
    bad = None
    if not run.cdcl:
        bad = "the CDCL lane declined -a (the solution set came from a fallback lane)"
    elif not want and verdict != "UNSAT":
        bad = "-a found %d solutions for an unsatisfiable model" % len(got)
    elif want and verdict == "UNSAT":
        bad = "-a printed UNSATISFIABLE (the model is satisfiable)"
    elif not naux and len(sols) != len(got):
        bad = "duplicate models printed (%d prints, %d distinct)" % (len(sols), len(got))
    elif got != want:
        missing = sorted(want - got)[:3]
        extra = sorted(got - want)[:3]
        bad = "enumeration mismatch (missing %d e.g. %s, extra %d e.g. %s)" % (
            len(want - got), missing, len(got - want), extra)
    if verbose:
        print("  [%s -a] %d solutions%s" % (name, len(got), "" if not bad else " -> " + bad))
    return bad


def case_enum_formula(lines, evals, nvars, tmp, name, verbose=False):
    """`-a` over a non-clause model (the linear rows introduce auxiliary
    variables, which the blocking clause must not depend on): the printed set
    must equal the truth table's model set, each model once, from the CDCL
    lane."""
    path = os.path.join(tmp, name + ".fzn")
    with open(path, "w") as f:
        f.write("array [1..%d] of var bool: x :: output_array([1..%d]);\n" % (nvars, nvars))
        for line in lines:
            f.write(line + "\n")
        f.write("solve satisfy;\n")
    verdict, sols = run(path, extra=("-a",))
    want = {m for m in itertools.product((0, 1), repeat=nvars)
            if all(e(m) for e in evals)}
    got = set(sols)
    bad = None
    if not run.cdcl:
        bad = "the CDCL lane declined -a (the solution set came from a fallback lane)"
    elif not want and verdict != "UNSAT":
        bad = "-a found %d solutions for an unsatisfiable model" % len(got)
    elif len(sols) != len(got):
        bad = "duplicate models printed (%d prints, %d distinct)" % (len(sols), len(got))
    elif got != want:
        bad = "enumeration mismatch (missing %d, extra %d)" % (
            len(want - got), len(got - want))
    if verbose:
        print("  [%s -a] %d solutions%s" % (name, len(got), "" if not bad else " -> " + bad))
    return bad


# A non-Boolean declaration the CDCL lane declines on purpose.  It takes no part
# in the model (its domain is the single value 0, and it is not an output array),
# so it turns the same model into a CP-engine model -- which is what makes the
# cross-lane differential below possible inside one binary.
_DUMMY = "var 0..0: z;"


def case_diff_lanes(lines, evals, nvars, tmp, name, verbose=False):
    """The same model answered by both lanes: `-a` must print the same solution
    set with and without `_DUMMY`.  The CP engine shares no encoding code with
    the CDCL lane, so this catches an encoding bug at sizes where a truth table
    is too expensive to enumerate; the lane markers are checked in both
    directions, so a model that quietly stops reaching the CDCL lane fails."""
    def write(path, dummy):
        with open(path, "w") as f:
            f.write("array [1..%d] of var bool: x :: output_array([1..%d]);\n" % (nvars, nvars))
            if dummy:
                f.write(_DUMMY + "\n")
            for line in lines:
                f.write(line + "\n")
            f.write("solve satisfy;\n")

    pa = os.path.join(tmp, name + "_cdcl.fzn")
    pb = os.path.join(tmp, name + "_cp.fzn")
    write(pa, False)
    write(pb, True)
    va, sa = run(pa, extra=("-a",))
    cdcl_a = run.cdcl
    vb, sb = run(pb, extra=("-a",))
    cdcl_b = run.cdcl
    bad = None
    if not cdcl_a:
        bad = "the CDCL lane declined -a (the reference set came from a fallback lane)"
    elif cdcl_b:
        bad = "%s did not push the model to the CP engine" % _DUMMY
    elif vb == "UNKNOWN":
        # the reference lane gave up (that happens on models it cannot refute in
        # its node budget), so fall back to the truth table for this case
        want = {m for m in itertools.product((0, 1), repeat=nvars)
                if all(e(m) for e in evals)}
        if va == "UNSAT" and want:
            bad = "CDCL says UNSAT, the truth table has %d models" % len(want)
        elif va == "SAT" and not want:
            bad = "CDCL says SAT, the truth table has no models"
        elif set(sa) != want:
            bad = "enumeration mismatch against the truth table (missing %d, extra %d)" % (
                len(want - set(sa)), len(set(sa) - want))
    elif va != vb:
        bad = "verdict %s != %s across lanes" % (va, vb)
    elif set(sa) != set(sb):
        bad = "solution sets differ across lanes (CDCL only %d, CP only %d) model: %s" % (
            len(set(sa) - set(sb)), len(set(sb) - set(sa)), " | ".join(lines))
    elif len(sa) != len(set(sa)):
        bad = "duplicate models printed (%d prints, %d distinct)" % (len(sa), len(set(sa)))
    if verbose:
        print("  [%s diff] %d solutions both lanes%s"
              % (name, len(set(sa)), "" if not bad else " -> " + bad))
    return bad


def php_sat_models(n):
    """Every model of php_sat(n) is a permutation of the n columns."""
    p = [[i * n + j + 1 for j in range(n)] for i in range(n)]
    out = set()
    for perm in itertools.permutations(range(n)):
        m = [0] * (n * n)
        for i in range(n):
            m[p[i][perm[i]] - 1] = 1
        out.add(tuple(m))
    return out


# ------------------------------------------------- connective formulas
# Each generator returns (fzn_lines, evals) where evals maps an assignment (a
# tuple of 0/1 over the variables) to True when that constraint holds.  The
# truth-table oracle is the conjunction of the evals, so the FZN text and the
# oracle can never drift apart into the same bug.

def _lit(rng, nvars):
    """A Boolean operand: a variable (returns text, getter), a constant, or the
    complemented `1 - x` form MiniZinc uses for a negated literal."""
    r = rng.random()
    if r < 0.15:
        c = rng.choice([0, 1])
        return ("true" if c else "false"), (lambda m, c=c: c)
    v = rng.randrange(nvars)
    if r < 0.35:
        return "1 - x[%d]" % (v + 1), (lambda m, v=v: 1 - m[v])
    return "x[%d]" % (v + 1), (lambda m, v=v: m[v])


_REL = {"bool_eq": lambda a, b: a == b,
        "bool_ne": lambda a, b: a != b,
        "bool_le": lambda a, b: a <= b,
        "bool_lt": lambda a, b: a < b,
        "bool_ge": lambda a, b: a >= b,
        "bool_gt": lambda a, b: a > b}


def connective_formula(rng, nvars, ncon):
    lines, evals = [], []
    for _ in range(ncon):
        kind = rng.choice(["rel", "reif", "not", "conn", "array", "clause_reif",
                           "lin", "lin_reif"])
        if kind == "rel":
            name = rng.choice(list(_REL))
            ta, ga = _lit(rng, nvars)
            tb, gb = _lit(rng, nvars)
            lines.append("constraint %s(%s, %s);" % (name, ta, tb))
            evals.append(lambda m, f=_REL[name], ga=ga, gb=gb: f(ga(m), gb(m)))
        elif kind == "reif":
            name = rng.choice(list(_REL))
            ta, ga = _lit(rng, nvars)
            tb, gb = _lit(rng, nvars)
            tb2, gb2 = _lit(rng, nvars)
            lines.append("constraint %s_reif(%s, %s, %s);" % (name, ta, tb, tb2))
            evals.append(lambda m, f=_REL[name], ga=ga, gb=gb, gr=gb2:
                         (gr(m) == 1) == bool(f(ga(m), gb(m))))
        elif kind == "not":
            ta, ga = _lit(rng, nvars)
            tb, gb = _lit(rng, nvars)
            lines.append("constraint bool_not(%s, %s);" % (ta, tb))
            evals.append(lambda m, ga=ga, gb=gb: gb(m) == (1 - ga(m)))
        elif kind == "conn":
            name = rng.choice(["bool_and", "bool_or", "bool_xor"])
            f = {"bool_and": lambda a, b: a & b,
                 "bool_or": lambda a, b: a | b,
                 "bool_xor": lambda a, b: a ^ b}[name]
            ta, ga = _lit(rng, nvars)
            tb, gb = _lit(rng, nvars)
            tc, gc = _lit(rng, nvars)
            lines.append("constraint %s(%s, %s, %s);" % (name, ta, tb, tc))
            evals.append(lambda m, f=f, ga=ga, gb=gb, gc=gc: gc(m) == f(ga(m), gb(m)))
        elif kind == "array":
            name = rng.choice(["array_bool_and", "array_bool_or", "array_bool_xor"])
            width = rng.randrange(1, 5)
            items = [_lit(rng, nvars) for _ in range(width)]
            if name == "array_bool_xor":
                lines.append("constraint %s([%s]);" % (name, ", ".join(t for t, _ in items)))
                evals.append(lambda m, gs=[g for _, g in items]: sum(g(m) for g in gs) % 2 == 1)
            else:
                tb, gb = _lit(rng, nvars)
                lines.append("constraint %s([%s], %s);"
                             % (name, ", ".join(t for t, _ in items), tb))
                red = (lambda vs: int(all(vs))) if name == "array_bool_and" else (lambda vs: int(any(vs)))
                evals.append(lambda m, gs=[g for _, g in items], gb=gb, red=red:
                             gb(m) == red([g(m) for g in gs]))
        elif kind in ("lin", "lin_reif"):
            k = rng.randrange(1, 4)
            coefs = [rng.choice([-2, -1, 0, 1, 2, 3]) for _ in range(k)]
            if not any(coefs):
                coefs[0] = 1
            ops = [rng.choice(["x[%d]" % (v + 1) for v in range(nvars)]
                              + ["true", "false"]) for _ in range(k)]
            rhs = rng.choice(["x[%d]" % (rng.randrange(nvars) + 1), "0", "1", "2"])
            rel = rng.choice(list(_LIN_REL))
            f = _LIN_REL[rel]
            row = (lambda m, coefs=coefs, ops=ops: sum(c * _val(o, m) for c, o in zip(coefs, ops)))
            if kind == "lin":
                lines.append("constraint %s_lin_%s([%s], [%s], %s);"
                             % (rng.choice(["bool", "int"]), rel,
                                ", ".join(str(c) for c in coefs), ", ".join(ops), rhs))
                evals.append(lambda m, f=f, row=row, rhs=rhs: f(row(m), _val(rhs, m)))
            else:
                tb, gb = _lit(rng, nvars)
                lines.append("constraint bool_lin_%s_reif([%s], [%s], %s, %s);"
                             % (rel, ", ".join(str(c) for c in coefs), ", ".join(ops), rhs, tb))
                evals.append(lambda m, f=f, row=row, rhs=rhs, gb=gb:
                             gb(m) == int(f(row(m), _val(rhs, m))))
        else:                                       # bool_clause_reif
            pos = [rng.randrange(nvars) for _ in range(rng.randrange(0, 3))]
            neg = [rng.randrange(nvars) for _ in range(rng.randrange(0, 3))]
            tb, gb = _lit(rng, nvars)
            lines.append("constraint bool_clause_reif([%s], [%s], %s);"
                         % (", ".join("x[%d]" % (v + 1) for v in pos),
                            ", ".join("x[%d]" % (v + 1) for v in neg), tb))
            evals.append(lambda m, pos=pos, neg=neg, gb=gb:
                         gb(m) == int(any(m[v] for v in pos) or any(not m[v] for v in neg)))
    return lines, evals


def case_formula(lines, evals, nvars, tmp, name, verbose=False):
    """Verdict + witness check against the formula's own truth table."""
    path = os.path.join(tmp, name + ".fzn")
    with open(path, "w") as f:
        f.write("array [1..%d] of var bool: x :: output_array([1..%d]);\n" % (nvars, nvars))
        for line in lines:
            f.write(line + "\n")
        f.write("solve satisfy;\n")
    verdict, sols = run(path)
    want = "SAT" if any(all(e(m) for e in evals)
                        for m in itertools.product((0, 1), repeat=nvars)) else "UNSAT"
    bad = None
    if verdict != want:
        bad = "verdict %s != %s" % (verdict, want)
    elif verdict == "SAT":
        for m in sols:
            if len(m) != nvars:
                bad = "witness length %d != %d" % (len(m), nvars)
                break
            viol = [lines[i] for i, e in enumerate(evals) if not e(m)]
            if viol:
                bad = "witness violates: " + "; ".join(viol[:3])
                break
    if not bad and not run.cdcl:
        bad = "the CDCL lane declined (the verdict came from a fallback lane)"
    if verbose:
        print("  [%s] %s (want %s)%s" % (name, verdict, want, "" if not bad else " -> " + bad))
    return bad


# ------------------------------------------------- exhaustive connective sweep
# The random formulas above sample the connective space; this sweep walks it
# systematically: every relation and every reified relation over every
# variable/constant operand shape, every 3-operand connective, and the array
# forms (including empty arrays, constants in the array, and repeated
# variables).  Each case is a one-constraint model whose truth table is
# computed here, so a wrong encoding of one operand shape cannot hide behind
# the others.

_V3 = ["x[1]", "x[2]", "x[3]"]
_CONSTS = {"true": 1, "false": 0}


def _oval(expr, m):
    """Value of an operand expression: `true`/`false`, `x[i]`, or the
    complemented form `1 - x[i]` that MiniZinc writes for a negated literal."""
    if expr in _CONSTS:
        return _CONSTS[expr]
    if expr.startswith("1 - "):
        return 1 - m[int(expr[len("1 - x["):-1]) - 1]
    return m[int(expr[2:-1]) - 1]


def _val(expr, m):
    """An operand of a linear row: a variable, a Boolean constant or an integer."""
    if expr.lstrip("-").isdigit():
        return int(expr)
    return _oval(expr, m)


_LIN_REL = {"eq": lambda a, b: a == b, "le": lambda a, b: a <= b,
            "ge": lambda a, b: a >= b, "lt": lambda a, b: a < b,
            "gt": lambda a, b: a > b, "ne": lambda a, b: a != b}


def lin_sweep_cases():
    """`bool_lin_*` / `int_lin_*` rows: every relation, plain/reified/implied,
    over a spread of coefficient shapes (positive, negative, zero, repeated,
    column-shaped), operand shapes (variables, constants) and right-hand sides
    (a variable, 0, 1, 2).  Every case is a one-constraint model whose truth
    table is computed here from the FZN arguments.  `int_lin_*` is included
    because the lane treats it as the same row whenever every variable is
    Boolean."""
    shapes = [
        ([1], ["x[1]"]),
        ([1, 1], ["x[1]", "x[2]"]),
        ([2, -1], ["x[1]", "x[2]"]),
        ([0, 1], ["x[1]", "x[2]"]),
        ([-1, -2], ["x[1]", "x[2]"]),
        ([1, -1, 1], ["x[1]", "x[2]", "x[3]"]),
        ([1, 2], ["x[1]", "false"]),
        ([3, -1], ["true", "x[2]"]),
    ]
    cases = []
    for coefs, ops in shapes:
        txt_coefs = ", ".join(str(c) for c in coefs)
        txt_ops = ", ".join(ops)

        def row(m, coefs=coefs, ops=ops, expr=None):
            return sum(c * _val(o, m) for c, o in zip(coefs, ops))

        for rhs in ("x[3]", "0", "1", "2"):
            for rel, f in _LIN_REL.items():
                ev = (lambda m, f=f, row=row, rhs=rhs:
                      int(f(row(m), _val(rhs, m))))
                for pred in ("bool_lin_", "int_lin_"):
                    cases.append(("constraint %s%s([%s], [%s], %s);"
                                  % (pred, rel, txt_coefs, txt_ops, rhs), ev))
        # reified and implied forms, over a variable / true / false selector
        for rel, f in _LIN_REL.items():
            for r in ("x[3]", "true", "false"):
                ev_r = (lambda m, f=f, row=row, r=r:
                        int(_val(r, m) == int(f(row(m), _val("x[3]", m)))))
                ev_i = (lambda m, f=f, row=row, r=r:
                        int(_val(r, m) == 0 or f(row(m), _val("x[3]", m))))
                cases.append(("constraint bool_lin_%s_reif([%s], [%s], x[3], %s);"
                              % (rel, txt_coefs, txt_ops, r), ev_r))
                cases.append(("constraint bool_lin_%s_imp([%s], [%s], x[3], %s);"
                              % (rel, txt_coefs, txt_ops, r), ev_i))
    return cases


def systematic_cases():
    rels = {"bool_eq": lambda a, b: a == b, "bool_ne": lambda a, b: a != b,
            "bool_le": lambda a, b: a <= b, "bool_lt": lambda a, b: a < b,
            "bool_ge": lambda a, b: a >= b, "bool_gt": lambda a, b: a > b}
    conns = {"bool_and": lambda p, q: p & q, "bool_or": lambda p, q: p | q,
             "bool_xor": lambda p, q: p ^ q}
    ops = _V3 + ["false", "true", "1 - x[2]", "1 - x[3]"]
    cases = []
    for name, f in rels.items():
        for a in ops:
            for b in ops:
                cases.append(("constraint %s(%s, %s);" % (name, a, b),
                              lambda m, f=f, a=a, b=b: int(f(_oval(a, m), _oval(b, m)))))
                for r in ops:
                    cases.append(("constraint %s_reif(%s, %s, %s);" % (name, a, b, r),
                                  lambda m, f=f, a=a, b=b, r=r:
                                  int(_oval(r, m) == int(f(_oval(a, m), _oval(b, m))))))
    for a in ops:
        for b in ops:
            cases.append(("constraint bool_not(%s, %s);" % (a, b),
                          lambda m, a=a, b=b: int(_oval(b, m) == 1 - _oval(a, m))))
            for name, fn in conns.items():
                for r in ops:
                    cases.append(("constraint %s(%s, %s, %s);" % (name, a, b, r),
                                  lambda m, fn=fn, a=a, b=b, r=r:
                                  int(_oval(r, m) == int(fn(_oval(a, m), _oval(b, m))))))
    for a in ops:
        for b in ops:
            cases.append(("constraint bool2int(%s, %s);" % (a, b),
                          lambda m, a=a, b=b: int(_oval(a, m) == _oval(b, m))))
    arrays = [["true"], ["false"], ["x[1]"], ["x[1]", "x[2]"],
              ["x[1]", "false"], ["x[1]", "x[2]", "x[3]"], ["true", "x[2]", "false"],
              ["x[1]", "x[1]"], ["1 - x[1]"], ["x[1]", "1 - x[2]"],
              ["1 - x[1]", "1 - x[2]", "x[3]"]]
    for arr in arrays:
        txt = ", ".join(arr)
        for r in ops:
            cases.append(("constraint array_bool_and([%s], %s);" % (txt, r),
                          lambda m, arr=arr, r=r: int(_oval(r, m) == int(all(_oval(e, m) for e in arr)))))
            cases.append(("constraint array_bool_or([%s], %s);" % (txt, r),
                          lambda m, arr=arr, r=r: int(_oval(r, m) == int(any(_oval(e, m) for e in arr)))))
            cases.append(("constraint bool_clause_reif([%s], [x[3]], %s);" % (txt, r),
                          lambda m, arr=arr, r=r:
                          int(_oval(r, m) == int(any(_oval(e, m) for e in arr)
                                                 or not _oval("x[3]", m)))))
        cases.append(("constraint array_bool_xor([%s]);" % txt,
                      lambda m, arr=arr: int(sum(_oval(e, m) for e in arr) % 2 == 1)))
    cases.append(("constraint array_bool_and([], x[1]);", lambda m: int(_oval("x[1]", m) == 1)))
    cases.append(("constraint array_bool_or([], x[1]);", lambda m: int(_oval("x[1]", m) == 0)))
    cases.append(("constraint array_bool_xor([]);", lambda m: 0))       # XOR of nothing is false
    cases.append(("constraint bool_clause_reif([x[1]], [], false);",
                  lambda m: int(_oval("x[1]", m) == 0)))
    cases.append(("constraint bool_clause_reif([], [], true);", lambda m: 0))
    return cases


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    verbose = "-v" in sys.argv
    n = int(args[0]) if args else 6
    seed = int(args[1]) if len(args) > 1 else 20261125
    if not os.path.exists(SOLVER):
        print("fzn_sat_verify: %s not built (make fznsolve)" % SOLVER)
        return 2
    rng = random.Random(seed)
    ok = wrong = 0
    bad_list = []
    with tempfile.TemporaryDirectory() as tmp:
        # random CNF: verdict + witness against exhaustive truth tables
        for i in range(n * 4):
            nvars = rng.choice([4, 6, 8, 10, 12, 14])
            ratio = rng.choice([30, 40, 44, 50, 60])
            cl, nv = rand_cnf(rng, nvars, ratio)
            bad = case_verdict(cl, nv, tmp, "rand%d" % i, verbose=verbose)
            if bad:
                wrong += 1
                bad_list.append(("rand%d" % i, bad))
            else:
                ok += 1
        # pigeonhole: UNSAT by counting (no brute force possible past n=4)
        for k in range(2, 6):
            cl, nv = php(k)
            bad = case_verdict(cl, nv, tmp, "php%d_%d" % (k + 1, k), expect="UNSAT",
                               verbose=verbose)
            if bad:
                wrong += 1
                bad_list.append(("php%d_%d" % (k + 1, k), bad))
            else:
                ok += 1
        # satisfiable pigeonhole: every model is a permutation matrix
        for k in range(2, 6):
            cl, nv = php_sat(k)
            bad = case_verdict(cl, nv, tmp, "php_sat%d" % k, expect="SAT", verbose=verbose)
            if bad:
                wrong += 1
                bad_list.append(("php_sat%d" % k, bad))
            else:
                ok += 1
        # random connectives: the encoder must agree with a truth table
        for i in range(n * 4):
            nvars = rng.choice([4, 6, 8, 10])
            ncon = rng.randrange(1, 5)
            lines, evals = connective_formula(rng, nvars, ncon)
            bad = case_formula(lines, evals, nvars, tmp, "conn%d" % i, verbose=verbose)
            if bad:
                wrong += 1
                bad_list.append(("conn%d" % i, bad))
            else:
                ok += 1
        # systematic sweep: every linear-row shape of every relation and mode
        for i, (txt, fn) in enumerate(lin_sweep_cases()):
            bad = case_formula([txt], [fn], 3, tmp, "lin_sweep%d" % i, verbose=False)
            if bad:
                wrong += 1
                bad_list.append(("lin_sweep[%s]" % txt, bad))
            else:
                ok += 1
        # systematic sweep: every operand shape of every connective
        for i, (txt, fn) in enumerate(systematic_cases()):
            bad = case_formula([txt], [fn], 3, tmp, "sweep%d" % i, verbose=False)
            if bad:
                wrong += 1
                bad_list.append(("sweep[%s]" % txt, bad))
            else:
                ok += 1
        # wide clauses: PHP-style clauses are n+1 literals wide, and an encoder
        # cap that silently declines them sends the model to the CP lane (which
        # still answers, just ~10x slower -- the verdict alone cannot see it)
        for width in (9, 12, 14):
            nv = width
            cl = [list(range(1, width + 1)), [-1, 2], [-2, 1]]
            bad = case_verdict(cl, nv, tmp, "wide%d" % width, verbose=verbose)
            if bad:
                wrong += 1
                bad_list.append(("wide%d" % width, bad))
            else:
                ok += 1
        # -a enumeration through the CDCL lane: the printed set must equal the
        # brute-force set, with no repeats, and the lane marker must show that
        # the CDCL lane enumerated it (a fallback may not change the answer).
        enum_cases = []
        for i in range(3):
            # at ratio 4 a random 8-variable CNF is usually UNSAT and the case
            # would only exercise the exhaustion path, so plant satisfiability
            for _ in range(50):
                cl, nv = rand_cnf(rng, 8, 40)
                if brute_force_models(cl, nv):
                    break
            enum_cases.append(("enum%d" % i, cl, nv, None, 0))
        # ... and one UNSAT enumeration: the loop must end on exhaustion, not on
        # a repeat (PHP(4,3): 12 variables, 4 pigeons into 3 holes)
        cl, nv = php(3)
        enum_cases.append(("enum_unsat", cl, nv, [], 0))
        # satisfiable pigeonhole: 5x5 has 5! models and 55 clauses -- the case
        # where a watch attached to an already-false literal let the solver
        # re-report models and stop one short (119 of 120)
        for k in (3, 4, 5):
            cl, nv = php_sat(k)
            enum_cases.append(("php_enum%d" % k, cl, nv, php_sat_models(k), 0))
        # aux variables outside the output array: two models, one printed tuple
        enum_cases.append(("enum_proj", [[1, 2, 3], [-1, -2]], 3, None, 2))
        # cross-lane differential: the same models answered by the CP engine,
        # which shares no encoding code with the CDCL lane
        for i in range(6):
            nv = rng.choice([8, 9, 10])
            dlines, devals = connective_formula(rng, nv, rng.randrange(1, 4))
            bad = case_diff_lanes(dlines, devals, nv, tmp, "diff%d" % i, verbose=verbose)
            if bad:
                wrong += 1
                bad_list.append(("diff%d" % i, bad))
            else:
                ok += 1
        # `-a` over models the lane encodes with auxiliary variables: the
        # blocking clause only covers the model's own variables, so a solution
        # must still be printed exactly once
        lin_enum = [
            ("enum_lin_card", ["constraint bool_lin_le([1, 1, 1, 1], [x[1], x[2], x[3], x[4]], 2);"],
             [lambda m: int(sum(m) <= 2)], 4),
            ("enum_lin_wsum", ["constraint bool_lin_eq([1, 2, 4], [x[1], x[2], x[3]], 5);"],
             [lambda m: int(m[0] + 2 * m[1] + 4 * m[2] == 5)], 3),
            ("enum_lin_reif",
             ["constraint bool_lin_ne_reif([2, -1], [x[1], x[2]], 1, x[3]);",
              "constraint bool_lin_le([1, 1], [x[3], x[4]], 1);"],
             [lambda m: int(m[2] == int(2 * m[0] - m[1] != 1)),
              lambda m: int(m[2] + m[3] <= 1)], 4),
        ]
        for name, lines, evals, nv in lin_enum:
            bad = case_enum_formula(lines, evals, nv, tmp, name, verbose=verbose)
            if bad:
                wrong += 1
                bad_list.append((name, bad))
            else:
                ok += 1
        for name, cl, nv, expect, naux in enum_cases:
            bad = case_enumeration(cl, nv, tmp, name, verbose=verbose,
                                   expect=expect, naux=naux)
            if bad:
                wrong += 1
                bad_list.append((name, bad))
            elif bad is None:
                pass
            else:
                ok += 1
    if bad_list:
        for name, why in bad_list:
            print("  WRONG %s: %s" % (name, why))
    print("fzn_sat_verify: OK=%d WRONG=%d (seed %d)" % (ok, wrong, seed))
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
