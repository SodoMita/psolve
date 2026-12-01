/* CDCL SAT core -- see src/sat.h for the contract.
 *
 * The implementation follows the standard MiniSat architecture, written out
 * explicitly: literals are `2*var | sign`, clauses live in a flat array so a
 * "clause reference" is just an index (which keeps `reason[]` valid across
 * reallocation), watch lists hold clause indices, and the VSIDS heap is an
 * indexed binary max-heap.  Nothing here depends on the LP/MIP machinery.
 *
 * Invariants that the correctness of the whole solver rests on:
 *   - a clause keeps its two watched literals in lits[0] and lits[1];
 *   - when a clause is used as a reason, the literal it implied is lits[0];
 *   - `level[v]`/`reason[v]` are only meaningful while v is assigned;
 *   - a deleted (reduced) clause is never watched again: watch lists are
 *     rebuilt from scratch after a reduction, so no stale index can survive;
 *   - decision levels are `0..dlevel`, level L starting at trail_lim[L].
 */

#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "err.h"
#include "sat.h"

#define SAT_L_UNDEF (-1)          /* value marker for an unassigned variable */

/* Clause layout: literals in `lits[0..size-1]`.  The first two literals are
   the watched ones by invariant (they are swapped as propagation advances),
   which is what lets reduction look only at `lits[0]`/`lits[1]`. */
typedef struct {
    int   *lits;
    int    size;
    int    cap;
    int    learnt;      /* 0 = problem clause, never deleted */
    int    deleted;     /* removed by reduction; kept so reason[] stays valid */
    int    lbd;         /* literal-block distance of a learnt clause */
    double act;         /* activity (learnt clauses only) */
} SatClause;

/* One watcher: the clause, plus the literal that was watched *opposite* to
   this entry (the "blocker").  Propagating through a watch list is the hot
   loop (>=95% of runtime on pigeonhole), and with the blocker stored inline a
   satisfied clause costs one array read instead of a cache-missing load of
   the clause header and its first two literals. */
typedef struct { int ci; int blk; } SatWatch;

typedef struct {
    SatWatch *v;
    int  n;
    int  cap;
} SatVec;

struct SatSolver {
    int nvars;
    /* clauses */
    SatClause *cs;
    int ncs, cscap;
    int nproblem, nlearnt;
    SatVec *watches;            /* 2*nvars watch lists of clause indices */
    /* assignment */
    signed char *assigns;       /* SAT_L_UNDEF / 0 / 1 per variable */
    signed char *polarity;      /* saved phase (1 = true) for phase saving */
    int *level;
    int *reason;                /* clause index or -1 (decision / unit) */
    int *trail;
    int trail_sz, trail_cap;
    int *trail_lim;             /* start offset of each decision level */
    int trail_lim_cap;
    int dlevel;                 /* current decision level */
    int qhead;
    /* VSIDS */
    double *activity;
    double var_inc, var_decay;
    int *heap;                  /* variables ordered by activity (max-heap) */
    int *heap_pos;              /* position in the heap, -1 = not queued */
    int heap_sz, heap_cap;
    int *seen;                  /* analyze() scratch */
    int *lbd_mark;              /* compute_lbd scratch, stamped by lbd_stamp */
    int  lbd_stamp;
    /* learnt-clause bookkeeping */
    int    *learnts;            /* indices of learnt clauses (for reduction) */
    int     nlearnts, learntscap;
    double  cla_inc, cla_decay;
    /* search state */
    int  db_cap;                /* learnt-clause budget, grows per reduction */
    int  ok;                    /* 0 once an empty clause is derived */
    long decisions, propagations, conflicts, restarts, reductions;
    double lbd_fast, lbd_slow;  /* Glucose-style moving averages of the LBD */
    long   conflicts_at_restart;
    long   conflict_budget;     /* 0 = unlimited (see sat_set_conflict_budget) */
};

/* ---------------------------------------------------------------- utilities */

static int sat_lit_var(int l) { return l >> 1; }
static int sat_lit_neg(int l) { return l & 1; }
static int sat_mk_lit(int v, int neg) { return (v << 1) | (neg ? 1 : 0); }

