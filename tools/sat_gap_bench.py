#!/usr/bin/env python3
"""Pure-SAT gap benchmark: how far is `fznsolve` from a CDCL solver?

A pure Boolean model reaches fznsolve as `bool_clause` items.  Three lanes can
answer it, in this order:

  * the CDCL core (`src/sat.c`, since 2026-11-25): watched literals, VSIDS
    with phase saving, 1-UIP learning with minimisation, Glucose-style
    restarts, LBD-based reduction.  Used when every decision variable is
    Boolean and every constraint is `bool_clause`, including `-a` all-model
    enumeration (blocking clause per model).
  * the finite-domain CP engine (`src/fz_cp.inc`, CPK_CLAUSE): unit
    propagation by rescanning every clause, MRV + ascending-value branching,
    per-branch domain copy, no learning.  Node cap 2e6.
  * the LP-based MIP branch-and-bound for everything else (including any model
    with a float variable).  Default node cap 2e5, after which the verdict is
    UNKNOWN.

The `-` numbers in docs/SAT_GAP.md are this file's output before and after the
CDCL core landed, so the ratios show what the core bought.

This tool builds the three standard SAT families, runs `fznsolve` on them, and
(when `python-sat` is importable) times MiniSat 2.2 and CaDiCaL 1.5.3 on the
same clause sets, so the loss is measured rather than asserted.

    python3 tools/sat_gap_bench.py              # default sizes, ~2 min
    python3 tools/sat_gap_bench.py --big        # adds the instances that
                                                # exercise the node caps
    python3 tools/sat_gap_bench.py --timeout 30 --solver ./fznsolve

The `-a`/`--all-solutions` columns are enumeration rows: satisfiable pigeonhole
has exactly k! models, so the printed count is an oracle for the enumeration
loop (a lost or repeated model fails the run).  A row that a *fallback* lane
answered, or whose enumeration count is wrong, also fails the run -- a verdict
proves nothing about the CDCL core if another lane produced it.

The comparison is skipped with a note when `python-sat` is not installed; the
`fznsolve` columns are still printed, and every number in docs/SAT_GAP.md was
produced by a run of this file with the default seed.
"""

import argparse
import math
import os
import random
import re
import subprocess
import sys
import time

try:                                    # optional oracle, like the GLPK/scipy gates
    from pysat.solvers import Minisat22, Cadical153
except Exception:                       # noqa: BLE001 - any import failure means "no oracle"
    Minisat22 = Cadical153 = None


# ---------------------------------------------------------------- families
def php_clauses(n):
    """Pigeonhole PHP(n+1, n): n+1 pigeons, n holes.  UNSAT, and the classic
    exponential family for search without clause learning."""
    p = [[i * n + j + 1 for j in range(n)] for i in range(n + 1)]
    cl = [list(row) for row in p]
    for j in range(n):
        for a in range(n + 1):
            for b in range(a + 1, n + 1):
                cl.append([-p[a][j], -p[b][j]])
    return cl, (n + 1) * n


def php_sat(n, m=None):
    """The satisfiable direction: m <= n pigeons, n holes."""
    m = m or n
    p = [[i * n + j + 1 for j in range(n)] for i in range(m)]
    cl = [list(row) for row in p]
    for j in range(n):
        for a in range(m):
            for b in range(a + 1, m):
                cl.append([-p[a][j], -p[b][j]])
    return cl, m * n


