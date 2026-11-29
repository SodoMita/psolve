## 11. Pure SAT: what `fznsolve` is, and the measured gaps (2026-11-25)

`psolve` is an LP / QP / MIP solver with a finite-domain CP engine and a
FlatZinc bridge on top.  It is **not** a SAT solver: there is no DIMACS front
end, no clause database, no CDCL core.  Pure Boolean models still arrive
through the bridge, because `mzn2fzn` emits disjunctions as `bool_clause`
items, so "how good is it at SAT?" is a fair question — this section answers it
with measurements instead of adjectives.  Everything below is reproducible
with `python3 tools/sat_gap_bench.py` (add `--big` for the instances that hit
the node caps); the oracle columns come from `python-sat`
(MiniSat 2.2, CaDiCaL 1.5.3) and are skipped when that package is absent.

### 11.1 There is no CDCL core

A `bool_clause` model is handled by two lanes, in this order:

1. **The finite-domain CP engine** (`src/fz_cp.inc`, `CPK_CLAUSE`).  Unit
   propagation only: every fixpoint pass rescans *all* constraints, and
   `cp_prop_clause` rescans the clause literal by literal.  Branching is MRV +
   ascending value order (`cp_solve_rec`), and each branch **copies the whole
   domain set** (`cp_copy`) — there is no trail and no undo.  Node cap
   `CP_MAXNODES` = 2·10⁶ (`CP_MAXNODES_SHOP` = 2·10⁵), after which it must
   decline ("cannot certify").
2. **The LP-based MIP branch-and-bound** (`src/mip.c`), which takes over when
   CP declines *or when the model contains any float variable at all*
   (`fz_cp_try` returns 0 for float models).  Each node solves a simplex
   relaxation; the default node cap is 2·10⁵
   (`mip.node_limit = (sol->node_limit>0)?sol->node_limit:200000`).

Neither lane has any of the machinery a modern SAT solver is made of:

| mechanism | status in this tree |
|---|---|
| CNF / DIMACS input | **absent** — clauses only via FlatZinc `bool_clause` |
| watched literals, occurrence lists, propagation queue | **absent** — full rescan to fixpoint |
| trail + non-chronological backjumping | **absent** — per-branch domain copy, chronological DFS |
| conflict analysis / 1-UIP clause learning | **absent** |
| VSIDS/EVSIDS activity, phase saving | **absent** — MRV + ascending values |
| restarts (Luby/Glucose) in clause search | **absent** (the GRASP-style restarts around `cp_solve_rec` belong to the job-shop *heuristic*, not to clause search) |
| learnt-clause DB reduction (LBD, tiered) | not applicable — nothing is learnt |
| preprocessing / inprocessing (BVE, subsumption, self-subsuming resolution, vivification, blocked-clause elimination) | **absent** |
| native cardinality / XOR reasoning | **absent** — `bool_clause` only |
| assumptions, incremental SAT under a shared clause DB | **absent** |
| DRAT/LRAT proof output | **absent** (the LP/MIP lane emits Farkas certificates instead) |
| parallelism | **absent** |

So the honest answer to "is this a full SAT solver?" is no: it is a CP/MIP
solver that can *accept* clauses.  That is also why the losses below are
structural rather than constant-factor.

### 11.2 Measured (seed 20261125, `fznsolve -n 100000000`, 60 s cap)

| instance | vars | clauses | fznsolve | CaDiCaL | ratio |
|---|---|---|---|---|---|
| php5_4 (UNSAT) | 20 | 45 | 9.6 ms / 103 nd | 0.25 ms / 35 dec | 38x |
| php6_5 (UNSAT) | 30 | 81 | 8.4 ms / 749 nd | 0.61 ms / 174 dec | 14x |
| php7_6 (UNSAT) | 42 | 133 | 42 ms / 6 491 nd | 4.5 ms / 1 221 dec | 9.5x |
| php8_7 (UNSAT) | 56 | 204 | 331 ms / 65 561 nd | 72 ms / 7 803 dec | **4.6x** |
| php9_8 (UNSAT) | 72 | 297 | 5.4 s / 756 687 nd | 471 ms / 43 472 dec | 11x |
| php10_9 (UNSAT) | 90 | 415 | > 60 s (killed) | 6.3 s | ≫10x |
| r3_100_sat | 100 | 400 | 3.6 s / 123 699 nd | 2.0 ms / 270 dec | **1 784x** |
| r3_100_unsat | 100 | 440 | 1.6 s / 51 115 nd | 3.5 ms / 616 dec | 447x |
| r3_125_sat | 125 | 500 | 26.4 s / 809 840 nd | 1.5 ms / 218 dec | **17 815x** |
| r3_150_unsat | 150 | 660 | > 60 s (killed) | 69 ms / 7 622 dec | ≫10⁴x |
| r3_200_unsat | 200 | 880 | > 600 s (killed) | 205 ms / 12 235 dec | ≫2 900x |
| color30 (SAT) | 90 | 432 | 4.7 ms / 5 nd | 0.29 ms / 0 dec | 16x |
| color45 (SAT) | 135 | 894 | 17 ms / 8 nd | 0.54 ms / 6 dec | 31x |
| php_sat8 (SAT) | 64 | 232 | 12 ms / 29 nd | 0.22 ms / 0 dec | 53x |
| php_sat10 (SAT) | 100 | 460 | 8.0 ms / 46 nd | 0.36 ms / 0 dec | 22x |