static void sat_vec_push(SatVec *w, int ci, int blk)
{
    if (w->n == w->cap) {
        w->cap = w->cap ? w->cap * 2 : 4;
        w->v = (SatWatch *)psolve_realloc((void **)&w->v, (size_t)w->cap * sizeof(SatWatch));
    }
    w->v[w->n].ci = ci;
    w->v[w->n].blk = blk;
    w->n++;
}

/* value of a literal under the current assignment */
static int sat_lit_value(const SatSolver *s, int l)
{
    int val = s->assigns[sat_lit_var(l)];
    if (val == SAT_L_UNDEF) return SAT_L_UNDEF;
    return sat_lit_neg(l) ? !val : val;
}

/* ---------------------------------------------------------------- VSIDS heap */

static int sat_act_gt(const SatSolver *s, int a, int b)
{
    /* ties broken by variable index so the search is deterministic */
    if (s->activity[a] > s->activity[b]) return 1;
    if (s->activity[a] < s->activity[b]) return 0;
    return a < b;
}

static void sat_heap_up(SatSolver *s, int i)
{
    int v = s->heap[i];
    while (i > 0) {
        int parent = (i - 1) / 2;
        if (!sat_act_gt(s, v, s->heap[parent])) break;
        s->heap[i] = s->heap[parent];
        s->heap_pos[s->heap[i]] = i;
        i = parent;
    }
    s->heap[i] = v;
    s->heap_pos[v] = i;
}

static void sat_heap_down(SatSolver *s, int i)
{
    int v = s->heap[i];
    for (;;) {
        int child = 2 * i + 1;
        if (child >= s->heap_sz) break;
        if (child + 1 < s->heap_sz && sat_act_gt(s, s->heap[child + 1], s->heap[child])) child++;
        if (!sat_act_gt(s, s->heap[child], v)) break;
        s->heap[i] = s->heap[child];
        s->heap_pos[s->heap[i]] = i;
        i = child;
    }
    s->heap[i] = v;
    s->heap_pos[v] = i;
}

static void sat_heap_insert(SatSolver *s, int v)
{
    if (s->heap_pos[v] >= 0) return;
    if (s->heap_sz == s->heap_cap) {
        s->heap_cap = s->heap_cap ? s->heap_cap * 2 : 16;
        s->heap = (int *)psolve_realloc((void **)&s->heap, (size_t)s->heap_cap * sizeof(int));
    }
    s->heap[s->heap_sz] = v;
    s->heap_pos[v] = s->heap_sz;
    s->heap_sz++;
    sat_heap_up(s, s->heap_sz - 1);
}

static void sat_heap_remove(SatSolver *s, int v)
{
    int pos = s->heap_pos[v];
    if (pos < 0) return;
    s->heap_pos[v] = -1;
    s->heap_sz--;
    if (pos == s->heap_sz) return;
    s->heap[pos] = s->heap[s->heap_sz];
    s->heap_pos[s->heap[pos]] = pos;
    sat_heap_down(s, pos);
    sat_heap_up(s, pos);
}

/* activity rescale: keeps the floating-point magnitudes bounded */
static void sat_activity_rescale(SatSolver *s)
{
    for (int v = 0; v < s->nvars; v++) s->activity[v] *= 1e-100;  /* TOLSHEET TOL-SAT-ACTRESCALE */
    s->var_inc *= 1e-100;                                         /* TOLSHEET TOL-SAT-ACTRESCALE */
}

static void sat_clause_activity_rescale(SatSolver *s)
{
    for (int i = 0; i < s->ncs; i++) s->cs[i].act *= 1e-100;      /* TOLSHEET TOL-SAT-ACTRESCALE */
    s->cla_inc *= 1e-100;                                         /* TOLSHEET TOL-SAT-ACTRESCALE */
}

static void sat_bump_var(SatSolver *s, int v)
{
    if ((s->activity[v] += s->var_inc) > 1e100) sat_activity_rescale(s);  /* TOLSHEET TOL-SAT-ACTRESCALE */
    if (s->heap_pos[v] >= 0) sat_heap_up(s, s->heap_pos[v]);
}

static void sat_bump_clause(SatSolver *s, int ci)
{
    SatClause *c = &s->cs[ci];
    if (!c->learnt) return;
    if ((c->act += s->cla_inc) > 1e20) sat_clause_activity_rescale(s);   /* TOLSHEET TOL-SAT-ACTRESCALE */
}

/* ---------------------------------------------------------------- clauses */

