#ifndef PSOLVE_SAT_H
#define PSOLVE_SAT_H

/* CDCL SAT core (2026-11-25).
 *
 * A from-scratch conflict-driven clause-learning solver for pure Boolean
 * models: two-watched-literal propagation, VSIDS activity with phase saving,
 * 1-UIP clause learning with non-chronological backjumping, Luby restarts and
 * LBD-based learnt-clause reduction.  It exists because the FlatZinc bridge
 * previously sent clause models to the finite-domain CP engine (full rescan,
 * per-branch domain copy, no learning) or to LP-based branch-and-bound; both
 * are 10x-10^4x behind a CDCL solver on clause search (docs/SAT_GAP.md).
 *
 * Usage: sat_new(nvars) -> sat_add_clause() for every clause -> sat_solve().
 * Variables are 0-based internally and 1-based in the literal encoding, so a
 * caller holding its own 0-based variable indices passes +-(v+1).
 *
 *   SatSolver *s = sat_new(n);
 *   int lits[3] = {1, -2, 3};
 *   sat_add_clause(s, lits, 3);
 *   int r = sat_solve(s);              // 1 = SAT, 0 = UNSAT
 *   int v = sat_model_value(s, 0);     // 0/1 after SAT
 *   sat_free(s);
 *
 * The solver is sound and complete: sat_solve() returns 0 only when the
 * clause set is unsatisfiable (level-0 conflict after exhaustive learning).
 */

typedef struct SatSolver SatSolver;

/* Allocate a solver over `nvars` Boolean variables (indices 0..nvars-1). */
SatSolver *sat_new(int nvars);

/* Stop the search once `limit` conflicts have been spent (0/negative =
 * unlimited).  A budget-stopped run returns 2 from sat_solve(), exactly like a
 * deadline stop: it proves nothing and must not be reported as UNSAT. */
void sat_set_conflict_budget(SatSolver *s, long limit);

/* Add one clause.  `lits` holds literals as +-(var+1).  Duplicate literals and
 * tautologies are absorbed (a tautological clause is dropped); an empty clause
 * makes the instance immediately unsatisfiable. */
void sat_add_clause(SatSolver *s, const int *lits, int n);

/* Solve.  Returns 1 for satisfiable, 0 for unsatisfiable, and 2 when an
 * external budget stopped it (psolve_stop() set, e.g. the CLI's -t deadline).
 * A stopped run proves NOTHING: 2 is not UNSAT and must never be reported as
 * one, nor as a complete enumeration. */
int sat_solve(SatSolver *s);

/* Value of variable `v` (0-based) in the model found by sat_solve(). */
int sat_model_value(const SatSolver *s, int v);

/* Statistics of the last sat_solve() call. */
long sat_decisions(const SatSolver *s);
long sat_propagations(const SatSolver *s);
long sat_conflicts(const SatSolver *s);

void sat_free(SatSolver *s);

#endif
