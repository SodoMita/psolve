#!/usr/bin/env python3
"""Gate the pure-CNF lane: `bool_clause` models must be decided exactly.

`fznsolve` routes pure Boolean CNF to the CDCL core (src/sat.c); this gate
checks that routing against oracles that share no code with it:

  * exhaustive truth tables for small instances (verdict *and* witness),
  * pigeonhole, unsatisfiable by counting, for sizes brute force cannot reach,
  * satisfiable pigeonhole, where every model must be a permutation,
  * `-a` enumeration, which the CDCL lane deliberately declines (it stays with
    the CP engine) -- the enumerated set must equal the brute-force set.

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
def write_model(cl, nvars, path):
    with open(path, "w") as f:
        f.write("array [1..%d] of var bool: x :: output_array([1..%d]);\n" % (nvars, nvars))
        for c in cl:
            pos = [abs(l) for l in c if l > 0]
            neg = [abs(l) for l in c if l < 0]
            f.write("constraint bool_clause([%s], [%s]);\n"
                    % (", ".join("x[%d]" % v for v in pos),
                       ", ".join("x[%d]" % v for v in neg)))
        f.write("solve satisfy;\n")


def run(path, extra=()):
    r = subprocess.run([SOLVER, *extra, path], capture_output=True, text=True, timeout=300)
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
    elif verdict == "SAT":
        for m in sols:
            if len(m) != nvars:
                bad = "witness length %d != %d" % (len(m), nvars)
                break
            if not satisfies(cl, m):
                bad = "witness does not satisfy the model"
                break
    if verbose:
        print("  [%s] %s (want %s)%s" % (name, verdict, want, "" if not bad else " -> " + bad))
    return bad


def case_enumeration(cl, nvars, tmp, name, verbose=False):
    """-a must enumerate exactly the brute-force model set (CDCL declines, CP
    answers -- this is the regression guard for that hand-off)."""
    if nvars > 10:
        return None
    path = os.path.join(tmp, name + ".fzn")
    write_model(cl, nvars, path)
    verdict, sols = run(path, extra=("-a",))
    models = brute_force_models(cl, nvars)
    got = set(sols)
    want = set(models)
    bad = None
    if got != want:
        missing = sorted(want - got)[:3]
        extra = sorted(got - want)[:3]
        bad = "enumeration mismatch (missing %d e.g. %s, extra %d e.g. %s)" % (
            len(want - got), missing, len(got - want), extra)
    if verbose:
        print("  [%s -a] %d solutions%s" % (name, len(got), "" if not bad else " -> " + bad))
    return bad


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
        # -a enumeration must stay exact (the CDCL lane declines -a on purpose)
        for i in range(3):
            cl, nv = rand_cnf(rng, 8, 40)
            bad = case_enumeration(cl, nv, tmp, "enum%d" % i, verbose=verbose)
            if bad:
                wrong += 1
                bad_list.append(("enum%d" % i, bad))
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