static int sat_new_clause(SatSolver *s, int size, int learnt)
{
    if (s->ncs == s->cscap) {
        s->cscap = s->cscap ? s->cscap * 2 : 64;
        s->cs = (SatClause *)psolve_realloc((void **)&s->cs, (size_t)s->cscap * sizeof(SatClause));
    }
    int ci = s->ncs++;
    SatClause *c = &s->cs[ci];
    memset(c, 0, sizeof(*c));
    c->cap = size > 0 ? size : 1;
    c->lits = (int *)psolve_malloc((size_t)c->cap * sizeof(int));
    c->size = size;
    c->learnt = learnt;
    if (learnt) {
        if (s->nlearnts == s->learntscap) {
            s->learntscap = s->learntscap ? s->learntscap * 2 : 64;
            s->learnts = (int *)psolve_realloc((void **)&s->learnts,
                                               (size_t)s->learntscap * sizeof(int));
        }
        s->learnts[s->nlearnts++] = ci;
        s->nlearnt++;
    } else {
        s->nproblem++;
    }
    return ci;
}

/* watch a clause on its first two literals */
static void sat_attach(SatSolver *s, int ci)
{
    SatClause *c = &s->cs[ci];
    sat_vec_push(&s->watches[c->lits[0] ^ 1], ci, c->lits[1]);
    sat_vec_push(&s->watches[c->lits[1] ^ 1], ci, c->lits[0]);
}

/* Rebuild every watch list from the surviving clauses.  Reduction uses this
   instead of surgical detaching, so no stale clause index can outlive a
   deletion (a stale watcher would be a wrong answer, not a slowdown). */
static void sat_rebuild_watches(SatSolver *s)
{
    for (int l = 0; l < 2 * s->nvars; l++) s->watches[l].n = 0;
    for (int i = 0; i < s->ncs; i++) {
        SatClause *c = &s->cs[i];
        if (c->deleted || c->size < 2) continue;
        sat_vec_push(&s->watches[c->lits[0] ^ 1], i, c->lits[1]);
        sat_vec_push(&s->watches[c->lits[1] ^ 1], i, c->lits[0]);
    }
}

/* ---------------------------------------------------------------- assignment */

static void sat_unchecked_enqueue(SatSolver *s, int l, int from)
{
    int v = sat_lit_var(l);
    s->assigns[v] = (signed char)(sat_lit_neg(l) ? 0 : 1);
    s->level[v] = s->dlevel;
    s->reason[v] = from;
    if (s->trail_sz == s->trail_cap) {
        s->trail_cap = s->trail_cap ? s->trail_cap * 2 : 64;
        s->trail = (int *)psolve_realloc((void **)&s->trail, (size_t)s->trail_cap * sizeof(int));
    }
    s->trail[s->trail_sz++] = l;
    sat_heap_remove(s, v);
}

static void sat_new_decision_level(SatSolver *s)
{
    if (s->dlevel + 1 >= s->trail_lim_cap) {
        s->trail_lim_cap = s->trail_lim_cap ? s->trail_lim_cap * 2 : 16;
        s->trail_lim = (int *)psolve_realloc((void **)&s->trail_lim,
                                             (size_t)s->trail_lim_cap * sizeof(int));
    }
    s->dlevel++;
    s->trail_lim[s->dlevel] = s->trail_sz;
}

/* Undo every assignment above decision level `lvl`.  Watches are untouched
   (their invariant holds under unassignment); the saved phase becomes the
   value that was just undone, which is what makes phase saving work. */
static void sat_cancel_until(SatSolver *s, int lvl)
{
    if (s->dlevel <= lvl) return;
    int lim = s->trail_lim[lvl + 1];
    for (int i = s->trail_sz - 1; i >= lim; i--) {
        int v = sat_lit_var(s->trail[i]);
        s->polarity[v] = s->assigns[v];
        s->assigns[v] = SAT_L_UNDEF;
        s->reason[v] = -1;
        sat_heap_insert(s, v);
    }
    s->trail_sz = lim;
    s->dlevel = lvl;
    s->qhead = s->trail_sz;
}

/* ---------------------------------------------------------------- propagate */

/* Two-watched-literal unit propagation.  Returns the index of a conflicting
   clause, or -1 when the assignment reaches a fixpoint.
 *
 * `ws->n` is re-read on every iteration: moving a watch whose new literal is
 * `p` (the literal just made true) appends to the very list being compacted,
 * and that appended entry must be visited (and kept) in this same pass.
 */