def lin_instance(nv, seed, nrows=20, eq=False, unsat=False):
    """A `bool_lin_*` model (weighted 0/1 rows -- knapsack-shaped rather than
    clause-shaped, which is what MiniZinc emits for `sum` over Booleans).  Every
    row is built *from* a planted assignment so the instance is satisfiable; the
    `unsat` variant adds one contradictory pair instead."""
    rng = random.Random(seed)
    sol = [rng.randrange(2) for _ in range(nv)]
    out = []
    for _ in range(nrows):
        k = rng.randrange(2, min(nv, 10) + 1)
        vs = rng.sample(range(nv), k)
        coefs = [rng.choice([-2, -1, 1, 2, 3]) for _ in vs]
        s = sum(c * sol[v] for c, v in zip(coefs, vs))
        out.append((coefs, vs, s if eq else s + rng.randrange(0, 3),
                    "eq" if eq else "le"))
    if unsat:
        # contradiction by propagation: every variable 0, and one variable 1.
        # (An at-most-k / at-least-k+1 pair over the same variables would be a
        # counting contradiction -- exponentially hard for resolution, which is
        # a property of the instance, not of the encoding.)
        out.append(([1] * nv, list(range(nv)), 0, "le"))
        out.append(([1], [nv // 2], 1, "ge"))
    return out


def write_lin_fzn(rows, nv, path, output=False):
    with open(path, "w") as f:
        f.write("array [1..%d] of var bool: x%s;\n"
                % (nv, " :: output_array([1..%d])" % nv if output else ""))
        for coefs, vs, rhs, rel in rows:
            f.write("constraint bool_lin_%s([%s], [%s], %d);\n"
                    % (rel, ", ".join(str(c) for c in coefs),
                       ", ".join("x[%d]" % (v + 1) for v in vs), rhs))
        f.write("solve satisfy;\n")


def mixed_instance(nv, nclauses, nrows, seed):
    """A clause model with a few weighted rows on top -- the shape MiniZinc emits
    for a Boolean model that also contains a `sum`.  Before the linear rows were
    encoded, a single one of them dropped the whole model out of the CDCL lane.
    Clauses contain a literal satisfied by the planted assignment, and every row
    is built from it, so the instance is satisfiable by construction."""
    rng = random.Random(seed)
    sol = [rng.randrange(2) for _ in range(nv)]
    cl = []
    for _ in range(nclauses):
        vs = rng.sample(range(nv), 3)
        lits = [v + 1 if rng.random() < 0.5 else -(v + 1) for v in vs]
        if not any((l > 0) == (sol[abs(l) - 1] == 1) for l in lits):
            lits[0] = -lits[0]                       # plant a satisfied literal
        cl.append(lits)
    rows = []
    for _ in range(nrows):
        vs = rng.sample(range(nv), min(10, nv))
        rows.append(([1] * len(vs), vs, sum(sol[v] for v in vs) + 2, "le"))
    return cl, rows


def write_mixed_fzn(cl, rows, nv, path):
    with open(path, "w") as f:
        f.write("array [1..%d] of var bool: x;\n" % nv)
        for c in cl:
            pos = [abs(l) for l in c if l > 0]
            neg = [abs(l) for l in c if l < 0]
            f.write("constraint bool_clause([%s], [%s]);\n"
                    % (", ".join("x[%d]" % v for v in pos),
                       ", ".join("x[%d]" % v for v in neg)))
        for coefs, vs, rhs, rel in rows:
            f.write("constraint bool_lin_%s([%s], [%s], %d);\n"
                    % (rel, ", ".join(str(c) for c in coefs),
                       ", ".join("x[%d]" % (v + 1) for v in vs), rhs))
        f.write("solve satisfy;\n")


def rand3sat(n, ratio, rng):
    cl = []
    for _ in range(int(n * ratio)):
        vs = rng.sample(range(1, n + 1), 3)
        cl.append([v if rng.random() < 0.5 else -v for v in vs])
    return cl, n


def coloring(nv_, p, rng, k=3):
    """Random k-colourable graph, CNF with x[v][c]."""
    colours = [rng.randrange(k) for _ in range(nv_)]
    edges = [(a, b) for a in range(nv_) for b in range(a + 1, nv_)
             if colours[a] != colours[b] and rng.random() < p]
    idx = lambda v, c: v * k + c + 1                                # noqa: E731
    cl = [[idx(v, c) for c in range(k)] for v in range(nv_)]
    for v in range(nv_):
        for c1 in range(k):
            for c2 in range(c1 + 1, k):
                cl.append([-idx(v, c1), -idx(v, c2)])
    for a, b in edges:
        for c in range(k):
            cl.append([-idx(a, c), -idx(b, c)])
    return cl, nv_ * k


# ---------------------------------------------------------------- plumbing
def write_fzn(cl, nv, path, output=False):
    """CNF as a FlatZinc bool_clause model -- the only clause entry point.
    `output=True` annotates the array as output, which `-a` needs: without it the
    enumeration is correct but prints nothing to count."""
    with open(path, "w") as f:
        f.write("array [1..%d] of var bool: x%s;\n"
                % (nv, " :: output_array([1..%d])" % nv if output else ""))
        for c in cl:
            pos = [abs(l) for l in c if l > 0]
            neg = [abs(l) for l in c if l < 0]
            f.write("constraint bool_clause([%s], [%s]);\n"
                    % (", ".join("x[%d]" % v for v in pos),
                       ", ".join("x[%d]" % v for v in neg)))
        f.write("solve satisfy;\n")


def run_psolve(solver, path, tmo, repeat=1, extra=()):
    """Run once (or `repeat` times, keeping the fastest).  Clause-search times on
    pigeonhole instances move by tens of percent between runs of the same binary
    because the search path is chaotic; the fastest of a few runs is the
    comparable number, so --repeat is the honest way to quote a ratio."""
    best, best_v, best_n, best_m = None, "TIMEOUT", None, 0
    for _ in range(max(1, repeat)):
        t0 = time.time()
        try:
            r = subprocess.run([solver, "-s", "-n", "100000000", *extra, path],
                               capture_output=True, text=True, timeout=tmo,
                               env=dict(os.environ, PSOLVE_SAT_TRACE="1"))
        except subprocess.TimeoutExpired:
            return None, "TIMEOUT", None, 0
        dt = time.time() - t0
        if best is None or dt < best:
            best = dt
            run_psolve.cdcl = "sat-cdcl" in r.stderr
            best_v, best_n = None, None
            out = r.stdout
            best_m = out.count("array1d(")
            if "UNSATISFIABLE" in out:
                best_v = "UNSAT"
            elif "UNKNOWN" in out:
                best_v = "UNKNOWN"
            elif "SATISFIABLE" in out or "=" in out:
                best_v = "SAT"
            else:
                best_v = "?"
            m = re.search(r"mzn-stat: nodes=(\d+)", out)
            best_n = int(m.group(1)) if m else None
    return best, best_v, best_n, best_m


def run_pysat(cls, cl, tmo):
    t0 = time.time()
    with cls(bootstrap_with=cl) as s:
        r = s.solve()
        st = s.accum_stats()
    return time.time() - t0, ("SAT" if r else "UNSAT"), st.get("decisions", -1)


def measure_floor(solver, tmo):
    """Process start + FZN parse + print: the fixed cost every row pays.  The
    ratios below report that cost separately, because on 20-variable instances
    it is larger than the solve itself."""
    path = "/tmp/sat_gap_floor.fzn"
    with open(path, "w") as f:
        f.write("array [1..1] of var bool: x;\nconstraint bool_clause([x[1]], []);\nsolve satisfy;\n")
    best = None
    for _ in range(5):
        dt, _, _, _ = run_psolve(solver, path, tmo)
        if dt is not None and (best is None or dt < best):
            best = dt
    return best or 0.0


def bench(solver, name, cl, nv, tmo, rows, floor=0.0, repeat=1, extra=(),
          want_models=None, want_verdict=None, prepared=None, ncls=None):
    """One row.  `want_models` turns the row into an `-a` enumeration case: the
    printed solution count is the oracle (k! for satisfiable pigeonhole), so a
    model that is lost or reported twice fails the run even though every
    individual verdict would look fine."""
    path = "/tmp/sat_gap_%s.fzn" % name
    if prepared is not None:            # the caller wrote a non-clause model
        prepared(path)
        len_cl = ncls if ncls is not None else 0
    else:
        write_fzn(cl, nv, path, output=want_models is not None)
        len_cl = len(cl)
    dt, verdict, nodes, models = run_psolve(solver, path, tmo, repeat, extra)
    cdcl = bool(getattr(run_psolve, "cdcl", False))
    row = {"name": name, "vars": nv, "cls": len_cl,
           "ps": dt, "pv": verdict, "pn": nodes, "cdcl": cdcl, "pm": models}
    if want_models is not None:
        row["want_models"] = want_models
        row["bad_models"] = (models != want_models)
    if want_verdict is not None:        # instance built to a known verdict
        row["want_verdict"] = want_verdict
        row["bad_verdict"] = (verdict != want_verdict)
    if Cadical153 is not None and want_models is None:
        try:
            d2, v2, dec = run_pysat(Cadical153, cl, tmo)
            row.update(cadu=d2, cav=v2, cadec=dec)
        except Exception as e:                                   # noqa: BLE001
            row["cadu"] = None
            row["err"] = str(e)
        try:
            d3, v3, dec3 = run_pysat(Minisat22, cl, tmo)
            row.update(mnu=d3, mnv=v3, mndec=dec3)
        except Exception:                                        # noqa: BLE001
            row["mnu"] = None
    rows.append(row)
    # streaming output so a long run is readable
    p = ("timeout" if row["ps"] is None else "%.1fms" % (row["ps"] * 1000))
    line = "%-16s vars=%4d cls=%5d  psolve=%10s %-7s nodes=%-8s" % (
        name, nv, len_cl, p, row["pv"],
        "-" if row["pn"] is None else row["pn"])
    if want_models is not None:
        line += "  models=%-6d want=%d%s" % (models, want_models,
                                            "" if not row["bad_models"] else "  [MISSING/EXTRA]")
    if row.get("ps") and not row.get("cdcl"):
        line += "   [FALLBACK LANE: the CDCL core declined this model]"
    if row.get("cadu"):
        net = max(row["ps"] - floor, 0.0) if row["ps"] else None
        line += "  cadical=%7.2fms %-5s dec=%-7d ratio=%7.1fx net=%6.1fx" % (
            row["cadu"] * 1000, row["cav"], row["cadec"],
            row["ps"] / row["cadu"] if row["ps"] else float("inf"),
            (net / row["cadu"]) if net is not None else float("inf"))
    print(line, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--solver", default=os.path.join(os.path.dirname(__file__), "..", "fznsolve"))
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--seed", type=int, default=20261125)
    ap.add_argument("--big", action="store_true", help="add the instances that hit the node caps")
    ap.add_argument("--repeat", type=int, default=1,
                    help="run each instance N times and keep the fastest (chaotic clause search)")
    a = ap.parse_args()
    solver = a.solver
    if not os.path.exists(solver):
        print("sat_gap_bench: %s not built (make first)" % solver)
        return 1
    if Cadical153 is None:
        print("sat_gap_bench: python-sat not importable -- printing fznsolve columns only\n")
    rng = random.Random(a.seed)
    rows = []
    floor = measure_floor(solver, a.timeout)
    print("startup floor (process + FZN parse + print): %.2f ms\n" % (floor * 1000), flush=True)
    for n in (4, 5, 6, 7, 8, 9):
        cl, nv = php_clauses(n)
        bench(solver, "php%d_%d" % (n + 1, n), cl, nv, a.timeout, rows, floor, a.repeat)
    for n, ratio, tag in ((100, 4.0, "sat"), (100, 4.4, "unsat"),
                          (125, 4.0, "sat"), (150, 4.4, "unsat")):
        cl, nv = rand3sat(n, ratio, rng)
        bench(solver, "r3_%d_%s" % (n, tag), cl, nv, a.timeout, rows, floor, a.repeat)
    for V in (30, 45):
        cl, nv = coloring(V, 0.35, rng)
        bench(solver, "color%d" % V, cl, nv, a.timeout, rows, floor, a.repeat)
    for n in (8, 10):
        cl, nv = php_sat(n)
        bench(solver, "php_sat%d" % n, cl, nv, a.timeout, rows, floor, a.repeat)
    # `-a` enumeration: satisfiable pigeonhole has exactly k! models, so the
    # printed count is an oracle for the enumeration loop itself
    for n in (5, 6, 7):
        cl, nv = php_sat(n)
        bench(solver, "php_sat%d_all" % n, cl, nv, a.timeout, rows, floor, a.repeat,
              extra=("-a",), want_models=math.factorial(n))
    # weighted 0/1 rows (`bool_lin_*`): the vocabulary MiniZinc uses for `sum`
    # over Booleans.  Planted so the verdict is known by construction, and with
    # the lane marker required, so a silent decline to CP fails the run here.
    mcl, mrows = mixed_instance(100, 400, 10, 20261125)
    bench(solver, "mix_clause_lin", mcl, 100, a.timeout, rows, floor, a.repeat,
          want_verdict="SAT",
          prepared=lambda path: write_mixed_fzn(mcl, mrows, 100, path),
          ncls=len(mcl) + len(mrows))
    for nv, nrows, eq, unsat in ((50, 25, False, False), (100, 40, True, False),
                                 (50, 25, False, True)):
        inst = lin_instance(nv, 424242 + nv + nrows, nrows, eq=eq, unsat=unsat)
        nm = "lin%s%d_%d" % ("_unsat" if unsat else ("_eq" if eq else ""), nv, nrows)
        bench(solver, nm, None, nv, a.timeout, rows, floor, a.repeat,
              want_verdict="UNSAT" if unsat else "SAT",
              prepared=lambda path, inst=inst, nv=nv: write_lin_fzn(inst, nv, path),
              ncls=len(inst))
    if a.big:
        for n in (10,):
            cl, nv = php_clauses(n)
            bench(solver, "php%d_%d" % (n + 1, n), cl, nv, a.timeout, rows, floor, a.repeat)
        cl, nv = rand3sat(200, 4.4, rng)
        bench(solver, "r3_200_unsat", cl, nv, a.timeout, rows, floor, a.repeat)

    # agreement: a wrong verdict is worse than a slow one
    bad = [r for r in rows if r.get("cav") and r["pv"] in ("SAT", "UNSAT") and r["pv"] != r["cav"]]
    if bad:
        print("\nsat_gap_bench: VERDICT MISMATCH: %s" % ", ".join(r["name"] for r in bad))
        return 1
    timeouts = [r["name"] for r in rows if r["ps"] is None]
    unknown = [r["name"] for r in rows if r["pv"] == "UNKNOWN"]
    # a verdict that a fallback lane produced proves nothing about the CDCL core,
    # and an `-a` row whose count is off is a soundness bug, not a slow run
    fallback = [r["name"] for r in rows if r.get("ps") and not r.get("cdcl")]
    counting = [r["name"] for r in rows if r.get("bad_models")]
    misverdict = [r["name"] for r in rows if r.get("bad_verdict")]
    if fallback:
        print("\nsat_gap_bench: FALLBACK LANE answered: %s" % ", ".join(fallback))
    if counting:
        print("\nsat_gap_bench: enumeration count wrong: %s" % ", ".join(counting))
    if misverdict:
        print("\nsat_gap_bench: verdict wrong for a planted instance: %s"
              % ", ".join(misverdict))
    print("\nsat_gap_bench: %d instances, %d verdict mismatches, %d planted wrong, "
          "%d timeouts, %d UNKNOWN, %d fallback rows, %d bad enumerations"
          % (len(rows), len(bad), len(misverdict), len(timeouts), len(unknown),
             len(fallback), len(counting)))
    return 1 if (bad or fallback or counting or misverdict) else 0


if __name__ == "__main__":
    sys.exit(main())
