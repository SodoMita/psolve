#!/usr/bin/env python3
"""Pure-SAT gap benchmark: how far is `fznsolve` from a CDCL solver?

fznsolve has no SAT front end and no CDCL core.  A pure Boolean model reaches
it as `bool_clause` items, which are handled by two lanes:

  * the finite-domain CP engine (`src/fz_cp.inc`, CPK_CLAUSE): unit
    propagation by rescanning every clause, MRV + ascending-value branching,
    per-branch domain copy, no trail/learning/restarts.  Node cap 2e6.
  * the LP-based MIP branch-and-bound, which takes over when the CP engine
    cannot certify within its cap (or when the model contains a float variable
    at all).  Its default node cap is 2e5, after which the verdict is UNKNOWN.

This tool builds the three standard SAT families, runs `fznsolve` on them, and
(when `python-sat` is importable) times MiniSat 2.2 and CaDiCaL 1.5.3 on the
same clause sets, so the loss is measured rather than asserted.

    python3 tools/sat_gap_bench.py              # default sizes, ~2 min
    python3 tools/sat_gap_bench.py --big        # adds the instances that
                                                # exercise the node caps
    python3 tools/sat_gap_bench.py --timeout 30 --solver ./fznsolve

The comparison is skipped with a note when `python-sat` is not installed; the
`fznsolve` columns are still printed, and every number in docs/SAT_GAP.md was
produced by a run of this file with the default seed.
"""

import argparse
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
def write_fzn(cl, nv, path):
    """CNF as a FlatZinc bool_clause model -- the only clause entry point."""
    with open(path, "w") as f:
        f.write("array [1..%d] of var bool: x;\n" % nv)
        for c in cl:
            pos = [abs(l) for l in c if l > 0]
            neg = [abs(l) for l in c if l < 0]
            f.write("constraint bool_clause([%s], [%s]);\n"
                    % (", ".join("x[%d]" % v for v in pos),
                       ", ".join("x[%d]" % v for v in neg)))
        f.write("solve satisfy;\n")


def run_psolve(solver, path, tmo):
    t0 = time.time()
    try:
        r = subprocess.run([solver, "-s", "-n", "100000000", path],
                           capture_output=True, text=True, timeout=tmo)
    except subprocess.TimeoutExpired:
        return None, "TIMEOUT", None
    dt = time.time() - t0
    out = r.stdout
    if "UNSATISFIABLE" in out:
        verdict = "UNSAT"
    elif "UNKNOWN" in out:
        verdict = "UNKNOWN"
    elif "SATISFIABLE" in out or "=" in out:
        verdict = "SAT"
    else:
        verdict = "?"
    m = re.search(r"mzn-stat: nodes=(\d+)", out)
    return dt, verdict, int(m.group(1)) if m else None


def run_pysat(cls, cl, tmo):
    t0 = time.time()
    with cls(bootstrap_with=cl) as s:
        r = s.solve()
        st = s.accum_stats()
    return time.time() - t0, ("SAT" if r else "UNSAT"), st.get("decisions", -1)


def bench(solver, name, cl, nv, tmo, rows):
    write_fzn(cl, nv, "/tmp/sat_gap_%s.fzn" % name)
    path = "/tmp/sat_gap_%s.fzn" % name
    dt, verdict, nodes = run_psolve(solver, path, tmo)
    row = {"name": name, "vars": nv, "cls": len(cl),
           "ps": dt, "pv": verdict, "pn": nodes}
    if Cadical153 is not None:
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
        name, nv, len(cl), p, row["pv"],
        "-" if row["pn"] is None else row["pn"])
    if row.get("cadu"):
        line += "  cadical=%7.2fms %-5s dec=%-7d ratio=%8.1fx" % (
            row["cadu"] * 1000, row["cav"], row["cadec"],
            row["ps"] / row["cadu"] if row["ps"] else float("inf"))
    print(line, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--solver", default=os.path.join(os.path.dirname(__file__), "..", "fznsolve"))
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--seed", type=int, default=20261125)
    ap.add_argument("--big", action="store_true", help="add the instances that hit the node caps")
    a = ap.parse_args()
    solver = a.solver
    if not os.path.exists(solver):
        print("sat_gap_bench: %s not built (make first)" % solver)
        return 1
    if Cadical153 is None:
        print("sat_gap_bench: python-sat not importable -- printing fznsolve columns only\n")
    rng = random.Random(a.seed)
    rows = []
    for n in (4, 5, 6, 7, 8, 9):
        cl, nv = php_clauses(n)
        bench(solver, "php%d_%d" % (n + 1, n), cl, nv, a.timeout, rows)
    for n, ratio, tag in ((100, 4.0, "sat"), (100, 4.4, "unsat"),
                          (125, 4.0, "sat"), (150, 4.4, "unsat")):
        cl, nv = rand3sat(n, ratio, rng)
        bench(solver, "r3_%d_%s" % (n, tag), cl, nv, a.timeout, rows)
    for V in (30, 45):
        cl, nv = coloring(V, 0.35, rng)
        bench(solver, "color%d" % V, cl, nv, a.timeout, rows)
    for n in (8, 10):
        cl, nv = php_sat(n)
        bench(solver, "php_sat%d" % n, cl, nv, a.timeout, rows)
    if a.big:
        for n in (10,):
            cl, nv = php_clauses(n)
            bench(solver, "php%d_%d" % (n + 1, n), cl, nv, a.timeout, rows)
        cl, nv = rand3sat(200, 4.4, rng)
        bench(solver, "r3_200_unsat", cl, nv, a.timeout, rows)

    # agreement: a wrong verdict is worse than a slow one
    bad = [r for r in rows if r.get("cav") and r["pv"] in ("SAT", "UNSAT") and r["pv"] != r["cav"]]
    if bad:
        print("\nsat_gap_bench: VERDICT MISMATCH: %s" % ", ".join(r["name"] for r in bad))
        return 1
    timeouts = [r["name"] for r in rows if r["ps"] is None]
    unknown = [r["name"] for r in rows if r["pv"] == "UNKNOWN"]
    print("\nsat_gap_bench: %d instances, %d verdict mismatches, %d timeouts, %d UNKNOWN"
          % (len(rows), len(bad), len(timeouts), len(unknown)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