static int sat_propagate(SatSolver *s)
{
    int confl = -1;
    while (s->qhead < s->trail_sz) {
        int p = s->trail[s->qhead++];
        int fl = p ^ 1;                        /* the literal that became false */
        /* watch lists are keyed by ~(watched literal), so the list to scan is
           the one keyed by the literal that just became TRUE */
        SatVec *ws = &s->watches[p];
        int i = 0, j = 0;
        s->propagations++;
        while (i < ws->n) {
            SatWatch w = ws->v[i++];
            if (sat_lit_value(s, w.blk) == 1) {     /* blocker true: satisfied */
                ws->v[j++] = w;
                continue;
            }
            int ci = w.ci;
            SatClause *c = &s->cs[ci];
            if (c->deleted) continue;          /* cannot happen after a rebuild */
            int l0 = c->lits[0], l1 = c->lits[1];
            if (l0 == fl) {                    /* keep the false literal in slot 1 */
                c->lits[0] = l1;
                c->lits[1] = l0;
                l0 = c->lits[0];
                l1 = c->lits[1];
            } else if (l1 != fl) {
                continue;                      /* re-watched elsewhere: unaffected */
            }
            if (sat_lit_value(s, l0) == 1) {   /* the other watch is already true */
                w.blk = l0;
                ws->v[j++] = w;
                continue;
            }
            int k = 2;
            for (; k < c->size; k++)
                if (sat_lit_value(s, c->lits[k]) != 0) break;
            if (k < c->size) {                 /* move the watch to c->lits[k] */
                c->lits[1] = c->lits[k];
                c->lits[k] = l1;
                sat_vec_push(&s->watches[c->lits[1] ^ 1], ci, l0);
                continue;
            }
            /* every other literal is false: unit or conflict */
            w.blk = l0;
            ws->v[j++] = w;
            if (sat_lit_value(s, l0) == 0) {
                confl = ci;
                while (i < ws->n) ws->v[j++] = ws->v[i++];
                break;
            }
            sat_unchecked_enqueue(s, l0, ci);
        }
        ws->n = j;
        if (confl >= 0) { s->qhead = s->trail_sz; break; }
    }
    return confl;
}

/* ---------------------------------------------------------------- analysis */

/* LBD of a learnt clause: the number of distinct decision levels it spans. */
static int sat_compute_lbd(SatSolver *s, const int *lits, int n)
{
    if (++s->lbd_stamp <= 0) {                 /* stamp wrapped: clear marks */
        memset(s->lbd_mark, 0, (size_t)(s->nvars + 1) * sizeof(int));
        s->lbd_stamp = 1;
    }
    int lbd = 0;
    for (int i = 0; i < n; i++) {
        int lv = s->level[sat_lit_var(lits[i])];
        if (lv < 0) lv = 0;
        if (lv > s->nvars) lv = s->nvars;
        if (s->lbd_mark[lv] != s->lbd_stamp) {
            s->lbd_mark[lv] = s->lbd_stamp;
            lbd++;
        }
    }
    return lbd;
}

/* 1-UIP conflict analysis.
 *
 * Walks the implication graph backwards from `confl` at the current decision
 * level, collecting the literals of the first unique implication point and
 * marking each visited variable in `seen`.  The learnt clause is written to
 * `out` (asserting literal first, second literal at the backjump level) and
 * the backjump level is returned.
 */