Two separate losses show up in that table, and they multiply:

* **Node cost.** 3.6 s / 123 699 nodes on r3_100_sat ≈ **29 µs per node**
  (and 331 ms / 65 561 ≈ 5 µs on php8_7).  A CDCL node is 0.1–1 µs: watched
  literals make propagation incremental, while here every pass rescans every
  constraint and every branch copies the domains.
* **Search quality.** On r3_100_sat the trees differ by **458x** in decisions
  (123 699 vs 270).  Without learning, restarts or phase saving, random 3-SAT
  is the worst case, and pigeonhole is the classic 2^n blow-up: the *decision*
  counts grow far faster than CaDiCaL's, which is why the ratio climbs from
  4.6x at php8_7 to ≫10x at php10_9 even though per-node work is mediocre but
  not terrible.

Two behavioural gaps that are not in the ratio column:

1. **A provable instance becomes UNKNOWN at default settings.**  php9_8 needs
   756 687 MIP nodes; the default cap is 200 000:

   ```
   $ ./fznsolve php9_8.fzn                     -> =====UNKNOWN=====   (psv: fzn UNSAT exhaustion stamp not confirmed)
   $ ./fznsolve -n 100000000 php9_8.fzn        -> =====UNSATISFIABLE=====
   ```

   A SAT user reads "UNKNOWN" as "the solver gave up", but here it is a node
   cap that the model file does not mention.

2. **One float variable pushes the whole CNF into the LP lane.**  `fz_cp_try`
   refuses any model with a non-alias float variable, so the same clause set
   then runs through LP-based B&B: r3_100_sat takes **2.4 s via CP** and
   **> 600 s via MIP** (killed).  Any mixed model — a float objective, a
   scheduling relaxation, a `float_lin` row — loses the only clause-aware
   lane it has.

Verdict agreement is checked by the tool (it fails on any mismatch): 0
mismatches in 14 instances, so the numbers above are slow-but-correct, not
wrong.

### 11.3 What the current design is actually good at

Worth not breaking while fixing the above: the CP lane wins where propagation
is strong and the tree is small — graph colouring (5–8 nodes), satisfiable
pigeonhole (29–46 nodes), `all_different` puzzles, scheduling.  Its weakness is
specifically *clause search*, i.e. the part a SAT solver does.  The MIP lane's
Farkas certificates are also a genuine advantage over SAT solvers (they produce
proofs of UNSAT for LPs); a CDCL core would have to bring DRAT to match that
story on the Boolean side.

### 11.4 If pure SAT matters, in this order

1. **A real CDCL core** — watched literals, VSIDS with phase saving, 1-UIP
   learning with non-chronological backjumping, Luby/Glucose restarts, LBD-based
   DB reduction — plus a router that sends pure-Boolean models (`bool_clause`,
   `bool_*_reif`, bool arrays, no int/float globals) to it.  This is the only
   change that closes the 10³–10⁴x gap on random CNF; ~1.5–2.5k lines in this
   codebase's style, and it also gives DRAT if the proof story is wanted.
2. **Cheap 10x without a new engine**: give `cp_prop_clause` a propagation
   queue with watched literals and a trail (`cp_copy` per branch is the other
   half of the node cost), and add phase saving to the MRV branch rule.  That
   keeps the current architecture and cuts the per-node factor without touching
   search quality.
3. **Keep clause models out of the LP lane** (§11.2 item 2): either let
   `fz_cp_try` handle the Boolean part of a mixed model, or split the model so
   the clauses stay in the CP lane.  Worth ~250x on affected models.
4. **Node-cap policy**: with no `-n`, run to completion or to `-t`; a silent
   200 000-node cap that turns proofs into UNKNOWN is the most misleading
   behaviour in the current SAT surface.
5. **SAT interop, only if third parties need it**: DIMACS input, assumptions
   for incremental solving, DRAT output.
