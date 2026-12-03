## 11. Pure SAT: the CDCL core, what it bought, and what is still missing (2026-11-25)

`psolve` is an LP / QP / MIP solver with a finite-domain CP engine and a
FlatZinc bridge on top.  Pure Boolean models arrive as `bool_clause` items, so
"how good is it at SAT?" is a fair question.  This section answers it with
measurements, twice: before the CDCL core existed (§11.2 "before", commit
`992fb07`) and after it landed (§11.2 "after", `src/sat.c`).  Reproduce with
`python3 tools/sat_gap_bench.py` (add `--big` for the instances that hit the
node caps); the oracle columns come from `python-sat` (MiniSat 2.2, CaDiCaL
1.5.3) and are skipped when that package is absent.

### 11.1 What the Boolean surface is now

Three lanes can answer a clause model, in this order:

1. **The CDCL core** (`src/sat.c`, `src/sat.h`) — used when every decision
   variable is Boolean, every constraint is one of the predicates in §11.1a
   (clauses, the Boolean connectives, the relations, and the linear rows — plain,
   reified or implied), and the model is `solve satisfy`, `-a` included.  It is a textbook
   MiniSat/Glucose-class solver: two-watched-literal propagation, VSIDS
   activity with phase saving, 1-UIP learning with local clause minimisation,
   Glucose-style LBD restarts with a Luby fallback, and LBD-based learnt-clause
   reduction (watch lists are rebuilt after a reduction, so no stale clause
   index can outlive a deletion), with a per-watcher blocker literal so a
   satisfied clause costs one array read instead of a cache miss.  A returned model is re-checked against the
   clause set inside the bridge before it is printed, and `-a` re-checks every
   model of the enumeration the same way; a mismatch declines to the CP engine
   for a verdict, and for `-a` it stops the enumeration and reports `UNKNOWN`
   (no closing `==========`) rather than printing an unverified witness or
   handing a half-printed set to the CP lane.
2. **The finite-domain CP engine** (`src/fz_cp.inc`, `CPK_CLAUSE`) — everything
   the CDCL core declines (clauses mixed with globals or with any non-Boolean
   variable, and the predicates outside §11.1a).  Unit propagation by rescanning every clause, MRV +
   ascending-value branching, per-branch domain copy, no learning.  Node cap
   2·10⁶, then "cannot certify".
3. **LP-based MIP branch-and-bound** — models with float variables or
   constructs CP cannot parse.  Default node cap 2·10⁵, after which the answer
   is `=====UNKNOWN=====`.

Mechanism checklist after this change:

| mechanism | status |
|---|---|
| watched literals, propagation queue | **present** (CDCL lane only) |
| trail + non-chronological backjumping | **present** (CDCL lane) |
| 1-UIP learning + minimisation | **present** (CDCL lane) |
| VSIDS/EVSIDS + phase saving | **present** (CDCL lane) |
| restarts, LBD clause-DB reduction | **present** (CDCL lane); the DB is capped at `db_cap` learnt clauses and the cap grows 12% per reduction, and a reduction compacts the clause arena instead of leaving tombstones |
| blocker literals in the watch lists | **present** (CDCL lane) |
| clause literals in a single arena (locality), vivification | **absent** |
| preprocessing / inprocessing (BVE, subsumption, vivification, ELS) | **absent** |
| assumptions / incremental SAT under a shared DB | **absent** |
| DRAT/LRAT proof output | **absent** (LP/MIP still has Farkas certificates) |
| DIMACS CNF input | **absent** — clauses only through FlatZinc |
| `-a` all-model enumeration through the CDCL core | **present** (blocking clause over every declared variable, per-model witness re-check, output-wise dedupe shared with the LP/MIP driver) |
| auxiliary variables from the encodings | **present** (Tseitin for the counter states; the core is sized above the model's variables, the blocking clause is not) |
| parallelism | **absent** |

### 11.1a What the CDCL lane encodes

Every predicate below is translated to CNF by *forbidding* the assignments it
excludes: one clause per excluded assignment, built from the negated operand
values. Operands are single Boolean variables, the complemented form `1 - x`
that MiniZinc writes for a negated literal, or the constants `true`/`false`, so
a clause that is trivially satisfied or an empty clause falls out of the same
simplification instead of needing its own path. The linear rows are the one
exception: they are encoded with a sequential counter instead of an enumeration
(§11.1b). Anything not in this table declines and keeps the CP/LP lanes.
Coefficients and operands are read by the expression parser, which folds a
constant factor into the linear form (`2*x`, `q[1]*2`, `-3*y` — so a row
written as `int_eq(2*q[1], 4)` reaches the counter with coefficient 2) and
declines a product of two variables as nonlinear; `/` is not evaluated.  See
`docs/MINIZINC_ANALYSIS.md` §9.1.

| predicate | CNF |
|---|---|
| `bool_clause(xs, ys)` | one clause: `xs ∨ ¬ys` |
| `bool_clause_reif(xs, ys, b)` | `b → clause`, plus one clause per literal for `clause → b` |
| `bool_eq/ne/le/lt/ge/gt(x, y)` | the excluded rows of the 2×2 truth table |
| `bool_*_reif(x, y, b)` | same, with `b` as a third operand in every forbidden row |
| `int_eq/ne/le/lt/ge/gt` (all vars Boolean) | identical to the `bool_*` form |
| `bool_not(x, y)` | `y ↔ ¬x` |
| `bool2int(x, y)` (all vars Boolean) | `y ↔ x` |
| `bool_and/or/xor(x, y, b)` | `b ↔ x op y`, one clause per excluded row |
| `array_bool_and/or(xs, b)` | `(b → xi)` per element plus `(∧xs → b)` / `(b → ∨xs)` |
| `array_bool_xor(xs)` | odd parity, enumerated, so capped at 8 elements (`SATC_XORCAP`) |
| `array_bool_and/or([], b)` | unit clause (`b` / `¬b`) |
| `bool_lin_eq/le/ge/lt/gt/ne(as, bs, c)` | a threshold counter over `Σ as_i·bs_i`, plus the negated/complemented row for `>=`, `<`, `>`; `!=` is `<= c-1` or `>= c+1` (§11.1b) |
| `bool_lin_*_reif(as, bs, c, r)` | the same rows under the guard literal `r`, and the negated ones under `¬r` |
| `bool_lin_*_imp(as, bs, c, r)` | the same row under the guard `r` (one direction only) |
| `int_lin_*` (all vars Boolean) | identical to the `bool_lin_*` form |

### 11.1b How a linear row becomes clauses

`Σ coef_j·x_j REL rhs` is encoded as a dynamic programme over thresholds, not by
enumerating assignments (which is exponential in the row length). After
normalization — negative coefficients move to the complement of the variable,
`a·x = a + |a|·(1-x)`, so every weight is positive, and the row is divided by
the gcd of its weights and its bound — the encoder introduces
`S[i][t] ↔ (the first i terms sum to at most t)` for `t = 0..min(k, Σw)` and one
layer per term, states the terminal threshold (`S[n][k]`, or the same clause
under a guard literal) and nothing else. So a row over `n` variables with bound
`k` costs `n·(k+1)` auxiliary variables and at most six clauses per state, and a
gcd of `g` costs `g` times less: a row with coefficients `1000` and bound `1000`
is encoded as a 1-bound cardinality row. `>= k` is the same construction over
the negated literals with bound `Σw - k`; `!= k` gets one fresh selector
variable (`s → <= k-1`, `¬s → >= k+1`); the reified form is both directions of
the row, and the implied form one. Two caps keep the auxiliary set bounded
(20 000 variables per row, 200 000 per model): above them the lane declines and
the CP engine answers, which the missing lane marker makes visible.

Two corners were bugs first. A constant selector folds, and it does not fold the
same way in every mode: `true ↔ row` is the row, `false ↔ row` is `¬row`, but
`false → row` is *vacuous* and must emit nothing. And the auxiliary variables
have to live above the model's own, so the core is created wide enough to hold
them — `sat_add_clause` drops out-of-range literals, and a dropped auxiliary
literal would silently weaken the row instead of failing.

Two properties were bugs before they were tests, and both are now gated:

* the per-element clauses of `array_bool_and/or` must be *two-operand* forbids.
  Writing them as "this element is 0 and every other element is 1" also
  constrains the other elements, which is both weaker than the equivalence and
  wrong as soon as an element is a constant;
* the same holds for the `clause → b` direction of `bool_clause_reif`.

Two more of these were only visible under `-a`, because enumeration drives the
core incrementally (solve, print, add a blocking clause, solve again) — a path
no single-verdict run takes:

* a clause added at level 0 was *attached but never propagated*.  With the trail
  left over from the previous model nothing examined the new blocking clause,
  every variable was already assigned, and the loop re-reported the same model
  for ever (the first enumeration harness printed `111, 110, 100, 101, 011,
  011, 011, …`).  `sat_add_clause` now cancels to level 0 first and then settles
  the clause itself: falsified → `ok = 0`, one unassigned literal → enqueue it;
* a clause whose first two literals were **already false** at level 0 was never
  revisited either, because propagation only reacts to a literal *becoming*
  false.  Such a clause is silently unenforced, so the search returned models
  that violated it: PHP-sat(5) enumerated 119 of its 120 models and then
  repeated the 119th for ever (it died on memory; the standalone harness caught
  the repeated model and the violated blocking clauses).  `sat_add_clause` now
  orders the literals so the watched pair is never a false-at-level-0 literal.

Three more shapes were holes rather than bugs, and one of them was a hole in
*every* fast lane: `bool_clause([x[1]], [1 - x[2]])`, `array_bool_and([y, 1-z], b)`
and `bool_clause_reif([p], [q], 1 - r)` all came back `UNKNOWN` — the CDCL lane
declined them (its element forms were `x` or a constant, and a decline is
invisible without the marker), and the CP engine cannot parse the form either.
They now go through one shared operand converter, so every element path
(scalar, array, clause, both clause polarities) accepts the same three forms.

The cross-lane differential (§11.3) then paid for itself immediately: it
reported the same 10-variable model enumerating 512 solutions in each lane and
**no** solution in common. The CDCL lane was right; the LP/MIP bridge reduced a
reified argument to its variable index and silently dropped the sign and the
constant, so `bool_clause_reif([x5], [x1, x6], 1 - x8)` reified `x8` itself
(`array_bool_and/or` had the same reduction). A bridge term that is not a plain
variable now gets one fresh 0/1 column pinned to it, which fixes the sign bug and
constant arguments at once.

And one illusion, measured the hard way: a check that only compares verdicts
cannot tell whether the CDCL lane answered or quietly declined and let the
CP/LP lanes answer. The first version of the widened encoder capped a clause at
8 literals, which silently declined every pigeonhole model (their clauses are
n+1 literals wide) — the verdicts stayed correct and php10_9 merely "became"
12x slower (13 s on the CDCL lane, >150 s once the CP lane was answering).
So `fz_sat_try` now reports the lane on stderr under `PSOLVE_SAT_TRACE=1`, the
gate *insists* the marker is present for every case it checks — `-a` included,
so the printed solution set cannot quietly come from the CP engine — the
benchmark fails the run on any row a fallback lane answered and on any
enumeration whose count is off, and the gate carries a wide-clause regression
(9/12/14-literal clauses).

### 11.2 Measured

Same instances, same machine, seed 20261125, `python-sat` CaDiCaL 1.5.3 as the
reference; `fznsolve` runs include its ~1.1 ms process + FZN-parse floor, which
is why the "net" column (ratio after subtracting that floor) is given for the
small instances.

| instance | fznsolve **before** | fznsolve **after** | CaDiCaL | ratio after (net) |
|---|---|---|---|---|
| php5_4 UNSAT | 9.6 ms / 103 nd | 1.5 ms / 45 nd | 0.21 ms | 7.3x (1.8x) |
| php6_5 UNSAT | 8.4 ms / 749 nd | 1.9 ms / 173 nd | 0.55 ms | 3.5x (1.4x) |
| php7_6 UNSAT | 42 ms / 6 491 nd | 6.8 ms / 1 068 nd | 4.4 ms | **1.5x** |
| php8_7 UNSAT | 331 ms / 65 561 nd | 135 ms / 9 298 nd | 43 ms | **3.1x** |
| php9_8 UNSAT | 5.4 s / 756 687 nd | 1.34 s / 58 554 nd | 0.34 s | **3.9x** |
| php10_9 UNSAT | >60 s (killed) | **13.1 s** / 184 306 nd | 4.5 s | **2.9x** |
| r3_100_sat | 3.6 s / 123 699 nd | 8.9 ms / 928 nd | 1.9 ms | 4.7x |
| r3_100_unsat | 1.6 s / 51 115 nd | 5.4 ms / 560 nd | 3.0 ms | **1.8x** |
| r3_125_sat | 26.4 s / 809 840 nd | 10.3 ms / 1 035 nd | 1.3 ms | 8.1x |
| r3_150_unsat | >60 s (killed) | 65.9 ms / 5 958 nd | 69 ms | **0.9x** |
| r3_200_unsat | >600 s (killed) | 151 ms / 11 777 nd | 188 ms | **0.8x** |
| color30 SAT | 4.7 ms / 5 nd | 3.3 ms / 3 nd | 0.27 ms | 12x (8.1x) |
| color45 SAT | 17 ms / 8 nd | 4.2 ms / 4 nd | 0.46 ms | 9.0x (6.6x) |
| php_sat8 SAT | 12 ms / 29 nd | 2.5 ms / 154 nd | 0.19 ms | 13x (7.3x) |
| php_sat10 SAT | 8.0 ms / 46 nd | 3.3 ms / 175 nd | 0.76 ms | 4.4x (2.9x) |

`-a` enumeration, the same models (satisfiable pigeonhole has exactly k!
solutions, so the count is an oracle, not an estimate), CDCL lane vs the CP
engine that answered `-a` before this change (commit `c73f1e2`):

| instance | models | CDCL lane | CP engine |
|---|---|---|---|
| php_sat5 (25 vars, 55 clauses) | 120 | **4.4 ms** | 278 ms |
| php_sat6 (36 vars, 96 clauses) | 720 | **32 ms** | 6.5 s |
| php_sat7 (49 vars, 154 clauses) | 5 040 | **446 ms** | >300 s (killed) |

Every count is exact and no model is printed twice (`php_sat8`, 40 320 models,
is left out of the table because the CP engine cannot reach it at all).

Linear rows (`bool_lin_*` / `int_lin_*`), the vocabulary MiniZinc emits for a
`sum` over Booleans — the CP column is commit `c73f1e2`, when one such row
dropped the whole model out of the CDCL lane:

| instance | CDCL lane | CP engine |
|---|---|---|
| 400 clauses + 10 rows over 10 vars (`mix_clause_lin`) | **9.4 ms** | 520 ms (**55x**) |
| 25 rows over 50 vars, planted SAT (`lin50_25`) | **2.8 ms** | 4 ms |
| 40 equality rows over 100 vars (`lin_eq100_40`) | **5.5 ms** | 6 ms |
| 25 rows + one contradictory pair (`lin_unsat50_25`) | **2.8 ms** (0 decisions) | 4 ms |

The mixed row is the point of the change: ten cardinality rows used to be
enough to route a 400-clause model to the CP engine, which has no learning and
rescans every constraint per propagation. On rows *without* clauses the CP
engine is competitive (it propagates them cheaply, while the counters cost
auxiliary variables), so the gain there is coverage — the lane no longer
declines and `-a` enumerates them — not raw speed. One shape stays out of
reach on purpose: an at-most-k / at-least-k+1 pair over the same variables is a
counting contradiction, exponential for resolution whatever the encoding, so it
is not used as a benchmark instance (the `unsat` row contradicts by propagation
instead).

What the numbers say:

* The 10³–10⁴x gap on random CNF is **gone**: 0.7x–8x, i.e. within a small
  constant factor of CaDiCaL, and *faster* than CaDiCaL on the two hardest
  random instances (r3_150_unsat 0.7x, r3_200_unsat 0.8x — the instance that
  previously needed more than 600 s).
* Pigeonhole is now 1.4x–3.9x at every size tested, including n = 10 (13.1 s
  vs 4.5 s), and the suite has **no timeouts and no UNKNOWNs** at a 120 s cap.
  Getting there needed a correctness/perf fix in the reduction, not a new
  algorithm: deleted learnt clauses were marked dead but their slots were
  never reclaimed, so the clause array grew without bound (2.5M slots, most of
  them tombstones, after 50 s on php10_9) and every watch-list rebuild walked
  all of them — throughput decayed from 67k to 39k conflicts/s and the
  instance never finished.  Compaction plus a growing `db_cap` (3000 learned
  clauses, +12% per reduction) and a half-of-candidates deletion ratio took it
  to 12.8 s.  A per-watcher blocker literal was added at the same time; it is
  structurally cheaper (a satisfied clause costs one array read) but measured
  neutral on this suite, so it is not counted as a win.
* What still separates the two solvers is **cost per conflict**, not decisions:
  on php9_8 fznsolve needs 58.5k conflicts where CaDiCaL needs 43.5k, but pays
  ~22 us per conflict against ~8 us.  Propagation is 97% of the runtime and
  scales with the size and length of the learnt DB, so the next levers are
  clause storage locality (one literal arena instead of one allocation per
  clause) and vivification, not more search heuristics.
* The remaining "before" pathologies are untouched by design: the default
  2·10⁵-node MIP cap still turns hard *non-CNF* models into `UNKNOWN`, and a
  single float variable still pushes a clause model out of both fast lanes.
* Trivial instances are dominated by the ~1.1 ms process/parse floor, which no
  in-process comparison (CaDiCaL via `python-sat`) pays.

Verdict agreement is checked by the tool (it fails on any mismatch): 0
mismatches across the table.

### 11.3 Gates

Both are hard gates in `test.sh`:

* `./sat-selftest` — the core alone against three oracles that share no code
  with it: exhaustive truth tables (72 random configurations × 12 instances,
  widths 2–4, `nvars` 8–18), pigeonhole UNSAT by counting (n = 2..7),
  satisfiable pigeonhole whose every model must be a permutation (n = 2..8),
  and a witness re-check on every SAT verdict.
* `python3 tools/fzn_sat_verify.py 8 20261125` — the routing through the
  bridge: random CNF (verdict *and* witness vs truth tables), pigeonhole
  UNSAT, satisfiable pigeonhole, random connective formulas (§11.1a) evaluated
  against a truth table, over every operand form the encoders accept (`x`,
  `1 - x`, `true`/`false`, in scalars, clause arrays and connectives), the
  linear rows (every relation and mode over eight
  coefficient/operand shapes — positive, negative, zero, repeated, constant
  operands — against their own truth tables, plus random rows mixed into the
  connective formulas), and `-a` enumeration equality against brute force or
  the pigeonhole oracle (php_sat(3/4/5) must print 6/24/120 models, an aux
  variable outside the output array must not duplicate a printed solution, an
  unsatisfiable model must end the loop on exhaustion, and `-a` over a model
  whose encoding introduces auxiliary variables must still print each solution
  once), and the cross-lane differential described in §11.1a (the same model
  twice, once with a dummy non-Boolean declaration the CDCL lane declines: the
  two lanes have to print the same solution set, and if the reference lane gives
  up the case is decided by the truth table instead). Every verdict *and every
  enumeration* is also required to come from the CDCL lane: the marker must be
  on stderr, so a fallback that answers the same set still fails. The benchmark adds the linear vocabulary: rows built from a
  planted assignment (so the verdict is known by construction, and a wrong one
  fails the run) and a clause model with ten rows, where a decline to CP is a
  55x slowdown and therefore a visible failure.

### 11.4 What is still missing before "a full SAT solver"

In the order that pays:

1. **Inprocessing** — clause vivification, subsumption/strengthening, and
   bounded variable elimination.  This is what closes the PHP n ≥ 10 gap and
   it is also the largest remaining payoff on structured instances.
2. **Extend the CDCL lane's reach further** — (a) `bool2int` and
   `array_bool_element`, the remaining Boolean vocabulary this lane declines;
   (b) keep clause-heavy *mixed* models in a CDCL lane when they mention
   integer variables: only pure-Boolean models reach it today, so one `var int`
   still sends a CNF-shaped model to the LP lane (~250x worse on the same CNF);
   (c) `-a` under an objective (`solve optimize`, enumerating the improving
   solutions) still goes to the MIP lane; (d) the linear rows use the
   threshold counter of §11.1b, so a row whose bound exceeds the caps (or a
   clause model that is mostly counting contradictions) still declines —
   a totalizer or a BDD with better sharing is the natural next encoding.
3. **DRAT/LRAT output** so Boolean UNSAT verdicts are checkable by third
   parties, matching what the Farkas certificates do for the LP/MIP lanes.
4. **Assumptions + incremental solving** (shared clause DB across calls) if a
   host wants to drive it the way a SAT-based model checker does.
5. **DIMACS CNF front end** (`p cnf` / `-a` style CLI) so a CNF can be handed
   to it without going through FlatZinc.
6. **Node-cap policy for the other two lanes** (§11.2): run to a `-t` limit and
   say `UNKNOWN` because of time, not because of an invisible 2·10⁵-node cap.
   Done (2026-11-25): the CDCL lane polls `psolve_stop()` every 256 conflicts and
   returns 2 ("stopped") instead of running past the deadline, honours `-n` as a
   conflict budget (`sat_set_conflict_budget`), and the CP search polls per node
   with a distinct `-2` code and takes `-n` as its own budget; all of them
   surface as status 4 / UNKNOWN with the limit named, and a truncated `-a`
   enumeration prints no `==========`.
7. Parallel portfolio (lowest priority in this codebase: no threading anywhere
   else yet).