static int sat_analyze(SatSolver *s, int confl, int *out, int *out_size)
{
    int pathC = 0, p = -1, n = 0;
    int idx = s->trail_sz - 1;
    out[n++] = -1;                             /* placeholder for the UIP */

    do {
        SatClause *c = &s->cs[confl];
        if (c->learnt) sat_bump_clause(s, confl);
        /* the literal implied by this clause is lits[0]; skip it in the scan */
        for (int i = (p == -1 ? 0 : 1); i < c->size; i++) {
            int q = c->lits[i];
            int v = sat_lit_var(q);
            if (s->seen[v] || s->level[v] == 0) continue;
            sat_bump_var(s, v);
            s->seen[v] = 1;
            if (s->level[v] >= s->dlevel) pathC++;
            else out[n++] = q;
        }
        while (!s->seen[sat_lit_var(s->trail[idx])]) idx--;
        p = s->trail[idx--];
        confl = s->reason[sat_lit_var(p)];
        s->seen[sat_lit_var(p)] = 0;
        pathC--;
    } while (pathC > 0);

    out[0] = p ^ 1;                            /* the asserting literal */

    /* Local clause minimization: a literal q is redundant when every literal
       of its reason clause is either at level 0 or already in the learnt
       clause (resolving q out again gives a clause implied by the formula).
       `seen` currently marks exactly the learnt clause's literals: the
       current-level variables visited on the way to the UIP were unmarked as
       they were consumed above.  Shorter clauses propagate better and are
       cheaper to keep, and the backjump level must be recomputed afterwards
       because the dropped literal may have carried the second-highest level. */
    if (n > 1) {
        int j = 1;
        for (int i = 1; i < n; i++) {
            int q = out[i];
            int v = sat_lit_var(q);
            int r = s->reason[v];
            int keep = 1;
            if (r >= 0) {
                keep = 0;
                SatClause *rc = &s->cs[r];
                for (int k = 1; k < rc->size; k++) {   /* rc->lits[0] is ~q */
                    int u = sat_lit_var(rc->lits[k]);
                    if (s->level[u] > 0 && !s->seen[u]) { keep = 1; break; }
                }
            }
            if (keep) out[j++] = q;
            else s->seen[v] = 0;                       /* no longer in the clause */
        }
        n = j;
    }

    /* backjump level: the highest level among the non-asserting literals */
    int btlevel = 0;
    if (n > 1) {
        int max_i = 1;
        for (int i = 2; i < n; i++)
            if (s->level[sat_lit_var(out[i])] > s->level[sat_lit_var(out[max_i])]) max_i = i;
        int tmp = out[1];
        out[1] = out[max_i];
        out[max_i] = tmp;
        btlevel = s->level[sat_lit_var(out[1])];
    }

    /* clear every mark we set: the learnt clause's, plus the current level's
       trail (those variables were visited while resolving) */
    for (int i = 0; i < n; i++) s->seen[sat_lit_var(out[i])] = 0;
    for (int i = s->trail_lim[s->dlevel]; i < s->trail_sz; i++)
        s->seen[sat_lit_var(s->trail[i])] = 0;

    *out_size = n;
    return btlevel;
}

/* ---------------------------------------------------------------- reduction */

/* Drop learnt clauses that are not doing structural work: keep everything with
   LBD <= 4, everything binary, and anything currently used as a reason.  The
   database is kept at `db_cap` clauses and that cap grows by an eighth per
   reduction: a fixed cap starves long searches (Glucose/CaDiCaL both let the
   learnt DB grow with the conflict count), while no cap at all grows
   propagation cost without bound.  The
   candidates are sorted once (higher LBD first, then lower activity) instead of
   rescanning for a maximum per deletion -- the quadratic form cost more than
   the search on pigeonhole instances (php8_7: 6307 conflicts, 44 us/node). */
typedef struct { int ci; int lbd; double act; } SatCand;

static int sat_cand_cmp(const void *pa, const void *pb)
{
    const SatCand *a = (const SatCand *)pa, *b = (const SatCand *)pb;
    if (a->lbd != b->lbd) return b->lbd - a->lbd;      /* worst LBD first */
    if (a->act < b->act) return -1;                    /* then least active */
    if (a->act > b->act) return 1;
    return a->ci - b->ci;                              /* deterministic */
}

static int sat_clause_locked(const SatSolver *s, int ci)
{
    const SatClause *c = &s->cs[ci];
    for (int k = 0; k < c->size; k++) {
        int v = sat_lit_var(c->lits[k]);
        if (s->reason[v] == ci && s->assigns[v] != SAT_L_UNDEF &&
            sat_lit_value(s, c->lits[k]) == 1) return 1;
    }
    return 0;
}

