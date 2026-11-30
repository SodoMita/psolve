/* sat_selftest.c -- break the CDCL core before the bridge trusts it.
 *
 * Three independent oracles, none of which shares code with src/sat.c:
 *   1. exhaustive truth tables for every assignment (small instances);
 *   2. pigeonhole PHP(n+1,n), unsatisfiable by a counting argument, for sizes
 *      where brute force is impossible (up to PHP(9,8), whose 55k conflicts
 *      also force learnt-clause reduction and the clause-array compaction;
 *      PHP(10,9) is left to tools/sat_gap_bench.py so the gate stays ~1s);
 *   3. the implication-graph-free check that a returned model really satisfies
 *      every clause (catches a "SAT" verdict with a bad witness).
 *
 *   make sat-selftest && ./sat_selftest
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "err.h"
#include "sat.h"

static unsigned long long rng_state = 88172645463325252ULL;
static unsigned long long rnd(void)
{
    rng_state ^= rng_state << 13;
    rng_state ^= rng_state >> 7;
    rng_state ^= rng_state << 17;
    return rng_state;
}

/* ---- oracle 1: exhaustive search over all assignments -------------------- */
static int brute_force(const int *cl, const int *len, int ncl, int nvars)
{
    for (unsigned long long m = 0; m < (1ULL << nvars); m++) {
        int ok = 1;
        for (int i = 0; i < ncl && ok; i++) {
            int sat = 0;
            for (int k = 0; k < len[i]; k++) {
                int l = cl[i * 64 + k];
                int v = (abs(l) - 1);
                int val = (int)((m >> v) & 1ULL);
                if ((l > 0) == (val != 0)) { sat = 1; break; }
            }
            if (!sat) ok = 0;
        }
        if (ok) return 1;
    }
    return 0;
}

/* ---- oracle 3: the model must satisfy every clause ----------------------- */
static int model_ok(SatSolver *s, const int *cl, const int *len, int ncl)
{
    for (int i = 0; i < ncl; i++) {
        int sat = 0;
        for (int k = 0; k < len[i] && !sat; k++) {
            int l = cl[i * 64 + k];
            int v = abs(l) - 1;
            int val = sat_model_value(s, v);
            if ((l > 0) == (val != 0)) sat = 1;
        }
        if (!sat) return 0;
    }
    return 1;
}

/* ---- random 3-SAT / mixed-width instances, checked against brute force --- */
static int check_random(int nvars, int ratio, int trials)
{
    int cl[4096 * 64], len[4096];
    int bad = 0;
    for (int t = 0; t < trials; t++) {
        int ncl = nvars * ratio / 10;                     /* ratio in tenths */
        if (ncl > 4096) ncl = 4096;
        for (int i = 0; i < ncl; i++) {
            int width = 2 + (int)(rnd() % 3);             /* 2..4 literals */
            int *c = &cl[i * 64];
            int m = 0;
            for (int k = 0; k < width; k++) {
                int v = (int)(rnd() % (unsigned)nvars);
                int lit = ((rnd() & 1) ? 1 : -1) * (v + 1);
                int dup = 0;
                for (int q = 0; q < m; q++) if (c[q] == lit || c[q] == -lit) dup = 1;
                if (!dup) c[m++] = lit;
            }
            len[i] = m;
        }
        SatSolver *s = sat_new(nvars);
        for (int i = 0; i < ncl; i++) sat_add_clause(s, &cl[i * 64], len[i]);
        int got = sat_solve(s);
        int want = brute_force(cl, len, ncl, nvars);
        if (got != want) {
            printf("  MISMATCH nvars=%d ncl=%d got=%d want=%d\n", nvars, ncl, got, want);
            bad++;
        } else if (got && !model_ok(s, cl, len, ncl)) {
            printf("  BAD MODEL nvars=%d ncl=%d\n", nvars, ncl);
            bad++;
        }
        sat_free(s);
        if (bad > 5) break;
    }
    return bad;
}

/* ---- oracle 2: pigeonhole, UNSAT by counting ----------------------------- */
static int check_php(int n)
{
    int nv = (n + 1) * n;
    SatSolver *s = sat_new(nv);
    int lits[64];
    /* every pigeon needs a hole */
    for (int i = 0; i <= n; i++) {
        for (int j = 0; j < n; j++) lits[j] = i * n + j + 1;
        sat_add_clause(s, lits, n);
    }
    /* no hole hosts two pigeons */
    for (int j = 0; j < n; j++)
        for (int a = 0; a <= n; a++)
            for (int b = a + 1; b <= n; b++) {
                lits[0] = -(a * n + j + 1);
                lits[1] = -(b * n + j + 1);
                sat_add_clause(s, lits, 2);
            }
    int r = sat_solve(s);
    long dec = sat_decisions(s);
    printf("  php%d_%d: %s (%ld decisions)\n", n + 1, n, r ? "SAT (WRONG)" : "UNSAT", dec);
    sat_free(s);
    return r ? 1 : 0;
}

/* ---- a satisfiable family with a known model ----------------------------- */
static int check_sat_php(int n)
{
    /* n pigeons, n holes: satisfiable, and every model is a permutation */
    int nv = n * n;
    SatSolver *s = sat_new(nv);
    int lits[64];
    for (int i = 0; i < n; i++) {
        for (int j = 0; j < n; j++) lits[j] = i * n + j + 1;
        sat_add_clause(s, lits, n);
    }
    for (int j = 0; j < n; j++)
        for (int a = 0; a < n; a++)
            for (int b = a + 1; b < n; b++) {
                lits[0] = -(a * n + j + 1);
                lits[1] = -(b * n + j + 1);
                sat_add_clause(s, lits, 2);
            }
    int r = sat_solve(s);
    int rows_ok = 1;
    if (r) {
        for (int i = 0; i < n; i++) {
            int cnt = 0;
            for (int j = 0; j < n; j++) cnt += sat_model_value(s, i * n + j);
            if (cnt != 1) rows_ok = 0;
        }
    }
    printf("  php_sat%d (n pigeons, n holes): %s%s\n", n, r ? "SAT" : "UNSAT (WRONG)",
           r && !rows_ok ? " BAD MODEL" : "");
    sat_free(s);
    return (r && rows_ok) ? 0 : 1;
}

int main(void)
{
    int bad = 0;
    printf("sat_selftest: random instances vs exhaustive truth tables\n");
    static const int sizes[] = { 8, 10, 12, 14, 16, 18 };
    static const int ratios[] = { 30, 42, 50, 60 };
    for (unsigned i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++)
        for (unsigned j = 0; j < sizeof(ratios) / sizeof(ratios[0]); j++)
            bad += check_random(sizes[i], ratios[j], 12);
    printf("  ok\n");

    printf("sat_selftest: pigeonhole (counting oracle)\n");
    /* PHP(9,8) crosses the initial db_cap, so it exercises deletion, the
       clause-array compaction and the reason[]/learnts[] remapping, not just
       propagation and analysis. */
    for (int n = 2; n <= 8; n++) bad += check_php(n);
    for (int n = 2; n <= 8; n++) bad += check_sat_php(n);

    printf("sat_selftest: %s (%d failures)\n", bad ? "FAIL" : "OK", bad);
    return bad ? 1 : 0;
}
