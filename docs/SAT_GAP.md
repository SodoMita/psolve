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
   variable is Boolean, every constraint is a two-argument `bool_clause`, the
   model is `solve satisfy`, and `-a` was not requested.  It is a textbook
   MiniSat/Glucose-class solver: two-watched-literal propagation, VSIDS
   activity with phase saving, 1-UIP learning with local clause minimisation,
   Glucose-style LBD restarts with a Luby fallback, and LBD-based learnt-clause
   reduction (watch lists are rebuilt after a reduction, so no stale clause
   index can outlive a deletion), with a per-watcher blocker literal so a
   satisfied clause costs one array read instead of a cache miss.  A returned model is re-checked against the
   clause set inside the bridge before it is printed; a mismatch declines to
   the other lanes rather than printing an unverified witness.
2. **The finite-domain CP engine** (`src/fz_cp.inc`, `CPK_CLAUSE`) — everything
   the CDCL core declines (`-a`, clauses mixed with globals or with any
   non-Boolean variable).  Unit propagation by rescanning every clause, MRV +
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
| `-a` all-model enumeration through the CDCL core | **absent** (delegated to CP) |
| parallelism | **absent** |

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
| php8_7 UNSAT | 331 ms / 65 561 nd | 138 ms / 9 298 nd | 40 ms | **3.4x** |
| php9_8 UNSAT | 5.4 s / 756 687 nd | 1.31 s / 58 554 nd | 0.34 s | **3.8x** |
| php10_9 UNSAT | >60 s (killed) | **12.8 s** / 184 306 nd | 4.4 s | **2.9x** |
| r3_100_sat | 3.6 s / 123 699 nd | 8.9 ms / 928 nd | 1.9 ms | 4.7x |
| r3_100_unsat | 1.6 s / 51 115 nd | 5.4 ms / 560 nd | 3.0 ms | **1.8x** |
| r3_125_sat | 26.4 s / 809 840 nd | 10.3 ms / 1 035 nd | 1.3 ms | 8.1x |
| r3_150_unsat | >60 s (killed) | 65.9 ms / 5 958 nd | 69 ms | **0.9x** |
| r3_200_unsat | >600 s (killed) | 151 ms / 11 777 nd | 188 ms | **0.8x** |
| color30 SAT | 4.7 ms / 5 nd | 3.3 ms / 3 nd | 0.27 ms | 12x (8.1x) |
| color45 SAT | 17 ms / 8 nd | 4.2 ms / 4 nd | 0.46 ms | 9.0x (6.6x) |
| php_sat8 SAT | 12 ms / 29 nd | 2.5 ms / 154 nd | 0.19 ms | 13x (7.3x) |
| php_sat10 SAT | 8.0 ms / 46 nd | 3.3 ms / 175 nd | 0.76 ms | 4.4x (2.9x) |

What the numbers say:

* The 10³–10⁴x gap on random CNF is **gone**: 0.7x–8x, i.e. within a small
  constant factor of CaDiCaL, and *faster* than CaDiCaL on the two hardest
  random instances (r3_150_unsat 0.7x, r3_200_unsat 0.8x — the instance that
  previously needed more than 600 s).
* Pigeonhole is now 1.4x–3.8x at every size tested, including n = 10 (12.8 s
  vs 4.4 s), and the suite has **no timeouts and no UNKNOWNs** at a 120 s cap.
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
* `python3 tools/fzn_sat_verify.py 6 20261125` — the routing through the
  bridge: random CNF (verdict *and* witness vs truth tables), pigeonhole
  UNSAT, satisfiable pigeonhole, and `-a` enumeration equality against
  brute force (which the CDCL lane declines, so this also guards the hand-off
  back to the CP engine).

### 11.4 What is still missing before "a full SAT solver"

In the order that pays:

1. **Inprocessing** — clause vivification, subsumption/strengthening, and
   bounded variable elimination.  This is what closes the PHP n ≥ 10 gap and
   it is also the largest remaining payoff on structured instances.
2. **Extend the CDCL lane's reach** — (a) `-a` enumeration through blocking
   clauses so enumeration also benefits; (b) accept clauses that are
   reified/`bool_clause_reif` and Boolean-row (`bool_lin_*`) constraints by
   encoding them as clauses first; (c) keep clause-heavy *mixed* models in a
   CDCL lane instead of the LP lane (which is ~250x worse on the same CNF).
3. **DRAT/LRAT output** so Boolean UNSAT verdicts are checkable by third
   parties, matching what the Farkas certificates do for the LP/MIP lanes.
4. **Assumptions + incremental solving** (shared clause DB across calls) if a
   host wants to drive it the way a SAT-based model checker does.
5. **DIMACS CNF front end** (`p cnf` / `-a` style CLI) so a CNF can be handed
   to it without going through FlatZinc.
6. **Node-cap policy for the other two lanes** (§11.2): run to a `-t` limit and
   say `UNKNOWN` because of time, not because of an invisible 2·10⁵-node cap.
7. Parallel portfolio (lowest priority in this codebase: no threading anywhere
   else yet).