static void sat_reduce_db(SatSolver *s)
{
    if (s->nlearnts < s->db_cap) return;
    SatCand *cand = (SatCand *)psolve_malloc((size_t)s->nlearnts * sizeof(SatCand));
    int ncand = 0;
    for (int i = 0; i < s->nlearnts; i++) {
        int ci = s->learnts[i];
        SatClause *c = &s->cs[ci];
        if (c->deleted || c->size <= 2 || c->lbd <= 4) continue;
        if (sat_clause_locked(s, ci)) continue;
        cand[ncand].ci = ci;
        cand[ncand].lbd = c->lbd;
        cand[ncand].act = c->act;
        ncand++;
    }
    int limit = ncand / 2;              /* half of the deletable clauses */
    if (limit > ncand) limit = ncand;
    int dropped = 0;
    if (limit > 0) {
        qsort(cand, (size_t)ncand, sizeof(SatCand), sat_cand_cmp);
        for (int i = 0; i < limit; i++) {
            s->cs[cand[i].ci].deleted = 1;
            s->nlearnt--;
            dropped++;
        }
    }
    psolve_free(cand);
    if (!dropped) return;
    /* Compact the clause array itself, not just learnts[]: leaving the dead
       slots in place made every later sat_rebuild_watches() walk the whole
       ever-growing array, so the reduction cost grew with the total number of
       conflicts ever seen and throughput decayed (php10_9: 67k -> 39k
       conflicts/s after 2.5M clauses, most of them tombstones).  Live clauses
       move down, the deleted ones release their literal arrays, and every
       clause index the search still holds (learnts[] and the trail's reasons)
       is remapped in place. */
    int *map = (int *)psolve_malloc((size_t)s->ncs * sizeof(int));
    int j = 0;
    for (int i = 0; i < s->ncs; i++) {
        if (s->cs[i].deleted) {
            psolve_free(s->cs[i].lits);
            s->cs[i].lits = NULL;
            map[i] = -1;
        } else {
            map[i] = j;
            if (j != i) s->cs[j] = s->cs[i];
            j++;
        }
    }
    s->ncs = j;
    for (int v = 0; v < s->nvars; v++)
        if (s->reason[v] >= 0) s->reason[v] = map[s->reason[v]];
    int k = 0;
    for (int i = 0; i < s->nlearnts; i++)
        if (map[s->learnts[i]] >= 0) s->learnts[k++] = map[s->learnts[i]];
    s->nlearnts = k;
    psolve_free(map);
    sat_rebuild_watches(s);
    s->reductions++;
}

/* ---------------------------------------------------------------- search */

static double sat_luby(double y, int x)
{
    int size, seq;
    for (size = 1, seq = 0; size < x + 1; seq++, size = 2 * size + 1) { }
    while (size - 1 != x) {
        size = (size - 1) >> 1;
        seq--;
        x = x % size;
    }
    return pow(y, seq);
}

SatSolver *sat_new(int nvars)
{
    if (nvars < 0) return NULL;
    SatSolver *s = (SatSolver *)psolve_calloc(1, sizeof(SatSolver));
    s->nvars = nvars;
    size_t n = (size_t)(nvars ? nvars : 1);
    s->assigns = (signed char *)psolve_malloc(n);
    s->polarity = (signed char *)psolve_malloc(n);
    s->level = (int *)psolve_malloc(n * sizeof(int));
    s->reason = (int *)psolve_malloc(n * sizeof(int));
    s->activity = (double *)psolve_malloc(n * sizeof(double));
    s->heap_pos = (int *)psolve_malloc(n * sizeof(int));
    s->seen = (int *)psolve_calloc(n, sizeof(int));
    s->lbd_mark = (int *)psolve_calloc((size_t)nvars + 1, sizeof(int));
    s->watches = (SatVec *)psolve_calloc((size_t)(nvars > 0 ? 2 * nvars : 2), sizeof(SatVec));
    for (int v = 0; v < nvars; v++) {
        s->assigns[v] = SAT_L_UNDEF;
        s->polarity[v] = 1;                 /* phase saving starts positive */
        s->level[v] = 0;
        s->reason[v] = -1;
        s->activity[v] = 0.0;
        s->heap_pos[v] = -1;
    }
    s->trail_lim_cap = 8;
    s->trail_lim = (int *)psolve_malloc((size_t)s->trail_lim_cap * sizeof(int));
    s->trail_lim[0] = 0;
    s->var_inc = 1.0;
    s->var_decay = 0.95;
    s->cla_inc = 1.0;
    s->cla_decay = 0.999;
    s->db_cap = 3000;
    s->ok = 1;
    for (int v = 0; v < nvars; v++) sat_heap_insert(s, v);
    return s;
}

void sat_free(SatSolver *s)
{
    if (!s) return;
    for (int i = 0; i < s->ncs; i++) psolve_free(s->cs[i].lits);
    psolve_free(s->cs);
    if (s->watches) {
        for (int l = 0; l < 2 * s->nvars; l++) psolve_free(s->watches[l].v);
        psolve_free(s->watches);
    }
    psolve_free(s->assigns);
    psolve_free(s->polarity);
    psolve_free(s->level);
    psolve_free(s->reason);
    psolve_free(s->activity);
    psolve_free(s->heap);
    psolve_free(s->heap_pos);
    psolve_free(s->seen);
    psolve_free(s->lbd_mark);
    psolve_free(s->trail);
    psolve_free(s->trail_lim);
    psolve_free(s->learnts);
    psolve_free(s);
}

void sat_set_conflict_budget(SatSolver *s, long limit)
{
    if (s) s->conflict_budget = limit > 0 ? limit : 0;
}

void sat_add_clause(SatSolver *s, const int *lits, int n)
{
    if (!s || !s->ok) return;
    /* Clauses are added at level 0.  The non-incremental caller never notices,
       but all-model enumeration drives the solver in a loop (solve, print, add
       a blocking clause, solve again), and an assignment left over from the
       previous model would silently violate the new clause: nothing would
       propagate it and the search would continue from a stale state. */
    sat_cancel_until(s, 0);
    int *tmp = (int *)psolve_malloc((size_t)(n > 0 ? n : 1) * sizeof(int));
    int m = 0, satisfied = 0;
    for (int i = 0; i < n; i++) {
        /* API contract: literals are +-(var+1); the core works on 2*var|sign */
        int in = lits[i];
        int v = (in > 0 ? in : -in) - 1;
        if (v < 0 || v >= s->nvars) continue;  /* out of range: caller bug */
        int l = sat_mk_lit(v, in < 0);
        if (sat_lit_value(s, l) == 1) satisfied = 1;
        int dup = 0;
        for (int j = 0; j < m; j++) {
            if (tmp[j] == l) { dup = 1; break; }
            if (tmp[j] == (l ^ 1)) {           /* tautology: always satisfied */
                psolve_free(tmp);
                return;
            }
        }
        if (!dup) tmp[m++] = l;
    }
    if (m == 0) {                              /* empty clause: UNSAT */
        s->ok = 0;
        psolve_free(tmp);
        return;
    }
    if (satisfied) {                           /* settled at level 0: skip */
        psolve_free(tmp);
        return;
    }
    if (m == 1) {
        int val = sat_lit_value(s, tmp[0]);
        if (val == 0) { s->ok = 0; psolve_free(tmp); return; }
        if (val == SAT_L_UNDEF) sat_unchecked_enqueue(s, tmp[0], -1);
        psolve_free(tmp);
        return;
    }
    /* Watch only literals that are not false at level 0.  A watch sitting on a
       literal that is *already* false never fires -- propagation only reacts to
       a literal becoming false -- so a clause added with two false watches
       would be silently unenforced and the search could return a model that
       violates it.  Enumerating all models adds clauses exactly like that
       (after a few models the level-0 units pin part of the assignment). */
    int first = 0;
    for (int k = 0; k < m; k++) {
        if (sat_lit_value(s, tmp[k]) != 0) {
            int t = tmp[k]; tmp[k] = tmp[first]; tmp[first] = t; first++;
        }
    }
    int ci = sat_new_clause(s, m, 0);
    memcpy(s->cs[ci].lits, tmp, (size_t)m * sizeof(int));
    sat_attach(s, ci);
    /* The new clause has to take effect *now*: a caller that adds clauses while
       the solver is at level 0 (all-model enumeration does exactly that) would
       otherwise leave a unit or a falsified clause in the watch lists with
       nothing to trigger it, and the search -- finding every variable assigned
       -- would report the previous model again.  `first` counts the literals
       that are not false at level 0; all of them are unassigned, because a true
       literal returned above. */
    if (first == 0) { psolve_free(tmp); s->ok = 0; return; }   /* falsified */
    if (first == 1) sat_unchecked_enqueue(s, tmp[0], ci);      /* unit */
    psolve_free(tmp);
}

int sat_solve(SatSolver *s)
{
    if (!s || !s->ok) return 0;
    if (sat_propagate(s) >= 0) return 0;       /* level-0 conflict: UNSAT */

    int *learnt = (int *)psolve_malloc((size_t)(s->nvars + 8) * sizeof(int));
    const long restart_base = 100;
    int restart_idx = 1;

    for (;;) {
        /* An external budget (the CLI's -t arms one) must bound this lane too:
           a pigeonhole instance that outruns the deadline used to run until
           something outside killed the process, ignoring -t entirely.  Checked
           every 256 conflicts, the same cadence as the LP solver's stop polls. */
        if ((s->conflicts & 255) == 0 && psolve_stop()) {
            psolve_free(learnt);
            return 2;                       /* stopped: neither SAT nor UNSAT */
        }
        /* A conflict budget (-n on the CLI) bounds this lane the same way: the
           flag used to be ignored here, so `-n 100` on a hard instance ran to
           completion (or until killed) with no budget at all. */
        if (s->conflict_budget > 0 && s->conflicts >= s->conflict_budget) {
            psolve_free(learnt);
            return 2;
        }
        int confl = sat_propagate(s);
        if (confl >= 0) {
            s->conflicts++;
            if (s->dlevel == 0) {              /* root conflict: UNSAT */
                psolve_free(learnt);
                return 0;
            }
            int lsize = 0;
            int btlevel = sat_analyze(s, confl, learnt, &lsize);
            s->var_inc /= s->var_decay;        /* decay the activities */
            s->cla_inc /= s->cla_decay;
            sat_cancel_until(s, btlevel);
            if (lsize == 1) {
                sat_unchecked_enqueue(s, learnt[0], -1);
            } else {
                int ci = sat_new_clause(s, lsize, 1);
                memcpy(s->cs[ci].lits, learnt, (size_t)lsize * sizeof(int));
                int lbd = sat_compute_lbd(s, learnt, lsize);
                s->cs[ci].lbd = lbd;
                if (s->conflicts == 1) { s->lbd_fast = s->lbd_slow = (double)lbd; }
                else {
                    s->lbd_fast += ((double)lbd - s->lbd_fast) * 0.03;
                    s->lbd_slow += ((double)lbd - s->lbd_slow) * 0.0003;
                }
                sat_attach(s, ci);
                sat_bump_clause(s, ci);
                sat_unchecked_enqueue(s, learnt[0], ci);
            }
            /* Restart when the recent LBD average degrades against the long
               run (Glucose), and fall back to the Luby schedule when the
               averages are uninformative.  A stale-LBD restart is what keeps
               pigeonhole/structured instances from thrashing. */
            double ema_fast = s->lbd_fast, ema_slow = s->lbd_slow;
            if (ema_fast > 1.25 * ema_slow &&
                s->conflicts - s->conflicts_at_restart >= 50) {
                s->conflicts_at_restart = s->conflicts;
                s->restarts++;
                sat_cancel_until(s, 0);
            } else if (s->conflicts - s->conflicts_at_restart >=
                       (long)(sat_luby(2.0, restart_idx) * (double)restart_base)) {
                s->conflicts_at_restart = s->conflicts;
                restart_idx++;
                s->restarts++;
                sat_cancel_until(s, 0);
            }
            if (s->nlearnts >= s->db_cap) {
                sat_reduce_db(s);
                s->db_cap += s->db_cap / 8;
                if (s->db_cap > 200000) s->db_cap = 200000;
            }
            continue;
        }
        /* no conflict: take the highest-activity unassigned variable */
        int next = -1;
        while (s->heap_sz > 0) {
            int v = s->heap[0];
            if (s->assigns[v] != SAT_L_UNDEF) { sat_heap_remove(s, v); continue; }
            next = v;
            break;
        }
        if (next < 0) {                        /* every variable assigned */
            psolve_free(learnt);
            return 1;
        }
        s->decisions++;
        sat_new_decision_level(s);
        sat_unchecked_enqueue(s, sat_mk_lit(next, s->polarity[next] ? 0 : 1), -1);
    }
}

int sat_model_value(const SatSolver *s, int v)
{
    if (!s || v < 0 || v >= s->nvars) return 0;
    return s->assigns[v] == 1 ? 1 : 0;
}

long sat_decisions(const SatSolver *s) { return s ? s->decisions : 0; }
long sat_propagations(const SatSolver *s) { return s ? s->propagations : 0; }
long sat_conflicts(const SatSolver *s) { return s ? s->conflicts : 0; }
